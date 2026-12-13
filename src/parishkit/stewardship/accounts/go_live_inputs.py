"""Collect current durable readiness inputs under one authenticated work order.

This read-only layer neither checks external DNS nor authorizes cleanup. The web
workflow combines these inputs with its bounded public-origin check and explicit
irreversible acknowledgement. Activation remains a separate, closed owner.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from uuid import UUID

from django.db.models import OuterRef, Subquery

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.cleanup_preview import (
    CleanupPreview,
    cleanup_preview,
)
from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.models import Campaign, CampaignWorkGate
from parishkit.stewardship.campaigns.readiness_digests import (
    DigestImpact,
    digest_impact,
)
from parishkit.stewardship.campaigns.readiness_families import (
    FamilyImpactEvidence,
    family_impact,
)
from parishkit.stewardship.campaigns.withdrawal_models import ProductionWithdrawal
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.admission import _scope
from parishkit.stewardship.reports.report_email_models import ReportEmailTest
from parishkit.stewardship.reports.testing_files import removing_files
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.source.readiness import SourceReadiness, source_readiness
from parishkit.stewardship.source.version_models import SnapshotFund, SnapshotMinistry
from parishkit.stewardship.storage import StaleRecordError

from .admin_editing import editable_configuration, principal
from .campaign_mail_models import CampaignMailTest
from .content_views import resave_recommended
from .go_live_configuration import ConfigurationReadiness, configuration_readiness
from .integration_selection import current_receipt, integration_records
from .request_models import ConfigurationChangeRequest, ConfigurationRequestCheckpoint


@dataclass(frozen=True)
class GoLiveInputs:
    """Exact pre-cleanup inputs, never a reusable authorization permit."""

    campaign: Campaign
    observed_at: datetime
    target_state: str
    configuration: ConfigurationReadiness
    source: SourceReadiness
    families: FamilyImpactEvidence
    digests: DigestImpact
    cleanup: CleanupPreview
    mail_test_id: UUID | None
    problems: tuple[str, ...]
    digest: str
    # Saved pages and emails to re-save (#838), from the applied
    # configuration the digest already binds.
    resave: tuple = ()


def collect_inputs(caller, service, campaign_id):
    """Reload current Admin authority, configuration and complete impact together.

    The digest deliberately omits wall-clock sampling time. It includes the
    computed target, current source/full proof and due-group binding, so start,
    close, a new source snapshot and newly due slots can still invalidate a
    preview. A final response must independently repeat current authorization.

    A full refresh that is merely older than ``source_stale_seconds``
    (``full_refresh_stale``) is no problem here (#1812): Start go-live
    queues the go-live's own full refresh in the same transaction, and
    every check after Start requires that refresh (``confirmation_readiness.
    go_live_source``). Its age is therefore left out of the digest too, so
    a refresh turning stale while Check or the Start dialog is open never
    makes the Administrator check again. ``source`` keeps the real reason
    and expiry for callers that start no refresh (``start_cleanup`` without
    an attempt, the local seeding tool).

    ``caller`` is an ``AdminCaller``: the Go live page's Check step reads
    through this one function. The page's views still pass
    ``go_live_commands`` their request, which ``principal`` converts.
    """
    with work_transaction():
        principal(caller, service, passive=True)
        configuration = editable_configuration(service)
        scope = _scope(campaign_id)
        campaign = scope.campaign
        # No current campaign (the campaign-free page passes None): refuse
        # as for any campaign that is not the current Testing draft.
        if (
            campaign is None
            or scope.runtime.current_campaign_id != campaign_id
            or scope.runtime.mode != "testing"
            or campaign.state != "draft"
            or scope.runtime.active_configuration_id
            != configuration.active_configuration_id
        ):
            raise StaleRecordError("Go live requires the current Testing draft.")
        document = configuration.active_configuration.canonical_document
        source = source_readiness(scope)
        ministries, funds = _catalogs(source)
        config = configuration_readiness(
            document, campaign_id, ministries=ministries, funds=funds
        )
        impact = family_impact(campaign, cutoff=scope.instant)
        digests = digest_impact(
            campaign, cutoff=scope.instant, recipients=config.admin_recipients
        )
        cleanup = cleanup_preview(campaign_id)
        records = integration_records(document)
        problems = list(config.problems)
        if source.reason not in {"ready", "full_refresh_stale"}:
            problems.append(source.reason)
        # A report email test still waiting to be made (#3151): its task
        # needs the record that cleanup would delete.
        if (
            cleanup.unresolved
            or ReportEmailTest.objects.filter(
                campaign_id=campaign_id, mode="testing", state="queued"
            ).exists()
        ):
            problems.append("testing_delivery_unresolved")
        # An ended Testing export's file still being removed, likewise
        # (#3151). One still being made holds nothing: Start cancels it.
        if removing_files(campaign_id):
            problems.append("testing_export_removal")
        if impact.counts.blocked_families or digests.blocked_groups:
            problems.append("production_delivery_unresolved")
        credentials = CampaignCredentialState.objects.filter(campaign=campaign).first()
        current = SourceCurrent.objects.first()
        if (
            credentials is None
            or credentials.population_dirty
            or current is None
            or current.snapshot_id is None
            or credentials.source_snapshot_id != current.snapshot_id
            or credentials.source_generation != current.generation
        ):
            problems.append("family_population_unavailable")
        if credentials is not None and credentials.go_live_gate:
            problems.append("cleanup_already_started")
        if CampaignWorkGate.objects.filter(state__in=("preparing", "running")).exists():
            problems.append("campaign_work_held")
        # A Testing pause must end before go-live (#531), so the campaign
        # enters Production unpaused; Start go-live refuses it in SQL too.
        if campaign.delivery_paused:
            problems.append("testing_mail_paused")
        if (
            Campaign.objects.exclude(pk=campaign_id)
            .filter(state__in=("scheduled", "active"))
            .exists()
        ):
            problems.append("other_campaign_live")
        if _configuration_pending(configuration.active_configuration_id):
            problems.append("configuration_pending")
        receipts = _receipts(records, problems)
        mail = _mail_test(configuration, campaign_id, config, records)
        if mail is None:
            problems.append("family_test_mail_required")
        if CampaignMailTest.objects.filter(
            campaign_id=campaign_id, state__in=("queued", "submitting")
        ).exists():
            problems.append("family_test_mail_pending")
        interval = campaign.active_configuration
        target = "scheduled" if scope.instant < interval.starts_at else "active"
        if scope.instant >= interval.ends_at:
            target = "closed"
            problems.append("campaign_closed")
        binding = {
            "configuration": configuration.active_configuration.digest,
            "runtime": scope.runtime.version,
            "campaign": (
                str(campaign.pk),
                campaign.version,
                campaign.readiness_revision,
            ),
            "credentials": (str(credentials.pk), credentials.version)
            if credentials
            else None,
            "source": asdict(_bound_source(source)),
            "families": impact.digest,
            "digests": asdict(digests),
            "inventory": cleanup.inventory.digest,
            "submissions": (cleanup.submissions, cleanup.families),
            "messages": cleanup.message_states,
            "mail_test": mail,
            "receipts": receipts,
            "target": target,
            "problems": problems,
        }
        digest = hashlib.sha256(
            json.dumps(binding, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        return GoLiveInputs(
            campaign,
            scope.instant,
            target,
            config,
            source,
            impact,
            digests,
            cleanup,
            mail,
            tuple(problems),
            digest,
            tuple(resave_recommended(configuration, campaign)),
        )


def _bound_source(source):
    """The source proof the digest binds: which snapshots, not how old (#1812)."""
    if source.reason == "full_refresh_stale":
        source = replace(source, reason="ready")
    return replace(source, expires_at=None)


def _catalogs(source):
    """Never borrow another tenant/window's catalog to satisfy selected mappings."""
    if source.current_id is None or source.reason in {
        "tenant_unavailable",
        "source_scope_changed",
        "full_refresh_required",
    }:
        return set(), set()
    return tuple(
        {
            int(key)
            for key in model.objects.filter(snapshot_id=source.current_id).values_list(
                "source_key", flat=True
            )
        }
        for model in (SnapshotMinistry, SnapshotFund)
    )


def _configuration_pending(configuration_id):
    """Only still-applicable current-base edits can change this preview's inputs."""
    latest = ConfigurationRequestCheckpoint.objects.filter(
        request_id=OuterRef("pk")
    ).order_by("-sequence")
    return (
        ConfigurationChangeRequest.objects.filter(base_id=configuration_id)
        .annotate(latest_state=Subquery(latest.values("state")[:1]))
        .exclude(latest_state__in=("applied", "failed", "cancelled"))
        .exists()
    )


def _receipts(records, problems):
    """Consumer-acknowledged provider validation is separate from test delivery."""
    receipts = {}
    for target in ("parishsoft", "google_workspace", "slack"):
        if target == "slack" and target not in records:
            continue
        fingerprint = (
            records.get(target, {}).get("values", {}).get("credential_fingerprint")
        )
        try:
            receipts[target] = current_receipt(target, fingerprint, records).pk
        except ConfigError:
            problems.append(target + "_check_required")
    return receipts


def _mail_test(configuration, campaign_id, config, records):
    """Only successful current selected Family mail counts, never a generic receipt."""
    fingerprint = (
        records.get("google_workspace", {})
        .get("values", {})
        .get("credential_fingerprint")
    )
    rows = CampaignMailTest.objects.filter(
        campaign_id=campaign_id,
        configuration_id=configuration.active_configuration_id,
        template__record_id__in=config.family_templates,
        fingerprint=fingerprint,
        state="accepted",
    )
    withdrawal = (
        ProductionWithdrawal.objects.filter(
            confirmation__request__campaign_id=campaign_id
        )
        .order_by("-created_at")
        .first()
    )
    if withdrawal:
        rows = rows.filter(created_at__gt=withdrawal.created_at)
    return rows.order_by("-finished_at", "-id").values_list("id", flat=True).first()
