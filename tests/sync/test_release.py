"""Sync's release (#2209): deploy/sync/release_check.py and Sync's tag
prefix in tools/release_tags.py. The release checks run against fakes. Sync's
run collects this file (tests/sync), so a change to deploy/sync runs it."""

import datetime
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    """A standalone script, loaded by its path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load("sync_release_check", ROOT / "deploy" / "sync" / "release_check.py")
tags = load("sync_release_tags", ROOT / "tools" / "release_tags.py")


# ---------------------------------------------------------------------------
# Sync's tag prefix (tools/release_tags.py).


def test_stewardships_release_tools_ignore_sync_tags():
    """A sync-v tag is never a Stewardship release: not matched, not ranked,
    and not in the globs Stewardship's tools list tags with."""
    assert tags.SYNC_TAG_PREFIX == "sync-v"
    assert tags.SYNC_TAG_PREFIX not in tags.PREFIXES
    assert tags.tag_version("sync-v1.2.3") is None
    assert tags.newest_first(["sync-v9.0.0", "stewardship-v1.2.3"]) == [
        "stewardship-v1.2.3"
    ]
    assert not any(glob.startswith("sync") for glob in tags.GLOBS)


# ---------------------------------------------------------------------------
# deploy/sync/release_check.py locks.


def lock_tree(tmp_path, sync, build="hatchling==1.27.0\n", ci="", ci_build=None):
    """A checkout with requirements.txt's -c line and the four locks."""
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements.txt").write_text("-c requirements/ci.txt\n-e .\n")
    header = (
        "#    uv pip compile pyproject.toml --extra sync -o requirements/sync.txt\n"
    )
    (tmp_path / check.SYNC_LOCK).write_text(header + sync)
    (tmp_path / check.SYNC_BUILD_LOCK).write_text(build)
    (tmp_path / "requirements/ci.txt").write_text(ci)
    (tmp_path / check.BUILD_CONSTRAINT).write_text(
        build if ci_build is None else ci_build
    )
    return tmp_path


def test_locks_follow_requirements_txts_constraint(tmp_path, capsys):
    """Equal pins pass, read from the lock the -c line names (#2494 may
    change it), with PEP 503 names and marker or hash suffixes."""
    sync = "Django==5.2.8 \\\n    --hash=sha256:aa\n"
    sync += "zope.interface==7.0 ; os_name == 'nt'\n"
    ci = "django==5.2.8\nzope-interface==7.0\nother==1.0\n"
    assert check.check_locks(lock_tree(tmp_path, sync, ci=ci)) == 0
    assert "matches requirements/ci.txt" in capsys.readouterr().err


def test_a_drifted_lock_is_refused_with_the_regenerate_command(tmp_path, capsys):
    """A version CI did not install refuses the release and names the
    command in the lock's header."""
    root = lock_tree(tmp_path, "django==5.2.9\n", ci="django==5.2.8\n")
    assert check.check_locks(root) == 1
    err = capsys.readouterr().err
    assert "django 5.2.9 but requirements/ci.txt pins 5.2.8" in err
    assert (
        "regenerate requirements/sync.txt with: uv pip compile pyproject.toml "
        "--extra sync -o requirements/sync.txt"
    ) in err


def test_a_package_missing_from_cis_lock_is_refused(tmp_path, capsys):
    """A Sync-only package CI never installed is refused too."""
    root = lock_tree(tmp_path, "django==5.2.8\nnew==1.0\n", ci="django==5.2.8\n")
    assert check.check_locks(root) == 1
    assert "new is not in requirements/ci.txt" in capsys.readouterr().err


def test_the_build_lock_is_checked_against_cis_build_lock(tmp_path, capsys):
    """sync-build.txt is held to BUILD_CONSTRAINT the same way."""
    root = lock_tree(
        tmp_path, "", build="hatchling==1.28.0\n", ci_build="hatchling==1.27.0\n"
    )
    assert check.check_locks(root) == 1
    assert "hatchling 1.28.0 but" in capsys.readouterr().err


def test_a_package_ci_pins_under_several_markers_must_match_exactly(tmp_path, capsys):
    """Where CI's lock pins a package once per marker, the version CI
    installed depends on the marker, so Sync's pin must be one of CI's
    (version, marker) pairs: a version CI pinned only for another platform
    is refused. A package CI pins once needs only the same version."""
    ci = "a==1 ; sys_platform == 'win32'\na==2 ; sys_platform != 'win32'\nb==3\n"
    sync = "a==1 ; sys_platform != 'win32' \\\n    --hash=sha256:aa\n"
    assert check.check_locks(lock_tree(tmp_path, sync, ci=ci)) == 1
    err = capsys.readouterr().err
    assert "a 1 ; sys_platform != 'win32' but requirements/ci.txt pins" in err
    other = tmp_path / "other"
    other.mkdir()
    sync = "a==2 ;  sys_platform != 'win32' \\\nb==3 ; os_name == 'posix'\n"
    assert check.check_locks(lock_tree(other, sync, ci=ci)) == 0


def test_requirements_txt_must_name_one_constraint(tmp_path, capsys):
    """No -c line (or two) is a refusal, not a guess."""
    root = lock_tree(tmp_path, "")
    (root / "requirements.txt").write_text("-e .\n")
    assert check.check_locks(root) == 1
    assert "exactly one -c lock" in capsys.readouterr().err


def test_the_committed_locks_are_readable():
    """requirements.txt names one -c lock, and every lock the check reads
    pins packages. Whether they agree is the release's question, not a pull
    request's: Stewardship's lock may move first (a CVE bump)."""
    constraint = check.ci_constraint(ROOT)
    assert constraint is not None
    for lock in (check.SYNC_LOCK, check.SYNC_BUILD_LOCK, constraint):
        assert check.pins((ROOT / lock).read_text())
    assert check.pins((ROOT / check.BUILD_CONSTRAINT).read_text())


# ---------------------------------------------------------------------------
# deploy/sync/release_check.py scan.

TODAY = datetime.date(2026, 12, 1)


def finding(vid, package, severity="High", state="fixed"):
    """One grype JSON match."""
    return {
        "vulnerability": {
            "id": vid,
            "severity": severity,
            "fix": {"state": state, "versions": ["9.9"]},
        },
        "artifact": {"name": package, "version": "1.0"},
    }


def scan(tmp_path, matches, accepted, image="caddy"):
    """check_scan over a fake report and acceptance file."""
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"matches": matches}))
    entries = tmp_path / "accepted.json"
    entries.write_text(json.dumps({"accepted": accepted}))
    return check.check_scan(image, report, entries, TODAY)


def accept(**changes):
    """A valid acceptance entry, with changes."""
    entry = {
        "image": "caddy",
        "vulnerability": "CVE-1",
        "package": "zlib",
        "version": "1.0",
        "accepted_on": "2026-12-01",
        "review_by": "2027-01-31",
        "reason": "no fixed Caddy image yet; tracked in #2450",
    }
    return {**entry, **changes}


def test_an_unaccepted_fixable_finding_refuses_the_release(tmp_path, capsys):
    """Each fixable High or Critical finding is named; any one refuses."""
    matches = [finding("CVE-1", "zlib", "Critical"), finding("GO-2", "x/net")]
    assert scan(tmp_path, matches, []) == 1
    err = capsys.readouterr().err
    assert "refused: caddy: zlib 1.0 CVE-1 Critical (fixed in 9.9)" in err
    assert "refused: caddy: x/net 1.0 GO-2 High" in err
    assert "2 unaccepted finding(s) in the caddy image" in err


def test_lower_severities_and_unfixed_findings_pass(tmp_path):
    """Only fixed High and Critical findings are gated, as the weekly scan."""
    matches = [finding("A", "a", "Medium"), finding("B", "b", "Critical", "not-fixed")]
    assert scan(tmp_path, matches, []) == 0


def test_a_dated_justified_acceptance_lets_that_finding_pass(tmp_path, capsys):
    """An entry for that image, vulnerability and package is logged with its
    date and reason; the same finding in the other image is not covered."""
    matches = [finding("CVE-1", "zlib", "Critical")]
    assert scan(tmp_path, matches, [accept()]) == 0
    assert "accepted on 2026-12-01: caddy: zlib" in capsys.readouterr().err
    assert scan(tmp_path, matches, [accept()], image="sync") == 1


def test_an_acceptance_covers_only_its_installed_version(tmp_path, capsys):
    """A re-pin to a build that is still vulnerable, at another version, is
    refused until someone re-checks it; the old entry is then stale."""
    matches = [finding("CVE-1", "zlib", "Critical")]
    assert scan(tmp_path, matches, [accept(version="0.9")]) == 1
    err = capsys.readouterr().err
    assert "refused: caddy: zlib 1.0 CVE-1 Critical" in err
    assert "the acceptance of zlib 0.9 CVE-1 matches no fixable" in err


def test_an_acceptance_past_its_review_by_date_no_longer_accepts(tmp_path, capsys):
    """The review-by date is enforced, not advisory: on the day itself the
    finding is still accepted; from the day after, it is refused again."""
    matches = [finding("CVE-1", "zlib", "Critical")]
    due = accept(accepted_on="2026-11-01", review_by="2026-12-01")
    assert scan(tmp_path, matches, [due]) == 0
    past = accept(accepted_on="2026-11-01", review_by="2026-11-30")
    assert scan(tmp_path, matches, [past]) == 1
    assert "due for review by 2026-11-30" in capsys.readouterr().err


def test_the_acceptances_must_be_exactly_what_the_scan_gates(tmp_path, capsys):
    """An entry matching no gated finding (fixed by a re-pin, or never
    gated: Medium, or no fix) refuses, so no acceptance outlives its
    finding; another image's entries are not this scan's."""
    assert scan(tmp_path, [], [accept()]) == 1
    err = capsys.readouterr().err
    assert "the acceptance of zlib 1.0 CVE-1 matches no fixable" in err
    assert "1 stale acceptance(s) for the caddy image" in err
    assert "unaccepted" not in err
    medium = [finding("CVE-1", "zlib", "Medium")]
    assert scan(tmp_path, medium, [accept()]) == 1
    assert scan(tmp_path, [], [accept()], image="sync") == 0
    both = [finding("CVE-1", "zlib", "Critical"), finding("GO-2", "x/net")]
    entries = [accept(), accept(vulnerability="GO-2", package="x/net")]
    assert scan(tmp_path, both, entries) == 0


@pytest.mark.parametrize(
    "entry",
    [
        accept(reason=" "),
        accept(accepted_on="soon"),
        accept(accepted_on="2026-12-02"),
        accept(image="stewardship"),
        accept(version=""),
        accept(review_by="later"),
        accept(review_by="2026-12-01"),
        {k: v for k, v in accept().items() if k != "reason"},
        {k: v for k, v in accept().items() if k != "version"},
        {k: v for k, v in accept().items() if k != "review_by"},
        accept(expires="2027-01-01"),
    ],
)
def test_an_undated_or_unjustified_acceptance_refuses_everything(
    tmp_path, entry, capsys
):
    """An entry without a past date, a later review-by date, a version and a
    reason (or with unknown keys) makes the acceptance file unreadable,
    which refuses the release. The Sync image's scan is used: a valid Caddy
    entry passes it (see the control), so only the validation can refuse."""
    assert scan(tmp_path, [], [accept()], image="sync") == 0
    assert scan(tmp_path, [], [entry], image="sync") == 1
    assert "refused: cannot read the scan inputs" in capsys.readouterr().err


def test_two_entries_for_one_finding_refuse(tmp_path, capsys):
    """Order must never decide: a hidden expired copy refuses outright."""
    expired = accept(accepted_on="2026-11-01", review_by="2026-11-30")
    for entries in ([expired, accept()], [accept(), expired]):
        matches = [finding("CVE-1", "zlib", "Critical")]
        assert scan(tmp_path, matches, entries) == 1
        assert "entry 2 repeats entry 1" in capsys.readouterr().err


def test_one_finding_reported_twice_is_accepted_once(tmp_path, capsys):
    """grype may list the same vulnerability, package and version under two
    records (another fixed-in list): one acceptance covers both."""
    twice = [finding("CVE-1", "zlib", "Critical"), finding("CVE-1", "zlib")]
    assert scan(tmp_path, twice, [accept()]) == 0
    assert "refused" not in capsys.readouterr().err


def test_the_committed_acceptance_file_is_valid():
    """Each acceptance is the Administrator's, added in its own reviewed pull
    request; whatever it holds must read as the release will read it."""
    today = datetime.datetime.now(datetime.UTC).date()
    assert isinstance(check.accepted_entries(ROOT / check.ACCEPTED, today), list)


@pytest.mark.parametrize(
    "report",
    [
        {},
        [],
        {"matches": None},
        {"matches": [{"vulnerability": {"id": "A"}, "artifact": {"name": "a"}}]},
        {"matches": [{"vulnerability": {"id": "A", "severity": "High"}}]},
        {
            "matches": [
                {
                    "vulnerability": {"id": "A", "severity": "High", "fix": {}},
                    "artifact": {"name": "a"},
                }
            ]
        },
        {"matches": [finding("A", "a", None)]},
        {"matches": [finding("A", "a", "Critical", None)]},
        {"matches": [finding("A", "a", "Severe")]},
        {"matches": [finding("A", "a", "High", "patched")]},
        {"matches": [{**finding("A", "a"), "artifact": {"name": "a"}}]},
        {
            "matches": [
                {**finding("A", "a"), "artifact": {"name": "a", "version": None}}
            ]
        },
        {"matches": [{**finding("A", "a"), "artifact": {"name": "a", "version": 1}}]},
        {"matches": [{**finding("A", "a"), "artifact": {"name": "a", "version": ""}}]},
        {"matches": [finding(5, "a")]},
        {"matches": [finding("A", None)]},
    ],
)
def test_a_malformed_report_refuses_rather_than_passing(tmp_path, report, capsys):
    """A report that is not grype's shape, or a match missing what classifies
    it, is never read as a clean scan."""
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    entries = tmp_path / "accepted.json"
    entries.write_text(json.dumps({"accepted": []}))
    assert check.check_scan("sync", path, entries, TODAY) == 1
    assert "refused: cannot read the scan inputs" in capsys.readouterr().err


@pytest.mark.parametrize(
    "accepted",
    [
        # An expired review_by hidden behind a later copy of the key.
        '{"accepted": [{"image": "caddy", "vulnerability": "CVE-1", '
        '"package": "zlib", "version": "1.0", "accepted_on": "2026-11-01", '
        '"review_by": "2026-11-30", "review_by": "2027-01-31", '
        '"reason": "r"}]}',
        '{"accepted": [], "accepted": []}',
    ],
)
def test_a_repeated_key_in_the_acceptance_file_refuses(tmp_path, accepted, capsys):
    """json keeps the last copy of a key silently; the gate must not."""
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"matches": [finding("CVE-1", "zlib")]}))
    entries = tmp_path / "accepted.json"
    entries.write_text(accepted)
    assert check.check_scan("caddy", report, entries, TODAY) == 1
    assert "repeated key" in capsys.readouterr().err


def test_a_repeated_key_in_the_report_refuses(tmp_path, capsys):
    """A later empty matches list must not hide the findings."""
    report = tmp_path / "report.json"
    found = json.dumps([finding("CVE-1", "zlib", "Critical")])
    report.write_text(f'{{"matches": {found}, "matches": []}}')
    entries = tmp_path / "accepted.json"
    entries.write_text(json.dumps({"accepted": []}))
    assert check.check_scan("caddy", report, entries, TODAY) == 1
    assert "repeated key 'matches'" in capsys.readouterr().err


def test_main_runs_each_check_as_the_workflow_calls_it(tmp_path, capsys):
    """The command lines sync-release.yml runs, their exit statuses, and 2
    for a usage error."""
    root = lock_tree(tmp_path, "django==5.2.8\n", ci="django==5.2.8\n")
    assert check.main(["locks", "--root", str(root)]) == 0
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"matches": [finding("CVE-1", "zlib")]}))
    empty = tmp_path / "accepted.json"
    empty.write_text(json.dumps({"accepted": []}))
    scan = ["scan", "--image", "caddy", "--report", str(report)]
    assert check.main([*scan, "--accepted", str(empty)]) == 1
    entries = tmp_path / "entries.json"
    entries.write_text(json.dumps({"accepted": [accept()]}))
    assert check.main([*scan, "--accepted", str(entries)]) == 0
    with pytest.raises(SystemExit) as usage:
        check.main(["scan", "--image", "stewardship", "--report", str(report)])
    assert usage.value.code == 2


def test_an_empty_report_passes(tmp_path):
    """grype's report of an image with no findings."""
    assert scan(tmp_path, [], []) == 0
