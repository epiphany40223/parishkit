"""Which ParishSoft Ministry roles count as active in a Ministry (#3369).

The source marks each roster row ``current`` by its dates alone, when a
snapshot is loaded. A campaign may also say that some roles don't count: its
``ministry_inactive_roles`` (``campaigns.configuration``), read each time, so a
change works on the snapshot already there. A Member is in a Ministry while one
of their current memberships there has a role that counts.

``role_counts`` is the rule, and SQL's ``stewardship_ministry_role_counts_v1``
(frozen migration 0253) is the same one. Whatever asks whether a Member is in a
Ministry goes through one of the two; ``tests/stewardship/database/
test_active_roles_postgresql.py`` finds a reader that does not, and checks that
the two agree. The rest of this module is what Campaign settings shows.
"""

import json
from dataclasses import dataclass

from django.db import connection
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from parishkit.config import ConfigError
from parishkit.stewardship.schema_primitives import text

from .configuration import (
    MINISTRY_INACTIVE_ROLES,
    ROLE_NAME_LIMIT,
    leader_role_label,
    ministry_role_key,
)

NO_ROLE = _("No role given")
# The posted value of the No role given box. No role name can be it, and
# ``ministry_role_key`` reads it as no role, as it reads a blank role.
NO_ROLE_VALUE = " "


def inactive_keys(values):
    """The role keys that don't count in a campaign's ``values``; None is no role."""
    return frozenset(
        ministry_role_key(name) for name in values.get(MINISTRY_INACTIVE_ROLES) or ()
    )


def role_counts(row, inactive):
    """Whether a roster row's role counts as active: the rule.

    ``inactive`` is ``inactive_keys`` of the campaign. The caller asks
    separately whether the row's dates make it current.
    """
    return ministry_role_key(row.get("ministryRoleName")) not in inactive


def saveable(name):
    """Whether a role name can be saved in a campaign's configuration."""
    try:
        text(name, ROLE_NAME_LIMIT)
    except ConfigError:
        return False
    return True


@dataclass(frozen=True)
class RosterRole:
    """A role in the latest ParishSoft data: None for no role, else its label.

    ``memberships`` counts its current memberships, in every Ministry, and
    ``people`` the different Members who hold them.
    """

    label: str | None
    memberships: int
    people: int


# The promoted source's roster rows, with ``doc`` and its role's text.
ROSTER = """
FROM stewardship_source_current pointer
JOIN stewardship_snapshot_roster rm ON rm.snapshot_id=pointer.snapshot_id
JOIN stewardship_source_roster roster ON roster.id=rm.payload_id
CROSS JOIN LATERAL (SELECT roster.canonical::jsonb AS doc OFFSET 0) parsed
CROSS JOIN LATERAL (SELECT CASE
    WHEN jsonb_typeof(parsed.doc->'ministryRoleName')='string'
    THEN parsed.doc->>'ministryRoleName' END AS role) named
"""
IS_CURRENT = "parsed.doc->'current'='true'::jsonb"


def roster_roles():
    """Every role in the latest ParishSoft data (``merge_roles``), or none."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT named.role, count(*) FILTER (WHERE {IS_CURRENT}), "
            f"array_agg(DISTINCT roster.member_key) FILTER (WHERE {IS_CURRENT}) "
            f"{ROSTER} GROUP BY named.role"
        )
        return merge_roles(cursor.fetchall())


def merge_roles(rows):
    """One ``RosterRole`` for each role of ``rows``.

    A row is (role text, memberships, the keys of the Members who hold them,
    or None for none). Sorted, no role last. Names that compare alike are one
    role, with their whitespace collapsed (``leader_role_label``) and spelled
    as the first in sorted order; a Member with two spellings of it is one
    person, so the keys are joined, not their numbers added. A name that cannot
    be saved, such as one over the length cap, is left out, so every box can be
    saved: it always counts.
    """
    spelled, counted, holders = {}, {}, {}
    for role, memberships, members in rows:
        key = ministry_role_key(role)
        label = leader_role_label(role) if key else None
        if label is not None and not saveable(label):
            continue
        spelled[key] = min(spelled.get(key, label), label) if label else None
        counted[key] = counted.get(key, 0) + memberships
        holders.setdefault(key, set()).update(members or ())
    return sorted(
        (
            RosterRole(label, counted[key], len(holders[key]))
            for key, label in spelled.items()
        ),
        key=lambda role: _order(role.label),
    )


def _order(name):
    """The order role names are shown and saved in: by name, no role last."""
    return (name is None, (name or "").casefold(), name or "")


def affected(stopped, started):
    """What a change touches in the latest data: (memberships, Members) twice.

    For the role keys that stop counting, then for those that start to.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT named.role, roster.member_key, count(*) {ROSTER} "
            f"WHERE {IS_CURRENT} GROUP BY named.role, roster.member_key"
        )
        rows = cursor.fetchall()
    result = []
    for keys in (stopped, started):
        found = [row for row in rows if ministry_role_key(row[0]) in keys]
        result.append((sum(row[2] for row in found), len({row[1] for row in found})))
    return tuple(result)


# --- The setting's boxes ---------------------------------------------------


@dataclass(frozen=True)
class RoleBox:
    """One checkbox: the saved name (None for no role), its label, its tick."""

    name: str | None
    label: str
    counts: bool

    @property
    def value(self):
        """What the box posts."""
        return NO_ROLE_VALUE if self.name is None else self.name


def role_boxes(values, roles):
    """The boxes for a campaign's ``values`` over ``roles`` (``roster_roles``).

    One for each role in the data, then each saved one the data no longer has,
    so it can be ticked again; a saved name keeps its saved spelling.
    """
    inactive = {
        ministry_role_key(name): name
        for name in values.get(MINISTRY_INACTIVE_ROLES) or ()
    }
    counted = {ministry_role_key(role.label): role for role in roles}
    names = {key: role.label for key, role in counted.items()} | inactive
    return [
        RoleBox(
            name,
            _box_label(name, counted[key].memberships if key in counted else 0),
            key not in inactive,
        )
        for key, name in sorted(names.items(), key=lambda item: _order(item[1]))
    ]


def _box_label(name, memberships):
    """A box's words: the role and how many memberships have it."""
    return ngettext(
        "%(role)s (%(count)s membership)",
        "%(role)s (%(count)s memberships)",
        memberships,
    ) % {"role": NO_ROLE if name is None else name, "count": f"{memberships:,}"}


def chosen(boxes, offered, ticked):
    """The names to save as inactive, from a posted form.

    ``offered`` are the values of the boxes the page drew and ``ticked`` those
    sent ticked. A box the page did not draw (a role that came with a
    ParishSoft refresh since, or a page from before this setting) was no
    choice of the reader's, so it stays as it is.
    """
    drawn = {ministry_role_key(value) for value in offered}
    kept = {ministry_role_key(value) for value in ticked}
    return [
        box.name
        for box in boxes
        if (
            ministry_role_key(box.name) not in kept
            if ministry_role_key(box.name) in drawn
            else not box.counts
        )
    ]


def posted_values(sent):
    """The values in the page's hidden list of drawn boxes, else none."""
    try:
        values = json.loads(sent or "[]")
    except (ValueError, RecursionError):
        return []
    if type(values) is not list:
        return []
    return [value for value in values if type(value) is str]


def role_words(names):
    """Saved role names in a sentence or a list, as the boxes name them."""
    return ", ".join(str(NO_ROLE) if name is None else name for name in names)


def inactive_words(names):
    """The setting in words, for the review: which roles count."""
    if not names:
        return str(_("All roles"))
    return str(_("All except %(roles)s") % {"roles": role_words(names)})


def change_notes(before, after):
    """What a reviewed change of the setting touches, a sentence a direction.

    ``before`` and ``after`` are the saved names. Empty when nothing changed.
    """
    old = {ministry_role_key(name): name for name in before or ()}
    new = {ministry_role_key(name): name for name in after or ()}
    stopped = [name for key, name in new.items() if key not in old]
    started = [name for key, name in old.items() if key not in new]
    if not stopped and not started:
        return []
    touched = affected(new.keys() - old.keys(), old.keys() - new.keys())
    notes = []
    for names, words, (memberships, members) in (
        (stopped, _("No longer counts as active: %(roles)s"), touched[0]),
        (started, _("Counts as active again: %(roles)s"), touched[1]),
    ):
        if names:
            notes.append(
                "{} {}.".format(
                    words % {"roles": role_words(names)},
                    _touched_words(memberships, members),
                )
            )
    notes.append(str(OPEN_ANSWERS))
    return notes


def _touched_words(memberships, members):
    """How many current memberships and Members have the roles named before it."""
    held = ngettext("%(count)s membership", "%(count)s memberships", memberships) % {
        "count": f"{memberships:,}"
    }
    people = ngettext("%(count)s Member", "%(count)s Members", members) % {
        "count": f"{members:,}"
    }
    return _("(%(memberships)s of %(members)s)") % {
        "memberships": held,
        "members": people,
    }


OPEN_ANSWERS = _(
    "From their next visit, Families are asked only about the Ministries their "
    "Members are active in, and are offered the others to join. A form open now "
    "can still be submitted. A new choice to join or stop a Ministry, or to take "
    "back such a request, is left out if this changes whether the Member is in it, "
    "and the Thank You page says so. "
    "Nothing a Family already sent is deleted: their requests stay on Ministry "
    "requests. A stop marked Entered by hand becomes Confirmed at the next "
    "refresh once no role that counts is left."
)
