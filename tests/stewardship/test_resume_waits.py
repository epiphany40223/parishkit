"""What Resume waits for, in the page's words (#4111).

When it waits is read from PostgreSQL in ``test_resume_waits_postgresql.py``.
"""

import re
from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts import change_waits
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.change_waits import (
    EarlierChange,
    MailWait,
    changes_mail,
)
from parishkit.stewardship.accounts.configuration_installation import REFUSED_SECONDS

AT = datetime(2026, 12, 28, 15, 42, tzinfo=UTC)
MADE = (
    "A change to the campaign's emails, their dates or the sender's settings, which "
    "you made at TIME,"
)
WAITS = (
    f"{MADE} is waiting to be applied. If mail resumed now, it would go out without "
    "the change."
)
APPLIED = "Wait until Change status says Applied, then open this page again."


def plain(html):
    """The words of ``html`` as a reader sees them, each time as TIME."""
    html = re.sub(r"(?s)<time .*?</time>", "TIME", html)
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def page(**context):
    """Pause and resume mail while live mail is paused."""
    campaign = SimpleNamespace(
        active_configuration=None, delivery_paused=True, paused_at=AT, pause_reason=""
    )
    counts = dict.fromkeys(("queued", "held", "submitting", "unknown"), 0)
    values = {
        "campaign": campaign,
        "available": True,
        "resume_available": True,
        "inventory": counts,
        "next_due": {},
        "health": {"ready": True},
    }
    return render_to_string("stewardship/delivery-control.html", values | context)


def reason(html):
    """Why Preview resume is unavailable, in words."""
    [button] = re.findall(r"<button[^>]*>\s*Preview resume\s*</button>", html)
    assert 'aria-disabled="true"' in button
    assert 'aria-describedby="resume-unavailable-reason"' in button
    assert 'value="preview_resume"' not in html
    [found] = re.findall(
        r'(?s)<p class="mail-reason" id="resume-unavailable-reason">(.*?)</p>', html
    )
    return plain(found)


def change(wait):
    """The block that a waiting change makes."""
    block = {"kind": "change", "wait": wait, "alone": True}
    return block | ({} if wait.earlier.url else {"minute": True})


@pytest.mark.parametrize(
    ("wait", "words"),
    [
        (MailWait(known=False, earlier=EarlierChange(AT, url="/it")), APPLIED),
        (
            MailWait(known=False, earlier=EarlierChange(AT)),
            "Wait a minute, then open this page again.",
        ),
        # In Testing, where Resume waits for no email itself.
        (
            MailWait(1, "/email", earlier=EarlierChange(AT, url="/it")),
            "An email it affects is marked Not sure it arrived. Open the email. "
            f"{APPLIED}",
        ),
        (
            MailWait(2, "/emails", earlier=EarlierChange(AT, url="/it")),
            "Some emails it affects are marked Not sure it arrived. Open these "
            f"emails. {APPLIED}",
        ),
        (
            MailWait(earlier=EarlierChange(AT, url="/it")),
            f"Emails it affects are still being sent. {APPLIED}",
        ),
    ],
)
def test_the_page_says_which_change_waits_and_for_what(wait, words):
    """Before the button is pressed, and in the refusal, in the same words."""
    html = page(resume_blocks=[change(wait)], resume_refused=[change(wait)])
    assert reason(html) == f"{WAITS} {words}"
    [notice] = re.findall(r'(?s)data-mail-refused="resume">(.*?)</div></div>', html)
    assert plain(notice) == f"Mail was not resumed. {WAITS} {words}"
    for url in (wait.url, wait.earlier.url):
        assert html.count(f'<a href="{url}">') == (2 if url else 0)
    assert "data-resume-change" not in html


def test_the_reason_joins_a_missing_sender_check():
    """Both are said, so that the second is no surprise after the first."""
    wait = MailWait(known=False, earlier=EarlierChange(AT))
    html = page(resume_blocks=[change(wait)], health={"ready": False})
    assert reason(html) == (
        f"{WAITS} Wait a minute, then open this page again. Send a test email first: "
        "Resume is available once the mail service accepts it."
    )


MINUTE = "Wait a minute, then open this page again."
TEN = "This can take up to 10 minutes. Then open this page again."
FAILED = (
    "If it still says so, look for a failed report on Background work and choose "
    "Retry report work."
)


@pytest.mark.parametrize(
    ("kind", "one", "many"),
    [
        (
            "unknown",
            "1 email is marked Not sure it arrived. Settle it on Sent mail before you "
            "resume.",
            "1,234 emails are marked Not sure it arrived. Settle them on Sent mail "
            "before you resume.",
        ),
        (
            "submitting",
            f"1 email is still being handed to the mail service. {MINUTE}",
            f"1,234 emails are still being handed to the mail service. {MINUTE}",
        ),
        (
            "family",
            f"The email of 1 Family is still being prepared or sent. {MINUTE}",
            f"The emails of 1,234 Families are still being prepared or sent. {MINUTE}",
        ),
        (
            "digests",
            f"1 report is still being prepared. {TEN} {FAILED}",
            f"1,234 reports are still being prepared. {TEN} {FAILED}",
        ),
    ],
)
def test_each_known_refusal_is_said_before_the_button_is_pressed(kind, one, many):
    """With a count, and where to act: Sent mail's list of the emails to settle."""
    for count, words in ((1, one), (1234, many)):
        block = {"kind": kind, "count": count, "minute": kind in commands._PASSING}
        html = page(resume_blocks=[block])
        assert reason(html) == words
        again = f'<a href="{reverse("admin:delivery_control")}">open this page again'
        assert (again in html) == (kind != "unknown")
        failed = f"{reverse('admin:background')}?state=failed"
        assert (failed in html) == (kind == "digests")
        link = f"{reverse('admin:deliveries')}?state=needs_review&amp;mode=production"
        assert (link in html) == (kind == "unknown")


def test_the_page_says_to_wait_a_minute_once(monkeypatch):
    """After the last thing that ends by itself, however many there are."""
    wait = MailWait(known=False, earlier=EarlierChange(AT))
    monkeypatch.setattr(commands, "mail_change", lambda campaign, reader_id: wait)
    monkeypatch.setattr(commands, "_testing", lambda campaign: False)
    monkeypatch.setattr(commands, "waiting_emails", lambda reader_id: [])
    none = {"submitting": 0, "unknown": 0}
    plans = {"family": {"blocked": 2}, "digests": {"blocked": 1}}
    blocks, _ = commands._resume_blocks(None, none, "reader", plans)
    assert reason(page(resume_blocks=blocks)) == (
        f"{WAITS} The emails of 2 Families are still being prepared or sent. {MINUTE} "
        f"1 report is still being prepared. {TEN} {FAILED}"
    )
    blocks, _ = commands._resume_blocks(None, none | {"submitting": 1}, "reader", plans)
    assert reason(page(resume_blocks=blocks)) == (
        f"1 email is still being handed to the mail service. {WAITS} {MINUTE}"
    )


def test_an_email_that_holds_the_change_is_named_once():
    """Counted in its own sentence, it is not the change's reason again."""
    wait = MailWait(1, "/email", earlier=EarlierChange(AT, url="/it"))
    blocks = [{"kind": "unknown", "count": 1}, change(wait) | {"alone": False}]
    assert reason(page(resume_blocks=blocks)) == (
        "1 email is marked Not sure it arrived. Settle it on Sent mail before you "
        f"resume. {WAITS} {APPLIED}"
    )


@pytest.mark.parametrize("previewed", [False, True])
@pytest.mark.parametrize("url", ["/it", ""])
def test_an_overdue_change_warns_and_lets_mail_go(previewed, url):
    """It may never be applied: Resume stays offered, with the warning once, above
    the form or in the preview that is confirmed."""
    author = Actor("Example, Pat")
    wait = MailWait(known=False, overdue=True, earlier=EarlierChange(AT, author, url))
    preview = {
        "action": "resume",
        "reason": "Go",
        "selection": {"plan": "testing"},
        "inventory": {"held": 1},
    }
    html = page(resume_change=wait, **({"preview": preview} if previewed else {}))
    assert 'value="preview_resume"' in html
    [notice] = re.findall(r"(?s)data-resume-change>(.*?)</div></div>", html)
    until = "resume once Change status says Applied." if url else "resume once it is."
    assert plain(notice) == (
        "A change to the campaign's emails, their dates or the sender's settings, "
        "which Example, Pat made at TIME, has still not been applied. If you resume "
        "now, email goes out without it. To have it go out with the change, ask the "
        "server operator why it is not "
        f"applied, and {until}"
    )
    before, _, after = html.partition("Resume preview")
    assert "data-resume-change" in (after if previewed else before)


@pytest.mark.parametrize(
    ("section", "values", "changes"),
    [
        ("schedules", {"time": "09:00:00"}, True),
        ("schedules", None, True),
        ("content", {"kind": "email", "slot": "receipt"}, True),
        ("content", {"kind": "page", "slot": "welcome"}, False),
        ("campaigns", {"end_date": "2027-02-01"}, True),
        ("campaigns", {"timezone": "America/Chicago"}, True),
        ("campaigns", {"content_versions": {}}, False),
        ("login_rules", {"email": "a@example.org"}, False),
        ("integrations", {"settings": {"reply_to": "a@example.org"}}, True),
        ("integrations", {"settings": {"channel": "#mail"}}, False),
        ("integrations", {"credential_fingerprint": "x"}, False),
    ],
)
def test_which_changes_hold_mail(section, values, changes):
    """A change of a page, a user or the campaign's name never holds a resume."""
    item = {"operation": "update", "section": section, "id": "x"}
    if values is not None:
        item["values"] = values
    assert changes_mail([item]) is changes


@pytest.mark.parametrize("url", ["/it", ""])
@pytest.mark.parametrize("overdue", [False, True])
def test_clear_the_halt_names_the_change(overdue, url):
    """In its preview: what to wait for, or the warning once it is overdue."""
    wait = MailWait(known=False, overdue=overdue, earlier=EarlierChange(AT, url=url))
    html = render_to_string(
        "stewardship/system-health-halt-change.html", {"wait": wait}
    )
    if overdue:
        until = "Change status says Applied." if url else "it is."
        words = (
            f"Warning: {MADE} has still not been applied. If you clear the halt now, "
            "email goes out without it. To have it go out with the change, ask the "
            "server operator why it is not applied, and clear the halt once " + until
        )
    else:
        until = (
            "Change status says Applied"
            if url
            else "it is applied, usually within a minute"
        )
        words = (
            f"{MADE} is waiting to be applied. If the halt were cleared now, email "
            f"would go out without it. Wait until {until}, then confirm. Or pause mail "
            "first: you can then clear the halt, and the resume waits for the change."
        )
    assert plain(html) == words
    assert html.count('<a href="/it">') == bool(url)


def test_a_refused_change_fails_before_it_is_overdue():
    """The installer gives up a change that the database keeps refusing after
    ``REFUSED_SECONDS``, tried again within a minute: Change status then says so,
    and Resume never went ahead before."""
    assert change_waits.OVERDUE_SECONDS >= REFUSED_SECONDS + 2 * 60


HELD = "Mail is still paused, and your Confirm sent nothing. "
KEPT = "Your Confirm released and cancelled nothing. "
CHANGED = "The numbers changed after the preview"
ANSWERED = f"{CHANGED}, for example because a Family answered."
BELOW = " The page says below what has to be done first."
CLOSED = {"resume_available": False, "resolve_available": True}


@pytest.mark.parametrize(
    ("page", "action", "words"),
    [
        ({"resume_blocks": ["x"]}, "resume", HELD + ANSWERED + BELOW),
        ({"health": {"ready": False}}, "resume", HELD + ANSWERED + BELOW),
        # Go-live's catch-up is unfinished; then the campaign closed meanwhile.
        (
            {"resume_available": False, "resume_waits": True},
            "resume",
            HELD + ANSWERED + BELOW,
        ),
        (CLOSED, "resume", HELD + ANSWERED),
        # Before the start no Family answers; in Testing a send is the usual cause.
        (
            {"before_start": True},
            "resume",
            f"{HELD}{CHANGED}. Choose Preview resume again, then confirm soon.",
        ),
        (
            {"testing": True},
            "resume",
            f"{HELD}{CHANGED}, for example because a send is still preparing its "
            "emails. Wait until it has finished, then choose Preview resume again.",
        ),
        # Nothing can be resolved while an email is Not sure it arrived.
        (CLOSED, "resolve", f"{KEPT}{CHANGED}.{BELOW}"),
        # The end date moved: Resume is offered instead.
        ({}, "resolve", f"{KEPT}{CHANGED}."),
        ({"available": False}, "pause", "Nothing was changed."),
    ],
)
def test_a_refused_confirm_advises_only_what_is_possible_now(page, action, words):
    """The other answers are read from PostgreSQL in
    ``test_delivery_closed_postgresql.py`` (#4296)."""
    shown = {
        "campaign": SimpleNamespace(delivery_paused=True),
        "available": True,
        "testing": False,
        "before_start": False,
        "resume_available": True,
        "resume_waits": False,
        "resume_blocks": [],
        "health": {"ready": True},
        "resolve_available": False,
        "resolution": dict.fromkeys(("release", "cancel", "clear"), False),
        "reports_preparing": False,
    }
    assert commands.outdated_words(shown | page, action, True) == words


UNMADE = "Mail is still paused, and no preview was made. "


@pytest.mark.parametrize(
    ("page", "action", "words"),
    [
        ({}, "resume", "Choose Preview resume again."),
        ({"resume_blocks": ["x"]}, "resume", BELOW[1:]),
        ({"health": {"ready": False}}, "resume", BELOW[1:]),
        ({"resume_available": False, "resume_waits": True}, "resume", BELOW[1:]),
        (CLOSED, "resume", "The campaign has ended, so mail can't be resumed."),
        (CLOSED, "resolve", BELOW[1:]),
        ({}, "resolve", "The campaign is no longer closed."),
    ],
)
def test_a_refused_preview_never_speaks_of_a_confirm(page, action, words):
    """Nor of a preview that is out of date: none was made (#4372). The answers with
    held messages are read in ``test_delivery_closed_postgresql.py``."""
    shown = {
        "campaign": SimpleNamespace(delivery_paused=True),
        "available": True,
        "resume_available": True,
        "resume_waits": False,
        "resume_blocks": [],
        "health": {"ready": True},
        "resolve_available": False,
        "resolution": dict.fromkeys(("release", "cancel", "clear"), False),
        "reports_preparing": False,
    }
    said = commands.outdated_words(shown | page, action, False, previewing=True)
    assert said == UNMADE + words
    # Resumed again between the refusal and the drawing.
    shown["campaign"] = SimpleNamespace(delivery_paused=False)
    said = commands.outdated_words(shown, "pause", False, previewing=True)
    assert said == "Mail was not paused. Choose Preview pause again."
    # The words of the error page, when the page itself can't be drawn.
    refusal = commands.PreviewOutdated(previewing=True).refusal
    assert refusal.message == "Nothing was done: no preview could be made."
    assert refusal.title == "No preview could be made"


def test_the_preview_of_a_resume_says_to_confirm_soon():
    """While Families can answer: not before the start (#4296)."""
    said = "Confirm soon: each Family that answers changes these numbers"
    counts = {
        "family": dict.fromkeys(("selected", "coalesced", "skipped"), 0),
        "digests": dict.fromkeys(("selected", "slots"), 0),
    }
    for plan in ("family", "before_start"):
        preview = {
            "action": "resume",
            "reason": "Fixed",
            "selection": {"plan": plan} | counts,
            "inventory": {"held": 0},
        }
        assert (said in plain(page(preview=preview))) == (plan == "family")


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("previewed", [False, True])
def test_changes_that_were_not_applied_are_named(count, previewed):
    """Each by name, and once what to do; in the preview once there is one. Resume
    stays offered: they will never be applied (#4122)."""
    lost = [EarlierChange(AT, url="/it"), EarlierChange(AT, Actor("Example, Pat"))]
    preview = {
        "action": "resume",
        "reason": "Fixed",
        "selection": {"plan": "before_start"},
        "inventory": {"held": 0},
    }
    html = page(
        lost_changes=lost[:count], **({"preview": preview} if previewed else {})
    )
    [notice] = re.findall(r"(?s)data-resume-lost>(.*?)</div></div>", html)
    own = f"{MADE} was not applied. Change status says why."
    other = MADE.replace("you made", "Example, Pat made") + " was not applied."
    needed = "If it is" if count == 1 else "If one is"
    assert plain(notice) == " ".join(
        [own, other][:count]
        + [
            f"{needed} still needed, make it again first: otherwise email goes out "
            "without it."
        ]
    )
    assert 'value="preview_resume"' in html
    assert "data-resume-lost" not in page(lost_changes=[])


@pytest.mark.parametrize(
    ("wait", "words"),
    [
        (MailWait(known=False, earlier=EarlierChange(AT, url="/it")), APPLIED),
        (
            MailWait(known=False, earlier=EarlierChange(AT)),
            "Wait until it is applied, then open this page again.",
        ),
        (
            MailWait(1, "/email", earlier=EarlierChange(AT, url="/it")),
            "An email it affects is marked Not sure it arrived. Open the email. "
            f"{APPLIED}",
        ),
    ],
)
def test_a_release_says_which_change_it_waits_for(wait, words):
    """Release is left out, with the reason, in the form or in its place; Cancel
    stays. The refusal of one sent anyway says the same (#4122)."""
    held = {"queued": 0, "held": 3, "submitting": 0, "unknown": 0, "stranded": 0}
    blocks = [{"kind": "change", "wait": wait, "alone": True, "release": True}]
    said = f"{MADE} is waiting to be applied. Email sent now would go out without it."
    for unsure in (0, 1):
        types = {"receipt": held | {"unknown": unsure}}
        choices = commands.resolution_choices(
            held | {"types": types}, {"ready": True}, waits=True
        )
        assert not choices["release"] and bool(choices["cancel"]) is not bool(unsure)
        html = page(
            resume_available=False,
            resolve_available=True,
            release_change=wait,
            resolution=choices,
            resume_refused=blocks,
        )
        assert '<option value="release">' not in html
        [notice] = re.findall(r'(?s)data-mail-refused="resume">(.*?)</div></div>', html)
        assert plain(notice) == f"Nothing was released. {said} {words}"
        assert plain(html).count(f"{said} {words}") == 2


@pytest.mark.parametrize("kind", ["family_preparation_retry_key", "digest_retry_key"])
def test_a_retry_that_prepares_email_waits_or_warns(kind):
    """On the failed task's page (#4129): unavailable with the reason, or, once the
    change is overdue, a warning and a form that names the change."""
    key, change = UUID(int=2), UUID(int=3)
    wait = MailWait(
        known=False,
        earlier=EarlierChange(AT, url="/it"),
        request_id=change,
    )

    def panel(wait, **context):
        """The task page's retry panel."""
        return render_to_string(
            "stewardship/background-task.html",
            {
                "task": {"id": UUID(int=1), "state": "failed", "progress": {}},
                "work": {},
                "digest_retry_route": "admin:retry_report_email",
                "retry_change": wait,
                kind: key,
            }
            | context,
        )

    sent = "Email sent now would go out without it."
    html = panel(wait)
    assert f"{sent} Wait until Change status says Applied" in plain(html)
    assert 'aria-describedby="reason-retry"' in html and str(key) not in html

    html = panel(replace(wait, overdue=True))
    assert "has still not been applied. Email sent now goes out" in plain(html)
    assert f'name="despite" value="{change}"' in html and str(key) in html
    # Never beside words that say the opposite.
    assert "does not send any email right away" not in plain(html)

    html = panel(None)
    assert str(key) in html and "despite" not in html
    if kind == "digest_retry_key":
        # A Send now whose recipient was removed never goes, nor is it warned of.
        for late in (None, replace(wait, overdue=True)):
            html = panel(late, retry_removed="A recipient was removed.")
            assert "A recipient was removed." in plain(html)
            assert 'aria-describedby="reason-retry"' in html
            assert str(key) not in html and "Email sent now goes out" not in html
    else:
        assert "does not send any email right away" in plain(html)


@pytest.mark.parametrize("emails", [1, 2])
def test_a_report_that_waits_for_an_earlier_email_says_so(emails):
    """In both places of the page (#4132), with where to settle it; no failed report
    is looked for, since there is none."""
    waits = [{"id": UUID(int=number)} for number in range(1, emails + 1)]
    block = {"kind": "digests", "count": 1, "waits": waits}
    impact = dict.fromkeys(("selected", "slots", "unmaterialized", "prepared"), 1)
    html = page(
        resume_blocks=[block],
        report_block=block,
        digest_recovery=impact | {"blocked": 1},
    )
    words = reason(html)
    after = "After that it can take up to 10 minutes. Then open this page again."
    if emails == 1:
        assert words == (
            "1 report is still being prepared. A report waits until an earlier email "
            "is settled. Open that email and say whether it reached its recipient. "
            f"{after}"
        )
        link = reverse("admin:delivery", args=[waits[0]["id"]])
    else:
        assert words == (
            "1 report is still being prepared. A report waits until earlier emails "
            "are settled. Sent mail lists them under “A report email is waiting”: "
            f"open each and say whether it reached its recipient. {after}"
        )
        link = reverse("admin:deliveries")
    assert html.count(f'<a href="{link}">') >= 2
    assert plain(html).count(words) == 2
    # Held by an unsure email, the reports are explained beside the button.
    html = page(
        resume_blocks=[{"kind": "unknown", "count": 1}],
        digest_recovery=impact | {"blocked": 1},
    )
    beside = "The reason beside Preview resume says what they wait for."
    assert beside in plain(html)
    assert "still being prepared" not in plain(html)
    # A closed campaign's page has no Preview resume to point at.
    html = page(
        resume_available=False,
        resolve_available=True,
        digest_recovery=impact | {"blocked": 1},
    )
    assert "Preview resume" not in plain(html)
    assert "Wait for preparation to finish, and resolve uncertain" in plain(html)
