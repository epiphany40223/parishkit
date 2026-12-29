"""No Admin style rule makes a small change restyle the whole page (#4264).

``.a:has(.b) > *`` looks harmless. But when anything a ``:has()`` looks at
may have changed, a browser styles again every element that the rest of the
rule could name, and it keeps one list for all such rules together. A rule
whose last part can be any element (``*``, ``:last-child``, ``* + *``,
``:not(input)``) puts every element on that list: one tick on a review list
of 100 rows then restyled 6,823 elements. One such rule costs as much as
ten, so none is let back in.

So in a selector with ``:has()`` before its last part, that last part names
a class, an id or an attribute, or a tag listed in RARE_TAGS. Ways out, in
the order to try them: a rule on the element with the :has() itself; a
sibling selector (``.body ~ *``); a class or a data attribute in the
template, also wherever a script or an in-place answer draws the element.

``type`` is no such attribute: every input and button has one.
"""

import re

import pytest

from .test_converted_sheet_rules import _split, blocks
from .test_stewardship_accent import FAMILY_SHEET, ROOT, STATIC, read

TEMPLATES = ROOT / "stewardship/accounts/templates/stewardship"
SHEETS = {
    # Without its quoted values, which blocks() could misread.
    path.name: re.sub(r'"[^"\n]*"', '""', read(path))
    for folder in (FAMILY_SHEET.parent, STATIC)
    for path in sorted(folder.rglob("*.css"))
}
# The tags a last part may name alone, and why each is cheap enough. A tag
# that a long list repeats in every cell (td, span, input, button) is not.
RARE_TAGS = {
    "h1": "one to a page",
    "h2": "a dialog's or a panel's title, a few to a row at most",
    "h3": "as h2",
    "ul": "a list in a notice or a menu, a few to a page",
    "th": "a table's headings, and one to a row",
    "thead": "one to a table",
    "tbody": "one to a table",
    "tr": "one to a row",
    "select": "the filters' menus and a dialog's",
    "a": "the step bar's links, on a wizard's pages alone (its own sheet)",
    "label": "a form's; measured on a review list of 100 rows, under 1 ms",
}
FUNCTION = re.compile(r":(is|where|not|has)\(")
NAME = re.compile(r"[.#][\w-]+|\[(?!type\b)[\w-]+")
TAG = re.compile(r"[a-z][a-z0-9]*")


def compounds(selector):
    """A selector's parts between its combinators, in order."""
    parts, depth, part = [], 0, ""
    for char in selector:
        depth += (char in "([") - (char in ")]")
        if depth == 0 and char in " >+~":
            parts.append(part)
            part = ""
        else:
            part += char
    return [each for each in [*parts, part] if each]


def functions(compound):
    """The compound without its :is(), :where(), :not() and :has(), and
    those as (name, list of selectors) pairs."""
    plain, found, position = "", [], 0
    while match := FUNCTION.search(compound, position):
        depth, end = 1, match.end()
        while depth:
            depth += (compound[end] == "(") - (compound[end] == ")")
            end += 1
        plain += compound[position : match.start()]
        found.append((match[1], _split(compound[match.end() : end - 1], ",")))
        position = end
    return plain + compound[position:], found


def named(compound):
    """Whether the compound can only be an element with a class, an id or
    an attribute it names, or one of the rare tags. What :not() leaves out
    names nothing."""
    plain, found = functions(compound)
    tag = TAG.match(plain)
    if NAME.search(plain) or (tag and tag[0] in RARE_TAGS):
        return True
    return any(
        name in ("is", "where") and all(named(compounds(each)[-1]) for each in items)
        for name, items in found
    )


def anything(compound):
    """Whether the compound is a :has() on any element at all."""
    plain, found = functions(compound)
    return plain in ("", "*") and {name for name, _ in found} == {"has"}


def costly(selector, whole=True):
    """The selectors in ``selector``, itself or in a list of its own, that
    have a :has() before a last part which can be any element, or on one.
    Not ``whole``: from such a list, where the part around it may name the
    element, as in ``.a:not(:has(.b))``."""
    parts = compounds(selector)
    found = [
        each
        for part in parts
        for _, items in functions(part)[1]
        for item in items
        for each in costly(item, whole=False)
    ]
    before = any(":has(" in part for part in parts[:-1]) and not named(parts[-1])
    if before or (whole and any(anything(part) for part in parts)):
        found.append(selector)
    return found


@pytest.mark.parametrize("sheet", [name for name in SHEETS if ":has(" in SHEETS[name]])
def test_a_rule_with_has_ends_in_something_named(sheet):
    """Every sheet, the shared ones and Stewardship's own."""
    found = [
        each
        for _, selectors, _ in blocks(SHEETS[sheet])
        for selector in selectors
        for each in costly(selector)
    ]
    assert found == []


def test_every_worklist_search_has_its_class():
    """The worklists' filter templates set the class that widens the search
    (stewardship-review.css), which a :has() looked for before."""
    filters = [
        path
        for path in sorted(TEMPLATES.glob("*-filters.html"))
        if 'name="search"' in read(path)
    ]
    assert len(filters) >= 5
    for path in filters:
        assert re.search(
            r'<div class="[^"]*\bworklist-search\b[^"]*"><label[^>]*>.*?</label>'
            r'<input [^>]*name="search"',
            read(path),
        ), path.name


def test_every_row_with_a_stage_cell_has_its_class():
    """The class that starts a hub row at its top (stewardship-parts.css),
    which a :has() looked for before."""
    rows = [
        (path.name, text[text.rindex("<tr", 0, cell.start()) : cell.start()])
        for path in sorted(TEMPLATES.rglob("*.html"))
        for text in [read(path)]
        for cell in re.finditer(r'<td class="[^"]*\bhub-stage\b', text)
    ]
    assert len(rows) >= 4
    for name, row in rows:
        assert re.match(r'<tr[^>]* class="hub-row"', row), name


@pytest.mark.parametrize(
    "selector",
    [
        # Any element at all, by what it holds.
        "*:has(.b)",
        ".a :has(> .b)",
        # The rules of #4264, as they were.
        "table:has(> tbody > tr > .table-actions) > thead > tr > :last-child",
        ":where(table:has(> .table-actions) > thead > tr > :last-child)",
        ".page-status a:has(> [data-gone]:not([hidden])) > :first-child",
        ".field-error-line:has(> .field-error-size) > *",
        '.btn.btn:is(.is-busy, form:has(.is-busy) *)[aria-disabled="true"]',
        ".page .notice:not(:has(> .notice-body), .notice-info) > :last-child",
        ".form-fields div:has(> input[type=checkbox]) > :not(input)",
        ".form-fields div:has(> input[type=checkbox]) > input[type=checkbox]",
        ".page :where(.panel:not(:has(> .panel-body))) > :where(* + *)",
        ".schedule-table tbody tr:has(input[data-select-row]:checked) > *",
        ".data-table tr:has(> .hub-stage) > :is(th, td)",
        "[data-review-body]:has(> [data-preview-email]) > * + *",
        ".a:has(.b) > :is(.c, span)",
    ],
)
def test_a_costly_rule_is_caught(selector):
    """Each kind of rule the check is for."""
    assert costly(selector)


@pytest.mark.parametrize(
    "selector",
    [
        ".a:has(.b)",
        ".a:has(> .b ~ *)",
        ".a:not(:has(.b))",
        ".a > *",
        ".a:has(.b) > .c:not(:first-child)",
        ".a:has(.b) > th:last-child",
        ".a:has(.b) > * + :where(.c, [data-d])",
        ".a:has(.b) > .c::before",
        ".btn:is(form:has(.is-busy) :where([aria-disabled]))",
    ],
)
def test_a_cheap_rule_passes(selector):
    """A :has() on the last part itself, and last parts that are named."""
    assert costly(selector) == []
