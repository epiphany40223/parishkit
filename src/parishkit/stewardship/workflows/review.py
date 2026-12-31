"""The review pipeline's decisions on Ministry requests (#1684).

Ministry requests is the Ministry stream's review worklist
([review pipeline](docs/specs/stewardship/review-pipeline/spec.md)). Each
decision a row icon, the bulk bar or Add sends (``web.review_worklist``'s
``WorklistDecision``) is recorded here, as the stream's ``DecisionService``:

- Accept resolves a join as joined and a leave as leave confirmed; Ignore
  as declined (a leave's "Stayed in the Ministry").
- Edit accepts with another Ministry carried forward
  (``reviewed_ministry_duid``); the Family's stays as answered.
- Back to review returns an accepted or ignored request to In progress, a
  request the parish added too (#2173: Ignore, not Back to review, is how
  Staff drop one, so it never leaves the lists). On a terminal stage it
  undoes only the terminal step, with a required note (#1840): Entered by
  hand or Confirmed keeps the decision (the tick, if set, is cleared, and
  the request's version moves past any refresh check), so the request is To
  enter by hand again; a request the refresh resolved goes back to To
  review (``_undo``).
- Entered by hand ticks Entered in ParishSoft (``roster``), Staff only.
- Add creates a request the Family did not ask for on that Family's latest
  live response, then accepts it.

Every decision is one revision of its request, written through
``followup.write_revision`` with its own audit event, under the shared work
order with the requests locked first; a bulk decision is all or none. What
each reader may do is the pipeline's role-action table
(``pipeline.allowed_actions``) at the request's current stage, and the SQL
guards (migrations 0131, 0148 and 0180) check it all again. The stage is the pipeline's
mapping (``ministry_placement``) of the locked row, so a decision against a
row someone else changed first is a ``StaleDecision``, never a guess. A
roster tick or a refresh check moves the stage without advancing the
request's version, so a decision also names the stage its reader saw
(``_changed``, #3752).
"""

from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

from django.db import IntegrityError, connection, transaction
from django.db.models import Q

from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.audit.schemas import Action as AuditAction
from parishkit.stewardship.audit.schemas import ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.observability import bound_correlation, correlation
from parishkit.stewardship.pipeline import (
    ROLES,
    TERMINAL_STAGES,
    Action,
    Decision,
    NoteRequired,
    Stage,
    Stream,
    allowed_actions,
    ministry_placement,
    undo_needs_note,
)
from parishkit.stewardship.reports.export_services import admit_campaign
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.responses.open_answers import answers_open, same_answers
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.review_worklist import (
    WORDS,
    StaleDecision,
    accepted_words,
    back_words,
)

from . import roster
from .followup import (
    MemberNotInSource,
    _latest_notes,
    _system,
    _targets,
    authorize_ministry,
    bulk_key_for,
    write_revision,
)
from .models import (
    ACCEPTED_OUTCOMES,
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
    RefreshCheck,
)

# What Accept records for each kind of request, and what Ignore records.
ACCEPT_OUTCOME = {"join": "joined", "leave": "leave_confirmed"}
IGNORE_OUTCOME = "declined"
MAX_NOTE = 2000


class DecisionRefusal(ValueError):
    """A decision the reader can correct, in plain words for its dialog.

    Add's checks (a DUID ParishSoft's data does not hold, a Family with no
    response, a request that already exists) raise it; the view answers 400
    with the message, which the dialog shows below its buttons.
    """

    def __init__(self, code, message):
        super().__init__(code)
        self.code, self.message = code, message


def reader_roles(principal):
    """The pipeline roles a principal holds (an Administrator holds all three)."""
    return frozenset(principal.roles) & frozenset(ROLES)


def leads(principal, ministry_duid):
    """Whether the reader may decide on a request about ``ministry_duid``."""
    return allows(principal, Capability.MINISTRY_FOLLOWUP, ministry_id=ministry_duid)


def placement(
    *,
    state,
    outcome,
    source_resolved,
    roster_entered,
    reviewed,
    added,
    confirmed=False,
):
    """A request's stage, with the decision the pipeline words it by.

    ``pipeline.ministry_placement`` knows only the stored workflow; an
    accepted request with an Edit's Ministry is Accepted (edited), and one
    the parish added is Added by the parish (spec, "Reviewed stage").
    ``confirmed`` is whether its latest refresh check Confirmed it (#1689).
    """
    found = ministry_placement(
        state="new" if state == "assigned" else state,
        outcome=outcome,
        source_resolved=source_resolved,
        roster_entered=roster_entered,
        confirmed=confirmed,
    )
    if found.decision is Decision.ACCEPTED and added:
        return replace(found, decision=Decision.ADDED)
    if found.decision is Decision.ACCEPTED and reviewed:
        return replace(found, decision=Decision.ACCEPTED_EDITED)
    return found


def _locked_placement(target):
    """The stage of a locked request, its roster tick and checks read under the lock.

    A request a refresh check Confirmed at its version (#1689) is Confirmed:
    Back to review undoes that (#1840), advancing the version past the
    check, which its revision guard reads too.
    """
    latest = (
        MinistryRosterEntry.objects.filter(request_id=target.pk)
        .order_by("-sequence")
        .first()
    )
    return placement(
        state=target.state,
        outcome=target.outcome,
        source_resolved=target.resolution_source_id is not None,
        roster_entered=bool(latest and latest.entered),
        reviewed=target.reviewed_ministry_duid is not None,
        added=target.parish_added,
        confirmed=RefreshCheck.objects.filter(
            request_id=target.pk, item_version=target.version, outcome="confirmed"
        ).exists(),
    )


# What a Ministry leader sees of an accepted request, whether or not Staff
# entered it yet: never the update phase (#1160).
ACCEPTED = Decision.ACCEPTED.value


def reader_stage(placement, leader):
    """The value of the stage ``placement`` shows its reader: its own or, for
    a Ministry leader, Accepted in place of the two stages of the update phase."""
    if leader and placement.stage in (Stage.TO_ENTER_BY_HAND, Stage.ENTERED_BY_HAND):
        return ACCEPTED
    return placement.stage.value


def _changed(target, version, seen, current, principal):
    """Whether a locked request is no longer what the decision's page showed.

    Its version says so or, where that is the same, its stage: a roster tick
    is a row of its own, so a colleague's Entered by hand leaves the version
    alone, and a Back to review meant to undo the Accept would remove that
    mark instead (#3752). ``current`` is the request's locked placement and
    ``seen`` the stage the reader saw (``reader_stage``), or None from a page
    drawn before its forms carried one. Then the version alone is checked, as
    it was: every action of a page left open over an update goes on working,
    and the page sends its stages once it is loaded or redrawn.
    """
    return target.version != version or (
        seen is not None
        and seen != reader_stage(current, leader=not roster.can_tick(principal))
    )


def _stale(target):
    """A StaleRecordError naming ``target``, so a bulk notice names its row."""
    error = StaleRecordError("The Ministry request changed.")
    error.request_id = target.pk
    return error


def _ids(posted):
    """What was posted for each item id (its version, or the stage seen), by
    request UUID (a malformed id is a 400)."""
    return {UUID(identity): value for identity, value in posted.items()}


def _number(fields, name):
    """A posted Ministry number, else ValueError."""
    values = fields.get(name) or []
    if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
        raise ValueError("Choose a Ministry.")
    return int(values[0])


def _ministry(fields, name, campaign_id):
    """A posted Ministry number the campaign asks about, else ValueError."""
    duid = _number(fields, name)
    if duid not in campaign_ministries(campaign_id):
        raise ValueError("That Ministry is not part of this campaign.")
    return duid


def campaign_ministries(campaign_id):
    """The Ministry numbers the campaign asks about, from its configuration."""
    configuration = (
        Campaign.objects.select_related("active_configuration")
        .get(pk=campaign_id)
        .active_configuration
    )
    return frozenset(int(duid) for duid in configuration.values["ministry_duids"])


def _posted(revision):
    """The worklist decision a recorded revision was posted as, or None.

    Read from the request's revisions alone, never from the request as it is
    now. Only the undo of a terminal step leaves an accepted request
    accepted (``undo_intent``; the SQL guard admits no other), so the
    revision before tells it from an Accept or Edit.
    """
    if revision.state == "in_progress":
        return Action.BACK_TO_REVIEW
    if revision.outcome == IGNORE_OUTCOME:
        return Action.IGNORE
    if revision.outcome not in ACCEPTED_OUTCOMES:
        return None
    before = (
        MinistryWorkflowRevision.objects.filter(
            request_id=revision.request_id,
            expected_version__lt=revision.expected_version,
        )
        .order_by("-expected_version")
        .first()
    )
    if before is not None and before.state == "resolved":
        return Action.BACK_TO_REVIEW
    return Action.EDIT if revision.reviewed_ministry_duid else Action.ACCEPT


def _check_repeat(previous, version, decision):
    """Refuse ``decision`` if its key recorded another one, in ``previous``.

    The one check of every repeated revision (#3841): it compares with what
    was first posted, whatever became of the request since. A roster entry holds no
    version or note, so a repeated mark needs only to have been a mark.
    """
    if decision.action is Action.ENTERED_BY_HAND:
        same = previous.entered
    else:
        same = (previous.expected_version, previous.decision_note) == (
            version,
            decision.note,
        ) and _posted(previous) is decision.action
        if same and decision.action is Action.EDIT:
            chosen = _number(decision.fields, "value")
            same = previous.reviewed_ministry_duid == chosen
    if not same:
        raise ValueError("This request key is already bound.")


# The Ministry actions whose decision records no note: a roster tick has
# none, so its worklist dialog shows none (``web.review_worklist.build``'s
# ``silent``) and ``MinistryDecisions`` refuses one.
SILENT = frozenset({Action.ENTERED_BY_HAND})


class MinistryDecisions:
    """The Ministry stream's ``DecisionService`` for one campaign's worklist.

    ``store`` is the policy store the actor is reloaded from; ``namer``
    names one request as its row does ("Smith, Ann — Choir"), for the
    notice, or returns None when it cannot.
    """

    def __init__(self, store, campaign_id, *, namer=None):
        self.store = store
        self.campaign_id = campaign_id
        self.namer = namer or (lambda request_id: None)

    def decide(self, principal, decision):
        """Record ``decision`` for ``principal``; the notice the page shows.

        A request someone else changed first (its version, its stage, its
        roster tick, or its Member leaving ParishSoft) is a
        ``StaleDecision`` naming it, and nothing is recorded, as for one set
        aside with its ignored New Member, which the notice says (#3307). A
        repeat of a decision recorded before either gets its notice again
        (#3836). A request outside the reader's scope is a PermissionError;
        anything the request's stage does not offer, or a malformed field,
        is a ValueError.
        """
        actor = principal.identity
        if len(decision.note) > MAX_NOTE:
            raise ValueError("A decision note is too long.")
        # A roster tick records no note (its dialog shows none, ``SILENT``).
        if decision.action in SILENT and decision.note:
            raise ValueError("Entered by hand takes no note.")
        try:
            if decision.action is Action.ADD:
                return self._add(actor, decision)
            return self._decide(actor, decision)
        except (MemberNotInSource, StaleRecordError) as error:
            request_id = getattr(error, "request_id", None)
            raise StaleDecision(
                self.namer(request_id) if request_id else None,
                because=getattr(error, "because", None),
                count=getattr(error, "count", 1),
                left=getattr(error, "left", True),
            ) from None

    def _decide(self, actor, decision):
        """Record one decision on every chosen request, all or none."""
        versions, seen = _ids(decision.versions), _ids(decision.seen)
        with correlation(bound_correlation()), work_transaction():
            principal = current_principal(self.store, actor)
            roles = reader_roles(principal)
            try:
                # The roster tick is recorded for a Member no longer in
                # ParishSoft too: the roster work may still be real. A repeat
                # of a recorded decision goes on to ``_one``, which checks
                # that it asks the same and writes nothing (#3836).
                targets = _targets(
                    self.store,
                    actor,
                    versions,
                    gone_ok=decision.action is Action.ENTERED_BY_HAND,
                    recorded=lambda: self._replayed(actor, decision, versions),
                )
            except PermissionError:
                # A replay, or a post outdated by someone else's decision,
                # can find the reader no longer leads the request's current
                # Ministry (a Back to review returns an edited request to
                # the Family's): that is a change since the page, not a
                # denial. Only for a reader who could have seen each request
                # (one of its Ministries, an Edit's included), so a request
                # never in their scope still reads as unknown.
                found = list(MinistryRequest.objects.filter(pk__in=versions))
                if len(found) != len(versions) or not all(
                    _ever_led(principal, row) for row in found
                ):
                    raise
                if self._replayed(actor, decision, versions):
                    return self._notice(principal, decision, list(versions))
                if any(versions[row.pk] != row.version for row in found):
                    raise StaleRecordError("A Ministry request changed.") from None
                raise
            if any(t.submission.campaign_id != self.campaign_id for t in targets):
                raise PermissionError("A Ministry request is unavailable.")
            system = _system()
            notes = _latest_notes(versions)
            written = 0
            for index, target in enumerate(targets):
                key = (
                    bulk_key_for(decision.key, target.pk)
                    if decision.bulk
                    else decision.key
                )
                try:
                    written += self._one(
                        principal,
                        roles,
                        target,
                        versions[target.pk],
                        seen.get(target.pk),
                        key,
                        decision,
                        notes[target.pk],
                        system,
                    )
                except StaleRecordError as error:
                    if decision.action is not Action.ENTERED_BY_HAND:
                        raise
                    # Those before it did not change, and hold this very mark.
                    rest = targets[index:]
                    raise self._marked_first(
                        error, principal, roles, rest, versions, seen, left=index > 0
                    ) from None
            if decision.bulk and written:
                record_action(
                    AuditAction.MINISTRY_FOLLOWUP_BULK_APPLIED,
                    actor_kind=ActorKind.PORTAL_USER,
                    actor_id=actor,
                    subject_id=self.campaign_id,
                    parish_id=system.active_configuration.parish.pk,
                    campaign_id=self.campaign_id,
                    context={
                        "outcome": Outcome.CHANGED,
                        "count": written,
                        "matching_count": len(versions),
                    },
                )
        return self._notice(principal, decision, targets)

    def _replayed(self, actor, decision, versions):
        """Whether this actor already recorded ``decision`` on every request.

        Each under its own key: a key bound to another request says nothing
        about these, and one that recorded another decision is refused
        (``_check_repeat``).
        """
        keys = [
            bulk_key_for(decision.key, request) if decision.bulk else decision.key
            for request in versions
        ]
        written = (
            MinistryRosterEntry
            if decision.action is Action.ENTERED_BY_HAND
            else MinistryWorkflowRevision
        )
        found = list(
            written.objects.filter(
                actor_id=actor, request_key__in=keys, request_id__in=versions
            )
        )
        if len(found) != len(versions):
            return False
        for previous in found:
            _check_repeat(previous, versions[previous.request_id], decision)
        return True

    def _one(
        self, principal, roles, target, version, seen, key, decision, notes, system
    ):
        """Record ``decision`` on one locked request; 1 if written, 0 on replay.

        The request must still be what the page showed (``_changed``), and
        the action one its current stage offers this reader (the pipeline's
        table): the page offered it, so a request whose stage changed since
        is stale. A replayed key returns without writing, as long as it meant
        the same.
        """
        action = decision.action
        current, offered, changed = self._now(principal, roles, target, version, seen)
        if action is Action.ENTERED_BY_HAND:
            return self._entered(principal, target, changed, key, offered)
        previous = target.revisions.filter(
            actor_id=principal.identity, request_key=key
        ).first()
        if previous is not None:
            # A replay, before any rule about the request as it is now
            # (which this key's own revision changed).
            _check_repeat(previous, version, decision)
            return 0
        # A newer request for the same Ministry changes nothing here: this one
        # counts until somebody closes it (#3325).
        if changed or action not in offered:
            raise _stale(target)
        if (
            action is Action.BACK_TO_REVIEW
            and undo_needs_note(current.stage)
            and not decision.note.strip()
        ):
            # Only a terminal step's undo needs one; reopening an Ignored
            # request takes an optional note (#1889).
            raise NoteRequired(f"Undoing {current.stage.label} needs a note.")
        if action is Action.BACK_TO_REVIEW and current.stage in TERMINAL_STAGES:
            _undo(principal.identity, target, version, key, decision.note, current)
            return 1
        intent = self._intent(target, version, decision, notes)
        if action is Action.EDIT:
            authorize_ministry(
                self.store, principal.identity, intent["reviewed_ministry_duid"]
            )
            if _current_request(target, intent["reviewed_ministry_duid"], target.pk):
                raise DecisionRefusal(
                    "edit_exists",
                    "This Member already has a request for that Ministry. Use "
                    "that request's own buttons instead.",
                )
        write_revision(principal.identity, target, intent, key, system)
        return 1

    @staticmethod
    def _now(principal, roles, target, version, seen):
        """A locked request as it is: its placement, the actions that offers this
        reader, and whether it is no longer what the page showed."""
        current = _locked_placement(target)
        offered = allowed_actions(
            Stream.MINISTRY,
            current.stage,
            roles,
            leads=leads(principal, target.current_ministry_duid),
        )
        changed = _changed(target, version, seen, current, principal)
        return current, offered, changed

    def _marked_first(self, error, principal, roles, rest, versions, seen, *, left):
        """The refusal of a mark that ``error`` stopped at the first of ``rest``.

        It tells of the locked requests among them that somebody marked before,
        rather than of one that only changed (#4358); without any, it is
        ``error``. ``left`` is whether a request before them is still to mark.
        """
        stale = []
        for target in rest:
            _, offered, changed = self._now(
                principal, roles, target, versions[target.pk], seen.get(target.pk)
            )
            if changed or Action.ENTERED_BY_HAND not in offered:
                stale.append(target)
        marked = [target.pk for target in stale if roster.holds_mark(target)]
        if not marked:
            return error
        return roster.AlreadyEntered(
            marked[0], count=len(marked), left=left or len(stale) < len(rest)
        )

    def _intent(self, target, version, decision, notes):
        """The resulting workflow a decision records on ``target``.

        Notes carry forward unchanged (they are the request page's); the
        decision's own note is ``decision_note``. Back to review reopens a
        request as In progress, one the parish added included (#2173; its
        note is optional, #1889); of a terminal step it is ``_undo``'s.
        """
        action = decision.action
        state, outcome, reviewed = "resolved", None, None
        if action is Action.ACCEPT:
            outcome = ACCEPT_OUTCOME[target.action]
        elif action is Action.IGNORE:
            outcome = IGNORE_OUTCOME
        elif action is Action.EDIT:
            outcome = ACCEPT_OUTCOME[target.action]
            reviewed = _ministry(decision.fields, "value", self.campaign_id)
            if reviewed == target.ministry_duid:
                raise ValueError("Choose another Ministry to edit into.")
        elif action is Action.BACK_TO_REVIEW:
            state = "in_progress"
        else:
            raise ValueError("Ministry requests do not take that decision.")
        return {
            "request_id": target.pk,
            "expected_version": version,
            "state": state,
            "outcome": outcome,
            "notes": notes,
            "contact_channel": None,
            "contact_at": None,
            "contact_notes": "",
            "reviewed_ministry_duid": reviewed,
            "decision_note": decision.note,
        }

    def _entered(self, principal, target, changed, key, offered):
        """Tick one accepted request Entered in ParishSoft (Staff only).

        ``changed`` is whether the request moved since the page (``_changed``);
        the tick's own sequence is read under the lock, so a tick someone
        else set first is stale rather than set twice (``_marked_first`` says
        so), a refresh having Confirmed the request since or not.
        """
        if not roster.can_tick(principal):
            raise PermissionError("The roster tick is unavailable.")
        previous = MinistryRosterEntry.objects.filter(
            actor_id=principal.identity, request_key=key
        ).first()
        if previous is not None:
            if previous.request_id != target.pk or not previous.entered:
                raise ValueError("This request key is already bound.")
            return 0
        if changed or Action.ENTERED_BY_HAND not in offered:
            raise _stale(target)
        latest = roster.latest_entry(target)
        roster._record(
            principal.identity,
            target,
            sequence=(latest.sequence if latest else 0) + 1,
            entered=True,
            request_key=key,
            system=_system(),
        )
        return 1

    def _notice(self, principal, decision, targets):
        """What the page announces: the request's name, or how many.

        ``targets`` are the requests, or their ids for a replay. An accepted
        request is now to be entered (#4460), which only a reader who may do
        that sees as its stage: a Ministry leader sees Accepted
        (``reader_stage``). An undone mark leaves the request accepted, to be
        entered still (#4447), which the revisions this decision recorded say.
        """
        done = WORDS[decision.action].done
        ids = [getattr(target, "pk", target) for target in targets]
        if decision.action in (Action.ACCEPT, Action.EDIT):
            if roster.can_tick(principal):
                done = accepted_words(done, {Stage.TO_ENTER_BY_HAND})
        elif decision.action is Action.BACK_TO_REVIEW:
            keys = [
                bulk_key_for(decision.key, item) if decision.bulk else decision.key
                for item in ids
            ]
            done = back_words(
                Stage.TO_ENTER_BY_HAND if state == "resolved" else Stage.TO_REVIEW
                for state in MinistryWorkflowRevision.objects.filter(
                    actor_id=principal.identity,
                    request_key__in=keys,
                    request_id__in=ids,
                ).values_list("state", flat=True)
            ).done
        if len(targets) == 1:
            name = self.namer(ids[0]) or "The request"
            return f"{name} {done}"
        return f"{len(targets)} requests {done}"

    def _add(self, actor, decision):
        """Add a request the Family did not ask for, accepted (Staff only).

        Fields: ``value_member`` (the Member's DUID), ``value_ministry`` (a
        campaign Ministry), ``value_action`` (join or leave) and, optionally,
        ``value_in_place_of`` (the same Member's ignored request). The
        request goes on the Family's latest live response that lists the
        Member, then its Accept is recorded as its first revision. A
        repeated key replays: nothing more is written.
        """
        fields = decision.fields
        member = _member_key(fields)
        ministry = _ministry(fields, "value_ministry", self.campaign_id)
        kind = (fields.get("value_action") or [""])[0]
        if kind not in ACCEPT_OUTCOME or len(fields.get("value_action")) != 1:
            raise ValueError("Choose Join or Leave.")
        replaced = (fields.get("value_in_place_of") or [""])[0]
        with correlation(bound_correlation()), work_transaction():
            principal = current_principal(self.store, actor)
            if not allows(principal, Capability.MINISTRY_FOLLOWUP):
                raise PermissionError("Only Staff add a Ministry request.")
            admit_campaign(self.campaign_id, mutating=True)
            previous = (
                MinistryRequest.objects.filter(
                    revisions__actor_id=actor, revisions__request_key=decision.key
                )
                .select_related("submission")
                .first()
            )
            if previous is not None:
                same = (previous.entity_key, previous.ministry_duid, previous.action)
                if same != (member, ministry, kind):
                    raise ValueError("This request key is already bound.")
                return f"{self.namer(previous.pk) or 'The request'} was already added."
            response = _latest_response(self.campaign_id, member)
            _still_listed(response, member)
            if _current_request(
                SimpleNamespace(
                    submission=response, entity_kind="member", entity_key=member
                ),
                ministry,
            ):
                raise DecisionRefusal(
                    "add_exists",
                    "This Member already has a request for that Ministry. Use "
                    "that request's own buttons instead.",
                )
            in_place_of = _replaced(response, member, replaced)
            try:
                with transaction.atomic():
                    request = MinistryRequest.objects.create(
                        submission=response,
                        entity_kind="member",
                        entity_key=member,
                        ministry_duid=ministry,
                        action=kind,
                        state="new",
                        actor_id=actor,
                        parish_added=True,
                        added_in_place_of=in_place_of,
                    )
            except IntegrityError as error:
                # Only the request identity's uniqueness: a withdrawn request
                # for this Member and Ministry already sits on that response.
                # Any other refusal is the guard's, and not the reader's to fix.
                if getattr(error.__cause__, "sqlstate", None) != "23505":
                    raise
                raise DecisionRefusal(
                    "add_withdrawn",
                    "A request for this Member and Ministry was added on the "
                    "Family's latest response and withdrawn, so it cannot be "
                    "added there again; it is listed under History. Record it "
                    "in ParishSoft directly.",
                ) from None
            (target,) = _targets(self.store, actor, {request.pk: request.version})
            write_revision(
                actor,
                target,
                {
                    "request_id": target.pk,
                    "expected_version": target.version,
                    "state": "resolved",
                    "outcome": ACCEPT_OUTCOME[kind],
                    "notes": "",
                    "contact_channel": None,
                    "contact_at": None,
                    "contact_notes": "",
                    "reviewed_ministry_duid": None,
                    "decision_note": decision.note,
                },
                decision.key,
                _system(),
            )
        return f"{self.namer(request.pk) or 'The request'} added."


def undo_intent(target, version, note, notes, *, kept):
    """The revision Back to review of a terminal step records (#1840).

    It removes only the terminal step: a request a person decided
    (``kept``) stays resolved with its outcome and Edit, so the revision
    only advances its version past any refresh check of the step; one the
    refresh resolved, with no decision behind it, goes back to In progress
    (To review). The note is required, and is the revision's own.
    """
    return {
        "request_id": target.pk,
        "expected_version": version,
        "state": "resolved" if kept else "in_progress",
        "outcome": target.outcome if kept else None,
        "notes": notes,
        "contact_channel": None,
        "contact_at": None,
        "contact_notes": "",
        "reviewed_ministry_duid": target.reviewed_ministry_duid if kept else None,
        "decision_note": note,
    }


def _undo(actor_id, target, version, key, note, current):
    """Back to review of a locked request's terminal step; the roster entry or None.

    ``current`` is its locked placement (Entered by hand or Confirmed). The
    revision (``undo_intent``) is written first, then, if the request is
    ticked Entered in ParishSoft, the tick is cleared by a roster entry
    under the same request key, which the roster guard pairs with that
    revision (migration 0148); all in the caller's transaction.
    """
    system = _system()
    notes = _latest_notes([target.pk])[target.pk]
    kept = current.decision is not None
    write_revision(
        actor_id,
        target,
        undo_intent(target, version, note, notes, kept=kept),
        key,
        system,
    )
    latest = (
        MinistryRosterEntry.objects.filter(request_id=target.pk)
        .order_by("-sequence")
        .first()
    )
    if not (latest and latest.entered):
        return None
    return roster._record(
        actor_id,
        target,
        sequence=latest.sequence + 1,
        entered=False,
        request_key=key,
        system=system,
    )


def undo_entered(
    store, actor_id, request_id, *, sequence, note, request_key, seen=None
):
    """The request page's Back to review of the tick (#1840, #1893).

    The same undo as the worklist's Back to review on Entered by hand
    (#1840), with its required note: Staff and Administrators only, and,
    as the tick itself, for a Member no longer in ParishSoft too.
    ``sequence`` is the clearing entry's sequence as the page saw it (the
    tick's current sequence plus one), so a page drawn before someone
    else's change is stale. So is one drawn before a refresh Confirmed the
    request, which moves neither the sequence nor the version: ``seen`` is
    the stage the page showed, None from a page drawn before its form held
    one (#3752). The same ``request_key`` again returns the
    first entry; with another intent it is refused. Returns the entry.
    """
    if (
        not isinstance(actor_id, UUID)
        or not isinstance(request_id, UUID)
        or not isinstance(request_key, UUID)
        or type(sequence) is not int
        or not 1 <= sequence < 2**63 - 1
        or not isinstance(note, str)
        or len(note) > MAX_NOTE
    ):
        raise ValueError("Invalid roster entry.")
    with correlation(bound_correlation()), work_transaction():
        # The role first: a Ministry leader is refused before the note.
        if not roster.can_tick(current_principal(store, actor_id)):
            raise PermissionError("The roster tick is unavailable.")
        if not note.strip():
            raise NoteRequired("Undoing Entered by hand needs a note.")
        recorded = MinistryRosterEntry.objects.filter(
            actor_id=actor_id, request_key=request_key
        )
        (target,) = _targets(
            store,
            actor_id,
            {request_id: None},
            gone_ok=True,
            # An undo recorded before the New Member was Ignored (#3841).
            recorded=recorded.filter(request_id=request_id).exists,
        )
        previous = recorded.first()
        if previous is not None:
            if (previous.request_id, previous.sequence, previous.entered) != (
                target.pk,
                sequence,
                False,
            ):
                raise ValueError("This request key is already bound.")
            return previous
        current = _locked_placement(target)
        if seen is not None and seen != current.stage.value:
            raise _stale(target)
        if not roster.eligible(target):
            raise ValueError("This request does not take the roster tick.")
        latest = (
            MinistryRosterEntry.objects.filter(request_id=target.pk)
            .order_by("-sequence")
            .first()
        )
        if sequence != (latest.sequence if latest else 0) + 1:
            raise StaleRecordError("The roster tick changed.")
        if not (latest and latest.entered):
            raise ValueError("The roster tick already says so.")
        return _undo(
            actor_id,
            target,
            target.version,
            request_key,
            note,
            current,
        )


def _ever_led(principal, request):
    """Whether the reader leads the request's Ministry or any Edit's it had."""
    ministries = {request.ministry_duid} | set(
        request.revisions.exclude(reviewed_ministry_duid=None).values_list(
            "reviewed_ministry_duid", flat=True
        )
    )
    return any(leads(principal, ministry) for ministry in ministries)


def _current_request(target, ministry, exclude=None):
    """Whether the Member already has a current request for ``ministry``.

    Current means not cancelled or replaced. A request counts for both the
    Family's Ministry and its Edit's (Back to review returns it to the
    first), so an Edit, an Add or a Back to review never leaves two
    requests about one Member and Ministry (#1684). The migration's guards
    check the same. The one exception is the Family's: an Ignored request
    the parish added that the Family then chooses itself stays beside the
    Family's new request, in History (#2173, #2180).
    """
    found = MinistryRequest.objects.filter(
        same_answers(target.submission, "submission__"),
        submission__family_id=target.submission.family_id,
        submission__campaign_id=target.submission.campaign_id,
        entity_kind=target.entity_kind,
        entity_key=target.entity_key,
    ).exclude(state__in=("cancelled", "superseded"))
    if exclude is not None:
        found = found.exclude(pk=exclude)
    # A request holds both the Family's Ministry and its Edit's, since Back
    # to review can return it to the first.
    return found.filter(
        Q(reviewed_ministry_duid=ministry) | Q(ministry_duid=ministry)
    ).exists()


def _still_listed(response, member):
    """Refuse an Add for a Member ParishSoft no longer lists in the Family.

    The same standing the worklist filters on
    (``stewardship_member_source_status_v1``, #1217), read from the current
    ParishSoft data, so Add never makes a request nobody may act on.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_member_source_status_v1("
            "(SELECT snapshot_id FROM stewardship_source_current),%s,f.family_duid) "
            "FROM stewardship_family_campaign f WHERE f.id=%s",
            [member, response.family_id],
        )
        found = cursor.fetchone()
    if found is None or found[0] != "current":
        raise DecisionRefusal(
            "add_not_in_parishsoft",
            "ParishSoft's data no longer lists that Member in their Family, or "
            "lists them as inactive or deceased, so no request can be added.",
        )


def _member_key(fields):
    """The posted Member DUID as the request's entity key, else a refusal."""
    values = fields.get("value_member") or []
    text = values[0].strip() if len(values) == 1 else ""
    if not text.isascii() or not text.isdecimal() or not 0 < int(text) < 2**31:
        raise DecisionRefusal(
            "add_member", "Enter the Member's DUID, a number from ParishSoft."
        )
    return str(int(text))


def _latest_response(campaign_id, member):
    """The latest response, of its Family, that lists Member ``member``.

    Live ones, or the current Testing rehearsal's (``open_answers``, #3151).
    A request belongs to a Family's response, so Add needs one: the newest
    response of each Family is considered, and exactly one Family's must
    list the Member. None, or several (a Member listed by two Families),
    is a refusal that says what to do.
    """
    listing = (
        Submission.objects.filter(
            answers_open(),
            campaign_id=campaign_id,
            answers__members__has_key=member,
        )
        .order_by("family_id", "-family_version")
        .distinct("family_id")
    )
    latest = []
    for response in listing:
        newest = (
            Submission.objects.filter(
                same_answers(response),
                campaign_id=campaign_id,
                family_id=response.family_id,
            )
            .order_by("-family_version")
            .first()
        )
        if newest.pk == response.pk:
            latest.append(response)
    if not latest:
        raise DecisionRefusal(
            "add_no_response",
            "No Family response in this campaign lists that Member DUID. A "
            "request can be added only for a Member of a Family that responded.",
        )
    if len(latest) > 1:
        raise DecisionRefusal(
            "add_two_families",
            "More than one Family's response lists that Member DUID, so the "
            "request cannot be added here. Record it in ParishSoft directly.",
        )
    return latest[0]


def _replaced(response, member, value):
    """The same Member's ignored request an addition replaces, or None."""
    if not value:
        return None
    try:
        identity = UUID(value)
    except ValueError:
        raise ValueError("Invalid request to add in place of.") from None
    found = (
        MinistryRequest.objects.filter(
            same_answers(response, "submission__"),
            pk=identity,
            submission__family_id=response.family_id,
            submission__campaign_id=response.campaign_id,
            entity_kind="member",
            entity_key=member,
        )
        .only("state", "outcome", "ministry_duid", "parish_added")
        .first()
    )
    ignored = found is not None and (
        found.state == "closed_no_response"
        or (found.state == "resolved" and found.outcome not in ACCEPTED_OUTCOMES)
    )
    if not ignored:
        raise DecisionRefusal(
            "add_in_place_of",
            "The request to add in place of must be an ignored request of the "
            "same Member.",
        )
    return found


def ministry_placement_of(row, marks, checks=None):
    """A follow-up selection row's placement, from its fields, tick and checks.

    ``checks`` are the rows' refresh check states (``responses.
    refresh_checks.check_states``), when the caller read them.
    """
    current = marks.get(str(row["id"]), {})
    check = (checks or {}).get(str(row["id"]))
    return placement(
        confirmed=bool(check and check.outcome == "confirmed"),
        state=row["state"],
        outcome=row["outcome"],
        source_resolved=bool(row["source_resolved"]),
        roster_entered=bool(current.get("entered")),
        reviewed=row.get("reviewed_ministry_duid") is not None,
        added=bool(row.get("parish_added")),
    )
