"""Read-only fictional previews pinned to a campaign's retained configuration.

The campaign's selected projection, not the latest global Parish configuration,
owns its historical content and branding. Each text's earlier versions come
from the applied configurations before it (``content_versions``, #4402), drawn
with the same retained branding. This page grants no editing, sending, live
Family lookup or selection of arbitrary prepared YAML versions, and nothing on
it restores a text: that is a change on Pages and emails, with its checks.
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

from .actor_names import actor_names, actor_of
from .admin_editing import editable_configuration, error_response, principal
from .authentication import runtime
from .branding_context import branding_for
from .content_forms import (
    HISTORY_EMAIL_LABELS,
    OFFERED_EMAIL_LABELS,
    PAGE_LABELS,
    counts_now,
    sample_render,
)
from .content_tabs import catalog_url, tab_of
from .content_versions import (
    last_titles,
    read_versions,
    text_key,
    texts_of,
    version_values,
)
from .email_order import creation_order, first_written
from .integration_views import _checked
from .limiting import LimiterUnavailable
from .runtime_models import ConfigurationActivation
from .schedule_forms import copy_name, copy_numbers

# A text's page lists this many of its versions, newest first, and says how many
# more there are. A text changed more often than that in one campaign is not
# expected; the limit keeps such a page usable.
LISTED = 100


def retained_content(service, campaign_id, revision_id=None):
    """The content history page's read, without the request (ADM-11).

    Call inside a ``read_transaction``. Returns ``campaign``, ``version``
    (the campaign's retained configuration version), ``entries`` (each
    retained page and email: ``id``, ``kind``, ``slot``, the page's
    ``label`` and ``subject``, when it was last changed (``applied_at``) and
    how many ``earlier`` versions it has, in the page's order), ``removed``
    (the same for each text the campaign no longer has), ``selected`` (the
    chosen revision's record, or None), ``sample`` (its fictional sample
    render, or None), ``chosen`` (what the page says of it, ``_chosen``) and
    ``counts_now`` (whether the sample shows the count of
    Families responded now, #3261). The page reads through it (``pk-admin content
    history`` did too, until #2780 retired it). An unknown, purged or unretained
    campaign, or an unknown revision, raises ``LookupError``: only a version
    that was applied for this campaign can be chosen.
    """
    configuration = editable_configuration(service)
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
    sequence = (
        ConfigurationActivation.objects.filter(configuration=version)
        .values_list("sequence", flat=True)
        .first()
    )
    if sequence is None:
        raise LookupError("Retained campaign configuration is unavailable.")
    sections = version.canonical_document["sections"]
    records = [
        row
        for row in sections.get("content", [])
        if row["values"]["campaign_id"] == str(campaign.pk)
    ]
    # Emails of one type with one subject stay in writing order and carry
    # their copy number, as Pages and emails names them (#3421).
    places = first_written(version.pk, campaign.pk)
    records = creation_order(version, campaign.pk, records, places)
    numbers = copy_numbers([row for row in records if row["values"]["kind"] == "email"])
    records.sort(
        key=lambda row: (
            row["values"]["kind"],
            row["values"]["slot"],
            row["values"]["subject"] or "",
        )
    )
    texts = texts_of(read_versions(campaign.pk, sequence), places)
    # An own page (#1063) is named by its title.
    pages = PAGE_LABELS | own_pages(campaign.active_configuration.values)
    entries = []
    for row in records:
        values = row["values"]
        # Taken out as they are named: what stays is in the campaign no more.
        versions = texts.pop(
            text_key(values["kind"], values["slot"], row["id"], places)
        )
        subject = copy_name(values["subject"], numbers.get(row["id"]))
        entries.append(_entry(versions, pages, subject))
    if any(kind == "page" and slot not in pages for kind, slot in texts):
        pages = last_titles(campaign.pk, sequence) | pages
    removed = [
        _entry(versions, pages, versions[-1].subject, removed=True)
        for versions in texts.values()
    ]
    removed.sort(key=lambda entry: (entry["kind"], entry["slot"], entry["applied_at"]))
    selected = chosen = None
    if revision_id is not None:
        selected, chosen = _chosen(
            campaign, records, [*entries, *removed], str(revision_id)
        )
        # Only where Pages and emails would open and has a place for it.
        if (
            campaign.state != "archived"
            and configuration.current_campaign_id == campaign.pk
        ):
            chosen["change_url"] = _change_url(selected["values"])
    # An earlier version shows its own words, never today's default for them.
    earlier = chosen is not None and not chosen["current"]
    try:
        # Drawn on the page only, so its Family values are marked (#3227 D19).
        sample = sample_render(
            selected["values"] if selected else None,
            parish=document_parish({"sections": sections}),
            campaign=campaign.active_configuration.values,
            mark=True,
            as_written=earlier,
        )
    except ValueError:
        # An old text may name a placeholder that is no longer known. Its
        # saved words can still be read and copied.
        if not earlier:
            raise
        sample = None
    return {
        "campaign": campaign,
        "version": version,
        "entries": entries,
        "removed": removed,
        "selected": selected,
        "chosen": chosen,
        "sample": sample,
        "counts_now": sample is not None
        and counts_now(selected["values"] if selected else None),
    }


def _entry(versions, pages, subject, *, removed=False):
    """One text's line in the list; ``versions`` are all of it, oldest first."""
    newest = versions[-1]
    names = pages if newest.kind == "page" else HISTORY_EMAIL_LABELS
    return {
        "id": newest.id,
        "kind": newest.kind,
        "slot": newest.slot,
        "label": names.get(newest.slot, newest.slot),
        "subject": subject,
        "applied_at": newest.applied_at,
        "earlier": len(versions) - 1,
        "versions": versions,
        "removed": removed,
    }


def _chosen(campaign, records, entries, revision_id):
    """The chosen version's record, and what the page says around its sample.

    The second has the ``entry`` of its text, the ``version``, whether it is
    the text in force (``current``), the ``listed`` versions newest first,
    each with the person who applied it, and how many ``more`` there are.
    """
    entry, version = next(
        (
            (entry, version)
            for entry in entries
            for version in entry["versions"]
            if version.id == revision_id
        ),
        (None, None),
    )
    if version is None:
        raise LookupError("Retained content revision is unavailable.")
    newest = entry["versions"][-1]
    current = version is newest and not entry["removed"]
    record = (
        next(row for row in records if row["id"] == revision_id)
        if current
        else {"id": version.id, "values": version_values(campaign.pk, version)}
    )
    listed = entry["versions"][::-1][:LISTED]
    names = actor_names(item.actor_id for item in listed)
    return record, {
        "entry": entry,
        "version": version,
        "current": current,
        "listed": [
            {
                "version": item,
                "current": item is newest and not entry["removed"],
                "actor": item.actor_id and actor_of(names, item.actor_id),
            }
            for item in listed
        ],
        "more": len(entry["versions"]) - len(listed),
    }


def _change_url(values):
    """The tab of Pages and emails for such a text, or "" for a retired one."""
    kind, slot = values["kind"], values["slot"]
    retired = (
        slot not in OFFERED_EMAIL_LABELS
        if kind == "email"
        else slot == "submission_confirmation"
    )
    return "" if retired else catalog_url(tab=tab_of(kind, slot))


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
    except (KeyError, IndexError):
        # Only a defect raises these two here; a plain LookupError is this
        # view's "not found". Django's 500 boundary logs them (#2034).
        raise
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
