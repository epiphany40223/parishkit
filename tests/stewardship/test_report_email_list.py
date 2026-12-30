"""The Report emails page's row logic, without a database (#1786, item 5).

Plain words for a schedule, recipients in short, a past send's result, a
report's status and the action matrix, and the change entries Pause,
Resume, Delete and Skip are built from (report-emails spec, "Report list",
"Pause and resume", "Command line").
"""

import re
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import schedule_calendar_views
from parishkit.stewardship.accounts.past_sends import (
    REPORT_MAY_BE_EMPTY,
    REPORT_PAUSED,
    When,
    report_notice,
)
from parishkit.stewardship.help import topics
from parishkit.stewardship.jobs.stuck_mail import STUCK
from parishkit.stewardship.reports import report_email_changes as changes
from parishkit.stewardship.reports import report_email_list as rows
from parishkit.stewardship.reports import report_email_ownership as ownership
from parishkit.stewardship.reports import report_email_views
from parishkit.stewardship.web.refusals import (
    UserFacingDenied,
    UserFacingError,
    UserFacingStale,
)

from .report_samples import report
from .test_report_schedule import NEW_YORK

NOW = datetime(2026, 10, 20, 16, 0, tzinfo=UTC)
ID = "00000000-0000-4000-8000-000000000001"


def text(segments):
    """The segments' words as one line: times as UTC instants, dates as ISO
    dates (the browser draws them in its own zone)."""
    parts = []
    for kind, value in segments:
        if kind == "text":
            parts.append(str(value))
        elif kind == "date":
            parts.append(value.isoformat())
        else:
            parts.append(value.astimezone(UTC).isoformat())
    return "".join(parts)


def test_a_repeating_schedule_reads_in_plain_words():
    """Its bounds read in words; its time is a send's instant, for the browser."""
    weekly = report(
        schedule={
            "type": "repeat",
            "frequency": "weekly",
            "weekdays": [0, 3],
            "from": "campaign_start",
            "until": "2026-11-30",
            "time": "08:00:00",
        }
    )
    segments = rows.schedule_words(weekly, NEW_YORK, NOW)
    assert [kind for kind, _value in segments] == [
        "text",
        "time",
        "text",
        "text",
        "date",
        "text",
    ]
    assert text(segments) == (
        "Every Monday and Thursday at 2026-10-22T12:00:00+00:00, from the "
        "campaign's first day until 2026-11-30."
    )
    daily = report()
    assert text(rows.schedule_words(daily, NEW_YORK, NOW)).endswith(
        ", from the campaign's first day until the campaign's last day."
    )


def test_a_one_time_schedule_names_its_send():
    """Once, at its instant; a paused report still names its time."""
    once = report(schedule={"type": "once", "date": "2026-10-27", "time": "09:30:00"})
    assert text(rows.schedule_words(once, NEW_YORK, NOW)) == (
        "Once, 2026-10-27T13:30:00+00:00"
    )
    paused = report(paused_ranges=[{"start": NOW.isoformat(), "end": None}])
    assert rows.next_send(paused, NEW_YORK, NOW) is None
    assert "at 2026-10-21T11:00:00+00:00" in text(
        rows.schedule_words(paused, NEW_YORK, NOW)
    )
    resumed = rows.resumed_send(paused, NEW_YORK, NOW)
    assert resumed.due_at == datetime(2026, 10, 21, 11, tzinfo=UTC)


def test_recipients_in_short():
    """The first entry by name, then how many others."""
    names = {"u1": "Pat Doe"}
    values = report(
        recipients=[
            {"group": "staff"},
            {"user": "u1"},
            {"address": "council@example.org"},
        ]
    )
    assert str(rows.recipients_short(values, names)) == "All Staff and 2 others"
    single = report(recipients=[{"user": "u1"}])
    assert str(rows.recipients_short(single, names)) == "Pat Doe"
    two = report(recipients=[{"group": "administrators"}, {"user": "u1"}])
    assert str(rows.recipients_short(two, names)) == "All Administrators and 1 other"


@pytest.mark.parametrize(
    ("groups", "staff", "words"),
    [
        (["staff"], False, "All Staff (0 people now)"),
        (["staff"], True, "All Staff"),
        (["staff", "administrators"], False, "All Staff (0 people now) and 1 other"),
        # One the short form leaves to the others is still named.
        (
            ["administrators", "staff"],
            False,
            "All Administrators and 1 other (All Staff: 0 people now)",
        ),
        (["administrators", "staff"], True, "All Administrators and 1 other"),
    ],
)
def test_a_group_nobody_is_in_says_so(groups, staff, words):
    """All Staff is Staff who aren't Administrators, so it can be empty (#4227)."""
    rules = [("a", "admin@example.org", ["administrator", "staff"])]
    if staff:
        rules.append(("s", "staff@example.org", ["staff"]))
    values = report(recipients=[{"group": group} for group in groups])
    empty = rows.empty_groups(values, rules)
    assert str(rows.recipients_short(values, {}, empty)) == words


@pytest.mark.parametrize(
    ("phase", "task", "skipped", "messages", "result"),
    [
        ("inputs", "running", False, [], rows.IN_PROGRESS),
        ("capture", "failed", False, [], rows.FAILED),
        ("complete", "succeeded", True, [], rows.NOTHING),
        ("complete", "succeeded", False, [], rows.NOBODY),
        ("fanout", "succeeded", False, ["pending", "delivered"], rows.IN_PROGRESS),
        ("complete", "succeeded", False, ["delivery_unknown"], rows.UNCERTAIN),
        (
            "complete",
            "succeeded",
            False,
            ["delivered", "permanent_failure"],
            rows.FAILED,
        ),
        ("complete", "succeeded", False, ["delivered", "cancelled"], rows.SENT),
        ("complete", "succeeded", False, ["cancelled"], rows.NOBODY),
        # A change of the report, say, cancelled what had not gone out (#3734).
        ("complete", "succeeded", False, [rows.WITHDRAWN], rows.CANCELLED),
        (
            "complete",
            "succeeded",
            False,
            ["cancelled", rows.WITHDRAWN],
            rows.CANCELLED,
        ),
        ("complete", "succeeded", False, ["delivered", rows.WITHDRAWN], rows.SENT),
        (
            "complete",
            "succeeded",
            False,
            ["permanent_failure", rows.WITHDRAWN],
            rows.FAILED,
        ),
        # Nothing sends a stuck email without a person (#3734), unless
        # another email of the send is still going or uncertain.
        ("complete", "succeeded", False, ["delivered", STUCK], rows.FAILED),
        ("complete", "succeeded", False, [STUCK, "retry_wait"], rows.IN_PROGRESS),
        ("complete", "succeeded", False, [STUCK, "delivery_unknown"], rows.UNCERTAIN),
    ],
)
def test_a_sends_result(phase, task, skipped, messages, result):
    """Each send's result, from its phase, task and messages."""
    assert rows._result(phase, task, skipped, messages) == result


def test_status_and_the_action_matrix():
    """The spec's matrix: what each status offers, and why the rest wait."""
    values = report()
    sending = [{"result": rows.IN_PROGRESS}]
    failed = [{"result": rows.FAILED}]
    upcoming = object()
    assert rows.status(values, sending, upcoming) == rows.SENDING
    assert rows.status(values, failed, upcoming) == rows.ATTENTION
    paused = report(paused_ranges=[{"start": NOW.isoformat(), "end": None}])
    assert rows.status(paused, [], None) == rows.PAUSED
    assert rows.status(values, [], None) == rows.DONE
    assert rows.status(values, [{"result": rows.SENT}], upcoming) == rows.UPCOMING
    assert rows.actions(rows.UPCOMING, archived=False, editable=True) == {
        "preview": None,
        "test": None,
        "send_now": None,
        "pause": None,
        "delete": None,
        "edit": None,
    }
    assert rows.actions(rows.PAUSED, archived=False, editable=False) == {
        "preview": None,
        "test": None,
        "send_now": None,
        "resume": None,
        "delete": None,
    }
    done = rows.actions(rows.DONE, archived=False, editable=False)
    assert done["pause"] == rows.NOTHING_AHEAD and done["send_now"] is None
    # Preview reads only, so it is offered even while a send is busy (#2035),
    # and so is Send a test to me, which is never a send (#2036).
    busy = rows.actions(rows.SENDING, archived=False, editable=True)
    assert busy.pop("preview") is None and busy.pop("test") is None
    assert set(busy.values()) == {rows.IN_PROGRESS_REASON}
    stuck = rows.actions(rows.ATTENTION, archived=False, editable=True)
    assert stuck.pop("preview") is None and stuck.pop("test") is None
    assert set(stuck.values()) == {rows.ATTENTION_REASON}
    assert rows.actions(rows.UPCOMING, archived=True, editable=True) == {}


def test_a_stuck_send_offers_only_the_changes_that_cancel_it():
    """Edit and Delete cancel an email that the mail service never had; Send
    now and Pause ask for Try again now first (#3734)."""
    known = rows.actions(
        rows.ATTENTION, archived=False, editable=True, stuck=rows.RELEASABLE
    )
    assert known["edit"] is None and known["delete"] is None
    assert known["send_now"] == known["pause"] == rows.STUCK_REASON
    assert "Try again now" in str(rows.STUCK_REASON)
    # One that may have been taken once must be tried again or settled.
    unsure = rows.actions(
        rows.ATTENTION, archived=False, editable=True, stuck=rows.UNRELEASABLE
    )
    assert unsure.pop("preview") is None and unsure.pop("test") is None
    assert set(unsure.values()) == {rows.STUCK_REASON}
    # A send still in progress holds every change, whatever else failed.
    going = rows.actions(
        rows.SENDING, archived=False, editable=True, stuck=rows.RELEASABLE
    )
    assert going["edit"] == going["delete"] == rows.IN_PROGRESS_REASON


@pytest.mark.parametrize("kind", [rows.RELEASABLE, rows.UNRELEASABLE])
def test_an_older_stuck_send_needs_attention_too(kind):
    """The server counts every send, so the page does: a later send that went
    out, or a pause, does not hide an email that still waits for a person."""
    values = report()
    sent = [{"result": rows.SENT}]
    assert rows.status(values, sent, object(), stuck=kind) == rows.ATTENTION
    paused = report(paused_ranges=[{"start": NOW.isoformat(), "end": None}])
    assert rows.status(paused, sent, None, stuck=kind) == rows.ATTENTION
    # The newest send's own progress still comes first.
    going = [{"result": rows.IN_PROGRESS}]
    assert rows.status(values, going, object(), stuck=kind) == rows.SENDING


def _review_words(**context):
    """The review of a change or deletion of a report, in words, and what its
    status line says after Apply."""
    side = {"name": "Weekly", "recipients": [], "blocks": [], "schedule": []}
    html = render_to_string(
        "stewardship/report-email-review.html",
        {"change": {"name": "Weekly"}, "before": side, "after": side} | context,
    )
    (done,) = re.findall(r'data-review-done="([^"]*)"', html)
    return " ".join(re.sub(r"<[^>]+>", " ", html).split()), unescape(done)


def test_both_deletes_say_that_nothing_restores_the_report():
    """And that a pause stops it for a while: on the list and on Edit (#4372)."""
    said = "A deleted report email can't be restored. To stop it for a while, pause it"
    html = render_to_string(
        "stewardship/report-email-review.html",
        {"kind": "delete", "change": {"name": "Weekly"}, "preview": "signed"},
    )
    caution = html.split("data-irreversible-caution", 1)[1]
    assert f"{said} on Report emails instead." in unescape(caution)
    page = Path(report_email_views.__file__).parents[1] / (
        "accounts/templates/stewardship/report-emails.html"
    )
    text = page.read_text(encoding="utf-8")
    assert f'{said} instead." as delete_caution' in text
    assert "caution=delete_caution" in text


def test_the_review_says_what_becomes_of_a_failed_email():
    """Before and after an edit: the email is cancelled, and a send still in
    the schedule is made again, so nobody chooses Send now too (#3734). With
    no send owed, as after a failed Send now, nothing goes out (#3776)."""
    past = {"notices": [report_notice(When.NOW)], "sends": "now"}
    text, done = _review_words(kind="edit", releases=True, past=past)
    for words in (unescape(text), done):
        assert "cancelled" in words and "sent again at once" in words
        assert "still in" in words and "don't choose Send now as well" in words
    text, done = _review_words(kind="edit", releases=True)
    for words in (text, done):
        assert "cancelled" in words and "not sent again by itself" in words
        assert "at once" not in words and "don't" not in unescape(words)
    text, done = _review_words(kind="edit", releases=False)
    assert "Send now" not in text and done == "Report email changed."
    text, _done = _review_words(kind="delete", releases=True)
    assert "is cancelled too, and never sent" in text and "again" not in text
    text, _done = _review_words(kind="delete", releases=False)
    assert "failed" not in text


@pytest.mark.parametrize(
    ("messages", "kind"),
    [
        ([], None),
        ([("pending", False), ("delivered", False)], None),
        ([(STUCK, True), ("delivered", False)], rows.RELEASABLE),
        ([(STUCK, True), (STUCK, False)], rows.UNRELEASABLE),
    ],
)
def test_a_sends_stuck_emails_are_released_only_together(messages, kind):
    """One stuck email that may not be cancelled holds the whole send."""
    assert rows.stuck_kind(messages) == kind


@pytest.mark.parametrize("operation", changes.OPERATIONS)
@pytest.mark.parametrize(
    "found", [changes.IN_FLIGHT, rows.UNRELEASABLE, rows.RELEASABLE]
)
def test_an_open_send_refuses_each_change_that_would_not_settle_it(
    monkeypatch, operation, found
):
    """The server refuses exactly what the page greys, with what to do; only
    Edit and Delete go past a releasable send (#3734)."""
    if operation == "create":
        return
    monkeypatch.setattr(changes, "open_send", lambda identifier, mode: found)
    monkeypatch.setattr(changes, "report_records", lambda *args: [])

    def reached():
        """The first step after the check."""
        raise LookupError

    monkeypatch.setattr(changes, "database_now", reached)
    configuration = SimpleNamespace(
        mode="production", active_configuration=SimpleNamespace(digest="d")
    )
    passes = found == rows.RELEASABLE and operation in {"edit", "delete"}
    with pytest.raises(LookupError if passes else UserFacingDenied) as refusal:
        changes.build_review(
            None,
            None,
            (configuration,),
            SimpleNamespace(state="active", pk=ID),
            [{"operation": operation, "id": ID}],
            base_digest="d",
        )
    if not passes:
        waits = "Wait for it to finish" in str(refusal.value.refusal.fix)
        assert waits is (found == changes.IN_FLIGHT)


@pytest.mark.parametrize(
    "entries",
    [
        [],
        "pause",
        [{"operation": "edit", "id": ID}],
        [{"operation": "pause", "id": "not-an-id"}],
        [{"operation": "pause", "id": ID, "sends": ["2026-10-21"]}],
        [{"operation": "skip", "id": ID}],
        [{"operation": "skip", "id": ID, "send": "2026-10-21"}],
        [{"operation": "skip", "id": ID, "sends": "2026-10-21"}],
        [{"operation": "skip", "id": ID, "sends": []}],
        [{"operation": "skip", "id": ID, "sends": ["21 Oct"]}],
        [{"operation": "skip", "id": ID, "sends": ["2026-10-21", "2026-10-21"]}],
        [{"operation": "unskip", "id": ID, "sends": ["2026-10-1"]}],
        [{"operation": "skip", "id": ID, "sends": ["2026-10-21"] * 51}],
        [{"operation": "pause", "id": ID}, {"operation": "delete", "id": ID}],
    ],
)
def test_malformed_change_entries_are_unknown_requests(entries):
    """Only a crafted or stale request makes one: 400, nothing built."""
    with pytest.raises(UserFacingError):
        changes.parse_entries(entries)


def test_pause_and_resume_stamp_the_review_instant():
    """Pause opens an interval at the review's clock; Resume closes it."""
    values = report()
    opened = changes._pause(values, NOW)
    assert opened == [{"start": NOW.isoformat(), "end": None}]
    with pytest.raises(UserFacingError):
        changes._pause(report(paused_ranges=opened), NOW)
    later = datetime(2026, 10, 21, tzinfo=UTC)
    closed = changes._resume(report(paused_ranges=opened), later)
    assert closed == [{"start": NOW.isoformat(), "end": later.isoformat()}]
    with pytest.raises(UserFacingError):
        changes._resume(values, later)
    # A clock behind the pause's start cannot close it.
    with pytest.raises(UserFacingStale):
        changes._resume(report(paused_ranges=opened), NOW)


def test_change_rows_name_each_report_and_its_values():
    """Delete removes the record; Pause updates only its intervals."""
    records = {ID: report(name="Daily report")}
    patch, due, described = changes.change_rows(
        [{"operation": "delete", "id": ID}], records, NEW_YORK, NOW
    )
    assert patch == [{"operation": "remove", "section": "schedules", "id": ID}]
    assert due == [] and described[0]["name"] == "Daily report"
    patch, _due, _described = changes.change_rows(
        [{"operation": "pause", "id": ID}], records, NEW_YORK, NOW
    )
    assert patch[0]["values"] == {
        "paused_ranges": [{"start": NOW.isoformat(), "end": None}]
    }
    with pytest.raises(UserFacingError):
        changes.change_rows(
            [{"operation": "pause", "id": "00000000-0000-4000-8000-000000000002"}],
            records,
            NEW_YORK,
            NOW,
        )


def test_a_new_report_says_when_a_send_time_has_already_passed():
    """Planning then sends one email for such times at once, so the review
    does not say that nothing is sent before the first send time (#3740)."""

    def reviewed(when):
        """The New review's words, owing an email that goes out ``when``."""
        past = when and {"notices": [report_notice(when)], "sends": "now"}
        context = {"kind": "write", "change": {"name": "Weekly"}, "past": past}
        name = "stewardship/report-email-review.html"
        return render_to_string(name, context | {"preview": "signed"})

    nothing = "Nothing is sent until its first send time."
    text = reviewed(When.NOW)
    assert nothing not in text
    assert "One email for them goes out right after this change" in text
    assert "data-irreversible-caution" in text
    assert 'data-review-describedby="schedule-review-past"' in text
    assert 'data-review-title="Add this report email and send it now?"' in text
    text = reviewed(None)
    assert nothing in text and "data-review-accept" not in text
    assert "data-irreversible-caution" not in text


@pytest.fixture
def settled(monkeypatch):
    """A set of the slot keys that ``owes_send`` finds settled."""
    keys = set()
    monkeypatch.setattr(ownership, "replaced_send", lambda _id, _mode: False)
    monkeypatch.setattr(ownership, "settled_slots", lambda _id, _mode, among: keys)
    return keys


def test_a_change_owes_a_replaced_send_with_no_past_day_left(settled, monkeypatch):
    """The scheduler makes it again whatever the new schedule is (#3776)."""
    before = datetime(2026, 9, 1, tzinfo=UTC)
    asked = (ID, report(), NEW_YORK, "production", before)
    assert not ownership.owes_send(*asked)
    monkeypatch.setattr(ownership, "replaced_send", lambda _id, _mode: True)
    assert ownership.owes_send(*asked)


def test_a_change_owes_each_passed_send_that_nothing_settled(settled):
    """Any change of a report is a new revision, so one passed send time that
    nothing settled is made up for (#3776); a settled one, one still ahead
    and a skipped one are not."""
    values = report()
    passed = rows.plan(values, NEW_YORK).page(through=NOW).slots
    assert passed

    def owes(values=values, now=NOW):
        """Whether the change owes a send at ``now``."""
        return ownership.owes_send(ID, values, NEW_YORK, "production", now)

    assert owes()
    settled.update(slot.key for slot in passed[1:])
    assert owes()
    assert not owes(values | {"skip_dates": [passed[0].key]})
    settled.add(passed[0].key)
    assert not owes()
    settled.clear()
    assert not owes(now=datetime(2026, 9, 1, tzinfo=UTC))


def test_a_changed_report_says_what_goes_out_and_when():
    """Edit's review names the email its passed sends are owed, and when a
    pause holds it, says nothing goes out at once, a failed email's included
    (#3776). With none owed, its words are the usual ones."""

    def reviewed(when, sends="now", **context):
        """The review's drawn words, and what the status line then says."""
        past = when and {"notices": [report_notice(when)], "sends": sends}
        return _review_words(kind="write", past=past, **context)

    kept = "planned sends not started are made again from the new values."
    text, _done = reviewed(When.NOW)
    assert "One email for them goes out right after" in text and kept in text
    text, done = reviewed(When.RESUME, "later", releases=True)
    assert "goes out when mail resumes" in text and "at once" not in text + done
    assert "don't choose Send now as well" in unescape(text)
    assert "don't choose Send now as well" in done
    text, _done = reviewed(None)
    assert kept in text and "already passed" not in text


def test_a_change_of_a_paused_report_says_that_its_email_waits_for_resume():
    """Edit, with or without a failed email that it cancels (#3779)."""
    past = {"notices": [report_notice(REPORT_PAUSED)], "sends": "later"}
    past["waits_for_resume"] = True
    text, done = _review_words(kind="write", past=past)
    assert "One email for them waits while the report is paused" in text
    assert "at once" not in text and done == "Report email changed."
    text, done = _review_words(kind="write", past=past, releases=True)
    assert "at once" not in text and "by itself" not in done
    assert "made again after Resume: don't choose Send now as well" in done


def paused_report(**values):
    """A report paused at noon on its sending day, after that day's send."""
    return report(paused_ranges=[{"start": NOW.isoformat(), "end": None}], **values)


def test_a_paused_report_still_owes_its_earlier_sends_after_resume(settled):
    """What is owed from before the pause stays owed, and what falls inside
    it never is, while paused and after Resume alike (#3779)."""
    values, later = paused_report(), datetime(2026, 10, 23, 16, tzinfo=UTC)
    resumed = rows.resumed_values(values, later)
    assert rows.paused_since(values) == NOW and rows.paused_since(resumed) is None
    for state in (values, resumed):
        asked = (ID, state, NEW_YORK, "production", later)
        settled.clear()
        assert ownership.owes_send(*asked)
        settled.update(
            slot.key for slot in rows.plan(report(), NEW_YORK).page(through=NOW).slots
        )
        assert not ownership.owes_send(*asked)
    # Paused again: the closed pause is kept, so the same is still owed.
    again = resumed | {
        "paused_ranges": [
            *resumed["paused_ranges"],
            {"start": later.isoformat(), "end": None},
        ]
    }
    settled.clear()
    assert ownership.owes_send(ID, again, NEW_YORK, "production", later)
    settled.update(
        slot.key for slot in rows.plan(report(), NEW_YORK).page(through=NOW).slots
    )
    assert not ownership.owes_send(ID, again, NEW_YORK, "production", later)


def test_the_scheduler_makes_nothing_of_a_paused_report(monkeypatch):
    """Whatever it owes; once resumed the same questions find it (#3779)."""
    asked = []

    def definition(name, values):
        """A report definition whose current revision has ``values``."""
        return SimpleNamespace(
            pk=name,
            current_revision_id=name,
            current_revision=SimpleNamespace(values=values),
        )

    listed = []
    for model in ("TaskRun", "ReportEmailPreparation"):
        monkeypatch.setattr(ownership, model, MagicMock())
    found = MagicMock()
    found.objects.select_related().filter().exclude().order_by.return_value = listed
    monkeypatch.setattr(ownership, "ScheduleDefinition", found)
    monkeypatch.setattr(ownership, "connection", MagicMock())
    cursor = ownership.connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (True,)
    cursor.execute.side_effect = lambda _sql, given: asked.append(given[0])
    scope = SimpleNamespace(runtime=SimpleNamespace(mode="production"), instant=NOW)
    producer = ownership.ReportEmailProducer(UUID(ID))
    paused = definition("paused", paused_report())
    listed[:] = [paused]
    assert producer._due(UUID(int=1), scope, None) is None and asked == []
    # A paused report does not keep the next one from sending.
    other = definition("other", report())
    listed[:] = [paused, other]
    assert producer._due(UUID(int=1), scope, None) is other and asked == ["other"]
    resumed = definition("resumed", rows.resumed_values(paused_report(), NOW))
    listed[:] = [resumed]
    assert producer._due(UUID(int=1), scope, None) is resumed


def test_the_calendar_lists_no_catch_up_of_a_paused_report():
    """It reads nothing more to say so (no database here)."""
    record = {"id": ID, "values": paused_report()}
    given = (record, None, "production", NOW, [])
    assert schedule_calendar_views.owes_catch_up(*given) is False


def test_resume_says_what_it_sends():
    """One that Resume itself sends takes its own form and dialog; one that
    waits is said first; with none owed the words are the usual ones (#3779)."""
    upcoming = SimpleNamespace(due_at=datetime(2026, 10, 24, 11, tzinfo=UTC))

    def drawn(past, resumes=upcoming, **values):
        """The dialog's text for what Resume makes up for."""
        return rows._dialog_text(paused_report(**values), None, 1, resumes, past)

    usual = drawn(None)
    assert usual["resume_sends"] is usual["resume_waits_caution"] is False
    assert usual["resume_body"].startswith("Its next scheduled send is on ")
    # One that waits for a person's Resume of mail can still be stopped; one
    # that then goes out by itself cannot, which the dialog's caution says,
    # never its body (UI-R-024).
    for when, alone in (
        (When.RESUME, False),
        (When.TESTING_PAUSED, False),
        (When.PREPARING, True),
        (When.HELD, True),
        (When.TESTING_HELD, True),
        (None, True),
    ):
        waiting = report_notice(when, resuming=True)
        text = drawn({"sends": "later", "notices": [waiting]})
        assert text["resume_sends"] is False
        assert text["resume_waits_caution"] is alone
        assert text["resume_body"] == f"{waiting['text']} {usual['resume_body']}"
        assert " One email for them goes out " in text["resume_body"]
        assert "recalled" not in text["resume_body"]
    sends = {"sends": "now", "notices": [report_notice(When.NOW, resuming=True)]}
    text = drawn(sends)
    assert text["resume_sends"] and text["resume_body"] == usual["resume_body"]
    assert text["resume_waits_caution"] is False
    assert drawn(sends, content_required=True)["resume_body"].endswith(
        REPORT_MAY_BE_EMPTY
    )
    # A one-time report, or one whose schedule has ended, has no later send.
    assert drawn(sends, None)["resume_body"].startswith("No later send is ahead.")
    assert drawn(None, None)["resume_body"] == (
        "No later send is ahead. Sends missed while it was paused are not made."
    )
    # A report that is not paused offers no Resume, so nothing is said.
    text = rows._dialog_text(report(), None, 1, None)
    assert text["resume_body"] is None
    assert rows.resume_caution("production") == (
        "Send times of this report from before the pause have already passed. One "
        "email for them goes out right after this change is applied, to the "
        "recipients still owed it, and cannot be recalled."
    )
    assert "to the Testing recipient only" in rows.resume_caution("testing")


@pytest.mark.parametrize(
    ("said", "sends", "refused"),
    [
        ({"mode": "production", "sends": "now"}, "now", False),
        ({"mode": "production"}, "later", False),
        # Said that it sends, and now it waits: nothing unsaid goes out.
        ({"mode": "production", "sends": "now"}, "later", False),
        # Said that it waits, or nothing, and now it sends.
        ({"mode": "production"}, "now", True),
        ({}, "now", True),
        # Named the Testing recipient before go-live.
        ({"mode": "testing", "sends": "now"}, "now", True),
        ({"mode": "testing"}, "later", True),
        # Nothing is owed, so whatever was said, nothing goes out.
        ({"mode": "testing", "sends": "now"}, None, False),
        ({}, None, False),
    ],
)
def test_a_resume_that_sends_what_it_did_not_say_is_refused(said, sends, refused):
    """An open list's or a saved page's old words never send email (#3779)."""
    past = sends and {"sends": sends, "notices": []}
    if not refused:
        report_email_views.refuse_unsaid_send(said, past, "production")
        return
    with pytest.raises(UserFacingStale) as caught:
        report_email_views.refuse_unsaid_send(said, past, "production")
    assert caught.value.reason == "stale_page"


def test_only_a_resume_may_post_what_its_dialog_said():
    """``mode`` and ``sends`` are optional there and unknown elsewhere."""
    drawn = "base_digest=0&operation=resume&report=1"
    fields = report_email_views.CHANGE_FIELDS
    said = report_email_views.RESUME_FIELDS
    posted = report_email_views._posted
    assert set(posted(QueryDict(drawn), fields, said)) == fields
    values = posted(QueryDict(f"{drawn}&mode=testing&sends=now"), fields, said)
    assert (values["mode"], values["sends"]) == ("testing", "now")
    for query, optional in (
        (f"{drawn}&mode=testing", frozenset()),
        (f"{drawn}&mode=testing&mode=production", said),
    ):
        with pytest.raises(UserFacingError):
            posted(QueryDict(query), fields, optional)


def test_a_skip_names_sends_still_ahead(monkeypatch):
    """Each send of the report ahead is skipped and its time signed; one
    refused send refuses the whole skip."""
    monkeypatch.setattr(changes, "send_worked", lambda identifier, slot: False)
    records = {ID: report()}
    patch, due, described = changes.change_rows(
        [{"operation": "skip", "id": ID, "sends": ["2026-10-23", "2026-10-22"]}],
        records,
        NEW_YORK,
        NOW,
    )
    assert patch[0]["values"] == {"skip_dates": ["2026-10-22", "2026-10-23"]}
    assert sorted(due) == [
        datetime(2026, 10, 22, 11, tzinfo=UTC),
        datetime(2026, 10, 23, 11, tzinfo=UTC),
    ]
    assert [send["send"] for send in described[0]["sends"]] == [
        "2026-10-22",
        "2026-10-23",
    ]
    past = [{"operation": "skip", "id": ID, "sends": ["2026-10-22", "2026-10-19"]}]
    with pytest.raises(PermissionError):
        changes.change_rows(past, records, NEW_YORK, NOW)
    beyond = [{"operation": "skip", "id": ID, "sends": ["2026-12-01"]}]
    with pytest.raises(UserFacingError):
        changes.change_rows(beyond, records, NEW_YORK, NOW)
    skipped = {ID: report(skip_dates=["2026-10-22"])}
    with pytest.raises(UserFacingStale):
        changes.change_rows(
            [{"operation": "skip", "id": ID, "sends": ["2026-10-23", "2026-10-22"]}],
            skipped,
            NEW_YORK,
            NOW,
        )


def test_an_unskip_sends_skipped_sends_again(monkeypatch):
    """Unskip removes the skips of sends still ahead, keeping every other
    skip, past ones included; a send not skipped is a stale page (409), a
    past one or one with Production work is refused (403)."""
    worked = set()
    monkeypatch.setattr(changes, "send_worked", lambda identifier, slot: slot in worked)
    records = {ID: report(skip_dates=["2026-10-19", "2026-10-22", "2026-10-23"])}
    patch, due, described = changes.change_rows(
        [{"operation": "unskip", "id": ID, "sends": ["2026-10-22"]}],
        records,
        NEW_YORK,
        NOW,
    )
    assert patch[0]["values"] == {"skip_dates": ["2026-10-19", "2026-10-23"]}
    assert due == [datetime(2026, 10, 22, 11, tzinfo=UTC)]
    assert described[0]["operation"] == "unskip"
    with pytest.raises(UserFacingStale):
        changes.change_rows(
            [{"operation": "unskip", "id": ID, "sends": ["2026-10-24"]}],
            records,
            NEW_YORK,
            NOW,
        )
    with pytest.raises(PermissionError):
        changes.change_rows(
            [{"operation": "unskip", "id": ID, "sends": ["2026-10-19"]}],
            records,
            NEW_YORK,
            NOW,
        )
    worked.add("2026-10-23")
    with pytest.raises(PermissionError):
        changes.change_rows(
            [{"operation": "unskip", "id": ID, "sends": ["2026-10-22", "2026-10-23"]}],
            records,
            NEW_YORK,
            NOW,
        )


def test_a_resume_signs_the_first_send_it_makes():
    """Reviewed at 6:59 for a 7:00 send, Resume signs 7:00, so an Apply at
    7:05 is refused rather than sending late (#1464)."""
    from parishkit.stewardship.accounts.admin_editing import refuse_passed_sends

    seven = datetime(2026, 10, 21, 11, 0, tzinfo=UTC)  # 7:00 AM in New York
    reviewed = datetime(2026, 10, 21, 10, 59, tzinfo=UTC)
    paused = report(paused_ranges=[{"start": "2026-10-20T16:00:00+00:00", "end": None}])
    _patch, due, described = changes.change_rows(
        [{"operation": "resume", "id": ID}], {ID: paused}, NEW_YORK, reviewed
    )
    assert due == [seven] and described[0]["next_send"] == seven
    import parishkit.stewardship.accounts.admin_editing as editing

    original = editing.database_now
    editing.database_now = lambda: datetime(2026, 10, 21, 11, 5, tzinfo=UTC)
    try:
        with pytest.raises(UserFacingStale):
            refuse_passed_sends([moment.isoformat() for moment in due], None)
    finally:
        editing.database_now = original


def test_the_after_campaign_question_names_only_a_send_still_ahead():
    """Every morning until the day after the campaign's last day sends once
    after it ends; once that send is past, there is nothing to ask (A8)."""
    from parishkit.stewardship.reports.report_email_editor import (
        PRESETS,
        after_campaign,
    )

    values = report(schedule={"type": "repeat", **PRESETS["daily"], "time": "07:00:00"})
    late = after_campaign(values, NEW_YORK, NOW)
    # November 7, 2026, 7:00 AM in New York.
    assert late.due_at == datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
    assert after_campaign(values, NEW_YORK, late.due_at) is None


A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"


def light(index, name=None):
    """One listed send (``_listed``), as plain data the stub hydrates."""
    return {"id": index, "name": name}


@pytest.fixture
def listed(monkeypatch):
    """Report A with 30 sends, B with 2; records which sends were read whole."""
    read = []
    sends = {
        A: [
            light(index, "Weekly report" if index > 0 else None) for index in range(30)
        ],
        B: [light(100), light(101, "Old report")],
    }
    monkeypatch.setattr(rows, "_listed", lambda *_args: sends)

    def hydrated(chosen):
        """Mark each chosen send read whole, as ``_hydrated`` reads it."""
        read.append({key: [row["id"] for row in kept] for key, kept in chosen.items()})
        return {
            key: [row | {"whole": True} for row in kept] for key, kept in chosen.items()
        }

    monkeypatch.setattr(rows, "_hydrated", hydrated)
    return read


def test_past_sends_page_on_their_own_with_the_newest_kept(listed):
    """Each report pages by its own prefix; the newest send always comes too."""
    a, b = rows.sends_prefix(A), rows.sends_prefix(B)
    assert a == "s0000000000004000800000000000000a_"
    first = rows.paged_sends(1, "production", {})
    table = first[A]["table"]
    assert (table.count, table.pages, table.size) == (30, 2, rows.SENDS_PAGE)
    assert [row["id"] for row in table.rows] == list(range(25))
    assert first[A]["newest"] == {"id": 0, "name": None, "whole": True}
    # A deleted report is named by its newest named send.
    assert (first[A]["name"], first[B]["name"]) == ("Weekly report", "Old report")
    second = rows.paged_sends(
        1, "production", {f"{a}page": "2", "requested": "x"}, carry=[("send", "k")]
    )
    table = second[A]["table"]
    assert [row["id"] for row in table.rows] == list(range(25, 30))
    assert all(row["whole"] for row in table.rows)
    assert second[A]["newest"]["id"] == 0
    # Only the newest and the sends shown are read whole.
    assert listed[-1] == {A: [0, *range(25, 30)], B: [100, 100, 101]}
    # Each navigator keeps the others' choices and the carried ones, never
    # its own page or a one-time notice.
    assert table.carried == (("send", "k"),)
    assert second[B]["table"].carried == (("send", "k"), (f"{a}page", "2"))
    assert f"{b}page=1" in second[B]["table"].query(1)


def test_past_sends_refuse_a_malformed_choice_and_clamp_a_far_page(listed):
    """A size the navigator does not offer is refused; page 9 shows the last."""
    a = rows.sends_prefix(A)
    with pytest.raises(ValueError):
        rows.paged_sends(1, "production", {f"{a}size": "7"})
    with pytest.raises(ValueError):
        rows.paged_sends(1, "production", {f"{a}page": "-1"})
    assert rows.paged_sends(1, "production", {f"{a}page": "9"})[A]["table"].number == 2
    every = rows.paged_sends(1, "production", {f"{a}size": "all"})[A]["table"]
    assert len(every.rows) == 30


def test_only_past_sends_keys_are_navigator_choices():
    """The page and size keys of any report's navigator, and nothing else."""
    a = rows.sends_prefix(A)
    keys = {f"{a}page", f"{a}size", f"{a}sort", "requested", "sx_page", f"{a}page2"}
    assert rows.sends_parameters(keys) == {f"{a}page", f"{a}size"}


def test_a_past_sends_requests_line_is_what_its_email_said():
    """Stages for a send that kept them, "N open requests" before (#2331).

    A send that listed no request kept no list (its block drew the empty
    statement), so it shows no count and no stages, never "0 open
    requests"; one captured before 0196 kept no stages, so its count is
    shown as its email said it.
    """
    item = [ID, 1234, "A", "2026-10-20T16:00:00+00:00", "Call me"]
    staged = [
        {"block": "additional_information", "data": {"items": [item + ["to_handle"]]}}
    ]
    older = [{"block": "additional_information", "data": {"items": [item]}}]
    empty = [{"block": "additional_information", "data": None}]
    assert rows._list_stages(staged) == "To review 0 · To handle 1"
    assert (rows._list_stages(older), rows._list_count(older)) == (None, 1)
    assert (rows._list_stages(empty), rows._list_count(empty)) == (None, None)


def test_the_help_topic_says_how_often_the_list_updates():
    """The report-emails topic's "updates itself every N seconds" is the
    page's own re-read interval (data-reread-every), a guard for a number
    moved from the page's About panel into help (#3196)."""
    template = (
        Path(rows.__file__).parents[1]
        / "accounts/templates/stewardship/report-emails.html"
    ).read_text(encoding="utf-8")
    (every,) = re.findall(r'data-reread-every="(\d+)"', template)
    topic = (topics.DIRECTORY / "report-emails.md").read_text(encoding="utf-8")
    quoted = re.findall(r"updates itself every (\d+) seconds", " ".join(topic.split()))
    assert quoted == [str(int(every) // 1000)]


def test_send_now_waits_for_a_change_that_is_not_applied():
    """Until it is overdue (#4129), but always for one that removes a recipient; a
    send in progress is said first."""
    from parishkit.stewardship.accounts.change_waits import MailWait
    from parishkit.stewardship.jobs.delivery_reads import CHANGE_WAITING_TEXT
    from parishkit.stewardship.reports import report_email_list as listing
    from parishkit.stewardship.reports.report_email_manual import (
        RECIPIENT_REMOVED_TEXT,
    )

    late = MailWait(overdue=True)
    assert listing._send_waits(None, False) is None
    assert listing._send_waits(MailWait(), True) == CHANGE_WAITING_TEXT
    assert listing._send_waits(late, False) is None
    assert listing._send_waits(late, True) == RECIPIENT_REMOVED_TEXT
    assert listing._send_waits(None, True) == RECIPIENT_REMOVED_TEXT
    options = {"archived": False, "editable": True, "waits": CHANGE_WAITING_TEXT}
    offered = listing.actions(listing.UPCOMING, **options)
    assert offered["send_now"] == CHANGE_WAITING_TEXT and offered["edit"] is None
    offered = listing.actions(listing.SENDING, **options)
    assert offered["send_now"] == listing.IN_PROGRESS_REASON


def test_a_report_loses_a_recipient_to_a_change(monkeypatch):
    """By its own recipients, by a user who leaves the group, or by its deletion
    (#4129); an added recipient or another report takes nobody away."""
    from parishkit.stewardship.accounts import change_waits
    from parishkit.stewardship.reports import report_email_cohort
    from parishkit.stewardship.reports.report_email_cohort import (
        leaving_recipients,
        losing_recipients,
    )

    def document(recipients, *users):
        """A configuration with one report, or none, and these Administrators."""
        reports = [] if recipients is None else [recipients]
        return {
            "sections": {
                "login_rules": [
                    {
                        "id": user,
                        "values": {
                            "kind": "user",
                            "email": user,
                            "role": "administrator",
                        },
                    }
                    for user in users
                ],
                "schedules": [
                    {"id": "r", "values": {"kind": "report", "recipients": each}}
                    for each in reports
                ],
            }
        }

    monkeypatch.setattr(report_email_cohort, "_production", lambda: True)
    group, outside = {"group": "administrators"}, {"address": "c@example.net"}
    base = document([group, outside], "a@example.org", "b@example.org")
    for changed, losing in (
        (base, {}),
        (document([group], "a@example.org", "b@example.org"), {"r": {"c@example.net"}}),
        (document([group, outside], "a@example.org"), {"r": {"b@example.org"}}),
        (
            document(None, "a@example.org", "b@example.org"),
            {"r": {"a@example.org", "b@example.org", "c@example.net"}},
        ),
        (
            document(
                [group, outside, {"address": "d@example.net"}],
                "a@example.org",
                "b@example.org",
            ),
            {},
        ),
    ):
        documents = [base, base, changed]
        monkeypatch.setattr(
            change_waits, "queued_documents", lambda documents=documents: documents
        )
        assert losing_recipients() == losing
    # In Testing nobody but the Testing recipient gets a report.
    lost = [base, document(None)]
    monkeypatch.setattr(change_waits, "queued_documents", lambda: lost)
    assert set(losing_recipients()) == {"r"}

    # By its own address and report, a failed email that is not tried again (#4137).
    class Rows:
        """Three emails: to a removed recipient, a kept one and another report's."""

        @staticmethod
        def filter(outbox_id__in):
            """The rows of ``ReportEmailRecipient``."""
            rows = [
                ("removed", "b@example.org", "r"),
                ("kept", "a@example.org", "r"),
                ("elsewhere", "b@example.org", "s"),
            ]
            found = [row for row in rows if row[0] in outbox_id__in]
            return SimpleNamespace(values_list=lambda *names: found)

    monkeypatch.setattr(
        report_email_cohort, "ReportEmailRecipient", SimpleNamespace(objects=Rows)
    )
    emails = ["removed", "kept", "elsewhere"]
    removal = [base, document([group, outside], "a@example.org")]
    monkeypatch.setattr(change_waits, "queued_documents", lambda: removal)
    assert leaving_recipients(emails) == {"removed"}
    assert leaving_recipients(["kept"]) == set()
    monkeypatch.setattr(report_email_cohort, "_production", lambda: False)
    assert losing_recipients() == {} and leaving_recipients(emails) == set()
    monkeypatch.setattr(report_email_cohort, "_production", lambda: True)
    monkeypatch.setattr(change_waits, "queued_documents", lambda: [])
    assert losing_recipients() == {}
