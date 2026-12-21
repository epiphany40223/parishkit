"""Trusted baseline reconstruction and relevant-input concurrency comparison."""

from dataclasses import dataclass
from uuid import UUID

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.source.models import (
    SourceCurrent,
    SourceSnapshot,
    SourceSnapshotPin,
)
from parishkit.stewardship.storage import StorageInvariantError

from .baselines import effective_submission
from .inputs import FORM_SCHEMA, PROJECTION_VERSION, CensusInputs, FormInputsUnavailable
from .models import FamilyFormBaseline, Submission
from .reviewed import withdrawn_shown
from .source_inputs import load_census_inputs


class BaselineUnavailable(ValueError):
    """Missing, expired or cross-session references cannot prove reviewed inputs."""


@dataclass(frozen=True)
class BaselineValidation:
    """Transient comparison result; the final writer must keep the work lock held.

    ``stale`` says the form is out of date: its inputs or the Family's latest
    response changed since it was drawn, or it shows something that must be
    drawn again (``outdated``). Its Submit is then put onto the current form
    (``stale.rebased``, #3371), never refused for that alone.
    """

    baseline: FamilyFormBaseline
    reviewed: CensusInputs
    current: CensusInputs
    validation_snapshot_id: UUID
    prior_submission: Submission | None
    stale: bool


def _fresh_required():
    """Wrong-owner and missing references have the same non-enumerating error."""
    raise BaselineUnavailable("A fresh authorized Family form is required.")


def validate_baseline(identifier, *, family, session, campaign):
    """Rebuild retained/current inputs while the final writer owns serialization.

    The caller must just have obtained Family/session/Campaign from
    admitted_family in this same transaction. It must perform complete answer
    validation and all writes before releasing the common lock. No browser
    digest, field list or claimed snapshot is accepted by this interface.
    """
    require_work_order()
    if not isinstance(identifier, UUID):
        _fresh_required()
    baseline = (
        FamilyFormBaseline.objects.select_for_update()
        .filter(
            pk=identifier,
            family=family,
            family_session_id=session.pk,
            mode="test" if session.mode == "testing" else "live",
            rehearsal_epoch_id=session.rehearsal_epoch_id,
            state="open",
            expires_at__gt=database_now(),
        )
        .first()
    )
    if (
        baseline is None
        or baseline.form_schema != FORM_SCHEMA
        or baseline.projection_version != PROJECTION_VERSION
    ):
        _fresh_required()
    retained = (
        SourceSnapshot.objects.select_for_update()
        .only("id", "state", "compacted_at")
        .get(pk=baseline.source_id)
    )
    if (
        retained.state != "promoted"
        or retained.compacted_at is not None
        or not SourceSnapshotPin.objects.filter(
            snapshot_id=retained.pk,
            parent_kind="form_baseline",
            parent_id=baseline.pk,
            expires_at=baseline.expires_at,
        ).exists()
    ):
        _fresh_required()
    definition = CampaignConfiguration.objects.get(
        configuration_id=baseline.configuration_id, record_id=campaign.pk
    )
    try:
        reviewed = load_census_inputs(
            retained.pk,
            family.family_duid,
            configuration=definition.values,
            document=definition.configuration.canonical_document,
            campaign_id=campaign.pk,
            parish_name=definition.configuration.parish.name,
        )
    except FormInputsUnavailable:
        # The form was drawn from these same immutable records, so only a
        # release with other rules (a tighter limit, say) cannot read them now.
        _fresh_required()
    # The definition digest also covers what the form takes from the code, such
    # as the telephone library's version, so a release can change it under an
    # open form (#3265). The projection digest includes it, so a changed
    # definition moves both: the form is out of date, whether or not the
    # release raised PROJECTION_VERSION. One that differs alone is a fault:
    # in the row, or in a release that reads or compares values differently
    # without raising its version.
    same_definition = reviewed.definition_digest == baseline.definition_digest
    same_projection = reviewed.projection_digest == baseline.projection_digest
    if same_definition != same_projection:
        raise StorageInvariantError("The retained form inputs cannot be verified.")
    if not same_definition:
        _fresh_required()
    selected = SourceCurrent.objects.select_for_update().get()
    if selected.snapshot_id is None:
        raise FormInputsUnavailable("The Family form inputs are unavailable.")
    current_snapshot = (
        SourceSnapshot.objects.select_for_update()
        .only("id", "state", "compacted_at")
        .get(pk=selected.snapshot_id)
    )
    if (
        current_snapshot.state != "promoted"
        or current_snapshot.compacted_at is not None
    ):
        raise FormInputsUnavailable("The Family form inputs are unavailable.")
    current = load_census_inputs(
        current_snapshot.pk,
        family.family_duid,
        configuration=campaign.active_configuration.values,
        document=campaign.active_configuration.configuration.canonical_document,
        campaign_id=campaign.pk,
        parish_name=campaign.active_configuration.configuration.parish.name,
    )
    prior = effective_submission(family, session)
    return BaselineValidation(
        baseline,
        reviewed,
        current,
        current_snapshot.pk,
        prior,
        current.projection_digest != reviewed.projection_digest
        or baseline.prior_submission_id != (prior.pk if prior else None)
        or outdated(baseline),
    )


def outdated(baseline):
    """Whether an open form must be drawn again, though its inputs stand.

    A form drawn before the reviewed form (#1705) did not record what it showed,
    which every submit is judged by (#3307). And a census change the parish added
    that the form drew can be withdrawn while it is open (#2008).
    """
    return not baseline.reviewed_view or withdrawn_shown(baseline.shown_items)
