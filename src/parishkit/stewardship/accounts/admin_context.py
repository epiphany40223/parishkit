"""Capability-filtered Admin chrome; public/Family pages never query this context."""

import contextlib
import functools
import json
import logging
from datetime import timedelta

from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from parishkit.config import ConfigError
from parishkit.stewardship.audit.critical_events import ACKNOWLEDGE_LIMIT
from parishkit.stewardship.audit.critical_events import WINDOW as CRITICAL_WINDOW
from parishkit.stewardship.audit.critical_events import all_tiled as critical_all_tiled
from parishkit.stewardship.audit.critical_events import sign as critical_sign
from parishkit.stewardship.audit.critical_events import summary as critical_summary
from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.help.control import page_help
from parishkit.stewardship.jobs.delivery_metadata import alert_counts, mode_split
from parishkit.stewardship.jobs.models import NONTERMINAL_STATES, TaskRun
from parishkit.stewardship.observability import (
    Event,
    debug_logging_enabled,
    emit_failure,
)
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.web.error_pages import ERROR_PAGE_ATTRIBUTE
from parishkit.stewardship.web.namespaces import still_signed_in
from parishkit.stewardship.web.refusals import mark_not_input, unavailable_response

from . import (
    admin_navigation,
    campaign_wizard,
    family_maintenance,
    go_live_banner,
    review_work,
)
from .authentication import runtime
from .limiting import LimiterUnavailable
from .policy import Capability, Principal, allows
from .runtime_models import SystemConfiguration
from .sessions import ADMIN_IDLE, database_now


def portal_chrome(request):
    """Use the view's authenticated principal, not browser roles or session data.

    This presentation helper grants no authority and renews no session activity.
    Each owning view still rechecks current access before emitting private data.
    Missing bootstrap parish data is normal until transactional setup completes.
    """
    actor = getattr(request, "principal", None)
    session = getattr(request, "portal_session", None)
    if (
        not request.path_info.startswith("/admin/")
        or not isinstance(actor, Principal)
        or not actor.roles
        or session is None
    ):
        return {}
    configuration = getattr(request, "_stewardship_display_configuration", None)
    if configuration is None:
        configuration = SystemConfiguration.objects.select_related(
            "active_configuration__parish", "current_campaign__active_configuration"
        ).first()
    if configuration is None:
        return {}
    admin = allows(actor, Capability.CONFIGURE)
    # Whether the page says once whose session this is (#4024), and whose page
    # it is, which its session dialog compares with later answers (#4061).
    still = {
        "still_signed_in": still_signed_in(request),
        "user": str(actor.identity),
    }
    if configuration.restore_review_required and admin:
        # Before setup's: the access gate checks a restore review first too.
        chrome = _review_chrome(request, actor, configuration, session)
        return {"admin_chrome": chrome | still}
    if _setup_pending():
        match = getattr(request, "resolver_match", None)
        chrome = _setup_chrome(actor, configuration, session, match)
        return {"admin_chrome": chrome | still}
    campaign = _current_campaign(configuration)
    # One state for the menu and the pages' own links (``menu_link``), so the
    # ParishSoft download is read at most once per request, shared with the
    # access gate's reason check (``greyed_page``).
    state = menu_state(campaign, configuration, request_downloaded(request))
    items = _navigation_items(
        actor, admin, campaign, configuration, state.parishsoft_data
    )
    # Presentation only: reuse the instant the owning view read inside its own
    # read snapshot (never an earlier one from before a lock wait).
    now = getattr(request, "_stewardship_display_now", None) or database_now()
    counts = _background_counts(actor, now)
    parish = getattr(configuration.active_configuration, "parish", None)
    critical, critical_ids, delivery_unknown, critical_ended = (
        alert_counts(now - CRITICAL_WINDOW, limit=ACKNOWLEDGE_LIMIT)
        if admin
        else ({}, [], None, {})
    )
    critical_groups = critical_summary(critical, critical_ended)
    go_live = _go_live(campaign)
    # The pause banner's detail, in either mode: a Testing pause (#531) holds
    # Testing email the way a Production pause holds live email.
    delivery_pause = None
    if admin and campaign:
        from .actor_names import actor_names
        from .delivery_control_commands import read_inventory, shown_inventory

        if campaign.delivery_paused:
            delivery_pause = {
                "inventory": shown_inventory(*read_inventory(campaign.pk)),
                "reason": campaign.pause_reason,
                "since": campaign.paused_at,
                # By name, linked to the user's Timeline (#2259).
                "actor": actor_names([campaign.pause_actor_id]).get(
                    str(campaign.pause_actor_id)
                ),
                "url": reverse("admin:delivery_control"),
            }
    # A view may place the page more precisely than its route can (#196).
    match = getattr(request, "resolver_match", None)
    placed = admin_navigation.placement(request)
    sections, breadcrumbs = admin_navigation.build(match, items, placed)
    if configuration.restore_review_required:
        # Staff's or a Ministry leader's notice during a review: the help
        # centre is closed then, so the trail leaves out Help (#3196).
        help_centre = reverse("admin:help")
        breadcrumbs = [crumb for crumb in breadcrumbs if crumb["url"] != help_centre]
    # Staff and Ministry leaders land on My review work, not Home (#1690):
    # its menu entry (Review work's first, or the top entry when the viewer
    # has no Review work group; ``_home_in_review`` below), the trail's root
    # and a "Return to" Home name it so, as the page's heading does
    # (ui-conventions "One name").
    home_label = review_work.home_label(actor)
    if breadcrumbs and breadcrumbs[0]["label"] == admin_navigation.PAGES["index"].label:
        breadcrumbs[0]["label"] = home_label
    back = admin_navigation.back(match, placed, items)
    if back and back["label"] == admin_navigation.PAGES["index"].label:
        back = back | {"label": home_label}
    # The open counts leave their counts by stage on the request too.
    open_counts = _open_counts(request, actor, items, campaign, configuration.mode)
    attach_counts(
        sections, open_counts, getattr(request, "_stewardship_open_stages", {})
    )
    home_current = bool(breadcrumbs) and len(breadcrumbs) == 1
    home_in_review = review_work.lands_here(actor) and _home_in_review(
        sections, home_label, home_current
    )
    return {
        "admin_chrome": {
            **still,
            "admin": admin,
            "parish_name": parish.name if parish else None,
            "home_url": reverse("admin:index"),
            "home_label": home_label,
            "home_current": home_current,
            # My review work is Review work's first entry, not a top Home.
            "home_in_review": home_in_review,
            "sections": sections,
            "breadcrumbs": breadcrumbs,
            # The viewer's menu entries by page and the reason-check state,
            # for in-page links greyed as the menu greys them (``menu_link``).
            "entries": {item.name: item for item in items},
            "menu_state": state,
            # A multi-step flow's step indicator, and where "Return to" goes.
            "flow_steps": admin_navigation.steps(placed),
            # The Campaign setup stepper on its own pages (#142).
            "campaign_wizard": _campaign_wizard(
                request, match, campaign, configuration, admin=admin, go_live=go_live
            ),
            "back": back,
            "testing": configuration.mode == "testing",
            "testing_recipient": configuration.testing_recipient if admin else None,
            "debug_in_production": _debug_in_production(configuration),
            "restored": configuration.restore_review_required,
            "paused": bool(campaign and campaign.delivery_paused),
            # The current campaign's end, already read with the campaign: a
            # review worklist marks an item submitted at or after it Late
            # (#2294; only Open form can submit then).
            "campaign_ends_at": campaign.active_configuration.ends_at
            if campaign
            else None,
            "delivery_pause": delivery_pause,
            "go_live": go_live,
            # What the going-live notice says (#4019), read only meanwhile.
            "go_live_step": go_live_banner.current(
                campaign, now, configuration.active_configuration_id, admin=admin
            )
            if go_live
            else None,
            # A key change in progress holds every later settings change.
            "key_changes": _key_changes() if admin else [],
            # The Family portal maintenance switch (family_maintenance.py).
            # Every Admin role sees this: chairs field the Families' calls.
            "family_closed": family_maintenance.current_state().closed,
            "family_portal_url": reverse("admin:family_portal"),
            "critical_count": sum(critical.values()),
            "critical_events": critical_groups,
            # Every listed group links its own System health tile, so the
            # banner leaves out its general System health link (#2678).
            # Unset (False) keeps that link: the notice never has no route.
            "critical_tiled": critical_all_tiled(critical_groups),
            # Every listed problem has ended (#633): the banner says so
            # instead of reading as an outage still going on.
            "critical_all_ended": bool(critical)
            and critical.keys() <= critical_ended.keys(),
            # The exact rows Acknowledge may record, signed (critical_events).
            "critical_shown": critical_sign(critical_ids) if critical_ids else "",
            # More pending than one form signs: the rest stay after Acknowledge.
            "critical_limit": ACKNOWLEDGE_LIMIT,
            # The banner's System logs link filters from this day onward, a
            # day in the browser's zone (#558). One UTC day earlier than the
            # window's start, so that local day starts before the window in
            # every zone (offsets reach at most 14 hours either way).
            "critical_since_day": (now - CRITICAL_WINDOW - timedelta(days=1))
            .date()
            .isoformat(),
            "background": counts,
            "find_family": _find_family(actor, items, campaign),
            # Emails that may not have arrived: the operating mode's count,
            # which the warning shows and links, and the other mode's,
            # linked on its own (#1576); None for a viewer who is not an
            # Administrator.
            "delivery_unknown": None
            if delivery_unknown is None
            else mode_split(delivery_unknown, configuration.mode),
            # Presence has its own passive endpoint. Do not repeat its current
            # epoch/population/session reads on every ordinary Admin page.
            "presence_count": None,
            # The person's name and role at the sidebar's foot (#2663).
            "account": _account(actor),
            # Help, beside the account in the sidebar's foot (#2614). None
            # during a restore review: the help centre is closed then.
            **(
                {"help_url": None, "help_current": None}
                if configuration.restore_review_required
                else help_entry(actor, match)
            ),
            # The page's own Help control: its topic's address (#3196). An
            # Administrator's during a restore review is _review_chrome's.
            "page_help": page_help(
                actor,
                match,
                "maintenance" if configuration.restore_review_required else None,
            ),
            "server_now": now,
            "absolute_deadline": session.expires_at,
            "idle_deadline": min(
                session.expires_at, session.last_activity_at + ADMIN_IDLE
            ),
        }
    }


def _go_live(campaign):
    """Whether going live holds ``campaign`` (its go-live gate)."""
    return bool(
        campaign
        and CampaignCredentialState.objects.filter(
            campaign=campaign, go_live_gate=True
        ).exists()
    )


def _campaign_wizard(request, match, campaign, configuration, *, admin, go_live):
    """The Campaign setup stepper for this page, or None (``campaign_wizard``).

    An error page never shows it: a view may fail its access recheck after
    the route resolved, and the refusal must not look like a step. Before
    any campaign exists, Create the campaign draws step 1 (#1404 PR 3).
    """
    if getattr(request, ERROR_PAGE_ATTRIBUTE, False):
        return None
    if campaign is None:
        return campaign_wizard.for_creation(match, configuration.mode, admin=admin)
    if not campaign_wizard.shown(
        campaign, configuration.mode, admin=admin, go_live=go_live
    ):
        return None
    placed = admin_navigation.placement(request)
    return campaign_wizard.for_request(
        match, campaign, configuration, parent=placed and placed.parent
    )


def _key_changes():
    """Each integration whose key change holds the settings queue (#456 M4).

    Shown only to Administrators, who are the ones saving settings: a change
    saved now waits behind the key's selection, and does not apply if the
    new key is accepted (``integration_credentials.changes_in_progress``).
    """
    from .integration_credentials import changes_in_progress
    from .integration_forms import LABELS

    return [
        {
            "label": LABELS[target],
            "url": reverse("admin:integration_settings", args=[target]),
        }
        for target in changes_in_progress()
    ]


def parishsoft_downloaded():
    """Whether a ParishSoft download has been promoted to the current corpus.

    One small singleton-row read. Pages that list ParishSoft data have
    nothing to show until it is true (#1242).
    """
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    return SourceCurrent.objects.filter(snapshot__isnull=False).exists()


def request_downloaded(request):
    """``parishsoft_downloaded``, read at most once for ``request``, lazily.

    The access gate (``greyed_page``) and the chrome (``portal_chrome``)
    both check it on the same request; sharing one cached answer keeps that
    to a single query, and none when no entry's reason check asks.
    """
    found = getattr(request, "_stewardship_parishsoft_data", None)
    if found is None:
        found = functools.cache(parishsoft_downloaded)
        request._stewardship_parishsoft_data = found
    return found


def _home_in_review(sections, label, current):
    """Put My review work first in the viewer's Review work group, in place
    (ahead of Review one at a time, #2391).

    Staff and Ministry leaders land on My review work at ``/admin/``
    (#1690); the menu lists it as the first entry of Review work, beside
    the worklists it counts, rather than as a Home entry above the groups
    (admin-portal spec, "Menu groups"; R39 finding 4). On ``/admin/`` the
    entry and its group are current, so the group stays open. Returns
    whether the entry was placed: a viewer with no Review work group keeps
    the top entry instead.
    """
    review = next((s for s in sections if s["key"] == "review"), None)
    if review is None:
        return False
    # First, ahead of Review one at a time (the Administrator, #2391).
    review["items"].insert(
        0,
        {
            "name": "index",
            "url": reverse("admin:index"),
            "label": label,
            "reason": None,
            "current": "page" if current else None,
            "count": None,
        },
    )
    review["current"] = review["current"] or current
    return True


def help_entry(actor, match):
    """Help in the sidebar's foot: ``help_url`` and ``help_current``.

    Help is offered to everyone who reads any help topic; anyone else gets
    no address, so the shell draws no Help. ``help_current`` is "page" on
    the help centre and "true" on a topic below it, as the groups' entries
    are marked. Presentation only: the help pages make their own check.
    """
    from parishkit.stewardship.help.access import visible
    from parishkit.stewardship.help.topics import load_topics

    if not visible(actor, load_topics().values()):
        return {"help_url": None, "help_current": None}
    name = match.url_name if match and match.namespace == "admin" else None
    return {
        "help_url": reverse("admin:help"),
        "help_current": admin_navigation.entry_current("help", name),
    }


def menu_state(campaign, configuration, parishsoft_data=None):
    """The menu's reason-check state: the one place that builds it.

    ``parishsoft_data`` says whether ParishSoft data has been downloaded:
    True or False when the caller already knows (unit tests), another
    state's callable to share its answer, or None to read it on first use
    only, once, so a menu with no entry that needs it (a Ministry
    leader's) runs no query for it.
    """
    if parishsoft_data is None:
        parishsoft_data = functools.cache(parishsoft_downloaded)
    elif not callable(parishsoft_data):
        parishsoft_data = functools.partial(bool, parishsoft_data)
    return admin_navigation.MenuState(
        campaign,
        configuration.mode,
        parishsoft_data,
        functools.partial(close_failed, campaign, configuration.mode),
    )


def close_failed(campaign, mode):
    """The failed task that should have closed ``campaign``, or None (#4074).

    Read only for a live campaign past its end that isn't marked closed, which is
    rare and brief unless that task failed, and once for each campaign row a
    request loads: every menu state built from that row shares the answer.
    """
    if (
        campaign is None
        or mode != "production"
        or campaign.state not in {"scheduled", "active"}
        or campaign.active_configuration.ends_at > timezone.now()
    ):
        return None
    if not hasattr(campaign, "_stewardship_close_failed"):
        from parishkit.stewardship.campaigns.boundary_retry import failed_close

        campaign._stewardship_close_failed = failed_close(campaign.pk)
    return campaign._stewardship_close_failed


def _navigation_items(actor, admin, campaign, configuration, parishsoft_data=None):
    """The menu entries the actor may open: ``MenuItem`` rows in menu order.

    Each entry uses the same capability the page itself checks, so the menu
    and the pages cannot disagree; the menu is still not the security
    boundary. Only the role hides an entry: one the mode or the campaign's
    state does not allow right now has no URL and carries its reason (the
    admin-portal spec's stable menu shape). Campaign entries follow the
    current campaign. ``admin`` is the caller's CONFIGURE decision, reused.
    ``parishsoft_data`` is passed on to ``menu_state``. An entry the viewer
    knows by another name (a Ministry leader's Review in bulk, #2393) is
    named so here, and the trail and "Return to" follow it.
    """

    def may_open(entry):
        """The entry's own capability; a Ministry leader's Ministries count."""
        if entry.capability is Capability.CONFIGURE:
            return admin
        return allows(actor, entry.capability) or (
            entry.scoped
            and any(
                allows(actor, entry.capability, ministry_id=duid)
                for duid in actor.ministries
            )
        )

    state = menu_state(campaign, configuration, parishsoft_data)
    return admin_navigation.menu(state, may_open, admin_navigation.viewer_labels(actor))


def greyed_page(request, store):
    """The reason page for a menu page its menu greys out right now, or None.

    Opening a greyed-out entry's page directly (a bookmark, an old tab, a
    typed address) shows the menu's own reason and a way forward rather
    than whatever the page's refusal happens to say (ui-conventions,
    "Unavailable menu pages", #1128). It runs from the access gate before the
    view, for a GET or HEAD of a menu page only. POSTs keep their pages' own
    in-place refusals.

    Only a signed-in viewer whose role may open the entry gets the page. The
    session is checked read-only, as the not-found page does: it renews no
    idle time and rotates nothing. Anyone else (signed out, a session the
    owning view would rotate or refuse, a role the entry is hidden from)
    gets None, so the view runs and makes its own decision as before; a
    command session's cookie in a browser is left to the view before any
    session check, so its misuse is refused and recorded once. This
    grants nothing and shows only the menu's own words. An entry available
    now costs one query (the configuration and campaign) and no session check.
    """
    from .automation_sessions import MARKER
    from .sessions import authenticated_admin

    match = getattr(request, "resolver_match", None)
    if (
        request.method not in {"GET", "HEAD"}
        or match is None
        or match.namespace != admin_navigation.NAMESPACE
        or match.url_name not in admin_navigation.MENU_NAMES
    ):
        return None
    configuration = SystemConfiguration.objects.select_related(
        "current_campaign__active_configuration"
    ).first()
    if configuration is None:
        return None
    campaign = _current_campaign(configuration)
    state = menu_state(campaign, configuration, request_downloaded(request))
    if admin_navigation.MENU_REASONS[match.url_name](state) is None:
        return None
    # A command session's cookie used in a browser is refused (and its
    # sessions revoked) by the view's own check; refusing it here too would
    # record that refusal twice.
    session = getattr(request, "session", None)
    if session is None or session.get(MARKER) is not None:
        return None
    try:
        actor = authenticated_admin(request, store=store, read_only=True)
    except PermissionError:
        return None
    if not isinstance(actor, Principal) or not actor.roles:
        return None
    admin = allows(actor, Capability.CONFIGURE)
    # The reason check above may have read the download already; share it.
    items = _navigation_items(
        actor, admin, campaign, configuration, state.parishsoft_data
    )
    greyed = admin_navigation.failed_close_link(
        admin_navigation.greyed_entry(match.url_name, items), state
    )
    if greyed is None:
        # Hidden by role: the view authenticates and refuses on its own, so
        # leave the request as it would have found it.
        for name in ("principal", "portal_session"):
            request.__dict__.pop(name, None)
        return None
    # Opening a greyed-out page is no refusal of input (#1403).
    return mark_not_input(unavailable_response(greyed.refusal()))


def page_unavailable(actor, name):
    """The greyed reason page for non-menu page ``name`` now, or None.

    For a page in ``admin_navigation.PAGE_REASONS``, called by its view
    after its own access check: when the page's reason applies, the answer
    is the shared 409 reason page (#1128) with the menu's words and a link
    to the page that changes it, if the viewer's menu offers it (#1242).
    """
    configuration = SystemConfiguration.objects.select_related(
        "current_campaign__active_configuration"
    ).first()
    if configuration is None:
        return None
    campaign = _current_campaign(configuration)
    state = menu_state(campaign, configuration)
    reason = admin_navigation.PAGE_REASONS[name](state)
    if reason is None:
        return None
    admin = allows(actor, Capability.CONFIGURE)
    items = _navigation_items(
        actor, admin, campaign, configuration, state.parishsoft_data
    )
    greyed = admin_navigation.greyed_page(name, reason, items)
    return mark_not_input(unavailable_response(greyed.refusal()))


def first_entry_url(actor, section):
    """The first entry of menu group ``section`` the actor may open now, or None.

    A group's root URL opens this (admin-portal spec, "Menu groups"): the
    same menu the sidebar shows, so the root never offers a page the sidebar
    greys out or hides.
    """
    configuration = SystemConfiguration.objects.select_related(
        "current_campaign__active_configuration"
    ).first()
    if configuration is None:
        return None
    campaign = _current_campaign(configuration)
    admin = allows(actor, Capability.CONFIGURE)
    items = _navigation_items(actor, admin, campaign, configuration)
    return next(
        (item.url for item in items if item.section == section and item.url), None
    )


def _find_family(actor, items, campaign):
    """The header's Find a Family box (#561), or None when the viewer gets none.

    Only a viewer whose menu offers the directory now (Administrators
    and Staff, with a current campaign) gets the box, and only if they may
    also open the Timeline its results link to. It reuses the menu's
    decision, so it costs the header no query. The search route rechecks
    both on every request; this only decides whether to show the box.
    """
    directory = any(item.url for item in items if item.name == "family_directory")
    if not directory or not allows(actor, Capability.CAMPAIGN_REPORT):
        return None
    return {"url": reverse("admin:find_family")}


# Menu entries that show how many open items their queue holds (#585,
# #1590; Limitations since R39 finding 10; Pledges since #2125).
COUNTED = frozenset(
    {
        "census_changes",
        "information_queue",
        "ministry_report",
        "limitations_report",
        "pledges_to_enter",
    }
)
# The stages each counted entry's number adds up, as its badge ("To
# review: 10") and Home's card ("To review" over a large 10, #3418) name
# them: "open" is not a stage (#2331). Census
# changes counts To review and Conflict (``census_changes.OPEN_STAGES``),
# named by its page's own first Stage choice (``OPEN_CHOICE_LABEL``) so the
# two cannot drift; every other entry counts its worklist's default.
DEFAULT_COUNT_WORDS = Stage.TO_REVIEW.label


def count_words(name):
    """The stages entry ``name``'s count adds up, in the shared stage words."""
    # Imported here, as _open_counts does, to keep the reports package out
    # of this module's import time.
    from parishkit.stewardship.reports import census_changes

    if name == "census_changes":
        return census_changes.OPEN_CHOICE_LABEL
    return DEFAULT_COUNT_WORDS


# The count of Ministry requests' To enter by hand Stage, by this key: Home's
# Next steps show it (home_steps), the menu never does, since Ministry
# requests' menu count is its own (R39 finding 2).
ENTRY_COUNT = "ministry_entry"
# Campaign states in which that count is read: past go-live (active, closed
# or archived). A draft or a scheduled campaign has no resolved live request
# to enter yet, so its Home pays nothing for it.
ROSTER_STATES = frozenset({"active", "closed", "archived"})
# Not yet read in this request: a view that has already read the To enter by
# hand count leaves it on ``request._stewardship_entry_count`` (None when the
# read answers no number), so the chrome's statement skips that selection.
UNREAD = object()
# Every count in one statement, each only when asked for (NULL otherwise).
# Census changes reads its rows grouped by the columns its status depends on
# (census_changes.OPEN_GROUPS); Python then places the groups
# (census_changes.group_stages) and counts those at To review or Conflict
# (census_changes.OPEN_STAGES), so the stage rules live in one place.
# ``{census}`` is that query (and ``{information}`` and ``{limitations}``
# theirs, below), filled in when the statement runs, since the report
# modules are imported lazily.
# Additional information reads its current requests grouped by the state
# its stage depends on (information_worklist.OPEN_GROUPS, #1685, #2101);
# Python places the groups (information_worklist.group_stages) and the menu
# counts the To review stage, the worklist's default. Ministry requests
# (the follow-up queue, #1133) runs the page's own selection with its
# default filters (Stage To review: the open states; the stream has no
# Conflict stage yet) and no rows, and takes its total, so the
# count applies every filter the page
# does: the Ministry module, a promoted and uncompacted source, the
# campaign's Ministries (plus removed ones with a current request), the
# viewer's scope and the latest revision. The selection derives that scope
# in SQL from the signed-in actor (stewardship_ministry_followup_v4, #389
# L3), as the page does, and the page's cross-check against Python's view of
# the same actor applies here too, so the count never exceeds what the queue
# shows. When the page would say the Ministry follow-up is turned off or
# unavailable, or the viewer has no Ministry in scope, the count is NULL and
# no number shows.
# Ministry requests' To enter by hand Stage (ENTRY_COUNT, which replaced
# Roster changes to enter's count, #1660) runs the selection its roster
# rows come from (ministry_worklist.read_rows for Staff: resolved requests,
# every revision and every Member, all rows) and counts, in SQL, the rows
# that Stage lists: the eligibility (workflows.roster.eligible: an outcome
# in ROSTER_OUTCOMES that no ParishSoft resolution source settled, that is not
# set aside with an ignored New Member (#3307), and that no
# refresh check Confirmed, #1689) and no current Entered in ParishSoft mark
# (the newest tick row, as workflows.roster.roster_marks reads it).
# Counting here rather than through
# the page's Python keeps the chrome at one statement; a database test holds
# the count equal to the page's rows. Its Ministries get the same Python
# cross-check as Ministry requests' count.
# Limitations (R39 finding 10) runs its page's own selection with the page's
# default filters (limitation_worklist.OPEN_GROUPS: every answer, grouped
# by its decision and whether it is in force), which Python places
# (limitation_worklist.group_stages, pipeline.cannot_participate_placement),
# without the Members' answers where the campaign doesn't ask about
# Ministries (limitations.menu_filters, #3895);
# the menu counts the To review stage, the page's default. An unavailable
# report (no Family record or source) reads NULL and no number shows. The
# page also lists each Family's Cannot contribute financially answer at its
# Pledges stage (R39 finding 11), for a viewer Pledges admits, so To review
# adds those at To review (``contributions``), read through Pledges' own
# stage selection (stewardship_pledge_stages_v2, which places a pledge from
# its latest refresh check, so a Conflict or Confirmed one is not To
# review) and the response's cannot_give flag.
# Each stream's placed stages are kept beside the menu's counts (each
# entry's ``stages``), and My review work's cards show them, so a card and
# its menu entry are one read (#2101).
# Pledges (#2125) counts the pledges its default To review stage lists,
# through the same stage selection (stewardship_pledge_stages_v2). The page
# lists the Financial stewardship selection's rows (every Family whose
# current live response answers the financial section: the selection's
# own set), so the count is that selection's To review total. When the
# page would say Pledges are unavailable (stewardship_financial_report_v2:
# the campaign's source snapshot, the current one or an archived
# campaign's own, is not promoted and uncompacted) the count is NULL and no
# number shows; a campaign without Financial stewardship has no Pledges
# link, so it is never asked for. A current campaign's snapshot is the
# current pointer's, which only ever names a promoted snapshot that
# compaction never takes (compaction excludes the current one), so for it
# the test is whether ParishSoft has been downloaded: the request's one
# shared read (request_downloaded, passed as %(downloaded)s), which the
# access gate and the menu's reasons already use (#1242), never a second
# read of stewardship_source_current here. My review work's Pledges To
# review card shows this same count (#2101).
# Both Pledges' count and Limitations' Cannot contribute part come from
# one read of stewardship_pledge_stages_v2 (the pl LATERAL), since the
# stage selection is the costliest part of the statement and runs on
# every Admin page.
# The statement's columns, by name and in order (each aliased in the SQL).
# Read the row through these names, never by position: a caller that adds
# columns (My review work's counts, #1727, cross-joined after these) takes
# its own from len(MENU_COLUMNS) on.
MENU_COLUMNS = (
    "information",
    "ministry",
    "ministries",
    "census_groups",
    "roster",
    "roster_ministries",
    "limitations",
    "pledges",
    "contributions",
)
OPEN_COUNTS = """
SELECT
    CASE WHEN %(information)s THEN ({information}) END AS information,
    f.total AS ministry,
    f.ministries AS ministries,
    CASE WHEN %(census)s THEN ({census}) END AS census_groups,
    t.total AS roster,
    t.ministries AS roster_ministries,
    CASE WHEN %(limitations)s THEN ({limitations}) END AS limitations,
    CASE WHEN %(pledges)s AND EXISTS (
        SELECT 1 FROM stewardship_campaign c
        LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
        LEFT JOIN stewardship_source_snapshot x ON x.id=k.source_snapshot_id
        WHERE c.id=%(campaign)s AND CASE WHEN c.state='archived'
            THEN x.state='promoted' AND x.compacted_at IS NULL
            ELSE %(downloaded)s END)
    THEN pl.to_review END AS pledges,
    -- Limitations' To review adds the Cannot contribute financially answers
    -- at Pledges' To review: the one stage read (``pl``) counts them too.
    CASE WHEN %(limitations)s AND %(pledges)s THEN coalesce(pl.cannot_give, 0)
    ELSE 0 END AS contributions
FROM (SELECT NULL) one
LEFT JOIN LATERAL (
    SELECT count(*) AS to_review,
        count(*) FILTER (WHERE coalesce(
            ps.answers->'financial'->'cannot_give'='true'::jsonb, false))
            AS cannot_give
    FROM stewardship_pledge_stages_v2(
        %(campaign)s, %(answers_mode)s, %(answers_epoch)s::uuid, NULL::uuid) p
    LEFT JOIN stewardship_submission ps ON ps.id=p.submission_id
    WHERE %(pledges)s AND p.stage='to_review'
) pl ON true
LEFT JOIN LATERAL (
    SELECT CASE WHEN (v->>'authorized')::boolean THEN (v->>'total')::bigint END
            AS total,
        ARRAY(SELECT (m->>'duid')::bigint
            FROM jsonb_array_elements(coalesce(v->'ministries','[]'::jsonb)) m)
            AS ministries
    FROM stewardship_ministry_followup_v4(
        campaign_uuid => %(campaign)s, filters => %(filters)s::jsonb,
        actor_uuid => %(viewer)s, answers_mode => %(answers_mode)s,
        answers_epoch => %(answers_epoch)s::uuid, page_limit => 0) v
    WHERE %(ministry)s
) f ON true
LEFT JOIN LATERAL (
    SELECT CASE WHEN (v->>'authorized')::boolean THEN (
            SELECT count(*) FROM jsonb_array_elements(v->'rows') r
            WHERE r->>'state'='resolved'
              AND r->>'outcome'=ANY(%(roster_outcomes)s)
              AND NOT (r->>'source_resolved')::boolean
              AND NOT (r->>'set_aside')::boolean
              AND NOT EXISTS (SELECT 1 FROM stewardship_refresh_check k
                  WHERE k.request_id=(r->>'id')::uuid AND k.outcome='confirmed'
                    AND k.item_version=(r->>'version')::bigint)
              AND NOT coalesce((
                  SELECT e.entered FROM stewardship_ministry_roster_entry e
                  WHERE e.request_id=(r->>'id')::uuid
                  ORDER BY e.sequence DESC LIMIT 1), false))
        END AS total,
        ARRAY(SELECT (m->>'duid')::bigint
            FROM jsonb_array_elements(coalesce(v->'ministries','[]'::jsonb)) m)
            AS ministries
    FROM stewardship_ministry_followup_v4(
        campaign_uuid => %(campaign)s, filters => %(roster_filters)s::jsonb,
        actor_uuid => %(viewer)s, answers_mode => %(answers_mode)s,
        answers_epoch => %(answers_epoch)s::uuid) v
    WHERE %(roster)s
) t ON true
"""


def attach_counts(sections, counts, stages=None):
    """Give each menu entry its open count, in place, only while it is a link.

    Ministry requests also carries Home's To enter by hand count
    (``entry_count``, ``ENTRY_COUNT``), which the menu never shows (R39
    finding 2). ``stages`` are the same read's counts by stage, by entry
    name (``_open_counts``), which My review work's cards show (#2101):
    an entry gets its own, or None when they were not read. Test fixtures
    that draw the chrome call this too, so they attach the counts exactly
    as the chrome does.
    """
    stages = stages or {}
    for section in sections:
        for entry in section["items"]:
            entry["count"] = counts.get(entry["name"]) if entry["url"] else None
            entry["stages"] = stages.get(entry["name"]) if entry["url"] else None
            # What the count adds up, for its badge and Home's card (#2331).
            entry["count_words"] = count_words(entry["name"])
            if entry["name"] == "ministry_report":
                entry["entry_count"] = counts.get(ENTRY_COUNT) if entry["url"] else None


def _open_counts(request, actor, items, campaign, mode="production"):
    """Open item counts for the menu's queue entries, by entry name (#585).

    Only an entry the viewer's menu offers as a link right now gets a count,
    so a viewer without any counted queue (or with all of them greyed out)
    pays no query; otherwise one statement reads them all. The result is
    kept on the request, so another render of the chrome in the same
    request reuses it.
    A count is never cached longer: a stale number misleads in a work queue.

    ``mode`` is the site's. In Testing mode every count is of the current
    rehearsal's answers, the ones the pages list
    (``response_dashboard.counted_now``, #3151; one small epoch read, then
    only).

    A view that already read the To enter by hand count for this request
    (Data to fix in ParishSoft, #2113) leaves it on
    ``request._stewardship_entry_count``; the statement then skips the
    roster selection and the menu reuses that number, so a page load runs
    each follow-up selection once.

    The counts only decorate the menu, so they must never take an Admin page
    down: a database error in their statement (for example inside the
    follow-up selection) is logged and the menu renders without numbers,
    and an open view transaction stays usable because the statement runs
    in its own savepoint there.

    The same read's counts by stage, by entry name, are left on
    ``request._stewardship_open_stages`` for the menu's entries (each
    entry's ``stages``, ``attach_counts``), which My review work's cards
    show (#2101).

    Admin Home's Review work counts (#1690) ride on the same statement: the
    view names the parts it wants in ``request._stewardship_review_flags``
    (``review_work.read_flags``), and their placed counts are left on
    ``request._stewardship_review_counts`` for ``review_work.with_counts``,
    or every flagged stream as not read when the statement fails.
    """
    cached = getattr(request, "_stewardship_open_counts", None)
    if cached is not None:
        return cached
    # Whether the menu offers Pledges also says whether the Limitations
    # count includes its Cannot contribute answers.
    offered = {item.name for item in items if item.url and item.name in COUNTED}
    review = getattr(request, "_stewardship_review_flags", None) or {}
    if not any(review.values()):
        review = None
    known = getattr(request, "_stewardship_entry_count", UNREAD)
    counts, stages = {}, {}
    if offered & COUNTED or review:
        # Inside a view's transaction the statement gets a savepoint, so a
        # failure rolls back only the count. Outside one (autocommit), the
        # statement is its own transaction and a failure leaves nothing
        # behind, so the savepoint's two extra statements are skipped.
        isolate = (
            transaction.atomic if connection.in_atomic_block else contextlib.nullcontext
        )
        try:
            with isolate():
                counts, stages, reviewed = _read_open_counts(
                    offered,
                    actor,
                    campaign,
                    review,
                    roster=known is UNREAD,
                    downloaded=request_downloaded(request),
                    mode=mode,
                )
        except DatabaseError as error:
            _record_open_counts_failure(error)
            reviewed = review and review_work.unread(review)
        if review:
            request._stewardship_review_counts = reviewed
    if known is not UNREAD and known is not None and "ministry_report" in offered:
        counts[ENTRY_COUNT] = known
        # My review work's To enter by hand card shows the same number.
        stages["ministry_report"] = (
            {Stage.TO_REVIEW.value: None}
            | stages.get("ministry_report", {})
            | {Stage.TO_ENTER_BY_HAND.value: known}
        )
    request._stewardship_open_counts = counts
    request._stewardship_open_stages = stages
    return counts


def _read_open_counts(
    offered,
    actor,
    campaign,
    review=None,
    *,
    followup=True,
    roster=True,
    downloaded=None,
    mode="production",
):
    """Run ``OPEN_COUNTS`` for the ``offered`` entries; see ``_open_counts``.

    ``followup`` and ``roster`` switch off Ministry requests' To review
    selection and its To enter by hand selection even when Ministry
    requests is offered: each runs the follow-up function, so a caller that
    needs only one of the two pays only for that one.

    With ``review`` (``review_work.read_flags``), Admin Home's
    ``review_work.COUNTS`` runs in the same statement, cross-joined to the
    menu's one row. Returns ``(counts, stages, review counts)``: the menu's
    counts, the same read's counts by stage of each counted entry, by entry
    name (see ``_open_counts``), and the review counts (None without
    ``review``).

    ``downloaded`` is the request's shared ParishSoft download check
    (``request_downloaded``), asked only when the Pledges count is read.
    ``mode`` is the site's, which chooses the answers counted.
    """
    from parishkit.stewardship.reports import (
        census_changes,
        information_worklist,
        limitation_worklist,
    )
    from parishkit.stewardship.reports.limitations import menu_filters
    from parishkit.stewardship.reports.ministry_followup import (
        FollowupQuery,
        in_scope,
        selection_filters,
    )
    from parishkit.stewardship.reports.response_dashboard import counted_now
    from parishkit.stewardship.responses.census_resolution import updates_on
    from parishkit.stewardship.workflows.roster import ROSTER_OUTCOMES, can_tick

    # The answers that count now (#3151); None for live ones, asked of the
    # database only in Testing mode.
    scope = counted_now(campaign.pk, mode) if mode == "testing" else None
    testing = scope is not None and scope.mode == "testing"

    # The menu offers Census changes only to those who may read it; checking
    # the page's own capability again keeps the count from ever reaching
    # anyone else, whatever the caller passes.
    census = "census_changes" in offered and allows(actor, Capability.VIEW_CENSUS)
    # Likewise the To enter by hand count, which only Administrators and
    # Staff see (can_tick), and only past go-live (ROSTER_STATES) or while a
    # rehearsal's requests are reviewed.
    asked = roster
    roster = (
        roster
        and "ministry_report" in offered
        and can_tick(actor)
        and (testing or getattr(campaign, "state", None) in ROSTER_STATES)
    )
    # Pledges' own admission (FINANCIAL_DETAIL), checked again, for its own
    # count and Limitations' Cannot contribute part.
    pledges = "pledges_to_enter" in offered and allows(
        actor, Capability.FINANCIAL_DETAIL
    )
    sql = (
        OPEN_COUNTS.replace("{census}", census_changes.OPEN_GROUPS)
        .replace("{information}", information_worklist.OPEN_GROUPS)
        .replace("{limitations}", limitation_worklist.OPEN_GROUPS)
    )
    if review:
        # Both statements are one row; their shared parameters (campaign,
        # viewer, roster_filters) carry the same values.
        sql = (
            f"SELECT * FROM ({sql}) menu CROSS JOIN ({review_work.statement()}) review"
        )
    with connection.cursor() as cursor:
        cursor.execute(
            sql,
            census_changes.answers_parameters(scope)
            | {
                "census": census,
                "information": "information_queue" in offered,
                "ministry": followup and "ministry_report" in offered,
                "roster": roster,
                # The page admits CAMPAIGN_REPORT; checked again here, as
                # for Census changes.
                "limitations": "limitations_report" in offered
                and allows(actor, Capability.CAMPAIGN_REPORT),
                "limitation_filters": json.dumps(menu_filters(campaign)),
                "pledges": pledges,
                "downloaded": bool(pledges and downloaded and downloaded()),
                "campaign": campaign.pk,
                "filters": selection_filters(FollowupQuery()),
                # The roster rows' own selection (read_rows for Staff).
                "roster_filters": selection_filters(
                    FollowupQuery(state="resolved", history="all"), every_member=True
                ),
                "roster_outcomes": sorted(ROSTER_OUTCOMES),
                "viewer": actor.identity,
            }
            | review_work.parameters(review or {}),
        )
        values = cursor.fetchone()
    # The menu's columns by name (MENU_COLUMNS); My review work's own
    # (review_work.COUNTS, cross-joined after them) follow.
    row = dict(zip(MENU_COLUMNS, values[: len(MENU_COLUMNS)], strict=True))
    ministry, ministries = row["ministry"], row["ministries"]
    roster_count, roster_ministries = row["roster"], row["roster_ministries"]
    reviewed = (
        review_work.placed(review, values[len(MENU_COLUMNS) :]) if review else None
    )
    # A count naming a Ministry outside Python's view of the actor would be
    # refused by the page (in_scope), so it gets no count either.
    if ministry is not None and not in_scope(actor, True, ministries):
        ministry = None
    if roster_count is not None and not in_scope(actor, True, roster_ministries):
        roster_count = None
    # Before go-live no request has been resolved live, so the To enter by
    # hand count is not read and nothing is there (ROSTER_STATES). A caller
    # that switched the selection off (``roster``) supplies its own count.
    entry = roster_count
    if entry is None and asked and not roster and "ministry_report" in offered:
        entry = 0 if can_tick(actor) else None
    # Each counted entry's stream by stage: each stream's stored state
    # placed by the shared stage mapping, from the groups its statement
    # read (NULL, and so None, when the entry was not asked for or its
    # report is unavailable).
    stages = {
        "census_changes": _decoded(
            row["census_groups"],
            lambda groups: census_changes.group_stages(groups, updates_on=updates_on()),
        ),
        "information_queue": _decoded(
            row["information"], information_worklist.group_stages
        ),
        "limitations_report": _decoded(
            row["limitations"],
            lambda groups: limitation_worklist.group_stages(
                groups, row["contributions"]
            ),
        ),
    }
    if ministry is not None or entry is not None:
        stages["ministry_report"] = {
            Stage.TO_REVIEW.value: ministry,
            Stage.TO_ENTER_BY_HAND.value: entry,
        }
    # Pledges' To review card is the menu's Pledges count (#2125, #2101):
    # one read of the pledge stages. The cards for its other stages come
    # from review_work's own read; no number (NULL) means unavailable.
    if row["pledges"] is not None:
        stages["pledges_to_enter"] = {Stage.TO_REVIEW.value: row["pledges"]}
    stages = {name: found for name, found in stages.items() if found is not None}
    # The menu counts each stream's open stages: Census changes its To
    # review and Conflict for everyone who may read it (Administrator
    # decision, 2026-10-18), the others To review, each worklist's default.
    census = stages.get("census_changes")
    information = stages.get("information_queue")
    limitations = stages.get("limitations_report")
    # An entry not asked for, or a Ministry follow-up the page would show as
    # off or unavailable, reads NULL and gets no count.
    menu = {
        name: count
        for name, count in (
            ("census_changes", _open(census, census_changes.OPEN_STAGES)),
            ("information_queue", _open(information, (Stage.TO_REVIEW,))),
            ("ministry_report", ministry),
            (ENTRY_COUNT, roster_count),
            ("limitations_report", _open(limitations, (Stage.TO_REVIEW,))),
            ("pledges_to_enter", row["pledges"]),
        )
        if count is not None
    }
    return menu, stages, reviewed


def _decoded(value, group_stages):
    """A JSON groups column (text or decoded) placed by stage, or None for NULL.

    A stored state the stage mapping does not place is logged and reads as
    not read (None), so it never takes an Admin page down.
    """
    if value is None:
        return None
    try:
        return group_stages(json.loads(value) if isinstance(value, str) else value)
    except ValueError as error:
        _record_open_counts_failure(error)
        return None


def _open(stages, open_stages):
    """The menu's count of a stream: its ``open_stages``' total, or None unread."""
    if stages is None:
        return None
    return sum(stages.get(stage.value, 0) for stage in open_stages)


def roster_entry_count(actor, campaign, mode="production"):
    """Ministry requests' To enter by hand count (``ENTRY_COUNT``), or None.

    The same ``OPEN_COUNTS`` read the menu runs for Home's Next steps and My
    review work, asked for Ministry requests alone and for its roster
    selection only (the To review selection is not run), so Data to fix in
    ParishSoft (#2113) shows the number those cards show. ``mode`` chooses
    the answers counted, as it does for the menu (#3151). None when the
    actor may not enter roster changes, the campaign is neither past go-live
    nor in a Testing rehearsal, or the selection refuses (see
    ``_read_open_counts``).
    """
    counts = _read_open_counts(
        {"ministry_report"}, actor, campaign, followup=False, mode=mode
    )[0]
    return counts.get(ENTRY_COUNT)


def _record_open_counts_failure(error):
    """Log that the menu's open counts could not be read (#585).

    A WARNING process-log line naming only the failure's closed kind, under
    the reviewed ``report_shaping_failed`` event (a display-only step
    failed), as the other report pages log a failed display step. No
    durable System logs entry: the web login may write only its reviewed
    operational entries (#389 L2), and a failed count must never take the
    page down with it.
    """
    emit_failure(
        error,
        event=Event.REPORT_SHAPING_FAILED,
        level=logging.WARNING,
        name_class=True,
    )


def _current_campaign(configuration):
    """The current campaign with its active configuration, in at most one query.

    The menu's reason checks read the campaign's modules. The configuration
    an owning view or the branding helper lends the chrome may carry neither
    relation, and reading them lazily would take two queries, one more than
    before for Staff and Ministry leaders (the Administrator's menu read the
    modules already). Reuse the relations when both are cached.
    """
    if configuration.current_campaign_id is None:
        return None
    if SystemConfiguration._meta.get_field("current_campaign").is_cached(configuration):
        campaign = configuration.current_campaign
        if Campaign._meta.get_field("active_configuration").is_cached(campaign):
            return campaign
    return (
        Campaign.objects.select_related("active_configuration")
        .filter(pk=configuration.current_campaign_id)
        .first()
    )


def _debug_in_production(configuration):
    """Whether this process logs debug detail while the deployment is in Production.

    Debug logs can hold personal data, so they are for disposable pre-launch
    data only. Nothing refuses to start with the switch on; every Admin page
    warns instead, so whoever sees it can ask the operator to turn it off.
    Only this web process's own effective state is visible here, which the
    debug-off switch already turns off (``debug_switch``). The banner ends
    with it on purpose (ADM-13 PR 6c, #1207): reading every service's status
    record would add a query to every Admin page, and System health's
    problems (and Home's) already name each other service still logging in
    debug form.
    """
    return configuration.mode == "production" and debug_logging_enabled()


def _setup_pending():
    """Whether initial setup is incomplete; an unreadable marker counts as pending.

    The access gate already routes every other Admin page to the wizard until
    the completion marker exists. This only keeps the chrome from offering
    links that would bounce back to the wizard.
    """
    try:
        return not runtime().configured()
    except (ConfigError, LimiterUnavailable):
        return True


def _account(actor):
    """The signed-in person at the sidebar's foot (#2663): name, initial, role.

    The name is their Users-page Name as "Last, First MI.", else their
    address (``actor_names.account_name``, the Administrator's decision of
    2026-12-05 on #2678), and ``initial`` its first character for the
    avatar; the role is the highest one they hold now, from the principal,
    with no read. One query per page by primary key (the account and its
    user row's Name as a subquery), inside the pages' query budgets; a
    page's own actor reads by id set stay its own. None when the portal no
    longer has the account (the sidebar then shows Sign out alone).
    """
    from django.db.models import OuterRef

    from .actor_names import account_name, initial, user_annotations
    from .policy_models import PortalUser
    from .user_rows import role_labels

    # A slice, not first(): one row by its key needs no ORDER BY.
    rows = list(
        PortalUser.objects.filter(pk=actor.identity)
        .annotate(**user_annotations(OuterRef("email")))
        .values_list("email", "actor_user_name")[:1]
    )
    if not rows:
        return None
    name = account_name(rows[0][1], rows[0][0])
    roles = role_labels(actor.roles)
    return {"name": name, "initial": initial(name), "role": roles[0] if roles else ""}


def _background_counts(actor, now):
    """Nonterminal task counts for the header, when the actor may see them."""
    if not allows(actor, Capability.BACKGROUND_WORK):
        return None
    return TaskRun.objects.filter(state__in=NONTERMINAL_STATES).aggregate(
        total=Count("id"),
        running=Count("id", filter=Q(state="running", lease_expires_at__gt=now)),
    )


def _review_chrome(request, actor, configuration, session):
    """Offer an Administrator only the Restore review until the release (#3961).

    The access gate then sends every other Admin page back to the review and
    refuses every POST but the review's own, so the frame draws no control
    that would only end there: the menu's one entry is Restore review (the
    parish's name leads there too), and Find a Family, the counts and their
    30-second polls, and every notice's link or button are left out. The
    critical problems notice is left out whole; its unacknowledged events
    are untouched, so it is back on the first page after the release. A
    standing state (Testing, a pause, a closed Family portal) keeps its
    plain words, as Staff read them. As before setup (``_setup_chrome``),
    ``admin`` is False: a presentation flag only, which grants or removes no
    authority. ``review_url`` is the step that ends the review, which the
    review's notice links; Staff and Ministry leaders, whose chrome is the
    ordinary one, get none.
    """
    match = getattr(request, "resolver_match", None)
    now = database_now()
    campaign = _current_campaign(configuration)
    parish = getattr(configuration.active_configuration, "parish", None)
    go_live = _go_live(campaign)
    review = reverse("admin:maintenance")
    label = _("Restore review")
    # Of any trail only its page stays, under the review: the review's help
    # topic, or the page whose POST the gate refused.
    _sections, trail = admin_navigation.build(
        match, [], admin_navigation.placement(request)
    )
    return {
        "admin": False,
        "restored": True,
        "review_url": f"{review}#restore-release",
        "parish_name": parish.name if parish else None,
        "home_url": review,
        "home_label": label,
        "home_current": bool(match and match.view_name == "admin:maintenance"),
        "sections": [],
        "breadcrumbs": [{"label": label, "url": review}, trail[-1]] if trail else [],
        "flow_steps": [],
        "back": {"label": label, "url": review},
        "testing": configuration.mode == "testing",
        "testing_recipient": None,
        "debug_in_production": _debug_in_production(configuration),
        "paused": bool(campaign and campaign.delivery_paused),
        "delivery_pause": None,
        "go_live": go_live,
        "go_live_step": go_live_banner.current(
            campaign, now, configuration.active_configuration_id, admin=False
        )
        if go_live
        else None,
        "key_changes": [],
        "family_closed": family_maintenance.current_state().closed,
        "critical_count": 0,
        "critical_events": [],
        "critical_shown": "",
        "critical_limit": ACKNOWLEDGE_LIMIT,
        "critical_since_day": None,
        "background": None,
        "find_family": None,
        "delivery_unknown": None,
        "presence_count": None,
        "account": _account(actor),
        "help_url": None,
        "help_current": None,
        # The review's own topic, the one the gate lets be read (#3196).
        "page_help": page_help(actor, match, "maintenance"),
        "server_now": now,
        "absolute_deadline": session.expires_at,
        "idle_deadline": min(session.expires_at, session.last_activity_at + ADMIN_IDLE),
    }


def _setup_chrome(actor, configuration, session, match=None):
    """Offer only the setup wizard until initial setup completes.

    The background-work indicator stays: its read-only pages remain open
    during setup so an Administrator can watch the setup's own data load.
    Other operational indicators (delivery and presence counts, critical
    alerts, the mode-configuration link) point at pages that are unavailable
    before setup, so ``admin`` is False here: it is a presentation flag only
    and grants or removes no authority. Help in the sidebar's foot stays
    absent, since the help centre is closed until setup completes, but a
    wizard page's own Help control opens its section of the setup topic
    (``page_help`` for ``match``; #3196), the one topic the access gate
    lets an Administrator read during setup (``help.control.DURING``).
    """
    now = database_now()
    # The attempt this sign-in owns (collecting, loading or finishing), which
    # makes Sign out ask before it cancels the setup (#2272).
    from .setup_models import SetupAttempt
    from .setup_staging import EXPIRABLE

    owned = (
        SetupAttempt.objects.filter(
            session_id=session.pk, owner_id=actor.identity, state__in=EXPIRABLE
        )
        .values_list("pk", flat=True)
        .first()
    )
    return {
        "admin": False,
        "setup_pending": True,
        "setup_attempt": owned,
        "parish_name": None,
        "setup_url": reverse("admin:setup"),
        "sections": [],
        "breadcrumbs": [],
        "flow_steps": [],
        "back": None,
        "testing": configuration.mode == "testing",
        "testing_recipient": None,
        "debug_in_production": _debug_in_production(configuration),
        "restored": configuration.restore_review_required,
        "paused": False,
        "delivery_pause": None,
        "go_live": False,
        "key_changes": [],
        "critical_count": 0,
        "critical_events": [],
        "critical_shown": "",
        "critical_limit": ACKNOWLEDGE_LIMIT,
        "critical_since_day": None,
        "background": _background_counts(actor, now),
        "delivery_unknown": None,
        "presence_count": None,
        "account": _account(actor),
        # The page's own Help control: its section of the setup topic.
        "page_help": page_help(actor, match, "setup"),
        "server_now": now,
        "absolute_deadline": session.expires_at,
        "idle_deadline": min(session.expires_at, session.last_activity_at + ADMIN_IDLE),
    }
