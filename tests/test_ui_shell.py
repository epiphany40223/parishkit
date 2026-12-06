"""The shared sidebar shell (#2627, UI-R-007), checked as text: its script,
its stylesheet against Sync's (the reference), its markup contract (the
checker is tests/shared_ui/contract.py, which products reuse), and how the
products load it (Stewardship's Admin base since step 3). Its behaviour is
checked in the browser (tests/shared_ui/shell.py, which both products'
browser jobs run, and Stewardship's Admin page in tests/stewardship/browser).
"""

import re
from pathlib import Path

import pytest
from shared_ui.contract import contract_problems

import parishkit.ui as ui

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(ui.__file__).parent / "static" / "parishkit"
# The products, read as files: this shared test imports neither.
PRODUCTS = {name: ROOT / "src" / "parishkit" / name for name in ("sync", "stewardship")}
SCRIPT = (STATIC / "shell.js").read_text(encoding="utf-8")
SHEET = (STATIC / "shell.css").read_text(encoding="utf-8")
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")
SYNC_SHEET = PRODUCTS["sync"] / "core/static/sync/sync.css"
CLASSIC = PRODUCTS["stewardship"] / "accounts/static/stewardship/ui-v1.css"
PAGES = ROOT / "tests" / "shared_ui"
SPEC = ROOT / "docs/specs/ui-conventions/spec.md"

# Sync's names for the two classes the shared sheet renames, because
# Stewardship's classic sheet styles Sync's (the spec's "The shell").
RENAMED = {".brand": ".sidebar-brand", ".skip-link": ".pk-skip-link"}
# Recorded additions to Sync's shell: the foot navigation (Stewardship's
# Help) and the print rules. Each is (media, selector).
ADDED = {
    ("", ".nav-foot"),
    ("", ".nav-foot ul"),
    ("", ".nav-foot a"),
    ("", ".nav-foot a:hover"),
    ("", '.nav-foot a[aria-current="page"]'),
    # The entry of a shown sub-page looks current too (Sync's Settings
    # sub-sections and Stewardship's sub-pages), and Sign out lines up
    # under the name only beside an avatar.
    ("", '.nav a[aria-current="true"]'),
    ("", '.nav-foot a[aria-current="true"]'),
    ("", ".avatar ~ .account-signout"),
    ("print", ".sidebar"),
    ("print", ".topbar"),
    ("print", ".pk-skip-link"),
    ("print", ".shell"),
    ("print", ".shell[data-nav-open]::after"),
}
# The shared sheet's fixes to Sync's rules, which Sync takes when it adopts
# the shared sheet (step 2): (media, selector) -> the declarations that
# differ. A long name with no break wraps in the sidebar; Sign out's indent
# moves to the avatar rule above.
FIXES = {
    ("", ".brand-name"): {"overflow-wrap": "anywhere"},
    ("", ".account-signout"): {"margin": "0 0 var(--s2)"},
}
# Sync's selectors that the shared sheet writes more generally: a group is
# spaced from an ungrouped list before it too.
WIDENED = {".nav-group + .nav-group": ".nav > * + .nav-group"}
# The narrow layout's query: max-width, which iOS before 16.4 understands,
# rather than Sync's range syntax. CSS and script use the same string.
NARROW = "(max-width: 59.99rem)"
MEDIA = {"width < 60rem": NARROW.strip("()")}
# Sync's own additions to its shell, which stay in sync.css: its module
# counts in the navigation.
SYNC_OWN = re.compile(r"\.nav-count|^:root$")
# A selector led by one of these classes styles a part of the shell (under
# the shared names), so Sync's rule for it must be in the shared sheet
# unless it is Sync's own (SYNC_OWN).
SHELL_PART = re.compile(
    r"^\.(shell|sidebar|brand|nav|account|avatar|appearance|main|page|"
    r"pk-skip-link|topbar)(?![\w])"
)
# Ways a script could write markup or run text (UI-S-001).
MARKUP_SINKS = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|setHTML|"
    r"createContextualFragment|DOMParser|\beval\b|\bFunction\s*\("
)


def code(text):
    """The text without its comments."""
    return re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", text, flags=re.DOTALL)


def rules(sheet):
    """Each (media, selector) of a sheet, with its declarations merged in
    order as the cascade would ({property: value}). Grouped selectors are
    split; ``media`` is the @media condition, or "" outside one."""
    found = {}
    text = re.sub(r"@import[^;]*;", "", code(sheet))

    def add(media, body):
        for selectors, block in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
            declarations = dict(
                (name.strip(), value.strip())
                for name, value in re.findall(r"([\w-]+)\s*:\s*([^;]+)", block)
            )
            for selector in selectors.split(","):
                key = (media, " ".join(selector.split()))
                found.setdefault(key, {}).update(declarations)

    rest = text
    while (at := rest.find("@media")) >= 0:
        add("", rest[:at])
        opening = rest.index("{", at)
        depth, end = 0, opening
        for end in range(opening, len(rest)):
            depth += {"{": 1, "}": -1}.get(rest[end], 0)
            if depth == 0:
                break
        condition = rest[at + len("@media") : opening].strip().strip("()")
        add(condition, rest[opening + 1 : end])
        rest = rest[end + 1 :]
    add("", rest)
    return found


def as_shared(selector):
    """A Sync selector under the shared sheet's class names."""
    for old, new in RENAMED.items():
        selector = re.sub(rf"{re.escape(old)}(?![\w-])", new, selector)
    return WIDENED.get(selector, selector)


def drift(sheet, reference):
    """List where the shared sheet departs from Sync's sheet (the
    reference): a shared rule with other values, an addition not recorded
    in ADDED, or a Sync shell rule left out that is not Sync's own. Sync's
    rules are read with the shared sheet's FIXES, WIDENED and MEDIA."""
    shared = rules(sheet)
    sync_rules = {
        (MEDIA.get(media, media), as_shared(selector)): declarations
        for (media, selector), declarations in rules(reference).items()
    }
    for key, declarations in FIXES.items():
        sync_rules[key] = {**sync_rules[key], **declarations}
    problems = [
        f"{key}: {shared[key]} != {sync_rules[key]}"
        for key in shared
        if key in sync_rules and key[1] != ":root" and shared[key] != sync_rules[key]
    ]
    added = {key for key in shared if key not in sync_rules and key[1] != ":root"}
    problems += [f"{key}: not Sync's" for key in sorted(added - ADDED)]
    problems += [f"{key}: no longer added" for key in sorted(ADDED - added)]
    # A Sync rule on a shell part that the shared sheet leaves out, even
    # when it is the only rule for that part.
    problems += [
        f"{key}: left out"
        for key in sync_rules
        if key not in shared
        and not SYNC_OWN.search(key[1])
        and SHELL_PART.match(key[1])
    ]
    return problems


def test_the_sheet_keeps_syncs_shell():
    """Sync's shell is the reference (#2627): every rule the shared sheet
    shares with sync.css declares the same values there, under the two
    renamed classes, and what the shared sheet adds is recorded (ADDED).
    Once Sync adopts the shared sheet (step 2) its copy goes, and so does
    this."""
    shared = rules(SHEET)
    assert len([key for key in shared if key not in ADDED]) >= 40
    assert drift(SHEET, SYNC_SHEET.read_text()) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            "background: var(--surface-subtle);\n  border-inline-end",
            "background: var(--surface);\n  border-inline-end",
            "!=",
        ),
        (".shell-bare { grid", ".shell-bare, .x { grid", "not Sync's"),
        (".pk-skip-link:focus-visible { transform: none; }", "", "left out"),
        (".nav-foot { padding", ".nav-bottom { padding", "no longer added"),
        # A whole rule dropped: nothing else shares its selector.
        (".avatar {", ".x-avatar {", "left out"),
        (".brand-mark {", ".x-brand-mark {", "left out"),
        ("\n.account-signout {", "\n.x-account-signout {", "left out"),
        # A fix undone, or a widened selector narrowed back without its
        # record.
        (" line-height: 1.3; overflow-wrap: anywhere; }", " line-height: 1.3; }", "!="),
        (".nav > * + .nav-group {", ".nav ul + .nav-group {", "not Sync's"),
        (".nav-reason {", ".x-nav-reason {", "left out"),
    ],
)
def test_each_departure_from_syncs_shell_is_named(old, new, problem):
    """Mutation check of drift()."""
    assert SHEET.count(old) == 1, old
    found = drift(SHEET.replace(old, new), SYNC_SHEET.read_text())
    assert any(problem in each for each in found), found


def test_the_shell_tokens_are_syncs():
    """The two layout tokens keep Sync's values; no colour token is
    declared here, and every token used is the family's, the shell's or one
    of the accent tokens every product layer sets (the product layer
    contract)."""
    root = rules(SHEET)[("", ":root")]
    reference = rules(SYNC_SHEET.read_text())[("", ":root")]
    assert root == {name: reference[name] for name in ("--sidebar-w", "--topbar-h")}
    declared = set(re.findall(r"(--[\w-]+)\s*:", code(SHEET)))
    assert declared == {"--sidebar-w", "--topbar-h", "--logo-plate"}
    used = set(re.findall(r"var\((--[\w-]+)\)", code(SHEET)))
    accent = {t for t in used if re.fullmatch(r"--accent[\w-]*|--focus|--selection", t)}
    assert accent and not any(f"{t}:" in FAMILY for t in accent), accent
    family = used - declared - accent
    assert family and all(f"{t}:" in FAMILY for t in family), family


def test_the_sheet_has_no_literal_colour():
    """Family tokens only: no hex, rgb or hsl colour, no named colour."""
    sheet = code(SHEET)
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", sheet) is None
    assert re.search(r":\s*(?:black|white|red|blue|gray|grey)\b", sheet) is None


def test_no_shell_class_is_a_classic_class():
    """No class the shared sheet names is one Stewardship's classic sheet
    (ui-v1.css) styles, so a classic page can stand inside the shell."""
    classes = set(re.findall(r"\.([a-zA-Z][\w-]*)", code(SHEET)))
    assert {"shell", "sidebar", "topbar", "sidebar-brand", "pk-skip-link"} <= classes
    classic = code(CLASSIC.read_text(encoding="utf-8"))
    clashes = sorted(
        name for name in classes if re.search(rf"\.{name}(?![\w-])", classic)
    )
    # The family's own components, which parishkit.css styles too.
    family = {"btn", "icon", "segmented", "status-line"}
    assert [name for name in clashes if name not in family] == []


def test_the_breakpoint_and_motion():
    """The sheet and the script switch at the same width (60rem); the drawer
    slides only by transitions, which the family's reduced-motion rule
    stops (UI-A-007)."""
    assert f'window.matchMedia("{NARROW}")' in SCRIPT
    assert re.findall(r"@media (\([^)]*\))", code(SHEET)) == [NARROW]
    assert "@media print" in SHEET
    assert "animation" not in code(SHEET)
    assert re.search(
        r"prefers-reduced-motion: reduce\)\s*\{[^}]*transition: none !important",
        FAMILY,
    )


def test_the_sheet_and_the_script_share_one_breakpoint():
    """The script's matchMedia query is the very string of the sheet's
    narrow @media query, so the drawer and the layout switch together."""
    (sheet,) = re.findall(r"@media (\([^)]*\))", code(SHEET))
    (script,) = re.findall(r'matchMedia\("([^"]+)"\)', code(SCRIPT))
    assert script == sheet


def test_the_script_uses_data_hooks_only():
    """The script finds its parts by data attributes and the menu button's
    aria-controls, never by a product's class names; it writes no markup."""
    script = code(SCRIPT)
    selectors = re.findall(r"querySelector(?:All)?\(\s*\"([^\"]+)\"", script)
    assert selectors[:3] == ["[data-shell]", "[data-nav-toggle]", "[data-skip-link]"]
    for selector in selectors:
        assert "." not in selector, selector
    assert "closest(" not in script and "classList" not in script
    assert MARKUP_SINKS.search(script) is None


def test_the_script_moves_focus_only_where_the_person_asked():
    """Two focus moves (tests/sync/test_page_script_focus.py lists both):
    into the drawer the person opened, and back to the menu button when they
    close it. Widening the window moves none; nothing waits to focus."""
    script = code(SCRIPT)
    assert re.findall(r"(\w+)\.focus\(", script) == ["first", "toggle"]
    widen = script[script.index('narrow.addEventListener("change"') :]
    assert "focus" not in widen and "close()" not in widen
    assert re.search(r"setTimeout|requestAnimationFrame|\.then\(", script) is None


def test_neither_file_names_a_product():
    """Product-neutral: the shared package belongs to no product or parish."""
    for text in (code(SCRIPT), code(SHEET)):
        assert re.search(r"stewardship|\bsync\b|epiphany|raphael", text, re.I) is None


@pytest.mark.parametrize("name", ["shell.html", "shell_bare.html"])
def test_the_check_pages_keep_the_markup_contract(name):
    """The browser checks' pages obey the contract they check."""
    html = (PAGES / name).read_text(encoding="utf-8")
    assert "data-skip-link" in html
    assert contract_problems(html) == []


def test_the_specs_example_keeps_the_markup_contract():
    """The UI conventions' example is what a product copies. (The image's own
    run has no such document.)"""
    if not SPEC.is_file():
        pytest.skip("the UI conventions are not in this image")
    examples = re.findall(r"```html\n(.*?)```", SPEC.read_text("utf-8"), re.DOTALL)
    (example,) = [each for each in examples if "data-shell" in each]
    assert "data-nav-toggle" in example
    assert contract_problems(example) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (" data-shell", "", "not one data-shell"),
        ('aria-expanded="false"', 'aria-expanded="true"', "aria-expanded"),
        ('aria-controls="sidebar"', 'aria-controls="nav"', "names nothing"),
        ('class="pk-skip-link"', 'class="skip-link"', "no pk-skip-link class"),
        ('link href="#main"', 'link href="#content"', "leads nowhere"),
        ('id="sidebar"', 'id="sidebar" style="top:0"', "style attribute"),
        ("data-nav-toggle", 'data-nav-toggle onclick="x()"', "onclick attribute"),
    ],
)
def test_each_break_of_the_markup_contract_is_named(old, new, problem):
    """Mutation check, on the check page."""
    html = (PAGES / "shell.html").read_text(encoding="utf-8")
    assert html.count(old) == 1, old
    found = contract_problems(html.replace(old, new))
    assert any(problem in each for each in found), found


def test_a_skip_link_after_the_shell_is_named():
    """The skip link must come before the shell, or the inert page would
    not hold it."""
    html = (PAGES / "shell.html").read_text(encoding="utf-8")
    skip = re.search(r"<a class=\"pk-skip-link\"[^>]*>[^<]*</a>\n", html)[0]
    moved = html.replace(skip, "").replace("</main>", f"</main>{skip}")
    assert "the skip link is not before the shell" in contract_problems(moved)


def test_stewardship_loads_it_and_sync_not_yet():
    """Stewardship's Admin base loads the shell as "The shell" says (step 3
    of #2627): shell.css linked after the family layer and before
    Stewardship's sheets, shell.js with defer, and the markup contract's
    hooks; only its classic Admin base also loads it (#2662: shell.js
    linked, shell.css imported by classic-bridge.css), and its own drawer
    script is gone (tests/stewardship/test_converted_pages.py checks the
    rendered pages). Sync does not load it until step 2, which changes
    this."""
    templates = PRODUCTS["stewardship"] / "accounts/templates/stewardship"
    base = (templates / "admin-page.html").read_text(encoding="utf-8")
    links = re.findall(r"rel=\"stylesheet\" href=\"{% static '([^']+)' %}\"", base)
    assert links == [
        "parishkit/parishkit.css",
        "parishkit/fallback-light.css",
        "parishkit/shell.css",
        "stewardship/stewardship-accent.css",
        "stewardship/stewardship-admin.css",
        "stewardship/stewardship-parts.css",
        # Only while the Campaign setup stepper shows (#2776).
        "stewardship/stewardship-stepper.css",
    ]
    assert base.count("<script src=\"{% static 'parishkit/shell.js' %}\" defer>") == 1
    for name in ('class="pk-skip-link" href="#main" data-skip-link', "data-shell>"):
        assert base.count(name) == 1, name
    shell = (templates / "admin-shell.html").read_text(encoding="utf-8")
    assert shell.count("data-nav-toggle aria-expanded=False") == 1
    linking = [
        path.name
        for path in sorted(PRODUCTS["stewardship"].rglob("*"))
        if path.suffix in (".html", ".css", ".js", ".py")
        and path.is_file()
        and "{% static 'parishkit/shell." in path.read_text(encoding="utf-8")
    ]
    assert linking == ["admin-base.html", "admin-page.html"]
    bridge = PRODUCTS["stewardship"] / "accounts/static/stewardship/classic-bridge.css"
    assert '@import url("../parishkit/shell.css") layer(shell);' in bridge.read_text(
        encoding="utf-8"
    )
    assert not list(PRODUCTS["stewardship"].rglob("admin-shell.js"))

    files = [
        path
        for path in sorted(PRODUCTS["sync"].rglob("*"))
        if path.suffix in (".html", ".css", ".js", ".py") and path.is_file()
    ]
    assert len(files) > 50
    for name in ("parishkit/shell.", "pk-skip-link"):
        stale = [p.name for p in files if name in p.read_text(encoding="utf-8")]
        assert stale == [], name
