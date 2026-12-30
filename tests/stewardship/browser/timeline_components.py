"""A Family's Timeline as its view renders it, from synthetic records (#477, #1570).

Each page is the real template with the Admin chrome, shaped by the view's
own ``page_context`` from the Timeline unit test records. Besides the
Administrator's page, the fixtures serve the pages its When heading and its
filter bar fetch at the exact addresses they carry (the filter bar's in the
sorted-query form the fixture server also matches), so the script's fetch is
an ordinary page request and the swapped-in region is the real template
output, plus Staff's view (the full timeline with review lines and the
export, but no Mail message links, #1774, #1799) and pages whose Open form
is unavailable.
Every page is the Family hub (#1678) of a campaign with census, Financial and
Ministry stewardship: the header strip, then the Timeline tab, the Family tab
and one tab per Member (slice 2, from the census unit test's response, each
with its Ministry joins and leaves from slice 4), the Financial tab (slice
3) and the Additional tab (slice 4), all
from the ``hub_streams`` unit test's values. The fixtures also serve the hub
at each content tab's own address, which a tab's first choice fetches.
"""

from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import UUID

from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts.actor_names import (
    WHO,
    Actor,
    ActorSentence,
    gone,
)
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports.hub_actions import census_subject
from parishkit.stewardship.reports.hub_streams import (
    financial_tab,
    ministry_rows,
    other_tab,
)
from parishkit.stewardship.reports.timeline_reviews import (
    pledge_words,
    with_markup,
)
from parishkit.stewardship.reports.timeline_views import (
    TimelineQuery,
    page_context,
    timeline_url,
)
from parishkit.stewardship.reports.timelines import Timeline, events
from parishkit.stewardship.web.dates import using

from ..hub_samples import (
    ADDED,
    ANSWERS,
    HOME,
    HOME_ID,
    ITEM,
    METADATA,
    NAMES,
    NAMES_BY_DUID,
    NEW_HOME,
    REQUESTS,
    ROWS,
    census_worklist,
    change,
    family_tab,
    hub_rows,
    other,
    pledge_tab,
    shaped_pledge,
)
from ..hub_samples import hub_shape as shape
from ..response_samples import START
from ..timeline_samples import (
    CAMPAIGN,
    ENGAGEMENT,
    FAMILY,
    FIRST,
    IDENTITY,
    INVITATION,
    RECEIPT,
    REMINDER,
    SECOND,
    TIMELINE,
)
from .automation_components import canonical
from .question_answers_components import QUESTIONS, families

ADMIN = timeline_url(FAMILY)
# The addresses the When heading leads to, as the shared table builds them:
# oldest first, then back to newest first.
OLDEST = ADMIN + "?size=all&sort=when"
NEWEST = ADMIN + "?size=all&sort=-when"
# The address the filter bar's Apply filters sends for Kind Emails, from the
# fixture browser (Pacific): its zone, the table's hidden size and sort, and
# the blank days, as a native GET form sends them, in the order the fixture
# server's fallback sorts them to.
EMAILS = canonical(
    ADMIN
    + "?"
    + urlencode(
        [
            ("zone", "America/Los_Angeles"),
            ("size", "all"),
            ("sort", "-when"),
            ("kind", "emails"),
            ("start", ""),
            ("end", ""),
        ]
    )
)
# The address Apply filters sends for From 2026-10-04 (the day after every
# fixture line, in the Pacific fixture browser) with Through blank.
LATER = canonical(
    ADMIN
    + "?"
    + urlencode(
        [
            ("zone", "America/Los_Angeles"),
            ("size", "all"),
            ("sort", "-when"),
            ("kind", "all"),
            ("start", "2026-10-04"),
            ("end", ""),
        ]
    )
)
STAFF = "/timeline-staff"
UNDESIGNATED = "/timeline-undesignated"
# The Administrator's page in a Testing draft, with Send to the Testing
# recipient (#3235).
LINK_EMAIL = "/timeline-link-email"
# Batch 3 of #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/timeline"
# A pledge Edit's line (#2198): its share method has a short label, which
# the page's cell shows with the full label as tooltip.
_EDIT = pledge_words(
    {"a": "edit", "c": "1300.00", "d": "quarterly", "subject": '{"x": "Bonds"}'},
    {"x": "Other"},
    {"x": "Else"},
)
SHORT_SHARE = with_markup(
    f"{_EDIT}; by staff@example.org", mark_safe(f"{_EDIT.html}; by staff@example.org")
)
# Staff's page (#1774): the fixture's lines plus three review lines, one at
# the second submission's instant (built after it) and the others later.
REVIEWED = Timeline(
    TIMELINE.summary,
    events(
        [INVITATION, REMINDER, RECEIPT],
        [FIRST, SECOND],
        engagement=ENGAGEMENT,
        reviews=[
            (
                SECOND.at,
                "Accepted",
                "Email address for Adams, Ann; by staff@example.org",
            ),
            (SECOND.at + timedelta(hours=1), "Accepted (edited)", SHORT_SHARE),
            (
                SECOND.at + timedelta(hours=2),
                "Handled",
                "Additional information; by staff@example.org",
            ),
        ],
    ),
    ENGAGEMENT,
)
# The review lines' actors by name (#2259): a current user (their Name,
# linked to their Timeline for an Administrator), an address that is no
# user (shown as it is, unlinked) and an account the portal no longer has
# (the page's wording, unlinked).
ACTOR_USER = UUID(int=2259)
ACTOR_LINK = f"/admin/users/{ACTOR_USER}/timeline/"
NAMED = Actor("Administrator, IT", "itadmin@example.org", ACTOR_USER)
ADDRESS = Actor("old.reviewer@example.org", "old.reviewer@example.org")
ACTED = Timeline(
    TIMELINE.summary,
    events(
        [INVITATION, REMINDER, RECEIPT],
        [FIRST, SECOND],
        engagement=ENGAGEMENT,
        reviews=[
            (SECOND.at, "Accepted", ActorSentence(f"Email address; by {WHO}", NAMED)),
            (
                SECOND.at + timedelta(hours=1),
                "Ignored",
                ActorSentence(f"Home phone; by {WHO}", ADDRESS),
            ),
            (
                SECOND.at + timedelta(hours=2),
                "Handled",
                ActorSentence(f"Additional information; by {WHO}", gone()),
            ),
            # A pledge Edit keeps its short-label markup (#2198) and still
            # names its reviewer, linked (#2259).
            (
                SECOND.at + timedelta(hours=3),
                "Updated",
                ActorSentence(
                    f"{_EDIT}; by {WHO}",
                    NAMED,
                    mark_safe(f"{_EDIT.html}; by {WHO}"),
                ),
            ),
        ],
    ),
    ENGAGEMENT,
)
# The same page for an Administrator (who may open users' Timelines) and
# for Staff (who may not: the same words, no link).
ACTORS_ADMIN = "/timeline-actors-admin"
ACTORS_STAFF = "/timeline-actors-staff"
VIEWERS = {
    ACTORS_ADMIN: SimpleNamespace(
        principal=Principal(UUID(int=1), frozenset({"administrator"}))
    ),
    ACTORS_STAFF: SimpleNamespace(
        principal=Principal(UUID(int=2), frozenset({"staff"}))
    ),
}
# The Administrator's page a minute later, with Staff's two review lines
# added: what the table's periodic re-read (#2197) brings in.
LIVE = "/timeline-live"
# A Timeline whose review line names a $99,999.99 pledge (#2258) and the one
# it replaced (#4374), the Details column's longest amounts.
WIDE = "/timeline-wide"
WIDE_TIMELINE = Timeline(
    TIMELINE.summary,
    events(
        [INVITATION, REMINDER, RECEIPT],
        [FIRST, SECOND],
        engagement=ENGAGEMENT,
        reviews=[
            (
                SECOND.at,
                "Accepted (edited)",
                "Pledge; Reviewer's value: $99,999.99, Monthly "
                "(Family's answer: $99,999.99, Quarterly); by "
                "a.reviewer.with.a.long.address@example.org",
            ),
        ],
    ),
    ENGAGEMENT,
)
# A Timeline with an Edit's review line, its decision "Accepted (edited)"
# drawn as Accepted and the Edited chip (#2257).
EDITED = "/timeline-edited"
EDITED_TIMELINE = Timeline(
    TIMELINE.summary,
    events(
        [INVITATION, REMINDER, RECEIPT],
        [FIRST, SECOND],
        engagement=ENGAGEMENT,
        reviews=[
            (
                SECOND.at,
                "Accepted (edited)",
                "Pledge; Reviewer's value: $1,300.00, Monthly; by staff@example.org",
            ),
        ],
    ),
    ENGAGEMENT,
)
UNAVAILABLE = "/timeline-unavailable"
# A Family ParishSoft no longer lists as active and registered, while other
# campaign work holds exports: Open form and the export buttons are
# unavailable, each named by its reason (#1331).
LOCKED = "/timeline-locked"
# The hub's content sections for a campaign with every module (#1678), and
# its census tabs, from the census unit test's response.
HUB = ("family", "members", "financial", "other")
CENSUS = shape(ANSWERS, NAMES, ROWS)
# The census tabs' own addresses, as each tab's link carries them.
CENSUS_TABS = ("family", "member-1", "member-2", "member-7")
TAB = {key: ADMIN + "?tab=" + key for key in (*CENSUS_TABS, "financial", "other")}
# Each content tab's own stream, as ``hub_reads`` gives it for that tab:
# Member 1 has Ministry requests, the other Member tabs none.
STREAMS = {
    "member-1": {"hub_ministry": ministry_rows(REQUESTS, NAMES_BY_DUID)},
    "member-2": {"hub_ministry": ()},
    "member-7": {"hub_ministry": ()},
    "financial": {"hub_financial": financial_tab(shaped_pledge(), METADATA)},
    "other": {
        "hub_other": other_tab(
            other(
                cannot_attend=True,
                item=ITEM,
                text="Please call about the choir",
                disposition="current_actionable",
                follow_up_needed=True,
                followed_up=False,
                questions=families()[2]["answers"],
            ),
            CENSUS.members,
            ministry=True,
            information=True,
            questions=QUESTIONS,
        )
    },
}
# The hub's census once ParishSoft added Member 9 to the Family after it
# opened the form (#2319): a Joined tab, the fifth, served with it chosen.
HUB_JOINED = "/hub-joined"
JOINED = shape(ANSWERS, NAMES, ROWS, [("3", "Ann", "Adams"), ("9", "Ida", "Cole")])
# The Family tab with its row actions (#2064): its home address change as
# Census changes decorates it, To review, then once accepted (the page the
# tab redraws from after Accept; a test serves it at the tab's address).
HUB_ACTIONS = "/hub-actions"
HUB_ACCEPTED = "/hub-actions-accepted"
# The same change put in Conflict by a refresh, with ParishSoft's value now and
# Census changes' line under its stage (#3751).
HUB_CONFLICT = "/hub-actions-conflict"
# Its line names an entered address wider than the Stage column.
LONG_NOTE = (
    "Withdrawn by the Family after it was entered: "
    "maximilian.featherstonehaugh.longname@parish-office.example.org."
)
# The Family tab with a second change, whose values are one short line each
# (the parish emails opt-out), acting: To review, then once accepted.
HUB_SHORT = "/hub-actions-short"
HUB_SHORT_ACCEPTED = "/hub-actions-short-accepted"
SHORT_ID = "11111111-0000-4000-8000-000000000009"
# The Financial tab with its pledge's row actions, the pledge edited (its
# Reviewer's value in the pledge table's column, R46 Part J).
HUB_PLEDGE = "/hub-pledge"
# The same tab with the pledge To review, before a decision.
HUB_PLEDGE_FRESH = "/hub-pledge-fresh"
# The edited pledge with every amount at $99,999.99 (#2258).
HUB_PLEDGE_WIDE = "/hub-pledge-wide"
# The Family tab while the page shows a Testing rehearsal's records
# (#3151): the notice above the tabs, and no row action.
HUB_TESTING = "/hub-testing"
# The Member tab of the Member the Family added, its addition To review with
# its row actions (#3435): the "Adding this Member:" line's decisions.
HUB_NEW_MEMBER = "/hub-new-member"
# The same tab drawn while the campaign was held: no action, so no dialog.
HUB_NEW_MEMBER_HELD = "/hub-new-member-held"
# The answers every hub page is drawn with, named in its head, which its
# in-place reads send back (web/drawn_answers.py, #3151).
DRAWN = "0123456789abcdef"
HOME_CHANGE = {
    "id": HOME_ID,
    "entity_kind": "family",
    "entity_key": "1234",
    "field": "home_address",
    "handling": "manual",
    "baseline_available": True,
    "baseline_value": HOME,
    "current_available": True,
    "current_value": HOME,
    "submitted_value": NEW_HOME,
    "member_name": None,
}


# The addition of the Member the Family added, as Census changes reads it.
NEW_MEMBER_CHANGE = {
    "id": "11111111-0000-4000-8000-000000000008",
    "entity_kind": "proposed_member",
    "entity_key": ADDED,
    "field": "new_member",
    "handling": "manual",
    "baseline_available": False,
    "baseline_value": None,
    "current_value": None,
    "submitted_value": ANSWERS["proposed_members"][ADDED],
    "member_name": "Adams, Zed",
}


def acting(**values):
    """The hub's census with the Family tab's home address change acting."""
    return family_tab(census_worklist(HOME_CHANGE | values))


def short_change(**values):
    """The hub's census with its Family tab's opt-out change acting too."""
    fields = change("family", "1234", "email_opt_out", True, False, id=SHORT_ID)
    family = ANSWERS["family"] | {"email_opt_out": True}
    census = shape(ANSWERS | {"family": family}, NAMES, [*hub_rows(), fields])
    source = {"current_available": True, "current_value": False, "member_name": None}
    worklist = census_worklist(HOME_CHANGE, fields | source | values)
    return replace(census, family=census_subject(census.family, worklist))


def new_member_tab(mutable=True):
    """The hub's census with the added Member's addition acting (offering
    nothing without ``mutable``), and that Member's tab key."""
    census = shape(ANSWERS, NAMES, hub_rows())
    added = next(m for m in census.members if m.entity == ("proposed_member", ADDED))
    worklist = census_worklist(
        NEW_MEMBER_CHANGE, prefix=f"hub-{added.key}-census", mutable=mutable
    )
    acted = census_subject(added, worklist)
    members = tuple(acted if m is added else m for m in census.members)
    return replace(census, members=members), added.key


# The export form's values, as the view's ``export_context`` gives them.
EXPORT = {
    "url": "/timeline-export",
    "request_key": UUID(int=99),
    "timezones": ["America/Los_Angeles", "America/New_York", "UTC"],
    "mutable": True,
}


# The hub's Family with a Registration date (#3306); the Timeline's has none.
DATED = replace(IDENTITY, registered=date(2001, 5, 6))


def render(context, admin, timeline, *, identity=IDENTITY, **options):
    """One Timeline page for ``timeline``, shaped by the view's own context."""
    shaped = page_context(
        CAMPAIGN, FAMILY, identity, timeline, START + timedelta(days=1), **options
    )
    return render_to_string(
        "stewardship/timeline.html", context | {"admin_chrome": admin} | shaped
    )


def components(context, admin):
    """The Administrator's page, its sorts and filters, Staff's and unavailable ones."""
    pages = {
        ADMIN: (TIMELINE, {"full": True}),
        OLDEST: (TIMELINE, {"full": True, "values": {"size": "all", "sort": "when"}}),
        NEWEST: (TIMELINE, {"full": True, "values": {"size": "all", "sort": "-when"}}),
        EMAILS: (
            TIMELINE,
            {
                "full": True,
                "query": TimelineQuery("emails"),
                "values": {"size": "all", "sort": "-when"},
            },
        ),
        LATER: (
            TIMELINE,
            {
                "full": True,
                "query": TimelineQuery(start="2026-10-04", zone="America/Los_Angeles"),
                "values": {"size": "all", "sort": "-when"},
            },
        ),
        # Staff see the full timeline and export it (#1774, #1799) but may
        # not open Mail message pages.
        STAFF: (REVIEWED, {"full": True, "mail_links": False}),
        # Staff without the Family pledges designation (#4046).
        UNDESIGNATED: (
            REVIEWED,
            {"full": True, "mail_links": False, "show_codes": False},
        ),
        WIDE: (WIDE_TIMELINE, {"full": True}),
        EDITED: (EDITED_TIMELINE, {"full": True}),
        ACTORS_ADMIN: (ACTED, {"full": True}),
        ACTORS_STAFF: (ACTED, {"full": True, "mail_links": False}),
        LIVE: (REVIEWED, {"full": True}),
        UNAVAILABLE: (
            TIMELINE,
            {"full": True, "current": False},
        ),
        LOCKED: (
            TIMELINE,
            {"full": True, "eligible": False, "export": EXPORT | {"mutable": False}},
        ),
    }
    pages[LINK_EMAIL] = (
        TIMELINE,
        {"full": True, "link_email": {IDENTITY.duid: None}},
    )
    pages |= {
        path: (
            TIMELINE,
            {"full": True, "parameters": {"tab": key}, "identity": DATED}
            | STREAMS.get(key, {}),
        )
        for key, path in TAB.items()
    }
    pages |= {
        path: (
            TIMELINE,
            {
                "full": True,
                "parameters": {"tab": "family"},
                "census": census,
                "edit_today": "2054-10-05",
            },
        )
        for path, census in (
            (HUB_ACTIONS, acting()),
            (HUB_ACCEPTED, acting(decision="approved")),
            (
                HUB_CONFLICT,
                acting(
                    execution="conflict",
                    shaped={"refresh_conflict": True, "entry_note": LONG_NOTE},
                ),
            ),
            (HUB_SHORT, short_change()),
            (HUB_SHORT_ACCEPTED, short_change(decision="approved")),
        )
    }
    pages[HUB_JOINED] = (
        TIMELINE,
        {"full": True, "parameters": {"tab": "member-5"}, "census": JOINED},
    )
    pages[HUB_TESTING] = (
        TIMELINE,
        {"full": True, "parameters": {"tab": "family"}, "testing": True},
    )
    for path, mutable in ((HUB_NEW_MEMBER, True), (HUB_NEW_MEMBER_HELD, False)):
        added, key = new_member_tab(mutable)
        pages[path] = (
            TIMELINE,
            {
                "full": True,
                "parameters": {"tab": key},
                "census": added,
                "edit_today": "2054-10-05",
            },
        )
    pages |= {
        path: (
            TIMELINE,
            {"full": True, "parameters": {"tab": "financial"}, "hub_financial": tab},
        )
        for path, tab in (
            (HUB_PLEDGE, pledge_tab()),
            (HUB_PLEDGE_FRESH, pledge_tab(fresh=True)),
            (HUB_PLEDGE_WIDE, pledge_tab(wide=True)),
        )
    }
    # Batch 3 of #3196: the Administrator's page drawn with its Help control.
    pages[HELP_PAGE] = pages[ADMIN]
    helped = admin | {"page_help": rendering.topic_url("timeline")}
    responses = {}
    with using("us_long"):
        for path, (timeline, options) in pages.items():
            # Administrators and Staff both may see Family codes.
            options = {
                "show_codes": True,
                "export": EXPORT,
                "mail_links": True,
                "sections": HUB,
                "census": CENSUS,
                "ministry": True,
                "answers_scope": DRAWN,
            } | options
            # The actor pages carry their viewer, whose role decides the
            # actor links (#2259); the others carry none, as before.
            viewer = {"request": VIEWERS[path]} if path in VIEWERS else {}
            chrome = helped if path == HELP_PAGE else admin
            responses[path] = (
                "text/html",
                render(context | viewer, chrome, timeline, **options),
            )
    return responses
