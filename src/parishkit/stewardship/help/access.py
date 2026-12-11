"""Who may open a page, and so who sees the help topics of it.

Presentation only, as the menu is: it grants nothing, and every page still
makes its own check. A menu entry's page has the entry's capability
(``admin_navigation.MENU``), and ``CHECKS`` says what the pages outside the
menu check. A page in neither counts as an Administrator's, so a new page
under a Staff entry is offered to nobody else until its check is read and
listed here.
"""

from functools import cache
from uuid import UUID

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import (
    Capability,
    Principal,
    allows,
    role_level,
)
from parishkit.stewardship.accounts.users_schema import ROLE_LEVELS

# What the pages outside the menu check, as their views do: a capability, or
# the menu entry whose check they share. None means anyone who may sign in.
# The report pages' views check CAMPAIGN_REPORT or the Staff role, which are
# the same people's. A leader reaches only the exports of Ministry requests.
CHECKS = {
    "index": None,
    "daily_digest_snapshot": Capability.CAMPAIGN_REPORT,
    "help": None,
    "help_topic": None,
    "information_item": "information_queue",
    "ministry_followup_item": Capability.MINISTRY_FOLLOWUP,
    "report_email_send": Capability.CAMPAIGN_REPORT,
    "report_email_send_item": Capability.CAMPAIGN_REPORT,
    "report_export": Capability.MINISTRY_REPORT,
    "reports": "response_dashboard",
    "review_wizard_page": "review_wizard",
    "timeline": Capability.CAMPAIGN_REPORT,
    "weekly_digest_item": Capability.CAMPAIGN_REPORT,
    "weekly_digest_snapshot": Capability.CAMPAIGN_REPORT,
}
ENTRIES = {entry.name: entry for entry in navigation.MENU}


def _holds(principal, capability):
    """Whether ``principal`` holds ``capability``, or does in a Ministry it leads."""
    return allows(principal, capability) or any(
        allows(principal, capability, ministry_id=duid) for duid in principal.ministries
    )


def may_open(principal, key):
    """Whether ``principal`` may open the page ``key``, by role and Ministries.

    The page may still be unavailable just now (the menu greys it out), which
    does not hide its help.
    """
    entry = ENTRIES.get(key)
    if entry is not None:
        if entry.any_of:
            return any(may_open(principal, name) for name in entry.any_of)
        return _holds(principal, entry.capability)
    check = CHECKS.get(key, Capability.CONFIGURE)
    if check is None:
        return bool(principal.roles)
    if isinstance(check, Capability):
        return _holds(principal, check)
    return may_open(principal, check)


def reader(role, *, leads=True, pledges=True):
    """A stand-in for everyone who reads help as ``role``.

    A Ministry leader who leads no Ministry (``leads`` False) opens no page
    of the requests, so reads help as another kind of reader. A Staff
    reader holds the Family pledges designation (#3018) unless ``pledges``
    is False, so the roles a page names include Staff who may be
    designated.
    """
    leads = leads and role == "ministry_leader"
    return Principal(
        UUID(int=1),
        frozenset({role}),
        frozenset({1} if leads else ()),
        pledges=pledges and role == "staff",
    )


def reader_of(principal):
    """The stand-in ``principal`` reads help as, or None with no Admin role.

    It holds no identity, so what is drawn for it is the same for everyone
    with that role and the same designation, and can be kept.
    """
    role = role_level(principal.roles)
    if not role:
        return None
    return reader(role, leads=bool(principal.ministries), pledges=principal.pledges)


@cache
def page_roles(key):
    """The roles that may open the page ``key`` (a leader leads some Ministry).

    Staff counts when designated Staff may open it (#3018).
    """
    return frozenset(role for role in ROLE_LEVELS if may_open(reader(role), key))


def sees(principal, topic):
    """Whether ``principal`` sees ``topic``: its roles, and a page they may open.

    A topic of no page (the getting-started guide, the glossary) is for its
    roles alone.
    """
    return role_level(principal.roles) in topic.roles and (
        not topic.pages or any(may_open(principal, page.key) for page in topic.pages)
    )


def visible(principal, topics):
    """The topics ``principal`` sees, in the order given."""
    return [topic for topic in topics if sees(principal, topic)]
