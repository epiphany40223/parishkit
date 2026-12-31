"""Render the real Mail queue templates with sample counts (#413, #1562).

The Mail queue page carries the Family send panel that was the Family email
progress page; these components give it a small queue of every kind too.
The STOP_* pages are Stop this send's steps (#531), and the REST_* pages
Send to the rest's (#2546): the page each step's POST answers with, which
test_send_progress.py serves for the POST.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.family_send_rest_commands import (
    RestPreview,
    RestRequest,
)
from parishkit.stewardship.accounts.family_send_stop_commands import (
    StopPreview,
    caution,
)
from parishkit.stewardship.help import rendering
from parishkit.stewardship.jobs.delivery_metadata import other_mode
from parishkit.stewardship.jobs.mail_queue import (
    QUEUE_PURPOSES,
    KindCounts,
    QueueCounts,
)
from parishkit.stewardship.jobs.mail_queue_views import (
    GIVE_UP_MILLISECONDS,
    POLL_MILLISECONDS,
    _announcement,
    _tiles,
)
from parishkit.stewardship.jobs.send_progress import RATE_WINDOW, SendCounts, progress
from parishkit.stewardship.jobs.send_rest_offer import RestOffer

PAGE = "/mail-queue"
# #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/mail-queue"
FINISHED = "/mail-queue-finished"
STATUS = "/mail-queue/status"
# The running send in Testing mode, with its Testing warning (#2999), and
# its poll, which reads the same running send.
TESTING = "/mail-queue-testing"
TESTING_STATUS = "/mail-queue-testing/status"
# Stop this send (#531): the running page, its polls before and after the
# stop, and the answers to Stop this send (the preview) and its Confirm.
# Cancel is answered with STOP_PAGE itself. The test serves these bodies at
# the page's real address (live_status_components already serves another
# page there), since a step's form posts there and ui-v1.js swaps an answer
# in place only when it is the same page.
STOP_PAGE = "/mail-queue-stop"
STOP_STATUS = "/mail-queue-stop/status"
STOPPED_STATUS = "/mail-queue-stop/stopped-status"
# A poll of the running send that makes the panel taller: a Held line comes.
STOP_TALLER_STATUS = "/mail-queue-stop/taller-status"
# Go-live's mail preparation (#3724): the running send's page while it is
# unfinished, and once it has failed, each with the greyed Stop this send,
# and the poll that brings the failure. Both pages poll STOP_STATUS.
PREPARING_PAGE = "/mail-queue-preparing"
PREPARE_FAILED_PAGE = "/mail-queue-prepare-failed"
PREPARE_FAILED_STATUS = "/mail-queue-prepare-failed/status"
# The Family send panel in each of its states (#3724): a send in progress,
# then none in progress. Stopped's time is as wide as a real one gets.
SEND_STATES = {
    state: f"/mail-queue-state/{state}"
    for state in ("sending", "preparing", "failed", "paused", "held", "stopped")
}
IDLE_STATES = {
    state: f"/mail-queue-state/idle-{state}"
    for state in ("none", "waiting", "preparing", "failed")
}
STOP_PREVIEW = "/mail-queue-stop/preview"
STOP_DONE = "/mail-queue-stop/done"
# Send to the rest (#2546): the page with a stopped send, its polls before
# and after the confirmation (the change then waits for the installer, so
# the offer line says it is being applied, with no button), and the answers
# to the preview and its confirm. Keep it stopped is answered with
# REST_PAGE itself. REST_OFFERS holds the page with the offer line in each
# of its other states, REST_BLOCKED a preview with nothing to confirm for
# each reason, and REST_REFUSED a refused confirmation.
REST_PAGE = "/mail-queue-rest"
REST_STATUS = "/mail-queue-rest/status"
REST_PENDING_STATUS = "/mail-queue-rest/pending-status"
PAUSED_PAGE = "/mail-queue-paused"
PAUSED_STATUS = "/mail-queue-paused/status"
REST_PREVIEW = "/mail-queue-rest/preview"
REST_DONE = "/mail-queue-rest/done"
REST_REFUSED = "/mail-queue-rest/refused"
REST_STATES = ("pending", "changing", "notdue", "sending", "unknown", "nobody", "rule")
REST_OFFERS = {state: f"/mail-queue-rest/offer-{state}" for state in REST_STATES}
REST_REASONS = ("changing", "notdue", "sending", "unknown", "nobody", "rule")
REST_BLOCKED = {reason: f"/mail-queue-rest/blocked-{reason}" for reason in REST_REASONS}
# A page with no stopped send to offer: the offer line's space is empty.
REST_NONE = "/mail-queue-rest/none"
# The offer line's stop, as the browser shows it in Los Angeles (the browser
# tests' zone): "September 28, 2026 at 11:30 AM PDT" in the default date
# format, as wide as a real time gets in DejaVu (the longest month name, a
# two-digit day and hour, and AM, wider than PM), so the slot is measured
# against its widest words (#2956). The pending request and a not-due
# send's time are a day later, as wide. Only the offer line uses these; the
# rest of the page keeps the shared fixture clock.
REST_STOPPED_AT = datetime(2026, 9, 28, 18, 30, tzinfo=UTC)
REST_LATER_AT = REST_STOPPED_AT + timedelta(days=1)
STOPPER = Actor("Administrator, IT", "itadmin@example.org")
# A launch in flight: invitations queued, sending and retrying, one daily
# report waiting, and a Testing email left over in the other mode.
QUEUE = QueueCounts(
    mode="production",
    kinds=tuple(
        KindCounts(
            purpose,
            *{"initial": (590, 4, 6, 0), "daily_digest": (1, 0, 0, 0)}.get(purpose, ()),
        )
        for purpose in QUEUE_PURPOSES
    ),
    other_mode_queued=1,
)
EMPTY = QueueCounts(
    mode="production",
    kinds=tuple(KindCounts(purpose) for purpose in QUEUE_PURPOSES),
)


def queue_values(send, queue=QUEUE):
    """The template values the Mail queue view adds for ``send`` and ``queue``."""
    return {
        "campaign": SimpleNamespace(pk=UUID(int=413)),
        "testing": False,
        "paused": False,
        "queue": queue,
        "tiles": _tiles(queue, False),
        "other_mode": other_mode(queue.mode),
        "send": send,
        "upcoming": False,
        # As the view does: keep checking whenever the system is available.
        "follow": True,
        "announcement": _announcement(send),
        "poll_interval": POLL_MILLISECONDS,
        "give_up": GIVE_UP_MILLISECONDS,
    }


def _send(now, **values):
    """A launch-size invitation send observed at ``now``."""
    counts = SendCounts(
        **{
            "kind": "initial",
            "sent": 480,
            "failed": 10,
            "uncertain": 10,
            "prepare_failed": 0,
            "remaining": 600,
            "waiting": 0,
            "unreachable": 3,
            "not_needed": 7,
            "started_at": now - timedelta(minutes=10),
            "last_settled_at": None,
            "recent": 500,
            "since": now - RATE_WINDOW,
            "now": now,
        }
        | values
    )
    return progress(counts)


def status(now, **values):
    """The polled status fragment for a send with these counts."""
    return render_to_string(
        "stewardship/mail-queue-status.html", queue_values(_send(now, **values))
    )


def components(context, admin):
    """The running page (polling a finished fragment) and the finished page."""
    now = context["server_now"]
    running = _send(now)
    finished = _send(
        now,
        sent=1080,
        remaining=0,
        recent=0,
        last_settled_at=now - timedelta(minutes=1),
    )
    chrome = admin | {
        "sections": [
            {
                "key": "mail",
                "label": "Mail and Family portal",
                "current": True,
                "items": [{"url": PAGE, "label": "Mail queue", "current": "page"}],
            }
        ],
        "breadcrumbs": [
            {"label": "Home", "url": "/home"},
            {"label": "Mail and Family portal", "url": PAGE},
            {"label": "Mail queue", "url": None},
        ],
    }

    def values(send, queue=QUEUE, **extra):
        """Template context the view would build for ``send`` and ``queue``."""
        return context | {"admin_chrome": chrome} | queue_values(send, queue) | extra

    # The send once stopped: the emails cancelled, and none left to stop.
    stopped = _send(now, remaining=10, stopped=590, stopped_at=now, last_settled_at=now)
    preview = StopPreview(
        campaign_id=UUID(int=413),
        definition_id=UUID(int=531),
        revision_id=UUID(int=532),
        kind="initial",
        mode="production",
        cycle=1,
        due_at=now - timedelta(minutes=15),
        expires_at=now + timedelta(minutes=5),
        impact={
            "skipped": 590,
            "cancelled": 6,
            "sending": 10,
            "unknown": 0,
            "busy": 0,
            "unreached": 0,
        },
        token="synthetic-token",
        retrying=2,
    )

    def stop_page(send, path, **extra):
        """The Mail queue page polling ``path``, as a stop step answers."""
        return (
            "text/html",
            render_to_string(
                "stewardship/mail-queue.html", values(send, status_url=path, **extra)
            ),
        )

    def preparation(state):
        """The values the view adds while go-live's preparation is ``state``."""
        return {
            "preparation": state,
            "stop_waits": True,
            "announcement": _announcement(running, state),
        }

    late = _send(now, remaining=10, stopped=590, stopped_at=REST_STOPPED_AT)
    sends = {
        "sending": (running, {}),
        "preparing": (running, preparation("preparing")),
        "failed": (running, preparation("failed")),
        "paused": (progress(running.counts, paused=True), {"paused": True}),
        "held": (_send(now, held=True), {}),
        "stopped": (late, {"stopped_by": STOPPER}),
    }
    idle = {
        "none": {},
        "waiting": {"upcoming": True},
        "preparing": {"preparation": "preparing"},
        "failed": {"preparation": "failed"},
    }
    state_pages = {
        SEND_STATES[state]: stop_page(send, STOP_STATUS, **extra)
        for state, (send, extra) in sends.items()
    } | {
        IDLE_STATES[state]: stop_page(finished, STOP_STATUS, **extra)
        for state, extra in idle.items()
    }
    pause = {
        "inventory": {"held": 3, "submitting": 0, "unknown": 1},
        "reason": "Checking the wording",
        "since": now - timedelta(hours=2),
        "actor": STOPPER,
        "url": "/delivery-control",
    }
    paused = {"paused": True, "tiles": _tiles(QUEUE, True)}
    stop_pages = state_pages | {
        # Mail is paused: the page with the page-wide notice (#4450), and its
        # status; STOP_STATUS is the one after mail was resumed.
        PAUSED_PAGE: stop_page(
            running,
            STOP_STATUS,
            admin_chrome=chrome
            | {"testing": False, "paused": True, "delivery_pause": pause},
            **paused,
        ),
        PAUSED_STATUS: (
            "text/html",
            render_to_string(
                "stewardship/mail-queue-status.html", values(running, **paused)
            ),
        ),
        STOP_PAGE: stop_page(running, STOP_STATUS),
        PREPARING_PAGE: stop_page(running, STOP_STATUS, **preparation("preparing")),
        PREPARE_FAILED_PAGE: stop_page(running, STOP_STATUS, **preparation("failed")),
        PREPARE_FAILED_STATUS: (
            "text/html",
            render_to_string(
                "stewardship/mail-queue-status.html",
                values(running, **preparation("failed")),
            ),
        ),
        STOP_PREVIEW: stop_page(
            running,
            STOP_STATUS,
            stop={"preview": preview, "caution": caution("initial")},
        ),
        # The same status address: the test answers it with STOPPED_STATUS
        # once the send is stopped.
        STOP_DONE: stop_page(
            stopped,
            STOP_STATUS,
            stop={"stopped": SimpleNamespace(impact=preview.impact, mode="production")},
            stopped_by=STOPPER,
        ),
        STOP_STATUS: (
            "text/html",
            render_to_string("stewardship/mail-queue-status.html", values(running)),
        ),
        STOP_TALLER_STATUS: (
            "text/html",
            render_to_string(
                "stewardship/mail-queue-status.html",
                values(_send(now, remaining=560, waiting=40)),
            ),
        ),
        STOPPED_STATUS: (
            "text/html",
            render_to_string(
                "stewardship/mail-queue-status.html",
                values(stopped, stopped_by=STOPPER),
            ),
        ),
    }
    # Send to the rest: the stopped send, settled, its last emails gone out.
    settled = _send(
        now,
        sent=490,
        uncertain=0,
        remaining=0,
        recent=0,
        stopped=590,
        stopped_at=now - timedelta(minutes=30),
        last_settled_at=now - timedelta(minutes=29),
    )
    by = {"stopped": STOPPER, "requested": STOPPER}

    def offer(**extra):
        """The offer line's stopped send, ready unless ``extra`` says not."""
        counts = SimpleNamespace(
            remaining=extra.pop("remaining", 0),
            uncertain=extra.pop("uncertain", 0),
        )
        return RestOffer(
            **{
                "definition_id": UUID(int=531),
                "revision_id": UUID(int=532),
                "kind": "initial",
                "mode": "production",
                "cycle": 1,
                "due_at": now - timedelta(hours=1),
                "values": {},
                "stopped_at": REST_STOPPED_AT,
                "stopped_by": None,
                "counts": counts,
                "families": 590,
                "send_at": now.replace(second=0, microsecond=0),
            }
            | extra
        )

    ready = offer()
    pending = offer(request_id=UUID(int=2546), own=True, requested_at=REST_LATER_AT)
    offers = {
        "pending": pending,
        # A Pages and emails change: the longest words of any state, so
        # (with notdue and rule) the tallest line, whose height the offer
        # line's space reserves at the default text size (#2956).
        "changing": offer(request_id=UUID(int=2547), changes_email=True),
        "notdue": offer(early=True, due_at=REST_LATER_AT),
        "sending": offer(remaining=3),
        "unknown": offer(uncertain=2),
        "nobody": offer(families=0),
        "rule": offer(rule=True),
    }
    rest = RestPreview(
        campaign_id=UUID(int=413),
        definition_id=UUID(int=531),
        revision_id=UUID(int=532),
        kind="initial",
        mode="production",
        due_at=now - timedelta(hours=1),
        stopped_at=now - timedelta(minutes=30),
        stopped_by=STOPPER,
        sent=412,
        send_at=now.replace(second=0, microsecond=0),
        families=590,
        failed=2,
        blocking=0,
        problems=(),
        paused=False,
        content_at=now - timedelta(days=2),
        content_by=STOPPER,
        sample={
            "subject": "Our stewardship campaign",
            "html": mark_safe(
                "<p>Dear Alex and Sam Sample,</p><p>Your code is ABCDEFGH. "
                "Open https://stewardship.example.invalid/access/sample-household-"
                "link to respond.</p>"
            ),
        },
        expires_at=now + timedelta(minutes=5),
        token="synthetic-token",
    )
    blocked = {
        "changing": {
            "reason": "changing",
            "request_id": UUID(int=2547),
            "changes_email": True,
        },
        "notdue": {"reason": "notdue", "due_at": now + timedelta(hours=1)},
        "sending": {"reason": "sending", "sending": 3},
        "unknown": {"reason": "unknown", "unknown": 2},
        "nobody": {"reason": "nobody", "families": 0, "failed": 0},
        "rule": {
            "reason": "rule",
            "problems": (
                "Choose a date within the campaign "
                "(October 1, 2026 to November 30, 2026).",
            ),
        },
    }
    sent = RestRequest(
        receipt=SimpleNamespace(request_id=UUID(int=2546)),
        created=True,
        definition_id=rest.definition_id,
        revision_id=rest.revision_id,
        kind="initial",
        send_at=rest.send_at,
        families=590,
    )

    def rest_page(path, rest_offer=ready, **extra):
        """The stopped send's page polling ``path``, its offer ``rest_offer``."""
        return stop_page(
            settled, path, stopped_by=STOPPER, rest=rest_offer, rest_by=by, **extra
        )

    def rest_status(rest_offer):
        """The polled fragment with the offer line ``rest_offer``."""
        return (
            "text/html",
            render_to_string(
                "stewardship/mail-queue-status.html",
                values(settled, stopped_by=STOPPER, rest=rest_offer, rest_by=by),
            ),
        )

    rest_pages = {
        REST_PAGE: rest_page(REST_STATUS),
        REST_PREVIEW: rest_page(
            REST_STATUS, stop={"flow": "rest", "rest_preview": rest}
        ),
        # The same status address: the test answers it with
        # REST_PENDING_STATUS once confirmed.
        REST_DONE: rest_page(
            REST_STATUS, pending, stop={"flow": "rest", "rest_sent": sent}
        ),
        REST_REFUSED: rest_page(
            REST_STATUS,
            stop={
                "flow": "rest",
                "refused": "busy",
                "refusal_text": "This send changed since you looked. Review it again.",
            },
        ),
        REST_NONE: rest_page(REST_STATUS, None),
        REST_STATUS: rest_status(ready),
        REST_PENDING_STATUS: rest_status(pending),
    }
    rest_pages |= {
        path: rest_page(REST_STATUS, offers[state])
        for state, path in REST_OFFERS.items()
    }
    rest_pages |= {
        path: rest_page(
            REST_STATUS,
            offers[reason],
            stop={
                "flow": "rest",
                "rest_preview": replace(rest, token=None, **blocked[reason]),
            },
        )
        for reason, path in REST_BLOCKED.items()
    }
    helped = chrome | {"page_help": rendering.topic_url("mail-queue")}
    return (
        stop_pages
        | rest_pages
        | {
            PAGE: (
                "text/html",
                render_to_string(
                    "stewardship/mail-queue.html",
                    values(running, status_url=STATUS),
                ),
            ),
            # #3196: the page drawn with its Help control.
            HELP_PAGE: (
                "text/html",
                render_to_string(
                    "stewardship/mail-queue.html",
                    values(running, status_url=STATUS, admin_chrome=helped),
                ),
            ),
            FINISHED: (
                "text/html",
                render_to_string(
                    "stewardship/mail-queue.html", values(finished, EMPTY)
                ),
            ),
            TESTING: (
                "text/html",
                render_to_string(
                    "stewardship/mail-queue.html",
                    values(running, status_url=TESTING_STATUS, testing=True),
                ),
            ),
            TESTING_STATUS: (
                "text/html",
                render_to_string(
                    "stewardship/mail-queue-status.html",
                    values(running, testing=True),
                ),
            ),
            # What the next poll of the running page reads: the send has finished
            # and the queue has emptied.
            STATUS: (
                "text/html",
                render_to_string(
                    "stewardship/mail-queue-status.html", values(finished, EMPTY)
                ),
            ),
        }
    )
