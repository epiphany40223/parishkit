"""Background work and its task page in each state (#3074).

The list with no task, with one task in every state and with a choice that
matches none, and a task's page in each state and with each Retry panel, as
``jobs.views`` builds them. The names and phases are real ones but for one
task type and phase this version has no words for, which the page shows by
their internal names: long values with no space to break at.
"""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.campaign_wizard import task_stages
from parishkit.stewardship.accounts.change_waits import EarlierChange, MailWait
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.help import rendering
from parishkit.stewardship.jobs.models import TASK_STATES
from parishkit.stewardship.jobs.queue_wait import QueueWait
from parishkit.stewardship.jobs.task_reads import EVENT_SORTING, TASK_SORTING
from parishkit.stewardship.jobs.task_wording import RETRY_REASONS, phase_words
from parishkit.stewardship.jobs.views import TASK_NAMES
from parishkit.stewardship.web.contracts import PageWindow
from parishkit.stewardship.web.tables import window_table

# A type and a phase added after this version's words (views.TASK_NAMES,
# task_wording.PHASES), each as long as its column holds.
UNNAMED = "quarterly_" + "reconciliation_" * 3 + "preparation"
UNNAMED_PHASE = "reconciling_" * 4 + "records"
# The list and a refresh's page drawn with their Help control (#3196).
HELP_LIST = "/page-help/background"
HELP_TASK = "/page-help/background-task"
# The list's rows: type, state, phase, current, total, whether it has a
# heartbeat, and the refresh's kind.
ROWS = [
    ("outbox_delivery", "queued", "unspecified", 0, 0, False, None),
    ("source_refresh", "running", "fetching", 1000, 4000, True, "Full refresh"),
    ("family_mail_prepare", "retry_wait", "preparing", 120, 1031, True, None),
    ("report_export", "abandoned", "rendering", 3, 7, True, None),
    ("census_publication", "succeeded", "verifying", 36, 36, True, None),
    ("report_export_cleanup", "failed", "compacting", 0, 1, True, None),
    ("report_email_prepare", "cancelled", "unspecified", 0, 0, False, None),
    (UNNAMED, "running", UNNAMED_PHASE, 1234567, 12345678, True, None),
]
# A task's history, oldest first: every action, with its state and progress.
HISTORY = [
    ("created", "queued", "unspecified", 0, 0),
    ("claim", "running", "starting", 0, 0),
    ("progress", "running", "preparing", 400, 1031),
    ("heartbeat", "running", "preparing", 400, 1031),
    ("lease_expired", "abandoned", "preparing", 400, 1031),
    ("recovery_retry", "retry_wait", "preparing", 400, 1031),
    ("claim", "running", "starting", 0, 0),
    ("retryable_failure", "retry_wait", UNNAMED_PHASE, 1000, 1031),
]


def progress(phase, current, total):
    """A progress record, as the views add its display."""
    return {
        "phase": phase,
        "current": current,
        "total": total,
        "display": Percentage(current, total),
    }


def components(context, admin):
    """Every state, by its path."""
    now = context["server_now"]
    page = context | {"admin_chrome": admin}

    def listing(rows, state, counts, **extra):
        """The list showing ``rows`` under Task state ``state``."""
        tasks = [
            {
                "id": UUID(int=30740 + number),
                "type": kind,
                "name": TASK_NAMES.get(kind, kind),
                "refresh_label": label,
                "state": shown,
                "phase_text": phase_words(kind, phase),
                "progress": progress(phase, current, total),
                "heartbeat_at": now.isoformat() if beat else None,
                "created_at": (now - timedelta(minutes=number)).isoformat(),
            }
            for number, (kind, shown, phase, current, total, beat, label) in enumerate(
                rows
            )
        ]
        table = window_table(
            PageWindow(1, 50),
            tasks,
            False,
            total=(len(tasks), False),
            sorting=TASK_SORTING,
            sort=TASK_SORTING.default,
        )
        names = ("active", "queued", "retry_wait", "abandoned")
        return render_to_string(
            "stewardship/background.html",
            page
            | {
                "work": {"counts": dict(zip(names, counts, strict=True))},
                "states": ("nonterminal", "all", *TASK_STATES),
                "selected_state": state,
                "table": table,
            }
            | extra,
        )

    change = MailWait(
        1,
        "/mail/sent/1/",
        earlier=EarlierChange(now, url="/admin/changes/1/"),
        request_id=UUID(int=4),
    )

    def task(kind, state, steps, *, active=True, label=None, latest=None, **extra):
        """The page of a task of ``kind`` in ``state``, whose history is
        ``steps``, ``latest`` the newest retry's id when that is another
        run."""
        refresh = kind == "source_refresh"
        phase, current, total = steps[-1][2:] if steps else ("unspecified", 0, 0)
        identifier = UUID(int=30760)
        events = [
            {
                "version": version,
                "at": now.isoformat(),
                "action": action,
                "state": then,
                "phase_text": phase_words(kind, step),
                "progress": progress(step, done, out_of),
            }
            for version, (action, then, step, done, out_of) in enumerate(steps, 1)
        ]
        values = {
            "is_refresh": refresh,
            "stages": task_stages({"state": state, "progress": {"phase": phase}})
            if refresh
            else None,
            "refresh_label": label,
            "phase_text": phase_words(kind, phase),
            "task": {
                "id": identifier,
                "name": TASK_NAMES.get(kind, kind),
                "type": kind,
                "state": state,
                "active": active,
                "attempt": 2,
                "retry_sequence": 0,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
                "progress": progress(phase, current, total),
            },
            "work": {"events": events, "latest_run_id": latest or identifier},
            "history": window_table(
                PageWindow(1, 20),
                events[::-1],
                False,
                total=(len(events), False),
                sorting=EVENT_SORTING,
                sort=EVENT_SORTING.default,
            ),
        }
        return render_to_string(
            "stewardship/background-task.html", page | values | extra
        )

    def helped(anchor):
        """The chrome with the Help control, opening Background work at
        ``anchor`` (its top when None)."""
        return admin | {"page_help": rendering.topic_url("background-work", anchor)}

    def boundary(kind, refusal):
        """The failed start or close, as ``views._boundary_retry`` words it."""
        lost = [
            ("lease_expired", "abandoned", "starting", 0, 0),
            ("recovery_retry", "retry_wait", "starting", 0, 0),
            ("claim", "running", "starting", 0, 0),
        ]
        steps = [*HISTORY[:2], *lost, lost[0]]
        steps.append(("recovery_fail", "failed", "starting", 0, 0))
        key = None if refusal else str(UUID(int=4))
        found = {"kind": kind, "refusal": refusal, "key": key}
        return task("campaign_boundary", "failed", steps, boundary=found)

    mail, refresh = "family_mail_prepare", "source_refresh"
    failed = [*HISTORY, ("permanent_failure", "failed", "preparing", 1000, 1031)]
    downloading = [
        ("created", "queued", "unspecified", 0, 0),
        ("progress", "running", "fetching", 0, 0),
    ]
    pages = {
        # The list: nothing to do, every state, and a choice with no match.
        "/background-none": listing([], "nonterminal", (0, 0, 0, 0)),
        "/background-states": listing(ROWS, "all", (2, 1, 1, 1)),
        "/background-filtered": listing([], "cancelled", (2, 1, 1, 1)),
        HELP_LIST: listing(ROWS, "all", (2, 1, 1, 1), admin_chrome=helped(None)),
        # A task's page in each state.
        "/background-task-queued": task(
            "report_export",
            "queued",
            HISTORY[:1],
            wait=QueueWait(
                since=now - timedelta(minutes=3),
                waited="3 minutes",
                blocker="a ParishSoft refresh",
                blocker_started=now - timedelta(minutes=4),
            ),
        ),
        "/background-task-running": task(mail, "running", HISTORY[:3]),
        "/background-task-lost": task(mail, "running", HISTORY[:3], active=False),
        "/background-task-waiting": task(
            mail, "retry_wait", HISTORY, retry_text=RETRY_REASONS["retryable_failure"]
        ),
        "/background-task-stopped": task(mail, "abandoned", HISTORY[:5]),
        "/background-task-succeeded": task(
            mail,
            "succeeded",
            [*HISTORY[:3], ("complete", "succeeded", "draining", 1031, 1031)],
        ),
        "/background-task-failed": task(UNNAMED, "failed", failed),
        "/background-task-retried": task(mail, "failed", failed, latest=UUID(int=1)),
        "/background-task-cancelled": task(
            mail,
            "cancelled",
            [*HISTORY[:1], ("safe_cancel", "cancelled", "unspecified", 0, 0)],
        ),
        # A ParishSoft refresh, with its stage boxes.
        "/background-task-downloading": task(
            refresh, "running", downloading, label="Full refresh"
        ),
        HELP_TASK: task(
            refresh,
            "running",
            downloading,
            label="Full refresh",
            admin_chrome=helped("task"),
        ),
        "/background-task-refresh-failed": task(
            refresh,
            "failed",
            [*downloading, ("permanent_failure", "failed", "staging", 2000, 4000)],
            label="Full refresh",
        ),
        # Each Retry panel; the export cleanup's is /export-cleanup-task.
        "/background-task-retry-mail": task(
            mail, "failed", failed, family_preparation_retry_key=str(UUID(int=2))
        ),
        # The same while a change to the email waits, and once it is overdue (#4129).
        "/background-task-retry-waits": task(
            mail,
            "failed",
            failed,
            family_preparation_retry_key=str(UUID(int=2)),
            retry_change=change,
        ),
        "/background-task-retry-late": task(
            mail,
            "failed",
            failed,
            family_preparation_retry_key=str(UUID(int=2)),
            retry_change=replace(change, overdue=True),
        ),
        "/background-task-retry-report": task(
            "report_email_prepare",
            "failed",
            failed,
            digest_retry_key=str(UUID(int=3)),
            digest_retry_route="admin:retry_report_email",
        ),
        # The campaign's failed start or close (#4074): its Retry, or why not.
        "/background-task-retry-start": boundary("start", None),
        "/background-task-retry-close": boundary("close", None),
        "/background-task-close-done": boundary("close", "done"),
        "/background-task-close-replaced": boundary("close", "replaced"),
        "/background-task-close-held": boundary("close", "held"),
        "/background-task-close-queued": task(
            "campaign_boundary",
            "queued",
            [("explicit_retry", "queued", "unspecified", 0, 0)],
        ),
        # The delivery commands' refusal as their views answer it: no Admin
        # chrome, since an unavailable database must not be read again to
        # draw it, and a way back to the page the form was on.
        "/delivery-error-bare": render_to_string(
            "stewardship/delivery-error.html",
            {
                "message": "This information changed. Reload before trying again.",
                "back": "/admin/mail/sent/",
            },
        ),
    }
    return {path: ("text/html", body) for path, body in pages.items()}
