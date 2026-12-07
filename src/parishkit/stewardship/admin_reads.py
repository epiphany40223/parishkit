"""Read models of the Admin automation command line (ADM-11 PR 3 and PR 4).

Each read command of ``pk-stewardship admin`` gets its data from the
function its page uses (``admin_dashboard.observe``, ``jobs.task_reads``,
``jobs.send_reads``, ``accounts.schedule_reads``,
``configuration_request_reads``) and returns a
frozen read model. A model's
fields are its **defined projection**: counts, states, stored enumeration
values, identifiers and instants, never Family names, emails, addresses,
phone numbers, codes, access tokens, signed controls or translated labels.
The users reads (#952) are the one exception the specification lists: they
print Admin portal users' own addresses and Names, never Family data.
``to_document()`` turns those fields into JSON values (instants as UTC
ISO 8601 strings); the command catalog lists ``FIELDS``.

Every read authorizes as its page does, with the same capability, but
passively: it never records session activity, so a read-only session can
run it. It reads in the page's snapshot, rechecks the session afterwards,
and records exactly the view event the page records, once (not on the
passive polls of ``--watch``, as a page's polls are not audited). An ended
session found at either check raises ``SessionUnusable`` (exit 5).

Nothing here takes a request (see the specification's "Read models").
"""

from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

from django.db import transaction
from django.http import QueryDict


class Unavailable(Exception):
    """The system cannot answer now (no setup, a restore under review); retry."""


class NotAvailable(Exception):
    """The record the command names does not exist (``not_available``, exit 1).

    A missing task, an unknown campaign, no current campaign at all, or the
    first campaign can't be created now. Only
    this, never a bare ``LookupError``, is reported as ``not_available``.
    """


def plain(value):
    """A JSON value for ``value``: instants in UTC, identifiers as strings.

    Containers are converted member by member; anything else is returned
    as is, so a non-JSON value fails loudly when the document is printed.
    """
    from datetime import UTC

    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


class ReadModel:
    """A read command's result: its fields are exactly its document's members."""

    # Whether a ``--watch`` of this read stops: only progress reads change.
    terminal: ClassVar[bool] = True

    @classmethod
    def field_names(cls):
        """The document's top-level members, in declaration order."""
        return tuple(item.name for item in fields(cls))

    def to_document(self):
        """The read's ``result`` member: its fields as JSON values."""
        return {name: plain(getattr(self, name)) for name in self.field_names()}


# ---------------------------------------------------------------- admission


def _admit(caller, store, capability=None):
    """Admit the caller passively, as a page's first check, or refuse.

    Never records activity (``activity`` false), so read-only sessions read.
    An ended session, or one whose roles changed, is ``session_ended``.
    """
    from .accounts.automation_sessions import SessionUnusable
    from .accounts.policy import allows
    from .accounts.sessions import authenticated_admin

    principal = authenticated_admin(caller, store=store)
    if principal is None:
        raise SessionUnusable("session_ended")
    if capability is not None and not allows(principal, capability):
        raise PermissionError("This read needs another capability.")
    return principal


def _recheck(caller, store, actor, capability=None):
    """Repeat authorization after the read, as the page does before release.

    A revocation committed while the read ran withholds the document.
    """
    from .accounts.automation_sessions import SessionUnusable
    from .accounts.policy import allows
    from .accounts.sessions import authenticated_admin

    current = authenticated_admin(caller, store=store, read_only=True)
    if current is None:
        raise SessionUnusable("session_ended")
    if current.identity != actor.identity or (
        capability is not None and not allows(current, capability)
    ):
        raise PermissionError("The reader's access changed.")
    return current


def _held(step):
    """Run a read, waiting out a configuration change that is activating.

    As the web's task reads do (``jobs.views._held``): a read that lands in
    the second between a change's YAML selection and its activation is
    retried briefly. Any configuration refusal that remains (the change
    still activating, a stuck activation, a restore under review, the YAML
    and database disagreeing) is ``unavailable`` (exit 3), as the pages
    answer 503: a read changes nothing, so retrying is always safe.
    """
    from parishkit.config import ConfigError

    from .activation_hold import WEB_HOLD_SECONDS, wait_out_activation

    try:
        return wait_out_activation(step, limit=WEB_HOLD_SECONDS, durable=False)
    except ConfigError:
        raise Unavailable("The configuration cannot be read now.") from None


def _restore_review():
    """Whether a restore is under review, which withholds every read."""
    from .accounts.runtime_models import SystemConfiguration

    return SystemConfiguration.objects.filter(restore_review_required=True).exists()


def _audit(action, actor, **values):
    """Record the page's view event for the reader."""
    from .audit.schemas import ActorKind, Outcome
    from .audit.services import record_action

    context = {"outcome": Outcome.SUCCEEDED}
    if "count" in values:
        context["count"] = values.pop("count")
    record_action(
        action,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor.identity,
        context=context,
        **values,
    )


def query(**values):
    """The page's query parameters from command options; None values are omitted."""
    parameters = QueryDict(mutable=True)
    for name, value in values.items():
        if value is not None:
            parameters[name] = str(value)
    return parameters


# ------------------------------------------------------------------- status


# -------------------------------------------------------------------- tasks


@dataclass(frozen=True)
class TaskList(ReadModel):
    """One page of Background work: task metadata only, never task arguments."""

    as_of: datetime
    counts: dict
    state: str
    task_type: str | None
    page: int
    size: int
    sort: str
    has_next: bool
    matching: int
    matching_capped: bool
    tasks: list


@dataclass(frozen=True)
class TaskShow(ReadModel):
    """One task and a page of its history; terminal once the task is."""

    as_of: datetime
    task: dict
    latest_run_id: str
    page: int
    size: int
    sort: str
    has_next: bool
    matching: int
    matching_capped: bool
    events: list

    @property
    def terminal(self):
        """A task that is no longer queued, running or waiting has finished."""
        from .jobs.models import NONTERMINAL_STATES

        return self.task["state"] not in NONTERMINAL_STATES


def _read_tasks(caller, service, parameters, identifier, *, audit):
    """Background work's read (``jobs.views._read``) for the command line.

    Audited as the page (``background_viewed``, with the task as subject
    for ``task show``), never on a watch's later polls.
    """
    from .accounts.policy import Capability
    from .accounts.runtime_models import SystemConfiguration
    from .audit.schemas import Action
    from .jobs.ownership import database_now
    from .jobs.task_reads import detail, listing, parse_window

    def step():
        """Admit, read, recheck and audit in one transaction, as the page."""
        actor = _admit(caller, service.store, Capability.BACKGROUND_WORK)
        window, state, task_type, sort = parse_window(
            parameters, listing=identifier is None
        )
        with transaction.atomic():
            configuration = SystemConfiguration.objects.first()
            if configuration is None or configuration.restore_review_required:
                raise Unavailable("A restore is under review.")
            instant = database_now()
            if identifier is None:
                data, shown = listing(window, state, task_type, sort, instant)
            else:
                data, shown = detail(identifier, window, sort, instant)
            # As the page: the session is rechecked before anything is
            # reported, including that the named task does not exist.
            current = _recheck(caller, service.store, actor, Capability.BACKGROUND_WORK)
            if data is None:
                raise NotAvailable("No such task.")
            model = (
                TaskList(state=state, task_type=task_type, **data)
                if identifier is None
                else TaskShow(**data)
            )
            if audit:
                _audit(
                    Action.BACKGROUND_VIEWED,
                    current,
                    subject_id=identifier,
                    count=shown,
                )
        return model

    return _held(step)


def read_task_list(caller, service, parameters, *, audit=True):
    """``task list``: one page of Background work, filtered and sorted as the page."""
    return _read_tasks(caller, service, parameters, None, audit=audit)


def read_task(caller, service, identifier, parameters, *, audit=True):
    """``task show``: one task with a page of its history."""
    return _read_tasks(caller, service, parameters, identifier, audit=audit)


# -------------------------------------------------------------------- sends


def _send_counts(sent):
    """A ``send_progress.SendProgress`` as counts, states and instants."""
    counts = sent.counts
    return {
        "kind": counts.kind,
        "active": sent.active,
        "paused": sent.paused,
        "stalled": sent.stalled,
        "held": counts.held,
        "total": sent.total,
        "done": sent.done,
        "percent": sent.percent,
        "sent": counts.sent,
        "failed": counts.failed,
        "uncertain": counts.uncertain,
        "remaining": counts.remaining,
        "unprepared": counts.unprepared,
        "unplanned": counts.unplanned,
        "waiting": counts.waiting,
        "unreachable": counts.unreachable,
        "not_needed": counts.not_needed,
        "workgroup_skipped": counts.workgroup,
        # Stop this send (#531): emails a stop cancelled, and when.
        "stopped": counts.stopped,
        "stopped_at": counts.stopped_at,
        "rate_per_minute": sent.rate,
        "started_at": counts.started_at,
        "last_settled_at": counts.last_settled_at,
        "finished_at": sent.finished_at,
        "finish_at": sent.finish_at,
        "minutes_left": sent.minutes_left,
    }


@dataclass(frozen=True)
class MailQueueRead(ReadModel):
    """The Mail queue (#1562): queued emails by kind, and the Family send.

    ``counts`` holds the four headline figures and ``kinds`` one row per
    ``mail_queue.QUEUE_PURPOSES`` kind, in that order, each with the same
    four counts, all for the operating ``mode``; ``other_mode_queued`` counts the other
    mode's queued emails. ``send`` is the Family send panel's document (the
    send in progress, or the most recent one). A watch stops once nothing
    is queued, no send is in progress and none is about to start.
    """

    campaign_id: UUID | None
    mode: str
    paused: bool
    counts: dict
    other_mode_queued: int
    kinds: list
    upcoming: bool
    send: dict | None

    @property
    def terminal(self):
        """Nothing is queued, nothing is sending and nothing is about to start."""
        return (
            not any(self.counts.values())
            and not (self.send and self.send["active"])
            and not self.upcoming
        )


@dataclass(frozen=True)
class SendHistory(ReadModel):
    """One page of the current campaign's Family sends, newest first."""

    campaign_id: UUID | None
    page: int
    pages: int
    count: int
    size: int | None
    sends: list


def send_row(row):
    """One ``send_history.SendRow`` as counts, states, identifiers and instants.

    ``send`` is the send's key (``definition:revision:mode:cycle``), the
    value Sent mail's ``send`` filter takes.
    """
    return {
        "send": row.listed.key.token,
        "kind": row.listed.kind,
        "number": row.listed.number,
        "mode": row.listed.key.mode,
        "cycle": row.listed.key.cycle,
        "scheduled_at": row.listed.scheduled,
        "replaced": row.listed.replaced,
        "current": row.current,
        "earlier": row.earlier,
        "live": row.live,
        "cancelled": row.emails.get("cancelled", 0),
        "minutes": row.minutes,
        **_send_counts(row.send),
    }


def read_mail_queue(caller, service, *, audit=True):
    """``mail queue``: the Mail queue page (``send_reads.read_mail_queue``).

    Audited as the page (``delivery_viewed``), never on a watch's polls.
    """
    from .accounts.policy import Capability
    from .audit.schemas import Action
    from .jobs.mail_queue import COLUMNS
    from .jobs.send_reads import audited_count
    from .jobs.send_reads import read_mail_queue as read_queue_page

    def step():
        """Admit, read in the page's snapshot, recheck and audit."""
        actor = _admit(caller, service.store, Capability.BACKGROUND_WORK)
        data = read_queue_page()
        if data is None:
            raise Unavailable("A restore is under review.")
        sent, queue = data["send"], data["queue"]
        model = MailQueueRead(
            campaign_id=data["campaign"].pk if data["campaign"] else None,
            mode=queue.mode,
            paused=data["paused"],
            counts={name: queue.column(name) for name in COLUMNS},
            other_mode_queued=queue.other_mode_queued,
            kinds=[
                {"purpose": kind.purpose} | dict(zip(COLUMNS, kind.counts, strict=True))
                for kind in queue.kinds
            ],
            upcoming=data["upcoming"],
            send=None if sent is None else _send_counts(sent),
        )
        with transaction.atomic():
            current = _recheck(caller, service.store, actor, Capability.BACKGROUND_WORK)
            if _restore_review():
                raise Unavailable("A restore is under review.")
            if audit:
                _audit(Action.DELIVERY_VIEWED, current, count=audited_count(queue))
        return model

    return _held(step)


def read_send_history(caller, service, parameters, *, audit=True):
    """``send history``: the Family email history page (``send_reads.read_history``)."""
    from .accounts.policy import Capability
    from .audit.schemas import Action
    from .jobs.send_reads import read_history
    from .web.contracts import filters

    def step():
        """Admit, read in the page's snapshot, recheck and audit."""
        actor = _admit(caller, service.store, Capability.BACKGROUND_WORK)
        data = read_history(filters(parameters, allowed={"page", "size"}))
        if data is None:
            raise Unavailable("A restore is under review.")
        table = data["table"]
        model = SendHistory(
            campaign_id=data["campaign"].pk if data["campaign"] else None,
            page=table.number,
            pages=table.pages,
            count=table.count,
            size=table.size,
            sends=[send_row(row) for row in table.rows],
        )
        with transaction.atomic():
            current = _recheck(caller, service.store, actor, Capability.BACKGROUND_WORK)
            if _restore_review():
                raise Unavailable("A restore is under review.")
            if audit:
                _audit(Action.DELIVERY_VIEWED, current, count=len(table.rows))
        return model

    return _held(step)


# ---------------------------------------------------------------- schedules


@dataclass(frozen=True)
class ScheduleShow(ReadModel):
    """The campaign's dates and mail schedules as the applied configuration has them.

    ``version`` is the applied configuration's digest, the base a schedule
    change (PR 4) is previewed against. ``editable`` says whether the
    campaign's dates may still change. Each schedule lists its civil values
    (a daily digest's ``comparison`` too, #1018)
    and its next resolved send times after now (``resolved``, at most five,
    with ``more`` when there are others). ``series`` lists the campaign's
    remembered reminder series (#469): each one's ``id``, repeat ``rule``
    and the ids of the reminders it holds (``schedules``).
    """

    campaign_id: UUID
    version: str
    editable: bool
    window: dict
    schedules: list
    series: list


def schedule_entry(row, campaign, *, now):
    """One schedule record with its next resolved send times after ``now``.

    ``campaign`` is the campaign's applied values (its time zone and dates);
    ``now`` is the database's clock, so the sends listed are the ones the
    Dates and mail schedules review lists (#1129).
    """
    from .campaigns.schedule_evaluation import upcoming_slots

    values = row["values"]
    # A converted report (#1786) is shown as its digest; its sends are its own.
    page = upcoming_slots(row.get("report", values), campaign, now=now)
    return {
        "id": row["id"],
        "kind": values["kind"],
        "date": values["date"],
        "time": values["time"],
        "weekday": values["weekday"],
        "subject": values["subject"],
        "template_version": values["template_version"],
        # A daily digest's Compared with past campaigns section (#1018).
        "comparison": values.get("comparison", False),
        # A digest's skipped sends (#1658), empty when none.
        "skip_dates": values.get("skip_dates", []),
        "resolved": [{"key": slot.key, "due_at": slot.due_at} for slot in page.slots],
        "more": not page.exhausted,
    }


def campaign_series(configuration, campaign_id):
    """The campaign's remembered reminder series, as ``schedule show`` lists them."""
    from .accounts.series_schema import SECTION

    rows = configuration.active_configuration.canonical_document["sections"]
    return [
        {
            "id": row["id"],
            "rule": row["values"]["rule"],
            "schedules": row["values"]["schedules"],
        }
        for row in rows.get(SECTION, [])
        if row["values"]["campaign_id"] == str(campaign_id)
    ]


def read_schedule(caller, service, campaign_id):
    """``schedule show``: the Dates and mail schedules page's read, without its forms.

    The page records no view event, so neither does this. The current
    campaign is the default. As on the page, an unknown campaign, or none
    at all, is ``not_available``; a campaign that is not the current one,
    or that background work holds, is ``stale_version``.
    """
    from .accounts.admin_editing import database_now
    from .accounts.policy import Capability
    from .accounts.schedule_reads import campaign_schedules, schedule_state
    from .campaigns.work_locks import read_transaction

    def step():
        """Admit, read in one snapshot, then recheck."""
        actor = _admit(caller, service.store, Capability.CONFIGURE)
        with read_transaction():
            if campaign_id is None:
                from .accounts.admin_editing import editable_configuration

                target = editable_configuration(service).current_campaign_id
                if target is None:
                    raise NotAvailable("There is no current campaign.")
            else:
                target = campaign_id
            try:
                state, campaign, editable = schedule_state(service, target)
            except KeyError:
                # A KeyError is a bug, never "no such campaign": internal.
                raise
            except LookupError:
                raise NotAvailable("No such campaign.") from None
            values = campaign.active_configuration.values
            # Every schedule lists its sends from the database's one now.
            now = database_now()
            model = ScheduleShow(
                campaign_id=campaign.pk,
                version=state[0].active_configuration.digest,
                editable=editable,
                window={
                    "start_date": values["start_date"],
                    "end_date": values["end_date"],
                    "timezone": values["timezone"],
                },
                schedules=[
                    schedule_entry(row, values, now=now)
                    for row in campaign_schedules(state[0], target)
                ],
                series=campaign_series(state[0], target),
            )
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        return model

    return _held(step)


# --------------------------------------------------- configuration requests

# A configuration request's checkpoint states that never change again.
REQUEST_TERMINAL_STATES = frozenset({"applied", "failed", "cancelled"})


@dataclass(frozen=True)
class ConfigRequest(ReadModel):
    """One configuration request's latest checkpoint, as its status page shows.

    ``state`` and ``failure`` (the stored failure code; None unless it
    failed) are the stored values the page translates;
    ``applied_version_id`` is set only once an activation committed it.
    Terminal once applied, failed or cancelled.
    """

    request_id: UUID
    state: str
    sequence: int
    failure: str | None
    candidate_version_id: UUID
    applied_version_id: UUID | None

    @property
    def terminal(self):
        """Applied, failed and cancelled requests never change again."""
        return self.state in REQUEST_TERMINAL_STATES


def config_request(status):
    """The read model of one ``configuration_requests.RequestStatus``."""
    return ConfigRequest(
        request_id=status.request_id,
        state=status.state,
        sequence=status.sequence,
        failure=status.failure_code or None,
        candidate_version_id=status.candidate_version_id,
        applied_version_id=status.applied_version_id,
    )


def read_config_request(caller, service, request_id):
    """``config request show``: Change status's read.

    Admitted passively, as the page is, so a read-only session can follow a
    change; only the Administrator's own requests are found. The page records
    no view event, so neither does this. An unknown request (or another
    Administrator's) is ``not_available``, reported only after the recheck,
    so an ended session is exit 5 rather than "no such request".
    """
    from .accounts.configuration_request_reads import receipt
    from .accounts.policy import Capability

    def step():
        """Admit, read in one transaction with the page's recheck, then ours."""
        actor = _admit(caller, service.store, Capability.CONFIGURE)
        try:
            with transaction.atomic():
                status = receipt(caller, service, request_id, actor)
        except KeyError:
            # A KeyError is a bug, never "no such request": internal.
            raise
        except LookupError:
            _recheck(caller, service.store, actor, Capability.CONFIGURE)
            raise NotAvailable("No such configuration request.") from None
        except PermissionError:
            # The page's own recheck refused: exit 5 when the session ended.
            _recheck(caller, service.store, actor, Capability.CONFIGURE)
            raise
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        return config_request(status)

    return _held(step)


# ------------------------------------------------------------ system health


# -------------------------------------------------------------------- users
