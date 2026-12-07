"""The shared collapsible menu groups (#2685, UI-R-008), checked as text: the
script and its sheet. Their behaviour is checked in the browser
(tests/shared_ui/shell.py, which both products' browser jobs run in every
engine), and each product checks its own opt-in.
"""

import re
from pathlib import Path

import parishkit.ui as ui

STATIC = Path(ui.__file__).parent / "static" / "parishkit"
SCRIPT = (STATIC / "nav-groups.js").read_text(encoding="utf-8")
SHEET = (STATIC / "nav-groups.css").read_text(encoding="utf-8")
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")
# Ways a script could write markup or run text (UI-S-001).
MARKUP_SINKS = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|setHTML|"
    r"createContextualFragment|DOMParser|\beval\b|\bFunction\s*\("
)


def code(text):
    """The text without its comments."""
    return re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", text, flags=re.DOTALL)


def test_the_script_uses_data_hooks_only():
    """The script finds the navigation and its groups by data attributes,
    never by a product's class names, and writes no markup from text."""
    script = code(SCRIPT)
    found = re.findall(r"querySelector(?:All)?\(\s*(?:\"([^\"]+)\"|'([^']+)')", script)
    assert ["".join(each) for each in found] == [
        "[data-nav-group-toggle]",
        '[aria-current="page"], [aria-current="true"]',
        "[data-nav-collapse]",
        "[data-nav-group]",
    ]
    assert "classList" not in script and "className" not in script
    assert MARKUP_SINKS.search(script) is None


def test_one_storage_key_per_product():
    """State lives under pk-nav-collapsed:<product> in localStorage only,
    and every storage access is guarded (storage can be refused)."""
    script = code(SCRIPT)
    assert 'var PREFIX = "pk-nav-collapsed:";' in script
    assert "sessionStorage" not in script and "document.cookie" not in script
    accesses = re.findall(r"window\.localStorage\.\w+", script)
    assert len(accesses) == 3, accesses
    assert script.count("try {") == 2


def test_the_script_moves_focus_only_off_a_collapsing_list():
    """One focus move, to the button of a group the person collapsed while
    focus was in it (tests/sync/test_page_script_focus.py lists it); nothing
    waits to run."""
    script = code(SCRIPT)
    assert re.findall(r"(\w+)\.focus\(", script) == ["button"]
    assert re.search(r"setTimeout|requestAnimationFrame|\.then\(", script) is None


def test_the_sheet_uses_family_tokens_and_data_hooks():
    """Family tokens only and no literal colour; selectors name data
    attributes (and the heading's place), never a class, so the sheet's
    place among a product's sheets does not matter."""
    sheet = code(SHEET)
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", sheet) is None
    assert re.search(r"(?<![\w-])\.[a-zA-Z]", re.sub(r"\d\.\d|\.\d", "", sheet)) is None
    used = set(re.findall(r"var\((--[\w-]+)\)", sheet))
    assert used and all(f"{token}:" in FAMILY for token in used), used
    assert re.findall(r"@media ([\w-]+)", sheet) == ["print"]


def test_motion_is_a_transition_the_family_stops():
    """The chevron turns by a transition only, which the family's
    reduced-motion rule stops (UI-A-007)."""
    assert "transition: transform" in SHEET
    assert "animation" not in code(SHEET)
    assert re.search(
        r"prefers-reduced-motion: reduce\)\s*\{[^}]*transition: none !important",
        FAMILY,
    )


def test_print_shows_collapsed_lists_over_the_family_hidden_rule():
    """The family layer hides every [hidden] element with !important, so the
    print rule that shows every group must be important too (UI-R-008)."""
    assert re.search(r"\[hidden\] \{ display: none !important; \}", FAMILY)
    assert re.search(
        r"@media print\s*\{\s*\[data-nav-collapse\] \[data-nav-group\] > "
        r"\[hidden\] \{ display: block !important; \}",
        code(SHEET),
    )


def test_neither_file_names_a_product():
    """Product-neutral: the shared package belongs to no product or parish."""
    for text in (code(SCRIPT), code(SHEET)):
        assert re.search(r"stewardship|\bsync\b|epiphany|raphael", text, re.I) is None
