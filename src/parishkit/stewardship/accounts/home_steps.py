"""Home's Next steps list (ADM-12.21, NAV-18) and Getting started card (#2757).

Home is a starting point (admin-portal spec, "Home page"): below its
overview it lists a few link cards chosen by the current campaign's state.
Home is the Administrator's: Staff and Ministry leaders sign in to My review
work instead (#1690, ``review_work``), so there is one list per state
(#1726). Every link comes from the Administrator's own menu, so a next step
is offered exactly when its menu entry is, greys out with the menu's own
reason when the entry does, and is left out when the menu has no such entry.
Nothing here runs a query: the menu (with its open counts and the
outgoing-mail warning count) is the chrome's.

Close to the campaign's start, Needs attention says that it isn't live yet
(``not_live``, #4019), from the dashboard's dates and the chrome's going-live
state.

The Getting started card (``getting_started``) is not a menu entry: it
links the help centre (#2614) by its URL name. Help sits in the sidebar's
foot, outside the menu's groups, and every role may open it, so the link
needs no menu state.
"""

from typing import NamedTuple

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.pipeline import Stage

from .admin_context import count_words
from .admin_navigation import CLOSED_STATES, PAGES
from .campaign_wizard import SAMPLE_CHANGED

# The spec's table, by state: menu entry names in order. Some names
# are not plain menu entries: ``campaign_mail`` is Preview and test email
# for the initial invitation's current revision, offered while Pages and
# emails is; ``mail_problems`` is Sent mail filtered to emails that may
# not have arrived, with their count; and ``_SECTIONS`` holds the steps
# named for one section of a menu entry's page.
# The four lists Staff work through at campaign end (#1590), each with its
# count, while the campaign runs and after it closes. ``ministry_entry`` is
# Ministry requests at its To enter by hand Stage, the roster changes to
# enter since Roster changes to enter was folded into it (R39 finding 2).
# The Response dashboard is not a step: Home's campaign panel links it
# (#1673).
_WORK = (
    "census_changes",
    "ministry_entry",
    "information_queue",
    "ministry_report",
)
_ACTIVE = (*_WORK, "mail_queue", "mail_problems")
# What is left once the campaign has closed (#527). Finish the campaign,
# which lists all of it, comes first. The memberships to renew are next,
# before any other work: only they have a deadline, their end dates, after
# which ParishSoft stops sending them. Then the review work, the email to
# settle and the report emails still scheduled. The archive is that page's own
# last group, so it has no card: eight cards are what fits a laptop window.
# Memberships to renew shows no number: counting it reads whole rosters.
_FIRST = ("finish_campaign", "memberships_to_renew")
_CLOSED_STEPS = (
    *_WORK,
    "mail_problems",
    "report_emails",
)
# Steps named for the section of a page where the work is done, in that
# page's own words: (menu entry, label, fragment). Resolve held messages
# opens the page's top, because the sender check above that section may have
# to pass first.
_SECTIONS = {
    "resolve_held": ("delivery_control", _("Resolve held messages"), ""),
}
STEPS = {
    "testing": (
        "campaign_settings",
        "content_catalog",
        "schedule_settings",
        "campaign_mail",
        "go_live",
    ),
    "activating": ("production_progress", "deliveries"),
    # Still a draft while Testing cleanup runs and Production links are not
    # yet activated: readiness (which shows the cleanup) leads.
    "activating_draft": ("go_live", "production_progress", "deliveries"),
    "active": _ACTIVE,
    # Resuming paused mail is the first job.
    "paused": ("delivery_control", *_ACTIVE),
    # Pause and resume mail alone, which ``next_steps`` puts before the
    # whole Testing list for a paused Testing draft (#531).
    "resume": ("delivery_control",),
    "closed": (*_FIRST, *_CLOSED_STEPS),
    # Closed while mail was paused: Resume is no longer offered, and the
    # held receipts and report emails wait for Resolve held messages (#527).
    "closed_paused": (*_FIRST, "resolve_held", *_CLOSED_STEPS),
}


class Other(NamedTuple):
    """A step's second, separately linked count: the other mode's (#1576).

    ``note`` is the short visible text after the count ("in Testing");
    ``more`` finishes the link's name for screen readers ("may not have
    arrived"), so the small link inside its card stays one short line.
    """

    url: str
    count: int
    note: str
    more: str


# What an Other count means, by the mode it counts.
_OTHER_NOTES = {
    "testing": _("in Testing"),
    "production": _("in Production"),
}


class Step(NamedTuple):
    """One next step: a page name, its link (None while unavailable) and extras.

    ``reason`` is the menu's reason while the step is greyed out; ``count``
    an open count shown after the name, ``stage`` the stages it adds up,
    shown before it with no colon ("To review" then 10, #2331, #3418), and
    ``note`` what the count means, after it, unless the name says so.
    ``other`` is a second count with its own link (``Other``), or None.
    ``why`` is what happened that makes this the next thing to do (#4020),
    on a card that never has a count.
    """

    label: str
    url: str | None
    reason: str | None = None
    count: int | None = None
    note: str | None = None
    other: Other | None = None
    stage: str | None = None
    why: str | None = None


def campaign_state(campaign, mode, *, go_live=False):
    """Which row of the spec's table the current campaign is in, or None.

    ``go_live`` is the chrome's flag for a go-live in progress.
    A draft is being tested; a confirmed Production switch that has not
    started (scheduled), or one still preparing, is being activated; live
    mail paused in Production outranks both active and scheduled, because
    resuming is then the Administrator's first job. So does Testing email
    paused on a draft (``testing_paused``, #531), which go-live waits for.
    A campaign that closed while live mail was paused is ``closed_paused``
    until its held messages are resolved, which ends the pause (#527).
    """
    if campaign is None:
        return None
    if campaign.state == "closed" and mode == "production" and campaign.delivery_paused:
        return "closed_paused"
    if campaign.state in CLOSED_STATES:
        return "closed"
    if mode == "production" and campaign.delivery_paused:
        return "paused"
    if campaign.state == "draft" and campaign.delivery_paused and not go_live:
        return "testing_paused"
    if go_live or campaign.state == "scheduled":
        return "activating"
    if campaign.state == "draft":
        return "testing"
    return "active"


def next_steps(
    state,
    menu,
    *,
    test_email=None,
    mail_unknown=None,
    setup_next=None,
    resend=False,
):
    """Home's Next steps for ``state``, as ``Step`` rows.

    ``menu`` is the chrome's menu entries by name (dicts with ``url``,
    ``label``, ``reason`` and ``count``), already filtered by the viewer's
    role. A step whose entry the menu leaves out is left out here too, so
    no one sees a step they may not open. ``test_email`` is the initial
    invitation's current revision (or None), ``mail_unknown`` the
    chrome's count of emails that may not have arrived, and ``setup_next``
    the Campaign setup stepper's first step not done yet (or None), which
    leads the Testing list as Continue campaign setup. ``resend`` says that
    something changed since the sample test (#4020): the card that leads to
    sending it again says so, once.
    """
    if state == "testing_paused":
        # Pause and resume mail first, then the whole Testing list (#531).
        return next_steps("resume", menu) + next_steps(
            "testing",
            menu,
            test_email=test_email,
            setup_next=setup_next,
            resend=resend,
        )
    steps = []
    why = str(SAMPLE_CHANGED) if resend else None
    if setup_next is not None and state == "testing":
        # The Campaign setup stepper's way back in (#1404): Leave campaign
        # setup opens Home, which offers the first step not done yet.
        steps.append(
            Step(
                str(
                    _("Continue campaign setup: %(step)s") % {"step": setup_next.label}
                ),
                setup_next.url,
                why=why if setup_next.key == "mail_test" else None,
            )
        )
        if setup_next.key == "mail_test":
            why = None
    for name in STEPS.get(state, ()):
        if name == "campaign_mail":
            step = _test_email(menu.get("content_catalog"), test_email, why)
        elif name == "mail_problems":
            step = _mail_problems(menu.get("deliveries"), mail_unknown)
        elif name == "ministry_entry":
            step = _ministry_entry(menu.get("ministry_report"))
        elif name in _SECTIONS:
            page, label, fragment = _SECTIONS[name]
            step = _section(menu.get(page), label, fragment)
        else:
            entry = menu.get(name)
            # The menu shows a queue's count only while it is a link.
            counted = entry and entry["url"] and entry.get("count") is not None
            step = entry and Step(
                str(entry["label"]),
                entry["url"],
                entry["reason"],
                entry.get("count"),
                stage=str(count_words(name)) if counted else None,
            )
        if step:
            steps.append(step)
    return steps


def _test_email(catalog, revision, why=None):
    """Preview and test email for the initial invitation, while it can work.

    It hangs below Pages and emails, so it follows that entry: greyed with
    its reason while it is greyed, and offered only when the invitation has
    a current revision to test. ``why`` says why it must be sent again.
    """
    if catalog is None or (catalog["url"] and revision is None):
        return None
    label = str(PAGES["campaign_mail"].label)
    if not catalog["url"]:
        return Step(label, None, catalog["reason"])
    return Step(label, reverse("admin:campaign_mail", args=[revision]), why=why)


def _section(entry, label, fragment):
    """A step named ``label`` for a section of ``entry``'s page, at ``fragment``.

    It follows the page's menu entry: left out without it, and greyed with
    its reason while it is greyed.
    """
    if entry is None:
        return None
    url = entry["url"] and entry["url"] + fragment
    return Step(str(label), url, entry["reason"])


def _ministry_entry(entry):
    """Ministry requests at its To enter by hand Stage, with that Stage's count.

    It follows Ministry requests' menu entry, greyed with its reason as
    that entry is. Only the Administrator's and Staff's lists hold it (a
    Ministry leader never sees the update phase, #1160); when its count
    could not be read (``entry_count`` None), the card shows no number.
    The card's name says what the number counts, so it has no note (#3885).
    """
    if entry is None:
        return None
    url = entry["url"] and f"{entry['url']}?stage={Stage.TO_ENTER_BY_HAND.value}"
    return Step(
        str(_("Ministry requests to enter by hand")),
        url,
        entry["reason"],
        entry.get("entry_count"),
    )


def _mail_problems(deliveries, unknown):
    """Sent mail, filtered to emails that may not have arrived when some are.

    ``unknown`` is the chrome's split count (``delivery_metadata.mode_split``)
    or None. The operating mode's count links Sent mail filtered to that
    mode, which lists exactly those emails; the other mode's, when it has
    some, is a separate link (``Step.other``), never added in (#1576).
    """
    if deliveries is None:
        return None
    label = str(deliveries["label"])
    url = deliveries["url"]
    if not url or not unknown or not (unknown["count"] or unknown["other"]):
        return Step(label, url, deliveries["reason"])
    other = None
    if unknown["other"]:
        other = Other(
            f"{url}?state=needs_review&mode={unknown['other_mode']}",
            unknown["other"],
            _OTHER_NOTES[unknown["other_mode"]],
            _("may not have arrived"),
        )
    if not unknown["count"]:
        return Step(label, url, other=other)
    return Step(
        label,
        f"{url}?state=needs_review&mode={unknown['mode']}",
        count=unknown["count"],
        note=_("may not have arrived"),
        other=other,
    )


class NotLive(NamedTuple):
    """Home's line that the campaign isn't live although its start is near.

    ``start`` is the start date and ``come`` whether it has come; ``step``
    is the going-live notice (``go_live_banner.GoLiveStep``), or None while
    going live was not started.
    """

    start: object
    come: bool
    step: object | None


def not_live(context):
    """Home's "isn't live yet" line for an Administrator, or None (#4019).

    From three days before the start until the end date of a Testing draft
    (``admin_dashboard.campaign_facts``). None before the start date while
    the site gets ready to go live or stops by itself: nobody can do anything
    then, and the page-wide notice says so. From the start date on, the
    campaign is late, so the line stands then too, without a link.
    """
    chrome = context.get("admin_chrome") or {}
    facts = (context.get("dashboard") or {}).get("campaign_facts") or {}
    configuration = context.get("configuration")
    near = facts.get("not_live")
    if not (near and chrome.get("admin") and configuration.mode == "testing"):
        return None
    step = chrome.get("go_live_step")
    if step and not step.waits and not near["come"]:
        return None
    return NotLive(near["start"], near["come"], step)


def home(context):
    """Next steps for the Home template, from its rendering context.

    Reads the chrome (``admin_chrome``: menu sections, the Production
    preparation flag and the outgoing-mail warning count), the dashboard and
    the viewer. Returns None when there is no current campaign or no
    chrome, because Home's campaign panel then says what to do (Create the
    campaign, or why there is none) and there is no next step to list, and
    for anyone but an Administrator, who alone is shown Home (#1726).
    """
    chrome = context.get("admin_chrome") or {}
    dashboard = context.get("dashboard") or {}
    configuration = context.get("configuration")
    principal = context.get("principal")
    if (
        not chrome.get("sections")
        or configuration is None
        or principal is None
        or "administrator" not in principal.roles
    ):
        return None
    state = campaign_state(
        dashboard.get("campaign"), configuration.mode, go_live=chrome.get("go_live")
    )
    if state is None:
        return None
    if state == "activating" and dashboard["campaign"].state == "draft":
        state = "activating_draft"
    menu = {
        entry["name"]: entry
        for section in chrome["sections"]
        for entry in section["items"]
    }
    setup_next = dashboard.get("setup_next")
    if setup_next and setup_next.key == "go_live" and not_live(context):
        # Needs attention already asks for it, and the list has Go live.
        setup_next = None
    return next_steps(
        state,
        menu,
        test_email=dashboard.get("test_email"),
        mail_unknown=chrome.get("delivery_unknown"),
        setup_next=setup_next,
        resend=dashboard.get("sample_resend", False),
    )


# The campaign year's three parts, as the help centre's getting-started guide
# names them (stewardship/ui spec, "Help"), each with what is done in it, and
# which part each campaign state is in. Any other state (a purge) is in no
# certain part.
PHASES = (
    (
        "before",
        _("Before the campaign"),
        _(
            "Choose what the campaign asks, write its pages and emails, plan "
            "its dates and mail, try it in Testing mode, then go live."
        ),
    ),
    (
        "during",
        _("During the campaign"),
        _("Watch the mail go out, follow the responses and do the review work."),
    ),
    (
        "after",
        _("After the campaign"),
        _("Finish the review work, send the reports and get ready for next year."),
    ),
)
_PHASE_OF = {
    "draft": "before",
    "scheduled": "before",
    "active": "during",
    "closed": "after",
    "archived": "after",
}


class GettingStarted(NamedTuple):
    """Home's Getting started card (#2757, compact since #3028): the year's
    parts and the guide.

    ``phases`` are (key, title, summary) rows in order, ``current`` the key of the
    part the current campaign is in (None with no campaign, or none
    certain), and ``guide`` the help centre's address.
    """

    phases: tuple
    current: str | None
    guide: str

    @property
    def here(self):
        """The current part's (key, title, summary) row, or None.

        The compact card shows only this row, with all three parts behind a
        disclosure; with no certain part it names the three on one line.
        """
        return next((row for row in self.phases if row[0] == self.current), None)


def getting_started(campaign):
    """The Getting started card for ``campaign`` (the current one, or None).

    No query: the part comes from the campaign's state, and the guide is
    the help centre (``admin:help``, #2614).
    """
    guide = reverse("admin:help")
    current = _PHASE_OF.get(campaign.state) if campaign is not None else None
    return GettingStarted(PHASES, current, guide)
