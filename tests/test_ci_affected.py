"""The per-product CI classifier keeps Stewardship's decisions exactly (#2207).

tools/ci/affected.py wraps parishkit.stewardship.quality_paths. These tests
replay every pinned quality_paths case through the wrapper, with and without
Sync paths mixed in, and pin the Sync-only, shared-only and documentation
decisions, the stdlib-only predicate release evidence loads (#2208), and the
workflow steps that read the outputs.
"""

import functools
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

# pytest imports tests/stewardship/test_quality_paths.py under this name, so
# this reuses its module (and its one browser-closure computation).
from stewardship import test_quality_paths as pinned

from parishkit.stewardship import quality_paths as paths

ROOT = Path(__file__).resolve().parents[1]
AFFECTED = ROOT / "tools" / "ci" / "affected.py"
SPEC = importlib.util.spec_from_file_location("ci_affected", AFFECTED)
affected = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(affected)

# Every (changed, expected) case test_quality_paths.test_classify pins,
# read from its live parametrization so a new pin is replayed here too.
PINNED = next(
    mark.args[1]
    for mark in pinned.test_classify.pytestmark
    if mark.name == "parametrize"
)
SYNC_PATHS = ["src/parishkit/sync/views.py", "tests/sync/test_views.py"]
SKIP_STEWARDSHIP = {**pinned.NONE, "stewardship": False}
SYNC_OUTPUTS = ("sync", "sync_image")


def stewardship_groups(changed, root):
    """quality_paths' classification as test_classify pins it."""
    reachable = frozenset({pinned.UI, "tests/stewardship/browser_helpers.py"})
    return paths.classify(changed, reachable, pinned.inputs())


def stewardship_part(decision):
    """The Stewardship groups of a decision."""
    return {group: decision[group] for group in paths.GROUPS}


@pytest.fixture
def cached_closure(monkeypatch):
    """Reuse the browser closure test_quality_paths computes (several seconds, once)."""
    monkeypatch.setattr(paths, "browser_modules", lambda root: pinned.reachable())


# The unpatched closure function, kept before the fixture below replaces it.
REAL_SYNC_MODULES = affected.sync_modules


@functools.cache
def checkout_sync_modules():
    """The checkout's Sync import closure, computed once per session (#2785)."""
    return REAL_SYNC_MODULES(ROOT)


@pytest.fixture(autouse=True)
def cached_sync_closure(monkeypatch):
    """Compute the checkout's Sync closure once rather than in every case.

    Every decide_paths(..., ROOT) call with shared Python walks and parses
    Sync's whole import closure, a second or more each (#2785). Nothing here
    edits the checkout, so one computation stands for them all. Any other
    root, such as a test's synthetic tmp_path tree that it edits between
    calls, still gets a fresh computation every time.
    """

    def sync_modules(root):
        return checkout_sync_modules() if root == ROOT else REAL_SYNC_MODULES(root)

    monkeypatch.setattr(affected, "sync_modules", sync_modules)


@pytest.mark.parametrize("changed,expected", PINNED)
def test_every_pinned_stewardship_decision_is_unchanged(changed, expected):
    """A change with no Sync path gets exactly quality_paths' groups."""
    decision = affected.decide_paths(changed, ROOT, stewardship_groups)
    assert stewardship_part(decision) == expected


@pytest.mark.parametrize("changed,expected", [c for c in PINNED if any(c[0])])
def test_sync_paths_never_change_a_stewardship_decision(changed, expected):
    """Adding Sync paths to a change leaves its Stewardship groups alone."""
    decision = affected.decide_paths([*changed, *SYNC_PATHS], ROOT, stewardship_groups)
    assert stewardship_part(decision) == expected
    assert decision["stewardship"] is True
    assert decision["sync"] is True


@pytest.mark.parametrize("changed,expected", PINNED)
def test_the_real_wrapper_matches_quality_paths(changed, expected, cached_closure):
    """With the real classifier and checkout, the wrapper adds nothing."""
    decision = affected.decide_paths(changed, ROOT)
    assert stewardship_part(decision) == paths.decide_paths(changed, ROOT)


def test_stewardship_output_names_quality_paths_groups():
    """The wrapper's copy of the group names matches quality_paths."""
    assert affected.GROUPS == paths.GROUPS
    assert (*paths.GROUPS, "stewardship", "sync", "sync_image") == affected.OUTPUTS


@pytest.mark.parametrize(
    "path,kind",
    [
        ("src/parishkit/sync/__init__.py", "sync"),
        ("src/parishkit/sync/templates/sync/a.html", "sync"),
        ("tests/sync/test_smoke.py", "sync"),
        # Sync's image and the locks only it installs (#2209).
        ("deploy/sync/Dockerfile", "sync"),
        ("deploy/sync/caddy-image", "sync"),
        ("requirements/sync.txt", "sync"),
        ("requirements/sync-build.in", "sync"),
        ("requirements/sync-build.txt", "sync"),
        ("src/parishkit/stewardship/cli.py", "stewardship"),
        ("tests/stewardship/test_build.py", "stewardship"),
        ("deploy/stewardship/Dockerfile", "stewardship"),
        ("docs/specs/stewardship/spec.md", "stewardship"),
        ("docs/plans/stewardship/overall.md", "stewardship"),
        ("docs/guides/stewardship-test-efficiency.md", "stewardship"),
        # Both products' browser jobs install it (#2458).
        ("requirements/stewardship-browser.txt", "infrastructure"),
        ("scripts/pk-stewardship/pk-stewardship", "stewardship"),
        ("tools/stewardship-ops/release_evidence.py", "stewardship"),
        ("src/parishkit/config.py", "shared"),
        ("src/parishkit/google/groups.py", "shared"),
        ("src/parishkit/ui/apps.py", "shared"),
        ("src/parishkit/ui/static/parishkit/parishkit.css", "shared"),
        ("tests/conftest.py", "shared"),
        ("tests/test_config.py", "shared"),
        # Everything else is infrastructure, which both products follow.
        ("tests/fixtures/a.json", "infrastructure"),
        (".github/workflows/ci.yml", "infrastructure"),
        ("tools/ci/affected.py", "infrastructure"),
        ("pyproject.toml", "infrastructure"),
        ("requirements.txt", "infrastructure"),
        ("requirements/stewardship.txt", "infrastructure"),
        ("requirements/dev.txt", "infrastructure"),
        ("requirements/stewardship-build.txt", "infrastructure"),
        ("docs/specs/sync/spec.md", "infrastructure"),
        ("docs/guides/a.md", "infrastructure"),
        ("CLAUDE.md", "infrastructure"),
        ("newdir/module.py", "infrastructure"),
        # A name that merely starts like a product package is not one.
        ("src/parishkit/sync_ps_to_cc.py", "shared"),
        ("src/parishkit/synchronize.py", "shared"),
        ("deploy/synchronize/a", "infrastructure"),
        ("requirements/sync-other.txt", "infrastructure"),
    ],
)
def test_product_of(path, kind):
    """Each path belongs to exactly one product, shared code or infrastructure."""
    assert affected.product_of(path) == kind
    assert affected.affects("stewardship", path) is (kind != "sync")
    assert affected.affects("sync", path) is (kind != "stewardship")


def test_affects_refuses_an_unknown_product():
    """A typo in a product name must not read as "cannot affect"."""
    with pytest.raises(ValueError):
        affected.affects("stewardshp", "src/parishkit/sync/a.py")


def test_the_predicate_needs_only_the_standard_library():
    """release_evidence.py loads the file by path under a bare runner Python.

    ``-I -S`` drops site-packages, so PyYAML and parishkit are unavailable;
    loading the module and calling the predicate must still work.
    """
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('a', {str(AFFECTED)!r})\n"
        "m = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(m)\n"
        "assert not {'yaml', 'parishkit'} & set(sys.modules)\n"
        "print(m.affects('stewardship', 'src/parishkit/sync/a.py'),"
        " m.affects('sync', 'src/parishkit/sync/a.py'),"
        " m.product_of('tests/sync/test_a.py'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "True", "sync"]


def test_a_sync_only_change_runs_only_sync():
    """No Stewardship group or validate step runs for Sync's own paths."""
    decision = affected.decide_paths(SYNC_PATHS, ROOT)
    assert decision == {**SKIP_STEWARDSHIP, "sync": True, "sync_image": True}


def test_a_stewardship_only_change_skips_sync(cached_closure):
    """Stewardship's own paths keep today's groups and skip Sync's tests."""
    changed = [
        pinned.WORKER,
        "tests/stewardship/test_x.py",
        "docs/specs/stewardship/a.md",
    ]
    decision = affected.decide_paths(changed, ROOT)
    assert stewardship_part(decision) == paths.decide_paths(changed, ROOT)
    assert decision["stewardship"] is True
    assert decision["sync"] is False


# The rules of deploy/sync/Dockerfile.dockerignore, written into a temporary
# tree by the test below, so it needs no deploy/sync (Stewardship's image
# ships none). In a checkout the copy must equal the file;
# tests/sync/test_image.py checks the file
# itself against Docker's semantics and Stewardship's paths.
SYNC_IMAGE_RULES = """\
**
!pyproject.toml
!README.md
!requirements/sync.txt
!requirements/sync-build.txt
!src/**/*.py
!src/**/*.html
!src/**/*.css
!src/**/*.js
!src/**/*.svg
!deploy/sync/Caddyfile
!deploy/sync/host/*.container
!deploy/sync/host/*.volume
!deploy/sync/host/*.network
deploy/sync/host/*/**
src/parishkit/stewardship/**
"""


def test_the_image_job_also_follows_what_the_image_ships(
    cached_closure, tmp_path, monkeypatch
):
    """sync_image (#2209) is sync's decision plus anything Sync's image
    ships: shared Python outside Sync's import closure changes the image
    without changing Sync's tests, so it runs the image job alone, and
    Stewardship's own paths run neither."""
    real = ROOT / affected.SYNC_IMAGE_IGNORE
    if real.is_file():
        rules = [
            line
            for line in real.read_text().splitlines()
            if line and not line.startswith("#")
        ]
        assert rules == SYNC_IMAGE_RULES.splitlines()
    ignore = tmp_path / affected.SYNC_IMAGE_IGNORE
    ignore.parent.mkdir(parents=True)
    ignore.write_text(SYNC_IMAGE_RULES)
    # The repository's tree decides everything else (the import closure);
    # only the ignore rules come from the copy.
    read_rules = affected.image_rules
    monkeypatch.setattr(affected, "image_rules", lambda root: read_rules(tmp_path))
    outside = "src/parishkit/pk_print_ps_ministries.py"
    assert (ROOT / outside).is_file()
    decision = affected.decide_paths([outside], ROOT)
    assert decision["sync"] is False
    assert decision["sync_image"] is True
    decision = affected.decide_paths([pinned.WORKER], ROOT)
    assert decision["sync"] is False
    assert decision["sync_image"] is False


def test_the_image_job_runs_when_the_ignore_file_cannot_be_read(tmp_path):
    """Errs toward running: without readable ignore rules every path counts
    as shipped (the closure needs no Python here: none changed)."""
    decision = affected.decide_paths(
        ["src/parishkit/stewardship/x.html"], tmp_path, lambda *a: pinned.NONE
    )
    assert decision["sync"] is False
    assert decision["sync_image"] is True


def test_documentation_runs_both_products_validate_steps():
    """General docs run Stewardship's non-database suite and Sync's tests."""
    decision = affected.decide_paths(["docs/guides/a.md", "CLAUDE.md"], ROOT)
    assert decision == {
        **pinned.NONE,
        "stewardship": True,
        "sync": True,
        "sync_image": True,
    }


@pytest.mark.parametrize(
    "changed,sync",
    [
        # Sync's run imports parishkit.config (tests/conftest.py).
        (["src/parishkit/config.py"], True),
        # Nothing Sync's run loads imports the print tool.
        (["src/parishkit/pk_print_ps_ministries.py"], False),
        # Shared tests run in Stewardship's run unless Sync names them.
        (["tests/test_config.py"], False),
        (["tests/test_import_boundary.py"], True),
        # The browser floor reads Sync's sheets too (UI-B-001, #2660).
        (["tests/test_browser_floor.py"], True),
        (["tests/conftest.py"], True),
        # Shared non-Python files always run Sync.
        (["src/parishkit/data.json"], True),
        # A deleted shared module's importers cannot be traced.
        (["src/parishkit/gone.py"], True),
    ],
)
def test_shared_changes_run_sync_only_within_its_import_closure(
    changed, sync, cached_closure
):
    """Shared code keeps Stewardship's groups and runs Sync when it can reach it."""
    decision = affected.decide_paths(changed, ROOT)
    assert stewardship_part(decision) == paths.decide_paths(changed, ROOT)
    assert decision["stewardship"] is True
    assert decision["sync"] is sync


def test_a_family_layer_change_runs_both_products(cached_closure):
    """The UI family layer (#2600) is shared code both images ship, so any
    change under src/parishkit/ui runs both products (and Sync's image job),
    and a static file runs Stewardship's browser and compose groups."""
    ui = ROOT / "src" / "parishkit" / "ui"
    files = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(ui.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    ]
    assert "src/parishkit/ui/apps.py" in files
    assert "src/parishkit/ui/static/parishkit/parishkit.css" in files
    for path in [*files, "src/parishkit/ui/static/parishkit/new.js"]:
        decision = affected.decide_paths([path], ROOT)
        for output in ("stewardship", "sync", "sync_image"):
            assert decision[output] is True, (path, output)
        if "/static/" in path:
            assert decision["browser"] is True, path
            assert decision["compose"] is True, path


def test_a_shared_component_check_change_runs_both_products(cached_closure):
    """tests/shared_ui (#2610) holds component checks both products' browser
    jobs run, so a change to any of its files, its page included, runs both.
    The shared shell's own files (shell*, and contract.py, its markup checker,
    #2627) are the shell's unit tests, not a browser job's, so they are left
    out."""
    directory = ROOT / "tests" / "shared_ui"
    files = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
        and "__pycache__" not in path.parts
        and not path.name.startswith(("shell", "contract"))
    ]
    assert "tests/shared_ui/toggletip.py" in files
    assert "tests/shared_ui/toggletip.html" in files
    for path in files:
        decision = affected.decide_paths([path], ROOT)
        for output in ("stewardship", "sync", "browser", "compose"):
            assert decision[output] is True, (path, output)


def test_sync_closure_follows_imports_but_not_stewardship(tmp_path):
    """A synthetic tree pins each edge of Sync's closure, and parse failures."""
    files = {
        "src/parishkit/__init__.py": "",
        "src/parishkit/sync/__init__.py": "from . import views\n",
        "src/parishkit/sync/views.py": "from .. import retry\n",
        "src/parishkit/retry.py": "APP = 'parishkit.files'\n",
        "src/parishkit/files.py": "",
        "src/parishkit/unused.py": "",
        "tests/conftest.py": "PLUGINS = ('parishkit.stewardship.plugin',)\n",
        "src/parishkit/stewardship/__init__.py": "",
        "src/parishkit/stewardship/plugin.py": "import parishkit.unused\n",
        # pytest puts tests/ on the path, so a bare name reaches a helper.
        "tests/sync/test_a.py": "import helpers\nimport yaml\n",
        "tests/helpers.py": "",
        # Settings naming a shared app make Django import its app modules.
        "src/parishkit/sync/settings.py": "APPS = ['parishkit.portal']\n",
        "src/parishkit/portal/__init__.py": "",
        "src/parishkit/portal/apps.py": "",
        "src/parishkit/portal/models/__init__.py": "",
        "src/parishkit/portal/models/page.py": "",
        "src/parishkit/portal/templatetags/tags.py": "",
        "src/parishkit/portal/admin.py": "",
        "src/parishkit/portal/migrations/0001_initial.py": "",
        "src/parishkit/portal/management/commands/seed.py": "",
        "src/parishkit/portal/views.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert affected.sync_modules(tmp_path) == {
        "src/parishkit/__init__.py",
        "src/parishkit/sync/__init__.py",
        "src/parishkit/sync/views.py",
        "src/parishkit/retry.py",
        "src/parishkit/files.py",
        "tests/conftest.py",
        "tests/sync/test_a.py",
        "tests/helpers.py",
        "src/parishkit/sync/settings.py",
        "src/parishkit/portal/__init__.py",
        "src/parishkit/portal/apps.py",
        "src/parishkit/portal/models/__init__.py",
        "src/parishkit/portal/models/page.py",
        "src/parishkit/portal/templatetags/tags.py",
        "src/parishkit/portal/admin.py",
        "src/parishkit/portal/migrations/0001_initial.py",
        "src/parishkit/portal/management/commands/seed.py",
    }
    groups = dict.fromkeys(paths.GROUPS, True)
    unused = affected.decide_paths(
        ["src/parishkit/unused.py"], tmp_path, lambda changed, root: groups
    )
    assert unused["sync"] is False
    (tmp_path / "src/parishkit/files.py").write_text("def broken(:\n")
    assert affected.sync_modules(tmp_path) is None
    unknown = affected.decide_paths(
        ["src/parishkit/unused.py"], tmp_path, lambda changed, root: groups
    )
    assert unknown["sync"] is True


def test_sync_roots_name_the_shared_tests_the_sync_run_collects():
    """SYNC_ROOTS and tests/conftest.py's SYNC_SHARED_TESTS stay in step."""
    import conftest

    shared = {path.relative_to(ROOT).as_posix() for path in conftest.SYNC_SHARED_TESTS}
    roots = set(affected.SYNC_ROOTS)
    assert shared <= roots
    assert {
        root for root in roots if root.startswith("tests/") and "*" not in root
    } == {
        "tests/conftest.py",
        *shared,
    }


@pytest.mark.parametrize("changed", [[], [""]])
def test_an_empty_change_runs_everything(changed):
    """A diff that lists nothing is suspicious, never a free pass."""
    assert affected.decide_paths(changed, ROOT) == dict.fromkeys(affected.OUTPUTS, True)


@pytest.mark.parametrize(
    "event,jobs",
    [("push", ""), ("workflow_dispatch", "all"), ("schedule", "")],
)
def test_other_events_run_everything_without_git(event, jobs):
    """Only a pull request or an "affected" dispatch may skip anything."""

    def git(root, *args):
        raise AssertionError("git must not be consulted")

    assert affected.decide(event, ROOT, jobs, git) == dict.fromkeys(
        affected.OUTPUTS, True
    )


def test_a_pull_request_classifies_its_merge_commit_diff():
    """The pull request's paths come from quality_paths' merge-commit diff."""
    answers = {"rev-list": ["m b h"], "diff": SYNC_PATHS}

    def git(root, *args):
        return answers[args[0]]

    assert affected.decide("pull_request", ROOT, "", git) == {
        **SKIP_STEWARDSHIP,
        "sync": True,
        "sync_image": True,
    }
    answers["diff"] = None
    assert affected.decide("pull_request", ROOT, "", git) == dict.fromkeys(
        affected.OUTPUTS, True
    )


def test_main_writes_step_outputs(tmp_path, monkeypatch, capsys):
    """``--paths`` prints each path's kind, then every output for the step."""
    monkeypatch.chdir(ROOT)
    output = tmp_path / "github-output"
    assert affected.main(["--paths", *SYNC_PATHS, "--output", str(output)]) == 0
    expected = [
        f"{name}={'true' if name in SYNC_OUTPUTS else 'false'}"
        for name in affected.OUTPUTS
    ]
    assert output.read_text().splitlines() == expected
    assert capsys.readouterr().out.splitlines() == [
        f"# {SYNC_PATHS[0]}: sync",
        f"# {SYNC_PATHS[1]}: sync",
        *expected,
    ]


def workflow_jobs():
    """The CI workflow's jobs."""
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]


def validate_steps():
    """The validate job's steps by name."""
    return {step.get("name"): step for step in workflow_jobs()["validate"]["steps"]}


def test_validate_classifies_with_the_per_product_wrapper():
    """CI's job selection comes from this classifier, run from the checkout."""
    classify = validate_steps()["Classify changed paths"]
    assert classify["id"] == "paths"
    assert classify["run"] == (
        'python tools/ci/affected.py --event "$EVENT" --jobs "$JOBS" '
        '--product "$PRODUCT" --ref "$REF" --output "$GITHUB_OUTPUT"'
    )
    assert classify["env"]["PRODUCT"] == "${{ inputs.product }}"
    assert classify["env"]["REF"] == "${{ github.ref }}"


@pytest.mark.parametrize(
    ("product", "off"),
    [
        ("", set()),
        ("all", set()),
        ("stewardship", {"sync", "sync_image"}),
        ("sync", {*affected.GROUPS, "stewardship"}),
    ],
)
def test_a_one_product_dispatch_runs_only_that_products_jobs(product, off):
    """--product turns the other product's outputs off, and nothing else (#2208)."""
    everything = dict.fromkeys(affected.OUTPUTS, True)
    assert affected.for_product(everything, product) == {
        output: output not in off for output in affected.OUTPUTS
    }
    # Narrowing never turns an output on.
    nothing = dict.fromkeys(affected.OUTPUTS, False)
    assert affected.for_product(nothing, product) == nothing


def test_main_narrows_a_dispatch_to_one_product(tmp_path, monkeypatch):
    """A full dispatch of Sync alone writes Stewardship's outputs false."""
    monkeypatch.chdir(ROOT)
    output = tmp_path / "github-output"
    argv = ["--event", "workflow_dispatch", "--jobs", "all", "--product", "sync"]
    argv += ["--ref", "refs/heads/main"]
    assert affected.main([*argv, "--output", str(output)]) == 0
    assert output.read_text().splitlines() == [
        f"{name}={'true' if name in SYNC_OUTPUTS else 'false'}"
        for name in affected.OUTPUTS
    ]


@pytest.mark.parametrize("ref", ["refs/heads/pr/topic", "refs/tags/x", ""])
@pytest.mark.parametrize("jobs", ["all", "affected"])
def test_a_sync_dispatch_off_main_is_refused(tmp_path, monkeypatch, capsys, ref, jobs):
    """A Sync-only dispatch is for main only (#2208, #2787).

    On a branch it would skip every Stewardship job whatever the branch
    changes, so validate fails at once and nothing reads as green.
    """
    monkeypatch.chdir(ROOT)
    output = tmp_path / "github-output"
    argv = ["--event", "workflow_dispatch", "--jobs", jobs, "--product", "sync"]
    with pytest.raises(SystemExit) as raised:
        affected.main([*argv, "--ref", ref, "--output", str(output)])
    assert raised.value.code == 2
    assert "product=sync dispatches are Sync evidence runs on refs/heads/main" in (
        capsys.readouterr().err
    )
    assert not output.exists()
    # A Stewardship-only or every-product dispatch of a branch is fine.
    for product in ("stewardship", "all"):
        argv = ["--event", "workflow_dispatch", "--jobs", "all", "--product", product]
        assert affected.main([*argv, "--ref", ref]) == 0


def test_sync_tests_are_their_own_job_outside_validate():
    """A Sync failure must never skip Stewardship's jobs.

    Every Stewardship heavy job needs validate, so Sync's tests run in a
    job of their own that follows validate's ``sync`` output. No gate needs
    it: it is not a required check yet.
    """
    jobs = workflow_jobs()
    assert jobs["validate"]["outputs"]["sync"] == "${{ steps.paths.outputs.sync }}"
    assert not any(
        "parishkit.sync" in step.get("run", "") for step in validate_steps().values()
    )
    sync = jobs["sync-tests"]
    assert sync["needs"] == "validate"
    assert sync["if"] == (
        "${{ github.event_name != 'push' && needs.validate.outputs.sync != 'false' }}"
    )
    # The same checkout and installation as validate.
    validate = validate_steps()
    setup = {step["name"]: step for step in sync["steps"][:-1]}
    for name in ("Set up Python", "Install dependencies"):
        assert setup[name] == validate[name], name
    assert sync["steps"][0]["uses"] == validate["Check out repository"]["uses"]
    run = sync["steps"][-1]["run"]
    assert run.startswith("python -m pytest tests ")
    assert "--ds=parishkit.sync.settings.test" in run
    assert "--require-no-skips" in run
    assert not any(
        "sync-tests" in str(job.get("needs", ""))
        for name, job in jobs.items()
        if name != "sync-tests"
    )


SYNC_PROCESS_GATE = "PARISHKIT_RUN_SYNC_PROCESS_TESTS"
SYNC_PODMAN_GATE = "PARISHKIT_RUN_SYNC_PODMAN_TESTS"


def gate_elsewhere(workflow, gate, owner):
    """Whether anything but job ``owner`` sets ``gate``: another job, or a
    workflow-level env that every job would inherit."""
    jobs = {name: job for name, job in workflow["jobs"].items() if name != owner}
    return gate in yaml.safe_dump({**workflow, "jobs": jobs})


def process_gate_elsewhere(workflow):
    """Whether anything but the sync-process job sets the tier P gate."""
    return gate_elsewhere(workflow, SYNC_PROCESS_GATE, "sync-process")


def test_sync_process_runs_the_host_process_tests_in_a_container():
    """sync-process (#2225) runs Sync's host process tests (tier P), which
    start real children and send real signals, in a container of their own
    (a PID namespace) on Ubuntu 24.04's own python3 (3.12.3, the hosts').

    It follows validate's sync output as sync-tests does, with a time
    limit, contents: read only, a pinned image run with --init and a PID
    limit, and its gate, which nothing else in the workflow sets. Its
    image comes through the registry mirror and apt retries a slow mirror
    (#892, #2053). It runs the whole of tests/sync/host with no skip
    allowed, then checks the process tests were collected. No other job
    needs it.
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = workflow["jobs"]
    job = jobs["sync-process"]
    assert job["needs"] == "validate"
    assert job["if"] == jobs["sync-tests"]["if"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert 0 < job["timeout-minutes"] <= 20
    assert job["permissions"] == {"contents": "read"}
    image = job["container"]["image"]
    assert image.startswith("mirror.gcr.io/library/ubuntu:24.04@sha256:")
    assert job["container"]["options"].split() == ["--init", "--pids-limit", "512"]
    assert job["env"] == {SYNC_PROCESS_GATE: "1"}
    assert not process_gate_elsewhere(workflow)
    # Mutation check: a workflow-level env, which every job inherits, is caught.
    assert process_gate_elsewhere({**workflow, "env": {SYNC_PROCESS_GATE: "1"}})
    steps = {step["name"]: step for step in job["steps"]}
    install = steps["Install Ubuntu's Python"]["run"]
    assert "3.12.3" in install
    for apt in (line for line in install.splitlines() if "apt-get" in line):
        assert "-o Acquire::Retries=3 -o Acquire::http::Timeout=30" in apt
    run = steps["Sync host tests, process tests included"]["run"]
    assert run.startswith("python -m pytest tests/sync/host ")
    assert "--ds=parishkit.sync.settings.test" in run
    assert "--require-no-skips" in run
    check = steps["Check the process tests were collected"]["run"]
    assert "tests.sync.host.process." in check
    assert not any(
        "sync-process" in str(other.get("needs", "")) for other in jobs.values()
    )


def test_sync_podman_runs_only_the_podman_fact_on_the_runner():
    """sync-podman (#2225) proves the Podman fact: conmon and aardvark-dns
    leave the Podman client's process group. It needs Podman, so it runs on
    the runner itself, with no container (the one named departure from
    R-PROC-16, which its harness narrows by refusing every signal).

    It follows validate's sync output as sync-tests does, with a time
    limit and contents: read only. Its gate is set by it alone, it never
    sets tier P's, and it runs only the Podman fact's directory, as root
    (as on the hosts), with no skip allowed, then checks it was
    collected. No other job needs it.
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = workflow["jobs"]
    job = jobs["sync-podman"]
    assert job["needs"] == "validate"
    assert job["if"] == jobs["sync-tests"]["if"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert "container" not in job
    assert 0 < job["timeout-minutes"] <= 15
    assert job["permissions"] == {"contents": "read"}
    assert job["env"] == {SYNC_PODMAN_GATE: "1"}
    assert not gate_elsewhere(workflow, SYNC_PODMAN_GATE, "sync-podman")
    # Mutation check: the gate set at the workflow level is caught.
    assert gate_elsewhere(
        {**workflow, "env": {SYNC_PODMAN_GATE: "1"}}, SYNC_PODMAN_GATE, "sync-podman"
    )
    steps = {step["name"]: step for step in job["steps"]}
    run = steps["The Podman fact"]["run"]
    # As root, as on the hosts: sudo before pytest, once. (sudo before each
    # podman call would start a new session for it.)
    assert run.startswith(
        'sudo -E env "PATH=$PATH" python -m pytest tests/sync/host/podman '
    )
    assert run.count("sudo") == 1
    assert "--ds=parishkit.sync.settings.test" in run
    assert "--require-no-skips" in run
    check = steps["Check the Podman fact was collected"]["run"]
    assert "tests.sync.host.podman." in check
    assert not any(
        "sync-podman" in str(other.get("needs", "")) for other in jobs.values()
    )


# The command that runs Sync's browser and axe tests, and its collection
# gate: tests/sync/conftest.py collects tests/sync/browser only with it.
SYNC_BROWSER_GATE = "PARISHKIT_RUN_SYNC_BROWSER_TESTS"
SYNC_BROWSER_COMMAND = (
    "python -m pytest tests/sync/browser --ds=parishkit.sync.settings.test "
    "-p no:cacheprovider --require-no-skips -v "
    "--junitxml=test-results/sync-browser.xml"
)
# Shards per engine, in the order the jobs start: WebKit holds the gate.
SYNC_BROWSER_SHARDS = {"webkit": 3, "firefox": 2, "chromium": 2}


def test_sync_browser_runs_sync_ui_checks_in_stewardships_browser_image():
    """sync-browser-engine runs Sync's browser and axe tests in every engine
    (#2458, #2490), one job per shard of an engine's tests (#2531).

    It follows validate's sync output as sync-tests does, in Stewardship's
    pinned Playwright image (no second toolchain), and no skip passes. Each
    job has its own pytest process. No job but sync-browser needs it, so a
    red shard never skips anything else.
    """
    jobs = workflow_jobs()
    job = jobs["sync-browser-engine"]
    assert job["needs"] == "validate"
    assert job["if"] == jobs["sync-tests"]["if"]
    assert job["timeout-minutes"] == 15
    engine = jobs["stewardship-browser-engine"]
    for key in ("container", "defaults"):
        assert job[key] == engine[key], key
    assert job["env"] == {"HOME": "/root"}
    steps = {step.get("name"): step for step in job["steps"]}
    names = list(steps)
    install = steps["Install browser test dependencies"]
    assert install["env"] == {"ENGINE": "${{ matrix.run.engine }}"}
    assert "-r requirements/stewardship-browser.txt" in install["run"]
    assert "npm ci --ignore-scripts --prefix tests/sync/browser" in install["run"]
    assert 'python -m playwright install "$ENGINE"' in install["run"]
    node = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/setup-node")
    )
    assert (
        node["with"]["cache-dependency-path"] == "tests/sync/browser/package-lock.json"
    )
    run = steps["Sync browser and accessibility tests"]
    assert run["env"] == {
        SYNC_BROWSER_GATE: "1",
        "PARISHKIT_SYNC_BROWSER_ENGINES": "${{ matrix.run.engine }}",
        "PARISHKIT_SYNC_BROWSER_SHARD": "${{ matrix.run.shard }}",
        "LIMIT": "660",
    }
    # The tests' own limit, with the time to end after it, leaves the job at
    # least three minutes for setup and the results.
    assert job["timeout-minutes"] * 60 >= 660 + 30 + 180
    (command,) = [row for row in run["run"].splitlines() if "pytest" in row]
    assert command == (
        f'timeout --signal=INT --kill-after=30 "$LIMIT" {SYNC_BROWSER_COMMAND}'
        " || status=$?"
    )
    # Nothing follows the tests but the failed shard's results, whose name
    # no other shard uses.
    assert names[-2:] == [
        "Sync browser and accessibility tests",
        "Retain the shard's results",
    ]
    retain = steps["Retain the shard's results"]
    assert retain["if"] == "${{ failure() }}"
    assert retain["uses"].startswith("actions/upload-artifact@")
    assert retain["with"]["name"] == (
        "sync-browser-${{ matrix.run.engine }}-${{ strategy.job-index }}"
    )
    assert f"--junitxml={retain['with']['path']}" in run["run"]
    # The fonts are checked before the tests they protect.
    assert names.index("Require the runner's DejaVu fonts") < names.index(
        "Sync browser and accessibility tests"
    )
    assert [
        name
        for name, other in jobs.items()
        if "sync-browser" in str(other.get("needs", ""))
    ] == ["sync-browser"]


def test_sync_browser_runs_every_shard_of_every_engine():
    """The matrix is 1/N..N/N for each engine (#2531): a missing shard's
    tests would never run, and nothing else would show it. WebKit's shards
    start first. max-parallel limits a dispatched run, which shares the
    runner pool with Stewardship's jobs, to 3, and lets a pull request run
    every shard at once."""
    job = workflow_jobs()["sync-browser-engine"]
    strategy = job["strategy"]
    runs = strategy["matrix"]["run"]
    assert strategy == {
        "fail-fast": False,
        "max-parallel": "${{ github.event_name == 'pull_request' && 7 || 3 }}",
        "matrix": {"run": runs},
    }
    assert runs == [
        {"engine": engine, "shard": f"{shard}/{count}"}
        for engine, count in SYNC_BROWSER_SHARDS.items()
        for shard in range(1, count + 1)
    ]
    assert len(runs) == 7


@pytest.mark.parametrize(
    ("status", "elapsed", "stopped"),
    [(0, 0, False), (1, 5, False), (124, 660, True), (137, 690, True), (0, 661, False)],
)
def test_a_sync_browser_run_past_its_limit_says_so(tmp_path, status, elapsed, stopped):
    """The step fails as pytest did; a run its limit ended says what was
    stopped, the limit and the time spent. ``timeout`` is a stand-in, which
    ends at once and moves bash's clock on."""
    (step,) = [
        step
        for step in workflow_jobs()["sync-browser-engine"]["steps"]
        if step.get("name") == "Sync browser and accessibility tests"
    ]
    stand_in = f"timeout() {{ SECONDS=$((SECONDS + {elapsed})); return {status}; }}\n"
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", stand_in + step["run"]],
        env={**os.environ, "LIMIT": step["env"]["LIMIT"]},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == status, result.stderr
    message = re.search(
        r"^::error::Sync browser tests stopped: limit 660s, elapsed (\d+)s "
        rf"\(status {status}\)$",
        result.stdout,
        re.M,
    )
    assert bool(message) == stopped
    if stopped:
        assert int(message[1]) >= elapsed


def test_sync_browser_requires_every_engine():
    """sync-browser keeps one check name for every engine's result, as
    stewardship-browser does (release evidence requires it by name), but it
    can only pass when validate and every engine passed. When no Sync path
    changed it is skipped by its own if, never green: Sync evidence reads
    its success as "the engines ran" (#2490). Nothing needs it."""
    jobs = workflow_jobs()
    job = jobs["sync-browser"]
    assert "name" not in job and "name" not in jobs["sync-browser-engine"]
    assert job["needs"] == ["validate", "sync-browser-engine"]
    assert job["if"] == (
        "${{ always() && github.event_name != 'push' && "
        "needs.validate.outputs.sync != 'false' }}"
    )
    (step,) = job["steps"]
    assert step["env"] == {
        "ENGINE_RESULT": "${{ needs.sync-browser-engine.result }}",
        "VALIDATE_RESULT": "${{ needs.validate.result }}",
    }
    script = step["run"]
    # One way out but failure: both results success. No skip path.
    assert "exit 0" not in script
    assert "skipped" not in script
    assert (
        'if test "$VALIDATE_RESULT" != success || '
        'test "$ENGINE_RESULT" != success; then'
    ) in script
    needed = [other.get("needs") for other in jobs.values()]
    assert not [
        needs
        for needs in needed
        if "sync-browser" in (needs if isinstance(needs, list) else [needs])
    ]


def test_sync_image_builds_and_smoke_tests_without_publishing():
    """sync-image (#2209) builds Sync's image as the release does and runs
    the built-image tests and the smoke test under Podman on Ubuntu 24.04
    (the VMs' Podman 4.9; ubuntu-latest is newer).

    Stewardship's conditions: sync-tests' ``if`` shape (no ``||``) over its
    own output, sync_image, which is sync's plus whatever else the image
    ships; a time limit; contents: read only; and no registry login, push or
    secret. No other job needs it, so a red image never skips anything
    else. Its built-image gate is set nowhere else, so no other run collects
    those tests (they would fail under --require-no-skips without an image).
    """
    jobs = workflow_jobs()
    job = jobs["sync-image"]
    assert job["needs"] == "validate"
    assert job["if"] == jobs["sync-tests"]["if"].replace(
        "outputs.sync ", "outputs.sync_image "
    )
    assert "||" not in job["if"]
    assert jobs["validate"]["outputs"]["sync_image"] == (
        "${{ steps.paths.outputs.sync_image }}"
    )
    assert job["runs-on"] == "ubuntu-24.04"
    assert 0 < job["timeout-minutes"] <= 30
    assert job["permissions"] == {"contents": "read"}
    # bash (not the implicit bash -e) so each step's pipes fail with pipefail.
    assert job["defaults"] == {"run": {"shell": "bash"}}
    assert all("shell" not in step for step in job["steps"])
    text = yaml.safe_dump(job)
    for forbidden in ("secrets.", "docker login", "podman login", " push", "GH_TOKEN"):
        assert forbidden not in text, forbidden
    assert not [
        name
        for name, other in jobs.items()
        if "sync-image" in str(other.get("needs", ""))
    ]
    steps = {step.get("name"): step for step in job["steps"]}
    names = list(steps)
    # Docker Hub pulls go through the mirror, and the daemon uses its
    # classic store (whose image ID podman load keeps), before any pull.
    mirror = steps["Pull Docker Hub images through a mirror"]["run"]
    assert "tools/ci-docker-mirror.sh" in mirror
    assert 'location = "mirror.gcr.io"' in mirror
    assert names.index("Pull Docker Hub images through a mirror") < names.index(
        "Build the Sync image"
    )
    build = steps["Build the Sync image"]["run"]
    assert "--file deploy/sync/Dockerfile" in build and "--iidfile" in build
    assert "docker save" in steps["Load the image into Podman"]["run"]
    tests = steps["Built-image tests"]
    assert tests["env"]["PARISHKIT_RUN_SYNC_IMAGE_TESTS"] == "1"
    assert tests["env"]["SYNC_IMAGE_RUNTIME"] == "podman"
    assert "--require-no-skips" in tests["run"]
    smoke = steps["Smoke test behind the paired Caddy"]
    assert smoke["run"] == 'deploy/sync/smoke.sh "$IMAGE" "$VERSION"'
    assert smoke["env"]["SYNC_IMAGE_RUNTIME"] == "podman"
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    del workflow["jobs"]["sync-image"]
    assert "PARISHKIT_RUN_SYNC_IMAGE_TESTS" not in yaml.safe_dump(workflow)


def test_sync_tests_never_collect_the_browser_tests():
    """sync-tests runs without the browser gate, so it collects none of them.

    Under --require-no-skips a collected-but-skipped browser test would fail
    sync-tests; the gate keeps tests/sync/browser out of that run instead.
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    # Only sync-browser-engine sets the gate: not another job, nor a
    # workflow-level env that every job (sync-tests among them) would inherit.
    del workflow["jobs"]["sync-browser-engine"]
    assert SYNC_BROWSER_GATE not in yaml.safe_dump(workflow)


def test_a_sync_only_change_runs_only_lint_and_sync_jobs():
    """Every validate step after the lint steps follows Stewardship's output.

    Checkout, installation and lint run for everything; each pytest or
    Django step is skipped when its output is false, as are the heavy jobs
    (their groups are all false for a Sync-only change, as
    test_a_sync_only_change_runs_only_sync shows), which leaves Sync's own
    jobs, sync-tests, sync-process, sync-podman, sync-browser-engine,
    sync-browser and sync-image.
    """
    steps = validate_steps()
    gated = {
        "Select database tests for an affected-jobs dispatch": (
            "steps.paths.outputs.postgresql == 'true'"
        ),
        "Fast application and CI contracts": (
            "steps.paths.outputs.stewardship != 'false'"
        ),
        "Complete non-database suite": "steps.paths.outputs.stewardship != 'false'",
        "Migration drift": "steps.paths.outputs.stewardship != 'false'",
    }
    for name, condition in gated.items():
        assert condition in steps[name]["if"], name
    runners = {
        name
        for name, step in steps.items()
        if "pytest" in step.get("run", "") or "django" in step.get("run", "")
    }
    assert runners == set(gated) - {
        "Select database tests for an affected-jobs dispatch"
    }
