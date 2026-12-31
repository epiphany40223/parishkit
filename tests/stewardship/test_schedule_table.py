"""The scheduled emails table: order, labels, status and which editors start open."""

import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import schedule_table
from parishkit.stewardship.accounts.confirmation_preview import (
    MAX_CONFIRMATION_SCHEDULES,
)
from parishkit.stewardship.accounts.schedule_forms import Schedules
from parishkit.stewardship.accounts.schedule_preview import (
    all_failed,
    fingerprint,
    still_waiting,
)
from parishkit.stewardship.accounts.schedule_table import (
    SORTING,
    attach,
    schedule_rows,
    status,
    unprepared,
)
from parishkit.stewardship.campaigns.report_values import REPORT_LIMIT
from parishkit.stewardship.web.tables import whole_table

from .campaign_factory import campaign, schedule
from .schedule_rows import data_for

OWNER = campaign()
VALUES = OWNER["values"]
BEFORE = datetime(2054, 9, 1, tzinfo=UTC)
AFTER = datetime(2054, 11, 15, tzinfo=UTC)


def saved():
    """An initial invitation and two reminders, out of order."""
    owner = OWNER["id"]
    return [
        schedule(owner, kind="reminder", date="2054-10-20"),
        schedule(owner, kind="reminder", date="2054-10-10"),
        schedule(owner),
    ]


def formset(rows, data=None):
    """The page's formset over ``rows``, bound to ``data`` when given."""
    return Schedules(
        data,
        prefix="schedules",
        previous=rows,
        templates=[],
        campaign_id=OWNER["id"],
        campaign=VALUES,
    )


@pytest.mark.parametrize(
    ("testing", "counts", "words"),
    [
        (True, (36, 0), "36 test emails sent"),
        (True, (1, 2), "1 test email sent, 2 sends failed"),
        (False, (1031, 1), "1,031 emails delivered, 1 send failed"),
        (False, (1, 0), "1 email delivered"),
    ],
)
def test_the_last_send_says_test_emails_in_testing_only(testing, counts, words):
    """What Testing delivered are test copies, which no Family got (#4455)."""
    row = {"last_send": True, "delivered": counts[0], "failed": counts[1]}
    html = render_to_string(
        "stewardship/schedule-last-send.html", {"testing": testing, "row": row}
    )
    drawn = " ".join(re.sub(r"<[^>]+>", "", html).split())
    assert drawn == words + "Family email history"


@pytest.mark.parametrize("testing", [True, False])
def test_the_review_counts_test_emails_in_testing_only(testing):
    """The review of a change to a schedule that has sent (#4455)."""
    change = {"label": "Reminder", "operation": "update", "impact": {"delivered": 2}}
    html = render_to_string(
        "stewardship/schedule-changes.html",
        {"changes": [change], "testing": testing, "level": 3, "sublevel": 4},
    )
    words = "Test emails" if testing else "Emails"
    assert f"<dt>{words} already sent by this schedule</dt><dd>2</dd>" in html


def test_status_follows_due_time_and_work_counts():
    """Upcoming before the time; then sending, sent or passed without a send."""
    due = datetime(2054, 10, 1, 13, tzinfo=UTC)
    assert status("initial", due, {}, BEFORE) == "upcoming"
    assert status("initial", due, {"cancellable": 3}, BEFORE) == "upcoming"
    assert status("reminder", due, {"blocking": 1}, AFTER) == "sending"
    assert status("reminder", due, {"cancellable": 2}, AFTER) == "sending"
    assert status("reminder", due, {"delivered": 5}, AFTER) == "sent"
    assert status("reminder", due, {"outboxes": 5}, AFTER) == "sent"
    # Failures alone read as a failed send; with any delivery it still sent.
    assert status("reminder", due, {"failed": 1}, AFTER) == "failed"
    assert status("reminder", due, {"failed": 1, "delivered": 4}, AFTER) == "sent"
    # A run that settled every Family without an email (coalesced or empty
    # dispositions, counted in ``covered``) is done, not "time passed".
    assert status("reminder", due, {"covered": 12}, AFTER) == "done"
    # Work that blocks a change, prepared ahead of the send time, is shown
    # and locked as Preparing rather than Upcoming.
    assert status("reminder", due, {"blocking": 1}, BEFORE) == "preparing"
    assert status("initial", due, {}, AFTER) == "missed"


def test_an_email_that_failed_before_it_was_sent_counts_as_failed():
    """The stuck part of the planned work is a failure (#3741): it keeps no
    schedule at Sending, and the last send counts it. Other work still to
    come, or blocking work, still reads Sending."""
    due = datetime(2054, 10, 1, 13, tzinfo=UTC)
    stuck = {"cancellable": 2, "stuck": 2}
    assert (still_waiting(stuck), all_failed(stuck)) == (0, 2)
    assert status("reminder", due, stuck, AFTER) == "failed"
    assert status("reminder", due, stuck | {"delivered": 4}, AFTER) == "sent"
    assert status("reminder", due, stuck | {"cancellable": 3}, AFTER) == "sending"
    assert status("reminder", due, stuck | {"blocking": 1}, AFTER) == "sending"
    rows = saved()
    summary = {rows[2]["id"]: stuck | {"delivered": 4, "failed": 1}}
    shown = schedule_rows(rows, VALUES, summary, AFTER)
    (sent,) = [row for row in shown if row.id == rows[2]["id"]]
    assert (sent.delivered, sent.failed) == (4, 3)


def test_the_signed_work_leaves_out_what_only_the_page_shows():
    """A preview drawn with ``shown_summary`` confirms against
    ``work_summary``; any count that both read still changes the answer."""
    counts = {"occurrences": 3, "cancellable": 2}
    bound = fingerprint("domain", {"a": counts})
    assert fingerprint("domain", {"a": counts | {"stuck": 2}}) == bound
    assert fingerprint("domain", {"a": counts | {"cancellable": 1}}) != bound


def test_a_report_emails_review_binds_its_preparations_too(monkeypatch):
    """The report emails' reviews sign the same summary and their own work."""
    from parishkit.stewardship.reports import report_email_changes

    work = []
    monkeypatch.setattr(report_email_changes, "report_work", lambda _campaign: work)
    summary = {"a": {"occurrences": 3, "cancellable": 2}}

    def signed(summary):
        return report_email_changes.work_fingerprint(("domain",), 1, summary)

    bound = signed(summary)
    assert signed({"a": summary["a"] | {"cancellable": 1}}) != bound
    work.append(["b", "planned"])
    assert signed(summary) != bound


def test_confirmation_admits_as_many_schedules_as_a_campaign_can_have():
    """Every Family schedule the form admits and every report email (#3741)."""
    assert Schedules.max_num + REPORT_LIMIT == MAX_CONFIRMATION_SCHEDULES
    assert Schedules.max_num == 100 and REPORT_LIMIT > 2


def test_rows_follow_sending_order_and_number_reminders():
    """The table lists the formset's order; reminders count up as they send."""
    rows = schedule_rows(formset(saved()).previous, VALUES, {}, BEFORE)
    assert [row.label for row in rows] == [
        "Initial invitation",
        "Reminder 1",
        "Reminder 2",
    ]
    assert [row.status for row in rows] == ["upcoming"] * 3
    assert rows[0].due < rows[1].due < rows[2].due
    assert not any(row.read_only or row.digest for row in rows)


def test_a_sent_schedule_is_read_only_with_its_last_send():
    """A past Family send is read-only and summarizes what it delivered."""
    rows = formset(saved()).previous
    summary = {
        rows[0]["id"]: {"delivered": 1031, "failed": 2},
        rows[1]["id"]: {"blocking": 1},
    }
    table = schedule_rows(rows, VALUES, summary, AFTER)
    first, reminder, later = table[:3]
    assert (first.status, first.status_label) == ("sent", "Sent")
    assert first.read_only and first.last_send
    assert (first.delivered, first.failed) == (1031, 2)
    assert reminder.status == "sending" and reminder.read_only
    assert not reminder.last_send
    # After the campaign, a reminder that never sent stays editable.
    assert later.status == "missed" and not later.read_only


def test_editors_start_closed_unless_changed_or_in_error():
    """After a refused preview, a changed or invalid editor stays in view."""
    rows = formset(saved()).previous
    assert not any(row.open for row in attach(formset(rows), VALUES, {}, BEFORE))
    data = data_for(rows)
    data["schedules-1-date"] = "2054-10-12"
    data["schedules-2-DELETE"] = "on"
    bound = formset(rows, data)
    bound.is_valid()
    opened = attach(bound, VALUES, {}, BEFORE)
    # Unchanged rows stay closed even though Django's has_changed compares
    # the saved strings with typed values and would call them all changed.
    assert [row.open for row in opened] == [False, True, True]
    # Each saved form carries its row; the blank new row carries none.
    assert [form.schedule_row for form in bound.forms[:3]] == opened
    assert not hasattr(bound.forms[3], "schedule_row")


def test_a_past_send_editor_opens_only_to_show_an_error():
    """An unchanged past send stays closed; an error on it is still shown."""
    rows = formset(saved()).previous
    summary = {rows[0]["id"]: {"delivered": 3}}
    data = data_for(rows)
    bound = formset(rows, data)
    bound.is_valid()
    assert not attach(bound, VALUES, summary, AFTER)[0].open
    data["schedules-0-time"] = "not a time"
    bound = formset(rows, data)
    bound.is_valid()
    assert attach(bound, VALUES, summary, AFTER)[0].open


def test_a_past_send_editor_opens_to_show_a_posted_change():
    """A change posted into a schedule that has since run stays in view.

    The preview is refused (the schedule is read-only now), and a hidden
    editor would post that change again unseen on every later Preview.
    """
    rows = formset(saved()).previous
    summary = {rows[0]["id"]: {"delivered": 3}}
    data = data_for(rows)
    data["schedules-0-date"] = "2054-10-02"
    bound = formset(rows, data)
    bound.is_valid()
    first = attach(bound, VALUES, summary, AFTER)[0]
    assert first.read_only and first.open


def test_a_run_with_nobody_to_send_to_is_read_only():
    """A reminder that ran but sent nothing cannot be moved and re-planned."""
    rows = formset(saved()).previous
    reminder = rows[1]["id"]
    table = schedule_rows(rows, VALUES, {reminder: {"covered": 40}}, AFTER)
    assert table[1].status == "done" and table[1].read_only
    assert table[1].status_label == "Done"
    assert not table[1].last_send
    failed = schedule_rows(rows, VALUES, {reminder: {"failed": 3}}, AFTER)[1]
    assert failed.status_label == "Sent (failed)"
    assert failed.read_only and failed.last_send


def test_work_prepared_ahead_is_read_only_and_waiting_is_not():
    """Preparing locks the row; "Not sent yet" stays editable."""
    rows = formset(saved()).previous
    summary = {rows[1]["id"]: {"blocking": 2}}
    table = schedule_rows(rows, VALUES, summary, BEFORE)
    assert (table[1].status_label, table[1].read_only) == ("Preparing", True)
    assert table[2].status == "upcoming" and not table[2].read_only
    waiting = schedule_rows(rows, VALUES, {}, AFTER)[0]
    assert (waiting.status_label, waiting.read_only) == ("Not sent yet", False)


@pytest.mark.parametrize("counts", [{"cancellable": 9}, {}, {"covered": 2}])
def test_a_due_send_says_that_preparing_its_mail_failed(monkeypatch, counts):
    """After Confirm Production, with nothing sent and the task failed (#4479):
    the words change, but not what may be edited, nor a send still to come."""
    asked = []

    def failed(campaign_id, mode):
        """Go-live's preparation as it stands: failed for good."""
        asked.append((campaign_id, mode))
        return schedule_table.PREPARATION_FAILED

    monkeypatch.setattr(schedule_table, "mail_preparation", failed)
    rows = formset(saved()).previous
    now = datetime(2054, 10, 5, tzinfo=UTC)
    before = schedule_rows(rows, VALUES, {rows[0]["id"]: counts}, now)
    live = SimpleNamespace(pk=OWNER["id"], state="active")
    due, *later = unprepared(before, live, now)
    assert asked == [(OWNER["id"], "production")]
    assert due.unprepared and str(due.status_label) == "Preparing mail failed"
    assert (due.status, due.read_only) == (before[0].status, before[0].read_only)
    assert later == before[1:]
    html = render_to_string(
        "stewardship/schedule-table.html", {"schedule_rows": [due, *later]}
    )
    link = '<a href="/admin/campaign/production/">Production activation</a>'
    assert html.count(link) == html.count("Preparing mail failed") == 1
    assert "Sending<" not in html


@pytest.mark.parametrize("state", [None, "preparing"])
def test_a_preparation_that_has_not_failed_changes_no_status(monkeypatch, state):
    """Done, never needed, or still at work: the counts say it (#4479)."""
    monkeypatch.setattr(schedule_table, "mail_preparation", lambda *_: state)
    rows = schedule_rows(formset(saved()).previous, VALUES, {}, AFTER)
    live = SimpleNamespace(pk=OWNER["id"], state="active")
    assert unprepared(rows, live, AFTER) == rows


def test_the_preparation_is_read_only_for_a_due_send_that_may_wait_for_it(
    monkeypatch,
):
    """Sent sends and sends still to come cost the page no query (#4479)."""

    def refused(*_):
        """No query may be made."""
        raise AssertionError("Nothing due waits for the preparation.")

    monkeypatch.setattr(schedule_table, "mail_preparation", refused)
    rows = formset(saved()).previous
    live = SimpleNamespace(pk=OWNER["id"], state="active")
    sent = {row["id"]: {"delivered": 3} for row in rows}
    for counts, now in (({}, BEFORE), (sent, AFTER)):
        shown = schedule_rows(rows, VALUES, counts, now)
        assert unprepared(shown, live, now) == shown


def test_when_sorts_by_send_time_both_ways():
    """The When heading lists the sends by time, or the reverse (#1652)."""
    rows = schedule_rows(formset(saved()).previous, VALUES, {}, BEFORE)
    order = ["Initial invitation", "Reminder 1", "Reminder 2"]
    table = whole_table(rows, sorting=SORTING, sort="when")
    assert [row.label for row in table.rows] == order
    table = whole_table(rows, sorting=SORTING, sort="-when")
    assert [row.label for row in table.rows] == order[::-1]


def test_content_review_rows_leave_out_report_emails(monkeypatch):
    """The Pages and emails review lists Family mail only (#2029).

    A report email (#1786) is a schedule record too, but it sends no email
    template, so no content change switches it; the schedule table cannot
    describe one, so the review leaves it out. Reminders keep their numbers.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import content_views

    from .report_samples import report

    report_email = {"id": "report-1", "values": report(campaign_id=OWNER["id"])}
    records = saved() + [report_email]
    monkeypatch.setattr(content_views, "shown_summary", lambda _campaign: {})
    monkeypatch.setattr(content_views.timezone, "now", lambda: BEFORE)
    # No send is stopped (the stop lookup reads the database).
    monkeypatch.setattr(content_views, "_stopped", lambda rows, campaign, mode: [])
    owner = SimpleNamespace(
        pk=OWNER["id"], active_configuration=SimpleNamespace(values=VALUES)
    )
    upcoming, sent, stopped = content_views._affected_rows(
        [{"id": row["id"]} for row in records],
        owner,
        {"sections": {"schedules": records}},
        "testing",
    )
    assert [row.label for row in upcoming] == [
        "Initial invitation",
        "Reminder 1",
        "Reminder 2",
    ]
    assert sent == [] and stopped == []
