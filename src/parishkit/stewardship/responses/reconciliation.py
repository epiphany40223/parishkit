"""Resolve/conflict local proposals within the same source promotion transaction."""

from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.source.pins import pin_snapshot, release_snapshot_pin
from parishkit.stewardship.source.snapshot_models import SourceSnapshotPin
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.workflows.models import MinistryRequest, RefreshCheck

from .accepted_base import with_accepted_base
from .baselines import _pin_admission
from .census import FAMILY_FIELDS
from .comparison import canonical_value, value_key
from .diagnostics import record_unusable_source
from .home_address import counted_address, counted_value, mailing_answers
from .inputs import (
    MEMBER_FIELDS,
    MemberSourceUnavailable,
    family_field_value,
    member_field_value,
)
from .member_requests import REQUEST_FIELDS
from .merge import KnownValue, MergeState, PriorChange, merge_value
from .models import ProposedChange, Submission
from .open_answers import answers_open
from .source_inputs import primary_addresses

# The executions reconciliation still acts on.
OPEN_EXECUTIONS = ("pending", "conflict", "queued", "failed")
# The Family fields ParishSoft has a value for (``family_field_value``).
READ_FAMILY_FIELDS = frozenset({"home_address", "email_opt_out"})
# The executions an approval resting on a now stale accepted base is sent
# back to To review from (#528, ADM-09.03): never queued, since the publish
# worker owns a queued change, and never final.
RESET_EXECUTIONS = frozenset({"pending", "failed"})


def resets_approval(row, execution, *, caught_up=False):
    """Whether reconciliation sends ``row``'s approval back to To review.

    ``row`` is annotated by ``accepted_base.with_accepted_base``, and is
    reconciled only because ParishSoft's value changed, so its accepted
    base (if any) is stale now. An approval resting on it goes back to To
    review while the change stays open (``execution`` pending or conflict);
    the database requires the same (0108's derived guard). A queued change
    keeps its approval, since the publish worker owns it: its plan, merged
    against the Family's baseline again, can only meet a conflict. So does
    an open change ParishSoft ``caught_up`` with (strict phase order,
    #1890): it stays pending with nothing left to write, so the stale base
    protects nothing and the change keeps its stage (Ready to update, To
    enter by hand); 0159's derived guard admits it. A home address change
    whose Family's primary address is its mailing one keeps it too, as an
    entered one keeps its stage: ParishSoft's value is not about it (#3257).
    """
    if caught_up and execution == "pending":
        return False
    if row.execution not in RESET_EXECUTIONS or execution not in {
        "pending",
        "conflict",
    }:
        return False
    return row.decision == "approved" and row.conflict_accepted


def reconcile_proposals(snapshot, corpus, *, campaign_id):
    """Use the promotion owner's coherent corpus, never fetch a second generation.

    Family membership is checked before reading a Member's new values, even for
    staff-derived reconciliation. A Member moved elsewhere or gone is never
    read, so another household's private data is not a source; nor is an
    inactive or deceased one, except for a death date. Such a change is kept
    as it is (rule 4). Canonically unchanged
    inputs keep their old reference; unrelated nightly refreshes do not create
    new retention pins or rewrite every pending proposal.
    """
    require_work_order()
    count = 0
    for row, current, execution, decision in _proposal_updates(
        corpus, campaign_id, snapshot=snapshot
    ):
        pin_snapshot(
            snapshot.pk,
            parent_kind="submission",
            parent_id=row.submission_id,
            admit=_pin_admission,
        )
        ProposedChange.objects.filter(pk=row.pk).update(
            current_available=current.available,
            current_value=current.value,
            current_source_id=snapshot.pk,
            execution=execution,
            decision=decision,
            version=F("version") + 1,
        )
        _release_unused_source(row.submission_id, row.current_source_id)
        count += 1
    return count


def proposals_current(corpus, *, campaign_id):
    """Whether ``reconcile_proposals`` would change no proposal for ``corpus``.

    The same decision as reconciliation, with no write and no diagnostic: the
    check before an identical quick update skips promotion (#630). A new
    submission compared against this corpus, a staff review edit, and the
    rows the last promotion itself reconciled all compare equal, so only a
    proposal whose comparison really changes (or a block to re-merge) makes
    the quick update promote. A household comparison that reconciliation
    would refuse also answers False, so promotion raises it as before.
    """
    try:
        return next(_proposal_updates(corpus, campaign_id, record=False), None) is None
    except StorageInvariantError:
        return False


def _household_value(field, row, corpus, addresses):
    """ParishSoft's value for a home address or email opt-out change, or None.

    None, so the change is left as it is (rule 4), for a Family that left
    the data or is not active in it, and for one whose value it lacks (no
    address record, or no ``sendNoMail`` flag).
    """
    family = corpus["family"].get(row.entity_key)
    if family is None or family.get("active") is not True:
        return None
    current = family_field_value(field, family, addresses.get(row.family_duid))
    return current if current.available else None


def _form_conflict(row, kind, mailing):
    """Whether ``row`` is a Conflict only because one value has two stored forms.

    Before #3327 a removed value stored as a blank and ParishSoft's null were
    two values, before #3717 a gender's word and ParishSoft's code were, and before
    #4361 two spellings of one home address. Such a change is compared again
    although ParishSoft's value is the same, and so leaves Conflict at the next
    refresh. No other Conflict is: it waits for another value. That includes one a
    refresh check made because ParishSoft no longer holds an update
    (``_undone_update``).

    A home address, which no refresh check makes a Conflict, also leaves it when
    its value is no evidence of one: it is the ``mailing`` address the Family
    answered, if any, or nobody knows the old value (``counted_address``).
    """
    if row.execution != "conflict" or not row.current_available:
        return False
    carried = row.admin_value if row.admin_value_set else row.submitted_value
    stored = row.current_value
    if row.entity_kind == "family" and row.field == "home_address":
        current = KnownValue(True, stored)
        baseline = KnownValue(row.baseline_available, row.baseline_value)
        return counted_address(current, baseline, carried, mailing) != current
    known = [carried, *([row.baseline_value] if row.baseline_available else [])]
    return any(
        value_key(kind, value) == value_key(kind, stored)
        and canonical_value(kind, value) != canonical_value(kind, stored)
        for value in known
    ) and not _undone_update(row)


def _undone_update(row):
    """Whether a refresh check put ``row`` in the Conflict it is in now (#1749).

    Its check and the change name the same refresh: the check's move stored that
    refresh's value, and the change names another one only once ParishSoft's
    value is another. A check is never rewritten, and compaction keeps both
    names. One read by a unique index, and only for a Conflict over one value.
    """
    return RefreshCheck.objects.filter(
        snapshot_id=row.current_source_id, proposal_id=row.pk, outcome="conflict"
    ).exists()


def _proposal_updates(corpus, campaign_id, *, snapshot=None, record=True):
    """Yield ``(row, current, execution, decision)`` for each proposal changed.

    The one decision ``reconcile_proposals`` applies and ``proposals_current``
    reads. ``record`` logs an unusable source value, as reconciliation does;
    the read-only check passes False. ``snapshot`` is the one being promoted,
    whose rows give the home addresses when ``corpus`` carries none.

    A row is yielded only when ParishSoft's value for it changed, so an
    Administrator's accepted base at its old source reference (#528,
    ADM-09.03) is stale from then on (``resets_approval``).

    A Testing answer is reconciled only while its rehearsal is the current
    one and go-live is not deleting it (``open_answers``, #3151): Start
    go-live begins a full refresh beside the cleanup, and a source pin it
    added then would be missing from the cleanup's sealed inventory.
    """
    definitions = {field.name: field for field in (*MEMBER_FIELDS, *REQUEST_FIELDS)}
    household_definitions = {field.name: field for field in FAMILY_FIELDS}
    proposals = with_accepted_base(
        ProposedChange.objects.filter(
            answers_open("submission__"),
            submission__campaign_id=campaign_id,
            execution__in=OPEN_EXECUTIONS,
        )
    ).annotate(family_duid=F("submission__family__family_duid"))
    homes = proposals.filter(entity_kind="family", field="home_address")
    addresses = primary_addresses(
        snapshot and snapshot.pk,
        set(homes.values_list("family_duid", flat=True)),
        corpus,
    )
    mailings = (
        mailing_answers(homes.values_list("submission_id", flat=True))
        if addresses
        else {}
    )
    for row in proposals.iterator(chunk_size=500):
        if row.entity_kind == "proposed_member" and row.field == "new_member":
            # A local UUID has no provider identity to poll. Only the future
            # explicit staff-association workflow may resolve that manual work.
            continue
        if row.entity_kind == "member" and row.field in {
            "moved_household",
            "deceased_status",
        }:
            # Keep semantic requests for explicit staff resolution even after
            # loss of portal eligibility. A disappearance is not proof of the
            # requested household/deceased action, and a death date is separate.
            continue
        unusable = False
        if row.entity_kind == "family" and row.field in READ_FAMILY_FIELDS:
            field = household_definitions[row.field]
            current = _household_value(field, row, corpus, addresses)
            if current is None:
                continue
        elif row.entity_kind == "family" and row.field in household_definitions:
            # No source read returns a mailing address. Retain submitted
            # household intent even if the Family becomes inactive; loss of
            # portal eligibility revokes access, not its prior history.
            field = household_definitions[row.field]
            current = family_field_value(field, {})
            if (row.current_available, row.current_value) != (
                current.available,
                current.value,
            ):
                raise StorageInvariantError(
                    "The household source comparison requires a verified adapter."
                )
            continue
        elif row.entity_kind != "member" or row.field not in definitions:
            raise StorageInvariantError(
                "The response reconciliation schema is unavailable."
            )
        else:
            field = definitions[row.field]
            member = corpus["member"].get(row.entity_key)
            if member is None or (
                member["family_key"] != str(row.family_duid)
                or (
                    row.field != "death_date"
                    and (not member["active"] or member["deceased"])
                )
            ):
                # Rule 4 (review pipeline spec, #1738): the Member left the
                # Family (gone, moved, inactive or deceased), so this refresh
                # holds no value for the change, which keeps its stage; the
                # worklist shows the shared ParishSoft status badge. Cancelling
                # it is not needed for safety: publication refuses a Member the
                # promoted data no longer lists in the change's Family
                # (``publication_plans.unlisted_changes``). A death date is read
                # whatever the Member's status, so it needs only the Family.
                continue
            try:
                current = member_field_value(
                    member, corpus["contact"].get("member:" + row.entity_key), field
                )
            except MemberSourceUnavailable as error:
                # Do not leave an apparently actionable proposal compared against
                # an obsolete value. Block it without blocking the whole refresh.
                current = KnownValue(False)
                unusable = True
                if not row.current_available and row.execution == "conflict":
                    continue
                if record:
                    record_unusable_source(error)
        old_key = (
            value_key(field.kind, row.current_value) if row.current_available else None
        )
        new_key = value_key(field.kind, current.value) if current.available else None
        if (
            not unusable
            # A formerly unusable value may become genuinely unavailable.
            # Re-run the merge to clear that block even though both carry null.
            and not (not row.current_available and row.execution == "conflict")
            and not _form_conflict(row, field.kind, mailings.get(row.submission_id))
            and (row.current_available, old_key)
            == (
                current.available,
                new_key,
            )
        ):
            continue
        # The refresh rules compare ParishSoft's value (R) with the baseline
        # the change was answered against (A) and its carried-forward value
        # (C): the reviewer's value when it was Edited, else the Family's
        # answer (review pipeline spec, "Baseline refresh re-evaluation").
        carried = row.admin_value if row.admin_value_set else row.submitted_value
        baseline = KnownValue(row.baseline_available, row.baseline_value)
        compared = current
        if row.entity_kind == "family":
            # A home address is compared as the check after its Entered by
            # hand mark compares it, so an address Staff typed correctly
            # before marking it is never a Conflict (#3257), and an opt-out
            # answered before the form read ParishSoft's is none (#3273).
            compared = counted_value(
                row.field,
                current,
                baseline,
                carried,
                mailings.get(row.submission_id),
            )
        result = merge_value(field.kind, compared, PriorChange(baseline, carried))
        # An Edit back to the baseline value (C = A) takes the merge's
        # unchanged-answer path; read it as publication does
        # (``publication._MERGE_OUTCOMES``): ParishSoft still at it holds
        # the reviewer's value, and any other value is a third one.
        caught_up = result.state is MergeState.UPSTREAM_CAUGHT_UP or (
            row.admin_value_set and result.state is MergeState.CURRENT
        )
        third = result.conflict or (
            row.admin_value_set and result.state is MergeState.SOURCE_CHANGED
        )
        # Strict phase order (#1890, refresh rule 1): ParishSoft reaching C
        # confirms a change only after its step, so only a change an update
        # run has queued is resolved upstream. An open one keeps its stage
        # (To review, Ready, To enter by hand; a Conflict returns to the
        # stage its decision gives, as at R = A) with ParishSoft's value
        # stored, from which its row says ParishSoft already holds it. An
        # Ignored change stays Ignored too, its row saying ParishSoft now
        # matches (#1689). The census guard (migration 0159) refuses any
        # other resolved_upstream from reconciliation.
        execution = (
            "resolved_upstream"
            if caught_up and row.execution == "queued"
            else "conflict"
            if unusable or (third and not caught_up)
            else "pending"
        )
        # ParishSoft's value, read but no evidence (``counted_value``),
        # leaves the change's approval as it is.
        unrelated = current.available and not compared.available
        reset = resets_approval(row, execution, caught_up=caught_up or unrelated)
        decision = "unreviewed" if reset else row.decision
        yield row, current, execution, decision


def _release_unused_source(submission_id, snapshot_id):
    """Drop only an intermediate comparison pin, retaining all provenance inputs.

    The ordered promotion transaction holds the source owner and serializes
    sibling proposals. Their references are checked after each change, so the
    last user releases a shared pin and no retained reference loses protection.
    """
    response = Submission.objects.only(
        "reviewed_source_id", "validation_source_id"
    ).get(pk=submission_id)
    if snapshot_id in (response.reviewed_source_id, response.validation_source_id):
        return
    if ProposedChange.objects.filter(
        submission_id=submission_id, current_source_id=snapshot_id
    ).exists():
        return
    if MinistryRequest.objects.filter(
        submission_id=submission_id, resolution_source_id=snapshot_id
    ).exists():
        return
    pin = SourceSnapshotPin.objects.filter(
        parent_kind="submission", parent_id=submission_id, snapshot_id=snapshot_id
    ).first()
    if pin is not None:
        release_snapshot_pin(
            pin.pk,
            parent_kind="submission",
            parent_id=submission_id,
            admit=_pin_admission,
        )
