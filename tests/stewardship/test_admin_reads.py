"""The read models of ``pk-stewardship admin`` and their documents (ADM-11 PR 3).

Pure tests: a golden document for each of the eight read models, built through
the same projection functions the commands use; an exact allowlist of every
member name each document may carry, at any depth, with a personal-data
pattern no member may match; the JSON conversion of instants and
identifiers; and when a ``--watch`` stops. The commands against a real
database are in database/test_admin_status_cli_postgresql.py.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship import admin_cli, admin_reads
from parishkit.stewardship.jobs.send_history import ListedSend, SendKey, SendRow
from parishkit.stewardship.jobs.send_progress import SendCounts, progress
from parishkit.stewardship.jobs.task_reads import task_metadata
from parishkit.stewardship.source.data_age import Connection
from parishkit.stewardship.source.refresh_status import FullRefreshStatus
from parishkit.stewardship.system_health import (
    BackupRequestStatus,
    DebugSwitchStatus,
    DropAcceptanceStatus,
    DropCount,
    Problem,
    Subject,
    SystemHealth,
    group_processes,
)

from .admin_cli_helpers.reads import (
    FORBIDDEN,
    REVIEWED_AT,
    SERIES,
    SERIES_RULE,
    members,
)
from .campaign_factory import campaign as campaign_record
from .campaign_factory import schedule as schedule_record

NOW = datetime(2054, 10, 5, 14, tzinfo=UTC)
CAMPAIGN = UUID("00000000-0000-4000-8000-000000000001")
# Accept this change once (ADM-13 PR 5b): an acceptance.
ACCEPTANCE = UUID("00000000-0000-4000-8000-0000000000a5")
TASK = UUID("00000000-0000-4000-8000-000000000002")
SCHEDULE = "00000000-0000-4000-8000-000000000003"
TEMPLATE = "00000000-0000-4000-8000-000000000004"
DEFINITION = UUID("00000000-0000-4000-8000-000000000005")
REVISION = UUID("00000000-0000-4000-8000-000000000006")


def iso(value):
    """An instant as documents print it."""
    return value.astimezone(UTC).isoformat()


def counts(**values):
    """A send's counts with fixed instants (finished unless overridden)."""
    base = dict(
        kind="initial",
        sent=8,
        failed=1,
        prepare_failed=0,
        uncertain=1,
        remaining=0,
        waiting=0,
        unreachable=2,
        not_needed=3,
        started_at=NOW - timedelta(minutes=30),
        last_settled_at=NOW - timedelta(minutes=10),
        recent=0,
        since=NOW - timedelta(minutes=15),
        now=NOW,
    )
    return SendCounts(**(base | values))


# The finished send above, as every send document shows it.
FINISHED_SEND = {
    "kind": "initial",
    "active": False,
    "paused": False,
    "stalled": False,
    "held": False,
    "total": 10,
    "done": 10,
    "percent": 100,
    "sent": 8,
    "failed": 1,
    "uncertain": 1,
    "remaining": 0,
    "unprepared": 0,
    "unplanned": 0,
    "waiting": 0,
    "unreachable": 2,
    "not_needed": 3,
    "workgroup_skipped": 0,
    "stopped": 0,
    "stopped_at": None,
    "rate_per_minute": 0.5,
    "started_at": iso(NOW - timedelta(minutes=30)),
    "last_settled_at": iso(NOW - timedelta(minutes=10)),
    "finished_at": iso(NOW - timedelta(minutes=10)),
    "finish_at": None,
    "minutes_left": None,
}


def status():
    """A Status built from a fixed home summary, with every section shown."""
    campaign = SimpleNamespace(
        pk=CAMPAIGN,
        state="active",
        version=7,
        delivery_paused=False,
        active_configuration=SimpleNamespace(
            name="Stewardship 2055",
            starts_at=NOW - timedelta(days=1),
            ends_at=NOW + timedelta(days=30),
        ),
    )
    data = {
        "campaign": campaign,
        "refreshed_at": NOW - timedelta(hours=1),
        "full_refresh": FullRefreshStatus(
            NOW - timedelta(hours=1),
            None,
            False,
            None,
            "daily",
            NOW,
            full_started_at=NOW - timedelta(hours=1, minutes=7),
            data_as_of=NOW - timedelta(hours=1, minutes=7),
            connection=Connection("working", NOW - timedelta(minutes=5)),
        ),
        # Members the page uses but the document must not copy are dropped.
        "next_mail": {
            "kind": "reminder",
            "due_at": NOW + timedelta(days=2),
            "subject": "x",
        },
        "families": {
            "active": 10,
            "eligible": 9,
            "responded": 4,
            "eligible_responded": 4,
            "participation": object(),
        },
        "unreachable": 1,
        "offsite_unset": True,
        "unfinished_keys": [{"target": "slack", "label": "x", "stopped": "y"}],
        "ministry_catalog": {
            "refreshes": [{}, {}],
            "missing": [{"name": "Choir"}],
            "retired": [],
            "campaign_id": CAMPAIGN,
        },
        "security_events": [{"target": "someone@example.org"}],
        "recent_failures": [
            {"id": TASK, "task_type": "source_refresh", "updated_at": NOW, "name": "x"}
        ],
    }
    return admin_reads.Status.build(
        SimpleNamespace(mode="production"),
        data,
        NOW,
        {
            "active": 1,
            "queued": 2,
            "running": 1,
            "retry_wait": 0,
            "abandoned": 0,
            "delivery_unknown": 0,
            "delivery_review": 0,
            "delivery_review_other": 0,
        },
        {"count": 3},
        4,
    )


def task_row(state="queued"):
    """A task run's columns, as task_reads reads them."""
    return SimpleNamespace(
        pk=TASK,
        root_id=TASK,
        parent_id=None,
        retry_sequence=0,
        task_type="source_refresh",
        state=state,
        action="created",
        version=1,
        attempt=0,
        initiated_by_id=None,
        phase="queued",
        progress_current=0,
        progress_total=4,
        created_at=NOW,
        updated_at=NOW,
        not_before=NOW,
        heartbeat_at=None,
        # Only a running task holds a lease.
        lease_expires_at=NOW + timedelta(minutes=1) if state == "running" else None,
    )


TASK_DOCUMENT = {
    "id": str(TASK),
    "root_id": str(TASK),
    "parent_id": None,
    "retry_sequence": 0,
    "type": "source_refresh",
    "state": "queued",
    "action": "created",
    "version": 1,
    "attempt": 0,
    "initiator_id": None,
    "progress": {"phase": "queued", "current": 0, "total": 4, "percent": 0.0},
    "created_at": iso(NOW),
    "updated_at": iso(NOW),
    "not_before": iso(NOW),
    "heartbeat_at": None,
    "lease_expires_at": None,
    "active": False,
}


def task_list():
    """One page of one queued task."""
    return admin_reads.TaskList(
        as_of=NOW,
        counts={
            "active": 0,
            "queued": 1,
            "running": 0,
            "retry_wait": 0,
            "abandoned": 0,
        },
        state="nonterminal",
        task_type=None,
        page=1,
        size=50,
        sort="-created",
        has_next=False,
        matching=1,
        matching_capped=False,
        tasks=[task_metadata(task_row(), NOW)],
    )


def task_show(state="queued"):
    """One task in ``state`` with one history event."""
    return admin_reads.TaskShow(
        as_of=NOW,
        task=task_metadata(task_row(state), NOW),
        latest_run_id=str(TASK),
        page=1,
        size=20,
        sort="-version",
        has_next=False,
        matching=1,
        matching_capped=False,
        events=[
            {
                "version": 1,
                "at": NOW,
                "action": "created",
                "state": "queued",
                "attempt": 0,
                "progress": {"phase": "queued", "current": 0, "total": 4},
            }
        ],
    )


def send_history():
    """One page holding one finished invitation."""
    row = SendRow(
        listed=ListedSend(
            key=SendKey(DEFINITION, REVISION, "production", 1),
            kind="initial",
            scheduled=NOW - timedelta(hours=1),
            number=None,
            replaced=False,
        ),
        current=True,
        earlier=False,
        send=progress(counts()),
        emails={"cancelled": 2},
    )
    return admin_reads.SendHistory(CAMPAIGN, 1, 1, 1, 25, [admin_reads.send_row(row)])


SERIES_CONFIGURATION = SimpleNamespace(
    active_configuration=SimpleNamespace(
        canonical_document={
            "sections": {
                "schedule_series": [
                    {
                        "id": SERIES,
                        "values": {
                            "campaign_id": str(CAMPAIGN),
                            "rule": SERIES_RULE,
                            "schedules": [SCHEDULE],
                        },
                    },
                    {
                        "id": "00000000-0000-4000-8000-0000000000a2",
                        "values": {
                            "campaign_id": "00000000-0000-4000-8000-0000000000ff",
                            "rule": SERIES_RULE,
                            "schedules": [SCHEDULE],
                        },
                    },
                ]
            }
        }
    )
)


def schedule_show():
    """The applied invitation schedule of a fixed draft."""
    owner = campaign_record()
    row = schedule_record(owner["id"], date="2054-10-02", template_version=TEMPLATE)
    row["id"] = SCHEDULE
    values = owner["values"]
    return admin_reads.ScheduleShow(
        campaign_id=CAMPAIGN,
        version="f" * 64,
        editable=True,
        window={
            "start_date": values["start_date"],
            "end_date": values["end_date"],
            "timezone": values["timezone"],
        },
        schedules=[admin_reads.schedule_entry(row, values, now=REVIEWED_AT)],
        series=admin_reads.campaign_series(SERIES_CONFIGURATION, CAMPAIGN),
    )


def system_health():
    """A System health read with a halted sender, a refused load and an incident.

    The off-site copy's translated message and the pause's reason and actor
    never reach the document.
    """
    processes = group_processes(
        [
            {
                "service": "mail-dispatch",
                "process": "main",
                "target": None,
                "started_at": NOW - timedelta(hours=1),
                "reported_at": NOW,
                "application_version": "1.4.2",
                "debug_logging": False,
                "sender_state": "halted",
                "sender_since": NOW - timedelta(minutes=5),
                "sender_until": None,
            }
        ],
        NOW,
    )
    return SystemHealth(
        checked_at=NOW,
        mode="production",
        problems=(
            Problem("sender_halted", (Subject("mail-dispatch", "main"),), at=NOW),
        ),
        processes=processes,
        missing_services=("scheduler",),
        versions=("1.4.2",),
        schema_current=True,
        delivery_paused=False,
        paused_at=None,
        send_active=False,
        planning_held=False,
        retry_waiting=2,
        retry_waiting_other=0,
        next_retry_at=NOW,
        daily_sent=9562,
        daily_limit=9550,
        daily_resume_at=NOW,
        incidents={"backup_rpo_breach": NOW},
        refresh=FullRefreshStatus(
            NOW, None, False, connection=Connection("working", NOW)
        ),
        refused_at=NOW,
        refused_counts=(DropCount("family", 1084, 612, 25, True),),
        backup_at=NOW,
        backup_key_matches=True,
        backup_bytes=2048,
        backup_version="1.4.2",
        backup_request=BackupRequestStatus(
            state="waiting",
            status="held",
            created_at=NOW,
            held_at=NOW,
            claimed_at=None,
            finished_at=None,
            failure_kind=None,
        ),
        offsite=SimpleNamespace(
            kind="uploaded", message="Copied.", at=NOW, last_copy_at=NOW
        ),
        debug_switch=DebugSwitchStatus(
            set_at=NOW, cleared_at=NOW, cleared_by="operator"
        ),
        drop_acceptance=DropAcceptanceStatus(
            id=ACCEPTANCE,
            created_at=NOW,
            expires_at=NOW + timedelta(hours=24),
            live=True,
        ),
    )


GOLDEN = {
    "status": (
        status,
        {
            "as_of": iso(NOW),
            "mode": "production",
            "campaign": {
                "id": str(CAMPAIGN),
                "name": "Stewardship 2055",
                "state": "active",
                "version": 7,
                "starts_at": iso(NOW - timedelta(days=1)),
                "ends_at": iso(NOW + timedelta(days=30)),
                "delivery_paused": False,
            },
            "source": {
                "refreshed_at": iso(NOW - timedelta(hours=1)),
                "full_succeeded_at": iso(NOW - timedelta(hours=1)),
                "full_failed_at": None,
                "full_failed_task_id": None,
                "full_running": False,
                "frequency": "daily",
                "next_full_at": iso(NOW),
                "full_started_at": iso(NOW - timedelta(hours=1, minutes=7)),
                "data_as_of": iso(NOW - timedelta(hours=1, minutes=7)),
                "connection": "working",
                "connection_at": iso(NOW - timedelta(minutes=5)),
                "overdue_full_at": None,
                "out_of_date": False,
                "late_minutes": None,
                "held_for_send": False,
                "resume_at": None,
                "catching_up": False,
            },
            "next_mail": {"kind": "reminder", "due_at": iso(NOW + timedelta(days=2))},
            "families": {
                "active": 10,
                "eligible": 9,
                "responded": 4,
                "eligible_responded": 4,
            },
            "unreachable_families": 1,
            "offsite_backup": {"state": "unset"},
            "unfinished_keys": [{"target": "slack"}],
            "ministry_catalog": {"refreshes": 2, "missing": 1, "retired": 0},
            "security_events": 1,
            "recent_failures": [
                {"id": str(TASK), "type": "source_refresh", "updated_at": iso(NOW)}
            ],
            "automation_notices": 4,
            "tasks": {
                "active": 1,
                "queued": 2,
                "running": 1,
                "retry_wait": 0,
                "abandoned": 0,
                "delivery_unknown": 0,
                "delivery_review": 0,
                "delivery_review_other": 0,
            },
            "presence": {"count": 3},
        },
    ),
    "task list": (
        task_list,
        {
            "as_of": iso(NOW),
            "counts": {
                "active": 0,
                "queued": 1,
                "running": 0,
                "retry_wait": 0,
                "abandoned": 0,
            },
            "state": "nonterminal",
            "task_type": None,
            "page": 1,
            "size": 50,
            "sort": "-created",
            "has_next": False,
            "matching": 1,
            "matching_capped": False,
            "tasks": [TASK_DOCUMENT],
        },
    ),
    "task show": (
        task_show,
        {
            "as_of": iso(NOW),
            "task": TASK_DOCUMENT,
            "latest_run_id": str(TASK),
            "page": 1,
            "size": 20,
            "sort": "-version",
            "has_next": False,
            "matching": 1,
            "matching_capped": False,
            "events": [
                {
                    "version": 1,
                    "at": iso(NOW),
                    "action": "created",
                    "state": "queued",
                    "attempt": 0,
                    "progress": {"phase": "queued", "current": 0, "total": 4},
                }
            ],
        },
    ),
    "system health": (
        system_health,
        {
            "checked_at": iso(NOW),
            "mode": "production",
            "problems": [
                {
                    "kind": "sender_halted",
                    "severity": "error",
                    "tiles": ["mail"],
                    "subjects": [
                        {"service": "mail-dispatch", "process": "main", "target": None}
                    ],
                    "at": iso(NOW),
                    "count": 0,
                    "message_id": None,
                }
            ],
            "processes": [
                {
                    "service": "mail-dispatch",
                    "process": "main",
                    "target": None,
                    "running": True,
                    "live": 1,
                    "version": "1.4.2",
                    "started_at": iso(NOW - timedelta(hours=1)),
                    "reported_at": iso(NOW),
                    "debug_logging": False,
                    "sender_state": "halted",
                    "sender_since": iso(NOW - timedelta(minutes=5)),
                    "sender_until": None,
                }
            ],
            "missing_services": ["scheduler"],
            "versions": ["1.4.2"],
            "schema_current": True,
            "delivery_paused": False,
            "paused_at": None,
            "send_active": False,
            "planning_held": False,
            "links_missing": False,
            "retry_waiting": 2,
            "retry_waiting_other": 0,
            "next_retry_at": iso(NOW),
            "daily_sent": 9562,
            "daily_limit": 9550,
            "daily_resume_at": iso(NOW),
            "incidents": [{"kind": "backup_rpo_breach", "since": iso(NOW)}],
            "refresh": {
                "full_succeeded_at": iso(NOW),
                "full_failed_at": None,
                "full_running": False,
                "full_started_at": None,
                "data_as_of": None,
                "connection": "working",
                "connection_at": iso(NOW),
                "overdue_full_at": None,
                "out_of_date": False,
                "held_for_send": False,
                "resume_at": None,
                "next_full_at": None,
            },
            "refused_at": iso(NOW),
            "refused_counts": [
                {
                    "measure": "family",
                    "before": 1084,
                    "after": 612,
                    "limit_percent": 25,
                    "failed": True,
                }
            ],
            "backup_at": iso(NOW),
            "backup_key_matches": True,
            "backup_bytes": 2048,
            "backup_version": "1.4.2",
            "backup_request": {
                "state": "waiting",
                "status": "held",
                "created_at": iso(NOW),
                "held_at": iso(NOW),
                "claimed_at": None,
                "finished_at": None,
                "failure_kind": None,
            },
            "offsite": {
                "state": "uploaded",
                "at": iso(NOW),
                "last_copy_at": iso(NOW),
            },
            "debug_switch": {
                "set_at": iso(NOW),
                "cleared_at": iso(NOW),
                "cleared_by": "operator",
            },
            # Who accepted is the page's alone, never the document's.
            "drop_acceptance": {
                "id": str(ACCEPTANCE),
                "created_at": iso(NOW),
                "expires_at": iso(NOW + timedelta(hours=24)),
                "live": True,
            },
        },
    ),
    "mail queue": (
        lambda: admin_reads.MailQueueRead(
            CAMPAIGN,
            "production",
            False,
            dict.fromkeys(("queued", "sending", "retry_wait", "paused"), 0),
            0,
            [
                {
                    "purpose": "initial",
                    "queued": 0,
                    "sending": 0,
                    "retry_wait": 0,
                    "paused": 0,
                }
            ],
            False,
            admin_reads._send_counts(progress(counts())),
        ),
        {
            "campaign_id": str(CAMPAIGN),
            "mode": "production",
            "paused": False,
            "counts": {"queued": 0, "sending": 0, "retry_wait": 0, "paused": 0},
            "other_mode_queued": 0,
            "kinds": [
                {
                    "purpose": "initial",
                    "queued": 0,
                    "sending": 0,
                    "retry_wait": 0,
                    "paused": 0,
                }
            ],
            "upcoming": False,
            "send": FINISHED_SEND,
        },
    ),
    "send history": (
        send_history,
        {
            "campaign_id": str(CAMPAIGN),
            "page": 1,
            "pages": 1,
            "count": 1,
            "size": 25,
            "sends": [
                {
                    "send": f"{DEFINITION}:{REVISION}:production:1",
                    "number": None,
                    "mode": "production",
                    "cycle": 1,
                    "scheduled_at": iso(NOW - timedelta(hours=1)),
                    "replaced": False,
                    "current": True,
                    "earlier": False,
                    "live": False,
                    "cancelled": 2,
                    "minutes": 20,
                    **FINISHED_SEND,
                }
            ],
        },
    ),
    "schedule show": (
        schedule_show,
        {
            "campaign_id": str(CAMPAIGN),
            "version": "f" * 64,
            "editable": True,
            "window": {
                "start_date": "2054-10-01",
                "end_date": "2054-10-31",
                "timezone": "America/New_York",
            },
            "schedules": [
                {
                    "id": SCHEDULE,
                    "kind": "initial",
                    "date": "2054-10-02",
                    "time": "09:00:00",
                    "weekday": None,
                    "subject": "Campaign invitation",
                    "template_version": TEMPLATE,
                    "comparison": False,
                    "skip_dates": [],
                    "resolved": [
                        {
                            "key": "once",
                            "due_at": "2054-10-02T13:00:00+00:00",
                        }
                    ],
                    "more": False,
                }
            ],
            "series": [{"id": SERIES, "rule": SERIES_RULE, "schedules": [SCHEDULE]}],
        },
    ),
}


def status_with_backup():
    """A Status whose off-site copy exists, for the backup members."""
    from parishkit.stewardship.accounts.backup_destination import OffsiteStatus

    return admin_reads.Status.build(
        SimpleNamespace(mode="testing"),
        {
            "campaign": None,
            "refreshed_at": None,
            "full_refresh": FullRefreshStatus(None, None, False),
            "offsite": OffsiteStatus("uploaded", "Copied.", NOW, NOW, "set-2054-10-05"),
        },
        NOW,
        None,
        None,
    )


# Further documents per command, so every allowlisted member appears in
# some document and the allowlist can be checked for equality.
EXTRA = {
    "status": [
        (
            status_with_backup,
            {
                "state": "uploaded",
                "at": iso(NOW),
                "last_copy_at": iso(NOW),
                "set_name": "set-2054-10-05",
            },
        )
    ],
}

# Every member name each document may carry, at any depth: the allowlist.
# A new member must be added here deliberately, after checking it carries
# no personal data.
SEND_MEMBERS = set(FINISHED_SEND)
TASK_MEMBERS = set(TASK_DOCUMENT) | {"phase", "current", "total", "percent"}
ALLOWED = {
    "system health": {
        "checked_at",
        "mode",
        "problems",
        "kind",
        # The problem's registry severity and the tiles that show it (#1214).
        "severity",
        "tiles",
        "subjects",
        # An unrecorded follow-up refusal's address count and its email's
        # internal id (#1201): no address or name.
        "count",
        "message_id",
        "service",
        "process",
        "target",
        "at",
        "processes",
        "running",
        "live",
        "version",
        "started_at",
        "reported_at",
        "debug_logging",
        "sender_state",
        "sender_since",
        "sender_until",
        "missing_services",
        "versions",
        "schema_current",
        "delivery_paused",
        "paused_at",
        "send_active",
        "planning_held",
        "links_missing",
        "retry_waiting",
        "retry_waiting_other",
        "next_retry_at",
        "daily_sent",
        "daily_limit",
        "daily_resume_at",
        "incidents",
        "since",
        "refresh",
        "full_succeeded_at",
        "full_failed_at",
        "full_running",
        "full_started_at",
        "data_as_of",
        "connection",
        "connection_at",
        "overdue_full_at",
        "out_of_date",
        "held_for_send",
        "resume_at",
        "next_full_at",
        "refused_at",
        "refused_counts",
        "measure",
        "before",
        "after",
        "limit_percent",
        "failed",
        "backup_at",
        "backup_key_matches",
        "backup_bytes",
        "backup_version",
        "backup_request",
        "status",
        "created_at",
        "held_at",
        "claimed_at",
        "finished_at",
        "failure_kind",
        "offsite",
        "state",
        "last_copy_at",
        "debug_switch",
        "set_at",
        "cleared_at",
        "cleared_by",
        "drop_acceptance",
        "id",
        "expires_at",
    },
    "status": {
        "as_of",
        "mode",
        "campaign",
        "id",
        "name",
        "state",
        "version",
        "starts_at",
        "ends_at",
        "delivery_paused",
        "source",
        "refreshed_at",
        "full_succeeded_at",
        "full_failed_at",
        "full_failed_task_id",
        "full_running",
        "frequency",
        "next_full_at",
        "full_started_at",
        "data_as_of",
        "connection",
        "connection_at",
        "overdue_full_at",
        "out_of_date",
        "held_for_send",
        "late_minutes",
        "resume_at",
        "catching_up",
        "next_mail",
        "kind",
        "due_at",
        "families",
        "active",
        "eligible",
        "responded",
        "eligible_responded",
        "unreachable_families",
        "offsite_backup",
        "at",
        "last_copy_at",
        "set_name",
        "unfinished_keys",
        "target",
        "ministry_catalog",
        "refreshes",
        "missing",
        "retired",
        "security_events",
        "recent_failures",
        "type",
        "updated_at",
        "automation_notices",
        "tasks",
        "queued",
        "running",
        "retry_wait",
        "abandoned",
        "delivery_unknown",
        "delivery_review",
        "delivery_review_other",
        "presence",
        "count",
    },
    "task list": {
        "as_of",
        "counts",
        "active",
        "queued",
        "running",
        "retry_wait",
        "abandoned",
        "state",
        "task_type",
        "page",
        "size",
        "sort",
        "has_next",
        "matching",
        "matching_capped",
        "tasks",
        *TASK_MEMBERS,
    },
    "task show": {
        "as_of",
        "task",
        "latest_run_id",
        "page",
        "size",
        "sort",
        "has_next",
        "matching",
        "matching_capped",
        "events",
        "at",
        *TASK_MEMBERS,
    },
    "mail queue": {
        "campaign_id",
        "mode",
        "paused",
        "counts",
        "queued",
        "sending",
        "retry_wait",
        "other_mode_queued",
        "kinds",
        "purpose",
        "upcoming",
        "send",
    }
    | SEND_MEMBERS,
    "send history": {
        "campaign_id",
        "page",
        "pages",
        "count",
        "size",
        "sends",
        "send",
        "number",
        "mode",
        "cycle",
        "scheduled_at",
        "replaced",
        "current",
        "earlier",
        "live",
        "cancelled",
        "minutes",
    }
    | SEND_MEMBERS,
    "schedule show": {
        "campaign_id",
        "version",
        "editable",
        "window",
        "start_date",
        "end_date",
        "timezone",
        "schedules",
        "id",
        "kind",
        "date",
        "time",
        "weekday",
        "subject",
        "template_version",
        "comparison",
        "skip_dates",
        "resolved",
        "key",
        "due_at",
        "more",
        # Remembered reminder series (#469) and their repeat rules.
        "series",
        "rule",
        "frequency",
        "start",
        "end",
        "weekdays",
    },
}


@pytest.mark.parametrize("command", sorted(GOLDEN))
def test_each_document_is_its_golden_projection(command):
    """The exact document, from the same projection functions the commands use."""
    build, expected = GOLDEN[command]
    assert build().to_document() == expected


@pytest.mark.parametrize("command", sorted(GOLDEN))
def test_each_documents_members_are_exactly_its_allowlist(command):
    """Across its documents, a command's members at any depth equal its allowlist.

    Equality, not inclusion: an allowlisted member that no document shows
    would go unchecked, so every one appears in a golden or extra document.
    No allowlisted name matches the personal-data pattern; ``name`` (the
    campaign's) and ``subject`` (a schedule's email subject) are
    configuration, never a Family's.
    """
    documents = [GOLDEN[command][0]().to_document()]
    for build, expected in EXTRA.get(command, []):
        document = build().to_document()
        assert document["offsite_backup"] == expected
        documents.append(document)
    found = {name for document in documents for name in members(document)}
    assert found == ALLOWED[command], command
    for name in ALLOWED[command]:
        assert FORBIDDEN.search(name) is None, (command, name)
    text = json.dumps(documents)
    assert "@" not in text and "Choir" not in text


def test_every_command_has_a_golden_document_and_an_allowlist():
    """The nine read commands, no more and no fewer.

    ``system backup-now`` (ADM-13 PR 3b) is catalogued with PR 3's System
    health group but changes state, so it has no golden read document. Nor
    has a preview such as ``system refresh-accept-preview`` (PR 5b, any
    command whose result has ``preview``): it prints a signed binding
    (``preview.token``), which this allowlist's
    personal-data pattern refuses; tests/stewardship/test_system_health.py
    checks its document.
    """
    reads = {
        spec.name
        for spec in admin_cli.COMMANDS
        if spec.pr == 3
        and not spec.changes_state
        and "preview" not in spec.result_fields
    }
    assert reads == set(GOLDEN) == set(ALLOWED)


def test_sections_the_reader_cannot_see_are_none():
    """A summary without a section (no capability) leaves its member None."""
    model = admin_reads.Status.build(
        SimpleNamespace(mode="testing"),
        {
            "campaign": None,
            "refreshed_at": None,
            "full_refresh": FullRefreshStatus(None, None, False),
        },
        NOW,
        None,
        None,
    )
    document = model.to_document()
    for name in (
        "campaign",
        "next_mail",
        "families",
        "offsite_backup",
        "tasks",
        "security_events",
        "automation_notices",
        "presence",
    ):
        assert document[name] is None, name


def queue_read(send=None, *, upcoming=False, queued=0):
    """A ``mail queue`` document with ``queued`` emails waiting, else empty."""
    tally = {"queued": queued, "sending": 0, "retry_wait": 0, "paused": 0}
    return admin_reads.MailQueueRead(
        CAMPAIGN, "production", False, tally, 0, [], upcoming, send
    )


def test_when_a_mail_queue_watch_stops():
    """A running send or a queued email keeps a watch going; nothing stops it."""
    running = progress(counts(remaining=5, recent=5, last_settled_at=None))
    model = queue_read(admin_reads._send_counts(running))
    assert model.to_document()["send"]["rate_per_minute"] == float(Decimal("0.3"))
    assert not model.terminal
    finished = GOLDEN["mail queue"][0]()
    assert finished.terminal
    assert queue_read().terminal
    # A Production send about to start keeps the watch going, and so does a
    # queued email of any kind (#1562).
    assert not queue_read(upcoming=True).terminal
    assert not queue_read(queued=1).terminal


def test_task_show_stops_once_the_task_is_terminal():
    """Queued, running and waiting tasks are followed; finished ones are not."""
    assert not task_show("running").terminal and not task_show("retry_wait").terminal
    assert task_show("succeeded").terminal and task_show("failed").terminal
    assert admin_reads.TaskList.terminal


def test_catalog_result_fields_are_each_models_fields():
    """The catalog lists exactly the projection's top-level members."""
    entries = {entry["name"]: entry for entry in admin_cli.catalog()}
    for command, (build, _) in GOLDEN.items():
        assert entries[command]["result_fields"] == list(build().field_names())


@pytest.mark.parametrize(
    "value,expected",
    [
        (datetime(2054, 10, 5, 9, tzinfo=UTC), "2054-10-05T09:00:00+00:00"),
        (date(2054, 10, 5), "2054-10-05"),
        (TASK, str(TASK)),
        (Decimal("12.5"), 12.5),
        ((1, [TASK]), [1, [str(TASK)]]),
        ({"a": None}, {"a": None}),
    ],
)
def test_plain_converts_instants_and_identifiers(value, expected):
    """Instants in UTC ISO 8601, UUIDs as strings, containers member by member."""
    assert admin_reads.plain(value) == expected


def test_a_local_instant_is_printed_in_utc():
    """An instant from another zone is converted, never printed as local time."""
    from zoneinfo import ZoneInfo

    local = datetime(2054, 10, 5, 9, tzinfo=ZoneInfo("America/New_York"))
    assert admin_reads.plain(local) == "2054-10-05T13:00:00+00:00"


def test_a_system_health_watch_stops_once_everything_is_working():
    """Problems keep a watch going; none ends it."""
    assert not system_health().terminal
    healthy = system_health()
    assert SystemHealth(**{**healthy.__dict__, "problems": ()}).terminal
