"""Pinned row actions (UI-R-033, #3277), checked as text: the shared sheet and
script, and that every Stewardship table with an Actions column carries the
one marker. The behaviour is checked in the browser
(tests/stewardship/browser/test_pinned_actions.py). That Sync does not load
them yet is pinned in tests/sync/test_static.py.
"""

import re
from pathlib import Path

from test_ui_toggletip import MARKUP_SINKS, code, own_paint

import parishkit.stewardship as stewardship
import parishkit.ui as ui

PACKAGE = Path(stewardship.__file__).parent
STATIC = Path(ui.__file__).parent / "static" / "parishkit"
SCRIPT = (STATIC / "pinned-actions.js").read_text(encoding="utf-8")
SHEET = (STATIC / "pinned-actions.css").read_text(encoding="utf-8")
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")
TEMPLATES = PACKAGE / "accounts/templates/stewardship"

# Tables with an Actions column that does not carry the marker. The held
# emails' cell holds two buttons in words and a line saying why one is
# unavailable, so it would scroll whole in any case, and .table-actions would
# stop that line wrapping.
UNMARKED = {"components/held-email-groups.html"}
ACTIONS = re.compile(r'<th scope="col">\{% translate "Actions" %\}</th>')
MARKED = re.compile(r'class="table-actions\b|\{% table_actions ')


def test_the_shared_files_are_the_familys():
    """Product-neutral, with family tokens alone, nothing that moves and no
    markup written; the script only marks the box and scrolls it."""
    for text in (SCRIPT, SHEET):
        assert re.search(r"stewardship|\bsync\b|epiphany", text, re.I) is None
    sheet = code(SHEET)
    used = set(re.findall(r"var\((--[\w-]+)", sheet))
    used -= {"--actions-position", "--actions-edge"}
    assert used and all(f"{token}:" in FAMILY for token in used), used
    # The one colour not a token's is the row's own, inherited.
    assert own_paint(sheet) == ["background-color: inherit"]
    assert not re.search(r"animation|transition|!important", sheet)
    script = code(SCRIPT)
    assert re.findall(r"toggleAttribute\(\"([\w-]+)", script) == ["data-columns-under"]
    assert MARKUP_SINKS.search(script) is None
    assert not re.search(r"\.style\b|\.focus\(|setTimeout|setAttribute", script)


def test_every_actions_column_carries_the_marker():
    """UI-R-033: .table-actions on a row's last cell is what pins a table's
    actions, so each Admin table with an Actions heading has it, and no
    Stewardship sheet pins a column for one page."""
    found = {
        path.relative_to(TEMPLATES).as_posix(): path.read_text(encoding="utf-8")
        for path in TEMPLATES.rglob("*.html")
    }
    tables = {name: text for name, text in found.items() if ACTIONS.search(text)}
    assert len(tables) >= 12
    unmarked = {name for name, text in tables.items() if not MARKED.search(text)}
    assert unmarked == UNMARKED
    setting = {
        path.name
        for path in PACKAGE.rglob("*.css")
        if re.search(r"--actions-position|data-columns-under", code(path.read_text()))
    }
    assert setting == {"classic-bridge.css"}
