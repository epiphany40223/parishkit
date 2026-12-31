"""Family send progress arithmetic and the Mail queue's live region, without a database.

The counts come from ``read_send`` and ``read_queue`` (tested against
PostgreSQL); here the rate, finish estimate and percentage are checked for
empty, starting, running, stalled, paused and finished sends, and the Mail
queue's status template (#1562, with the Family send panel of #413) for
what it shows, when it keeps polling and what screen readers hear.
"""

import math
import re
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.automation.extract import extract
from parishkit.stewardship.accounts import family_send_stop_commands as stops
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.admin_automation import MARKUP
from parishkit.stewardship.campaigns import family_send_stop
from parishkit.stewardship.jobs import send_reads
from parishkit.stewardship.jobs.delivery_metadata import LISTED_PURPOSES, other_mode
from parishkit.stewardship.jobs.mail_queue import (
    QUEUE_PURPOSES,
    KindCounts,
    QueueCounts,
    _column,
)
from parishkit.stewardship.jobs.mail_queue_views import (
    GIVE_UP_MILLISECONDS,
    POLL_MILLISECONDS,
    SESSION_ENDED,
    _announcement,
    _guard_refusal,
    _tiles,
)
from parishkit.stewardship.jobs.send_progress import (
    RATE_WINDOW,
    SendCounts,
    mail_preparation,
    progress,
)
from parishkit.stewardship.storage import StaleRecordError

NOW = datetime(2026, 10, 3, 14, tzinfo=UTC)


def counts(**values):
    """A send observed at NOW; every count defaults to zero."""
    base = dict(
        kind="initial",
        sent=0,
        failed=0,
        uncertain=0,
        prepare_failed=0,
        remaining=0,
        waiting=0,
        unreachable=0,
        not_needed=0,
        started_at=NOW - timedelta(minutes=10),
        last_settled_at=None,
        recent=0,
        since=NOW - RATE_WINDOW,
        now=NOW,
    )
    return SendCounts(**(base | values))


def test_a_running_send_rates_the_recent_window_and_estimates_its_finish():
    """500 settled in the last 5 minutes is 100 a minute; 600 left is 6 minutes."""
    sent = progress(
        counts(sent=480, failed=10, uncertain=10, remaining=600, recent=500)
    )
    assert (sent.total, sent.done, sent.percent, sent.active) == (1100, 500, 45, True)
    assert sent.rate == Decimal("100.0")
    assert sent.minutes_left == 6
    assert sent.finish_at == NOW + timedelta(minutes=6)
    assert sent.finished_at is None


def test_a_send_left_with_a_stuck_email_is_finished_but_may_be_stopped():
    """An email that failed before it was sent (#3734) is Failed, so nothing
    is in progress, and Sent mail lists it; a stop still cancels it."""
    stuck = counts(sent=3, failed=1, stuck=1)
    assert (progress(stuck).active, stuck.outbox_failed) == (False, 1)
    assert stuck.unsettled and stuck.stoppable
    settled = counts(sent=3, failed=1)
    assert not settled.unsettled and not settled.stoppable
    stopped = counts(sent=3, failed=1, stuck=1, stopped_at=NOW)
    assert stopped.unsettled and not stopped.stoppable


def test_a_send_left_with_a_failed_preparation_may_be_stopped():
    """An email that could not be prepared (#3917) was never made, so nothing
    is in progress and Sent mail can't list it; a stop skips its Family."""
    failed = counts(sent=3, failed=2, prepare_failed=2)
    assert (progress(failed).active, failed.outbox_failed) == (False, 0)
    assert failed.unsettled and failed.stoppable
    stopped = counts(failed=2, prepare_failed=2, stopped_at=NOW)
    assert stopped.unsettled and not stopped.stoppable


def test_a_send_left_with_tries_at_a_second_address_may_be_stopped():
    """Every email is sent, so the send is over and still the last one; while
    an address that refused its email for now is tried again, the panel says
    so beside Stop this send (#4139)."""
    trying = counts(sent=3, retrying=1)
    assert not progress(trying).active and not trying.unsettled and trying.stoppable
    html = render(progress(trying))
    said = "1 email is still being tried at an address that refused it for now."
    assert f"{said} To end that, choose Stop this send." in words(html)
    assert "Last send:" in html and "data-send-unsent" not in html
    several = words(render(progress(counts(sent=3, retrying=2))))
    assert "2 emails are still being tried at addresses that refused them" in several
    assert 'value="stop_preview"' in offer_region(progress(trying))
    # Once the campaign has closed they aren't tried again (#4439).
    for number, said in (
        (1, "1 email isn't tried again at the address that refused it for now"),
        (2, "2 emails aren't tried again at the addresses that refused them for now"),
    ):
        over = counts(sent=3, retrying=number, retries_ended=True)
        assert over.stoppable
        shown = words(render(progress(over)))
        assert f"{said}, because the campaign has closed." in shown
        assert "still being tried" not in shown and "To end that" not in shown
    # Beside emails that failed before they were sent, which a stop would
    # cancel, the panel doesn't recommend one.
    html = render(progress(counts(sent=3, stuck=2, failed=2, retrying=1)))
    assert "data-send-unsent" in html and "data-send-retrying" not in html
    # Stopped, or with no such try left, neither is drawn.
    for over in (counts(sent=3, retrying=1, stopped_at=NOW), counts(sent=3)):
        assert not over.stoppable
        html = render(progress(over), stopped_by=Actor("Somebody", "a@example.org"))
        assert "data-send-retrying" not in html
        assert "stop_preview" not in offer_region(progress(over))


STUCK_LINK = "?state=stuck&amp;mode=production"
PREPARE_LINK = "?state=failed&amp;task_type=family_mail_prepare"


@pytest.mark.parametrize(
    ("values", "words", "links"),
    [
        ({"failed": 834, "prepare_failed": 834}, "834 emails", (False, True)),
        ({"sent": 833, "failed": 1, "prepare_failed": 1}, "1 email", (False, True)),
        ({"sent": 830, "failed": 4, "stuck": 2}, "2 emails", (True, False)),
        ({"failed": 3, "stuck": 1, "prepare_failed": 1}, "2 emails", (True, True)),
        ({"sent": 834}, None, (False, False)),
        # Refused by the mail service: a stop has nothing to settle.
        ({"sent": 830, "failed": 4}, None, (False, False)),
        ({"failed": 4, "prepare_failed": 4, "stopped_at": NOW}, None, (False, False)),
    ],
)
def test_a_send_that_is_over_says_what_to_do_about_its_unsent_emails(
    values, words, links
):
    """Beside Stop this send, a send that is over says how many emails failed
    before they were sent, what to do, and where they are (#3917)."""
    extra = {}
    if "stopped_at" in values:
        extra["stopped_by"] = Actor("Administrator, IT", "itadmin@example.org")
    html = render(progress(counts(last_settled_at=NOW, **values)), **extra)
    assert ("data-send-unsent" in html) is (words is not None)
    if words:
        assert f"{words} failed before" in html
        many = "if there are many, choose Stop this send, then Send to the rest"
        assert (many in html) is links[1]
        assert ("select them and choose Try again now" in html) is links[0]
        assert "applying the corrected text sends it." in html
    # A later send may have finished, so one with such emails isn't "last".
    assert ("Last send:" in html) is (words is None)
    assert (STUCK_LINK in html, PREPARE_LINK in html) == links
    every = "Every Family email and its state is listed on"
    assert (every in html) is not bool(values.get("prepare_failed"))


def test_a_young_send_is_measured_from_its_own_start():
    """Two minutes in, 60 settled is 30 a minute, not 12 over five minutes."""
    sent = progress(
        counts(
            sent=60,
            remaining=1040,
            recent=60,
            started_at=NOW - timedelta(minutes=2),
        )
    )
    assert sent.rate == Decimal("30.0")
    assert sent.minutes_left == 35  # 1040 / 30 = 34.7, rounded up


@pytest.mark.parametrize(
    ("started", "recent"),
    [
        (NOW - timedelta(seconds=10), 5),  # too short a sample
        (None, 0),  # nothing prepared yet
    ],
)
def test_no_rate_or_estimate_without_enough_to_measure(started, recent):
    """A rate over a few seconds, or before anything started, would mislead."""
    sent = progress(counts(remaining=1100, recent=recent, started_at=started))
    assert sent.rate is None and sent.finish_at is None and sent.minutes_left is None
    assert sent.percent == 0 and sent.active


def test_a_stalled_send_shows_a_zero_rate_and_no_estimate():
    """Nothing settled for five minutes: rate 0, and no division by zero."""
    sent = progress(counts(sent=100, remaining=1000, recent=0))
    assert sent.rate == Decimal("0.0") and sent.stalled
    assert sent.finish_at is None


def test_a_paused_send_keeps_its_rate_but_gives_no_finish_estimate():
    """Paused emails wait for resume, so no rate can predict when they finish.

    The pause control decides, not held messages: workers hold each message
    only when they reach it, so just after a pause none may be held yet.
    """
    sent = progress(counts(sent=100, remaining=1000, recent=100), paused=True)
    assert sent.paused and sent.rate == Decimal("20.0")
    assert sent.finish_at is None and sent.minutes_left is None
    # A finished send is not "paused": nothing is waiting for the resume.
    assert not progress(counts(sent=100), paused=True).paused


def test_held_reminders_and_unemailed_families_stay_out_of_the_total():
    """A reminder held behind a failed invitation must not keep the send open."""
    sent = progress(
        counts(
            kind="reminder",
            sent=90,
            waiting=6,
            unreachable=3,
            not_needed=40,
            started_at=NOW - timedelta(minutes=10),
            last_settled_at=NOW - timedelta(minutes=2),
        )
    )
    assert (sent.total, sent.percent, sent.active) == (90, 100, False)
    assert sent.finished_at == NOW - timedelta(minutes=2)


def test_a_finished_send_reports_its_end_and_average_rate():
    """1,100 settled over 22 minutes is 50 a minute; nothing is estimated."""
    sent = progress(
        counts(
            sent=1095,
            failed=2,
            uncertain=3,
            not_needed=7,
            started_at=NOW - timedelta(minutes=30),
            last_settled_at=NOW - timedelta(minutes=8),
        )
    )
    assert (sent.total, sent.percent, sent.active) == (1100, 100, False)
    assert sent.rate == Decimal("50.0")
    assert sent.finished_at == NOW - timedelta(minutes=8)
    assert sent.finish_at is None


def test_an_empty_send_is_finished_without_a_rate():
    """Every Family already responded: nothing to send, nothing to divide."""
    sent = progress(counts(not_needed=40))
    assert (sent.total, sent.percent, sent.active) == (0, 100, False)
    assert sent.rate is None and sent.finished_at is None


def test_the_percentage_reaches_100_only_when_nothing_remains():
    """1,099 of 1,100 is 99%, so the bar never claims done too early."""
    assert progress(counts(sent=1099, remaining=1)).percent == 99


def test_announcements_change_only_by_quarter_and_at_the_end():
    """Screen readers hear a few milestones, not every poll's counts."""
    words = [
        _announcement(progress(counts(sent=done, remaining=100 - done)))
        for done in (0, 10, 24, 25, 49, 50, 99)
    ]
    assert len(set(words)) == 4
    assert words[0] == words[1] == words[2]
    assert "25%" in words[3] and "50%" in words[5] and "75%" in words[6]
    assert (
        _announcement(progress(counts(sent=100)))
        == "No Family email send is in progress."
    )
    paused = progress(counts(sent=10, remaining=90), paused=True)
    assert _announcement(paused) == "Family email send paused."
    assert _announcement(None) == ""


def queue(mode="production", other=0, **kinds):
    """A Mail queue: ``kinds`` maps a purpose to its four counts."""
    return QueueCounts(
        mode=mode,
        kinds=tuple(
            KindCounts(purpose, *kinds.get(purpose, ())) for purpose in QUEUE_PURPOSES
        ),
        other_mode_queued=other,
    )


def render(send, *, upcoming=False, queued=None, **extra):
    """Render the Mail queue's status region as the page or the fragment would.

    As the view does, the region keeps polling whenever the system is
    available, campaign or not.
    """
    queued = queued or queue()
    paused = bool(send and send.paused)
    return render_to_string(
        "stewardship/mail-queue-status.html",
        {
            "campaign": object(),
            "testing": False,
            "paused": paused,
            "queue": queued,
            "tiles": _tiles(queued, paused),
            "other_mode": other_mode(queued.mode),
            "send": send,
            "upcoming": upcoming,
            "follow": True,
            "announcement": _announcement(send),
            "poll_interval": POLL_MILLISECONDS,
            "give_up": GIVE_UP_MILLISECONDS,
        }
        | extra,
    )


def region(html):
    """The opening tag of the Mail queue's updated region."""
    return re.search(r'<section[^>]*data-live-status="mail-queue"[^>]*>', html)[0]


def test_a_running_send_polls_with_a_labelled_progress_bar():
    """The region keeps polling at a fixed pace; its bar has a visible label."""
    html = render(
        progress(counts(sent=480, failed=10, uncertain=10, remaining=600, recent=500))
    )
    tag = region(html)
    assert "data-live-pending" in tag
    assert f'data-live-interval="{POLL_MILLISECONDS}"' in tag
    # Three hours without new counts, renewed by each change, before the
    # pace slows; the page has no Refresh link to name (#1586).
    assert 'data-live-give-up="10800000"' in tag
    assert "data-live-refresh-label" not in tag
    assert 'data-live-announce="Family email send in progress, 25% done."' in tag
    # The counts change every poll, so the region itself is not aria-live.
    assert "aria-live" not in tag and 'role="status"' not in tag
    assert (
        '<progress value="500" max="1100" aria-labelledby="send-progress-label">'
        in (html)
    )
    assert 'id="send-progress-label">500 of 1,100 emails finished (45%)' in html
    for text in ("Sent", "Remaining", "Failed", "Not sure it arrived"):
        assert f"<dt>{text}</dt>" in html
    assert "100.0 emails per minute" in html
    assert "about 6 minutes" in html
    # Each kind links to its own filtered list.
    # In the mode the counts read, so Sent mail lists those emails (#1576).
    assert (
        'href="/admin/mail/sent/?state=delivery_unknown&amp;mode=production">'
        "Review emails that may" in html
    )
    assert (
        'href="/admin/mail/sent/?state=permanent_failure&amp;mode=production">'
        "Review failed" in html
    )
    assert "failed before they were prepared" not in html
    assert "<script" not in html


def test_a_finished_send_is_one_line_with_no_bar_and_the_page_keeps_checking():
    """Moment in time: no send in progress, a summary line, Sent mail."""
    html = render(
        progress(
            counts(
                sent=1090,
                failed=4,
                uncertain=1,
                unreachable=3,
                not_needed=7,
                started_at=NOW - timedelta(minutes=30),
                last_settled_at=NOW - timedelta(minutes=8),
            )
        )
    )
    assert "No Family email send is in progress right now" in html
    assert "Last send: Invitation email, finished <time" in html
    assert "1,090 sent, 4 failed, 1 not sure it arrived, 10 not sent." in html
    assert 'href="/admin/mail/sent/">Sent mail</a>' in html
    assert "<progress" not in html and "emails finished" not in html
    # Still checking, so the next send appears by itself.
    assert "data-live-pending" in region(html)


def test_a_paused_send_says_so_instead_of_estimating():
    """A pause stops the send; the page says so, in words true in Testing
    and Production alike (#2558), and estimates nothing."""
    send = progress(counts(sent=100, remaining=1000, recent=100), paused=True)
    for testing in (False, True):
        html = render(send, testing=testing)
        assert (
            "<strong>Paused.</strong> Mail is paused. The remaining emails wait "
            "until it resumes." in html
        )
        # The panel's own words (the Paused tile has its own, #2555).
        panel = html.split('id="send-progress"')[1].split("</section>")[0]
        assert "Live delivery" not in panel
        assert "Not while mail is paused" in html
        assert "Sending Family emails" not in html
        assert "data-live-pending" in region(html)


def test_a_stalled_send_says_nothing_finished_recently():
    """Not "0.0 emails per minute" and an unexplained missing estimate."""
    html = render(progress(counts(sent=100, remaining=1000, recent=0)))
    assert "No emails finished in the last 5 minutes" in html
    assert "Not while no emails are finishing" in html
    assert "emails per minute" not in html


def test_a_cancelled_send_is_not_in_progress():
    """Every remaining email cancelled (the schedule moved): over, no bar."""
    sent = progress(counts(sent=65, not_needed=110, last_settled_at=NOW))
    assert (sent.total, sent.active) == (65, False)
    html = render(sent)
    assert "No Family email send is in progress right now" in html
    assert "65 sent, 0 failed, 0 not sure it arrived, 110 not sent." in html
    assert "<progress" not in html


def test_reminder_buckets_and_preparation_failures_are_named():
    """Held reminders, unreachable Families and early failures each show."""
    html = render(
        progress(
            counts(
                kind="reminder",
                sent=50,
                failed=2,
                prepare_failed=2,
                waiting=3,
                unreachable=4,
                not_needed=5,
                remaining=1,
                last_settled_at=NOW,
            )
        )
    )
    assert "Reminder email" in html
    held = "Held: earlier email not sent yet, failed, stopped or not sure it arrived"
    assert f"<dt>{held}</dt><dd>3</dd>" in html
    # Examples only: it doesn't count the Families without an address, except
    # after a late go-live, so 0 must not read as "all have one" (#4332).
    unreachable = (
        "Couldn't be emailed (for example, addresses refused or lost, "
        "or no longer in this campaign)"
    )
    assert f"<dt>{unreachable}</dt><dd>4</dd>" in html
    assert "<dd>5</dd>" in html
    assert "Not needed (already responded or replaced)" in html
    # Held reminders point at the emails that hold them.
    assert "state=delivery_unknown" in html and "state=permanent_failure" in html
    assert "task_type=family_mail_prepare" in html


@pytest.mark.parametrize(
    ("campaign", "upcoming", "text"),
    [
        (
            None,
            False,
            "There is no current campaign, so no Family email is being sent.",
        ),
        (object(), False, "No Family email send is in progress right now"),
        (object(), True, "Waiting for the next emails to be scheduled"),
    ],
)
def test_before_the_first_send_the_page_keeps_checking(campaign, upcoming, text):
    """A page opened before the first email switches to it by itself.

    With no campaign it still checks: notices and Ministry leader emails
    are queued without one (#1562).
    """
    html = render(None, campaign=campaign, upcoming=upcoming)
    assert text in html
    assert "data-live-pending" in region(html)
    assert "<progress" not in html and "Last send" not in html


def test_a_finished_send_keeps_checking_when_the_next_one_is_due():
    """The invitation is done and a reminder is due within the hour."""
    html = render(progress(counts(sent=10, last_settled_at=NOW)), upcoming=True)
    assert "No Family email send is in progress right now" in html
    assert "Waiting for the next emails to be scheduled" in html
    assert "Last send: Invitation email" in html
    assert "data-live-pending" in region(html)


def test_a_held_send_says_held_instead_of_sending():
    """Planning held: the owed emails still count, but nothing claims to send."""
    sent = progress(counts(sent=10, remaining=90, unplanned=90, held=True))
    assert sent.active
    html = render(sent)
    assert "<strong>Held.</strong>" in html
    assert "Sending Family emails" not in html
    assert _announcement(sent) == "Family email send held."


def test_families_not_yet_planned_count_in_the_total_from_the_start():
    """12 sent of 1,103 Families is 1%, not 12 of the 24 planned so far (50%).

    ``read_send`` adds the Families planning has not reached to remaining
    (and to not prepared); the percentage and estimate use the whole send.
    """
    sent = progress(
        counts(sent=12, remaining=1091, unprepared=1079, unplanned=1079, recent=12)
    )
    assert (sent.total, sent.done, sent.percent, sent.active) == (1103, 12, 1, True)
    assert sent.minutes_left == math.ceil(1091 / sent.rate)
    html = render(sent)
    assert "12 of 1,103 emails finished (1%)" in html
    assert '<progress value="12" max="1103"' in html
    assert "<dd>1,091 (of these, 1,079 not prepared yet)</dd>" in html


def test_an_unknown_total_shows_counts_without_a_percentage():
    """While the Family list is refreshed, no share of a partial total is shown."""
    sent = progress(
        counts(sent=12, remaining=12, unprepared=0, unplanned=None, recent=12)
    )
    assert (sent.total, sent.percent, sent.active) == (None, None, True)
    # A rate can still be measured, but there is nothing to estimate from.
    assert sent.rate is not None and sent.finish_at is sent.minutes_left is None
    assert _announcement(sent) == (
        "Family email send in progress; the total is not known yet."
    )
    html = render(sent)
    assert "12 emails finished so far." in html
    assert "The full total is not known yet" in html
    assert "%" not in html.split('id="send-progress-label">')[1].split("</p>")[0]
    # An indeterminate bar: no value, so no share is claimed.
    assert '<progress aria-labelledby="send-progress-label">' in html
    assert "<dt>Total</dt><dd>Not known yet</dd>" in html
    assert "<dd>12 so far</dd>" in html
    assert "Not until the full total is known" in html
    assert "data-live-pending" in region(html)
    # Even with nothing planned left, the send is not finished while unknown.
    assert progress(counts(sent=12, unplanned=None)).active


def test_reminder_workgroup_skips_are_not_sent_and_not_remaining():
    """Reminders the Reminder WorkGroup skipped (#861) count as not sent."""
    observed = counts(kind="reminder", sent=3, workgroup=2, not_needed=1)
    assert observed.not_sent == 3 and not observed.in_progress
    assert progress(observed).total == 3


def test_queue_columns_split_held_and_sending_messages():
    """A held message is Paused; one being handed over is Sending now."""
    assert _column("pending", False) == "queued"
    assert _column("retry_wait", False) == "retry_wait"
    assert _column("pending", True) == _column("retry_wait", True) == "paused"
    assert _column("submitting", False) == _column("submitting", True) == "sending"
    assert other_mode("production") == "testing"
    assert other_mode("testing") == "production"


def test_queue_tiles_sum_every_kind_and_say_whether_delivery_is_paused():
    """Four tiles, each a column summed over every kind (#1562)."""
    queued = queue(
        initial=(5, 2, 1, 0), operational=(1, 0, 0, 0), reminder=(0, 0, 0, 3)
    )
    assert queued.total == 12
    tiles = {item.key: item for item in _tiles(queued, True)}
    assert [
        tiles[key].text for key in ("queued", "sending", "retry-wait", "paused")
    ] == [
        "6",
        "2",
        "1",
        "3",
    ]
    assert tiles["paused"].details == ("Live delivery is paused",)
    running = {item.key: item for item in _tiles(queued, False)}
    assert running["paused"].details == ("Live delivery is not paused",)
    # A Testing pause holds Testing email (#531), and the tile says so.
    testing = {item.key: item for item in _tiles(queue("testing"), False)}
    assert testing["paused"].details == ("Testing email is not paused",)
    held = {item.key: item for item in _tiles(queue("testing"), True)}
    assert held["paused"].details == ("Testing email is paused",)


def test_queue_table_draws_every_kind_and_links_only_kinds_with_mail():
    """Every kind always has a row; a Kind links Sent mail only while queued."""
    html = render(None, queued=queue(initial=(4, 1, 0, 0)))
    rows = re.findall(r'<tr data-kind="([a-z_]+)">', html)
    # Every kind Sent mail lists, in its order, the Ministry leader emails
    # last (#1562), but the retired digests, which draw no row (#2102).
    assert tuple(rows) == QUEUE_PURPOSES
    retired = {"daily_digest", "weekly_digest"}
    expected = tuple(name for name in LISTED_PURPOSES if name not in retired)
    assert expected == QUEUE_PURPOSES
    assert "daily_digest" in LISTED_PURPOSES and "weekly_digest" in LISTED_PURPOSES
    assert rows[-1] == "leader_email"
    assert (
        '<a href="/admin/mail/sent/?purpose=initial&amp;state=still_sending'
        '&amp;mode=production">Initial invitation</a>' in html
    )
    assert '<th scope="row">Reminder</th>' in html
    assert '<td class="numeric mail-queue-zero">0</td>' in html
    assert '<td class="numeric">4</td>' in html
    # Nothing in the other mode: its line keeps its place, empty.
    assert '<p class="mail-queue-other"></p>' in html


def test_queue_other_mode_line_counts_and_links_that_mode():
    """The other mode's queued emails are named, never added to the tiles."""
    html = render(None, queued=queue(other=3))
    assert (
        '<a href="/admin/mail/sent/?state=still_sending&amp;mode=testing">'
        "3 emails queued in Testing</a>" in html
    )
    single = render(None, queued=queue("testing", other=1))
    assert "1 email queued in Production</a>" in single


def test_queued_ministry_leader_emails_link_sent_mail():
    """Sent mail lists Ministry leader emails (#1562), so their Kind links
    it while one is queued, as every other kind's does."""
    html = render(None, queued=queue(leader_email=(1, 0, 0, 0)))
    row = html.split('<tr data-kind="leader_email">')[1].split("</tr>")[0]
    assert (
        '<a href="/admin/mail/sent/?purpose=leader_email&amp;state=still_sending'
        '&amp;mode=production">Ministry leader email</a>' in row
    )
    assert '<td class="numeric">1</td>' in row


@pytest.mark.parametrize(
    ("sqlstate", "message", "expected"),
    [
        ("42501", SESSION_ENDED, "signed_out"),
        ("42501", "A Family send stop requires an Administrator", "denied"),
        ("42501", "A Family send stop requires its ordered web owner", "denied"),
        ("23514", "A Family send stop has stale or blocked inputs", None),
    ],
)
def test_only_the_stop_guards_ended_sign_in_is_signed_out(sqlstate, message, expected):
    """Of the stop guard's 42501 refusals only an ended sign-in is the
    signed-out refusal; the others are the closed one, and any other error
    is not the guard's permission refusal at all (#531 review)."""

    class Cause(Exception):
        """psycopg's error as Django wraps it: its SQLSTATE and message."""

        diag = SimpleNamespace(message_primary=message)

    cause = Cause(message)
    cause.sqlstate = sqlstate
    error = DatabaseError(message)
    error.__cause__ = cause
    assert _guard_refusal(error) == expected


def offer_region(send, **extra):
    """The Mail queue's Stop this send region, as the page draws it."""
    return render_to_string("stewardship/mail-queue-stop.html", {"send": send} | extra)


def test_stop_this_send_is_greyed_in_place_while_go_live_prepares_mail():
    """While go-live's catch-up is unfinished (#3722) the button keeps its
    form and place, unavailable with the refusal's own words, which take no
    room of their own; the polled copy then makes it available, so nothing
    is reloaded and nothing moves (UI-R-011, UI-R-013)."""
    send = progress(counts(remaining=1100))
    waits, ready = offer_region(send, stop_waits=True), offer_region(send)
    [form] = re.findall(r'<form class="send-stop-offer".*?</form>', waits, re.S)
    assert 'aria-disabled="true"' in form and 'type="submit"' not in form
    assert 'aria-describedby="send-stop-reason"' in form
    # The reason is inside the space the page reserves in every state.
    slot = waits.split("data-rest-slot>")[1].split("</div>")[0]
    reason = re.search(r'<p id="send-stop-reason">(.*?)</p>', slot, re.S)[1]
    assert re.sub(r"<[^>]+>", "", reason) == str(stops.STILL_PREPARING)
    for name, label in (
        ("production_progress", "Production activation"),
        ("delivery_control", "Pause and resume mail"),
    ):
        assert f'<a href="{reverse(f"admin:{name}")}">{label}</a>' in reason
    # Available: the same form, a submit button and the empty space.
    assert "send-stop-reason" not in ready and "data-rest-slot></div>" in ready
    assert 'type="submit"' in ready and "aria-disabled" not in ready
    # The polled region carries the same state for the page to take.
    polled = render(send, stop_waits=True).split('data-live-mirror="send-stop-offer"')
    assert 'id="send-stop-reason"' in polled[1]
    assert "send-stop-reason" not in render(send)
    # A send with nothing to stop has neither the button nor the reason.
    done = offer_region(progress(counts(sent=5)), stop_waits=True)
    assert "send-stop-reason" not in done and "stop_preview" not in done


def test_pk_admin_reads_the_greyed_stop_as_unavailable_with_its_reason():
    """``pk-admin get mail_queue`` lists the form unavailable, with the
    page's reason, while the catch-up is unfinished (#3722)."""
    send = progress(counts(remaining=1100))

    def stop_form(**extra):
        """The stop_preview form as the command line's document lists it."""
        document = extract(
            f"<main><h1>Mail queue</h1>{offer_region(send, **extra)}</main>",
            markup=MARKUP,
            resolve_link=lambda href: {"url": href},
        )
        [form] = [item for item in document["forms"] if item["id"] == "stop_preview"]
        return form

    waits = stop_form(stop_waits=True)
    assert not waits["available"]
    assert waits["reason"] == str(stops.STILL_PREPARING)
    assert stop_form()["available"]


@pytest.mark.parametrize("kind", ["initial", "reminder"])
def test_the_stops_caution_names_everyone_who_gets_nothing(kind):
    """A send that is otherwise finished can be stopped (#4139), which also
    keeps it from Families that no count in the preview names."""
    said = stops.caution(kind)
    assert "those who join later and those whose email failed get nothing" in said
    assert ("Reminders whose time passes" in said) is (kind == "initial")


@pytest.fixture
def stop_service(monkeypatch):
    """The stop commands over an in-progress Production send, no database.

    Returns the campaign; a test sets ``stops.stop_waits`` itself.
    """
    campaign = SimpleNamespace(pk=uuid4(), production_cycle=0)
    runtime = SimpleNamespace(
        mode="production",
        version=1,
        current_campaign=campaign,
        current_campaign_id=campaign.pk,
    )
    send = counts(remaining=3, mode="production", revision_id=uuid4())
    actor = SimpleNamespace(identity=uuid4())
    monkeypatch.setattr(stops, "work_transaction", nullcontext)
    monkeypatch.setattr(
        stops, "campaign_transaction", lambda *a, **k: nullcontext((campaign, runtime))
    )
    monkeypatch.setattr(stops, "principal", lambda *a: actor)
    monkeypatch.setattr(stops, "editable_configuration", lambda *a: runtime)
    monkeypatch.setattr(stops, "current_correlation", uuid4)
    monkeypatch.setattr(stops, "current_epoch", lambda *a: None)
    monkeypatch.setattr(stops, "load_preview", lambda *a, **k: None)
    monkeypatch.setattr(stops, "return_link", lambda *a: None)
    monkeypatch.setattr(stops, "_now", lambda: NOW)
    monkeypatch.setattr(stops, "read_send", lambda *a: send)
    # No stop is recorded yet, and none may be: only ``filter`` answers.
    none = SimpleNamespace(first=lambda: None, exists=lambda: False)
    monkeypatch.setattr(
        stops,
        "FamilySendStop",
        SimpleNamespace(objects=SimpleNamespace(filter=lambda **k: none)),
    )
    definition = SimpleNamespace(
        pk=uuid4(), campaign_id=campaign.pk, current_revision_id=send.revision_id
    )
    monkeypatch.setattr(
        stops,
        "ScheduleDefinition",
        SimpleNamespace(objects=SimpleNamespace(get=lambda **k: definition)),
    )
    value = {
        "key": str(uuid4()),
        "actor": str(actor.identity),
        "campaign": str(campaign.pk),
        "definition": str(definition.pk),
        "revision": str(send.revision_id),
        "kind": "initial",
        "mode": "production",
        "cycle": 0,
        "runtime_version": 1,
        "observed": NOW.isoformat(),
        "expires": (NOW + timedelta(minutes=5)).isoformat(),
        "impact": dict.fromkeys(stops.IMPACT_KEYS, 0),
    }
    monkeypatch.setattr(stops, "binding", lambda token: value)
    return campaign


def test_a_stop_is_refused_while_go_live_prepares_mail(stop_service, monkeypatch):
    """Both steps are refused with the reason, for the campaign and mode of
    the send: the preview, and a confirmation of one made earlier (#3722)."""
    asked = []

    def unfinished(campaign_id, mode):
        """An unfinished catch-up, noting what was asked."""
        asked.append((campaign_id, mode))
        return True

    monkeypatch.setattr(stops, "stop_waits", unfinished)
    for step in (
        lambda: stops.preview(None, None),
        lambda: stops.confirm(None, None, token="signed"),
    ):
        with pytest.raises(StaleRecordError) as refused:
            step()
        assert str(refused.value) == str(stops.STILL_PREPARING)
    assert asked == [(stop_service.pk, "production")] * 2


def test_a_testing_stop_never_waits_for_go_live():
    """Only Production has a catch-up to wait for, so Testing reads nothing
    (a query here would fail: this test has no database)."""
    assert family_send_stop.stop_waits(uuid4(), "testing") is False


SENDING = "Sending Family emails…"
PREPARING_WORDS = "Preparing mail after going live; none of it goes out yet…"
FAILED_WORDS = (
    "Preparing mail failed. Scheduled mail waits until you choose Retry on "
    "Production activation."
)


def panel(send, **extra):
    """The Family send panel's own HTML."""
    html = render(send, **extra)
    return html.split('id="send-progress"')[1].split("</section>")[0]


def words(html):
    """``html``'s text, its tags removed and its spaces collapsed."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split()).replace(" .", ".")


def test_the_panel_says_that_go_live_is_preparing_mail():
    """While the preparation runs, its line takes the running line's place in
    the same component, so nothing moves when sending starts (#3724)."""
    send = progress(counts(remaining=1100))
    plain, preparing = panel(send), panel(send, preparation="preparing")
    assert SENDING in plain and PREPARING_WORDS not in plain
    assert preparing.replace(PREPARING_WORDS, SENDING).split() == plain.split()
    # With no send yet, it takes the waiting line's place.
    for idle in (None, progress(counts(sent=5))):
        html = panel(idle, preparation="preparing", upcoming=True)
        assert PREPARING_WORDS in html
        assert "Waiting for the next emails" not in html
        assert "Production activation shows progress." in words(html)
        assert "Waiting for the next emails" in panel(idle, upcoming=True)


def test_the_panel_says_that_preparing_mail_failed_and_where_retry_is():
    """A failure takes any state line's place, a paused, held or stopped
    send's too, and names what waits and where Retry is (#3724)."""
    link = f'<a href="{reverse("admin:production_progress")}">Production activation</a>'
    waiting = counts(remaining=1100)
    for send in (
        progress(waiting),
        progress(waiting, paused=True),
        progress(counts(remaining=1100, held=True)),
        progress(counts(remaining=4, stopped=9, stopped_at=NOW)),
        progress(counts(sent=5)),
        None,
    ):
        html = panel(send, preparation="failed")
        assert FAILED_WORDS in words(html) and link in html
        assert html.count('class="notice notice-danger"') == 1
        for other in (SENDING, PREPARING_WORDS, "Paused.", "Held.", "Stopped"):
            assert f"<strong>{other}</strong>" not in html


def test_a_paused_or_held_send_says_so_while_mail_is_prepared():
    """Only a failure outranks the panel's other states (#3724)."""
    paused = progress(counts(remaining=9), paused=True)
    held = progress(counts(remaining=9, held=True))
    assert "<strong>Paused.</strong>" in panel(paused, preparation="preparing")
    assert "<strong>Held.</strong>" in panel(held, preparation="preparing")
    # The unfinished preparation holds what is already prepared, too.
    assert "may still go out" in panel(held)
    assert "may still go out" not in panel(held, preparation="preparing")


def test_every_state_line_sits_in_the_reserved_slot():
    """Each state is drawn in the one slot of fixed height, empty when there
    is nothing to say, so no state moves the page (UI-R-011, #3724)."""
    waiting = counts(remaining=9)
    for send, extra, said in (
        (progress(waiting), {}, SENDING),
        (progress(waiting), {"preparation": "preparing"}, PREPARING_WORDS),
        (progress(waiting), {"preparation": "failed"}, "Preparing mail failed."),
        (progress(waiting, paused=True), {}, "Paused."),
        (progress(counts(remaining=9, held=True)), {}, "Held."),
        (progress(counts(remaining=4, stopped=9, stopped_at=NOW)), {}, "Stopped"),
        (None, {"upcoming": True}, "Waiting for the next emails"),
        (None, {"preparation": "preparing"}, PREPARING_WORDS),
        (None, {"preparation": "failed"}, "Preparing mail failed."),
        (None, {}, ""),
    ):
        html = panel(send, **extra)
        [before, rest] = html.split('<div class="send-state">')
        slot, after = rest.split("<progress" if send else "</div>\n", 1)
        assert said in slot
        assert "live-running" not in before + after
        assert 'class="notice' not in before + after
        assert send or not words(slot) or said


def test_the_reason_at_stop_does_not_promise_progress_after_a_failure():
    """Nothing is progressing once the preparation failed (#3724)."""
    send = progress(counts(remaining=9))
    for state, shown in (("preparing", True), ("failed", False)):
        html = offer_region(send, stop_waits=True, preparation=state)
        reason = words(html.split('id="send-stop-reason">')[1].split("</p>")[0])
        assert ("shows progress" in reason) is shown
        assert "Stop this send is available then." in reason
        assert reason.endswith("To hold mail after that, use Pause and resume mail.")


def test_screen_readers_hear_the_preparation_start_and_fail():
    """The announcer follows what the panel says, send or no send (#3724)."""
    running = progress(counts(remaining=9))
    paused = progress(counts(remaining=9), paused=True)
    for send in (None, running, progress(counts(sent=5))):
        said = _announcement(send, "preparing")
        assert said == "Preparing mail after going live."
        assert _announcement(send, "failed") == "Preparing mail failed."
    assert _announcement(paused, "preparing") == "Family email send paused."
    assert _announcement(paused, "failed") == "Preparing mail failed."


def test_testing_has_no_mail_preparation():
    """Testing reads nothing (a query here would fail: no database)."""
    assert mail_preparation(uuid4(), "testing") is None


@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("state", [None, "preparing", "failed"])
def test_the_mail_queue_reads_the_preparation_once(monkeypatch, state, active):
    """One read decides the panel's line, whether a send is about to start
    and Stop this send, which waits after a failure too (#3724)."""
    campaign = SimpleNamespace(pk=uuid4(), production_cycle=1, delivery_paused=False)
    configuration = SimpleNamespace(mode="production", current_campaign=campaign)
    send = counts(remaining=3) if active else counts(sent=3)
    asked = []

    def read(*args):
        """The preparation's state, noting each read."""
        asked.append(args)
        return state

    monkeypatch.setattr(send_reads, "read_transaction", nullcontext)
    monkeypatch.setattr(send_reads, "_configuration", lambda: configuration)
    monkeypatch.setattr(send_reads, "database_now", lambda: NOW)
    monkeypatch.setattr(send_reads, "campaign_now", lambda: NOW)
    monkeypatch.setattr(send_reads, "read_send", lambda *args: send)
    monkeypatch.setattr(send_reads, "read_offer", lambda *args: None)
    monkeypatch.setattr(send_reads, "read_queue", queue)
    monkeypatch.setattr(send_reads, "upcoming", lambda *args: False)
    monkeypatch.setattr(send_reads, "mail_preparation", read)
    data = send_reads.read_mail_queue()
    assert asked == [(campaign.pk, "production")]
    assert data["preparation"] == state
    assert data["stop_waits"] is (active and state is not None)
    assert data["upcoming"] is (not active and state == "preparing")
