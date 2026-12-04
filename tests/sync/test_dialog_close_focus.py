"""A trip-wire: focus after a dialog closes has one owner, sync.js's
focus rule (``returnFocus``, Sync UI spec, "Focus taken away").

A dialog's ``close`` event fires as a later task, after whatever closed
it: a page script that answered (settings.js's follow(), which closes
the dialog and focuses an error summary itself) or the browser (which
may already have put focus back on what had it before the dialog
opened). A second listener that focuses something from ``close`` would
take focus from wherever that put it. So sync.js's close handler is the
only one that gives focus back, by the rule, and page scripts open their
dialogs with ``ParishKitSync.openDialog`` to have it recorded. This
reads every Sync script but sync.js and fails on a ``close`` listener
(``addEventListener("close", …)`` or ``onclose = …``, the function given
inline or by name) that calls ``focus(`` or sync.js's ``refocus(``.
"""

import re
from pathlib import Path

from .test_request_continuations import body_end, code_only

# Every Sync script but sync.js.
ROOT = Path(__file__).resolve().parents[2] / "src" / "parishkit" / "sync"
# The shared family layer's scripts; Sync's pages load theme.js.
FAMILY = ROOT.parent / "ui" / "static"
SCRIPTS = sorted(
    path
    for path in [*ROOT.glob("**/static/**/*.js"), *FAMILY.rglob("*.js")]
    if path.name != "sync.js" and "node_modules" not in path.parts
)

LISTENER = re.compile(
    r"""(?:addEventListener\s*\(\s*["']close["']\s*,|\.onclose\s*=)\s*"""
)
FOCUSES = re.compile(r"(?:\.\s*focus|\brefocus)\s*\(")


def focusing_close_listeners(text):
    """The close listeners in ``text`` (a script) that move focus, as
    "line <n>" strings."""
    code = code_only(text)
    found = []
    for match in LISTENER.finditer(text):
        rest = code[match.end() :]
        named = re.match(r"(\w+)\s*[,)]", rest)
        if rest.startswith("function") or not named:
            opening = code.index("{", match.end())
        else:
            definition = re.search(rf"\bfunction\s+{named.group(1)}\s*\(", code)
            if not definition:
                continue
            opening = code.index("{", definition.end())
        if FOCUSES.search(code[opening : body_end(code, opening)]):
            found.append(f"line {code.count(chr(10), 0, match.start()) + 1}")
    return found


def test_no_page_script_gives_focus_back_from_close():
    """Every Sync script but sync.js leaves focus after a close alone."""
    assert FAMILY / "parishkit" / "theme.js" in SCRIPTS
    problems = [
        f"{path.name}: {each}"
        for path in SCRIPTS
        for each in focusing_close_listeners(path.read_text())
    ]
    assert problems == []


def test_the_check_catches_a_close_listener_that_focuses():
    """The check itself: inline, named and onclose listeners that focus
    are caught; one that only cleans up is not."""
    caught = [
        'dialog.addEventListener("close", function () { link.focus(); });',
        "dialog.addEventListener('close', onClose);\n"
        "function onClose() { if (x) { sync.refocus(button); } }",
        "dialog.onclose = function () { opener.focus({ preventScroll: true }); };",
    ]
    for text in caught:
        assert focusing_close_listeners(text), text
    assert not focusing_close_listeners(
        'dialog.addEventListener("close", function () { form.reset(); });'
    )
