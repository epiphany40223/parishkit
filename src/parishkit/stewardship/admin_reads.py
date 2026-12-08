"""Read models of the Admin automation command line (ADM-11 PR 3 and PR 4).

Each read command of ``pk-stewardship admin`` gets its data from the
function its page uses (``admin_dashboard.observe``, ``jobs.task_reads``,
``jobs.send_reads``, ``accounts.schedule_reads``, ``go_live_inputs``,
``confirmation_progress``, ``configuration_request_reads``) and returns a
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


# ------------------------------------------------------------------ go-live


def _current_campaign(service, campaign_id):
    """The campaign a go-live read names: ``--campaign``, or the current one.

    No current campaign at all is ``not_available``. A configuration that
    cannot be read now (a restore under review) is a ``ConfigError``, which
    ``_held`` reports as ``unavailable``.
    """
    if campaign_id is not None:
        return campaign_id
    from .accounts.admin_editing import editable_configuration

    target = editable_configuration(service).current_campaign_id
    if target is None:
        raise NotAvailable("There is no current campaign.")
    return target


def _page_read(caller, service, actor, campaign_id, read):
    """Run a go-live page's own read, rechecking the session before any refusal.

    The pages' reads admit the caller again inside their work lock and
    refuse a campaign they do not serve. A refusal is reported only after
    the session is rechecked, so a session that ended while the read ran is
    ``session_ended`` (exit 5) whatever the read raised. Then an unknown
    campaign is ``not_available`` (the work scope refuses it as a denial on
    the page), and so is a missing record (for Production progress, the
    current Production campaign with no confirmation receipt); any other
    refusal is the page's own: ``StaleRecordError`` is ``stale_version``
    and ``PermissionError`` is ``denied`` (a Testing draft's progress
    included).
    """
    from django.core.exceptions import ObjectDoesNotExist

    from .accounts.policy import Capability
    from .campaigns.models import Campaign
    from .storage import StaleRecordError

    try:
        return read()
    except (PermissionError, ObjectDoesNotExist, StaleRecordError) as error:
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        if not Campaign.objects.filter(pk=campaign_id).exists():
            raise NotAvailable("No such campaign.") from None
        if isinstance(error, ObjectDoesNotExist):
            raise NotAvailable("The campaign's record is not available.") from None
        raise


@dataclass(frozen=True)
class GoLiveReadiness(ReadModel):
    """Go live readiness for the current Testing draft: codes and counts only.

    ``problems`` are the stored codes the page translates; ``checks_passed``
    is true when there are none (the public web address check and cleanup
    still follow: ``go-live preview`` and ``go-live start``). ``version``
    is the preview's binding digest, which changes whenever anything the
    preview counts changes. The Admin report recipients and the Testing
    Families are never shown: the Families are ``go-live families``, a
    streamed file.
    """

    campaign_id: UUID
    observed_at: datetime
    target_state: str
    checks_passed: bool
    problems: list
    family_templates: list
    source: dict
    families: dict
    admin_reports: dict
    cleanup: dict
    mail_test_id: UUID | None
    cleanup_requests: list
    version: str

    @classmethod
    def build(cls, inputs, requests):
        """Project ``go_live_inputs.GoLiveInputs`` and the recent cleanup requests."""
        counts = inputs.families.counts
        reports = inputs.digests
        cleanup = inputs.cleanup
        source = inputs.source
        return cls(
            campaign_id=inputs.campaign.pk,
            observed_at=inputs.observed_at,
            target_state=inputs.target_state,
            checks_passed=not inputs.problems,
            problems=list(inputs.problems),
            family_templates=list(inputs.configuration.family_templates),
            source={
                # SourceReadiness.reason: "ready" or the closed code why not.
                "state": source.reason,
                "current_id": source.current_id,
                "full_id": source.full_id,
                "observed_at": source.observed_at,
                "expires_at": source.expires_at,
            },
            families={
                "families": counts.families,
                "active": counts.active,
                # Families with, and without, an eligible email address.
                "eligible": counts.email_eligible,
                "not_eligible": counts.no_eligible_email,
                "deliverable": counts.deliverable,
                "messages": counts.messages,
                "coalesced_slots": counts.coalesced_slots,
                "skipped_slots": counts.skipped_slots,
                "blocked_families": counts.blocked_families,
            },
            admin_reports={
                "daily_messages": reports.daily_messages,
                "weekly_messages": reports.weekly_messages,
                "coalesced_slots": reports.coalesced_slots,
                "empty_weekly_reports": reports.empty_weekly_reports,
                "blocked_groups": reports.blocked_groups,
            },
            cleanup={
                "submissions": cleanup.submissions,
                "families": cleanup.families,
                "messages": cleanup.messages,
                "unresolved": cleanup.unresolved,
                "total": cleanup.inventory.total,
                # Lists, not objects keyed by name, so the member names of
                # the document stay a fixed set.
                "inventory": [
                    {"category": category, "count": count}
                    for category, count in sorted(cleanup.inventory.counts.items())
                ],
                "message_states": [
                    {"state": state, "count": count}
                    for state, count in cleanup.message_states
                ],
            },
            mail_test_id=inputs.mail_test_id,
            cleanup_requests=[
                {"id": row.pk, "state": row.state, "created_at": row.created_at}
                for row in requests
            ],
            version=inputs.digest,
        )


def read_go_live_readiness(caller, service, campaign_id):
    """``go-live readiness``: the Go live page's Check step read, without its forms.

    Through ``go_live_inputs.collect_inputs`` under the work lock, as the
    page. The page records no view event, so neither does this. The
    current campaign is the default; a campaign that is not the current
    Testing draft is the page's ``stale_version``.
    """
    from .accounts.go_live_inputs import collect_inputs, recent_cleanup_requests
    from .accounts.policy import Capability

    def step():
        """Admit, read as the page does, then recheck."""
        actor = _admit(caller, service.store, Capability.CONFIGURE)
        target = _current_campaign(service, campaign_id)
        inputs, requests = _page_read(
            caller,
            service,
            actor,
            target,
            lambda: (
                collect_inputs(caller, service, target),
                recent_cleanup_requests(target),
            ),
        )
        model = GoLiveReadiness.build(inputs, requests)
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        return model

    return _held(step)


@dataclass(frozen=True)
class GoLiveProgress(ReadModel):
    """Production activation progress: the confirmation and its mail preparation.

    ``preparation`` is None when the campaign was confirmed before its start
    and has no initial mail to prepare. ``retry_available`` says the page
    offers its retry (the signed control itself is never shown). Each
    outcome compares the confirmed preview with what preparation produced,
    by its stored ``key``. A watch stops once nothing more happens on its
    own: no preparation, preparation complete, or its task has stopped (a
    failed task waits for the page's retry).
    """

    campaign_id: UUID
    campaign_state: str
    confirmation_id: UUID
    confirmed_at: datetime
    withdrawal_available: bool
    preparation: dict | None
    outcomes: list

    @property
    def terminal(self):
        """No preparation, a finished one, or a task that has stopped."""
        from .jobs.models import NONTERMINAL_STATES

        preparation = self.preparation
        return (
            preparation is None
            or preparation["complete"]
            or (
                preparation["task_state"] is not None
                and preparation["task_state"] not in NONTERMINAL_STATES
            )
        )

    @classmethod
    def build(cls, data):
        """Project ``confirmation_progress.progress``'s result."""
        demand, task = data["demand"], data["task"]
        return cls(
            campaign_id=data["campaign"].pk,
            campaign_state=data["campaign"].state,
            confirmation_id=data["receipt"].pk,
            confirmed_at=data["receipt"].created_at,
            withdrawal_available=bool(data["withdrawal_available"]),
            preparation=None
            if demand is None
            else {
                "complete": data["complete"],
                "task_id": None if task is None else task.pk,
                "task_state": None if task is None else task.state,
                "updated_at": None if task is None else task.updated_at,
                "phase": demand.phase,
                "items_completed": demand.items_completed,
                "groups_completed": demand.groups_completed,
                # The stored failure code; empty while nothing failed.
                "failure": demand.failure_code or None,
                "retry_available": data["control"] is not None,
            },
            outcomes=[
                {
                    name: row[name]
                    for name in ("key", "preview", "actual", "difference", "complete")
                }
                for row in data["outcomes"]
            ],
        )


def read_go_live_progress(caller, service, campaign_id):
    """``go-live progress``: the Production progress page's read, without its retry.

    Through ``confirmation_progress.progress`` under the work lock, as the
    page. The page records no view event, and its polls are passive, so
    neither the command nor its ``--watch`` records one. The current
    campaign is the default; a campaign that is not the current Production
    campaign (a Testing draft included) is the page's ``denied``, and the
    current Production campaign with no confirmation receipt is
    ``not_available``.
    """
    from .accounts.confirmation_progress import progress
    from .accounts.policy import Capability

    def step():
        """Admit, read as the page does, then recheck."""
        actor = _admit(caller, service.store, Capability.CONFIGURE)
        target = _current_campaign(service, campaign_id)
        data = _page_read(
            caller, service, actor, target, lambda: progress(caller, service, target)
        )
        model = GoLiveProgress.build(data)
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        return model

    return _held(step)


# ------------------------------------------------------------ system health


# -------------------------------------------------------------------- users
