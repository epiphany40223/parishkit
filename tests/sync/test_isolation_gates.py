"""Sync's tests that start a real script or real containers stay off a Mac
(#2838).

The smoke.sh tests (test_smoke_script.py) run a script that runs the real
``timeout`` with a kill after it, so the module is marked ``container_only``
whole and the root conftest's gate (tests/conftest.py, #2743) refuses them
anywhere but Linux with ``PARISHKIT_CONTAINER_TESTS=1``. The built-image
tests (tests/sync/image) start real containers, so tests/sync/conftest.py
collects them only on Linux, even with their variable set. Nothing here
runs a marked test or starts a process: the smoke module's tests are only
collected, and the gates are called directly.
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
}
ISOLATION = "PARISHKIT_CONTAINER_TESTS"
IMAGE = "PARISHKIT_RUN_SYNC_IMAGE_TESTS"
BUILT_IMAGE_TESTS = sync_conftest.IMAGE_TESTS / "test_built_image.py"


class Options:
    """The little of pytest's config the gate's collection hook reads."""

    def __init__(self, *refusing):
        self.refusing = refusing
        self.hook = self
        self.deselected = []

    def getoption(self, name, default=None):
        """Only the skip-refusing options are ever set."""
        return name in self.refusing

    def pytest_deselected(self, items):
        """Record what the gate left out."""
        self.deselected += items


def smoke_items(request):
    """The smoke module's tests, collected (never run) in this session."""
    module = pytest.Module.from_parent(request.session, path=SMOKE)
    return [item for item in module.collect() if isinstance(item, pytest.Function)]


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


def test_the_smoke_module_holds_the_smoke_tests(request):
    """Every test that runs smoke.sh is in the marked module, so moving one
    back out (unmarked) fails here."""
    names = {item.originalname for item in smoke_items(request)}
    assert names == SMOKE_TESTS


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
def test_the_smoke_tests_are_refused_unless_isolated(request, platform, environ):
    """Off Linux, or without the variable, a run that refuses skips leaves
    every smoke test out, and any other run skips each one; only Linux
    with the variable keeps them as they are."""
    isolated = platform == "linux" and environ.get(ISOLATION) == "1"
    items = smoke_items(request)
    count = len(items)
    options = Options("--require-no-skips")
    gate(request, platform, environ).pytest_collection_modifyitems(options, items)
    if isolated:
        assert len(items) == count and not options.deselected
    else:
        assert items == [] and len(options.deselected) == count
    items = smoke_items(request)
    gate(request, platform, environ).pytest_collection_modifyitems(Options(), items)
    skipped = [item for item in items if item.get_closest_marker("skip")]
    assert len(skipped) == (0 if isolated else count)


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
