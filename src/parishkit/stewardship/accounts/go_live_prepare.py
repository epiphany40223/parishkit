"""The Go live page's Prepare step: its state, stage boxes and controls (#1585).

Between Start go-live and Confirm Production the system does three things
by itself (background-processing spec, "Go-live sequencing"): Testing
cleanup deletes the Testing data, the attempt's full ParishSoft refresh
runs, and the step checks that the Testing draft's Family links cover
every Family. The links are made by source promotion itself, before or
during go-live (#205), so go-live prepares, replaces and discards none.
The Prepare step (admin-portal spec, "Go live page") shows them as three
stage boxes and is drawn from durable state on every read, so a browser
reload returns to the same step with its current status. Its state is one
of:

- ``running``: something is still moving by itself; there is nothing to do.
- ``failed``: cleanup failed after its automatic retries. Retry retries the
  same task and changes no data.
- ``again``: the system stopped and needs the Administrator to begin the
  next attempt with Refresh and check again: the refresh hold ended, the
  attempt's refresh failed (a refresh has no task retry: a new one is the
  retry), the refresh promoted but the Family links are still missing
  (their step failed), or the request has no attempt at all (started
  before #1585 slice 3).
- ``ready``: all three stages are done; Confirm Production can open.
- ``closed``: the campaign ended while waiting; only Stop go-live is left.
- ``stopped``, ``not_started`` and ``confirmed``: Prepare is not the step
  in progress; the page says so and leads to Check or Production
  activation.

In every state but ``closed`` the step also says when what Start's test
email showed has changed since (``outdated``, #4039): going live can then only
be stopped, or the change put back, so it offers no primary, as Confirm
Production doesn't.

Presentation only: it grants nothing. Every control is signed without a
time (so every poll of the same state draws the same markup and no page
age ever refuses it) and names exactly what it acts on; the POST re-reads
the state, acts only when the control still names it, and leaves every
check to the owners, which recheck authority under their own locks.
"""

from dataclasses import dataclass, field
from datetime import datetime

from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.credential_models import (
    FamilyAccessTokenGeneration,
)
from parishkit.stewardship.campaigns.go_live_sequencing import (
    OPEN_STATES,
    attempts,
    refresh_command_id,
)
from parishkit.stewardship.campaigns.link_tokens import covers_population
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.source.refresh_models import SourceRefreshCommand

from . import stages
from .admin_editing import editable_configuration, principal
from .confirmation_readiness import sample_outdated
from .sessions import database_now

# Prepare's controls (``control``), signed without a time.
SALT = "stewardship-go-live-prepare-control-v1"

# The three stage boxes, left to right.
STAGES = (
    ("cleanup", _("Delete Testing data")),
    ("refresh", _("Refresh ParishSoft data")),
    ("links", _("Check Family links")),
)


@dataclass(frozen=True)
class Prepare:
    """The Prepare step as drawn now (see the module docstring for ``state``).

    ``reason`` says which failure or which ``again`` cause it is; ``boxes``
    are the stage boxes (``stages.rows``' shape); ``done`` and ``total`` the
    cleanup detail line's counts, ``retrying`` whether the deletion failed and
    waits for its next automatic try (#4479). ``confirm_url`` opens Confirm Production
    once the links are checked, and ``prepared`` is then the campaign's
    active link generation it confirms. ``controls`` holds each offered
    control by action. ``stop_kind`` words the Stop go-live dialog:
    "cleanup" while Testing data is still being deleted, else None (a stop
    discards no link, #205). ``stopped_by_other`` is set when another
    Administrator stopped it. ``failed_at`` is when the failed task's last
    attempt failed (failed cleanup, or the attempt's failed refresh):
    background tasks record no failure detail beyond their state, so the
    step names the part that failed and this time, as Check's Stop failed
    does. ``refused`` is set when that refresh was refused because some counts
    fell too far (``_refused``). ``outdated`` is ``Standing``'s.
    """

    state: str
    request: ProductionTransitionRequest | None = None
    reason: str | None = None
    boxes: tuple = ()
    done: int = 0
    total: int = 0
    retrying: bool = False
    confirm_url: str | None = None
    prepared: FamilyAccessTokenGeneration | None = None
    controls: dict = field(default_factory=dict)
    stop_kind: str | None = None
    stopped_by_other: bool = False
    failed_at: datetime | None = None
    refused: str | None = None
    outdated: bool = False

    @property
    def started(self):
        """Whether a go-live is in progress (Prepare is the step shown)."""
        return self.state not in {"stopped", "not_started", "confirmed"}


def sign(actor, row, action, **values):
    """A Prepare control: ``action`` on request ``row``, for this Administrator.

    Signed without a time: the POST re-reads the state and acts only while
    the control still names what the step shows (``control_for``).
    """
    return signing.Signer(salt=SALT).sign_object(
        {"actor": str(actor.identity), "request": str(row.pk), "action": action}
        | {key: str(value) for key, value in values.items()}
    )


def unsign(token):
    """A Prepare control's contents; a forged one is ``BadSignature`` (a 400)."""
    if type(token) is not str or len(token) > 4096:
        raise signing.BadSignature("Invalid go-live control.")
    value = signing.Signer(salt=SALT).unsign_object(token)
    if type(value) is not dict or not {"actor", "request", "action"} <= set(value):
        raise signing.BadSignature("Invalid go-live control.")
    return value


def _latest(root_id):
    """The newest execution of a task chain (a retry is a child run), or None."""
    if root_id is None:
        return None
    return TaskRun.objects.filter(root_id=root_id).order_by("-retry_sequence").first()


def _refresh_box(request_id, attempt):
    """The Refresh ParishSoft data box for ``attempt``: ``(state, task)``.

    Done once a full refresh that started after the attempt began has
    promoted (go_live_sequencing's rule); failed when the attempt's own
    refresh failed with nothing promoted; else in progress. A refresh that
    was coalesced into, or superseded by, another stays in progress: the
    other one promotes, or the hold reaches its cap. ``task`` is the
    attempt's own refresh task, read only when the box is not done.
    """
    if attempt is None:
        return "waiting", None
    if attempt.promoted_at is not None:
        return "done", None
    command = (
        SourceRefreshCommand.objects.select_related("request")
        .filter(pk=refresh_command_id(request_id, attempt.number))
        .first()
    )
    task = _latest(command.request.task_root_id) if command else None
    if task is not None and task.state == "failed":
        return "failed", task
    return "active", task


def read(request, service, campaign_id):
    """The Prepare step of the current Testing draft, read now.

    Under the common work lock with a passive principal, so a page read
    never extends the sign-in's idle time. The campaign's latest go-live
    request decides which step is in progress.
    """
    with work_transaction():
        actor = principal(request, service, passive=True)
        configuration = editable_configuration(service)
        if campaign_id is None or configuration.current_campaign_id != campaign_id:
            # No current campaign: refused as an unknown campaign is.
            raise ObjectDoesNotExist("Go-live preparation needs the current campaign.")
        row = (
            ProductionTransitionRequest.objects.select_related("campaign")
            .filter(campaign_id=campaign_id)
            .order_by("-created_at", "-id")
            .first()
        )
        if row is None:
            return Prepare("not_started")
        if row.state == "activated":
            return Prepare("confirmed", row)
        stop = ProductionCleanupCancellation.objects.filter(request=row).first()
        if stop is not None or row.state not in OPEN_STATES:
            return Prepare(
                "stopped",
                row,
                stopped_by_other=stop is not None and stop.actor_id != actor.identity,
            )
        return _started(actor, row, configuration.active_configuration_id)


def _boxes(states):
    """The three stage boxes for ``states`` (each stage's state, by key)."""
    return tuple(
        {
            "key": key,
            "label": label,
            "state": states[key],
            "status": stages.STATUS[states[key]],
        }
        for key, label in STAGES
    )


def _again_reason(attempt, refresh, links, instant):
    """Why the step waits for Refresh and check again, or None.

    No attempt (a request started before #1585 slice 3), the attempt's own
    refresh failed, the refresh promoted but the Family links are still
    missing (``links`` "failed": the promotion's link step failed, #205),
    or the refresh hold ended.
    """
    if attempt is None:
        return "no_attempt"
    if refresh == "failed":
        return "refresh_failed"
    if links == "failed":
        return "links_missing"
    if instant >= attempt.hold_end:
        return "hold_ended"
    return None


@dataclass(frozen=True)
class Standing:
    """Where an open go-live request stands, for any viewer (``standing``).

    ``state`` and ``reason`` are ``Prepare``'s; ``boxes`` the stage boxes,
    ``cleanup`` the first one's state, ``attempts`` how many attempts were
    begun and ``refresh_task`` the current attempt's own refresh.
    ``outdated`` says that a new test email is needed (#4039).
    """

    state: str
    reason: str | None
    boxes: tuple
    cleanup: str
    attempts: int
    refresh_task: TaskRun | None
    outdated: bool


def standing(row, instant, applied_id=None):
    """Where the open go-live request ``row`` stands at ``instant``.

    The one rule for whether the site works by itself or waits for a
    person: the Prepare step and the page-wide going-live notice
    (``go_live_banner``, #4019) both draw it. ``applied_id`` is the
    configuration version in use; without it ``outdated`` isn't asked. It
    takes no lock and names no viewer.
    """
    found = attempts(row)
    attempt = found[-1] if found else None
    cleanup = {
        "cleanup_complete": "done",
        "cleanup_failed": "failed",
    }.get(row.state, "active")
    refresh, refresh_task = _refresh_box(row.pk, attempt)
    # Check Family links (#205): waits for the two stages before it, then is
    # done once the draft's active generation covers every Family, or failed
    # when the attempt's refresh promoted without them. The check itself is
    # this read, so the box is never In progress.
    links = "waiting"
    if cleanup == "done" and refresh == "done":
        links = "done" if covers_population(row.campaign) else "failed"
    reason = _again_reason(attempt, refresh, links, instant)
    if instant >= row.campaign.active_configuration.ends_at:
        state, reason = "closed", None
    elif cleanup == "failed":
        state, reason = "failed", "cleanup"
    elif reason is not None:
        state = "again"
    elif links == "done":
        state = "ready"
    else:
        state, reason = "running", "refresh" if cleanup == "done" else "cleanup"
    return Standing(
        state,
        reason,
        _boxes({"cleanup": cleanup, "refresh": refresh, "links": links}),
        cleanup,
        len(found),
        refresh_task,
        # An ended campaign has its own words: stop, then review the dates.
        applied_id is not None
        and state != "closed"
        and sample_outdated(row.configuration_id, applied_id),
    )


def _refused(task):
    """How the large change that refused the attempt's refresh ``task`` stands:
    "open", "accepted", or "lapsed" or "empty" while it can't be accepted
    (``system_health.accept_state``, #4455).

    Whether it was refused for one is ``refused_run``'s answer. How that stands
    is the newest refusal's, the one System health shows and accepts, also when
    a later run was refused. None for any other failure, and once a full
    refresh finished since: only a new refresh is missing then.
    """
    from parishkit.stewardship import system_health

    if system_health.refused_run(task.pk) in {None, "settled"}:
        return None
    _, counts, newest = system_health._refused(system_health._last_full_promotion())
    acceptance, _ = system_health._drop_acceptance(newest)
    found = system_health.accept_state(counts, acceptance)
    # A full refresh finished between the two reads.
    return None if found == "none" else found


def _started(actor, row, applied_id):
    """The Prepare step of an open go-live request ``row`` (see ``read``)."""
    found = standing(row, database_now(), applied_id)
    reason = found.reason
    common = {
        "request": row,
        "boxes": found.boxes,
        "stop_kind": "cleanup" if found.cleanup != "done" else None,
        "controls": {"stop": sign(actor, row, "stop")},
        "outdated": found.outdated,
    }
    if found.state == "failed":
        task = _latest(row.task_id)
        common["controls"]["retry"] = sign(
            actor, row, "retry_task", task=task.pk, version=task.version
        )
        return Prepare("failed", reason=reason, failed_at=task.updated_at, **common)
    if found.state == "again":
        common["controls"]["again"] = sign(
            actor, row, "again", number=found.attempts + 1
        )
        if reason == "refresh_failed":
            common |= {
                "failed_at": found.refresh_task.updated_at,
                "refused": _refused(found.refresh_task),
            }
        return Prepare("again", reason=reason, **common)
    if found.state == "ready":
        return Prepare(
            "ready",
            confirm_url=reverse("admin:go_live_confirm"),
            prepared=FamilyAccessTokenGeneration.objects.get(
                pk=row.campaign.active_token_generation_id
            ),
            **common,
        )
    if reason == "cleanup":
        common |= {
            "done": row.processed_count,
            "total": row.inventory_total,
            "retrying": row.state == "cleanup_retry_wait",
        }
    return Prepare(found.state, reason=reason, **common)
