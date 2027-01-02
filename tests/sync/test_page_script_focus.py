"""A trip-wire: no Sync page script gives focus back itself.

Focus that Sync's own code took away (a hold that made the focused
control inert, a modal dialog) goes back by one rule, in sync.js
(``returnFocus``; Sync UI spec, "Focus taken away"), and focus after a
request goes through sync.js (its ``refocus``, or the module pages'
coordinator's ``take``, which calls it). A page script that focused a
control itself on such a path would be a second owner: it would ignore
the rule (focus the person moved since, a control that can't take
focus).

So this reads every Sync script but sync.js, outside comments and
strings, for each of these focus calls:

- ``.focus(`` on anything, and ``.focus.call(`` or ``.focus.apply(``;
- ``["focus"](`` (any quote, spaces allowed), and ``["refocus"](``;
- ``sync.refocus(``, sync.js's own focus, called by a page script.

Each call must be listed in ``ALLOWED`` with its reason: where the
person asked for focus to go somewhere, or where a page script hands
focus after its own request to sync.js. A call not listed fails, and so
does an entry that no longer matches exactly one call in its file (the
list never outlives the code). What it can't see: a focus function
reached through a variable (``var f = el.focus; f.call(el)``) or a
computed name; the browser tests' focus checks cover what a page does.
"""

import re
from pathlib import Path

import pytest

from .test_request_continuations import code_only

ROOT = Path(__file__).resolve().parents[2] / "src" / "parishkit" / "sync"
# The shared family layer's scripts; Sync's pages load theme.js and shell.js.
FAMILY = ROOT.parent / "ui" / "static"
# Every Sync script but sync.js, the one owner.
SCRIPTS = sorted(
    path
    for path in [*ROOT.glob("**/static/**/*.js"), *FAMILY.rglob("*.js")]
    if path.name != "sync.js" and "node_modules" not in path.parts
)
# ``.focus(``, ``.focus.call(``, ``.focus.apply(``; read in code only.
FOCUS = re.compile(r"\.\s*focus\s*(?:\.\s*(?:call|apply)\s*)?\(")
# ``["focus"](`` and ``["refocus"](``: the name is a string, so these are
# read in the text, at a ``[`` that is code (not in a comment or string).
BRACKETED = re.compile(
    r"""\[\s*(["'`])(?:re)?focus\1\s*\]\s*(?:\.\s*(?:call|apply)\s*)?\("""
)
# sync.js's focus, called by a page script.
REFOCUS = re.compile(r"\bsync\s*\.\s*refocus\s*\(")
# Give-backs, as a mutation would add them to a script: each is caught.
GIVE_BACKS = {
    "focus": (
        "\nfunction back(el) {\n  el.focus({ preventScroll: true });\n}\n",
        "el.focus({ preventScroll: true });",
    ),
    "bracketed focus": (
        '\nfunction back(el) {\n  el["focus"]();\n}\n',
        'el["focus"]();',
    ),
    "focus.call": (
        "\nfunction back(el) {\n  HTMLElement.prototype.focus.call(el);\n}\n",
        "HTMLElement.prototype.focus.call(el);",
    ),
    # The page coming back from the back/forward cache: sync.js gives back
    # what each hold took (its focus rule); a page script's own give-back
    # there, even through sync.js's refocus, is a second owner.
    "refocus on parishkit:back": (
        '\ndocument.addEventListener("parishkit:back", function () {\n'
        "  sync.refocus(el);\n});\n",
        "sync.refocus(el);",
    ),
}

# (script, the call's line as written, why the person asked for it)
ALLOWED = [
    (
        "config-form.js",
        "tab.focus();",
        "an arrow key in the tab list moves focus to the tab chosen",
    ),
    (
        "config-form.js",
        'item.querySelector("[data-cf-type]").focus();',
        "the person pressed Add: focus goes to the new item's first field",
    ),
    (
        "config-form.js",
        '(next ? next.querySelector("[data-cf-type]") :'
        ' list.querySelector("[data-cf-add]")).focus();',
        "the person pressed Remove, which goes with its item: focus goes to"
        " the item beside it, else Add",
    ),
    (
        "collection-table.js",
        '(mode === "filter" && all ? all : search).focus();',
        "the person pressed Clear: focus goes to the field it cleared",
    ),
    (
        "collection-table.js",
        "broken.focus();",
        "the person pressed Show broken: focus goes to the filter it set, as"
        " the answer redraws the notice that holds the button",
    ),
    (
        "logs.js",
        "refused[0].focus({ preventScroll: true });",
        "Apply refused in the browser: focus goes to the first field to fix",
    ),
    (
        "wizard.js",
        "summary.focus();",
        "a refused step loads with focus on its error summary (UI-R-015)",
    ),
    (
        "logs.js",
        "sync.refocus(target);",
        "a read the person started from a field (Rows per page) or Show the"
        " first page replaced the viewer, the control with it, and focus fell"
        " to the body: it goes to the control they used, through sync.js",
    ),
    (
        "module-requests.js",
        "sync.refocus(el);",
        "``take``: the coordinator's give-back after a module page request"
        " (``giveFocusBack``), by the focus rule, through sync.js",
    ),
    (
        "module-requests.js",
        "sync.refocus(active);",
        "the acting control still focused when its request ends is focused"
        " again for real (UI-R-010), through sync.js",
    ),
    (
        "picker.js",
        "part(root, name).focus();",
        "the person pressed Change or Try again (to the panel's first field),"
        " Done or Cancel, which closes the panel (to the button that opened"
        " it), or Look up or Done with an ID to finish (to its field)",
    ),
    (
        "picker.js",
        "to.focus();",
        "Down in the filter moves focus to the list",
    ),
    (
        "picker.js",
        "sync.refocus(standIn(root, focused));",
        "a read brought the new list in the place of the last one, and the entry"
        " that had focus went with that: it goes to the same entry in the new"
        " list, else the filter, through sync.js",
    ),
    (
        "picker.js",
        'sync.refocus(part(root, "filter"));',
        "the entry that had focus went with a list of another organization or"
        " credential: it goes to the filter, through sync.js",
    ),
    (
        "settings.js",
        'sync.refocus(opener || document.getElementById("admins-table"));',
        "a confirm dialog's answer replaced the administrators table: focus"
        " goes to the row's control again, else the table, through sync.js",
    ),
    (
        "shell.js",
        "first.focus();",
        "the shared shell's drawer (#2627, UI-R-007), which Sync's pages"
        " load: the person pressed the menu button to open it, so focus goes to"
        " its first control while the page behind it is inert (UI-A-005)",
    ),
    (
        "shell.js",
        "toggle.focus();",
        "the shared shell's drawer: the person closed it (the menu button,"
        " Escape or the scrim), so focus goes back to the menu button,"
        " out of the drawer that has left view",
    ),
    (
        "toggletip.js",
        "if (document.activeElement !== button) button.focus({ preventScroll: true });",
        "the shared toggletip (Logs and Audit load it, #2517): the person"
        " pressed it or Escape, or its note closed around focus: focus is on"
        " its own button",
    ),
    (
        "nav-groups.js",
        "button.focus();",
        "the shared collapsible menu groups (#2685, UI-R-008): the person"
        " collapsed the group that held focus (a press that left focus where"
        " it was, as Safari's does), so focus goes to the group's button"
        " rather than falling out of the menu or the open drawer",
    ),
    (
        "help.js",
        "if (target && target.isConnected) target.focus({ preventScroll: true });",
        "the shared Help panel (Sync's pages don't load it): the person opened"
        " it (its heading, or the section they asked for) or closed it (its"
        " opener, else the Help control)",
    ),
]


def focus_calls(text):
    """Each focus call in ``text`` (a script) outside comments and strings
    (``FOCUS``, ``BRACKETED``, ``REFOCUS``), as its whole line, stripped,
    in the script's order."""
    code = code_only(text)
    lines = text.splitlines()
    starts = [match.start() for match in FOCUS.finditer(code)]
    starts += [match.start() for match in REFOCUS.finditer(code)]
    starts += [
        match.start()
        for match in BRACKETED.finditer(text)
        if code[match.start()] == "["
    ]
    return [lines[code.count("\n", 0, at)].strip() for at in sorted(starts)]


def unexplained(name, text):
    """The calls in script ``name`` that ``ALLOWED`` doesn't list: each
    entry allows one call, so a second call written the same way (a
    give-back copied from an allowed one) is not allowed by it."""
    allowed = [line for script, line, _ in ALLOWED if script == name]
    extra = []
    for line in focus_calls(text):
        if line in allowed:
            allowed.remove(line)
        else:
            extra.append(line)
    return extra


def test_no_page_script_focuses_but_where_the_person_asked():
    """Every focus call in a Sync script but sync.js is listed
    (``ALLOWED``): one the person asked for, or a hand-over to sync.js
    after the script's own request."""
    assert FAMILY / "parishkit" / "theme.js" in SCRIPTS
    problems = [
        f"{path.name}: {line}"
        for path in SCRIPTS
        for line in unexplained(path.name, path.read_text())
    ]
    assert problems == []


def test_every_allowed_call_is_still_there_once():
    """An entry whose call is gone, or now made twice, fails: the list
    names each call the person asks for, no more."""
    texts = {path.name: path.read_text() for path in SCRIPTS}
    for script, line, _ in ALLOWED:
        assert focus_calls(texts[script]).count(line) == 1, (script, line)


@pytest.mark.parametrize("give_back", list(GIVE_BACKS))
@pytest.mark.parametrize("path", SCRIPTS, ids=lambda path: path.name)
def test_the_check_catches_a_give_back_in_each_script(path, give_back):
    """The check itself, on each script: a give-back added anywhere in it
    (``.focus()``, ``["focus"]()`` or ``.focus.call()`` on the control a
    request or a hold left, or sync.js's refocus called when the page
    comes back from the back/forward cache) is caught, and a focus call
    in a comment or a string is not one."""
    added, caught = GIVE_BACKS[give_back]
    text = path.read_text() + added
    assert unexplained(path.name, text) == [caught]
    quiet = (
        path.read_text()
        + "\n// el.focus(); sync.refocus(el);\nvar s = 'el[\"focus\"]()';\n"
    )
    assert unexplained(path.name, quiet) == []
