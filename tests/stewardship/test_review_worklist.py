"""The shared review worklist's view helper and template (#1681)."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.utils.translation import gettext_lazy

from parishkit.stewardship.pipeline import Action, Decision, Placement, Stage
from parishkit.stewardship.web import review_worklist as worklist
from parishkit.stewardship.web.review_worklist import (
    ANSWERED_AGAIN,
    REOPEN_BODY,
    TYPED_TWICE,
    Column,
    StaleDecision,
    WorklistDecision,
    build,
    bulk_buttons,
    not_recorded,
    read_decision,
    record,
    row_icons,
    stage_choices,
)
from parishkit.stewardship.web.tables import paginate

STAFF = {"staff"}
LEADER = {"ministry_leader"}
KEY = "00000000-0000-0000-0000-000000000001"


def icons(stream, placement, roles=STAFF, **flags):
    """(action, selected, pressed, active) of each icon a reader sees, in order."""
    return [
        (icon["action"], icon["selected"], icon["pressed"], icon["active"])
        for icon in row_icons(stream, placement, roles, name="Item", **flags)
    ]


DECIDE = [("accept", False, False, True), ("edit", False, None, True)]
DECIDE.append(("ignore", False, False, True))
# Edit and Ignore once a decision is in force: unavailable until it is undone.
WAITING = [("edit", False, None, False), ("ignore", False, False, False)]


@pytest.mark.parametrize(
    "placement,flags,expected",
    [
        # To review offers the decisions, none selected; Edit is no toggle.
        (Placement(Stage.TO_REVIEW), {}, DECIDE),
        # A By hand To review change draws Entered by hand unavailable: it
        # follows an Accept (#1890, decision 2 reversed), and the row keeps
        # its icons at every stage (#2131).
        (
            Placement(Stage.TO_REVIEW),
            {"by_hand": True},
            [*DECIDE, ("entered_by_hand", False, False, False)],
        ),
        # The decision in force is drawn pressed and is the row's undo: no
        # Back to review icon beside it (#2131).
        (
            Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED),
            {},
            [("accept", True, True, True), *WAITING],
        ),
        # Accepted (edited) selects Accept: Edit is Accept with a value.
        (
            Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED_EDITED),
            {"by_hand": True},
            [
                ("accept", True, True, True),
                *WAITING,
                ("entered_by_hand", False, False, True),
            ],
        ),
        (
            Placement(Stage.IGNORED, Decision.IGNORED),
            {},
            [
                ("accept", False, False, False),
                ("edit", False, None, False),
                ("ignore", True, True, True),
            ],
        ),
        # A mark in force is pressed too and is the undo (#1840): the
        # decision before it waits for that undo.
        (
            Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED),
            {},
            [
                ("accept", True, True, False),
                *WAITING,
                ("entered_by_hand", True, True, True),
            ],
        ),
        # Entered incorrectly's old mark is not in force: mark it again, or
        # choose the pressed Accept to undo the step.
        (
            Placement(Stage.ENTERED_INCORRECTLY, Decision.ACCEPTED),
            {},
            [
                ("accept", True, True, True),
                *WAITING,
                ("entered_by_hand", False, False, True),
            ],
        ),
        # A Conflict's held decision is not in force.
        (Placement(Stage.CONFLICT, held_decision=Decision.ACCEPTED), {}, DECIDE),
    ],
)
def test_staff_census_icons_show_the_decision_in_force(placement, flags, expected):
    """A row draws the same icons at every stage; the decision in force is
    pressed, the latest one is active as the undo, and the rest wait."""
    assert icons("census", placement, **flags) == expected


def test_no_row_draws_back_to_review():
    """Back to review never has an icon of its own (#2131): a Ministry
    request a refresh confirmed, with no decision behind it, draws Accept
    pressed as its undo, the row's icons unchanged."""
    for stage in Stage:
        for decision in (None, *Decision):
            placement = Placement(stage, decision)
            drawn = [a for a, *_ in icons("ministry", placement, leads=True)]
            assert "back_to_review" not in drawn, placement
    confirmed = Placement(Stage.CONFIRMED)
    assert icons("ministry", confirmed) == [
        ("accept", True, True, True),
        *WAITING,
        ("entered_by_hand", False, False, False),
    ]


def test_a_leader_sees_only_what_their_role_allows():
    """On a Ministry they lead a leader reviews; never Entered by hand,
    selected or not; on another Ministry, nothing at all. A terminal step
    is Staff's to undo, so its pressed Accept says so."""
    review = Placement(Stage.TO_REVIEW)
    assert [a for a, *_ in icons("ministry", review, LEADER, leads=True)] == [
        "accept",
        "edit",
        "ignore",
    ]
    assert icons("ministry", review, LEADER, leads=False) == []
    entered = Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)
    drawn = row_icons("ministry", entered, LEADER, name="x", leads=True)
    assert [(i["action"], i["selected"], i["active"]) for i in drawn] == [
        ("accept", True, False),
        ("edit", False, False),
        ("ignore", False, False),
    ]
    assert drawn[0]["title"] == (
        "Accepted; only Staff and Administrators can change it now"
    )
    assert icons("census", review, LEADER) == []


def test_selected_icons_are_named_and_filled():
    """A pressed icon says its state and what choosing it does, in its name
    and tooltip alike, and takes its status look; an unavailable one says
    why; an offered one is plain (#2131)."""
    edited = Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED_EDITED)
    accept, edit, ignore = row_icons("census", edited, STAFF, name="Phone for Pat")
    assert (
        accept["label"]
        == accept["title"]
        == ("Accepted (edited); select to send Phone for Pat back to review")
    )
    assert accept["css"] == ("decision-button button-small is-selected status-working")
    assert accept["undo"] and accept["active"]
    assert ignore["css"] == "decision-button button-small" and ignore["title"] == (
        "Ignore Phone for Pat; send it back to review first"
    )
    assert not ignore["active"]
    # A mark is undone by choosing it again (#1840), so the tooltip says so,
    # and the decision before it waits.
    marked = Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)
    titles = [
        icon["title"]
        for icon in row_icons("census", marked, STAFF, name="x", by_hand=True)
    ]
    assert titles == [
        "Accepted; undo Entered by hand first",
        "Edit x; undo Entered by hand first",
        "Ignore x; undo Entered by hand first",
        "Entered by hand; select to undo Entered by hand for x",
    ]
    review = Placement(Stage.TO_REVIEW)
    marks = row_icons("census", review, STAFF, name="x", by_hand=True)
    assert marks[-1]["title"] == "Mark x entered by hand; accept it first"
    assert accept["focus"] == "accept"
    edit = row_icons("census", review, STAFF, name="x")[1]
    assert edit["action"] == "edit" and edit["focus"] == "accept"
    ignored = Placement(Stage.IGNORED, Decision.IGNORED)
    assert row_icons("census", ignored, STAFF, name="x")[2]["css"].endswith(
        "status-unknown"
    )


def test_bulk_buttons_follow_the_role():
    """Staff get every bulk decision their stream has; a leader no mark;
    no stream offers Edit or Add in bulk."""
    values = lambda stream, roles: [b["value"] for b in bulk_buttons(stream, roles)]  # noqa: E731
    assert values("census", STAFF) == [
        "accept",
        "ignore",
        "back_to_review",
        # A census addition's own (#2041); the census page keeps it only
        # while it lists one.
        "withdraw",
        "entered_by_hand",
    ]
    assert values("ministry", LEADER) == ["accept", "ignore", "back_to_review"]
    assert values("additional_information", STAFF) == [
        "accept",
        "ignore",
        "back_to_review",
        "handled",
    ]
    assert values("census", LEADER) == []
    back = bulk_buttons("census", STAFF, items="changes")[2]
    assert back["choice"] == "reopen"
    assert back["title_many"] == "Send {count} changes back to review?"


def test_back_to_review_names_the_stage_that_it_goes_to():
    """An undone step leaves its decision, so its title and notice name the
    stage before it, not a review (#4447); rows that go to different stages go
    back one step. The bar's button keeps its name."""

    def said(*stages):
        """The bulk undo's title and notice for rows sent to ``stages``."""
        back = {b["value"]: b for b in bulk_buttons("census", STAFF, back=stages)}
        words = back["back_to_review"]
        assert words["label"] == "Back to review"
        return words["title_many"], words["done_many"]

    assert said(Stage.TO_REVIEW) == (
        "Send {count} items back to review?",
        "{count} items sent back to review.",
    )
    assert said(Stage.TO_HANDLE) == (
        "Send {count} items back to To handle?",
        "{count} items sent back to To handle.",
    )
    assert said(Stage.TO_REVIEW, Stage.READY_TO_UPDATE) == (
        "Send {count} items back one step?",
        "{count} items sent back one step.",
    )


def test_accept_names_the_stages_where_the_next_step_waits():
    """In the pipeline's order when a bulk Accept's items went to two (#4460);
    without a stage the words stay as they are."""
    said = worklist.accepted_words
    assert said("accepted.", {Stage.TO_HANDLE}) == "accepted. Now at To handle."
    both = [Stage.TO_ENTER_BY_HAND, Stage.READY_TO_UPDATE, Stage.TO_ENTER_BY_HAND]
    assert said("accepted.", both) == (
        "accepted. Now at Ready to update or To enter by hand."
    )
    assert said("accepted.", ()) == "accepted."


def test_the_bulk_mark_speaks_of_one_item_or_of_several():
    """Entered by hand's bulk words for several rows are their own (#3759);
    one ticked row keeps the row's words. For several, every action's words say
    that one changed row leaves them all unrecorded (#4299)."""
    buttons = {b["value"]: b for b in bulk_buttons("census", STAFF)}
    mark = buttons.pop("entered_by_hand")
    assert mark["body"] == worklist.BODIES[Action.ENTERED_BY_HAND]
    assert mark["body"].startswith("Record that you typed this into ParishSoft.")
    assert mark["body_many"] == (
        "Record that you typed them into ParishSoft. Check ParishSoft first; "
        "choose Entered again on a row to undo its mark. "
        "If someone else changed one of them first, nothing is recorded."
    )
    # Both name the row's own button as the row draws it (#4343).
    (icon,) = [
        icon
        for icon in row_icons(
            "census",
            Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED),
            STAFF,
            name="Item",
            by_hand=True,
        )
        if icon["action"] == "entered_by_hand"
    ]
    for body in (mark["body"], mark["body_many"]):
        assert f"choose {icon['text']} again" in body
    warning = "If someone else changed one of them first, nothing is recorded."
    for stream in ("census", "ministry", "financial", "additional_information"):
        for button in bulk_buttons(stream, STAFF):
            many = button["body_many"] or button["body"]
            assert many.count(warning) == 1, (stream, button["value"])
            single = button["value"] not in ("accept", "ignore")
            assert (warning not in button["body"]) is single


def test_stage_choices_count_each_stage_and_end_with_every_stage():
    """To review first, the Not seen flag when counted, then Every stage."""
    choices = stage_choices(
        {"to_review": 1200, "ignored": 3, "not_seen": 2},
        [Stage.TO_REVIEW, Stage.CONFLICT, Stage.IGNORED],
    )
    assert choices == [
        ("to_review", "To review (1,200)"),
        ("conflict", "Conflict (0)"),
        ("ignored", "Ignored (3)"),
        ("not_seen", "Not seen in ParishSoft (2)"),
        ("all", "Every stage (1,203)"),
    ]


def test_the_stage_menu_reserves_room_for_four_digit_counts():
    """The Stage menu's sizer (#3423) draws each count as "9,999", or as its
    own digits once longer, so the menu keeps its width while a decision
    moves a count from one digit to four."""
    sized = SimpleNamespace(
        stage_choices=[
            ("to_review", "To review (3)"),
            ("ignored", "Ignored (1,200)"),
            ("all", "Every stage (123,456)"),
        ]
    )
    assert worklist.Worklist.stage_sizes.fget(sized) == [
        "To review (9,999)",
        "Ignored (9,999)",
        "Every stage (999,999)",
    ]


def rows():
    """Three census rows: To review, Ready to update and Entered by hand."""
    when = datetime(2054, 10, 5, 12, tzinfo=UTC)
    shaped = []
    for index, placement in enumerate(
        (
            Placement(Stage.TO_REVIEW),
            Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED),
            Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED),
        )
    ):
        shaped.append(
            {
                "id": str(index),
                "version": 3,
                "name": f"Phone for Member {index}",
                "placement": placement,
                "who": f"Member {index}",
                "family_answer": "555-0101",
                "submitted_at": when,
            }
        )
    return shaped


def made(roles=STAFF, shown=None, **options):
    """A worklist built from ``rows()`` (or ``shown``) for ``roles``."""
    return build(
        "census",
        rows() if shown is None else shown,
        roles,
        prefix="census",
        action="/review",
        columns=[Column("who", "Who")],
        stage="all",
        counts={"to_review": 1},
        stages=[Stage.TO_REVIEW],
        items="changes",
        **options,
    )


def test_build_gives_each_row_its_box_kinds_and_posts():
    """A row's box lists the bulk actions its icons offer; each icon posts
    its decision, version and request key. A census mark's Back to review
    (#1840) needs a note, so its box says so."""
    built = made()
    first, ready, entered = built.rows
    assert first["kinds"] == "accept ignore"
    assert ready["kinds"] == "back_to_review" and ready["choice"] == ""
    assert entered["kinds"] == "back_to_review" and entered["choice"] == "reopen"
    accept = first["icons"][0]
    assert accept["dialog"] == "census-decide-dialog"
    assert accept["post"].startswith("decide=accept&version=3&request_key=")
    assert first["icons"][1]["dialog"] == "census-edit-dialog-0"
    assert first["offers_edit"] and not ready["offers_edit"]
    assert built.fields == {"stage": "all"}
    assert built.selectable and not built.add
    assert [kind for kind, _, _ in built.dialogs] == ["decide", "bulk"]
    # Who, the values (Baseline → Family's answer, the Reviewer's value),
    # Stage, Submitted and Last decision, Actions and the selection column
    # (#2124).
    assert built.span == 6


def test_a_stream_without_baseline_or_edit_drops_those_columns():
    """No Baseline or Reviewer's value column for a stream without them (#1685)."""
    from django.template.loader import render_to_string

    table = paginate(rows(), {"size": "25"}, carry=[("stage", "all")])
    built = made(shown=table.rows, baseline=False, reviewer=False)
    assert not built.baseline and not built.reviewer
    # Who, Family's answer, Stage, Submitted and Last decision, Actions and
    # the selection column.
    assert built.span == 6
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": built, "table": table, "csrf_token": "x"},
    )
    head = html.split("<thead>")[1].split("</thead>")[0]
    assert "Reviewer's value" not in head and "Baseline" not in head
    assert "Family's answer" in head


@pytest.mark.parametrize(
    "ends_at, late",
    [
        # The campaign ended at the rows' submitted instant: Late (#2294).
        (datetime(2054, 10, 5, 12, tzinfo=UTC), True),
        (datetime(2054, 10, 5, 12, 0, 1, tzinfo=UTC), False),
        # No current campaign in the chrome: nothing to compare with.
        (None, False),
    ],
)
def test_a_row_submitted_at_or_after_the_end_is_marked_late(ends_at, late):
    """Each row whose response came at or after the current campaign's end
    (only Open form can submit then) carries the Late chip beside its
    Submitted time, read in full by a screen reader; the end comes from the
    Admin chrome, so the table reads nothing more. A change that the parish
    added is no response, so it never has the chip (#4343)."""
    from django.template.loader import render_to_string

    given = [*rows(), rows()[0] | {"id": "3", "added": True}]
    table = paginate(given, {"size": "25"}, carry=[("stage", "all")])
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {
            "worklist": made(shown=table.rows),
            "table": table,
            "csrf_token": "x",
            "admin_chrome": {"campaign_ends_at": ends_at},
        },
    )
    chip = (
        '<span class="status-badge"><span aria-hidden="true">Late</span>'
        f'<span class="visually-hidden">{worklist.LATE}</span></span>'
    )
    assert html.count(chip) == (3 if late else 0)


def test_add_needs_the_role_and_an_editor():
    """Add shows for Staff only once the stream gives its editor."""
    assert made(add_template="editor.html").add
    assert not made(LEADER, add_template="editor.html").add
    assert not made(STAFF).add


def test_too_many_rows_turn_the_bulk_bar_off():
    """More rows than one bulk decision covers: no selection column."""
    many = [dict(rows()[0], id=str(index)) for index in range(worklist.MAX_BULK + 1)]
    built = made(shown=many)
    assert built.bulk_too_many and not built.selectable
    assert [kind for kind, _, _ in built.dialogs] == ["decide"]


def test_testing_answers_offer_every_action_under_the_notice():
    """A worklist of the current Testing rehearsal's answers (#3151) offers
    the actions live ones have, and its table region opens with the shared
    notice, which says what is held back."""
    from django.template.loader import render_to_string

    table = paginate(rows(), {"size": "25"}, carry=[("stage", "all")])
    live = made(shown=table.rows)
    built = made(shown=table.rows, testing=True)
    assert built.testing and len(built.rows) == 3
    assert [row["icons"] for row in built.rows] == [row["icons"] for row in live.rows]
    assert built.selectable and len(built.bulk) == len(live.bulk)
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": built, "table": table, "csrf_token": "x"},
    )
    region = html.split(f'id="{table.anchor}"')[1]
    assert region.index("data-testing-answers") < region.index("<table")
    notice = html.split("data-testing-answers")[1].split("</p>")[0]
    assert "Nothing is written to ParishSoft." in notice
    assert "be reviewed yet" not in notice
    # A stream's own line about them (Ministry requests' for a leader)
    # follows the notice, and only while the rows are Testing answers.
    line = {"testing_template": "stewardship/components/testing-contacts.html"}
    for testing in (True, False):
        built = made(shown=table.rows, testing=testing, **line)
        noted = render_to_string(
            "stewardship/components/review-worklist.html",
            {"worklist": built, "table": table, "csrf_token": "x"},
        )
        assert noted.count("data-testing-contacts") == testing
    assert "data-testing-contacts" not in html
    # The same rows drawn for live answers carry no notice.
    live = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": made(shown=table.rows), "table": table, "csrf_token": "x"},
    )
    assert "data-testing-answers" not in live and "data-row-action" in live


def test_the_template_draws_selected_icons_and_the_filters_open():
    """The rendered worklist: Stage filter outside any disclosure, a box
    only on rows with a bulk action; the latest selected icon pressed and
    opening Back to review's dialog (#2131), an earlier one pressed and
    unavailable with no dialog to open."""
    from django.template.loader import render_to_string

    table = paginate(rows(), {"size": "25"}, carry=[("stage", "all")])
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": made(shown=table.rows), "table": table, "csrf_token": "x"},
    )
    assert "<details" not in html.split('id="table-filters"')[0][-200:]
    assert html.count("data-select-row") == 3
    undo = "Accepted; select to send Phone for Member 1 back to review"
    pressed = html.split(f'aria-label="{undo}"')[1].split(">")[0]
    assert 'aria-pressed="true"' in pressed and "aria-disabled" not in pressed
    assert "data-row-undo" in pressed and "decide=back_to_review" in pressed
    assert 'data-confirm-open="census-decide-dialog"' in pressed
    waiting = html.split('aria-label="Accepted; undo Entered by hand first"')[1]
    waiting = waiting.split(">")[0]
    assert 'aria-pressed="true"' in waiting and 'aria-disabled="true"' in waiting
    assert "data-confirm-open" not in waiting
    offered = html.split('aria-label="Accept Phone for Member 0"')[1].split(">")[0]
    assert 'aria-pressed="false"' in offered
    assert 'data-confirm-open="census-decide-dialog"' in offered
    assert 'id="census-bulk-dialog"' in html and 'id="census-decide-dialog"' in html
    assert 'name="stage"' in html and "Every stage (1)" in html


def test_each_row_s_decisions_are_complete_server_drawn_forms():
    """Each row's decisions are a hidden form of its own (AUTO-R-016,
    #2780): the row's item, version and request key, an optional note, and
    a submitter per decision the shared dialog records (the undo as Back to
    review, Edit left to its own form, which holds its decision too); Add
    holds decide=add and its key, and the bulk form its decisions as an
    empty choice. A decision that stands marks the notice line saved."""
    from django.template.loader import render_to_string

    table = paginate(rows(), {"size": "25"}, carry=[("stage", "all")])
    built = made(shown=table.rows)
    first, ready, entered = built.rows
    assert [item["decide"] for item in first["decisions"]] == ["accept", "ignore"]
    assert first["decisions"][0]["label"] == "Accept Phone for Member 0"
    assert [item["decide"] for item in ready["decisions"]] == ["back_to_review"]
    assert first["decide_form"] == "census-decide-0"
    assert f"request_key={first['post_key']}" in first["icons"][0]["post"]
    assert first["entered_key"] == first["post_key"]
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {
            "worklist": built,
            "table": table,
            "csrf_token": "x",
            "notice": record_notice("Phone for Member 0 accepted."),
        },
    )
    own = html.split('<form id="census-decide-0"')[1].split("</form>")[0]
    assert own.lstrip().startswith(
        'method="post" action="/review" autocomplete="off" hidden'
    )
    for field in (
        'name="item" value="0"',
        'name="version" value="3"',
        f'name="request_key" value="{first["post_key"]}"',
        'name="note"',
        'name="decide" value="accept"',
        'name="decide" value="ignore"',
    ):
        assert field in own, field
    assert 'value="edit"' not in own
    edit = html.split('<form id="census-edit-0"')[1].split("</form>")[0]
    assert 'name="decide" value="edit"' in edit and 'name="item" value="0"' in edit
    # Only a row that gives the stage its reader sees sends one (#3752).
    assert "seen_stage" not in html
    bulk = html.split('<form id="census-bulk"')[1].split("</form>")[0]
    assert '<select id="census-bulk-choice" name="bulk"><option value="">' in bulk
    assert 'data-pk-outcome="saved"' in html


def record_notice(text):
    """A notice as ``record`` returns it for a decision that stands."""

    class Service:
        """A stream's decisions that recorded."""

        def decide(self, principal, decision):
            """The service's own notice."""
            return text

    return record(Service(), "staff", WorklistDecision(Action.ACCEPT, {}, "", None))


def test_a_remark_s_own_form_holds_its_own_key():
    """A row that may make its Entered by hand mark again (``remark``) keeps
    that icon's own request key, which its Entered by hand form holds."""
    remark = worklist.Remark(
        "entered_box", "Correct {name}", "Correct {name}?", "corrected.", "", "ID"
    )
    shown = [
        dict(
            rows()[2],
            entered_template="x.html",
            remark=remark,
            by_hand=True,
        )
    ]
    [row] = made(shown=shown).rows
    [own] = [icon for icon in row["icons"] if icon.get("remark")]
    assert row["entered_key"] == own["key"] != row["post_key"]


def test_a_silent_action_hides_its_note():
    """``silent`` actions record no note (a Ministry roster tick, R39 finding
    2): their row icons and bulk button carry the ``no_note`` choice, which
    hides the dialog's note (ui-v1.js data-note-field); the others keep
    theirs. Reopening an Ignored item asks for none (#1889): its icon, its
    box and its dialog's words leave the note optional."""
    shown = [
        dict(
            rows()[0],
            id="0",
            placement=Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED),
        ),
        dict(rows()[1], id="1", placement=Placement(Stage.IGNORED, Decision.IGNORED)),
    ]
    built = made(shown=shown, silent={Action.ENTERED_BY_HAND})
    entered, ignored = built.rows
    choices = {
        icon["decide"]: icon["choice"] for icon in entered["icons"] if icon["active"]
    }
    assert choices == {"back_to_review": "", "entered_by_hand": "no_note"}
    back = [i for i in ignored["icons"] if i["active"]]
    assert [(i["choice"], i["body"]) for i in back] == [("", REOPEN_BODY)]
    assert ignored["choice"] == ""
    bulk = {button["value"]: button["choice"] for button in built.bulk}
    assert bulk["entered_by_hand"] == "no_note"
    assert bulk["back_to_review"] == "reopen" and bulk["accept"] == ""
    # Without ``silent`` every action keeps its note.
    plain = made(shown=shown)
    assert {i["choice"] for i in plain.rows[0]["icons"] if i["active"]} == {""}


def test_a_stream_family_column_links_anywhere():
    """A Family column links its Timeline wherever it sits, not only first."""
    from django.template.loader import render_to_string

    shown = [
        dict(
            rows()[0],
            family="Sample, Pat and Lee",
            family_name="Sample, Pat and Lee",
            family_id=UUID(int=5),
        )
    ]
    columns = [Column("who", "Who"), Column("family", "Family")]
    table = paginate(shown, {"size": "25"}, carry=[("stage", "all")])
    built = build(
        "census",
        table.rows,
        STAFF,
        prefix="census",
        action="/review",
        columns=columns,
        stage="all",
        counts={},
        stages=[],
    )
    from types import SimpleNamespace

    from parishkit.stewardship.accounts.policy import Principal

    staff = SimpleNamespace(principal=Principal(UUID(int=1), frozenset({"staff"})))
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": built, "table": table, "csrf_token": "x", "request": staff},
    )
    # The name wraps to two lines, then clamps, whole in its tip (#2124).
    assert (
        '><span class="cell-clamp name-clamp" data-clip-tip>'
        "Sample, Pat and Lee</span></a></td>"
    ) in html


def test_read_decision_reads_a_row_add_and_bulk_post():
    """Each control's fields come out as one decision; the page's own
    fields stay for the view."""
    row = {
        "decide": ["accept"],
        "item": ["7"],
        "version": ["2"],
        "request_key": [KEY],
        "note": ["  ok  "],
        "stage": ["to_review"],
    }
    assert read_decision(row) == WorklistDecision(
        Action.ACCEPT, {"7": 2}, "ok", UUID(KEY)
    )
    assert row == {"stage": ["to_review"]}
    edit = {
        "decide": ["edit"],
        "item": ["7"],
        "version": ["2"],
        "request_key": [KEY],
        "note": [""],
        "value": ["150"],
        "value_frequency": ["annual"],
        "size": ["25"],
    }
    decided = read_decision(edit)
    assert decided.fields == {"value": ["150"], "value_frequency": ["annual"]}
    assert edit == {"size": ["25"]}
    add = {"decide": ["add"], "request_key": [KEY], "note": [""], "value": ["x"]}
    assert read_decision(add).versions == {}
    bulk = {
        "bulk": ["ignore"],
        "bulk_key": [KEY],
        "bulk_note": [""],
        "item": ["1:4", "2:5"],
    }
    decided = read_decision(bulk)
    assert decided.bulk and decided.versions == {"1": 4, "2": 5}
    assert decided.seen == {}
    assert read_decision({"stage": ["all"]}) is None


def test_read_decision_reads_the_stage_a_row_was_seen_at():
    """A row's form, and each ticked box, may say the stage its reader saw
    (#3752); a page drawn before they did says none (the test above)."""
    row = {
        "decide": ["back_to_review"],
        "item": ["7"],
        "version": ["2"],
        "request_key": [KEY],
        "note": [""],
        "seen_stage": ["to_enter_by_hand"],
        "stage": ["all"],
    }
    assert read_decision(row).seen == {"7": "to_enter_by_hand"}
    assert row == {"stage": ["all"]}
    bulk = {
        "bulk": ["back_to_review"],
        "bulk_key": [KEY],
        "bulk_note": [""],
        "item": ["1:4:accepted", "2:5"],
    }
    decided = read_decision(bulk)
    assert decided.versions == {"1": 4, "2": 5}
    assert decided.seen == {"1": "accepted"}


@pytest.mark.parametrize(
    "parameters",
    [
        {
            "decide": ["accept"],
            "item": ["1"],
            "version": ["1"],
            "request_key": [KEY],
            "note": [""],
            "seen_stage": ["elsewhere"],
        },
        {
            "decide": ["add"],
            "request_key": [KEY],
            "note": [""],
            "seen_stage": ["to_review"],
        },
        {
            "bulk": ["accept"],
            "bulk_key": [KEY],
            "bulk_note": [""],
            "item": ["1:1:"],
        },
        {"item": ["1"]},
        {
            "decide": ["start_update"],
            "item": ["1"],
            "version": ["1"],
            "request_key": [KEY],
            "note": [""],
        },
        {
            "decide": ["accept"],
            "item": ["1", "2"],
            "version": ["1"],
            "request_key": [KEY],
            "note": [""],
        },
        {
            "decide": ["accept"],
            "item": ["1"],
            "version": ["-1"],
            "request_key": [KEY],
            "note": [""],
        },
        {"decide": ["add"], "item": ["1"], "request_key": [KEY], "note": [""]},
        {
            "decide": ["accept"],
            "item": ["1"],
            "version": ["1"],
            "request_key": [KEY],
            "note": ["x" * 2001],
        },
        {"bulk": ["edit"], "bulk_key": [KEY], "bulk_note": [""], "item": ["1:1"]},
        {
            "bulk": ["accept"],
            "bulk_key": [KEY],
            "bulk_note": [""],
            "item": ["1:1", "1:2"],
        },
        {"bulk": ["accept"], "bulk_key": [KEY], "bulk_note": [""], "item": ["1"]},
        {
            "bulk": ["accept"],
            "bulk_key": [KEY],
            "bulk_note": [""],
            "decide": ["accept"],
            "item": ["1:1"],
        },
    ],
)
def test_read_decision_refuses_a_malformed_post(parameters):
    """Anything a page never sends is a ValueError (a 400)."""
    with pytest.raises(ValueError):
        read_decision(parameters)


def test_record_words_a_race_as_the_notice():
    """A stale item answers with the page and says so; otherwise the
    service's own notice."""

    class Service:
        """A stream's decisions that lost one race."""

        def __init__(self, error=None):
            self.error = error

        def decide(self, principal, decision):
            """Record, or raise the race."""
            if self.error:
                raise self.error
            return "Done."

    decision = WorklistDecision(Action.ACCEPT, {"1": 1}, "", UUID(KEY))
    assert record(Service(), "staff", decision) == "Done."
    # A decision that stands is marked saved for pk-admin (AUTO-R-018,
    # #2780); a race's notice is marked refused, with its reason (#3836).
    assert record(Service(), "staff", decision).saved
    stale = record(Service(StaleDecision("Phone for Pat")), "staff", decision)
    assert stale == "Phone for Pat: not recorded, changed by someone else."
    assert not getattr(stale, "saved", False)
    assert stale.refused == "stale_version"
    ignored = StaleDecision("Pat", because="this New Member is Ignored")
    ignored = record(Service(ignored), "staff", decision)
    assert ignored == "Pat: not recorded, this New Member is Ignored."
    assert ignored.refused == "stale_version"
    assert record(Service(StaleDecision()), "staff", decision) == (
        "A chosen item: not recorded, changed by someone else."
    )
    # A bulk decision on one ticked row reads as that row's own.
    decision = WorklistDecision(Action.ACCEPT, {"1": 1}, "", UUID(KEY), bulk=True)
    stale = record(Service(StaleDecision("Phone for Pat")), "staff", decision)
    assert stale == "Phone for Pat: not recorded, changed by someone else."


@pytest.mark.parametrize(
    ("error", "why"),
    [
        (
            StaleDecision("Smith"),
            "Smith was changed by someone else. Choose the button again for the "
            "others.",
        ),
        (
            StaleDecision(),
            "One of them was changed by someone else. Choose the button again for "
            "the others.",
        ),
        (
            StaleDecision("Pat", because="this New Member is Ignored"),
            "Pat: this New Member is Ignored. Untick it if it is still listed, then "
            "choose the button again for the others.",
        ),
        (
            StaleDecision(because="this New Member is Ignored"),
            "One of them: this New Member is Ignored. Untick it if it is still "
            "listed, then choose the button again for the others.",
        ),
        # Every row sent has changed, so none is left for the button (#4406).
        (StaleDecision("Smith", left=False), "Smith was changed by someone else."),
        (
            StaleDecision("Smith", because="the Family has answered again", left=False),
            "Smith: the Family has answered again.",
        ),
    ],
    ids=["named", "unnamed", "reason", "unnamed reason", "all", "all, reason"],
)
def test_a_refused_bulk_decision_says_that_none_was_recorded(error, why):
    """Naming only the changed row would read as if the others were recorded
    (#4299); the count is the rows sent, and pk-admin's reason is the same."""

    class Service:
        """A stream's decisions that lost one race."""

        def decide(self, principal, decision):
            """Raise the race."""
            raise error

    for count, shown in ((2, "2"), (50, "50"), (1200, "1,200")):
        versions = {str(index): 1 for index in range(count)}
        decision = WorklistDecision(
            Action.ENTERED_BY_HAND, versions, "", UUID(KEY), bulk=True
        )
        notice = record(Service(), "staff", decision)
        assert notice == f"None of the {shown} was recorded. {why}"
        assert notice.refused == "stale_version"
        assert not getattr(notice, "saved", False)


@pytest.mark.parametrize(
    ("reason", "one", "some", "act", "acts"),
    [
        (
            TYPED_TWICE,
            "already marked Entered",
            "are already marked Entered",
            "Look in ParishSoft: if it is there twice, remove one",
            "Look in ParishSoft: if any is there twice, remove one",
        ),
        (
            ANSWERED_AGAIN,
            "the Family has answered again",
            "Families have answered again",
            "If you typed the earlier amount, correct it in ParishSoft",
            "If you typed an earlier amount, correct it in ParishSoft",
        ),
    ],
    ids=["twice", "answered"],
)
def test_a_refusal_that_may_leave_a_wrong_entry_says_what_to_do(
    reason, one, some, act, acts
):
    """Before the row's name, since the notice's line cuts its end (#4358); one that
    can't be named is left out. Several say how many have it, and offer the button
    again only when a row is left."""
    named, unnamed = StaleDecision("Pat", because=reason), StaleDecision(because=reason)
    assert not_recorded(named) == f"Not recorded: {one}. {act} (Pat)."
    assert not_recorded(unnamed) == f"Not recorded: {one}. {act}."
    others = "Choose the button again for the others."
    none = "None of the 1,200 was recorded:"
    assert not_recorded(named, 1200) == f"{none} {reason.among}. {act} (Pat). {others}"
    assert not_recorded(unnamed, 1200) == f"{none} {reason.among}. {act}. {others}"
    several = StaleDecision("Pat", because=reason, count=1100)
    many = f"{none} 1,100 {some}. {acts} (Pat and 1,099 more)."
    assert not_recorded(several, 1200) == f"{many} {others}"
    several.left = False
    assert not_recorded(several, 1200) == many
    assert not_recorded(named).refused == "stale_version"


def test_a_requests_own_page_gives_the_notices_advice():
    """The refusal of its Entered by hand, which writes the words itself (#4358)."""
    from uuid import uuid4

    from django.test import RequestFactory

    from parishkit.stewardship.reports.ministry_followup_views import _error

    request = RequestFactory().post("/")
    page = _error(request, uuid4(), request_id=uuid4(), status=409, typed_twice=True)
    assert f" {TYPED_TWICE.act}.</p>" in page.content.decode()


def test_pk_admin_reads_why_a_decision_was_not_recorded():
    """The drawn notice line gives ``pk-admin post`` its outcome: a race is
    refused (exit 1) as out of date, with the line's words; a decision that
    stands is saved; a page with no notice keeps the convention's none
    (AUTO-R-018, #3836)."""
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    from parishkit.automation import errors
    from parishkit.automation.extract import extract
    from parishkit.stewardship.admin_automation import StewardshipAdapter

    class Raced:
        """A stream's decisions that lost the race."""

        def decide(self, principal, decision):
            """Someone else changed the item first."""
            raise StaleDecision("Phone for Pat")

    adapter = StewardshipAdapter()
    answered = SimpleNamespace(status=200, redirected=False, first=None)

    def outcome(notice):
        """The outcome of a decision answered in place with ``notice``."""
        table = paginate(rows(), {"size": "25"}, carry=[("stage", "all")])
        html = render_to_string(
            "stewardship/components/review-worklist.html",
            {
                "worklist": made(shown=table.rows),
                "table": table,
                "csrf_token": "x",
                "notice": notice,
            },
        )
        found = extract(
            f"<main>{html}</main>",
            markup=adapter.markup,
            resolve_link=lambda href: {"url": href},
        )
        return adapter.read_outcome("post", answered, found)

    decision = WorklistDecision(Action.ACCEPT, {"1": 1}, "", UUID(KEY))
    refused = outcome(record(Raced(), "staff", decision))
    assert refused == {
        "result": "refused",
        "reason": "stale_version",
        "message": "Phone for Pat: not recorded, changed by someone else.",
    }
    code = adapter.refusal_code(refused["reason"])
    assert code == "stale_version" and adapter.exit_of(code) == errors.REFUSED
    assert outcome(record_notice("Phone for Pat accepted."))["result"] == "saved"
    assert outcome(None)["result"] == "none"


def test_a_withheld_action_is_left_out_of_one_row():
    """An item that cannot take an action has no icon for it (#1683).

    A census field no value can be typed for (moved, deceased, the email
    opt-out, a New Member) has no Edit, whatever its stage; Entered by hand
    waits for an Accept (#2131).
    """
    assert icons(
        "census", Placement(Stage.TO_REVIEW), by_hand=True, withheld={"edit"}
    ) == [
        ("accept", False, False, True),
        ("ignore", False, False, True),
        ("entered_by_hand", False, False, False),
    ]


@pytest.mark.parametrize(
    "placement,expected",
    [
        (Placement(Stage.TO_REVIEW), ""),
        # The stage's word already says the decision.
        (Placement(Stage.IGNORED, Decision.IGNORED), ""),
        (Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED), "Accepted."),
        # A Conflict keeps its earlier decision visible, not in force.
        (
            Placement(Stage.CONFLICT, held_decision=Decision.ACCEPTED_EDITED),
            "Earlier: Accepted (edited), not in force.",
        ),
        (
            Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED, failed=True),
            "Accepted. The last update failed.",
        ),
    ],
)
def test_the_decision_line_words_held_and_failed_items(placement, expected):
    """The line under a row's stage (#1683)."""
    assert worklist.decision_label(placement) == expected


def test_a_streams_note_may_be_translated_only_when_shown():
    """As Additional information's note on a Testing request is."""
    placement = Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED)
    line = worklist.stage_line(placement, note=gettext_lazy("Sent in Testing."))
    assert line == "Accepted. Sent in Testing."
    # A file adds that the answer is Late (#4329), after all the page says.
    line = worklist.stage_line(placement, note="Sent.", late=True)
    assert line == "Accepted. Sent. Late: after the campaign closed."


def test_every_icon_tooltip_is_one_phrase_without_a_full_stop():
    """Guard (UX conventions, "Row actions and confirmation"; R38 finding 5):
    every tooltip a worklist icon can show, offered or selected, for every
    stream, stage, decision and role, is one short phrase with no full stop
    or other sentence end, as the portal's other icon tooltips are."""
    readers = (STAFF, LEADER, {"administrator"}, {"staff", "administrator"})
    tips = set()
    for stream in (
        "census",
        "ministry",
        "financial",
        "cannot_participate",
        "additional_information",
    ):
        for stage in Stage:
            for decision in (None, *Decision):
                for roles in readers:
                    for by_hand in (False, True):
                        icons = row_icons(
                            stream,
                            Placement(stage, decision),
                            roles,
                            name="Phone for Pat",
                            leads=True,
                            by_hand=by_hand,
                        )
                        tips |= {icon["title"] for icon in icons}
                        tips |= {icon["label"] for icon in icons}
    assert tips
    for tip in tips:
        assert tip == tip.strip() and not tip.endswith((".", "?", "!", ":")), tip
        assert not any(mark in tip for mark in (". ", "? ", "! ")), tip


def test_page_address_carries_only_the_choices_given():
    """The view's own address keeps the non-empty link-safe choices, in
    order, and is the plain address for the default view (R38 finding 6)."""
    assert worklist.page_address("/w", []) == "/w"
    assert worklist.page_address("/w", [("stage", ""), ("sort", None)]) == "/w"
    assert worklist.page_address("/w", [("stage", "ignored"), ("kind", "a b")]) == (
        "/w?stage=ignored&kind=a+b"
    )


def test_identity_cells_carry_their_item_page():
    """A column with ``link`` gives its cell the row's item page; others
    none (R38 finding 13)."""
    columns = (Column("who", "Who", family=True), Column("what", "What", link="url"))
    row = {
        "id": "1",
        "version": 1,
        "name": "x",
        "placement": Placement(Stage.TO_REVIEW),
        "who": "Pat",
        "what": "Phone",
        "url": "/item/1",
    }
    worklist = build(
        "census",
        [row],
        STAFF,
        prefix="w",
        action="/w",
        columns=columns,
        stage="all",
        counts={},
        stages=[],
    )
    (decorated,) = worklist.rows
    assert [(value, href) for value, _column, href, _ in decorated["identity"]] == [
        ("Pat", ""),
        ("Phone", "/item/1"),
    ]


def test_a_row_with_its_own_entered_fields_gets_its_own_dialog():
    """A census New Member's Entered by hand asks for the ParishSoft Member
    ID (#1749): its icon opens a dialog drawn for that row alone, holding the
    stream's fields; the bulk bar still offers Entered by hand without them.
    The stream's stage note joins the line under the stage."""
    from django.template.loader import render_to_string

    # Accepted, so it offers Entered by hand (#1890).
    shown = [
        rows()[0] | {"placement": Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED)}
    ]
    shown[0] |= {
        "entered_template": "stewardship/census-worklist-member.html",
        "by_hand": True,
        "stage_note": "ParishSoft Member DUID 7.",
    }
    built = made(shown=shown)
    (row,) = built.rows
    entered = next(icon for icon in row["icons"] if icon["action"] == "entered_by_hand")
    assert entered["dialog"] == "census-entered-dialog-0"
    assert row["offers_entered"] and "entered_by_hand" in row["kinds"]
    assert row["decision_label"] == "Accepted. ParishSoft Member DUID 7."
    table = paginate(built.rows, {"size": "25"}, carry=[("stage", "all")])
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": built, "table": table, "csrf_token": "x"},
    )
    dialog = html.split('id="census-entered-0"')[1].split("</form>")[0]
    assert 'id="census-entered-dialog-0"' in dialog
    assert 'name="value_member"' in dialog and 'inputmode="numeric"' in dialog
    assert "ParishSoft Member DUID (optional)" in dialog
    # Without the stream's fields, Entered by hand opens the shared dialog.
    plain = made(shown=[rows()[0] | {"by_hand": True}]).rows[0]
    assert not plain["offers_entered"]
    dialogs = {icon["dialog"] for icon in plain["icons"] if icon["active"]}
    assert dialogs == {"census-decide-dialog", "census-edit-dialog-0"}


def test_a_terminal_undo_says_where_the_item_goes():
    """Back to review's dialog on a terminal stage names the step and stage.

    Updated in ParishSoft is undone in the portal only, which it says
    (#1840).
    """

    entered = Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)
    assert worklist.undo_body("census", entered, by_hand=True) == (
        "Entered by hand is undone: the item goes back to To enter by hand, "
        "with its decision kept. Say why."
    )
    assert worklist.undo_body("ministry", Placement(Stage.CONFIRMED)) == (
        "Confirmed is undone: the item goes back to To review. Say why."
    )
    updated = worklist.undo_body("census", Placement(Stage.UPDATED, Decision.ACCEPTED))
    assert updated.startswith(
        "Updated in ParishSoft is undone: the item goes back to Ready to update"
    )
    assert "Nothing is written to ParishSoft" in updated
    # A census change the update run carries, Confirmed after its update or
    # accepted and Already in ParishSoft (shown Confirmed), goes back to
    # Ready to update too: its undo also writes nothing to ParishSoft.
    confirmed = Placement(Stage.CONFIRMED, Decision.ACCEPTED)
    body = worklist.undo_body("census", confirmed)
    assert "goes back to Ready to update, with its decision kept" in body
    assert body.endswith(worklist.UNDO_PORTAL_ONLY)
    # A by-hand change's Confirmed undo goes to To enter by hand: no update
    # to speak of.
    assert "Nothing is written" not in worklist.undo_body(
        "census", confirmed, by_hand=True
    )
    # An update undone once the site's update is off (#3713): a person enters the
    # change next, and the dialog promises no later update.
    body = worklist.undo_body(
        "census", Placement(Stage.UPDATED, Decision.ACCEPTED), by_hand=True
    )
    assert "goes back to To enter by hand, with its decision kept" in body
    assert "Nothing is written to ParishSoft" in body and "later update" not in body
    assert (
        "Undoing an update writes nothing to ParishSoft."
        in (worklist.BODIES[Action.BACK_TO_REVIEW])
    )


def test_edited_chips_draws_accepted_edited_as_accepted_with_the_chip():
    """The decision word becomes "Accepted" plus the shared Edited chip,
    heard as "Accepted, edited"; other words are escaped and kept (#2257)."""
    from django.template.loader import render_to_string

    from parishkit.stewardship.accounts.templatetags.stewardship import edited_chips

    chip = render_to_string("stewardship/components/edited-chip.html")
    assert chip == (
        '<span class="status-badge edited-chip"><span aria-hidden="true">Edited'
        '</span><span class="visually-hidden">edited</span></span>'
    )
    accepted = f'Accepted<span class="visually-hidden">,</span> {chip}'
    assert edited_chips("Accepted (edited).") == f"{accepted}."
    assert edited_chips("Earlier: Accepted (edited), not in force. <b>") == (
        f"Earlier: {accepted}, not in force. &lt;b&gt;"
    )
    assert edited_chips("Accepted") == "Accepted"
    assert edited_chips("Ignored: <x>") == "Ignored: &lt;x&gt;"


def test_the_edited_chip_can_give_the_familys_answer_in_a_tip():
    """With a tip, the chip is followed by its toggletip; spoken replaces
    the screen-reader word (Financial stewardship's "Edited on Pledges")."""
    from django.template.loader import render_to_string

    chip = render_to_string(
        "stewardship/components/edited-chip.html",
        {
            "spoken": "Edited on Pledges",
            "tip": "The Family's answer: $5.",
            "tip_id": "t",
        },
    )
    assert '<span class="visually-hidden" id="t-label">Edited on Pledges</span>' in chip
    assert 'aria-controls="t"' in chip and "The Family&#x27;s answer: $5." in chip


def test_edited_split_puts_the_edited_chip_beside_a_stage_chip():
    """A stage chip reading Accepted (edited) shows Accepted, with the chip
    after it; any other word is kept (#2257)."""
    from parishkit.stewardship.accounts.templatetags.stewardship import edited_split

    assert edited_split("Accepted (edited)") == ("Accepted", True)
    assert edited_split("To review") == ("To review", False)


def test_an_empty_worklist_says_why_once():
    """The empty table's row says why (UI-R-031, #3427), marked
    data-table-empty so an in-place answer announces it; the count line
    above stays, blank, so the table never moves, and the selection bar
    stays drawn (UI-R-011). With rows, the line counts them."""
    from django.template.loader import render_to_string

    def drawn(table):
        """The shared worklist drawn for the census rows of ``table``."""
        return render_to_string(
            "stewardship/components/review-worklist.html",
            {"worklist": made(shown=table.rows), "table": table, "csrf_token": "x"},
        )

    html = drawn(paginate([], {"size": "25"}, carry=[("stage", "all")]))
    assert "No rows" not in html
    assert '<p class="table-count"></p>' in html
    assert "data-table-empty>Nothing to review yet." in html
    assert 'class="bulk-bar"' in html
    full = drawn(paginate(rows(), {"size": "25"}, carry=[("stage", "all")]))
    assert "Showing 1–3 of 3" in full and "data-table-empty" not in full


SEARCHED = "Search for one name only, such as the surname, or choose Clear filters."


@pytest.mark.parametrize(
    "stage,fields,filtered,words",
    [
        (
            "all",
            {"search": "John Smith"},
            True,
            f"Nothing matches these filters. {SEARCHED}",
        ),
        (
            "all",
            {"search": "", "kind": "email"},
            True,
            "Nothing matches these filters. Choose Clear filters to see the usual "
            "list.",
        ),
        # At one Stage, the item is most often at another, so that comes first.
        (
            "ignored",
            {"search": "John Smith", "kind": "join"},
            True,
            "Nothing matches these filters at this stage. Choose another Stage above, "
            "search for one name only, such as the surname, or choose Clear filters.",
        ),
        (
            "to_review_conflict",
            {"search": "", "kind": "email"},
            True,
            "Nothing matches these filters at these stages. Choose another Stage "
            "above, or choose Clear filters to see the usual list.",
        ),
        (
            "ignored",
            {"search": "", "kind": "any"},
            False,
            "Nothing is at this stage. Choose another Stage above to see more.",
        ),
    ],
)
def test_an_empty_worklist_blames_the_filters_only_when_set(
    stage, fields, filtered, words
):
    """A search that finds nothing never reads as an empty Stage (#4378)."""
    from django.template.loader import render_to_string

    built = made(shown=[], fields=fields, filtered=filtered)
    built.stage = stage
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": built, "table": paginate([], {}), "csrf_token": "x"},
    )
    assert f"data-table-empty>{words}</td>" in html


def test_each_list_counts_its_own_filters():
    """Every list says whether a filter besides its Stage is set, from its own
    query: none at its defaults, at any Stage, and each filter alone (#4378)."""
    from urllib.parse import urlencode

    from django.http import QueryDict

    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.reports import (
        census_worklist,
        information_worklist,
        limitation_worklist,
        ministry_worklist,
        pledge_review_views,
    )
    from parishkit.stewardship.reports.census_changes import CensusQuery

    def census(values):
        query = CensusQuery.parse({"stage": "ignored"} | values)
        table = paginate([], {})
        result = {"stage_counts": {}, "roles": STAFF}
        return census_worklist.worklist_page(
            result, query, table, "/", mutable=True, paging={}
        )[0]

    def information(values):
        query = information_worklist.WorklistQuery.parse({"stage": "ignored"} | values)
        table = paginate([], {})
        return information_worklist.worklist_page({}, query, table, "/", mutable=True)[
            0
        ]

    def limitations(values):
        query = limitation_worklist.WorklistQuery.parse({"stage": "ignored"} | values)
        table = paginate([], {})
        return limitation_worklist.worklist_page({}, query, table, "/", mutable=True)[0]

    def pledges(values):
        sent = QueryDict(urlencode({"stage": "ignored"} | values))
        query = pledge_review_views.PledgeQuery.parse(sent)
        return pledge_review_views.page_context(
            [],
            query.stage,
            {"paging": {}, "search": query.search},
            STAFF,
            mutable=True,
            notice=None,
        )["worklist"]

    def ministry(values):
        query = ministry_worklist.WorklistQuery.parse(
            {"stage": "ignored", "size": "50"} | values
        )
        return ministry_worklist.worklist_context(
            UUID(int=1),
            query,
            Principal(UUID(int=2), frozenset(STAFF)),
            {"rows": [], "ministries": [], "metadata": {}},
            token="",
            mutable=True,
            action="/",
            # Given, so that nothing is read for them.
            decisions={},
            asked={},
            families={},
        )["worklist"]

    for page, filters in (
        (census, ({"route": "by_hand"}, {"kind": "moved"})),
        (information, ()),
        (limitations, ({"show": "cannot_attend"},)),
        (pledges, ()),
        (ministry, ({"ministry": "7"}, {"kind": "join"}, {"members": "gone"})),
    ):
        assert not page({}).filtered, page
        assert not page({"search": "  "}).filtered, page
        found = page({"search": " Smith "})
        assert found.filtered and found.searched, page
        assert found.fields["search"] == "Smith", page
        for values in filters:
            narrowed = page(values)
            assert narrowed.filtered and not narrowed.searched, values
