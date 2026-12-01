"""A trip-wire: every continuation of an in-place request in sync.js runs
only while its request is live (Sync UI spec, "Back from the back/forward
cache").

A request can end before its continuations run: called off by a newer
read, lost when the page came back from the back/forward cache, or (a
Reveal) abandoned when the value was hidden. Whatever of it still
arrives (an answer, a body, a token refresh, the error its aborted fetch
rejects with) must then do nothing at all, or it ends the request a
second time, overwrites its outcome, and takes the busy state off a
newer request on the same form. So in submitInPlace and initReveal every
promise callback (``.then(``, ``.catch(``) is wrapped in the request's
``live(…)``, and the request itself (the function sendFresh calls, which
builds and sends it, perhaps after a token refresh) is a ``live``
function, the only place either calls ``fetch``.

The other promise chains in sync.js belong to no in-place request, each
named in ``OTHERS`` with why; a new chain anywhere else fails until it is
either wrapped or named there.
"""

import re
from pathlib import Path

SYNC_JS = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "parishkit"
    / "sync"
    / "core"
    / "static"
    / "sync"
    / "sync.js"
)

# The functions whose requests have a life: every continuation is live().
REQUESTS = ("submitInPlace", "initReveal")

# The other functions with promise chains, none of them an in-place
# request's continuation.
OTHERS = {
    # The appearance choice saves itself (no form, no line of a request);
    # a save that finishes after the page came back still saved.
    "save",
    # A token refresh, and its retry of a request: ``request`` is the
    # caller's own live function, so a request ended meanwhile sends
    # nothing (checked below).
    "refreshCsrf",
    "sendFresh",
    # A form that submits natively once its token is fresh.
    "initFreshTokenForms",
    # The passive maintenance read: its own newest-read token.
    "revalidate",
    # logs.js's reads (Newer records, the export check): logs.js owns them.
    "read",
}

CHAIN = re.compile(r"\.\s*(?:then|catch)\s*\(")
NAMED = re.compile(r"\bfunction\s+(\w+)\s*\(")


def code_only(text):
    """``text`` with comments and string contents blanked (same length, so
    offsets still hold), for the braces and calls to be read safely."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        two = text[i : i + 2]
        if two in ("//", "/*"):
            end = text.find("\n" if two == "//" else "*/", i + 2)
            end = n if end < 0 else end + (0 if two == "//" else 2)
            for j in range(i, end):
                if out[j] != "\n":
                    out[j] = " "
            i = end
        elif text[i] in "'\"`":
            quote, j = text[i], i + 1
            while j < n and text[j] != quote:
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                if out[k] != "\n":
                    out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def body_end(code, opening):
    """The offset just past the brace that closes the one at ``opening``."""
    depth = 0
    for at in range(opening, len(code)):
        if code[at] == "{":
            depth += 1
        elif code[at] == "}":
            depth -= 1
            if depth == 0:
                return at + 1
    raise AssertionError(f"unbalanced braces from offset {opening}")


def functions(code):
    """Every named function as (name, start, end) of its body."""
    found = []
    for match in NAMED.finditer(code):
        opening = code.index("{", match.end())
        found.append((match.group(1), opening, body_end(code, opening)))
    return found


def innermost(spans, at):
    """The name of the innermost named function holding offset ``at``."""
    holding = [span for span in spans if span[1] <= at < span[2]]
    return min(holding, key=lambda span: span[2] - span[1])[0] if holding else None


def outermost(spans, name):
    """The (start, end) of the function called ``name`` (the first one)."""
    return next((start, end) for each, start, end in spans if each == name)


def problems_in(text):
    """What breaks the rule in ``text`` (sync.js's source), as strings."""
    code = code_only(text)
    spans = functions(code)
    owners = {name: outermost(spans, name) for name in REQUESTS}
    found = []

    def where(at):
        return f"line {code.count(chr(10), 0, at) + 1}"

    def owner(at):
        return next(
            (name for name, (start, end) in owners.items() if start <= at < end), None
        )

    for match in CHAIN.finditer(code):
        rest = code[match.end() :].lstrip()
        name = owner(match.start())
        if name:
            if not rest.startswith("live("):
                found.append(f"{name}, {where(match.start())}: not live()")
        elif innermost(spans, match.start()) not in OTHERS:
            found.append(
                f"{innermost(spans, match.start())}, {where(match.start())}: "
                "a chain outside the requests, not in OTHERS"
            )
    for name, (start, end) in owners.items():
        body = code[start:end]
        request = re.search(r"\bvar\s+request\s*=\s*live\s*\(\s*function\b", body)
        if not request:
            found.append(f"{name}: its request is not a live() function")
            continue
        opening = start + body.index("{", request.end())
        closing = body_end(code, opening)
        for fetch in re.finditer(r"\bfetch\s*\(", body):
            at = start + fetch.start()
            if not opening <= at < closing:
                found.append(f"{name}, {where(at)}: fetch outside its live request")
        if not re.search(r"\bsendFresh\(\s*request\s*\)", body):
            found.append(f"{name}: does not send through sendFresh(request)")
    return found


def test_every_continuation_of_a_request_is_live():
    """sync.js as it is keeps the rule."""
    assert problems_in(SYNC_JS.read_text()) == []


# Each breaks the rule once, on sync.js as it is: a continuation unwrapped
# on each path (the answer, a JSON body, a region's HTML, a network error,
# the request and its retry), a fetch outside the request, Reveal's own.
ALWAYS = "whileLive(function () { return true; }, function () {"
BROKEN = [
    (
        ".then(live(function (response) {\n        if (!response) {",
        ".then((function (response) {\n        if (!response) {",
    ),
    (
        "response.json().then(live(function (data) {",
        "response.json().then((function (data) {",
    ),
    (
        "response.text().then(live(function (html) {",
        "response.text().then((function (html) {",
    ),
    (
        ".catch(live(function () {\n        done();",
        ".catch((function () {\n        done();",
    ),
    (
        "var request = live(function () {\n      var url = action;",
        "var request = " + ALWAYS + "\n      var url = action;",
    ),
    (
        "      return fetch(url, options);\n",
        "      return fetch(url, options);\n    }, null);\n"
        "    fetch(action);\n    live(function () {\n",
    ),
    (
        "jsonOf(response).then(live(function (data) {\n            revealIdle",
        "jsonOf(response).then((function (data) {\n            revealIdle",
    ),
    (
        ".catch(live(function () {\n          revealIdle(form);",
        ".catch((function () {\n          revealIdle(form);",
    ),
    (
        "var request = live(function () {\n        return fetch(",
        "var request = " + ALWAYS + "\n        return fetch(",
    ),
]


def test_the_check_catches_each_unwrapped_continuation():
    """The check itself: each single break of the rule is found, and a
    new chain in some other function too."""
    text = SYNC_JS.read_text()
    for old, new in BROKEN:
        assert text.count(old) == 1, old
        assert problems_in(text.replace(old, new)), new
    assert problems_in(text + "\nfunction later() { go().then(function () {}); }\n")
