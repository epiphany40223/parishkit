"""Pure lifecycle decisions, not authorization or proof of external readiness.

Owning transactions must lock and reload these facts and obtain the named
guards from trusted services. A True decision is never an activation permit:
token preparation, work drainage and current Google authorization have separate
owners. No caller may treat a serialized collection of booleans as evidence.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from .domain import CampaignState as State
from .domain import SystemMode as Mode
from .domain import UTCInterval


class Action(StrEnum):
    """Explicit commands; mode-only operations are not fake campaign transitions."""

    ACTIVATE = "activate"
    START = "start"
    CLOSE = "close"
    WITHDRAW = "withdraw"
    REOPEN = "reopen"
    ARCHIVE = "archive"
    UNARCHIVE = "unarchive"
    RETURN_TESTING = "return_testing"
    PURGE = "purge"
    PURGE_ABORT = "purge_abort"
    PURGE_COMPLETE = "purge_complete"
    PURGE_CLEANUP_FAILED = "purge_cleanup_failed"


class CampaignWorkKind(StrEnum):
    """Immutable routing classifications supplied by the owning durable work record.

    These are policy inputs, not caller-selectable authorization exemptions.
    Post-close reporting, operational mail and restore maintenance have separate
    owners and are deliberately not represented as ordinary campaign work.
    """

    LIVE_PREPARATION = "live_preparation"
    LIVE_DELIVERY = "live_delivery"
    REHEARSAL = "rehearsal"
    PREVIEW = "preview"
    READINESS_TEST = "readiness_test"


@dataclass(frozen=True)
class Transition:
    """Reviewable registry entry with immutable guard and attribution contracts."""

    sources: frozenset[State]
    targets: frozenset[State]
    actor: str
    guards: frozenset[str]
    modes: frozenset[Mode]
    # An Administrator's transition is explicitly confirmed. Since #1547 no
    # transition asks for a recent sign-in.
    confirmation: bool = False


def _transition(
    sources, targets, actor, *guards, modes=(Mode.TESTING, Mode.PRODUCTION)
):
    """Construct internal registry entries without mutable collections."""
    admin = actor == "administrator"
    if actor == "purge_worker":
        guards += ("no_current_campaign", "fenced_owner")
    return Transition(
        frozenset(sources),
        frozenset(targets),
        actor,
        frozenset(guards),
        frozenset(modes),
        admin,
    )


TRANSITIONS = MappingProxyType(
    {
        Action.ACTIVATE: _transition(
            [State.DRAFT],
            [State.SCHEDULED, State.ACTIVE],
            "administrator",
            "current",
            "readiness",
            "configuration_coherent",
            "cleanup_complete",
            "token_generation",
            "catch_up_demand",
            "no_restore",
            "no_purge",
            modes=(Mode.TESTING,),
        ),
        Action.START: _transition(
            [State.SCHEDULED],
            [State.ACTIVE],
            "boundary_worker",
            "current",
            "boundary_current",
            "no_restore",
            "no_purge",
            "fenced_owner",
            modes=(Mode.PRODUCTION,),
        ),
        Action.CLOSE: _transition(
            [State.ACTIVE],
            [State.CLOSED],
            "boundary_worker",
            "current",
            "boundary_current",
            "invalidate_family_access",
            "no_restore",
            "no_purge",
            "fenced_owner",
            modes=(Mode.PRODUCTION,),
        ),
        Action.WITHDRAW: _transition(
            [State.SCHEDULED],
            [State.DRAFT],
            "administrator",
            "current",
            "quiescent",
            "cancel_future_work",
            "invalidate_readiness",
            "no_restore",
            "no_purge",
            "reason",
            modes=(Mode.PRODUCTION,),
        ),
        Action.REOPEN: _transition(
            [State.CLOSED],
            [State.ACTIVE],
            "administrator",
            "current",
            "readiness",
            "configuration_coherent",
            "token_generation",
            "extended_end",
            "no_restore",
            "no_purge",
            "quiescent",
        ),
        Action.ARCHIVE: _transition(
            [State.CLOSED],
            [State.ARCHIVED],
            "administrator",
            "current",
            "quiescent",
            "post_close_resolved",
            "no_restore",
            "no_purge",
        ),
        Action.UNARCHIVE: _transition(
            [State.ARCHIVED],
            [State.CLOSED],
            "administrator",
            "current",
            "no_other_current",
            "quiescent",
            "no_restore",
            "no_purge",
        ),
        Action.RETURN_TESTING: _transition(
            [State.ARCHIVED],
            [State.ARCHIVED],
            "administrator",
            "current",
            "quiescent",
            "post_close_resolved",
            "no_restore",
            "no_purge",
            "clear_current_pointer",
        ),
        Action.PURGE: _transition(
            [State.ARCHIVED],
            [State.PURGING],
            "purge_worker",
            "purge_request",
            "purge_window",
            "no_current_campaign",
            "fresh_backup",
            "quiescent",
            modes=(Mode.TESTING,),
        ),
        Action.PURGE_ABORT: _transition(
            [State.PURGING],
            [State.ARCHIVED],
            "purge_worker",
            "no_deletion_committed",
            modes=(Mode.TESTING,),
        ),
        Action.PURGE_COMPLETE: _transition(
            [State.PURGING, State.PURGE_CLEANUP_FAILED],
            [State.PURGED],
            "purge_worker",
            "database_deleted",
            "files_deleted",
            "fenced_owner",
            modes=(Mode.TESTING,),
        ),
        Action.PURGE_CLEANUP_FAILED: _transition(
            [State.PURGING],
            [State.PURGE_CLEANUP_FAILED],
            "purge_worker",
            "database_deleted",
            "fenced_owner",
            modes=(Mode.TESTING,),
        ),
    }
)


@dataclass(frozen=True)
class CampaignFacts:
    """A point-in-time view; constructor rejects noncanonical identity and mode."""

    state: State
    mode: Mode
    interval: UTCInterval
    current: bool
    restore_required: bool = False
    delivery_paused: bool = False
    catch_up_pending: bool = False

    def __post_init__(self):
        """Reject strings/bools that could silently masquerade as trusted facts."""
        if not isinstance(self.state, State) or not isinstance(self.mode, Mode):
            raise ValueError("Canonical lifecycle and mode are required.")
        if not isinstance(self.interval, UTCInterval):
            raise ValueError("A resolved campaign interval is required.")
        for name in (
            "current",
            "restore_required",
            "delivery_paused",
            "catch_up_pending",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError("Campaign flags must be booleans.")


def portal_admitted(facts: CampaignFacts, now: datetime) -> bool:
    """Gate exactly by dates even when persisted start/close processing lags.

    Production admits the campaign within its dates. Testing admits the
    current draft at any time before its end, so Staff can try the Family
    form in the weeks before the start (#3143); go-live deletes the answers.
    This opens the portal only: scheduled Testing mail still waits for the
    start (``campaign_work_admitted`` and planning's own window).
    """
    within = facts.interval.contains(now)
    if not facts.current or facts.restore_required:
        return False
    if facts.mode is Mode.TESTING:
        return facts.state is State.DRAFT and now < facts.interval.end
    return within and facts.state in {State.SCHEDULED, State.ACTIVE}


def staff_entry_admitted(facts: CampaignFacts, now: datetime) -> bool:
    """Admission for a Family session Staff opened through Open form (#2294).

    The Family portal's own admission, and also a Production campaign whose
    end has passed, closed or not yet processed: Staff can always enter or
    replace a Family's response for the current campaign once it has begun,
    with no cutoff. In Testing it is exactly the portal's admission (the
    current draft until its end, #205 and #3143), so Open form works there
    too. An archived (or later) campaign stays refused, and so does a
    Production campaign that has not started. Families' own codes and links
    never use this; only the
    hand-off's sign-in and the Family session it creates do
    (``family_authentication._scope``).
    """
    if portal_admitted(facts, now):
        return True
    return (
        facts.current
        and not facts.restore_required
        and facts.mode is Mode.PRODUCTION
        and facts.state in {State.SCHEDULED, State.ACTIVE, State.CLOSED}
        and facts.interval.start <= now
    )


class StaffEntryRefusal(StrEnum):
    """Why Open form is unavailable for a campaign now (#3142)."""

    NOT_CURRENT = "not_current"
    RESTORE_REVIEW = "restore_review"
    ARCHIVED = "archived"
    NOT_STARTED = "not_started"
    DATES_PASSED = "dates_passed"
    # Refused, with no reason these facts can name.
    OTHER = "other"


def staff_entry_refusal(facts: CampaignFacts, now: datetime):
    """Why ``staff_entry_admitted`` says no, or None when it says yes.

    The admission alone decides; this only names its refusal, so a change to
    the admission needs none here: a case it starts to admit never gets to a
    reason. A refusal the facts do not explain is ``OTHER``, never a guess.
    """
    if staff_entry_admitted(facts, now):
        return None
    if not facts.current:
        return StaffEntryRefusal.NOT_CURRENT
    if facts.restore_required:
        return StaffEntryRefusal.RESTORE_REVIEW
    if facts.state is State.ARCHIVED:
        return StaffEntryRefusal.ARCHIVED
    # Only a campaign whose mode and state are admitted once its dates allow
    # is refused because of those dates.
    draft = facts.mode is Mode.TESTING and facts.state is State.DRAFT
    live = facts.mode is Mode.PRODUCTION and facts.state in {
        State.SCHEDULED,
        State.ACTIVE,
        State.CLOSED,
    }
    if (draft or live) and now < facts.interval.start:
        return StaffEntryRefusal.NOT_STARTED
    if draft and now >= facts.interval.end:
        return StaffEntryRefusal.DATES_PASSED
    return StaffEntryRefusal.OTHER


def campaign_work_admitted(facts: CampaignFacts, now: datetime, kind: CampaignWorkKind):
    """Decide ordinary/live versus explicit-test applicability, not authorization.

    The owner must reload immutable routing under the work/admission locks;
    selecting an enum in a web request must never grant an exemption.
    """
    facts.interval.contains(now)  # Validate the instant even for an explicit preview.
    if not isinstance(kind, CampaignWorkKind):
        raise ValueError("A canonical campaign work kind is required.")
    if not facts.current or facts.restore_required:
        return False
    if kind in {CampaignWorkKind.PREVIEW, CampaignWorkKind.READINESS_TEST}:
        return facts.state in {
            State.DRAFT,
            State.SCHEDULED,
            State.ACTIVE,
            State.CLOSED,
            State.ARCHIVED,
        }
    # The portal opens a Testing draft before its start (#3143); ordinary
    # work, a rehearsal's included, always waits for it.
    if now < facts.interval.start or not portal_admitted(facts, now):
        return False
    if kind is CampaignWorkKind.REHEARSAL:
        return facts.mode is Mode.TESTING
    if facts.mode is not Mode.PRODUCTION or facts.catch_up_pending:
        return False
    return kind is not CampaignWorkKind.LIVE_DELIVERY or not facts.delivery_paused


def transition_target(
    action: Action,
    facts: CampaignFacts,
    now: datetime,
    *,
    proposed_interval: UTCInterval | None = None,
) -> State | None:
    """Return a date/state-eligible target, never proof that registry guards passed."""
    # Validate now even for an operation with no date predicate.
    within = facts.interval.contains(now)
    if not isinstance(action, Action):
        raise ValueError("A canonical lifecycle action is required.")
    if proposed_interval is not None and not isinstance(proposed_interval, UTCInterval):
        raise ValueError("A resolved proposed campaign interval is required.")
    rule = TRANSITIONS[action]
    if facts.state not in rule.sources or facts.mode not in rule.modes:
        return None
    if "current" in rule.guards and not facts.current:
        return None
    if "no_restore" in rule.guards and facts.restore_required:
        return None
    if "no_current_campaign" in rule.guards and facts.current:
        return None
    if action is Action.ACTIVATE:
        if now >= facts.interval.end:
            return None
        return State.ACTIVE if within else State.SCHEDULED
    if action in {Action.START, Action.CLOSE, Action.WITHDRAW, Action.REOPEN}:
        if action is Action.START and now < facts.interval.start:
            return None
        if action is Action.CLOSE and now < facts.interval.end:
            return None
        if action is Action.WITHDRAW and now >= facts.interval.start:
            return None
        if action is Action.REOPEN and (
            proposed_interval is None
            or proposed_interval.start != facts.interval.start
            or proposed_interval.end <= facts.interval.end
            or not proposed_interval.contains(now)
        ):
            return None
    return next(iter(rule.targets))


def draft_creation_admitted(*, mode, current_id, states, nonterminal_purge):
    """Require the global purge-request fact, not only visible purge lifecycle
    states.
    """
    if not isinstance(mode, Mode) or type(nonterminal_purge) is not bool:
        raise ValueError("Canonical creation facts are required.")
    states = tuple(states)
    if any(not isinstance(state, State) for state in states):
        raise ValueError("Canonical campaign states are required.")
    return (
        mode is Mode.TESTING
        and current_id is None
        and not nonterminal_purge
        and all(state in {State.ARCHIVED, State.PURGED} for state in states)
    )


def structural_edit_admitted(state: State, *, ever_active: bool, locked: bool):
    """Only withdrawal can unlock a never-active draft; Testing alone is not enough."""
    if not isinstance(state, State) or any(
        type(v) is not bool for v in (ever_active, locked)
    ):
        raise ValueError("Canonical structural-lock facts are required.")
    return state is State.DRAFT and not ever_active and not locked


def transition_audit_event(action: Action) -> str:
    """Derive a stable event name; owning workflows emit its validated payload."""
    if not isinstance(action, Action):
        raise ValueError("A canonical lifecycle action is required.")
    return "campaign_" + action.value
