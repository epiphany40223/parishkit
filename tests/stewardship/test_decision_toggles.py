"""Guard: decision buttons are toggles, with no undo button beside them (#2131).

UX conventions, "Decision toggles": the decision in force is its own button
drawn pressed, and choosing it again undoes it, so no row draws a separate
Back to review (or other undo) button beside a decision, and a row draws the
same buttons whatever its stage, so none appears or disappears when a
decision is made.
"""

import re
from pathlib import Path

from django.template.loader import render_to_string

from parishkit.stewardship.pipeline import (
    CENSUS_ADDITION_STATES,
    Decision,
    Placement,
    Stage,
    Stream,
    census_addition_actions,
    census_addition_placement,
)
from parishkit.stewardship.reports.census_worklist import (
    ADD_MEMBER_ID,
    CORRECT_MEMBER_ID,
)
from parishkit.stewardship.web.review_worklist import Column, build, labelled_name
from parishkit.stewardship.web.tables import paginate

READERS = (
    frozenset({"staff"}),
    frozenset({"ministry_leader"}),
    frozenset({"administrator"}),
)
# The stages a Family's item moves through by a decision or mark, in no
# order: a row draws the same buttons at each of them.
DECIDED = (
    Placement(Stage.TO_REVIEW),
    Placement(Stage.IGNORED, Decision.IGNORED),
    Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED),
    Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED),
    Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED),
    Placement(Stage.TO_HANDLE, Decision.ACCEPTED),
    Placement(Stage.HANDLED, Decision.ACCEPTED),
    # A step no decision was behind (ParishSoft already held it): Accept is
    # drawn pressed as its undo, so the row keeps its buttons.
    Placement(Stage.CONFIRMED),
)
BY_HAND_STAGES = (Stage.TO_ENTER_BY_HAND, Stage.ENTERED_BY_HAND)
TEMPLATES = Path(__file__).parents[2] / (
    "src/parishkit/stewardship/accounts/templates/stewardship"
)
BUTTON = re.compile(r"<button\b[^>]*>")


def drawn_rows(
    stream,
    roles,
    placements,
    *,
    by_hand=False,
    offers=None,
    labelled=False,
    change=None,
):
    """The rendered worklist's buttons, one list of tags per row.

    ``offers``, when given, is each placement's own actions (a census
    addition's, #2041), in the same order as ``placements``; ``labelled``
    draws them as a converted page does (#2767), each tag then followed by
    its button's content, and each row's whole cell after its buttons;
    ``change`` is called with the built worklist before it is drawn, as a
    stream's own pass over its rows is.
    """
    shown = [
        {
            "id": str(index),
            "version": 1,
            "name": f"Item {index}",
            "placement": placement,
            "who": f"Member {index}",
            "leads": True,
            "by_hand": by_hand,
            **({"offers": offers[index]} if offers is not None else {}),
        }
        for index, placement in enumerate(placements)
    ]
    table = paginate(shown, {"size": "25"}, carry=[("stage", "all")])
    worklist = build(
        stream,
        table.rows,
        roles,
        prefix="guard",
        action="/review",
        columns=[Column("who", "Who")],
        stage="all",
        counts={},
        stages=[],
    )
    if change:
        change(worklist)
    html = render_to_string(
        "stewardship/components/review-worklist.html",
        {"worklist": worklist, "table": table, "csrf_token": "x", "labelled": labelled},
    )
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, flags=re.S)
    pattern = re.compile(r"<button\b[^>]*>.*?</button>", re.S) if labelled else BUTTON
    return [
        [tag for tag in pattern.findall(row) if "data-row-action" in tag]
        + ([row] if labelled else [])
        for row in rows
        if "data-row-action" in row
    ]


def check_rows(rows):
    """Assert no row draws a Back to review button, and that each pressed
    undo opens Back to review's dialog; return how many undos were seen."""
    undos = 0
    for buttons in rows:
        assert not any('data-row-action="back_to_review"' in tag for tag in buttons), (
            buttons
        )
        for tag in buttons:
            if "data-row-undo" in tag:
                undos += 1
                assert 'aria-pressed="true"' in tag, tag
                assert "decide=back_to_review" in tag, tag
                assert "aria-disabled" not in tag, tag
    return undos


def test_no_row_draws_an_undo_button():
    """Every stream, stage, decision and role, a confirmed item with no
    decision behind it included: no row draws a Back to review (or other
    undo) button of its own, and its pressed undo opens Back to review's
    dialog (the Administrator's rule is universal, #2131)."""
    undos = 0
    for stream in Stream:
        for roles in READERS:
            for by_hand in (False, True):
                placements = [
                    Placement(stage, decision)
                    for stage in Stage
                    for decision in (None, *Decision)
                ]
                undos += check_rows(
                    drawn_rows(stream, roles, placements, by_hand=by_hand)
                )
    assert undos


def test_a_confirmed_row_presses_accept_as_its_undo():
    """A Confirmed item no decision was behind draws Accept pressed, named
    for what it is and what choosing it does."""
    for stream in Stream:
        (buttons,) = drawn_rows(
            stream, frozenset({"staff"}), [Placement(Stage.CONFIRMED)]
        )
        (undo,) = [tag for tag in buttons if "data-row-undo" in tag]
        assert 'data-row-action="accept"' in undo, undo
        assert (
            'title="Already in ParishSoft; select to send Item 0 back to review"'
            in undo
        ), undo


def test_no_census_addition_draws_an_undo_button():
    """A parish-added census change's own actions (#2041): Not entered yet
    is its pressed Entered by hand, never a button of its own."""
    states = sorted(CENSUS_ADDITION_STATES)
    for roles in READERS:
        rows = drawn_rows(
            Stream.CENSUS,
            roles,
            [census_addition_placement(state) for state in states],
            by_hand=True,
            offers=[census_addition_actions(state) for state in states],
        )
        undos = check_rows(rows)
        if "staff" in roles or "administrator" in roles:
            assert undos == 1, rows


def test_a_row_keeps_its_buttons_whatever_its_decision():
    """The same buttons, in the same order, at every stage a decision or a
    mark moves an item to, so nothing appears or disappears under the
    pointer (UX conventions, "No layout shift")."""
    for stream in Stream:
        for roles in READERS:
            for by_hand in (False, True):
                placements = DECIDED
                if stream is Stream.CENSUS and not by_hand:
                    # The update run carries it: it is never entered by hand.
                    placements = [p for p in DECIDED if p.stage not in BY_HAND_STAGES]
                rows = drawn_rows(stream, roles, placements, by_hand=by_hand)
                kinds = {
                    tuple(re.findall(r'data-row-action="([^"]+)"', " ".join(row)))
                    for row in rows
                }
                assert len(kinds) <= 1, (stream, roles, by_hand, kinds)


def test_no_template_draws_the_undo_arrow():
    """The undo arrow ("clear") was the separate undo button's icon; no
    Admin template draws it any longer (the review worklist's own Back to
    review, on a row with nothing pressed, is drawn from its words)."""
    for path in TEMPLATES.rglob("*.html"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r'action-icon\.html" with icon="clear"', source), path


# A labelled toggle's word (#2767), by its row action.
WORDS = {
    "accept": "Accept",
    "edit": "Edit",
    "ignore": "Ignore",
    "entered_by_hand": "Entered",
    "handled": "Handled",
}


def test_a_labelled_row_keeps_its_words_whatever_its_decision():
    """On a converted page each toggle is a small labelled button (Stewardship
    UI spec, "Labelled decisions"): its icon, then its word, the same word at
    every stage, held in its accessible name; the pressed one is drawn
    selected; and a row still draws the same buttons at every stage. A page
    that does not ask for labels draws the icon buttons."""
    for stream in Stream:
        for roles in READERS:
            placements = [p for p in DECIDED if p.stage not in BY_HAND_STAGES]
            rows = drawn_rows(stream, roles, placements, labelled=True)
            words = set()
            for *buttons, cell in rows:
                assert '<span class="decision-buttons">' in cell
                drawn = []
                for button in buttons:
                    action = re.search(r'data-row-action="([^"]+)"', button)[1]
                    word = re.search(
                        r'<span class="decision-word">([^<]*)</span>', button
                    )
                    assert word and word[1] == WORDS[action], button
                    assert 'class="button-secondary decision-button button-small' in (
                        button
                    )
                    assert "btn btn-sm" in button and "icon-button" not in button
                    name = re.search(r'aria-label="([^"]+)"', button)[1]
                    assert word[1].lower() in name.lower(), button
                    if 'aria-pressed="true"' in button:
                        assert "is-selected" in button, button
                    drawn.append(word[1])
                words.add(tuple(drawn))
            assert len(words) <= 1, (stream, roles, words)
            plain = drawn_rows(stream, roles, placements[:1])
            assert all("icon-button" in tag for row in plain for tag in row)
            assert not any("decision-word" in tag for row in plain for tag in row)


def test_a_labelled_name_follows_a_later_rewrite():
    """A labelled toggle's name is worked out as it is drawn, so a stream
    that rewrites a toggle's name after building its rows (a Ministry
    request's withheld Entered by hand, which says why it is unavailable)
    keeps that name; a name lacking the word gets the word first (WCAG
    2.5.3)."""
    reason = "Entered by hand; it can no longer be changed here"

    def withhold(worklist):
        """Rewrite the pressed mark's name and tip, as a stream may."""
        for icon in worklist.rows[0]["icons"]:
            if icon["action"] == "entered_by_hand":
                icon.update(label=reason, title=reason, active=False)

    placement = Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)
    (row,) = drawn_rows(
        Stream.MINISTRY,
        frozenset({"staff"}),
        [placement],
        by_hand=True,
        labelled=True,
        change=withhold,
    )
    mark = next(tag for tag in row if 'data-row-action="entered_by_hand"' in tag)
    assert f'aria-label="{reason}"' in mark
    assert labelled_name({"text": "Accept", "label": "Accept Pat"}) == "Accept Pat"
    assert labelled_name({"text": "Accept", "label": "Accepted; select"}) == (
        "Accepted; select"
    )
    assert labelled_name({"text": "Accept", "label": "Already in ParishSoft"}) == (
        "Accept: Already in ParishSoft"
    )


def test_the_member_id_remark_never_widens_the_actions():
    """A census New Member's Member ID remark joins its row once the row is
    marked Entered by hand (#1773). Labelled, its word is shorter than
    Entered's, so the Actions column keeps its width and no other row's
    cells move (UI-R-011, #2768); its name still holds the word."""
    for remark in (CORRECT_MEMBER_ID, ADD_MEMBER_ID):
        assert remark.button == "ID"
        # Characters stand in for width here; test_census_worklist.py
        # measures the drawn column in the browser.
        assert len(remark.button) < len(WORDS["entered_by_hand"])
        label = remark.label.format(name="Pat")
        assert labelled_name({"text": remark.button, "label": label}) == label
