"""Who leads which Ministry, for the Ministries page's Leaders tabs (#2418).

admin-portal specification, "Ministry leaders tabs": the Leaders tab lists
each ParishSoft Ministry leader with the Ministries they lead, and the
Leaders by Ministry tab lists each of the campaign's Ministries with its
leaders and whether each is a user. Nothing here takes a request, so a
later command could read through the same functions:

- ``read_leader_list`` reads one row per leader address through the
  ``stewardship_ministry_leader_list_v1`` definer (migration 0207), which
  answers only a live Administrator session, takes no address and records
  its own count-only audit event. SQL alone decides who leads what (it
  reads the one leaders definition whole); nothing here restates that rule.
  The same answer names the Ministries whose leaders include one with no
  usable address, so Leaders by Ministry can tell them from a Ministry
  ParishSoft lists no leader for.
- ``leader_rows`` joins those rows to the users the page already reads
  (Name, role, last sign-in, and whether an identity that can still sign in
  has signed in) and adds each Ministry leader user who leads nothing;
  ``ministry_rows`` turns the same rows around, per Ministry.
"""

import json
from dataclasses import dataclass

from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.web.tables import Sorting, fold, name_order

from .leader_import import definer_row, ministry_names
from .user_changes import LOOKUP_REFUSED
from .user_rows import ROLE_LABELS


class LeaderListRefused(PermissionError):
    """The definer refused the session: not a live Administrator's."""


@dataclass(frozen=True)
class LeaderList:
    """The leader rows and the Ministries a leader without an address leads.

    Each row is ``{"email", "name", "member_duid", "ministries"}``.
    ``no_email`` holds the DUIDs of the Ministries ParishSoft lists a leader
    for who has no usable email address: one whose contact record lists no
    valid address (the leaders the Users page's import table counts), or
    one whose address the users schema refuses.
    """

    rows: list
    no_email: frozenset


# How the definer words its session refusal (SQLSTATE 42501, which a login
# without EXECUTE also gets, so the words tell the two apart).
REFUSAL = "Ministry leader list requires a live Administrator session"

# The User column's order: Administrator first, then Staff, then Ministry
# leader, and a leader who is not a user last.
USER_ORDER = {"administrator": 0, "staff": 1, "ministry_leader": 2, None: 3}
# Where a leader who is not a user is imported: the Users page's table of
# ParishSoft Ministry leaders without a user (its region's fixed anchor).
IMPORT_ANCHOR = "leaders-table"


def read_leader_list(session_key):
    """Every ParishSoft Ministry leader address, for this Admin session.

    Calls the definer in its own savepoint (it writes its audit event) and
    returns a ``LeaderList``: its rows as the users schema would accept them
    (``leader_import.definer_row``), and the Ministries led by a leader with
    no usable address, an address the users schema refuses included. A
    session the definer refuses raises ``LeaderListRefused``; any other
    database failure, a login without EXECUTE included, propagates.
    """
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.stewardship_ministry_leader_list_v1(%s, %s)::text",
                [session_key, current_correlation()],
            )
            (value,) = cursor.fetchone()
    except DatabaseError as error:
        cause = error.__cause__
        if getattr(cause, "sqlstate", None) == LOOKUP_REFUSED and (
            getattr(getattr(cause, "diag", None), "message_primary", None) == REFUSAL
        ):
            raise LeaderListRefused("Ministry leader list refused.") from None
        raise
    answer = json.loads(value)
    rows, seen = [], set()
    no_email = set(answer.get("no_email", []))
    for item in answer.get("leaders", []):
        row = definer_row(item)
        if row is None:
            # Listed, but by an address nobody could sign in with.
            no_email.update(item.get("ministries") or [])
        elif row["email"] not in seen:
            seen.add(row["email"])
            rows.append(row)
    return LeaderList(rows=rows, no_email=frozenset(no_email))


def _status(user, signed_in):
    """How Leaders by Ministry describes one leader's access.

    "Signed in" means as Ministry requests' Leaders column counts it
    (#1594, migration 0169): a Google identity of the address that is not
    disabled has signed in. A user whose only sign-ins are by a disabled
    identity cannot sign in now, so is not yet signed in.
    """
    if user is None:
        return _("not a user")
    if user["email"] in signed_in:
        return _("user, signed in")
    return _("user, not signed in yet")


def leader_rows(listed, users, identities):
    """The Leaders tab's rows: each leader, matched to their user if any.

    ``listed`` is ``read_leader_list``'s rows, ``users`` the
    ``user_reads.user_list`` rows the page already read and ``identities``
    the ``user_reads.policy_identities`` rows those users came from. A
    leader who is a user takes the leader Member's name (falling back to
    the user's Name when the Member has none), and that user's role, last
    sign-in and Edit address; one who is not links to the Users page's
    import table instead. Each user whose role is Ministry leader and who
    leads nothing is added with no Ministries and their Name (Staff and
    Administrators see every Ministry, so they are not). ``ministry_names``
    lists the Ministries by name, alphabetically, as the import table's
    column does.
    """
    # The addresses with an identity that is not disabled and has signed
    # in: Leaders by Ministry's "user, signed in" (see ``_status``).
    signed_in = {
        identity["email"]
        for identity in identities
        if not identity["disabled"] and identity["last_login"]
    }
    by_email = {user["email"]: user for user in users}
    leaders = [(item, by_email.get(item["email"])) for item in listed]
    led = {item["email"] for item in listed}
    unled = {"name": "", "member_duid": None, "ministries": []}
    leaders += [
        (unled | {"email": user["email"]}, user)
        for user in users
        if user["role"] == "ministry_leader" and user["email"] not in led
    ]
    names = ministry_names({duid for item, _ in leaders for duid in item["ministries"]})
    import_url = reverse("admin:users") + f"#{IMPORT_ANCHOR}"
    rows = []
    for item, user in leaders:
        role = user["role"] if user else None
        rows.append(
            {
                "email": item["email"],
                # The leader Member's name, as the import table words it; a
                # user who leads nothing has no Member, so their Name.
                "name": item["name"] or (user and user["name"]) or item["email"],
                "member_duid": item["member_duid"],
                "ministries": item["ministries"],
                "ministry_names": sorted(
                    (names[duid] for duid in item["ministries"]), key=fold
                ),
                "role": role,
                "role_label": ROLE_LABELS[role] if role else _("Not a user"),
                "last_login": user["last_login"] if user else None,
                "user": user is not None,
                "url": reverse("admin:user_edit", args=[user["id"]])
                if user
                else import_url,
                "status": _status(user, signed_in),
            }
        )
    return rows


def ministry_rows(ministries, leaders, no_email=frozenset()):
    """The Leaders by Ministry tab's rows, from the same leaders.

    ``ministries`` are the campaign's Ministries the current ParishSoft data
    lists, each ``{"duid", "name"}``; ``leaders`` are ``leader_rows``'
    rows; ``no_email`` is ``LeaderList.no_email``. Each row lists its
    leaders in name order and counts those who are users; a row with no
    leader says whether ParishSoft lists one without a usable email
    (``no_email``) or lists none at all.
    """
    rows = []
    for ministry in ministries:
        led_by = sorted(
            (row for row in leaders if ministry["duid"] in row["ministries"]),
            key=lambda row: name_order(row["name"], row["member_duid"], row["email"]),
        )
        rows.append(
            ministry
            | {
                "leaders": led_by,
                "users": sum(1 for row in led_by if row["user"]),
                "no_email": ministry["duid"] in no_email,
            }
        )
    return rows


class LeaderSorting(Sorting):
    """The Leaders tab's sort, with two groups of rows without a sign-in.

    Every Admin table lists rows with no value in the sorted column last in
    either direction (ui-conventions spec, "Admin tables"). Last successful
    sign-in has two kinds of empty: a user who never signed in ("Never")
    and a leader who is not a user (an empty cell), so the users come
    first, then the leaders who are not users, each group in the table's
    default order.
    """

    def sort_rows(self, rows, token):
        """Sort as every table does, then group the rows without a sign-in."""
        rows = super().sort_rows(rows, token)
        if self.tokens[token][0] != "last_login":
            return rows
        # Python's sort is stable: the signed-in users keep their time order
        # and each group of rows without a sign-in keeps the default order.
        return sorted(
            rows, key=lambda row: (row["last_login"] is None) + (not row["user"])
        )


# The Leaders tab's sort: Name by default, then Member DUID, Email, User
# (Administrator first) or Last successful sign-in (newest first, "Never"
# and then the leaders who are not users last); ties keep the name order,
# so equal rows never move between pages.
LEADER_SORTING = LeaderSorting.by_column(
    {
        "name": lambda row: fold(row["name"]),
        "member_duid": lambda row: row["member_duid"],
        "email": lambda row: row["email"],
        "user": lambda row: USER_ORDER[row["role"]],
        "last_login": lambda row: row["last_login"],
    },
    default="name",
    descending_first={"last_login"},
    then=lambda row: name_order(row["name"], row["member_duid"], row["email"]),
)
# The Leaders by Ministry tab's sort: Ministry by default, or Leaders who
# are users (largest first); ties keep the Ministry name order.
MINISTRY_SORTING = Sorting.by_column(
    {
        "name": lambda row: fold(row["name"]),
        "users": lambda row: row["users"],
    },
    default="name",
    descending_first={"users"},
    then=lambda row: (fold(row["name"]), row["duid"]),
)
