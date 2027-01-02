"""Sync's tests that start a real script or real containers stay off a Mac
(#2838).

The smoke.sh tests (test_smoke_script.py) run a script that runs the real
``timeout`` with a kill after it, so the module is marked ``container_only``
whole, listed in the root conftest's gate (tests/conftest.py, #2743, #2890)
and guarded at its top: anywhere but Linux with
``PARISHKIT_CONTAINER_TESTS=1`` it is left out before import, or refused if
named. The built-image tests (tests/sync/image) start real containers, so
tests/sync/conftest.py collects them only on Linux, even with their variable
set. Nothing here imports the smoke module, runs a test or starts a process:
the smoke module is only read as text, and the gates are called directly.
"""

import ast
import sys
from pathlib import Path

import pytest

from . import conftest as sync_conftest

SMOKE = Path(__file__).with_name("test_smoke_script.py")
# The tests that run smoke.sh, or its functions, as a program.
SMOKE_TESTS = {
    "test_the_smoke_test_is_executable_strict_and_refuses_tags",
    "test_the_smoke_cleanup_removes_each_container_and_volume_alone",
    "test_a_redirected_call_still_reports_its_failure",
    "test_caddys_check_must_fail_on_its_own_against_a_stopped_caddy",
    "test_sync_is_asked_again_whether_it_is_idle",
    "test_only_the_look_at_a_backup_has_syncs_data_read_only",
}
ISOLATION = "PARISHKIT_CONTAINER_TESTS"
IMAGE = "PARISHKIT_RUN_SYNC_IMAGE_TESTS"
BUILT_IMAGE_TESTS = sync_conftest.IMAGE_TESTS / "test_built_image.py"


class Options:
    """The little of pytest's config the gate's ignore hook reads."""

    def getini(self, name):
        """Pytest's default test-module patterns."""
        assert name == "python_files"
        return ["test_*.py", "*_test.py"]


def gate(request, platform, environ):
    """The root conftest's container_only gate for a platform and
    environment."""
    plugin = request.config.pluginmanager.get_plugin("container_only")
    return type(plugin)(platform, environ)


def test_the_smoke_module_is_marked_whole():
    """Read as text: the module-wide mark covers any test added later."""
    tree = ast.parse(SMOKE.read_text())
    assert any(
        isinstance(node, ast.Assign)
        and [ast.unparse(target) for target in node.targets] == ["pytestmark"]
        and ast.unparse(node.value) == "pytest.mark.container_only"
        for node in tree.body
    )


def defined_tests(text):
    """The test names a module's text defines, as pytest would collect them:
    top-level ``test*`` functions, plain or async, and the ``test*`` methods
    of top-level ``Test*`` classes (as ``Class::method``)."""
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    names = set()
    for node in ast.parse(text).body:
        if isinstance(node, functions) and node.name.startswith("test"):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            names.update(
                f"{node.name}::{method.name}"
                for method in node.body
                if isinstance(method, functions) and method.name.startswith("test")
            )
    return names


def test_the_test_names_include_async_and_class_tests():
    """An async or class-based smoke test added later is seen too."""
    text = (
        "def test_plain(): pass\n"
        "async def test_async(): pass\n"
        "def helper(): pass\n"
        "class TestGroup:\n"
        "    def test_method(self): pass\n"
        "    async def test_async_method(self): pass\n"
        "    def helper(self): pass\n"
        "class Helper:\n"
        "    def test_ignored(self): pass\n"
    )
    assert defined_tests(text) == {
        "test_plain",
        "test_async",
        "TestGroup::test_method",
        "TestGroup::test_async_method",
    }


def test_the_smoke_module_holds_the_smoke_tests():
    """Every test that runs smoke.sh is in the marked module, so moving one
    back out (unmarked) fails here. Read as text, never imported."""
    assert defined_tests(SMOKE.read_text()) == SMOKE_TESTS


@pytest.mark.parametrize(
    "environ",
    [
        {ISOLATION: "1"},
        {},
        # CI alone is not enough, nor is the variable on a Mac.
        {"CI": "true"},
    ],
)
@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_the_smoke_module_is_left_out_unless_isolated(request, platform, environ):
    """The smoke module is on the gate's list; off Linux, or without the
    variable, a directory run leaves it out before import. Only Linux with
    the variable collects it."""
    isolated = platform == "linux" and environ.get(ISOLATION) == "1"
    plugin = gate(request, platform, environ)
    assert plugin.container_only_file(SMOKE)
    assert plugin.pytest_ignore_collect(SMOKE, Options()) is (
        None if isolated else True
    )


@pytest.mark.parametrize(
    ("platform", "environ", "collected"),
    [
        ("linux", {IMAGE: "1", "SYNC_IMAGE": "sha256:" + "0" * 64}, True),
        ("linux", {}, False),
        ("linux", {IMAGE: "true"}, False),
        # A Mac with the variable and an image exported still leaves them out.
        ("darwin", {IMAGE: "1", "SYNC_IMAGE": "sha256:" + "0" * 64}, False),
        ("darwin", {IMAGE: "1", ISOLATION: "1"}, False),
        ("win32", {IMAGE: "1"}, False),
    ],
)
def test_the_built_image_tests_are_collected_only_on_linux(
    monkeypatch, platform, environ, collected
):
    """The image gate needs Linux as well as its variable (#2838)."""
    assert sync_conftest.collects(IMAGE, True, platform, environ) is collected
    monkeypatch.setattr(sys, "platform", platform)
    for name in (IMAGE, "SYNC_IMAGE", ISOLATION):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    for path in (sync_conftest.IMAGE_TESTS, BUILT_IMAGE_TESTS):
        ignored = sync_conftest.pytest_ignore_collect(path, None)
        assert ignored is (None if collected else True), path


def test_the_browser_gate_still_needs_only_its_variable(monkeypatch):
    """Sync's browser tests run on a developer's Mac too: only the image
    gate is Linux-only."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("PARISHKIT_RUN_SYNC_BROWSER_TESTS", "1")
    assert (
        sync_conftest.pytest_ignore_collect(sync_conftest.BROWSER_TESTS, None) is None
    )
    monkeypatch.delenv("PARISHKIT_RUN_SYNC_BROWSER_TESTS")
    assert sync_conftest.pytest_ignore_collect(sync_conftest.BROWSER_TESTS, None)
