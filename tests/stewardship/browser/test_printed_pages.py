"""A page printed with the browser's own Print is whole (UI-R-026, #4338).

Each test prints to a real PDF, on Letter as Chromium's dialog offers it, and
looks for what a reader of the sheets needs: which page it is, whether it is a
rehearsal's, every column and every word of a long text. What ``paper.seen``
finds is not cut off, scrolled away or painted over. Chromium alone, as no
other engine prints to a file here.
"""

import re

import pytest

from .memberships_to_renew_components import EVERY
from .memberships_to_renew_components import PATH as RENEW
from .paper import seen
from .test_family_response import form_payload, prepare, show
from .test_signed_out_page import TITLE, left_open
from .timeline_components import ADMIN
from .waits import focused, painted, visible

pytestmark = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)

MARGIN = {side: "0.4in" for side in ("top", "bottom", "left", "right")}
# Longer than any box or two-line cut shows, and longer than a page.
# Each word is one of its kind, so a missing one is named.
LONG = " ".join(f"word{n}x" for n in range(250))
# About what the form and Staff's Notes take at most: more than a page too.
FULL = " ".join(f"word{n}x" for n in range(560))
LONGER = " ".join(f"word{n}x" for n in range(1500))
# The first long enough value of a list becomes ``text``, with the Show all
# that the server draws under such a one; each row gets a word at its start
# and its end, and By Ministry opens with more rows than its box shows.
FILL = """(text) => {
  const value = document.querySelector('.value-clamp');
  value.textContent = text;
  if (!value.parentNode.querySelector('.cell-more')) {
    const more = document.createElement('span');
    more.className = 'cell-more';
    more.textContent = 'Show all';
    value.after(more);
  }
  document.querySelectorAll('.review-table > tbody > tr').forEach((row, at) => {
    row.querySelector('th').append(` starts${at}x`);
    row.querySelector('.dates-cell').append(` ends${at}x`);
  });
  const by = document.querySelector('details.by-ministry');
  if (!by) return;
  by.open = true;
  const body = by.querySelector('tbody');
  for (let at = 0; at < 30; at++) {
    const row = body.rows[0].cloneNode(true);
    row.cells[0].textContent = `Ministry number ${at}`;
    body.append(row);
  }
}"""


def open_page(page, address):
    """A page as a laptop shows it."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(address)
    painted(page)


def sheets(page):
    """What can be read on each sheet, without spaces."""
    return seen(page.pdf(format="Letter", margin=MARGIN))


def amiss(text, paper):
    """The words of ``text`` that no sheet has whole, or that are twice."""
    return [word for word in text.split() if paper.count(word) != 1]


def letters(text):
    """``text`` as ``sheets`` gives it."""
    return re.sub(r"\s", "", text)


@pytest.mark.parametrize("text", [LONG, LONGER], ids=["long", "longer than a page"])
@pytest.mark.parametrize(
    ("path", "title"),
    [
        ("/followup-queue", "Ministry requests"),
        ("/census-changes", "Census changes"),
        ("/pledges", "Pledges"),
        ("/information", "Additional information"),
    ],
)
def test_a_review_list_is_whole(page, component_origin, path, title, text):
    """The title and "Testing mode" are not under the Stage menu, a Family's
    words are all there, and no row that fits a page is split."""
    open_page(page, component_origin + path)
    page.evaluate(FILL, text)
    paper = sheets(page)
    # The breadcrumbs, then the title: a panel may have the same words.
    assert "Testingmode" in paper[0]
    assert "Ministries" + letters(title) in paper[0]
    assert amiss(text, "".join(paper)) == []
    assert "Submittedandlastdecision" in "".join(paper)
    assert "Showall" not in "".join(paper)
    if path == "/followup-queue":
        assert "Ministrynumber29" in "".join(paper)
    rows = page.locator(".review-table > tbody > tr").count()
    assert rows >= 1
    where = {
        word: [at for at, sheet in enumerate(paper) if word in sheet]
        for row in range(rows)
        for word in (f"starts{row}x", f"ends{row}x")
    }
    assert all(len(found) == 1 for found in where.values()), where
    split = [
        row for row in range(rows) if where[f"starts{row}x"] != where[f"ends{row}x"]
    ]
    assert split == ([0] if text == LONGER else [])


@pytest.mark.parametrize(
    ("path", "title", "columns", "last"),
    [
        (
            "/directory-responses",
            "Campaign Family directory",
            ["Responded", "Contact details"],
            "Contact details",
        ),
        (RENEW, "Memberships to renew", ["Answered"], "8:30 AM"),
        (EVERY, "Memberships to renew", ["Answered"], "8:30 AM"),
    ],
)
def test_a_wide_table_has_its_last_columns(
    page, component_origin, path, title, columns, last
):
    """Headings and values up to the last column, on upright paper."""
    open_page(page, component_origin + path)
    rows = page.locator("main table > tbody > tr").count()
    assert rows >= 3
    paper = sheets(page)
    assert "Testingmode" in paper[0] and letters(title) in paper[0]
    for column in columns:
        assert letters(column) in "".join(paper), column
    # Once a row, and once in the heading or in the line of the page's date.
    assert "".join(paper).count(letters(last)) >= rows + 1


@pytest.mark.parametrize(
    ("path", "columns"),
    [
        ("/census-changes", ["FamilyDUID", "Whatchanged", "Stage", "Lastdecision"]),
        (RENEW, ["FamilyDUID", "MemberDUID", "Status", "Role", "Answered"]),
    ],
)
def test_every_sheet_of_a_table_has_its_headings(page, component_origin, path, columns):
    """On sideways paper, where a review list is a table too: the headings that
    sort as well as the others (#4464). Only the review list ever lacked them;
    the other table is here to keep it so."""
    open_page(page, component_origin + path)
    paper = seen(page.pdf(format="Letter", margin=MARGIN, landscape=True))
    rows = [sheet for sheet in paper if re.search(r"Family\d\d", sheet)]
    assert len(rows) > 1
    missing = [[name for name in columns if name not in sheet] for sheet in rows]
    assert missing == [[]] * len(rows)


def test_the_tabs_are_all_there(page, component_origin):
    """A Family page's tabs, which scroll in a narrow window, wrap."""
    open_page(page, component_origin + ADMIN)
    names = page.locator(".tabs a").all_inner_texts()
    assert len(names) > 6
    paper = sheets(page)
    assert [name for name in names if letters(name) not in paper[0]] == []


def test_an_open_dialog_is_left_out(page, component_origin):
    """The list prints without the dialog and what darkens the page round it;
    on the screen the dialog stays as it was."""
    open_page(page, component_origin + "/census-changes")
    page.locator("[data-row-action]", has_text="Edit").first.click()
    dialog = page.locator("dialog[open]")
    visible(dialog)
    heading = letters(dialog.locator("h2").inner_text())
    inside = page.locator("dialog[open] :focus")
    focused(inside)
    paper = "".join(sheets(page))
    assert "MinistriesCensuschanges" in paper
    assert heading not in paper
    visible(dialog)
    focused(inside)


def test_a_familys_open_question_is_left_out(page, component_origin):
    """Cancel with a change asks in a dialog; the page prints without it."""
    prepare(page, component_origin, form=form_payload())
    page.locator("[data-step-link]").first.wait_for(state="attached")
    show(page, page.get_by_label("First name (required)")).fill("Changed")
    page.get_by_role("button", name="Cancel and sign out").click()
    dialog = page.locator("#family-dialog")
    visible(dialog)
    heading = letters(dialog.locator("h2").inner_text())
    paper = "".join(sheets(page))
    assert "Firstname(required)" in paper
    assert heading and heading not in paper
    visible(dialog)


def test_the_inactivity_warning_is_left_out(page, component_origin):
    """The page prints without the countdown over it. What prints once the
    session is over is test_signed_out_page.py's."""
    site = left_open(page, component_origin)
    site.answer = None
    page.clock.fast_forward(56 * 60 * 1000)
    visible(page.locator("#session-warning"))
    paper = "".join(sheets(page))
    assert letters(TITLE) in paper
    assert "Areyoustillthere" not in paper
    visible(page.locator("#session-warning"))


# The height a person dragged the box to, which field-sizing alone would keep.
DRAGGED = "(box) => { box.style.height = '60px'; box.scrollTop = box.scrollHeight; }"
HEIGHTS = """(box) => [box.style.height, box.style.minHeight, box.offsetHeight,
  box.scrollTop, document.querySelectorAll('.typed').length]"""
TEXTS = pytest.mark.parametrize(
    ("text", "dragged"),
    [(LONG, False), (LONG, True), (FULL, False), (FULL, True)],
    ids=["long", "long dragged", "full", "full dragged"],
)


@TEXTS
def test_a_familys_long_text_is_whole(page, component_origin, text, dragged):
    """All of it, not what the box shows; afterwards the box is as it was."""
    page.set_viewport_size({"width": 1366, "height": 768})
    form = form_payload(testing=True) | {"additional_enabled": True}
    prepare(page, component_origin, form=form, testing=True)
    page.locator("[data-step-link]").first.wait_for(state="attached")
    box = show(page, page.locator("#additional-information"))
    box.fill(text)
    if dragged:
        box.evaluate(DRAGGED)
    before = box.evaluate(HEIGHTS)
    paper = "".join(sheets(page))
    assert "Additionalinformation" in paper
    assert "Testingmode" in paper
    assert amiss(text, paper) == []
    assert box.evaluate(HEIGHTS) == before


@TEXTS
def test_staffs_long_note_is_whole(page, component_origin, text, dragged):
    """The Notes of a Ministry request, the same way (ui-v1.js)."""
    open_page(page, component_origin + "/followup-item")
    box = page.locator("#followup-notes")
    box.fill(text)
    if dragged:
        box.evaluate(DRAGGED)
    before = box.evaluate(HEIGHTS)
    paper = "".join(sheets(page))
    assert "Follow-uprequest" in paper
    assert amiss(text, paper) == []
    assert box.evaluate(HEIGHTS) == before
