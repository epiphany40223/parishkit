"""The shared toggletip (#2610, UI-R-005), checked as text: its script, its
stylesheet and its markup contract. Its behaviour is checked in the browser
(tests/shared_ui, which both products' browser jobs run). That Sync does not
load it is pinned in tests/sync/test_static.py.
"""

import re
from pathlib import Path

import pytest
from shared_ui.toggletip import HERE, contract_problems

import parishkit.stewardship as stewardship
import parishkit.ui as ui

STATIC = Path(ui.__file__).parent / "static" / "parishkit"
SCRIPT = (STATIC / "toggletip.js").read_text(encoding="utf-8")
SHEET = (STATIC / "toggletip.css").read_text(encoding="utf-8")
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")
PAGE = (HERE / "toggletip.html").read_text(encoding="utf-8")
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/ui-conventions/spec.md"

# Ways a script could write markup or run text (UI-R-005, UI-S-001).
MARKUP_SINKS = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|setHTML|"
    r"createContextualFragment|DOMParser|\beval\b|\bFunction\s*\("
)
HOVER_EVENTS = re.compile(r"""["'](?:mouse|pointer)(?:over|enter|move)["']""")
# Ways to act later, which a focus must never wait for.
LATER = re.compile(
    r"setTimeout|setInterval|requestAnimationFrame|requestIdleCallback|"
    r"queueMicrotask|\.then\(|\bawait\b"
)
# Ways to make something live or describe it, in markup or as a property.
SPOKEN = re.compile(r"aria-live|ariaLive|\brole\b|aria-describedby|ariaDescribedBy")
# The properties that draw a colour, and the parts of their values allowed:
# family tokens, no colour, and the rest of a border.
PAINTS = re.compile(
    r"(?:background|border|outline|text-decoration|column-rule|caret|accent|fill"
    r"|stroke|box-shadow|text-shadow|filter|color)\b(?!-(?:radius|width|style|offset))"
    r"|[\w-]*color"
)
PAINT = re.compile(r"var\(--[\w-]+\)|transparent|none|0|\d+px|solid")


def code(text):
    """The text without its comments."""
    return re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", text, flags=re.DOTALL)


def own_paint(sheet):
    """List the declarations that draw a colour other than a family token's;
    the forced-colours block may use the system's highlight."""
    found = []
    plain, forced = (sheet.split("@media (forced-colors: active)") + [""])[:2]
    for text, system in ((plain, set()), (forced, {"Highlight"})):
        for name, value in re.findall(r"([\w-]+)\s*:\s*([^;{}]+)[;}]", text):
            if PAINTS.fullmatch(name) and not all(
                PAINT.fullmatch(part) or part in system for part in value.split()
            ):
                found.append(f"{name}: {value.strip()}")
    return found


def test_the_script_never_writes_markup_or_opens_on_hover():
    """UI-R-005: no innerHTML or its like, nothing on hover."""
    assert MARKUP_SINKS.search(code(SCRIPT)) is None
    assert HOVER_EVENTS.search(code(SCRIPT)) is None
    # The check itself.
    assert MARKUP_SINKS.search('note.innerHTML = "x"')
    assert HOVER_EVENTS.search('addEventListener("mouseover", open)')


def test_focus_never_waits_for_a_delay():
    """The script's one timer empties the live region; nothing else waits,
    and focus goes only to the tip's own button."""
    script = code(SCRIPT)
    assert LATER.findall(script) == ["setTimeout"]
    assert LATER.search("queueMicrotask(() => button.focus())")
    timer = re.search(r"setTimeout\(function \(\) \{(.*?)\}", script, re.DOTALL)
    assert timer[1].strip() == 'said.textContent = "";'
    assert re.findall(r"(\w+)\.focus\(", script) == ["button"]


def test_the_note_and_its_button_are_never_live():
    """UI-R-005: said once, by the script's one live region; the script makes
    no description and no second region."""
    script = code(SCRIPT)
    assert SPOKEN.findall(script) == ["aria-live"]
    assert SPOKEN.search('note.ariaLive = "polite"')
    assert SPOKEN.search('note.role = "alert"')


def test_neither_file_names_a_product():
    """Product-neutral: the shared package belongs to no product or parish."""
    for text in (SCRIPT, SHEET, PAGE):
        assert re.search(r"stewardship|\bsync\b|epiphany", text, re.I) is None


def test_the_sheet_has_no_colour_token_or_motion_of_its_own():
    """Only family tokens, none declared here, no accent (the contract's
    accent rule), nothing that moves, and only its own classes."""
    sheet = code(SHEET)
    assert own_paint(sheet) == []
    assert re.findall(r"(?:^|[;{\s])(--[\w-]+)\s*:", sheet) == []
    used = set(re.findall(r"var\((--[\w-]+)\)", sheet))
    assert used and all(f"{token}:" in FAMILY for token in used), used
    assert not any("accent" in token for token in used)
    assert not re.search(r"animation|transition|!important|url\(", sheet)
    selectors = re.findall(r"([^{}]+)\{[^{}]*\}", sheet.replace("@media", "}@media"))
    parts = [
        part.strip()
        for selector in selectors
        for part in selector.rpartition("{")[2].split(",")
    ]
    assert parts and all(re.match(r"\.tip-(line|toggle|note)\b", p) for p in parts), (
        parts
    )


@pytest.mark.parametrize(
    "added",
    [
        "color: red;",
        "color: #111827;",
        "color: light-dark(#fff, #000);",
        "color: Highlight;",
        "border-top-color: teal;",
        "border: 1px solid navy;",
        "background: rgb(0 0 0 / 5%);",
        "outline: 2px solid gold;",
        "fill: currentColor;",
        "box-shadow: 0 0 4px black;",
    ],
)
def test_a_colour_of_its_own_is_named(added):
    """Mutation check: in either of its ordinary rules, it is caught."""
    sheet = code(SHEET)
    for rule in (".tip-toggle {", ".tip-note {"):
        assert sheet.count(rule) == 1
        assert own_paint(sheet.replace(rule, f"{rule} {added}")), (rule, added)


def test_a_tip_class_is_not_already_the_familys():
    """The names are new, so loading the sheet restyles nothing else."""
    assert "tip-" not in FAMILY


@pytest.mark.parametrize("html", [PAGE], ids=["check page"])
def test_the_check_page_keeps_the_markup_contract(html):
    """The browser checks' page obeys the contract it checks."""
    assert html.count("data-tip-toggle") >= 7
    assert contract_problems(html) == []


def test_the_specs_example_keeps_the_markup_contract():
    """The UI conventions' example is what a product copies. (The image's own
    run has no such document.)"""
    if not SPEC.is_file():
        pytest.skip("the UI conventions are not in this image")
    # The spec has other html examples too (the shell's, #2627): this is the
    # one that shows the toggletip.
    (example,) = (
        x
        for x in re.findall(r"```html\n(.*?)```", SPEC.read_text("utf-8"), re.DOTALL)
        if "data-tip-toggle" in x
    )
    assert contract_problems(example) == []


TIP = (
    '<label id="l" for="f">Name</label>'
    '<button class="tip-toggle" type="button" data-tip-toggle aria-expanded="false"'
    ' aria-controls="t" aria-label="More information" aria-describedby="l">i</button>'
    '<span class="tip-note" id="t" hidden>Help.</span>'
)


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (' type="button"', "", "not a <button"),
        ('class="tip-toggle"', 'class="x"', "no tip-toggle class"),
        ('aria-expanded="false"', 'aria-expanded="true"', "aria-expanded"),
        ('aria-controls="t"', 'aria-controls="u"', "names no note"),
        ('aria-controls="t"', "", "names no note"),
        (' aria-label="More information"', ' title="x"', None),
        (" hidden", "", "not hidden"),
        ('class="tip-note"', 'class="x"', "no tip-note class"),
        ("Help.", " ", "note is empty"),
        ('id="t"', 'id="t" role="status"', "role or is live"),
        ('id="t"', 'id="t" aria-live="polite"', "role or is live"),
        ('aria-describedby="l"', 'aria-describedby="l t"', "describes its own"),
        ("Help.", 'Help.</span><span class="tip-note" id="v">', "no button"),
        ("<span", "<b>x</b><span", "does not directly follow"),
        (">i</button>", ">i", "does not directly follow"),
        ("</label>", "", "in a label"),
        ('class="tip-note"', 'class="tip-note" style="top:0"', "style attribute"),
        ("data-tip-toggle", 'data-tip-toggle onclick="x()"', "onclick attribute"),
    ],
)
def test_each_break_of_the_markup_contract_is_named(old, new, problem):
    """Mutation check; the one that breaks nothing keeps the button's text
    as its name."""
    assert TIP.count(old) == 1
    assert contract_problems(TIP) == []
    found = contract_problems(TIP.replace(old, new))
    if problem is None:
        assert found == []
    else:
        assert any(problem in each for each in found), found


def test_a_tip_in_the_wrong_place_is_named():
    """Two buttons with one note, a nameless button, a note before its button,
    a tip in a live region, and a description that holds the note (a table
    heading's own id)."""
    assert any("no note of its own" in p for p in contract_problems(TIP + TIP))
    nameless = TIP.replace(' aria-label="More information"', "").replace(">i<", "><")
    assert any("no name" in p for p in contract_problems(nameless))
    button, _, rest = TIP.partition("<button")
    before = f"{rest[rest.index('<span') :]}<button{rest[: rest.index('<span')]}"
    assert any("directly follow" in p for p in contract_problems(button + before))
    for live in ('role="status"', 'role="alert"', 'aria-live="assertive"'):
        found = contract_problems(f"<div {live}><p>{TIP}</p></div>")
        assert any("in a live region" in p for p in found), live
    found = contract_problems(f"<output>{TIP}</output>")
    assert any("in a live region" in p for p in found)
    assert contract_problems(f'<div role="log" aria-live="off">{TIP}</div>') == []
    inside = f'<div id="h">{TIP}</div>'.replace('describedby="l"', 'describedby="h"')
    assert any("describes its own" in p for p in contract_problems(inside))


def test_stewardship_loads_it_and_keeps_no_copy_of_its_own():
    """Stewardship's pages run this toggletip (#2728): both Admin bases and
    the Family form (#2648) load the script, and none of its own scripts
    handles a tip or names the old copy's classes, which would be a second
    implementation to keep in step."""
    root = Path(stewardship.__file__).parent
    templates = root / "accounts/templates/stewardship"
    for base in ("admin-base.html", "admin-page.html", "family.html"):
        text = (templates / base).read_text(encoding="utf-8")
        assert "{% static 'parishkit/toggletip.js' %}\" defer>" in text, base
    scripts = sorted((root / "accounts/static/stewardship").glob("*.js"))
    assert len(scripts) > 20
    files = [
        path
        for path in sorted(root.rglob("*"))
        if path.suffix in (".html", ".css", ".js", ".py") and path.is_file()
    ]
    assert len(files) > 500
    for name in ("toggletip-button", "toggletip-bubble", "toggletip-open"):
        stale = [p.name for p in files if name in p.read_text(encoding="utf-8")]
        assert stale == [], name
    for script in scripts:
        text = script.read_text(encoding="utf-8")
        assert "StewardshipToggletip" not in text, script.name
        # Only the shared script listens for a tip's button.
        assert not re.search(r"closest\??\.?\(\s*['\"]\[data-tip-toggle", text), (
            script.name
        )
