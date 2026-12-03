"""``ministries leaders``: the Ministries page's Leaders tabs (#2523).

Reads through the page's own pieces, so the tabs and the command cannot
drift: the page's state and users (``ministry_views._state`` and
``page_people``), the leaders through the one definer under the command's
own session (``ministry_leaders.read_leader_list``, which checks the session
itself and records ``ministry_leaders_listed`` by count, as for a tab), and
the rows (``ministry_views.tab_rows``) in the table's default order. Admits
passively with ``MANAGE_USERS`` (Administrators only, as the tabs), so any
session scope reads. Prints no Ministry DUID and no open requests
(Administrator, 2026-12-02).
"""

from dataclasses import dataclass
from uuid import UUID

from .admin_reads import NotAvailable, ReadModel, _admit, _held, _recheck

NO_CAMPAIGN = (
    "Nobody leads a Ministry now, because there is no current campaign that "
    "asks about Ministries."
)


@dataclass(frozen=True)
class MinistryLeaders(ReadModel):
    """One leaders tab's rows; the other tab's member is None.

    ``leaders`` holds each leader's ``name``, ``member_duid``, ``email``
    (None without a usable one), ``role`` (None for a leader who is not a
    user), ``last_login``, ``status`` (the page's words) and the
    ``ministries`` they lead, by name. ``ministries`` (``--by-ministry``)
    holds each of the campaign's Ministries: its ``name``, ``leaders`` (each
    ``name`` and ``status``, as the tab) and the page's ``note``, if any.
    """

    version: str
    campaign_id: UUID
    leaders: list | None
    ministries: list | None


def leaders_model(version, campaign_id, rows, *, by_ministry):
    """The document of one tab's rows (``ministry_views.tab_rows``)."""
    leaders = ministries = None
    if by_ministry:
        ministries = [
            {
                "name": row["name"],
                "leaders": [
                    {"name": str(leader["name"]), "status": str(leader["status"])}
                    for leader in row["leaders"]
                ],
                "note": None if row["note"] is None else str(row["note"]),
            }
            for row in rows
        ]
    else:
        leaders = [
            {
                "name": str(row["name"]),
                "member_duid": row["member_duid"],
                "email": row["email"],
                "role": row["role"],
                "last_login": row["last_login"],
                "status": str(row["status"]),
                "ministries": row["ministry_names"],
            }
            for row in rows
        ]
    return MinistryLeaders(
        version=version,
        campaign_id=campaign_id,
        leaders=leaders,
        ministries=ministries,
    )


def read_leaders(caller, service, *, by_ministry):
    """``ministries leaders``: the Leaders tab, or Leaders by Ministry.

    No current campaign that asks about Ministries is ``not_available``,
    after the session recheck, and reads no leader. A session the definer
    refuses is reported as an ended session, as ``users import-leaders``
    reports it.
    """
    from .accounts.ministry_leaders import (
        LEADER_SORTING,
        MINISTRY_SORTING,
        LeaderListRefused,
        read_leader_list,
    )
    from .accounts.ministry_views import (
        _state,
        asks_about_ministries,
        page_people,
        tab_rows,
    )
    from .accounts.policy import Capability
    from .admin_users import _lookup_refused
    from .campaigns.work_locks import read_transaction

    def step():
        """The page's state and users, from one snapshot."""
        actor = _admit(caller, service.store, Capability.MANAGE_USERS)
        with read_transaction():
            return actor, _state(service), page_people(service)

    actor, (configuration, _current, catalog, campaign), people = _held(step)
    if not asks_about_ministries(campaign):
        _recheck(caller, service.store, actor, Capability.MANAGE_USERS)
        raise NotAvailable(NO_CAMPAIGN)
    # Outside the snapshot: the definer writes its own audit event.
    try:
        listed = read_leader_list(caller.session.session_key)
    except LeaderListRefused:
        _lookup_refused(caller, service)
    sorting = MINISTRY_SORTING if by_ministry else LEADER_SORTING
    rows = tab_rows(
        "by-ministry" if by_ministry else "leaders", listed, catalog, people
    )
    model = leaders_model(
        configuration.active_configuration.digest,
        configuration.current_campaign_id,
        sorting.sort_rows(rows, sorting.default),
        by_ministry=by_ministry,
    )
    _recheck(caller, service.store, actor, Capability.MANAGE_USERS)
    return model
