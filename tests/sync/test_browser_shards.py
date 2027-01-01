"""The sync-browser-engine jobs' split of the browser tests (#2531).

``tests/sync/browser/shards.py`` picks a job's part. Nothing here starts a
browser: child pytest processes collect the real browser tests against a
stand-in for Playwright (the normal Sync run does not have it), or run a
small tree of ordinary tests under the real conftests. The workflow's matrix
is planned by ``tools/ci/sync_browser.py`` and pinned in
``tests/test_ci_affected.py``.
"""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sync.browser import shards

ROOT = Path(__file__).resolve().parents[2]
SYNC = ROOT / "tests" / "sync"
ENGINES = ("chromium", "firefox", "webkit")
# Any name imported from it is a class, which is all collection needs.
PLAYWRIGHT = (
    "def __getattr__(name):\n"
    "    if name.startswith('__'):\n"
    "        raise AttributeError(name)\n"
    "    return type(name, (Exception,), {})\n"
)


def browser_jobs(event="workflow_dispatch"):
    """Each sync-browser-engine job of EVENT's run, as (engine, shard,
    shards), from validate's plan, loaded by path as CI runs it."""
    spec = importlib.util.spec_from_file_location(
        "sync_browser_plan", ROOT / "tools" / "ci" / "sync_browser.py"
    )
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    return [
        (job["engine"], *shards.parse(job["shard"])) for job in plan.browser_jobs(event)
    ]


def pytest_child(cwd, *arguments, path=(), shard=None, engines="chromium"):
    """Run pytest in ``cwd`` as a sync-browser-engine job does; its result."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DJANGO_SETTINGS_MODULE", "PYTEST_ADDOPTS", shards.VARIABLE}
    }
    env["PYTHONPATH"] = os.pathsep.join([*map(str, path), str(ROOT / "src")])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PARISHKIT_RUN_SYNC_BROWSER_TESTS"] = "1"
    env["PARISHKIT_SYNC_BROWSER_ENGINES"] = engines
    if shard is not None:
        env[shards.VARIABLE] = shard
    # The shard a test is in is a hash of its node ID, which is relative to
    # the rootdir; without a config file in cwd, pytest would take the
    # directory of one found further up (a pyproject.toml in /tmp, say) and
    # the IDs, so the expected shards, would change with it.
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/sync/browser",
            f"--rootdir={cwd}",
            "--ds=parishkit.sync.settings.test",
            "-p",
            "no:cacheprovider",
            "--require-no-skips",
            "-q",
            *arguments,
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture(scope="module")
def collect(tmp_path_factory):
    """Collects the real browser tests, without Playwright; their ids."""
    stub = tmp_path_factory.mktemp("stub")
    (stub / "playwright").mkdir()
    (stub / "playwright" / "__init__.py").write_text("")
    (stub / "playwright" / "sync_api.py").write_text(PLAYWRIGHT)

    def collected(**options):
        """The ids one child pytest collected."""
        result = pytest_child(ROOT, "--collect-only", path=[stub], **options)
        assert result.returncode == 0, result.stdout + result.stderr
        return [line for line in result.stdout.splitlines() if "::" in line]

    return collected


@pytest.fixture(scope="module")
def every_id(collect):
    """Every real browser test's id, in every engine."""
    ids = collect(engines=",".join(ENGINES))
    assert len(ids) == len(set(ids)) > 300
    return ids


def ids_of(every_id, engine):
    """One engine's ids. Every test is parametrized with its engine, so a
    job never repeats another engine's work."""
    ids = [i for i in every_id if re.search(rf"[\[-]{engine}[]-]", i)]
    assert len(ids) * len(ENGINES) == len(every_id)
    return ids


def test_the_engines_jobs_run_every_real_test_exactly_once(every_id):
    """Each engine's shards are disjoint, complete and of like size. A pull
    request's are Chromium's, the same ones (#3334)."""
    jobs = browser_jobs()
    assert {engine for engine, _, _ in jobs} == set(ENGINES)
    assert browser_jobs("pull_request") == [job for job in jobs if job[0] == "chromium"]
    for engine in ENGINES:
        ids = ids_of(every_id, engine)
        numbers = [shard for name, shard, _ in jobs if name == engine]
        assert {count for name, _, count in jobs if name == engine} == {len(numbers)}
        parts = [
            [i for i in ids if shards.shard_of(i, len(numbers)) == number]
            for number in numbers
        ]
        assert sorted(i for part in parts for i in part) == sorted(ids)
        sizes = [len(part) for part in parts]
        # Loose: the ids' hashes decide, so a change of tests moves this.
        assert min(sizes) and max(sizes) <= 1.5 * min(sizes), (
            f"{engine}'s shards hold {sizes} tests. Nothing is wrong with the "
            "split; if the largest one's job is near its time limit, give the "
            "engine another shard in ci.yml, and raise this bound otherwise."
        )


def test_a_job_collects_exactly_its_shard(collect, every_id):
    """The jobs' environment selects the parts the split promises; unset, a
    run has the whole suite. A single-engine run's ids are the same ones."""
    ids = ids_of(every_id, "webkit")
    whole = collect(engines="webkit")
    assert sorted(whole) == sorted(ids)
    for number in (1, 2, 3):
        part = collect(engines="webkit", shard=f"{number}/3")
        # In the suite's own order.
        assert part == [i for i in whole if shards.shard_of(i, 3) == number]


def test_a_tests_shard_never_changes():
    """The id alone decides: not the process, the order or other tests."""
    ids = [f"tests/sync/browser/test_a.py::test[webkit-{n}]" for n in range(1, 7)]
    assert [shards.shard_of(i, 3) for i in ids] == [1, 3, 1, 2, 2, 3]
    assert [shards.shard_of(i, 2) for i in ids] == [2, 2, 2, 2, 2, 1]
    assert {shards.shard_of(i, 1) for i in ids} == {1}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1/1", (1, 1)),
        ("1/3", (1, 3)),
        ("3/3", (3, 3)),
        ("10/12", (10, 12)),
        ("1/1000", (1, 1000)),
    ],
)
def test_a_shard_is_read(value, expected):
    """I/N, counted from 1."""
    assert shards.parse(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "0/3",
        "4/3",
        "x",
        "",
        "1/0",
        "0/0",
        "1",
        "1/",
        "/3",
        "-1/3",
        "01/3",
        "1/3/3",
        " 1/3",
        "1/3\n",
        "1 / 3",
        "1.0/3",
        "١/3",
    ],
)
def test_a_bad_shard_is_refused(value):
    """Nothing but I/N with 1 <= I <= N is read as a shard."""
    with pytest.raises(pytest.UsageError, match=shards.VARIABLE):
        shards.parse(value)


@pytest.fixture
def tree(tmp_path):
    """The real conftests over a browser directory of ordinary tests, with
    a pytest.ini of its own, so no configuration above the tree applies
    (pytest_child pins the rootdir to it too)."""
    browser = tmp_path / "tests" / "sync" / "browser"
    browser.mkdir(parents=True)
    # An empty config of its own: --rootdir alone would still load one above.
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    shutil.copy(ROOT / "tests" / "conftest.py", tmp_path / "tests" / "conftest.py")
    # Sync's conftest, and what it imports.
    for name in ("__init__.py", "conftest.py", "oidc.py", "worker_site.py"):
        shutil.copy(SYNC / name, tmp_path / "tests" / "sync" / name)
    for name in ("__init__.py", "conftest.py", "shards.py", "tripwire.js"):
        shutil.copy(SYNC / "browser" / name, browser / name)
    (browser / "test_a.py").write_text("def test_one():\n    pass\n")
    return tmp_path


# The shard of two that the tree's one test is in, and the other one.
ONE = "tests/sync/browser/test_a.py::test_one"
ITS = shards.shard_of(ONE, 2)


def test_the_other_shards_tests_are_deselected_not_skipped(tree):
    """A shard passes under --require-no-skips, which fails a skip, and its
    report says how many tests it left to the others."""
    tests = tree / "tests" / "sync" / "browser" / "test_a.py"
    tests.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('n', range(8))\n"
        "def test_many(n):\n"
        "    pass\n"
    )
    ids = [f"tests/sync/browser/test_a.py::test_many[{n}]" for n in range(8)]
    kept = sum(shards.shard_of(i, 2) == 1 for i in ids)
    assert 0 < kept < 8
    result = pytest_child(tree, shard="1/2")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert f"{kept} passed, {8 - kept} deselected" in output
    assert "skipped" not in output
    result = pytest_child(tree)
    assert result.returncode == 0 and "8 passed" in result.stdout
    assert "deselected" not in result.stdout


def test_a_skip_in_a_shard_still_fails(tree):
    """Sharding leaves --require-no-skips' own check as it was."""
    tests = tree / "tests" / "sync" / "browser" / "test_a.py"
    tests.write_text("import pytest\ndef test_one():\n    pytest.skip('no')\n")
    result = pytest_child(tree, shard=f"{ITS}/2")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "A required verification was skipped." in result.stdout


def test_an_empty_shard_fails(tree):
    """A job whose shard holds no test proves nothing, so it fails."""
    result = pytest_child(tree, shard=f"{ITS}/2")
    assert result.returncode == 0, result.stdout + result.stderr
    result = pytest_child(tree, shard=f"{3 - ITS}/2")
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert f"{shards.VARIABLE}={3 - ITS}/2 selects no test" in result.stderr


@pytest.mark.parametrize("shard", ["0/3", ""])
def test_a_run_with_a_bad_shard_fails(tree, shard):
    """Set but unreadable fails, empty too: it never means the whole suite."""
    result = pytest_child(tree, shard=shard)
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert f"{shards.VARIABLE} must be I/N" in result.stderr


def test_the_checks_on_the_whole_selection_come_first(tree):
    """A named path with no tests, and a run mixed with the other Sync
    tests, are refused as without sharding, whatever the shard holds; a path
    whose tests are all another shard's is not one with no tests."""
    (tree / "tests" / "sync" / "browser" / "test_empty.py").write_text("")
    result = pytest_child(tree, "tests/sync/browser/test_empty.py", shard=f"{ITS}/2")
    assert result.returncode != 0
    assert "Required verification path collected no tests" in (
        result.stdout + result.stderr
    )
    browser = tree / "tests" / "sync" / "browser"
    (browser / "test_empty.py").unlink()
    other = next(
        name
        for name in (f"test_other{n}.py" for n in range(99))
        if shards.shard_of(f"tests/sync/browser/{name}::test_two", 2) != ITS
    )
    (browser / other).write_text("def test_two():\n    pass\n")
    result = pytest_child(
        tree,
        "tests/sync/browser/test_a.py",
        f"tests/sync/browser/{other}",
        shard=f"{ITS}/2",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed, 1 deselected" in result.stdout
    (tree / "tests" / "sync" / "test_b.py").write_text("def test_b():\n    pass\n")
    result = pytest_child(tree, "tests/sync/test_b.py", shard=f"{3 - ITS}/2")
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "in a pytest process of its own" in result.stderr
