"""Answer-free form issuance, trusted reconstruction and expiry/pin ownership.

Final-submit and form issuance share its locked admission path. Accepting a
UUID or a browser digest is never a
substitute for rebuilding inputs from retained source/configuration versions.
"""

from dataclasses import dataclass

from django.db.models import F

from parishkit.stewardship.accounts.authentication import runtime as auth_runtime
from parishkit.stewardship.accounts.family_authentication import (
    _scope,
    authenticated_family,
)
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.engagement import record_engagement_best_effort
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.source.pins import pin_snapshot, release_snapshot_pin
from parishkit.stewardship.source.snapshot_models import (
    SourceCurrent,
    SourceSnapshot,
    SourceSnapshotPin,
)
from parishkit.stewardship.storage import StorageInvariantError

from .inputs import FORM_SCHEMA, PROJECTION_VERSION, CensusInputs, FormInputsUnavailable
from .models import FamilyFormBaseline, Submission
from .reviewed import carry_over, shown_items
from .source_inputs import load_census_inputs


class FamilyAdmissionDenied(PermissionError):
    """Expired/lost Family access must not return refreshed private form data."""


@dataclass(frozen=True)
class FormBaseline:
    """Transient materialized form inputs alongside the retained metadata record."""

    baseline: FamilyFormBaseline
    inputs: CensusInputs


def admitted_family(request, service):
    """Join the common work order before current runtime/Family/session row locks."""
    require_work_order()
    SystemConfiguration.objects.select_for_update().get()
    if not auth_runtime().configured():
        raise FamilyAdmissionDenied("Family access is unavailable.")
    if authenticated_family(request, service=service) is None:
        raise FamilyAdmissionDenied("Family access is unavailable.")
    # The session's own admission: Open form's also after close (#2294).
    current = _scope(
        service, assisted=request.family_session.assisted_by_id is not None
    )
    if current is None:
        raise FamilyAdmissionDenied("Family access is unavailable.")
    configuration, campaign, _, _ = current
    # NO KEY UPDATE, as every FamilyCampaign row lock in this project: it does
    # not conflict with the KEY SHARE a concurrent engagement insert (#477)
    # takes on this Family, so the two cannot deadlock.
    family = FamilyCampaign.objects.select_for_update(no_key=True).get(
        pk=request.family_session.family_id
    )
    return configuration, campaign, family, request.family_session


def effective_submission(family, session):
    """Select the exact namespace; a prior rehearsal can never prefill live data."""
    require_work_order()
    return (
        Submission.objects.filter(
            family=family,
            mode="test" if session.mode == "testing" else "live",
            rehearsal_epoch_id=session.rehearsal_epoch_id,
        )
        .order_by("-family_version")
        .first()
    )


def _pin_admission(action, value):
    """Pins are internal to an already admitted, ordered local response mutation."""
    require_work_order()
    if action not in {"pin", "unpin"}:
        raise StorageInvariantError("Unexpected form source protection action.")
    return True


def end_baseline(baseline, *, state):
    """End an exact open baseline and release only its own expiring source pin."""
    require_work_order()
    if state not in {"replaced", "submitted", "cancelled", "expired"}:
        raise ValueError("A terminal form baseline state is required.")
    baseline = FamilyFormBaseline.objects.select_for_update().get(pk=baseline.pk)
    if baseline.state != "open":
        return False
    FamilyFormBaseline.objects.filter(pk=baseline.pk).update(
        state=state, ended_at=database_now(), version=F("version") + 1
    )
    pin = SourceSnapshotPin.objects.filter(
        snapshot_id=baseline.source_id,
        parent_kind="form_baseline",
        parent_id=baseline.pk,
    ).first()
    if pin is None:
        raise StorageInvariantError("The form source protection is missing.")
    release_snapshot_pin(
        pin.pk, parent_kind="form_baseline", parent_id=baseline.pk, admit=_pin_admission
    )
    return True


def cancel_session_baselines(session_ids):
    """Release unfinished form inputs before their owning sessions are removed."""
    require_work_order()
    # A sealed go-live inventory owns its Testing baseline/pin pairs. Logout
    # still revokes session authority, but only that cleanup worker may remove
    # these inputs. The shared work lock serializes gate capture/cancellation.
    rows = (
        FamilyFormBaseline.objects.filter(
            family_session_id__in=session_ids, state="open"
        )
        .exclude(mode="test", family__campaign__credential_state__go_live_gate=True)
        .order_by("pk")
    )
    for row in rows:
        end_baseline(row, state="cancelled")


def _shown(mode, family, prior, inputs, replacing):
    """``(reviewed_view, shown_items)`` for a baseline about to be issued.

    A form is drawn as the reviewed form (#1705), and records the shown
    items it draws: a live one from its live items, a Testing one from its
    rehearsal's (#3151), so staff rehearse what a Family sees. A form
    that replaces an open one after a refresh (``replacing``, the open
    form's ``BaselineValidation``) keeps that form's rule, so a form drawn
    before the reviewed form shipped stays on the earlier rule and draws the
    Family's own answers, and a reviewed one keeps each untouched item's
    earlier shown item (``reviewed.carry_over``) while the Family's
    response it answers is still the latest.
    """
    same_prior = replacing is not None and (
        replacing.baseline.prior_submission_id == (prior.pk if prior else None)
    )
    # A form drawn before the reviewed form shipped keeps the earlier rule
    # only while it answers the same response; once another session's
    # response came in, that one's kept changes need the reviewed rule.
    if same_prior and not replacing.baseline.reviewed_view:
        return False, None
    entries = shown_items(inputs, prior, family)
    if same_prior:
        entries = carry_over(
            replacing.baseline.shown_items, entries, replacing.reviewed, inputs
        )
    return True, entries


def issue_baseline(request, service, *, replacing=None):
    """Atomically bind current reviewed inputs to this session, never to a draft.

    The baseline's mode and rehearsal epoch come from the admitted session, so a
    Testing baseline can never back a live submission; no separate Testing
    acknowledgment is collected (#243). The baseline contains no answers; a
    baseline records what its reviewed form shows (``_shown``, #1705).
    """
    with work_transaction():
        configuration, campaign, family, session = admitted_family(request, service)
        mode = "test" if session.mode == "testing" else "live"
        owned = FamilyFormBaseline.objects.filter(
            family=family,
            family_session_id=session.pk,
            mode=mode,
            rehearsal_epoch_id=session.rehearsal_epoch_id,
        )
        current = SourceCurrent.objects.select_for_update().get()
        if current.snapshot_id is None:
            raise FormInputsUnavailable("The Family form inputs are unavailable.")
        snapshot = (
            SourceSnapshot.objects.select_for_update()
            .only("id", "state", "compacted_at")
            .get(pk=current.snapshot_id)
        )
        if snapshot.state != "promoted" or snapshot.compacted_at is not None:
            raise FormInputsUnavailable("The Family form inputs are unavailable.")
        inputs = load_census_inputs(
            snapshot.pk,
            family.family_duid,
            configuration=campaign.active_configuration.values,
            document=configuration.active_configuration.canonical_document,
            campaign_id=campaign.pk,
            parish_name=configuration.active_configuration.parish.name,
        )
        prior = effective_submission(family, session)
        reviewed_view, shown = _shown(mode, family, prior, inputs, replacing)
        # Pin the replacement before releasing the old protection. Compaction
        # cannot interleave with either this snapshot lock or the work order.
        baseline = FamilyFormBaseline.objects.create(
            family=family,
            family_session_id=session.pk,
            mode=mode,
            rehearsal_epoch_id=session.rehearsal_epoch_id,
            source=snapshot,
            configuration=configuration.active_configuration,
            prior_submission=prior,
            form_schema=FORM_SCHEMA,
            projection_version=PROJECTION_VERSION,
            projection_digest=inputs.projection_digest,
            definition_digest=inputs.definition_digest,
            expires_at=session.expires_at,
            actor_id=family.pk,
            reviewed_view=reviewed_view,
            shown_items=shown,
        )
        pin_snapshot(
            snapshot.pk,
            parent_kind="form_baseline",
            parent_id=baseline.pk,
            admit=_pin_admission,
            expires_at=baseline.expires_at,
        )
        for previous in owned.filter(state="open").exclude(pk=baseline.pk):
            end_baseline(previous, state="replaced")
        # "Form opened" for the response funnel (#477). Baselines are durable
        # themselves, but the engagement row gives reporting one place to read
        # and lets the backfill fill rows written before this hook existed; the
        # backfill reads the baseline's created_at, so this writes the same.
        record_engagement_best_effort(
            family_id=family.pk,
            mode=mode,
            rehearsal_epoch_id=session.rehearsal_epoch_id,
            actor_id=family.pk,
            seen_at=baseline.created_at,
            form_at=baseline.created_at,
        )
        return FormBaseline(baseline, inputs)
