"""The response funnel read of the Response dashboard.

The Response dashboard (``reports/responses/``, ``workspace_views.dashboard``,
#1537) shows the response funnel (``response_metrics``) as it stands at the
database's current instant: its Summary panel's Families by stage row is a
stat tile per stage with its share of Invited. The tiles give every count,
share and bar, so the page draws no funnel chart; nor does the emailed
daily report (#1370), so no funnel chart is drawn anywhere. The page reads
the metrics once; the tiles are a pure function of that one result.

Whose responses the page shows are the answers that count now (#2324,
#3151, ``counted_now``): in Testing mode, the campaign's active rehearsal
epoch; Production otherwise. Everyone who may open the page sees them
(Staff too since the Administrator's rule of 2026-12-12, which replaced
#477's Administrators only). The page has no choice of its own. The page
counts the funnel over its Families counted population
(``scoped_metrics``). The funnel holds counts only, never a Family's name
or identifier; the directory's Response filters list the Families behind
them (#933).
"""

from dataclasses import replace
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils.translation import gettext as _

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.schemas import Action, ActorKind
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.credential_models import RehearsalEpoch
from parishkit.stewardship.web.stat_tiles import tile

from .chart_specs import STAGE_LABELS, share
from .response_metrics import (
    ResponseScope,
    counted_scope,
    response_metrics,
    summarize,
)


def tiles(metrics):
    """One stat tile per funnel stage (ui-conventions "Stat tiles", #1540).

    Each tile has its stage's count and its note, if any. Once an
    invitation has been delivered, every stage but Invited also states its
    share compared with Invited, and every tile draws that share as a bar
    (#720): Invited's own bar is full, the reference the others are read
    against. Before then no tile has a share or a bar.
    """
    invited = metrics.stage("invited")
    return [
        tile(
            stage.key,
            STAGE_LABELS[stage.key],
            stage.count,
            details=(
                _("%(share)s compared with invited")
                % {"share": share(stage.count, invited)}
                if invited and stage.key != "invited"
                else "",
                stage.note or "",
            ),
            share=(stage.count, invited),
        )
        for stage in metrics.stages
    ]


def rehearsal_epoch(campaign_id):
    """The campaign's active rehearsal epoch, or None when it has none."""
    return (
        RehearsalEpoch.objects.filter(campaign_id=campaign_id, state="active")
        .values_list("id", flat=True)
        .first()
    )


def counted_now(campaign_id, mode=None):
    """The answers that count now for one campaign (``counted_scope``, #3151).

    Reads the site's mode (unless the caller read it already: ``mode``) and,
    in Testing mode only, the campaign's active rehearsal epoch. Every page
    that shows Family answers asks here, so the Response dashboard, the
    Campaign Family directory, the Family hub and Home always agree.
    """
    mode = site_mode() if mode is None else mode
    epoch = rehearsal_epoch(campaign_id) if mode == "testing" else None
    return counted_scope(campaign_id, mode, epoch)


def shown_mode(campaign_id):
    """Whose responses the report pages show (#933, #2324, #3151).

    The mode of the answers that count now (``counted_now``): "testing"
    while the site is in Testing mode and the campaign has an active
    rehearsal, "production" otherwise, with no choice on the page and the
    same for every reader (Staff too, since the Administrator's rule of
    2026-12-12). The Response dashboard and the Campaign Family directory
    both ask here, before their read guard, so the two always show the same
    mode; each admits it again inside the guard (``directories.admit_mode``).
    """
    return counted_now(campaign_id).mode


def site_mode():
    """The site's mode now: "testing" or "production" (``SystemConfiguration``)."""
    return SystemConfiguration.objects.values_list("mode", flat=True).get()


def read_metrics(campaign_id, mode):
    """The funnel of ``mode`` at the database's current instant, or None.

    Runs inside the campaign read guard's read-only transaction. A Testing
    read uses the campaign's active rehearsal epoch; with none there is
    nothing to show (None).
    """
    epoch = rehearsal_epoch(campaign_id) if mode == "testing" else None
    if mode == "testing" and epoch is None:
        return None
    return response_metrics(ResponseScope(campaign_id, mode, epoch), database_now())


def scoped_metrics(metrics, duids):
    """``metrics`` counted over only the Families whose DUIDs are in ``duids``.

    The Response dashboard's Families counted population (#2324): the
    statistics' DUIDs of the historical cohort or of today's campaign
    Families, so the stage tiles count exactly the Families the Population
    tiles do. Every count beside the funnel and the activity series are
    counted again from the kept rows, by ``response_metrics``' own
    ``summarize``, so they agree too. ``duids`` None
    (the statistics could not be read) keeps every row, as before.
    """
    if duids is None:
        return metrics
    families = tuple(
        family for family in metrics.families if family.family_duid in duids
    )
    return replace(
        metrics,
        families=families,
        **summarize(families, ZoneInfo(metrics.timezone), metrics.grain),
    )


def funnel_panels(metrics):
    """The Response dashboard's Families by stage row (#1537): a stat tile per
    stage, and the Invited count that decides whether shares are shown."""
    return {
        "metrics": metrics,
        "stage_tiles": tiles(metrics),
        "invited": metrics.stage("invited"),
    }


def _audit(principal, campaign_id, outcome, *, automatic=False):
    """Record that the funnel was read: who, which campaign, how it ended.

    No reported value is copied into the audit; an append takes no row locks,
    so it runs outside the read guard, as the other report audits do.
    ``automatic`` marks a view the open page made by itself to bring newer
    figures in (#1620); a reader's own view records no such key.
    """
    context = {"outcome": outcome}
    if automatic:
        context["automatic"] = True
    with transaction.atomic():
        system = SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        ).get()
        record_action(
            Action.RESPONSE_DASHBOARD_VIEWED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            subject_id=campaign_id,
            parish_id=system.active_configuration.parish.pk,
            campaign_id=campaign_id,
            context=context,
        )
