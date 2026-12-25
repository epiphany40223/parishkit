"""A campaign's Ministry leader roles (#922), as Campaign settings shows them.

People holding any of a campaign's leader roles in a Ministry, in the promoted
ParishSoft rosters, lead that Ministry. Who that is lives only in SQL
(``stewardship_ministry_leaders_v1``), and so does the default role list
(``stewardship_ministry_leader_roles_v1``): this module reads both through
SQL rather than restating them, and offers the role labels the current
rosters use as choices.
"""

import json

from django.db import connection
from django.utils.translation import ngettext

from .active_roles import roster_roles
from .configuration import MINISTRY_LEADER_ROLES, leader_role_key


def effective_roles(values):
    """The campaign's leader role names: its saved list, or SQL's default."""
    saved = (
        {MINISTRY_LEADER_ROLES: values[MINISTRY_LEADER_ROLES]}
        if MINISTRY_LEADER_ROLES in values
        else {}
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_ministry_leader_roles_v1(%s::jsonb)",
            [json.dumps(saved)],
        )
        value = cursor.fetchone()[0]
    return list(json.loads(value) if isinstance(value, str) else value)


def roster_role_names(roles=None):
    """Distinct role labels on the promoted source's current roster rows.

    From ``roles`` (``active_roles.roster_roles``, read here when not given),
    which reads each label as SQL compares it and leaves out one that could not
    be saved, so every offered checkbox can be. No current source means none.
    """
    return [
        role.label
        for role in (roster_roles() if roles is None else roles)
        if role.label is not None and role.memberships
    ]


def role_choices(selected, roles=None):
    """Form choices, (role name, box label): the selected names, then every
    other current roster label.

    A saved name stays selectable even when no roster uses it now, and keeps
    its saved spelling. The list is sorted case-insensitively. ``roles`` is
    ``active_roles.roster_roles`` when the caller has read it.

    The value is always the name alone. The label adds how many people have
    the role (#3877), 0 for a saved name nobody has; with no roles in the
    data there is nothing to count, so it is the name alone too.
    """
    roles = roster_roles() if roles is None else roles
    people = {
        leader_role_key(role.label): role.people
        for role in roles
        if role.label is not None
    }
    unique = {leader_role_key(name): name for name in selected}
    for name in roster_role_names(roles):
        unique.setdefault(leader_role_key(name), name)
    return [
        (name, _box_label(name, people.get(leader_role_key(name), 0)))
        if roles
        else (name, name)
        for name in sorted(unique.values(), key=lambda name: (name.casefold(), name))
    ]


def _box_label(name, people):
    """A box's words: the role and how many people have it, in any Ministry."""
    return ngettext(
        "%(role)s (%(count)s person)", "%(role)s (%(count)s people)", people
    ) % {"role": name, "count": f"{people:,}"}


def canonical_roles(names):
    """The stored form of a chosen list: sorted case-insensitively, as shown."""
    return sorted(names, key=lambda name: (name.casefold(), name))
