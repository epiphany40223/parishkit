"""Data to fix in ParishSoft: one summary of the data problems fixed there (#1011).

The page (admin-portal spec, "Data to fix in ParishSoft") shows, for
Administrators and Staff, one block per kind of problem, most blocking
first: Families the form cannot open, refused email addresses, Families no
mail can reach, census changes to enter, and roster changes to enter by
hand (#2113). Each block is a count and a link to the existing page that
lists and fixes those problems.

Nothing here is a new query of its own: each count calls the read its
detail page (or Home) already uses, with that page's own default filters,
so a count always matches the list its link opens. Census changes and roster
changes count the answers those lists show now (``counted_now``, #3151): the
current rehearsal's in Testing mode, when each block says they are not to be
entered in ParishSoft. A role sees a section only when it holds the
capability that section's detail page checks, so the summary never shows a
count the viewer could not follow.

The page updates itself (ui-conventions, "Pages that update themselves",
#1586, #1859): its counts region polls the passive status fragment
``data_to_fix_status``, which runs the same reads every 60 seconds and,
unlike the page, is never audited and never extends the sign-in. Each
section stands alone: a read that cannot run, or fails,
leaves its block in place saying why, and the other sections still count.
``pk-admin get parishsoft_fixes`` reads this page itself (#2780 retired
``report data-to-fix``).
"""

import logging
from dataclasses import dataclass

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_safe

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.read_guards import CampaignReadGuard
from parishkit.stewardship.jobs.delivery_views import UNAVAILABLE
from parishkit.stewardship.load_check import LoadCheckRefused
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.report_errors import report_unavailable

from . import admin_context, admin_navigation
from .authentication import denial, runtime
from .policy import Capability, allows
from .role_refusal import role_denied_for, signed_out
from .runtime_models import SystemConfiguration
from .sessions import authenticated_admin

TEMPLATE = "stewardship/data-to-fix.html"
# The counts region alone: the page includes it, the status fragment
# answers with it.
STATUS_TEMPLATE = "stewardship/data-to-fix-status.html"

# Why a section shows no count. Each is shown in place of the count; the
# menu's own words are reused where the menu greys the detail page out too.
NO_CAMPAIGN = admin_navigation.NO_CAMPAIGN
NO_SOURCE = _("ParishSoft data has not been read yet, so there is nothing to count.")
FAILED = _(
    "These could not be counted just now. They will be counted again in about a minute."
)
# The roster read answers no number when Ministry requests itself would
# refuse its list (follow-up unavailable, or the reader's scope drifted);
# that page says why, so this sends the reader there.
ROSTER_UNCOUNTED = _("These cannot be counted right now. Ministry requests says why.")


@dataclass(frozen=True)
class Section:
    """One kind of data problem: who may see it and where its list is.

    ``capability`` decides who sees the section. For most sections it is
    the capability the detail page itself checks (its own ``_principal``),
    so the section shows exactly when the viewer may open that page. Roster
    changes to enter is narrower than its page: Ministry requests admits
    MINISTRY_REPORT (scoped to a leader's Ministries), but only those who
    may enter roster changes see the section, so it takes
    MINISTRY_FOLLOWUP (see its entry in ``SECTIONS``). ``page`` is the
    detail page's URL name and ``query`` the preset its link opens.
    ``reason`` is the detail page's menu reason check, or None for a page
    that opens whatever the campaign's state: when it gives a reason, the
    page would refuse the visit too, so the link is greyed out with that
    reason.
    """

    key: str
    capability: Capability
    page: str
    query: str = ""
    reason: object = None

    @property
    def label(self):
        """The detail page's own name, as the menu and its heading say it."""
        return admin_navigation.PAGES[self.page].label


# The sections, in the Administrator's order (2026-10-11, #1011): the
# problem that blocks a Family most directly first, the routine worklist
# last. Keys are the command line's names for them.
SECTIONS = (
    # Families the form cannot open: System health's list (SYSTEM_LOGS).
    # Greyed out, as System health's link is, until ParishSoft data is
    # downloaded (#1242).
    Section(
        "form_cannot_open",
        Capability.SYSTEM_LOGS,
        "source_form",
        reason=admin_navigation.PAGE_REASONS["source_form"],
    ),
    # Refused addresses: the delivery views' admission (BACKGROUND_WORK).
    Section("refused_addresses", Capability.BACKGROUND_WORK, "delivery_refusals"),
    # Families no mail can reach: the directory's "neither" reach
    # selection (Home no longer shows it, #1673); the directory needs a
    # campaign.
    Section(
        "unreachable_families",
        Capability.FAMILY_DIRECTORY,
        "family_directory",
        query="?reach=neither",
        reason=admin_navigation.MENU_REASONS["family_directory"],
    ),
    # Census changes: the page's default view; greyed out, as its menu
    # entry is, for a campaign without the census.
    Section(
        "census_changes",
        Capability.VIEW_CENSUS,
        "census_changes",
        reason=admin_navigation.MENU_REASONS["census_changes"],
    ),
    # Roster changes to enter by hand (#2113): Ministry requests at its
    # To enter by hand Stage, shown only to those who may enter roster
    # changes (MINISTRY_FOLLOWUP without a Ministry, workflows.roster's
    # can_tick: Administrators and Staff), as My review work's card is;
    # greyed out, as Ministry requests' menu entry is, for a campaign
    # without Ministries.
    Section(
        "roster_changes",
        Capability.MINISTRY_FOLLOWUP,
        "ministry_report",
        query=f"?stage={Stage.TO_ENTER_BY_HAND.value}",
        reason=admin_navigation.MENU_REASONS["ministry_report"],
    ),
)


def visible_sections(principal):
    """The sections whose detail page ``principal`` may open, in page order."""
    return [section for section in SECTIONS if allows(principal, section.capability)]


def _principal(request, store, *, activity=True, read_only=False):
    """Administrators and Staff: anyone who may open at least one section.

    Every request reloads current policy. A Ministry leader may open none
    of the detail pages, so is refused, as the menu leaves the entry out.
    Opening the page records activity; the status fragment
    (``activity=False``) and the final recheck (``read_only``) do not.
    """
    principal = authenticated_admin(
        request,
        store=store,
        activity=activity and not read_only,
        read_only=read_only,
    )
    if principal is None:
        raise signed_out()
    if not visible_sections(principal):
        raise role_denied_for("staff")
    return principal


def _no_abort():
    """A page-load count has no transport to terminate on a deadline."""


def _guarded(campaign_id, read, *, admit=None):
    """Run one section's read under the campaign read guard, as its page does.

    ``admit`` repeats the detail page's own campaign admission inside the
    guard (``admit_report_read`` for the report pages); System health's
    source-form count admits nothing more, as System health does.
    """
    with CampaignReadGuard(
        [campaign_id],
        authorize=lambda guard: admit(campaign_id) if admit else None,
        abort=_no_abort,
    ):
        return read()


def _form_cannot_open(principal, campaign_id):
    """System health's count of Families the form cannot open.

    Before any ParishSoft data is promoted the scan refuses to run
    (``LoadCheckRefused``); that is not a failure, so the section says
    there is nothing to count yet, as the unreachable count does.
    """
    from parishkit.stewardship.reports.source_form import blocked_families

    try:
        found = _guarded(campaign_id, lambda: blocked_families(campaign_id))
    except LoadCheckRefused:
        return {"reason": NO_SOURCE}
    return {"count": found["families"]}


def _refused_addresses(principal, campaign_id):
    """Sent mail's unresolved refusals, and the Families they belong to.

    One query over the same set behind Sent mail's link-line count. The
    refusals belong to Families, not to a campaign, so this needs none.
    """
    from parishkit.stewardship.jobs.delivery_reads import unresolved_refusals

    return unresolved_refusals().aggregate(
        count=Count("pk"), families=Count("family_id", distinct=True)
    )


def _unreachable_families(principal, campaign_id):
    """This page's count of Families with no deliverable email and no address."""
    from parishkit.stewardship.reports.read_admission import admit_report_read

    from .admin_dashboard import unreachable_families

    count = _guarded(
        campaign_id,
        lambda: unreachable_families(campaign_id),
        admit=admit_report_read,
    )
    return {"reason": NO_SOURCE} if count is None else {"count": count}


def _census_changes(principal, campaign_id):
    """The Census changes rows at To review or Conflict, counted.

    The same rule as the menu's count (``census_changes.OPEN_STAGES``) and
    the same for every role (Administrator decision, 2026-10-18): the rows
    waiting on a reviewer, never Ready to update or To enter by hand. The
    answers are those the page lists now, as the menu's count is of them:
    in Testing mode the current rehearsal's (#3151; ``testing``).
    """
    from parishkit.stewardship.reports.census_changes import (
        EVERY_STAGE,
        OPEN_STAGES,
        CensusQuery,
        census_changes,
    )
    from parishkit.stewardship.reports.read_admission import admit_report_read
    from parishkit.stewardship.reports.response_dashboard import counted_now

    def read():
        """The rows of the answers that count now, with their scope."""
        scope = counted_now(campaign_id)
        query = CensusQuery(stage=EVERY_STAGE)
        return scope, census_changes(campaign_id, query, principal, scope=scope)

    scope, result = _guarded(campaign_id, read, admit=admit_report_read)
    stages = {stage.value for stage in OPEN_STAGES}
    return {
        "count": sum(row["stage"] in stages for row in result["rows"]),
        "testing": scope.mode == "testing",
    }


def _roster_changes(principal, campaign_id):
    """Ministry requests' To enter by hand count: the menu's own roster read.

    ``admin_context.roster_entry_count`` is the count Home's Next steps and
    My review work's Ministry card show, held equal to the Stage's rows by
    their database tests, so this block, those cards and the list agree.
    In Testing mode they all count the current rehearsal's requests (#3151;
    ``testing``). Otherwise, before go-live (a draft or scheduled campaign),
    no request is resolved yet, so nothing is to enter and the read is
    skipped, as the menu skips it. A count the read cannot give (None) sends
    the reader to the list, which says why.
    """
    from parishkit.stewardship.campaigns.models import Campaign
    from parishkit.stewardship.reports.read_admission import admit_report_read
    from parishkit.stewardship.reports.response_dashboard import counted_now

    def read():
        """The count and whose answers it is of, read inside the guard."""
        campaign = Campaign.objects.only("state").get(pk=campaign_id)
        mode = counted_now(campaign_id).mode
        if mode != "testing" and campaign.state not in admin_context.ROSTER_STATES:
            return 0, mode
        return admin_context.roster_entry_count(principal, campaign, mode), mode

    count, mode = _guarded(campaign_id, read, admit=admit_report_read)
    if count is None:
        return {"reason": ROSTER_UNCOUNTED}
    return {"count": count, "testing": mode == "testing"}


READS = {
    "form_cannot_open": _form_cannot_open,
    "refused_addresses": _refused_addresses,
    "unreachable_families": _unreachable_families,
    "census_changes": _census_changes,
    "roster_changes": _roster_changes,
}


def entry_count(rows, campaign):
    """The roster section's read for the chrome to reuse, or ``UNREAD``.

    A full page load draws the Admin chrome after the sections, and the
    chrome's menu statement reads the same To enter by hand count for
    Ministry requests. Handing it the section's number (or None, when the
    read answered no number) lets that statement skip the selection, so it
    runs once per page. A section that was not read (greyed out, failed or
    hidden) hands nothing, nor does a campaign before go-live, where the
    chrome reads only a rehearsal's requests; it then reads for itself.
    """
    if getattr(campaign, "state", None) not in admin_context.ROSTER_STATES:
        return admin_context.UNREAD
    for row in rows:
        if row["key"] != "roster_changes":
            continue
        if "count" in row:
            return row["count"]
        if row.get("reason") == ROSTER_UNCOUNTED:
            return None
    return admin_context.UNREAD


def _sentence(text):
    """A reason as a sentence on the page: the menu's tips have no final stop."""
    text = str(text)
    return text if text.endswith(".") else f"{text}."


def _read_one(section, principal, state):
    """One section's count, or why it has none; never raises for a read.

    Returns ``{"count": n}`` (and ``"families"`` for refused addresses), or
    ``{"reason": text}``; ``"available"`` says whether the link may be
    followed now. A section the campaign's state rules out is not read at
    all. A failed read is logged as a failed display step (WARNING, the
    section named by its shaping step) and the block says it could not
    count; it never takes the page down with it. ``state`` is the menu
    state (``admin_context.menu_state``) the section's reason check reads.
    """
    campaign = state.campaign
    blocked = section.reason(state) if section.reason else None
    if blocked:
        return {"reason": _sentence(blocked), "available": False}
    if campaign is None and section.key != "refused_addresses":
        # The source-form list opens without a campaign and says so.
        return {"reason": _sentence(NO_CAMPAIGN), "available": True}
    try:
        found = READS[section.key](principal, campaign and campaign.pk)
    except Exception as error:
        # A guard refusal, an outage or an unexpected fault all end here:
        # the spec keeps every other section counting, so this one says it
        # could not count, and the line names which section failed.
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping=f"data_to_fix_{section.key}",
            name_class=True,
        )
        return {"reason": FAILED, "available": True}
    return found | {"available": True}


def read_sections(principal, configuration, campaign):
    """Every section ``principal`` may see, each counted or saying why not.

    ``configuration`` is the system configuration row and ``campaign`` the
    current campaign with its active configuration loaded, or None. Each
    returned row has the section's ``key``, ``label`` and link ``url`` (None
    while greyed out), plus ``_read_one``'s result. Must run outside any
    transaction: each guarded read owns its own.
    """
    rows = []
    # One state for every section, so the download is read at most once.
    state = admin_context.menu_state(campaign, configuration)
    for section in visible_sections(principal):
        found = _read_one(section, principal, state)
        url = None
        if found.pop("available"):
            url = reverse(f"{admin_navigation.NAMESPACE}:{section.page}") + (
                section.query
            )
        rows.append({"key": section.key, "label": section.label, "url": url} | found)
    return rows


def total(rows):
    """The problems the viewer saw across every counted section."""
    return sum(row.get("count", 0) for row in rows)


def uncounted(rows):
    """Whether any shown section's read failed (``FAILED``).

    The announced sentence then says some could not be counted, so a
    section whose read failed is never heard as a smaller total. A section
    the campaign's state rules out (no campaign, no census) is not a
    failure: it has nothing to count.
    """
    return any(row.get("reason") == FAILED for row in rows)


def current(store):
    """The system configuration and its current campaign, or None in a restore.

    The campaign (None without one) carries its active configuration, which
    the menu reason checks and the page's data line read.
    """
    from parishkit.stewardship.campaigns.models import Campaign

    configuration = SystemConfiguration.objects.get()
    if configuration.restore_review_required:
        return None
    campaign = None
    if configuration.current_campaign_id is not None:
        campaign = Campaign.objects.select_related("active_configuration").get(
            pk=configuration.current_campaign_id
        )
    return configuration, campaign


def audit(principal, outcome, count):
    """Record the view with the total the viewer saw, never a name or value.

    One ``data_to_fix_viewed`` event. Its ``count`` is the sum of the shown
    sections' counts: the audit context's fields are a closed list mirrored
    in SQL, so per-section counts would need a schema change.
    """
    with transaction.atomic():
        record_action(
            Action.DATA_TO_FIX_VIEWED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            context={"outcome": outcome, "count": count},
        )


def _read(request, *, page):
    """Admit, count each section, render, recheck, and audit only the page.

    The counts are read before rendering; before the HTML is released
    the session and the restore review are checked again, so a viewer
    signed out or demoted, or a restore begun, while the page was read
    withholds it, as System health does. The page (``page=True``) records
    activity and one ``data_to_fix_viewed`` event; the status fragment
    reads the same sections for the same role but records neither, so a
    page left open never keeps an idle sign-in alive or fills the audit
    trail. Neither accepts a query key.
    """
    from .admin_dashboard import promoted_at

    try:
        filters(request.GET, allowed=set())
        service = runtime()
        actor = _principal(request, service.store, activity=page)
        found = current(service.store)
        if found is None:
            return report_unavailable()
        configuration, campaign = found
        rows = read_sections(actor, configuration, campaign)
        context = {
            "campaign": campaign,
            "refreshed_at": promoted_at(),
            "sections": rows,
            "keys": [row["key"] for row in rows],
            # Every shown section counted and found nothing.
            "nothing_to_fix": all(row.get("count") == 0 for row in rows),
            "total": total(rows),
            "uncounted": uncounted(rows),
        }
        if page:
            context["can_refresh"] = allows(actor, Capability.CONFIGURE)
            request._stewardship_entry_count = entry_count(rows, campaign)
            response = render(request, TEMPLATE, context)
        else:
            # The fragment needs no Admin chrome, so it skips the context
            # processors (and their queries) a full page render runs.
            response = HttpResponse(render_to_string(STATUS_TEMPLATE, context))
        with transaction.atomic():
            fresh = _principal(request, service.store, read_only=True)
            if fresh.identity != actor.identity:
                raise PermissionError("Data to fix reader changed.")
            if SystemConfiguration.objects.filter(
                restore_review_required=True
            ).exists():
                return report_unavailable()
            if page:
                audit(fresh, Outcome.SUCCEEDED, total(rows))
        response["Cache-Control"] = "no-store"
        return response
    # Answered as the report pages answer (ui-conventions, request errors):
    # the shared denial, and the report error page for an outage or a bad
    # address, never Sent mail's error page, whose links Staff cannot
    # open.
    except PermissionError:
        return denial()
    except (DatabaseError, *UNAVAILABLE, ObjectDoesNotExist):
        return report_unavailable()
    except ValueError:
        return validation_response([FieldError(ErrorCode.INVALID)], status=400)


@require_safe
def data_to_fix(request):
    """The summary page: one audited view, then passive status polls."""
    return _read(request, page=True)


@require_safe
def data_to_fix_status(request):
    """The counts region the open page polls; never audited (#1859)."""
    return _read(request, page=False)
