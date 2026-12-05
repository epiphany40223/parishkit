"""The host checks every tool makes first (R-REF-9), and the launch."""

import sys
import types

import pytest

from parishkit.sync.host import runtime


def test_linux_by_both_the_interpreter_and_the_kernel_passes():
    assert runtime.platform_refusal("linux", "Linux") is None


@pytest.mark.parametrize(
    ("platform", "ostype"),
    [("darwin", None), ("linux", None), ("linux", "Darwin"), ("darwin", "Linux")],
)
def test_anything_else_is_refused_naming_what_it_found(platform, ostype):
    reason = runtime.platform_refusal(platform, ostype)
    assert "only on Linux" in reason
    assert repr(platform) in reason and repr(ostype) in reason


def test_python_3_12_and_newer_pass():
    assert runtime.version_refusal((3, 12, 3), "/usr/bin/python3") is None
    assert runtime.version_refusal((3, 13, 0), "/usr/bin/python3") is None
    assert runtime.version_refusal((4, 0), "/usr/bin/python3") is None


def test_an_older_python_is_refused_naming_both_versions():
    # It names the interpreter running: sudo may have found another one.
    reason = runtime.version_refusal((3, 10, 12), "/usr/local/bin/python3")
    assert "/usr/local/bin/python3 is Python 3.10" in reason
    assert "/usr/bin/python3" in reason
    assert "Python 3.12 or newer" in reason


def test_missing_standard_modules_are_named():
    assert runtime.modules_refusal([]) is None
    reason = runtime.modules_refusal(["ssl", "sqlite3"])
    assert "ssl, sqlite3" in reason and "apt-get install" in reason


def test_only_root_passes():
    assert runtime.root_refusal(0) is None
    assert "as root, and this is user ID 1000" in runtime.root_refusal(1000)


def test_missing_modules_finds_only_absent_ones():
    names = ["json", "parishkit_sync_no_such_module"]
    assert runtime.missing_modules(names) == ["parishkit_sync_no_such_module"]


def test_a_module_whose_extension_is_missing_counts_as_missing(tmp_path, monkeypatch):
    # As ssl.py is when a distribution splits _ssl out: found, not usable.
    (tmp_path / "parishkit_sync_split.py").write_text(
        "import parishkit_sync_no_such_extension\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "parishkit_sync_split", raising=False)
    assert runtime.missing_modules(["parishkit_sync_split"]) == ["parishkit_sync_split"]


def test_the_kernel_name_is_read_and_an_unreadable_one_is_none(tmp_path):
    (tmp_path / "ostype").write_text("Linux\n", encoding="ascii")
    assert runtime.read_ostype(tmp_path / "ostype") == "Linux"
    assert runtime.read_ostype(tmp_path / "missing") is None
    (tmp_path / "binary").write_bytes(b"\xff\xfe")
    assert runtime.read_ostype(tmp_path / "binary") is None


def host(monkeypatch, platform="linux", ostype="Linux", version=(3, 12, 3), euid=0):
    """Make ``runtime`` see a host with these facts.

    Its ``sys`` and ``os`` are replaced by stand-ins, so the real
    ``sys.platform`` and the rest stay as they are for everything else.
    """
    stand_in = types.SimpleNamespace(
        platform=platform,
        version_info=version,
        executable="/usr/bin/python3",
        stderr=sys.stderr,
        exit=sys.exit,
    )
    monkeypatch.setattr(runtime, "sys", stand_in)
    monkeypatch.setattr(runtime, "os", types.SimpleNamespace(geteuid=lambda: euid))
    monkeypatch.setattr(runtime, "read_ostype", lambda: ostype)


def never(*args):
    """A check that must not run, because an earlier one refused."""
    raise AssertionError("a check ran after an earlier refusal")


def test_the_checks_run_in_order_and_stop_at_the_first_refusal(monkeypatch):
    # Off Linux nothing else is asked: a Mac's old Python and its user
    # are not the reason given, and the later checks never run.
    host(monkeypatch, platform="darwin", ostype=None, version=(3, 9), euid=501)
    with monkeypatch.context() as later:
        later.setattr(runtime, "version_refusal", never)
        later.setattr(runtime, "missing_modules", never)
        later.setattr(runtime.os, "geteuid", never)
        assert "only on Linux" in runtime.refusal(["parishkit_sync_no_such_module"])
    # Linux by the interpreter but not by the kernel (an emulation layer):
    # the kernel's own name is what counts.
    host(monkeypatch, ostype="Darwin")
    assert "only on Linux" in runtime.refusal([])
    host(monkeypatch, version=(3, 9), euid=501)
    assert "Python 3.12" in runtime.refusal(["parishkit_sync_no_such_module"])
    host(monkeypatch, euid=501)
    assert "not installed" in runtime.refusal(["parishkit_sync_no_such_module"])
    assert "as root" in runtime.refusal(["json"])
    host(monkeypatch)
    assert runtime.refusal(["json"]) is None


def test_a_refused_run_says_why_and_exits_1(monkeypatch, capsys):
    host(monkeypatch, euid=1000)
    with pytest.raises(SystemExit) as stopped:
        runtime.run("parishkit-sync", (), ("json",), "json", "1.2.3")
    assert stopped.value.code == 1
    assert capsys.readouterr().err == (
        "parishkit-sync: This tool must run as root, and this is user ID 1000: "
        "run it with sudo.\n"
    )


ENTRY = "parishkit_sync_test_entry"


@pytest.fixture
def entry(monkeypatch):
    """A tool entry module whose main records its release."""
    module = types.ModuleType(ENTRY)
    module.main = lambda release: module.calls.append(release) or 7
    module.calls = []
    monkeypatch.setitem(sys.modules, ENTRY, module)
    return module


def test_a_passing_host_imports_every_module_before_the_tool_runs(monkeypatch, entry):
    imported = []
    real = runtime.importlib.import_module

    def import_module(name):
        imported.append((name, list(entry.calls)))
        return real(name)

    # runtime's own importlib is replaced, not the real module's function.
    monkeypatch.setattr(
        runtime, "importlib", types.SimpleNamespace(import_module=import_module)
    )
    host(monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        runtime.run("t", ("textwrap",), ("json", ENTRY, "string"), ENTRY, "1.2.3")
    # The needed standard module is imported by the checks first; then every
    # module of the tool, all before main ran; main's status is the exit.
    assert imported == [("textwrap", []), ("json", []), (ENTRY, []), ("string", [])]
    assert entry.calls == ["1.2.3"]
    assert stopped.value.code == 7
