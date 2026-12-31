"""Finish the campaign (#527), with its production template and real menu.

``PATH`` is the page on a closed campaign with work left in most rows and one
count that could not be read; ``LATER`` is the same page once most of it is
done, for the re-read on return. ``RUNNING`` is any page while the campaign
still runs, so the menu greys the entry out with its reason; ``CLOSE_FAILED`` is
one after its end, whose closing task failed. The rows are
built by the page's own ``checklist``.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_context, admin_navigation, review_work
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.pipeline import Stage, Stream
from parishkit.stewardship.reports.archive_exports import LATE_TODAY, ArchiveOffer
from parishkit.stewardship.web.review_worklist import NOT_SEEN

PATH = "/finish-campaign"
LATER = "/finish-campaign-later"
RUNNING = "/finish-campaign-running"
CLOSE_FAILED = "/finish-campaign-close-failed"
ADMINISTRATOR = frozenset({"administrator", "staff", "ministry_leader"})
COPIED = datetime(2054, 11, 3, 15, 30, tzinfo=UTC)
FACTS = {
    "mismatched": COPIED,
    "changed_pledges": 12,
    "held": {"held": 4, "queued": 11, "undecided": 0},
    "uncertain": {"count": 3, "mode": "production"},
    "reports": 1,
    # The longest line that the archive's row can have.
    "archive": {
        "answered": True,
        "at": COPIED,
        "by": None,
        "changed": True,
        "offer": ArchiveOffer(LATE_TODAY),
    },
    "lists": frozenset(),
    "backup": None,
    "setup_file": {
        "at": None,
        "by": None,
        "changed": False,
        "no_room": [("Guide to planned giving.pdf", "9.5 MB")],
        "missing": [],
        "lost": 0,
        "unused": 3,
        "people": 2,
        "notices": [
            (
                "Family welcome",
                "a telephone number (“202-555-0199”), a date (“February 8”), "
                f"a link to this site (“/files/{'a' * 43}”)",
            ),
            ("Reminder: Please respond", "an email address"),
        ],
    },
    # The longest line that the memberships' row can have.
    "renewals": {
        "count": 2412,
        "ended": 1203,
        "ends": date(2055, 9, 30),
        "undecided": 12,
        "others": {"count": 1203, "before": date(2056, 9, 30)},
    },
}
DONE = {
    "mismatched": COPIED,
    "changed_pledges": 0,
    "held": {"held": 0, "queued": 0, "undecided": 0},
    "uncertain": {"count": 0, "mode": "production"},
    "reports": 0,
    "archive": {
        "answered": True,
        "at": COPIED,
        "by": "Maximiliana Exampleton-Synthetic",
        "changed": False,
        "offer": None,
    },
    "lists": frozenset(),
    "backup": {
        "problem": None,
        "kind": "uploaded",
        "message": "The newest backup was copied to Google Drive.",
        "at": COPIED,
    },
    "setup_file": {
        "at": COPIED,
        "by": "Maximiliana Exampleton-Synthetic",
        "changed": False,
        "no_room": [("Guide to planned giving.pdf", "9.5 MB")],
        "missing": [],
        "lost": 0,
        "unused": 3,
        "people": 2,
        "notices": [
            (
                "Family welcome",
                "a telephone number (“202-555-0199”), a date (“February 8”), "
                f"a link to this site (“/files/{'a' * 43}”)",
            ),
            ("Reminder: Please respond", "an email address"),
        ],
    },
    "renewals": {
        "count": 0,
        "ended": 0,
        "ends": None,
        "undecided": 0,
        "others": {"count": 0, "before": date(2056, 9, 30)},
    },
}


def _campaign(state):
    """A campaign with every module, in ``state``."""
    return SimpleNamespace(
        pk=UUID(int=527),
        state=state,
        ever_active=True,
        structural_locked=True,
        active_configuration=SimpleNamespace(
            values={"modules": ["financial", "ministry", "census"]},
            name="Stewardship 2027",
            ends_at=datetime(2154, 11, 10, tzinfo=UTC),
        ),
    )


def _chrome(admin, state, *, page, waiting=0, failed=False):
    """The Admin chrome on ``page`` while the campaign is in ``state``, with
    ``waiting`` census changes To review; ``failed``: its close failed."""
    campaign = _campaign(state)
    if failed:
        campaign.active_configuration.ends_at = datetime(2020, 11, 10, tzinfo=UTC)
        campaign._stewardship_close_failed = UUID(int=4074)
    items = admin_context._navigation_items(
        Principal(UUID(int=1), ADMINISTRATOR),
        True,
        campaign,
        SimpleNamespace(mode="production"),
        parishsoft_data=True,
    )
    match = SimpleNamespace(
        url_name=page, namespace=admin_navigation.NAMESPACE, kwargs={}
    )
    sections, breadcrumbs = admin_navigation.build(match, items)
    for section in sections:
        for entry in section["items"]:
            entry["stages"] = {}
            if entry["name"] == "census_changes" and waiting:
                entry["stages"] = {Stage.TO_REVIEW.value: waiting}
    return admin | {
        "admin": True,
        "sections": sections,
        "breadcrumbs": breadcrumbs,
        "entries": {item.name: item for item in items},
    }


def components(context, admin):
    """The page with work left, later, and its greyed menu entry."""
    empty = {view.stream: {} for view in review_work.STREAMS} | {"leader": None}
    busy = empty | {Stream.FINANCIAL: {Stage.TO_ENTER_BY_HAND.value: 1203, NOT_SEEN: 2}}

    def page(waiting, counts, facts):
        """The page with these counts."""
        return (
            "text/html",
            render_to_string(
                "stewardship/finish-campaign.html",
                context
                | {
                    "admin_chrome": _chrome(
                        admin, "closed", page="finish_campaign", waiting=waiting
                    ),
                    "review": {"counts": counts},
                    "facts": facts,
                },
            ),
        )

    def running(failed):
        """Any page before the campaign is closed."""
        body = render_to_string(
            "stewardship/finish-campaign.html",
            context
            | {
                "admin_chrome": _chrome(admin, "active", page="index", failed=failed),
                "review": {"counts": empty},
                "facts": DONE,
            },
        )
        return "text/html", body

    return {
        PATH: page(3, busy, FACTS),
        LATER: page(0, empty, DONE),
        RUNNING: running(False),
        CLOSE_FAILED: running(True),
    }
