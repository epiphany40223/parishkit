"""Current post-cleanup readiness, separate from expensive impact enumeration."""

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from functools import lru_cache
from uuid import UUID

from parishkit.stewardship.campaigns.cleanup_catalog import any_testing_record_left
from parishkit.stewardship.campaigns.configuration import (
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
    REMINDER_WORKGROUP,
)
from parishkit.stewardship.campaigns.confirmation_models import ActivationImpactRevision
from parishkit.stewardship.campaigns.credential_models import (
    FamilyAccessTokenGeneration,
)
from parishkit.stewardship.campaigns.go_live_sequencing import current_attempt
from parishkit.stewardship.campaigns.link_tokens import links_current
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.jobs.admission import _scope
from parishkit.stewardship.source.readiness import SourceReadiness, source_readiness
from parishkit.stewardship.storage import StaleRecordError

from .admin_editing import editable_configuration
from .campaign_mail_models import CampaignMailTest
from .configuration_models import AppliedConfigurationVersion
from .go_live_configuration import ConfigurationReadiness, configuration_readiness
from .go_live_inputs import _catalogs, _configuration_pending, _receipts
from .go_live_progress import _current
from .integration_selection import integration_records


@dataclass(frozen=True)
class ConfirmationReadiness:
    """Bounded current metadata; never a reusable permission or enumerated plan."""

    actor_id: UUID
    transition: ProductionTransitionRequest
    campaign: Campaign
    observed_at: datetime
    target_state: str
    configuration: ConfigurationReadiness
    source: SourceReadiness
    generation_id: UUID
    impact_revision: int
    problems: tuple[str, ...]
    digest: str
    # The applied configuration's own digest, which ``digest`` binds too: a
    # refusal can then say that settings changed, not ParishSoft data (#4026).
    settings: str


# What Start's sample test showed, and which account sent it (#4026). The SQL
# confirmation guard compares the same parts; test_sample_settings.py makes every
# new section, campaign key and integration be decided for both.
SAMPLE_SECTIONS = ("schedules", "content")
SAMPLE_INTEGRATIONS = ("google_workspace", "email")
# A campaign's settings that no email shows and that can change while going live.
NOT_IN_SAMPLE = frozenset(
    {MINISTRY_LEADER_ROLES, MINISTRY_INACTIVE_ROLES, REMINDER_WORKGROUP}
)


def sample_settings(document):
    """The parts of a configuration that must still be Start's to confirm."""
    sections, records = document["sections"], integration_records(document)
    campaigns = [
        (
            row["id"],
            {k: v for k, v in row["values"].items() if k not in NOT_IN_SAMPLE},
        )
        for row in sections.get("campaigns", [])
    ]
    mail = [records.get(kind, {}).get("values") for kind in SAMPLE_INTEGRATIONS]
    return [campaigns, *(sections.get(name) for name in SAMPLE_SECTIONS), *mail]


@lru_cache(maxsize=64)
def sample_outdated(started_id, applied_id):
    """Whether Start's sample test no longer shows what goes out (#4026, #4039).

    ``started_id`` is the configuration version that Start recorded and
    ``applied_id`` the one in use. The one answer for Confirm Production, the
    step Prepare and the going-live notice on every Admin page. An applied
    version never changes (the database refuses it), so each process reads a
    pair's two documents once and keeps only the answer.
    """
    if started_id == applied_id:
        return False
    documents = AppliedConfigurationVersion.objects.in_bulk([started_id, applied_id])
    started, applied = (
        sample_settings(documents[key].canonical_document)
        for key in (started_id, applied_id)
    )
    return started != applied


def impact_revision():
    """Read constant-size, SQL-maintained evidence under the caller's work order."""
    require_work_order()
    value = ActivationImpactRevision.objects.values_list("version", flat=True).first()
    if value is None:
        raise StaleRecordError("Campaign impact evidence is unavailable.")
    return value


def go_live_source(source, transition, instant):
    """The source readiness a go-live check after Start uses (#462, #1585).

    The admin-portal spec's "Freshness during a go-live" rule, in place of
    ``source_stale_seconds``: while the request has an attempt, the current
    full snapshot is ready when it started at or after the attempt began
    (the attempt's own refresh or a later one) and the instant is before
    the attempt's hold end, which is then when it expires. Once the hold
    end has passed it is ``go_live_hold_ended``: scheduled refreshes have
    resumed, so the next attempt must begin (Refresh and check again).
    Tenant and scope problems are left as ``source_readiness`` found them,
    and a request with no attempt (started before #1585 slice 3) keeps
    today's rule.
    """
    attempt = current_attempt(transition)
    if attempt is None or source.reason not in {"ready", "full_refresh_stale"}:
        return source
    if instant >= attempt.hold_end:
        return replace(source, reason="go_live_hold_ended")
    if source.observed_at < attempt.started_at:
        return replace(source, reason="full_refresh_stale")
    return replace(source, reason="ready", expires_at=attempt.hold_end)


def collect_readiness(request, service, campaign_id, transition_id, generation_id):
    """Re-read all nonenumerated prerequisites, including after a lock wait.

    A sealed completed cleanup request proves its original readiness admission.
    Only the deleted Testing details are represented by that immutable aggregate;
    configuration, source, integrations, population and the draft's links are
    current: ``generation_id`` must still be the campaign's active, current
    link generation (#205). Prepare's read and the SQL confirmation guard
    check that it holds a link for every Portal-eligible Family. Impact counts
    are separately bound through the transactional revision.
    """
    require_work_order()
    actor, transition = _current(
        request, service, campaign_id, transition_id, passive=True
    )
    scope = _scope(campaign_id)
    generation = FamilyAccessTokenGeneration.objects.get(
        pk=generation_id, campaign_id=campaign_id
    )
    if generation.pk != scope.campaign.active_token_generation_id or not (
        links_current(scope.campaign)
    ):
        raise StaleRecordError("Every Family needs its link before going live.")
    applied = editable_configuration(service)
    document = applied.active_configuration.canonical_document
    source = go_live_source(source_readiness(scope), transition, scope.instant)
    ministries, funds = _catalogs(source)
    configuration = configuration_readiness(
        document, campaign_id, ministries=ministries, funds=funds
    )
    problems = list(configuration.problems)
    # Start proved its sample test on the version it recorded. A user or a
    # leader added since changes nothing the sample showed (#4026).
    if sample_outdated(transition.configuration_id, applied.active_configuration_id):
        problems.append("go_live_settings_changed")
    if not source.ready:
        problems.append(source.reason)
    if _configuration_pending(applied.active_configuration_id):
        problems.append("configuration_pending")
    if CampaignMailTest.objects.filter(
        campaign_id=campaign_id, state__in=("queued", "submitting")
    ).exists():
        problems.append("family_test_mail_pending")
    if (
        Campaign.objects.exclude(pk=campaign_id)
        .filter(state__in=("scheduled", "active"))
        .exists()
    ):
        problems.append("other_campaign_live")
    # Nothing made in Testing goes live (#3151): a Testing record made after
    # cleanup finished refuses Production until a new go-live deletes it.
    if any_testing_record_left(campaign_id):
        problems.append("testing_records_left")
    receipts = _receipts(integration_records(document), problems)
    interval = scope.campaign.active_configuration
    target = "scheduled" if scope.instant < interval.starts_at else "active"
    if scope.instant >= interval.ends_at:
        problems.append("campaign_closed")
    revision = impact_revision()
    binding = {
        "configuration": applied.active_configuration.digest,
        "runtime": scope.runtime.version,
        "campaign": (str(campaign_id), scope.campaign.version),
        "transition": (str(transition.pk), transition.version),
        "testing_proof": (
            str(transition.aggregate_id),
            transition.aggregate.readiness_digest,
            str(transition.cleanup_manifest.pk),
        ),
        "generation": (str(generation.pk), generation.version),
        "source": asdict(source),
        "receipts": receipts,
        "impact_revision": revision,
        "target": target,
        "problems": problems,
    }
    digest = hashlib.sha256(
        json.dumps(binding, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    return ConfirmationReadiness(
        actor.identity,
        transition,
        scope.campaign,
        scope.instant,
        target,
        configuration,
        source,
        generation.pk,
        revision,
        tuple(problems),
        digest,
        applied.active_configuration.digest,
    )
