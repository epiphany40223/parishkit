"""A trip-wire: only sync.js writes Sync's status lines and draws a
control's reasons (Sync UI spec, "Status lines").

sync.js draws every status line from its controls' reasons and its last
outcome, through one renderer; a page script says an outcome with
ParishKitSync.say (or moves one with moveOutcome) and changes a reason
with addReason and removeReason, which also make the control unavailable
(aria-disabled). A script that wrote a line's text or outcome itself, made
a control unavailable itself, or forced a redraw by removing
data-shown-reason (which sync.js derives), would fight the renderer: its
words would vanish at the next draw, or stay after the reason they
describe had gone.

What counts as a line: an element in a Sync template with the class
``status-line`` or ``role="status"``, a line's outcome or reason part
(``data-line-part``) or a line drawn in parts (``data-line-parts``), and
every element a control names
as the line its reasons go on (``data-reason-line``), its request's line
(``data-inplace-status``) or a description that says why it is
unavailable (an ``aria-describedby`` id ending in ``-reason``, such as
Clear filters' ``lf-clear-reason``). Their ids are read from the
templates, a templated part (``ct-status-{{ table.key }}``) standing for
any text. The check reads every Sync script but sync.js, and fails on:

- any mention of ``data-shown-reason`` (or its ``dataset`` name,
  ``shownReason``);
- any ``setAttribute``, ``removeAttribute`` or ``toggleAttribute`` of
  ``aria-disabled``, or assignment to ``ariaDisabled``: a control is made
  unavailable through a reason, whatever it is called;
- a write to a line (an assignment, ``=`` or ``+=``, to textContent,
  innerHTML, innerText, outerHTML or className; a call of
  insertAdjacentText, insertAdjacentHTML, prepend, append, appendChild or
  replaceChildren; a ``setAttribute``, ``removeAttribute`` or
  ``toggleAttribute`` of data-outcome, data-outcome-kind or class; a
  ``dataset.outcome…`` write; a classList change) whose receiver is a
  line: named like one (``line``, ``…Line``, ``status…``), found by a
  line's id (``getElementById("cf-status")``,
  ``querySelector("#ct-status-…")``, ``getElementById("ct-status-" +
  key)``), sync.js's ``statusLineOf(…)`` or ``reasonLineOf(…)``, or a
  variable set from one of those, whatever it is called (``var el =
  document.getElementById("cf-status")``).

Being read, the check can be got round (a line reached some way it
doesn't follow); the browser tests' runtime trip-wire
(``tests/sync/browser/conftest.py``) catches what a page actually does.

So a variable for something else (a field's error message) is named for
what it is (``error``), and a line is only ever reached through sync.js.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "src" / "parishkit" / "sync"
# The shared family layer's scripts; Sync's pages load theme.js.
FAMILY = ROOT.parent / "ui" / "static"
SCRIPTS = sorted(
    path
    for path in [*ROOT.glob("**/static/**/*.js"), *FAMILY.rglob("*.js")]
    if path.name != "sync.js" and "node_modules" not in path.parts
)

# An element tag with the status-line class or the status role, or a
# line's part, or a line drawn in parts.
STATUS_TAG = re.compile(
    r'<[a-z]+\b[^>]*(?:class="[^"]*\bstatus-line\b[^"]*"|role="status"'
    r"|\bdata-line-parts?\b)[^>]*>"
)
ID = re.compile(r'\bid="([^"]+)"')
# The lines a control names: its reasons', its request's, a description
# that says why it is unavailable.
NAMED = re.compile(r'\b(?:data-reason-line|data-inplace-status)="([^"]+)"')
DESCRIBED = re.compile(r'\baria-describedby="([^"]+)"')
TEMPLATED = re.compile(r"\{\{.*?\}\}|\{%.*?%\}")

# What a write is made on: names, member and index steps, and calls whose
# arguments may hold anything (``getElementById("ct-status-" + key)``).
RECEIVER = (
    r"(?P<receiver>(?:[\w$.\[\]#-]|\((?:[^()]|\([^()]*\))*\)"
    r"|\"[^\"]*\"|'[^']*')+?)\s*\.\s*"
)
ATTRIBUTE = r"(?:setAttribute|removeAttribute|toggleAttribute)\s*\(\s*[\"']"
# A text, class or outcome write to ``receiver``.
WRITE = re.compile(
    RECEIVER + r"(?:(?:textContent|innerHTML|innerText|outerHTML|className)"
    r"\s*\+?=(?!=)"
    r"|(?:insertAdjacentText|insertAdjacentHTML|prepend|append|appendChild"
    r"|replaceChildren)\s*\("
    r"|" + ATTRIBUTE + r"(?:data-outcome|class[\"'])"
    r"|dataset\s*(?:\.\s*outcome|\[\s*[\"']outcome)"
    r"|classList\s*\.\s*(?:add|remove|toggle|replace)\s*\()"
)
# Making a control (un)available directly.
UNAVAILABLE = re.compile(
    r"\.\s*(?:" + ATTRIBUTE + r"aria-disabled|ariaDisabled\s*=(?!=))"
)
# What sync.js alone derives: the reason a control shows.
SHOWN_REASON = re.compile(r"data-shown-reason|\bshownReason\b")
LINE_NAME = re.compile(r"^(?:line|\w*Line|status\w*)$")
LINE_CALL = re.compile(r"\b(?:statusLineOf|reasonLineOf)\s*\(")
# ``var|let|const name = <expression>``, up to the end of the statement.
ALIAS = re.compile(r"\b(?:var|let|const)\s+(\w+)\s*=\s*([^;]+);")


def line_ids():
    """Each line's id in the Sync templates, as a regex (a templated part
    matches any text)."""
    found = set()
    for template in ROOT.glob("**/templates/**/*.html"):
        text = template.read_text()
        for tag in STATUS_TAG.findall(text):
            match = ID.search(tag)
            if match:
                found.add(match.group(1))
        found.update(NAMED.findall(text))
        for described in DESCRIBED.findall(text):
            # A templated id may hold spaces ({% if %}): split outside them.
            for each in re.split(r"\s+(?![^{]*[%}]})", described):
                if each.endswith("-reason") or each.endswith("-reason }}"):
                    found.add(each)
    patterns = set()
    for each in found:
        parts = TEMPLATED.split(each)
        patterns.add(".*".join(re.escape(part) for part in parts))
    return re.compile(r"^(?:" + "|".join(sorted(patterns)) + r")$")


def names_a_line(expression, ids):
    """Whether ``expression`` reaches a line: by sync.js's helpers, or by
    a line's id in a string."""
    quoted = re.findall(r"[\"']#?([^\"'\s]+)[\"']", expression)
    return bool(LINE_CALL.search(expression)) or any(ids.match(q) for q in quoted)


def writes_to_lines(text, ids):
    """The writes in ``text`` to a status line, and every direct change of
    aria-disabled, as "<line number>: <code>"."""
    aliases = {
        name
        for name, expression in ALIAS.findall(text)
        if names_a_line(expression, ids)
    }
    found = []
    for match in WRITE.finditer(text):
        receiver = match.group("receiver")
        name = re.split(r"[.\])]", receiver.rstrip(")"))[-1] or receiver
        if LINE_NAME.match(name) or name in aliases or names_a_line(receiver, ids):
            found.append((match.start(), match.group(0).strip()))
    for match in UNAVAILABLE.finditer(text):
        found.append((match.start(), match.group(0).strip()))
    return [f"{text.count(chr(10), 0, at) + 1}: {code}" for at, code in sorted(found)]


def test_the_rule_finds_the_lines():
    """The templates' lines are found (the rule has something to check),
    the templated ones as patterns, and the reason descriptions with
    them; other descriptions (help, errors) are not lines."""
    ids = line_ids()
    for each in (
        "cf-status",
        "ct-status-rules",
        "switch-status-fake-module",
        "lf-clear-reason",
        "lf-status",
        "rev-reload-reason",
        "cf-status-outcome",
        "cf-status-reason",
        "logs-page-status-reason",  # a part no control names
        "switch-status-fake-module-reason",
    ):
        assert ids.match(each), each
    assert ids.match("lf-step-help")  # Step's reasons are said there
    assert not ids.match("f-retries-error")
    assert not ids.match("s-kind-help")
    assert SCRIPTS, "no Sync scripts found"
    assert FAMILY / "parishkit" / "theme.js" in SCRIPTS


CAUGHT = [
    "line.textContent = text;",
    'line.textContent += "x";',
    "statusLine.innerHTML = '';",
    "line.outerHTML = '<p></p>';",
    'line.insertAdjacentText("beforeend", "x");',
    'line.insertAdjacentHTML("beforeend", "<b>x</b>");',
    "line.prepend(icon);",
    "line.append(icon);",
    "doneLine.replaceChildren();",
    'line.setAttribute("data-outcome", "Saved.");',
    "line.removeAttribute('data-outcome-kind');",
    'line.classList.add("status-ok");',
    'statusLineOf(control).textContent = "x";',
    'reasonLineOf(control).append("x");',
    'document.getElementById("cf-status").textContent = "x";',
    "document.querySelector('#ct-status-rules').append(icon);",
    'var el = document.getElementById("cf-status"); el.textContent = "x";',
    'const words = document.getElementById("lf-clear-reason"); words.append("x");',
    'document.getElementById("lf-clear-reason").textContent = "Filters.";',
    'clear.setAttribute("aria-disabled", "true");',
    "clear.removeAttribute('aria-disabled');",
    'document.getElementById("ct-status-" + key).textContent = "x";',
    'document.getElementById("ct-status-" + table.getAttribute("ct")).append("x");',
    'line.className = "status-line status-ok";',
    'line.setAttribute("class", "status-line");',
    "line.removeAttribute('class');",
    'line.toggleAttribute("data-outcome", true);',
    'line.dataset.outcome = "Saved.";',
    'line.dataset.outcomeKind = "ok";',
    "delete line.dataset.outcome;",
    'line.dataset["outcome"] = "Saved.";',
    'clear.toggleAttribute("aria-disabled", true);',
    "clear.ariaDisabled = 'true';",
    'document.getElementById("cf-status-reason").textContent = "x";',
    'document.getElementById("cf-status-outcome").append("x");',
    'document.getElementById("switch-status-" + name + "-reason").textContent = "";',
]


def test_the_check_catches_what_it_forbids():
    """The check itself: each forbidden write is caught, the allowed ones
    are not."""
    ids = line_ids()
    for text in CAUGHT:
        assert writes_to_lines(text, ids), text
    allowed = [
        "error.textContent = '';",
        "line.textContent === request.said",
        'sync.say(document.getElementById("cf-status"), "")',
        "count.textContent = rows.length + ' selected';",
        'var el = document.getElementById("f-retries-error"); el.textContent = "";',
        'button.getAttribute("aria-disabled") === "true"',
        'go.classList.toggle("btn-danger", discards);',
        'line.insertAdjacentElement("afterend", first);',
        'svg.setAttribute("class", "icon");',
        'spinner.className = "spinner";',
        'save.toggleAttribute("data-inactive", !changed);',
        'button.ariaDisabled === "true"',
        'document.getElementById("f-" + key + "-error").textContent = "";',
    ]
    for text in allowed:
        assert not writes_to_lines(text, ids), text
    for text in (
        "el.dataset.shownReason = 'busy';",
        'el.removeAttribute("data-shown-reason");',
    ):
        assert SHOWN_REASON.search(text), text


def test_no_script_but_sync_js_writes_a_line_or_a_reason():
    """Every Sync script but sync.js leaves status lines and reasons to
    sync.js, with no exceptions."""
    ids = line_ids()
    problems = []
    for path in SCRIPTS:
        text = path.read_text()
        if SHOWN_REASON.search(text):
            problems.append(f"{path.name}: mentions data-shown-reason")
        problems += [f"{path.name}:{each}" for each in writes_to_lines(text, ids)]
    assert not problems, "\n".join(problems)


# ---- One shape for lines; no reason's words in a live region -----------------
#
# UI-R-013: a control's reason is its description (aria-describedby), read
# when the control is reached, not an announcement. An outcome is news:
# a polite live region announces it (UI-R-010). So no reason's words may
# be drawn inside a live region (role="status", aria-live), or every
# reason that comes and goes (another change out: "Wait for the current
# change to finish.") is announced. Every status line has one shape, two
# parts (data-line-parts): its outcome part, the live region, and its
# reason part, not live, where sync.js draws its controls' reasons; it
# draws no line without them, saying so on the console (the browser
# tests' net). This reads the templates, on every Sync page:
#
# - every element with the status-line class is a line in two parts, or
#   holds only such lines (Logs' filters line holds two);
# - every line a control names for its reasons or its request
#   (data-reason-line, data-inplace-status; one of a line's parts stands
#   for its line) is in two parts, and so is the line of every control
#   the server draws with a reason (data-unavailable) or marks as a
#   module page action (data-cf-action), however it names it;
# - every line holds its reasons (its reason part) outside any live
#   region;
# - a line in two parts is not live itself, and has exactly one outcome
#   part, live, and one reason part, not live;
# - aria-describedby never names a whole line: its reason part is the
#   description (an outcome part may be named as well, as Undo is
#   described by what it undoes), but for a field's help line
#   (data-hint), whose words, help or reason, are all the field's.

LIVE = re.compile(r'\brole="status"|\baria-live="(?!off)')
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta"}
VOID |= {"source", "track", "wbr"}


class Elements(HTMLParser):
    """Each element of a template with an id, as {id: (attrs, live, in
    live, parted line's id or None)}; also the names controls give lines
    (``named``) and their aria-describedby ids (``described``). Django's
    tags are text to the parser, so an element is found whichever branch
    draws it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.found = [], {}
        self.named, self.described = set(), set()
        # Each control the server draws with a reason, or a module page's
        # action: (its id, the ids it names for a line, in order).
        self.reasoned = []
        # Each element with the status-line class: (its id, whether it is
        # in two parts, whether it holds a line in two parts).
        self.classed = []

    def handle_starttag(self, tag, attrs):
        """Notes the element, then opens it (void elements never open)."""
        raw = dict((name, value or "") for name, value in attrs)
        text = " ".join(f'{name}="{value}"' for name, value in raw.items())
        live = bool(LIVE.search(text))
        within = any(each["live"] for each in self.stack)
        parted = next(
            (each["id"] for each in reversed(self.stack) if each["parts"]), None
        )
        if "id" in raw:
            self.found[raw["id"]] = (raw, live, within, parted)
        for name in ("data-reason-line", "data-inplace-status"):
            self.named.update(split_ids(raw.get(name, "")))
        self.described.update(split_ids(raw.get("aria-describedby", "")))
        if tag != "form" and ("data-unavailable" in raw or "data-cf-action" in raw):
            names = [
                each
                for name in ("data-reason-line", "data-inplace-status")
                for each in split_ids(raw.get(name, ""))
            ]
            names += split_ids(raw.get("aria-describedby", ""))
            self.reasoned.append((raw.get("id", tag), names))
        if "data-line-parts" in raw:
            for each in self.stack:
                each["holds"] = True
        if tag not in VOID:
            entry = {"tag": tag, "id": raw.get("id"), "live": live}
            entry["parts"] = "data-line-parts" in raw
            entry["classed"] = bool(re.search(r"\bstatus-line\b", raw.get("class", "")))
            entry["holds"] = False
            self.stack.append(entry)

    def handle_endtag(self, tag):
        """Closes the innermost open ``tag`` (a stray end tag is ignored),
        noting each status-line element it closes."""
        for at in range(len(self.stack) - 1, -1, -1):
            if self.stack[at]["tag"] == tag:
                for each in self.stack[at:]:
                    if each["classed"]:
                        self.classed.append((each["id"], each["parts"], each["holds"]))
                del self.stack[at:]
                return


def split_ids(value):
    """The ids in an id-list attribute, a templated id kept whole and a
    template tag (``{% if %}``) a boundary between ids."""
    value = re.sub(r"\{%.*?%\}", " ", value)
    return [each for each in re.split(r"\s+(?![^{]*[%}]})", value) if each]


def reasons_in_live_regions(texts):
    """The ways ``texts`` (template texts by path) draw a line in other
    than its one shape, or let a reason's words be drawn in a live region,
    as "<id>: <why>" strings; with every line a control names, so a caller
    can see the check has something to check."""
    problems, lines = [], set()
    parsers = {}
    for path, text in texts.items():
        parser = Elements()
        parser.feed(text)
        parser.includes = set(INCLUDE.findall(text))
        parsers[path] = parser
    for path, parser in parsers.items():
        # A line one template draws may be described by a control a
        # template it includes, or one including it, draws (a table's
        # rows, included in its collection's template).
        name = template_name(path)
        parser.near = set(parser.described)
        for other_path, other in parsers.items():
            if template_name(other_path) in parser.includes or name in other.includes:
                parser.near |= other.described
    for parser in parsers.values():
        found = parser.found
        for each, parts, holds in parser.classed:
            if not parts and not (each is None and holds):
                problems.append(f"{each}: a status line in one part")
        for control, names in parser.reasoned:
            known = [name for name in names if name in found]
            if names and not known:
                continue  # its line is another template's
            if not any(
                "data-line-parts" in found[name][0] or found[name][3] for name in known
            ):
                problems.append(f"{control}: no line in two parts for its reasons")
        for each in sorted(parser.named | parser.described):
            if each not in found:
                continue  # an element drawn by a script, or another template's
            raw, live, within, parted = found[each]
            line = parted if "data-line-part" in raw and parted else each
            lines.add(line)
            if each in parser.named and "data-line-parts" not in found[line][0]:
                problems.append(f"{line}: a status line in one part")
            holder = line
            if "data-line-parts" in found[line][0]:
                holder = next(
                    (
                        part
                        for part, (attrs, *_, owner) in found.items()
                        if owner == line and attrs.get("data-line-part") == "reason"
                    ),
                    line,
                )
            _, live, within, _ = found[holder]
            if live or within:
                problems.append(f"{line}: its reasons are drawn in a live region")
        for line, (raw, live, within, _) in found.items():
            if "data-line-parts" not in raw:
                continue
            kinds = [
                (attrs.get("data-line-part"), part_live)
                for attrs, part_live, _, owner in found.values()
                if owner == line and attrs.get("data-line-part")
            ]
            if live or within:
                problems.append(f"{line}: a line in two parts is live itself")
            if sorted(kinds) != [("outcome", True), ("reason", False)]:
                problems.append(f"{line}: its parts are {sorted(kinds)}")
            if line in parser.near and "data-hint" not in raw:
                problems.append(f"{line}: described by the line, not its reason part")
    return sorted(problems), lines


def test_no_reason_is_ever_drawn_in_a_live_region():
    """Every Sync page, and every page the browser tests draw, has its
    status lines in two parts, and lets no control's reasons be drawn
    inside a live region, a line that also says outcomes included (review
    r8 #2: History's rev-reload-reason and the damaged config's
    reset-open-reason were role="status"; review r9 L4: the configuration
    form's, the confirm dialogs' and the switch's lines were; review r10:
    some lines were still in one part)."""
    problems, lines = reasons_in_live_regions(template_texts())
    assert problems == []
    # The browser tests' own pages draw their lines in the one shape too.
    fixtures = Path(__file__).resolve().parent / "templates"
    texts = {path: path.read_text() for path in fixtures.glob("**/*.html")}
    assert texts
    assert reasons_in_live_regions(texts)[0] == []
    for each in (
        "rev-reload-reason",
        "reset-open-reason",
        "lf-step-help",
        "cf-status",
        "ct-dialog-status-{{ table.key }}",
        "switch-status-{{ module.name }}",
        "add-status",
        "lf-status",
    ):
        assert each in lines, each


def template_texts():
    """Every Sync template's text, by path."""
    return {path: path.read_text() for path in ROOT.glob("**/templates/**/*.html")}


# A template's {% include %} of another, by the name it is loaded by.
INCLUDE = re.compile(r"""\{%\s*include\s+["']([^"']+)["']""")


def template_name(path):
    """The name a template at ``path`` is loaded by: its path under its
    templates directory ("sync/modules/table.html")."""
    parts = Path(path).parts
    return "/".join(parts[len(parts) - parts[::-1].index("templates") :])


def mutated(name, changes):
    """The templates, with each (old, new) of ``changes`` made (``old``
    found once) in ``name``."""
    texts = template_texts()
    path = next(path for path in texts if path.name == name)
    text = texts[path]
    for old, new in changes:
        assert text.count(old) == 1, (name, old)
        text = text.replace(old, new)
    return {**texts, path: text}


# (template, [(markup as drawn, as a mutation would draw it)], the problem)
MUTATIONS = [
    (
        "history.html",
        [
            (
                'id="rev-reload-reason" data-line-parts>',
                'id="rev-reload-reason" data-line-parts role="status">',
            )
        ],
        "rev-reload-reason: its reasons are drawn in a live region",
    ),
    (
        "history.html",
        [
            (
                'id="rev-reload-reason" data-line-parts>',
                'id="rev-reload-reason" data-line-parts aria-live="polite">',
            )
        ],
        "rev-reload-reason: its reasons are drawn in a live region",
    ),
    (  # Revert's reserved line drawn in one part again (review r10 Run 1)
        "history.html",
        [
            (
                '<p class="status-line" id="rev-reload-reason" data-line-parts>'
                '<span class="status-words"><span id="rev-reload-reason-outcome" '
                'data-line-part="outcome" role="status"></span>'
                '<span id="rev-reload-reason-reason" data-line-part="reason">'
                "</span></span></p>",
                '<p class="status-line" id="rev-reload-reason"></p>',
            ),
        ],
        "rev-reload-reason: a status line in one part",
    ),
    (  # the table's reason line, which a script owns, in one part again
        "collection.html",
        [
            (
                'id="ct-reason-{{ table.key }}" data-ct-reason data-reason-owner '
                "data-line-parts>",
                'id="ct-reason-{{ table.key }}" data-ct-reason data-reason-owner>',
            ),
        ],
        "ct-reason-{{ table.key }}: a status line in one part",
    ),
    (  # Previous's reason, which the server draws, in one part again
        "history.html",
        [
            (
                '<span id="rev-page-reason" data-line-parts>',
                '<span id="rev-page-reason">',
            ),
            (
                'aria-describedby="rev-page-reason-reason">Previous',
                'aria-describedby="rev-page-reason">Previous',
            ),
        ],
        "rev-previous: no line in two parts for its reasons",
    ),
    (  # the appearance line in one part again
        "base.html",
        [
            (
                'id="appearance-status" data-appearance-status data-line-parts>',
                'id="appearance-status" data-appearance-status>',
            ),
        ],
        "appearance-status: a status line in one part",
    ),
    (  # the form's line made live again, around both its parts
        "form.html",
        [
            (
                'id="cf-status" data-line-parts>',
                'id="cf-status" data-line-parts role="status">',
            )
        ],
        "cf-status: its reasons are drawn in a live region",
    ),
    (  # a confirm dialog's line drawn in one part again, live, as before
        "table.html",
        [
            (
                '<p class="status-line cf-status cf-dialog-status" '
                'id="ct-dialog-status-{{ table.key }}" data-line-parts>'
                '<span class="status-words">'
                '<span id="ct-dialog-status-{{ table.key }}-outcome" '
                'data-line-part="outcome" role="status"></span>'
                '<span id="ct-dialog-status-{{ table.key }}-reason" '
                'data-line-part="reason"></span></span></p>',
                '<p class="status-line cf-status cf-dialog-status" '
                'id="ct-dialog-status-{{ table.key }}" role="status"></p>',
            ),
            (
                'aria-describedby="ct-dialog-status-{{ table.key }}-reason"',
                'aria-describedby="ct-dialog-status-{{ table.key }}"',
            ),
        ],
        "ct-dialog-status-{{ table.key }}: its reasons are drawn in a live region",
    ),
    (  # the switch's live region moved onto its reason part
        "switch.html",
        [
            (
                'data-line-part="outcome" role="status"></span>'
                '<span id="switch-status-{{ module.name }}-reason" '
                'data-line-part="reason">',
                'data-line-part="outcome"></span>'
                '<span id="switch-status-{{ module.name }}-reason" '
                'data-line-part="reason" role="status">',
            )
        ],
        "switch-status-{{ module.name }}: its reasons are drawn in a live region",
    ),
    (  # the switch's choices described by its whole line, outcome and all
        "switch.html",
        [
            (
                "<fieldset{% if module.upgrade_error or module.on_unavailable %}"
                ' aria-describedby="',
                '<fieldset aria-describedby="switch-status-{{ module.name }} ',
            )
        ],
        "switch-status-{{ module.name }}: described by the line, not its reason part",
    ),
    (  # Save described by its whole line
        "form.html",
        [
            (
                'id="cf-save" type="submit" aria-describedby="cf-status-reason"',
                'id="cf-save" type="submit" aria-describedby="cf-status"',
            )
        ],
        "cf-status: described by the line, not its reason part",
    ),
    (  # a locked row's Duplicate described by the table's whole line, a
        # line another template (the collection's) draws
        "table.html",
        [
            (
                'aria-describedby="ct-reason-{{ table.key }}-reason"'
                ' aria-label="Duplicate',
                'aria-describedby="ct-reason-{{ table.key }}" aria-label="Duplicate',
            )
        ],
        "ct-reason-{{ table.key }}: described by the line, not its reason part",
    ),
]


@pytest.mark.parametrize(
    "mutation", MUTATIONS, ids=lambda each: f"{each[0]}:{each[2].split(':')[0]}"
)
def test_the_live_region_check_catches_a_reason_in_one(mutation):
    """The check itself: each way of putting a reason in a live region
    back, or a line in one part, or a description naming a whole line, is
    found: on a reasons-only line, the form's line, a confirm dialog's
    line, the switch's line, the table's owned line, a server-drawn
    reason and the appearance line."""
    name, changes, problem = mutation
    problems, _ = reasons_in_live_regions(mutated(name, changes))
    assert problem in problems, problems
