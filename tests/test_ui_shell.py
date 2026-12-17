"""The shared sidebar shell (#2627, UI-R-007), checked as text: its script,
its stylesheet, its markup contract (the checker is
tests/shared_ui/contract.py, which products reuse), and how the products
load it (Sync since step 2, with no copy of its own left; Stewardship's
Admin base since step 3). Its behaviour is checked in the browser
(tests/shared_ui/shell.py, which both products' browser jobs run, Sync's
own pages in tests/sync/browser, and Stewardship's Admin page in
tests/stewardship/browser).

Both products' runs collect this file (SYNC_SHARED_TESTS in
tests/conftest.py, #2864), so it imports nothing either product's
settings lack and needs no database.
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
SYNC_STATIC = PRODUCTS["sync"] / "core/static/sync"
SYNC_SHEET = SYNC_STATIC / "sync.css"
SYNC_BASE = PRODUCTS["sync"] / "core/templates/sync/base.html"
CLASSIC = PRODUCTS["stewardship"] / "accounts/static/stewardship/ui-v1.css"
PAGES = ROOT / "tests" / "shared_ui"
SPEC = ROOT / "docs/specs/ui-conventions/spec.md"

# Sync's names, before step 2, for the two classes the shared sheet renames
# (Stewardship's classic sheet styles them; the spec's "The shell").
OLD_NAMES = {"brand", "skip-link"}
# Sync's own rules on a part of the shell, which stay in its sheets (UI-R-007
# lets a product add its own entries, counts and notices). Its module counts
# in the navigation; and its own pages in the bare shell, scoped by the
# page's body class: the sign-in card, which takes the whole content column
# (signin.css), and the setup wizard's column and header (wizard.css). A new
# one is added here, in review.
SYNC_OWN = re.compile(
    r"^(?:\.nav )?\.nav-count(?:-danger|-warning)?(?: \.icon)?$|"
    r"^\.signin-body \.page$|"
    r"^\.wizard-body \.(?:shell|page)$|^\.wizard-top \.brand-mark$"
)
# The shell's hooks, which name a part of it as surely as a class does: the
# drawer's id and the data attributes shell.js reads and sets.
SHELL_HOOKS = re.compile(
    r"#sidebar(?![\w-])|\[data-(?:shell|nav-toggle|skip-link|nav-open)(?![\w-])"
)
# The narrow layout's query: max-width, which iOS before 16.4 understands,
# rather than range syntax. The sheet and the script use the same string.
NARROW = "(max-width: 59.99rem)"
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


def leading_class(selector):
    """The class a selector starts with, or None (``.nav a`` gives nav)."""
    match = re.match(r"\.([a-zA-Z][\w-]*)", selector)
    return match and match[1]


def names_the_shell(selector, parts):
    """Whether a selector reaches a part of the shell: ANY class in it is
    one of ``parts`` (so ``aside.sidebar``, ``:where(.sidebar)`` and
    ``.js-required .page`` count, not only a leading class), or it names the
    drawer's id or a shell hook (SHELL_HOOKS)."""
    classes = set(re.findall(r"\.([a-zA-Z_][\w-]*)", selector))
    return bool(classes & parts) or SHELL_HOOKS.search(selector) is not None


def shell_copies(sheet):
    """The rules of a product sheet that copy the shell: each selector that
    names a part of the shell (a class the shared sheet leads a rule with,
    or one of Sync's old names for them) or one of its hooks, unless it is
    Sync's own (SYNC_OWN). UI-R-007: a product adds its own entries and
    counts, never a copy of the shell's layout."""
    shell = {leading_class(selector) for _, selector in rules(SHEET)} - {None}
    shell |= OLD_NAMES
    return sorted(
        f"{media} {selector}".strip()
        for media, selector in rules(sheet)
        if names_the_shell(selector, shell) and not SYNC_OWN.search(selector)
    )


def sync_sheets():
    """Every stylesheet Sync ships, sync.css first."""
    return [SYNC_SHEET] + sorted(
        path for path in SYNC_STATIC.rglob("*.css") if path != SYNC_SHEET
    )


def test_sync_keeps_no_copy_of_the_shell():
    """Sync stands in the shared shell (step 2 of #2627): no Sync sheet
    restyles a part of it, and sync.css declares neither layout token, so
    the shared sheet is the one source (UI-R-007)."""
    for path in sync_sheets():
        assert shell_copies(path.read_text(encoding="utf-8")) == [], path.name
    root = rules(SYNC_SHEET.read_text(encoding="utf-8"))[("", ":root")]
    assert not {"--sidebar-w", "--topbar-h"} & set(root)


@pytest.mark.parametrize(
    "copy",
    [
        ".sidebar { background: var(--surface); }",
        ".brand { display: flex; }",
        ".skip-link:focus-visible { transform: none; }",
        f"@media {NARROW} {{ .shell[data-nav-open] .topbar {{ z-index: 45; }} }}",
        ".account-signout { flex-basis: 100%; }",
        # A shell part that is not the selector's leading class, or a hook
        # (the review of #2657, P4-1).
        "[data-shell] .sidebar { color: red; }",
        "aside.sidebar { color: red; }",
        "header.topbar { color: red; }",
        "#sidebar { color: red; }",
        ":where(.sidebar) { color: red; }",
        ".js-required .page { color: red; }",
        # A product's own box round a menu group (#3263).
        ".nav-group:has(> .nav-heading) { border: 0; }",
    ],
)
def test_each_copy_of_the_shell_is_named(copy):
    """Mutation check of shell_copies(), on Sync's sheet; its own module
    counts are not a copy."""
    sheet = SYNC_SHEET.read_text(encoding="utf-8")
    assert ".nav .nav-count" in sheet
    assert shell_copies(f"{sheet}\n{copy}\n") != []


def test_the_shell_tokens():
    """The two layout tokens keep Sync's values; no colour token is
    declared here, and every token used is the family's, the shell's or one
    of the accent tokens every product layer sets (the product layer
    contract)."""
    root = rules(SHEET)[("", ":root")]
    assert root == {"--sidebar-w": "15rem", "--topbar-h": "3.25rem"}
    declared = set(re.findall(r"(--[\w-]+)\s*:", code(SHEET)))
    assert declared == {"--sidebar-w", "--topbar-h", "--logo-plate"}
    used = set(re.findall(r"var\((--[\w-]+)\)", code(SHEET)))
    accent = {t for t in used if re.fullmatch(r"--accent[\w-]*|--focus|--selection", t)}
    assert accent and not any(f"{t}:" in FAMILY for t in accent), accent
    family = used - declared - accent
    assert family and all(f"{t}:" in FAMILY for t in family), family


def test_a_group_with_a_heading_has_a_box():
    """The Administrator's choice of 2026-12-15 (#3263; the spec's "The
    shell"), which an earlier redesign had lost: a box in the family's
    surface, edge and corner, with a heading stronger than its entries. Only
    a group with a heading has one."""
    sheet = rules(SHEET)
    group = sheet[("", ".nav-group:has(> .nav-heading)")]
    assert group == {
        "margin-inline": "calc(-1 * (var(--s1) + 1px))",
        "padding": "var(--s2) var(--s1)",
        "border": "1px solid var(--border)",
        "border-radius": "var(--radius-lg)",
        "background": "var(--surface)",
    }
    assert ("", ".nav-group") not in sheet
    assert sheet[("", ".nav > * + .nav-group")] == {"margin-top": "var(--s3)"}
    heading = sheet[("", ".nav-heading")]
    assert heading["color"] == "var(--text)"
    assert (heading["font-size"], heading["font-weight"]) == ("var(--text-sm)", "650")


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
    # Beyond its hooks it looks only for focusable controls and the
    # platform's modal dialogs, whose Escape is theirs (spec, "The shell").
    assert set(selectors[3:]) <= {
        "a[href], button, input, select, textarea, [tabindex]",
        "dialog:modal",
    }, selectors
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
    """The UI conventions' example is what a product copies. (An image
    without the checkout's docs has no such document.)"""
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


def test_sync_loads_it():
    """Sync loads the shell as "The shell" says (step 2 of #2627): sync.css
    imports the family layer, its light values, shell.css and the menu
    groups' nav-groups.css, before any rule of its own, and the base
    template loads shell.js with defer, before sync.js, in the markup
    contract."""
    sheet = code(SYNC_SHEET.read_text(encoding="utf-8")).strip()
    # The imports lead the sheet, before any rule, in this order.
    leading = re.match(r"(?:\s*@import[^;]*;)*", sheet)[0]
    assert re.findall(r"@import[^;]*;", leading) == [
        '@import url("../parishkit/parishkit.css");',
        '@import url("../parishkit/fallback-light.css");',
        '@import url("../parishkit/shell.css");',
        # Sync opts into the collapsible menu groups (UI-R-008).
        '@import url("../parishkit/nav-groups.css");',
    ]
    assert sheet.count("@import") == 4
    base = SYNC_BASE.read_text(encoding="utf-8")
    shell_js = "<script src=\"{% static 'parishkit/shell.js' %}\" defer></script>"
    assert base.count(shell_js) == 1
    assert base.index(shell_js) < base.index("'sync/sync.js'")
    for name in (
        'class="pk-skip-link" data-skip-link',
        "data-shell>",
        "data-nav-toggle aria-expanded",
    ):
        assert base.count(name) == 1, name
    assert 'class="skip-link"' not in base and 'class="brand"' not in base
    # Only the base template links the shell; no other Sync page does.
    linking = [
        path.name
        for path in sorted(PRODUCTS["sync"].rglob("*.html"))
        if "parishkit/shell." in path.read_text(encoding="utf-8")
    ]
    assert linking == ["base.html"]


def test_stewardship_loads_it():
    """Stewardship's Admin base loads the shell as "The shell" says (step 3
    of #2627): shell.css linked after the family layer and before
    Stewardship's sheets, shell.js with defer, and the markup contract's
    hooks; only its classic Admin base also loads it (#2662: shell.js
    linked, shell.css imported by classic-bridge.css), and its own drawer
    script is gone (tests/stewardship/test_converted_pages.py checks the
    rendered pages)."""
    templates = PRODUCTS["stewardship"] / "accounts/templates/stewardship"
    base = (templates / "admin-page.html").read_text(encoding="utf-8")
    links = re.findall(r"rel=\"stylesheet\" href=\"{% static '([^']+)' %}\"", base)
    assert links == [
        "parishkit/parishkit.css",
        "parishkit/fallback-light.css",
        "parishkit/shell.css",
        # Stewardship opts into the collapsible menu groups (UI-R-008).
        "parishkit/nav-groups.css",
        # The shared toggletip's sheet, for a converted page's tips (#2728).
        "parishkit/toggletip.css",
        # The pinned row actions (#3277, UI-R-033).
        "parishkit/pinned-actions.css",
        # Only with a page's help panel, the shared one (#3196, UI-R-006).
        "parishkit/help.css",
        "stewardship/stewardship-accent.css",
        "stewardship/stewardship-admin.css",
        "stewardship/stewardship-parts.css",
        # Only while the Campaign setup stepper shows (#2776).
        "stewardship/stewardship-stepper.css",
        # Only on the signed-out card, with a parish to name (#3153).
        "stewardship/stewardship-brand.css",
    ]
    assert base.count("<script src=\"{% static 'parishkit/shell.js' %}\" defer>") == 1
    for name in ('class="pk-skip-link" href="#main" data-skip-link', "data-shell>"):
        assert base.count(name) == 1, name
    shell = (templates / "admin-shell.html").read_text(encoding="utf-8")
    assert shell.count("data-nav-toggle aria-expanded=False") == 1
    # The menu opts in, and nav-groups.js loads without defer right after it.
    assert '<nav class="nav" ' in shell and 'data-nav-collapse="stewardship"' in shell
    assert 'data-nav-group="{{ section.key }}"' in shell
    nav_groups = "<script src=\"{% static 'parishkit/nav-groups.js' %}\"></script>"
    assert shell.count(nav_groups) == 1
    assert shell.index("</nav>") < shell.index(nav_groups)
    assert shell.index(nav_groups) < shell.index("'stewardship/admin-menu-state-v1.js'")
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
