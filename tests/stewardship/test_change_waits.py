"""Why a confirmed change is not applied yet, in the pages' words (#4055, #4103).

The panel and the content review as they are drawn; what holds a change is read
from PostgreSQL in ``test_change_waits_postgresql.py``.
"""

import re
from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import change_waits
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.change_waits import (
    EarlierChange,
    MailWait,
    applied_instead,
    follows_another,
    mail_wait,
)
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.templatetags.stewardship import ReviewApplyNode

from .test_review_apply_pairs import templates

USUAL = "This usually takes a few seconds."
SENDING = (
    "Emails this change affects are still being sent. The change is applied by "
    "itself once none is."
)
PAUSE = (
    "Emails this change affects are still being sent. The change is applied once "
    "none is. To apply it before the rest go out, "
    '<a href="/admin/mail/controls/">pause mail</a>.'
)
AT = datetime(2026, 12, 28, 15, 42, tzinfo=UTC)
OWN = EarlierChange(AT, url="/first")
OTHERS = EarlierChange(AT, Actor("Example, Pat"))
AGAIN = "Once it is applied, this one can't be: make it again then."
ONE = (
    "An email this change affects is marked Not sure it arrived. Settle that "
    "email, and the change is applied by itself soon after."
)
SEVERAL = (
    "Some emails this change affects are marked Not sure it arrived. Settle them, "
    "and the change is applied by itself soon after."
)
ASK_ONE = (
    "An email this change affects is marked Not sure it arrived. Ask an "
    "Administrator to settle it; the change is then applied by itself."
)
ASK_SEVERAL = (
    "Some emails this change affects are marked Not sure it arrived. Ask an "
    "Administrator to settle them; the change is then applied by itself."
)


def plain(html):
    """The words of ``html`` alone, as a reader hears them."""
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def panel(
    wait=None,
    *,
    state="staged",
    may_settle=True,
    author=None,
    refusal="",
    **context,
):
    """Change status's live region, without the copy that keeps its room."""
    html = render_to_string(
        "stewardship/configuration-request-status.html",
        {
            "receipt": SimpleNamespace(
                state=state,
                request_id=UUID(int=4055),
                failure_code="stale_base" if state == "failed" else "",
                refusal=refusal,
            ),
            "mail_wait": wait,
            "may_settle": may_settle,
            "author": author,
            **context,
        },
    )
    room = r'<p class="reserve-ghost" aria-hidden="true">.*?</p>'
    assert len(re.findall(room, html, re.S)) == (state == "staged")
    return unescape(re.sub(room, "", html, flags=re.S))


@pytest.mark.parametrize(
    ("wait", "may_settle", "words", "link"),
    [
        (MailWait(), True, SENDING, None),
        (MailWait(pausable=True), True, PAUSE, None),
        (MailWait(pausable=True), False, SENDING, None),
        (MailWait(1, "/there"), True, ONE, "Open the email"),
        (MailWait(3, "/there"), True, SEVERAL, "Open these emails"),
        (MailWait(1, "/there"), False, ASK_ONE, None),
        (MailWait(3, "/there"), False, ASK_SEVERAL, None),
    ],
)
def test_the_panel_says_what_the_change_waits_for(wait, may_settle, words, link):
    """One reason, in place of how long a change takes; a link to the emails or
    to pausing mail only for a reader who may do that."""
    html = panel(wait, may_settle=may_settle)
    assert re.findall(r"<span data-change-wait>(.*?)</span>", html) == [words]
    assert "Waiting to apply…" in html
    assert "Applying" not in html and USUAL not in html
    found = re.findall(r'<a href="/there">(.*?)</a>', html)
    assert found == ([link] if link else [])
    assert "data-live-pending" in html


# What an earlier change waits for, for a reader who may settle emails and one
# who may not, and the link for the first.
EARLIER_WAITS = [
    (MailWait(known=False), "", "", None),
    (
        MailWait(),
        "Emails it affects are still being sent. ",
        "Emails it affects are still being sent. ",
        None,
    ),
    (
        MailWait(1, "/there"),
        "An email it affects is marked Not sure it arrived. ",
        "An email it affects is marked Not sure it arrived. Ask an Administrator "
        "to settle it. ",
        "Open the email",
    ),
    (
        MailWait(3, "/there"),
        "Some emails it affects are marked Not sure it arrived. ",
        "Some emails it affects are marked Not sure it arrived. Ask an "
        "Administrator to settle them. ",
        "Open these emails",
    ),
]


@pytest.mark.parametrize("may_settle", [True, False])
@pytest.mark.parametrize(
    ("earlier", "named"), [(OWN, "you made"), (OTHERS, "Example, Pat made")]
)
@pytest.mark.parametrize(("wait", "reason", "asking", "link"), EARLIER_WAITS)
def test_a_later_change_names_the_earlier_one(
    wait, reason, asking, link, earlier, named, may_settle
):
    """Change status of a change behind another: which one, what it waits for,
    and what to do then. Only the reader's own is linked (#4103)."""
    html = panel(replace(wait, earlier=earlier), may_settle=may_settle)
    [said] = re.findall(r"<span data-change-wait>(.*?)</span>", html)
    assert plain(said) == (
        f"An earlier change, which {named} at 2026-12-28T15:42:00+00:00, is waiting "
        f"to be applied. {reason if may_settle else asking}{AGAIN}"
    )
    assert ('<a href="/first">An earlier change</a>' in said) == (earlier is OWN)
    assert '<time datetime="2026-12-28T15:42:00+00:00" data-local-instant>' in said
    assert re.findall(r'<a href="/there">(.*?)</a>', html) == (
        [link] if link and may_settle else []
    )
    assert "Waiting to apply…" in html and USUAL not in html


@pytest.mark.parametrize("may_settle", [True, False])
@pytest.mark.parametrize(("wait", "reason", "asking", "link"), EARLIER_WAITS)
def test_the_review_says_that_an_earlier_change_waits(
    wait, reason, asking, link, may_settle
):
    """Which change, what it waits for and the way out, before Apply. Every link
    opens a new tab, so what was typed stays (#4103)."""
    html = render_to_string(
        "stewardship/review-earlier-change.html",
        {"wait": replace(wait, earlier=OWN), "may_settle": may_settle},
    )
    first, second = (plain(part) for part in re.findall(r"<p>(.*?)</p>", html, re.S))
    said = (reason if may_settle else asking).strip()
    shown = f"{link} (new tab)" if link and may_settle else ""
    assert first == " ".join(
        part
        for part in (
            "An earlier change (new tab), which you made at "
            "2026-12-28T15:42:00+00:00, is still waiting to be applied.",
            said,
            shown,
        )
        if part
    )
    assert second == (
        "If you apply this one now, it fails once the earlier one is applied. Choose "
        "Cancel and copy what you entered. When the earlier change is finished, open "
        "the page again from the menu and make this change again."
    )
    links = re.findall(r"<a [^>]*>", html)
    assert all('target="_blank" rel="noopener"' in tag for tag in links)
    pausing = render_to_string(
        "stewardship/review-earlier-change.html",
        {"wait": MailWait(earlier=OWN, pausable=True), "may_settle": may_settle},
    )
    assert ("To have it applied sooner, pause mail" in plain(pausing)) == may_settle


@pytest.mark.parametrize(
    ("earlier", "named"), [(OWN, "you made"), (OTHERS, "Example, Pat made")]
)
def test_a_change_overtaken_names_the_one_applied_first(earlier, named):
    """Which change was applied first and what to do, for a live end date too;
    without one to name, the page keeps its usual words (#4103)."""
    end_date = "The campaign changed after this end date was reviewed."
    assert end_date in panel(state="failed", refusal=end_date)
    html = panel(state="failed", applied_instead=earlier, refusal=end_date)
    assert end_date not in html
    assert "Not applied" in html
    assert (
        f"An earlier change, which {named} at 2026-12-28T15:42:00+00:00, was applied "
        "first, so this one was not applied and changed nothing. To make it again, "
        "open the page from the menu. If the page where you made it is still open, "
        "copy what you typed there first."
    ) in plain(html)
    assert "The settings changed after you reviewed" in panel(state="failed")


def test_the_room_of_an_earlier_change_is_kept_only_behind_one():
    """An ordinary change shows no more empty lines than before (#4103)."""

    def room(**context):
        """The invisible copy's words."""
        receipt = SimpleNamespace(state="staged", request_id=UUID(int=4103))
        html = render_to_string(
            "stewardship/configuration-request-status.html",
            {"receipt": receipt, **context},
        )
        [found] = re.findall(r'<p class="reserve-ghost".*?</p>', html, re.S)
        return plain(found)

    assert room() == f"{SEVERAL} Open these emails"
    assert room(follows_another=True).endswith(f"{AGAIN} Open these emails")


# The reviews with a signed preview whose Apply is no settings change that the
# installer applies: emails sent, a file imported, go-live's steps, ParishSoft
# updated, and what the server does itself.
NO_CHANGE = {
    "delivery-bulk-review.html",
    "family-link-email-review.html",
    "go-live-confirm-review.html",
    "go-live-start-review.html",
    "go-live-stop-review.html",
    "past-campaigns-review.html",
    "production-cancel-review.html",
    "system-health-backup-review.html",
    "system-health-debug-allow-review.html",
    "system-health-debug-off-review.html",
    "update-parishsoft-review.html",
    "updates-review.html",
    "user-leader-emails.html",
}


def test_every_review_of_a_settings_change_says_so():
    """Each {% reviewapply %} with a signed preview takes change=True, or is
    listed with the ones that record no settings change (#4103)."""
    found = {True: set(), False: set()}
    for name, (_, nodes) in templates().items():
        for node in nodes:
            if isinstance(node, ReviewApplyNode):
                fields = "".join(getattr(part, "s", "") for part in node.nodelist)
                if "data-review-preview" in fields:
                    found["change" in node.arguments].add(Path(name).name)
    assert found[False] == NO_CHANGE
    assert len(found[True]) == 15 and not found[True] & NO_CHANGE


def test_a_new_key_and_send_to_the_rest_say_so_too():
    """They record a settings change without a {% reviewapply %}: every answer
    that is a key's confirmation, and the preview of Send to the rest, whose
    words name its own buttons (#4103)."""
    folder = Path(change_waits.__file__).parent / "templates/stewardship"
    keys = 0
    for path in folder.rglob("*.html"):
        text = re.sub(
            r"{% comment %}.*?{% endcomment %}", "", path.read_text(), flags=re.S
        )
        for answer in text.split("data-review-answer data-review-key")[1:]:
            keys += 1
            assert "{% earlierchange %}" in answer.split("{% elif kind")[0], path
    assert keys == 1
    rest = (folder / "mail-queue-rest.html").read_text()
    assert "{% earlierchange rest=True %}<p data-rest-final>" in rest
    html = render_to_string(
        "stewardship/review-earlier-change.html",
        {"wait": MailWait(earlier=OWN), "may_settle": True, "rest": True},
    )
    assert plain(html).endswith(
        "If you send it to the rest now, that fails once the earlier change is "
        "applied, and no email goes out. Choose Keep it stopped. When the earlier "
        "change is finished, choose Send to the rest again."
    )


@pytest.mark.parametrize(
    ("tag", "once"),
    [
        ('{% reviewapply id="a" change=True %}{% endreviewapply %}', 1),
        ('{% reviewapply id="a" %}{% endreviewapply %}', 0),
        ("{% earlierchange %}", 1),
        ("{% earlierchange rest=True %}", 1),
    ],
)
def test_a_page_drawn_with_its_request_has_the_notice(monkeypatch, tag, once):
    """As a view draws it: the reader is the request's, which the page keeps
    beside its variables, not among them (#4103)."""
    from django.template import RequestContext, Template
    from django.test import RequestFactory

    readers = []

    def waiting(reader_id):
        """A change that waits, for the reader asked about."""
        readers.append(reader_id)
        return MailWait(earlier=OWN)

    monkeypatch.setattr(change_waits, "waiting_change", waiting)
    request = RequestFactory().post("/")
    request.principal = Principal(UUID(int=1), frozenset({"administrator"}))
    page = Template("{% load stewardship %}" + tag)
    html = page.render(RequestContext(request, {}))
    assert html.count("data-review-earlier") == once == len(readers)
    assert readers == [UUID(int=1)] * once


def test_pk_admin_gets_the_reviews_notice():
    """``pk-admin post`` returns the review as its page draws it: the notice is
    in the document as a warning, beside the form that applies the change."""
    from parishkit.automation.extract import extract
    from parishkit.stewardship import admin_automation

    notice = render_to_string(
        "stewardship/review-earlier-change.html",
        {"wait": MailWait(1, "/there", earlier=OWN), "may_settle": True},
    )
    document = extract(
        f"<main>{notice}</main>",
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"url": href},
    )
    [found] = document["notices"]
    assert found["level"] == "warning"
    assert "which you made at 2026-12-28T15:42:00+00:00" in found["text"]
    assert "If you apply this one now, it fails once" in found["text"]


def test_the_waiting_time_is_the_dialogs():
    """A change counts as waiting once its own dialog says that it isn't applied
    yet, so the two never disagree (#4103)."""
    script = Path(change_waits.__file__).parent / "static/stewardship/ui-v1.js"
    [limit] = re.findall(
        r"const CONFIRM_WAIT_MS = (\d+);", script.read_text(encoding="utf-8")
    )
    assert int(limit) == change_waits.WAITING_SECONDS * 1000


@pytest.mark.parametrize(
    ("state", "failure"), [("applied", ""), ("failed", "invalid_candidate")]
)
def test_only_an_overtaken_change_looks_for_the_other(state, failure):
    """Any other outcome is answered without reading anything more."""
    status = SimpleNamespace(state=state, failure_code=failure)
    assert applied_instead(status, None) is None


def test_a_change_that_nothing_holds_keeps_the_usual_words():
    """No reason is guessed while the change is applied, nor kept after."""
    html = panel()
    assert "Applying your change…" in html and USUAL in html
    assert "data-change-wait" not in html
    applied = panel(state="applied")
    assert "data-change-wait" not in applied and "Applied" in applied


@pytest.mark.parametrize("state", ["applied", "failed", "cancelled"])
def test_a_finished_change_waits_for_nothing(state):
    """A settled change is answered without reading anything more."""
    assert mail_wait(SimpleNamespace(state=state), None) is None
    assert follows_another(SimpleNamespace(state=state)) is False


def test_the_content_review_names_both_reasons():
    """The review warns of the wait before the change is applied."""
    html = render_to_string(
        "stewardship/content-review.html",
        {"label": "Initial invitation", "affected": [{"id": "a", "label": "One"}]},
    )
    assert (
        "If an email of one is still being sent or marked Not sure it arrived, the "
        "change waits until it is sent or settled."
    ) in html


@pytest.mark.parametrize(
    ("may_settle", "words"),
    [
        (
            True,
            "If it changes an email that could go out before then, pause mail (new "
            "tab) first: otherwise that email goes out as it is now.",
        ),
        (
            False,
            "If it changes an email that could go out before then, ask an "
            "Administrator to pause mail first: otherwise that email goes out as it "
            "is now.",
        ),
    ],
)
def test_the_review_says_to_pause_mail_first(may_settle, words):
    """While live mail goes out, an email corrected behind another change can go out
    with its old text before the correction is made again (#4122)."""

    def review(outgoing):
        """The warning's words, with mail going out or not."""
        wait = MailWait(known=False, earlier=OWN, outgoing=outgoing)
        return plain(
            render_to_string(
                "stewardship/review-earlier-change.html",
                {"wait": wait, "may_settle": may_settle},
            )
        )

    assert review(True).endswith(f"make this change again. {words}")
    # One link to the pause, though pausing would also end the wait sooner.
    wait = MailWait(earlier=OWN, pausable=True, outgoing=True)
    html = render_to_string(
        "stewardship/review-earlier-change.html",
        {"wait": wait, "may_settle": may_settle},
    )
    assert "To have it applied sooner" not in plain(html)
    assert html.count("pause mail") == 1
    assert review(False).endswith("make this change again.")
