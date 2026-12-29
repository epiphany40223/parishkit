"""Memberships to renew: the Ministry memberships Families kept (#3361).

Some parishes end every Ministry membership with the year and renew only the
ones the Family kept. After the campaign their Staff set a new end date in
ParishSoft for each Member who chose **Continue in this ministry**. A Continue
stores no request (only joins and leaves do), so this report lists them, one
row for each Member and Ministry, with the end date ParishSoft holds now.

What a row is, read with no schema change:

- **The responses.** Each Family's responses among the answers that count
  now (``response_dashboard.counted_now``): the live ones, or a Testing
  rehearsal's while the site is in Testing mode.
- **What the Family kept.** The Family form shows a Member's current
  Ministries (``responses.ministry.ministry_inputs``) and the Family keeps
  each one it does not stop (its ``leave`` list). Each response was checked
  against one snapshot, its ``validation_source``, which the response pins
  (``stewardship_response_pin_required_v1``), so it is never compacted while
  the response exists, under one configuration, its ``configuration``. The
  Ministries current in that snapshot, by the roles that counted
  (``role_counts``) and among those the campaign asked about, in that
  configuration, less the ones a leave ends, are the memberships kept.
- **Which leaves end one.** What holds after review, not the answer alone
  (``leave_of``, #4029): an Ignored leave ends nothing, an edited one ends
  the Ministry it was moved to, and one the parish added counts too. One
  still to review ends nothing yet. Each request's stage, its choice and
  "Family chose to continue" come from the code that owns them
  (``workflows.review.placement``, ``ministry_rule``, ``asked_again``).
- **What an earlier form showed.** A Family that answers again after a leave
  was Confirmed no longer has that Ministry on its form. The membership goes by
  its request all the same (``left_before``, #4159), else nothing would tell that
  ParishSoft has the Member in it again.
- **A Member reported as moved or deceased.** The answer then has no Ministry
  part for them. Their memberships are kept once Staff Ignore the report, and
  wait like a leave while it is to review (``staying``, #4035).
- **The end date to beat.** The one the membership had in the snapshot of
  the Family's first response that showed it. Not the latest response's: a
  Family that answers again after Staff renewed, or whose paper card Staff
  enter then, would otherwise undo the renewal. A change made before the
  Family first answered (a bulk move of every end date) is not a renewal.
- **Today's end date.** The current snapshot's rows for the same Member and
  Ministry, by the roles that count now. A row that has not started yet
  counts too, so a renewal entered as a new row is seen at once (ParishSoft
  sends no membership after its end date). A Member with two roles in a
  Ministry is one row: its roles, and its end date, the latest of theirs, or
  none while any has none.

A row's **Status** (``status_of``):

- **Member gone**: the current data no longer has the Member in that Family
  as an active Member (moved, died, made inactive, or the Family left), so
  this row asks for nothing. One who moved has rows under the new Family once
  it answers for them; until then the help says to look here (#4079).
- **Role no longer counts**: ParishSoft still sends the membership, but only
  with roles the campaign now says don't count (#3369).
- **No end date**: the membership had none when the Family answered, so
  there is nothing to renew (most memberships of a parish that does not
  renew yearly).
- **Renewed**: today's end date is later than the one to beat, or it has
  none now. So the report doubles as a checklist: a refresh after Staff
  enter the new date moves the row here. So is a membership that the
  Family's first answer did not show, such as a join Staff entered since,
  once it lasts to the end of the commitment period (``began_covered``,
  #4077): its first end date is already the new one.
- **Leave to review**: it would be To renew, but whether the Member leaves is
  still to be decided. Also in place of Renewed and No end date when a
  Confirmed leave is back in ParishSoft and nobody said why (``CAME_BACK``,
  #4156): a bulk change of end dates can extend a membership Staff had ended.
- **To renew**: anything else, including a membership ParishSoft no longer
  sends at all (it lapsed, or Staff ended it).

The rows are read in Python, by the web login, from tables it already reads
for the Family form (``responses/grants.py``): one read of the responses, one
of their configurations, two of the Ministry requests, up to three of the
Members reported gone, one of the rosters and one of the Members, the last
two over every snapshot the responses were checked against and the current one.
"""

import io
import json
from collections import Counter
from dataclasses import dataclass
from datetime import date
from functools import reduce
from operator import or_
from types import MappingProxyType

from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.active_roles import (
    NO_ROLE,
    inactive_keys,
    role_counts,
)
from parishkit.stewardship.campaigns.configuration import commitment_start
from parishkit.stewardship.campaigns.intervals import financial_period_end
from parishkit.stewardship.campaigns.models import Campaign, CampaignConfiguration
from parishkit.stewardship.pipeline import Stage, census_placement
from parishkit.stewardship.responses.ministry_rule import Standing
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.responses.refresh_checks import check_states, refresh_date
from parishkit.stewardship.responses.reviewed import (
    HISTORY_EXECUTIONS,
    MINISTRY_HISTORY,
    standing,
)
from parishkit.stewardship.source.catalog_names import ministry_display_name
from parishkit.stewardship.source.snapshot_models import SourceSnapshot
from parishkit.stewardship.source.snapshot_names import current_snapshot, name_rows
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.source.version_models import (
    SnapshotMember,
    SnapshotMinistry,
    SnapshotRoster,
)
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.exports import csv_cell, csv_writer
from parishkit.stewardship.web.tables import Sorting, fold, name_order
from parishkit.stewardship.workflows.models import (
    ACCEPTED_OUTCOMES,
    MinistryRequest,
    RefreshCheck,
)
from parishkit.stewardship.workflows.review import placement

from . import testing_files
from .file_data_age import data_details, data_lines
from .ministry_worklist import asked_again

TO_RENEW, RENEWED, NO_END_DATE = "to_renew", "renewed", "no_end_date"
ROLE_NOT_COUNTED, MEMBER_GONE = "role_not_counted", "member_gone"
LEAVE_TO_REVIEW = "leave_to_review"
EVERY_STATUS = "all"
# ``leave_of``'s answer for a Confirmed leave that ParishSoft undid by itself.
CAME_BACK = "came_back"
# The Status choices, in the filter's order, with their words. Only To renew
# asks Staff to renew; a Leave to review waits for its decision on Ministry
# requests; the last three can never become Renewed, so each says why instead
# of staying To renew forever.
STATUSES = {
    TO_RENEW: _("To renew"),
    LEAVE_TO_REVIEW: _("Leave to review"),
    RENEWED: _("Renewed"),
    NO_END_DATE: _("No end date"),
    ROLE_NOT_COUNTED: _("Role no longer counts"),
    MEMBER_GONE: _("Member gone"),
}
# What the End date cell says when there is no date to show.
NO_END_WORDS = _("No end date")
GONE_WORDS = _("Not in ParishSoft")
# The page's columns, in its order, and every file's (Admin table column
# order: each name right before its DUID, then the Ministry). Status, the
# column Staff work from, comes next, ahead of Role and the two dates, so
# it stays in view at 1366 px while the wider table scrolls in its region
# (Administrator, 2026-12-20, #3361).
HEADINGS = (
    "Family",
    "Family DUID",
    "Member",
    "Member DUID",
    "Ministry",
    "Status",
    "Role",
    "End date in ParishSoft",
    "Answered",
)
PDF_WEIGHTS = (6, 3, 5, 3, 5, 3, 4, 4, 4)
TITLE = "Memberships to renew"
PRIVACY = "Sensitive parish report. Share only with authorized recipients."


def default_order(row):
    """The table's default order: by Family, then Member, then Ministry.

    Staff work Family by Family, so a Family's rows stay together (UX
    conventions, "Default row order", ``name_order``).
    """
    return name_order(
        row["family_name"],
        row["family_duid"],
        row["member_name"],
        row["member_duid"],
        row["ministry_name"],
        f"{row['member_duid']}:{row['ministry_duid']}",
    )


# Every column sorts both ways; Answered starts newest first. A missing
# value (a Family no longer in ParishSoft, no end date) sorts last.
SORTING = Sorting.by_column(
    {
        "family": lambda row: fold(row["family_name"]) if row["family_name"] else None,
        "duid": lambda row: row["family_duid"],
        "member": lambda row: fold(row["member_name"]),
        "member_duid": lambda row: row["member_duid"],
        "ministry": lambda row: fold(row["ministry_name"]),
        "end": lambda row: row["end_date"],
        "status": lambda row: list(STATUSES).index(row["status"]),
        "answered": lambda row: row["submitted_at"],
    },
    default="family",
    descending_first=("answered",),
    then=default_order,
)


@dataclass(frozen=True)
class Response:
    """One Family's counted response, as the report reads it.

    ``members`` is its ``ministries.members`` answer: each Member it answers
    for, by DUID text, with that Member's ``join`` and ``leave`` lists.
    ``snapshot_id`` is the snapshot it was checked against and
    ``configuration_id`` the configuration its form was drawn with.
    ``version`` counts the Family's responses, and ``reviewed`` is whether its
    form showed what Staff had decided (#1705).
    """

    family_duid: int
    submitted_at: object
    snapshot_id: object
    configuration_id: object
    members: dict
    version: int = 1
    reviewed: bool = True

    @property
    def form(self):
        """What its form showed came from: its snapshot and configuration."""
        return (self.snapshot_id, self.configuration_id)


@dataclass(frozen=True)
class Held:
    """One Member's membership of one Ministry in a snapshot.

    ``roles`` are the role names that count there; ``end`` the latest end
    date as ISO text, or None when one of its rows has no end date.
    """

    roles: frozenset
    end: str | None


@dataclass(frozen=True)
class Leave:
    """One request to leave that nobody withdrew, as the report reads it.

    ``request`` is its ``ministry_rule.Standing``: the choice it was made for,
    the one it is about now and its state. ``version`` is that of the response
    it belongs to: the one that asked, or the latest when the parish added it.
    ``decided_at`` is when it was accepted, ``confirmed_at`` when a refresh
    Confirmed it, and ``undone_at`` when a response last undid it ("Family
    chose to continue"), each None if never. ``was_confirmed`` stays True once
    Staff send a Confirmed one back, and ``joined_since`` are the Ministries that
    a newer request, not Ignored, is to join.
    """

    request: Standing
    version: int = 1
    decided_at: object = None
    confirmed_at: object = None
    undone_at: object = None
    was_confirmed: bool = False
    joined_since: frozenset = frozenset()

    def undone(self, answer, stopped):
        """Whether the Family's ``answer``, a ``Response``, chose to continue.

        A form from before the reviewed one (#1705) never says that it showed
        the request, so an answer after the decision without the leave counts.
        """
        if answer.reviewed:
            return self.undone_at is not None and self.undone_at >= answer.submitted_at
        named = {self.request.own[1], self.request.now[1]}
        return self.before(answer, self.decided_at) and not named & set(stopped)

    def before(self, answer, moment):
        """Whether ``moment`` of this request came before the ``answer``."""
        return (
            moment is not None
            and self.version < answer.version
            and moment < answer.submitted_at
        )


@dataclass(frozen=True)
class RenewalQuery:
    """The page's filters: a Status choice and a Ministry DUID (or none).

    Both are closed choices that name nobody, so they may travel in the page
    address (reports spec, "Shared report behavior").
    """

    status: str = TO_RENEW
    ministry: str = ""

    @classmethod
    def parse(cls, values):
        """Read ``values`` (single strings); anything else is a ValueError."""
        query = cls(
            status=values.get("status", TO_RENEW), ministry=values.get("ministry", "")
        )
        if query.status not in {*STATUSES, EVERY_STATUS}:
            raise ValueError("Unknown Memberships to renew status.")
        if query.ministry and not (
            query.ministry.isascii()
            and query.ministry.isdecimal()
            and len(query.ministry) <= 10
            and str(int(query.ministry)) == query.ministry
        ):
            raise ValueError("Unknown Memberships to renew Ministry.")
        return query

    def form_values(self):
        """The filters as the page's forms carry them."""
        return {"status": self.status, "ministry": self.ministry}


def role_name(row):
    """A roster row's role as the page names it: trimmed, or No role given."""
    name = row.get("ministryRoleName")
    if isinstance(name, str) and name.strip():
        return " ".join(name.split())
    return str(NO_ROLE)


def held(rows, inactive_roles, *, ministries=None, upcoming=False):
    """Each (Member, Ministry) key pair a snapshot's roster ``rows`` hold.

    A row counts when its dates made it current on the snapshot's day and
    its role counts (``role_counts``, the one rule, #3369); ``inactive_roles``
    are a campaign's ``active_roles.inactive_keys``. ``ministries`` (DUID
    text), when given, keeps only those Ministries. With ``upcoming`` a row
    that has not started yet counts too: today's side, where a renewal
    entered as a new row starting later is still a renewal (ParishSoft sends
    no membership after its end date, so a row not current there has not
    started, or ends that day).
    """
    found = {}
    for row in rows:
        current = row.get("current") is True or (
            upcoming and row.get("startDate") is not None
        )
        if (
            not current
            or (ministries is not None and row["ministry_key"] not in ministries)
            or not role_counts(row, inactive_roles)
        ):
            continue
        roles, ends = found.setdefault(
            (row["member_key"], row["ministry_key"]), ([], [])
        )
        roles.append(role_name(row))
        ends.append(row.get("endDate"))
    return {
        key: Held(frozenset(roles), None if None in ends else max(ends))
        for key, (roles, ends) in found.items()
    }


def member_gone(payload, family_duid):
    """Whether the current data no longer has a Member in this Family, active.

    ``payload`` is the Member's current record (None when the data no longer
    has them): moved to another Family, died or made inactive, or their
    Family left ParishSoft, all of which end what there was to renew under
    this Family.
    """
    return (
        payload is None
        or payload.get("family_key") != str(family_duid)
        or payload.get("active") is not True
    )


def status_of(then, now, *, present=None, gone=False):
    """A kept membership's Status.

    ``then`` is its ``Held`` with the end date to beat, ``now`` today's by the
    roles that count (None when there is none), ``present`` today's by any
    role, and ``gone`` whether the Member is gone (``member_gone``).
    """
    if gone:
        return MEMBER_GONE
    if now is None and present is not None:
        return ROLE_NOT_COUNTED
    if then.end is None:
        return NO_END_DATE
    if now is not None and (now.end is None or now.end > then.end):
        return RENEWED
    return TO_RENEW


def staying(stages, *, gone):
    """Whether a Member the Family reported as moved or deceased stays (#4035).

    ``stages`` are those of the reports in force, and ``gone`` is whether
    today's data no longer has the Member (``member_gone``). False when there
    is no report, or Staff accepted one; None while that is to be decided, also
    when a refresh Confirmed that they left and ParishSoft has them again.
    """
    undecided = {Stage.TO_REVIEW, Stage.CONFLICT}
    if not gone:
        undecided.add(Stage.CONFIRMED)
    if not stages or stages - undecided - {Stage.IGNORED}:
        return False
    return None if stages & undecided else True


def first_held(responses, member, ministry, answered):
    """The membership as the first of ``responses`` that showed it held it.

    ``responses`` are one Family's, oldest first; ``answered`` maps each
    response's ``form`` to ``held`` of what it showed. Its end date is the one
    a renewal must beat: a later answer cannot undo a renewal, and a change
    made before the Family first answered is not one.
    """
    return next(
        answered[response.form][(member, ministry)]
        for response in responses
        if (member in response.members or response is responses[-1])
        and (member, ministry) in answered.get(response.form, {})
    )


def began_covered(shown_first, now, commitment):
    """Whether a membership began since the Family first answered, and lasts.

    ``shown_first`` is whether the Family's first response showed it, ``now``
    its ``Held`` today, and ``commitment`` the first day of the commitment
    period. One entered during the campaign has its new end date from the
    start, so there is no older date to beat. Only an end on or after the
    period's last day says so for certain: an earlier one may be the old
    year's, and without a period nothing tells the two apart.
    """
    return (
        not shown_first
        and commitment is not None
        and now is not None
        and now.end is not None
        and now.end >= financial_period_end(commitment).isoformat()
    )


def leave_of(ministry, leaves, stopped, answer, *, held_then=True, held_now=True):
    """What holds after review about one Member leaving ``ministry`` (#4029).

    True when they leave, False when they stay, ``CAME_BACK`` when they had left
    and are back with nobody's word for it, and None while it is to be decided
    otherwise, or when the data can't tell. ``leaves`` are the Member's
    ``Leave``s, ``stopped`` their ``leave`` list in ``answer``, the Family's
    latest ``Response``. ``held_then`` and ``held_now`` are whether that
    answer's form and today's ParishSoft data hold the membership on the day
    refresh checks go by (``held_on``).

    - Accepted or Entered: they leave, unless the Family chose to continue
      since, which Staff must decide.
    - Confirmed, and ParishSoft still has them out: they leave, unless a newer
      request that nobody accepted says otherwise.
    - Confirmed, and ParishSoft has them again: a newer request decides. With
      none, they stay if the Family has answered so since, on a form that held
      the membership for the coming period; else they came back. Joins are not
      looked at here: where a newer one explains the return and no later answer
      kept the membership, ``left_before`` leaves it out.
    - Asked for in the answer, with no request about it: nobody decided it. An
      Edit that Staff took back leaves this, as does a fault (#3307).
    """
    choice = ("leave", ministry)
    about = [
        leave for leave in leaves if choice in (leave.request.own, leave.request.now)
    ]
    if not about:
        return None if ministry in stopped else False
    waiting = came_back = False
    for leave in about:
        state = leave.request.state
        if leave.request.now != choice or state == "ignored":
            continue
        if state == "open" or leave.undone(answer, stopped):
            waiting = True
        elif state != "confirmed":
            return True
        else:
            newer = any(other.version > leave.version for other in about)
            # Whether the Family has seen the membership since, as one that lasts.
            seen = held_then and leave.before(answer, leave.confirmed_at)
            if not held_now and not seen:
                if not newer:
                    return True
                waiting = True
            elif not newer and not (seen and ministry not in stopped):
                came_back = came_back or held_now
                waiting = True
    if came_back:
        return CAME_BACK
    return None if waiting else False


def left_before(responses, answered, leaves):
    """Memberships a Confirmed leave took off the Family's later forms (#4159).

    ``{(Member, Ministry): response}``, the last one whose form still showed it:
    the later ones say nothing of it. ``responses`` are one Family's, oldest
    first. Only a leave a refresh has Confirmed counts, also once Staff sent it
    back, so that the row stays while they decide it again: also the row of the
    Ministry it was made for, once they edit it into another. A Ministry with a
    newer join has none: that says why the Member is in it.
    """
    latest = responses[-1]
    shown = answered.get(latest.form, {})
    found = {}
    for response in reversed(responses[:-1]):
        for member in response.members:
            for leave in leaves.get((latest.family_duid, member), ()):
                if not leave.was_confirmed:
                    continue
                about = {leave.request.own[1], leave.request.now[1]}
                for ministry in about - leave.joined_since:
                    key = (member, str(ministry))
                    if key not in shown and key in answered.get(response.form, {}):
                        found.setdefault(key, response)
    return found


def held_on(membership, day):
    """Whether a ``Held`` (or None) still holds on ``day``, an end date being
    the first day it doesn't; without a ``day``, whether there is one."""
    return membership is not None and (
        day is None or membership.end is None or membership.end > day.isoformat()
    )


def reported_members(reports):
    """The Members each Family reported gone, by Family DUID (``read_reports``)."""
    found = {}
    for family, member in reports:
        found.setdefault(family, set()).add(member)
    return found


def by_member(shown):
    """The memberships one form showed (``held``), by Member.

    Each is ``(position, (Member, Ministry))``, its position on the form, so
    that some Members' memberships can be put back in the form's own order.
    """
    found = {}
    for position, key in enumerate(shown):
        found.setdefault(key[0], []).append((position, key))
    return found


def kept_rows(
    families,
    answered,
    today,
    present,
    members_now,
    leaves,
    commitment=None,
    reports=MappingProxyType({}),
    refreshed=None,
):
    """One row for each membership that was kept, with today's end date.

    ``families`` holds each Family's counted responses, oldest first; the
    latest and ``leaves`` (``read_leaves``) say what was kept (``leave_of``).
    ``answered`` maps each response's ``form`` to ``held`` of what its form
    showed. ``today`` and ``present`` are ``held`` of the current snapshot's
    roster by the roles that count now and by any role, and ``members_now``
    its Member records by DUID text. A Member the response does not answer for
    (moved out, deceased, added on the form) has no row, nor has a Ministry
    they leave. A membership only an earlier form showed has one if its Confirmed
    leave no longer holds (``left_before``). ``commitment`` is the first day of
    the commitment period, which a leave is dated for and a new membership must
    cover (``began_covered``), and ``reports`` are ``read_reports``: a Member
    reported gone who stays after all is judged by the last answer that had them.
    ``refreshed`` is the current snapshot's refresh date, None if not recorded.
    Names are added later.

    ``answered`` holds the memberships of every Family that answered on a form.
    So each form is grouped by Member once, and a Family looks only at the
    Members its latest answer has or that it reported gone: any other has no
    row (``staying`` without a report). Going through the whole form for each
    Family would grow with the square of the answers (#4236).
    """
    rows = []
    reported = reported_members(reports)
    forms = {}
    # The day refresh checks read today's roster on (``roster_date``). Without a
    # commitment period they go by the refresh date: a membership that ends that
    # day is still sent, but its leave can be Confirmed by then.
    day = max(filter(None, (commitment, refreshed)), default=None)
    for responses in families:
        latest = responses[-1]
        earlier = left_before(responses, answered, leaves)
        if latest.form not in forms:
            forms[latest.form] = by_member(answered.get(latest.form, {}))
        on_form = forms[latest.form]
        own = latest.members.keys() | reported.get(latest.family_duid, set())
        listed = sorted(each for member in own for each in on_form.get(member, ()))
        for member, ministry in (*(key for _position, key in listed), *earlier):
            person = (latest.family_duid, member)
            gone = member_gone(members_now.get(member), latest.family_duid)
            stays = type(latest.members.get(member)) is dict or staying(
                reports.get(person, frozenset()), gone=gone
            )
            before = earlier.get((member, ministry))
            if stays is False or (before and gone):
                continue
            answer = before or next(
                (r for r in reversed(responses) if member in r.members), None
            )
            shown_then = answered[(before or latest).form][(member, ministry)]
            now = today.get((member, ministry))
            leaving = leave_of(
                int(ministry),
                leaves.get(person, ()),
                answer.members[member].get("leave", ()) if answer else (),
                answer or latest,
                held_then=held_on(shown_then, commitment),
                held_now=held_on(now, day),
            )
            if leaving is True:
                continue
            then = first_held(responses, member, ministry, answered)
            shown = now or present.get((member, ministry))
            status = status_of(
                then,
                now,
                present=present.get((member, ministry)),
                gone=gone,
            )
            shown_first = (member, ministry) in answered.get(responses[0].form, {})
            if status == TO_RENEW and began_covered(shown_first, now, commitment):
                status = RENEWED
            if status == TO_RENEW and None in (leaving, stays):
                status = LEAVE_TO_REVIEW
            if leaving == CAME_BACK and status in (TO_RENEW, RENEWED, NO_END_DATE):
                # Its new end date is nobody's renewal (#4156).
                status = LEAVE_TO_REVIEW
            rows.append(
                {
                    "family_duid": latest.family_duid,
                    "member_duid": int(member),
                    "ministry_duid": int(ministry),
                    "roles": ", ".join(sorted((shown or then).roles, key=str.casefold)),
                    "end_date": None
                    if shown is None or shown.end is None
                    else date.fromisoformat(shown.end),
                    "in_parishsoft": shown is not None,
                    "status": status,
                    "status_label": str(STATUSES[status]),
                    "submitted_at": latest.submitted_at,
                    # The snapshot that names the Member (``read_rows``).
                    "named_in": latest.snapshot_id,
                }
            )
    return rows


def member_name(payload):
    """A Member's name, "Last, First", from a snapshot's Member record."""
    parts = [
        part.strip()
        for part in ((payload or {}).get("lastName"), (payload or {}).get("firstName"))
        if isinstance(part, str) and part.strip()
    ]
    return ", ".join(parts) or str(NAME_NOT_RECORDED)


def name_ministries(rows, names):
    """Give each row its Ministry's name from ``names`` (DUID to shown name)."""
    for row in rows:
        row["ministry_name"] = names[row["ministry_duid"]]
    return rows


def counted_responses(campaign_id, scope):
    """Each Family's responses in ``scope`` (a ``ResponseScope``), oldest first.

    One list per Family, in the order the form counts them (``family_version``),
    so its last one is the latest, as ``effective_submission`` has it.
    """
    found = (
        Submission.objects.filter(campaign_id=campaign_id, **scope.answers)
        .order_by("family_id", "family_version")
        .values_list(
            "family_id",
            "family__family_duid",
            "submitted_at",
            "validation_source_id",
            "configuration_id",
            "answers__ministries__members",
            "family_version",
            "reviewed_view",
        )
    )
    families = {}
    for family, *response in found:
        if type(response[4]) is dict:  # its members
            families.setdefault(family, []).append(Response(*response))
    return list(families.values())


def read_leaves(campaign_id, scope):
    """The ``Leave``s in ``scope``, by (Family DUID, Member DUID text).

    A withdrawn or replaced request says nothing any more. Two statements
    whatever the number of rows: the requests with their Confirmed check, joins
    included for ``joined_since``, and which of the accepted leaves the Family
    undid (``asked_again``).
    """
    checks = RefreshCheck.objects.filter(request_id=OuterRef("pk"), outcome="confirmed")
    current = checks.filter(item_version=OuterRef("version"))
    found = list(
        MinistryRequest.objects.filter(
            submission__campaign_id=campaign_id,
            entity_kind="member",
            **{f"submission__{name}": value for name, value in scope.answers.items()},
        )
        .exclude(state__in=MINISTRY_HISTORY)
        .annotate(
            family_duid=F("submission__family__family_duid"),
            family_version=F("submission__family_version"),
            confirmed_at=Subquery(
                current.order_by("created_at").values("created_at")[:1]
            ),
            was_confirmed=Exists(checks),
        )
    )
    rows = [row for row in found if row.action == "leave"]
    # Each Member's joins that Staff did not ignore, by the Ministry they are
    # about now: one edited away says nothing of the Ministry it named first.
    joins = {}
    for row in found:
        if row.action == "join" and row.outcome in (None, *ACCEPTED_OUTCOMES):
            joins.setdefault((row.family_duid, row.entity_key), []).append(
                (row.family_version, row.current_ministry_duid)
            )
    accepted = [
        {"id": str(row.pk), "state": row.state}
        for row in rows
        if row.outcome in ACCEPTED_OUTCOMES
    ]
    undone = {key: found[1] for key, found in asked_again(accepted).items()}
    leaves = {}
    for row in rows:
        old = row.resolution_source_id is not None  # none since #1890
        stage = placement(
            state=row.state,
            outcome=row.outcome,
            source_resolved=old,
            # Accepted and Entered are the same here, so the marks are not read.
            roster_entered=False,
            reviewed=row.reviewed_ministry_duid is not None,
            added=row.parish_added,
            confirmed=row.confirmed_at is not None,
        )
        person = (row.family_duid, row.entity_key)
        joined = frozenset(
            ministry
            for version, ministry in joins.get(person, ())
            if version > row.family_version
        )
        leaves.setdefault(person, []).append(
            Leave(
                standing(row, stage),
                row.family_version,
                row.resolved_at,
                row.resolved_at if old else row.confirmed_at,
                undone.get(str(row.pk)),
                old or row.was_confirmed,
                joined,
            )
        )
    return leaves


def read_reports(campaign_id, scope):
    """The stages of each Member's reports of a move or a death in ``scope``.

    ``{(Family DUID, Member DUID text): {Stage, ...}}``, from the newest report
    of each kind; one the Family took back is none. One read of the reports and,
    if there are any, ``check_states``' two.
    """
    rows = list(
        ProposedChange.objects.filter(
            submission__campaign_id=campaign_id,
            entity_kind="member",
            field__in=("moved_household", "deceased_status"),
            **{f"submission__{name}": value for name, value in scope.answers.items()},
        )
        .exclude(execution__in=HISTORY_EXECUTIONS)
        .annotate(family_duid=F("submission__family__family_duid"))
        .order_by("submission__family_version")
    )
    newest = {(row.family_duid, row.entity_key, row.field): row for row in rows}
    checks = check_states(proposals=[row.pk for row in newest.values()])
    reports = {}
    for (family, member, _field), row in newest.items():
        if row.submitted_value is not True:
            continue
        check = checks.get(str(row.pk))
        found = census_placement(
            decision=row.decision,
            execution=row.execution,
            handling=row.handling,
            entity_kind=row.entity_kind,
            admin_value_set=row.admin_value_set,
            updates_on=False,  # it only names where an accepted one waits
            check=check.outcome if check else None,
        )
        reports.setdefault((family, member), set()).add(found.stage)
    return reports


def form_settings(campaign_id, configurations):
    """Each configuration's Ministries (DUID text) and roles that don't count.

    ``configurations`` are the ids the responses' forms were drawn with: a
    Ministry added to the campaign after a Family answered was not on its
    form, and a role setting changed since did not decide what it showed.
    """
    found = CampaignConfiguration.objects.filter(
        record_id=campaign_id, configuration_id__in=configurations
    ).values_list("configuration_id", "values")
    return {
        configuration: (
            frozenset(str(duid) for duid in values.get("ministry_duids") or ()),
            inactive_keys(values),
        )
        for configuration, values in found
    }


def _payloads(model, wanted, member_field, **narrowing):
    """``(snapshot, source key, payload)`` of ``model``'s rows in ``wanted``.

    ``wanted`` maps a snapshot to the Member DUIDs (text) to read in it, and
    ``member_field`` names the lookup that holds a row's Member. One
    statement reads them all, each snapshot through its own index range.
    """
    if not wanted:
        return []
    chosen = reduce(
        or_,
        (
            Q(snapshot_id=snapshot, **{member_field: sorted(keys)})
            for snapshot, keys in wanted.items()
        ),
    )
    found = model.objects.filter(chosen, **narrowing).values_list(
        "snapshot_id", "source_key", "payload__canonical"
    )
    return [
        (snapshot, key, json.loads(canonical)) for snapshot, key, canonical in found
    ]


def _roster(wanted, selected):
    """Each snapshot's roster rows of the ``wanted`` Members in ``selected``."""
    found = {}
    for snapshot, _key, row in _payloads(
        SnapshotRoster,
        wanted,
        "payload__member_key__in",
        payload__ministry_key__in=selected,
    ):
        found.setdefault(snapshot, []).append(row)
    return found


def ministry_names(snapshot_id, selected):
    """The ``selected`` Ministries (DUID text) as ``(DUID, name)``, by name."""
    catalog = dict(
        SnapshotMinistry.objects.filter(
            snapshot_id=snapshot_id, source_key__in=selected
        ).values_list("source_key", "payload__canonical")
    )
    named = [
        (
            int(duid),
            ministry_display_name(
                int(duid),
                json.loads(catalog[duid]).get("name") if duid in catalog else None,
            ),
        )
        for duid in selected
    ]
    return sorted(named, key=lambda pair: (pair[1].casefold(), pair[0]))


def read_rows(campaign_id, scope):
    """Every membership the Families kept in ``scope``, named, unsorted.

    Runs inside the caller's campaign read guard. Returns ``(rows,
    ministries, as_of)``: the rows, the campaign's Ministries and any other
    a row has as ``(DUID, name)`` pairs in name order, for the Ministry
    filter, and when the refresh behind the current ParishSoft data started,
    as on Home (None before the first load).
    """
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    values = campaign.active_configuration.values
    selected = [str(duid) for duid in values.get("ministry_duids") or ()]
    current = current_snapshot()
    if current is None:
        return [], [], None
    as_of, cursor = SourceSnapshot.objects.values_list("started_at", "cursor").get(
        pk=current
    )
    if not selected:
        return [], [], as_of
    families = counted_responses(campaign_id, scope)
    responses = [response for found in families for response in found]
    settings = form_settings(
        campaign_id, {response.configuration_id for response in responses}
    )
    reports = read_reports(campaign_id, scope)
    reported = reported_members(reports)
    # The Members each snapshot is read for, the current one with everyone.
    wanted = {}
    for response in responses:
        wanted.setdefault(response.snapshot_id, set()).update(
            response.members, reported.get(response.family_duid, ())
        )
    everyone = set().union(*wanted.values())
    wanted[current] = wanted.get(current, set()) | everyone
    asked = set(selected).union(*(shown for shown, _roles in settings.values()))
    rosters = _roster(wanted, sorted(asked))
    answered = {}
    for response in responses:
        if response.form not in answered:
            # The form's own configuration; the current one only if it
            # could not be read, which a stored response's should never be.
            shown, inactive = settings.get(
                response.configuration_id,
                (frozenset(selected), inactive_keys(values)),
            )
            answered[response.form] = held(
                rosters.get(response.snapshot_id, []), inactive, ministries=shown
            )
    now_rows = rosters.get(current, [])
    today = held(now_rows, inactive_keys(values), upcoming=True)
    present = held(now_rows, frozenset(), upcoming=True)
    members = {
        (snapshot, key): payload
        for snapshot, key, payload in _payloads(
            SnapshotMember, wanted, "source_key__in"
        )
    }
    rows = kept_rows(
        families,
        answered,
        today,
        present,
        {
            key: payload
            for (snapshot, key), payload in members.items()
            if snapshot == current
        },
        read_leaves(campaign_id, scope),
        commitment_start(values),
        reports,
        refresh_date(cursor),
    )
    # Each Member is named as the snapshot of the Family's latest answer has
    # them, so a Member who left ParishSoft keeps a name.
    for row in rows:
        payload = members.get((row.pop("named_in"), str(row["member_duid"])))
        row["member_name"] = member_name(payload) if payload else str(NAME_NOT_RECORDED)
        row["family_name"] = None
    # A Family the current data no longer has keeps no name: the page marks
    # it "Not in ParishSoft" (#1216).
    name_rows(current, rows)
    ministries = ministry_names(
        current, sorted(set(selected) | {str(row["ministry_duid"]) for row in rows})
    )
    return name_ministries(rows, dict(ministries)), ministries, as_of


def choose(rows, query):
    """The rows ``query`` shows, and each Status's count among its Ministry's.

    The counts follow the Ministry choice but not the Status choice, so each
    Status option can say how many rows it would show.
    """
    if query.ministry:
        rows = [row for row in rows if row["ministry_duid"] == int(query.ministry)]
    counts = Counter(row["status"] for row in rows)
    if query.status != EVERY_STATUS:
        rows = [row for row in rows if row["status"] == query.status]
    return rows, counts


def page_context(query, counts, ministries, total):
    """What the page's filters and its empty table say, beside its rows.

    ``counts`` are each Status's rows in the chosen Ministry (``choose``),
    ``ministries`` the Ministry filter's ``(DUID, name)`` pairs and ``total``
    how many rows there are before any filter, so an empty table can say
    which case it is (UI-R-031): nothing yet, nothing left to renew, or
    nothing that matches the filters it names.
    """
    ministry = dict(ministries).get(int(query.ministry)) if query.ministry else None
    return {
        "query": query,
        "statuses": [
            (key, label, counts.get(key, 0)) for key, label in STATUSES.items()
        ],
        "every_status": (EVERY_STATUS, sum(counts.values())),
        "ministries": ministries,
        "total": total,
        "undecided": counts.get(LEAVE_TO_REVIEW, 0),
        "status_name": str(STATUSES.get(query.status, _("Every status"))),
        "ministry_name": ministry or str(_("Every Ministry")),
    }


def end_cell(row):
    """The End date cell: the date, or why there is none."""
    if not row["in_parishsoft"]:
        return str(GONE_WORDS)
    return row["end_date"] or str(NO_END_WORDS)


def file_rows(rows, zone, *, time_text=None):
    """Each row's cells in ``HEADINGS`` order, its Answered time in ``zone``.

    ``time_text`` writes the time as text (the PDF); otherwise it stays a
    time, which the CSV writes with its offset and the XLSX as a date-time.
    """
    cells = []
    for row in rows:
        answered = row["submitted_at"].astimezone(zone)
        end = end_cell(row)
        cells.append(
            (
                row["family_name"] or str(GONE_WORDS),
                row["family_duid"],
                row["member_name"],
                row["member_duid"],
                row["ministry_name"],
                row["status_label"],
                row["roles"],
                dates.display_text(end, compact=True)
                if time_text and isinstance(end, date)
                else end,
                time_text(answered) if time_text else answered,
            )
        )
    return cells


def renewals_csv(rows, zone, *, testing=False):
    """The rows as CSV: one header row, then the table (reports spec, #966)."""
    buffer = io.BytesIO()
    with csv_writer(buffer) as writer:
        testing_files.open_csv(writer, testing)
        writer.writerow(HEADINGS)
        writer.writerows(
            [csv_cell(value) for value in line] for line in file_rows(rows, zone)
        )
    return buffer.getvalue()


def summary_line(rows):
    """How many memberships the file lists."""
    count = len(rows)
    return f"{count:,} {'membership' if count == 1 else 'memberships'} in this file."


def renewals_xlsx(
    rows, zone, *, parish, campaign, as_of, filters, data_as_of=None, testing=False
):
    """The rows as one styled sheet, then the "Report information" sheet.

    ``as_of`` is the download time and ``data_as_of`` the ParishSoft data's.
    """
    from .xlsx_design import table_workbook

    return table_workbook(
        HEADINGS,
        file_rows(rows, zone),
        sheet_title=TITLE,
        freeze_first_column=True,
        information=(
            ("Report", TITLE),
            ("Parish", parish),
            ("Campaign", campaign),
            *data_details(data_as_of, zone),
            ("Downloaded at", as_of.astimezone(zone)),
            ("Display time zone", zone.key),
            ("Filters", filters),
            ("Memberships in this file", f"{len(rows):,}"),
            ("Privacy", PRIVACY),
            *testing_files.details(testing),
        ),
        created=as_of,
    )


def renewals_pdf(
    rows, zone, *, parish, campaign, as_of, filters, data_as_of=None, testing=False
):
    """The rows as the shared framed zebra table (``pdf_design``).

    The same cells as the CSV and XLSX (#966), the times and dates in the
    parish's compact format; the caller lends that format (``dates.using``).
    """
    from .pdf_design import PdfFrame, Table, draw_table, table_pages

    frame = PdfFrame(
        title=TITLE,
        eyebrow=f"{parish} · {campaign}",
        stamp=f"Downloaded {dates.display_text(as_of.astimezone(zone))} ({zone.key})",
        details=(f"{summary_line(rows)} {filters}", *data_lines(data_as_of, zone)),
        notice=PRIVACY,
        note=testing_files.note(testing),
    )
    # The PDF's cells are text: the DUIDs too.
    cells = [
        tuple(str(cell) for cell in line)
        for line in file_rows(
            rows,
            zone,
            time_text=lambda moment: dates.display_text(moment, compact=True),
        )
    ]
    table = Table.fitted(HEADINGS, cells, PDF_WEIGHTS)
    pages = list(table_pages(table, cells, frame))
    output = io.BytesIO()
    frame.write(output, pages, len(pages), draw_table(table, frame), requested_at=as_of)
    return output.getvalue()


def filter_words(query, ministry_name):
    """The applied filters in words, for a file's report details."""
    status = (
        "Every status" if query.status == EVERY_STATUS else str(STATUSES[query.status])
    )
    return f"Status: {status}. Ministry: {ministry_name or 'Every Ministry'}."
