"""Declarative Admin portal navigation: menu groups, menu entries and breadcrumbs.

One registry describes every Admin page: which menu group it belongs to, its
parent page and its label. ``MENU`` lists the menu entries in order, each with
the capability its page checks and the reason it is unavailable right now. The
sidebar and the breadcrumb trail are both built from them, so the two cannot
drift, and templates never hand-write breadcrumbs.

The menu has a stable shape (admin-portal spec, "Stable menu shape"): only the
viewer's role hides an entry. An entry the role may open but that the mode or
the campaign's state does not allow right now stays in place, greyed out, with
its reason.

Everything here is presentation only. It grants no authority: each view still
checks its own capability, and ``portal_chrome`` applies the same capability
decisions the pages use. Building navigation reads only the campaign and mode
the chrome already loaded and reverses URLs from static route metadata and the
current request's resolved arguments. Its one database read is whether
ParishSoft data has been downloaded (``MenuState.parishsoft_data``), which
the caller supplies and which runs at most once, only when an entry's reason
check asks for it.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from typing import NamedTuple

from django.urls import NoReverseMatch, Resolver404, get_resolver, resolve, reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.admin_urls.slashless import TARGETS as SLASHLESS_TARGETS
from parishkit.stewardship.campaigns.configuration import REMINDER_WORKGROUP_NAME
from parishkit.stewardship.campaigns.family_pages import questions
from parishkit.stewardship.web.error_pages import ERROR_PAGE_ATTRIBUTE
from parishkit.stewardship.web.refusals import UserFacingUnavailable

from .content_tabs import tab_query
from .policy import Capability

NAMESPACE = "admin"


@dataclass(frozen=True)
class Section:
    """A menu group: a collapsible group in the sidebar and the second breadcrumb.

    ``segment`` is the first URL segment after ``/admin/`` of the group's
    pages (admin-portal spec, "URL scheme"); it is the key unless the group
    shares another group's segment. Review work keeps its pages under
    ``/admin/reports/``, where they were before the group was split from
    Reports and queries (R39 finding 4), so no address changes.
    """

    key: str
    label: str
    segment: str | None = None

    @property
    def path(self):
        """The group's URL segment: ``segment``, or the key itself."""
        return self.segment or self.key


@dataclass(frozen=True)
class Page:
    """One Admin page: its section, its parent page (URL name) and its label.

    ``linkable`` is False for a page a link cannot reliably reopen: one that
    only answers a POST (a review step), or one that reviews a single
    pending change and refuses once that change is confirmed (a staged
    image, a new campaign). Its crumb is shown for orientation but never
    linked, and "Return to" skips it, because a GET would fail.

    ``entry`` names the menu entry a page outside the menu only redirects to
    (a report root): it is linked only while the viewer's menu offers that
    entry, because the page checks the same capability (#457 L3).

    ``step_of`` names the menu entry of the guided page this page is one
    step of (the Go live page's Prepare step, #1585): it has that page's
    name, marks that entry current as the page itself, and its trail does
    not repeat the name.
    """

    section: str | None
    label: str
    parent: str | None = None
    linkable: bool = True
    entry: str | None = None
    step_of: str | None = None


@dataclass(frozen=True)
class Placement:
    """Where a view says the current request sits, beyond its static route.

    A view knows things its route does not: which email a test page sends,
    which report an export came from, which settings page a configuration
    change was confirmed on. ``parent`` replaces the registered parent,
    ``arguments`` supplies route arguments that ancestor links need,
    ``labels`` names ancestor pages more specifically (by URL name),
    ``queries`` adds a query string to an ancestor's link (by URL name; the
    view's own closed choice, such as the timeline's Testing mode, never the
    request's query), and ``flow``/``step`` select a step indicator from
    ``FLOWS``. Presentation only: it grants nothing, and every linked page
    rechecks its own access.
    """

    parent: str | None = None
    arguments: dict = field(default_factory=dict)
    labels: dict = field(default_factory=dict)
    queries: dict = field(default_factory=dict)
    flow: str | None = None
    step: str | None = None


# The menu groups, in the order a campaign runs: set it up, send it, review
# the responses and read the reports, then the parish data, users and system
# pages that change rarely. Home sits above them (admin-portal spec, "Menu
# groups"). Review work comes before Reports and queries, because reviewing
# is the daily work while a campaign runs (R39 finding 4).
SECTIONS = (
    Section("campaign", _("Campaign setup")),
    Section("mail", _("Mail and Family portal")),
    Section("review", _("Review work"), segment="reports"),
    Section("reports", _("Reports and queries")),
    Section("parish", _("Parish data")),
    Section("users", _("Users and access")),
    Section("system", _("System")),
)
SECTION_LABELS = {section.key: section.label for section in SECTIONS}
SECTION_PATHS = {section.key: section.path for section in SECTIONS}

# Every Admin HTML page, keyed by URL name. Menu entries are listed in MENU
# below; a page without a parent that is not a menu entry (a redirect, a
# digest) stands alone under its group (or, with no group, under Home). A
# view may override the last crumb's label with a ``breadcrumb_label``
# context variable, e.g. the name of the email being edited.
PAGES = {
    "index": Page(None, _("Home")),
    # Campaign
    "campaign_settings": Page("campaign", _("Campaign settings")),
    # Create the campaign (#142) is offered from Home only while there is no
    # campaign, so its trail runs from Home, outside the Campaign setup group;
    # once a campaign exists it refuses, so a change's status page names it
    # but never links it.
    "campaign_create": Page(None, _("Create the campaign"), "index", linkable=False),
    # Last year's starting file for it (#527), refused as Create the campaign is.
    "campaign_setup_upload": Page(
        None, _("Starting file from last year"), "campaign_create", linkable=False
    ),
    "content_catalog": Page("campaign", _("Pages and emails")),
    "content_edit": Page("campaign", _("Edit page or email"), "content_catalog"),
    "content_revision": Page("campaign", _("Content revision"), "content_catalog"),
    # Answers only the email tables' confirmation dialog, with a change's status.
    "content_delete": Page(
        "campaign",
        _("Delete email templates"),
        "content_catalog",
        linkable=False,
    ),
    # A new page of the parish's own, in the content editor (#1063).
    "content_page_add": Page("campaign", _("Add a page"), "content_catalog"),
    # Answers only the Family pages list's changes and their reviews (#1063).
    "content_page_order": Page(
        "campaign",
        _("Change the Family pages"),
        "content_catalog",
        linkable=False,
    ),
    # Retained content can belong to an earlier campaign, which the editing
    # catalog refuses, so its trail runs through Campaign settings instead.
    "content_history": Page("campaign", _("Content history"), "campaign_settings"),
    "content_history_revision": Page(
        "campaign", _("Saved versions"), "content_history"
    ),
    # A test page sends one email revision, so its trail runs through that
    # revision's editor; the view supplies the kind and slot the route lacks.
    "campaign_mail": Page("campaign", _("Preview and test email"), "content_revision"),
    "campaign_mail_families": Page(
        "campaign", _("Try this email as real Families"), "campaign_mail"
    ),
    "schedule_settings": Page("campaign", _("Dates and mail schedules")),
    # One schedule's page (#878): New, or Edit filled in from a saved one.
    "schedule_new": Page("campaign", _("New scheduled email"), "schedule_settings"),
    "schedule_edit": Page("campaign", _("Edit scheduled email"), "schedule_settings"),
    # Every send by date, read-only (#469), opened from the list.
    "schedule_calendar": Page("campaign", _("Campaign calendar"), "schedule_settings"),
    # Answers only the list's confirmation dialog, with a change's status.
    "schedule_delete": Page(
        "campaign",
        _("Delete scheduled emails"),
        "schedule_settings",
        linkable=False,
    ),
    "share_settings": Page("campaign", _("Share options")),
    "artwork_settings": Page("campaign", _("Campaign images")),
    # A POST-only re-render of Campaign images with the upload's error, so it
    # shares that page's name.
    "artwork_upload": Page("campaign", _("Campaign images"), "artwork_settings"),
    "reminder_workgroup": Page("campaign", _(REMINDER_WORKGROUP_NAME)),
    "go_live": Page("campaign", _("Go live")),
    "go_live_families": Page("campaign", _("Testing responses"), "go_live"),
    # The Go live page's Prepare and Confirm Production steps (#1585): the
    # same page as Check, so each has its name and marks its menu entry,
    # and its trail is the group, then Go live, never one crumb per step.
    "go_live_prepare": Page("campaign", _("Go live"), step_of="go_live"),
    "go_live_confirm": Page("campaign", _("Go live"), step_of="go_live"),
    # A menu entry of its own, available once Production is confirmed: the
    # Go live page's Activation step, whose Cancel go-live (formerly Withdraw
    # from Production) is a review dialog there (#1585 slice 5).
    "production_progress": Page("campaign", _("Production activation")),
    # What is left once the campaign has closed (#527): it reads and links.
    "finish_campaign": Page("campaign", _("Finish the campaign")),
    # Mail and Family portal
    "delivery_control": Page("mail", _("Pause and resume mail")),
    # Every email waiting to go out, with the launch or reminder send's
    # progress (#413, #1562): a sidebar entry of its own, beside Pause and
    # resume mail, so it is found without knowing where it is.
    "mail_queue": Page("mail", _("Mail queue")),
    # The permanent record of every send (#432), listed beside the live panel.
    "family_email_sends": Page("mail", _("Family email history")),
    "deliveries": Page("mail", _("Sent mail")),
    "delivery": Page("mail", _("Mail message"), "deliveries"),
    "delivery_refusals": Page("mail", _("Refused addresses"), "deliveries"),
    "delivery_refusal": Page("mail", _("Refused address"), "delivery_refusals"),
    "family_portal": Page("mail", _("Family portal availability")),
    # Report emails (#1786), after Sent mail in the menu: the campaign's
    # report emails, their sends and each send's saved copy.
    "report_emails": Page("mail", _("Report emails")),
    # Its editor (#1786, delivery plan item 6), returning to the list.
    "report_email_new": Page("mail", _("New report email"), "report_emails"),
    "report_email_edit": Page("mail", _("Edit report email"), "report_emails"),
    "presence": Page("mail", _("Families on the form now")),
    # Held emails a restore left undecided at release (#757). Not a menu
    # entry: it matters only after a restore, so Home links to it while any
    # hold is undecided.
    "held_emails": Page("mail", _("Held emails")),
    # Reports and queries. Every report is a menu entry of its own. The
    # reports root only redirects to the current campaign's report (or shows
    # that there is none), so it stands alone, outside the menu.
    "reports": Page("reports", _("Response dashboard"), entry="response_dashboard"),
    "campaign_comparison": Page("reports", _("Campaign comparison")),
    "financial_report": Page("reports", _("Financial stewardship")),
    # What Families answered to the parish's own questions (#1063).
    "question_answers": Page("reports", _("Answers to your questions")),
    # Review work: each stream's review worklist (review pipeline spec).
    # The review wizard (#2123): its start page, a menu entry, and its run
    # pages under it.
    "review_wizard": Page("review", _("Review one at a time")),
    "review_wizard_page": Page("review", _("Review one at a time"), "review_wizard"),
    "limitations_report": Page("review", _("Limitations")),
    "census_changes": Page("review", _("Census changes")),
    # Not a menu entry: Census changes links to it (#528, ADM-09; renamed
    # from Publish to ParishSoft by #1688).
    "update_parishsoft": Page("review", _("Update ParishSoft"), "census_changes"),
    "response_dashboard": Page("reports", _("Response dashboard")),
    "information_queue": Page("review", _("Additional information")),
    "information_item": Page("review", _("Information request"), "information_queue"),
    "report_export": Page("reports", _("Report export"), "reports"),
    # The daily and weekly reports emailed before report emails replaced
    # them (#1786), listed with their report on Report emails.
    # Their addresses stay under Reports, so links in emails already sent
    # still open; their trail leads to Report emails.
    "weekly_digest_snapshot": Page("mail", _("Weekly report"), "report_emails"),
    "weekly_digest_item": Page(
        "mail", _("Weekly report item"), "weekly_digest_snapshot"
    ),
    "daily_digest_snapshot": Page("mail", _("Daily report"), "report_emails"),
    # A report send's saved copy (#1786), named by its subject, listed with
    # its report on Report emails.
    "report_email_send": Page("mail", _("Report email"), "report_emails"),
    # One request a send listed (#1946), under its saved copy, which the
    # view names by its report and date in the trail.
    "report_email_send_item": Page("mail", _("Saved request"), "report_email_send"),
    # Ministry requests is the follow-up queue (#1133); Ministry follow-up,
    # once a page of its own, was merged into it.
    "ministry_report": Page("review", _("Ministry requests")),
    "ministry_followup_item": Page("review", _("Follow-up request"), "ministry_report"),
    # The financial stream's review worklist and manual report (#1686), a
    # menu entry of its own in Review work, in the Administrator's order
    # (R39 finding 1).
    "pledges_to_enter": Page("review", _("Pledges")),
    "family_directory": Page("reports", _("Campaign Family directory")),
    # The Ministry memberships Families kept, for Staff to renew in
    # ParishSoft after the campaign (#3361).
    "memberships_to_renew": Page("reports", _("Memberships to renew")),
    # One Family's summary and timeline (#477; the Timeline since #1570),
    # opened from every Family name the shared family_link tag draws.
    "timeline": Page("reports", _("Timeline"), "family_directory"),
    # Parish data
    "parish_settings": Page("parish", _("Parish settings")),
    "branding_settings": Page("parish", _("Parish logos")),
    "hosted_files": Page("parish", _("Hosted files")),
    # Answers only the library's confirmation dialog (#879), never a page.
    "hosted_file_delete": Page(
        "parish", _("Delete hosted files"), "hosted_files", linkable=False
    ),
    "hosted_file_rename": Page("parish", _("Change placeholder name"), "hosted_files"),
    # Archive workbooks of earlier campaigns (#1018): a parish record, read by
    # Campaign comparison. Its Review, Apply and Remove are form actions.
    "past_campaigns": Page("parish", _("Past campaigns")),
    "ministries": Page("parish", _("Ministries")),
    # A sidebar entry of its own, so a manual refresh is found without Home.
    "source_refresh": Page("parish", _("Refresh from ParishSoft")),
    # One summary of the data problems fixed in ParishSoft (#1011).
    "parishsoft_fixes": Page("parish", _("Data to fix in ParishSoft")),
    # A configuration change can come from any settings page, so its status
    # page is registered under Home; the view places it under the page the
    # change was confirmed on when this sign-in remembers it.
    "configuration_request": Page(None, _("Change status")),
    # Users
    # One table of users (#952), with New and Edit user under it.
    "users": Page("users", _("Users")),
    "user_new": Page("users", _("New user"), "users"),
    "user_edit": Page("users", _("Edit user"), "users"),
    # One user's Timeline (#1866), opened from the user's Email on Users.
    "user_timeline": Page("users", _("Timeline"), "users"),
    # Answers only the table's confirmation dialog, with a change's status.
    "user_delete": Page("users", _("Delete user"), "users", linkable=False),
    # Answers only the leaders table's Import selected and Import all with
    # the review of the chosen ParishSoft Ministry leaders (#952 slice 6).
    "user_leader_import": Page(
        "users", _("Import Ministry leaders"), "users", linkable=False
    ),
    # Answers only the Email Ministry leaders table's review and its Apply
    # (#1592).
    "user_leader_emails": Page(
        "users", _("Email Ministry leaders"), "users", linkable=False
    ),
    # Every live interactive Admin session, each with Sign out (#953).
    "signed_in_sessions": Page("users", _("Signed-in sessions")),
    # The Administrator's own automation sessions (ADM-11), and the approval
    # of a pending one, which the command line links to.
    "automation_access": Page("users", _("Automation access")),
    "automation_approval": Page(
        "users", _("Approve an automation session"), "automation_access"
    ),
    # System
    "system_health": Page("system", _("System health")),
    "source_form": Page("system", _("Families the form cannot open"), "system_health"),
    # Whether and when the site updates itself (#3214).
    "updates": Page("system", _("Updates")),
    "integrations": Page("system", _("Integrations")),
    "integration_settings": Page("system", _("Integration"), "integrations"),
    "background": Page("system", _("Background work")),
    "background_task_page": Page("system", _("Background task"), "background"),
    "logs": Page("system", _("System logs")),
    # The help centre and its topics (#2614), Help in the sidebar's foot,
    # below the menu's groups and in none (admin_context.help_entry).
    "help": Page(None, _("Help")),
    # Named for its topic.
    "help_topic": Page(None, _("Help topic"), "help"),
}

# The pages a Ministry leader who is neither Staff nor an Administrator
# knows by another name (the Administrator, #2393). A leader has one
# stream, so their Ministry requests is Review in bulk, beside Review one at
# a time; Staff and Administrators see five streams and keep the stream's
# name. ``page_label`` applies it, and the menu (``menu``'s ``labels``)
# carries it into the trail, "Return to" and the greyed-entry page.
LEADER_LABELS = {"ministry_report": _("Review in bulk")}


def viewer_labels(principal):
    """``{page: name}`` of the pages ``principal`` knows by another name.

    Empty for anyone but a Ministry leader who is neither Staff nor an
    Administrator, judged by the leader test Ministry requests itself uses
    (``ministry_worklist.is_leader``). A missing principal, or one with no
    Admin role (an error page drawn before sign-in), gets the usual names.
    """
    # Imported here: the reports package imports this module.
    from parishkit.stewardship.reports.ministry_worklist import is_leader

    if not getattr(principal, "roles", None) or not is_leader(principal):
        return {}
    return LEADER_LABELS


def page_label(name, principal=None):
    """Page ``name``'s name for ``principal``: its own, or the viewer's (#2393)."""
    return viewer_labels(principal).get(name, PAGES[name].label)


class MenuState(NamedTuple):
    """What a menu entry's reason check may read: campaign, mode and source data.

    ``campaign`` is the current campaign row (or None), already loaded with
    its active configuration by ``portal_chrome``, and ``mode`` is the
    system's "testing" or "production". ``parishsoft_data`` is a callable
    answering whether a ParishSoft download has been promoted (#1242); the
    caller (``admin_context.menu_state``) makes it read the database at most
    once, and only an entry that needs the data calls it.
    ``close_failed`` answers with the id of the failed task that should have
    closed the campaign, or None (#4074); it reads the database only once the
    campaign's end has passed. Reason checks read nothing else.
    """

    campaign: object
    mode: str
    parishsoft_data: Callable[[], bool]
    close_failed: Callable = lambda: None


class MenuItem(NamedTuple):
    """One menu entry as the viewer sees it: ``url`` is None while unavailable.

    ``reason`` is the plain-language reason an unavailable entry is greyed
    out, shown in its tip and announced as its description; None when the
    entry may be opened now.
    """

    section: str
    name: str
    label: str
    url: str | None
    reason: str | None = None


# The reasons an entry is greyed out. Each is one string, shown in the menu's
# tip and, word for word, on the page itself when it is opened directly
# (``greyed_entry``, #1128), so the two cannot drift apart.
NO_CAMPAIGN = _("No current campaign")
ARCHIVED = _("The campaign is archived")
FINANCIAL_MISSING = _("This campaign does not include Financial stewardship")
MINISTRY_MISSING = _("This campaign does not include Ministry stewardship")
CENSUS_MISSING = _("This campaign does not include the census")
ALREADY_LIVE = _("Only a draft campaign can go live; this one already has")
# A campaign that went live but has not started can still return to Testing
# (#3226): its greyed Go live entry says where that is done.
CANCEL_GO_LIVE_FIRST = _(
    "This campaign has gone live and is waiting for its start; until then, "
    "Cancel go-live on Production activation returns it to Testing"
)
NOT_CONFIRMED = _(
    "Production has not been confirmed for this campaign; start at Go live"
)
NO_SOURCE_DATA = _("ParishSoft data has not been downloaded yet")
NOT_CLOSED = _("The campaign has not closed yet")
# Its end has passed, but the task that closes it failed for good (#4074).
CLOSE_FAILED = _(
    "The task that closes the campaign failed; open it on Background work to retry it"
)
# Campaign states that read as closed. A purging campaign is never the
# current one; reading it as closed keeps the menu and Home sensible if one
# ever is.
CLOSED_STATES = frozenset({"closed", "archived", "purging", "purge_cleanup_failed"})


def _never(state):
    """The entry is always available (its page needs no campaign)."""
    return None


def _campaign(state):
    """Unavailable while there is no current campaign."""
    return None if state.campaign else NO_CAMPAIGN


def _unarchived(state):
    """Unavailable without a current campaign, or once it is archived."""
    if not state.campaign:
        return NO_CAMPAIGN
    if state.campaign.state == "archived":
        return ARCHIVED
    return None


def _modules(state):
    """The current campaign's modules (financial, ministry, census)."""
    return (state.campaign.active_configuration.values or {}).get("modules", ())


def _module(module, missing):
    """A reason check for a page that needs the campaign to include ``module``."""

    def reason(state):
        """Unavailable without a current campaign or without the module."""
        if not state.campaign:
            return NO_CAMPAIGN
        return None if module in _modules(state) else missing

    return reason


def _asks_nothing(state):
    """Answers to your questions: whether the campaign has none to list (#1063).

    Only for a campaign there is: without one the entry is greyed as its neighbours.
    """
    return bool(state.campaign) and not questions(
        state.campaign.active_configuration.values or {}
    )


def _downloaded(base=_never):
    """A reason check for a page that lists ParishSoft data (#1242).

    ``base`` runs first, so a page that also needs a campaign says so
    before it says the data is missing. Without a promoted download the
    page has nothing to list, so it is greyed out with a forward link to
    Refresh from ParishSoft, never linked to a "try again" failure.
    """

    def reason(state):
        """Unavailable for ``base``'s reason, or until the first download."""
        return base(state) or (None if state.parishsoft_data() else NO_SOURCE_DATA)

    return reason


FINANCIAL = _module("financial", FINANCIAL_MISSING)
MINISTRY = _module("ministry", MINISTRY_MISSING)
CENSUS = _module("census", CENSUS_MISSING)


def _structural(module_reason):
    """A reason check for Share options.

    An unlocked Testing draft edits the whole list; once the structure is
    fixed (the campaign is live, or has been), the page still opens and
    edits only the short labels (#1569). So the entry is greyed only
    without the module or once the campaign is archived.
    """

    def reason(state):
        """Unavailable without the module, or once the campaign is archived."""
        return module_reason(state) or _unarchived(state)

    return reason


def _draft(state):
    """Go live: only a draft campaign can go live.

    A scheduled campaign (live, not started) names Cancel go-live, which
    returns it to a Testing draft until its start (#3226).
    """
    if not state.campaign:
        return NO_CAMPAIGN
    if state.campaign.state == "scheduled":
        return CANCEL_GO_LIVE_FIRST
    if state.campaign.state != "draft":
        return ALREADY_LIVE
    return None


def _confirmed(state):
    """Production activation: the page follows a confirmed Production switch.

    Confirming Production moves the campaign out of draft (to scheduled or
    active) and the system into Production mode, and Cancel go-live undoes
    both, so the two together stand for a stored confirmation without a
    query. The page itself refuses in Testing mode or without one.
    """
    if not state.campaign:
        return NO_CAMPAIGN
    if state.mode != "production" or state.campaign.state == "draft":
        return NOT_CONFIRMED
    return None


def _closed(state):
    """Finish the campaign: nothing is finished until the campaign closes (#527)."""
    if not state.campaign:
        return NO_CAMPAIGN
    if state.campaign.state in CLOSED_STATES:
        return None
    return CLOSE_FAILED if state.close_failed() else NOT_CLOSED


@dataclass(frozen=True)
class Entry:
    """One menu entry: the page it opens, who may see it and when it is unavailable.

    ``capability`` is the capability the page itself checks, so the menu and
    the page cannot disagree (the menu is still not the security boundary).
    ``scoped`` marks a Ministry-scoped capability, which a Ministry leader
    holds through an assigned Ministry. No entry's route names a campaign
    (single campaign, #865); each page finds the current one.
    ``reason`` returns why the entry is unavailable right now, or None.
    ``any_of`` names other entries instead of a capability: the entry is in
    the menu while the viewer's menu has any of them, and available while
    any of them is (the review wizard, which reviews the five streams).
    ``absent`` says that the entry is left out of everybody's menu now, since it is
    about something most campaigns don't have (Answers to your questions, #1063).
    """

    name: str
    capability: Capability | None
    reason: Callable = _never
    scoped: bool = False
    any_of: tuple = ()
    absent: Callable = lambda state: False


# The Review work streams' pages, which the review wizard reviews (#2123).
REVIEW_STREAMS = (
    "census_changes",
    "ministry_report",
    "pledges_to_enter",
    "information_queue",
    "limitations_report",
)


# The menu, in order within each group (admin-portal spec, "Menu groups").
# Labels come from PAGES, so the menu, the trail and the page share a name.
_ADMIN = Capability.CONFIGURE
MENU = (
    # Campaign setup
    Entry("campaign_settings", _ADMIN, _campaign),
    Entry("content_catalog", _ADMIN, _unarchived),
    # Theme artwork (#248) stays editable while the campaign runs.
    Entry("artwork_settings", _ADMIN, _unarchived),
    Entry("schedule_settings", _ADMIN, _unarchived),
    Entry("share_settings", _ADMIN, _structural(FINANCIAL)),
    # Staff mark Families in ParishSoft while the campaign runs (#861).
    Entry("reminder_workgroup", _ADMIN, _unarchived),
    Entry("go_live", _ADMIN, _draft),
    Entry("production_progress", _ADMIN, _confirmed),
    # What is left before the site can be taken down (#527).
    Entry("finish_campaign", _ADMIN, _closed),
    # Mail and Family portal
    # Both modes: a Testing pause holds Testing email (#531).
    Entry("delivery_control", _ADMIN, _unarchived),
    # Always available: notices and Ministry leader emails need no campaign.
    Entry("mail_queue", _ADMIN),
    Entry("family_email_sends", _ADMIN, _campaign),
    Entry("deliveries", _ADMIN),
    # Staff open it read-only, to reach the saved copies (#1786).
    Entry("report_emails", Capability.CAMPAIGN_REPORT, _campaign),
    Entry("family_portal", _ADMIN),
    Entry("presence", _ADMIN),
    # Review work, in the Administrator's order (R39 finding 1). Review one
    # at a time (#2123) comes first, offered while any stream's page is; for
    # Staff and Ministry leaders My review work goes ahead of it (#2391,
    # ``admin_context._home_in_review``).
    # Its own reason check is only the access gate's first look (no
    # campaign); the menu greys it as its streams are greyed (``menu``).
    Entry("review_wizard", None, _campaign, any_of=REVIEW_STREAMS),
    Entry("census_changes", Capability.VIEW_CENSUS, CENSUS),
    Entry("ministry_report", Capability.MINISTRY_REPORT, MINISTRY, scoped=True),
    # Each Family's pledge: Administrators and designated Staff (#3018).
    Entry("pledges_to_enter", Capability.FINANCIAL_DETAIL, FINANCIAL),
    Entry("information_queue", Capability.ADDITIONAL_FOLLOWUP, _downloaded(_campaign)),
    # Every campaign's Welcome page has the "cannot attend" box, so every
    # campaign can have an answer here, whatever it asks about (#3895).
    Entry("limitations_report", Capability.CAMPAIGN_REPORT, _campaign),
    # Reports and queries
    Entry("response_dashboard", Capability.CAMPAIGN_REPORT, _campaign),
    Entry("campaign_comparison", Capability.CAMPAIGN_REPORT, _campaign),
    # Every Staff member opens it for the totals and charts; only the Family
    # pledges designation adds the Family table and export (#3018).
    Entry("financial_report", Capability.CAMPAIGN_REPORT, FINANCIAL),
    # Only while the parish asks questions of its own on the form (#1063).
    Entry(
        "question_answers",
        Capability.CAMPAIGN_REPORT,
        _campaign,
        absent=_asks_nothing,
    ),
    # Every Staff member; codes, Open form and the downloads need the
    # Family pledges designation on the page itself (#3018).
    Entry("family_directory", Capability.FAMILY_DIRECTORY, _downloaded(_campaign)),
    # Administrators and Staff, while the campaign asks about Ministries
    # (#3361).
    Entry("memberships_to_renew", Capability.CAMPAIGN_REPORT, MINISTRY),
    # Parish data
    Entry("parish_settings", _ADMIN),
    Entry("branding_settings", _ADMIN),
    Entry("ministries", _ADMIN, _downloaded()),
    Entry("hosted_files", _ADMIN),
    # CONFIGURE is the Administrator's alone, so it implies the page's
    # FINANCIAL_DETAIL too (Staff hold that one only with the Family pledges
    # designation, #3018).
    Entry("past_campaigns", _ADMIN),
    Entry("source_refresh", _ADMIN),
    # Last, so /admin/parish/ still opens Parish settings for an
    # Administrator; Staff see the group with this one entry (#1011). Its
    # sections' detail pages check SYSTEM_LOGS, BACKGROUND_WORK,
    # FAMILY_DIRECTORY or VIEW_CENSUS; every role holding any of them holds
    # FAMILY_DIRECTORY, which the page's own admission confirms per section.
    Entry("parishsoft_fixes", Capability.FAMILY_DIRECTORY),
    # Users and access
    Entry("users", Capability.MANAGE_USERS),
    Entry("signed_in_sessions", _ADMIN),
    Entry("automation_access", _ADMIN),
    # System. System health comes first, so /admin/system/ opens it (ADM-13).
    Entry("system_health", Capability.SYSTEM_LOGS),
    Entry("updates", _ADMIN),
    Entry("integrations", _ADMIN),
    Entry("background", _ADMIN),
    Entry("logs", Capability.SYSTEM_LOGS),
)
MENU_NAMES = frozenset(entry.name for entry in MENU)
# Each entry's reason check by page, for a page that greys out its own link
# to another menu page exactly as the menu does (Data to fix in ParishSoft).
MENU_REASONS = {entry.name: entry.reason for entry in MENU}
# Pages outside the menu that refuse for a menu reason, so their links are
# greyed out the same way: Families the form cannot open checks ParishSoft
# data that has not been downloaded yet (#1242).
PAGE_REASONS = {"source_form": _downloaded()}


# Where a greyed-out page opened directly leads (#1128): the menu entry that
# changes what the reason names, linked only while the viewer's menu offers
# it. A module is chosen on Campaign settings; Production starts at Go-live
# readiness; a campaign that has gone live is followed on Production
# activation, whose Cancel go-live returns one that has not started to
# Testing (#3226). Missing ParishSoft data is fetched on Refresh from ParishSoft.
# Other reasons (no current campaign, an archived campaign, a
# structure fixed once the campaign went live) have no page that undoes them,
# so their page offers only the usual way back or Home.
FORWARD = (
    (FINANCIAL_MISSING, "campaign_settings"),
    (MINISTRY_MISSING, "campaign_settings"),
    (CENSUS_MISSING, "campaign_settings"),
    (NOT_CONFIRMED, "go_live"),
    (ALREADY_LIVE, "production_progress"),
    (CANCEL_GO_LIVE_FIRST, "production_progress"),
    (NO_SOURCE_DATA, "source_refresh"),
)


class Greyed(NamedTuple):
    """A menu page the viewer may open by role but not now, and its way forward.

    ``label`` is the page's name and ``reason`` the menu entry's own reason
    string; ``forward`` is ``(label, url)`` of the entry that changes it, or
    None when the viewer's menu does not offer one now.
    """

    label: str
    reason: str
    forward: tuple | None

    def refusal(self):
        """The page's refusal: the menu's reason, word for word, and a way on.

        The heading names the page, the message is the reason as a sentence
        (the menu's tips have no final stop), and the link, when there is
        one, opens the entry that changes it. The error page adds the usual
        way back or Home.
        """
        reason = str(self.reason)
        label, url = self.forward or (None, None)
        return UserFacingUnavailable(
            reason if reason.endswith(".") else f"{reason}.",
            title=_("%(page)s isn't available right now") % {"page": self.label},
            fix=_(
                "This page opens again once that changes. Until then, choose "
                "another page from the menu."
            ),
            link=url,
            link_label=_("Go to %(page)s") % {"page": label} if url else None,
        )


def greyed_entry(name, items):
    """Why menu page ``name`` is greyed out for this viewer now, or None.

    ``items`` is the viewer's menu (``menu``). An entry the viewer's role
    hides is not in it, so a page refused by role is never explained here:
    its own view refuses it as before. The reason is matched by identity,
    since each check returns one of the module's reason strings.
    """
    item = next((entry for entry in items if entry.name == name), None)
    if item is None or item.reason is None:
        return None
    return greyed_page(name, item.reason, items)


def greyed_page(name, reason, items):
    """Page ``name`` greyed out for ``reason``, with the way forward ``items`` offer.

    ``greyed_entry`` uses it for a menu page; a page outside the menu that
    refuses for one of ``PAGE_REASONS`` uses it directly, after its own
    access check, so its refusal reads as the menu's would (#1242).
    """
    offered = {entry.name: entry.url for entry in items if entry.url}
    names = _names(items)
    target = next((page for known, page in FORWARD if known is reason), None)
    forward = (_labelled(target, names), offered[target]) if target in offered else None
    return Greyed(_labelled(name, names), reason, forward)


def failed_close_link(greyed, state):
    """``greyed``, leading to the failed task that its reason names, if it does.

    No menu entry stands for one task, so ``FORWARD`` can't name it (#4074).
    """
    if greyed is None or greyed.reason is not CLOSE_FAILED:
        return greyed
    url = reverse(f"{NAMESPACE}:background_task_page", args=[state.close_failed()])
    return greyed._replace(forward=(_("the failed task"), url))


def refuse_greyed(name, configuration, campaign):
    """Raise the shared reason page when menu entry ``name`` greys ``campaign``.

    For the pages under a greyed-out entry, by any method, which the access
    gate (``greyed_page``) does not reach: they are refused with the menu's
    own words (ui-conventions, "Unavailable menu pages"; #1255, #1258). Only
    the current campaign is judged; any other is left to the caller's own
    refusal. The caller passes rows read in its own snapshot or work lock,
    so a change of state cannot slip in between this check and a save.
    """
    if campaign is None or configuration.current_campaign_id != campaign.pk:
        return
    # Only the campaign's state is judged here; the first-download check is the
    # access gate's (``greyed_page``), so the data question is answered "yes".
    state = MenuState(campaign, configuration.mode, lambda: True)
    reason = MENU_REASONS[name](state)
    if reason is not None:
        raise Greyed(PAGES[name].label, reason, None).refusal()


def menu(state, may_open, labels=None):
    """The menu entries the viewer's role may open, available or greyed out.

    ``may_open(entry)`` is the caller's capability decision for the entry,
    the same one its page makes. Only it hides an entry, but for one that is
    about something the campaign doesn't have (``Entry.absent``); the mode and the
    campaign's state only grey one out, so a role's menu keeps one shape.
    ``labels`` (``viewer_labels``) renames an entry for this viewer; the
    trail, "Return to" and the greyed-entry page read the name from the
    item, so they follow. Returns ``MenuItem`` rows in menu order.
    """
    labels = labels or {}
    items = []
    for entry in MENU:
        if entry.any_of:
            # Offered with any of its entries, available with any of them.
            offered = [
                other
                for other in MENU
                if other.name in entry.any_of and may_open(other)
            ]
            if not offered:
                continue
            reasons = [other.reason(state) for other in offered]
            reason = None if None in reasons else reasons[0]
        elif not may_open(entry) or entry.absent(state):
            continue
        else:
            reason = entry.reason(state)
        url = None
        if reason is None:
            url = reverse(f"{NAMESPACE}:{entry.name}")
        page = PAGES[entry.name]
        label = labels.get(entry.name, page.label)
        items.append(MenuItem(page.section, entry.name, label, url, reason))
    return items


# Admin routes that are not navigable pages: form actions, downloads, images,
# JSON/fragment endpoints, sign-in and the setup wizard (which has its own
# stepper and is the only navigation until setup completes). Kept explicit so
# a test can require every Admin route to be classified one way or the other.
NON_PAGES = frozenset(
    {
        "background_counts",
        "background_task",
        "background_task_status",
        "background_tasks",
        "automation_notices",
        "automation_sessions",
        "branding_asset",
        # The Campaign comparison's download form (#1018), a POST.
        "campaign_comparison_export",
        # Change status's Cancel this change (#2808), a POST that redirects
        # to the page.
        "configuration_request_cancel",
        # The figures status the Response dashboard and Campaign comparison
        # poll (#1586), a fragment.
        "response_dashboard_status",
        # The passive statuses of the parts the Information request page and
        # Users could not read (#1863), fragments.
        "information_contacts_status",
        "user_leaders_status",
        # The passive status of the notice that ParishSoft's new data is
        # refused (#4463), a fragment.
        "refused_refresh_status",
        # The Ministries page's Leaders tabs' passive status (#2418), a
        # fragment.
        "ministry_leaders_status",
        # The Leaders tabs' downloads (#2523), a POST.
        "ministry_leaders_export",
        # A Campaign setup step's Continue (#1404), a POST that redirects.
        "campaign_step_continue",
        "content_images",
        "content_link_targets",
        "content_plain_text",
        "critical_events_acknowledge",
        "daily_digest_chart",
        "daily_digest_download",
        # The Mail message page's Report a bounce form (#806), a POST.
        "delivery_bounce_report",
        "delivery_refusal_clear",
        "dismiss_credential_result",
        "delivery_resolve",
        "mail_queue_status",
        # The header's presence count, polled at the old presence address.
        "presence_count",
        # Dates and mail schedules' Add these schedules and continue (#1404
        # PR 6), a POST answered with the change's status.
        "schedule_suggested",
        "timeline_export",
        "family_directory_export",
        # Open form's hand-off (#529): a POST that opens the Family form.
        "family_open_form",
        # Send to the Testing recipient (#3235): POSTs that answer the review
        # dialog with a fragment.
        "family_link_email",
        # The header's Find a Family results (#561), a fragment for its box.
        "find_family",
        "hosted_file_upload",
        # Past campaigns' Review (the upload), Apply and Remove (#1018).
        "past_campaign_review",
        "past_campaign_import",
        "past_campaign_removal",
        "past_campaign_archive",
        # Finish the campaign's download of next year's starting file (#527).
        "campaign_setup_file",
        "financial_export",
        "information_export",
        "integration_status",
        "login",
        "logout",
        "logs_export",
        "limitations_export",
        "memberships_to_renew_export",
        "question_answers_export",
        "census_changes_export",
        # Update ParishSoft's confirmation and Run again (#1688): POSTs that
        # answer the review dialog with a fragment.
        "update_parishsoft_confirmation",
        "update_parishsoft_retries",
        "maintenance",
        "ministry_followup_export",
        "ministry_followup_update",
        "ministry_followup_roster",
        "pledges_to_enter_export",
        # The ParishSoft refresh schedule editor's live check (#632), a
        # fragment the settings page reads.
        "refresh_schedule_check",
        # Campaign settings' live end-date check (#944), a fragment the
        # page reads.
        "campaign_end_date_check",
        # The campaign work status Campaign settings and Home poll while
        # campaign work holds their controls (#1619), a fragment.
        "campaign_work_status",
        # Create the campaign's Families count preview (#1393), a POST the
        # page script makes.
        "campaign_create_families",
        # The upload of last year's starting file and Start fresh (#527): POSTs
        # that lead back to its page, and its logo, an image.
        "campaign_setup_check",
        "campaign_setup_discard",
        "campaign_setup_logo",
        # New and Edit scheduled email's test of an unsaved edit (#446), a
        # POST the page script makes.
        "schedule_email_test",
        # The repeat rules' live date list (#2092), a fragment the page
        # script reads.
        "schedule_repeat_dates",
        "report_export_cancel",
        "report_export_create",
        "report_export_download",
        "report_export_retry",
        "retry_campaign_boundary",
        "retry_export_cleanup",
        "retry_family_preparation",
        "retry_report_email",
        # Report emails' row actions (#1786): Pause, Resume and Delete post
        # as changes and Send now as a manual send; each answers the dialog.
        "report_email_changes",
        "report_email_send_now",
        # The editor's live schedule preview (#1786), a fragment it reads.
        "report_email_schedule_preview",
        # A report send's chart images (#1786), PNG files, not pages.
        "report_email_send_image",
        # The editor's Preview (#2035): a JSON fragment drawn from current
        # data and the PNG chart images it shows, neither a page.
        "report_email_render",
        "report_email_preview_image",
        # Send a test to me (#2036): a JSON answer posted in place, not a page.
        "report_email_test",
        "security_event_acknowledge",
        # New user's in-place Email check and Name suggestions (#952), JSON.
        "user_name_suggestions",
        "session_renew",
        "session_status",
        "setup",
        "setup_branding",
        "setup_branding_asset",
        "setup_confirmation",
        "setup_credential",
        "setup_finishing",
        "setup_mail",
        "setup_mail_status",
        "setup_notification",
        "setup_notification_status",
        "setup_source",
        "setup_step",
        # Menu group roots only redirect to the group's first open entry.
        "campaign_root",
        "mail_root",
        "parish_root",
        # /admin/system/ only redirects to System health; the page polls its
        # status fragment.
        "system",
        "system_health_status",
        # Updates polls its status fragment (#3214).
        "updates_status",
        # Data to fix in ParishSoft polls its counts region (#1859).
        "parishsoft_fixes_status",
        # Load ParishSoft data polls it while a new campaign awaits the
        # load the system starts for it (#1951).
        "campaign_load_status",
    }
)


# Each page's URL without its trailing slash (the URL scheme, #525): it only
# redirects to the page, so it is neither a page nor a non-page.
SLASHLESS = frozenset(SLASHLESS_TARGETS)


# Multi-step flows: each is an ordered tuple of (step key, label). A view
# names its flow and current step with ``place``; the Admin layout shows the
# steps under the breadcrumb trail. The indicator is orientation only: it
# links nothing, so it can never skip a review or confirmation.
FLOWS = {
    # Every settings editor: edit a form, review the exact change, apply it.
    "change": (
        ("edit", _("Make changes")),
        ("review", _("Review")),
        ("apply", _("Apply")),
    ),
    # Trying one email as chosen real Families (Testing recipient only).
    # Each Family is checked as it is added, so there is no Review step
    # (#3227 D10): choose and send, then open the email and try the form.
    "family_test": (
        ("choose", _("Choose and send")),
        ("send", _("Open and try")),
    ),
    # A report export: request it from a report, wait for it, download it.
    "export": (
        ("request", _("Choose report")),
        ("prepare", _("Prepare file")),
        ("download", _("Download")),
    ),
}

# The session remembers, per sign-in, which page each recent configuration
# change was confirmed on, so its status page can lead back there. Session
# data, never a query parameter: nothing a link carries can steer the trail.
ORIGINS_KEY = "pk_admin_change_origins"
ORIGINS_KEPT = 20
PLACEMENT_ATTRIBUTE = "_stewardship_admin_placement"


def place(request, **values):
    """Record the view's ``Placement`` for the Admin layout to render."""
    setattr(request, PLACEMENT_ATTRIBUTE, Placement(**values))


def placement(request):
    """The placement a view recorded for this request, or None.

    An error page ignores it: a view may record its step and then fail a
    later access recheck, and the refusal must not show that step.
    """
    if getattr(request, ERROR_PAGE_ATTRIBUTE, False):
        return None
    return getattr(request, PLACEMENT_ATTRIBUTE, None)


def remember_origin(request, request_id, path=None):
    """Remember the page a configuration change was confirmed on.

    ``request.path`` is the editor's own URL (every editor confirms by
    posting to itself); an action that posts elsewhere, such as the
    scheduled emails table's Delete (#878), names its page as ``path``, with
    its query if it has one (``change_query``). Only
    the most recent changes are kept, so the session stays small.
    """
    session = getattr(request, "session", None)
    if session is None:
        return
    key = str(request_id)
    origins = {
        name: path for name, path in session.get(ORIGINS_KEY, {}).items() if name != key
    }
    origins[key] = path or request.path
    session[ORIGINS_KEY] = dict(list(origins.items())[-ORIGINS_KEPT:])


def change_origin(request, request_id, *, others=False):
    """``(url name, route arguments)`` of a change's remembered origin, or None.

    The stored path is resolved again and must still name a registered
    Admin page, so a stale or unexpected value only loses the trail.
    ``others`` is true for another Administrator's change (#2874), which
    this sign-in never confirmed, so it has no remembered origin: its only
    link is System logs' Open this change, so it stands under System logs.
    """
    if others:
        return "logs", {}
    session = getattr(request, "session", None)
    path = session.get(ORIGINS_KEY, {}).get(str(request_id)) if session else None
    if not isinstance(path, str):
        return None
    try:
        match = resolve(path.partition("?")[0])
    except Resolver404:
        return None
    name = match.url_name
    if (
        match.namespace != NAMESPACE
        or name not in PAGES
        or name == "configuration_request"
    ):
        return None
    needed = route_parameters().get(name, ())
    return name, {key: match.kwargs[key] for key in needed if key in match.kwargs}


def change_query(request, request_id):
    """The query of the page ``change_origin`` names, or an empty text."""
    session = getattr(request, "session", None)
    path = session.get(ORIGINS_KEY, {}).get(str(request_id)) if session else None
    return path.partition("?")[2] if isinstance(path, str) else ""


@cache
def route_parameters():
    """Map each Admin URL name to the argument names its route needs.

    Read once from the resolver so ancestor links can be reversed from the
    current request's resolved arguments without per-page configuration.
    """
    admin = next(
        pattern
        for pattern in get_resolver().url_patterns
        if getattr(pattern, "namespace", None) == NAMESPACE
    )
    return {
        pattern.name: tuple(re.findall(r"<(?:\w+:)?(\w+)>", str(pattern.pattern)))
        for pattern in admin.url_patterns
        if getattr(pattern, "name", None)
    }


def _sidebar_page(name):
    """Whether a page is a menu entry."""
    return name in MENU_NAMES


def _link(name, arguments, offered=None):
    """Reverse an Admin page with the arguments it needs, or None if unavailable.

    ``offered`` maps each entry the viewer's sidebar offers now to its URL.
    A menu page is linked only when the sidebar offers that exact URL: the
    sidebar already greys out entries their page would refuse (Share options
    once the campaign is locked, Campaign images for an archived campaign,
    Go live after the draft), so a trail or "Return to" link
    reuses that decision instead of repeating it (#196). A page standing for
    an entry (``Page.entry``) is linked only while that entry is offered. None
    skips the check.
    """
    if not PAGES[name].linkable:
        return None
    needed = route_parameters().get(name, ())
    if any(parameter not in arguments for parameter in needed):
        return None
    try:
        url = reverse(
            f"{NAMESPACE}:{name}",
            kwargs={parameter: arguments[parameter] for parameter in needed},
        )
    except NoReverseMatch:
        return None
    if offered is not None:
        if _sidebar_page(name) and offered.get(name) != url:
            return None
        if PAGES[name].entry and PAGES[name].entry not in offered:
            return None
    return url


def _chain(name, parent=None):
    """The page and its ancestors, root first; ``parent`` overrides the first."""
    chain = []
    seen = set()
    while name in PAGES and name not in seen:
        seen.add(name)
        chain.append(name)
        name = parent if parent and len(chain) == 1 else PAGES[name].parent
    return list(reversed(chain))


def entry_current(entry, name):
    """How entry ``entry`` is marked on page ``name``: as ``build`` marks one."""
    if name == entry:
        return "page"
    return "true" if entry in _chain(name) else None


def _section(chain):
    """The section of a page chain: that of its first sectioned page.

    Registered chains share one section. A page registered under Home but
    placed below a sectioned page (a configuration change's status) joins
    that page's section.
    """
    return next((PAGES[name].section for name in chain if PAGES[name].section), None)


def _resolved(match, placed):
    """``(url name, page chain, route arguments)`` for the current request.

    Placement arguments win over the request's own: they name the
    ancestors' identifiers (an origin page's request, say), and the current
    page's crumb is never linked.
    """
    name = match.url_name if match and match.namespace == NAMESPACE else None
    arguments = dict(match.kwargs) if match else {}
    if placed:
        arguments |= placed.arguments
    parent = placed.parent if placed and placed.parent in PAGES else None
    chain = _chain(name, parent) if name in PAGES else []
    return name, chain, arguments


def steps(placed):
    """The step indicator for a placed flow: label and done/current/upcoming.

    Returns an empty list when the request names no known flow and step.
    """
    flow = FLOWS.get(placed.flow) if placed else None
    keys = [key for key, _label in flow or ()]
    if placed is None or placed.step not in keys:
        return []
    index = keys.index(placed.step)
    return [
        {
            "label": label,
            "state": "done"
            if position < index
            else "current"
            if position == index
            else "upcoming",
        }
        for position, (_key, label) in enumerate(flow)
    ]


def back(match, placed=None, items=None):
    """``{"label", "url"}`` of the nearest linked ancestor, falling back to Home.

    Multi-step pages use it for their "Return to …" link, so the link and
    the trail always agree about where the flow started. ``items`` are the
    sidebar entries, as for ``build``.
    """
    _name, chain, arguments = _resolved(match, placed)
    labels = _names(items) | (placed.labels if placed else {})
    queries = _queries(placed, arguments)
    offered = _offered(items)
    for ancestor in reversed(chain[:-1]):
        url = _with_query(_link(ancestor, arguments, offered), queries.get(ancestor))
        if url:
            return {"label": _labelled(ancestor, labels), "url": url}
    return {"label": PAGES["index"].label, "url": reverse(f"{NAMESPACE}:index")}


def build(match, items, placed=None):
    """Return ``(sections, breadcrumbs)`` for the current request.

    ``match`` is the request's resolver match (or None), and ``items`` is the
    ordered list of ``MenuItem`` entries the actor may see (``menu``), already
    filtered by the caller's capability checks; an unavailable one has no URL
    and carries its reason. Groups with no entry for the viewer are omitted.
    The entry whose page chain contains the current page is marked current,
    and so is its group, which the menu then always shows open. ``placed`` is
    the view's optional ``Placement``.
    """
    name, chain, arguments = _resolved(match, placed)
    # A step of a guided page marks that page's entry (``Page.step_of``).
    step_of = PAGES[name].step_of if name in PAGES else None
    current_item = next(
        (
            entry_name
            for entry_name in reversed(chain + [step_of] if step_of else chain)
            if any(entry[1] == entry_name for entry in items)
        ),
        None,
    )
    current_section = _section(chain)
    sections = []
    for section in SECTIONS:
        entries = [
            {
                "name": item.name,
                "url": item.url,
                "label": item.label,
                "reason": item.reason,
                # "page" for the page itself; "true" when the entry is only
                # the nearest listed ancestor of the page being viewed.
                "current": (
                    ("page" if item.name in {name, step_of} else "true")
                    if item.name == current_item
                    else None
                ),
            }
            for item in map(_item, items)
            if item.section == section.key
        ]
        if entries:
            sections.append(
                {
                    "key": section.key,
                    "label": section.label,
                    "current": section.key == current_section,
                    "items": entries,
                }
            )
    labels = _names(items) | (placed.labels if placed else {})
    queries = _queries(placed, arguments)
    return sections, _breadcrumbs(
        name, chain, arguments, sections, labels, _offered(items), queries
    )


def _queries(placed, arguments):
    """Each ancestor's query, by URL name. Pages and emails opens at the tab that
    lists the page or email a trail is about (``content_tabs``)."""
    queries = dict(placed.queries) if placed else {}
    if "kind" in arguments and "slot" in arguments:
        tab = tab_query(arguments["kind"], arguments["slot"])
        queries.setdefault("content_catalog", tab)
    return queries


def _with_query(url, query):
    """``url`` with ``query`` appended, or as it is when either is empty."""
    return f"{url}?{query}" if url and query else url


def _item(entry):
    """A ``MenuItem`` from a menu row, accepting a plain tuple as well."""
    return entry if isinstance(entry, MenuItem) else MenuItem(*entry)


def _names(items):
    """``{entry name: label}`` of the viewer's menu entries (empty if not given).

    A menu page's name in the trail, "Return to" and its greyed-entry page
    is the one the viewer's menu shows, so a per-viewer name
    (``viewer_labels``) reaches all of them.
    """
    return {item.name: item.label for item in map(_item, items or ())}


def _labelled(name, labels):
    """Page ``name``'s label from ``labels``, else the registry's."""
    return labels.get(name, PAGES[name].label)


def _offered(items):
    """``{entry name: URL}`` of the available menu entries, or None if not given."""
    if items is None:
        return None
    return {item.name: item.url for item in map(_item, items) if item.url}


def _breadcrumbs(name, chain, arguments, sections, labels, offered=None, queries=None):
    """Home, the section, then each ancestor page, ending at the current page."""
    if name is None or name not in PAGES:
        return []
    trail = [{"label": PAGES["index"].label, "url": reverse(f"{NAMESPACE}:index")}]
    if name == "index":
        trail[0]["url"] = None
        return trail
    section = _section(chain)
    if section:
        # Link the group to its first entry the actor may open now, if any.
        first = next(
            (
                item["url"]
                for entry in sections
                if entry["key"] == section
                for item in entry["items"]
                if item["url"]
            ),
            None,
        )
        trail.append({"label": SECTION_LABELS[section], "url": first})
    for ancestor in chain[:-1]:
        trail.append(
            {
                "label": _labelled(ancestor, labels),
                "url": _with_query(
                    _link(ancestor, arguments, offered), (queries or {}).get(ancestor)
                ),
            }
        )
    trail.append({"label": _labelled(name, labels), "url": None})
    return trail
