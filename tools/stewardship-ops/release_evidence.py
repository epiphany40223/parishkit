#!/usr/bin/env python3
"""Find the full CI run that is a release's evidence (issue #662).

A release needs a successful full CI run of its product (a
workflow_dispatch of ci.yml titled as FULL_RUN_TITLES lists) on some commit
X whose tree is identical to the tagged commit's, or differs only in
docs-safe paths and the version files a release pull request changes
(#3241). So X is normally the tagged commit itself, on which release.yml
starts a run when no other covers it, or main's head just before that pull
request merged. X need not be an ancestor of the tag: a nightly train head
that was tested once and then merged into main in the same order has main's
tree under a different SHA.

Both release.yml (independently, on every tag push) and release.sh (before
it merges the release pull request) ask this script which run decides, so
the rule lives in one place.
ci.yml's main-tree-evidence job (on every push to main, #158),
nightly-evidence.yml (before it dispatches its nightly full run on main,
#2787; both through tools/ci/main-evidence.sh) and merge-train.sh (before a
train merges) ask it the same question about main's head and a train head:

- Only a full run of the product being released counts: a workflow_dispatch
  named exactly as FULL_RUN_TITLES lists for it ("CI (jobs: all)", which
  runs every product, or "CI (stewardship: all)" / "CI (sync: all)" for one,
  #2208); a jobs=affected dispatch may have skipped job groups (#626).
- Only the newest such run on each commit counts, so a later failed or
  cancelled full run on X withdraws X's older success.
- Runs are considered newest first, and the first whose commit qualifies
  decides, whatever its state: a pending run is waited for, a failed one
  refuses the release. Its commit qualifies when the two trees differ in no
  path outside the docs-safe allowlist (or not at all), apart from Release
  Please's version files (#3241, see release_file) and paths
  that belong only to another product and cannot affect this one's jobs
  (#2208, see other_product_only: #2207's classifier, tools/ci/affected.py,
  decides, but only within the hard-coded PRODUCT_ROOTS).
- A failed run counts as passed for the product when every job that is not
  another product's own passed and the product's own aggregate jobs ran
  and passed (product_conclusion): a failed Sync job does not cost
  Stewardship its evidence, nor the reverse (#2208). A failed shared job
  (decide, validate), or a job CI_JOBS does not know, fails every product.
- --product all is for landing a release train on main, not a release
  (merge-train.sh): every product's paths and jobs count, so only docs-safe
  paths and the version files are ignored, only "CI (jobs: all)" counts and
  the run's own conclusion stands, as before products existed. ci.yml's
  main-tree-evidence and the nightly check instead ask each product in turn.
- A run whose commit cannot be read (not fetchable from the remote, such as
  a deleted train branch) and that is newer than any qualifying run decides
  as "unreadable", which callers refuse: it might have been a newer failure.

With --run (release.sh passes the run it means to use), that run is also
read directly (#730). The listing alone still decides, as it does for
release.yml, and it is used only when it agrees with the direct read. While
it disagrees (the run missing from a partial page, listed in a stale state,
or not deciding) it is read again a bounded number of times; a disagreement
that persists is refused: no run decides.

The allowlist is closed and conservative: Markdown under docs/ and the two
root agent instruction files. It never covers README.md (the image and the
package metadata include it), the operator guide whose SQL send-report.sh
runs, workflows, tools, src, tests, schema, deployment, or requirements.
Documentation is still a test input (Markdown lint, traceability and
documentation contracts), so release.yml re-runs those checks on the tagged
tree whenever the deciding run's tree differs. The version files are exact
paths (tools/ci/affected.py's RELEASE_FILES), and those same checks hold them
to nothing but version numbers (tests/test_release_please.py), so no other
change can hide in them. Another product's own paths
cannot affect the product's jobs, but the whole-tree checks (ruff, the
import-boundary test) and that product's own tests never ran on them, so
release.yml re-runs those too whenever such paths differ (recheck, #2208);
for Statements, whose own workflow tests it and which has no fast tests
here, only the whole-tree checks (#3413).

Usage:
    release_evidence.py select --repo OWNER/NAME --commit SHA
        [--product stewardship|sync|all]
        [--checkout DIR] [--remote NAME] [--limit N]
        [--run ID [--retry-seconds N]]
    release_evidence.py wait --repo OWNER/NAME --commit SHA
        [--product stewardship|sync|all] [--checkout DIR] [--remote NAME]
        [--limit N] [--interval SECONDS] [--total-seconds SECONDS]
        [--appear-polls N]
    release_evidence.py docs-tests [--evidence SHA --commit SHA [--checkout DIR]]
    release_evidence.py foreign-jobs [--product stewardship|sync]
    release_evidence.py release-order --commit SHA [--releasing TAG]
        [--checkout DIR] [--remote NAME]
    release_evidence.py previous-release --commit SHA [--releasing TAG]
        [--checkout DIR] [--remote NAME]
    release_evidence.py recheck --evidence SHA --commit SHA
        [--product stewardship|sync] [--checkout DIR] [--remote NAME]
        [--python PATH]
    release_evidence.py covers --evidence SHA --commit SHA
        [--product stewardship|sync|all] [--checkout DIR]

prints "RUN_ID STATUS CONCLUSION HEAD_SHA DOCS_PATHS ATTEMPT" (tab
separated; STATUS is "unreadable" for an unreadable run; CONCLUSION is the
product's own, see product_conclusion; DOCS_PATHS counts the paths that
differ, all docs-safe or another product's own; ATTEMPT is the run's
latest attempt, more than 1 when failed jobs were re-run, #158)
for the deciding run, or nothing when no full run qualifies. Progress and
failures go to stderr. Exit status 3 means a git or gh call passed its time
limit; 1 means gh failed every attempt.

wait (#2209) polls select until its deciding run completes, as release.yml's
evidence step does in shell: it prints select's line and exits 0 when that
run passed; exits 1, saying why, when it failed, is unreadable, or no
qualifying run appeared within --appear-polls polls; and exits 3 when a git
or gh call or --total-seconds runs out, logging what, the limit and the
time spent.

docs-tests prints DOCS_TESTS, one per line: the tests that read
documentation, which release.yml and sync-release.yml run with Markdown
lint on the tagged tree when the evidence tree differs from it. With
--evidence and --commit (#3334) it prints release.yml's documentation check
instead (docs_scope; docs_tests_for describes the three lines): only the
changed changelogs and RELEASE_DOCS_TESTS when nothing but a release pull
request's files differ, the whole check otherwise ("whole" when other paths
differ, "doubt" when something is off).

foreign-jobs prints the job ids of every other product's own jobs, one per
line, so release.sh's ci-watch.sh can ignore them (#2208).

recheck (#2208) compares the evidence commit with the tagged commit and,
when another product's own paths differ, runs RECHECK's whole-tree checks
and each such product's FAST_TESTS in the checkout, which must hold the
tagged tree. It prints what it ran on one line (nothing when no other
product's paths differ) and exits 1 when a check fails or cannot run. The
checks run in a scrubbed environment, and FAST_TESTS only on Linux with
PARISHKIT_CONTAINER_TESTS=1: elsewhere it refuses (#2839).

release-order (#1834) checks the EARLIER_RELEASE_REQUIRED table against the
remote's previous release tag: it prints each refusal on stderr and exits 1
when the commit must not be released yet, and exits 0 otherwise. It also
names the release it compares with, so that one nobody published shows.
release.sh asks before it merges; release.yml asks again once the tag
exists, and names that tag with --releasing so it is not its own
predecessor.

previous-release (#3216) prints the tag of that same previous release, the
one release-order compares with: release.yml's release record names its
version as the oldest one the release upgrades from. It exits 1, saying why
on stderr, when there is none, the tags cannot be listed, or --releasing
names no higher version than it.

covers (#2659) asks select's tree rule alone, of two commits the checkout
already holds (no remote is asked): whether a full run on the evidence
commit's tree would cover the commit's tree for the product. It prints how
many paths differ (0 for identical trees) and exits 0 when it would; it exits
1, naming the paths that are not covered on stderr, when it would not, and 4,
saying why on stderr, when git cannot compare the two commits (so a caller
never mistakes a failed comparison for a change it does not tolerate).
merge-train.sh asks it about commits that land on main beside a train and
about the train's last merge commit.
"""

import argparse
import contextlib
import importlib.util
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath

# The products a release can be of; --product defaults to Stewardship, so
# release.sh and release.yml need not pass it (#2208). ALL is not a product
# but a release train's landing on main (merge-train.sh): a run that every
# product's evidence would accept, with nothing forgiven for any product.
PRODUCTS = ("stewardship", "sync")
DEFAULT_PRODUCT = "stewardship"
ALL = "all"
# Products with no full-CI evidence of their own (#3413): Statements, a
# desktop app that its own workflow tests, builds and releases. They are no
# --product choice; their own roots (PRODUCT_ROOTS) are another product's
# for every product here, so a change to them alone never costs Stewardship
# or Sync their evidence, nor their release a whole documentation check.
OUTSIDE_PRODUCTS = ("statements",)

# The run names that are a full run of each product (ci.yml's run-name,
# #2208). "CI (jobs: all)" runs every product's jobs, so it counts for each,
# and every recorded run keeps counting for Stewardship; a one-product
# dispatch skips the other product's jobs, so it counts only for its own.
# A release train (ALL) needs every product's jobs in one run.
FULL_RUN_TITLE = "CI (jobs: all)"
FULL_RUN_TITLES = {
    "stewardship": frozenset({FULL_RUN_TITLE, "CI (stewardship: all)"}),
    "sync": frozenset({FULL_RUN_TITLE, "CI (sync: all)"}),
    ALL: frozenset({FULL_RUN_TITLE}),
}

# The only paths that can ever be one product's own, whatever the
# classifier (tools/ci/affected.py, #2207) believes: a change anywhere else
# always needs a fresh full run of every product (Administrator, 2026-11-02,
# #2208). That covers shared src/parishkit modules and top-level tests, and
# the floor of tools, deployment, workflows, requirements, wrapper scripts
# and root files, even the ones named after a product (which the classifier
# calls Stewardship's, so Sync's tests skip them). A ceiling, not the
# classifier's patterns, so a too-broad future pattern cannot widen evidence.
PRODUCT_ROOTS = {
    product: (
        f"src/parishkit/{product}/",
        f"tests/{product}/",
        f"docs/specs/{product}/",
        f"docs/plans/{product}/",
    )
    for product in (*PRODUCTS, *OUTSIDE_PRODUCTS)
}

# Each ci.yml job id and the product whose own job it is, or None for a job
# every product shares. A run's job name is the id, plus " (...)" for a
# matrix job, since no job overrides `name:`. An id missing here counts as
# shared, so a new job's failure counts against every product until it is
# listed: the table fails closed (test_release_evidence.py pins it to
# ci.yml, so an unlisted job fails CI first).
CI_JOBS = {
    # Chooses what a run tests, for every product (#3334).
    "decide": None,
    "validate": None,
    # Pull requests only: stops a run whose validate did not pass (#3334).
    "stop-heavy-jobs": None,
    "main-tree-evidence": None,
    "sync-tests": "sync",
    "sync-process": "sync",
    "sync-podman": "sync",
    "sync-browser-engine": "sync",
    "sync-browser": "sync",
    "sync-image": "sync",
    "sync": "sync",
    "stewardship-compose-core": "stewardship",
    "stewardship-operational": "stewardship",
    "stewardship-compose": "stewardship",
    "stewardship-browser-engine": "stewardship",
    "stewardship-browser": "stewardship",
    # Runs only where the database shards do not, so in no full run (#3573).
    "stewardship-baseline": "stewardship",
    "stewardship-postgresql-shard": "stewardship",
    "stewardship-postgresql": "stewardship",
    # The pull request help check (#3017): pull requests only, so no
    # dispatch that evidence reads ever runs it, and no product requires it.
    "help-check": "stewardship",
    # The commit message check (#3241): pull requests only, like the help
    # check, and every product's, so no dispatch evidence reads it either.
    "commits": None,
}
# The jobs that must have run and passed for a run to count for a product:
# the shared validate and the product's own aggregate jobs (#2208). Sync's
# include its browser and axe job (#2458): Sync evidence means its UI was
# checked, although the branch ruleset does not require that job yet; its
# image job (#2209): the image a release publishes was built and
# smoke-tested from that tree; its process job (#2225): the host tools'
# process and signal rules were proved against real processes; and its
# aggregate, sync (#2814), the merge gate that judges all four. decide
# (#3334) is not listed, so full runs from before it still count: validate
# and every aggregate fail unless it passed. That a full run measured its
# database tests rests on ci.yml: in every jobs=all dispatch of Stewardship,
# stewardship-postgresql runs quality_ci combine, which refuses unmeasured
# partitions and enforces the coverage floors; only pull requests measure
# nothing (#4088, test_ci_events.py's
# test_only_a_full_run_measures_but_every_whole_run_is_accounted_for).
# Likewise all eight operational scenarios and compose-core's two long steps:
# a pull request may run two (#4127) and leave the steps out (#4271), but is
# no evidence, and stewardship-compose fails any other run that did not run
# all of them (test_two_scenarios_are_never_evidence).
REQUIRED_JOBS = {
    "stewardship": (
        "validate",
        "stewardship-compose",
        "stewardship-browser",
        "stewardship-postgresql",
    ),
    "sync": (
        "validate",
        "sync-tests",
        "sync-browser",
        "sync-image",
        "sync-process",
        "sync",
    ),
}
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
TIMEOUT_STATUS = 3
# A GitHub remote's URL, as https or git@, for github_serves. Any other form
# settles nothing there.
GITHUB_URL = re.compile(
    r"(?:https://(?:[^/@]+@)?github\.com/|git@github\.com:)"
    r"(?P<repo>[\w.-]+/[\w.-]+?)(?:\.git)?/?"
)
# covers' exit status when git cannot compare the two commits at all.
UNCOMPARED_STATUS = 4
GIT_SECONDS = 120
GH_SECONDS = 60
GH_ATTEMPTS = 3
PROBE_ATTEMPTS = 2
PROBE_RETRY_SECONDS = 5
# The probe's own limit (#3445). It fetches one commit without its trees,
# which takes about a second; on GitHub's runners it sometimes hangs.
PROBE_SECONDS = 30
# Every candidate commit is first asked for in one fetch (#3454), which takes
# about two seconds, and a second one brings those the checkout lacks. This
# is the limit of each.
#
# The worst case of one select, where stopping a hung call adds up to
# GRACE_SECONDS + REAP_SECONDS (10 s): these two fetches take 80 s at most,
# once for each listing read. When the first fails, each candidate the rule
# reaches is asked about alone, as before #3454: in under a second when
# healthy, in 66 s when its fetches hang and GitHub's API answers at once,
# in 145 s at most. (Its own fetch into a checkout that lacks it has
# GIT_SECONDS, and a second hang of that ends the select.) So one hang costs
# a lookup about a minute, but if every fetch hung, 100 candidates would take
# about two hours: only the caller's limit (the step's, the job's or wait's)
# ends that.
BATCH_SECONDS = 30
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
# Every fetch here: -v and --progress say how far one got, for the log of a
# hung one ("POST git-upload-pack" once the remote has answered at all).
FETCH = ("fetch", "-v", "--progress", "--no-tags")
# What may be secret in a command's error output: a URL's user information,
# the rest of a line from a header or a credential's name on (and a value on
# the line after "basic" or "bearer"), and tokens.
SECRET = re.compile(
    r"(?<=://)\S+(?=@)"
    r"|(?:header|authorization|cookie|passw|credential|secret|token)\S*\s*[:=]"
    r"(?:[^\r\n]*\b(?:basic|bearer)\s+\S+)?[^\r\n]*"
    r"|\b(?:basic|bearer)\s+\S+"
    r"|gh[a-z]_[\w.-]+|github_pat_\w+",
    re.IGNORECASE,
)
# The most of it that is searched for those (the patterns take quadratic
# time), cut at a line's end that none of them spans, and that one log line
# carries.
SEARCHED_CHARACTERS = 4000
LINE_END = re.compile(r"(?<!\s)(?<!basic)(?<!bearer)\s*[\r\n]", re.IGNORECASE)
OUTPUT_CHARACTERS = 500
# Listings of a named run's candidates, and the pause unit between them.
LIST_ATTEMPTS = 4
LIST_RETRY_SECONDS = 10

# Root files that are documentation only. README.md is deliberately absent:
# the application image copies it and pyproject.toml uses it as metadata.
DOCS_SAFE_ROOT_FILES = frozenset({"AGENTS.md", "CLAUDE.md"})

# Markdown under docs/ that a tool executes: send-report.sh runs this
# guide's SQL against a deployment, so a change to it changes behavior.
NOT_DOCS_SAFE = frozenset({"docs/guides/stewardship-mail-send-report.md"})


# The tests that read documentation (guides, specs, the root instructions),
# need no database, and run fast. When the evidence tree differs from the
# tagged one, release.yml and sync-release.yml run them, with Markdown lint,
# on the tagged tree (`docs-tests` prints them).
DOCS_TESTS = (
    "tests/stewardship/test_traceability.py",
    "tests/stewardship/test_build.py",
    "tests/stewardship/test_ops_scripts.py",
    "tests/stewardship/test_local_script.py",
    # The version files and changelogs a release pull request changed (#3241).
    "tests/test_release_please.py",
)
# Those of DOCS_TESTS that read a release pull request's files (#3334):
# tools/ci/affected.py's RELEASE_FILES and RELEASE_CHANGELOGS. When nothing
# else differs from the evidence tree, release.yml runs only these (see
# docs_scope). tests/test_ci_affected.py holds this equal to the DOCS_TESTS
# its release_readers finds, less its NAMES_ONLY. That finder sees a test
# that imports a version module or names a release file's path in its
# text. It misses a test that reads one through an application module, by
# a path built from parts, or by a glob (a link checker over every docs/
# Markdown file would read the changelogs), and it skips test_build.py and
# test_ops_scripts.py, which NAMES_ONLY exempts. Such a reader must be
# added here by hand.
RELEASE_DOCS_TESTS = ("tests/test_release_please.py",)
# The Django settings each product's tests run under.
PRODUCT_SETTINGS = {
    "stewardship": "parishkit.stewardship.settings.test",
    "sync": "parishkit.sync.settings.test",
}
# Each product's fast, database-free tests (#2208): the pytest arguments,
# before --ds, of the CI job that runs them. recheck runs them on a tagged
# tree whose reused evidence never saw that product's changed paths. A
# product missing here makes recheck refuse: Stewardship's own suite has no
# fast equivalent, so a Sync release reusing evidence across Stewardship
# paths is refused, and the releaser dispatches a Sync full run on the
# commit to tag instead (#2209 kept that rather than defining one).
# Sync's are ci.yml's sync-tests options, with the paths that job's `tests`
# collects under Sync's settings named outright (#2743): tests/sync, the
# shared host modules' tests/hosttools (#3521) and tests/conftest.py's
# SYNC_SHARED_TESTS, so a re-check runs no more than
# those even if that conftest's limit changes or new tests land elsewhere
# under tests/. test_release_evidence.py pins the options to ci.yml and the
# paths to the conftest, so a new shared Sync test must be added here too.
FAST_TESTS = {
    "sync": (
        "tests/sync",
        "tests/hosttools",
        "tests/test_import_boundary.py",
        "tests/test_browser_pins.py",
        "tests/test_browser_floor.py",
        "tests/test_prototypes.py",
        "tests/test_ui_shell.py",
        "tests/test_no_aria_element_reflection.py",
        "tests/test_ui_irreversible_caution.py",
        "tests/test_ui_duid_wording.py",
        "tests/test_host_cosign_pins.py",
        "tests/test_aead.py",
        "tests/test_calendar_first_look.py",
        "-p",
        "no:cacheprovider",
        "--require-no-skips",
        "-q",
    ),
}
# recheck runs every product's FAST_TESTS only where tests/conftest.py's
# container_only gate would run marked tests: on Linux with
# CONTAINER_VARIABLE=1, as in release.yml (#2839). Sync's start real scripts
# with a real timeout (tests/sync/test_image.py's smoke.sh tests), which may
# not run on a releaser's Mac, and Sync marks such tests only as they are
# found (#2838); a product added here later gets the same rule. Elsewhere
# recheck refuses before running anything: release a commit whose own full
# run is the evidence, as releases normally do. Stewardship's own checks
# (RECHECK) are not limited.
CONTAINER_VARIABLE = "PARISHKIT_CONTAINER_TESTS"
# The only variables recheck's checks inherit (#2839):
# enough to find the interpreter, the tagged tree's package (PYTHONPATH,
# when set), a home, a temporary directory and the locale. Nothing the
# operator happens to have set (PARISHKIT_RUN_SYNC_*, SYNC_IMAGE*, PYTEST_ADDOPTS,
# PYTEST_PLUGINS, DJANGO_SETTINGS_MODULE, GITHUB_ACTIONS, ...) can start
# containers, add test paths or plugins, or switch settings. child_env adds
# CONTAINER_VARIABLE back only where this process is itself isolated, so a
# release.yml re-check still runs the container_only tests that CI runs.
CHILD_VARIABLES = frozenset({"PATH", "HOME", "TMPDIR", "PYTHONPATH", "LANG"})
# The whole-tree checks recheck always runs, which block a release when they
# fail: -m arguments (test_release_evidence.py pins the ruff ones to ci.yml's
# validate steps).
# The import-boundary test runs under the releasing product's settings, as
# that product's own run collects it; a changed product's FAST_TESTS may run
# it again under its own (Sync's does), which costs seconds.
RECHECK = (
    ("ruff", "check", "."),
    ("ruff", "format", "--check", "."),
    ("pytest", "tests/test_import_boundary.py", "-p", "no:cacheprovider", "-q"),
)
# The first HUP, INT or TERM this process got (PENDING), which stop() turns
# into an exit with 128 plus its number. While limited() is starting a
# command (STARTING) or stopping one (STOPPING), stop() only records it, and
# limited() exits once the command exists or the stop has ended (PS-R-016).
STARTING = False
STOPPING = False
PENDING = None
# A stopped command's group gets TERM, then GRACE_SECONDS to end, then KILL;
# its leader is then reaped within REAP_SECONDS (PS-R-013, PS-R-015). The
# outer limits around recheck allow for one such stop. The grace ends well
# before a GitHub Actions cancel escalates from INT to TERM (7.5 s), so this
# process's own stop comes first (PS-R-013).
GRACE_SECONDS = 5
REAP_SECONDS = 5
# wait's overall deadline (time.monotonic()), None otherwise: while it is
# set, limited() and nap() cap each call and retry pause by the time left,
# so a wait ends at its limit however its polls spend the time (#2209).
DEADLINE = None
# The limit of each recheck command; each finishes in well under a minute.
# release.yml's step bounds the whole recheck at more than
# all of these plus its git calls (test_release_evidence.py computes that
# worst case from these limits), so a check's own limit (which stops its
# process group) fires first.
RECHECK_SECONDS = 600


class TimedOut(Exception):
    """A git or gh call passed its limit (already logged).

    Its message is the logged description: what, the limit and the time
    taken, which recheck also prints.
    """


def log(message):
    """One progress or failure line on stderr."""
    print(f"release_evidence: {message}", file=sys.stderr, flush=True)


def cleaned(text):
    """A command's error output for the log: one line, without credentials.

    Only its end is kept (OUTPUT_CHARACTERS), cut after the cleaning, so the
    cut cannot hide the start of a credential from it. "##[" is broken up:
    it starts a workflow command anywhere in a line.
    """
    if len(text) > SEARCHED_CHARACTERS:
        cut = LINE_END.search(text, len(text) - SEARCHED_CHARACTERS)
        text = text[cut.end() :] if cut else ""
    text = re.sub(r"[^ -~]+", " ", SECRET.sub("***", text))
    return " ".join(text.split()).replace("##[", "## [")[-OUTPUT_CHARACTERS:]


def partial_output(stderr):
    """What a command stopped at its limit had written to stderr (bytes or
    None), for its timeout's log line; empty when that is nothing.

    An unfinished last line is dropped: it may end inside a credential that
    cleaned() could then not recognize.
    """
    text = (stderr or b"").decode(errors="replace")
    text = cleaned(text[: max(text.rfind("\n"), text.rfind("\r")) + 1])
    return f"; it had written: {text}" if text else ""


def name_stopped(record):
    """Name a call stopped at its limit to the operator script that asked.

    lib.sh's ops_lookup sets RELEASE_EVIDENCE_STOPPED to a file of its own
    and writes the operator's log from it (#3478); elsewhere, as in CI, it is
    unset and nothing is written. A failed write never replaces the timeout
    (PS-R-014), which is on stderr already.
    """
    if path := os.environ.get("RELEASE_EVIDENCE_STOPPED"):
        with contextlib.suppress(OSError), open(path, "a", encoding="utf-8") as file:
            file.write(f"{record}\n")


def docs_safe(path):
    """Whether a changed path cannot change what was built, tested or run."""
    if path in NOT_DOCS_SAFE:
        return False
    if path in DOCS_SAFE_ROOT_FILES:
        return True
    parts = PurePosixPath(path).parts
    return len(parts) > 1 and parts[0] == "docs" and path.endswith(".md")


def load_tool(name, path):
    """Load a standard-library helper module by its path in this checkout.

    This script is standalone (release.yml and release.sh run it with a bare
    Python), so shared helpers are loaded by path, without writing bytecode
    into the checkout (tests read every file under tools/).
    """
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    write_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = write_bytecode
    return module


# The per-product classifier that also decides CI's job skips (#2207), so
# evidence and job selection share one mapping and cannot drift apart.
classifier = load_tool(
    "affected", Path(__file__).resolve().parents[1] / "ci" / "affected.py"
)


def affects(product, path):
    """Whether a changed path can affect any of product's CI jobs (#2207)."""
    return classifier.affects(product, path)


def other_product_only(product, path):
    """Whether a changed path is another product's alone and cannot affect product.

    All must hold: the classifier names another product as the path's owner
    and says it cannot affect product's jobs, and the path lies under that
    owner's PRODUCT_ROOTS. For ALL no product is another's, so nothing is.
    Another product's version file (release_file) is not: its tests need no
    re-check for a new version number, and Stewardship has no fast tests, so
    a Stewardship release would otherwise cost Sync its evidence (#3241).
    """
    if product == ALL or release_file(path):
        return False
    owner = classifier.product_of(path)
    return (
        owner in PRODUCT_ROOTS
        and owner != product
        and path.startswith(PRODUCT_ROOTS[owner])
        and not affects(product, path)
    )


def release_file(path):
    """Whether path is one a release pull request changes to set a version (#3241).

    Its changelog is under docs/, so docs_safe covers that.
    """
    return path in classifier.RELEASE_FILES


def ignorable(product, path):
    """Whether a difference at path leaves a full product run valid evidence."""
    return docs_safe(path) or release_file(path) or other_product_only(product, path)


def note(message):
    """One line on stderr that never raises, for a stop or a signal's exit.

    It goes straight to the file descriptor: a closed or broken stderr must
    not replace the stop or the exit status it reports (PS-R-005).
    """
    # AttributeError, ValueError: stderr was closed when Python started
    # (None) or has been closed since.
    with contextlib.suppress(OSError, AttributeError, ValueError):
        os.write(sys.stderr.fileno(), f"release_evidence: {message}\n".encode())


def leader_ended(process):
    """Whether a command's leader has ended, without reaping it (PS-R-009).

    ``os.waitid`` with ``WNOWAIT`` looks without reaping, so the leader
    stays a zombie and its group number cannot be reused. Python before
    3.13 has no ``os.waitid`` on macOS: there the answer is always "not
    yet", and the whole grace runs before KILL (PS-R-013). Raises
    ``ChildProcessError`` when the leader was already reaped.
    """
    if not hasattr(os, "waitid"):
        return False
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    return os.waitid(os.P_PID, process.pid, flags) is not None


def signal_group(process, signum):
    """Send signum to a command's process group, if it may be (PS-R-008/009).

    limited() starts every command in a session of its own, so its group is
    the PID Popen returned (PS-R-004, PS-R-006). The group is signalled only
    while Popen has not reaped the leader (a set returncode means its number
    may already be someone else's), and never when it is 1 or less or is
    this process's own PID or group. Returns whether it was sent.
    """
    pgid = process.pid
    if (
        process.returncode is not None
        or type(pgid) is not int
        or pgid <= 1
        or pgid in (os.getpid(), os.getpgrp())
    ):
        return False
    # ProcessLookupError: nothing is left in the group. PermissionError:
    # macOS refuses killpg to a group holding only an exited, unreaped
    # leader. Either way the group is still ours (its leader is unreaped)
    # and has nothing left to signal.
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def stop_group(process, what, unreaped=False):
    """Stop a command's group: TERM, a grace, KILL, then a bounded reap.

    PS-R-013 and PS-R-015. TERM goes to the group, then the grace runs until
    the leader ends (seen without reaping it, where the platform can) or
    GRACE_SECONDS pass. KILL then always goes to the group before the reap:
    a member that ignores TERM (a helper git started) would otherwise
    outlive a leader that ended. That is safe because the leader is still
    unreaped, so its group number cannot have been reused. The reap waits
    REAP_SECONDS; a leader still there then is left unreaped, so its number
    is not reused, and reported. A leader already reaped is never
    signalled (PS-R-009).

    Signals are only recorded meanwhile (STOPPING), so a second Ctrl-C
    cannot cut the stop short (PS-R-016). Returns whether the leader was
    reaped. unreaped says the caller knows the leader is unreaped (a
    timeout: Popen raises TimeoutExpired only before reaping it), so the
    poll() check below, which would reap it, is skipped.
    """
    global STOPPING
    STOPPING = True
    try:
        if process.returncode is not None:
            return True
        # A signal can land after Popen's own wait reaped the leader but
        # before it set returncode. Where os.waitid exists, leader_ended()
        # raises then, and nothing is sent to a number that may be reused.
        # Without it (macOS before Python 3.13), poll() asks instead: it
        # sets returncode for a leader reaped or exited, which is then not
        # signalled, at the cost of not stopping a member that outlived an
        # exited leader there.
        if not unreaped and not hasattr(os, "waitid") and process.poll() is not None:
            return True
        try:
            leader_ended(process)
            signal_group(process, signal.SIGTERM)
            deadline = time.monotonic() + GRACE_SECONDS
            while time.monotonic() < deadline and not leader_ended(process):
                time.sleep(0.1)
        except ChildProcessError:
            note(
                f"{what}: its process was reaped before it could be stopped; "
                "its group is not signalled and may still be running"
            )
            return False
        signal_group(process, signal.SIGKILL)
        try:
            process.wait(timeout=REAP_SECONDS)
        except subprocess.TimeoutExpired:
            note(
                f"{what}: its process group did not end {REAP_SECONDS} s after "
                "KILL; its leader is left unreaped and the call did not finish"
            )
            return False
        return True
    finally:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        STOPPING = False


def limited(what, limit, command, cwd=None, stream=False, env=None):
    """Run a command (in cwd) with a time limit; log and raise TimedOut past it.

    The command runs in its own session and process group (PS-R-004), and a
    timeout stops the whole group (stop_group(): TERM, a grace, KILL): a
    helper that git starts (ssh, a remote helper) would otherwise keep the
    output pipes open and the wait would hang. The timeout is logged (what,
    the limit and the elapsed time, PS-R-014), and named to an operator
    script that asked (name_stopped()), before the stop, so the record
    exists whatever ends this process during the grace. A signal (stop()
    raises SystemExit) or any other error while waiting stops the group the
    same way, with no timeout record, and propagates; a signal received
    during the stop then ends this process with 128 plus its number. With
    stream, its output goes straight to this process's stderr as it runs (a
    long check shows progress, and a hung one leaves its partial output),
    and the result carries none. With env, the command gets that environment
    instead of this process's. The timeout's record ends with
    partial_output().
    """
    global STARTING, STOPPING
    start = time.monotonic()
    if DEADLINE is not None:
        # Whole seconds, rounded up: the message stays readable. Past the
        # deadline, start nothing (as nap() does).
        left = math.ceil(DEADLINE - start)
        if left <= 0:
            message = f"wait's deadline, before {what}"
            log(f"timed out: {message}")
            raise TimedOut(message)
        limit = min(limit, left)
    output = sys.stderr.fileno() if stream else subprocess.PIPE
    # Popen forks before it returns: a signal in between must not let the
    # new session's command outlive this process, so stop() defers to here.
    STARTING = True
    try:
        process = subprocess.Popen(
            command,
            stdout=output,
            stderr=output,
            stdin=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
            cwd=cwd,
            env=env,
        )
    except BaseException:
        STARTING = False
        if PENDING is not None:
            sys.exit(128 + PENDING)
        raise
    # The stop is in the outer handler, so it also runs when the timeout's
    # own handler is cut short (a signal while the record is written).
    timed_out = False
    try:
        try:
            # Inside the try, so a signal from here on stops the command.
            STARTING = False
            if PENDING is not None:
                sys.exit(128 + PENDING)
            stdout, stderr = process.communicate(timeout=limit)
        except subprocess.TimeoutExpired as expired:
            # First, so a signal from here on is only recorded: the outer
            # handler then still stops the group before exiting (PS-R-016).
            STOPPING = True
            timed_out = True
            elapsed = time.monotonic() - start
            spent = f" (limit {limit} s, elapsed {elapsed:.0f} s)"
            message = f"{what}{spent}"
            partial = partial_output(expired.stderr)
            # A broken stderr must not replace the stop or the timeout
            # (PS-R-014); recheck still prints the message on stdout.
            with contextlib.suppress(OSError, AttributeError, ValueError):
                log(f"timed out: {message}{partial}")
            # A commit's name in it may be a server's answer. The time is the
            # stop's: the script records the call only once the lookup ends.
            now = time.strftime("%H:%M:%SZ", time.gmtime())
            name_stopped(f"{cleaned(what)}{spent}, stopped at {now}{partial}")
            raise TimedOut(message) from None
    except BaseException:
        ended = stop_group(process, what, unreaped=timed_out)
        if PENDING is not None:
            outcome = "stopped" if ended else "could not stop"
            note(f"stopped by signal {PENDING}; {outcome} the running command")
            sys.exit(128 + PENDING)
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def nap(seconds):
    """time.sleep between retries, cut short at wait's DEADLINE.

    Past the deadline it logs and raises TimedOut instead of sleeping.
    """
    if DEADLINE is None:
        time.sleep(seconds)
        return
    left = DEADLINE - time.monotonic()
    if left <= 0:
        message = "wait's deadline, before a retry"
        log(f"timed out: {message}")
        raise TimedOut(message)
    time.sleep(min(seconds, left))


def stop(signum, _frame):
    """Exit with 128 plus signum (HUP, INT, TERM), stopping any command first.

    limited() starts each command in its own session, so neither a
    terminal's Ctrl-C or hangup nor the TERM that release.sh or a cancelled
    workflow sends this process reaches it; without this, a re-check's ruff
    or pytest would keep running after its caller had gone. The
    SystemExit this raises lands in limited()'s wait, which stops the
    command's group (stop_group()) and says so. While limited() is starting
    or stopping a command, the signal is only recorded, for limited() to act
    on when that is done. A later signal is caught and does nothing, never
    set to "ignore", so it cannot cut a stop short (PS-R-016).
    """
    global PENDING
    if PENDING is not None:
        return
    PENDING = signum
    if not (STARTING or STOPPING):
        sys.exit(128 + signum)


def reset_signals():
    """Empty the signal mask and set every ignored signal to its default.

    A signal blocked or ignored at start would be inherited by every command
    this tool runs, which then could not be stopped by it (PS-R-003; #2891).
    SIGPIPE and SIGXFSZ are left alone: Python ignores them for itself and
    Popen resets them in each child. SIGKILL and SIGSTOP are never ignored,
    so they are never set. SIGCHLD goes to its default whatever it was, so
    the kernel cannot reap a command by itself and a recorded group number
    cannot be reused (PS-R-009). The body is a twin of reset_signals() in
    tools/stewardship-preflight.py (both are standalone and cannot share a
    module); tests/stewardship/test_release_evidence.py keeps them equal.
    """
    signal.pthread_sigmask(signal.SIG_SETMASK, set())
    python_own = {signal.SIGPIPE, signal.SIGXFSZ}
    for signum in signal.valid_signals() - python_own:
        if signal.getsignal(signum) == signal.SIG_IGN:
            signal.signal(signum, signal.SIG_DFL)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


def handle_signals():
    """Reset inherited signals, then catch HUP, INT and TERM with stop().

    reset_signals() runs first, so a HUP, INT or TERM ignored or blocked
    when this process started is still caught (PS-R-016), and the commands
    it starts inherit an empty mask and default dispositions (PS-R-003).
    The reset applies to this tool too: a manual foreground run started with
    QUIT ignored now ends on Ctrl-\\ without stop() (operator scripts start
    it with ops_start in a background group of its own, where it cannot).
    """
    reset_signals()
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop)


def github_serves(url, commit):
    """Whether GitHub's API serves commit from the repository at url.

    remote_serves' second opinion when the probe hangs (#3445). Only a
    record of exactly this commit counts; another host's URL, a failed call
    or a missing gh answers False, which settles nothing. Raises TimedOut
    past the limit.
    """
    match = GITHUB_URL.fullmatch(url)
    if match is None:
        return False
    what = f"gh api of commit {commit}"
    path = f"repos/{match['repo']}/git/commits/{commit}"
    try:
        answer = limited(what, GH_SECONDS, ["gh", "api", path, "--jq", ".sha"])
    except OSError as error:
        log(f"{what} could not start: {error}")
        return False
    if answer.returncode:
        log(f"{what} failed: {cleaned(answer.stderr)}")
        return False
    return answer.stdout.strip() == commit


def scratch_fetch(what, limit, url, commits):
    """Fetch commits by SHA, alone (no trees), into an empty scratch repository.

    Nothing a checkout holds can answer for the remote there. Returns the
    finished git fetch and the commits its FETCH_HEAD names. git writes those
    last, once the remote has served every commit asked for and the scratch
    repository holds them.
    """
    # A fetch stopped at its limit may still be deleting its files.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        limited("git init", GIT_SECONDS, ["git", "-C", scratch, "init", "-q"])
        fetch = [*FETCH, "--depth=1", "--filter=tree:0", url, *commits]
        result = limited(what, limit, ["git", "-C", scratch, *fetch])
        head = Path(scratch, ".git", "FETCH_HEAD")
        named = head.read_text(errors="replace") if head.is_file() else ""
    return result, {line.partition("\t")[0] for line in named.splitlines()}


def remote_serves(url, remote, commit):
    """Whether the remote at url serves commit, by SHA, to a fresh clone.

    A failed or hung scratch_fetch is tried once more: a network blip must
    not read as a missing commit. False only when every try failed by itself.
    When one hung and none passed, GitHub's API is asked instead, since a
    failure beside a hang is likelier the network's than the remote's answer;
    unless the API has the commit, the hang's TimedOut is raised, so the
    caller tries again rather than taking the commit for missing.
    """
    hung = None
    what = f"git fetch of {commit} into a scratch repository"
    for attempt in range(1, PROBE_ATTEMPTS + 1):
        try:
            probe, _ = scratch_fetch(what, PROBE_SECONDS, url, [commit])
        except TimedOut as error:
            hung = error
            reason = f"timed out: {error}"
        else:
            if probe.returncode == 0:
                return True
            reason = cleaned(probe.stderr)
        log(f"cannot fetch {commit} from {remote} (attempt {attempt}): {reason}")
        if attempt < PROBE_ATTEMPTS:
            nap(PROBE_RETRY_SECONDS)
    if hung is None:
        return False
    if github_serves(url, commit):
        log(f"GitHub's API serves {commit}, so {remote} counts as serving it")
        return True
    raise hung


def remote_url(checkout, remote):
    """The URL the checkout fetches remote from, or None, logging why."""
    command = ["git", "-C", checkout, "remote", "get-url", remote]
    url = limited("git remote get-url", GIT_SECONDS, command)
    if url.returncode:
        log(f"cannot read the URL of remote {remote}: {cleaned(url.stderr)}")
        return None
    return url.stdout.strip()


def fetch_together(checkout, remote, commits):
    """Ask the remote for every candidate commit at once (#3454).

    Returns those it serves, and brings the ones the checkout lacks into it.
    One scratch_fetch asks for each commit by its own SHA, as remote_serves
    does for one, and the remote refuses the whole fetch when it lacks any.
    So each commit returned is as proven as by a fetch of its own, whatever
    the checkout holds or the remote sends for another commit's sake.

    A commit not returned is unsettled, never missing: differing_paths asks
    about it alone, as it asks about every commit after any failure here.
    """
    wanted = [sha for sha in dict.fromkeys(commits) if COMMIT_SHA.fullmatch(str(sha))]
    served = []
    # One commit is asked about alone: the same fetch, with its retry.
    if len(wanted) < 2:
        return served
    what = f"git fetch of {len(wanted)} candidate commits into a scratch repository"
    try:
        if (url := remote_url(checkout, remote)) is None:
            return served
        fetch, named = scratch_fetch(what, BATCH_SECONDS, url, wanted)
        if fetch.returncode == 0:
            served = [sha for sha in wanted if sha in named]
            what = "git fetch of the candidate commits the checkout lacks"
            # This lists those it holds.
            known = ["rev-list", "--no-walk", "--ignore-missing", *served]
            held = limited("git rev-list", GIT_SECONDS, ["git", "-C", checkout, *known])
            lacked = [sha for sha in served if sha not in held.stdout.split()]
            # Never without a commit: git would then fetch every branch. And
            # a fetch of nothing new would still replace its FETCH_HEAD.
            if lacked:
                command = ["git", "-C", checkout, *FETCH, remote, *lacked]
                fetch = limited(what, BATCH_SECONDS, command)
        if fetch.returncode:
            log(f"{what} failed, so each is fetched alone: {cleaned(fetch.stderr)}")
    except Exception as error:  # noqa: BLE001
        # Whatever went wrong, the single fetches decide, as without this.
        log(f"{what} failed, so each is fetched alone: {cleaned(str(error))}")
    return served


def differing_paths(checkout, remote, base, target, served=()):
    """Every path whose content, mode or type differs between two commits.

    Whether base is readable is decided by the remote, never by this
    checkout (served, which fetch_together has shown, or remote_serves), so a
    commit that only an operator's checkout still holds (an abandoned train
    branch) reads as unreadable here exactly as it does in release.yml's
    fresh clone. The checkout then fetches base too when it still lacks it,
    for the comparison.
    Returns None, logging why, when base cannot be read; that never
    qualifies. Raises TimedOut when fetches hang, which says nothing about
    base. The comparison itself is tree_differences.
    """
    if base not in served:
        url = remote_url(checkout, remote)
        if url is None or not remote_serves(url, remote, base):
            return None
    command = ["git", "-C", checkout, "cat-file", "-e", f"{base}^{{commit}}"]
    if limited("git cat-file", GIT_SECONDS, command).returncode:
        command = ["git", "-C", checkout, *FETCH, remote, base]
        # The remote has just served it, so a hang here is worth another try.
        for attempt in range(1, PROBE_ATTEMPTS + 1):
            try:
                fetch = limited(f"git fetch of {base}", GIT_SECONDS, command)
                break
            except TimedOut:
                if attempt == PROBE_ATTEMPTS:
                    raise
                nap(PROBE_RETRY_SECONDS)
        if fetch.returncode:
            log(f"cannot fetch {base} from {remote}: {cleaned(fetch.stderr)}")
            return None
    return tree_differences(checkout, base, target)


def tree_differences(checkout, base, target):
    """Every path that differs between two commits the checkout holds.

    No remote is asked (differing_paths does that first when readability
    matters). Returns None, logging why, when git cannot compare them.
    diff-tree is plumbing, so user diff configuration cannot change its
    output; renames are off so both sides of a move are checked, and no
    submodule change is ignored.
    """
    diff = limited(
        f"git diff-tree {base} {target}",
        GIT_SECONDS,
        [
            "git",
            "-C",
            checkout,
            "diff-tree",
            "-r",
            "--no-renames",
            "--name-only",
            "-z",
            "--ignore-submodules=none",
            base,
            target,
        ],
    )
    if diff.returncode:
        log(f"cannot compare {base} with {target}: {diff.stderr.strip()}")
        return None
    return [path for path in diff.stdout.split("\0") if path]


def covers(checkout, evidence, commit, product=DEFAULT_PRODUCT):
    """How many paths differ, if evidence's tree covers commit's (``covers``).

    It covers when every differing path is one the evidence rule ignores
    for product (docs-safe, or another product's own), as select requires
    of a run's commit. merge-train.sh asks this about the commits that land
    on main beside a train and about the train's last merge commit (#2659),
    so the train and the release apply one rule. Returns None, logging the
    paths that are not covered, otherwise. Raises RuntimeError (already
    logged) when git cannot compare the two commits: that is no verdict on
    what they change.
    """
    paths = tree_differences(checkout, evidence, commit)
    if paths is None:
        raise RuntimeError(f"cannot compare {evidence} with {commit}")
    uncovered = [path for path in paths if not ignorable(product, path)]
    if uncovered:
        more = f" and {len(uncovered) - 10} more" if len(uncovered) > 10 else ""
        log(
            f"{commit}'s tree differs from {evidence}'s beyond docs-safe paths "
            f"and other products' own, for {product}: "
            f"{', '.join(uncovered[:10])}{more}"
        )
        return None
    return len(paths)


def docs_scope(checkout, evidence, commit):
    """What release.yml's documentation check runs on commit's tree (#3334).

    Returns (scope, markdown, tests, reason). scope is "release", "whole"
    or "doubt"; markdown is the Markdown files to lint (perhaps none) for
    "release", else None (every tracked file); tests are the test files to
    run; reason says why, for the log.

    When the evidence tree differs from commit's in a release pull
    request's files alone (tools/ci/affected.py's release_only: the version
    files, the manifest and the changelogs), every other file the evidence
    run linted and tested is unchanged. Then only the changed Markdown (the
    changelogs) is linted, and only RELEASE_DOCS_TESTS run, the
    documentation tests that read those files. Paths under an
    OUTSIDE_PRODUCTS product's own roots (#3413) may differ too: no
    documentation test reads them, so only their Markdown is linted.

    Any other differing path is "whole": the whole check, DOCS_TESTS and
    every tracked Markdown file, as before. Every doubt is "doubt", the
    whole check too, which release.yml also flags with a warning: no
    differing path at all (the evidence step counted some, so something is
    off), a release file missing from the tagged tree, a checkout that does
    not hold commit's tree (the checks read the checkout), or a comparison
    git cannot make. Only commits the checkout holds are compared (select
    has fetched the evidence commit); a TimedOut past a git limit
    propagates, and the caller runs the whole check then too.
    """

    def doubt(reason):
        """The whole check, for a reason that should not happen."""
        return "doubt", None, DOCS_TESTS, reason

    tree = limited(
        "git rev-parse of the checkout's tree",
        GIT_SECONDS,
        ["git", "-C", checkout, "rev-parse", "HEAD^{tree}", f"{commit}^{{tree}}"],
    )
    trees = tree.stdout.split()
    if tree.returncode or len(trees) != 2 or trees[0] != trees[1]:
        return doubt(f"the checkout {checkout} does not hold {commit}'s tree")
    paths = tree_differences(checkout, evidence, commit)
    if paths is None:
        return doubt(f"cannot compare {evidence} with {commit}")
    if not paths:
        return doubt(f"no path differs between {evidence} and {commit}")
    outside = [path for path in paths if outside_product_only(path)]
    release = [path for path in paths if path not in outside]
    if release and not classifier.release_only(release):
        others = [
            path
            for path in release
            if path not in classifier.RELEASE_FILES
            and path not in classifier.RELEASE_CHANGELOGS
        ]
        more = f" and {len(others) - 10} more" if len(others) > 10 else ""
        return (
            "whole",
            None,
            DOCS_TESTS,
            f"paths besides the release files differ between {evidence} and "
            f"{commit}: {', '.join(others[:10])}{more}",
        )
    missing = [path for path in release if not (Path(checkout) / path).is_file()]
    if missing:
        return doubt(f"release files missing from {commit}: {', '.join(missing)}")
    # A deleted Markdown file of an outside product is nothing to lint.
    markdown = [
        path
        for path in paths
        if path.endswith(".md") and (Path(checkout) / path).is_file()
    ]
    kinds = ["release files"] if release else []
    kinds += [f"{owner} paths" for owner in OUTSIDE_PRODUCTS if outside]
    what = " and ".join(kinds)
    return (
        "release",
        markdown,
        RELEASE_DOCS_TESTS,
        f"only {what} differ between {evidence} and {commit}: {', '.join(paths)}",
    )


def outside_product_only(path):
    """Whether path lies under an OUTSIDE_PRODUCTS product's own roots, and
    the classifier agrees it is that product's alone (#3413)."""
    owner = classifier.product_of(path)
    return owner in OUTSIDE_PRODUCTS and path.startswith(PRODUCT_ROOTS[owner])


def select(runs, target, paths_between, product=DEFAULT_PRODUCT):
    """Return (run, paths) for the deciding run of product, or None.

    runs are newest first; paths_between(base, target) returns the differing
    paths, or None when base cannot be read. An unreadable newest-per-commit
    full run decides with paths None.
    """
    seen = set()
    for run in runs:
        if not is_full_run(run, product):
            continue
        sha = run["headSha"]
        if sha in seen:
            continue
        seen.add(sha)
        paths = paths_between(sha, target)
        if paths is None or all(ignorable(product, path) for path in paths):
            return run, paths
    return None


def gh_json(what, command):
    """Run a gh command that prints JSON; return the parsed output.

    Retries a failed gh call a few times (a network blip should not fail a
    release); a call past its limit is not retried.
    """
    for attempt in range(1, GH_ATTEMPTS + 1):
        result = limited(what, GH_SECONDS, command)
        if result.returncode == 0:
            return json.loads(result.stdout)
        log(f"{what} failed (attempt {attempt}): {cleaned(result.stderr)}")
        if attempt < GH_ATTEMPTS:
            nap(5 * attempt)
    raise RuntimeError(f"{what} failed")


def view_run(repo, run_id):
    """One run read directly, shaped as gh run list reports it.

    The REST record names the workflow file (`path`), which gh run view
    does not, so a run of another workflow that happens to share the name
    and run name can never pass as a full CI run.
    """
    record = gh_json(
        f"gh api of run {run_id}",
        ["gh", "api", f"repos/{repo}/actions/runs/{run_id}"],
    )
    return {
        "databaseId": record["id"],
        "headSha": record["head_sha"],
        "status": record["status"],
        # gh run list reports a pending run's conclusion as "", REST as null.
        "conclusion": record["conclusion"] or "",
        "displayTitle": record["display_title"],
        "event": record["event"],
        "path": record["path"],
        # Informational only (a rerun's attempt number), so never required.
        "attempt": record.get("run_attempt", 1),
    }


def job_product(name):
    """The product whose own job this is (CI_JOBS), or None if shared or unknown."""
    return CI_JOBS.get(name.split(" (", 1)[0])


def gates_of_unrun_products(jobs, failed):
    """Whether each failed job is a gate whose product's other jobs all skipped.

    A product=stewardship dispatch off main skips every Sync job, and the
    sync gate then fails (#2814): Sync did not run, which says nothing
    about whether Sync is broken, so the warning must not suggest it is.
    """
    for name in failed:
        owner = job_product(name)
        others = [
            job
            for job in jobs
            if job_product(job["name"]) == owner and job["name"] != name
        ]
        if not others or any(job.get("conclusion") != "skipped" for job in others):
            return False
    return True


def product_conclusion(repo, run, product=DEFAULT_PRODUCT):
    """The run's conclusion as far as product's own and shared jobs go.

    A completed run that failed counts as a success for product when every
    job that did not pass (any conclusion but success, skipped or neutral)
    is another product's own, and every one of product's REQUIRED_JOBS ran
    and passed (#2208): a red sync-tests must not cost Stewardship its
    evidence, but a run whose Stewardship jobs never ran is no Stewardship
    evidence. Only a plain failure is forgiven, as ci-watch.sh forgives it:
    a cancelled or timed-out run may have marked jobs that never started as
    skipped, so it never counts.

    A successful run counts for Sync only if Sync's REQUIRED_JOBS passed in
    it (a full run from before Sync's jobs, sync-tests, sync-browser,
    sync-image, sync-process and sync, existed is no Sync evidence). A
    Stewardship success is never read, so every recorded Stewardship
    decision stands as it was. A run whose jobs cannot all be read is never
    forgiven, nor verified ("incomplete").
    """
    conclusion = run["conclusion"]
    # Stewardship's recorded decisions predate job checks, so only Sync's
    # successes are verified.
    verify_success = conclusion == "success" and product == "sync"
    if product == ALL or run["status"] != "completed":
        return conclusion
    if conclusion != "failure" and not verify_success:
        return conclusion
    record = gh_json(
        f"gh api of run {run['databaseId']}'s jobs",
        [
            "gh",
            "api",
            f"repos/{repo}/actions/runs/{run['databaseId']}/jobs?filter=latest&per_page=100",
        ],
    )
    jobs = record.get("jobs", [])
    if record.get("total_count") != len(jobs):
        log(f"run {run['databaseId']} has more jobs than one page; not judged")
        return "incomplete" if verify_success else conclusion
    passed = {job["name"] for job in jobs if job.get("conclusion") == "success"}
    missing = [name for name in REQUIRED_JOBS[product] if name not in passed]
    if verify_success:
        if missing:
            log(f"run {run['databaseId']} lacks passing {product} jobs: {missing}")
            return "incomplete"
        return conclusion
    failed = [
        job["name"]
        for job in jobs
        if job.get("conclusion") not in ("success", "skipped", "neutral")
    ]
    foreign = failed and all(
        job_product(name) not in (None, product) for name in failed
    )
    if foreign and missing:
        # Explain why, as release.sh's watch may just have said only ignored
        # jobs failed.
        log(
            f"run {run['databaseId']} failed only in other products' jobs, but "
            f"{product}'s required jobs did not all pass: {', '.join(missing)}"
        )
    if foreign and not missing:
        # Never silent: another product is broken at this commit. In Actions
        # (release.yml, main-tree-evidence) the line is a warning annotation
        # on the run; elsewhere (release.sh, merge-train.sh) it is printed
        # for the operator.
        prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else ""
        if gates_of_unrun_products(jobs, failed):
            why = (
                "other products' jobs did not run, so only their gates "
                f"failed: {', '.join(failed)}"
            )
        else:
            why = f"only other products' jobs failed: {', '.join(failed)}"
        print(
            f"{prefix}WARNING: run {run['databaseId']} counts as passed for "
            f"{product}: every {product} and shared job passed; {why}",
            file=sys.stderr,
            flush=True,
        )
        return "success"
    return conclusion


def is_full_run(run, product=DEFAULT_PRODUCT):
    """Whether a run is a full CI dispatch of product (the listing filters workflow)."""
    return (
        run.get("displayTitle") in FULL_RUN_TITLES[product]
        and run.get("event") == "workflow_dispatch"
        and run.get("path", CI_WORKFLOW_PATH) == CI_WORKFLOW_PATH
    )


def listing_doubt(runs, named, chosen):
    """Why the listing disagrees with the direct read of a named run, or None.

    A listing can be a partial page or lag a run that just started, finished
    or was re-run under the same id (#730). release.yml decides from the
    listing alone, so release.sh may use a run only when the listing holds
    it, in the state the direct read reports, and it decides there.
    """
    listed = next((r for r in runs if r["databaseId"] == named["databaseId"]), None)
    if listed is None:
        return f"run {named['databaseId']} is missing from the listing"
    # gh run list reports a pending run's conclusion as "", REST as null.
    seen = (listed["status"], listed["conclusion"] or "")
    if seen != (named["status"], named["conclusion"]):
        return (
            f"the listing shows run {named['databaseId']} as {'/'.join(seen)}, "
            f"not {named['status']}/{named['conclusion']}"
        )
    if chosen is None or chosen[0]["databaseId"] != named["databaseId"]:
        decider = chosen[0]["databaseId"] if chosen else "none"
        return f"run {decider} decides instead of run {named['databaseId']}"
    return None


def choose(
    repo,
    limit,
    target,
    paths_between,
    run_id=None,
    pause=LIST_RETRY_SECONDS,
    product=DEFAULT_PRODUCT,
    prepare=lambda commits: None,
):
    """Return (chosen, runs) for select's command line, for product's evidence.

    The deciding run always comes from the listing alone, exactly as
    release.yml will choose it. With run_id, that run is also read directly
    (its state is current there) and the listing is re-read, a bounded
    number of times, while it disagrees (see listing_doubt): a partial or
    lagging page then gets time to catch up instead of refusing at once.
    When the last listing still disagrees, no run decides (None), so the
    caller refuses rather than tag on a stale success or on a run
    release.yml could not see. Each retry and the give-up log what, the
    limit and the elapsed time. prepare gets the commits a listing may ask
    paths_between about, before it does.
    """
    # Each comparison fetches from the remote; a re-read listing reuses them.
    compared = {}

    def paths_once(base, target):
        if base not in compared:
            compared[base] = paths_between(base, target)
        return compared[base]

    named = None
    if run_id is not None:
        named = view_run(repo, run_id)
        if not is_full_run(named, product):
            titles = " or ".join(repr(t) for t in sorted(FULL_RUN_TITLES[product]))
            log(
                f"run {run_id} is not a {titles} workflow_dispatch of "
                f"{CI_WORKFLOW_PATH}, so it cannot be {product} release evidence"
            )
            named = None
        elif (paths := paths_once(named["headSha"], target)) is not None and not all(
            ignorable(product, path) for path in paths
        ):
            # No listing can make it decide, so re-reading would only wait.
            log(
                f"run {run_id}'s tree differs from {target} beyond docs-safe "
                "paths and other products' own paths"
            )
            named = None
    start = time.monotonic()
    for attempt in range(1, LIST_ATTEMPTS + 1):
        runs = list_runs(repo, limit)
        prepare([run["headSha"] for run in runs if is_full_run(run, product)])
        chosen = select(runs, target, paths_once, product)
        doubt = named and listing_doubt(runs, named, chosen)
        if not doubt:
            break
        elapsed = time.monotonic() - start
        if attempt == LIST_ATTEMPTS:
            log(
                f"gave up re-reading the run listing: {doubt} "
                f"(limit {LIST_ATTEMPTS} listings, elapsed {elapsed:.0f} s); "
                "no run decides, so the caller refuses"
            )
            # Neither source can be trusted alone: the listing may hold a
            # stale success (a re-run in progress), and release.yml cannot
            # see what only the direct read shows.
            return None, runs
        log(
            f"re-reading the run listing: {doubt} "
            f"(listing {attempt} of {LIST_ATTEMPTS}, elapsed {elapsed:.0f} s)"
        )
        nap(pause * attempt)
    return chosen, runs


def list_runs(repo, limit):
    """The newest workflow_dispatch runs of ci.yml, newest first.

    Logs how many runs gh returned against how many were requested, so a
    partial page is visible in the log (#730).
    """
    command = [
        "gh",
        "run",
        "list",
        "--repo",
        repo,
        "--workflow",
        "ci.yml",
        "--event",
        "workflow_dispatch",
        "--limit",
        str(limit),
        "--json",
        "databaseId,headSha,status,conclusion,displayTitle,event,attempt",
    ]
    runs = gh_json("gh run list", command)
    log(f"gh run list returned {len(runs)} of {limit} requested runs")
    return runs


# Frozen schema files that need an earlier release to have shipped another
# one (#1834): LATER -> EARLIER. The digest retirement (0171) refuses a
# database that the report email conversion (0161 and `upgrade-reports`) has
# not converted, and the upgrade host script refuses it before stopping
# anything, so a release carrying both could never be deployed. release.sh
# asks `release-order` before it merges, and release.yml before it builds.
# Add a row only for that kind of cross-release dependency; ordinary
# migration order needs none.
SCHEMA_MIGRATIONS = "src/parishkit/stewardship/schema/migrations"
EARLIER_RELEASE_REQUIRED = {
    f"{SCHEMA_MIGRATIONS}/0171_retire_digests.sql": (
        f"{SCHEMA_MIGRATIONS}/0161_report_conversion.sql"
    ),
}


# The release tag naming rule (#2203).
release_tags = load_tool(
    "release_tags", Path(__file__).resolve().parents[1] / "release_tags.py"
)


def order_refusals(has_path, previous_tag, previous_has_path):
    """Why this tree must not be tagged yet, one line per broken table row.

    has_path(path) says whether the tree to tag holds a path, and
    previous_has_path(path) whether the previous release (previous_tag, or
    None when there is none) does.
    """
    refusals = []
    for later, earlier in EARLIER_RELEASE_REQUIRED.items():
        if has_path(later) and not (previous_tag and previous_has_path(earlier)):
            refusals.append(
                f"this tree has {later}, which needs an earlier release that "
                f"has {earlier}, but the previous release "
                f"({previous_tag or 'none'}) does not: release {earlier} on its "
                "own first, deploy it, and only then a tree that has both"
            )
    return refusals


def tree_has(checkout, commit, path):
    """Whether the commit's tree holds path (git cat-file -e)."""
    result = limited(
        f"git cat-file of {commit}:{path}",
        GIT_SECONDS,
        ["git", "-C", checkout, "cat-file", "-e", f"{commit}:{path}"],
    )
    return result.returncode == 0


def previous_release(checkout, remote, commit, releasing=None):
    """The highest release tag on the remote that is commit's ancestor.

    releasing, the tag of the release being made, is left out, and so are
    the tags of releases that were never published (UNPUBLISHED_TAGS).

    Release tags are stewardship-vX.Y.Z, or vX.Y.Z up to v1.23.0
    (release_tags.py); both count, ranked by version, so the old tags stay
    the history after the switch (#2203). The remote's tags decide (release.sh
    fetches main without tags). Annotated tags (to v1.48.0) and the
    lightweight ones Release Please makes (#3241) both count. Returns (tag,
    tagged commit), or (None, None).
    """
    patterns = [f"refs/tags/{glob}" for glob in release_tags.GLOBS]
    listing = limited(
        f"git ls-remote --tags {remote}",
        GIT_SECONDS,
        ["git", "-C", checkout, "ls-remote", "--tags", remote, *patterns],
    )
    if listing.returncode != 0:
        raise RuntimeError(f"cannot list the release tags on {remote}")
    # A lightweight tag's line names its commit. An annotated tag's names the
    # tag object, and the peeled line after it ("refs/tags/NAME^{}") its
    # commit, which replaces it here.
    commits = {}
    for line in listing.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/tags/"):
            commits[ref.removeprefix("refs/tags/").removesuffix("^{}")] = sha
    commits.pop(releasing, None)
    # Every tag, not one per version: the first ancestor wins, so a stray
    # non-ancestor tag cannot hide an ancestor tag of the same version.
    for tag in release_tags.upgrade_starts(commits):
        sha = commits[tag]
        ancestor = limited(
            f"git merge-base --is-ancestor {sha} {commit}",
            GIT_SECONDS,
            ["git", "-C", checkout, "merge-base", "--is-ancestor", sha, commit],
        )
        if ancestor.returncode == 0:
            return tag, sha
    return None, None


def release_order(checkout, remote, commit, releasing=None):
    """The order_refusals for releasing commit after the remote's last release."""
    tag, tagged = previous_release(checkout, remote, commit, releasing)
    log(
        f"release order: comparing with {tag or 'no earlier release'}; if that "
        "one was never published, stop and add it to UNPUBLISHED_TAGS in "
        "tools/release_tags.py first"
    )
    return order_refusals(
        lambda path: tree_has(checkout, commit, path),
        tag,
        lambda path: tree_has(checkout, tagged, path),
    )


def changed_products(product, paths):
    """The other products whose own paths (other_product_only) are among
    paths, and whose fast tests recheck runs. An OUTSIDE_PRODUCTS product's
    own workflow tests its changes (#3413), so it is never one; see
    outside_changed()."""
    return sorted(
        {
            classifier.product_of(path)
            for path in paths
            if other_product_only(product, path)
            and classifier.product_of(path) in PRODUCTS
        }
    )


def outside_changed(product, paths):
    """The OUTSIDE_PRODUCTS products whose own paths are among paths: they
    have no fast tests, but the re-check's ruff and import-boundary test
    read their files, so their change alone still runs RECHECK (#3413)."""
    return sorted(
        {
            classifier.product_of(path)
            for path in paths
            if other_product_only(product, path) and outside_product_only(path)
        }
    )


def isolated(platform=sys.platform, environ=os.environ):
    """Whether this process may run tests marked container_only (#2839).

    The same predicate as ContainerOnlyGate.isolated() in tests/conftest.py,
    which test_release_evidence.py checks: Linux, with CONTAINER_VARIABLE
    exactly "1". That conftest cannot be imported here (it needs pytest, and
    tests copy it alone into synthetic trees).
    """
    return platform == "linux" and environ.get(CONTAINER_VARIABLE) == "1"


def child_env(environ=None, platform=sys.platform):
    """The environment recheck's checks run in.

    CHILD_VARIABLES and LC_* from environ (default this process's), plus
    CONTAINER_VARIABLE where isolated() holds, so a re-check in CI keeps
    CI's container_only tests.
    """
    environ = os.environ if environ is None else environ
    env = {
        name: value
        for name, value in environ.items()
        if name in CHILD_VARIABLES or name.startswith("LC_")
    }
    if isolated(platform, environ):
        env[CONTAINER_VARIABLE] = "1"
    return env


def require_isolation(others, commit):
    """Refuse other products' fast tests where isolated() fails (#2839).

    FAST_TESTS run only isolated; anywhere else, such as a releaser's Mac,
    the re-check refuses before running anything.
    """
    unsafe = sorted(set(others) & FAST_TESTS.keys())
    if unsafe and not isolated():
        raise RuntimeError(
            f"the re-check of {commit} would run {', '.join(unsafe)}'s fast tests, "
            f"which run only on Linux with {CONTAINER_VARIABLE}=1 (a test "
            "container or CI), not here; release a commit whose own full CI run "
            "is the evidence, or dispatch a full run (jobs=all) that covers it"
        )


def recheck_commands(product, others, python):
    """The re-check's commands, as (what, argv, owner).

    RECHECK's come first, with owner None: their failure refuses the
    release. Each other product's FAST_TESTS follow, owned by it: their
    failure only warns (#2208), as a red Sync job never costs Stewardship
    its evidence.
    """
    missing = [other for other in others if other not in FAST_TESTS]
    if missing:
        raise RuntimeError(
            f"no fast tests are defined for {', '.join(missing)} (FAST_TESTS), so "
            "its changes cannot be re-checked; run a full CI run on the tagged tree"
        )
    commands = []
    for args in RECHECK:
        if args[0] == "pytest":
            args = (*args, f"--ds={PRODUCT_SETTINGS[product]}")
        commands.append((" ".join(args), [python, "-m", *args], None))
    for other in others:
        args = ("pytest", *FAST_TESTS[other], f"--ds={PRODUCT_SETTINGS[other]}")
        commands.append((" ".join(args), [python, "-m", *args], other))
    return commands


def ruff_lock(checkout):
    """The lock that pins the checked tree's ruff, relative to checkout.

    That is the one constraint file requirements.txt names (``-c PATH``,
    ``--constraint PATH``, or either with ``=PATH``), which CI's validate
    installs against. Every tree has named exactly one since the first
    commit, so anything else (no requirements.txt, no constraint, two, an
    empty path) is refused rather than guessed. A trailing `` # comment`` is
    not part of the path.
    """
    try:
        lines = (Path(checkout) / "requirements.txt").read_text().splitlines()
    except OSError as error:
        raise RuntimeError(f"cannot read requirements.txt: {error}") from error
    named = []
    for line in lines:
        option = re.match(r"(?:-c|--constraint)(?=\s|=|$)(.*)", line)
        if option:
            path = re.sub(r"(?:^|\s+)#.*", "", option.group(1)).strip()
            named.append(path.removeprefix("=").strip())
    if len(named) != 1 or not named[0] or re.search(r"\s", named[0]):
        raise RuntimeError(
            "requirements.txt must name exactly one constraint lock "
            f"(-c PATH), but names {named or 'none'}"
        )
    return named[0]


def require_pinned_ruff(checkout, commit, python, run):
    """Refuse unless python's ruff is the version the checked tree pins.

    CI's validate installs requirements.txt, constrained to the lock
    ruff_lock names (requirements/dev.txt since #2494), so another ruff
    could judge the same tree differently. The lock must pin ruff exactly
    once. Checked only when the re-check will run ruff; run is recheck's
    limited() wrapper.
    """
    lock = ruff_lock(checkout)
    try:
        text = (Path(checkout) / lock).read_text()
    except OSError:
        text = ""
    pins = re.findall(r"^ruff==([0-9][0-9.]*)", text, re.MULTILINE)
    pinned = pins[0] if len(pins) == 1 else None
    version = run("ruff --version", GIT_SECONDS, [python, "-m", "ruff", "--version"])
    installed = re.match(r"ruff ([0-9][0-9.]*)", version.stdout or "")
    installed = installed.group(1) if installed and not version.returncode else None
    if pinned is None or installed != pinned:
        problem = f"{len(pins)} pins" if pins else "no pin"
        raise RuntimeError(
            f"{python} has ruff {installed or '(none)'}, but {commit} pins "
            f"ruff=={pinned or f'({problem} in {lock})'}; "
            "reinstall requirements (pip install -r requirements.txt)"
        )


def fast_tests_warning(products):
    """The release's warning when other products' fast tests failed, or ""."""
    return "; ".join(
        f"{other.capitalize()}'s fast tests failed on this tag; its code in "
        f"parishkit.{other}, which this release does not ship, may be broken"
        for other in products
    )


def recheck(checkout, remote, evidence, commit, product, python):
    """Re-check the tagged tree for other products' changed paths (#2208).

    The evidence run passed on evidence's tree, which differs from commit's
    only in docs-safe paths and other products' own (select). Those paths
    cannot affect product's jobs, but nothing whole-tree ran on them, so
    when any differ this runs RECHECK (ruff, the import-boundary test) and
    each such product's FAST_TESTS in checkout, which must hold commit's
    tree and nothing else (a dirty tree is refused: the checks would test
    other content). The checks get child_env()'s environment, and another
    product's FAST_TESTS are refused where isolated() fails (#2839).
    Returns (what ran, the products whose fast tests failed), both empty
    when no other product's paths differ. Raises
    RuntimeError when a RECHECK check fails or any check cannot run; a
    failure of another product's fast tests only warns, because a red Sync
    job never costs Stewardship its evidence (#2208).

    It diffs the two commits itself rather than trusting a caller's count:
    the re-check stays correct on its own, at the cost of fetching the
    evidence commit again, which select has just shown the remote serves.
    """

    def run(what, limit, command, **options):
        """limited(), with a command that cannot start (a missing --python
        or --checkout) refused by name rather than as a traceback."""
        try:
            return limited(what, limit, command, **options)
        except OSError as error:
            raise RuntimeError(f"cannot run {what}: {error}") from None

    tree = run(
        "git rev-parse of the checkout's tree",
        GIT_SECONDS,
        ["git", "-C", checkout, "rev-parse", "HEAD^{tree}", f"{commit}^{{tree}}"],
    )
    trees = tree.stdout.split()
    if tree.returncode or len(trees) != 2 or trees[0] != trees[1]:
        raise RuntimeError(f"the checkout {checkout} does not hold {commit}'s tree")
    status = run(
        "git status of the checkout",
        GIT_SECONDS,
        ["git", "-C", checkout, "status", "--porcelain"],
    )
    if status.returncode or status.stdout.strip():
        raise RuntimeError(
            f"the checkout {checkout} has uncommitted or untracked files; "
            "re-check a clean worktree (git worktree add --detach)"
        )
    paths = differing_paths(checkout, remote, evidence, commit)
    if paths is None:
        raise RuntimeError(f"cannot compare {evidence} with {commit}")
    # Only docs-safe and other products' own paths may differ (as select
    # requires); anything else needs a full run at commit, not a re-check.
    unchecked = [path for path in paths if not ignorable(product, path)]
    if unchecked:
        raise RuntimeError(
            f"{evidence} is no {product} evidence for {commit}: "
            f"{', '.join(unchecked[:5])} differ"
        )
    others = changed_products(product, paths)
    changed = sorted({*others, *outside_changed(product, paths)})
    if not changed:
        log(f"no other product's paths differ between {evidence} and {commit}")
        return [], []
    # Before anything runs: a refusal leaves nothing half-checked.
    require_isolation(others, commit)
    require_pinned_ruff(checkout, commit, python, run)
    ran, failed = [], []
    for what, command, owner in recheck_commands(product, others, python):
        log(f"re-check of {commit} for {', '.join(changed)}'s paths: {what}")
        result = run(
            what, RECHECK_SECONDS, command, cwd=checkout, stream=True, env=child_env()
        )
        ran.append(what)
        if result.returncode and owner is None:
            raise RuntimeError(f"re-check failed on {commit}: {what}")
        if result.returncode:
            log(f"warning: {fast_tests_warning([owner])}")
            failed.append(owner)
    return ran, failed


def positive(text):
    """argparse type: a whole number of at least 1 (wait's bounds: a zero
    interval would poll gh in a tight loop)."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def main(argv=None):
    """Run one subcommand; the module docstring describes each."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    pick = sub.add_parser("select")
    poll = sub.add_parser("wait")
    for command in (pick, poll):
        command.add_argument("--repo", required=True)
        command.add_argument("--commit", required=True)
        command.add_argument(
            "--product", choices=(*PRODUCTS, ALL), default=DEFAULT_PRODUCT
        )
        command.add_argument("--checkout", default=".")
        command.add_argument("--remote", default="origin")
        command.add_argument("--limit", type=int, default=100)
    pick.add_argument("--run", type=int)
    pick.add_argument("--retry-seconds", type=int, default=LIST_RETRY_SECONDS)
    # wait takes no --run: a named run's lagging listing would read as "no
    # run yet" and end in the wrong refusal. release.yml's loop: a poll a
    # minute, up to about 85 minutes, and a new run gets five polls to show.
    poll.set_defaults(run=None, retry_seconds=LIST_RETRY_SECONDS)
    poll.add_argument("--interval", type=positive, default=60)
    poll.add_argument("--total-seconds", type=positive, default=85 * 60)
    poll.add_argument("--appear-polls", type=positive, default=5)
    docs = sub.add_parser("docs-tests")
    docs.add_argument("--evidence")
    docs.add_argument("--commit")
    docs.add_argument("--checkout", default=".")
    foreign = sub.add_parser("foreign-jobs")
    foreign.add_argument("--product", choices=PRODUCTS, default=DEFAULT_PRODUCT)
    again = sub.add_parser("recheck")
    again.add_argument("--evidence", required=True)
    again.add_argument("--commit", required=True)
    again.add_argument("--product", choices=PRODUCTS, default=DEFAULT_PRODUCT)
    again.add_argument("--checkout", default=".")
    again.add_argument("--remote", default="origin")
    again.add_argument("--python", default=sys.executable)
    order = sub.add_parser("release-order")
    prior = sub.add_parser("previous-release")
    for command in (order, prior):
        command.add_argument("--commit", required=True)
        command.add_argument("--releasing")
        command.add_argument("--checkout", default=".")
        command.add_argument("--remote", default="origin")
    cover = sub.add_parser("covers")
    cover.add_argument("--evidence", required=True)
    cover.add_argument("--commit", required=True)
    cover.add_argument("--product", choices=(*PRODUCTS, ALL), default=DEFAULT_PRODUCT)
    cover.add_argument("--checkout", default=".")
    args = parser.parse_args(argv)
    # An option given at all, even empty (release.yml with an unset
    # variable), asks for the decision, which refuses an empty commit: the
    # plain list is only for docs-tests with neither option.
    if args.command == "docs-tests" and (
        args.evidence is not None or args.commit is not None
    ):
        return docs_tests_for(args)
    if args.command == "docs-tests":
        print("\n".join(DOCS_TESTS))
        return 0
    if args.command == "foreign-jobs":
        print(
            "\n".join(
                job for job, p in CI_JOBS.items() if p not in (None, args.product)
            )
        )
        return 0
    if args.command == "recheck":
        # Prints, when anything ran, what ran and then the warning (empty
        # when every check passed); past a limit, "timed out: " and the
        # logged description.
        try:
            ran, failed = recheck(
                args.checkout,
                args.remote,
                args.evidence,
                args.commit,
                args.product,
                args.python,
            )
        except TimedOut as error:
            print(f"timed out: {error}")
            return TIMEOUT_STATUS
        except RuntimeError as error:
            log(str(error))
            return 1
        if ran:
            print("; ".join(ran))
            print(fast_tests_warning(failed))
        return 0
    if args.command == "release-order":
        try:
            refusals = release_order(
                args.checkout, args.remote, args.commit, args.releasing
            )
        except TimedOut:
            return TIMEOUT_STATUS
        except RuntimeError as error:
            log(str(error))
            return 1
        for refusal in refusals:
            log(refusal)
        return 1 if refusals else 0
    if args.command == "previous-release":
        try:
            tag, _ = previous_release(
                args.checkout, args.remote, args.commit, args.releasing
            )
        except TimedOut:
            return TIMEOUT_STATUS
        except RuntimeError as error:
            log(str(error))
            return 1
        if tag is None:
            log(f"no release before {args.commit} on {args.remote}")
            return 1
        # The record names it as the version this one upgrades from, so it
        # must be lower; refused here, before release.yml builds anything.
        # A releasing name that is no release tag ranks below every version.
        releasing = release_tags.tag_version(args.releasing or "") or ()
        if args.releasing and releasing <= release_tags.tag_version(tag):
            log(f"{args.releasing} is not a higher version than {tag}")
            return 1
        print(tag)
        return 0
    if args.command == "covers":
        try:
            count = covers(args.checkout, args.evidence, args.commit, args.product)
        except TimedOut:
            return TIMEOUT_STATUS
        except RuntimeError:
            return UNCOMPARED_STATUS
        except Exception as error:  # noqa: BLE001
            # Any other failure (a traceback) must not exit 1, which
            # merge-train reads as FOREIGN-CHANGE or TREE-DIFFERS.
            log(f"cannot compare: {error!r}")
            return UNCOMPARED_STATUS
        if count is None:
            return 1
        print(count)
        return 0
    if args.command == "wait":
        return wait(args)
    try:
        line, runs = selection(args)
    except TimedOut:
        return TIMEOUT_STATUS
    except RuntimeError as error:
        log(str(error))
        return 1
    log(f"scanned {len(runs)} dispatched CI runs for {args.product} at {args.commit}")
    if line is not None:
        print(*line, sep="\t")
    return 0


def docs_tests_for(args):
    """``docs-tests --evidence SHA --commit SHA``: docs_scope's answer.

    Prints three lines: the scope (docs_scope's "release" when only the
    release files differ, "whole" when other paths differ, "doubt" when
    something is off), the Markdown files to lint (space separated; empty
    unless "release": the others lint every tracked file) and the test
    files to run. The reason goes to stderr. Exits 2 unless both commits
    are named (an empty one included), 3 past a git limit, and 1 on any
    other failure; release.yml then runs the whole check with a warning.
    """
    if not (args.evidence and args.commit):
        log("docs-tests needs both --evidence and --commit, or neither")
        return 2
    try:
        scope, markdown, tests, reason = docs_scope(
            args.checkout, args.evidence, args.commit
        )
    except TimedOut:
        return TIMEOUT_STATUS
    except Exception as error:  # noqa: BLE001
        # Any failure (a traceback) is no answer: the caller runs the
        # whole check, and the log says why.
        log(f"cannot decide the documentation check: {error!r}")
        return 1
    log(f"documentation check: {scope}, because {reason}")
    print(scope)
    print(" ".join(markdown or ()))
    print(" ".join(tests))
    return 0


def selection(args):
    """select's deciding run for args, as (line, runs scanned).

    ``line`` is the tuple select prints (see the module docstring), or None
    when no full run qualifies. Raises TimedOut past a git or gh limit and
    RuntimeError when gh fails every attempt.
    """
    where = (args.checkout, args.remote)
    served = set()

    def prepare(commits):
        """Ask for the commits not yet known to be served, all at once."""
        served.update(fetch_together(*where, [c for c in commits if c not in served]))

    chosen, runs = choose(
        args.repo,
        args.limit,
        args.commit,
        lambda base, target: differing_paths(*where, base, target, served),
        args.run,
        args.retry_seconds,
        args.product,
        prepare,
    )
    if chosen is None:
        return None, runs
    run, paths = chosen
    # An unreadable run (no paths) keeps its listed conclusion.
    if paths is None:
        status, conclusion, count = "unreadable", run["conclusion"], 0
    else:
        status, count = run["status"], len(paths)
        conclusion = product_conclusion(args.repo, run, args.product)
    # A run that passed only after its failed jobs were re-run is still
    # evidence, but callers name the attempt so the rerun stays visible.
    attempt = run.get("attempt") or 1
    line = (
        run["databaseId"],
        status,
        conclusion or "-",
        run["headSha"],
        count,
        attempt,
    )
    return line, runs


def wait(args):
    """Poll select until its deciding run completes (the ``wait`` command).

    The loop release.yml runs in shell, for workflows that would otherwise
    copy it (Sync's release, #2209). Each poll is one select, its git and gh
    calls bounded as select's are. It prints select's line and exits 0 once
    that run has passed; exits 1, saying why, when the run failed, its
    commit cannot be fetched, or no qualifying run has appeared after
    ``--appear-polls`` polls; and exits 3 (TIMEOUT_STATUS) when a git or gh
    call passes its limit or ``--total-seconds`` runs out.

    ``--total-seconds`` holds to within about a second (a call's limit is the
    time left rounded up to whole seconds): DEADLINE caps every call and
    retry pause inside a poll by the time left, the last pause is cut to the
    time left, and a result that arrives after the deadline is not accepted,
    though it is logged. Past it, wait logs what it waited for, the limit and
    the time spent. A call stopped at the deadline may add its stop
    (stop_group(): at most GRACE_SECONDS plus REAP_SECONDS, usually far less
    where the end of the call can be seen during the grace).
    """
    global DEADLINE
    # time is looked up at each call, so tests can stand in for the clock.
    started = time.monotonic()
    DEADLINE = started + args.total_seconds
    polls = 0

    def timed_out(late=None):
        """Log the overall timeout, and any select line it discards, so a
        late failure is still named; the TIMEOUT_STATUS to exit with."""
        if late is not None:
            run, status, conclusion, head = late[:4]
            log(
                f"discarded a result that arrived after the deadline: full CI "
                f"run {run} on {head}: {status}, {conclusion}"
            )
        log(
            f"timed out waiting for full CI evidence for {args.product} at "
            f"{args.commit}: limit {args.total_seconds}s, elapsed "
            f"{time.monotonic() - started:.0f}s, {polls} polls"
        )
        return TIMEOUT_STATUS

    try:
        while True:
            polls += 1
            try:
                line, _ = selection(args)
            except TimedOut:
                if time.monotonic() >= DEADLINE:
                    return timed_out()
                return TIMEOUT_STATUS
            except RuntimeError as error:
                log(str(error))
                return 1
            if time.monotonic() >= DEADLINE:
                return timed_out(line)
            outcome = judge(args, line, polls)
            if outcome is not None:
                return outcome
            left = DEADLINE - time.monotonic()
            if left <= 0:
                return timed_out()
            time.sleep(min(args.interval, left))
            if time.monotonic() >= DEADLINE:
                return timed_out()
    finally:
        DEADLINE = None


def judge(args, line, polls):
    """wait's verdict on one poll's select line: an exit status, or None to
    keep waiting. Prints the line when the run passed."""
    if line is None:
        if polls < args.appear_polls:
            return None
        log(
            f"no full CI run for {args.product} exists on {args.commit} or on a "
            "commit whose tree differs from it only in docs-safe paths or "
            f"another product's own, after {polls} polls; dispatch one and re-run"
        )
        return 1
    run, status, conclusion, head = line[:4]
    if status == "unreadable":
        log(
            f"full CI run {run} is newer than any qualifying run, but its "
            f"commit {head} cannot be fetched"
        )
        return 1
    if status != "completed":
        log(f"full CI run {run} on {head}: {status}; waiting")
        return None
    if conclusion != "success":
        log(f"full CI run {run} on {head} did not pass ({conclusion})")
        return 1
    print(*line, sep="\t")
    return 0


if __name__ == "__main__":
    # A stopped release_evidence.py never leaves a command it started. Set
    # here, not in main(), so tests calling main() keep pytest's handlers.
    handle_signals()
    sys.exit(main())
