"""Authorized Ministry follow-up edits; never a Family answer or a roster write."""

from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID, uuid5

from django.db import connection
from django.db.models import F

from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.export_services import admit_campaign
from parishkit.stewardship.responses.open_answers import answers_open
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import check_version

from .models import (
    CONTACT_CHANNELS,
    OPEN_STATES,
    RESOLVED_OUTCOMES,
    STAFF_STATES,
    MinistryRequest,
    MinistryWorkflowRevision,
)

MAX_NOTES, MAX_CONTACT_NOTES = 5000, 2000
# An outcome that records a roster change applies only to its own kind of
# request; every other resolved outcome applies to both. The request form
# offers outcomes_for(action), and _revise refuses anything else, so the two
# cannot disagree. The revision guard (schema/ministry_followup.sql) enforces
# the same pairing in SQL.
OUTCOME_ACTIONS = {"joined": "join", "leave_confirmed": "leave"}
# Stored outcomes no person records any more. Duplicate request (#1131): the
# system never creates duplicates (a Family resubmission replaces a request),
# so it was a rarely meaningful extra choice. Rows already resolved that way
# keep it and still read "Duplicate request"; the CHECK still admits it.
RETIRED_OUTCOMES = frozenset({"duplicate"})


def outcomes_for(action):
    """The resolved outcomes a join or leave request may record, in order."""
    return tuple(
        outcome
        for outcome in RESOLVED_OUTCOMES
        if OUTCOME_ACTIONS.get(outcome, action) == action
        and outcome not in RETIRED_OUTCOMES
    )


class FollowupRefusal(ValueError):
    """A follow-up edit the person can correct, named by a closed code.

    The request page shows it in place with the submitted values (#553);
    any other ValueError is a malformed form and gets the plain 400 page.
    """

    def __init__(self, code, **details):
        super().__init__(code)
        self.code, self.details = code, details


class MemberNotInSource(StaleRecordError):
    """A chosen request's Member is no longer in ParishSoft (#1217).

    ParishSoft no longer lists the Member in the request's Family, or lists
    them as inactive or deceased, so nothing can be recorded for the request
    (stewardship_ministry_request_member_status_v1). The pages never offer
    one; a page read before ParishSoft changed is refused like any other
    stale edit, ``request_id`` names the request for a bulk dialog, and
    ``because`` is what the worklist's notice says of it (#4299): no colleague
    changed anything. Nothing of the edit or batch is saved, and the request is
    unchanged.
    """

    # True of each of them: missing, in another Family, inactive, deceased.
    because = "ParishSoft no longer lists this Member as active in the Family"

    def __init__(self, request_id):
        super().__init__("A selected Ministry request's Member left ParishSoft.")
        self.request_id = request_id


class RequestSetAside(StaleRecordError):
    """A chosen request is set aside: its New Member is Ignored (#3307).

    Staff ignored the person the Family added, so nobody decides their requests
    until that Ignore is undone (review pipeline spec, "Requests of an ignored
    New Member"). The pages offer none of these; one from an old page, or that
    met the Ignore, is refused as a stale edit is, and ``because`` is what the
    worklist's notice says of it. Nothing of the edit or batch is saved.
    """

    because = "this New Member is Ignored"

    def __init__(self, request_id):
        super().__init__("A selected Ministry request is set aside.")
        self.request_id = request_id


@dataclass(frozen=True)
class WorkflowChange:
    """The complete resulting workflow of one edit, validated without a database.

    Follow-up has no assignee (#552): a Ministry's leader handles its requests,
    so every edit stores none, which also clears one recorded before then.
    """

    state: str
    outcome: str | None
    notes: str
    contact_channel: str | None = None
    contact_at: datetime | None = None
    contact_notes: str = ""

    def __post_init__(self):
        """Mirror the revision constraints so a bad form is a 400, not a 503."""
        # An open state has no outcome; each closed state admits only its own.
        outcomes = {
            "resolved": RESOLVED_OUTCOMES,
            "closed_no_response": ("no_response",),
        }
        contact = (self.contact_channel, self.contact_at)
        if not isinstance(self.notes, str) or not isinstance(self.contact_notes, str):
            raise ValueError("Invalid Ministry follow-up change.")
        # The mistakes a person can make on the form get their own code.
        if self.state == "resolved" and self.outcome is None:
            raise FollowupRefusal("outcome_required")
        if self.outcome == "other" and not self.notes.strip():
            raise FollowupRefusal("other_needs_notes")
        if (
            len(self.notes) > MAX_NOTES
            or len(self.contact_notes) > MAX_CONTACT_NOTES
            or self.state not in STAFF_STATES
            or self.outcome not in outcomes.get(self.state, (None,))
            or (contact == (None, None)) != (None in contact)
            or (contact == (None, None) and self.contact_notes)
            or (self.contact_channel not in (None, *CONTACT_CHANNELS))
            or (
                self.contact_at is not None
                and (
                    not isinstance(self.contact_at, datetime)
                    or self.contact_at.utcoffset() is None
                )
            )
        ):
            raise ValueError("Invalid Ministry follow-up change.")
        bounded_text(self.notes)
        bounded_text(self.contact_notes)


def authorize_ministry(store, actor_id, ministry_duid):
    """Reload coherent policy; old sessions and a known request UUID are not grants."""
    return authorize_ministries(store, actor_id, (ministry_duid,))


def authorize_ministries(store, actor_id, ministry_duids):
    """``authorize_ministry`` of several: one that isn't allowed refuses them all.

    The policy is reloaded once, not once for each Ministry (#4236). An edit
    calls this under the work order, which a change of roles or of who leads
    a Ministry waits for before it takes effect; and SQL checks the actor
    again at each revision.
    """
    principal = current_principal(store, actor_id)
    for ministry in ministry_duids:
        if not allows(principal, Capability.MINISTRY_FOLLOWUP, ministry_id=ministry):
            raise PermissionError("Ministry follow-up access is unavailable.")
    return principal


def _revise(store, actor_id, target, expected_version, request_key, change, system):
    """Append one revision, its exact projection and audit for a locked request.

    SQL independently checks authority, scope, replay uniqueness and the paired
    history/projection/audit, and stamps the attribution and resolution times.
    """
    intent = dict(
        request_id=target.pk, expected_version=expected_version, **asdict(change)
    )
    previous = MinistryWorkflowRevision.objects.filter(
        actor_id=actor_id, request_key=request_key
    ).first()
    if previous is not None:
        if any(getattr(previous, field) != value for field, value in intent.items()):
            raise ValueError("This request key is already bound.")
        return previous
    check_version(target, expected_version)
    # Closing always advances the version, so this catches only a form that was
    # rendered from an already closed, cancelled or superseded request.
    if target.state not in OPEN_STATES:
        raise StaleRecordError("This Ministry request is no longer open.")
    if change.state == "resolved" and change.outcome not in outcomes_for(target.action):
        raise FollowupRefusal(
            "outcome_kind", outcome=change.outcome, action=target.action
        )
    if change.contact_at is not None and change.contact_at > database_now():
        raise FollowupRefusal("contact_future")
    return write_revision(actor_id, target, intent, request_key, system)


def write_revision(actor_id, target, intent, request_key, system):
    """Append one checked revision, its exact projection and its audit event.

    ``intent`` holds the revision's fields (``request_id``,
    ``expected_version`` and the resulting workflow); the request's
    projection takes its state, outcome and the Ministry an Edit carries
    forward (``reviewed_ministry_duid``, #1684). The caller holds the work
    order and the request's row lock, and has checked the version, the
    replay and the change; SQL checks them all again.
    """
    # No edit stores an assignee (#552), and one recorded before then is
    # cleared: the CHECKs pair `new` with none, and nothing offers `assigned`.
    revision = MinistryWorkflowRevision.objects.create(
        actor_id=actor_id, request_key=request_key, assignee_id=None, **intent
    )
    MinistryRequest.objects.filter(pk=target.pk).update(
        state=intent["state"],
        outcome=intent["outcome"],
        reviewed_ministry_duid=intent.get("reviewed_ministry_duid"),
        assignee_id=None,
        version=F("version") + 1,
    )
    expected_version = intent["expected_version"]
    record_action(
        Action.MINISTRY_REQUEST_UPDATED,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor_id,
        subject_id=revision.pk,
        parish_id=system.active_configuration.parish.pk,
        campaign_id=target.submission.campaign_id,
        context={
            "outcome": Outcome.CHANGED,
            "before_version": expected_version,
            "after_version": expected_version + 1,
            "ministry_duid": target.ministry_duid,
        },
    )
    return revision


def _targets(store, actor_id, versions, *, gone_ok=False, recorded=None):
    """Lock requests in one stable order and authorize each Ministry.

    Each must be one whose answer may be reviewed now: live, or the current
    Testing rehearsal's (``open_answers``, #3151); any other reads as unknown.
    Then refuse the whole edit if any request's Member is no longer in
    ParishSoft (#1217, ``MemberNotInSource``): read after the locks and the
    scope check, so it names only a request the actor may edit. ``gone_ok``
    skips that refusal for the roster tick alone, whose work may still be
    real for such a Member (admin-portal spec, "Roster entry on Ministry
    requests"). Last, refuse it if any is set aside with its ignored New Member
    (``RequestSetAside``, #3307), the tick too.

    ``recorded`` says whether this very post was recorded before the Member
    left or was Ignored. Then neither refuses its repeat, which the caller
    answers from what was recorded, writing nothing (#3836). It is asked
    last, so never for a request outside the actor's scope.
    """
    rows = list(
        MinistryRequest.objects.select_for_update(of=("self",))
        .select_related("submission")
        .filter(answers_open("submission__"), pk__in=versions)
        .order_by("pk")
    )
    if len(rows) != len(versions):
        raise PermissionError("A Ministry request is unavailable.")
    # Authority follows each request's current Ministry: the one an Edit
    # carried forward, once edited (#1684).
    authorize_ministries(store, actor_id, {row.current_ministry_duid for row in rows})
    for campaign in {row.submission.campaign_id for row in rows}:
        admit_campaign(campaign, mutating=True)
    gone = (
        []
        if gone_ok
        else _not_in_source([row.pk for row in rows if row.entity_kind == "member"])
    )
    aside = set_aside([row.pk for row in rows if row.entity_kind == "proposed_member"])
    if (gone or aside) and not (recorded and recorded()):
        raise MemberNotInSource(gone[0]) if gone else RequestSetAside(aside[0])
    return rows


def set_aside(request_ids):
    """The given requests that are set aside with an ignored New Member, in id order.

    The same SQL reading the lists and the guards use
    (stewardship_ministry_request_set_aside_v1, #3307), read under the work order,
    which an Ignore takes too. One Entered in ParishSoft never is.
    """
    if not request_ids:
        return []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT t.id FROM unnest(%s::uuid[]) t(id) "
            "WHERE stewardship_ministry_request_set_aside_v1(t.id) ORDER BY t.id",
            [request_ids],
        )
        return [row[0] for row in cursor.fetchall()]


def _not_in_source(request_ids):
    """The given requests whose Member ParishSoft no longer lists, in id order.

    The same standing the selections filter on, from the same SQL
    (stewardship_ministry_request_member_status_v1, #1217); a Member the
    Family added on the form has none and is never listed.
    """
    if not request_ids:
        return []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT t.id FROM unnest(%s::uuid[]) t(id) "
            "WHERE stewardship_ministry_request_member_status_v1(t.id)<>'current' "
            "ORDER BY t.id",
            [request_ids],
        )
        return [row[0] for row in cursor.fetchall()]


def _system():
    """The active parish owns every audit event of this workflow."""
    return SystemConfiguration.objects.select_related(
        "active_configuration__parish"
    ).get()


def update_request(
    store, actor_id, request_id, *, expected_version, request_key, change
):
    """Apply one replay-safe Staff edit under the shared work order.

    A request whose Member is no longer in ParishSoft is refused
    (``MemberNotInSource``, #1217), as a stale edit is, and so is one set aside
    with its ignored New Member (``RequestSetAside``, #3307). A repeat of an
    edit saved before either returns its revision (#3841).
    """
    identities = (actor_id, request_id, request_key)
    if (
        any(not isinstance(value, UUID) for value in identities)
        or not isinstance(change, WorkflowChange)
        or type(expected_version) is not int
    ):
        raise ValueError("Invalid Ministry follow-up change.")
    with work_transaction():
        (target,) = _targets(
            store,
            actor_id,
            {request_id: expected_version},
            # ``_revise`` then answers the repeat, or refuses its key (#3841).
            recorded=MinistryWorkflowRevision.objects.filter(
                actor_id=actor_id, request_key=request_key, request_id=request_id
            ).exists,
        )
        return _revise(
            store, actor_id, target, expected_version, request_key, change, _system()
        )


def _latest_notes(request_ids):
    """Each request's current notes: the newest across its same-intent chain.

    A revision stores the complete resulting workflow, notes included, and
    the request page shows the newest one's notes; so a bulk revision carries
    each request's notes forward rather than clearing them. One statement
    reads them all, through the same chain the history uses.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT t.id,(SELECT v.notes "
            "FROM stewardship_ministry_workflow_chain_v1(t.id) c "
            "JOIN stewardship_ministry_revision v ON v.request_id=c.request_id "
            "ORDER BY c.depth,v.expected_version DESC LIMIT 1) "
            "FROM unnest(%s::uuid[]) t(id)",
            [list(request_ids)],
        )
        return {key: notes or "" for key, notes in cursor.fetchall()}


def bulk_key_for(bulk_key, request_id):
    """One request's replay key within a bulk action, derived from the page's.

    The page renders one key per bulk action; each request's revision takes
    its own key from it, so posting the same action again replays each
    request's revision instead of writing a second one.
    """
    return uuid5(bulk_key, str(request_id))
