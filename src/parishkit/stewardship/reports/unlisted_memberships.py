"""The memberships that end and aren't on Memberships to renew (#4462).

Where every Ministry membership ends with the year, those that no Family kept
on its form end too, and Memberships to renew has no row for them. That may be
what the parish wants, so this only says which they are and why each has no
row. It decides nothing, and changes no row, status or count of the list.

What counts:

- **ParishSoft's current data.** Every membership ParishSoft sends, in any
  Ministry, by any role, whoever the Member is. One Member in one Ministry is
  one membership, as on the list, and its end date is read as the list reads
  today's (``renewals.held``): by the roles that count, else by any role. Once
  it has ended, ParishSoft stops sending it, and it is gone from here too.
- **Ends too early** (``limit``): before the last day of the commitment
  period, the rule of ``renewals.covers``. Without a period, within a year of
  the day the data was read.
- **Not on the list**: the list has no row, in any Status, for that Member and
  Ministry. So the two together are all that end, and none is in both.

``find`` costs one statement, the current roster, and runs with each view of
the page. ``named_rows`` reads the names, for the file alone.
"""

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.active_roles import inactive_keys
from parishkit.stewardship.campaigns.configuration import commitment_start
from parishkit.stewardship.campaigns.intervals import financial_period_end
from parishkit.stewardship.source.snapshot_names import name_rows
from parishkit.stewardship.source.source_status import STATUS_HEADING
from parishkit.stewardship.source.version_models import SnapshotMember, SnapshotRoster
from parishkit.stewardship.web import dates

from .family_links import family_cells, link_families
from .renewals import (
    LEAVING,
    REJOINED,
    REPORTED,
    FileTable,
    default_order,
    held,
    held_on,
    member_name,
    ministry_names,
    name_ministries,
)

# Without a commitment period, how far ahead of the data an end date counts.
AHEAD = timedelta(days=365)
OUTSIDE, NOT_ASKED, ROLE = "outside", "not_asked", "role"
NOT_ANSWERED, NOT_SHOWN = "not_answered", "not_shown"
# Why a membership has no row. The first that holds is given (``reason``).
REASONS = {
    OUTSIDE: _("The Member isn't active, or the Family isn't in the campaign"),
    LEAVING: _("The Member is leaving the Ministry"),
    NOT_ASKED: _("The campaign doesn't ask about this Ministry"),
    ROLE: _("The role doesn't count as active"),
    REPORTED: _("The Family reported the Member as moved or deceased"),
    NOT_ANSWERED: _("The Family hasn't answered about Ministries"),
    NOT_SHOWN: _("It wasn't on the form that the Family answered"),
}
# A leave in one of these states ends nothing (``ministry_rule.Standing``).
NO_LEAVE = frozenset({"open", "ignored"})


@dataclass(frozen=True)
class Unlisted:
    """The memberships found: ``held`` by (Member, Ministry) as text, ``counting``
    those with a role that counts, and ``starts`` each one's earliest start date.

    ``before`` is the day they all end before, None without ParishSoft data.
    """

    before: date | None = None
    held: dict = field(default_factory=dict)
    counting: frozenset = frozenset()
    starts: dict = field(default_factory=dict)

    @property
    def count(self):
        """How many there are."""
        return len(self.held)

    @property
    def empty(self):
        """Whether there are none, for the page's export row."""
        return not self.held


def limit(values, day):
    """The day before which an end date counts, for a campaign's ``values`` and
    data read on ``day``."""
    commitment = commitment_start(values)
    return day + AHEAD if commitment is None else financial_period_end(commitment)


def find(rows, reading):
    """The ``Unlisted`` memberships beside the list's ``rows``, all of them.

    ``reading`` is the ``Reading`` that ``read_rows`` filled with them.
    """
    if reading.snapshot is None:
        return Unlisted()
    found = SnapshotRoster.objects.filter(snapshot_id=reading.snapshot).values_list(
        "payload__canonical", flat=True
    )
    return among(
        [json.loads(canonical) for canonical in found],
        {(str(row["member_duid"]), str(row["ministry_duid"])) for row in rows},
        reading,
    )


def among(roster, listed, reading):
    """The ``Unlisted`` of these ``roster`` rows, ``listed`` being the list's."""
    before = limit(reading.values, reading.day)
    # ParishSoft sent each of them, so each counts, also on its last day.
    sent = [row | {"current": True} for row in roster]
    counting = held(sent, inactive_keys(reading.values))
    ending = {
        key: membership
        for key, membership in (held(sent, frozenset()) | counting).items()
        if key not in listed
        and membership.end is not None
        and membership.end < before.isoformat()
    }
    starts = {}
    for row in sent:
        key = (row["member_key"], row["ministry_key"])
        if key in ending and row.get("startDate"):
            starts[key] = min(starts.get(key, row["startDate"]), row["startDate"])
    return Unlisted(before, ending, frozenset(counting), starts)


def reason(key, others, reading, *, family, inside):
    """Why the membership ``key`` has no row, one of ``REASONS``.

    ``family`` is the Family DUID the Member has now, and ``inside`` whether
    the Member is active and that Family in the campaign. What holds whatever a
    Family answers comes before what an answer could change.
    """
    member, ministry = key
    # A report or a wish to join again is that of the Family the Member has now.
    left_out = reading.left_out.get((family, *key))
    if not inside:
        return OUTSIDE
    if left_out != REJOINED and _leaving(key, others, reading, family):
        return LEAVING
    if int(ministry) not in (reading.values.get("ministry_duids") or ()):
        return NOT_ASKED
    if key not in others.counting:
        return ROLE
    if left_out == REPORTED:
        return REPORTED
    return NOT_ANSWERED if family not in reading.answered else NOT_SHOWN


def _leaving(key, others, reading, family):
    """Whether a leave of the membership ``key`` holds after review.

    The list says so of one that a form showed, whichever Family's: the leave
    is the Member's own. For any other, such as a leave that the parish added,
    this follows ``leave_of``. A Confirmed one holds while ParishSoft has the
    Member out on the day refresh checks go by. If the Member is back, nobody
    knows that they leave; the list says Leave to review then, and the file
    what is known, that the form didn't show it. A newer join that Staff didn't
    ignore takes the leave's place.
    """
    member, ministry = key
    if key in reading.leaving:
        return True
    person, about = (family, member), int(ministry)
    day = max(filter(None, (commitment_start(reading.values), reading.day)))
    back = held_on(others.held[key] if key in others.counting else None, day)
    return any(
        leave.request.now == ("leave", about)
        and leave.request.state not in NO_LEAVE
        and not (back and leave.request.state == "confirmed")
        and not any(
            join.now == about and not join.ignored and join.version > leave.version
            for join in reading.joins.get(person, ())
        )
        for leave in reading.leaves.get(person, ())
    )


def named_rows(campaign_id, others, reading):
    """The file's rows, named and in the list's default order.

    Three statements for the names and one for which Families are in the
    campaign, however many rows there are.
    """
    members = {
        key: json.loads(canonical)
        for key, canonical in SnapshotMember.objects.filter(
            snapshot_id=reading.snapshot,
            source_key__in=sorted({member for member, _ministry in others.held}),
        ).values_list("source_key", "payload__canonical")
    }
    rows = [
        {
            # A roster row always has its Member, and a Member a Family: the
            # load refuses any other (``source.corpus``).
            "family_duid": int(members[member]["family_key"]),
            "family_name": None,
            "member_duid": int(member),
            "member_name": member_name(members[member]),
            "ministry_duid": int(ministry),
            "roles": ", ".join(sorted(membership.roles, key=str.casefold)),
            "start_date": _day(others.starts.get((member, ministry))),
            "end_date": _day(membership.end),
        }
        for (member, ministry), membership in others.held.items()
    ]
    name_rows(reading.snapshot, rows)
    link_families(campaign_id, rows)
    for row in rows:
        member = str(row["member_duid"])
        row["reason"] = reason(
            (member, str(row["ministry_duid"])),
            others,
            reading,
            family=row["family_duid"],
            inside=members[member].get("active") is True
            and row["family_active"] is True,
        )
    ministries = sorted({str(row["ministry_duid"]) for row in rows})
    name_ministries(rows, dict(ministry_names(reading.snapshot, ministries)))
    return sorted(rows, key=default_order)


def _day(text):
    """A stored date, None when there is none."""
    return date.fromisoformat(text) if text else None


def file_rows(rows, zone, *, time_text=None):
    """Each row's cells in ``TABLE``'s order, as ``renewals.file_rows`` gives them.

    The rows hold dates and no time, so ``zone`` is not used; with ``time_text``
    (the PDF) the dates are text.
    """

    def day(value):
        """A date's cell, blank when ParishSoft has none."""
        shown = value if time_text is None else dates.display_text(value, compact=True)
        return shown or ""

    return [
        (
            *family_cells(row),
            row["family_duid"],
            row["member_name"],
            row["member_duid"],
            row["ministry_name"],
            str(REASONS[row["reason"]]),
            row["roles"],
            day(row["start_date"]),
            day(row["end_date"]),
        )
        for row in rows
    ]


TABLE = FileTable(
    "Not on Memberships to renew",
    (
        "Family",
        STATUS_HEADING,
        "Family DUID",
        "Member",
        "Member DUID",
        "Ministry",
        "Why it isn't on the list",
        "Role",
        "Start date in ParishSoft",
        "End date in ParishSoft",
    ),
    (6, 4, 3, 5, 3, 5, 6, 4, 4, 4),
    file_rows,
)


def scope_words(others):
    """What the file holds, for its report details, in the parish's date format."""
    if others.before is None:
        return "No ParishSoft data has been loaded yet."
    return (
        f"Memberships that end before {dates.display_text(others.before)} and have "
        "no row on Memberships to renew, in any Status."
    )
