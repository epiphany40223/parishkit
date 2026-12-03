"""Who leads which Ministry, for the Ministries page's Leaders tabs (#2418).

admin-portal specification, "Ministry leaders tabs": the Leaders tab lists
each ParishSoft Ministry leader with the Ministries they lead, and the
Leaders by Ministry tab lists each of the campaign's Ministries with its
leaders and whether each is a user. Nothing here takes a request, so the
tabs' downloads (``ministry_leader_exports``) and ``pk-admin ministries
leaders`` (#2523) read through the same functions:

- ``read_leader_list`` reads one row per leader address through the
  ``stewardship_ministry_leader_list_v1`` definer (migration 0207), which
  answers only a live Administrator session, takes no address and records
  its own count-only audit event. SQL alone decides who leads what (it
  reads the one leaders definition whole); nothing here restates that rule.
  The same answer names each leader Member with no usable address, so both
  tabs can list them for the Administrator to fix in ParishSoft
  (Administrator, 2026-12-02).
- ``leader_rows`` joins those rows to the users the page already reads
  (Name, role, last sign-in, and whether an identity that can still sign in
  has signed in), adds each Ministry leader user who leads nothing and
  each leader with no usable email; ``ministry_rows`` turns the same rows
  around, per Ministry.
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
    """The leader rows, and the leaders who have no usable email address.

    Each row is ``{"email", "name", "member_duid", "ministries"}``. Each
    ``no_email`` entry is ``{"name", "member_duid", "ministries"}``: a leader
    Member whose contact record lists no valid address (the leaders the
    Users page's import table counts), or an address row whose address the
    users schema refuses. Neither can sign in or be imported.
    """

    rows: list
    no_email: list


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
    (``leader_import.definer_row``), and the leaders with no usable address,
    an address the users schema refuses included. A refused address whose
    Member also names an accepted row is dropped, since that Member does
    have a usable address. A session the definer refuses raises
    ``LeaderListRefused``; any other database failure, a login without
    EXECUTE included, propagates.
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
    rows, seen, refused = [], set(), []
    for item in answer.get("leaders", []):
        row = definer_row(item)
        if row is None:
            # Listed, but by an address nobody could sign in with.
            refused.append(item)
        elif row["email"] not in seen:
            seen.add(row["email"])
            rows.append(row)
    # The Members with an accepted address, whose refused ones don't count.
    usable = {row["member_duid"] for row in rows} - {None}
    no_email = _by_member(
        _unreached(item)
        for item in [*answer.get("no_email", []), *refused]
        if item.get("member_duid") not in usable
    )
    return LeaderList(rows=rows, no_email=no_email)


def _by_member(items):
    """One no-email leader per Member, their Ministries combined.

    The definer lists refused addresses one row per address, so a Member
    with two refused addresses, or with one refused address and the
    definer's own no-email entry, would otherwise be named twice and
    counted twice. A Member with no DUID cannot be matched, so stays as
    listed.
    """
    merged, out = {}, []
    for item in items:
        duid = item["member_duid"]
        if duid is None:
            out.append(item)
        elif duid in merged:
            known = merged[duid]
            known["ministries"] += [
                ministry
                for ministry in item["ministries"]
                if ministry not in known["ministries"]
            ]
            known["name"] = known["name"] or item["name"]
        else:
            merged[duid] = item | {"ministries": list(item["ministries"])}
            out.append(merged[duid])
    return out


def _unreached(item):
    """One leader with no usable address, as ``LeaderList.no_email`` holds it."""
    name = item.get("name")
    return {
        "name": name.strip() if isinstance(name, str) else "",
        "member_duid": item.get("member_duid"),
        "ministries": [duid for duid in item.get("ministries") or [] if duid],
    }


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


def leader_rows(listed, users, identities, no_email=()):
    """The Leaders tab's rows: each leader, matched to their user if any.

    ``listed`` is ``read_leader_list``'s rows, ``users`` the
    ``user_reads.user_list`` rows the page already read and ``identities``
    the ``user_reads.policy_identities`` rows those users came from. A
    leader who is a user takes the leader Member's name (falling back to
    the user's Name when the Member has none), and that user's role, last
    sign-in and Edit address; one who is not links to the Users page's
    import table instead. Each user whose role is Ministry leader and who
    leads nothing is added with no Ministries and their Name (Staff and
    Administrators see every Ministry, so they are not). Each ``no_email``
    leader (``LeaderList.no_email``) is added with no address, no link and
    the "no usable email" status: they cannot sign in or be imported.
    ``ministry_names`` lists the Ministries by name, alphabetically, as the
    import table's column does. Every row has ``no_email`` (True only for
    those leaders).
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
    names = ministry_names(
        {
            duid
            for item in [*(item for item, _ in leaders), *no_email]
            for duid in item["ministries"]
        }
    )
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
                "no_email": False,
            }
        )
    for item in no_email:
        rows.append(
            {
                "email": None,
                # A Member with no name in ParishSoft is named by its DUID,
                # so the row header is never empty.
                "name": item["name"]
                or _("Member %(duid)s") % {"duid": item["member_duid"]},
                "member_duid": item["member_duid"],
                "ministries": item["ministries"],
                "ministry_names": sorted(
                    (names[duid] for duid in item["ministries"]), key=fold
                ),
                "role": None,
                "role_label": _("Not a user"),
                "last_login": None,
                "user": False,
                "url": None,
                "status": _("no usable email"),
                "no_email": True,
            }
        )
    return rows


def _order(row):
    """A leader row's default order: name, Member DUID, then address."""
    return name_order(row["name"], row["member_duid"], row["email"] or "")


def ministry_rows(ministries, leaders):
    """The Leaders by Ministry tab's rows, from the same leaders.

    ``ministries`` are the campaign's Ministries the current ParishSoft data
    lists, each ``{"duid", "name"}``; ``leaders`` are ``leader_rows``'
    rows, those with no usable email included. Each row lists its leaders
    in name order. A row with leaders but no user says why nobody but Staff
    and Administrators reviews its requests: ``no_email`` when none of its
    leaders has a usable email (importing would not help), else
    ``no_user``. ``note`` words that, or that a row has no leader at all,
    for the page, its download and the command; it is None otherwise.
    """
    rows = []
    for ministry in ministries:
        led_by = sorted(
            (row for row in leaders if ministry["duid"] in row["ministries"]),
            key=_order,
        )
        no_email = bool(led_by) and all(row["no_email"] for row in led_by)
        no_user = (
            bool(led_by) and not no_email and not any(row["user"] for row in led_by)
        )
        note = None
        if not led_by:
            note = _("No leader in ParishSoft")
        elif no_email:
            note = _("No leader with a usable email in ParishSoft")
        elif no_user:
            note = _("No leader is a user")
        rows.append(
            ministry
            | {
                "leaders": led_by,
                "no_email": no_email,
                "no_user": no_user,
                "note": note,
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


# The Leaders tab's sort: Name by default, then Member DUID, Email (a leader
# with no usable email last either way), User (Administrator first) or Last
# successful sign-in (newest first, "Never" and then the leaders who are not
# users last); ties keep the name order, so equal rows never move between
# pages.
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
    then=_order,
)
# The Leaders by Ministry tab's sort: Ministry, either way; ties keep the
# Ministry name order. (Its Leaders who are users count column was removed
# at the Administrator's request, 2026-12-02.)
MINISTRY_SORTING = Sorting.by_column(
    {"name": lambda row: fold(row["name"])},
    default="name",
    then=lambda row: (fold(row["name"]), row["duid"]),
)
