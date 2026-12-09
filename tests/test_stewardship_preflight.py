"""The pre-flight tool's file selection and duplicate-name check (#1156) and
its process safety (#2671)."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).parents[1] / "tools" / "stewardship-preflight.py"


def load_preflight():
    """Import the standalone tools/stewardship-preflight.py script as a module."""
    spec = spec_from_file_location("stewardship_preflight", SCRIPT)
    module = module_from_spec(spec)
    sys.modules[module.__name__] = module
    spec.loader.exec_module(module)
    return module


preflight = load_preflight()


def git(root: Path, *args: str) -> None:
    """Run git quietly in a scratch repository."""
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A scratch repository with one base commit, used as the tool's ROOT.

    The Compose test image has no git, so these tests skip there (each test
    is still collected, keeping host/container collection parity).
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "commit.gpgsign", "false")
    (tmp_path / ".gitignore").write_text("ignored.md\n")
    for name in ("kept.md", "deleted.md", "edited.md"):
        (tmp_path / name).write_text("# Base\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "branch", "base")
    monkeypatch.setattr(preflight, "ROOT", tmp_path)
    return tmp_path


def test_changed_files_cover_commits_edits_and_untracked_files(repo):
    """Committed, unstaged and untracked files count; deleted and ignored do not."""
    (repo / "committed.md").write_text("# New\n")
    git(repo, "add", "committed.md")
    git(repo, "rm", "-q", "deleted.md")
    git(repo, "commit", "-q", "-m", "change")
    (repo / "edited.md").write_text("# Edited\n")
    (repo / "untracked.md").write_text("# Untracked\n")
    (repo / "ignored.md").write_text("# Ignored\n")
    assert preflight.changed_files("base") == [
        "committed.md",
        "edited.md",
        "untracked.md",
    ]


def test_changed_files_use_the_merge_base_not_the_base_tip(repo):
    """Commits that landed on the base after the branch point are not ours."""
    git(repo, "checkout", "-q", "-b", "topic")
    (repo / "ours.md").write_text("# Ours\n")
    git(repo, "add", "ours.md")
    git(repo, "commit", "-q", "-m", "ours")
    git(repo, "checkout", "-q", "base")
    (repo / "theirs.md").write_text("# Theirs\n")
    git(repo, "add", "theirs.md")
    git(repo, "commit", "-q", "-m", "theirs")
    git(repo, "checkout", "-q", "topic")
    assert preflight.changed_files("base") == ["ours.md"]


def test_paths_with_spaces_and_non_ascii_survive(repo):
    """git -z output keeps unusual file names whole in both listings."""
    for name in ("with space.md", "café.md"):
        (repo / name).write_text("# Odd\n")
    git(repo, "add", "with space.md")
    git(repo, "commit", "-q", "-m", "odd")
    expected = ["café.md", "with space.md"]
    assert preflight.changed_files("base") == expected
    assert set(expected) <= set(preflight.all_files())


def test_all_files_lists_tracked_and_untracked_but_not_ignored(repo):
    """--all checks the whole checkout, uncommitted files included."""
    (repo / "untracked.md").write_text("# Untracked\n")
    (repo / "ignored.md").write_text("# Ignored\n")
    assert "untracked.md" in preflight.all_files()
    assert "ignored.md" not in preflight.all_files()


def test_select_groups_markdown_shell_and_cross_engine_browser_tests(repo):
    """Files are grouped by the check that needs them; missing files drop out."""
    browser = repo / "tests/stewardship/browser"
    browser.mkdir(parents=True)
    (browser / "test_both.py").write_text('ENGINES = ["chromium", "webkit"]\n')
    (browser / "test_chromium_only.py").write_text('ENGINES = ["chromium"]\n')
    (browser / "components.py").write_text('ENGINES = ["firefox"]\n')
    (repo / "tools").mkdir()
    (repo / "tools/run.sh").write_text("echo hi\n")
    (repo / "tools/runner").write_text("#!/usr/bin/env bash\necho hi\n")
    (repo / "tools/helper").write_text("#!/usr/bin/env python3\n")
    modules = repo / "tests/stewardship/browser/node_modules/pkg"
    modules.mkdir(parents=True)
    (modules / "README.md").write_text("# Vendored\n")
    paths = [
        "kept.md",
        "gone.md",
        "tests/stewardship/browser/test_both.py",
        "tests/stewardship/browser/test_chromium_only.py",
        "tests/stewardship/browser/components.py",
        "tests/stewardship/browser/node_modules/pkg/README.md",
        "tools/run.sh",
        "tools/runner",
        "tools/helper",
    ]
    assert preflight.select(paths) == {
        "markdown": ["kept.md"],
        "shell": ["tools/run.sh", "tools/runner"],
        "browser": ["tests/stewardship/browser/test_both.py"],
    }


@pytest.mark.parametrize(
    "line,expected",
    [
        ("#!/bin/sh\n", True),
        ("#!/usr/bin/env bash\n", True),
        ("#!/bin/bash -e\n", True),
        ("#!/usr/bin/env python3\n", False),
        ("# bash notes\n", False),
        ("", False),
    ],
)
def test_shell_scripts_are_recognized_by_shebang(line, expected):
    """Extensionless scripts under tools/ are shellchecked by their shebang."""
    assert preflight.is_shell_script("tools/script", line) is expected


def test_stewardship_js_skips_vendored_libraries(tmp_path, monkeypatch):
    """Minified vendor bundles are not ours to check."""
    static = tmp_path / preflight.STATIC_JS / "static"
    (static / "vendor").mkdir(parents=True)
    (static / "ui-v1.js").write_text("")
    (static / "vendor/lib.min.js").write_text("")
    monkeypatch.setattr(preflight, "ROOT", tmp_path)
    assert preflight.stewardship_js() == [static / "ui-v1.js"]


@pytest.mark.parametrize(
    "source,expected",
    [
        # The #1069/#1089 collision: two PRs each added the same constant.
        (
            "(() => {\n  const wireMaxBytes = 1;\n  const wireMaxBytes = 2;\n})();",
            [(3, "wireMaxBytes")],
        ),
        # A second helper of the same name silently replaces the first.
        ("function a() {}\nfunction b() {}\nfunction a() {}\n", [(3, "a")]),
        ("let x;\nasync function x() {}\n", [(2, "x")]),
        ("class A {}\nclass A {}\n", [(2, "A")]),
    ],
)
def test_duplicate_declarations_in_one_scope_are_reported(source, expected):
    """A repeated name in one scope is reported with the repeat's line."""
    assert preflight.duplicate_declarations(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        # Separate blocks and functions are separate scopes.
        "const a = 1;\nif (x) { const a = 2; }\nfunction f() { const a = 3; }\n",
        "(() => { const a = 1; })();\n(() => { const a = 2; })();\n",
        # Destructuring braces still open and close a scope correctly.
        "function f() { const {a} = o; const c = 1; }\nfunction g() { const c = 2; }\n",
        # Names inside comments, strings, templates and regexes are not code.
        "const a = 1; // const a = 2;\n/* function a() {} */\n",
        "const a = \"const a = 2; {\";\nconst b = 'function b() {}';\n",
        "const a = `${ {k: 1}.k } const a = 2 }`;\nconst b = 1;\n",
        "const r = /[}{]const a/g;\nconst a = 1;\nconst q = x / 2 / 3;\n",
        # Expressions, parameters and member names are not declarations.
        "const f = function f() {};\nfor (const i of x) {}\nfor (const i of y) {}\n",
        "const o = { function: 1, const: 2 };\nobj.let = 1;\n",
    ],
)
def test_distinct_scopes_and_non_code_text_are_not_reported(source):
    """Same names in different scopes or in non-code text are fine."""
    assert preflight.duplicate_declarations(source) == []


def test_shipped_stewardship_js_has_no_duplicate_declarations():
    """The real files parse cleanly with the checker (no false positives)."""
    for path in preflight.stewardship_js():
        assert (
            preflight.duplicate_declarations(path.read_text(encoding="utf-8")) == []
        ), path


def test_summary_fails_on_any_failed_check(capsys):
    """Any FAIL row makes the command exit non-zero; skips do not."""
    passing = [preflight.Result("a", "pass"), preflight.Result("b", "skip", "none")]
    assert preflight.summarize(passing, 1.0) == 0
    assert preflight.summarize([*passing, preflight.Result("c", "FAIL")], 1.0) == 1
    assert "Pre-flight FAILED (1 checks)" in capsys.readouterr().out


def test_python_checks_import_this_checkout_first(monkeypatch):
    """Subprocesses see this worktree's src ahead of any inherited path."""
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")
    first, rest = preflight.python_env()["PYTHONPATH"].split(":", 1)
    assert first == str(preflight.ROOT / "src")
    assert rest == "/elsewhere"


# ---------------------------------------------------------------------------
# Process safety (PS-R-…, #2671). Every kill path in this file is stubbed
# (PS-R-017): os.killpg is a recorder for every test (the autouse fixture
# below), and the processes that get stopped are fakes.
# ---------------------------------------------------------------------------

# Above every system's PID limit, so no real process has it (PS-R-017).
FAKE_PID = 999_999_999
TERM = preflight.signal.SIGTERM
KILL = preflight.signal.SIGKILL
INT = preflight.signal.SIGINT


class FakeProcess:
    """A stand-in Popen handle whose communicate() follows a script.

    Each communicate() call takes the next outcome: an exception to raise,
    a callable to call first (it may deliver a signal or raise), or a
    (stdout, stderr) pair, which also marks the process reaped. Every call
    records its timeout in ``timeouts`` (and in ``log``, when given, beside
    the signals); a call without one fails, since limited() and stop()
    must never wait unbounded (PS-R-012, PS-R-015).
    """

    def __init__(self, *outcomes, log=None, **kwargs):
        self.pid = FAKE_PID
        self.returncode = None
        self.outcomes = list(outcomes)
        self.timeouts = []
        self.log = log
        self.kwargs = kwargs

    def communicate(self, input=None, timeout=None):
        assert timeout is not None, "communicate() without a timeout"
        self.timeouts.append(timeout)
        if self.log is not None:
            self.log.append(("communicate", timeout))
        outcome = self.outcomes.pop(0)
        if callable(outcome):
            outcome = outcome()
        if isinstance(outcome, BaseException):
            raise outcome
        self.returncode = 0
        return outcome


def timed_out():
    """The TimeoutExpired a communicate() slice raises."""
    return preflight.subprocess.TimeoutExpired("x", 0)


@pytest.fixture(autouse=True)
def signals(monkeypatch):
    """Record every killpg; fail on any other kill (PS-R-017).

    Autouse: every test here that starts a real program (git, a Python
    probe) goes through limited(), whose stop path would signal it. Each
    test also starts with no interrupt recorded.
    """
    sent = []

    def refuse(*args):
        raise AssertionError(f"unexpected os.kill{args}")

    monkeypatch.setattr(
        preflight.os, "killpg", lambda pid, sig: sent.append((pid, sig))
    )
    monkeypatch.setattr(preflight.os, "kill", refuse)
    monkeypatch.setattr(preflight, "_signals", preflight.SignalState())
    return sent


def ends_on_term(signals):
    """A leader_ended stand-in: the leader ends once TERM has been sent."""
    return lambda _process: (FAKE_PID, TERM) in signals


def test_stop_kills_at_once_a_call_that_ends_on_term(signals, monkeypatch):
    """PS-R-013: TERM, and once the leader ends no more grace; KILL goes to
    the group before the reap, while the leader is unreaped (PS-R-009)."""
    monkeypatch.setattr(preflight, "leader_ended", ends_on_term(signals))
    process = FakeProcess(("", ""), log=signals)
    started = preflight.time.monotonic()
    assert preflight.stop(process, grace=5) == ""
    assert preflight.time.monotonic() - started < 5
    assert signals == [(FAKE_PID, TERM), (FAKE_PID, KILL), ("communicate", 5)]


def test_stop_kills_the_group_after_the_grace(signals, monkeypatch):
    """PS-R-013: a call that ignores TERM gets KILL to its group, not before."""
    monkeypatch.setattr(preflight, "leader_ended", lambda _process: False)
    started = preflight.time.monotonic()
    assert preflight.stop(FakeProcess(("", "")), grace=0.3) == ""
    assert preflight.time.monotonic() - started >= 0.3
    assert signals == [(FAKE_PID, TERM), (FAKE_PID, KILL)]


def test_stop_signals_nothing_once_the_call_was_reaped(signals, monkeypatch):
    """PS-R-009: a reaped leader's PID and group may be reused; drop them.

    stop() returns at once: os.waitid on a reaped child would raise."""

    def reaped(_process):
        raise ChildProcessError

    monkeypatch.setattr(preflight, "leader_ended", reaped)
    process = FakeProcess()
    process.returncode = -9
    assert preflight.stop(process, grace=0) == ""
    assert signals == []


def test_stop_survives_macos_refusing_kill_to_an_exited_leader(monkeypatch):
    """PS-R-013/016: macOS answers killpg to a group holding only an
    exited, unreaped leader with EPERM; the stop still ends and reaps."""
    sent = []

    def killpg(pid, sig):
        sent.append(sig)
        if sig == KILL:
            raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(preflight.os, "killpg", killpg)
    monkeypatch.setattr(preflight, "leader_ended", lambda _process: False)
    process = FakeProcess(("", ""))
    assert preflight.stop(process, grace=0) == ""
    assert sent == [TERM, KILL]
    assert process.returncode == 0


def test_an_interrupt_exits_128_plus_n_when_macos_refuses_kill(monkeypatch):
    """PS-R-016: with killpg refused (EPERM), Ctrl-C mid-call still ends
    the tool with 130, not a traceback and exit 1."""
    monkeypatch.setattr(
        preflight.os, "killpg", Mock(side_effect=PermissionError(1, "EPERM"))
    )
    monkeypatch.setattr(preflight, "leader_ended", lambda _process: False)
    monkeypatch.setattr(preflight, "GRACE", 0)
    monkeypatch.setattr(preflight, "handle_signals", lambda: None)
    fake_popen(
        monkeypatch, lambda: preflight.on_signal(INT, None) or timed_out(), ("", "")
    )
    monkeypatch.setattr(
        preflight, "main", lambda: preflight.limited(["git", "status"], 60)
    )
    assert preflight.entry() == 128 + INT


def test_stop_reports_a_group_that_will_not_end(signals, monkeypatch):
    """PS-R-015: a group KILL cannot end is reported, not reaped forever."""
    monkeypatch.setattr(preflight, "leader_ended", lambda _process: False)
    stuck = FakeProcess(timed_out())
    assert "did not end after KILL" in preflight.stop(stuck, grace=0)
    assert stuck.returncode is None
    assert stuck.timeouts == [0]


def test_stop_kills_a_member_without_pipes_that_outlives_its_leader(monkeypatch):
    """PS-R-013: the leader ends on TERM; a member that ignores TERM and
    holds no output pipe is invisible to communicate(), which returns at
    once. It still gets KILL, sent while the leader is unreaped."""
    alive = {"leader", "member"}

    def killpg(pid, sig):
        assert pid == FAKE_PID
        assert "leader" in alive or process.returncode is None, "after reaping"
        if sig == TERM:
            alive.discard("leader")  # the member ignores TERM
        if sig == KILL:
            alive.clear()

    monkeypatch.setattr(preflight.os, "killpg", killpg)
    monkeypatch.setattr(preflight, "leader_ended", lambda _p: "leader" not in alive)
    process = FakeProcess(("", ""))  # no pipes held: the reap is immediate
    assert preflight.stop(process, grace=5) == ""
    assert alive == set()


@pytest.mark.skipif(
    not hasattr(os, "waitid"), reason="no os.waitid (macOS before 3.13)"
)
def test_leader_ended_sees_an_exit_without_reaping_it():
    """PS-R-009/013: the grace loop's check leaves the leader unreaped."""
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    deadline = preflight.time.monotonic() + 30
    while not preflight.leader_ended(process):
        assert preflight.time.monotonic() < deadline, "the child never ended"
        preflight.time.sleep(0.05)
    assert process.returncode is None
    assert process.wait(timeout=30) == 0


def fake_popen(monkeypatch, *outcomes):
    """Make limited() start a FakeProcess; return the list of those started."""
    started = []

    def popen(command, **kwargs):
        started.append(FakeProcess(*outcomes, command=command, **kwargs))
        return started[-1]

    monkeypatch.setattr(preflight.subprocess, "Popen", popen)
    return started


def interrupt_then_slice_ends():
    """A communicate() outcome: Ctrl-C arrives mid-wait, then the slice ends."""
    preflight.on_signal(INT, None)
    return timed_out()


def test_limited_stops_and_records_a_call_past_its_limit(signals, monkeypatch, capsys):
    """PS-R-004/005/012/013/014: own session, /dev/null, stopped, recorded."""
    monkeypatch.setattr(preflight, "leader_ended", ends_on_term(signals))
    started = fake_popen(monkeypatch, timed_out(), ("", ""))
    with pytest.raises(preflight.TimedOut) as raised:
        preflight.limited(["git", "status"], 0, what="git status")
    assert str(raised.value).startswith("stopped git status at its 0 s limit after ")
    assert str(raised.value) in capsys.readouterr().out
    assert signals == [(FAKE_PID, TERM), (FAKE_PID, KILL)]
    kwargs = started[0].kwargs
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] == preflight.subprocess.DEVNULL
    assert started[0].timeouts == [0, preflight.GRACE]


def test_limited_waits_in_short_slices_up_to_its_limit(monkeypatch):
    """PS-R-012/016: no wait is longer than POLL, so a held signal is seen."""
    started = fake_popen(monkeypatch, timed_out(), timed_out(), ("out", "err"))
    completed = preflight.limited(["git", "status"], 60)
    assert (completed.returncode, completed.stdout) == (0, "out")
    assert len(started[0].timeouts) == 3
    assert all(0 < timeout <= preflight.POLL for timeout in started[0].timeouts)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), "interrupted", OSError()])
def test_limited_stops_the_call_when_anything_interrupts_it(
    signals, monkeypatch, error
):
    """PS-R-016: an error mid-call stops the call's group, then propagates."""
    if error == "interrupted":
        error = preflight.Interrupted(preflight.signal.SIGHUP)
    monkeypatch.setattr(preflight, "leader_ended", ends_on_term(signals))
    fake_popen(monkeypatch, error, ("", ""))
    with pytest.raises(type(error)):
        preflight.limited(["git", "status"], 5)
    assert signals == [(FAKE_PID, TERM), (FAKE_PID, KILL)]


def test_a_held_interrupt_stops_the_call_and_says_so(signals, monkeypatch, capsys):
    """PS-R-016: Ctrl-C during a call is held, seen between slices, and the
    call's group is stopped before Interrupted propagates."""
    monkeypatch.setattr(preflight, "leader_ended", ends_on_term(signals))
    started = fake_popen(monkeypatch, interrupt_then_slice_ends, ("", ""))
    with pytest.raises(preflight.Interrupted) as raised:
        preflight.limited(["git", "status"], 60, what="git status")
    assert raised.value.signum == INT
    assert signals == [(FAKE_PID, TERM), (FAKE_PID, KILL)]
    assert started[0].returncode == 0
    assert "stopped git status after " in capsys.readouterr().out


def test_an_interrupt_reports_a_group_that_will_not_end(monkeypatch, capsys):
    """PS-R-015: the interrupt path prints stop()'s note too."""
    monkeypatch.setattr(preflight, "leader_ended", lambda _process: False)
    monkeypatch.setattr(preflight, "GRACE", 0)
    fake_popen(monkeypatch, KeyboardInterrupt(), timed_out())
    with pytest.raises(KeyboardInterrupt):
        preflight.limited(["git", "status"], 60, what="git status")
    out = capsys.readouterr().out
    assert "stopped git status after " in out
    assert "did not end after KILL" in out


def test_ctrl_c_during_a_timeouts_stop_lets_the_stop_finish(
    signals, monkeypatch, capsys
):
    """PS-R-016: a Ctrl-C while a timed-out call is being stopped is held:
    KILL is still sent, the call is reaped and the timeout recorded, and
    only then does Interrupted propagate (in place of TimedOut)."""
    checks = []

    def leader_ended(_process):
        if not checks:
            preflight.on_signal(INT, None)  # arrives during the grace
        checks.append(True)
        return False

    monkeypatch.setattr(preflight, "leader_ended", leader_ended)
    monkeypatch.setattr(preflight, "GRACE", 0.2)
    started = fake_popen(monkeypatch, timed_out(), ("", ""))
    with pytest.raises(preflight.Interrupted):
        preflight.limited(["git", "status"], 0, what="git status")
    assert signals == [(FAKE_PID, TERM), (FAKE_PID, KILL)]
    assert started[0].returncode == 0
    assert "stopped git status at its 0 s limit" in capsys.readouterr().out


def test_a_cleanup_call_runs_to_its_end_through_an_interrupt(signals, monkeypatch):
    """PS-R-016: with stop_on_interrupt=False the interrupt waits for the
    call (nothing is signalled), then propagates."""
    started = fake_popen(monkeypatch, interrupt_then_slice_ends, ("", ""))
    with pytest.raises(preflight.Interrupted):
        preflight.limited(["docker", "rm"], 60, stop_on_interrupt=False)
    assert signals == []
    assert started[0].returncode == 0


def test_held_raises_a_signal_once_the_outermost_hold_ends(monkeypatch):
    """PS-R-016: inside held() a signal is only recorded; it is raised when
    the outermost hold ends, also in place of an error, and only once."""
    with pytest.raises(preflight.Interrupted) as raised, preflight.held():
        with preflight.held():
            preflight.on_signal(preflight.signal.SIGHUP, None)
        reached = True
        raise preflight.TimedOut("stopped")
    assert reached
    assert raised.value.signum == preflight.signal.SIGHUP
    with preflight.held():
        pass  # already raised: not raised again


def test_limited_runs_a_real_call_in_its_own_session_with_null_stdin(signals):
    """PS-R-004/005: a real child leads its own session and reads /dev/null."""
    probe = "import os, sys; print(sys.stdin.read() == '', os.getsid(0) == os.getpid())"
    completed = preflight.limited([sys.executable, "-c", probe], 60)
    assert completed.returncode == 0
    assert completed.stdout.split() == ["True", "True"]
    assert signals == []


def test_first_signal_interrupts_and_later_ones_do_nothing():
    """PS-R-016: the first HUP/INT/TERM raises; later ones are caught no-ops."""
    with pytest.raises(preflight.Interrupted) as raised:
        preflight.on_signal(TERM, None)
    assert raised.value.signum == TERM
    assert preflight.on_signal(INT, None) is None
    assert preflight.on_signal(preflight.signal.SIGHUP, None) is None


def handled(monkeypatch, ignored=()):
    """Run handle_signals with the signal state stubbed: ``ignored`` read as
    "ignore", the rest as default. Returns the handlers it set, in order,
    and the masks it set; pytest's own signal state is never changed."""
    sig = preflight.signal
    installed, masks = [], []
    monkeypatch.setattr(
        sig, "signal", lambda signum, handler: installed.append((signum, handler))
    )
    monkeypatch.setattr(
        sig, "getsignal", lambda n: sig.SIG_IGN if n in ignored else sig.SIG_DFL
    )
    monkeypatch.setattr(
        sig, "pthread_sigmask", lambda how, mask: masks.append((how, set(mask)))
    )
    preflight.handle_signals()
    return installed, masks


def test_handle_signals_catches_hup_int_term_and_resets_sigchld(monkeypatch):
    """PS-R-003/016: HUP, INT and TERM go to on_signal, SIGCHLD to its
    default, the mask is emptied, and nothing is set to "ignore"."""
    sig = preflight.signal
    installed, masks = handled(monkeypatch)
    assert installed == [
        (sig.SIGCHLD, sig.SIG_DFL),
        (sig.SIGHUP, preflight.on_signal),
        (INT, preflight.on_signal),
        (TERM, preflight.on_signal),
    ]
    assert masks == [(sig.SIG_SETMASK, set())]


def test_handle_signals_resets_signals_ignored_at_start(monkeypatch):
    """PS-R-003 (#2671 H10): a signal ignored when the tool started, such as
    QUIT or HUP under nohup, is set back to its default before any call
    starts, so the calls do not inherit it; SIGPIPE and SIGXFSZ, which
    Python ignores itself and Popen resets in each child, are left alone.
    A caught signal ignored at start (HUP) still ends with its handler."""
    sig = preflight.signal
    ignored = {sig.SIGQUIT, sig.SIGUSR1, sig.SIGHUP, sig.SIGPIPE, sig.SIGXFSZ}
    installed, _ = handled(monkeypatch, ignored)
    defaults = {n for n, handler in installed if handler == sig.SIG_DFL}
    assert defaults == {sig.SIGQUIT, sig.SIGUSR1, sig.SIGHUP, sig.SIGCHLD}
    assert dict(installed)[sig.SIGHUP] == preflight.on_signal
    assert not {sig.SIGPIPE, sig.SIGXFSZ} & {n for n, _ in installed}
    assert sig.SIG_IGN not in {handler for _, handler in installed}


def test_an_interrupt_exits_with_128_plus_the_signal(monkeypatch):
    """PS-R-016: a shell caller sees 129, 130 or 143."""
    monkeypatch.setattr(preflight, "handle_signals", lambda: None)

    def interrupted():
        raise preflight.Interrupted(preflight.signal.SIGHUP)

    monkeypatch.setattr(preflight, "main", interrupted)
    assert preflight.entry() == 128 + preflight.signal.SIGHUP


@pytest.mark.parametrize("value", ["60", "1800", "7200"])
def test_browser_timeout_accepts_whole_seconds_in_bounds(value):
    """PS-R-012: --browser-timeout within 60 to 7200 seconds."""
    args = preflight.parse_args(["--browser-timeout", value])
    assert args.browser_timeout == int(value)


@pytest.mark.parametrize("value", ["0", "59", "7201", "-5", "+90", "9_0", "1e3", ""])
def test_browser_timeout_refuses_values_out_of_bounds(value, capsys):
    """PS-R-012: anything else is refused with the bounds in the message."""
    with pytest.raises(SystemExit) as raised:
        preflight.parse_args(["--browser-timeout", value])
    assert raised.value.code == 2
    assert "whole number of seconds from 60 to 7200" in capsys.readouterr().err


def test_every_program_starts_through_limited():
    """PS-R-001/012: one Popen, in limited(); no other spawn, no shell=True."""
    source = SCRIPT.read_text()
    forbidden = {("os", "system"), ("os", "popen"), ("os", "execv")} | {
        ("subprocess", name)
        for name in ("run", "call", "check_call", "check_output", "Popen", "getoutput")
    }
    found = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef):
            continue
        for node in ast.walk(function):
            func = node.func if isinstance(node, ast.Call) else None
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and (func.value.id, func.attr) in forbidden
            ):
                found.append((function.name, func.attr))
    assert found == [("limited", "Popen")]
    assert "shell=True" not in source


@pytest.fixture
def browser_run(monkeypatch):
    """check_browsers with the image, the checkout and every call faked.

    Returns (calls, outcomes): each limited() call's command, keyword
    arguments and whether signals were held (``held()``) are appended to
    calls; outcomes maps a command's second word to what to raise or
    return, or to a callable that gives it.
    """
    calls, outcomes = [], {}

    def limited(command, limit, **kwargs):
        calls.append((command, kwargs, preflight._signals.holding > 0))
        outcome = outcomes.get(
            command[1], subprocess.CompletedProcess(command, 0, b"1 passed", b"")
        )
        if callable(outcome) and not isinstance(outcome, BaseException):
            outcome = outcome()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(preflight, "limited", limited)
    monkeypatch.setattr(preflight, "browser_image", lambda: "image:tag")
    monkeypatch.setattr(preflight, "all_files", lambda: [])
    monkeypatch.setattr(preflight.shutil, "which", lambda _name: "/usr/bin/docker")
    return calls, outcomes


ODD_FILE = "tests/stewardship/browser/test_a b';$(touch x) -k.py"


def container_name(command):
    """The --name value of a docker run command."""
    return command[command.index("--name") + 1]


def assert_removed(calls):
    """The last call removed the run's container by its exact name, as a
    cleanup step an interrupt does not stop (PS-R-010, PS-R-016)."""
    (run, _, _), (remove, kwargs, held) = calls[0], calls[-1]
    assert remove == ["docker", "rm", "-f", container_name(run)]
    assert kwargs == {"stop_on_interrupt": False}
    assert held


def test_browser_container_is_bounded_and_takes_files_as_arguments(browser_run):
    """PS-R-019 and PS-R-001: the recipe states init, pids, network, user,
    HOME and the exact name; the script is constant and the files arrive as
    positional arguments, unchanged."""
    calls, _outcomes = browser_run
    result = preflight.check_browsers([ODD_FILE], 60)
    assert result.status == "pass"
    ((command, _kwargs, _held),) = calls
    pairs = set(zip(command, command[1:], strict=False))
    assert {
        ("--pids-limit", "4096"),
        ("--network", "none"),
        ("--user", preflight.BROWSER_USER),
        ("-e", f"HOME={preflight.BROWSER_HOME}"),
    } <= pairs
    assert "--init" in command
    image = command.index("image:tag")
    assert command[image:] == [
        "image:tag",
        "bash",
        "-c",
        preflight.BROWSER_SCRIPT,
        "bash",
        "firefox or webkit",
        ODD_FILE,
    ]


def test_browser_container_name_is_unique_beyond_the_pid(browser_run):
    """PS-R-019: the PID plus a random suffix, so a reused PID cannot meet
    a container that an earlier, killed run left behind."""
    calls, _outcomes = browser_run
    preflight.check_browsers([ODD_FILE], 60)
    preflight.check_browsers([ODD_FILE], 60)
    first, second = (container_name(command) for command, _, _ in calls)
    assert first.startswith(f"parishkit-preflight-{os.getpid()}-")
    assert first != second


def test_browser_timeout_removes_exactly_its_container(browser_run, capsys):
    """PS-R-010/014: the timeout is recorded and the named container removed."""
    calls, outcomes = browser_run
    outcomes["run"] = preflight.TimedOut("stopped container at its 60 s limit")
    result = preflight.check_browsers([ODD_FILE], 60)
    assert_removed(calls)
    assert result.status == "FAIL"
    assert result.detail.startswith("stopped container at its 60 s limit")


def test_browser_interrupt_removes_its_container_then_propagates(browser_run):
    """PS-R-016: Ctrl-C mid-run still removes the container by its name."""
    calls, outcomes = browser_run
    outcomes["run"] = preflight.Interrupted(INT)
    with pytest.raises(preflight.Interrupted):
        preflight.check_browsers([ODD_FILE], 60)
    assert_removed(calls)


def test_ctrl_c_during_removal_after_a_timeout_still_removes(browser_run):
    """PS-R-016: a Ctrl-C while the timed-out container is being removed is
    held until the removal ends, then propagates."""
    calls, outcomes = browser_run
    outcomes["run"] = preflight.TimedOut("stopped container at its 60 s limit")

    finished = []

    def removed():
        preflight.on_signal(INT, None)
        finished.append(True)
        return subprocess.CompletedProcess([], 0, "", "")

    outcomes["rm"] = removed
    with pytest.raises(preflight.Interrupted):
        preflight.check_browsers([ODD_FILE], 60)
    assert_removed(calls)
    assert finished


def test_ctrl_c_right_after_a_browser_timeout_still_removes(browser_run):
    """PS-R-016: a signal that arrives as the run times out, before the
    removal starts, cannot skip the removal: the run and its removal are
    held as one region, so the signal is raised only after both."""
    calls, outcomes = browser_run

    def run_times_out():
        preflight.on_signal(INT, None)
        return preflight.TimedOut("stopped container at its 60 s limit")

    outcomes["run"] = run_times_out
    with pytest.raises(preflight.Interrupted):
        preflight.check_browsers([ODD_FILE], 60)
    assert_removed(calls)
    assert calls[0][2], "the docker run was not held"
