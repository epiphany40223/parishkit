"""The roster changes to enter: eligibility and Ministry requests' roster rows.

Roster changes to enter (#528 step 4, #1687) was folded into Ministry
requests (R39 finding 2): Staff mark roster changes at its Stage To enter by
hand, where the rows a review stage leaves out (a Member no longer in
ParishSoft) offer Entered by hand alone, with no note. The list's own file
went with ``export roster`` (#2780); Ministry requests' export carries the
roster-entry columns.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.pipeline import Decision, Placement, Stage
from parishkit.stewardship.reports.ministry_worklist import row_names
from parishkit.stewardship.workflows.roster import eligible

WHEN = datetime(2054, 10, 5, 14, 30, tzinfo=UTC)


def roster_row(**values):
    """One listed roster change, as Ministry requests' roster rows carry it,
    with overrides; ``roster_entered`` sets its stage."""
    row = {
        "id": "1",
        "member_name": "Sample, Pat",
        "member_label": "Sample, Pat",
        "member_duid": 3,
        "member_status": "current",
        "source_mark": None,
        "family_name": "Sample, Pat and Lee",
        "family_duid": 1,
        "ministry_name": "Food pantry",
        "family_ministry_name": "Food pantry",
        "ministry_duid": 9,
        "action": "join",
        "state": "resolved",
        "outcome": "joined",
        "source_resolved": False,
        "resolved_at": WHEN,
        "submitted_at": WHEN - timedelta(days=2),
        "decided_by": "admin@example.org",
        "decided_at": WHEN,
        "note": "Called the Family",
        "latest": True,
        "roster_entered": True,
        "roster_sequence": 1,
        "roster_by": "staff@example.org",
        "roster_at": WHEN,
    } | values
    stage = Stage.ENTERED_BY_HAND if row["roster_entered"] else Stage.TO_ENTER_BY_HAND
    decision = (
        Decision.ADDED
        if row.get("parish_added")
        else Decision.ACCEPTED_EDITED
        if row.get("reviewed_ministry_duid")
        else Decision.ACCEPTED
    )
    row.setdefault("placement", Placement(stage, decision))
    row.setdefault("stage", row["placement"].stage.value)
    return row


def test_only_person_resolved_roster_changes_take_the_tick():
    """Resolved joins and leaves with no resolution source; nothing else."""
    base = {"state": "resolved", "outcome": "joined", "source_resolved": False}
    assert eligible(base)
    assert eligible(base | {"outcome": "leave_confirmed"})
    assert not eligible(base | {"source_resolved": True})
    assert not eligible(base | {"outcome": "declined"})
    assert not eligible(base | {"state": "superseded"})


def tick_html(row, **context):
    """The roster tick template rendered for one row and context."""
    from django.template.loader import render_to_string

    return render_to_string(
        "stewardship/roster-tick.html", {"row": row, "roster_key": "k"} | context
    ).strip()


def test_queue_status_cell_says_one_short_line():
    """The follow-up queue's Status cell says only Entered or Not yet
    entered, and never draws the form; who and when are on the request
    page."""

    def cell(**values):
        """The tick as the queue's Status cell draws it for Staff."""
        row = roster_row(roster_eligible=True, source_resolved=False) | values
        return tick_html(row, can_tick=True, compact=True, mutable=True)

    assert cell() == "<br>Entered by hand"
    assert cell(roster_entered=False) == "<br>To enter by hand"
    assert "staff@example.org" not in cell()


def test_the_request_pages_forms_hold_what_the_page_showed():
    """The mark sends the request's version and the undo the stage shown, so
    a request that moved since without its tick is refused (#3752)."""
    from parishkit.stewardship.reports.ministry_followup_views import undo_words

    row = roster_row(
        id=UUID(int=1),
        version=4,
        roster_eligible=True,
        source_resolved=False,
        roster_entered=False,
        roster_sequence=2,
    )
    mark = tick_html(row, can_tick=True, mutable=True)
    assert '<input type="hidden" name="version" value="4">' in mark
    assert '<input type="hidden" name="sequence" value="3">' in mark
    for stage in (Stage.ENTERED_BY_HAND, Stage.CONFIRMED):
        undo = tick_html(
            row | {"roster_entered": True},
            can_tick=True,
            mutable=True,
            roster_undo=undo_words("Pat", Placement(stage, Decision.ACCEPTED)),
        )
        assert f'<input type="hidden" name="seen_stage" value="{stage.value}">' in undo


def test_a_leader_sees_no_tick_at_all():
    """A Ministry leader (no can_tick) gets nothing: no state, who, when or
    form, on the request page or in the queue (#1160)."""
    for entered in (True, False):
        row = roster_row(
            roster_eligible=True, source_resolved=False, roster_entered=entered
        )
        for compact in (True, False):
            assert tick_html(row, can_tick=False, compact=compact, mutable=True) == ""


STAFF = Principal(UUID(int=97), frozenset({"staff"}))
LEADER = Principal(UUID(int=98), frozenset({"ministry_leader"}), frozenset({9}))
GONE = ("Not in ParishSoft", "ParishSoft no longer has this Member")


def request_row(**values):
    """One follow-up selection row of an accepted join, with overrides."""
    return {
        "id": str(UUID(int=1)),
        "version": 2,
        "member_name": "Sample, Pat",
        "member_label": "Sample, Pat",
        "member_duid": 3,
        "member_status": "current",
        "source_mark": None,
        "ministry_name": "Food pantry",
        "ministry_duid": 9,
        "action": "join",
        "state": "resolved",
        "outcome": "joined",
        "source_resolved": False,
        "latest": True,
        "in_campaign": True,
        "cannot_serve": False,
        "reviewed_ministry_duid": None,
        "reviewed_ministry_name": None,
        "parish_added": False,
        "added_in_place_of_id": None,
        "last_contact_at": None,
        "submitted_at": WHEN,
    } | values


def requests_worklist(rows, *, principal=STAFF, stage="to_enter_by_hand", marks=None):
    """Ministry requests' worklist for detached selection ``rows``, at ``stage``."""
    from django.urls import reverse

    from parishkit.stewardship.reports.ministry_worklist import (
        WorklistQuery,
        place,
        worklist_context,
    )

    result = {
        "rows": rows,
        "ministries": [dict(duid=9, name="Food pantry", in_campaign=True)],
        "metadata": {},
    }
    place(result, principal, marks=marks or {})
    return worklist_context(
        UUID(int=92),
        WorklistQuery(stage=stage),
        principal,
        result,
        token="",
        mutable=True,
        action=reverse("admin:ministry_report"),
        decisions={},
        asked={},
        families={},
    )["worklist"]


def test_staff_views_keep_the_roster_rows_the_review_stages_leave_out():
    """The every-revision read keeps a Staff view's current requests for
    current Members, and every accepted join or leave still to enter for a
    Member no longer in ParishSoft; the "No longer in ParishSoft" choice keeps
    only such Members' rows. An Ignored request the parish added that the
    Family then chose itself is History's."""
    from parishkit.stewardship.reports.ministry_worklist import (
        listed,
        outranked,
        roster_only,
    )

    current = request_row(state="in_progress", outcome=None)
    withdrawn = request_row(state="cancelled", outcome=None)
    gone_open = request_row(state="new", outcome=None, source_mark=GONE)
    gone_roster = request_row(source_mark=GONE)
    outdone = request_row(outcome="declined", latest=False, parish_added=True)
    rows = (current, withdrawn, gone_open, gone_roster, outdone)
    assert [listed(row, "current") for row in rows] == [True, False, False, True, False]
    assert [outranked(row) for row in rows] == [False, True, False, False, True]
    gone = [listed(row, "gone") for row in (current, gone_open, gone_roster)]
    assert gone == [False, True, True]
    assert [roster_only(row) for row in rows] == [False, False, False, True, False]


def test_by_ministry_adds_staffs_roster_rows_under_the_ministry_in_force():
    """By Ministry's Join and Leave counts add the roster rows a Staff
    view lists and the summary leaves out (#2331), each under its Ministry
    in force (the Edit's, else the Family's); a plain view's own rows hold
    them all, a filtered one does not."""
    from parishkit.stewardship.reports.ministry_worklist import (
        WorklistQuery,
        plain_view,
        roster_counts,
    )

    rows = [
        request_row(state="in_progress", outcome=None),
        request_row(source_mark=GONE),
        request_row(source_mark=GONE, reviewed_ministry_duid=4),
        request_row(action="leave", outcome="leave_confirmed", source_mark=GONE),
    ]
    assert roster_counts(rows) == {(9, "join"): 1, (4, "join"): 1, (9, "leave"): 1}
    assert plain_view(WorklistQuery()) and plain_view(WorklistQuery(stage="all"))
    for values in ({"search": "x"}, {"ministry": "9"}, {"kind": "join"}):
        assert not plain_view(WorklistQuery(**values)), values
    assert not plain_view(WorklistQuery(members="gone"))


def test_a_roster_row_offers_entered_by_hand_alone_with_no_note():
    """At To enter by hand an ordinary accepted request offers Back to review
    (its pressed Accept, #2131) and Entered by hand; a Member no longer in
    ParishSoft's offers Entered by hand alone. Its dialog hides the note (the
    ``no_note`` choice), and the bulk bar's Entered by hand does too."""
    rows = [
        request_row(id=str(UUID(int=1))),
        request_row(id=str(UUID(int=2)), source_mark=GONE, member_name=""),
    ]
    worklist = requests_worklist(rows)
    _, gone = worklist.rows
    offered = [
        [icon["decide"] for icon in row["icons"] if icon["active"]]
        for row in worklist.rows
    ]
    assert offered == [
        ["back_to_review", "entered_by_hand"],
        ["entered_by_hand"],
    ]
    assert gone["kinds"] == "entered_by_hand"
    assert {icon["choice"] for icon in gone["icons"] if icon["active"]} == {"no_note"}
    bulk = {button["value"]: button["choice"] for button in worklist.bulk}
    assert bulk["entered_by_hand"] == "no_note"


def test_two_requests_never_share_a_name():
    """A Member can have several requests about one Ministry (#3325). Each control,
    dialog and notice names its own row: by what it asks, and then by date. A row
    in History, listed apart, changes no name."""
    edited = dict(reviewed_ministry_duid=11, reviewed_ministry_name="Ushers")
    open_row = dict(state="new", outcome=None)
    later = WHEN + timedelta(days=1)
    rows = [
        request_row(id="a", **edited),
        request_row(id="b", submitted_at=later, **open_row),
        request_row(id="c", **open_row),
        request_row(id="d", action="leave", **open_row),
        request_row(id="e", ministry_name="Ushers", **open_row),
        request_row(id="f", state="cancelled", outcome=None),
    ]
    assert row_names(rows) == {
        "a": "Sample, Pat — Food pantry (edited into Ushers)",
        "b": "Sample, Pat — Food pantry (join, 2 of 2 by date)",
        "c": "Sample, Pat — Food pantry (join, 1 of 2 by date)",
        "d": "Sample, Pat — Food pantry (leave)",
        "e": "Sample, Pat — Ushers",
        "f": "Sample, Pat — Food pantry",
    }
    worklist = requests_worklist(
        [row | {"id": str(UUID(int=i))} for i, row in enumerate(rows)],
        stage="to_review",
    )
    assert len(worklist.rows) == len({row["name"] for row in worklist.rows}) == 4


def test_two_members_of_one_name_are_told_apart_by_their_duids():
    """Their requests for one Ministry are of two people, so the names say whom
    (#4347); a New Member has no DUID yet."""
    rows = [
        request_row(id="a"),
        request_row(id="b", member_duid=4),
        request_row(id="c", member_duid=None, proposed_id="x"),
        request_row(id="d", member_duid=5, ministry_name="Ushers"),
    ]
    assert row_names(rows) == {
        "a": "Sample, Pat — Food pantry (Member DUID 3)",
        "b": "Sample, Pat — Food pantry (Member DUID 4)",
        "c": "Sample, Pat — Food pantry (New Member)",
        "d": "Sample, Pat — Ushers",
    }


def test_an_entered_row_says_who_marked_it_and_a_leader_sees_accepted():
    """At Entered by hand the line under the Stage says who marked it and
    when (a removed user as Former portal user); a Ministry leader's row
    reads Accepted, with no mark and no Entered by hand."""
    marks = {
        str(UUID(int=1)): {
            "entered": True,
            "sequence": 1,
            "by": "staff@example.org",
            "at": WHEN,
        },
        str(UUID(int=2)): {"entered": True, "sequence": 1, "by": "", "at": None},
    }
    rows = [request_row(id=str(UUID(int=1))), request_row(id=str(UUID(int=2)))]
    worklist = requests_worklist(rows, stage="entered_by_hand", marks=marks)
    named, former = (str(row["decision_label"]) for row in worklist.rows)
    assert named.startswith("Accepted<br>Entered by staff@example.org, ")
    assert 'datetime="2054-10-05T14:30:00+00:00"' in named
    assert former == "Accepted<br>Entered by Former portal user"
    leader = requests_worklist(
        [request_row(id=str(UUID(int=1)))],
        principal=LEADER,
        stage="accepted",
        marks=marks,
    )
    (row,) = leader.rows
    assert "Entered by" not in str(row["decision_label"])
    assert all(icon["action"] != "entered_by_hand" for icon in row["icons"])


def drawn(worklist):
    """The shared worklist template rendered for ``worklist``, on one page."""
    from django.template.loader import render_to_string

    from parishkit.stewardship.reports.ministry_worklist import WORKLIST_SORTING
    from parishkit.stewardship.web.tables import report_table

    table = report_table(
        worklist.rows,
        number=1,
        size=50,
        total=len(worklist.rows),
        carry=[],
        sorting=WORKLIST_SORTING,
        sort=WORKLIST_SORTING.default,
        action="/admin/reports/ministries/",
    )
    return render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": worklist, "table": table, "csrf_token": "x"},
    )


def test_every_control_of_a_request_sends_the_stage_its_reader_sees():
    """Each icon, form and tick box of a request holds the stage shown
    (#3752): Staff's mark does not advance its version. A Ministry leader's
    say Accepted, before and after the mark, never the update phase (#1160)."""
    key = str(UUID(int=1))
    marks = {key: {"entered": True, "sequence": 1, "by": "", "at": None}}
    shown = [
        (STAFF, "to_enter_by_hand", {}, "to_enter_by_hand"),
        (STAFF, "entered_by_hand", marks, "entered_by_hand"),
        (LEADER, "accepted", {}, "accepted"),
        (LEADER, "accepted", marks, "accepted"),
    ]
    for principal, stage, marked, seen in shown:
        worklist = requests_worklist(
            [request_row()], principal=principal, stage=stage, marks=marked
        )
        (row,) = worklist.rows
        active = [icon["post"] for icon in row["icons"] if icon["active"]]
        assert all(f"seen_stage={seen}" in post for post in active)
        html = drawn(worklist)
        if active:
            field = f'<input type="hidden" name="seen_stage" value="{seen}">'
            assert field in html
            assert f'value="{key}:2:{seen}" form=' in html
        if principal is LEADER:
            assert "to_enter_by_hand" not in html
            assert "entered_by_hand" not in html


def test_a_request_moved_since_its_page_is_changed():
    """The check beside the version (``workflows.review``, #3752): the stage
    the reader saw against the locked request's, as that reader sees it; a
    page that sent none is checked by its version alone, as before."""
    from types import SimpleNamespace

    from parishkit.stewardship.workflows.review import _changed

    request = SimpleNamespace(version=2)
    entry = Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED)
    marked = Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)
    assert not _changed(request, 2, "to_enter_by_hand", entry, STAFF)
    assert _changed(request, 2, "to_enter_by_hand", marked, STAFF)
    assert _changed(request, 2, "entered_by_hand", entry, STAFF)
    assert not _changed(request, 2, "accepted", marked, LEADER)
    assert not _changed(request, 2, None, marked, STAFF)
    assert _changed(request, 1, None, marked, STAFF)
