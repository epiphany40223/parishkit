"""The List for typing: Ministry requests as a short table on paper (#4306).

Whoever types accepted requests into ParishSoft needs a few columns of the queue's
file, in ParishSoft's order, with a box to tick. These checks need no database; the
PostgreSQL test covers the real rows and the roles.
"""

import re
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.pipeline import Decision, Placement, Stage
from parishkit.stewardship.reports import (
    ministry_followup_exports,
    ministry_typing_list,
    pdf_design,
)
from parishkit.stewardship.reports.ministry_typing_list import (
    HEADINGS,
    SECOND_LINE,
    TYPED_BEFORE,
    Person,
    to_type,
    typing_cells,
)
from parishkit.stewardship.reports.ministry_worklist import WorklistQuery
from parishkit.stewardship.reports.response_metrics import ResponseScope

from .financial_factory import configuration as campaign_values
from .test_ministry_followup_exports import result, row
from .test_roster import request_row, requests_worklist

NOW = datetime(2055, 2, 3, 15, 4, tzinfo=UTC)
UNDONE = datetime(2055, 2, 1, 12, 0, tzinfo=UTC)
CHICAGO = ZoneInfo("America/Chicago")
STAFF = Principal(uuid4(), frozenset({"staff"}), frozenset())
LEADER = Principal(uuid4(), frozenset({"ministry_leader"}), frozenset({9}))
TO_ENTER = Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED)
ENTERED = Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)


def accepted(name, **values):
    """An accepted request of the Member ``name``, waiting to be entered."""
    return row(
        str(uuid4()),
        **{
            "member_name": name,
            "state": "resolved",
            "placement": TO_ENTER,
            "stage_label": "To enter by hand",
            "family_name": "Example, Pat and Lee",
            "family_duid": 4321,
        }
        | values,
    )


def cells(rows, contacts=None, asked=None, **more):
    """The list's lines as dicts by heading."""
    lines = typing_cells(
        rows, contacts or {}, asked or {}, lambda when: "Feb 1", **more
    )
    return [dict(zip(HEADINGS, line, strict=True)) for line in lines]


def test_the_columns_are_what_typing_needs_and_no_more():
    """Each name before its number, then what to do; no contact detail or note."""
    assert HEADINGS == (
        "Done",
        "Member",
        "Member DUID",
        "Family",
        "Family DUID",
        "Ministry to enter",
        "Request",
        "Current role",
    )
    leave = accepted("Sample, Lee", member_duid=2, action="leave", cannot_serve=True)
    (joining, leaving) = cells(
        [accepted("Example, Pat", reviewed_ministry_name="Food pantry"), leave],
        {leave["id"]: {"kind": "leave", "current_role": "Chairperson"}},
    )
    assert joining == {
        "Done": pdf_design.TICK_BOX,
        "Member": "Example, Pat",
        "Member DUID": "12345",
        "Family": "Example, Pat and Lee",
        "Family DUID": "4321",
        # The edited Ministry, never the one the Family chose.
        "Ministry to enter": "Food pantry",
        "Request": "Join",
        "Current role": "",
    }
    # Why a Member leaves is nobody's business on paper.
    assert (leaving["Request"], leaving["Current role"]) == ("Leave", "Chairperson")


def test_a_new_members_line_says_how_far_the_person_is():
    """Under the name, so the row stays low; the number's column has only a number.
    Two of one name stay apart, and a leave whose role can't be read says so."""
    first, second = (accepted("New, Kid", member_duid=None) for _ in range(2))
    contacts = {
        first["id"]: {"kind": "join", "proposed_id": "p-1"},
        second["id"]: {"kind": "join", "proposed_id": "p-2"},
    }
    lines = cells(
        [first, second, accepted("A", action="leave")],
        contacts,
        people={first["id"]: Person("known", "777"), second["id"]: Person("accepted")},
    )
    assert [(line["Member"], line["Member DUID"]) for line in lines] == [
        ("New, Kid\nNew Member 1: entered in ParishSoft", "777"),
        ("New, Kid\nNew Member 2: not marked entered yet", ""),
        ("A", "12345"),
    ]
    assert lines[2]["Current role"] == "Unavailable"
    # One of whom nothing is known gets words that are true all the same.
    (line,) = cells([first])
    assert line["Member"] == "New, Kid\nNew Member: DUID unknown"


def test_a_removed_ministry_is_named_as_one():
    """As in the page's other files. After an Edit, the Family's Ministry isn't the
    one to type, so only the edited one's own state counts."""
    removed = accepted("A", in_campaign=False)
    edited = accepted(
        "B",
        in_campaign=False,
        reviewed_ministry_name="Ushers",
        reviewed_ministry_duid=7,
    )
    (first, second) = cells([removed, edited])
    assert first["Ministry to enter"] == "Choir\nRemoved from this campaign"
    assert second["Ministry to enter"] == "Ushers"
    gone = [{"duid": 7, "name": "Ushers", "in_campaign": False}]
    (line,) = cells([edited], ministries=gone)
    assert line["Ministry to enter"] == "Ushers\nRemoved from this campaign"


def test_a_ministry_that_its_name_does_not_tell_has_its_duid():
    """Two of one name, one of them perhaps not in the list, or no name at all."""
    choirs = [
        {"duid": 9, "name": "Choir", "in_campaign": True},
        {"duid": 4, "name": "choir", "in_campaign": True},
    ]
    nameless = accepted("B", ministry_name="Unavailable Ministry", ministry_duid=8)
    lines = cells([accepted("A"), nameless], ministries=choirs)
    assert [line["Ministry to enter"] for line in lines] == [
        "Choir (DUID 9)",
        "Unavailable Ministry (DUID 8)",
    ]


def test_two_lines_of_one_member_and_ministry_name_each_other():
    """Also where one was asked while the person was a New Member."""
    new = accepted("New, Kid", member_duid=None)
    rows = [new, accepted("Kid, New", member_duid=777), accepted("Other, Pat")]
    lines = cells(rows, people={new["id"]: Person("known", "777")})
    assert [line["Request"] for line in lines] == [
        f"Join\n{SECOND_LINE}",
        f"Join\n{SECOND_LINE}",
        "Join",
    ]


def test_the_people_are_not_read_without_a_new_member():
    """No statement at all (this test has no database)."""
    assert ministry_typing_list.new_people([accepted("Example, Pat")]) == {}


def test_a_post_of_the_old_filters_is_refused():
    """Their default leaves out what is to be typed, so the list would say none is."""
    with pytest.raises(ValueError):
        ministry_followup_exports._choices(
            RequestFactory().post("/x", {"format": "typing", "timezone": "UTC"}).POST
        )


def test_a_line_warns_before_a_wrong_entry():
    """A Member gone from ParishSoft, a wish the Family took back and an entry that no
    refresh found: typing them unread would be wrong."""
    gone = accepted("", source_mark=("Not in ParishSoft", "why"), family_name="")
    back = accepted("Example, Pat", member_duid=2, parish_added=True)
    again = accepted("Sample, Lee", member_duid=3, placement=ENTERED, not_seen=True)
    lines = cells([gone, back, again], asked={back["id"]: (None, UNDONE, False)})
    assert lines[0]["Member"] == "Not in ParishSoft"
    assert lines[0]["Family"] == "Not in ParishSoft"
    assert lines[1]["Request"] == "Join\nFamily unticked Feb 1."
    assert lines[2]["Request"] == f"Join\n{TYPED_BEFORE}"
    named = accepted("Example, Pat", source_mark=("Inactive in ParishSoft", "why"))
    assert cells([named])[0]["Member"] == "Example, Pat\nInactive in ParishSoft"


@pytest.mark.parametrize(
    ("values", "listed"),
    [
        ({}, True),
        ({"already_held": True}, False),
        ({"placement": Placement(Stage.TO_REVIEW)}, False),
        ({"placement": Placement(Stage.IGNORED, Decision.IGNORED)}, False),
        ({"placement": ENTERED}, False),
        ({"placement": ENTERED, "not_seen": True}, True),
        ({"placement": Placement(Stage.CONFIRMED, Decision.ACCEPTED)}, False),
        ({"placement": Placement(Stage.HISTORY)}, False),
    ],
)
def test_only_what_is_still_to_type_is_listed(values, listed):
    """To enter by hand and Not seen in ParishSoft, unless ParishSoft has it."""
    assert bool(to_type([accepted("Example, Pat", **values)])) is listed


def test_the_order_is_ministry_then_member():
    """By the Ministry in force, whatever the page's sort; accents don't matter."""
    rows = [
        accepted("Zed, Ann", ministry_name="Ushers", ministry_duid=7),
        accepted("Émile, Bo", ministry_name="Choir", ministry_duid=9),
        accepted("Young, Cy", ministry_name="choir", ministry_duid=9),
        accepted(
            "Adams, Di",
            ministry_name="Ushers",
            ministry_duid=7,
            reviewed_ministry_name="Choir",
            reviewed_ministry_duid=9,
        ),
        accepted("Baker, Ed", ministry_name="Ushers", ministry_duid=7),
        accepted("", ministry_name="Ushers", ministry_duid=7),
    ]
    assert [item["member_name"] for item in to_type(rows)] == [
        "Adams, Di",
        "Émile, Bo",
        "Young, Cy",
        "Baker, Ed",
        "Zed, Ann",
        "",
    ]


@pytest.fixture
def drawn(monkeypatch):
    """Every page of a PDF drawn since, as its texts; ``boxes`` counts the squares."""
    pages, boxes = [], []
    text, rect = pdf_design.Canvas.text, pdf_design.Canvas.rect

    def keep(canvas, x, y, value, *args, **kwargs):
        """Note a text on its page, then draw it."""
        if not pages or pages[-1][0] is not canvas:
            pages.append((canvas, []))
        pages[-1][1].append((round(y, 1), str(value)))
        return text(canvas, x, y, value, *args, **kwargs)

    def square(canvas, x, y, width, height, color, edge=None):
        """Note an outlined square: a box to tick."""
        if edge and width == height:
            boxes.append((x, y, width))
        return rect(canvas, x, y, width, height, color, edge)

    monkeypatch.setattr(pdf_design.Canvas, "text", keep)
    monkeypatch.setattr(pdf_design.Canvas, "rect", square)
    return SimpleNamespace(pages=pages, boxes=boxes)


def body(
    monkeypatch,
    rows,
    *,
    principal=STAFF,
    query=None,
    contacts=None,
    scope=None,
    values=None,
):
    """``export_body``'s List for typing of ``rows``, with its progress. ``values`` are
    the campaign's configuration, by default one with a commitment period."""
    patch = monkeypatch.setattr
    campaign = Mock()
    campaign.objects.select_related.return_value.get.return_value = SimpleNamespace(
        active_configuration=SimpleNamespace(
            values=campaign_values() if values is None else values
        )
    )
    found = result(rows) | {"ministries": [{"duid": 9, "name": "Food pantry"}]}
    parish = SimpleNamespace(name="Example Parish", date_format="us_long")
    configuration = Mock()
    configuration.objects.select_related.return_value.get.return_value = (
        SimpleNamespace(active_configuration=SimpleNamespace(parish=parish))
    )
    module = ministry_followup_exports
    patch(module, "read_rows", lambda *args, **more: found)
    patch(module, "chosen", lambda rows, stage: rows)
    patch(module, "request_contacts", lambda *args, **more: contacts or {})
    patch(module, "family_keys", lambda rows: rows)
    patch(module, "SystemConfiguration", configuration)
    patch(module, "Campaign", campaign)
    patch(module, "database_now", lambda: NOW)
    patch(module, "with_data_time", lambda metadata: metadata)
    patch(module, "asked_again", lambda rows: {})
    # Notes are read for the other files only.
    patch(module, "request_notes", Mock(side_effect=AssertionError("notes")))
    progress = {}
    made = module.export_body(
        uuid4(),
        query or WorklistQuery(stage="all"),
        principal,
        "typing",
        CHICAGO,
        progress,
        scope=scope,
    )
    return made, progress


def words(page):
    """One drawn page's texts, joined."""
    return " ".join(" ".join(text for _y, text in page[1]).split())


def test_two_hundred_rows_fit_a_few_pages_that_each_explain_themselves(
    monkeypatch, drawn
):
    """200 requests on Letter landscape, a box for each; every page has the headings,
    the filter in words, the time and its number."""
    rows = [
        accepted(f"Example, Pat {number:03}", member_duid=1000 + number)
        for number in range(200)
    ]
    query = WorklistQuery(stage="to_enter_by_hand", ministry="9", search="Example")
    made, progress = body(monkeypatch, rows, query=query)
    assert made.startswith(b"%PDF-") and progress["count"] == 200
    assert re.findall(rb"/MediaBox \[ ?0 0 792 612 ?\]", made)
    count = len(drawn.pages)
    assert 5 <= count <= 12 and len(drawn.boxes) == 200
    for number, page in enumerate(drawn.pages, 1):
        text = words(page)
        assert f"Page {number} of {count}" in text
        assert "List for typing" in text and "Ministry to enter" in text
        assert "200 requests to type." in text
        assert "Stage: To enter by hand. Ministry: Food pantry." in text
        assert "Downloaded February 3, 2055 at 9:04 AM CST (America/Chicago)" in text
        assert "ParishSoft data as of" in text
        assert "Sensitive parish information." in text
        # What was left out is only said where something was, and a search text
        # may name a Family.
        assert "listed" not in text and "Testing" not in text
    assert "A search or another filter shortens this list too." in words(drawn.pages[0])


@pytest.mark.parametrize(
    ("others", "said"),
    [
        (0, None),
        (1, "1 other request matches these filters and isn't listed"),
        (3, "3 other requests match these filters and aren't listed"),
    ],
)
def test_the_head_says_how_many_were_left_out(monkeypatch, drawn, others, said):
    """And why; the audit counts only the listed ones, with their Ministries."""
    rows = [
        accepted("Undecided, Pat", ministry_duid=77, placement=Placement(stage))
        for stage in (Stage.TO_REVIEW, Stage.IGNORED, Stage.CONFIRMED)[:others]
    ]
    _made, progress = body(monkeypatch, [*rows, accepted("Example, Pat")])
    text = words(drawn.pages[0])
    assert "1 request to type." in text and "Undecided" not in text
    if said:
        assert f"{said}: there is nothing to type for" in text
    else:
        assert "listed" not in text
    assert progress == {"count": 1, "ministries": (9,)}


PERIOD = "Commitment period: January 1, 2055 – December 31, 2055."


@pytest.mark.parametrize("count", [1, 60])
def test_every_page_names_the_commitment_period_and_nothing_moves(
    monkeypatch, drawn, count
):
    """The dates to type (#4334), in the other files' words, on a line that is there
    already: also with every filter named and requests left out, the list has the same
    pages, each with its table where it was. Without a period nothing is said."""
    rows = [accepted(f"Example, Pat {n:03}", member_duid=n + 1) for n in range(count)]
    rows.append(accepted("Undecided, Pat", placement=Placement(Stage.TO_REVIEW)))
    query = WorklistQuery(stage="to_enter_by_hand", ministry="9", search="Example")

    def pages(values):
        """Each page's texts with their heights."""
        drawn.pages.clear()
        body(monkeypatch, rows, query=query, values=values)
        return [page[1] for page in drawn.pages]

    before, after = pages({"financial": None}), pages(campaign_values())
    assert len(before) == len(after) and (len(after) == 1) == (count == 1)
    for old, new in zip(before, after, strict=True):
        changed = [pair for pair in zip(old, new, strict=True) if pair[0] != pair[1]]
        (((was_at, was), (now_at, now)),) = changed
        assert was.startswith("ParishSoft data as of") and now_at == was_at
        assert now == f"{was} {PERIOD}"


def test_long_names_wrap_and_nothing_is_cut(monkeypatch, drawn):
    """Every word is drawn, in its own column, and the box stands once."""
    name = "Bartholomew-Fitzgerald-Montgomery, Maximiliana Wilhelmina " * 3
    ministry = "Hospitality and welcome ministry for the whole parish and visitors"
    given = accepted(name.strip(), ministry_name=ministry, family_name=name.strip())
    body(monkeypatch, [given, accepted("Example, Pat")])
    text = words(drawn.pages[0])
    assert text.count("Maximiliana") == 6 and len(drawn.boxes) == 2
    for word in (*name.split(), *ministry.split()):
        assert word in text
    tops = {round(y) for _x, y, _size in drawn.boxes}
    assert len(tops) == 2


def test_a_letter_the_pdf_cannot_draw_is_explained(monkeypatch, drawn):
    """Its code is typed as the letter it stands for (#4340); the box to tick is no
    such letter, so an ordinary list has no such line."""
    body(monkeypatch, [accepted("Example, Pat")])
    assert "Text representation" not in words(drawn.pages[0])
    drawn.pages.clear()
    body(monkeypatch, [accepted("Example, \u6c34")])
    text = words(drawn.pages[0])
    assert "Text representation: " in text and "\\u6c34" in text


def test_an_empty_list_and_a_testing_one_are_still_files(monkeypatch, drawn):
    """A stale page may post for nothing; a rehearsal's file says that it is one."""
    scope = ResponseScope(uuid4(), "testing", uuid4())
    made, progress = body(monkeypatch, [], scope=scope)
    assert made.startswith(b"%PDF-") and progress["count"] == 0
    text = words(drawn.pages[0])
    assert "0 requests to type." in text and "Testing answers" in text
    assert not drawn.boxes


def test_a_ministry_leader_is_refused_before_anything_is_read(monkeypatch):
    """The update is Staff's (#1160), and a leader's files name no Family; Staff who
    also lead a Ministry get it."""
    monkeypatch.setattr(
        ministry_followup_exports, "read_rows", Mock(side_effect=AssertionError("read"))
    )
    with pytest.raises(PermissionError):
        ministry_followup_exports.export_body(
            uuid4(), WorklistQuery(), LEADER, "typing", CHICAGO, {}
        )
    both = Principal(uuid4(), frozenset({"staff", "ministry_leader"}), frozenset({9}))
    made, _progress = body(monkeypatch, [accepted("Example, Pat")], principal=both)
    assert made.startswith(b"%PDF-")


def test_the_limit_counts_only_what_is_listed(monkeypatch):
    """A long view with little to type is no reason to refuse."""
    monkeypatch.setattr(ministry_followup_exports, "EXPORT_PDF_LIMIT", 1)
    other = accepted("Undecided, Pat", placement=Placement(Stage.TO_REVIEW))
    made, _progress = body(monkeypatch, [other, other, accepted("Example, Pat")])
    assert made.startswith(b"%PDF-")
    with pytest.raises(ministry_followup_exports.PdfTooLarge):
        body(monkeypatch, [accepted("Example, Pat"), accepted("Sample, Lee")])


@pytest.mark.parametrize(("principal", "status"), [(STAFF, 200), (LEADER, 403)])
def test_the_export_address_answers_by_role(monkeypatch, principal, status):
    """The queue's own address, form and audit record serve the list as a PDF."""
    module, audits = ministry_followup_exports, []
    patch = monkeypatch.setattr
    for name in ("runtime", "admit_report_read"):
        patch(module, name, Mock())
    patch(module, "_principal", lambda *args, **more: principal)
    patch(module, "_audit", lambda *args, **more: audits.append(args))
    patch(module, "counted_now", ResponseScope)
    patch(module.drawn_answers, "check", Mock())
    patch(
        module,
        "campaign_response",
        lambda request, campaigns, **options: HttpResponse(
            b"".join(options["open_content"]()), content_type=options["content_type"]
        ),
    )
    if status == 200:
        # Sets the reads up; the post below then makes its own file.
        body(monkeypatch, [accepted("Example, Pat")])
    form = {"stage": "to_enter_by_hand", "format": "typing", "browser_timezone": "UTC"}
    response = module.export(RequestFactory().post("/x", form), uuid4())
    assert response.status_code == status
    if status == 200:
        assert response["Content-Type"] == "application/pdf"
        assert response.content.startswith(b"%PDF-")
    # A refused one is recorded as not completed, with no request in it.
    assert all(args[3] == 0 for args in audits if status == 403)


@pytest.mark.parametrize(
    ("testing", "start"),
    [
        (False, "stewardship-ministry-requests-to-type-20550203-150400Z.pdf"),
        (True, "stewardship-ministry-requests-to-type-testing-20550203-150400Z.pdf"),
    ],
)
def test_the_file_name_tells_it_from_the_other_pdf(testing, start):
    """Both can lie in one downloads folder."""
    assert (
        ministry_followup_exports.export_file_name("typing", NOW, testing=testing)
        == start
    )


def pane(worklist, *, total=1, limit=1000, stage=""):
    """The page's export pane for ``worklist``."""
    return render_to_string(
        "stewardship/ministry-worklist-export.html",
        {
            "w": worklist,
            "total": total,
            "export_pdf_limit": limit,
            "export_fields": {"stage": stage},
        },
    )


def list_button(html):
    """The list's own button, or None where it isn't offered."""
    found = re.search(r"<button[^>]*>Export list for typing \(PDF\)</button>", html)
    return found and found.group()


def test_staff_get_the_button_last_in_the_row():
    """Beside the page's other downloads, posting its own format."""
    worklist = requests_worklist([request_row()])
    html = pane(worklist)
    button = list_button(html)
    assert 'type="submit"' in button and 'value="typing"' in button
    assert html.index("Export PDF") < html.index("Export list for typing")
    assert "followup-export-typing-none" not in button
    line = html[html.index('id="followup-export-typing-none"') :]
    assert line[: line.index(">")].endswith("data-table-sync hidden")


def test_a_view_with_nothing_to_type_says_why():
    """Reachable by keyboard and described by its line (UI-R-013), while the other
    downloads stay as they are."""
    rows = [request_row(state="new", outcome=None)]
    html = pane(requests_worklist(rows, stage="to_review"))
    button = list_button(html)
    assert 'type="button"' in button and 'aria-disabled="true"' in button
    assert 'aria-describedby="followup-export-typing-none"' in button
    assert html.count('type="submit"') == 3
    assert html.count('aria-describedby="followup-export-typing-none"') == 1
    assert "your filters show none. Set Stage to To enter by hand." in html


@pytest.mark.parametrize(
    ("stage", "said"),
    [
        ("to_enter_by_hand", "ParishSoft already holds all of these."),
        ("all", "your filters show none.<"),
    ],
)
def test_no_step_is_named_that_would_change_nothing(stage, said):
    """At that stage, or with every stage in view, setting the Stage gives no more."""
    rows = [request_row(state="new", outcome=None)]
    html = pane(requests_worklist(rows, stage="to_review"), stage=stage)
    assert said in html and "Set Stage to" not in html


def test_the_other_pdfs_limit_is_no_reason_against_the_list():
    """5,000 requests in view and one to type: its button works, undescribed."""
    html = pane(requests_worklist([request_row()]), total=5000)
    button = list_button(html)
    assert 'type="submit"' in button and "aria-describedby" not in button
    assert "Export PDF is limited to 1,000 requests" in html


def test_an_empty_view_gives_only_the_rows_one_reason():
    """The line for every button is enough."""
    html = pane(requests_worklist([], stage="to_enter_by_hand"), total=0)
    assert 'aria-describedby="followup-export-empty"' in list_button(html)
    assert "your filters show none" not in html


def test_too_many_to_type_have_the_pdfs_own_reason(monkeypatch):
    """The limit's line serves both PDFs."""
    from parishkit.stewardship.reports import ministry_worklist

    monkeypatch.setattr(ministry_worklist, "EXPORT_PDF_LIMIT", 1)
    rows = [request_row(id=str(uuid4())) for _ in range(2)]
    html = pane(requests_worklist(rows), total=2, limit=1)
    button = list_button(html)
    assert 'aria-disabled="true"' in button
    assert 'aria-describedby="followup-export-pdf-limit"' in button
    assert "Both PDFs are limited to 1 requests" in html


def test_a_leader_is_offered_no_list():
    """Neither the button nor its line."""
    html = pane(requests_worklist([request_row()], principal=LEADER, stage="accepted"))
    assert list_button(html) is None
    assert "typing" not in html


def test_the_boxes_are_drawn_for_paper(monkeypatch, drawn):
    """An outline big enough for a pencil, inside its column on every row."""
    body(monkeypatch, [accepted("Example, Pat")])
    ((x, _y, size),) = drawn.boxes
    assert size >= 9
    assert pdf_design.MARGIN < x < pdf_design.MARGIN + 40
    assert ministry_typing_list.TITLE == "List for typing: Ministry requests"
