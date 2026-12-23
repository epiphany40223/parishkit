#!/usr/bin/env python3
"""Run the fast stewardship pre-flight checks before a PR joins a release train.

Implementers run this before marking a PR ready for a train. Train builders
run it on the assembled train tree before dispatching CI (#1156). Each check
targets a failure class that cost failed or cancelled train runs: JavaScript
that git merged cleanly but no longer parses, lint, wording/retired-name/help
guards, the traceability manifest, migration files and, with ``--browsers``,
Firefox/WebKit differences that only show up on Linux.

The script finds its checkout from its own path, so running
``tools/stewardship-preflight.py`` from any worktree checks that worktree. It
runs Python checks with the interpreter that runs it (use a venv that has the
development requirements) and puts this checkout's ``src`` first on
``PYTHONPATH``; it never uses ``python -I``, which would ignore that and
import whatever editable install the venv points at. No check needs real
credentials.

Every program it starts runs through ``limited()``, which follows the
ParishKit process-safety rules (``PS-R-…``, #2671): a session of its own, a
time limit, TERM, a grace and KILL to the whole group, and a reap.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC_JS = "src/parishkit/stewardship"
BROWSER_TESTS = "tests/stewardship/browser/"
# The same digest-pinned image CI's browser jobs run in (#2053);
# test_browser_ci.py keeps the two and the playwright pin in step.
BROWSER_IMAGE_BASE = (
    "mcr.microsoft.com/playwright/python:v1.65.3-noble"
    "@sha256:480ed4660a817474a498c4d4f8cd58871a6d4354e57aa048d8ed53c3f2cc17f6"
)
BROWSER_ENGINES = ("firefox", "webkit")
# The browser container runs as the image's own non-root user, with HOME set
# to its home (Firefox refuses a HOME it does not own) (PS-R-019).
BROWSER_USER = "pwuser"
BROWSER_HOME = "/home/pwuser"
# A constant script (PS-R-001): the -k selection and the test files arrive as
# positional arguments, never as text a shell parses. The checkout's tar
# comes in on standard input. exec makes pytest the init's direct child.
BROWSER_SCRIPT = (
    'set -e; mkdir "$HOME/work"; cd "$HOME/work"; tar -x;'
    " ln -s /opt/node_modules tests/stewardship/browser/node_modules;"
    " selection=$1; shift;"
    ' exec python3 -m pytest -q --require-no-skips -k "$selection" -- "$@"'
)

# Seconds between TERM and KILL when a call is stopped, and the bound on
# reaping it afterwards (PS-R-013, PS-R-015).
GRACE = 10
# Seconds between checks for a held interrupt while a call runs (PS-R-016).
POLL = 0.2
# Limits for the short calls: git in this checkout, and docker image inspect
# and docker rm -f (PS-R-012).
GIT_LIMIT = 120
DOCKER_LIMIT = 120
BUILD_LIMIT = 1800
# The bounds of --browser-timeout, in seconds (PS-R-012): long enough for
# one test file, short enough that a hung run is noticed the same day.
BROWSER_TIMEOUT_BOUNDS = (60, 7200)

# Fast, database-free guard tests that other PRs in a train most often break
# (#1156). They share one pytest process, so Django starts up only once.
GUARD_TESTS = (
    "tests/stewardship/test_traceability.py",
    "tests/stewardship/test_spec_inventory.py",
    "tests/stewardship/test_admin_wording.py",
    "tests/stewardship/test_task_wording.py",
    "tests/stewardship/test_local_hint_wording.py",
    "tests/stewardship/test_admin_help_guards.py",
    "tests/stewardship/test_setup_help.py",
    "tests/stewardship/test_admin_page_names.py",
    "tests/stewardship/test_page_name_placeholders.py",
    "tests/stewardship/test_button_guard.py",
    "tests/stewardship/test_content_defaults.py",
    "tests/stewardship/test_schema_migration_files.py",
    "tests/stewardship/test_source_migrations.py",
    "tests/stewardship/test_storage_migrations.py",
)


@dataclass(frozen=True)
class Result:
    """One check's outcome for the summary table."""

    name: str
    status: str  # "pass", "FAIL" or "skip"
    detail: str = ""
    seconds: float = 0.0


# ---------------------------------------------------------------------------
# Running programs (process-safety rules PS-R-…, #2671)
# ---------------------------------------------------------------------------


class TimedOut(subprocess.SubprocessError):
    """A call ran past its limit and was stopped; its text is the record."""


class Interrupted(BaseException):
    """HUP, INT or TERM arrived (PS-R-016); ``signum`` names which.

    A BaseException, like KeyboardInterrupt, so no ``except Exception``
    swallows it on the way to the cleanup and the exit.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@dataclass
class SignalState:
    """What the signal handler, ``held()`` and ``limited()`` share.

    ``signum`` is the first HUP, INT or TERM (later ones do nothing);
    ``raised`` says ``Interrupted`` was raised for it; ``holding`` counts
    the ``held()`` regions now running.
    """

    signum: int | None = None
    raised: bool = False
    holding: int = 0


_signals = SignalState()


def raise_interrupt() -> None:
    """Raise ``Interrupted`` for a signal that arrived, once (PS-R-016)."""
    if _signals.signum is not None and not _signals.raised:
        _signals.raised = True
        raise Interrupted(_signals.signum)


def on_signal(signum: int, _frame: object) -> None:
    """Record the first HUP, INT or TERM; raise it unless it is held.

    Later signals are caught and do nothing (never set to "ignore"), so a
    second Ctrl-C cannot cut a stop short (PS-R-016). Inside ``held()`` the
    signal is only recorded: ``limited()`` sees it between short waits and
    stops its call, and ``held()`` raises it once its cleanup has run.
    """
    if _signals.signum is not None:
        return
    _signals.signum = signum
    if not _signals.holding:
        raise_interrupt()


@contextlib.contextmanager
def held() -> Iterator[None]:
    """Hold HUP, INT and TERM while a call or a cleanup step runs.

    No signal raises inside, so a stop, its reap, its record and a
    container's removal always run to their end (PS-R-016). When the
    outermost region ends, a signal that arrived in it is raised, in place
    of a ``TimedOut`` or a normal return: the tool still exits at once,
    with 128 plus the signal. Signals stay at the kernel level unblocked,
    so children never inherit a blocked mask (PS-R-003).
    """
    _signals.holding += 1
    try:
        yield
    finally:
        _signals.holding -= 1
        if not _signals.holding:
            raise_interrupt()


def reset_signals() -> None:
    """Empty the signal mask and set every ignored signal to its default.

    A signal blocked or ignored when this tool started (under ``nohup``, or
    as a shell's background job) would be inherited by every call it runs,
    which then could not be stopped by it (PS-R-003). SIGPIPE and SIGXFSZ
    are left alone: Python ignores them for itself and Popen resets them in
    each child. SIGCHLD goes to its default whatever it was, so no child is
    reaped behind this tool's back. The body is a twin of reset_signals() in
    tools/stewardship-ops/release_evidence.py (both are standalone and
    cannot share a module); tests/stewardship/test_release_evidence.py keeps
    them equal.
    """
    signal.pthread_sigmask(signal.SIG_SETMASK, set())
    python_own = {signal.SIGPIPE, signal.SIGXFSZ}
    for signum in signal.valid_signals() - python_own:
        if signal.getsignal(signum) == signal.SIG_IGN:
            signal.signal(signum, signal.SIG_DFL)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


def handle_signals() -> None:
    """Catch HUP, INT and TERM; every other signal to its default (PS-R-003).

    Each call runs in a session of its own, so a terminal's Ctrl-C or
    hangup reaches only this tool; the handler is what stops the call.

    reset_signals() runs first, so a caught signal ignored at start still
    ends with its handler. This runs once, in ``entry`` before ``main``, on
    the main thread (#2671 H10; the package's ``start_child`` does the same
    per child, but this tool does not import the package).
    """
    reset_signals()
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, on_signal)


def leader_ended(process: subprocess.Popen) -> bool:
    """Whether the call's leader has ended, without reaping it (PS-R-009).

    ``os.waitid`` with ``WNOWAIT`` checks without reaping. Python before
    3.13 has no ``os.waitid`` on macOS, so there the answer is always "not
    yet" and the whole grace runs before KILL, as PS-R-013 says for a
    platform without it.
    """
    if not hasattr(os, "waitid"):
        return False
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    return os.waitid(os.P_PID, process.pid, flags) is not None


def signal_group(process: subprocess.Popen, signum: int) -> None:
    """Signal the call's group while its leader is unreaped (PS-R-008/009).

    The group was recorded when the call started: it leads a session of
    its own, so its group is its PID, which ``Popen`` returned (PS-R-006).
    ``Popen`` sets ``returncode`` only when it reaps the leader, so a set
    ``returncode`` means the number may already belong to someone else.
    """
    if process.returncode is not None or process.pid <= 1:
        return
    # ProcessLookupError: nothing is left in the group. PermissionError:
    # macOS refuses killpg (EPERM) to a group that holds only an exited,
    # unreaped leader. Either way the group is still ours (the leader is
    # unreaped, so its number cannot have been reused) and has nothing left
    # to signal.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signum)


def stop(process: subprocess.Popen, grace: float | None = None) -> str:
    """Stop a call's group: TERM, a grace, KILL, then a bounded reap.

    PS-R-013 and PS-R-015. TERM goes to the group, then the grace runs
    until the leader ends (seen without reaping it, where the platform
    can). KILL then always goes to the group, before the reap: if the
    leader ended on TERM, a member that ignores TERM and holds no output
    pipe would otherwise outlive it unseen. That is safe because the
    leader is still unreaped, so its group number cannot have been reused;
    in a group with nothing else left, the signal reaches no running
    process (``signal_group()``). Returns "" or,
    when the group will not end even after KILL, a note for the record; the
    leader is then left unreaped so its number is not reused.
    """
    if process.returncode is not None:
        return ""  # already reaped: nothing of ours to stop (PS-R-009)
    grace = GRACE if grace is None else grace
    signal_group(process, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and not leader_ended(process):
        time.sleep(0.1)
    signal_group(process, signal.SIGKILL)
    try:
        process.communicate(timeout=grace)
    except subprocess.TimeoutExpired:
        return "; its group did not end after KILL and was left running"
    return ""


def wait_for(
    process: subprocess.Popen,
    input: bytes | str | None,
    deadline: float,
    stop_on_interrupt: bool,
) -> tuple:
    """Wait for a call in short slices; return its (stdout, stderr).

    Signals are held while a call runs, so between slices this checks for
    one and raises ``Interrupted`` (PS-R-016) unless the call is a cleanup
    step that must finish. Past ``deadline`` it raises ``TimeoutExpired``.
    ``communicate()`` may be called again after a timeout; the input goes
    in with the first call only.
    """
    while True:
        if stop_on_interrupt:
            raise_interrupt()
        timeout = max(0.0, min(POLL, deadline - time.monotonic()))
        try:
            return process.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise
        input = None


def limited(
    command: list[str],
    limit: float,
    *,
    what: str | None = None,
    input: bytes | str | None = None,
    text: bool = True,
    check: bool = False,
    env: dict[str, str] | None = None,
    stop_on_interrupt: bool = True,
) -> subprocess.CompletedProcess:
    """Run one call in this checkout under a time limit, like subprocess.run.

    The call leads a session of its own (PS-R-004) and reads ``input``, or
    /dev/null (PS-R-005); its output is captured. Past ``limit`` seconds
    the group is stopped (``stop()``), and a line naming what was stopped,
    the limit and the elapsed time is printed (PS-R-014) and raised as
    ``TimedOut``. An interrupt, or any other error, stops the group the
    same way, prints what was stopped (with ``stop()``'s note, PS-R-015)
    and propagates. A cleanup step passes ``stop_on_interrupt=False`` so
    an interrupt waits for it instead of stopping it.

    Signals are held from before the start to after the stop and its
    record, so no interrupt can land between ``Popen()`` returning and
    the handling that stops the call, or cut that stop short.
    """
    what = what or " ".join(command[:3])
    started = time.monotonic()
    with held():
        if stop_on_interrupt:
            raise_interrupt()
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
            start_new_session=True,
        )
        try:
            stdout, stderr = wait_for(
                process, input, started + limit, stop_on_interrupt
            )
        except BaseException as error:
            note = stop(process)
            seconds = time.monotonic() - started
            if isinstance(error, subprocess.TimeoutExpired):
                detail = (
                    f"stopped {what} at its {limit:.0f} s limit after {seconds:.0f} s"
                )
                print(f"--- timeout ---\n{detail}{note}\n", flush=True)
                raise TimedOut(detail + note) from None
            print(
                f"--- stopped ---\nstopped {what} after {seconds:.0f} s{note}\n",
                flush=True,
            )
            raise
    completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    if check:
        completed.check_returncode()
    return completed


# ---------------------------------------------------------------------------
# Changed-file selection
# ---------------------------------------------------------------------------


def git(*args: str) -> str:
    """Run git in this checkout and return stdout (raises on failure)."""
    command = ["git", *args]
    return limited(command, GIT_LIMIT, what=" ".join(command), check=True).stdout


def changed_files(base: str) -> list[str]:
    """Return files changed since the merge base with ``base``, as repo paths.

    Committed, staged, unstaged and untracked (not ignored) files all count,
    so the check covers exactly what the PR will contain once committed.
    Deleted files are dropped because there is nothing left to check.
    """
    merge_base = git("merge-base", base, "HEAD").strip()
    tracked = git("diff", "-z", "--name-only", "--diff-filter=ACMR", merge_base)
    untracked = git("ls-files", "-z", "--others", "--exclude-standard")
    return sorted(set(nul_split(tracked)) | set(nul_split(untracked)))


def nul_split(output: str) -> list[str]:
    """Split git ``-z`` output, so paths with spaces or non-ASCII survive."""
    return [path for path in output.split("\0") if path]


def all_files() -> list[str]:
    """Return every tracked or untracked (not ignored) file in the checkout."""
    listing = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return sorted(set(nul_split(listing)))


def is_shell_script(path: str, first_line: str) -> bool:
    """Whether a file is a shell script, by suffix or by its shebang."""
    if path.endswith(".sh"):
        return True
    return bool(re.match(r"#!.*\b(ba|da|k)?sh\b", first_line))


def first_line(path: str) -> str:
    """Return the first line of a repo file, or "" when unreadable."""
    try:
        with open(ROOT / path, encoding="utf-8", errors="replace") as handle:
            return handle.readline()
    except OSError:
        return ""


def select(paths: Iterable[str]) -> dict[str, list[str]]:
    """Group existing files into the kinds the per-file checks need.

    ``markdown`` and ``shell`` feed pymarkdown and shellcheck; ``browser``
    lists browser test modules that run under Firefox or WebKit (a module that
    only runs Chromium has nothing for the Linux container to add).
    """
    groups: dict[str, list[str]] = {"markdown": [], "shell": [], "browser": []}
    for path in paths:
        full = ROOT / path
        if not full.is_file() or "node_modules" in Path(path).parts:
            continue
        if path.endswith(".md"):
            groups["markdown"].append(path)
        elif is_shell_script(path, first_line(path)):
            groups["shell"].append(path)
        elif (
            path.startswith(BROWSER_TESTS)
            and Path(path).name.startswith("test_")
            and path.endswith(".py")
        ):
            text = full.read_text(encoding="utf-8", errors="replace")
            if any(f'"{engine}"' in text for engine in BROWSER_ENGINES):
                groups["browser"].append(path)
    return groups


def stewardship_js() -> list[Path]:
    """Return every shipped stewardship JS file, excluding vendored libraries.

    These are always checked in full, not just changed ones: the collisions
    this catches come from another PR's change to the same file.
    """
    return sorted(
        path
        for path in (ROOT / STATIC_JS).rglob("*.js")
        if "vendor" not in path.parts and "node_modules" not in path.parts
    )


# ---------------------------------------------------------------------------
# Duplicate declaration check
# ---------------------------------------------------------------------------

# A "/" after one of these characters (or at the start) begins a regex
# literal; after an identifier, number or closing bracket it is division.
_REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^")
_DECLARATIONS = ("const", "let", "class", "function")


def _skip_string(source: str, index: int) -> int:
    """Return the index just past the quoted string starting at ``index``."""
    quote = source[index]
    index += 1
    while index < len(source) and source[index] != quote:
        index += 2 if source[index] == "\\" else 1
    return index + 1


def _skip_regex(source: str, index: int) -> int:
    """Return the index just past the regex literal starting at ``index``."""
    index += 1
    in_class = False
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "\n" or (char == "/" and not in_class):
            break
        index += 1
    index += 1
    while index < len(source) and (source[index].isalnum()):
        index += 1
    return index


def tokens(source: str) -> Iterable[tuple[int, str]]:
    """Yield (line, token) for identifiers and punctuation, skipping the rest.

    This is a small hand tokenizer, not a JavaScript parser. It removes
    comments, strings, regex literals and template-literal text, and yields
    the code inside ``${...}`` template substitutions, which is enough to
    follow braces and spot declarations. Its regex-versus-division guess
    uses the previous significant character, the usual heuristic.
    """
    index, line, previous = 0, 1, ""
    # Each "{" pushes "code"; each "${" pushes "template" so the matching
    # "}" resumes the enclosing template literal instead of closing a block.
    braces: list[str] = []
    in_template = False
    length = len(source)
    while index < length:
        char = source[index]
        if in_template:
            if char == "\\":
                index += 2
            elif char == "`":
                in_template, previous, index = False, "x", index + 1
            elif source.startswith("${", index):
                braces.append("template")
                in_template, previous, index = False, "{", index + 2
            else:
                line += char == "\n"
                index += 1
            continue
        if char == "\n":
            line += 1
            index += 1
        elif char.isspace():
            index += 1
        elif source.startswith("//", index):
            index = source.find("\n", index)
            index = length if index < 0 else index
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            end = length if end < 0 else end + 2
            line += source.count("\n", index, end)
            index = end
        elif char in "\"'":
            index, previous = _skip_string(source, index), "x"
        elif char == "`":
            in_template, index = True, index + 1
        elif char == "/" and (previous == "" or previous in _REGEX_PRECEDERS):
            index, previous = _skip_regex(source, index), "x"
        elif char.isalpha() or char in "_$":
            match = re.compile(r"[\w$]+").match(source, index)
            word = match.group()
            yield line, word
            # Keywords that can precede a regex literal behave like operators.
            previous = "(" if word in ("return", "typeof", "case") else "x"
            index = match.end()
        elif char == "}" and braces and braces[-1] == "template":
            braces.pop()
            in_template = True
            index += 1
        else:
            if char == "{":
                braces.append("code")
            elif char == "}" and braces:
                braces.pop()
            yield line, char
            previous = char if not char.isalnum() else "x"
            index += 1


def duplicate_declarations(source: str) -> list[tuple[int, str]]:
    """Return (line, name) for each repeated declaration in the same scope.

    A scope is one ``{...}`` block (or the file itself). Only statement-level
    ``const``, ``let``, ``class`` and ``function`` declarations count, and
    only the first name of a declarator list; destructuring is ignored.
    Repeated ``const``/``let`` is also a SyntaxError that ``node --check``
    reports, but a repeated ``function`` in a function body is legal, and
    the later one silently replaces the earlier one. Both happen when git
    cleanly merges two PRs that add the same helper (#1156).
    """
    # Assumes semicolon-terminated statements, as these files use: a repeated
    # function after a bare statement with no ";" (ASI) is missed, though a
    # repeated const/let there is still caught by node --check.
    scopes: list[dict[str, int]] = [{}]
    duplicates: list[tuple[int, str]] = []
    statement_start = True
    pending: str | None = None  # a declaration keyword awaiting its name
    for line, token in tokens(source):
        if pending is not None:
            if token == "*" and pending == "function":
                continue  # generator: function* name()
            pending = None
            if re.fullmatch(r"[A-Za-z_$][\w$]*", token):
                if token in scopes[-1]:
                    duplicates.append((line, token))
                else:
                    scopes[-1][token] = line
                statement_start = False
                continue
            # Destructuring ("const {a} = ...") or an anonymous class: the
            # token is ordinary code, so fall through and track its braces.
        if statement_start and token in _DECLARATIONS:
            pending = token
            continue
        if token == "async" and statement_start:
            continue  # "async function name" is still a declaration
        if token == "{":
            scopes.append({})
        elif token == "}" and len(scopes) > 1:
            scopes.pop()
        statement_start = token in ("{", "}", ";")
    return duplicates


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def python_env() -> dict[str, str]:
    """Return an environment that imports this checkout's package first."""
    env = dict(os.environ)
    paths = [str(ROOT / "src"), env.get("PYTHONPATH", "")]
    env["PYTHONPATH"] = os.pathsep.join(path for path in paths if path)
    return env


def run(name: str, command: list[str], timeout: int, verbose: bool) -> Result:
    """Run one check command, keeping its output only when it fails."""
    started = time.monotonic()
    try:
        completed = limited(command, timeout, what=name, env=python_env())
    except TimedOut as error:
        return Result(name, "FAIL", str(error), time.monotonic() - started)
    except FileNotFoundError as error:
        return Result(name, "FAIL", f"cannot run: {error}", time.monotonic() - started)
    seconds = time.monotonic() - started
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode == 0:
        if verbose and output:
            print(f"--- {name} ---\n{output}\n")
        return Result(name, "pass", "", seconds)
    print(f"--- {name} FAILED (exit {completed.returncode}) ---\n{output}\n")
    return Result(name, "FAIL", f"exit {completed.returncode}", seconds)


def counted(result: Result, count: int, noun: str) -> Result:
    """Prefix a result's detail with how many files the check covered."""
    detail = "; ".join(part for part in (f"{count} {noun}", result.detail) if part)
    return Result(result.name, result.status, detail, result.seconds)


def check_node(files: list[Path]) -> Result:
    """Run ``node --check`` on every shipped stewardship JS file."""
    started = time.monotonic()
    if shutil.which("node") is None:
        return Result("node --check", "FAIL", "node is not installed")
    failures = []
    limit = 60
    for path in files:
        what = f"node --check {path.relative_to(ROOT)}"
        try:
            completed = limited(["node", "--check", str(path)], limit, what=what)
        except TimedOut as error:
            # limited() printed what it stopped, the limit and the elapsed
            # time (PS-R-014, the #287 rule).
            return Result(
                "node --check", "FAIL", str(error), time.monotonic() - started
            )
        if completed.returncode:
            failures.append(path)
            name = path.relative_to(ROOT)
            print(f"--- node --check {name} ---\n{completed.stderr.strip()}\n")
    seconds = time.monotonic() - started
    if failures:
        return Result(
            "node --check", "FAIL", f"{len(failures)} of {len(files)} files", seconds
        )
    return Result("node --check", "pass", f"{len(files)} files", seconds)


def check_duplicates(files: list[Path]) -> Result:
    """Report repeated declarations in the same scope of any shipped JS file."""
    started = time.monotonic()
    found = []
    for path in files:
        for line, name in duplicate_declarations(path.read_text(encoding="utf-8")):
            found.append(f"{path.relative_to(ROOT)}:{line}: {name} declared again")
    seconds = time.monotonic() - started
    if found:
        print("--- duplicate JS declarations ---\n" + "\n".join(found) + "\n")
        return Result("JS duplicate names", "FAIL", f"{len(found)} found", seconds)
    return Result("JS duplicate names", "pass", f"{len(files)} files", seconds)


def fetch_axe(lock: Path, destination: Path) -> None:
    """Download the locked axe-core tarball and verify its integrity hash.

    The Playwright image has no npm, so the image build copies this tarball
    in instead of running ``npm ci``.
    """
    entry = json.loads(lock.read_text())["packages"]["node_modules/axe-core"]
    with urllib.request.urlopen(entry["resolved"], timeout=120) as response:
        data = response.read()
    digest = base64.b64encode(hashlib.sha512(data).digest()).decode()
    if f"sha512-{digest}" != entry["integrity"]:
        raise RuntimeError(f"axe-core download does not match {lock.name}")
    destination.write_bytes(data)


def browser_image() -> str:
    """Return the local Linux Playwright image tag, building it if missing.

    The image matches CI's browser engines: the pinned Playwright image plus
    ``fonts-dejavu-core`` (its default font otherwise differs from the CI
    runner's and changes text wrapping), the locked requirements and the
    axe-core package the accessibility checks load. The tag is a hash of
    those inputs, so it is rebuilt only when they change.
    """
    inputs = [
        ROOT / "requirements/dev.txt",
        ROOT / "requirements/browser.txt",
        ROOT / "tests/stewardship/browser/package-lock.json",
    ]
    digest = hashlib.sha256(BROWSER_IMAGE_BASE.encode())
    for path in inputs:
        digest.update(path.read_bytes())
    tag = f"parishkit-preflight-browser:{digest.hexdigest()[:12]}"
    present = limited(["docker", "image", "inspect", tag], DOCKER_LIMIT)
    if present.returncode == 0:
        return tag
    print(f"Building {tag} (first run only; a few minutes) ...", flush=True)
    with tempfile.TemporaryDirectory() as context:
        for path in inputs:
            shutil.copy(path, Path(context) / path.name)
        fetch_axe(inputs[-1], Path(context) / "axe-core.tgz")
        # ADD unpacks a local tarball; npm packs its files under "package/".
        (Path(context) / "Dockerfile").write_text(
            f"FROM {BROWSER_IMAGE_BASE}\n"
            "RUN apt-get update && apt-get install -y --no-install-recommends"
            " fonts-dejavu-core && rm -rf /var/lib/apt/lists/*\n"
            "COPY dev.txt browser.txt /opt/req/\n"
            "RUN pip install --break-system-packages --no-cache-dir"
            " -r /opt/req/dev.txt -r /opt/req/browser.txt\n"
            "ADD axe-core.tgz /opt/axe/\n"
            "RUN mkdir -p /opt/node_modules"
            " && mv /opt/axe/package /opt/node_modules/axe-core\n"
        )
        build = ["docker", "build", "-q", "-t", tag, context]
        # Stopping the client may not stop the daemon's build, which can
        # finish later and tag the image; the record says so.
        what = f"docker build of {tag} (the daemon may still finish it)"
        built = limited(build, BUILD_LIMIT, what=what)
        if built.returncode:
            raise RuntimeError(f"docker build exit {built.returncode}:\n{built.stderr}")
    return tag


def checkout_tar(paths: list[str]) -> bytes:
    """Return a tar of the checkout's files, including uncommitted edits."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path in paths:
            if (ROOT / path).is_file():
                archive.add(ROOT / path, arcname=path, recursive=False)
    return buffer.getvalue()


def remove_container(container: str) -> str:
    """Remove a container by its exact name (PS-R-010); "" or a failure note.

    A cleanup step: an interrupt waits for it rather than stopping it
    (PS-R-016), so the container is gone before the tool exits.
    """
    try:
        command = ["docker", "rm", "-f", container]
        removed = limited(command, DOCKER_LIMIT, stop_on_interrupt=False)
    except (OSError, subprocess.SubprocessError) as error:
        return f"; docker rm -f {container} failed: {error}"
    if removed.returncode:
        return f"; docker rm -f {container} failed: {removed.stderr.strip()}"
    return ""


def check_browsers(files: list[str], timeout: int) -> Result:
    """Run changed browser test files for Firefox and WebKit on Linux.

    The checkout (with uncommitted edits) is copied into a fresh container,
    so nothing in the worktree changes. ``--require-no-skips`` matches CI.
    The container reaps orphans, has a process limit, no network (the
    tests reach only their own local server) and a non-root user with HOME
    set (PS-R-019). It has a unique name, so a timeout or an interrupt
    removes exactly it (PS-R-010), and an interrupt cannot cut that
    removal short (PS-R-016).
    """
    name = "Linux Firefox/WebKit"
    if not files:
        return Result(name, "skip", "no changed Firefox/WebKit test files")
    if shutil.which("docker") is None:
        return Result(name, "FAIL", "docker is not installed")
    started = time.monotonic()
    try:
        image = browser_image()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return Result(
            name, "FAIL", f"image build failed: {error}", time.monotonic() - started
        )
    # The PID keeps names apart on this machine at one time; the random
    # suffix keeps a reused PID from meeting a container a killed earlier
    # run left behind.
    container = f"parishkit-preflight-{os.getpid()}-{secrets.token_hex(4)}"
    command = [
        "docker", "run", "--rm", "-i", "--name", container,
        "--init", "--pids-limit", "4096", "--network", "none",
        "--user", BROWSER_USER, "-e", f"HOME={BROWSER_HOME}",
        "-e", "PARISHKIT_RUN_BROWSER_TESTS=1",
        "-e", f"PYTHONPATH={BROWSER_HOME}/work/src",
        image, "bash", "-c", BROWSER_SCRIPT,
        "bash", " or ".join(BROWSER_ENGINES), *files,
    ]  # fmt: skip
    checkout = checkout_tar(all_files())
    # Signals are held from the start of the run to the end of its cleanup.
    # limited() still stops the docker client at once on an interrupt, but
    # no interrupt can land before the removal starts or cut it short; it
    # is raised when this block ends, even after a timeout (PS-R-016).
    with held():
        try:
            completed = limited(
                command,
                timeout,
                what=f"container {container}",
                input=checkout,
                text=False,
            )
        except TimedOut as error:
            detail = str(error) + remove_container(container)
            print(f"--- {name} FAILED ---\n{detail}\n")
            return Result(name, "FAIL", detail, time.monotonic() - started)
        except BaseException:
            # An interrupt stopped the docker client; the container itself
            # is removed by its exact name before the tool exits.
            remove_container(container)
            raise
    seconds = time.monotonic() - started
    output = (completed.stdout + completed.stderr).decode(errors="replace").strip()
    tail = output.splitlines()[-1] if output else ""
    if completed.returncode:
        print(f"--- {name} FAILED ---\n{output}\n")
        return Result(name, "FAIL", tail, seconds)
    return Result(name, "pass", f"{len(files)} files: {tail}", seconds)


def summarize(results: list[Result], elapsed: float) -> int:
    """Print the pass/fail table and return the process exit status."""
    width = max(len(result.name) for result in results)
    print("Stewardship pre-flight")
    for result in results:
        line = f"  {result.status:4}  {result.name:<{width}}  {result.seconds:5.1f} s"
        print(f"{line}  {result.detail}".rstrip())
    failed = [result for result in results if result.status == "FAIL"]
    verdict = f"FAILED ({len(failed)} checks)" if failed else "passed"
    print(f"Pre-flight {verdict} in {elapsed:.0f} s")
    return 1 if failed else 0


def browser_timeout(value: str) -> int:
    """Parse ``--browser-timeout``: whole seconds within its bounds (PS-R-012)."""
    low, high = BROWSER_TIMEOUT_BOUNDS
    if not re.fullmatch(r"[0-9]+", value) or not low <= int(value) <= high:
        raise argparse.ArgumentTypeError(
            f"must be a whole number of seconds from {low} to {high}, not {value!r}"
        )
    return int(value)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse command-line options."""
    parser = argparse.ArgumentParser(
        description="Fast local checks to run before a PR joins a release train "
        "and before a train is dispatched.",
    )
    parser.add_argument(
        "--base",
        default="origin/main",
        help="Find changed files since the merge base with this ref "
        "(default: origin/main)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Check every Markdown and shell file, not only changed ones; with "
        "--browsers, run every Firefox/WebKit browser test file (a long run)",
    )
    parser.add_argument(
        "--browsers",
        action="store_true",
        help="Also run changed browser test files for Firefox and WebKit in "
        "the Linux Playwright container (needs Docker)",
    )
    parser.add_argument(
        "--browser-timeout",
        type=browser_timeout,
        default=1800,
        help="Seconds allowed for the browser container run, from "
        f"{BROWSER_TIMEOUT_BOUNDS[0]} to {BROWSER_TIMEOUT_BOUNDS[1]} "
        "(default: 1800)",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Show output of passing checks too"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run every check, print the summary and return the exit status."""
    args = parse_args(argv)
    started = time.monotonic()
    try:
        paths = all_files() if args.all else changed_files(args.base)
    except subprocess.CalledProcessError as error:
        print(f"Cannot find changed files against {args.base}: {error.stderr.strip()}")
        return 2
    except TimedOut as error:
        print(f"Cannot find changed files against {args.base}: {error}")
        return 2
    groups = select(paths)
    scope = "all files" if args.all else f"{len(paths)} files changed since {args.base}"
    print(f"Checking {ROOT} ({scope})", flush=True)

    python = sys.executable
    js = stewardship_js()
    results = [check_node(js), check_duplicates(js)]
    results.append(
        run("ruff check", [python, "-m", "ruff", "check", "."], 300, args.verbose)
    )
    results.append(
        run(
            "ruff format",
            [python, "-m", "ruff", "format", "--check", "."],
            300,
            args.verbose,
        )
    )
    markdown = groups["markdown"]
    if markdown:
        command = [
            python,
            "-m",
            "pymarkdown",
            "--config",
            ".pymarkdown.json",
            "scan",
            *markdown,
        ]
        results.append(
            counted(
                run("pymarkdown", command, 300, args.verbose), len(markdown), "files"
            )
        )
    else:
        results.append(Result("pymarkdown", "skip", "no changed Markdown"))
    shell = groups["shell"]
    if not shell:
        results.append(Result("shellcheck", "skip", "no changed shell scripts"))
    elif shutil.which("shellcheck") is None:
        results.append(Result("shellcheck", "FAIL", "shellcheck is not installed"))
    else:
        result = run("shellcheck", ["shellcheck", *shell], 300, args.verbose)
        results.append(counted(result, len(shell), "files"))
    guard = [python, "-m", "pytest", "-q", "--ds=parishkit.stewardship.settings.test"]
    result = run("guard tests", [*guard, *GUARD_TESTS], 600, args.verbose)
    results.append(counted(result, len(GUARD_TESTS), "test files"))
    if args.browsers:
        results.append(check_browsers(groups["browser"], args.browser_timeout))
    return summarize(results, time.monotonic() - started)


def entry() -> int:
    """Run ``main()`` with signals handled; 128 plus the signal on one.

    By the time ``Interrupted`` reaches here, ``limited()`` has stopped the
    current call's group and printed what it stopped, and
    ``check_browsers`` has removed its container (PS-R-016).
    """
    handle_signals()
    try:
        return main()
    except Interrupted as interrupt:
        print(f"Pre-flight interrupted by {signal.Signals(interrupt.signum).name}")
        return 128 + interrupt.signum


if __name__ == "__main__":
    sys.exit(entry())
