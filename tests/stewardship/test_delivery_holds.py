"""Sent mail's sending limit note, without a database (#382 M3a)."""

from datetime import UTC, datetime, timedelta

from django.template.loader import render_to_string

from parishkit.stewardship.jobs.delivery_reads import _long_retry
from parishkit.stewardship.jobs.family_mail_dispatch import (
    LIMIT_RETRY_SECONDS,
    RECIPIENT_RETRY_SECONDS,
    retry_delay,
)

NOW = datetime(2026, 10, 9, 15, 0, tzinfo=UTC)


def note(on_queue=False, paused=False, **holds):
    """Render the note for ``holds`` (None draws nothing)."""
    values = dict(
        halted=False,
        outage=False,
        outage_until=None,
        daily_limit=False,
        gmail_held=False,
        gmail_until=None,
        throttled=0,
        throttled_due=None,
    )
    return render_to_string(
        "stewardship/delivery-holds.html",
        {
            "holds": values | holds if holds else None,
            "on_queue": on_queue,
            "paused": paused,
        },
    )


def test_a_long_retry_is_longer_than_any_ordinary_one():
    """Only a limit or throttle backoff waits longer than the threshold."""
    threshold = _long_retry().total_seconds()
    assert all(retry_delay(attempt) < threshold for attempt in range(1, 20))
    assert all(seconds > threshold for seconds in RECIPIENT_RETRY_SECONDS)
    assert all(seconds > threshold for seconds in LIMIT_RETRY_SECONDS.values())


def test_no_note_while_nothing_is_held():
    """The ordinary page has no note at all."""
    assert "delivery-holds" not in note()


def test_the_note_names_each_hold_and_links_system_health():
    """Each reason in plain words; times are localized in the browser."""
    until = NOW + timedelta(minutes=40)
    due = NOW + timedelta(minutes=15)
    html = note(
        daily_limit=True,
        gmail_held=True,
        gmail_until=until,
        throttled=3,
        throttled_due=due,
    )
    assert "daily limit for Family email" in html
    assert "Gmail's own sending limit" in html
    assert f'<time datetime="{until.isoformat()}" data-local-instant>' in html
    assert "3 Family emails are waiting longer than usual to retry" in html
    assert "refuses them for now" in html and "shows as Failed" in html
    assert f'<time datetime="{due.isoformat()}" data-local-instant>' in html
    assert 'href="/admin/system/health/"' in html
    # Beside each limit, never of the emails that a policy may refuse.
    assert html.count("No action is needed") == 2
    # Internal state names never reach the words.
    assert "gmail_held" not in html and "daily_limit" not in html


def test_a_stopped_sender_is_named_with_the_words_its_emails_have():
    """A halt needs a person, so it is a warning with its icon and word; a pause
    after an outage ends by itself (#3734)."""
    html = note(halted=True)
    assert "mail sender is halted: a fault that waiting cannot fix stopped" in html
    assert "Warning:" in html and "#i-warning" in html
    assert 'See what to do on <a href="/admin/system/health/">System health</a>' in html
    until = NOW + timedelta(minutes=5)
    html = note(outage=True, outage_until=until)
    assert "Sending is paused after a mail outage. It is tried again by itself at" in (
        html
    )
    assert f'<time datetime="{until.isoformat()}" data-local-instant>' in html
    assert "It is tried again by itself.</li>" in note(outage=True)
    for other in (html, note(daily_limit=True)):
        assert "Warning:" not in other and "halted" not in other


def test_a_send_that_a_policy_may_refuse_is_never_said_to_need_nothing():
    """What is stored can't tell a policy from a limit (#3747), so the note says
    what is true for both: until about when it tries, and where to look."""
    for on_queue in (False, True):
        html = note(on_queue=on_queue, throttled=1000)
        assert "No action is needed" not in html
        assert "until about 17 hours after its first try, or after it" in html
        assert "or after it was last sent again, and then shows as Failed" in html
        assert "which addresses were refused" in html
        assert "text or the sender" in html
        assert "sending limit" not in html and "slow down" not in html
        assert "No action is needed" in note(on_queue=on_queue, daily_limit=True)
        assert "No action is needed" in note(on_queue=on_queue, gmail_held=True)


def test_one_throttled_email_and_a_hold_without_a_time():
    """Singular wording; a Gmail hold with no reported end names no time."""
    html = note(gmail_held=True, throttled=1)
    assert "1 Family email is waiting longer than usual" in html
    assert "<time" not in html
    assert "daily limit for Family email" not in html


def test_the_mail_queue_names_its_own_columns():
    """On the Mail queue the note points at Queued and Waiting to retry (#1562)."""
    html = note(on_queue=True, throttled=2)
    assert "counted below as Queued or Waiting to retry" in html
    assert "show below as Still sending" not in html
    assert "show below as Still sending" in note(throttled=2)


def test_the_mail_queue_names_paused_while_mail_is_paused():
    """A pause moves waiting emails to the Paused tile, so the note names it, and
    only then; Sent mail's words stay (#4111)."""
    html = note(on_queue=True, paused=True, throttled=2)
    assert "counted below as Paused, Queued or Waiting to retry." in html
    assert "Paused" not in note(on_queue=True, throttled=2)
    assert "show below as Still sending" in note(paused=True, throttled=2)
