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

A copy can hide from that check, so the checks also read each selector as
forms() spells it: without a leading page wrapper (.report-copy .stat-bar
is .stat-bar) and with each :is() and :where() list expanded (parts'
:is(.stage-chip, .status-badge) defines .status-badge). Read so, a page
sheet draws no shared selector, no two page sheets give one selector the
same declaration, and no page rule repeats a component's declarations
under another selector (the disclosure chevron). The copies found when
these checks were added are listed with the step of the #2804 plan that
removes each; those lists only shrink too, apart from an entry kept on
purpose (a reason that starts "keep:"), which may hold only declarations
the shared rule does not.

The "i" button and its note have no rule in the shared sheet: the family's
toggletip.css draws them on every page. So the shared sheet and each page
sheet are held to that sheet too, and may only place the button.
"""

import re

import pytest

from .test_converted_pages import CONVERTED_SHEETS
from .test_stewardship_accent import FAMILY_SHEET, STATIC, read

PARTS = "stewardship-parts.css"
# The selectors a group's page sheet still draws differently from the shared
# sheet (#2804), each as "<media context> <selector>" or just the selector.
# Each group has its own entry, kept apart by comment lines so the groups'
# branches merge without touching each other's lines.
KNOWN_OVERRIDES = {
    # A5: the Reports pages (#2759, #2760).
    "stewardship-reports.css": {
        # The export row's own spacing, which stays (#2804 step 6).
        ".export-actions",
        ".export-status",
        ".export-pane",
    },
}
# The overrides a group's page sheet draws with a narrower selector of its
# own, which the check above cannot see (#2804): each page selector, mapped
# to the shared selector whose value it beats on the same elements. A
# deliberate override behind a page wrapper (.campaign-form
# fieldset.choice-group) goes here too, and the wrapper check below then
# passes it. Kept apart per group as above; the lists only shrink.
NARROWER_OVERRIDES = {
    # A group of boxes on the campaign form takes room above it for its
    # refused outline (#3066 review).
    "stewardship-campaign.css": {
        ".campaign-form fieldset.choice-group": ".page .choice-group",
    },
    # Ministry follow-up's legends head the parts of its form's panel, as
    # wide as their fieldset (#2804: seen once the guard read #followup-form
    # as a wrapper).
    "stewardship-followup.css": {
        ".followup-page #followup-form legend": (
            ".page :where(label:not(.label, :has(> input[type=checkbox],"
            " > input[type=radio])), legend)"
        ),
    },
    # A5m: the Mail pages keep their notices' lines closer than the shared
    # step apart (#2766; the shared rule came with #3100).
    "stewardship-mail.css": {
        ".mail-page .notice-body > * + *": (
            "div.notice-body > :where(:not(.notice-title)) + *"
        ),
    },
    # A5: the Reports pages (#2759, #2760).
    "stewardship-reports.css": {
        ".export-pane > form > .export-status": ".export-pane > form > p",
    },
    # The review pages (#2756).
    "stewardship-review.css": {
        ":is(.review-work, .leader-step) > * + *": (
            ".page :where(.panel > * + :not(.panel-header, .panel-body,"
            " .panel-header ~ *, .panel-body ~ *))"
        ),
        # My review work's cards are Home's (the Administrator, 2026-12-21,
        # #2804), but narrower, to fit their panels, and their count's line
        # is 30px, not 32px, so the page still ends within a 1366 x 768
        # window: the page's own layout, not a second look.
        ".review-work > .link-cards": ".link-cards",
        ".review-work .link-card-count": ".link-card-count",
    },
}
# The narrower overrides held to the properties they may beat: sheet ->
# {page selector: those properties, sorted}. My review work's count keeps
# only its shorter line, so its old smaller size put back fails (#2804).
PINNED_OVERRIDES = {
    "stewardship-review.css": {".review-work .link-card-count": ["line-height"]},
}

# The copies the checks below found when they were added (#2804), which
# they cannot see as redefinitions of one shared selector. The lists only
# shrink: a test fails on an entry that is no longer a copy, so a change
# that fixes one deletes its entry, and a new copy fails the check. Every
# step of #2804's plan is done, so each entry left is a copy kept on
# purpose, for good: its reason starts "keep:" and says why (REASON).
REASON = re.compile(r"keep: \S")
# Compare on day's field row (a day box and its button) and the table
# navigator's form share a plain wrapping flex row's five declarations, not
# one component: neither should follow the other's changes.
CONTROL_ROW = "keep: a plain flex row, the same as the navigator's form by chance"
# Page rules that draw a shared selector only once read as forms(): a member
# of a shared :is() or :where() list, or a shared selector behind a page
# wrapper. Page key -> reason, per sheet.
SHARED_COPIES = {
    "stewardship-setup.css": {
        ".setup-page form .helptext": "keep: Setup's help lines stop at 70ch",
    },
}
# The selectors (as forms()) two or more page sheets define with a
# declaration in common: the same partial drawn by each group. Sheets ->
# {form: reason}. The key is the exact set of sheets, so a step that removes
# the copy from one of three sheets moves its entries to the key naming the
# two left (or deletes them, if one is left). None is left: the last, a
# date or time box's width and a pair's legend on the schedule pages and
# the report editor, are drawn by the shared sheet since the decisions of
# 2026-12-21 (#2804 step 8's questions).
PAGE_SHEET_REPEATS = {}
# Page rules whose declarations are another rule's under another selector
# (see declaration_copies()). Rule key -> reason, per sheet.
DECLARATION_COPIES = {
    "stewardship-reports.css": {
        ".compare-day-row": CONTROL_ROW,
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


def blocks(css, context=""):
    """A sheet's rules as (context, selectors, declarations) triples, one
    per rule as written.

    The context is the media (or other) at-rule preludes the rule sits in;
    the selectors are its comma-separated list; the declarations are a
    tuple of (property, value) pairs. Comments are dropped first.

    A plain reader, enough for these sheets: it knows no strings, so a
    brace or semicolon inside a quoted value (content: "}") or a
    parenthesis inside a quoted attribute value ([title=")"]) misreads the
    rule, and a statement at-rule (@import, @charset), which ends in a
    semicolon rather than a block, joins the next rule's prelude.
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
            found += blocks(body, f"{context} {prelude}".strip())
        else:
            declarations = tuple(
                tuple(" ".join(half.split()) for half in item.split(":", 1))
                for item in _split(body, ";")
            )
            found.append((context, tuple(_split(prelude, ",")), declarations))
        position = end
    return found


def rules(css):
    """A sheet's rules as (key, declarations) pairs, one per selector: the
    key is the selector after its rule's context (see blocks())."""
    return [
        (f"{context} {selector}".strip(), declarations)
        for context, selectors, declarations in blocks(css)
        for selector in selectors
    ]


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


# The Admin pages' wrappers: each *-page class in a template that extends
# admin-page.html, so a group converted later is covered. Only those: the
# Family portal's .fam-page and .public-page are no Admin page wrappers.
TEMPLATES = STATIC.parents[1] / "templates" / "stewardship"
ADMIN_PAGE = re.compile(r"""{%\s*extends\s+['"]stewardship/admin-page\.html['"]""")
ADMIN_PAGE_WRAPPERS = sorted(
    {
        name
        for path in TEMPLATES.glob("*.html")
        if ADMIN_PAGE.search(text := path.read_text(encoding="utf-8"))
        for value in re.findall(r'class="([^"]*)"', text)
        for name in value.split()
        if re.fullmatch(r"[a-z][\w-]*-page", name)
    }
)
# The classes a converted page's sheet scopes its rules under: each group's
# Admin page wrapper, its report copy wrapper, the shared sheet's form field
# groups (.form-fields) and page spacing (.page-stack), and Mail's report
# copies' page body; and a form, however named: a form element, or a class or
# id ending in -form (.campaign-form, .parish-form, #integration-form). A
# rule behind one of them still draws a partial another sheet draws (#2804),
# so forms() reads the selector without it.
PAGE_WRAPPER = re.compile(
    r"^(?:[a-z][a-z0-9]*)?(?:\.(?:"
    + "|".join(map(re.escape, ADMIN_PAGE_WRAPPERS))
    + r"|report-copy|report-editor|[a-z][\w-]*-form|form-fields|page-stack|home|page)"
    r"(?![\w-])|#[a-z][\w-]*-form(?![\w-])|form(?:[.#][\w-]+|\[[^\]]*\])*"
    r"|body:has\([^()]*\))\s+(?![>+~])"
)
# A form's own field groups, the divs Django draws as its direct children
# (#integration-form > div > .label-row): what sits in one is the same
# partial the shared rule draws, so forms() reads it without them too.
FORM_GROUP = re.compile(
    r"^(?:form(?:[.#][\w-]+|\[[^\]]*\])*|(?:[a-z][a-z0-9]*)?[.#][a-z][\w-]*-form"
    r"|\.form-fields)\s*>\s*div\s*>\s*"
)
TOP_LIST = re.compile(r":(?:is|where|not|has)\(")


def _closed(text, start):
    """The index just after the parenthesis that closes the one opened just
    before ``start``."""
    depth, end = 1, start
    while depth:
        depth += (text[end] == "(") - (text[end] == ")")
        end += 1
    return end


def _expanded(selector):
    """The selectors one :is() or :where() list stands for, outside :not()
    and :has(): a:is(.x, .y) b is a.x b and a.y b, and a list nested in a
    member is expanded too. Lists inside those two pseudo-classes say which
    elements to skip or look for, not which to draw, so they are kept."""
    found = TOP_LIST.search(selector)
    while found and found.group().startswith((":not", ":has")):
        found = TOP_LIST.search(selector, _closed(selector, found.end()))
    if not found:
        return [selector]
    end = _closed(selector, found.end())
    head, rest = selector[: found.start()], _expanded(selector[end:])
    items = [
        each
        for item in _split(selector[found.end() : end - 1], ",")
        for each in _expanded(item)
    ]
    return [head + item + tail for item in items for tail in rest]


def forms(selector):
    """Every spelling a selector is compared in (#2804): each member of
    its :is() and :where() lists on its own, without a leading page wrapper
    (PAGE_WRAPPER) or a form's field group (FORM_GROUP), and then bare().
    Two rules whose forms meet draw the same elements' partial, however
    each sheet scoped it."""
    found = set()
    for each in _expanded(selector):
        while (stripped := FORM_GROUP.sub("", PAGE_WRAPPER.sub("", each))) != each:
            each = stripped
        found.add(bare(each))
    return found


def keyed_forms(css):
    """A sheet's rules as (key, forms) pairs, one per selector: the forms
    carry the rule's context in front, as a key does."""
    return [
        (
            f"{context} {selector}".strip(),
            {f"{context} {form}".strip() for form in forms(selector)},
        )
        for context, selectors, _ in blocks(css)
        for selector in selectors
    ]


# The fewest declarations a rule needs before the same set under another
# selector counts as a copy of one component (#2804): below this, two rules
# share a plain flex row or a reset by coincidence.
SAME_DECLARATIONS = 5


def declaration_copies(sheets):
    """The page sheets' rules whose declarations are another rule's, under
    a selector none of whose forms (see forms()) is that rule's: the same
    component written again (the disclosure chevron, #2804).

    ``sheets`` maps each sheet's name to its text, the shared sheet among
    them; the shared sheet's own rules are where a component belongs, so
    only page sheets' rules are reported, each as (sheet, key) where the key
    is its context and its selector list as written.
    """
    found = [
        (name, context, selectors, frozenset(declarations))
        for name, css in sheets.items()
        for context, selectors, declarations in blocks(css)
        if len(set(declarations)) >= SAME_DECLARATIONS
    ]
    spelt = [set().union(*map(forms, selectors)) for _, _, selectors, _ in found]
    return sorted(
        {
            (name, f"{context} {', '.join(selectors)}".strip())
            for index, (name, context, selectors, declarations) in enumerate(found)
            if name != PARTS
            and any(
                other != index
                and found[other][3] == declarations
                and not spelt[other] & spelt[index]
                for other in range(len(found))
            )
        }
    )


def hidden_shared(shared, css):
    """A page sheet's keys that draw a shared selector only once read as
    forms(): a member of a shared :is() or :where() list, or a shared
    selector behind a page wrapper. redefined() reports the rest."""
    plain = {bare(key) for key, _ in rules(shared)}
    spelt = set().union(*(found for _, found in keyed_forms(shared)))
    return sorted(
        key
        for key, found in keyed_forms(css)
        if bare(key) not in plain and found & spelt
    )


def page_repeats(sheets):
    """The forms two or more page sheets define with a declaration (the
    same property and value) in common, as (sheets, form) pairs: ``sheets``
    maps each page sheet's name to its text, and each pair names, in order,
    every sheet that shares a declaration of its form with another.

    Two sheets that give one form only different values draw a page-only
    difference, which is no repeat; a shared value belongs in a shared rule,
    and a page-only look that shares one is better drawn with a class of the
    page's own."""
    where = {}
    for name, css in sheets.items():
        for context, selectors, declarations in blocks(css):
            for form in set().union(*map(forms, selectors)):
                key = f"{context} {form}".strip()
                where.setdefault(key, {}).setdefault(name, set()).update(declarations)
    found = set()
    for form, by_sheet in where.items():
        names = tuple(
            sorted(
                name
                for name, mine in by_sheet.items()
                if any(
                    mine & theirs for other, theirs in by_sheet.items() if other != name
                )
            )
        )
        if names:
            found.add((names, form))
    return found


def listed(allowlist):
    """An allowlist's entries as (outer key, entry) pairs."""
    return {(outer, entry) for outer, entries in allowlist.items() for entry in entries}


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


def check_hidden_shared(shared, sheet, css):
    """Fail if a page sheet draws a shared selector behind a page wrapper
    or as a member of a shared list, other than its listed copies and its
    listed overrides (a deliberate one behind a wrapper is in
    NARROWER_OVERRIDES), or if a copy kept on purpose repeats a shared
    declaration (kept_repeats())."""
    allowed = (
        set(SHARED_COPIES.get(sheet, {}))
        | set(NARROWER_OVERRIDES.get(sheet, {}))
        | KNOWN_OVERRIDES.get(sheet, set())
    )
    unknown = sorted(set(hidden_shared(shared, css)) - allowed)
    assert (sheet, unknown, kept_repeats(shared, sheet, css)) == (sheet, [], [])


def kept_repeats(shared, sheet, css):
    """A page sheet's copies kept on purpose (a SHARED_COPIES reason that
    starts "keep:") that share a declaration, the same property and value,
    with a shared rule whose forms meet theirs. A kept rule holds only what
    differs, so a shared value written back into it is a copy the allowlist
    would otherwise hide (#2804)."""
    kept = {
        key
        for key, reason in SHARED_COPIES.get(sheet, {}).items()
        if reason.startswith("keep:")
    }
    # keyed_forms() and rules() read a sheet in the same order, one entry
    # per selector, so zip pairs each selector's forms with its declarations.
    ours = [
        (found, set(declarations))
        for (_, found), (_, declarations) in zip(
            keyed_forms(shared), rules(shared), strict=True
        )
    ]
    return sorted(
        key
        for (key, found), (_, declarations) in zip(
            keyed_forms(css), rules(css), strict=True
        )
        if key in kept
        and any(found & theirs and set(declarations) & same for theirs, same in ours)
    )


# All that Stewardship's sheets may say of a selector the family's
# toggletip.css defines: sheet -> {key: the properties it may set}. The
# shared sheet places the button, whose look is the family's alone.
TIP_PLACEMENT = {PARTS: {".tip-toggle": {"margin"}}}


def check_toggletip(sheet, css):
    """Fail if a sheet draws a selector of the family's toggletip.css,
    however it is spelt, but for the properties TIP_PLACEMENT allows it."""
    drawn = set(redefined(TOGGLETIP, css)) | set(hidden_shared(TOGGLETIP, css))
    allowed = TIP_PLACEMENT.get(sheet, {})
    unknown = sorted(
        (key, name)
        for key, declarations in rules(css)
        if key in drawn
        for name, _ in declarations
        if name not in allowed.get(key, set())
    )
    assert (sheet, unknown) == (sheet, [])


def check_page_repeats(sheets):
    """Fail if two page sheets give one selector (as forms()) the same
    declaration, other than the listed repeats."""
    assert sorted(page_repeats(sheets) - listed(PAGE_SHEET_REPEATS)) == []


def check_declaration_copies(sheets):
    """Fail if a page rule repeats another rule's declarations under
    another selector, other than the listed copies."""
    found = set(declaration_copies(sheets))
    assert sorted(found - listed(DECLARATION_COPIES)) == []


SHARED = read(STATIC / PARTS)
# The family's "i" button and note, which admin-page.html links before the
# shared sheet.
TOGGLETIP = read(FAMILY_SHEET.parent / "toggletip.css")
# The Family portal's sheets: family-base.html links stewardship-family.css
# and family.html (on that base) the Family form's sheet. That base never
# loads the shared sheet, so their rules cannot collide with it.
NOT_WITH_PARTS = {"stewardship-family.css", "stewardship-family-form.css"}
PAGE_SHEETS = sorted(CONVERTED_SHEETS - {PARTS} - NOT_WITH_PARTS)
PAGE_CSS = {sheet: read(STATIC / sheet) for sheet in PAGE_SHEETS}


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


def _declared(css):
    """A sheet's declarations per bare key, every rule of a key merged in
    order, so a later rule's value of a property wins as in the browser."""
    found = {}
    for key, declarations in rules(css):
        found.setdefault(bare(key), {}).update(declarations)
    return found


def beaten(shared, sheet, mine, theirs):
    """The properties the page sheet's rule ``mine`` sets to another value
    than the shared rule ``theirs`` (both read bare, each rule of a selector
    counted)."""
    own = _declared(sheet).get(bare(mine), {})
    other = _declared(shared).get(bare(theirs), {})
    return sorted(
        name for name in own.keys() & other.keys() if own[name] != other[name]
    )


def check_pinned(sheet, css):
    """Fail if a pinned narrower override (PINNED_OVERRIDES) beats any other
    property of its shared rule than its listed ones."""
    pinned = PINNED_OVERRIDES.get(sheet, {})
    found = {
        mine: beaten(SHARED, css, mine, NARROWER_OVERRIDES[sheet][mine])
        for mine in pinned
    }
    assert (sheet, found) == (sheet, pinned)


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


@pytest.mark.parametrize("sheet", sorted(PINNED_OVERRIDES))
def test_each_pinned_override_beats_only_its_properties(sheet):
    """A pinned narrower override still beats its listed properties of the
    shared rule, and no other (#2804)."""
    check_pinned(sheet, PAGE_CSS[sheet])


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


def test_a_page_sheet_draws_no_shared_selector_behind_a_wrapper():
    """A page sheet draws no shared selector behind its page wrapper, nor a
    member of a shared :is() or :where() list, except its listed copies
    (#2804)."""
    for sheet, css in PAGE_CSS.items():
        check_hidden_shared(SHARED, sheet, css)


def test_only_the_family_draws_the_i_button_and_its_note():
    """Neither the shared sheet nor a page sheet draws the "i" or its note:
    toggletip.css does, on every page, and the shared sheet only places the
    button (#2804)."""
    for sheet, css in {PARTS: SHARED, **PAGE_CSS}.items():
        check_toggletip(sheet, css)
    # The one entry is still needed.
    assert dict(rules(SHARED))[".tip-toggle"] == (("margin", "0"),)


@pytest.mark.parametrize(
    "copy",
    [
        # The looks the sheets had before #2804, whole and in part.
        ".tip-toggle { border: 1px solid var(--border-control) }",
        ".tip-toggle:hover { background: var(--accent-soft) }",
        '.tip-toggle:hover, .tip-toggle[aria-expanded="true"] '
        "{ background: var(--accent); color: var(--accent-on) }",
        '.tip-toggle[aria-expanded="true"] { background: var(--accent-soft) }',
        ".tip-note { z-index: 20 }",
        ".tip-note { position: fixed; z-index: 30; line-height: 1.45 }",
        # The same behind a wrapper or in a list.
        ".page .tip-note { z-index: 3 }",
        ".report-copy .tip-note { z-index: 3 }",
        ":is(.tip-note, .other) { z-index: 3 }",
    ],
)
def test_a_copy_of_the_i_look_put_back_is_caught(copy):
    """Mutation check: each copy fails in the shared sheet and in every
    page sheet."""
    for sheet, css in {PARTS: SHARED, **PAGE_CSS}.items():
        with pytest.raises(AssertionError):
            check_toggletip(sheet, css + copy)


@pytest.mark.parametrize(
    ("sheet", "copy"),
    [
        # The overrides the Administrator's answers of 2026-12-21 removed
        # (#2804 step 7's questions), each as its page sheet drew it.
        ("stewardship-reports.css", ".stat-value { line-height: 2.1rem; }"),
        ("stewardship-reports.css", ".stat-value .toggletip { margin-top: .3rem; }"),
        (
            "stewardship-overview.css",
            ".link-card > a:focus-visible .link-card-label"
            " { text-decoration: underline; }",
        ),
        (
            "stewardship-overview.css",
            ".home .review-work-wizard-text { gap: var(--s1); }",
        ),
        (
            "stewardship-overview.css",
            ".home :is(.review-work-wizard-help, .review-work-wizard-off)"
            " { line-height: inherit; }",
        ),
        (
            "stewardship-reports.css",
            ":where(.chart-table) .data-table.whole-words :is(th, td)"
            " { padding: var(--s2) var(--s4); vertical-align: top;"
            " white-space: nowrap; }",
        ),
        # My review work's smaller count, whole and its size alone: caught
        # by the count's pin (PINNED_OVERRIDES).
        (
            "stewardship-review.css",
            ".review-work .link-card-count"
            " { font-size: var(--text-xl); line-height: inherit; }",
        ),
        (
            "stewardship-review.css",
            ".review-work .link-card-count { font-size: var(--text-xl); }",
        ),
    ],
)
def test_an_answered_override_put_back_is_caught(sheet, copy):
    """Mutation check: each look the Administrator settled (#2804) is drawn
    by the shared sheet alone, so an old page override put back fails a
    check, as a copy, as an unlisted override or past its pin.

    Some old rules were spelt so that no check here sees them, and only
    browser/test_shared_tiles_cards.py reads what they drew: Mail's summary
    size (.mail-page .disclosure:not(.chart-table) > summary), Campaign
    comparison's Data notes size (details.comparison-notes > summary), My
    review work's tinted greyed card (.review-work .link-card-off) and the
    old room above Exact values' table (.chart-table .table-scroll on the
    Reports pages, .mail-page .chart-table .table-scroll on the Mail
    pages)."""

    def check(css):
        check_page_sheet(SHARED, sheet, css)
        check_hidden_shared(SHARED, sheet, css)
        check_pinned(sheet, css)

    css = PAGE_CSS[sheet]
    check(css)
    with pytest.raises(AssertionError):
        check(css + copy)


@pytest.mark.parametrize(
    ("sheet", "copy"),
    [
        # A date or time box's width, as each page sheet set it.
        (
            "stewardship-schedules.css",
            ".schedule-page :is(input[type=date], input[data-time-entry=time])"
            " { max-width: 15rem; }",
        ),
        (
            "stewardship-mail.css",
            ".report-editor :is(input[type=date], input[data-time-entry=time],"
            " input[type=number]) { max-width: 15rem; }",
        ),
        (
            "stewardship-campaign.css",
            ".campaign-form input[type=date] { max-width: 12rem; }",
        ),
        # A pair's legend over its options, and the repeat rule's days.
        (
            "stewardship-schedules.css",
            ".schedule-page fieldset.choice-pair > legend"
            " { float: left; margin: 0 var(--s2) var(--s2) 0; }",
        ),
        (
            "stewardship-mail.css",
            ".report-editor fieldset.choice-pair > legend"
            " { float: left; margin: 0 var(--s2) var(--s1) 0; }",
        ),
        (
            "stewardship-schedules.css",
            ".schedule-page .repeat-days { margin-top: var(--s1); }",
        ),
        # The room under the report editor's pairs.
        (
            "stewardship-mail.css",
            ".report-editor fieldset.choice-pair { margin: 0 0 var(--s1); }",
        ),
    ],
)
def test_a_settled_form_look_put_back_is_caught(sheet, copy):
    """Mutation check: each form look settled on 2026-12-21 (#2804 step 8's
    questions) is drawn by the shared sheet alone, so an old page rule put
    back fails, as a copy behind its page wrapper.

    The shared sheet's own old looks put back (its flex row of own-width
    segments, an 8 px legend room) fail the shared sheet's check below
    (SETTLED_FORM_LOOKS). Two old page rules were spelt so that no check
    here sees them, and only the browser checks in
    browser/test_form_fields_look.py read what they drew: Campaign's legend
    rule as it reached the Registered pair (.campaign-form fieldset >
    legend, 8 px over its options), and the report editor's pair rule that
    outweighed Start from's equal columns (.report-editor
    fieldset.choice-pair > .choice-pair-options, a flex row). Two more were
    the shared values written again, so putting one back would change
    nothing any check could see: the Move dialog's date width
    (.schedule-page .calendar-move-dialog input[type=date]) and Start
    from's centring (.report-start .choice-pair-options > label, centred
    as the shared segment's label now is)."""
    css = PAGE_CSS[sheet]
    check_page_sheet(SHARED, sheet, css)
    check_hidden_shared(SHARED, sheet, css)
    with pytest.raises(AssertionError):
        check_hidden_shared(SHARED, sheet, css + copy)


DATE_BOXES = (
    ":is(.form-fields, .report-email-form)"
    " :is(input[type=date], input[data-time-entry=time])"
)
# The form looks settled on 2026-12-21 (#2804 step 8's questions), as the
# shared sheet draws them: key -> the declarations each must hold.
SETTLED_FORM_LOOKS = {
    # Never wider than what holds it, even in a grid (the family's .field).
    DATE_BOXES: {"min-width": "0", "max-width": "15rem"},
    "fieldset.choice-pair > legend": {
        "float": "left",
        "margin": "0 var(--s2) var(--s1) 0",
    },
    "fieldset.choice-pair": {"margin": "0 0 var(--s4)"},
    "fieldset.choice-pair:has(+ .help)": {"margin-bottom": "var(--s1)"},
    # A choice of four or more keeps its own widths, wrapping as a row.
    ".choice-pair-options:has(> label:nth-of-type(4))": {
        "display": "flex",
        "flex-wrap": "wrap",
    },
    # Each segment's words centred, Start from's three too.
    ".page .choice-pair-options > label": {
        "justify-content": "center",
        "text-align": "center",
    },
    ".choice-pair-options": {
        "display": "grid",
        "grid-auto-columns": "1fr",
        "grid-auto-flow": "column",
        "width": "fit-content",
    },
    "@container choice-pair (width < 14em) .choice-pair-options": {
        "grid-auto-flow": "row"
    },
}


def settled_form_look_problems(css):
    """Each SETTLED_FORM_LOOKS declaration the shared sheet ``css`` does not
    hold, as (key, property, its value there)."""
    found = {key: dict(declarations) for key, declarations in rules(css)}
    return [
        (key, name, found.get(key, {}).get(name))
        for key, wanted in SETTLED_FORM_LOOKS.items()
        for name, value in wanted.items()
        if found.get(key, {}).get(name) != value
    ]


def test_the_shared_sheet_draws_the_settled_form_looks():
    """A date or time box is 15rem at most on every form page, and never
    wider than what holds it, a pair's legend 4 px over its options and a
    field group's room under the pair, and its segments share the row
    equally, stacking where the row is too narrow (decided 2026-12-21,
    #2804). Mutation check: each old look put back in the shared sheet is
    named."""
    assert settled_form_look_problems(SHARED) == []
    for old, new in (
        ("display: grid; grid-auto-columns: 1fr;", "display: flex;"),
        ("var(--s2) var(--s1) 0; }", "var(--s2) var(--s2) 0; }"),
        ("min-width: 0; max-width: 15rem; }", "min-width: 0; max-width: 12rem; }"),
        ("{ min-width: 0; max-width: 15rem; }", "{ max-width: 15rem; }"),
        ("(width < 14em)", "(width < 1em)"),
        (":has(+ .help) { margin-bottom: var(--s1); }", ":has(+ .help) { }"),
        ("(4)) { display: flex; flex-wrap: wrap; }", "(4)) { display: flex; }"),
        ("font-weight: 500; text-align: center;", "font-weight: 500;"),
    ):
        assert SHARED.count(old) == 1, old
        assert settled_form_look_problems(SHARED.replace(old, new)) != [], old


def test_no_two_page_sheets_draw_one_selector():
    """No two page sheets give one selector, read without page wrappers
    and with lists expanded, the same declaration, except the listed
    repeats (#2804): a partial two groups draw belongs in the shared
    sheet."""
    check_page_repeats(PAGE_CSS)


def test_no_page_rule_repeats_a_components_declarations():
    """No page rule repeats another rule's declarations (at least
    SAME_DECLARATIONS of them) under another selector, except the listed
    copies (#2804): one component is written once."""
    check_declaration_copies({PARTS: SHARED, **PAGE_CSS})


def test_each_listed_copy_is_still_one():
    """The copy lists only shrink: an entry that is no longer a copy (a
    change fixed it) is removed from its list."""
    stale = [
        (sheet, key)
        for sheet, key in listed(SHARED_COPIES)
        if key not in hidden_shared(SHARED, PAGE_CSS.get(sheet, ""))
    ]
    stale += sorted(listed(PAGE_SHEET_REPEATS) - page_repeats(PAGE_CSS))
    found = set(declaration_copies({PARTS: SHARED, **PAGE_CSS}))
    stale += sorted(listed(DECLARATION_COPIES) - found)
    assert stale == []
    # Every reason says why its copy is kept ("keep: ..."), since no step
    # of #2804's plan is left to delete it.
    reasons = [
        reason
        for allowlist in (SHARED_COPIES, PAGE_SHEET_REPEATS, DECLARATION_COPIES)
        for entries in allowlist.values()
        for reason in entries.values()
    ]
    assert [r for r in reasons if not REASON.match(r)] == []


def test_the_tightened_checks_catch_each_kind_of_copy(monkeypatch):
    """Mutation check (#2804): forms() reads a selector without its page
    wrapper and with its :is() and :where() lists expanded, and each new
    check fails on the kind of copy it guards, added to the real sheets."""
    assert _expanded("a:is(.x, .y) > b:where(.z, .w)") == [
        "a.x > b.z",
        "a.x > b.w",
        "a.y > b.z",
        "a.y > b.w",
    ]
    assert _expanded(":is(.x, :where(.y, .z)) b") == [".x b", ".y b", ".z b"]
    # :not() and :has() lists say which elements to skip or look for.
    assert _expanded("a:not(.x, .y):has(> b, > c)") == ["a:not(.x, .y):has(> b, > c)"]
    assert forms(".content-page .content-form .helptext") == {".helptext"}
    # A form wrapper however named: the element, a -form class or id, and
    # the shared .form-fields (the copies #2804 step 5b found hiding).
    for wrapped in (
        ".setup-page form .helptext",
        ".parish-form .helptext",
        "#integration-form .helptext",
        "form.panel .helptext",
        ".form-fields .helptext",
    ):
        assert forms(wrapped) == {".helptext"}
    # A form's own children, and a class or id that only contains -form,
    # keep their selector.
    assert forms("#integration-form > div") == {"#integration-form > div"}
    assert forms("form > .x") == {"form > .x"}
    # What sits in a form's own field group is read without both.
    assert forms("#integration-form > div > .label-row") == {".label-row"}
    assert forms(".setup-page form > div > .errorlist") == {".errorlist"}
    assert forms(".page-form > div:has(> .x) > .y") == {
        ".page-form > div:has(> .x) > .y"
    }
    assert forms(".form-x .helptext") == {".form-x .helptext"}
    assert forms("#a-formula .x") == {"#a-formula .x"}
    # The Admin pages' wrappers come from their templates; the Family
    # portal's page classes are no Admin page wrappers.
    assert {"mail-page", "schedule-page"} <= set(ADMIN_PAGE_WRAPPERS)
    assert {"fam-page", "public-page"}.isdisjoint(ADMIN_PAGE_WRAPPERS)
    for wrapper in ADMIN_PAGE_WRAPPERS:
        assert forms(f"main.{wrapper} .helptext") == {".helptext"}
    assert forms(".public-page .help") == {".public-page .help"}
    assert forms(".fam-page .brand") == {".fam-page .brand"}
    assert forms("body:has(.report-copy) #vg-tooltip-element") == {
        "#vg-tooltip-element"
    }
    assert forms(":is(details.y, details.x) > summary") == {
        ".y > summary",
        ".x > summary",
    }
    # A wrapper's own children, and a class that only ends in -page, keep
    # their selector.
    assert forms(".options-page > p") == {".options-page > p"}
    assert forms("details.note-page summary") == {".note-page summary"}
    assert keyed_forms("@media (max-width: 40rem) { .mail-page .a { margin: 0 } }") == [
        ("@media (max-width: 40rem) .mail-page .a", {"@media (max-width: 40rem) .a"})
    ]
    # 1. A member of a shared :is() list, redefined in a page sheet.
    member = next(
        (key, forms(key))
        for key, _ in rules(SHARED)
        if not key.startswith("@") and ":is(" in key and len(forms(key)) > 1
    )
    one = sorted(member[1])[0]
    check_hidden_shared(SHARED, "stewardship-new.css", ".no-such-part { margin: 0 }")
    with pytest.raises(AssertionError):
        check_hidden_shared(SHARED, "stewardship-new.css", f"{one} {{ margin: 1px }}")
    # 2. A shared selector behind a page wrapper.
    plain = next(key for key, _ in rules(SHARED) if re.fullmatch(r"\.[\w-]+", key))
    wrapped = f".mail-page {plain}"
    with pytest.raises(AssertionError):
        check_hidden_shared(
            SHARED, "stewardship-new.css", f"{wrapped} {{ margin: 1px }}"
        )
    # A deliberate override behind a wrapper, listed as a narrower or known
    # override, passes; so does a copy listed with a "keep:" reason.
    for allowlist, entry in (
        (NARROWER_OVERRIDES, {wrapped: plain}),
        (KNOWN_OVERRIDES, {wrapped}),
        (SHARED_COPIES, {wrapped: "keep: a page-only look"}),
    ):
        with monkeypatch.context() as patched:
            patched.setitem(allowlist, "stewardship-new.css", entry)
            check_hidden_shared(
                SHARED, "stewardship-new.css", f"{wrapped} {{ margin: 1px }}"
            )
    # A kept copy holds only what differs: a shared declaration written
    # back into it fails, as Setup's 70ch help line would with the shared
    # muted colour added.
    name, value = next(d for key, d in rules(SHARED) if key == plain)[0]
    with monkeypatch.context() as patched:
        patched.setitem(
            SHARED_COPIES, "stewardship-new.css", {wrapped: "keep: a page-only look"}
        )
        with pytest.raises(AssertionError):
            check_hidden_shared(
                SHARED,
                "stewardship-new.css",
                f"{wrapped} {{ margin: 1px; {name}: {value} }}",
            )
    setup = PAGE_CSS["stewardship-setup.css"]
    assert kept_repeats(SHARED, "stewardship-setup.css", setup) == []
    assert kept_repeats(
        SHARED,
        "stewardship-setup.css",
        setup + ".setup-page form .helptext { color: var(--text-muted) }",
    ) == [".setup-page form .helptext"]
    assert [bool(REASON.match(r)) for r in ("keep: x", "step 2: x", "keep:")] == [
        True,
        False,
        False,
    ]
    # 3. Two page sheets defining one selector, however each wraps it.
    check_page_repeats(PAGE_CSS)
    mine, declarations = next(
        (key, declarations)
        for key, declarations in rules(PAGE_CSS["stewardship-review.css"])
        if not key.startswith("@")
        and not any(
            form in {form for _, form in page_repeats(PAGE_CSS)} for form in forms(key)
        )
    )
    body = "; ".join(f"{name}: {value}" for name, value in declarations)
    with pytest.raises(AssertionError):
        check_page_repeats(
            {
                **PAGE_CSS,
                "stewardship-new.css": f".schedule-page {mine} {{ {body} }}",
            }
        )
    # Only a declaration in common makes a repeat: one form given only
    # different values in two sheets is a page-only difference.
    pair = {"a.css": ".mail-page .x { margin: 0 }", "b.css": ".page .x { margin: 1px }"}
    assert page_repeats(pair) == set()
    pair = {name: css.replace("}", "; color: red }") for name, css in pair.items()}
    assert page_repeats(pair) == {(("a.css", "b.css"), ".x")}
    # 4. A component's declarations again under another selector, only at
    # SAME_DECLARATIONS or more of them.
    every = {PARTS: SHARED, **PAGE_CSS}
    check_declaration_copies(every)
    context, selectors, declarations = next(
        block
        for block in blocks(SHARED)
        if not block[0] and len(set(block[2])) >= SAME_DECLARATIONS
    )
    body = "; ".join(f"{name}: {value}" for name, value in declarations)
    with pytest.raises(AssertionError):
        check_declaration_copies({**every, "stewardship-new.css": f".new {{ {body} }}"})
    few = "; ".join(f"{n}: {v}" for n, v in declarations[: SAME_DECLARATIONS - 1])
    assert (
        declaration_copies({"a.css": f".a {{ {few} }}", "b.css": f".b {{ {few} }}"})
        == []
    )
    assert declaration_copies(
        {"a.css": f".a {{ {body} }}", "b.css": f".b {{ {body} }}"}
    ) == [
        ("a.css", ".a"),
        ("b.css", ".b"),
    ]
    # One rule's own selectors, and the same selector in two sheets (the
    # checks above report that), are not declaration copies.
    assert declaration_copies({"a.css": f".a, .b {{ {body} }}"}) == []
    assert (
        declaration_copies(
            {"a.css": f".mail-page .a {{ {body} }}", "b.css": f".page .a {{ {body} }}"}
        )
        == []
    )


# Shared components written with fewer than SAME_DECLARATIONS declarations,
# which declaration_copies() cannot tell from a chance match, so each is
# named: the shared sheet's rule for each key, and no page rule with the
# same declarations (#2804 step 5). The settings form's footer row
# (.form-footer) was written once per Campaign setup page sheet until then.
# Its rule for the footer's lines (max-width: none; margin: 0) is left out:
# other footers' help lines take the same two declarations by chance.
SMALL_COMPONENTS = (".form-footer", ".form-footer > p:first-child")


def small_component_copies(shared, sheets):
    """The page sheets' rules whose declarations are exactly those of a
    SMALL_COMPONENTS rule of the shared sheet, as (sheet, key) pairs."""
    wanted = {
        frozenset(declarations)
        for key, declarations in rules(shared)
        if key in SMALL_COMPONENTS
    }
    return sorted(
        (sheet, key)
        for sheet, css in sheets.items()
        for key, declarations in rules(css)
        if frozenset(declarations) in wanted
    )


def test_no_page_rule_repeats_a_small_shared_component():
    """The shared sheet draws the settings form's footer row, and no page
    sheet writes its declarations again under another selector (#2804)."""
    assert sorted({key for key, _ in rules(SHARED)} & set(SMALL_COMPONENTS)) == sorted(
        SMALL_COMPONENTS
    )
    assert small_component_copies(SHARED, PAGE_CSS) == []
    # Mutation check: the old page copy is found, a rule sharing only some
    # of the declarations is not.
    footer = dict(rules(SHARED))[".form-footer"]
    body = "; ".join(f"{name}: {value}" for name, value in footer)
    found = small_component_copies(SHARED, {"a.css": f".campaign-save {{ {body} }}"})
    assert found == [("a.css", ".campaign-save")]
    assert small_component_copies(SHARED, {"a.css": ".x { text-align: end }"}) == []


def chevrons(sheets):
    """The page sheets' rules that draw a disclosure's chevron, as (sheet,
    key) pairs: one that hides the browser's own marker, or that turns a
    ::before or ::after by 45 degrees either way. Both are only ever the
    chevron's, so a copy is found in part. (A marker drawn another way, as
    a character or an image, is not found.)"""
    return sorted(
        (sheet, key)
        for sheet, css in sheets.items()
        for key, declarations in rules(css)
        if key.endswith("::-webkit-details-marker")
        or key.endswith(("::before", "::after"))
        and any(
            "45deg" in dict(declarations).get(name, "")
            for name in ("transform", "rotate")
        )
    )


def test_only_the_shared_sheet_draws_a_disclosures_chevron():
    """A page's disclosure has the class "disclosure", whose chevron the
    shared sheet draws; seven page rules each drew it again (#2804 step 7)."""
    assert chevrons(PAGE_CSS) == []
    assert len(chevrons({PARTS: SHARED})) == 5
    # Mutation check: any one of the old copy's three rules put back, or one
    # drawn after the words with the property of its own.
    for copy in (
        "details.by-ministry > summary::-webkit-details-marker { display: none }",
        ".x > summary::before { width: .4rem; transform: rotate(-45deg) }",
        ".x[open] > summary::before { transform: rotate(45deg) }",
        ".x > summary::after { rotate: -45deg }",
    ):
        assert len(chevrons({**PAGE_CSS, "stewardship-new.css": copy})) == 1
    # The help tips' own turned arrows and a rule for the words are none.
    assert chevrons({"a.css": ".x > summary { font-size: inherit }"}) == []


# The disclosures drawn by a sheet of their own, by their class, each with
# why it keeps that look (a reason that starts "keep:"): class -> reason.
OWN_DISCLOSURES = {
    # The content editor's two folds (Plain-text version, HTML source),
    # whose rows hold the family's chevron icon and each copy's state
    # (content-editor-v1.css), approved with the editor (#3268), keep that
    # row: they fold a field of a form, not a passage of text (decided
    # 2026-12-21 under the Administrator's rule that a minor look follows
    # the recommendation, #2804 step 8's first question).
    "editor-fold": "keep: the editor's folds fold a field of a form",
}


def unmarked_disclosures(sources):
    """The <details> tags without the class "disclosure", as (file, tag)
    pairs, but for OWN_DISCLOSURES: ``sources`` maps each file to its text.
    Such a disclosure shows the browser's own triangle."""
    return sorted(
        (name, tag)
        for name, text in sources.items()
        for tag in re.findall(r"<details\b[^>]*>", text)
        if not {"disclosure", *OWN_DISCLOSURES}
        & set(" ".join(re.findall(r'class="([^"]*)"', tag)).split())
    )


def test_every_admin_disclosure_has_the_shared_look():
    """Each <details> an Admin template or template tag draws has the class
    "disclosure", so the shared sheet draws its summary and its chevron
    (#2804): seven still showed the browser's own triangle. (The Family
    form's disclosures are built by its script.)"""
    tags = TEMPLATES.parents[1] / "templatetags" / "stewardship.py"
    paths = [*TEMPLATES.rglob("*.html"), tags]
    sources = {path.name: path.read_text(encoding="utf-8") for path in paths}
    assert sum(text.count("<details") for text in sources.values()) > 20
    assert unmarked_disclosures(sources) == []
    # Each kept look says why, and is still drawn: no stale exception.
    assert [r for r in OWN_DISCLOSURES.values() if not r.startswith("keep: ")] == []
    drawn = " ".join(sources.values())
    assert [name for name in OWN_DISCLOSURES if name not in drawn] == []
    # Mutation check: the old tags, with no class or only a page's own; a
    # kept fold passes.
    old = ("<details>", '<details class="panel">', '<details class="share-words">')
    for tag in old:
        assert unmarked_disclosures({"a.html": tag}) == [("a.html", tag)]
    assert unmarked_disclosures({"a.html": '<details class="editor-fold">'}) == []


def _is_fieldset(selector):
    """Whether a selector's subject (its last compound, read with its :is()
    and :where() lists expanded) is a fieldset."""
    for each in _expanded(selector):
        while (flat := re.sub(r"\([^()]*\)", "", each)) != each:
            each = flat
        if re.match(r"fieldset(?![\w-])", re.split(r"\s*[>+~]\s*|\s+", each)[-1]):
            return True
    return False


def plain_fieldset(family):
    """The family layer's own fieldset declarations (parishkit.css), but
    its margin: what every fieldset on an Admin page already has."""
    found = [
        dict(declarations)
        for context, selectors, declarations in blocks(family)
        if not context and selectors == ("fieldset",)
    ]
    assert len(found) == 1
    return {name: value for name, value in found[0].items() if name != "margin"}


def _plain_value(name, value):
    """A declaration's value in one spelling: no !important, and a zero
    length or a border of none written as 0."""
    value = re.sub(r"\s*!important\s*$", "", value.strip().lower())
    if re.fullmatch(r"0(?:px|rem|em)?", value) or (
        name == "border" and value == "none"
    ):
        return "0"
    return value


def fieldset_resets(plain, sheets):
    """The page sheets' fieldset rules that repeat the family's plain
    fieldset: a rule setting at least two of its declarations to the
    family's value, as (sheet, key, property) for each. One such value
    alone is usually an override (`.schedule-page fieldset.panel { padding:
    0 }` undoes the panel's padding), so it is allowed. Only rules naming
    `fieldset` are checked; a class that reaches a fieldset without the tag
    is not (good enough)."""
    wanted = {name: _plain_value(name, value) for name, value in plain.items()}
    found = []
    for sheet, css in sheets.items():
        for context, selectors, declarations in blocks(css):
            if not any(map(_is_fieldset, selectors)):
                continue
            same = sorted(
                {
                    name
                    for name, value in declarations
                    if name in wanted and _plain_value(name, value) == wanted[name]
                }
            )
            if len(same) >= 2:
                key = f"{context} {', '.join(selectors)}".strip()
                found.extend((sheet, key, name) for name in same)
    return sorted(found)


def test_no_page_sheet_repeats_the_familys_plain_fieldset():
    """A fieldset on an Admin page is plain already (no padding, border or
    least width, parishkit.css), so a page sheet's rule for one sets only
    what differs, such as its margin (#2804 step 5): five sheets each wrote
    the whole reset again. A rule repeating two or more of the family's
    values is the copy; one value alone is an override and is allowed."""
    plain = plain_fieldset(read(FAMILY_SHEET))
    assert {"padding", "border", "min-width"} <= set(plain)
    assert fieldset_resets(plain, PAGE_CSS) == []
    # Mutation check: a copy is found however the fieldset is reached and
    # however its values are spelt; one value, a value of the page's own, or
    # a rule for a fieldset's child, is not.
    sheets = {
        "a.css": ".x fieldset.y { margin: 0; padding: 0; border: 0 }"
        " :is(.z, fieldset.w) { border: none !important; min-width: 0px }"
        " .x fieldset { padding: 0 var(--s4); border: 0 }"
        " .x fieldset > legend { padding: 0; border: 0 }"
        " .x fieldset:not(.v) { min-width: 0 }"
        " .schedule-page fieldset.panel { padding: 0 }"
    }
    assert fieldset_resets(plain, sheets) == [
        ("a.css", ".x fieldset.y", "border"),
        ("a.css", ".x fieldset.y", "padding"),
        ("a.css", ":is(.z, fieldset.w)", "border"),
        ("a.css", ":is(.z, fieldset.w)", "min-width"),
    ]


# The refused marks stewardship-parts.css draws (#2944), each a key as
# rules() spells it: the plain, focused and forced-colours rule of a bare
# control and of the HTML content editor's pane, the money field's "$",
# a binary choice's options and the refused groups of boxes (#3048): the
# schedule entry's series scope, which has its own edge, and the outlined
# groups with none (the repeat rule's days and the require-one groups, the
# latter only where they do not hold the days, so they are marked once, and
# Create the campaign's Basic Families choice, #3065).
BARE = (
    ".page :where(input:not([type=checkbox], [type=radio]), select, textarea)"
    '[aria-invalid="true"]'
)
MONEY = 'body .money-input:has(> input[aria-invalid="true"]) > .money-prefix'
PAIR = 'fieldset.choice-pair:has(input[aria-invalid="true"]) > .choice-pair-options'
PANE = '.panel.content-editor[aria-invalid="true"]'
SERIES = 'fieldset.schedule-series:has(input[type=radio][aria-invalid="true"])'
OUTLINED = (
    ':is(.repeat-days:has(> label > input[aria-invalid="true"]),'
    " [data-require-one]:not(:has(.repeat-days))"
    ':has(input[type=checkbox][aria-invalid="true"]),'
    " fieldset.editor-mode-panel:has(> .choice-with-help"
    ' > input[type=radio][aria-invalid="true"]))'
)
FORCED = "@media (forced-colors: active)"
DOUBLED = "inset 0 0 0 1px var(--danger)"
CANVAS_OUTLINE = {"outline": "1px solid CanvasText", "outline-offset": "-2px"}
REFUSED_MARKS = {
    BARE: {"border-color": "var(--danger)", "box-shadow": DOUBLED},
    f"{BARE}:focus-visible": {"outline-offset": "2px"},
    f"{FORCED} {BARE}:not(:focus-visible)": CANVAS_OUTLINE,
    MONEY: {
        "border-color": "var(--danger)",
        "box-shadow": "inset 0 1px 0 var(--danger), inset 0 -1px 0 var(--danger),"
        " inset 1px 0 0 var(--danger)",
    },
    PAIR: {"border-color": "var(--danger)", "box-shadow": DOUBLED},
    f"{FORCED} {PAIR}": CANVAS_OUTLINE,
    PANE: {"border-color": "var(--danger)", "box-shadow": DOUBLED},
    f"{PANE}:focus-visible": {"outline-offset": "2px"},
    f"{FORCED} {PANE}:not(:focus-visible)": CANVAS_OUTLINE,
    SERIES: {"border-color": "var(--danger)", "box-shadow": DOUBLED},
    f"{FORCED} {SERIES}": CANVAS_OUTLINE,
    OUTLINED: {
        "outline": "2px solid var(--danger)",
        # 1 px outside a box's focus ring (2 px wide, 2 px out).
        "outline-offset": "calc(var(--s1) + 1px)",
        "border-radius": "var(--radius-sm)",
    },
}
# What a refused mark must never set: each changes a control's size, so a
# refusal coming or going would move what follows (UI-R-011).
SIZE_PROPERTY = re.compile(
    r"border(-(top|right|bottom|left|block|inline)(-(start|end))?)?(-width)?"
    r"|padding.*|margin.*|(min-|max-)?(width|height)|(block|inline)-size"
)


def refused_mark_problems(css):
    """Name each way the shared sheet's refused marks fall short: a mark
    missing or set otherwise (never colour alone, UI-A-006), or one that
    changes a control's size (UI-R-011)."""
    found = {key: dict(declarations) for key, declarations in rules(css)}
    problems = []
    for key, wanted in REFUSED_MARKS.items():
        have = found.get(key, {})
        problems += [
            f"{key}: {name} is {have.get(name)!r}"
            for name, value in wanted.items()
            if have.get(name) != value
        ]
        problems += [
            f"{key}: sets {name}" for name in have if SIZE_PROPERTY.fullmatch(name)
        ]
    return problems


def test_the_shared_sheet_marks_a_refused_field_without_colour_alone():
    """UI-A-006, UI-R-022: a refused bare control, content editor pane,
    money field "$", binary choice and series scope each double their error
    edge, and in forced colours (which drop shadows and repaint borders) the
    control, the pane, the choice and the scope show an outline inside the
    border; a focused control's or pane's ring stands outside its edge. A
    refused group of boxes with no edge (the repeat rule's days, a
    require-one group) is outlined, which forced colours keep. UI-R-011:
    none of it changes a size (#2944, #3048)."""
    assert refused_mark_problems(SHARED) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            f" box-shadow: {DOUBLED}; }}\n.page :where(input:not",
            " }\n.page :where(input:not",
            f"{BARE}: box-shadow is None",
        ),
        (
            "outline: 1px solid CanvasText; outline-offset: -2px; }\n}\n.page",
            "outline-offset: -2px; }\n}\n.page",
            f"{FORCED} {BARE}:not(:focus-visible): outline is None",
        ),
        (
            "inset 1px 0 0 var(--danger); }",
            "inset 1px 0 0 var(--danger); padding-inline: 0; }",
            f"{MONEY}: sets padding-inline",
        ),
        (
            "body .money-input:has(> input[aria-invalid",
            ".money-input:has(> input[aria-invalid",
            f"{MONEY}: border-color is None",
        ),
        (
            f"options {{ border-color: var(--danger); box-shadow: {DOUBLED}",
            "options { border-color: var(--danger); border-width: 2px",
            f"{PAIR}: sets border-width",
        ),
        (
            f'invalid="true"] {{ border-color: var(--danger); box-shadow: {DOUBLED}; }}'
            '\n.panel.content-editor[aria-invalid="true"]:focus',
            'invalid="true"] { border-color: var(--danger); }'
            '\n.panel.content-editor[aria-invalid="true"]:focus',
            f"{PANE}: box-shadow is None",
        ),
        (
            '.panel.content-editor[aria-invalid="true"]:focus-visible '
            "{ outline-offset: 2px; }",
            '.panel.content-editor[aria-invalid="true"]:focus-visible { }',
            f"{PANE}:focus-visible: outline-offset is None",
        ),
        (
            '.panel.content-editor[aria-invalid="true"]:not(:focus-visible) '
            "{ outline: 1px solid CanvasText;",
            '.panel.content-editor[aria-invalid="true"]:not(:focus-visible) {',
            f"{FORCED} {PANE}:not(:focus-visible): outline is None",
        ),
        (
            f"{SERIES} {{ border-color: var(--danger); box-shadow: {DOUBLED}; }}",
            f"{SERIES} {{ border-color: var(--danger); }}",
            f"{SERIES}: box-shadow is None",
        ),
        (
            f"  {SERIES} {{ outline: 1px solid CanvasText; outline-offset: -2px; }}",
            f"  {SERIES} {{ outline-offset: -2px; }}",
            f"{FORCED} {SERIES}: outline is None",
        ),
        (
            "[data-require-one]:not(:has(.repeat-days)):has(",
            "[data-require-one]:has(",
            f"{OUTLINED}: outline is None",
        ),
        (
            "outline-offset: calc(var(--s1) + 1px); border-radius: var(--radius-sm); }",
            "outline-offset: calc(var(--s1) + 1px); border-radius: var(--radius-sm);"
            " padding: 2px; }",
            f"{OUTLINED}: sets padding",
        ),
        (
            "outline-offset: calc(var(--s1) + 1px); border-radius: var(--radius-sm); }",
            "outline-offset: var(--s1); border-radius: var(--radius-sm); }",
            f"{OUTLINED}: outline-offset is 'var(--s1)'",
        ),
        (
            ", fieldset.editor-mode-panel:has(> .choice-with-help > input[type=radio]"
            '[aria-invalid="true"]))',
            ")",
            f"{OUTLINED}: outline is None",
        ),
    ],
)
def test_a_missing_refused_mark_is_caught(old, new, problem):
    """Mutation check: a dropped shadow or forced-colours outline, a "$"
    rule that no longer wins over its hover and focus colours, a group outline
    that would also mark a group holding the days, or a mark that changes
    a size, is named."""
    assert SHARED.count(old) == 1
    assert problem in refused_mark_problems(SHARED.replace(old, new))


def refusing_page_rules(sheets):
    """The page sheets' rules that draw a refused field (#2944), as (sheet,
    key) pairs: the shared sheet's marks are the only ones."""
    return sorted(
        (sheet, key)
        for sheet, css in sheets.items()
        for key, _ in rules(css)
        if "aria-invalid" in key
    )


def test_no_page_sheet_marks_a_refused_field():
    """A refused field is marked by stewardship-parts.css alone (and the
    family layer's parishkit.css): a page sheet's copy, however spelt,
    drifts from it (#2944, #2804)."""
    assert refusing_page_rules(PAGE_CSS) == []
    copy = ".money-input:has(> input[aria-invalid=true]) > .money-prefix"
    found = refusing_page_rules({"stewardship-new.css": f"{copy} {{ color: red }}"})
    assert found == [("stewardship-new.css", copy)]
