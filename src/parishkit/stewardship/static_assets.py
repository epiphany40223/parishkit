"""Build public static assets without loading deployment secrets or a database."""

import gzip
import os
import secrets
import string
from importlib import import_module
from pathlib import Path, PurePosixPath

from parishkit.config import ConfigError

from .runtime_paths import private_directory

# Text types worth compressing (#3095). Images and fonts are already
# compressed, and a sidecar for them would only cost disk.
COMPRESSIBLE_SUFFIXES = frozenset({".css", ".js", ".svg", ".json", ".txt", ".html"})
# Below this a file fits in a packet or two either way.
COMPRESS_MIN_BYTES = 1024
# The first-party scripts and stylesheets whose whole-line comments are
# blanked before they ship (#3109): Stewardship's own and the shared family
# layer's. Third-party files (allauth's ``account/``, anything under a
# ``vendor/`` folder, any ``.min`` bundle) always ship exactly as published.
STRIPPED_NAMESPACES = frozenset({"stewardship", "parishkit"})
STRIPPED_SUFFIXES = frozenset({".js", ".css"})
# Comments that mean something to a tool or a licence: kept whole.
KEPT_COMMENT_MARKS = ("@license", "@preserve")
# Words after which a ``/`` may start a regular expression, or that this
# reader does not try to tell apart: every reserved word and every word
# that is a keyword in some places (``of``, ``await``, ``yield``, ``let``).
# After any other name a ``/`` divides. Too many words here costs only a
# second reading of the line; too few could hide one (#3109 review H1).
# fmt: off
KEYWORDS = frozenset({
    "as", "async", "await", "break", "case", "catch", "class", "const",
    "continue", "debugger", "default", "delete", "do", "else", "enum",
    "export", "extends", "false", "finally", "for", "from", "function", "get",
    "if", "implements", "import", "in", "instanceof", "interface", "let",
    "new", "null", "of", "package", "private", "protected", "public", "return",
    "set", "static", "super", "switch", "target", "this", "throw", "true",
    "try", "typeof", "var", "void", "while", "with", "yield",
})
# fmt: on
# The last characters of the tokens after which a ``/`` can only start a
# regular expression: each operator and opening bracket expects a value
# next. ``+`` and ``-`` are not here (they may end ``++`` or ``--``, after
# which a ``/`` may divide), nor are ``)``, ``}`` and ``.``.
OPERATOR_ENDS = frozenset("=([{,;!~?:&|^%*<>")
# An ASCII name or number; any other character leaves the token unread.
ASCII_WORD = frozenset(string.ascii_letters + string.digits + "_$")
# What one file may cost the reader, in characters scanned: this many per
# character of the file, plus a floor. Ordinary code costs about two (each
# "/" walked both ways for a few characters); past this a file ships whole
# rather than hold up collect-static (#3109 review M1).
WORK_PER_CHARACTER = 64
WORK_FLOOR = 100_000


class _Unsure(Exception):
    """The reader cannot be sure how a line reads: the file ships whole."""


class _Budget:
    """The characters the reader may scan in one file (``WORK_*``).

    ``spent`` counts what it has scanned so far, so tests can assert the
    work a file took rather than time it on a busy runner (#3394).
    """

    def __init__(self, size):
        self.limit = WORK_PER_CHARACTER * size + WORK_FLOOR
        self.spent = 0

    def spend(self, amount):
        """Count ``amount`` characters scanned; past the budget, unsure."""
        self.spent += amount
        if self.spent > self.limit:
            raise _Unsure


def strips(name):
    """Whether collect-static blanks comment lines in static file ``name``.

    ``name`` is the file's path in the collected tree, as ``{% static %}``
    knows it (``stewardship/family-v1.js``).
    """
    path = PurePosixPath(name)
    return (
        path.parts[0] in STRIPPED_NAMESPACES
        and path.suffix in STRIPPED_SUFFIXES
        and "vendor" not in path.parts[:-1]
        and ".min" not in path.suffixes
    )


def _kept(comment):
    """Whether a whole comment must ship: a licence, or a tool's directive.

    ``/*!`` is the usual mark of a licence block; ``//#``, ``//@`` and
    ``/*#`` start a source-map or similar directive.
    """
    return comment.startswith(("/*!", "/*#", "//#", "//@")) or any(
        mark in comment for mark in KEPT_COMMENT_MARKS
    )


def _quoted_end(code, start):
    """The index just past the string literal opening at ``start``.

    None when the line ends first without a backslash: a string cannot
    span lines, so that reading of the line is impossible. A backslash
    that ends the line continues the string onto the next one, which this
    reader does not follow, so it is unsure (``_Unsure``), not impossible.
    """
    quote, index = code[start], start + 1
    while index < len(code):
        if code[index] == "\\":
            if index + 1 == len(code):
                raise _Unsure
            index += 2
        elif code[index] == quote:
            return index + 1
        else:
            index += 1
    return None


def _regex_end(code, start):
    """The index just past the regular expression literal opening at
    ``start`` (its flags too), or None when the line ends first: a regular
    expression cannot span lines, so that reading is impossible."""
    index, in_class = start + 1, False
    while index < len(code):
        char = code[index]
        if char == "\\":
            index += 1
        elif char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            index += 1
            while index < len(code) and _word_char(code[index]):
                index += 1
            return index
        index += 1
    return None


def _url_end(code, start):
    """In a stylesheet, the index just past an unquoted ``url(…)`` whose text
    starts at ``start``, or ``start`` itself when the URL is quoted (the walk
    reads that string). Unsure when the line ends first. An unquoted URL may
    hold ``/*`` or a quote that opens no comment or string.
    """
    index = start
    while index < len(code) and code[index] in " \t":
        index += 1
    if code[index : index + 1] in ("'", '"'):
        return start
    while index < len(code):
        if code[index] == "\\":
            index += 1
        elif code[index] == ")":
            return index + 1
        index += 1
    raise _Unsure


def _word_char(char):
    """Whether ``char`` continues a regular expression's flags."""
    return char.isalnum() or char in "_$\\" or ord(char) > 127


def _read(code, index, state, *, script, budget):
    """Read one way through ``code`` from ``index`` in lexical ``state``.

    Returns ``("end", state)`` at the end of the line, ``("fork", index,
    state)`` at a ``/`` that may divide or start a regular expression (the
    caller reads on both ways), or ``("dead",)`` when this reading cannot be
    valid code (a string or regular expression the line does not close, or
    a ``}`` with no ``{``). Raises ``_Unsure`` for what this reader does not
    follow: a string continued with a backslash, a ``/*`` the line does not
    close, an HTML-like comment (``<!--``, ``-->``), or, in a stylesheet, a
    ``url(`` the line does not close.

    ``state`` is ``(in_template, holes, depth)``: ``in_template`` is True
    inside a template literal's text, ``holes`` holds, for each open
    ``${``, the brace ``depth`` that closes it. A stylesheet has strings,
    ``/* … */`` comments, unquoted ``url(…)`` and backslash escapes only.
    """
    in_template, holes, depth = state
    holes = list(holes)
    start = index
    try:
        while index < len(code):
            char = code[index]
            if in_template:
                if char == "\\":
                    index += 1
                elif char == "`":
                    in_template = False
                elif code.startswith("${", index):
                    holes.append(depth)
                    in_template, depth = False, depth + 1
                    index += 1
                index += 1
                continue
            if char == "\\" and not script:
                # A CSS escape: the next character is part of a name, so
                # an escaped quote or "/" opens no string or comment.
                index += 2
                continue
            if char in "'\"":
                end = _quoted_end(code, index)
                if end is None:
                    index = len(code)
                    return ("dead",)
                index = end
                continue
            if code.startswith("/*", index):
                close = code.find("*/", index + 2)
                if close < 0:
                    raise _Unsure
                index = close + 2
                continue
            if not script:
                if code[index : index + 4].lower() == "url(":
                    index = _url_end(code, index + 4)
                else:
                    index += 1
                continue
            if code.startswith("//", index):
                break
            if code.startswith(("<!--", "-->"), index):
                # A classic script's HTML-like comment (or ``x-->0``): rare
                # enough to ship the file whole rather than tell them apart.
                raise _Unsure
            if char == "/":
                return ("fork", index, (in_template, tuple(holes), depth))
            if char == "`":
                in_template = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if holes and depth == holes[-1]:
                    holes.pop()
                    in_template = True
                elif depth < 0:
                    return ("dead",)
            index += 1
        return ("end", (in_template, tuple(holes), depth))
    finally:
        budget.spend(index - start + 1)


def _before(code, at):
    """What the token before the ``/`` at ``at`` allows it to be.

    ``"division"`` after a value (a name that is not in ``KEYWORDS``, a
    number, a string, a template literal or ``]``), ``"regex"`` after an
    operator or opening bracket (``OPERATOR_ENDS``), and None for anything
    else: a keyword, ``)``, ``}``, ``++`` or ``--``, a ``/`` that starts its
    line, or a character this reader does not class (a form feed, a
    non-ASCII space or letter, an escape). Only the same line is read, and
    only spaces and tabs are skipped, so a token on the line before (a
    ``.`` that makes the next word a name, say) can never mislead it.
    """
    index = at
    while index and code[index - 1] in " \t":
        index -= 1
    if not index:
        return None
    char = code[index - 1]
    if char in OPERATOR_ENDS:
        return "regex"
    if char in "]'\"`":
        return "division"
    start = index
    while start and code[start - 1] in ASCII_WORD:
        start -= 1
    if start == index or (
        start and (code[start - 1] == "\\" or ord(code[start - 1]) > 127)
    ):
        return None
    word = code[start:index]
    return "division" if word[0].isdigit() or word not in KEYWORDS else None


def _walk(code, state, *, script, budget):
    """The lexical state at the end of line ``code``, which starts in
    ``state`` (see ``_read``); ``_Unsure`` when that is in any doubt.

    Only a parser can always tell a regular expression from division, so
    at every ``/`` that opens no comment the line is read both ways, as
    division and, where one closes on the line, as a regular expression,
    unless the token just before allows only one (``_before``: a name or
    number divides, an operator starts a regular expression, as the
    language defines). The ways that cannot be valid code drop out; every
    other way must end the line in the same state. So where the token
    before is in any doubt (a keyword after a ``.`` on the line before,
    ``of`` used as a name, an unusual space) no guess is made: one of the
    ways is the browser's, and if another ends differently the file ships
    whole (#3109 review H1).

    The ways are kept as a set of (where, state) pairs, each read once, so
    the work grows with the line, not with the number of ``/`` on it, and
    ``budget`` bounds it in any case (review M1). Nothing here recurses.
    """
    pending, seen, ends = [(0, state)], {(0, state)}, set()
    while pending:
        index, here = pending.pop()
        found = _read(code, index, here, script=script, budget=budget)
        if found[0] == "end":
            ends.add(found[1])
        elif found[0] == "fork":
            _, at, there = found
            allowed, ways = _before(code, at), []
            if allowed != "regex":
                ways.append((at + 1, there))
            if allowed != "division":
                end = _regex_end(code, at)
                budget.spend((end or len(code)) - at)
                if end is not None:
                    ways.append((end, there))
            for way in ways:
                if way not in seen:
                    seen.add(way)
                    pending.append(way)
    if len(ends) != 1:
        raise _Unsure
    return ends.pop()


# Where a script or stylesheet starts: plain code, after nothing.
START = (False, (), 0)


def _blank(line):
    """An emptied line: only its line ending (LF or CRLF) is kept."""
    return line[len(line.rstrip("\r")) :]


def blank_comment_lines(text, *, script):
    """``text`` with its whole-line comments blanked, or None when unsure.

    A line whose first non-blank characters are ``//`` (scripts only; in a
    stylesheet that is not a comment), or a ``/* … */`` comment that starts a
    line and whose ``*/`` ends one, becomes an empty line: only its line
    ending stays, so every line keeps its number and every code line its
    columns, and a stack trace from production matches the source. Licence
    and directive comments (``_kept``) stay, as do comments that share a
    line with code. Nothing else changes.

    That rule is sound only where a line starts in code: inside a template
    literal's text, a line that starts with ``//`` is text. So every line
    kept is walked (``_walk``) to know what the next one starts in. Returns
    None, so the caller ships the file whole, when the walk is unsure or
    over its budget, a block comment or template literal is never closed,
    or a line ends in anything but LF or CRLF.
    """
    if "\u2028" in text or "\u2029" in text or "\r" in text.replace("\r\n", ""):
        return None
    try:
        return _blank_lines(text.split("\n"), script, _Budget(len(text)))
    except _Unsure:
        return None


def _blank_lines(lines, script, budget):
    """``blank_comment_lines`` over ``lines`` (split at LF); ``_Unsure``
    or None when unsure."""
    shipped, state, index = [], START, 0
    while index < len(lines):
        line = lines[index]
        body = line.removesuffix("\r")
        start = body.lstrip(" \t")
        if state[0] or not start.startswith(("//", "/*") if script else "/*"):
            # Code, or a template literal's text: kept, and walked.
            state = _walk(body, state, script=script, budget=budget)
            shipped.append(line)
            index += 1
        elif start.startswith("//"):
            shipped.append(line if _kept(start) else _blank(line))
            index += 1
        else:
            # A block comment that starts this line: find the line its */
            # is on. Blanked when nothing follows the */, else kept whole.
            last, close = index, body.find("*/", len(body) - len(start) + 2)
            while close < 0:
                last += 1
                if last == len(lines):
                    return None
                budget.spend(len(lines[last]))
                close = lines[last].find("*/")
            block = lines[index : last + 1]
            rest = lines[last].removesuffix("\r")[close + 2 :]
            if rest.strip(" \t") or _kept("\n".join([start, *block[1:]])):
                state = _walk(rest, state, script=script, budget=budget)
                shipped.extend(block)
            else:
                shipped.extend(_blank(item) for item in block)
            index = last + 1
    return "\n".join(shipped) if state[:2] == (False, ()) else None


def shipped_bytes(name, data):
    """The bytes collect-static ships for static file ``name`` (#3109).

    A first-party script or stylesheet (``strips``) has its whole-line
    comments blanked; any other file, and any file the rule is unsure about
    or that is not UTF-8, ships as it is. So does a file on which the rule
    fails in any way (a bug here must never stop collect-static, which
    would stop a release; the page-weight test still names a Family file
    that stops stripping). The result depends only on ``name`` and
    ``data``, so collections stay byte-identical. The page-weight test and
    the browser tests' static server go through this same function, so
    they weigh and run what ships.
    """
    if not strips(name):
        return data
    try:
        text = data.decode("utf-8")
        blanked = blank_comment_lines(text, script=name.endswith(".js"))
    except Exception:
        return data
    return data if blanked is None else blanked.encode("utf-8")


def gzip_sidecar(name, data):
    """The gzip copy Caddy should send for static file ``name``, or None.

    Only a text type of at least ``COMPRESS_MIN_BYTES``, and only when gzip
    saves at least a tenth. The bytes are deterministic: level 9, and
    ``mtime=0`` with ``gzip.compress`` writing no file name, so one release
    always collects the same tree. The page-weight test counts with this
    same function, so it weighs what Caddy sends.
    """
    if Path(name).suffix.lower() not in COMPRESSIBLE_SUFFIXES:
        return None
    if len(data) < COMPRESS_MIN_BYTES:
        return None
    packed = gzip.compress(data, compresslevel=9, mtime=0)
    return packed if len(packed) * 10 <= len(data) * 9 else None


def _collected_files(root):
    """The regular files under ``root``, sorted, as relative POSIX names.

    Directory symlinks are not followed and file symlinks are skipped:
    collect-static copies files, so a link means something else put it there.
    """
    files = []
    for directory, _, names in os.walk(root):
        files.extend(Path(directory, name) for name in names)
    return [
        path.relative_to(root).as_posix()
        for path in sorted(files)
        if not path.is_symlink() and path.is_file()
    ]


def write_shipped_bytes(root):
    """Blank whole-line comments in place in each collected file (#3109).

    Each first-party script and stylesheet under ``root`` is rewritten to
    ``shipped_bytes``; every other file is left alone. A rewritten file
    keeps its mode (it is truncated, never replaced) and its times, so the
    tree differs from ``collectstatic``'s only in those bytes.
    """
    root = Path(root)
    for name in filter(strips, _collected_files(root)):
        path = root / name
        data = path.read_bytes()
        shipped = shipped_bytes(name, data)
        if shipped == data:
            continue
        status = path.stat()
        descriptor = os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(shipped)
        os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))


def write_gzip_sidecars(root):
    """Write ``<file>.gz`` beside each worthwhile file under ``root``.

    Caddy's ``file_server { precompressed gzip }`` serves these stored bytes
    to a browser that accepts gzip, and the original to any other; Caddy
    itself never compresses or decompresses (the operations spec,
    "Production ingress and TLS"). Each sidecar takes its file's mode, set
    with ``fchmod`` so the umask cannot narrow it (a copy Caddy cannot read
    makes it send the file uncompressed, silently), and its file's times.
    Directory symlinks are not followed, file symlinks are skipped, and an
    existing ``.gz`` name is never overwritten (``O_EXCL``): a
    collected tree is new and empty, so a clash means something is wrong.
    """
    root = Path(root)
    for name in _collected_files(root):
        path = root / name
        packed = gzip_sidecar(path.name, path.read_bytes())
        if packed is None:
            continue
        status = path.stat()
        sidecar = path.with_name(path.name + ".gz")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(sidecar, flags, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(descriptor, status.st_mode & 0o777)
            handle.write(packed)
        os.utime(sidecar, ns=(status.st_atime_ns, status.st_mtime_ns))


def collect_static(destination):
    """Populate one empty operator-selected private directory, never clear a tree.

    The output is public code-owned assets only. Caddy later mounts it read-only;
    user uploads and authenticated exports must never be copied into this tree.
    A partial failure preserves files for diagnosis instead of deleting a caller's
    directory. Retry with a new empty target after inspecting the failed output.
    First-party scripts and stylesheets then lose their whole-line comments
    (``write_shipped_bytes``, #3109), and the gzip sidecars are written last,
    from those shipped bytes, so none can be older than its file or differ
    from it (#3095).
    """
    import django
    from django.conf import settings
    from django.core.management import call_command

    if settings.configured:
        raise ConfigError("Static collection requires a fresh non-HTTP process.")
    target = private_directory(destination)
    if any(target.iterdir()):
        raise ConfigError("Static collection requires an empty private directory.")
    base = import_module("parishkit.stewardship.settings.base")
    values = {name: getattr(base, name) for name in dir(base) if name.isupper()}
    values.update(
        SECRET_KEY=secrets.token_urlsafe(48),
        STATIC_ROOT=str(target),
        FILE_UPLOAD_PERMISSIONS=0o600,
        FILE_UPLOAD_DIRECTORY_PERMISSIONS=0o700,
    )
    settings.configure(**values)
    django.setup()
    call_command("collectstatic", interactive=False, verbosity=0, clear=False)
    write_shipped_bytes(target)
    write_gzip_sidecars(target)
    return {"static_assets_collected": True}
