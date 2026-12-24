"""How a carrier collects the non-database baseline side by side (#3856).

No test here stops a process: the group stop is a recorder (PS-R-017), and
the one real collection reads a synthetic tree.
"""

import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from parishkit.stewardship import quality_ci as ci

ROOT = Path(__file__).resolve().parents[2]
DATABASE, BROWSER = ci.BASELINE_APART


@pytest.fixture
def tree(tmp_path):
    """A stand-in checkout with both directories collected apart."""
    for name in ci.BASELINE_APART:
        (tmp_path / name).mkdir(parents=True)
    return tmp_path


@pytest.fixture
def stopped(monkeypatch):
    """Record what is stopped, by stand-in, instead of signalling."""
    record = []
    monkeypatch.setattr(ci.quality_process, "stop_groups", record.extend)
    return record


def test_the_directories_apart_are_real_and_disjoint():
    """A renamed directory would silently be collected with the rest again,
    and one inside another would be collected twice."""
    for name in ci.BASELINE_APART:
        assert (ROOT / name).is_dir(), name
        assert name.startswith(f"{ci.BASELINE_TESTS}/")
        assert not any(
            other.startswith(f"{name}/") for other in ci.BASELINE_APART if other != name
        )


def test_one_collector_for_each_directory_and_one_for_the_rest(tree, monkeypatch):
    """The rest leaves out exactly the directories that have a collector of
    their own, all run at once, each has the whole collection's limit, and
    their tests come back as one sorted list."""
    together = threading.Barrier(3, timeout=30)
    calls = {}

    def collect(root, target, *, timeout, apart, on_start):
        """Wait until every collector runs, then find one test."""
        assert root == tree
        calls[target] = (timeout, list(apart))
        together.wait()
        return [f"{target}/test_a.py::test_a"]

    monkeypatch.setattr(ci, "collection", collect)
    found = ci.carrier_collection(tree)
    limit = ci.BASELINE_COLLECTION_SECONDS
    assert calls == {
        ci.BASELINE_TESTS: (limit, [DATABASE, BROWSER]),
        DATABASE: (limit, []),
        BROWSER: (limit, []),
    }
    assert found == sorted(f"{target}/test_a.py::test_a" for target in calls)


def test_a_missing_directory_is_neither_collected_nor_left_out(tree, monkeypatch):
    """pytest refuses to collect a directory that is not there."""
    (tree / BROWSER).rmdir()
    calls = {}
    monkeypatch.setattr(
        ci,
        "collection",
        lambda root, target, *, apart, **options: calls.setdefault(target, apart) or [],
    )
    ci.carrier_collection(tree)
    assert calls == {ci.BASELINE_TESTS: [DATABASE], DATABASE: ()}


@pytest.mark.parametrize("failing", [ci.BASELINE_TESTS, *ci.BASELINE_APART])
@pytest.mark.parametrize("late", [False, True])
def test_a_failed_collector_stops_the_others(tree, monkeypatch, stopped, late, failing):
    """Whichever collector fails first, those still running are stopped at
    once, also one that starts only afterwards, rather than left to end or
    reach their limit."""
    ended = threading.Event()
    running = threading.Barrier(3, timeout=30)

    def collect(root, target, *, on_start, **options):
        """One fails; the other two run until they are stopped."""
        if target == failing:
            if not late:
                running.wait()
            raise KeyboardInterrupt
        if late:
            assert ended.wait(30)
        on_start(target)
        if not late:
            running.wait()
            assert ended.wait(30)
        return []

    def stop(processes):
        """Record the stand-ins, and that the first stop has happened."""
        stopped.extend(processes)
        ended.set()

    monkeypatch.setattr(ci.quality_process, "stop_groups", stop)
    monkeypatch.setattr(ci, "collection", collect)
    with pytest.raises(KeyboardInterrupt):
        ci.carrier_collection(tree)
    assert sorted(stopped) == sorted(
        {ci.BASELINE_TESTS, *ci.BASELINE_APART} - {failing}
    )


def test_an_interrupt_while_the_collectors_start_stops_them(tree, monkeypatch, stopped):
    """A TERM can arrive before every collector is submitted; the one already
    running is stopped, not waited for."""
    ended = threading.Event()
    running = threading.Event()

    def collect(root, target, *, on_start, **options):
        """Run until stopped."""
        on_start(target)
        running.set()
        assert ended.wait(30)
        return []

    class Pool(ci.ThreadPoolExecutor):
        """Interrupted at the second submit."""

        def submit(self, *args, **options):
            if running.is_set():
                raise SystemExit(143)
            future = super().submit(*args, **options)
            assert running.wait(30)
            return future

    def stop(processes):
        """Record the stand-ins and let them end."""
        stopped.extend(processes)
        ended.set()

    monkeypatch.setattr(ci.quality_process, "stop_groups", stop)
    monkeypatch.setattr(ci, "collection", collect)
    monkeypatch.setattr(ci, "ThreadPoolExecutor", Pool)
    with pytest.raises(SystemExit):
        ci.carrier_collection(tree)
    assert stopped == [ci.BASELINE_TESTS]


def test_a_failed_collector_is_named(tree, monkeypatch, capsys):
    """With three at once, the log says which one failed, and how."""
    result = subprocess.CompletedProcess([], 2, "import error\n", "")
    monkeypatch.setattr(ci.quality_process, "run", lambda *args, **options: result)
    with pytest.raises(subprocess.CalledProcessError):
        ci.collection(tree, DATABASE, timeout=1)
    printed = capsys.readouterr().err
    assert "import error" in printed
    assert f"collecting {DATABASE} ended with status 2" in printed


def test_only_a_carriers_split_is_collected_side_by_side(tree, monkeypatch):
    """validate's split, which the carriers' are compared with, comes from
    one collection of the unsplit suite."""
    nodes = [f"tests/test_{n}.py::test_a" for n in range(ci.BASELINE_PARTS)]
    monkeypatch.setattr(ci, "tree_digest", lambda root: "tree")
    monkeypatch.setattr(ci, "baseline_collection", lambda root: nodes)
    monkeypatch.setattr(ci, "carrier_collection", lambda root: [*nodes, "x.py::y"])
    assert ci.collect_baseline_split(tree)["universe"]["count"] == len(nodes)
    split = ci.collect_baseline_split(tree, carrier=True)
    assert split["universe"]["count"] == len(nodes) + 1


def test_a_container_only_file_is_answered_for_by_its_own_collector():
    """The rest is not asked for a listed file in a directory apart; that
    directory's collector is (PS-R-018)."""
    listed = f"{DATABASE}/test_x.py"
    output = f'PARISHKIT_CONTAINER_ONLY_FILES=["{listed}", "tests/test_y.py"]\n'
    missing = ci.missing_container_only
    assert missing(output, "tests", [], ci.BASELINE_APART) == ["tests/test_y.py"]
    assert missing(output, "tests", []) == [listed, "tests/test_y.py"]
    assert missing(output, DATABASE, []) == [listed]


def test_side_by_side_finds_the_tests_one_collection_finds(tree):
    """Real pytest collections of a synthetic tree: the same node IDs either
    way, parametrized ones and a package's included."""
    shutil.copyfile(ROOT / "tests/conftest.py", tree / "tests/conftest.py")
    (tree / "pytest.ini").write_text("[pytest]\n")
    (tree / "tests/pkg").mkdir()
    (tree / "tests/pkg/__init__.py").write_text("")
    cases = "import pytest\n@pytest.mark.parametrize('n', range(3))\n"
    for name in (
        "tests/test_top.py",
        "tests/pkg/test_in.py",
        "tests/stewardship/test_mid.py",
        f"{DATABASE}/test_db.py",
        f"{BROWSER}/test_page.py",
    ):
        (tree / name).write_text(f"{cases}def test_it(n):\n    pass\n")
    whole = ci.baseline_collection(tree)
    assert len(whole) == 15
    assert ci.carrier_collection(tree) == whole
