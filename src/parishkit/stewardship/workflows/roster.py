"""The roster Entered in ParishSoft tick on resolved Ministry requests (#528).

The ParishSoft API cannot change Ministry rosters, so a join or leave that a
person resolved (*joined* or *leave confirmed*) is entered in ParishSoft by
hand. Staff and Admin record that here: each set or clear is one immutable
``MinistryRosterEntry`` row, and the latest row is the current state.
Clearing a mark is Back to review of Entered by hand, with a required
note (#1840): ``review.undo_entered`` and the worklist's undo record it,
as a revision paired with the clearing row (migration 0148). Ministry
requests' worklist marks several at once through its own decisions
(``review.MinistryDecisions``). A request resolved because the ParishSoft
roster already showed the change (it has a resolution source) needs no
tick. SQL checks the actor,
the request, the sequence and the audit again
(``schema/migrations/0061_roster_entries.sql``,
``0148_ministry_terminal_undo.sql``).

Ministry leaders see the tick but never set it: its readers here take no
principal, and the views show it read-only to them.
"""

from uuid import UUID

from django.db.models import OuterRef, Subquery

from parishkit.stewardship.accounts.actor_names import actor_names, actor_of
from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.export_services import admit_campaign
from parishkit.stewardship.responses.open_answers import answers_open
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.review_worklist import TYPED_TWICE

from .followup import RequestSetAside, set_aside
from .models import MinistryRequest, MinistryRosterEntry

ROSTER_OUTCOMES = frozenset({"joined", "leave_confirmed"})


class AlreadyEntered(StaleRecordError):
    """Somebody marked this request Entered by hand before this mark (#4358).

    So the change may be in ParishSoft twice, which no refresh finds: it asks
    only whether the Member is in the Ministry. ``because`` is what the
    worklist's notice says of it, ``count`` how many requests of the same mark
    have it, and ``left`` whether one is left that nobody changed.
    """

    because = TYPED_TWICE

    def __init__(self, request_id, *, count=1, left=False):
        super().__init__("The Ministry request is already marked Entered by hand.")
        self.request_id, self.count, self.left = request_id, count, left


def eligible(request):
    """Whether a request takes the tick: a person resolved it as a roster change.

    ``request`` is a ``MinistryRequest`` or a follow-up row (a mapping with
    ``state``, ``outcome`` and ``source_resolved``). A row set aside with its
    ignored New Member takes none (#3307); the services ask that of a
    ``MinistryRequest`` themselves.
    """
    if isinstance(request, MinistryRequest):
        return (
            request.state == "resolved"
            and request.outcome in ROSTER_OUTCOMES
            and request.resolution_source_id is None
        )
    return (
        request["state"] == "resolved"
        and request["outcome"] in ROSTER_OUTCOMES
        and not request["source_resolved"]
        and not request.get("set_aside")
    )


def can_tick(principal):
    """Admin and Staff set the tick or undo it; a Ministry leader never does.

    ``MINISTRY_FOLLOWUP`` without a Ministry is granted only to the global
    operational roles; a leader holds it only for their own Ministries.
    """
    return allows(principal, Capability.MINISTRY_FOLLOWUP)


def roster_marks(request_ids):
    """Each request's current tick: ``{id: {entered, sequence, at, by}}``.

    Requests with no row are absent (not entered, sequence 0). One query,
    for the requests a page shows.
    """
    latest = MinistryRosterEntry.objects.filter(request_id=OuterRef("request_id"))
    rows = (
        MinistryRosterEntry.objects.filter(request_id__in=list(request_ids))
        .filter(sequence=Subquery(latest.order_by("-sequence").values("sequence")[:1]))
        .values("request_id", "entered", "sequence", "created_at", "actor_id")
    )
    rows = list(rows)
    # By name for the pages, by address for the files (#2259).
    names = actor_names(row["actor_id"] for row in rows)
    return {
        str(row["request_id"]): {
            "entered": row["entered"],
            "sequence": row["sequence"],
            "at": row["created_at"],
            # A marker whose portal user is gone, named as the other
            # worklists name one.
            "by": actor_of(names, row["actor_id"]),
        }
        for row in rows
    }


def mark(row, marks):
    """Add the tick fields a page draws to one follow-up row, in place."""
    current = marks.get(str(row["id"]), {})
    row["roster_eligible"] = eligible(row)
    row["roster_entered"] = bool(current.get("entered"))
    row["roster_sequence"] = current.get("sequence", 0)
    row["roster_at"] = current.get("at")
    row["roster_by"] = current.get("by", "")
    return row


def _valid_keys(actor_id, request_key):
    """Whether the actor and request key are UUIDs, as every tick needs."""
    return isinstance(actor_id, UUID) and isinstance(request_key, UUID)


def _valid_sequence(sequence):
    """Whether ``sequence`` is a next sequence a tick can take."""
    return type(sequence) is int and 1 <= sequence < 2**63 - 1


def latest_entry(target):
    """The request's latest roster entry, or None; read under its lock."""
    return (
        MinistryRosterEntry.objects.filter(request_id=target.pk)
        .order_by("-sequence")
        .first()
    )


def holds_mark(target):
    """Whether a locked request is marked Entered by hand, confirmed or not."""
    latest = latest_entry(target)
    return bool(latest and latest.entered) and eligible(target)


def _record(actor_id, target, *, sequence, entered, request_key, system, version=None):
    """Write one tick on a locked, admitted request, with its audit event.

    The caller holds the work order, the request's row lock and the
    campaign's admission. A replay (the same actor and ``request_key``)
    returns the first row, or is refused when it meant something else. A
    request that does not take the tick, or a tick that already says so, is
    a ValueError; a sequence other than the current one plus one is stale,
    and so is a request no longer at ``version``, where that is given. A stale
    mark on a request that holds one is ``AlreadyEntered``.
    """
    intent = dict(request_id=target.pk, sequence=sequence, entered=entered)
    previous = MinistryRosterEntry.objects.filter(
        actor_id=actor_id, request_key=request_key
    ).first()
    if previous is not None:
        if any(getattr(previous, key) != value for key, value in intent.items()):
            raise ValueError("This request key is already bound.")
        return previous
    current = latest_entry(target)
    twice = entered and bool(current and current.entered) and eligible(target)
    if version is not None and target.version != version:
        if twice:
            raise AlreadyEntered(target.pk)
        raise StaleRecordError("The Ministry request changed.")
    if not eligible(target):
        raise ValueError("This request does not take the roster tick.")
    if sequence != (current.sequence if current else 0) + 1:
        if twice:
            raise AlreadyEntered(target.pk)
        raise StaleRecordError("The roster tick changed.")
    if entered == (current.entered if current else False):
        raise ValueError("The roster tick already says so.")
    entry = MinistryRosterEntry.objects.create(
        actor_id=actor_id, request_key=request_key, **intent
    )
    record_action(
        Action.MINISTRY_ROSTER_ENTERED,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor_id,
        subject_id=entry.pk,
        parish_id=system.active_configuration.parish.pk,
        campaign_id=target.submission.campaign_id,
        context={
            "outcome": Outcome.CHANGED,
            "before_version": sequence - 1,
            "after_version": sequence,
            "ministry_duid": target.ministry_duid,
        },
    )
    return entry


def _system():
    """The active parish's system row, which every audit event names."""
    return SystemConfiguration.objects.select_related(
        "active_configuration__parish"
    ).get()


def set_roster_entered(
    store, actor_id, request_id, *, sequence, entered, request_key, version=None
):
    """Set one request's tick, replay-safe, under the work order.

    ``sequence`` is the tick's next sequence as the page saw it (its current
    sequence plus one), so a page drawn before someone else's change is
    refused as stale rather than undoing it. ``version`` is the request's as
    the page saw it: a request sent back and accepted again since, perhaps
    for another Ministry, has the same sequence but is stale too (#3752). It
    is None from a page drawn before its form held one, which is checked by
    its sequence alone. The same ``request_key`` with the
    same intent returns the first row; with another intent it is refused.
    Clearing it is Back to review, with a note (``review.undo_entered``,
    #1840), so ``entered`` false is refused here.
    """
    if (
        not _valid_keys(actor_id, request_key)
        or not isinstance(request_id, UUID)
        or not _valid_sequence(sequence)
        or entered is not True
    ):
        raise ValueError("Invalid roster entry.")
    with work_transaction():
        if not can_tick(current_principal(store, actor_id)):
            raise PermissionError("The roster tick is unavailable.")
        target = (
            MinistryRequest.objects.select_for_update(of=("self",), no_key=True)
            .select_related("submission")
            .get(answers_open("submission__"), pk=request_id)
        )
        admit_campaign(target.submission.campaign_id, mutating=True)
        # A mark recorded before the Ignore, and undone since, is answered as
        # any repeat is, by ``_record`` (#3841).
        recorded = MinistryRosterEntry.objects.filter(
            actor_id=actor_id, request_key=request_key, request_id=request_id
        )
        if set_aside([target.pk]) and not recorded.exists():
            raise RequestSetAside(target.pk)
        return _record(
            actor_id,
            target,
            sequence=sequence,
            entered=entered,
            request_key=request_key,
            system=_system(),
            version=version,
        )
