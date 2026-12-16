"""The shared drag to reorder (#2995, UI-R-019), checked as text: its script
and its stylesheet. Its behaviour is checked in the browser on the first page
that uses it (tests/stewardship/browser/test_share_options_table.py). That
Sync does not load it is pinned in tests/sync/test_static.py.
"""

import re
from pathlib import Path

from test_ui_toggletip import MARKUP_SINKS, code, own_paint

import parishkit.ui as ui

STATIC = Path(ui.__file__).parent / "static" / "parishkit"
SCRIPT = (STATIC / "reorder.js").read_text(encoding="utf-8")
SHEET = (STATIC / "reorder.css").read_text(encoding="utf-8")
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")


def test_the_script_writes_no_markup_and_takes_no_finger():
    """UI-S-001 and UI-R-019: it writes no markup, and a finger's press on a
    handle is left to scroll the page."""
    script = code(SCRIPT)
    assert MARKUP_SINKS.search(script) is None
    assert 'event.pointerType === "touch") return;' in script
    # It moves rows and says so to the page; it sends and stores nothing.
    assert re.search(r"fetch\(|Storage|XMLHttpRequest|\.submit\(", script) is None


def test_neither_file_names_a_product():
    """Product-neutral: the shared package belongs to no product or parish."""
    for text in (SCRIPT, SHEET):
        assert re.search(r"stewardship|\bsync\b|epiphany", text, re.I) is None


def test_the_sheet_has_no_colour_token_or_motion_of_its_own():
    """Only family tokens and the product's accent, none declared here, and
    nothing that slides or fades (UI-A-007); only its own hooks."""
    sheet = code(SHEET)
    # The dots are drawn in the handle's own text colour, and forced colours
    # give them the system's.
    drawn = [found for found in own_paint(sheet) if "currentColor" not in found]
    assert drawn == ["color: CanvasText"]
    assert re.findall(r"(?:^|[;{\s])(--[\w-]+)\s*:", sheet) == []
    used = set(re.findall(r"var\((--[\w-]+)\)", sheet))
    mine = {token for token in used if not token.startswith("--accent")}
    assert mine and all(f"{token}:" in FAMILY for token in mine), used
    assert not re.search(r"animation|transition|url\(", sheet)
    for selector in re.findall(r"(?:^|[{}])\s*([^{}@]+)\{", sheet):
        for part in selector.split(","):
            assert re.match(r"\s*(\[data-reorder|\.reorder-handle\b)", part), part


def test_the_hooks_are_new():
    """Loading the sheet restyles nothing else."""
    assert "reorder" not in FAMILY
