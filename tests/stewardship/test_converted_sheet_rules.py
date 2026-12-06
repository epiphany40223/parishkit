"""Each rule for converted Admin pages is drawn once (#2804).

admin-page.html links stewardship-parts.css on every converted page, so a
selector it defined twice would let the later rule silently restyle the
pages the earlier one was written for. That happens when two groups of the
revamp (#2420) each add the same shared partial's rules: whichever merges
second wins everywhere. So each selector is defined in one rule of the
sheet, in each media context.

A group's page sheet (stewardship-*.css, linked after it on that group's
pages only) keeps its own pages' rules. It does not repeat a selector the
shared sheet defines: a copy is dead weight that drifts, and a different
value draws a shared partial differently on one group's pages. The
overrides left from before the shared sheet existed are listed below until
#2804 merges them; the lists only shrink.
"""

import re

import pytest

from .test_converted_pages import CONVERTED_SHEETS
from .test_stewardship_accent import STATIC, read

PARTS = "stewardship-parts.css"
# The selectors a group's page sheet still draws differently from the shared
# sheet (#2804), each as "<media context> <selector>" or just the selector.
# Each group has its own entry, kept apart by comment lines so the groups'
# branches merge without touching each other's lines.
KNOWN_OVERRIDES = {
    # A4: Home (#2757).
    "stewardship-overview.css": {
        ".link-cards",
        ".link-card",
        ".link-card > a:hover",
        ".link-card-label",
        ".link-card-count",
        ".link-card-note",
        ".link-card-off",
        ".link-card-split > a:first-child",
        ".link-card > a.link-card-other",
        ".toggletip-button",
        ".toggletip-button:hover",
        '.toggletip-button[aria-expanded="true"]',
        ".toggletip-bubble",
    },
    # A5: the Reports pages (#2759, #2760).
    "stewardship-reports.css": {
        ".toggletip-button",
        ".toggletip-button:hover",
        '.toggletip-button[aria-expanded="true"]',
        ".toggletip-bubble",
        ".stat-tiles",
        ".stat-value",
        ".stat-value-longest",
        "@media (max-width: 40rem) .stat-value",
        "@media (max-width: 40rem) .stat-value-long",
        "@media (max-width: 40rem) .stat-value-longest",
        "@media (min-width: 40.0625rem) "
        ".stat-tiles:has(> [data-stat]:nth-child(4):last-child)",
        ".stat-value .toggletip",
        "nav.table-nav",
        ".table-nav-controls",
        ".table-nav-controls form",
        ".table-nav label",
        ".page .table-nav label",
        ".table-nav :where(select, input[type=number])",
        ".page .table-nav :is(select, input[type=number])",
        ".table-nav-disabled",
        ".table-nav .btn",
        "th .sort-link",
        "th .sort-link:hover",
        "th .sort-link:focus-visible",
        ".sort-indicator",
        "th:not([aria-sort]) .sort-indicator",
        ".export-actions",
        ".export-status",
        ".export-pane",
        ".data-table :is(th, td)",
        ".data-table.whole-words :is(th, td)",
        ".data-table thead th",
    },
}
# The overrides a group's page sheet draws with a narrower selector of its
# own, which the check above cannot see (#2804): each page selector, mapped
# to the shared selector whose value it beats on the same elements. Kept
# apart per group as above; the lists only shrink.
NARROWER_OVERRIDES = {
    # A5: the Reports pages (#2759, #2760).
    "stewardship-reports.css": {
        ".page .table-nav select[data-page-size]": (
            ".page .table-nav :is(select, input[type=number])"
        ),
        ".export-pane > form > .export-status": ".export-pane > form > p",
    },
    # The review pages (#2756).
    "stewardship-review.css": {
        ":is(.review-work, .leader-step) > * + *": (
            ".page :where(.panel:not(:has(> :is(.panel-header, .panel-body))))"
            " > :where(* + *)"
        ),
    },
}


def _split(text, separator):
    """Split at each separator outside parentheses and brackets."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        depth += (char in "([") - (char in ")]")
        if char == separator and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return [" ".join(part.split()) for part in parts if part.strip()]


def rules(css, context=""):
    """A sheet's rules as (key, declarations) pairs, one per selector.

    The key is the selector, after the media (or other) at-rule preludes it
    sits in; the declarations are a tuple of (property, value) pairs.
    Comments are dropped first.
    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found, position = [], 0
    while (opening := css.find("{", position)) >= 0:
        prelude = " ".join(css[position:opening].split())
        depth, end = 1, opening + 1
        while depth:
            depth += (css[end] == "{") - (css[end] == "}")
            end += 1
        body = css[opening + 1 : end - 1]
        if prelude.startswith("@"):
            found += rules(body, f"{context} {prelude}".strip())
        else:
            declarations = tuple(
                tuple(" ".join(half.split()) for half in item.split(":", 1))
                for item in _split(body, ";")
            )
            for selector in _split(prelude, ","):
                found.append((f"{context} {selector}".strip(), declarations))
        position = end
    return found


def repeated(css):
    """The keys defined in more than one rule of a sheet, however spelt
    (bare), each in its bare form."""
    keys = [bare(key) for key, _ in rules(css)]
    return sorted({key for key in keys if keys.count(key) > 1})


LIST_PSEUDO = re.compile(r":(?:is|not|where|has)\(")


def _sorted_lists(key):
    """``key`` with the selector list of each :is(), :not(), :where() and
    :has() in it sorted, inner lists first: the order of a list never
    changes what it matches."""
    spelt, position = [], 0
    while found := LIST_PSEUDO.search(key, position):
        depth, end = 1, found.end()
        while depth:
            depth += (key[end] == "(") - (key[end] == ")")
            end += 1
        items = _split(key[found.end() : end - 1], ",")
        spelt += [key[position : found.end()]]
        spelt += [", ".join(sorted(_sorted_lists(item) for item in items)), ")"]
        position = end
    return "".join(spelt) + key[position:]


def bare(key):
    """A key as another sheet may spell the same selector: without the page
    column's .page, without a type before a class or attribute
    (nav.table-nav), with :where() read as :is(), and with each :is(),
    :not() and :has() list in one order."""
    key = re.sub(r"(?<![\w-])\.page\s+(?![>+~])", "", key)
    key = re.sub(r"(^|[\s>+~(,])[a-z][a-z0-9]*(?=[.#\[])", r"\1", key)
    return _sorted_lists(key.replace(":where(", ":is("))


def redefined(shared, sheet):
    """A page sheet's keys the shared sheet defines, however spelt (bare):
    key -> whether its declarations are the shared rule's own."""
    shared_rules = {bare(key): declarations for key, declarations in rules(shared)}
    return {
        key: declarations == shared_rules[bare(key)]
        for key, declarations in rules(sheet)
        if bare(key) in shared_rules
    }


def check_shared(css):
    """Fail if a selector is in two rules of the shared sheet."""
    assert repeated(css) == []


def check_page_sheet(shared, sheet, css):
    """Fail if a page sheet copies a shared rule, or redefines a shared
    selector that is not one of its listed overrides."""
    found = redefined(shared, css)
    copies = sorted(key for key, same in found.items() if same)
    unknown = sorted(set(found) - KNOWN_OVERRIDES.get(sheet, set()))
    assert (sheet, copies, unknown) == (sheet, [], [])


SHARED = read(STATIC / PARTS)
# The Family form's sheet is linked by family.html on the Family base, which
# never loads the shared sheet, so its rules cannot collide with it.
NOT_WITH_PARTS = {"stewardship-family-form.css"}
PAGE_SHEETS = sorted(CONVERTED_SHEETS - {PARTS} - NOT_WITH_PARTS)


def test_the_shared_sheet_defines_each_selector_once():
    """No selector of stewardship-parts.css is in two of its rules, in the
    same media context: one rule says how a shared partial looks."""
    check_shared(SHARED)


def test_a_page_sheet_repeats_no_shared_selector():
    """A group's page sheet neither copies a shared rule nor draws a shared
    selector differently, however spelt, except its listed overrides
    (#2804)."""
    for sheet in PAGE_SHEETS:
        check_page_sheet(SHARED, sheet, read(STATIC / sheet))


@pytest.mark.parametrize("sheet", sorted(KNOWN_OVERRIDES))
def test_each_known_override_is_still_one(sheet):
    """The override lists only shrink: an entry whose sheet no longer
    redefines that shared selector is removed from the list."""
    path = STATIC / sheet
    found = redefined(SHARED, read(path)) if path.exists() else {}
    assert sorted(KNOWN_OVERRIDES[sheet] - set(found)) == []


def beaten(shared, sheet, mine, theirs):
    """The properties the page sheet's rule ``mine`` sets to another value
    than the shared rule ``theirs`` (both read bare)."""
    ours = {bare(key): dict(declarations) for key, declarations in rules(shared)}
    page = {bare(key): dict(declarations) for key, declarations in rules(sheet)}
    own, other = page.get(bare(mine), {}), ours.get(bare(theirs), {})
    return sorted(
        name for name in own.keys() & other.keys() if own[name] != other[name]
    )


@pytest.mark.parametrize("sheet", sorted(NARROWER_OVERRIDES))
def test_each_narrower_override_is_still_one(sheet):
    """Each listed narrower override is still in its page sheet and still
    sets a property of its shared rule to another value: an entry that no
    longer does is removed from the list."""
    css = read(STATIC / sheet)
    stale = [
        mine
        for mine, theirs in NARROWER_OVERRIDES[sheet].items()
        if not beaten(SHARED, css, mine, theirs)
    ]
    assert stale == []


def test_the_checks_catch_a_repeat_and_a_redefinition():
    """Mutation check: the reader keeps grouped selectors, media contexts
    and :is() lists apart, a redefinition is found however it is spelt, and
    each test's check fails on what it guards."""
    css = (
        "a, b:is(.x, .y) { color: red; }\n"
        "@media (max-width: 40rem) { a { color: blue; } }\n"
        "b:is(.x, .y) { margin: 0; }\n"
        "nav.bar .page-part { margin: 0; }\n"
    )
    assert repeated(css) == ["b:is(.x, .y)"]
    # A repeat spelt differently is a repeat: a type before the class, the
    # page column, :where() for :is(), a list in another order.
    assert repeated(".bar { margin: 0 } nav.bar { margin: 0 }") == [".bar"]
    assert repeated(".bar { margin: 0 } .page .bar { margin: 0 }") == [".bar"]
    assert repeated(
        "a:not(.x, :is(.y, .z)) { margin: 0 } a:not(:where(.z, .y), .x) { margin: 0 }"
    ) == ["a:not(.x, :is(.y, .z))"]
    assert repeated(".bar { margin: 0 } .page > .bar { margin: 0 }") == []
    # A narrower override counts only while it still beats a shared value.
    assert beaten(css, ".z b { margin: 1px }", ".z b", "b:is(.y, .x)") == ["margin"]
    assert beaten(css, ".z b { margin: 0 }", ".z b", "b:is(.x, .y)") == []
    assert beaten(css, ".z i { margin: 1px }", ".z b", "b:is(.x, .y)") == []
    assert redefined(css, "c { margin: 0 } a { color: red }") == {"a": True}
    assert redefined(css, "a { color: green }") == {"a": False}
    assert redefined(css, ".page .bar .page-part { margin: 0 }") == {
        ".page .bar .page-part": True
    }
    assert redefined(css, "b:where(.x, .y) { margin: 1px }") == {
        "b:where(.x, .y)": False
    }
    # The real sheets pass; with a shared rule repeated, or a page sheet
    # copying a shared rule or drawing one differently, each check fails.
    key, declarations = next(
        (key, declarations)
        for key, declarations in rules(SHARED)
        if not key.startswith("@")
    )
    body = "; ".join(f"{name}: {value}" for name, value in declarations)
    rule = f"{key} {{ {body} }}"
    check_shared(SHARED)
    with pytest.raises(AssertionError):
        check_shared(SHARED + rule)
    with pytest.raises(AssertionError):
        check_page_sheet(SHARED, "stewardship-new.css", rule)
    changed = rule.replace(declarations[0][1], "inherit", 1)
    with pytest.raises(AssertionError):
        check_page_sheet(SHARED, "stewardship-new.css", changed)
    check_page_sheet(SHARED, "stewardship-new.css", ".no-such-part { margin: 0 }")
