"""Read-only fictional previews pinned to a campaign's retained configuration.

The campaign's selected projection, not the latest global Parish configuration,
owns its historical content and branding. This page grants no editing, sending,
live Family lookup or selection of arbitrary prepared YAML versions.
"""

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.family_pages import own_pages
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.jobs.campaign_mail_values import document_parish
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import filters

from .admin_editing import editable_configuration, error_response, principal
from .authentication import runtime
from .branding_context import branding_for
from .content_forms import (
    HISTORY_EMAIL_LABELS,
    PAGE_LABELS,
    counts_now,
    sample_render,
)
from .email_order import creation_order
from .integration_views import _checked
from .limiting import LimiterUnavailable
from .runtime_models import ConfigurationActivation
from .schedule_forms import copy_name, copy_numbers


def retained_content(service, campaign_id, revision_id=None):
    """The content history page's read, without the request (ADM-11).

    Call inside a ``read_transaction``. Returns ``campaign``, ``version``
    (the campaign's retained configuration version), ``entries`` (each
    retained page and email: ``id``, ``kind``, ``slot``, the page's
    ``label`` and ``subject``, in the page's order), ``selected`` (the
    chosen revision's record, or None), ``sample`` (its fictional sample
    render, or None) and ``counts_now`` (whether the sample shows the count of
    Families responded now, #3261). The page reads through it (``pk-admin content
    history`` did too, until #2780 retired it). An unknown, purged or unretained
    campaign, or an unknown revision, raises ``LookupError``.
    """
    editable_configuration(service)
    campaign = (
        Campaign.objects.select_related("active_configuration__configuration__parish")
        .filter(pk=campaign_id)
        .first()
    )
    if campaign is None or campaign.state in {
        "purging",
        "purge_cleanup_failed",
        "purged",
    }:
        raise LookupError("Retained campaign content is unavailable.")
    version = campaign.active_configuration.configuration
    if not ConfigurationActivation.objects.filter(configuration=version).exists():
        raise LookupError("Retained campaign configuration is unavailable.")
    sections = version.canonical_document["sections"]
    records = [
        row
        for row in sections.get("content", [])
        if row["values"]["campaign_id"] == str(campaign.pk)
    ]
    # Emails of one type with one subject stay in writing order and carry
    # their copy number, as Pages and emails names them (#3421).
    records = creation_order(version, campaign.pk, records)
    numbers = copy_numbers([row for row in records if row["values"]["kind"] == "email"])
    records.sort(
        key=lambda row: (
            row["values"]["kind"],
            row["values"]["slot"],
            row["values"]["subject"] or "",
        )
    )
    # An own page (#1063) is named by its title.
    pages = PAGE_LABELS | own_pages(campaign.active_configuration.values)
    entries = [
        {
            "id": row["id"],
            "kind": row["values"]["kind"],
            "slot": row["values"]["slot"],
            "label": (
                pages if row["values"]["kind"] == "page" else HISTORY_EMAIL_LABELS
            )[row["values"]["slot"]],
            "subject": copy_name(row["values"]["subject"], numbers.get(row["id"])),
        }
        for row in records
    ]
    selected = next((row for row in records if row["id"] == str(revision_id)), None)
    if revision_id is not None and selected is None:
        raise LookupError("Retained content revision is unavailable.")
    # Drawn on the page only, so its Family values are marked (#3227 D19).
    sample = sample_render(
        selected["values"] if selected else None,
        parish=document_parish({"sections": sections}),
        campaign=campaign.active_configuration.values,
        mark=True,
    )
    return {
        "campaign": campaign,
        "version": version,
        "entries": entries,
        "selected": selected,
        "sample": sample,
        "counts_now": counts_now(selected["values"] if selected else None),
    }


@require_http_methods(["GET", "HEAD"])
def content_history(request, campaign_id, revision_id=None):
    """Browse retained selected content with the same final Admin/session recheck."""
    try:
        service = runtime()
        principal(request, service)
        filters(request.GET, allowed=set())
        # A read-only snapshot, not the writers' work lock: this page only
        # observes retained content, so a source promotion or installer must
        # not delay it (#147).
        with read_transaction():
            context = retained_content(service, campaign_id, revision_id)
            response = render(
                request,
                "stewardship/content-history.html",
                context | {"parish_branding": branding_for(context["version"].parish)},
            )
        # Recheck access after the snapshot ends, so it cannot hide a
        # revocation committed while the page rendered.
        return _checked(request, service, response)
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
        StaleRecordError,
    ) as error:
        return error_response(error)
