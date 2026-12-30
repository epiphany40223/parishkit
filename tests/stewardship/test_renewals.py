"""Memberships to renew (#3361): which rows, their Status, filters and files."""

import csv
import io
import re
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from random import Random
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.template.loader import render_to_string
from openpyxl import load_workbook

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import Capability, Principal, allows
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.reports import renewal_views, renewals
from parishkit.stewardship.reports.renewals import (
    CAME_BACK,
    EVERY_STATUS,
    LEAVE_TO_REVIEW,
    MEMBER_GONE,
    NO_END_DATE,
    RENEWED,
    ROLE_NOT_COUNTED,
    SORTING,
    TO_RENEW,
    Held,
    Join,
    Leave,
    RenewalQuery,
    Response,
)
from parishkit.stewardship.responses.ministry_rule import Standing
from parishkit.stewardship.web.tables import paginate

ANSWERED = datetime(2026, 11, 2, 15, 30, tzinfo=UTC)
ZONE = ZoneInfo("America/Chicago")
# Member 11's current record: still an active Member of Family 7.
HERE = {"11": {"family_key": "7", "active": True}}


def roster(member="11", ministry="4", *, role="Lector", end="2027-01-31", **extra):
    """One roster row as the snapshot stores it, current on its day."""
    return {
        "member_key": member,
        "ministry_key": ministry,
        "ministryRoleName": role,
        "endDate": end,
        "current": True,
        **extra,
    }


def response(members, *, snapshot="then"):
    """A Family's response, answering for ``members``, from ``snapshot``."""
    return Response(7, ANSWERED, snapshot, "configuration", members)


KEEP = {"11": {"join": [], "leave": []}}


def kept(answered, today, *, present=None, members_now=HERE, families=None, leaves=()):
    """``kept_rows`` for one Family whose one response, from "then", kept
    everything; ``answered`` is ``held`` of that snapshot."""
    families = families or [[response(KEEP)]]
    return renewals.kept_rows(
        families,
        {("then", "configuration"): answered},
        today,
        today if present is None else present,
        members_now,
        {(7, "11"): leaves},
    )


def row(**changes):
    """One named report row, as ``read_rows`` gives it."""
    return {
        "family_duid": 7,
        "family_name": "Smith, Ann and Bob",
        "member_duid": 11,
        "member_name": "Smith, Ann",
        "ministry_duid": 4,
        "ministry_name": "Choir",
        "roles": "Lector",
        "end_date": date(2027, 1, 31),
        "in_parishsoft": True,
        "status": TO_RENEW,
        "status_label": "To renew",
        "submitted_at": ANSWERED,
        **changes,
    }


def test_held_groups_roles_and_takes_the_latest_end():
    """Two roles in one Ministry are one membership; no end date wins."""
    found = renewals.held(
        [
            roster(role="Lector", end="2027-01-31"),
            roster(role="Cantor", end="2027-06-30"),
            roster(ministry="5", role=None, end="2027-01-31"),
            roster(ministry="5", role="Usher", end=None),
        ],
        frozenset(),
    )
    assert found[("11", "4")] == Held(frozenset({"Lector", "Cantor"}), "2027-06-30")
    assert found[("11", "5")] == Held(frozenset({"No role given", "Usher"}), None)


def test_held_skips_rows_not_current_and_roles_that_do_not_count():
    """A past row, or a role the campaign marks inactive, holds nothing."""
    found = renewals.held(
        [roster(current=False), roster(ministry="5", role="Former member")],
        frozenset({"former member"}),
    )
    assert found == {}


def test_held_keeps_only_the_forms_ministries():
    """A Ministry the form did not ask about was not shown, so not kept."""
    found = renewals.held(
        [roster(), roster(ministry="5")], frozenset(), ministries=frozenset({"4"})
    )
    assert set(found) == {("11", "4")}


def test_held_today_counts_a_renewal_that_starts_later():
    """Today's side counts a row not started yet: Staff may renew by adding
    a new row from the old end date on (review P3-3)."""
    rows = [
        roster(end="2027-02-28"),
        roster(current=False, startDate="2027-03-01", end="2028-02-28"),
    ]
    assert renewals.held(rows, frozenset())[("11", "4")].end == "2027-02-28"
    today = renewals.held(rows, frozenset(), upcoming=True)
    assert today[("11", "4")].end == "2028-02-28"


@pytest.mark.parametrize(
    ("then", "now", "status"),
    [
        ("2027-01-31", "2027-01-31", TO_RENEW),
        ("2027-01-31", "2026-12-31", TO_RENEW),
        ("2027-01-31", None, TO_RENEW),
        ("2027-01-31", "2028-01-31", RENEWED),
        ("2027-01-31", "no end", RENEWED),
        (None, "2027-01-31", NO_END_DATE),
        (None, None, NO_END_DATE),
    ],
)
def test_status_compares_the_end_dates(then, now, status):
    """Renewed only once ParishSoft holds a later end date, or none."""
    answered = Held(frozenset({"Lector"}), then)
    today = None if now is None else Held(frozenset(), None if now == "no end" else now)
    assert renewals.status_of(answered, today, present=today) == status


def test_status_says_why_a_row_can_never_be_renewed():
    """A Member gone, or a membership only in roles that no longer count,
    is not left To renew forever (review P2-3)."""
    then = Held(frozenset({"Lector"}), "2027-01-31")
    inactive = Held(frozenset({"Inactive"}), "2027-01-31")
    assert renewals.status_of(then, None, present=inactive) == ROLE_NOT_COUNTED
    assert renewals.status_of(then, None, gone=True) == MEMBER_GONE
    assert renewals.status_of(then, then, present=then, gone=True) == MEMBER_GONE


@pytest.mark.parametrize(
    ("payload", "gone"),
    [
        ({"family_key": "7", "active": True}, False),
        (None, True),
        ({"family_key": "8", "active": True}, True),
        ({"family_key": "7", "active": False}, True),
    ],
)
def test_member_gone_means_no_longer_an_active_member_of_the_family(payload, gone):
    """Missing, moved to another Family, or inactive or deceased."""
    assert renewals.member_gone(payload, 7) is gone


def test_kept_rows_lists_what_the_family_did_not_stop():
    """Continue is kept; a leave, or a Member not answered for, is not."""
    answered = renewals.held(
        [
            roster(),
            roster(ministry="5"),
            roster(member="12"),
        ],
        frozenset(),
    )
    today = renewals.held([roster(end="2028-01-31")], frozenset())
    rows = kept(
        answered,
        today,
        families=[[response({"11": {"join": [], "leave": [5]}})]],
        leaves=[made("accepted", 5)],
    )
    assert [(row["member_duid"], row["ministry_duid"]) for row in rows] == [(11, 4)]
    [row] = rows
    assert row["end_date"] == date(2028, 1, 31)
    assert row["status"] == RENEWED
    assert row["status_label"] == "Renewed"
    assert row["in_parishsoft"] is True
    assert row["submitted_at"] == ANSWERED


BEFORE, AFTER = ANSWERED - timedelta(days=1), ANSWERED + timedelta(days=1)


def made(state, own=4, now=None, *, version=1, decided=BEFORE, **times):
    """A ``Leave`` of ``own``, now about ``now``, on response ``version``."""
    request = Standing(("leave", own), ("leave", now or own), state, False)
    return Leave(request, version, None if state == "open" else decided, **times)


CONFIRMED = {"confirmed_at": BEFORE}
OUT = {"held_then": False, "held_now": False}
LAPSED = {"held_then": True, "held_now": False}
ENDING = {"held_then": False, "held_now": True}


@pytest.mark.parametrize(
    ("stopped", "leaves", "held", "leaving"),
    [
        ([], [], {}, False),
        # Nobody decided what the answer asks (#3307, or an Edit taken back).
        ([4], [], {}, None),
        ([4], [made("ignored", 5)], {}, None),
        ([4], [made("ignored")], {}, False),
        ([4], [made("open")], {}, None),
        ([4], [made("accepted")], {}, True),
        ([4], [made("accepted", decided=AFTER)], {}, True),
        # Moved to another Ministry, and moved here from one.
        ([4], [made("accepted", 4, 5)], {}, False),
        ([5], [made("accepted", 5, 4)], {}, True),
        # The parish added it, and then the Family chose to continue, or did so
        # and was then overruled.
        ([], [made("accepted", version=3)], {}, True),
        ([], [made("entered", undone_at=ANSWERED)], {}, None),
        ([], [made("entered", undone_at=BEFORE)], {}, True),
        # Moved here from 5; the Family continues this one and leaves 5.
        ([5], [made("entered", 5, 4, undone_at=ANSWERED), made("open", 5)], {}, None),
        # An accepted one outweighs one still to review.
        ([4, 5], [made("open"), made("accepted", 5, 4)], {}, True),
        # Confirmed. ParishSoft has them out, though perhaps not until its date.
        ([4], [made("confirmed", confirmed_at=AFTER)], OUT, True),
        ([], [made("confirmed", **CONFIRMED)], OUT, True),
        # The form still had the membership when the refresh Confirmed it later.
        ([4], [made("confirmed", confirmed_at=AFTER)], LAPSED, True),
        # ParishSoft has them again: the Family said so, or nobody did.
        ([], [made("confirmed", **CONFIRMED)], {}, False),
        ([4], [made("confirmed", confirmed_at=AFTER)], {}, CAME_BACK),
        ([], [made("confirmed", version=3, confirmed_at=AFTER)], {}, CAME_BACK),
        # The Family left it alone on a form that had it for a while only.
        ([], [made("confirmed", **CONFIRMED)], ENDING, CAME_BACK),
        # The Family chose to continue: Staff look, but it is no surprise.
        ([], [made("confirmed", undone_at=ANSWERED, **CONFIRMED)], {}, None),
        # ... and it lapsed again since, so nobody renewed it.
        ([], [made("confirmed", **CONFIRMED)], LAPSED, False),
        # A newer request decides, whatever the old one was.
        ([4], [made("confirmed", **CONFIRMED), made("open", version=3)], {}, None),
        ([4], [made("confirmed", **CONFIRMED), made("ignored", version=3)], {}, False),
        ([4], [made("confirmed", **CONFIRMED), made("accepted", version=3)], {}, True),
        # Ignored while ParishSoft still has them out: which one holds?
        ([4], [made("confirmed", **CONFIRMED), made("ignored", version=3)], OUT, None),
        # An older one is history.
        ([4], [made("ignored"), made("confirmed", version=2, **CONFIRMED)], OUT, True),
    ],
)
def test_leave_of_goes_by_what_holds_after_review(stopped, leaves, held, leaving):
    """Whether the Member leaves Ministry 4, or None: still to decide (#4029), or
    came back with nobody's word for it (#4156)."""
    answer = replace(response(KEEP), version=3)
    assert renewals.leave_of(4, leaves, stopped, answer, **held) == leaving


@pytest.mark.parametrize(
    ("stopped", "leave", "leaving"),
    [
        ([], made("entered"), None),
        ([4], made("entered"), True),
        # Edited on a page the Family had open: its own Ministry is still sent.
        ([5], made("accepted", 5, 4), True),
        ([], made("accepted", decided=AFTER), True),
        ([], made("accepted", version=3), True),
    ],
)
def test_an_older_form_never_says_what_it_showed(stopped, leave, leaving):
    """Then an answer after the decision that leaves it out is for Staff."""
    answer = replace(response(KEEP), version=3, reviewed=False)
    assert renewals.leave_of(4, [leave], stopped, answer) is leaving


@pytest.mark.parametrize(
    ("end", "day", "held"),
    [
        ("2026-12-31", date(2027, 1, 1), False),
        ("2027-01-01", date(2027, 1, 1), False),
        ("2027-02-28", date(2027, 1, 1), True),
        (None, date(2027, 1, 1), True),
        ("2026-12-31", None, True),
    ],
)
def test_a_membership_is_held_until_its_end_date(end, day, held):
    """As refresh checks read the roster; none is never held."""
    assert renewals.held_on(Held(frozenset(), end), day) is held
    assert renewals.held_on(None, day) is False


@pytest.mark.parametrize(
    ("then", "now", "status"),
    [
        ("2027-01-31", "2027-01-31", LEAVE_TO_REVIEW),
        ("2027-01-31", "2028-01-31", RENEWED),
        (None, None, NO_END_DATE),
    ],
)
def test_a_leave_to_review_only_takes_the_place_of_to_renew(then, now, status):
    """Where there is nothing to renew, the row says that instead."""
    [row] = kept(
        renewals.held([roster(end=then)], frozenset()),
        renewals.held([roster(end=now)], frozenset()),
        families=[[response({"11": {"join": [], "leave": [4]}})]],
        leaves=[made("open")],
    )
    assert row["status"] == status


GONE_BY = [made("confirmed", confirmed_at=AFTER)]


@pytest.mark.parametrize(
    ("then", "now", "leaves", "status"),
    [
        ("2027-01-31", "2027-01-31", GONE_BY, LEAVE_TO_REVIEW),
        ("2027-01-31", "2028-01-31", GONE_BY, LEAVE_TO_REVIEW),
        ("2027-01-31", None, GONE_BY, LEAVE_TO_REVIEW),
        (None, None, GONE_BY, LEAVE_TO_REVIEW),
        (None, "2028-01-31", GONE_BY, LEAVE_TO_REVIEW),
        # A newer request that Staff turned down says that the Member stays.
        ("2027-01-31", "2028-01-31", [*GONE_BY, made("ignored", version=2)], RENEWED),
        (None, None, [*GONE_BY, made("ignored", version=2)], NO_END_DATE),
        # One still to review does not hide the end date, as for any open leave.
        ("2027-01-31", "2028-01-31", [*GONE_BY, made("open", version=2)], RENEWED),
    ],
)
def test_a_confirmed_leave_that_came_back_is_never_renewed(then, now, leaves, status):
    """Its new end date is nobody's decision (#4156), so it is for Staff."""
    [row] = kept(
        renewals.held([roster(end=then)], frozenset()),
        renewals.held([roster(end=now)], frozenset()),
        families=[[response({"11": {"join": [], "leave": [4]}})]],
        leaves=leaves,
    )
    assert row["status"] == status


LEFT = {"was_confirmed": True, "confirmed_at": BEFORE}
STAYS, LEAVES = {"join": [], "leave": []}, {"join": [], "leave": [4]}


@pytest.mark.parametrize(
    ("leaves", "end", "changes", "status"),
    [
        ([made("confirmed", **LEFT)], "2028-01-31", {}, LEAVE_TO_REVIEW),
        ([made("confirmed", **LEFT)], "2027-01-31", {}, LEAVE_TO_REVIEW),
        # Still out of the Ministry: the leave is done.
        ([made("confirmed", **LEFT)], "out", {}, None),
        # Sent back: to enter again, then open, then turned down.
        ([made("accepted", was_confirmed=True)], "2028-01-31", {}, None),
        ([made("open", was_confirmed=True)], "2027-01-31", {}, LEAVE_TO_REVIEW),
        ([made("ignored", was_confirmed=True)], "2027-01-31", {}, TO_RENEW),
        ([made("ignored", was_confirmed=True)], "2028-01-31", {}, RENEWED),
        ([made("ignored", was_confirmed=True)], "out", {}, TO_RENEW),
        # A newer join says why. A leave that no refresh Confirmed is as good
        # (#4263), and without a request only the new end date tells.
        (
            [made("confirmed", **LEFT)],
            "2028-01-31",
            {"joins": [Join(3, 4, 4)]},
            None,
        ),
        ([made("ignored")], "2028-01-31", {}, RENEWED),
        ([], "2028-01-31", {}, RENEWED),
        # Sent back, then edited into Ministry 5: the Member stays in this one,
        # and a join is looked at for each of the two.
        ([made("accepted", 4, 5, was_confirmed=True)], "2028-01-31", {}, RENEWED),
        ([made("accepted", 4, 5, was_confirmed=True)], "2027-01-31", {}, TO_RENEW),
        (
            [made("accepted", 4, 5, was_confirmed=True)],
            "2028-01-31",
            {"joins": [Join(3, 5, 5)]},
            RENEWED,
        ),
        (
            [made("accepted", 4, 5, was_confirmed=True)],
            "2028-01-31",
            {"joins": [Join(3, 4, 4)]},
            None,
        ),
        # The other way round: made for 5, edited into this one and Confirmed.
        ([made("confirmed", 5, 4, **LEFT)], "2028-01-31", {}, LEAVE_TO_REVIEW),
        # The Member left the Family, or the last answer reports that they did.
        ([made("confirmed", **LEFT)], "2028-01-31", {"members_now": {}}, None),
        (
            [made("confirmed", **LEFT)],
            "2028-01-31",
            {"last": {}, "reports": {(7, "11"): {Stage.ENTERED_BY_HAND}}},
            None,
        ),
        # It only lacks them, and ParishSoft has them in the Family.
        ([made("confirmed", **LEFT)], "2028-01-31", {"last": {}}, LEAVE_TO_REVIEW),
        # A form between showed it, and the Family kept it or left again.
        (
            [made("confirmed", **LEFT)],
            "2028-01-31",
            {"middle": STAYS},
            RENEWED,
        ),
        (
            [made("confirmed", **LEFT), made("confirmed", version=2, **LEFT)],
            "2028-01-31",
            {"middle": LEAVES},
            LEAVE_TO_REVIEW,
        ),
    ],
)
def test_a_membership_only_an_earlier_form_showed(leaves, end, changes, status):
    """It goes by its leave (#4159): the last form had no word of it.
    ``changes`` are what the case has otherwise."""
    last = changes.get("last", {"11": STAYS})
    families = [response({"11": LEAVES})]
    if "middle" in changes:
        families.append(replace(response({"11": changes["middle"]}), version=2))
    families.append(replace(response(last, snapshot="without"), version=3))
    held = renewals.held([roster(end="2027-01-31")], frozenset())
    now = {} if end == "out" else renewals.held([roster(end=end)], frozenset())
    rows = renewals.kept_rows(
        [families],
        {families[0].form: held, families[-1].form: {}},
        now,
        now,
        changes.get("members_now", HERE),
        {(7, "11"): leaves},
        reports=changes.get("reports", {}),
        joins={(7, "11"): changes.get("joins", ())},
    )
    assert [row["status"] for row in rows] == ([] if status is None else [status])
    named = "without" if last else "then"
    assert all(row["named_in"] == named for row in rows)


def answer(version, *, join=(), leave=(), unable=False, members=None):
    """The Family's response ``version``, on a form of its own."""
    if members is None:
        members = {"11": {"join": list(join), "leave": list(leave)}}
    return Response(
        7,
        ANSWERED + timedelta(days=30 * version),
        f"form {version}",
        "configuration",
        members,
        version,
        unable=frozenset(members if unable else ()),
    )


def listed(shown, *answers, now=None, **others):
    """The rows of a Family that gave ``answers``. ``shown`` are the end dates
    its forms had for Ministry 4, "out" being none, and ``now`` today's."""
    forms = {
        response.form: {}
        if end == "out"
        else renewals.held([roster(end=end)], frozenset())
        for response, end in zip(answers, shown, strict=True)
    }
    today = {} if now is None else renewals.held([roster(end=now)], frozenset())
    given = {"members_now": HERE, "leaves": {}} | others
    return renewals.kept_rows([list(answers)], forms, today, today, **given)


FEB28, NEXT = "2027-02-28", "2028-02-28"


def test_a_wish_stays_after_an_answer_whose_form_lost_the_membership():
    """The reported case (#4263): kept in January, ended, answered in March. The
    row says when the answer that it goes by was given."""
    first, second = answer(1), answer(2)
    [row] = listed([FEB28, "out"], first, second)
    assert (row["status"], row["in_parishsoft"]) == (TO_RENEW, False)
    assert row["submitted_at"] == first.submitted_at
    assert row["named_in"] == second.snapshot_id
    # Two such answers in a row, and then somebody renews it.
    [row] = listed([FEB28, "out", "out"], first, second, answer(3))
    assert (row["status"], row["submitted_at"]) == (TO_RENEW, first.submitted_at)
    [row] = listed([FEB28, "out", "out"], first, second, answer(3), now=NEXT)
    assert (row["status"], row["end_date"]) == (RENEWED, date(2028, 2, 28))


@pytest.mark.parametrize(
    ("shown", "answers", "leaves", "statuses"),
    [
        # The last form that showed it decides: kept there, or left.
        ([FEB28, FEB28, "out"], [{"leave": [4]}, {}, {}], [], [TO_RENEW]),
        (
            [FEB28, FEB28, "out"],
            [{}, {"leave": [4]}, {}],
            [made("accepted", version=2)],
            [],
        ),
        # An earlier leave goes by its request, as it does with one answer.
        ([FEB28, "out"], [{"leave": [4]}, {}], [made("open")], [LEAVE_TO_REVIEW]),
        ([FEB28, "out"], [{"leave": [4]}, {}], [made("ignored")], [TO_RENEW]),
        ([FEB28, "out"], [{"leave": [4]}, {}], [made("entered")], []),
        ([FEB28, "out"], [{"leave": [4]}, {}], [], [LEAVE_TO_REVIEW]),
        # The parish added a leave since.
        ([FEB28, "out"], [{}, {}], [made("accepted", version=2)], []),
        # No form showed it: a new membership, which nobody has to decide.
        (["out", "out"], [{}, {}], [], []),
    ],
)
def test_the_last_form_that_showed_a_membership_decides(
    shown, answers, leaves, statuses
):
    """Any later form is silent about it (#4263)."""
    given = [answer(version, **said) for version, said in enumerate(answers, 1)]
    rows = listed(shown, *given, leaves={(7, "11"): leaves})
    assert [row["status"] for row in rows] == statuses


@pytest.mark.parametrize(
    ("later", "joins", "leaves", "statuses"),
    [
        # It asked to join again: Ministry requests has that, also once Staff
        # ignored it, until it is moved to another Ministry.
        ([{"join": [4]}], [Join(2, 4, 4)], [], []),
        ([{"join": [4]}, {"join": [4]}], [Join(2, 4, 4)], [], []),
        ([{"join": [4]}], [Join(2, 4, 4, ignored=True)], [], []),
        ([{"join": [4]}, {}], [Join(2, 4, 4, ignored=True)], [], []),
        ([{"join": [5]}], [Join(2, 5, 5, ignored=True)], [], [TO_RENEW]),
        # An ignored join doesn't say why a confirmed leave is undone (#4159).
        (
            [{"join": [4]}],
            [Join(2, 4, 4, ignored=True)],
            [made("ignored", was_confirmed=True)],
            [TO_RENEW],
        ),
        ([{"join": [4]}], [Join(2, 4, 5)], [], [TO_RENEW]),
        ([{"join": [5]}], [Join(2, 5, 4)], [], []),
        # An older join is why the Member was in it.
        ([{}], [Join(1, 4, 4)], [], [TO_RENEW]),
        # It took that back, or says that the Member cannot participate: somebody
        # must decide, and a leave that the parish adds does.
        ([{"join": [4]}, {}], [], [], [LEAVE_TO_REVIEW]),
        ([{"unable": True}], [], [], [LEAVE_TO_REVIEW]),
        ([{"unable": True}], [], [made("accepted", version=2)], []),
        ([{"unable": True}], [], [made("ignored", version=2)], [TO_RENEW]),
        ([{"unable": True}, {}], [], [], [TO_RENEW]),
    ],
)
def test_a_family_that_says_otherwise_on_a_later_form(later, joins, leaves, statuses):
    """What a form without the membership can still say of it (#4263)."""
    given = [answer(version, **said) for version, said in enumerate(later, 2)]
    rows = listed(
        [FEB28, *("out" for _ in given)],
        answer(1),
        *given,
        joins={(7, "11"): joins},
        leaves={(7, "11"): leaves},
    )
    assert [row["status"] for row in rows] == statuses


def test_cannot_participate_said_before_is_no_new_word():
    """Its leaves were turned down then, and the box is only still checked."""
    first = answer(1, leave=[4], unable=True)
    rows = listed(
        [FEB28, "out"],
        first,
        answer(2, unable=True),
        leaves={(7, "11"): [made("ignored")]},
    )
    assert [row["status"] for row in rows] == [TO_RENEW]


@pytest.mark.parametrize("last", [{"11": STAYS}, {}])
@pytest.mark.parametrize("payload", [None, {"family_key": "8", "active": True}])
def test_a_wish_of_a_member_who_is_gone_says_so(last, payload):
    """Moved, or out of the parish, before or after the later answer: Member
    gone, as with one answer (#4079), named as the last form that had them."""
    first = answer(1)
    second = answer(2, members=last)
    [row] = listed(
        [FEB28, "out"], first, second, members_now={"11": payload} if payload else {}
    )
    assert row["status"] == MEMBER_GONE
    assert row["named_in"] == (second if last else first).snapshot_id


@pytest.mark.parametrize(
    ("stages", "statuses"),
    [
        (None, [TO_RENEW]),
        ({Stage.IGNORED}, [TO_RENEW]),
        ({Stage.TO_REVIEW}, [LEAVE_TO_REVIEW]),
        ({Stage.ENTERED_BY_HAND}, []),
    ],
)
def test_a_wish_when_the_later_form_had_no_such_member(stages, statuses):
    """Without a report the form was silent: ParishSoft had the Member away for
    a while. A report of a move or a death decides, as for any row (#4035)."""
    reports = {} if stages is None else {(7, "11"): stages}
    rows = listed([FEB28, "out"], answer(1), answer(2, members={}), reports=reports)
    assert [row["status"] for row in rows] == statuses


IN_7 = {"family_key": "7", "active": True}


def reported_then(*later, stages, then=IN_7, shown=(FEB28, "out"), **others):
    """The rows of a Family whose first answer reports Member 11 gone, whose
    record was ``then``, and which gave the answers ``later``."""
    answers = [answer(1, members={}), *later]
    records = {("form 1", "11"): then} | {(r.snapshot_id, "11"): IN_7 for r in later}
    answers = renewals.with_absent(answers, {"11"}, records)
    reports = {(7, "11"): stages} if stages else {}
    return listed(shown, *answers, reports=reports, **others)


@pytest.mark.parametrize(
    ("last", "stages", "statuses"),
    [
        # Back on the form, with the report ignored or taken back since.
        (None, {Stage.IGNORED}, [TO_RENEW]),
        (None, None, [TO_RENEW]),
        # Reported again.
        ({}, {Stage.IGNORED}, [TO_RENEW]),
        ({}, {Stage.TO_REVIEW}, [LEAVE_TO_REVIEW]),
        ({}, {Stage.ENTERED_BY_HAND}, []),
    ],
)
def test_a_reported_members_row_stays_after_a_later_answer(last, stages, statuses):
    """The answer that reported them had a form that showed the membership, which
    has ended by the next one (#4035, #4263)."""
    rows = reported_then(answer(2, members=last), stages=stages)
    assert [row["status"] for row in rows] == statuses


def test_a_reported_members_leave_goes_by_its_request():
    """Also one of a Member no answer has: there is nothing else to read."""
    accepted = {(7, "11"): [made("accepted")]}
    again = answer(2, members={})
    assert reported_then(again, stages={Stage.IGNORED}, leaves=accepted) == []


def test_a_renewal_between_a_report_and_the_next_answer_counts():
    """The first form's end date is the one to beat, as for any Member."""
    given = {"stages": {Stage.IGNORED}, "shown": (FEB28, NEXT), "now": NEXT}
    [row] = reported_then(answer(2), **given)
    assert row["status"] == RENEWED


@pytest.mark.parametrize(
    "then", [None, IN_7 | {"family_key": "8"}, IN_7 | {"active": False}]
)
def test_another_familys_member_was_not_on_this_form(then):
    """One who joined this Family since: the form of its first answer is shared
    with their old Family, whose memberships it did not show here."""
    assert reported_then(answer(2), stages=None, then=then) == []


def test_a_wish_when_the_form_lost_the_member_and_not_the_membership():
    """Another Family's form of the same snapshot has the Member's membership;
    this Family's did not show it, so its wish stays."""
    [row] = listed([FEB28, FEB28], answer(1), answer(2, members={}), now=FEB28)
    assert (row["status"], row["named_in"]) == (TO_RENEW, "form 1")


def test_a_wish_without_an_end_date_has_nothing_to_renew():
    """As with one answer."""
    [row] = listed([None, "out"], answer(1), answer(2))
    assert row["status"] == NO_END_DATE


def test_a_role_that_does_not_count_is_no_return():
    """The Member left, and ParishSoft keeps them in a role that doesn't count:
    the leave stays done, so there is no row (#4156)."""
    then = renewals.held([roster(end="2027-01-31")], frozenset())
    inactive = renewals.held([roster(role="Inactive", end=None)], frozenset())
    family = [[response({"11": {"join": [], "leave": [4]}})]]
    assert kept(then, {}, present=inactive, families=family, leaves=GONE_BY) == []


@pytest.mark.parametrize(
    ("commitment", "refreshed", "listed"),
    [
        # Still sent on its last day, on which the refresh Confirmed the leave.
        (None, date(2027, 1, 31), []),
        (date(2027, 1, 1), date(2027, 1, 31), []),
        (date(2027, 2, 1), date(2027, 1, 5), []),
        # It lasts beyond the day the refresh check read.
        (None, date(2027, 1, 30), [LEAVE_TO_REVIEW]),
        (date(2027, 1, 1), date(2027, 1, 5), [LEAVE_TO_REVIEW]),
        (None, None, [LEAVE_TO_REVIEW]),
    ],
)
def test_a_return_is_judged_on_the_refresh_checks_day(commitment, refreshed, listed):
    """A membership over by the day a check reads is not back (#4156)."""
    family = [[response({"11": {"join": [], "leave": [4]}})]]
    then = renewals.held([roster(end=None)], frozenset())
    today = renewals.held([roster(end="2027-01-31")], frozenset())
    rows = renewals.kept_rows(
        family,
        {("then", "configuration"): then},
        today,
        today,
        HERE,
        {(7, "11"): GONE_BY},
        commitment,
        refreshed=refreshed,
    )
    assert [row["status"] for row in rows] == listed


@pytest.mark.parametrize(
    ("stages", "gone", "stays"),
    [
        (set(), False, False),
        ({Stage.IGNORED}, False, True),
        ({Stage.TO_REVIEW}, False, None),
        ({Stage.CONFLICT, Stage.IGNORED}, False, None),
        ({Stage.TO_ENTER_BY_HAND}, False, False),
        ({Stage.ENTERED_BY_HAND, Stage.IGNORED}, False, False),
        ({Stage.CONFIRMED}, True, False),
        ({Stage.CONFIRMED}, False, None),
    ],
)
def test_a_member_reported_gone_stays_once_that_is_ignored(stages, gone, stays):
    """Moved or deceased, as Staff decided it (#4035)."""
    assert renewals.staying(stages, gone=gone) is stays


def test_a_member_reported_gone_is_judged_by_the_answer_that_had_them():
    """An earlier answer's accepted leave still ends its membership."""
    answered = renewals.held([roster(), roster(ministry="5")], frozenset())
    earlier = response({"11": {"join": [], "leave": [5]}})
    latest = replace(response({}), version=2)
    rows = renewals.kept_rows(
        [[earlier, latest]],
        {latest.form: answered},
        answered,
        answered,
        HERE,
        {(7, "11"): [made("accepted", 5, decided=AFTER)]},
        reports={(7, "11"): {Stage.IGNORED}},
    )
    assert [(row["ministry_duid"], row["status"]) for row in rows] == [(4, TO_RENEW)]


def test_kept_rows_marks_a_membership_parishsoft_no_longer_sends():
    """A lapsed membership is still to renew, and says it is gone."""
    [gone] = kept(renewals.held([roster()], frozenset()), {})
    assert gone["status"] == TO_RENEW
    assert gone["in_parishsoft"] is False
    assert gone["end_date"] is None
    assert gone["roles"] == "Lector"
    assert renewals.end_cell(gone) == "Not in ParishSoft"


def test_kept_rows_shows_a_membership_whose_role_no_longer_counts():
    """ParishSoft still sends it, so its date and role show, not "Not in
    ParishSoft" (review P3-2), and its Status says why."""
    present = renewals.held([roster(role="Inactive")], frozenset())
    [row] = kept(renewals.held([roster()], frozenset()), {}, present=present)
    assert row["status"] == ROLE_NOT_COUNTED
    assert row["status_label"] == "Role no longer counts"
    assert row["roles"] == "Inactive" and row["in_parishsoft"] is True
    assert renewals.end_cell(row) == date(2027, 1, 31)


def test_kept_rows_marks_a_member_gone():
    """A Member who left the Family, or one ParishSoft no longer has, is
    gone, so a Member who moved between Families is renewed once (P3-5)."""
    answered = renewals.held([roster()], frozenset())
    moved = {"11": {"family_key": "8", "active": True}}
    [row] = kept(answered, answered, members_now=moved)
    assert row["status"] == MEMBER_GONE
    [row] = kept(answered, {}, members_now={})
    assert row["status"] == MEMBER_GONE


def test_a_moved_members_row_shows_the_end_date_parishsoft_has_now():
    """What the help says of merged records (#4079): the old record's row stays
    at Member gone, renewed or not, and its End date is today's; the Member has
    rows under the new Family only once it answers for them."""
    then = renewals.held([roster(end="2027-02-28")], frozenset())
    now = renewals.held([roster(end="2028-02-28")], frozenset())
    moved = {"11": {"family_key": "8", "active": True}}
    for today, end in ((then, date(2027, 2, 28)), (now, date(2028, 2, 28))):
        [row] = kept(then, today, members_now=moved)
        assert (row["family_duid"], row["status"]) == (7, MEMBER_GONE)
        assert renewals.end_cell(row) == end
    new = Response(8, ANSWERED, "then", "configuration", KEEP)
    old_row, new_row = kept(
        then, then, members_now=moved, families=[[response(KEEP)], [new]]
    )
    assert (old_row["family_duid"], old_row["status"]) == (7, MEMBER_GONE)
    assert (new_row["family_duid"], new_row["status"]) == (8, TO_RENEW)


def test_the_first_answer_sets_the_end_date_to_beat():
    """Answer, renew, answer again: still Renewed (review P2-1). The first
    response that showed the membership is the reference, not the latest,
    and a Member added later is compared from the first one that had them."""
    first = response(KEEP, snapshot="first")
    later = Response(
        7, ANSWERED, "later", "configuration", KEEP | {"12": {"join": [], "leave": []}}
    )
    answered = {
        first.form: renewals.held([roster(end="2027-02-28")], frozenset()),
        later.form: renewals.held(
            [roster(end="2028-02-28"), roster(member="12", end="2027-06-30")],
            frozenset(),
        ),
    }
    today = answered[later.form]
    rows = renewals.kept_rows(
        [[first, later]],
        answered,
        today,
        today,
        HERE | {"12": {"family_key": "7", "active": True}},
        {},
    )
    statuses = {row["member_duid"]: row["status"] for row in rows}
    assert statuses == {11: RENEWED, 12: TO_RENEW}
    assert all(row["named_in"] == "later" for row in rows)


@pytest.mark.parametrize(
    ("first", "end", "commitment", "status"),
    [
        # Entered during the campaign, to the period's last day or later.
        ([], "2027-12-31", date(2027, 1, 1), RENEWED),
        ([], "2028-01-01", date(2027, 1, 1), RENEWED),
        # Perhaps the old year's date, so Staff look.
        ([], "2027-12-30", date(2027, 1, 1), TO_RENEW),
        ([], "2026-12-31", date(2027, 1, 1), TO_RENEW),
        # No commitment period to go by.
        ([], "2027-12-31", None, TO_RENEW),
        # The first answer showed it with that date: not a renewal.
        ([roster(end="2027-12-31")], "2027-12-31", date(2027, 1, 1), TO_RENEW),
    ],
)
@pytest.mark.parametrize("members", [KEEP, {}])
def test_a_membership_entered_since_the_first_answer(
    first, end, commitment, status, members
):
    """Its first end date is already the new one (#4077), for a join and for a
    New Member (``members`` empty: the first answer doesn't have them yet)."""
    earlier = response(members, snapshot="first")
    latest = replace(response(KEEP), version=2)
    today = renewals.held([roster(end=end)], frozenset())
    [row] = renewals.kept_rows(
        [[earlier, latest]],
        {earlier.form: renewals.held(first, frozenset()), latest.form: today},
        today,
        today,
        HERE,
        {},
        commitment,
    )
    assert row["status"] == status


def every_membership_rows(
    families,
    answered,
    today,
    present,
    members_now,
    leaves,
    commitment,
    reports,
    day,
    joins,
):
    """``kept_rows`` as it would be without #4236: every Family goes through
    every membership of its forms. Slow, and the reference for which rows there
    are. A membership goes by the last form that showed it for a Member the
    Family answered for, else for one it reported gone."""
    rows = []
    for responses in families:
        latest = responses[-1]
        on_latest = [
            key
            for key in answered.get(latest.form, {})
            if key[0] in latest.members or (latest.family_duid, key[0]) in reports
        ]
        older = {}
        for response in responses[:-1]:
            for key in answered.get(response.form, {}):
                asked = key[0] in response.members
                if key not in on_latest and (asked or key[0] in response.absent):
                    older.setdefault(key, []).append((asked, response.version))
        # The newest that asked about the Member, else the newest of all.
        earlier = {key: responses[max(found)[1] - 1] for key, found in older.items()}
        for key in (*on_latest, *earlier):
            member, ministry = key
            person = (latest.family_duid, member)
            gone = renewals.member_gone(members_now.get(member), latest.family_duid)
            before = earlier.get(key)
            silent = before is not None and person not in reports
            stays = member in latest.members or silent
            if not stays:
                stays = renewals.staying(reports[person], gone=gone)
            left = [x for x in leaves.get(person, ()) if x.concerns(int(ministry))]
            if stays is False or (
                before and gone and any(leave.was_confirmed for leave in left)
            ):
                continue
            said = before and renewals.said_since(
                member,
                int(ministry),
                responses,
                before,
                leaves.get(person, ()),
                joins.get(person, ()),
            )
            if said:
                continue
            doubted = before is not None and said is None
            until = (before or latest).version
            had = [r for r in responses[:until] if member in r.members]
            answer = had[-1] if had else None
            now = today.get(key)
            leaving = renewals.leave_of(
                int(ministry),
                leaves.get(person, ()),
                answer.members[member].get("leave", ()) if answer else (),
                answer or before or latest,
                held_then=renewals.held_on(
                    answered[(before or latest).form][key], commitment
                ),
                held_now=renewals.held_on(now, day),
            )
            if leaving is True:
                continue
            then = renewals.first_held(responses, member, ministry, answered)
            status = renewals.status_of(then, now, present=present.get(key), gone=gone)
            first = key in answered.get(responses[0].form, {})
            if status == TO_RENEW and renewals.began_covered(first, now, commitment):
                status = RENEWED
            if status == TO_RENEW and (None in (leaving, stays) or doubted):
                status = LEAVE_TO_REVIEW
            if leaving == CAME_BACK and status in (TO_RENEW, RENEWED, NO_END_DATE):
                status = LEAVE_TO_REVIEW
            seen = now or present.get(key)
            rows.append(
                {
                    "family_duid": latest.family_duid,
                    "member_duid": int(member),
                    "ministry_duid": int(ministry),
                    "roles": ", ".join(sorted((seen or then).roles, key=str.casefold)),
                    "end_date": date.fromisoformat(seen.end)
                    if seen and seen.end
                    else None,
                    "in_parishsoft": seen is not None,
                    "status": status,
                    "status_label": str(renewals.STATUSES[status]),
                    "submitted_at": (before or latest).submitted_at,
                    "named_in": before.snapshot_id
                    if silent and member not in latest.members
                    else latest.snapshot_id,
                }
            )
    return rows


FAMILIES, MEMBERS, MINISTRIES = (7, 8, 9), ("11", "12", "13", "14", "15"), (4, 5)
ENDS = ("2026-12-31", "2027-01-31", "2027-12-31", "2028-01-31", None)


def mixture(seed):
    """Made-up answers of three Families about five Members, for ``kept_rows``.

    Members belong to several Families, or to none; forms are shared; Families
    answer up to three times, and Members move, are reported gone and return.
    """
    random = Random(seed)

    def memberships():
        """Some Members' memberships, in no order; "99" is nobody's Member."""
        keys = [(who, str(what)) for who in (*MEMBERS, "99") for what in MINISTRIES]
        return {
            key: Held(frozenset({random.choice(("Lector", "usher"))}), end)
            for key in random.sample(keys, random.randint(4, len(keys)))
            for end in [random.choice(ENDS)]
        }

    def leave():
        """A request to leave, in any state."""
        state = random.choice(("open", "ignored", "accepted", "entered", "confirmed"))
        moved = random.choice((None, None, *MINISTRIES))
        return made(
            state,
            random.choice(MINISTRIES),
            moved,
            version=random.randint(1, 3),
            decided=random.choice((BEFORE, AFTER)),
            confirmed_at=random.choice((BEFORE, AFTER))
            if state == "confirmed"
            else None,
            undone_at=random.choice((None, None, ANSWERED)),
            was_confirmed=state == "confirmed" or random.random() < 0.4,
        )

    forms = {(name, "configuration"): memberships() for name in ("a", "b", "c")}
    families, leaves, reports, joins = [], {}, {}, {}
    for duid in FAMILIES:
        answers = [
            Response(
                duid,
                ANSWERED + timedelta(hours=version),
                random.choice("abc"),
                "configuration",
                {
                    who: {
                        "join": random.choice(([], [], [4])),
                        "leave": random.choice(([], [], [4], [5])),
                    }
                    for who in random.sample(MEMBERS, random.randint(0, 4))
                },
                version,
                random.random() < 0.8,
                frozenset(random.sample(MEMBERS, random.randint(0, 1))),
            )
            for version in range(1, random.randint(1, 3) + 1)
        ]
        # Whose Member each was on each form.
        records = {
            (form, who): {"family_key": str(random.choice(FAMILIES)), "active": True}
            for form in "abc"
            for who in MEMBERS
        }
        families.append(renewals.with_absent(answers, {*MEMBERS}, records))
        for who in MEMBERS:
            if random.random() < 0.4:
                leaves[(duid, who)] = [leave() for _ in range(random.randint(1, 2))]
            if random.random() < 0.3:
                stages = (Stage.IGNORED, Stage.TO_REVIEW, Stage.CONFIRMED)
                reports[(duid, who)] = {random.choice(stages)}
            if random.random() < 0.2:
                joins[(duid, who)] = [
                    Join(
                        random.randint(1, 3),
                        random.choice(MINISTRIES),
                        random.choice(MINISTRIES),
                        random.random() < 0.3,
                    )
                ]
    members_now = {
        who: {"family_key": str(random.choice(FAMILIES)), "active": True}
        for who in MEMBERS
        if random.random() < 0.9
    }
    present = memberships()
    today = {key: value for key, value in present.items() if random.random() < 0.9}
    commitment = random.choice((None, date(2027, 1, 1)))
    known = (families, forms, today, present, members_now, leaves, commitment)
    return (*known, reports, None, joins)


def test_a_familys_own_members_give_the_rows_every_membership_gave():
    """The same rows (#4236), on many mixtures of answers, each kind of which
    must really have come up with a row."""
    kinds, statuses = Counter(), Counter()
    for seed in range(1500):
        given = mixture(seed)
        (
            families,
            _forms,
            _today,
            _present,
            members_now,
            _leaves,
            commitment,
            reports,
            _refreshed,
            _joins,
        ) = given
        rows = renewals.kept_rows(*given)
        reference = every_membership_rows(*given[:8], commitment, given[9])

        def place(row):
            """One membership of one Family: the page sorts the rows itself."""
            return row["family_duid"], row["member_duid"], row["ministry_duid"]

        assert sorted(rows, key=place) == sorted(reference, key=place), seed
        statuses.update(row["status"] for row in rows)
        answers = {found[-1].family_duid: found for found in families}
        listed = {(row["family_duid"], str(row["member_duid"])) for row in rows}
        for duid, who in listed:
            here = members_now.get(who, {}).get("family_key") == str(duid)
            stages = reports.get((duid, who), set())
            answered = who in answers[duid][-1].members
            kinds["two Families"] += any(
                (x, who) in listed for x in {*FAMILIES} - {duid}
            )
            kinds["moved"] += who in members_now and not here
            kinds["not in ParishSoft"] += who not in members_now
            kinds["reported, not in the answer"] += bool(stages) and not answered
            kinds["reported gone and back"] += stages == {Stage.CONFIRMED} and here
            kinds["several answers"] += len(answers[duid]) > 1
        kinds["an earlier answer's"] += any(
            row["submitted_at"] != answers[row["family_duid"]][-1].submitted_at
            for row in rows
        )
        kinds["only on the form of a report"] += any(
            any(who in answer.absent for answer in answers[duid])
            and not any(who in answer.members for answer in answers[duid][:-1])
            for duid, who in listed
        )
    assert set(statuses) == set(renewals.STATUSES)
    assert len(kinds) == 8 and all(kinds.values()), kinds


def test_a_family_looks_only_at_its_own_members(monkeypatch):
    """40 Families on one form: one check for each membership, not 40, and the
    form is gone through once (#4236)."""
    checked, passes = [], []

    class Form(dict):
        """A form's memberships, counting how often all are gone through."""

        def __iter__(self):
            """Count this pass."""
            passes.append(1)
            return super().__iter__()

    real = renewals.member_gone

    def counted(payload, family_duid):
        """Count this check."""
        checked.append(family_duid)
        return real(payload, family_duid)

    monkeypatch.setattr(renewals, "member_gone", counted)
    duids = range(100, 140)
    form = Form(
        {
            (str(duid), ministry): Held(frozenset({"Lector"}), "2027-01-31")
            for duid in duids
            for ministry in ("4", "5")
        }
    )
    families = [
        [Response(duid, ANSWERED, "then", "configuration", {str(duid): {"leave": []}})]
        for duid in duids
    ]
    now = {str(duid): {"family_key": str(duid), "active": True} for duid in duids}
    rows = renewals.kept_rows(
        families, {("then", "configuration"): form}, dict(form.items()), {}, now, {}
    )
    assert len(rows) == 80
    assert Counter(checked) == dict.fromkeys(duids, 2)
    assert len(passes) == 1


def test_earlier_forms_cost_a_family_only_its_own_members(monkeypatch):
    """40 Families that answered three times, the last form without any of it:
    each form is gone through once, and each wish checked once (#4263)."""
    checked, real = [], renewals.said_since

    def counted(member, *given):
        """Count this check."""
        checked.append(member)
        return real(member, *given)

    grouped, group = [], renewals.by_member

    def grouping(shown):
        """Count this form."""
        grouped.append(1)
        return group(shown)

    monkeypatch.setattr(renewals, "said_since", counted)
    monkeypatch.setattr(renewals, "by_member", grouping)
    duids = range(100, 140)
    full = {
        (str(duid), ministry): Held(frozenset({"Lector"}), "2027-01-31")
        for duid in duids
        for ministry in ("4", "5")
    }
    families = [
        [
            Response(
                duid,
                ANSWERED,
                f"form {version}",
                "configuration",
                {str(duid): {"join": [], "leave": []}},
                version,
            )
            for version in (1, 2, 3)
        ]
        for duid in duids
    ]
    forms = {response.form: full for response in families[0][:2]}
    now = {str(duid): {"family_key": str(duid), "active": True} for duid in duids}
    rows = renewals.kept_rows(families, forms, {}, {}, now, {})
    assert {row["status"] for row in rows} == {TO_RENEW} and len(rows) == 80
    assert Counter(checked) == dict.fromkeys(map(str, duids), 2)
    assert len(grouped) == 3


def test_query_parse_accepts_only_closed_choices():
    """Status is one of the choices, and the Ministry a plain DUID."""
    assert RenewalQuery.parse({}) == RenewalQuery(TO_RENEW, "")
    assert RenewalQuery.parse({"status": "all", "ministry": "4"}) == RenewalQuery(
        EVERY_STATUS, "4"
    )
    for bad in ({"status": "lapsed"}, {"ministry": "04"}, {"ministry": "x"}):
        with pytest.raises(ValueError):
            RenewalQuery.parse(bad)


def test_choose_counts_each_status_within_the_ministry():
    """The counts follow the Ministry choice, not the Status choice."""
    rows = [
        row(),
        row(status=RENEWED),
        row(ministry_duid=5),
        row(ministry_duid=5, status=NO_END_DATE),
    ]
    shown, counts = renewals.choose(rows, RenewalQuery(TO_RENEW, "4"))
    assert shown == [rows[0]]
    assert counts == {TO_RENEW: 1, RENEWED: 1}
    shown, counts = renewals.choose(rows, RenewalQuery(EVERY_STATUS, ""))
    assert shown == rows
    assert sum(counts.values()) == 4


def test_default_order_keeps_a_family_together():
    """By Family, then Member, then Ministry; a gone Family last."""
    rows = [
        row(member_name="Smith, Bob", member_duid=12),
        row(family_name=None, family_duid=3),
        row(ministry_name="Altar", ministry_duid=9),
        row(family_name="Jones, Al", family_duid=8),
    ]
    ordered = renewals.SORTING.sort_rows(rows, renewals.SORTING.default)
    assert ordered == [rows[3], rows[2], rows[0], rows[1]]


def test_csv_has_the_page_columns_and_local_times():
    """One header row, the page's columns, the Answered time in the zone."""
    body = renewals.renewals_csv([row(), row(in_parishsoft=False, end_date=None)], ZONE)
    lines = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    assert lines[0] == list(renewals.HEADINGS)
    assert lines[1] == [
        "Smith, Ann and Bob",
        "",
        "7",
        "Smith, Ann",
        "11",
        "Choir",
        "To renew",
        "Lector",
        "2027-01-31",
        "2026-11-02 09:30:00-06:00",
    ]
    assert lines[2][8] == "Not in ParishSoft"


def test_the_files_say_which_families_have_left(monkeypatch):
    """ParishSoft status, right after the name, holds the page's badge (#4315),
    and the name of a Family that ParishSoft no longer has is blank."""
    rows = [
        row(),
        row(family_name="Jones, Al", family_duid=8),
        row(family_name=None, family_duid=9, status=MEMBER_GONE),
    ]
    read = []

    def left(campaign_id, rows):
        """A ``link_families`` stand-in: Family 8 has left the campaign."""
        read.append((campaign_id, len(rows)))
        for each in rows:
            each["family_active"] = each["family_duid"] != 8

    monkeypatch.setattr(renewal_views, "link_families", left)
    body = renewal_views.export_body(5, rows, RenewalQuery(), [], "csv", ZONE)
    lines = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    assert read == [(5, 3)]
    assert [line[:3] for line in lines] == [
        ["Family", "ParishSoft status", "Family DUID"],
        ["Smith, Ann and Bob", "", "7"],
        ["Jones, Al", "No longer in this campaign", "8"],
        ["", "Not in ParishSoft", "9"],
    ]


def test_columns_put_status_right_after_ministry():
    """Status follows Ministry, ahead of Role and the dates, so it stays in
    view at 1366 px (#3361, Administrator 2026-12-20); each name is right
    before its DUID (Admin table column order). The files share the order, with
    ParishSoft status right after the Family's name (#4315)."""
    assert renewals.HEADINGS == (
        "Family",
        "ParishSoft status",
        "Family DUID",
        "Member",
        "Member DUID",
        "Ministry",
        "Status",
        "Role",
        "End date in ParishSoft",
        "Answered",
    )
    assert len(renewals.PDF_WEIGHTS) == len(renewals.HEADINGS)


def test_page_headings_and_cells_follow_the_file_columns():
    """The page's headings, and a row's cells, are in ``HEADINGS`` order
    (ui-conventions "Downloaded files": the files match the page), but for
    ParishSoft status, which the page draws as the name's badge."""
    files = [name for name in renewals.HEADINGS if name != "ParishSoft status"]
    html = page([row()])
    head, body = html.split("</thead>", 1)
    headings = cell_texts(head.split("<thead>", 1)[1])
    assert len(headings) == len(files)
    for shown, heading in zip(headings, files, strict=True):
        assert shown.startswith(heading)
    assert cell_texts(body.split("</tr>", 1)[0])[:8] == [
        "Smith, Ann and Bob",
        "7",
        "Smith, Ann",
        "11",
        "Choir",
        "To renew",
        "Lector",
        "Jan 31, 2027",
    ]


def cell_texts(html):
    """Each ``<th>`` or ``<td>`` in ``html`` as its text, tags removed."""
    cells = re.findall(r"<t[hd][\s>].*?</t[hd]>", html, re.S)
    return [" ".join(re.sub(r"<[^>]+>", " ", cell).split()) for cell in cells]


def test_xlsx_names_the_filters():
    """The workbook's information sheet says which rows it holds."""
    body = renewals.renewals_xlsx(
        [row()],
        ZONE,
        parish="P",
        campaign="C",
        as_of=ANSWERED,
        filters=renewals.filter_words(RenewalQuery(TO_RENEW, "4"), "Choir"),
    )
    book = load_workbook(io.BytesIO(body))
    table, information = book.worksheets
    assert [cell.value for cell in table[1]] == list(renewals.HEADINGS)
    values = {line[0]: line[1] for line in information.iter_rows(values_only=True)}
    assert values["Filters"] == "Status: To renew. Ministry: Choir."
    assert values["Memberships in this file"] == "1"


def test_files_say_how_old_their_parishsoft_data_is(monkeypatch):
    """The XLSX's information sheet and the PDF's header give the data's time
    (#4239), apart from the download's; before a first load neither does."""
    from parishkit.stewardship.reports import pdf_design

    frames = []
    make = pdf_design.PdfFrame

    def keep(**values):
        """Keep each frame's lines under the title."""
        frames.append(values["details"])
        return make(**values)

    monkeypatch.setattr(pdf_design, "PdfFrame", keep)
    place = dict(parish="P", campaign="C", as_of=ANSWERED, filters="F")

    def files(**data):
        """The information sheet's values and the PDF's header lines."""
        book = load_workbook(
            io.BytesIO(renewals.renewals_xlsx([], ZONE, **place, **data))
        )
        renewals.renewals_pdf([], ZONE, **place, **data)
        sheet = book["Report information"]
        return dict(sheet.iter_rows(values_only=True)), frames.pop()

    read = ANSWERED - timedelta(hours=8)
    values, lines = files(data_as_of=read)
    assert values["ParishSoft data as of"] == datetime(2026, 11, 2, 1, 30)
    assert values["Downloaded at"] == datetime(2026, 11, 2, 9, 30)
    assert lines[1] == "ParishSoft data as of November 2, 2026 at 1:30 AM CST."
    values, lines = files()
    assert "ParishSoft data as of" not in values and len(lines) == 1


def test_pdf_renders():
    """The PDF is drawn, in the parish's compact formats."""
    body = renewals.renewals_pdf(
        [row()],
        ZONE,
        parish="P",
        campaign="C",
        as_of=ANSWERED,
        filters=renewals.filter_words(RenewalQuery(), None),
    )
    assert body.startswith(b"%PDF")


def page(rows, query=None, *, testing=False):
    """The page as the view draws it, for ``rows`` and ``query``."""
    query = query or RenewalQuery()
    shown, counts = renewals.choose(rows, query)
    table = paginate(
        shown, {}, carry=list(query.form_values().items()), sorting=SORTING
    )
    return render_to_string(
        "stewardship/memberships-to-renew.html",
        renewals.page_context(query, counts, [(4, "Choir"), (5, "Ushers")], len(rows))
        | {"table": table, "as_of": ANSWERED, "testing": testing},
    )


def test_page_lists_the_rows_with_their_filters():
    """The rows, the Status counts, the Ministry choices and the download."""
    html = page([row(), row(member_duid=12, status=RENEWED, status_label="Renewed")])
    assert "<h1>Memberships to renew</h1>" in html
    assert '<option value="to_renew" selected>To renew (1)</option>' in html
    assert '<option value="renewed">Renewed (1)</option>' in html
    assert '<option value="member_gone">Member gone (0)</option>' in html
    assert '<option value="all">Every status (2)</option>' in html
    assert '<option value="4">Choir</option>' in html
    assert "Smith, Ann" in html and "Lector" in html
    assert 'action="/admin/reports/memberships-to-renew/exports/"' in html
    assert "data-testing-answers" not in html
    # An in-place Apply takes the fresh counts into the kept menu (P2-2).
    assert '<select id="renewals-status" name="status" data-sync-options>' in html


def test_page_status_is_a_word_an_icon_and_a_colour():
    """UI-R-022: each Status is a badge with its own icon."""
    html = page(
        [
            row(status=status, status_label=str(label), member_duid=index)
            for index, (status, label) in enumerate(renewals.STATUSES.items())
        ],
        RenewalQuery(EVERY_STATUS, ""),
    )
    for icon, tone, label in (
        ("clock", "info", "To renew"),
        ("pause", "warning", "Leave to review"),
        ("check", "success", "Renewed"),
        ("minus", "neutral", "No end date"),
        ("off", "neutral", "Role no longer counts"),
        ("stop", "neutral", "Member gone"),
    ):
        assert f'<span class="badge badge-{tone}">' in html
        assert f'icons.svg#i-{icon}"/></svg>{label}</span>' in html


def test_page_marks_a_gone_family_and_membership():
    """A Family or membership the data no longer has says so."""
    html = page([row(family_name=None, in_parishsoft=False, end_date=None)])
    assert html.count("Not in ParishSoft") >= 2


def test_page_says_why_its_table_is_empty():
    """UI-R-031: nothing yet, nothing left to renew, or no match for the
    filters it names (review P3-6)."""
    html = page([])
    assert "No memberships yet." in html and "Nothing to renew" not in html
    html = page([row(status=RENEWED, status_label="Renewed")])
    assert "Nothing to renew" in html
    assert "at Leave to review" not in html
    html = page([row(status=LEAVE_TO_REVIEW), row(status=LEAVE_TO_REVIEW)])
    assert "2 are at Leave to review: decide them too." in html
    html = page([row()], RenewalQuery(RENEWED, "5"))
    assert (
        "No memberships match these filters: Status Renewed, Ministry Ushers."
    ) in html
    html = page([row(ministry_duid=5)], RenewalQuery(EVERY_STATUS, "4"))
    assert "Status Every status, Ministry Choir." in html


def test_page_in_testing_shows_the_notice_in_the_table_region():
    """The Testing answers notice redraws with the table."""
    html = page([row()], testing=True)
    region = html.split("data-table-region", 1)[1]
    assert "data-testing-answers" in region


def test_only_administrators_and_staff_may_open_it():
    """The menu entry and the page check the same capability, which a
    Ministry leader does not hold: the rows span every Ministry."""
    [entry] = [
        entry for entry in navigation.MENU if entry.name == "memberships_to_renew"
    ]
    assert entry.capability is Capability.CAMPAIGN_REPORT
    leader = Principal(uuid4(), frozenset({"ministry_leader"}), frozenset({4}))
    staff = Principal(uuid4(), frozenset({"staff"}), frozenset())
    assert not allows(leader, Capability.CAMPAIGN_REPORT)
    assert allows(staff, Capability.CAMPAIGN_REPORT)
    assert allows(staff, Capability.REPORT_EXPORT)
