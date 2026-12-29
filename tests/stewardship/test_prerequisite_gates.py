"""Actions the server would refuse are shown unavailable, with why (#563).

Slice 3 of the conditional-fields audit: the setup credential steps, Finish
setup, the campaign test email, Try this email as real Families and Prepare Family
links render an action the server would refuse as unavailable, named by the
visible reason (``aria-describedby``), instead of leaving it enabled or out.
These checks pin that markup and the server's required-key rule. The browser
behavior is in browser/test_prerequisite_gates.py.
"""

import re
from types import SimpleNamespace as Value
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import activation_progress
from parishkit.stewardship.accounts.campaign_family_test_views import (
    FamilyTestForm,
    _unavailable,
)
from parishkit.stewardship.accounts.setup_confirmation_views import (
    SetupConfirmationForm,
)
from parishkit.stewardship.accounts.setup_credential_views import (
    KEEP_ERRORS,
    MISSING,
    SetupCredentialForm,
)
from parishkit.stewardship.accounts.setup_wizard import BY_KEY

from .setup_samples import wizard
from .test_setup_final_steps import actions, page

BLOCKED = ("Save the outgoing email settings first.", "/admin/setup/mail")


def credential_page(
    target="google_workspace", *, prerequisite=None, organization=None, **form
):
    """Render one setup credential step, with its form built as the view does.

    ``organization`` is a saved ParishSoft key's chosen organization, which
    the page names; the form has no field for it (#1554).
    """
    saved = form.get("saved", False)
    # Not page(), whose "current" is the step key: here "current" says the
    # saved key is still current, which a stale or blocked step's is not.
    return render_to_string(
        "stewardship/setup-credential.html",
        {
            "draft": {"status": {"version": 3}},
            "wizard": wizard(target),
            "current": saved and not form.get("stale") and not prerequisite,
            "form": SetupCredentialForm(target, **form),
            "target": target,
            "label": "Google Workspace",
            "step_label": BY_KEY[target].label,
            "saved": saved,
            "organization": organization,
            "prerequisite": prerequisite,
        },
    )


def submit(html):
    """The step's submit button's opening tag."""
    (tag,) = re.findall(r'<button[^>]*data-nav-slot="next"[^>]*>', actions(html))
    return tag


def field(html, name):
    """The opening tag of the form control called ``name``."""
    (tag,) = re.findall(rf'<(?:input|textarea)[^>]*name="{name}"[^>]*>', html)
    return tag


@pytest.mark.parametrize("saved", [False, True])
def test_a_blocked_credential_step_shows_save_unavailable_with_its_reason(saved):
    """Save is disabled and names the prerequisite; no gate or hint is added."""
    html = credential_page(prerequisite=BLOCKED, saved=saved)
    # Its words, after the notice's icon when it is a notice of its own.
    (reason,) = re.findall(
        r'<p[^>]*id="credential-prerequisite"[^>]*>'
        r'(?:<svg.*?</svg><span class="notice-body">)?([^<]*)',
        html,
    )
    assert reason.strip() == BLOCKED[0]
    button = submit(html)
    assert " disabled" in button
    assert 'aria-describedby="credential-prerequisite"' in button
    assert "data-require-complete" not in html
    assert "data-complete-hint" not in html


def test_an_unsaved_credential_waits_for_its_key_with_a_hint_after_save():
    """The key is required, the form is gated and its hint follows the row."""
    html = credential_page()
    (form,) = re.findall(r'<form method="post" class="panel"[^>]*>', html)
    assert "data-require-complete" in form
    key = field(html, "candidate")
    assert " required" in key
    assert f'data-missing-hint="{MISSING["google_workspace"]}"' in key
    button = submit(html)
    assert " disabled" not in button
    assert 'aria-describedby="setup-complete-hint"' in button
    tail = html.split('<div class="setup-actions">', 1)[1].split("</div>", 1)[1]
    assert '<p class="help" id="setup-complete-hint" data-complete-hint hidden>' in tail


def test_a_stale_saved_credential_must_be_entered_again():
    """A key saved for changed settings is required, with the keep message."""
    form = SetupCredentialForm("slack", {}, saved=True, stale=True)
    assert form.fields["candidate"].required
    assert not form.is_valid()
    assert form.errors["candidate"] == [str(KEEP_ERRORS["stale"])]
    html = credential_page("slack", saved=True, stale=True)
    assert " required" in field(html, "candidate")


def test_a_current_saved_credential_may_be_kept():
    """A current key is optional; a saved ParishSoft key's organization is
    chosen from its lookup, never typed, so nothing makes the key required
    again (#1554)."""
    form = SetupCredentialForm("slack", {}, saved=True)
    assert not form.fields["candidate"].required
    assert "data-required-when" not in form.fields["candidate"].widget.attrs
    html = credential_page("parishsoft", saved=True, organization=4321)
    key = field(html, "candidate")
    assert " required" not in key
    assert "data-required-when" not in key
    assert 'name="organization_id"' not in html


def test_finish_setup_names_the_readiness_problem_on_its_unavailable_button():
    """Finish is disabled and described by the problem; ready, it is plain."""
    problem = "Send the required email test for these settings first."
    html = page(
        "setup-confirmation.html",
        "confirmation",
        form=SetupConfirmationForm(),
        candidate_digest="a" * 64,
        readiness_problem=problem,
    )
    assert f'<p role="status" id="setup-readiness">{problem}</p>' in html
    (button,) = re.findall(r"<button[^>]*>(?=Check readiness)", actions(html))
    assert " disabled" in button
    assert 'aria-describedby="setup-readiness"' in button
    ready = page(
        "setup-confirmation.html",
        "confirmation",
        form=SetupConfirmationForm(),
        candidate_digest="a" * 64,
    )
    assert "aria-describedby" not in actions(ready)
    assert 'id="setup-readiness"' not in ready


def mail_page(pending, **context):
    """The campaign test email page with or without a test on its way."""
    return render_to_string(
        "stewardship/campaign-mail.html",
        {
            "campaign": Value(active_configuration=Value(name="Annual")),
            "testing_recipient": "testing@example.org",
            "form": {},
            "items": [],
            "pending": pending,
        }
        | context,
    )


def status_line(html):
    """The text of Send sample test's status line."""
    return re.search(r'id="campaign-test-status">(.*?)</p>', html, re.S)[1]


def test_a_pending_campaign_test_names_its_reason_on_send():
    """Send is disabled while a test is pending, and its status line, which
    describes it, says why; nothing is drawn above Send, so it never moves
    under the pointer (UI-R-011, #3227 review)."""
    from datetime import UTC, datetime

    html = mail_page(True)
    (button,) = re.findall(r"<button[^>]*>(?=Send sample test)", html)
    assert " disabled" in button
    assert 'aria-describedby="campaign-test-status"' in button
    assert "campaign-test-pending" not in html
    form = html[html.index('id="campaign-test-send"') : html.index("<form")]
    assert "<p" not in form
    # Another email's test (or an older one of this email) is on its way.
    assert "A sample test is still sending; send another once it settles." in (
        status_line(html)
    )
    # This email's own newest test is on its way.
    sending = {"state": "queued", "created_at": datetime(2054, 10, 1, tzinfo=UTC)}
    words = status_line(mail_page(True, latest=sending))
    assert "Requested" in words and words.endswith("</time>: still sending.</span>")
    (button,) = re.findall(r"<button[^>]*>(?=Send sample test)", mail_page(False))
    assert "disabled" not in button
    assert status_line(mail_page(False)) == ""


FAMILIES = "/admin/campaign/content/test/1/families/"


def testing_page(**context):
    """The page in a Testing draft, for an invitation that a schedule sends."""
    return mail_page(
        context.pop("pending", False),
        **{"go_live": "needed", "noun": "invitation", "families_url": FAMILIES}
        | {"test_variant": "primary"}
        | context,
    )


def test_testing_offers_one_test_with_real_families():
    """Send yourself a test (#4168) says where the emails go and links the page that
    sends them; there is no sample test beside it and no form to post."""
    html = testing_page()
    assert ">Send yourself a test</h2>" in html
    assert re.search(rf'<a [^>]*href="{FAMILIES}"[^>]*>Choose Families to try', html)
    assert "testing@example.org</strong>, never to the Family." in html
    assert "campaign-test-unavailable" not in html
    assert "sample test" not in html.lower() and "<form" not in html
    # A live campaign (paused) has the sample test alone.
    live = mail_page(False)
    assert ">Send a sample test</h2>" in live and "Choose Families" not in live
    assert "A live campaign&#x27;s tests never use a real Family." in live or (
        "A live campaign's tests never use a real Family." in live
    )


def test_a_test_that_cannot_be_sent_yet_says_why():
    """Choose Families to try stays in its place, unavailable but focusable, with its
    reason as its description (UI-R-013), also when the reason is not known."""
    reason = "This campaign's Family links are not made yet."
    for values, words in (
        ({"families_reason": reason}, reason),
        ({"families_url": None}, "couldn't be read"),
    ):
        html = testing_page(**values).replace("&#x27;", "'")
        (button,) = re.findall(r"<button[^>]*>(?=Choose Families to try)", html)
        assert 'aria-disabled="true"' in button and " disabled" not in button
        assert 'aria-describedby="campaign-test-unavailable"' in button
        assert (
            words in html.split('id="campaign-test-unavailable">')[1].split("</p>")[0]
        )
        assert f'href="{FAMILIES}"' not in html


def test_the_test_is_the_primary_action_until_one_counts():
    """Then Campaign setup's Continue is (UI-R-020)."""

    def classes(html):
        """The classes of Choose Families to try."""
        return re.search(r'<a [^>]*class="([^"]*)"[^>]*>Choose Families to try', html)[
            1
        ].split()

    assert "button-secondary" not in classes(testing_page())
    assert "button-secondary" in classes(
        testing_page(go_live="done", test_variant="secondary")
    )


def test_an_email_with_no_test_of_its_own_says_how_to_see_it():
    """The confirmation email arrives after a Family's form is filled in; another
    email that no schedule sends leads to the schedules. Neither has a badge."""
    html = testing_page(go_live="other", confirmation=True, noun="confirmation email")
    assert ">See it arrive</h2>" in html
    assert "Fill in a Family's form while the campaign is in Testing" in html.replace(
        "&#x27;", "'"
    )
    assert "testing@example.org</strong>, never to the Family." in html
    other = testing_page(go_live="other", noun="reminder")
    assert ">No test yet</h2>" in other and "Dates and mail schedules" in other
    for page_html in (html, other):
        assert "Choose Families to try" not in page_html
        assert "Needed to go live" not in page_html
        assert "sample test" not in page_html.lower() and "<form" not in page_html


@pytest.mark.parametrize(
    ("go_live", "badge"),
    [
        ("needed", ("badge-warning", "Needed to go live")),
        ("done", ("badge-success", "Done for go-live")),
        (None, None),
    ],
)
def test_the_test_panel_says_what_go_live_needs(go_live, badge):
    """The test's header badge (#3227 D4, UI-R-022): a word, an icon and a colour,
    in a Testing draft only (go_live None is any other); and the Families page has
    the same badge and the same words about what counts (#4168)."""
    rule = "Go live needs one of these tests, sent last of all: after any change "
    rule += "to users or settings, and after Cancel go-live. After Stop go-live, "
    rule += "Check says whether you need a new one."
    html = testing_page(go_live=go_live)
    if badge is None:
        assert "campaign-test-go-live" not in html and rule not in html
        assert "until you go live" not in html
        return
    kind, words = badge
    region = html[html.index('id="campaign-test-go-live"') :]
    region = region[: region.index("</div>")]
    families = family_page(go_live=go_live)
    heading = families[families.index('id="family-tests-heading"') :]
    for shown in (region, heading[: heading.index("</div>")]):
        assert f'class="badge {kind}"><svg class="icon"' in shown and words in shown
    assert rule in html and rule in families
    assert "until you go live" in html


def test_each_test_says_whether_it_counts():
    """Each test reads its Family, its state badge, its time and, once accepted,
    whether it counts for go-live; an earlier sample is a made-up Family's."""
    from datetime import UTC, datetime

    at = datetime(2054, 10, 1, 14, 42, tzinfo=UTC)
    sent = {"badge": "accepted", "label": "Delivered", "created_at": at}
    real = sent | {"family": True, "name": "Example, Anna", "duid": 7}
    items = [
        real | {"counts": True, "email": "reminder of November 3, 2026"},
        real | {"why": "changed"},
        sent | {"why": "other"},
        real | {"badge": "queued", "label": "Still sending"},
        real | {"badge": "delivery_unknown", "label": "Not sure", "help": "unknown"},
        sent
        | {"badge": "delivery_unknown", "label": "Not sure", "help": "sample_unknown"},
        sent | {"why": "cancelled"},
    ]
    html = testing_page(
        go_live="done", tested="reminder of November 3, 2026", items=items
    ).replace("&#x27;", "'")
    lines = re.findall(r"<li>(.*?)</li>", html, re.S)
    assert "Example, Anna" in lines[0] and "badge-success" in lines[0]
    assert "Counts for go-live." in lines[0]
    assert "Doesn't count: sent before your last change." in lines[1]
    assert "Sample test with a made-up Family" in lines[2]
    assert "Doesn't count: no invitation or reminder sends its email." in lines[2]
    assert 'class="spinner"' in lines[3] and "count" not in lines[3]
    assert "so it doesn't count yet" in lines[4]
    assert "record on Sent mail whether it arrived</a>" in lines[4]
    # A sample isn't on Sent mail, so its line doesn't lead there.
    assert "send a new test" in lines[5] and "Sent mail" not in lines[5]
    # Nothing changed after this one but a Cancel go-live (#4186).
    assert "Doesn't count: sent before go-live was cancelled." in lines[6]
    # Each names the email it tried, since one test is enough for all of them.
    assert "Reminder of November 3, 2026, requested <time" in lines[0]
    assert "tested with the reminder of November 3, 2026" in html


def test_only_a_family_the_data_lacks_is_not_in_parishsoft():
    """A test that no longer keeps its Family, its email deleted by Testing cleanup
    or never made, names none and says nothing of ParishSoft (#4186)."""
    from datetime import UTC, datetime

    row = {"family": True, "created_at": datetime(2054, 10, 1, tzinfo=UTC)}
    items = [
        row | {"badge": "cleaned", "label": "Removed", "name": "", "duid": None},
        row | {"badge": "accepted", "label": "Delivered", "name": "", "duid": 7},
    ]
    html = testing_page(go_live="needed", items=items).replace("&#x27;", "'")
    kept, gone = re.findall(r"<li>(.*?)</li>", html, re.S)[:2]
    assert "A Family's test" in kept and "Not in ParishSoft" not in kept
    assert "Not in ParishSoft" in gone and "A Family's test" not in gone


def test_a_sample_that_did_not_end_well_says_what_to_do(monkeypatch):
    """Sent mail lists no sample, so its own line says to send a new test (#4168)."""
    from parishkit.stewardship.accounts import campaign_mail_views as views

    items = [
        {"state": state, "created_at": number}
        for number, state in enumerate(
            ("accepted", "delivery_unknown", "not_sent", "cancelled")
        )
    ]
    monkeypatch.setattr(
        views,
        "recent_tests",
        lambda *given: {"items": items, "pending": False, "unknown": True},
    )
    monkeypatch.setattr(views, "recent_tickets", lambda *given: [])
    preview = Value(go_live_templates=frozenset(), row=Value(configuration=None))
    listed = views._tests(preview, UUID(int=1))["items"]
    assert [item["help"] for item in listed] == [
        "cancelled",
        "sample_failed",
        "sample_unknown",
        None,
    ]


def test_a_live_campaigns_sample_says_how_it_stands():
    """Send sample test's status line, in every state the newest can have."""
    from datetime import UTC, datetime

    at = datetime(2054, 10, 1, 14, 42, tzinfo=UTC)
    for state, words in (
        ("accepted", "delivered to the mail service."),
        ("delivery_unknown", "not sure it arrived."),
        ("not_sent", "failed, not sent."),
        ("cancelled", "cancelled, not sent."),
    ):
        settled = mail_page(False, latest={"state": state, "created_at": at})
        assert status_line(settled).startswith("<span>Requested&nbsp;<time")
        assert status_line(settled).endswith(f"</time>: {words}</span>")


def preview(*, epoch=True, links=True, held=False, eligible=(True,), available=10):
    """A Family test review as campaign_family_test.prepare returns it."""
    return Value(
        epoch_id=UUID(int=1) if epoch else None,
        links_ready=links,
        held=held,
        families=[Value(eligible=value) for value in eligible],
        available=available,
    )


@pytest.mark.parametrize(
    ("review", "words"),
    [
        (
            preview(epoch=False, links=False, held=True, eligible=(False,)),
            "The site is still getting this campaign ready for tests",
        ),
        (
            preview(links=False, held=True, eligible=(False,)),
            "This campaign's Family links are not made yet",
        ),
        (preview(held=True, eligible=(False,)), "Campaign work is in progress"),
        # Nothing chosen yet (#3227 D7): choose first, unless no test could
        # be sent anyway (the reasons above come first).
        (preview(eligible=()), "Choose at least one Family first."),
        (preview(epoch=False, eligible=()), "The site is still getting"),
        # A Family that can't be tried holds the whole send (D16).
        (
            preview(eligible=(True, False), available=1),
            "Remove the Families marked Can't be tried, then send.",
        ),
        (preview(eligible=(True, True), available=1), "Only 1 more Family test may"),
        (preview(eligible=(True,) * 3, available=2), "Only 2 more Family tests may"),
    ],
)
def test_family_tests_name_the_first_reason_they_cannot_be_sent(review, words):
    """Each refusal the confirmation rechecks has its own reason, in order."""
    assert str(_unavailable(review)).startswith(words)


def test_family_tests_that_can_be_sent_have_no_reason():
    """Eligible Families within the allowance, with links, can be sent."""
    assert _unavailable(preview(eligible=(True, True), available=2)) is None


def family_page(**values):
    """Try this email as real Families with one chosen Family."""
    return render_to_string(
        "stewardship/campaign-mail-families.html",
        {
            "campaign": Value(active_configuration=Value(name="Annual")),
            "form": FamilyTestForm(),
            "families": [
                {
                    "name": "Sample",
                    "called": "Sample",
                    "duid": 1234,
                    "eligible": True,
                    "label": "Ready",
                    "remove": "Remove Sample",
                }
            ],
            "limit": 10,
            "available": 3,
            "epoch_ready": True,
            "links_ready": True,
        }
        | values,
    )


def test_family_tests_show_send_unavailable_with_why():
    """Until the chosen Families can be sent, Send is shown unavailable,
    described by its reason (UI-R-013), and the list's form has no button
    to wait for: Add and Remove post it (#3227 D6, D7)."""
    html = family_page(confirm=True, sendable=False, unavailable="Only 1 more.")
    (form,) = re.findall(r"<form [^>]*>(?=[^<]*<input[^>]*value=\"preview\")", html)
    assert "data-require-complete" not in form and "data-in-place-quiet" in form
    box = field(html, "families")
    # Never shown, but an ordinary field the command line may set.
    assert 'type="text"' in box and " hidden" in box and " required" not in box
    assert "Check these Families" not in html
    assert '<p id="family-test-reason">Only 1 more.</p>' in html
    (send,) = re.findall(r"<button[^>]*>(?=Send test emails)", html)
    # Focusable while unavailable (UI-R-013): aria-disabled, never disabled.
    assert 'type="button"' in send and 'aria-disabled="true"' in send
    assert " disabled" not in send
    assert 'aria-describedby="family-test-reason"' in send
    # Remove names its Family from data, not by trimming its label.
    (remove,) = re.findall(r"<button[^>]*data-family-remove[^>]*>", html)
    assert 'data-family-name="Sample"' in remove
    # With nothing chosen the reason says to choose first.
    html = family_page(families=[], unavailable="Choose at least one Family first.")
    assert '<p id="family-test-reason">Choose at least one Family first.</p>' in html
    assert "No Families chosen yet. Find one above and select Add." in html


def test_family_tests_help_lines_are_whole_sentences():
    """Each help line with a link is one translatable sentence, its link
    inside it, never fragments joined around the link."""
    from datetime import UTC, datetime

    from django.urls import reverse

    deliveries = reverse("admin:deliveries")
    items = [
        {
            "name": "Sample",
            "duid": 1234,
            "badge": badge,
            "label": badge,
            "help": badge,
            "created_at": datetime(2026, 12, 15, tzinfo=UTC),
        }
        for badge in ("unknown", "waiting", "failed", "stuck", "unmade", "cancelled")
    ]
    html = family_page(
        sent={"count": 3, "key": "k", "revision": "r"},
        items=items,
    )
    unsure = f"{deliveries}?state=delivery_unknown&amp;mode=testing"
    for sentence in (
        "The mail service didn't confirm it, so it doesn't count yet. Look in the "
        f'inbox, then <a href="{unsure}">record on Sent mail whether it arrived</a>.',
        "An earlier email to this Family is marked “Not sure it arrived”. "
        f'<a href="{unsure}">Settle it on Sent mail</a>; this test is sent then.',
        f'It wasn\'t sent. See why on <a href="{deliveries}?mode=testing">'
        "Sent mail</a>.",
        # No page tries a Family test again, so both say to send a new one (#3741).
        "It failed before it was sent, and nothing tries it again. Send a new "
        "test. This one still counts toward the ten at once.",
        "It failed before its email was made, so it isn't on Sent mail. Send a "
        "new test.",
        # Whatever cancelled it: a change, or an email that couldn't be made (#4186).
        "It wasn't sent: something changed first, such as settings, a user or the "
        "Family, or its email couldn't be prepared. Send a new test.",
        f'Not there? Check spam, then <a href="{deliveries}?mode=testing">'
        "Sent mail</a>.",
    ):
        assert sentence in html, sentence


def test_family_tests_without_links_say_to_refresh_and_link_it():
    """The page names the missing links and how to make them (#205)."""
    from django.urls import reverse

    html = family_page(links_ready=False)
    words = "This campaign's Family links are not made yet, so no Family test"
    assert words in html and "A full ParishSoft refresh makes them." in html
    notice = html.split(words, 1)[1].split("</p>", 1)[0]
    assert f'<a href="{reverse("admin:source_refresh")}">' in notice
    assert "Refresh from ParishSoft" in notice
    # Without the rehearsal only its own notice shows.
    html = family_page(epoch_ready=False, links_ready=False)
    assert "getting this campaign ready for tests" in html and words not in html
    # While go-live runs, no rehearsal is promised (#3170).
    html = family_page(epoch_ready=False, go_live_running=True)
    assert "Go-live is in progress, so no Family test can be sent." in html
    assert "stop go-live on the Go live page first, and wait until it has" in html
    assert "ready for tests" not in html


class Records(list):
    """A preparation queryset stand-in: filter() keeps the uncancelled ones."""

    def filter(self, **lookup):
        """Only the uncancelled filter is used; records carry ``cancelled``."""
        assert lookup == {"productiontokencancellation__isnull": True}
        return [record for record in self if not record.cancelled]


def unavailable_reason(
    monkeypatch, *, campaign="draft", cleanup=True, inputs=True, records=()
):
    """Pick Prepare's reason with the cleanup records and tasks faked."""
    exists = Value(objects=Value(filter=lambda **_: Value(exists=lambda: False)))
    manifest = Value(objects=Value(filter=lambda **_: Value(exists=lambda: cleanup)))
    monkeypatch.setattr(activation_progress, "ProductionCleanupCancellation", exists)
    monkeypatch.setattr(activation_progress, "ProductionCleanupManifest", manifest)
    monkeypatch.setattr(activation_progress, "_latest", lambda task: task)
    monkeypatch.setattr(activation_progress, "disposed", lambda item: item.disposed)
    row = Value(
        campaign=Value(state=campaign),
        state="cleanup_complete",
        processed_count=5,
        inventory_total=5,
    )
    return activation_progress._unavailable(
        row, object() if inputs else None, Records(records)
    )


def preparation(*, cancelled=False, disposed=False, state="succeeded"):
    """One earlier preparation; its task id is its task, as _latest is faked."""
    return Value(cancelled=cancelled, disposed=disposed, task_id=Value(state=state))


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"campaign": "active", "cleanup": False, "inputs": False}, "not_draft"),
        ({"cleanup": False, "inputs": False}, "cleanup"),
        ({"inputs": False}, "inputs"),
        ({"records": [preparation()]}, "prepared"),
        ({"records": [preparation(cancelled=True)]}, "discarding"),
        (
            {"records": [preparation(cancelled=True), preparation(disposed=True)]},
            "discarding",
        ),
        ({"records": [preparation(disposed=True, state="running")]}, "prepared"),
    ],
)
def test_prepare_reason_matches_what_blocks_it(monkeypatch, values, reason):
    """Each reason only for its own case: a closed campaign first, then
    unfinished cleanup, other inputs, a preparation that still needs Cancel,
    and otherwise cancelled ones still being discarded."""
    assert unavailable_reason(monkeypatch, **values) == reason
