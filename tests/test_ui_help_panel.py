"""The shared Help panel (#2616, UI-R-006), checked as text: its script, its
stylesheet, its markup contract and its endpoint's. Its behaviour is checked
in the browser (tests/shared_ui, which both products' browser jobs run). That
Sync does not load it is pinned in tests/sync/test_static.py.
"""

import re
from pathlib import Path

import pytest
from shared_ui.help_panel import HERE, TOPICS, answer_problems, contract_problems

import parishkit.stewardship as stewardship
import parishkit.ui as ui

STATIC = Path(ui.__file__).parent / "static" / "parishkit"
SCRIPT = (STATIC / "help.js").read_text(encoding="utf-8")
SHEET = (STATIC / "help.css").read_text(encoding="utf-8")
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")
PAGE = (HERE / "help_panel.html").read_text(encoding="utf-8")
SPEC = Path(__file__).resolve().parents[1] / "docs/specs/ui-conventions/spec.md"

MARKUP_SINKS = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|setHTML|"
    r"createContextualFragment|\beval\b|\bFunction\s*\("
)
HOVER_EVENTS = re.compile(r"""["'](?:mouse|pointer)(?:over|enter|move)["']""")
LATER = re.compile(
    r"setTimeout|setInterval|requestAnimationFrame|requestIdleCallback|queueMicrotask"
)


def code(text):
    """The text without its comments."""
    return re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", text, flags=re.DOTALL)


def listener(script, kind):
    """The text of each listener for ``kind`` on the window, to its end."""
    return re.findall(
        rf'window\.addEventListener\("{kind}", (.*?)\n  \}}(.*?);\n',
        script,
        re.DOTALL,
    )


def test_the_script_never_writes_markup_or_opens_on_hover():
    """UI-R-006: no innerHTML or its like; the topic is parsed apart, once,
    and moved in as nodes; nothing opens on hover."""
    script = code(SCRIPT)
    assert MARKUP_SINKS.search(script) is None
    assert script.count("DOMParser") == 1
    assert "topic.replaceChildren(...nodes)" in script
    assert HOVER_EVENTS.search(script) is None


def test_escape_is_not_heard_in_the_capture_phase():
    """A toggletip's note takes Escape first (#2610), and so may any handler
    that prevents its default: the panel hears keys last, on the window as
    they bubble."""
    script = code(SCRIPT)
    for kind in ("keydown", "keyup"):
        assert script.count(f'"{kind}"') == 1
        ((body, end),) = listener(script, kind)
        assert end == ")", kind
    ((body, _),) = listener(script, "keydown")
    assert "event.defaultPrevented" in body
    assert "keypress" not in script
    # The check itself.
    ((_, end),) = listener(
        'window.addEventListener("keydown", function (event) {\n  }, true);\n',
        "keydown",
    )
    assert end == ", true)"


def test_escape_gives_back_only_the_panels_focus():
    """UI-R-006 (Administrator, 2026-12-09, #2616): Escape, heard on keydown
    or (when a search field did not use it) on keyup, leaves focus where it
    is only on a control in the page; from in the panel or from no control
    (the body) it goes back to the opener. The browser checks hold what
    that does."""
    script = code(SCRIPT)
    for kind in ("keydown", "keyup"):
        ((body, _),) = listener(script, kind)
        assert "close(inPage())" in body, kind
        assert "close()" not in body, kind
    (in_page,) = re.findall(r"function inPage\(\) \{(.*?)\n  \}", script, re.DOTALL)
    assert "at !== document.body && !panel.contains(at)" in in_page


def test_focus_never_waits_for_a_delay():
    """Two timers: one empties the live region, one ends a read. Neither
    moves focus, and there is one place that does (UI-R-006)."""
    script = code(SCRIPT)
    assert LATER.findall(script) == ["setTimeout"] * 2
    bodies = re.findall(
        r"setTimeout\(function \(\) \{(.*?)\n\s*\}, ", script, re.DOTALL
    )
    assert len(bodies) == 2
    assert not any(re.search(r"ocus", body) for body in bodies)
    assert re.findall(r"(\w+)\.focus\(", script) == ["target"]


def test_the_read_is_passive_and_stays_here():
    """UI-S-003: one fetch, a GET with the passive header, to this origin
    only, that follows no redirect and stores nothing; no other request."""
    script = code(SCRIPT)
    assert len(re.findall(r"\bfetch\(", script)) == 1
    assert "method:" not in script
    for part in (
        '"X-ParishKit-Read": "passive"',
        '"X-ParishKit-Region": "help"',
        'credentials: "same-origin"',
        'mode: "same-origin"',
        'redirect: "error"',
        'cache: "no-store"',
    ):
        assert script.count(part) == 1, part
    assert not re.search(r"XMLHttpRequest|sendBeacon|location\.(?:assign|href)", script)


def test_nothing_is_made_inert_or_hidden_from_assistive_technology():
    """UI-R-006: non-modal."""
    for text in (code(SCRIPT), code(SHEET)):
        assert not re.search(r"\binert\b|aria-hidden|aria-modal\"|scrim", text)


def test_neither_file_names_a_product():
    """Product-neutral: the shared package belongs to no product or parish."""
    for text in (SCRIPT, SHEET, PAGE):
        assert re.search(r"stewardship|\bsync\b|epiphany", text, re.I) is None


def test_the_sheet_has_no_colour_or_token_of_its_own():
    """Only family tokens, none declared here, no accent, and only classes
    of its own; it moves only as a person opens the panel."""
    sheet = code(SHEET)
    assert re.findall(r"(?:^|[;{\s])(--[\w-]+)\s*:", sheet) == []
    used = set(re.findall(r"var\((--[\w-]+)\)", sheet))
    assert used and all(f"{token}:" in FAMILY for token in used), used
    assert not any("accent" in token for token in used)
    assert not re.search(
        r"!important|url\(|transition|#[0-9a-f]{3}|rgb|light-dark", sheet
    )
    for name, value in re.findall(
        r"((?:[\w-]*color|background|border[\w-]*|outline"
        r"|box-shadow))\s*:\s*([^;}]+)[;}]",
        sheet,
    ):
        assert re.fullmatch(r"(?:(?:var\(--[\w-]+\)|1px|solid|0)\s*)+", value), (
            name,
            value,
        )
    rules = re.sub(r"@keyframes [\w-]+ \{[^{}]*\{[^{}]*\} \}", "", sheet)
    rules = re.sub(r"@media [^{]*\{", "", rules)
    for selector in re.findall(r"([^{}]+)\{[^{}]*\}", rules):
        assert re.search(r"\.help-panel\b", selector), selector
    assert sheet.count("animation:") == 1
    assert ".help-panel[data-help-arriving] { animation:" in sheet


def test_its_width_and_the_scripts_are_one():
    """Below one width it is a sheet, in both files (UI-R-006), on a screen
    only: paper is narrower."""
    for text in (code(SCRIPT), code(SHEET)):
        assert re.findall(
            r"[^\n(\"]*\(width < \w+\)", text.replace("@media ", "\n")
        ) == ["screen and (width < 60rem)"]


def test_a_help_class_is_not_already_the_familys():
    """The names are new, so loading the sheet restyles nothing else."""
    assert "help-" not in FAMILY


def test_the_check_page_and_the_spec_keep_the_markup_contract():
    """The browser checks' page, and the example a product copies. (The
    image's own run has no such document.)"""
    assert contract_problems(PAGE) == []
    if not SPEC.is_file():
        pytest.skip("the UI conventions are not in this image")
    examples = re.findall(r"```html\n(.*?)```", SPEC.read_text("utf-8"), re.DOTALL)
    (example,) = [each for each in examples if "data-help-panel" in each]
    assert contract_problems(example) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("<aside", "<div", "not an <aside>"),
        ('class="help-panel"', 'class="x"', "no help-panel class"),
        ('data-help-base="/help/" hidden', 'data-help-base="/help/"', "not hidden"),
        ('data-help-base="/help/"', 'data-help-base="/help"', "slash"),
        ('<main id="main"', '<main data-help-panel id="main"', "not one panel"),
        (
            '<aside class="help-panel"',
            '<aside role="status" class="help-panel"',
            "live",
        ),
        ('tabindex="-1" data-help-heading', "data-help-heading", "cannot take focus"),
        ("data-help-heading>Help<", "data-help-heading><", "heading with words"),
        ('aria-labelledby="help-panel-heading"', 'aria-label="Help"', "not named"),
        (
            'class="help-panel-body" tabindex="0"',
            'class="help-panel-body"',
            "scroll box",
        ),
        ('role="group" aria-label="Help topic"', 'role="group"', "scroll box"),
        (" data-help-close", "", "not one data-help-close"),
        ('data-help-close aria-label="Close help"', "data-help-close", "Close is not"),
        (" data-help-topic", "", "not one data-help-topic"),
        ('data-help-state="failed"', 'data-help-state="lost"', "the states are not"),
        ('data-help-state="failed" hidden', 'data-help-state="failed"', "or shown"),
        (
            'data-help-state="failed" hidden',
            'data-help-state="failed" role="alert" hidden',
            "out of place or live",
        ),
        ('id="help" data-help-toggle', 'id="help" data-x', "not one Help control"),
        ('data-help-toggle="/help/requests/"', 'data-help-toggle="/x/"', "no topic"),
        ('data-help-toggle="/help/requests/"', 'data-help-toggle="/help/"', "no topic"),
        (
            'requests/" aria-expanded="false"',
            'requests/" aria-expanded="true"',
            "aria-expanded",
        ),
        ('aria-controls="help-panel"', 'aria-controls="x"', "does not name the panel"),
        ('href="/help/limits/" data-help-open', "data-help-open", "does not link"),
        (
            'data-help-open aria-label="Help: decide several"',
            "data-help-open",
            "no name",
        ),
        ('class="line"', 'class="line" style="top:0"', "style attribute"),
    ],
)
def test_each_break_of_the_markup_contract_is_named(old, new, problem):
    """Mutation check."""
    assert PAGE.count(old) == 1, old
    found = contract_problems(PAGE.replace(old, new))
    assert any(problem in each for each in found), found


GOOD = {
    "Cache-Control": "no-store",
    "Content-Type": "text/html; charset=utf-8",
    "X-ParishKit-Region": "help",
}
ENDED = {"Cache-Control": "no-store", "Content-Type": "application/json"}


@pytest.mark.parametrize("slug", TOPICS)
def test_the_stubs_topics_keep_the_answers_contract(slug):
    """The browser checks' topics are what a product's endpoint may send."""
    assert answer_problems(200, GOOD, TOPICS[slug]) == []
    assert answer_problems(401, ENDED, '{"error": "signed_out"}') == []
    words = '{"error": "signed_out", "message": "Sign in again."}'
    assert answer_problems(401, ENDED, words) == []
    assert answer_problems(404, {"Cache-Control": "no-store"}, "<h1>No</h1>") == []


@pytest.mark.parametrize(
    ("status", "headers", "body", "problem"),
    [
        (200, GOOD | {"Cache-Control": "private"}, "<h3>T</h3>", "may be stored"),
        (200, GOOD | {"Set-Cookie": "s=1"}, "<h3>T</h3>", "set a cookie"),
        (200, GOOD | {"X-ParishKit-Region": "x"}, "<h3>T</h3>", "does not say"),
        (200, GOOD | {"Content-Type": "text/plain"}, "<h3>T</h3>", "does not say"),
        (200, GOOD, "<p>No title</p>", "begin with its title"),
        (200, GOOD, "", "begin with its title"),
        (200, GOOD, '<h3 id="help-a">T</h3><p id="help-a">', "the same"),
        (200, GOOD, '<h3 id="title">T</h3>', "page's own"),
        (200, GOOD, '<h3 id="help-panel">T</h3>', "page's own"),
        (200, GOOD, "<h2>T</h2>", "begin with its title"),
        (200, GOOD, '<h3 data-help-toggle="/help/x/">T</h3>', "panel's own"),
        (200, GOOD, "<h3>T</h3><iframe></iframe>", "<iframe>"),
        (200, GOOD, "<h3>T</h3><object></object>", "<object>"),
        (200, GOOD, '<h3>T</h3><base href="/x/">', "<base>"),
        (200, GOOD, '<h3>T</h3><meta name="x">', "<meta>"),
        (200, GOOD, '<h3>T</h3><a href="limits/">x</a>', "absolute path"),
        (200, GOOD, '<h3>T</h3><a href="javascript:x()">x</a>', "absolute path"),
        (200, GOOD, '<h3>T</h3><img src="x.png" alt="">', "absolute path"),
        (200, GOOD, '<h3>T</h3><img src="https://x.test/x" alt="">', "absolute"),
        (401, ENDED, "Signed out", "standard JSON"),
        (401, ENDED, "[]", "standard JSON"),
        (200, GOOD, "<html><body><h3>T</h3>", "<html>"),
        (200, GOOD, "<h3>T</h3><script></script>", "<script>"),
        (200, GOOD, '<h3 style="top:0">T</h3>', "style or event"),
        (200, GOOD, '<h3>T</h3><p role="status">x</p>', "live region"),
        (302, {"Cache-Control": "no-store"}, "", "redirect"),
        (500, GOOD, "<h1>Error</h1>", "a refusal says"),
        (401, ENDED, '{"error": "other"}', "standard JSON"),
        (401, GOOD, '{"error": "signed_out"}', "standard JSON"),
    ],
)
def test_each_break_of_the_answers_contract_is_named(status, headers, body, problem):
    """Mutation check."""
    found = answer_problems(status, headers, body)
    assert any(problem in each for each in found), found


def test_stewardship_loads_it_from_its_admin_bases_alone():
    """Stewardship's Admin pages use this panel (#3196) and keep no copy: only
    its two bases (and the classic bridge, for the sheet) load the shared
    files, and only its two partials draw the panel and its Help control."""
    root = Path(stewardship.__file__).parent
    files = [
        path
        for path in sorted(root.rglob("*"))
        if path.suffix in (".html", ".css", ".js", ".py") and path.is_file()
    ]
    assert len(files) > 500
    # The partials name the shared files only in their comments.
    bases = ["admin-base.html", "admin-page.html", "classic-bridge.css"]
    users = {
        "parishkit/help.": [*bases, "help-control.html", "help-panel.html"],
        "data-help-panel": ["help-panel.html"],
        "data-help-toggle": ["help-control.html"],
    }
    for name, expected in users.items():
        found = [p.name for p in files if name in p.read_text(encoding="utf-8")]
        assert sorted(found) == expected, name
