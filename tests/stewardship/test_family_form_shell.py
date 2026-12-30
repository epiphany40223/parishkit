"""The Family form on the Family base (#2648, F2 of #2582; stewardship/ui spec).

``family.html`` is on ``family-base.html`` with the form's own sheet and
scripts, and no Admin code: the Family session timers moved out of
``ui-v1.js`` into ``family-session-v1.js``, and the "i" toggletips are the
shared ParishKit one (#2610). The browser checks are in the Family form's
browser tests (``browser/test_family_pages.py`` and the others).
"""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts import assisted_entry, family_authentication
from parishkit.stewardship.accounts.authority import AuthorityChanging
from parishkit.stewardship.accounts.limiting import LimiterUnavailable
from parishkit.stewardship.observability import Event

from .test_family_shell import ASSISTED_SCRIPT, FORM_SCRIPTS, FORM_SHEET
from .test_stewardship_accent import STATIC, read

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CONTEXT = {
    "portal_title": "Stewardship 2027",
    "server_now": NOW,
    "deadline": NOW + timedelta(hours=1),
    "absolute_deadline": NOW + timedelta(hours=4),
    "date_format": "iso",
    "parish_branding": {"name": "Saint Example Parish"},
}


def page(**context):
    """The Family form's page as the server renders it."""
    return render_to_string("stewardship/family.html", CONTEXT | context)


def test_the_form_loads_the_family_layer_and_its_own_sheet_and_scripts():
    """UI-S-001: links and scripts in order, no inline code, no Admin code."""
    html = page()
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) == [
        "/static/parishkit/parishkit.css",
        "/static/parishkit/fallback-light.css",
        "/static/parishkit/comfortable.css",
        "/static/stewardship/stewardship-accent.css",
        "/static/stewardship/stewardship-brand.css",
        "/static/stewardship/stewardship-family.css",
        "/static/parishkit/toggletip.css",
        "/static/stewardship/stewardship-family-form.css",
    ]
    assert re.findall(r'<script src="([^"]+)" defer></script>', html) == [
        "/static/" + name for name in FORM_SCRIPTS
    ]
    assert html.count("<script") == len(FORM_SCRIPTS) and "<style" not in html
    assert not re.search(r"\s(style|on\w+)=", html)
    assert "ui-v1" not in html and "admin-gate" not in html


def size(name):
    """A size token on a Family page, in rem: the comfortable size's, else
    the family's."""
    ui = STATIC.parents[3] / "ui/static/parishkit"
    for sheet in ("comfortable.css", "parishkit.css"):
        if found := re.search(rf"{name}: ([\d.]+)rem;", read(ui / sheet)):
            return float(found[1])
    raise AssertionError(name)


def test_a_parish_heading_is_one_step_between_its_text_and_the_page_heading():
    """1.25 times the text and, about as much again, the h1 (#3097)."""
    assert "content-block h2 { font-size: calc(1.25 * var(--text-base)); }" in (
        FORM_SHEET
    )
    ratio = size("--text-2xl") / (1.25 * size("--text-base"))
    assert ratio == pytest.approx(1.25, abs=0.05)


def test_an_i_has_a_44_px_target_that_ends_where_its_neighbours_begin():
    """Its insets, from inside the 1 px border of the 24 px button, add up to
    44 px and reach as far as the gaps round it, no farther (#3097)."""
    rule = re.search(r"\.fam-form \.tip-toggle::before \{([^}]+)\}", FORM_SHEET)[1]
    inset = re.findall(r"calc\(-1 \* var\((--s\d)\) - 1px\)", rule)
    up, down, start, end = (16 * size(name) for name in inset)
    assert (24 + up + down, 24 + start + end) == (44, 44)
    # The label's gap (toggletip.css), and the space under the label's line.
    assert (start, down) == (16 * size("--s2"), 16 * size("--s1"))


def test_the_header_names_the_parish_and_then_the_campaign():
    """One header row: the parish, the campaign beneath (#2648)."""
    html = page()
    assert '<body class="fam fam-page fam-form" data-date-format="iso">' in html
    assert (
        "Saint Example Parish"
        '<span class="fam-campaign">Stewardship 2027</span></p>' in html
    )
    assert 'data-icons="/static/parishkit/icons.svg"' in html


def test_the_testing_banner_and_session_notices_are_family_notices():
    """Each notice has its icon, beside words that carry its meaning."""
    html = page(testing=True)
    for notice in (
        'class="notice notice-warning family-testing" role="status"',
        'id="browser-unsupported" class="notice notice-danger" role="alert" hidden',
        'id="family-not-loaded" class="notice notice-warning" role="status" hidden',
        'id="session-warning" class="family-warning" hidden>\n'
        '    <div class="notice notice-warning">',
        'id="session-expired" class="family-ended" hidden>\n'
        '    <div class="notice notice-danger" role="alert">',
    ):
        assert notice in html, notice
    assert html.count('<svg class="icon icon-lg" aria-hidden="true">') == 7


def test_the_status_screens_words_and_actions():
    """#3086: the screens' headings, the ended reasons, and their actions."""
    html = page()
    for words in (
        'data-ended-text="Your session has ended"',
        'data-failed-text="The form didn\'t load"',
        "You were signed out after an hour without activity.",
        "Your session reached its four-hour limit, so you were signed out.",
        "A response may have been submitted, or you may have signed out or signed in "
        "again, in another tab or window.",
        "Answers you had not submitted were not saved.",
        "check your last submission time",
        "use the personal link in your invitation email, or your Family code.",
        "unless you keep working. Your answers aren't sent until you submit.",
        "when your session reaches its four-hour limit.",
        'data-stay-text="To stay signed in, choose “{button}” near the end of '
        'the page."',
        'data-left-text="{time} left."',
        "Keeping you signed in…",
        "Your session couldn't be extended. Check your connection, then try again.",
    ):
        assert words in html, words
    # Sign in again is one full-width primary link to the sign-in page; Stay
    # signed in is a button in the warning, which is in the bar with the
    # button row, after the flow; the warning's words have a polite status.
    sign_in = '<a class="button fam-block btn btn-primary" href="/">Sign in again</a>'
    assert sign_in in html
    assert re.search(
        r'<button type="button" class="[^"]*\bnotice-action\b[^"]*\bbtn\b[^"]*"'
        r"[^>]* data-session-stay>Stay signed in</button>",
        html,
    )
    dock = html.index('<div class="family-dock">')
    assert html.index("</form>", html.index('id="family-cancel"')) < dock
    assert (
        dock
        < html.index('id="session-warning"')
        < html.index("data-session-announce")
        < html.index('id="family-actions"')
    )
    assert '<p class="visually-hidden" role="status" data-session-announce>' in html
    # Stay signed in's working line (the shared spinner and words) and its
    # error line sit above the button, in the notice's words (#3086).
    working = html.index("data-session-stay-working hidden>")
    assert (
        html.index("data-session-warning-text")
        < working
        < html.index('<span class="spinner" aria-hidden="true"></span>', working)
        < html.index("Keeping you signed in…")
        < html.index("data-session-stay-error hidden>")
        < html.index("data-session-stay>")
    )
    assert re.search(r'id="family-start">Try again', html)
    assert 'class="btn btn-primary fam-block" id="family-start"' in html
    # The line for a load on its way (#4005) follows it, empty until
    # family-v1.js says so, and before Cancel and sign out.
    loading = re.search(
        r'<p id="family-loading" role="status" data-text="([^"]*)"></p>', html
    )
    assert loading[1] == "Opening your form…"
    assert (
        html.index('id="family-start"')
        < loading.start()
        < html.index('id="family-cancel"')
    )


CLOSING_WORDS = "You can submit until {time}. Nothing is saved until you submit."


@pytest.mark.parametrize("closes_at", [NOW + timedelta(hours=3), None])
def test_the_closing_notice_is_in_a_page_that_can_live_into_the_close(closes_at):
    """#3732, UI-R-011: shown, with its words, from the server's own page on;
    any other page has it hidden and empty."""
    html = page(closes_at=closes_at)
    slot = re.search(r"<div class=\"family-closing\"[^>]*>", html)[0]
    assert f'data-text="{CLOSING_WORDS}" data-midnight-text="midnight tonight"' in slot
    marks = ' data-closing data-closes-at="2026-01-01T03:00:00+00:00">'
    assert slot.endswith(marks if closes_at else ' tonight" hidden>')
    # The page's words are what the script's template says of midnight.
    words = CLOSING_WORDS.format(time="midnight tonight") if closes_at else ""
    assert f'<p id="family-closing-text">{words}</p>' in html
    # Above the screen's title and the form.
    assert html.index(slot) < html.index('id="family-title"')


# The parish's number as the pages draw it, a link that starts a call (#4388).
NUMBER = (
    '<a class="call-link" href="tel:+12025550100" translate="no">'
    "+1\u00a0(202)\u00a0555-0100</a>"
)


@pytest.mark.parametrize(
    ("phone", "assisted", "shown"),
    [("+12025550100", False, True), ("", False, False), ("+12025550100", True, False)],
)
def test_a_device_that_cannot_run_the_form_is_told_whom_to_call(phone, assisted, shown):
    """#4048: plain words in the two notices, with a number only, and not for
    Staff, who are the parish office. No empty paragraph is left."""
    html = page(parish_phone=phone, assisted=assisted)
    call = (
        f"<p>Or call the parish office at {NUMBER}, and they can fill in "
        "the form with you.</p>"
    )
    script = html[html.index("<noscript>") : html.index("</noscript>")]
    old = html[html.index('id="browser-unsupported"') : html.index("session-expired")]
    for notice, words in (
        (script, "reload this page."),
        (old, "device or browser."),
    ):
        assert words + "</p>" + (call if shown else "") + "</div>" in notice
    assert html.count("fill in the form with you") == (2 if shown else 0)


@pytest.mark.parametrize(
    ("phone", "assisted", "whom"),
    [
        ("+12025550100", False, f"call the parish office at {NUMBER}."),
        ("", False, "contact the parish office."),
        ("+12025550100", True, "tell an Administrator."),
        ("", True, "tell an Administrator."),
    ],
)
def test_a_form_whose_script_is_missing_says_what_its_own_message_would(
    phone, assisted, whom
):
    """#4295: family-v1.js can't say it, so the server's page does. The words
    after the first sentence, which the heading says, are the script's."""
    html = page(parish_phone=phone, assisted=assisted)
    notice = html[html.index('id="family-not-loaded"') :]
    body = notice[notice.index("<p>") : notice.index("</div>")]
    advice = "Check that you are online, then try again in a few minutes."
    assert body == f"<p>{advice} If it keeps happening, {whom}</p>"
    script = read(STATIC / "family-v1.js")
    assert advice in script and "If it keeps happening, {whom}." in script
    # What the script puts in the place of {whom} is the server's too.
    assert f'<template id="family-whom">{whom.removesuffix(".")}</template>' in html


@pytest.mark.parametrize("assisted", [False, True])
def test_the_words_for_a_response_kept_without_its_ministry_changes(assisted):
    """#3307: the server's, for the reader it knows; family-v1.js puts whom to
    tell in the place of {whom}, which Staff's words don't have."""
    html = page(parish_phone="+12025550100", assisted=assisted)
    root = re.search(r'<div id="family-flow" [^>]*>', html)[0]
    told, untold = (
        re.search(rf'data-unsaved-{name}="([^"]*)"', root)[1]
        for name in ("told-text", "text")
    )
    for words in (told, untold):
        assert words.startswith(
            "Your response was submitted, but your changes to ministries were not "
            "saved. The "
        )
        assert words.endswith(" You are now signed out.")
        assert words.count("{whom}") == (0 if assisted else 1)
        assert ("Make those changes in Ministry requests" in words) is assisted
    assert "been told" in told and "been told" not in untold


NO_NUMBER = "contact the parish office."


@pytest.mark.parametrize("assisted", [False, True])
@pytest.mark.parametrize("phone", ["+12025550100", ""])
def test_the_ended_screens_words_when_the_campaign_has_closed(phone, assisted):
    """#3732: the heading, the reason, what became of the answers, how to
    reach the parish without after-close content, and what goes away."""
    html = page(parish_phone=phone, assisted=assisted)
    contact = f"call the parish office at {NUMBER}." if phone else NO_NUMBER
    for words in (
        'data-closed-text="Sorry, the campaign is over"',
        '<p data-session-ended="closed" hidden>The campaign has closed, so this '
        "form can no longer be submitted.</p>",
        "<p data-session-unsent>Answers you had not submitted were not saved.</p>",
        'data-closed-text="If you just submitted, your response may have been '
        'received. The parish office can check."',
        "<div data-closed-content hidden></div>",
        "<p data-closed-contact hidden>If you have questions, " + contact,
    ):
        assert html.count(words) == 1, words
    # How to sign in again goes; Staff's ways back to the Admin portal stay.
    assert html.count("<p data-session-again>") == (1 if assisted else 2)
    assert all(html.count(way) == 2 * assisted for way in NEXT)


# An Open form session's words (#3096), and the Family's they stand in for.
ASSISTED = (
    "Opened by parish staff with Open form. "
    "Responses submitted here are marked as entered by Staff.",
    "You are no longer signed in to this form. You may have submitted it, opened "
    "this or another Family's form, or signed out, in another tab or window, or "
    "you may no longer have access to Open form.",
    "If you just submitted, choose Open form again to check the last submission time.",
    "To continue, choose Open form again in the Admin portal.",
)
OWN = (
    "You are no longer signed in. A response may have been submitted, or you may "
    "have signed out or signed in again, in another tab or window. Sign in again "
    "to see what was saved and change it. On a shared computer, another household "
    "may still be signed in.",
    "If you just submitted, sign in again to check your last submission time.",
    "To continue, use the personal link in your invitation email, or your Family code.",
    "Sign in again",
)
# The thank-you page's two ways on (#4046), which family-v1.js draws, the
# ended screen's (#4332) and the refused hand-off's (#4403).
NEXT = (
    '<p><a class="button fam-block btn btn-primary" '
    'href="/admin/reports/families/">Return to Campaign Family directory</a></p>',
    '<p><a class="button button-secondary fam-block btn" href="/admin/">'
    "Return to the Admin portal</a></p>",
)


def ways_back(html):
    """The full-width link buttons of a page, in order."""
    return tuple(re.findall(r'<p><a class="button[^"]* fam-block.*?</p>', html))


def test_a_familys_own_page_never_names_open_form_or_the_admin_portal():
    """#3096: without the session's opener, nothing of Open form is sent."""
    html = page()
    assert html == page(assisted=False)
    for words in ASSISTED:
        assert words not in html, words
    for words in OWN:
        assert words in html, words
    for trace in ("/admin", "Admin portal", "Open form", "data-assisted"):
        assert trace not in html, trace


def test_an_open_form_session_is_marked_and_leads_back_to_the_admin_portal():
    """#3096: one information notice under the Testing banner, and the ended
    screen's words for Staff in place of the Family's."""
    html = page(assisted=True)
    # No live role: its words change as the page loads and after Submit (#4352).
    assert html.count('class="notice notice-info" data-assisted>') == 1
    for words in ASSISTED:
        assert html.count(words) == 1, words
    assert html.count("/admin") == 4
    ways = html.split("<template data-assisted-next>")[1].split("</template>")[0]
    assert tuple(re.findall(r"<p>.*?</p>", ways)) == NEXT
    # The ended screen has the same two, the directory first (#4332).
    again = "To continue, choose Open form again in the Admin portal.</p>"
    ended = html.split(again)[1].split("</div>")[0]
    assert tuple(re.findall(r"<p>.*?</p>", ended)) == NEXT
    for words in OWN:
        assert words not in html, words
    assert 'href="/"' not in html
    # Unchanged: the reasons the tab's own timer finds, and the unsent line.
    assert "You were signed out after an hour without activity." in html
    assert "Answers you had not submitted were not saved." in html
    # Below the Testing banner, which is always the top-most bar.
    both = page(assisted=True, testing=True)
    assert both.index("family-testing") < both.index("data-assisted")
    assert both.index("data-assisted") < both.index('id="family-title"')


def notice(**family):
    """Open form's notice for ``family`` (#4352): its markup, and the words of
    each paragraph."""
    html = page(assisted=True, form_family=assisted_entry.FormFamily(**family))
    drawn = html[html.index('<section class="family-notices"') :]
    drawn = drawn[: drawn.index("</section>")]
    return drawn, [
        " ".join(re.sub(r"<[^>]+>", "", words).split())
        for words in re.findall(r"<p id=[^>]*>(.*?)</p>", drawn, re.S)
    ]


def test_the_open_form_notice_says_whose_form_it_is():
    """#4352: the directory's name, never translated, with the envelope number,
    or the DUID where there is none; two Families of one surname differ."""
    drawn, words = notice(duid=12345, name="Example, Ann and Bo", envelope=1207)
    assert words == ["Example, Ann and Bo · Envelope number 1207", ASSISTED[0]]
    assert '<strong translate="no">Example, Ann and Bo</strong>' in drawn
    assert "notice-info" in drawn and "#i-info" in drawn
    _, other = notice(duid=12346, name="Example, Ann and Bo")
    assert other[0] == "Example, Ann and Bo · Family DUID 12346"
    # ParishSoft's data can't name it just now: still which Family it is.
    assert notice(duid=12346)[1][0] == "Family DUID 12346"
    # A name is text, whatever is in it.
    assert "<b>" not in notice(duid=1, name="<b>Example</b>")[0]


@pytest.mark.parametrize("by_staff", [True, False])
def test_the_open_form_notice_warns_of_an_earlier_answer(by_staff):
    """#4352: when and how the Family answered, as a warning; the time is the
    exact instant, which the page writes in the browser's zone."""
    drawn, words = notice(duid=1, name="Example", submitted_at=NOW, by_staff=by_staff)
    how = "entered by Staff" if by_staff else "online"
    at = NOW.isoformat()
    assert words[2:] == [
        f"This Family already submitted on {at}, {how}. "
        "If you are entering an older paper form, ask the Family first."
    ]
    assert "role=" not in drawn
    assert f'<time datetime="{at}" data-local-instant>{at}</time>' in drawn
    assert "notice-warning" in drawn and "#i-warning" in drawn
    assert "notice-info" not in drawn


def test_only_an_open_form_session_loads_staffs_script_or_names_the_family():
    """#4352: a Family's own page is served without either, even if it were
    given the details."""
    family = assisted_entry.FormFamily(1, name="Example", submitted_at=NOW)
    assert page(form_family=family) == page()
    script = f"/static/{ASSISTED_SCRIPT}"
    assert script not in page()
    html = page(assisted=True)
    assert html.count(script) == 1
    # Before family-v1.js, which has the notice read out.
    assert (
        html.index("date-format-v1.js") < html.index(script) < html.index("family-v1")
    )


def test_a_familys_own_session_reads_nothing_for_the_notice():
    """#4352: the opener that only SQL records decides, before any read (this
    test has no database)."""
    own = SimpleNamespace(assisted_by_id=None)
    assert assisted_entry.form_family(own) is None


def test_a_failed_read_opens_the_form_with_the_notices_fixed_words(monkeypatch, caplog):
    """#4352: the notice is display only, so its failure is logged, without
    its text, and never keeps Staff out of the form."""

    def fail(session):
        """A value of the snapshot that can't be read."""
        raise ValueError("private words")

    monkeypatch.setattr(assisted_entry, "_read_form_family", fail)
    monkeypatch.setattr(
        assisted_entry, "connection", SimpleNamespace(in_atomic_block=False)
    )
    session = SimpleNamespace(assisted_by_id=1)
    assert assisted_entry.form_family(session) is None
    (line,) = [r for r in caplog.records if r.msg == Event.REPORT_SHAPING_FAILED]
    assert line.levelname == "WARNING" and "private words" not in caplog.text
    assert page(assisted=True, form_family=None) == page(assisted=True)


REGION = (
    '<section class="family-notices" id="family-notices" aria-label="About this form">'
)


def test_the_standing_notices_share_one_labelled_region():
    """#3115: the Testing banner and Open form's notice, alone or together,
    in one "About this form" region whose paragraphs family-v1.js names in
    the first heading's description; a Family's own live form has none."""
    assert "family-notices" not in page()
    for testing, assisted in ((True, False), (False, True), (True, True)):
        html = page(testing=testing, assisted=assisted)
        assert html.count(REGION) == 1
        end = html.index("</section>", html.index(REGION))
        words = re.findall(r'<p id="(family-[a-z]+-text)">', html[:end])
        assert (
            words
            == ["family-testing-text"] * testing + ["family-assisted-text"] * assisted
        )
        assert all(html.index(REGION) < html.index(i) < end for i in words)
        # Above the screen's own title and the form.
        assert end < html.index('id="family-title"')


def test_open_form_refused_leads_back_to_the_admin_portal():
    """#3096, #4403: the Family-side refusal has the ended screen's two ways
    back, the directory first, never the Family's."""
    html = render_to_string("stewardship/family-assist-refused.html")
    assert ways_back(html) == NEXT
    assert html.count("/admin") == 2 and 'href="/"' not in html


def test_the_family_session_moved_out_of_the_admin_script():
    """F1(a): Family pages load no ui-v1.js, so its Family-only parts went
    with them: the session timers to family-session-v1.js, and the
    script-built toggletip in favour of the shared one."""
    admin = read(STATIC / "ui-v1.js")
    session = read(STATIC / "family-session-v1.js")
    form = read(STATIC / "family-v1.js")
    for name in ("data-family-session", "/family/presence", "/family/keepalive"):
        assert name not in admin and name in session, name
    assert "StewardshipToggletip" not in admin + form
    assert "data-tip-toggle" in form


def test_the_form_asks_in_a_dialog_not_window_confirm():
    """The Stewardship UI spec drops window.confirm on converted pages."""
    form = read(STATIC / "family-v1.js")
    assert not re.search(r"window\.confirm\(", form) and "showModal()" in form


class _Throttled:
    """A limiter whose source-address budget is spent: every check waits."""

    limits = SimpleNamespace(family_ip=10)

    def elevated(self, kind):
        """No abuse is detected, so the ordinary budget applies."""
        return False

    def fingerprint(self, kind, value):
        """A well-formed keyed fingerprint, as the real limiter's."""
        return "0" * 64

    def counters(self, counters, failure=False):
        """Seconds to wait: the budget is spent."""
        return 30

    def failed(self, *args, **kwargs):
        """Failure accounting, which the throttled answer does first."""


def _post(view, path, **headers):
    """POST ``path`` straight to ``view``, as the Family namespace's own
    origin and from one address (``client_address``, set by middleware)."""
    request = RequestFactory().post(
        path, {"code": "ABCDEFGH", "handoff": "A" * 43}, **headers
    )
    request.client_address = "192.0.2.1"
    return view(request)


ORIGIN = {"HTTP_ORIGIN": "http://testserver"}
# Stands in for the parish's sign-in help for Families (#3114).
HELP_MARKER = "parish-help-marker-3114"
UNAVAILABLE = "Sign-in temporarily unavailable"


@pytest.mark.parametrize("throttled", [True, False])
def test_open_forms_throttled_or_unavailable_hand_off_leads_back(
    monkeypatch, throttled
):
    """#3114: the hand-off's 429 and 503 have the refused page's two ways back
    (#4403), never the Family sign-in or the Family's help."""
    if throttled:
        service = SimpleNamespace(limiter=_Throttled())
        monkeypatch.setattr(family_authentication, "runtime", lambda: service)
    # The parish's sign-in help for Families is a marker the hand-off's page
    # must not carry (checked against a Family page in the next test).
    monkeypatch.setattr(
        family_authentication, "optional_public_help", lambda name: HELP_MARKER
    )
    # Unthrottled, the test settings have no Family runtime: an outage (503).
    response = _post(assisted_entry.assisted, "/family/assisted", **ORIGIN)
    assert response.status_code == (429 if throttled else 503)
    html = response.content.decode()
    assert "Sign-in temporarily unavailable" in html
    assert ways_back(html) == NEXT and html.count("/admin") == 2
    assert 'href="/"' not in html and "Try signing in again" not in html
    assert HELP_MARKER not in html
    # Staff are the parish office, so nothing tells them to call it (#4293).
    assert "call the parish office" not in html and "your code" not in html


# A secure link is never throttled by the source-address budget, so it has
# no 429 of its own.
@pytest.mark.parametrize(
    "route,throttled", [("code", True), ("code", False), ("link", False)]
)
def test_a_familys_throttled_or_unavailable_sign_in_never_names_the_admin_portal(
    monkeypatch, route, throttled
):
    """#3114: a Family's own code and link keep the Family sign-in as their
    one way on; only Open form's hand-off is given the Admin portal. The code
    or link was not checked, so the page says so, without the parish's text for
    a refused one, which asks to check the code (#4293)."""
    if throttled:
        service = SimpleNamespace(limiter=_Throttled())
        monkeypatch.setattr(family_authentication, "runtime", lambda: service)
    monkeypatch.setattr(
        family_authentication, "optional_public_help", lambda name: HELP_MARKER
    )
    if route == "code":
        response = _post(family_authentication.entry, "/", **ORIGIN)
    else:
        request = RequestFactory().get("/access/x")
        request.client_address = "192.0.2.1"
        response = family_authentication.access(request, "x")
    assert response.status_code == (429 if throttled else 503)
    html = response.content.decode()
    title = "Family codes are paused for now" if throttled else UNAVAILABLE
    assert f"<h1>{title}</h1>" in html
    way = (
        "Try signing in again" if route == "code" else "Enter your Family code instead"
    )
    assert way in html and 'href="/"' in html
    assert "/admin" not in html and "Admin portal" not in html
    assert HELP_MARKER not in html
    assert "<p>If it keeps happening, call the parish office.</p>" in html
    # The test settings have no Family service at all, so a link would fail
    # as well and the outage page suggests none.
    assert (UNCHECKED.format(sent=route) in html) is not throttled
    assert ("try the personal link" in html) is throttled


UNCHECKED = (
    "<p>Sign-in is temporarily unavailable, so we couldn't check your {sent}.</p>"
)
WAIT = "Wait a few minutes, then try again."
OPEN_AGAIN = "Wait a few minutes, then open the link in your email again."
TRY_LINK = "If you got an invitation email, try the personal link in it now."


def _fails(error):
    """A step that raises ``error``."""

    def step(*args, **kwargs):
        """Fail as an outage or a settings change does."""
        raise error

    return step


@pytest.fixture
def parish_numbers(monkeypatch):
    """A parish with a phone number, and its text for a refused code."""
    from parishkit.stewardship.accounts import branding_context

    parish = SimpleNamespace(phone="+12025550100")
    monkeypatch.setattr(branding_context, "display_parish", lambda request: parish)
    monkeypatch.setattr(
        family_authentication, "optional_public_help", lambda name: HELP_MARKER
    )


CALL = f"If it keeps happening, call the parish office at {NUMBER}."


@pytest.mark.parametrize(
    "error,links",
    [(LimiterUnavailable("down"), True), (AuthorityChanging("changing"), False)],
)
@pytest.mark.usefixtures("parish_numbers")
def test_an_outage_says_that_the_code_was_not_checked(monkeypatch, error, links):
    """#4293: the limiter's outage and a long settings change don't ask to
    check a code that may be right. Only the first leaves links working, so
    only it names them. A right and a wrong code get one page. So does a
    malformed one while the limiter is away; the settings change never meets
    it, since a malformed code is looked up nowhere."""
    limiter = _Counting(0)
    service = SimpleNamespace(limiter=limiter)
    if links:
        monkeypatch.setattr(limiter, "counters", _fails(error))
    else:
        monkeypatch.setattr(family_authentication, "_signed_in", _fails(error))
    monkeypatch.setattr(family_authentication, "runtime", lambda: service)
    pages = set()
    for code in ("ABCDEFGH", "ZZZZZZZZ", *(["1"] if links else [])):
        request = RequestFactory().post("/", {"code": code}, **ORIGIN)
        request.client_address = "192.0.2.1"
        response = family_authentication.entry(request)
        assert response.status_code == 503 and response["Retry-After"] == "5"
        pages.add(response.content.decode())
    (html,) = pages
    assert f"<h1>{UNAVAILABLE}</h1>" in html
    assert UNCHECKED.format(sent="code") in html
    advice = f"{WAIT} {TRY_LINK}" if links else WAIT
    assert f"<p>{advice}</p>" in html and f"<p>{CALL}</p>" in html
    assert HELP_MARKER not in html and 'href="/"' in html


@pytest.mark.usefixtures("parish_numbers")
def test_a_link_that_a_settings_change_stops_says_that_it_was_not_checked(monkeypatch):
    """#4293: who opened a link is told to open it again, not to enter a code."""
    monkeypatch.setattr(
        family_authentication, "runtime", lambda: SimpleNamespace(limiter=None)
    )
    error = AuthorityChanging("changing")
    monkeypatch.setattr(family_authentication, "_signed_in", _fails(error))
    request = RequestFactory().get("/access/x")
    request.client_address = "192.0.2.1"
    html = family_authentication.access(request, "x").content.decode()
    assert UNCHECKED.format(sent="link") in html and f"<p>{OPEN_AGAIN}</p>" in html
    assert TRY_LINK not in html and WAIT not in html
    assert f"<p>{CALL}</p>" in html and HELP_MARKER not in html


@pytest.mark.parametrize(
    "gate,method,path,sent",
    [
        ("access gate", "post", "/", "code"),
        ("access gate", "get", "/access/x", "link"),
        ("access gate", "get", "/", None),
        ("access gate", "get", "/family/", None),
        ("access gate", "post", "/family/assisted", "staff"),
        ("link limit", "get", "/access/x", "link"),
    ],
)
def test_an_outage_before_the_view_has_the_same_words(
    monkeypatch, gate, method, path, sent
):
    """#4293: the middlewares' own outage pages say what was not checked, and
    read nothing more: no number and no parish text. The test settings have
    no runtime, which is such an outage."""
    from parishkit.stewardship.accounts import branding_context
    from parishkit.stewardship.accounts.access_gate import AccessGateMiddleware
    from parishkit.stewardship.accounts.authentication import AuthLimitMiddleware

    monkeypatch.setattr(branding_context, "display_parish", _fails(AssertionError()))
    monkeypatch.setattr(
        family_authentication, "optional_public_help", _fails(AssertionError())
    )
    request = getattr(RequestFactory(), method)(path, **ORIGIN)
    request.client_address = "192.0.2.1"
    if gate == "access gate":
        response = AccessGateMiddleware(lambda _: None).process_view(
            request, None, (), {}
        )
    else:
        response = AuthLimitMiddleware(_fails(AssertionError()))(request)
    html = response.content.decode()
    assert response.status_code == 503 and response["Retry-After"] == "5"
    assert response["Cache-Control"] == "no-store" and TRY_LINK not in html
    if sent in {"code", "link"}:
        assert UNCHECKED.format(sent=sent) in html
        assert f"<p>{WAIT if sent == 'code' else OPEN_AGAIN}</p>" in html
    else:
        assert "couldn't check" not in html
    office = "<p>If it keeps happening, call the parish office.</p>"
    assert (office in html) is (sent != "staff")
    assert (ways_back(html) == NEXT) is (sent == "staff")


@pytest.mark.parametrize("view", ["entry", "portal"])
@pytest.mark.usefixtures("parish_numbers")
def test_an_outage_without_a_code_or_link_names_neither(view):
    """#4293: opening the sign-in page or the form sent no code or link."""
    request = RequestFactory().get("/")
    response = getattr(family_authentication, view)(request)
    html = response.content.decode()
    assert response.status_code == 503 and "couldn't check" not in html
    assert "Sign-in is temporarily unavailable. Please try again later." in html
    assert f"<p>{CALL}</p>" in html and HELP_MARKER not in html


@pytest.mark.usefixtures("parish_numbers")
def test_a_paused_network_is_given_the_number_not_the_refused_codes_text(monkeypatch):
    """#4293: "We didn't check your code" is no longer followed by the
    parish's "check that you entered the code exactly"."""
    service = SimpleNamespace(limiter=_Counting(30))
    monkeypatch.setattr(family_authentication, "runtime", lambda: service)
    html = _post(family_authentication.entry, "/", **ORIGIN).content.decode()
    assert "We didn't check your code." in html
    assert f"<p>{CALL}</p>" in html and HELP_MARKER not in html


@pytest.mark.parametrize("kind", ["code", "link"])
@pytest.mark.usefixtures("parish_numbers")
def test_a_checked_code_or_link_keeps_the_parishs_text(kind):
    """The parish wrote that text for exactly these two pages."""
    html = family_authentication.denied(kind).content.decode()
    assert HELP_MARKER in html and "If it keeps happening" not in html


class _Counting(_Throttled):
    """A limiter that keeps what it is asked, and whose check, or only a
    failure's recording (``crossed``), has a wait."""

    limits = SimpleNamespace(family_ip=100, family_pair=5)

    def __init__(self, delay=30, crossed=False):
        self.delay, self.crossed, self.asked = delay, crossed, []

    def counters(self, counters, failure=False):
        """Keep the counters asked about; wait as this case says."""
        self.asked.append((counters, failure))
        return self.delay if failure or not self.crossed else 0


def _enter(monkeypatch, limiter, data):
    """POST ``data`` to the Family sign-in with ``limiter`` in place."""
    service = SimpleNamespace(limiter=limiter)
    monkeypatch.setattr(family_authentication, "runtime", lambda: service)
    monkeypatch.setattr(
        family_authentication, "optional_public_help", lambda name: HELP_MARKER
    )
    request = RequestFactory().post("/", data, **ORIGIN)
    request.client_address = "192.0.2.1"
    return family_authentication.entry(request)


@pytest.mark.parametrize("delay", [30, 3600])
def test_a_paused_networks_answer_is_decided_before_the_code_is_read(
    monkeypatch, delay
):
    """#3753: whatever was typed, the same bytes and headers, with no look at
    the code; status and Retry-After stay the limiter's, and the page's ten
    minutes is the window of the one counter that refused."""

    def unread(*args, **kwargs):
        """Neither the code's shape nor its Family may be looked at."""
        raise AssertionError("the code was read")

    monkeypatch.setattr(family_authentication, "canonical_code", unread)
    monkeypatch.setattr(family_authentication, "lookup", unread)
    answers = set()
    for data in ({"code": "ABCDEFGH"}, {"code": "bad"}, {"code": "<b>"}, {}):
        limiter = _Counting(delay)
        response = _enter(monkeypatch, limiter, data)
        assert response.status_code == 429
        assert response["Retry-After"] == str(delay)
        assert response["Cache-Control"] == "no-store" and not response.cookies
        ((counter,), failure), *others = limiter.asked
        assert (counter.name, counter.seconds) == ("family_ip", 600)
        assert not failure and not others
        answers.add((response.content, str(sorted(response.items()))))
    assert len(answers) == 1
    html = response.content.decode()
    assert "perhaps by other people. We didn't check your code.</p></div></div>" in html
    # Some Families have no email, and a link may open no form: "if", "try".
    assert (
        "<p>Wait ten minutes, then try again. On a phone, you can also switch off "
        "Wi-Fi and try again. If you got an invitation email, "
        "try the personal link in it now.</p>"
    ) in html
    assert 'href="/"' in html and "<script" not in html


@pytest.mark.parametrize("admin", [True, False])
def test_only_the_paused_codes_page_speaks_of_wi_fi(admin):
    """#4404: another network helps only where one network's wrong codes are
    the reason, so no other refusal says it, and no Admin page does."""
    from parishkit.stewardship.web.security import DENIAL_KINDS, login_denial

    says = set()
    for kind in DENIAL_KINDS - {"busy_link", "no_access"}:
        page = login_denial(admin=admin, kind=kind, branding={"name": "Sample"})
        if b"Wi-Fi" in page.content:
            says.add(kind)
    assert says == (set() if admin else {"wrong_codes"})


def test_a_wrong_code_that_reaches_a_limit_says_that_it_is_wrong(monkeypatch):
    """#4305: the refused code's own words and the parish's text, as for the
    tries before it; only the status and Retry-After tell of the limit. A
    malformed code can reach the network's limit too, and gets the same page."""
    monkeypatch.setattr(family_authentication, "lookup", lambda *a, **k: None)
    monkeypatch.setattr(family_authentication, "record_login_rejection", lambda n: None)
    answers = set()
    for code, counted in (
        ("ABCDEFGH", ["family_ip", "family_pair"]),
        ("bad", ["family_ip"]),
    ):
        limiter = _Counting(crossed=True)
        response = _enter(monkeypatch, limiter, {"code": code})
        assert response.status_code == 429 and response["Retry-After"] == "30"
        assert [failure for _, failure in limiter.asked] == [False, True]
        assert [counter.name for counter in limiter.asked[1][0]] == counted
        answers.add((response.content, str(sorted(response.items()))))
    assert len(answers) == 1
    html = response.content.decode()
    assert "<h1>Family code not accepted</h1>" in html
    assert "<p>This Family code cannot be found or used.</p>" in html
    assert "Try another Family code" in html and 'href="/"' in html
    assert "unavailable" not in html and "wrong codes" not in html
    assert "If it keeps happening" not in html and html.count(HELP_MARKER) == 1
