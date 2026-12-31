"""Next year's starting file held against the new site's ParishSoft data (#527).

``compare`` takes the setup that ``campaign_setup_reader.read`` gave and says which
of its Ministries, funds, Family groups and roles are still there. Apart from the
reading, so that a page can ask again once ParishSoft was read; like it, no query.
"""

from dataclasses import dataclass, field

from django.utils.translation import gettext as _

from parishkit.stewardship.campaigns.campaign_families import (
    NO_GROUP,
    PRESETS,
    missing_groups,
)
from parishkit.stewardship.campaigns.configuration import (
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
    ministry_role_key,
)
from parishkit.stewardship.source.catalog_names import (
    clean_ministry_name,
    fund_display_name,
)

from .campaign_setup_reader import LABELS, named_lines, row_numbers, shown_name


@dataclass(frozen=True)
class ParishSoft:
    """The new site's ParishSoft data that a setup is held against.

    Names by number as ParishSoft sends them, and every role that a membership
    has (None for a membership without one).
    """

    ministries: dict = field(default_factory=dict)
    funds: dict = field(default_factory=dict)
    family_groups: dict = field(default_factory=dict)
    roles: tuple = ()


@dataclass(frozen=True)
class Compared:
    """How a setup's ParishSoft choices stand on the new site.

    ``numbers`` are those of ``ministries``, ``funds``, ``comparison_funds`` and
    ``family_groups`` that have the same number and name here, so a form may tick
    them. ``gone`` names the others, with what ParishSoft has instead. ``others``
    are the Ministries and the funds for pledges that ParishSoft has and last
    year's campaign didn't choose, for the modules that are on; the file can't say
    which of them are new. ``families`` is whether the Families rule can be used as
    it is.
    """

    numbers: dict
    gone: tuple
    others: tuple
    families: bool


def compare(setup, source):
    """The ``Compared`` of a checked setup and the site's ``ParishSoft`` data.

    Apart from ``read``, so that a page can ask again once ParishSoft was read.
    """
    campaign = setup["campaign"]
    financial = campaign["financial"] or {"funds": [], "comparison_funds": []}
    rule = campaign.get("families")
    funds = {n: fund_display_name(n, name) for n, name in source.funds.items()}
    groups = source.family_groups | {NO_GROUP["id"]: NO_GROUP["name"]}
    ministries = {
        n: clean_ministry_name(n, name)[0] for n, name in source.ministries.items()
    }
    # Each choice: its key, what it is called, its rows, today's names, and what a
    # row is called whose name the old site didn't know.
    fund, group = _("Fund %(number)s"), _("Family group %(number)s")
    choices = (
        (
            "ministries",
            LABELS["ministries"],
            campaign["ministries"],
            ministries,
            _("Ministry %(number)s"),
        ),
        ("funds", _("Pledge funds"), financial["funds"], funds, fund),
        (
            "comparison_funds",
            _("Comparison financial period funds"),
            financial["comparison_funds"],
            funds,
            fund,
        ),
        (
            "family_groups",
            LABELS["families"],
            (rule or {}).get("family_groups", []),
            groups,
            group,
        ),
    )
    modules = {"ministries": "ministry", "funds": "financial"}
    numbers, gone, others = {}, [], []
    for key, label, rows, names, unnamed in choices:
        same = [row for row in rows if names.get(row["number"], ()) == row["name"]]
        numbers[key] = row_numbers(same)
        away = (
            _("%(old)s (no longer in ParishSoft, or inactive there)")
            if names is funds
            else _("%(old)s (no longer in ParishSoft)")
        )
        words = [_moved(row, names, unnamed, away) for row in rows if row not in same]
        gone.append((label, words))
        if modules.get(key) in campaign["modules"]:
            chosen = {row["number"] for row in rows}
            rest = [name for number, name in names.items() if number not in chosen]
            others.append((label, sorted(rest, key=str.casefold)))
    if rule and rule["rule"] in PRESETS:
        missing = missing_groups({"rule": rule["rule"]}, source.family_groups)
        gone.append((LABELS["families"], [one["name"] for one in missing]))
    here = {ministry_role_key(role) for role in source.roles}
    for key in (MINISTRY_LEADER_ROLES, MINISTRY_INACTIVE_ROLES):
        roles = [role for role in campaign.get(key, []) if role is not None]
        away = [role for role in roles if ministry_role_key(role) not in here]
        gone.append((LABELS[key], away))
    ready = rule is not None and not any(
        words for label, words in gone if label is LABELS["families"]
    )
    return Compared(numbers, named_lines(gone), named_lines(others), ready)


def _moved(row, names, unnamed, away):
    """A choice that ParishSoft no longer has so, and what it has instead, or
    ``away`` when neither its number nor its name is there. ``ParishSoft.funds``
    has only active funds, so a missing one may be inactive."""
    number = row["number"]
    old = shown_name(row["name"]) if row["name"] else unnamed % {"number": number}
    if number in names:
        return _("%(old)s (now called %(new)s)") % {"old": old, "new": names[number]}
    if row["name"] in names.values():
        return _("%(old)s (now with another number)") % {"old": old}
    return away % {"old": old}
