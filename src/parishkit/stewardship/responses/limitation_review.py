"""Staff review decisions on cannot-participate and cannot-attend answers (#1685).

Nothing is stored when a Family submits: an answer is in the Family's effective
live response, as the Limitations report reads it, or in its latest response in
the current Testing rehearsal (#3151); a person's, in the latest of those
responses that answers for them, unless the Family has reported them moved or
deceased since (#3497; ``stewardship_limitations_given_v1``,
schema/migrations/0259_limitation_answers_kept.sql). Each worklist decision
(Accept, Ignore, Back to review, Handled) is one immutable
``LimitationReview`` row naming the answer and the response it was decided
on, and stays in force while every later response among the same answers
(live ones, or that rehearsal's) gives the same answer; a No stored for a
Member whose Ministries the submitted page did not ask about is nobody's
answer (#3495; ``stewardship_limitation_in_force_v1``,
schema/migrations/0258_keep_limitation_decision.sql). An answer's
version is the number of decisions recorded for it, whatever answers they
were made on.

An answer is named on the page by ``answer_id``: its kind's letter, the
Family DUID and, for a Member, the answer's key (a Member DUID, or a
proposed Member's local id), short enough for the worklist's item ids. A
Testing answer's id also begins with its rehearsal (``rehearsal_mark``): DUIDs
alone would name a live answer and a Testing one alike, and a decision must
land on the one its page showed. The database's guard checks the same
authority, response, version and step again.
"""

import re
from dataclasses import dataclass
from uuid import UUID

from django.db import connection

from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.pipeline import Action as Decide
from parishkit.stewardship.pipeline import (
    Stage,
    Stream,
    cannot_participate_placement,
    undo_needs_note,
    undo_stage,
)
from parishkit.stewardship.reports.export_services import admit_campaign
from parishkit.stewardship.web.content import bounded_text

from .census_review import KeyRebound, bulk_key_for
from .information import MAX_BULK, MAX_NOTE, StaleItem, UndoNeedsNote
from .models import LimitationReview, Submission
from .open_answers import answers_open, same_answers

# What each worklist decision records and the stages it is offered at
# (review pipeline spec, "Role-specific actions"). Back to review's record
# depends on the stage it leaves (``recorded``).
DECISIONS = {
    Decide.ACCEPT: ("accepted", {Stage.TO_REVIEW}),
    Decide.IGNORE: ("ignored", {Stage.TO_REVIEW}),
    Decide.BACK_TO_REVIEW: ("none", {Stage.TO_HANDLE, Stage.IGNORED, Stage.HANDLED}),
    Decide.HANDLED: ("handled", {Stage.TO_HANDLE}),
}
# What Back to review records for the stage it returns an answer to
# (``pipeline.undo_stage``): a decision's undo goes to To review; Handled's
# undo (#1840) removes only the mark, so the answer is To handle again,
# still accepted.
UNDO_DECISIONS = {Stage.TO_REVIEW: "none", Stage.TO_HANDLE: "accepted"}
KIND_LETTERS = {"member": "m", "proposed_member": "p", "family": "f"}
LETTER_KINDS = {letter: kind for kind, letter in KIND_LETTERS.items()}
# A Member DUID, or a proposed Member's local id (canonical UUID text), after
# a Testing answer's rehearsal.
ANSWER_ID = re.compile(
    r"(?:t(?P<rehearsal>[0-9a-f]{6})-)?"
    r"(?:(?P<member>m)(?P<duid>[1-9][0-9]{0,17})-(?P<mkey>[1-9][0-9]{0,17})"
    r"|(?P<proposed>p)(?P<pduid>[1-9][0-9]{0,17})-"
    r"(?P<pkey>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"|(?P<family>f)(?P<fduid>[1-9][0-9]{0,17}))"
)


@dataclass(frozen=True, slots=True)
class Answer:
    """One answer the worklist names: its Family DUID, kind and Member key.

    ``rehearsal`` is a Testing answer's ``rehearsal_mark``, "" for a live one.
    """

    family_duid: int
    kind: str
    member_key: str = ""
    rehearsal: str = ""

    @property
    def id(self):
        """The answer's worklist item id (``answer_id``'s inverse)."""
        prefix = f"t{self.rehearsal}-" if self.rehearsal else ""
        suffix = f"-{self.member_key}" if self.member_key else ""
        return f"{prefix}{KIND_LETTERS[self.kind]}{self.family_duid}{suffix}"


def rehearsal_mark(epoch):
    """How an answer's id names its Testing rehearsal: "" for a live answer.

    The last six hex digits of the rehearsal epoch's id, its random part
    under every UUID version, so the longest id still fits the worklist's 64
    characters.
    """
    return UUID(str(epoch)).hex[-6:] if epoch else ""


def answer_id(family_duid, kind, member_key="", *, epoch=None):
    """The worklist item id of one answer: of the Testing rehearsal ``epoch``,
    or a live one (None)."""
    return Answer(int(family_duid), kind, member_key, rehearsal_mark(epoch)).id


def parse_answer(text):
    """The ``Answer`` an item id names; anything else is a ValueError."""
    found = ANSWER_ID.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        raise ValueError("Invalid limitation item.")
    mark = found["rehearsal"] or ""
    if found["member"]:
        return Answer(int(found["duid"]), "member", found["mkey"], mark)
    if found["proposed"]:
        return Answer(int(found["pduid"]), "proposed_member", found["pkey"], mark)
    return Answer(int(found["fduid"]), "family", rehearsal=mark)


def giving_response(current, answer):
    """The id of the response that gives ``answer`` now, or None when none does.

    ``current`` is the Family's current response (``_response``), or None. A person's
    answer can come from an earlier one, when the later ones do not answer for them
    (#3497): the list's own rule, which the guard asks too.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT submission_id FROM stewardship_limitations_given_v1(%s) "
            "WHERE kind=%s AND member_key=%s",
            [current and current.pk, answer.kind, answer.member_key],
        )
        found = cursor.fetchone()
    return found and found[0]


def limitation_stage(review):
    """An answer's placement from its latest review row (None before any)."""
    if review is None:
        return cannot_participate_placement()
    with connection.cursor() as cursor:
        cursor.execute("SELECT stewardship_limitation_in_force_v1(%s)", [review.pk])
        (in_force,) = cursor.fetchone()
    return cannot_participate_placement(decision=review.decision, in_force=in_force)


def recorded(action, placement):
    """The decision ``action`` records on an answer at ``placement``.

    Back to review records the stage ``pipeline.undo_stage`` returns the
    answer to (``UNDO_DECISIONS``); every other action one fixed decision.
    """
    if action is Decide.BACK_TO_REVIEW:
        return UNDO_DECISIONS[undo_stage(Stream.CANNOT_PARTICIPATE, placement)]
    return DECISIONS[action][0]


# The action that stored each decision, except ``accepted`` (``stored_by``).
STORED_BY = {
    "none": Decide.BACK_TO_REVIEW,
    "ignored": Decide.IGNORE,
    "handled": Decide.HANDLED,
}


def stored_by(row):
    """The worklist action that recorded review ``row``.

    A replayed request key is checked against it, since the answer has
    moved on since its first post. ``accepted`` alone does not tell: Accept
    stores it on To review, and Handled's undo (#1840) stores it on
    Handled, so the stage the answer's row before this one gives tells them
    apart. (A row stops being in force for good once a later response
    changes the answer, so a Handled that was not in force, and so To
    review, when Accept was chosen still reads To review; one that stopped
    being in force since only makes a replayed undo look like an Accept,
    which is refused rather than taken as a repeat.) The row's version and
    answer still have to match too, so a key replayed for another answer or
    version is still refused.
    """
    if row.decision != "accepted":
        return STORED_BY[row.decision]
    before = LimitationReview.objects.filter(
        same_answers(row.submission, "submission__"),
        family_id=row.family_id,
        kind=row.kind,
        member_key=row.member_key,
        expected_version=row.expected_version - 1,
    ).first()
    if limitation_stage(before).stage is Stage.HANDLED:
        return Decide.BACK_TO_REVIEW
    return Decide.ACCEPT


def authorize_limitations(store, actor_id):
    """Reload current policy: Staff and Administrators, never Ministry leaders."""
    principal = current_principal(store, actor_id)
    if not allows(principal, Capability.CAMPAIGN_REPORT):
        raise PermissionError("The Limitations report is unavailable.")
    return principal


def _response(family, answer):
    """The Family's current response among the answers ``answer`` is of, or None.

    A live answer's is the Family's effective live response. A Testing one's
    is the Family's latest in the rehearsal its id names, and only while that
    rehearsal's answers may be reviewed (``open_answers``): an ended
    rehearsal, a closed go-live gate or Production is a PermissionError, as
    an unknown answer is.
    """
    if not answer.rehearsal:
        return Submission.objects.filter(
            pk=family.effective_submission_id, mode="live"
        ).first()
    found = (
        Submission.objects.filter(
            answers_open(),
            mode="test",
            family_id=family.pk,
            campaign_id=family.campaign_id,
        )
        .order_by("-family_version")
        .first()
    )
    if found is None or rehearsal_mark(found.rehearsal_epoch_id) != answer.rehearsal:
        raise PermissionError("A chosen answer is unavailable.")
    return found


def _decisions(family, answer):
    """Every decision recorded for the answer, newest first, whatever answers
    they were made on: their number is its version."""
    return LimitationReview.objects.filter(
        family_id=family.pk, kind=answer.kind, member_key=answer.member_key
    ).order_by("-expected_version")


def _decide_one(family, answer, actor_id, action, version, key, note, parish):
    """Record one worklist decision on one answer of a locked Family.

    A repeated post returns its first row when it recorded this same
    decision, and is ``KeyRebound`` otherwise. An answer the Family
    no longer gives, or whose version or stage moved since
    the page was drawn, is ``StaleItem``; a Testing answer that may no longer
    be reviewed a PermissionError (``_response``).
    """
    response = _response(family, answer)
    previous = (
        LimitationReview.objects.select_related("submission")
        .filter(actor_id=actor_id, request_key=key)
        .first()
    )
    if previous is not None:
        if (
            (previous.family_id, previous.kind, previous.member_key)
            != (family.pk, answer.kind, answer.member_key)
            or rehearsal_mark(previous.submission.rehearsal_epoch_id)
            != answer.rehearsal
            or previous.expected_version != version
            or stored_by(previous) is not action
        ):
            raise KeyRebound("This request key is already bound.")
        return previous
    given = giving_response(response, answer)
    if given is None:
        raise StaleItem(answer.id)
    decisions = _decisions(family, answer)
    newest = decisions.first()
    current = 0 if newest is None else newest.expected_version + 1
    # Only a decision on one of these same answers places this one.
    latest = decisions.filter(same_answers(response, "submission__")).first()
    placement = limitation_stage(latest)
    stage = placement.stage
    if current != version or stage not in DECISIONS[action][1]:
        raise StaleItem(answer.id)
    if action is Decide.BACK_TO_REVIEW and undo_needs_note(stage) and not note.strip():
        # Undoing Handled needs a reason (review pipeline spec, "Undoing a
        # terminal stage"); the dialog asks for it first. Reopening an
        # Ignored answer takes an optional note (#1889).
        raise UndoNeedsNote("Undoing a handled answer needs a note.")
    decision = recorded(action, placement)
    review = LimitationReview.objects.create(
        actor_id=actor_id,
        family_id=family.pk,
        submission_id=given,
        kind=answer.kind,
        member_key=answer.member_key,
        expected_version=version,
        request_key=key,
        decision=decision,
        note=note,
    )
    record_action(
        Action.LIMITATION_REVIEWED,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor_id,
        subject_id=review.pk,
        parish_id=parish,
        campaign_id=family.campaign_id,
        context={
            "outcome": Outcome.CHANGED,
            "before_version": version,
            "after_version": version + 1,
        },
    )
    return review


def decide_limitations(
    store, actor_id, campaign_id, action, versions, *, note, request_key, bulk=False
):
    """Record one worklist decision on one or several answers, all or none.

    ``versions`` maps each answer's item id (``answer_id``) to the version
    its row showed; ``request_key`` is the row's key, or for ``bulk`` the
    page's bulk key, from which each answer's own key is derived, so a
    repeated post records nothing more. Every answer's Family must be one of
    ``campaign_id``'s; the Families are locked in primary-key order in one
    work transaction (as their submissions lock them), and each answer is
    recorded as its own icon would record it. An answer someone (another
    reviewer, or the Family answering again) changed first raises
    ``StaleItem``, a rebound key ``KeyRebound``; nothing is saved then.
    Returns the rows.
    """
    if (
        not isinstance(actor_id, UUID)
        or not isinstance(request_key, UUID)
        or action not in DECISIONS
        or not isinstance(versions, dict)
        or not 1 <= len(versions) <= MAX_BULK
        or (not bulk and len(versions) != 1)
        or any(
            type(version) is not int or not 0 <= version < 2**63 - 1
            for version in versions.values()
        )
        or not isinstance(note, str)
        or len(note) > MAX_NOTE
    ):
        raise ValueError("Invalid limitation decision.")
    bounded_text(note)
    answers = {parse_answer(item): version for item, version in versions.items()}
    with work_transaction():
        authorize_limitations(store, actor_id)
        families = {
            family.family_duid: family
            for family in FamilyCampaign.objects.select_for_update(no_key=True)
            .only("id", "campaign_id", "family_duid", "effective_submission_id")
            .filter(
                campaign_id=campaign_id,
                family_duid__in={answer.family_duid for answer in answers},
            )
            .order_by("pk")
        }
        if any(answer.family_duid not in families for answer in answers):
            raise PermissionError("A chosen answer is unavailable.")
        admit_campaign(campaign_id, mutating=True)
        parish = (
            SystemConfiguration.objects.select_related("active_configuration__parish")
            .get()
            .active_configuration.parish.pk
        )
        return [
            _decide_one(
                families[answer.family_duid],
                answer,
                actor_id,
                action,
                version,
                bulk_key_for(request_key, answer.id) if bulk else request_key,
                note,
                parish,
            )
            for answer, version in sorted(
                answers.items(), key=lambda pair: (pair[0].family_duid, pair[0].id)
            )
        ]
