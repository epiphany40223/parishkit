"""CI fetches its files and packages again when that fails (#4209).

Only fetching is repeated, never a test, and a fetch that keeps failing still
fails the job.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))
SCRIPT = ROOT / "tools/ci-apt-install.sh"
# The jobs whose repeat costs most.
CHECK_OUT_AGAIN = {
    "stewardship-postgresql-shard",
    "stewardship-browser-engine",
    "sync-browser-engine",
}


def jobs_of(path):
    """One workflow's jobs."""
    return yaml.safe_load(path.read_text())["jobs"]


def is_checkout(step):
    """Whether a step is a checkout."""
    return step.get("uses", "").startswith("actions/checkout@")


@pytest.mark.parametrize("name", sorted(CHECK_OUT_AGAIN))
def test_a_failed_checkout_is_made_again_and_never_passed_over(name):
    """The second is the first again, the same action and options, whenever
    the first did not succeed, with nothing but a pause between them. Nothing
    forgives the second, so the job ends there rather than go on without its
    files. The first has a limit, or one that hangs would never fail."""
    job = jobs_of(ROOT / ".github/workflows/ci.yml")[name]
    first, second = (step for step in job["steps"] if is_checkout(step))
    at = job["steps"].index(first)
    failed = "${{ steps.checkout.outcome != 'success' }}"
    assert job["steps"][at + 1] == {
        "name": "Wait before checking out again",
        "if": failed,
        "run": "sleep 90",
    }
    assert job["steps"][at + 2] is second
    assert first["id"] == "checkout" and first["continue-on-error"] is True
    assert first["timeout-minutes"] == 5
    assert "if" not in first
    assert second["if"] == failed
    assert set(second) <= {"name", "if", "uses", "with"}
    assert second["uses"] == first["uses"]
    assert second.get("with") == first.get("with")
    assert "continue-on-error" not in job
    # Nor does a later step run although an earlier one failed, but for those
    # that look into or keep a failed job's output.
    for step in job["steps"][at + 3 :]:
        assert "always()" not in step.get("if", "") or "upload-artifact" in step["uses"]


def test_no_other_checkout_may_fail_unseen():
    """Only those jobs' first checkout, which the second follows, and the one
    of release.yml's recovery, which says how to recover even without it."""
    forgiven = {
        name
        for path in WORKFLOWS
        for name, job in jobs_of(path).items()
        for step in job.get("steps", [])
        if is_checkout(step) and "continue-on-error" in step
    }
    assert forgiven == CHECK_OUT_AGAIN | {"recovery"}


def test_every_workflow_installs_packages_by_the_script():
    """No workflow calls apt-get update or install itself."""
    users = set()
    for path in WORKFLOWS:
        for name, job in jobs_of(path).items():
            for step in job.get("steps", []):
                run = step.get("run", "")
                for line in run.splitlines():
                    if "apt-get" in line:
                        assert " purge " in line, (path.name, name, line)
                if "tools/ci-apt-install.sh" in run:
                    users.add(f"{path.name}: {name}")
    assert users == {
        "archive-libreoffice.yml: libreoffice",
        "ci.yml: sync-process",
        "statements.yml: test",
    }


def install(tmp_path, results):
    """Run the script with a stand-in apt-get that ends with RESULTS in turn.

    Return the finished script and the calls it made: apt-get's, and the
    pauses."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    calls = tmp_path / "calls"
    (tmp_path / "results").write_text("".join(f"{code}\n" for code in results))
    bodies = {
        "apt-get": (
            f'echo "apt-get $*" >>"{calls}"\n'
            f'n=$(grep -c "^apt-get" "{calls}")\n'
            f'exit "$(sed -n "${{n}}p" "{tmp_path}/results")"\n'
        ),
        "sleep": f'echo "sleep $*" >>"{calls}"\n',
        "sudo": 'exec "$@"\n',
        # The script sets one variable, for apt-get alone.
        "env": f'echo "$1" >>"{calls}.env"\nshift\nexec "$@"\n',
    }
    for name, body in bodies.items():
        stub = stubs / name
        stub.write_text(f"#!/bin/bash\n{body}")
        stub.chmod(0o755)
    done = subprocess.run(
        [str(SCRIPT), "--no-install-recommends", "curl", "git"],
        env={"PATH": f"{stubs}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done, calls.read_text().splitlines()


OPTIONS = "-o Acquire::Retries=3 -o Acquire::http::Timeout=30"
UPDATE = f"apt-get {OPTIONS} update"
INSTALL = f"apt-get {OPTIONS} install -y --no-install-recommends curl git"


@pytest.mark.parametrize(
    ("results", "status", "expected"),
    [
        ([0, 0], 0, [UPDATE, INSTALL]),
        # A 404: update and install again, perhaps from another server.
        ([0, 100, 0, 0], 0, [UPDATE, INSTALL, "sleep 20", UPDATE, INSTALL]),
        # A mirror that cannot be read is not installed from.
        ([100, 0, 0], 0, [UPDATE, "sleep 20", UPDATE, INSTALL]),
        # The fifth failure is the last.
        (
            [0, 100] * 5,
            1,
            [UPDATE, INSTALL, "sleep 20"] * 4 + [UPDATE, INSTALL],
        ),
    ],
    ids=["at once", "missing version", "no lists", "never"],
)
def test_packages_get_five_attempts(tmp_path, results, status, expected):
    """update and install are repeated together, four times at most, and never
    ask a question."""
    done, calls = install(tmp_path, results)
    assert done.returncode == status, done.stdout + done.stderr
    assert calls == expected
    assert ("failed after 5 attempts" in done.stderr) is bool(status)
    asked = (tmp_path / "calls.env").read_text().split()
    installs = [call for call in calls if call.startswith("apt-get")]
    assert asked == ["DEBIAN_FRONTEND=noninteractive"] * len(installs)
