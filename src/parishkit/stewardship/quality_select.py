"""Select the database tests an "affected" CI dispatch must run (issue #858).

``quality_paths`` decides only whether the PostgreSQL group runs. When it
does, on an explicitly "affected" dispatch, this module narrows the group to
the tests that can observe the change:

* Every full coverage run records which ``src/`` files each database test
  executes (``--cov-context=test``) and publishes that map as the
  ``stewardship-test-map`` artifact (``build_map``, called by
  ``quality_ci.combine``).
* An "affected" dispatch fetches the newest map from a successful full run of
  main, a release train or a release tag (``find_map``), diffs the map's commit
  against the branch head, and selects the tests whose recorded files changed,
  every test file the diff touches, and every test the map does not know
  (``select``).
* A changed database test module also runs every database test module that
  imports it, directly or through other test modules (``importing_tests``).
  Imports by bare names, which pytest resolves from ``tests/`` (``from
  test_parishsoft_source import initialized``), count like ``tests.…`` ones
  (``quality_paths.pytest_path``, #2981).
* A changed top-level test module (``tests/test_*.py``) is skipped only when
  no database test can load it (``quality_paths.database_modules``); one
  they can load is judged as any other test module.
* A test that restores a prepared database snapshot (#2742) skips the setup
  code that built it, so coverage credits that code only to the test that
  built the snapshot. Each database run therefore records which tests built
  and restored each snapshot (``SNAPSHOT_USE``, attested by digest in the
  partition receipt), and ``build_map`` credits a file the builder's phase,
  or one of its earlier phases, executed to every test that used the
  snapshot.
* Coverage cannot see Django templates, so a measured database run also
  records which templates each test phase rendered (``TEMPLATE_USE``,
  attested like ``SNAPSHOT_USE``), and ``build_map`` adds them as the map's
  optional ``templates`` section (``template_map``, #2844). Only the
  shadow-measured template-aware decisions use it (``TemplateRules``); any
  doubt about it drops only that section.
* Tests marked ``sql_rules`` assert only that the database refuses something
  (a trigger, guard or grant). The marker mainly documents them and rarely
  skips anything: they run whenever the map or a changed file selects them,
  and only a marked test the map does not know, outside every changed file,
  is kept out unless the diff touches the grants registry or provisioning.

Every doubt runs the whole group: no usable map, an empty diff, any path that
always runs everything (schema, migrations, settings, CI tooling), the shared
database builders and conftests, templates and every other input coverage
cannot see, any Python file the map has no record of, and any mapped
Python change coverage cannot attribute to every test that depends on it
(``global_change``): code outside function bodies, which runs once at import,
a changed cached function, a changed ``ready()``, a changed function
the file's import-time code calls, or a changed method of a class that
code builds or otherwise runs (and a function such a method calls, #3023).
That import-time code includes other files' (#3031): a changed method of
a class, or a function a class's method calls, when another checkout
file's module-level code or class bodies (a function's default values,
what annotations run, such as ``G[int]``, and a simple value's calls,
such as a ``sorted`` key, included) can run the class (an instance built
there, a subclass, or a call of a function that builds one, followed
through aliases, re-exports and other modules' functions), in ``src`` or
the test tree (a test-tree module imported by any bare name pytest's
import path can give it too, ``from rule_helpers import make``). It also
includes an Enum's ``__init__``, ``__new__`` and
``_generate_next_value_``, a class with any decorator but
``dataclass``, a nested class an outer class body builds, a
function decorated with the file's own code, and every def sharing a
qualified name (a property getter and setter). Known limits: a changed function
counts across modules only through a class of its own file (owning it or
calling it), so a top-level function another file's import-time code
calls, directly or through that file's own class (``helper`` in A, a
class in B calling it, C building that class), gives no reason (left
out by design, ``_used_elsewhere``); a name used in a way the scan
cannot see (a computed ``getattr``, key or import, ``globals()``, a
class named only in a settings string, a relative ``import_module``, or
one whose module is stored other than under plain names, such as
``a, b = ...``); an imported decorator that calls what it decorates; and
an imported Enum base or metaclass whose local name does not end in
``Enum``, ``Flag`` or ``Choices`` (``from enum import EnumMeta as M``).
A literal name counts: ``getattr(module, "Name")`` (``builtins.getattr``
too), ``vars(module)["Name"]`` and ``module.__dict__["Name"]``, and a
literal ``importlib.import_module("a.b")`` under any name ``from
importlib import import_module as im`` gives it, assigned to one or
several plain names (annotated too) or read from straight away
(``import_module("a.b").Rule()``).
The deliberate breaks of #2844 found the gap that design left: coverage
credits what a cached function or import-time code runs to the first
test (or to none), whichever file calls it. So, with the checkout scan
(``once_change``), a changed function any checkout file's cached
function, ``AppConfig.ready()`` or import-time code reaches through
calls (``CheckoutScan.once_map``: the file's own functions and classes,
and other modules' through imports) runs the whole group too; within
one file, ``_function_change`` follows the file's own function bodies.
Full runs and release evidence never use a selection;
``quality_ci.combine`` refuses one.

A ready pull request runs the selector in shadow mode (#2844): it computes
the selection under the rules above ("strict") and under the refined rules
(``select``'s ``reach`` and ``mentions``: a changed test helper or
non-database test module selects only the database test files importing it,
and a changed
file outside ``src/``, such as an ops script or test data, only the database
test files that name it), reports what the refined
selection would run against the whole group (``shadow_report``), and applies
neither, so the shards still run every test. When a database test fails,
``misses`` names any failure outside the shadow selection: a would-be miss
to explain before pull requests apply a selection.

A shadow run also makes a second, "own-diff" decision (``CI_DATABASE_SHADOW_OWN``,
#2844 step 2) from the same map but only the pull request's own changes:
the test merge commit against its base-branch parent (``own_base``), the
same diff that decided the PostgreSQL group runs at all. The map-commit diff
above also counts everything merged to main since the map, so one
always-run or unmapped merge there forces the whole group on every later
pull request until a newer map exists. The own-diff decision ignores those
changes: they were tested by main's own full runs, but an interaction
between them and the pull request's change (a test that reaches a changed
file only through code main changed since the map) is invisible to it.
That gap is why it stays shadow-measured, with its own would-be misses,
and why full runs, which never select, still catch any such miss. Two more
gaps: a pull request stacked on another branch has that branch's head,
which no main or nightly run tested, as its base parent (so a base other
than ``main`` makes the own decision ``all``), and a main commit whose push
run has not finished, or failed, was not tested either.

Each shadow run also makes a template-aware decision from each diff
(``CI_DATABASE_SHADOW_TEMPLATE`` and ``CI_DATABASE_SHADOW_OWN_TEMPLATE``,
#2844 step 2): the refined rules plus ``TemplateRules``, which select the
tests the map's ``templates`` section says rendered a changed template
instead of running the whole group. They are reported, kept in the shadow
artifact and checked for would-be misses like the others, and nothing
applies them: neither ``--refine`` nor the strict rules use the template
rule.

Last, it makes a module-aware decision from the own diff
(``CI_DATABASE_SHADOW_OWN_MODULE``, #2844 proposal 4): the own-diff
template-aware rules plus ``ModuleRules``, which narrow a mapped file's
change outside function bodies when it only adds, removes or re-signs
undecorated top-level functions, or changes imports and simple constants
and tables. It selects the file's mapped tests plus those of every file
importing a changed name, and keeps every other module-level change
whole-group. It is reported and checked for would-be misses like the
others, and nothing applies it.

One own-diff decision does apply on pull requests (``carriers_only``, the
third shadow report's first step): a refined selection that selects no
database test at all, from an own diff that changes no Python or help
topic under ``src/`` and no template. Then only the carrier shard jobs
run, for the non-database baseline they hold, and the other jobs never
start (``database_skip_jobs``). Every path of such a diff is one the
group rules leave out of the PostgreSQL group (styles, scripts,
documentation, browser tests), a test-tree module no database test file
imports, or a file outside ``src/`` that no database test names (the
named-file scan), such as an ops script or a README. The refined rules
judge test-tree Python by import edges alone, and the named-file scan
reads only paths in the PostgreSQL group and no test-tree Python file, so
a helper a database test runs by path (a subprocess script, say), or a
file it reads that the group rules leave out, looks unreachable to them.
``carriers_only`` therefore refuses every changed path that the database
tests' modules or a test-tree helper name in code, test-tree helpers
outside the browser tree or that the database tests load, test modules
they load by a name or path the import graph does not record, deleted
test-tree Python and symlinks (``path_refusals``). A quoted or unprintable path keeps
every job too. Any doubt, error or other decision runs every job, and
pushes and dispatches never apply it: full runs and release evidence
still run every test.
"""

import argparse
import ast
import contextlib
import copy
import glob
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from . import quality_process
from .quality_paths import (
    ALWAYS_RUN,
    TOP_LEVEL_TESTS,
    _imported_names,
    bare_module_files,
    database_modules,
    merge_parent,
    needs,
    pytest_path,
)
from .quality_sharding import carriers, estimated_seconds, job_count, selected_count

MAP_ARTIFACT = "stewardship-test-map"
MAP_SCHEMA = 1
DATABASE_TESTS = "tests/stewardship/database/"
# The names of full runs that measure every Stewardship database test, and so
# carry a test map: every product's ("CI (jobs: all)") or Stewardship's alone
# (#2208). release_evidence.py's FULL_RUN_TITLES["stewardship"] is the same
# set (test_release_evidence.py pins them together).
FULL_RUN = "CI (jobs: all)"
FULL_RUNS = frozenset({FULL_RUN, "CI (stewardship: all)"})
# Only full runs of trees that reached (or are about to reach) main carry a
# map worth reusing; a topic branch's full run may hold unmerged changes. A
# release's full run is on its tag (release.yml), whose commit main holds.
MAP_BRANCHES = ("main", "train/*", "stewardship-v*")
# How many candidate runs' artifacts to try before giving up. Older runs may
# predate the map or have had their artifact expire.
MAP_ATTEMPTS = 3
# Each git or gh call has its own limit, and the whole selection shares one
# budget well inside the workflow step's 10-minute timeout, so the selector
# always logs its own kill (what, limit, elapsed) before GitHub kills it.
TOOL_TIMEOUT_SECONDS = 60
BUDGET_SECONDS = 6 * 60
# A shadow run (#2844) applies nothing, yet it runs in validate before every
# shard can start, so a stalled gh or git call may delay it only this long;
# a spent budget logs "shadow skipped" and reports the whole group.
SHADOW_BUDGET_SECONDS = 2 * 60
# The template-aware decisions' own cap on their pure-Python work (scans
# and judgements), both decisions together; their git calls are already
# under the budget above. Past it they report "template rule over budget"
# (with the limit and the time spent), and the decisions before them keep
# their outputs.
TEMPLATE_BUDGET_SECONDS = 60
# The module-aware decision's own cap on its pure-Python work (#2844
# proposal 4), like TEMPLATE_BUDGET_SECONDS: past it, it reports "module
# rule over budget", and every decision before it keeps its outputs.
MODULE_BUDGET_SECONDS = 60
# global_change's import-time class check (#3023) caps its pure-Python work
# at this, totalled over every file one diff judges. Past it, each further
# file runs the whole group with a reason naming the cap and the time spent.
# One scan of the tree for code run once per process takes about 21 s in the
# Linux image on a fast Mac, and more on a busy CI runner (#2844).
IMPORT_BUDGET_SECONDS = 120
# Each database run's record of prepared-snapshot use (#2742), beside its
# tests.json: one JSON object per line with the snapshot's ``key``, the
# coverage ``context`` (``<nodeid>|<phase>``) of the test phase that built or
# restored it, and ``built``. quality_ci.run_shard creates it empty and
# records its digest in the receipt afterwards;
# tests/stewardship/database/snapshots.py appends to it.
SNAPSHOT_USE = "snapshot-use.jsonl"
SNAPSHOT_FIELDS = frozenset({"key", "context", "built"})
# Each measured database run's record of the templates its tests rendered
# (#2844), beside SNAPSHOT_USE: a ``{"started": true}`` line when recording
# begins, then one ``{"context": ..., "template": ...}`` line the first time
# a test phase's coverage context renders a template (its repository path),
# or a single ``{"broken": reason}`` line when Django no longer reports
# renders. quality_ci.run_shard creates it empty, for measured runs only,
# and attests it in the receipt; tests/stewardship/database/template_use.py
# appends to it.
TEMPLATE_USE = "template-use.jsonl"
TEMPLATE_FIELDS = frozenset({"context", "template"})
# The map's optional templates section (no MAP_SCHEMA change: a map
# without it simply has no template data). Its own ``version`` lets a later
# reader reject an older section's shape deliberately; load_map drops a
# section of any other version.
TEMPLATE_VERSION = 1
TEMPLATE_KEYS = frozenset({"version", "known", "files", "unattributed", "edges"})
# Every template file, as a git pathspec (its ``*`` spans directories).
TEMPLATE_FILES = "src/*/templates/*"
# Templates a sane record shows some database test rendering: every Admin
# page extends this one (the classic admin-base.html went with #3076).
TEMPLATE_SANITY = (
    "src/parishkit/stewardship/accounts/templates/stewardship/admin-page.html",
)
# A literal {% extends %} or {% include %} name. Variable names are not
# static links (the render record has them).
TEMPLATE_LINK = re.compile(r"""\{%\s*(?:extends|include)\s+(["'])(.+?)\1""")
# Text Django never parses as tags, removed before looking for links: a
# one-line {# ... #} comment (Django's never spans lines), a
# {% comment %} block and a {% verbatim %} block (its tags are output as
# text; a named {% verbatim name %} ends only at {% endverbatim name %}).
TEMPLATE_UNPARSED = re.compile(
    r"\{#.*?#\}"
    r"|(?s:\{%\s*comment\b.*?%\}.*?\{%\s*endcomment\s*%\})"
    r"|(?s:\{%\s*verbatim\b\s*(\S*?)\s*%\}.*?\{%\s*endverbatim\s*\1\s*%\})"
)
# The template rule (#2844 step 2, shadow only) narrows only Stewardship's
# own .html templates: another namespace could shadow a third-party
# template, which no Stewardship file names.
TEMPLATE_NAMESPACE = "stewardship/"
# A {% cache %} tag outside template comments: its fragment is rendered
# once per cache lifetime, so later tests render neither it nor what it
# includes, and the render record cannot credit them.
TEMPLATE_CACHE_TAG = re.compile(r"\{%\s*cache\b")
# A template name inside a longer string, such as a Python constant. Each
# match also counts with its leading directories dropped, so a name inside
# a path still matches.
TEMPLATE_NAME = re.compile(r"[\w./-]+\.html")
# A "templates" path segment as source text shows it: inside quotes or
# beside a slash (reads_template_files' cheap first look).
TEMPLATES_SEGMENT = re.compile(r"""["'/]templates["'/]""")
# The workflow files (#3854). The database jobs run from CI_WORKFLOW alone;
# another one can reach them only when that one calls it (``uses:``) or a
# test reads it (``other_workflow``).
WORKFLOW_FILES = (".github/workflows/*.yml", ".github/workflows/*.yaml")
CI_WORKFLOW = ".github/workflows/ci.yml"
# Calls that read a file or list a directory. A test module that makes one
# and names a "templates" path segment may read template sources as text,
# which no render records (``reads_template_files``).
FILE_READS = frozenset(
    {"read_text", "read_bytes", "open", "glob", "rglob", "iterdir", "walk"}
    | {"listdir", "scandir"}
)
# The coverage phases of one test, in the order they run. A snapshot frozen
# in one phase holds the database state of that phase and every earlier one.
PHASES = ("setup", "run", "teardown")
# Functions whose body runs once per process and is then served from a
# cache, so coverage credits only the first test that called them.
CACHE_DECORATORS = frozenset({"cache", "lru_cache", "cached_property"})
# global_change's reason for a change outside function bodies: the only one
# the module rule (#2844 proposal 4, shadow only) looks at again.
OUTSIDE_BODIES = "changes code outside function bodies"
# The help topics and the package that reads them (#3854, ``TopicRules``).
HELP_PACKAGE = "src/parishkit/stewardship/help/"
HELP_TOPICS = (f"{HELP_PACKAGE}*.md",)
HELP_WORD = re.compile(r"\bhelp\b")
# The help package's function that takes the topics and says which of them a
# person sees. It is not cached, so coverage credits it to every test that
# runs it, and a caller that only hands it the topics needs no credit of its
# own (``TopicRules``).
TOPIC_FILTER = "visible"
# The calls a module-level assignment may make and still count as a simple
# constant or table for the module rule: each only builds a value from its
# arguments (containers, compiled patterns, lazy translations, durations).
# A call to the module's own plain data classes counts too
# (``_plain_data_classes``); any other call is module-level code.
PURE_CALLS = frozenset(
    {"frozenset", "set", "tuple", "list", "dict", "str", "int", "float", "bool"}
    | {"bytes", "range", "sorted", "compile", "Decimal", "timedelta", "Path"}
    | {"MappingProxyType", "_", "gettext_lazy", "gettext_noop", "pgettext_lazy"}
    | {"format", "fromkeys", "fromhex", "join", "items", "keys", "values"}
)

# Shared builders, fixtures and conftests feed many tests that coverage of
# src/ cannot attribute, so any change to them runs the whole group.
SHARED_TEST_CODE = (
    "tests/stewardship/database/*builders*.py",
    "tests/stewardship/database/*conftest.py",
)
DATABASE_TEST_FILES = ("tests/stewardship/database/*test_*.py",)
# Sync's own paths, which tools/ci/affected.py leaves out before
# quality_paths decides Stewardship's groups (OWNED["sync"] there;
# test_quality_select.py pins the two together). They cannot change a
# Stewardship database test, so selection skips them as the group decision
# does, rather than running the whole group for them. (Sync's documentation
# needs no database group anyway, as all documentation.)
SYNC_OWN = (
    "src/parishkit/sync/*",
    "tests/sync/*",
    "deploy/sync/*",
    "requirements/sync.txt",
    "requirements/sync-build.*",
)
# Test code: non-database test modules, factories and helpers, in the
# database tree or outside it (Sync's own tests are already left out by
# SYNC_OWN; database test files and the shared builders and conftests have
# their own rules first). Under the refined rules (#2844) a change here
# selects only the database test files importing it; the non-database
# baseline runs every one of its own tests regardless. A module a conftest
# or a shared builder imports still runs everything.
TEST_CODE = ("tests/*.py",)
# Where import_graph looks for imports between test modules, and where the
# refined rules look for tests that name a data file: every test tree a
# database test can reach, which is all of tests/ but Sync's own.
GRAPH_ROOTS = ("tests/stewardship", "tests/shared_ui", "tests/*.py")
# Inputs the refined rules never narrow, because they configure every test
# run (pytest options and markers, installed packages, coverage scope)
# rather than being read by a test.
RUN_CONFIGURATION = (
    "pyproject.toml",
    "setup.cfg",
    "pytest.ini",
    "tox.ini",
    ".python-version",
    "coverage*.toml",
    "requirements*",
)
# The log line tools/ci/pr_ready.py reads from decide's log, and the files
# a shadow run writes into its report directory (kept as the
# stewardship-database-shadow artifact).
SHADOW_LINE = "CI_DATABASE_SHADOW"
SHADOW_REPORT = "database-shadow.json"
SHADOW_SELECTION = "database-shadow-selection.json"
# The own-diff decision's line and selection (#2844 step 2); its report
# is the "own" entry of SHADOW_REPORT.
SHADOW_OWN_LINE = "CI_DATABASE_SHADOW_OWN"
SHADOW_OWN_SELECTION = "database-shadow-own-selection.json"
# The template-aware decisions' lines and selections (#2844 step 2): the
# refined rules plus the template rule, from the map-commit diff and from
# the own diff. They are only reported; nothing applies them.
SHADOW_TEMPLATE_LINE = "CI_DATABASE_SHADOW_TEMPLATE"
SHADOW_TEMPLATE_SELECTION = "database-shadow-template-selection.json"
SHADOW_OWN_TEMPLATE_LINE = "CI_DATABASE_SHADOW_OWN_TEMPLATE"
SHADOW_OWN_TEMPLATE_SELECTION = "database-shadow-own-template-selection.json"
# The module-aware decision's line and selection (#2844 proposal 4): the own
# diff under the refined rules, the template rule and the module rule. It
# is only reported; nothing applies it.
SHADOW_OWN_MODULE_LINE = "CI_DATABASE_SHADOW_OWN_MODULE"
SHADOW_OWN_MODULE_SELECTION = "database-shadow-own-module-selection.json"
# The one selection a pull request applies (#2844, the third shadow report's
# first step): an empty own-diff refined selection, when the own diff
# changes no Python under src/ and no template (``carriers_only``). Its log
# line, which tools/ci/pr_ready.py reads, says whether it applied, and the
# event it needs: a push or a dispatch (full runs, nightly and release
# evidence, "affected" dispatches) never applies it.
APPLY_LINE = "CI_DATABASE_APPLY"
APPLY_EVENT = "pull_request"
# The one switch for the applied selection (#2844, the Administrator's
# decision of 2026-12-12): with it on, a ready pull request runs its own
# diff's template-aware selection (``apply_decision``) in as few shard jobs
# as it needs. Off, pull requests are as before: every rule is only
# reported, apart from the empty selection ``carriers_only`` applies.
APPLY_PULL_REQUESTS = True
# A pull request carrying this label runs the whole group (#2844), read when
# its run starts.
ALL_DATABASE_LABEL = "ci: all-database"
# Head branches that always run the whole group: a release train's, a
# landing branch's and an integration branch's runs are merge evidence for
# several changes at once. The names in use: train/t49, pr/train-t167,
# pr/land-ui-batch7, pr/ui-b3-land and pr/stewardship-integration-<date>.
WHOLE_GROUP_BRANCHES = (
    "train/*",
    "pr/train-*",
    "pr/land-*",
    "pr/*-land",
    "pr/stewardship-integration-*",
)
# Own-diff paths that keep every shard job, even when the selection is
# empty: application code runs or reads them, and nothing attributes that
# to tests. Coverage cannot attribute Python run at import (a mapped file
# no test executes maps to no test); help topics (topics.load_topics reads
# them, and database tests check every one) and templates have no
# coverage at all (``_template_file`` covers templates).
APPLY_BLOCKERS = ("src/*.py", "src/parishkit/stewardship/help/*")
# The browser tests' tree, which only the browser job runs: no module the
# database tests load imports it or reads a path in it, so carriers_only
# lets a change there through, even a helper's, unless one names it
# (``path_refusals``).
BROWSER_TREE = "tests/stewardship/browser/"
# The test trees no database test loads: the browser tests', Sync's and
# Statements' (runs of their own) and the host tooling's, whose tests the
# non-database baseline runs whatever is selected. ``path_refusals`` counts
# one of their helpers only once something a database test may load or run
# names it (#3159 for the browser tree, #3854 for the rest).
# test_quality_paths.py keeps the host tooling out of the database tests'
# import closure.
APART_TREES = (
    BROWSER_TREE,
    "tests/sync/",
    "tests/statements/",
    "tests/hosttools/",
    "tests/stewardship/host/",
)
# The top conftest's lists of test files (#3854): which files run only in a
# container, and which shared tests Sync's run collects too. pytest's
# collection compares paths with them; nothing runs or reads a listed file
# for a database test, so an entry is no use of the file. A change to the
# lists is a change to the conftest, which runs every test.
# test_selection_path_check.py pins where the conftest uses them.
COLLECTION_LISTS = {
    "tests/conftest.py": frozenset({"FILES", "RESERVED", "SYNC_SHARED_TESTS"})
}
# How the selector lists a diff's paths (``diff_paths``): NUL-separated
# and never quoted. By default git prints a path holding a non-ASCII
# byte, a '"' or a backslash C-quoted inside double quotes
# ("src/.../caf\303\251.py"), which no pattern here matches, so it
# would escape APPLY_BLOCKERS and fall to the named-file scan (#2844
# review 1).
DIFF_PATHS = (
    "git",
    "-c",
    "core.quotePath=false",
    "diff",
    "--name-only",
    "--no-renames",
    "-z",
)
# Inputs that decide database grants and roles: a change here also runs the
# sql_rules tests. (Schema and migrations already run everything.)
SQL_RULE_INPUTS = ("src/*grants*.py", "src/*provisioning*.py")
# Calls that only store their view argument (``django.urls.path(route,
# view)``): a function passed there is not called at import, so the module
# rule's reader check (``module_summary``'s ``calls``) leaves it out.
STORING_CALLS = frozenset({"path", "re_path"})
# A star import (``from x import *``) rebinds every public name of ``x``,
# so the module rule follows its file whatever names its text spells.
STAR_IMPORT = re.compile(r"\bimport\s+\*")
# The end of a directory's name and its slash, right before a file's name
# (``_elsewhere``, #3854); not ``./`` or ``../``.
NAMED_DIRECTORY = re.compile(r"([\w.-]*\w[\w.-]*)/\Z")
# A word of a Python file's text, for CheckoutScan.users's index (#3031).
WORD = re.compile(r"\w+")


def _matches(path, patterns):
    """Match a repository-relative path; ``*`` also spans directories."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def run_tool(root, *command, timeout=TOOL_TIMEOUT_SECONDS):
    """Run one git or gh query, returning stdout lines or None on any failure.

    Failures are logged on stderr with their reason (a time-limit stop names
    the limit and the elapsed time); the caller then runs the whole group.
    """
    start = time.monotonic()
    label = " ".join(command)
    try:
        # TERM, a grace, then KILL to the tool's own group (#2671 I4).
        result = quality_process.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(
            f"quality_select: stopped '{label}' after "
            f"{time.monotonic() - start:.1f}s (limit {timeout}s)",
            file=sys.stderr,
        )
        return None
    except OSError as error:
        print(f"quality_select: cannot run '{label}' ({error})", file=sys.stderr)
        return None
    if result.returncode:
        print(
            f"quality_select: '{label}' exited {result.returncode}: "
            f"{result.stderr.strip()}",
            file=sys.stderr,
        )
        return None
    return result.stdout.splitlines()


def read_snapshot_use(partitions):
    """Read the ``SNAPSHOT_USE`` records of every partition directory.

    Every partition has the file (empty when it used no snapshot). A
    missing file or a malformed record raises ValueError, so no map is
    written and affected runs run the whole group.
    """
    records = []
    for directory in partitions:
        path = Path(directory) / SNAPSHOT_USE
        if not path.is_file():
            raise ValueError(f"{path} is missing")
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if not (
                isinstance(record, dict)
                and set(record) == SNAPSHOT_FIELDS
                and isinstance(record["key"], str)
                and isinstance(record["context"], str)
                and "|" in record["context"]
                and type(record["built"]) is bool
            ):
                raise ValueError(f"malformed snapshot use in {path}: {line}")
            records.append(record)
    return records


def _node(context):
    """The test node id of a coverage context: ``<nodeid>|<phase>``."""
    return context.rsplit("|", 1)[0]


def _through(context):
    """A build context widened to its phase and the test's earlier phases.

    A snapshot frozen in ``|run`` also holds what ``|setup`` wrote, and one
    frozen in ``|teardown`` holds both. An unknown phase stays as it is
    (``build_map`` then rejects it as having no coverage).
    """
    node, phase = context.rsplit("|", 1)
    if phase not in PHASES:
        return {context}
    return {f"{node}|{earlier}" for earlier in PHASES[: PHASES.index(phase) + 1]}


def snapshot_groups(records, index):
    """Return ``[(build contexts, builder nodes, use contexts)]``, one per key.

    The build contexts are widened by ``_through`` to every phase whose
    database state the snapshot holds. Every doubt raises ValueError (no
    map, so the whole group runs): a use by a test outside the universe, or
    a key some test restored that no recorded build produced. Keys from
    different partitions merge, because each build of a key runs the same
    setup code.
    """
    built, used = {}, {}
    for record in records:
        key, context = record["key"], record["context"]
        if _node(context) not in index:
            raise ValueError(f"snapshot {key} used by unknown test context {context}")
        used.setdefault(key, set()).add(context)
        if record["built"]:
            built.setdefault(key, set()).update(_through(context))
    if missing := sorted(set(used) - set(built)):
        raise ValueError(f"snapshot {missing[0]} was restored but never built")
    return [
        (built[key], {_node(context) for context in built[key]}, used[key])
        for key in sorted(used)
    ]


def credit_snapshots(contexts, groups):
    """Add every use of a snapshot whose build executed one of ``contexts``.

    The first hop matches by context: only the phase that built a snapshot,
    and the builder's earlier phases (``snapshot_groups``), pass a file on,
    so the body of a test that built in setup stays its own. Later hops
    match by test and repeat until nothing changes: once a test's use of a
    snapshot is credited, so is every snapshot that test built, in any
    phase. That follows a chain such as a restore in setup and a build on
    top of it in the test body. Crediting too much only selects more.
    """
    credited = set()
    while True:
        before = len(credited)
        nodes = {_node(context) for context in credited}
        for built, builders, used in groups:
            if contexts & built or nodes & builders:
                credited |= used
        if len(credited) == before:
            return set(contexts) | credited


def read_template_use(partitions):
    """Return every partition's ``TEMPLATE_USE`` renders as ``(context, path)``.

    Each partition's file must exist and show that recording started (a
    ``started`` line, so a session that never connected is not read as one
    that rendered nothing). A ``broken`` line (Django no longer reports
    renders) or any malformed line raises ValueError, which drops only the
    map's templates section.
    """
    renders = []
    for directory in partitions:
        path = Path(directory) / TEMPLATE_USE
        if not path.is_file():
            raise ValueError(f"{path} is missing")
        started = False
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record == {"started": True}:
                started = True
            elif isinstance(record, dict) and set(record) == {"broken"}:
                raise ValueError(f"template recording broke in {path}: {record}")
            elif (
                isinstance(record, dict)
                and set(record) == TEMPLATE_FIELDS
                and isinstance(record["context"], str)
                and "|" in record["context"]
                and isinstance(record["template"], str)
            ):
                renders.append((record["context"], record["template"]))
            else:
                raise ValueError(f"malformed template use in {path}: {line}")
        if not started:
            raise ValueError(f"{path} never started recording")
    return renders


def template_links(root, known, texts=None):
    """Map each known template to the known templates it names statically.

    The names are the literal ``{% extends %}`` and ``{% include %}``
    arguments, resolved to every known file with that template name (the
    path after ``templates/``); a name no known file has, such as a
    third-party template's, is left out, as is a tag inside a template
    comment or a ``{% verbatim %}`` block, which Django never runs
    (``TEMPLATE_UNPARSED``). Step 2's drift check compares
    these links with the checkout's own. ``texts``, when given, holds each
    known template's text with ``TEMPLATE_UNPARSED`` already removed, so
    nothing is read again.
    """
    by_name = {}
    for path in known:
        by_name.setdefault(path.partition("/templates/")[2], []).append(path)
    links = {}
    for path in known:
        text = (
            texts[path]
            if texts is not None
            else TEMPLATE_UNPARSED.sub(
                "", (root / path).read_text(encoding="utf-8", errors="replace")
            )
        )
        targets = {
            target
            for _, name in TEMPLATE_LINK.findall(text)
            for target in by_name.get(name, ())
        }
        if targets:
            links[path] = sorted(targets)
    return links


def template_map(root, index, groups, partitions, tool=None):
    """Build the map's optional ``templates`` section (#2844).

    ``known`` lists every tracked template file; ``files`` maps each
    rendered one to the database tests (by index) that rendered it, with
    snapshot users credited exactly as coverage contexts are
    (``credit_snapshots``); ``unattributed`` lists templates rendered with
    an empty or unknown context (outside every test phase), and ``edges``
    the static links (``template_links``). Any doubt raises: the git
    listing fails, a record is doubtful (``read_template_use``), a rendered
    template is not a tracked template file, or a ``TEMPLATE_SANITY``
    template was rendered by no test.
    """
    listed = (tool or run_tool)(root, "git", "ls-files", "--", TEMPLATE_FILES)
    if listed is None:
        raise ValueError("cannot list the template files")
    known = sorted(set(listed))
    rendered = {}
    for context, path in read_template_use(partitions):
        rendered.setdefault(path, set()).add(context)
    if unknown := sorted(set(rendered) - set(known)):
        raise ValueError(f"rendered {unknown[0]} is not a tracked template file")
    files, unattributed = {}, []
    for path, contexts in sorted(rendered.items()):
        attributed = {
            context
            for context in contexts
            if _node(context) in index and context.rpartition("|")[2] in PHASES
        }
        if attributed != contexts:
            unattributed.append(path)
        tests = {
            index[node]
            for context in credit_snapshots(attributed, groups)
            if (node := _node(context)) in index
        }
        if tests:
            files[path] = sorted(tests)
    if missing := [path for path in TEMPLATE_SANITY if path not in files]:
        raise ValueError(f"no database test rendered {missing[0]}")
    return {
        "version": TEMPLATE_VERSION,
        "known": known,
        "files": files,
        "unattributed": unattributed,
        "edges": template_links(root, known),
    }


def file_contexts(path):
    """The contexts that executed each file in one coverage data file.

    The same contexts as ``CoverageData.contexts_by_lineno`` gives for the
    file's lines (a negative line number is an entry or exit, not a line).
    That method returns every executed arc of every test, about 67 million
    rows in a full run, for Python to reduce; here SQLite reduces them, in a
    tenth of the time (#3334). The tables are coverage's documented schema;
    if a new coverage version changes them, this raises, and the tests that
    read a real data file fail.
    """
    result = {}
    with contextlib.closing(sqlite3.connect(path)) as database:
        files = dict(database.execute("SELECT id, path FROM file"))
        contexts = dict(database.execute("SELECT id, context FROM context"))
        for file_id, context_id in database.execute(
            "SELECT DISTINCT file_id, context_id FROM arc WHERE fromno > 0 OR tono > 0"
        ):
            result.setdefault(files[file_id], set()).add(contexts[context_id])
    return result


def build_map(executed, root, universe, count, partitions, *, templates=False):
    """Map each measured ``src/`` file to the database tests that execute it.

    ``executed`` maps each measured file's path to the contexts that ran it
    (``file_contexts``), recorded with ``--cov-context=test``:
    ``<nodeid>|setup``, ``|run`` or ``|teardown``. Contexts of the
    non-database baseline, and the empty context of import-time code, are not
    database tests and are dropped. Tests are stored once, by index, to keep
    the artifact small.

    The snapshot use recorded in the ``partitions`` directories
    (``read_snapshot_use``) credits a snapshot builder's files to the tests
    that restored it (``credit_snapshots``). ``partitions`` is required:
    every partition has a record, so an empty list would silently credit
    no snapshot. A recorded build context with no coverage at all means the
    record and the coverage disagree (a renamed phase, say), so it raises
    ValueError rather than write a map that would credit nothing.

    ``templates`` (every partition's ``TEMPLATE_USE`` is attested) adds the
    optional ``templates`` section (``template_map``). Any doubt about it,
    or any error building it, leaves out only that section, logged: the
    coverage map stands, and template changes keep running the whole group.
    """
    index = {node: number for number, node in enumerate(universe)}
    records = read_snapshot_use(partitions)
    groups = snapshot_groups(records, index)
    files, measured = {}, set()
    for filename, contexts in sorted(executed.items()):
        measured |= contexts
        tests = {
            index[node]
            for context in credit_snapshots(contexts, groups)
            if (node := _node(context)) in index
        }
        if tests:
            path = Path(filename).resolve().relative_to(root).as_posix()
            files[path] = sorted(tests)
    # Check the recorded build contexts only: the earlier phases that
    # snapshot_groups adds may rightly have run no measured code.
    recorded = {record["context"] for record in records if record["built"]}
    unmeasured = sorted(recorded - measured)
    if unmeasured:
        raise ValueError(f"snapshot build context {unmeasured[0]} has no coverage")
    document = {"schema": MAP_SCHEMA, "count": count, "tests": universe, "files": files}
    if templates:
        try:
            document["templates"] = template_map(root, index, groups, partitions)
        except Exception as error:  # noqa: BLE001 - the optional section only
            print(
                f"quality_select: template map left out ({type(error).__name__}: "
                f"{error}); template changes keep running the whole group",
                file=sys.stderr,
            )
    return document


def _indexes(numbers, size):
    """Whether ``numbers`` is a list of test indexes below ``size``."""
    return isinstance(numbers, list) and all(
        type(n) is int and 0 <= n < size for n in numbers
    )


def _paths(paths):
    """Whether ``paths`` is a list of path strings."""
    return isinstance(paths, list) and all(isinstance(path, str) for path in paths)


def usable_templates(section, size):
    """Whether a map's ``templates`` section is well formed (``template_map``).

    Its ``version`` must be ``TEMPLATE_VERSION``, every path it names a
    known template, and every test index below ``size``, the map's test
    count.
    """
    if not (isinstance(section, dict) and set(section) == TEMPLATE_KEYS):
        return False
    # type() rather than isinstance(): JSON true would equal 1.
    version = section["version"]
    if not (type(version) is int and version == TEMPLATE_VERSION):
        return False
    known, files = section["known"], section["files"]
    unattributed, edges = section["unattributed"], section["edges"]
    if not (_paths(known) and _paths(unattributed)):
        return False
    names = set(known)
    return (
        set(unattributed) <= names
        and isinstance(files, dict)
        and set(files) <= names
        and all(_indexes(numbers, size) for numbers in files.values())
        and isinstance(edges, dict)
        and set(edges) <= names
        and all(_paths(targets) and set(targets) <= names for targets in edges.values())
    )


def load_map(path, count):
    """Return a usable map from ``path``, or None (whole group) with a reason.

    The map names tests and files, never partitions, so one from a run of
    another partition count than this run's ``count`` serves as well (#3365):
    a narrowed run already deals the tests to other partitions than the map's
    run did. It is only said in the log. Until then such a map was refused,
    which ran the whole group until a full run had the new count; code from
    before still does that.
    A malformed optional ``templates`` section is dropped, with a reason,
    leaving the rest of the map usable; a map without one has no template
    data.
    """
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        tests, files = document["tests"], document["files"]
        valid = (
            document["schema"] == MAP_SCHEMA
            and type(document["count"]) is int
            and document["count"] > 0
            and isinstance(tests, list)
            and all(isinstance(node, str) for node in tests)
            and isinstance(files, dict)
            and all(_indexes(numbers, len(tests)) for numbers in files.values())
        )
    except (OSError, ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        print(f"quality_select: unusable test map {path}", file=sys.stderr)
        return None
    if document["count"] != count:
        print(
            f"quality_select: the test map {path} comes from a run of "
            f"{document['count']} partitions, not {count}; it serves as well",
            file=sys.stderr,
        )
    if "templates" in document and not usable_templates(
        document["templates"], len(tests)
    ):
        print(
            f"quality_select: left out the unusable template map in {path}",
            file=sys.stderr,
        )
        del document["templates"]
    return document


def _no_importers(path):
    """Default for ``select``: a test module nothing else imports."""
    return set()


def _no_global_change(path):
    """Default for ``select``: every mapped change is attributable."""
    return None


def _database_conftest(path):
    """Whether pytest loads a conftest for the database tests.

    That is one in the database tree or in a directory above it
    (``tests/conftest.py``, ``tests/stewardship/conftest.py``). Another
    conftest, such as the browser tests', reaches database tests only if one
    imports it, which the import graph shows.
    """
    if not path.endswith("conftest.py"):
        return False
    directory = path.rpartition("/")[0]
    return path.startswith(DATABASE_TESTS) or DATABASE_TESTS.startswith(f"{directory}/")


def _shared(path):
    """Whether test code feeds database tests that coverage cannot name."""
    return _database_conftest(path) or _matches(path, SHARED_TEST_CODE)


def _test_code(path):
    """Whether the refined rules may narrow a changed test-tree module.

    Test-tree Python but a database test file or shared test code, which
    ``select`` judges first.
    """
    return _matches(path, TEST_CODE) and not _shared(path)


def _refined(path, reach):
    """Return ``(database test files, None)`` or ``(None, reason)``.

    ``reach(path)`` lists every test-tree module importing ``path``, even
    transitively, or None when that cannot be traced. A conftest or a
    shared database builder among them feeds tests coverage cannot name, so
    it runs the whole group, as an untraceable module does (only a conftest
    that loads for database tests counts, ``_database_conftest``).
    """
    found = reach(path)
    if found is None:
        return None, f"cannot trace which test modules import {path}"
    if shared := _first_shared(found):
        return None, f"{path} is imported by shared test code {shared}"
    return {item for item in found if _matches(item, DATABASE_TEST_FILES)}, None


def _first_shared(importers):
    """The first shared test code (``_shared``) among ``importers``, or None."""
    return next((item for item in sorted(importers) if _shared(item)), None)


def _data_file(path):
    """Whether the refined rules may narrow a changed file tests may read.

    Any file outside ``src/`` but test-tree Python (which the import rule
    takes) and the run configuration: ops scripts and SQL, tools, test
    data, documentation a test reads. Everything under ``src/`` (templates,
    static files, schema) is read by application code, not named by tests,
    so it keeps running the whole group.
    """
    return not (
        path.startswith("src/")
        or (path.startswith("tests/") and path.endswith(".py"))
        or _matches(path, RUN_CONFIGURATION)
    )


def _named(path, reach, mentions):
    """Return ``(database test files, None)`` or ``(None, reason)``.

    ``mentions(path)`` lists the test-tree modules whose source names the
    file (``needles``), or None when the tree cannot be read. Each one that
    is a database test file is selected, with every database test file
    importing it; any other one selects its importers as a changed test
    module would (``_refined``), so a conftest or a shared builder that names
    the file runs the whole group. Every reason names ``path``: one about a
    test module naming it starts with ``path`` (see ``select``).
    """
    found = mentions(path)
    if found is None:
        return None, f"cannot scan which tests read {path}"
    selected = set()
    for item in sorted(found):
        if _shared(item):
            return None, f"{path} is named by shared test code {item}"
        dependents, reason = _refined(item, reach)
        if dependents is None:
            # _refined's reason names the test module naming the file, not
            # the changed file itself (#2844 replay, recommendation 4).
            return None, f"{path}: {reason}"
        selected |= dependents
        if _matches(item, DATABASE_TEST_FILES):
            selected.add(item)
    return selected, None


def other_workflow(path, workflow):
    """Whether ``path`` is a workflow file that ``workflow``, the text of
    ``CI_WORKFLOW``, does not name outside its comment lines.

    A name anywhere else counts, not only in ``uses:``: a step may read or
    start the file. ``CI_WORKFLOW`` itself never is one.
    """
    if not _matches(path, WORKFLOW_FILES) or path == CI_WORKFLOW:
        return False
    name = PurePosixPath(path).name
    lines = (line for line in workflow.splitlines() if name in line)
    return all(line.lstrip().startswith("#") for line in lines)


def needles(path):
    """The strings whose presence in a test's source may mean it reads ``path``.

    ``names_in_code`` looks for them in a source's imports and strings. The
    file's name; its directory's name, so a test that globs or builds
    the path from parts (``ROOT / "tools" / "stewardship-ops"``) still
    counts; and for Python, the module name, for a test that imports it by
    name. Matching too much only selects more.
    A workflow file goes by its file name or ``.github``.

    A template is named by its Django name (``stewardship/...``) or its
    file name; its directory's name (``stewardship``, ``components``) would
    match nearly every test. A help topic is named by its file name or by its
    directory within the package (``help/en``).
    """
    pure = PurePosixPath(path)
    if _matches(path, WORKFLOW_FILES):
        # "workflows" alone is a package of Stewardship's too.
        return {f"{pure.parent.parent.name}/{pure.parent.name}", ".github", pure.name}
    if _template_file(path):
        return {template_name(path), pure.name}
    if _matches(path, HELP_TOPICS):
        # Its directory's name alone ("en") is part of most words.
        return {f"{pure.parent.parent.name}/{pure.parent.name}", pure.name}
    found = {pure.name, pure.parent.name}
    if pure.suffix == ".py":
        found.add(pure.stem)
    return {needle for needle in found if needle and needle != "."}


def _template_file(path):
    """Whether a repository path is a template file (``TEMPLATE_FILES``)."""
    return _matches(path, (TEMPLATE_FILES,))


def template_name(path):
    """A template file's Django name: its path after ``templates/``."""
    return path.partition("/templates/")[2]


def python_references(text):
    """Return ``(names, patterns)`` by which Python source may name templates.

    ``names`` are the template names (``TEMPLATE_NAME``) inside its string
    constants, each also with its leading directories dropped; bare string
    statements (docstrings) are left out. ``patterns`` are its f-strings as
    globs, each replacement field a ``*``
    (``f"stewardship/report-copy/{key}.html"`` matches any
    ``report-copy/*.html``), kept only when their literal text holds
    ``TEMPLATE_NAMESPACE`` or ``.html``: ``f"{a}{b}"`` names nothing in
    particular. Raises SyntaxError or ValueError for unparsable source.
    """
    tree = ast.parse(text)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    names, patterns = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            literal = "".join(
                part.value
                for part in node.values
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
            )
            if TEMPLATE_NAMESPACE in literal or ".html" in literal:
                patterns.add(
                    "".join(
                        glob.escape(part.value)
                        if isinstance(part, ast.Constant)
                        else "*"
                        for part in node.values
                    )
                )
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            for match in TEMPLATE_NAME.findall(node.value):
                parts = match.strip("/").split("/")
                names.update("/".join(parts[n:]) for n in range(len(parts)))
    return names, patterns


def names_template(references, name):
    """Whether ``python_references`` output names the template ``name``."""
    names, patterns = references
    return name in names or any(fnmatchcase(name, pattern) for pattern in patterns)


def reads_template_files(text, helpers_only=False):
    """Whether test source may read template files as text (a guard).

    That is source naming a ``templates`` path segment in a string constant
    and calling a file read or a directory listing (``FILE_READS``). Such a
    test asserts on a template without rendering it, so the render record
    cannot credit it. ``helpers_only`` leaves out the calls inside test
    functions (``test*``): a module a database test only imports lends it
    helpers and constants, not its tests. Unparsable source counts as
    reading them.
    """
    # A cheap textual look first: nearly no module names the directory.
    if not (
        TEMPLATES_SEGMENT.search(text) and any(name in text for name in FILE_READS)
    ):
        return False
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return True
    named = any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "templates" in node.value.split("/")
        for node in ast.walk(tree)
    )
    pending, nodes = [tree], []
    while named and pending:
        node = pending.pop()
        if (
            helpers_only
            and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test")
        ):
            continue
        nodes.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return any(
        isinstance(node, ast.Call) and _decorator_name(node.func) in FILE_READS
        for node in nodes
    )


class TemplateBudget(Exception):
    """The template-aware decisions spent ``TEMPLATE_BUDGET_SECONDS``."""


class TemplateRules:
    """The template rule (#2844 step 2), shadow-measured only.

    ``select`` calls it, when given one, for each changed template file. It
    returns ``(test indexes, database test files, entry)``, where the entry
    describes the judgement for the shadow report, or ``(None, None,
    reason)`` to run the whole group. The rules, in order:

    1. The map has no ``templates`` section: whole group.
    2. Not an ``.html`` file in the ``TEMPLATE_NAMESPACE`` namespace: whole
       group. Neither may any checkout template use ``{% cache %}``, nor
       any test code a database test runs read template files as text
       (``guard``): the render record cannot see either.
    3. Rendered outside every test phase (``unattributed``): whole group.
    4. Known to the map and still present ("known"): the tests that rendered
       it, plus the database test files whose source names it (``_named``,
       so a conftest or shared builder naming it runs everything).
    5. Known and deleted ("deleted"): as 4, plus every file that still names
       it, as in 6.
    6. Not known ("new": added by the diff, or on main after the map): as 4,
       plus the tests of every ``src`` file naming it (``referrers``): a
       mapped Python file's tests (an unmapped one runs everything) and a
       template's own judgement, recursively. The whole group runs when
       nothing under ``src`` names it, or when its namers, followed up
       through new templates, never reach a Python file or a known
       template (``anchored``: new templates naming only each other),
       because it may be reached by a name the scan cannot see.

    ``drift`` (the own-diff decision only) returns a file's text at the
    map's commit, or None; it turns on the drift check (``drifted``) for
    known templates. The checkout's scans are kept in ``cache``, which
    several instances may share. Past ``deadline`` (a ``time.monotonic``
    value), each judgement raises ``TemplateBudget``.
    """

    def __init__(
        self,
        root,
        test_map,
        reach,
        mentions,
        sources,
        drift=None,
        cache=None,
        deadline=None,
    ):
        """Keep the map's template section, the scanners and a shared cache."""
        self.root = Path(root)
        self.section = test_map.get("templates")
        self.known = set(self.section["known"]) if self.section else set()
        self.files = test_map["files"]
        self.reach, self.mentions, self.sources = reach, mentions, sources
        self.drift = drift
        self.cache = {} if cache is None else cache
        self.deadline = deadline
        self.old = {}  # Map-commit references of a Python file, for drift.

    def __call__(self, path):
        """Judge one changed template path (rules 1-6)."""
        return self._judge(path, {path})

    def _judge(self, path, seen):
        """Judge ``path``; ``seen`` holds the templates already on this walk."""
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise TemplateBudget
        name = template_name(path)
        if self.section is None:
            return None, None, f"{path} has no coverage record (no template data)"
        if not (path.endswith(".html") and name.startswith(TEMPLATE_NAMESPACE)):
            return None, None, f"{path} is not a Stewardship .html template"
        if reason := self.guard():
            return None, None, f"{path}: {reason}"
        if path in self.section["unattributed"]:
            return None, None, f"{path} was rendered outside every test phase"
        tests, reason = _named(path, self.reach, self.mentions)
        if tests is None:
            return None, None, reason
        known = path in self.known
        present = (self.root / path).is_file()
        indexes = set(self.section["files"].get(path, ())) if known else set()
        rule = "new" if not known else "known" if present else "deleted"
        referrers, drift = set(), set()
        if rule != "known":
            referrers = self.referrers(name, path)
            if referrers is None:
                return None, None, f"cannot scan which files name {path}"
            if rule == "new" and not referrers:
                return None, None, f"{path} is new and no file under src/ names it"
            if rule == "new" and not self.anchored(path):
                return (
                    None,
                    None,
                    f"{path} is new and its namers reach no Python file "
                    "or known template",
                )
        elif self.drift is not None:
            drift = self.drifted(path)
            if drift is None:
                return None, None, f"cannot check {path} for drift since the map"
        for item in sorted((referrers | drift) - seen):
            if item.endswith(".py"):
                if item not in self.files:
                    return None, None, f"{path} is named by unmapped {item}"
                indexes.update(self.files[item])
                continue
            more, files, why = self._judge(item, seen | {item})
            if more is None:
                # The reason names the namer (``item``); lead with the
                # template this judgement is about, so the outermost one
                # is the changed path (``select``).
                return None, None, f"{path}: {why}"
            indexes |= more
            tests |= files
        entry = {
            "rule": rule,
            "tests": len(indexes),
            "files": sorted(tests),
            "referrers": sorted(referrers),
            "drift": sorted(drift),
        }
        return indexes, tests, entry

    def templates(self):
        """The checkout's template files (Sync's left out), path to text.

        The text has template comments and ``{% verbatim %}`` blocks removed
        (``TEMPLATE_UNPARSED``), as Django never parses them. None when the
        tree cannot be read.
        """
        if "templates" not in self.cache:
            found = {}
            try:
                for path in _python_files(self.root / "src", suffix=""):
                    relative = path.relative_to(self.root).as_posix()
                    if _template_file(relative) and not _matches(relative, SYNC_OWN):
                        found[relative] = TEMPLATE_UNPARSED.sub(
                            "", path.read_text(encoding="utf-8", errors="replace")
                        )
            except OSError:
                found = None
            self.cache["templates"] = found
        return self.cache["templates"]

    def python(self):
        """Each checkout ``src`` Python file that may name a template, to its
        ``python_references``; None when one cannot be read or parsed."""
        if "python" not in self.cache:
            found = {}
            try:
                for path in _python_files(self.root / "src"):
                    relative = path.relative_to(self.root).as_posix()
                    if _matches(relative, SYNC_OWN):
                        continue
                    text = path.read_text(encoding="utf-8")
                    # Only source holding either can name a template.
                    if ".html" in text or TEMPLATE_NAMESPACE in text:
                        found[relative] = python_references(text)
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                found = None
            self.cache["python"] = found
        return self.cache["python"]

    def guard(self):
        """Why the render record cannot be trusted for any template, or None.

        A checkout template using ``{% cache %}``, or test code a database
        test runs (a database test file, a module one imports, a conftest
        or a shared builder) that reads template files as text
        (``reads_template_files``). Checked once and cached.
        """
        if "guard" not in self.cache:
            self.cache["guard"] = self._guard()
        return self.cache["guard"]

    def _guard(self):
        """``guard``'s uncached check."""
        templates, sources = self.templates(), self.sources()
        if templates is None or sources is None:
            return "cannot scan the templates and test sources"
        for path, text in sorted(templates.items()):
            if TEMPLATE_CACHE_TAG.search(text):
                return f"{path} uses {{% cache %}}"
        for item, text in sorted(sources.items()):
            # The substring test skips parsing nearly every module.
            if "templates" not in text:
                continue
            # Only code a database test runs matters (the non-database
            # baseline runs its own tests whatever is selected): a database
            # test file or shared database test code in full, and only the
            # helpers of a module a database test imports.
            own = _shared(item) or _matches(item, DATABASE_TEST_FILES)
            if not reads_template_files(text, helpers_only=not own):
                continue
            dependents, _ = (set(), None) if own else _refined(item, self.reach)
            if own or dependents is None or dependents:
                return f"database test code {item} reads template files as text"
        return None

    def referrers(self, name, path):
        """Every checkout ``src`` file but ``path`` naming the template
        ``name``: a Python file (``names_template``) or a template whose
        parsed text holds the name. None when the tree cannot be scanned."""
        python, templates = self.python(), self.templates()
        if python is None or templates is None:
            return None
        found = {item for item, refs in python.items() if names_template(refs, name)}
        found |= {item for item, text in templates.items() if name in text}
        return found - {path}

    def anchored(self, path):
        """Whether the new template ``path``'s namers, followed up through
        new templates, reach a ``src`` Python file or a known template.

        ``_judge`` stops at templates already on its walk, so two new
        templates naming only each other would otherwise select nothing,
        though a view may render one by a name the scan cannot see. This
        walk keeps its own visited set, so it sees the whole cycle.
        """
        chain, pending = {path}, [path]
        while pending:
            item = pending.pop()
            for namer in self.referrers(template_name(item), item) or ():
                if namer.endswith(".py") or namer in self.known:
                    return True
                if namer not in chain:
                    chain.add(namer)
                    pending.append(namer)
        return False

    def includers(self):
        """The checkout's static links inverted: template to its namers."""
        if "includers" not in self.cache:
            templates = self.templates()
            inverted = {}
            if templates is not None:
                for item, targets in template_links(
                    self.root, sorted(templates), templates
                ).items():
                    for target in targets:
                        inverted.setdefault(target, set()).add(item)
            self.cache["includers"] = None if templates is None else inverted
        return self.cache["includers"]

    def drifted(self, path):
        """What main added after the map that renders the known ``path``.

        The own-diff decision's map comes from an older main commit, so a
        page main since made include ``path`` (or something including it),
        or a view main since made render one of them, is not in the map's
        record for ``path``. This walks ``path``'s namers upward through
        the checkout's static links and returns each namer whose link is
        missing from the map's ``edges``, plus each ``src`` Python file
        naming ``path`` or any template on that walk whose map-commit text
        (``drift``) did not. None when the tree cannot be scanned.
        """
        includers, python = self.includers(), self.python()
        if includers is None or python is None:
            return None
        edges = self.section["edges"]
        chain, pending, found = {path}, [path], set()
        while pending:
            target = pending.pop()
            for item in includers.get(target, ()):
                if target not in edges.get(item, ()):
                    found.add(item)
                if item not in chain:
                    chain.add(item)
                    pending.append(item)
        names = {template_name(item) for item in chain}
        for item, refs in python.items():
            named = {name for name in names if names_template(refs, name)}
            if named and named - self.old_names(item, named):
                found.add(item)
        return found

    def old_names(self, path, names):
        """Which of ``names`` the map-commit text of ``path`` named."""
        if path not in self.old:
            text = self.drift(path)
            try:
                self.old[path] = None if text is None else python_references(text)
            except (SyntaxError, ValueError):
                self.old[path] = None
        refs = self.old[path]
        return set() if refs is None else {n for n in names if names_template(refs, n)}


def select(
    paths,
    test_map,
    importers=_no_importers,
    global_change=_no_global_change,
    reach=None,
    mentions=None,
    workflow=None,
    database=None,
    templates=None,
    modules=None,
    topics=None,
):
    """Return ``(selection, reason)``; a None selection runs the whole group.

    The selection names the mapped tests to run, every database test the map
    knew (so new tests always run), the changed database test files plus
    every test module importing them (which run in full, ``sql_rules`` tests
    included) and whether unknown ``sql_rules`` tests run.

    ``importers(path)`` returns the database test modules importing a test
    module, or None when they cannot be traced. ``global_change(path)``
    returns why a mapped file's change cannot be attributed to individual
    tests, or None. Either doubt runs the whole group.

    ``reach`` and ``mentions`` turn on the refined rules (#2844,
    shadow-measured before any run applies them): a changed test helper or
    non-database test module selects the database test files importing it
    (``_refined``), and a changed file outside ``src/`` selects the database
    test files that name it (``_named``), instead of running the whole
    group. Without them, such a path has no coverage record.

    ``database`` is the test-tree files the database tests can load
    (``quality_paths.database_modules``); a changed top-level test module
    outside it is skipped, as the group decision skips it. None, when the
    closure is unknown, judges every changed top-level test module (#2981).

    ``workflow`` (#3854) is the text of ``CI_WORKFLOW``. With it, ``reach``
    and ``mentions``, a changed workflow file that one does not name
    (``other_workflow``) selects only the database test files naming it, as
    a data file does; without it, every workflow file runs the whole group.

    ``templates`` (a ``TemplateRules``, shadow-measured only) judges each
    changed template file; without it, a template has no coverage record.
    The selection then also has a ``templates`` entry: each judged path's
    entry and the ``only`` tests nothing but the template rule selected.

    ``modules`` (a ``ModuleRules``, shadow-measured only) judges each
    mapped file whose ``global_change`` is ``OUTSIDE_BODIES``, instead of
    running the whole group; the selection then has a ``modules`` entry
    shaped like ``templates``. Any other ``global_change`` reason still
    runs the whole group.

    ``topics`` (a ``TopicRules``, #3854) judges each changed help topic;
    without it, a topic has no coverage record. The selection then has a
    ``topics`` entry: each judged path's entry.

    A whole-group reason about one path names that changed path before any
    other file, such as the test module naming or importing it, the
    template naming it or the file using its names that forced the whole
    group (``changed: other reason``), so a shadow report or a replay can
    tell which change did (#2844 replay, recommendation 4). A template's
    namers add one prefix per level (``changed: namer: other reason``).
    Some reasons name the path later in their text (``cannot trace which
    test modules import changed``), but never after another file.
    """
    if not paths:
        return None, "the diff lists no paths"
    tests, files = test_map["tests"], test_map["files"]
    picked, changed, sql_rules = set(), set(), False
    # What the template and module rules selected, each kept apart for the
    # report.
    by_template, template_files, judged = set(), set(), {}
    by_module, module_files, module_judged = set(), set(), {}
    topics_judged = {}
    for path in paths:
        if _matches(path, SYNC_OWN):
            continue
        if workflow is not None and other_workflow(path, workflow):
            dependents, reason = _named(path, reach, mentions)
            if dependents is None:
                return None, reason
            changed |= dependents
            continue
        if _matches(path, ALWAYS_RUN):
            return None, f"{path} always runs every test"
        if "postgresql" not in needs(path, frozenset(), database):
            continue
        if _matches(path, SHARED_TEST_CODE):
            return None, f"{path} is shared database test code"
        if _matches(path, DATABASE_TEST_FILES):
            dependents = importers(path)
            if dependents is None:
                return None, f"cannot trace which test modules import {path}"
            # As _refined does for any other test module: a conftest or a
            # shared builder importing it feeds tests coverage cannot name
            # (#3159 reviews). An untraceable one (deleted) is left to
            # importers and the path check.
            users = reach(path) if reach is not None else None
            if users and (shared := _first_shared(users)):
                return None, f"{path} is imported by shared test code {shared}"
            changed |= {path, *dependents}
        elif reach is not None and _test_code(path):
            dependents, reason = _refined(path, reach)
            if dependents is None:
                return None, reason
            changed |= dependents
        elif reach is not None and mentions is not None and _data_file(path):
            dependents, reason = _named(path, reach, mentions)
            if dependents is None:
                return None, reason
            changed |= dependents
        elif path.endswith(".py") and path in files:
            reason = global_change(path)
            if reason and (modules is None or reason != OUTSIDE_BODIES):
                return None, f"{path} {reason}"
            if reason:
                numbers, dependents, entry = modules(path)
                if numbers is None:
                    return None, entry
                by_module |= numbers
                module_files |= dependents
                module_judged[path] = entry
                # A grants or provisioning file using a changed name.
                sql_rules = sql_rules or entry.get("sql_rules") is True
            else:
                picked.update(files[path])
            sql_rules = sql_rules or _matches(path, SQL_RULE_INPUTS)
        elif templates is not None and _template_file(path):
            numbers, dependents, entry = templates(path)
            if numbers is None:
                return None, entry
            by_template |= numbers
            template_files |= dependents
            judged[path] = entry
        elif topics is not None and _matches(path, HELP_TOPICS):
            numbers, dependents, entry = topics(path)
            if numbers is None:
                return None, entry
            picked |= numbers
            changed |= dependents
            topics_judged[path] = entry
        else:
            return None, f"{path} has no coverage record"
    selection = {
        "schema": MAP_SCHEMA,
        "tests": sorted(tests[number] for number in picked | by_template | by_module),
        "known": tests,
        "files": sorted(changed | template_files | module_files),
        "sql_rules": sql_rules,
    }
    reason = (
        f"{len(selection['tests']):,} mapped tests, "
        f"{len(selection['files']):,} changed or importing test files, "
        f"unmapped sql_rules tests {'included' if sql_rules else 'skipped'}"
    )
    if topics_judged:
        selection["topics"] = {"paths": topics_judged}
        reason += f", {len(topics_judged):,} help topics"
    if templates is None and modules is None:
        return selection, reason
    everything = set(known_selected(selection))

    def only(numbers, names):
        """The selected tests one rule alone added: everything less what
        the other rules' test ``numbers`` and test file ``names`` select."""
        without = known_selected(
            {"known": tests, "tests": [tests[n] for n in numbers], "files": names}
        )
        return sorted(everything - set(without))

    if templates is not None:
        alone = only(picked | by_module, changed | module_files)
        selection["templates"] = {"paths": judged, "only": alone}
        reason += f", {len(judged):,} templates selecting {len(alone):,} more tests"
    if modules is not None:
        alone = only(picked | by_template, changed | template_files)
        selection["modules"] = {"paths": module_judged, "only": alone}
        reason += (
            f", {len(module_judged):,} modules selecting {len(alone):,} more tests"
        )
    return selection, reason


def load_selection(path):
    """Read a selection file into sets for fast per-test lookups.

    ``templates`` holds the template paths a template-aware selection's
    template rule judged (#2844 step 2), and ``modules`` the paths a
    module-aware selection's module rule judged (proposal 4); each is empty
    for any other.
    """
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if document["schema"] != MAP_SCHEMA:
        raise ValueError("Unknown database test selection")
    return {
        "tests": frozenset(document["tests"]),
        "known": frozenset(document["known"]),
        "files": frozenset(document["files"]),
        "sql_rules": document["sql_rules"] is True,
        "templates": frozenset(document.get("templates", {}).get("paths", ())),
        "modules": frozenset(document.get("modules", {}).get("paths", ())),
    }


def chosen(nodeid, sql_rule, selection):
    """Whether one collected database test runs under a selection.

    A test in a changed (or importing) file, or one the map attributes a
    changed file to, always runs, ``sql_rules`` or not. A test the map knew
    but did not select is skipped. A test the map does not know runs, unless
    it is a ``sql_rules`` test and the grants inputs are unchanged.
    """
    if nodeid.split("::", 1)[0] in selection["files"] or nodeid in selection["tests"]:
        return True
    if nodeid in selection["known"]:
        return False
    return not sql_rule or selection["sql_rules"]


def import_graph(root):
    """Map each stewardship test-tree module to the modules importing it.

    The whole ``tests/stewardship`` tree is scanned, not only the database
    tests, so a chain through a shared helper such as
    ``tests/stewardship/campaign_factory.py`` is followed too, and so are
    the other ``GRAPH_ROOTS`` (the top-level test modules and conftest, and
    the shared UI test helpers), so a chain through them is not lost. Every
    name pytest's import path resolves counts: ``tests.…`` names, relative
    imports, and bare names such as ``from test_parishsoft_source import
    initialized`` or ``import shared_ui.toggletip``
    (``quality_paths.pytest_path``, #2981). Only direct imports are
    recorded; ``importing_tests`` follows them. Any unreadable or
    unparsable module returns None, which runs the whole group for a
    changed test module.
    """
    imported_by = {}
    entries = pytest_path(root)
    # The same helper modules are imported by hundreds of files, so each
    # name's files are looked up once (17,000 lookups were 3,000 names).
    files = {}
    try:
        for path in _graph_files(root):
            source = path.relative_to(root).as_posix()
            for name in _imported_names(path, root):
                if name not in files:
                    files[name] = bare_module_files(name, entries)
                for target in files[name]:
                    target = target.relative_to(root).as_posix()
                    if target != source:
                        imported_by.setdefault(target, set()).add(source)
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    return imported_by


def _graph_files(root):
    """List the Python files of every ``GRAPH_ROOTS`` entry that exists."""
    found = []
    for entry in GRAPH_ROOTS:
        if "*" in entry:
            found.extend(sorted(path for path in root.glob(entry) if path.is_file()))
        else:
            found.extend(_python_files(root / entry))
    return found


def _python_files(directory, suffix=".py"):
    """List a tree's Python files, never descending into node_modules.

    ``suffix`` picks other files instead (``""`` lists every file).
    """
    found = []
    for parent, directories, files in os.walk(directory):
        directories[:] = sorted(
            name for name in directories if name not in ("node_modules", "__pycache__")
        )
        found.extend(
            Path(parent, name) for name in sorted(files) if name.endswith(suffix)
        )
    return found


def importers_of(path, imported_by):
    """Return every scanned module importing ``path``, even transitively.

    None when the graph could not be built (``import_graph``).
    """
    if imported_by is None:
        return None
    seen, pending = set(), [path]
    while pending:
        for importer in imported_by.get(pending.pop(), ()):
            if importer not in seen:
                seen.add(importer)
                pending.append(importer)
    return seen


def importing_tests(path, imported_by):
    """Return the database test files importing ``path``, even transitively.

    The walk passes through helper modules, so a test that imports a helper
    that imports the changed module is included; only test files are
    returned, because only they hold tests to select.
    """
    seen = importers_of(path, imported_by)
    if seen is None:
        return None
    return {item for item in seen if _matches(item, DATABASE_TEST_FILES)}


def _decorator_name(node):
    """Return the last name of a decorator: ``functools.cache()`` -> cache."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


def _skeleton(tree):
    """Dump a module without function bodies or module/class docstrings.

    What remains runs once, at import or class creation: module and class
    statements, decorators, signatures and default values.
    """
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node.body = [ast.Pass()]
        if (
            isinstance(node, (ast.Module, ast.ClassDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            node.body = node.body[1:]
    return ast.dump(tree)


def _functions(node, prefix="", found=None):
    """Map each qualified name to ``(dumps, nodes)`` of every function with it.

    Several defs can share a qualified name: a property's getter and
    setter, defs in an ``if``/``else`` of a class body, a redefinition.
    Each counts, in source order, so a change to any of them changes the
    name's ``dumps`` (#3031).
    """
    found = {} if found is None else found
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = f"{prefix}{child.name}"
            if not isinstance(child, ast.ClassDef):
                dumps, nodes = found.setdefault(name, ([], []))
                dumps.append(ast.dump(child))
                nodes.append(child)
            _functions(child, f"{name}.", found)
        else:
            _functions(child, prefix, found)
    return found


def _names(nodes):
    """Every bare and attribute name the given nodes reference.

    A ``getattr(x, "name")`` (or ``builtins.getattr``) with a literal name
    reads ``x.name``, so the string counts as an attribute name too
    (#3031: ``getattr(rules, "Rule")()`` at import builds ``Rule``), and so
    does a literal key of ``vars(x)[...]`` or ``x.__dict__[...]``; a
    computed name is not seen.
    """
    found = set()
    for item in nodes:
        for node in ast.walk(item):
            if isinstance(node, ast.Name):
                found.add(node.id)
            elif isinstance(node, ast.Attribute):
                found.add(node.attr)
            elif (
                isinstance(node, ast.Call)
                and _decorator_name(node.func) == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                found.add(node.args[1].value)
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
                # ``vars(x)`` or ``x.__dict__``: its keys are x's names.
                and _decorator_name(node.value) in ("vars", "__dict__")
            ):
                found.add(node.slice.value)
    return found


def _is_main_guard(node):
    """Whether a statement is ``if __name__ == "__main__":``, never imported."""
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
    )


def _root_name(node):
    """The name a decorator expression starts from: ``a`` for ``a``,
    ``a.b.c`` or ``a.b(...)``, else None."""
    if isinstance(node, ast.Call):
        node = node.func
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _local_callables(body):
    """The names ``body`` binds to code of its own (#3031).

    That is each ``def`` or ``class`` outside function bodies (in an ``if``
    or ``try`` too), and each assignment target whose value names one of
    these (``run = make_runner()``), followed until none is left. A
    decorator spelled with one of them runs this file's code, which may
    call what it decorates.
    """
    local, assignments, pending = set(), [], list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            assignments.append(node)
        else:
            pending.extend(
                child
                for child in ast.iter_child_nodes(node)
                if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case))
            )
    grown = True
    while grown:
        grown = False
        for node in assignments:
            if node.value is None or not _names([node.value]) & local:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for item in ast.walk(target):
                    if isinstance(item, ast.Name) and item.id not in local:
                        local.add(item.id)
                        grown = True
    return local


# A property's own accessors: ``@x.setter`` is the built-in property's
# method, even though ``x`` names a def of the file.
PROPERTY_ACCESSORS = frozenset({"setter", "getter", "deleter"})


def _runs_its_function(decorator, local):
    """Whether a function decorator is the file's own code (``local``),
    which may call what it decorates (``@run_now``), other than a
    property's accessor (#3031)."""
    accessor = isinstance(decorator, ast.Attribute) and (
        decorator.attr in PROPERTY_ACCESSORS
    )
    return not accessor and _root_name(decorator) in local


def _runs_its_class(decorator, local):
    """Whether a class decorator may run the class's code (#3031).

    Any decorator but the standard ``dataclass`` (bare or called) may
    build the class or call its methods (``@register`` keeping an
    instance, Django's ``@admin.register(Model)``), so only ``dataclass``,
    when no code of the file's own has that name, is left out.
    """
    return _decorator_name(decorator) != "dataclass" or _root_name(decorator) in local


def _import_time_roots(body, local=None):
    """Names module or class code references while the module is imported.

    That is every statement outside function bodies, plus decorators,
    default values and what annotations run (``_annotation_roots``), all
    evaluated when a ``def`` runs, and class bases. A main guard never runs
    on import and is left out.

    A decorated definition's own name counts too when its decorator may
    run it (#3031): a function decorated with the file's own code
    (``_runs_its_function``, with ``local`` by default
    ``_local_callables(body)``: ``@run_now`` may call it) and a class with
    any decorator but ``dataclass`` (``_runs_its_class``).
    """
    local = _local_callables(body) if local is None else local
    roots = set()
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = node.args
            roots |= _names(
                [
                    *node.decorator_list,
                    *arguments.defaults,
                    *(item for item in arguments.kw_defaults if item is not None),
                ]
            )
            roots |= _annotation_roots(_annotations(node))
            if any(_runs_its_function(item, local) for item in node.decorator_list):
                roots.add(node.name)
        elif isinstance(node, ast.ClassDef):
            roots |= _names([*node.decorator_list, *node.bases, *node.keywords])
            if any(_runs_its_class(item, local) for item in node.decorator_list):
                roots.add(node.name)
            # A class body's own defs can decorate its methods.
            roots |= _import_time_roots(node.body, local | _local_callables(node.body))
        elif not _is_main_guard(node):
            roots |= _names([node])
    return roots


def import_time_functions(tree):
    """Names of this file's functions that can run while it is imported.

    Starting from what module and class code reference, calls between the
    file's own functions are followed (by name, so a shared name errs toward
    running). Changing one of these is credited by coverage to no test.
    """
    return _reached(_function_bodies(tree), _import_time_roots(tree.body))


def _function_bodies(tree):
    """Map each function name in a module to the names its bodies use."""
    bodies = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bodies.setdefault(node.name, set()).update(_names(node.body))
    return bodies


def _reached(bodies, roots):
    """The functions of ``bodies`` that ``roots`` name, followed through
    the names each reached function's body uses."""
    reached, pending = set(), list(roots)
    while pending:
        name = pending.pop()
        if name in bodies and name not in reached:
            reached.add(name)
            pending.extend(bodies[name])
    return reached


def _function_change(before, after):
    """Why a changed function cannot be credited to its tests, or None.

    ``global_change``'s per-function checks: a changed ``ready()``, a
    function that runs while the module is imported, or a cached one. It
    needs the parsed trees with their function bodies.
    """
    old_functions, new_functions = _functions(before), _functions(after)
    import_time = import_time_functions(before) | import_time_functions(after)
    once = _once_reached(before) | _once_reached(after)
    for name, (dumps, nodes) in new_functions.items():
        if old_functions.get(name, (None,))[0] == dumps:
            continue
        # Every def sharing the name shares its leaf name; any decorated
        # one counts (a cached getter beside a plain setter).
        leaf = nodes[0].name
        if leaf == "ready":
            return f"changes {name}(), which runs once per process"
        if leaf in import_time:
            return f"changes {name}, which runs when the module is imported"
        if any(
            _decorator_name(item) in CACHE_DECORATORS
            for node in nodes
            for item in node.decorator_list
        ):
            return f"changes cached {name}, which runs once per process"
        if leaf in once:
            return f"changes {name}, which {once[leaf]} calls once per process"
    return None


def _once_roots(tree):
    """This file's functions that run once per process, by leaf name, each
    to how a reason names it: a cached one (``CACHE_DECORATORS``) and the
    ``ready()`` method of a Django ``AppConfig`` subclass (break 07 of
    #2844's deliberate breaks). A ``ready`` elsewhere (a view, a test
    helper) is an ordinary function."""
    return dict(filter(None, map(_once_root, ast.walk(tree))))


def _once_root(node):
    """``(leaf name, label)`` when ``node`` is a ``_once_roots`` function or
    a class holding ``ready()`` (``AppConfig``), else None."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        _decorator_name(item) in CACHE_DECORATORS for item in node.decorator_list
    ):
        return node.name, f"cached {node.name}"
    if (
        isinstance(node, ast.ClassDef)
        and any(
            (_decorator_name(base) or "").endswith("AppConfig") for base in node.bases
        )
        and any(
            isinstance(item, ast.FunctionDef) and item.name == "ready"
            for item in node.body
        )
    ):
        return "ready", "ready()"
    return None


def _once_reached(tree):
    """The functions of this file a once-per-process function reaches, each
    to that function (``_once_roots``), the roots themselves left out.

    Coverage credits what such a function runs to the first test that
    called it in each process only, so a changed function it reaches,
    directly or through the file's other functions, cannot be attributed
    (#2844: ``system_health._image_migrations`` runs ``disk_migrations``,
    ``topics.load_topics`` runs ``read_topics``). Another file's cached
    functions are ``CheckoutScan.once_map``'s.
    """
    bodies, found = _function_bodies(tree), {}
    for name, label in sorted(_once_roots(tree).items()):
        for item in sorted(_reached(bodies, {name}) - {name}):
            found.setdefault(item, label)
    return found


def import_time_method(before, after, clock=None, elsewhere=None):
    """Why a changed function runs through a class at import, or None (#3023).

    ``_function_change`` follows only calls between the file's functions,
    so it misses a method of a class that module code builds or otherwise
    runs (``THROTTLE = Throttle()``, a ``@dataclass`` whose ``__post_init__``,
    perhaps a local base's, runs, ``format(Money(), "")``) and a function
    such a method calls. That code runs while the module is imported, so
    coverage credits it to no test. This reuses the module rule's
    ``module_summary``, whose ``reached`` follows classes too: reaching one
    reaches every method it has and its local bases' methods, through
    their names (``_import_bodies``). A changed, added or removed function
    whose top-level owner, or any class or function it is nested in,
    either version reaches returns a reason (``_changed_method``); a
    top-level function whose name a reached method shares counts as
    reached. So do an Enum's creation methods, a class with a decorator
    other than ``dataclass`` and a function decorated with the file's own
    code (#3031).

    ``elsewhere(names, deadline)``, when given, is the cross-module half
    (#3031, ``_used_elsewhere``): the first of the file's top-level
    ``names`` that another checkout file's import-time code can run
    (``CheckoutScan.run_at_import``), as ``(name, file, local name)``, or
    None. Past ``deadline`` it raises ``ModuleBudget``.

    ``clock`` (``{"seconds": ...}``) totals the time this check spends over
    one diff's files. Past ``IMPORT_BUDGET_SECONDS`` it returns a reason
    naming the cap and the time spent, as it does for any error, so a slow
    or broken check only ever runs more tests.
    """
    clock = {"seconds": 0.0} if clock is None else clock

    def spent(force=False):
        """The over-budget reason, once the cap has been passed."""
        if force or clock["seconds"] > IMPORT_BUDGET_SECONDS:
            return (
                "was not checked for code run at import: its "
                f"{IMPORT_BUDGET_SECONDS} s cap was spent after "
                f"{clock['seconds']:.1f} s"
            )
        return None

    if over := spent():
        return over
    began = time.monotonic()
    # The cross-module scan stops itself once the cap is spent.
    deadline = began + IMPORT_BUDGET_SECONDS - clock["seconds"]
    capped, reason = False, None
    try:
        first, second = module_summary(before), module_summary(after)
        name = _changed_method(before, after, first["reached"] | second["reached"])
        if name is not None:
            reason = f"changes {name}, which can run when the module is imported"
        elif elsewhere is not None:
            reason = _used_elsewhere(
                before, after, first, second, lambda names: elsewhere(names, deadline)
            )
    except ModuleBudget:
        capped = True
    except ScanError as error:
        # Its text names only files and a name, never source.
        return f"cannot be checked for code run at import: {error}"
    except Exception as error:
        # Only the type: the text could carry source.
        return f"cannot be checked for code run at import ({type(error).__name__})"
    finally:
        clock["seconds"] += time.monotonic() - began
    if over := spent(capped):
        return over
    return reason


def _used_elsewhere(before, after, first, second, run_at_import):
    """Why a changed function can run while another file builds or
    otherwise runs one of this file's classes at import, or None (#3031).

    ``first`` and ``second`` are the two versions' ``module_summary``.
    The classes are those owning a changed, added or removed function, or
    reading one's top-level owner (``_derived``: a class whose method calls
    a changed helper). They, and every top-level function, class or simple
    assignment of the file reading one (a factory building the class, a
    subclass, a table holding it), are the starts. ``run_at_import(starts)``
    returns the first start another file's import-time code can run
    (``CheckoutScan.run_at_import``): content_forms.py's class body
    building field_rules.py's ``RuleField``, parishsoft_source.py's
    module-level ``RetryPolicy(...)``, or a function another module calls
    at import that builds the class. The reason then names the changed
    function that start reaches.

    A changed function counts only through a class of its own file: one
    owning it, or one whose methods call it here. A changed top-level
    function no class of this file reads is left out, though another file
    may call it at import, directly or through a class there: with
    ``helper`` in A, a class in B whose method calls ``helper``, and C
    building B's class at import, a change to ``helper`` gives no reason.
    Replayed over 300 merged pull requests, following functions too ran
    the whole group for 82 of 243 otherwise narrow files, nearly all
    views a URL module wraps or functions a test decorator receives,
    which import never calls. Classes alone: 4 files.
    """
    old_functions, new_functions = _functions(before), _functions(after)
    changed = sorted(
        name
        for name in old_functions.keys() | new_functions.keys()
        if old_functions.get(name, (None,))[0] != new_functions.get(name, (None,))[0]
    )
    if not changed:
        return None
    values, bodies = (
        {
            name: first[kind].get(name, set()) | second[kind].get(name, set())
            for name in first[kind].keys() | second[kind].keys()
        }
        for kind in ("values", "bodies")
    )
    owners = {name.partition(".")[0] for name in changed}
    classes = {
        node.name
        for tree in (before, after)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
    }
    touched = _derived(owners, values, bodies) & classes
    if not touched:
        return None
    top = first["top"] | second["top"]
    starts = touched | (_derived(touched, values, bodies) & top)
    hit = run_at_import(starts)
    if hit is None:
        return None
    start, item, local = hit
    reached = _reached({**values, **bodies}, {start}) | {start}
    # The start reads an owner, so one changed function is always reached;
    # the first changed name is only a fallback.
    name = _changed_method(before, after, reached) or changed[0]
    return f"changes {name}, which {item} can run at import (as {local})"


def global_change(old, new, since="the map", clock=None, elsewhere=None, once=None):
    """Why a Python change cannot be credited to the tests coverage recorded.

    Coverage records code that runs once per process only under the first
    test that triggered it (or under no test at all, at import). So any
    change outside function bodies, to a cached function, to a ``ready()``
    method, to a function module or class code calls (directly or through
    the file's other functions, decorator factories included), or to a
    method of a class module code builds or otherwise runs, or a function
    such a method calls (``import_time_method``, which shares ``clock``
    across one diff's files), returns a reason, which runs the whole group.
    With ``elsewhere`` (``import_time_method``), so does a change to a
    method of a class that another file's import-time code can run, or to a
    function such a class's methods call (#3031). With ``once``
    (``once_change``), so does a changed function that another file's
    cached function, ``ready()`` or import-time code reaches (#2844).
    Only a change confined to ordinary function bodies returns None.
    ``since`` names where ``old`` came from, for the added-or-deleted
    reason.
    """
    if old is None or new is None:
        return f"was added or deleted since {since}"
    try:
        before, after = ast.parse(old), ast.parse(new)
    except (SyntaxError, ValueError):
        return "cannot be parsed"
    # Before _skeleton strips the bodies this needs.
    function = _function_change(before, after)
    if _skeleton(before) != _skeleton(after):
        return OUTSIDE_BODIES
    if function is None:
        # The class check can only add a reason where the others found
        # none. It runs after the skeleton check, which wins anyway, so it
        # spends the shared cap only where its verdict counts; _skeleton
        # stripped the bodies it needs, so it gets fresh trees.
        function = import_time_method(ast.parse(old), ast.parse(new), clock, elsewhere)
    if function is None and once is not None:
        # Fresh trees again: _skeleton emptied these.
        function = once_change(ast.parse(old), ast.parse(new), clock, once)
    return function


def once_change(before, after, clock, once):
    """Why a changed function runs once per process from another file, or
    None (#2844, the deliberate breaks' break 07).

    ``once(names, deadline)`` is ``CheckoutScan.run_once`` for the changed
    file: the first changed, added or removed function (qualified name)
    that a cached function, ``ready()`` or import-time code of any checkout
    file reaches (``CheckoutScan.once_map``), with what reaches it. Its
    time counts on ``clock`` against ``IMPORT_BUDGET_SECONDS`` as
    ``import_time_method``'s does, and a spent cap, a scan that cannot be
    made or any error runs the whole group with a reason.
    """
    clock = {"seconds": 0.0} if clock is None else clock
    old_functions, new_functions = _functions(before), _functions(after)
    changed = {
        name
        for name in old_functions.keys() | new_functions.keys()
        if old_functions.get(name, (None,))[0] != new_functions.get(name, (None,))[0]
    }
    if not changed:
        return None
    cap = (
        f"was not checked for code run once per process: its "
        f"{IMPORT_BUDGET_SECONDS} s cap was spent after "
    )
    if clock["seconds"] > IMPORT_BUDGET_SECONDS:
        return f"{cap}{clock['seconds']:.1f} s"
    why = "cannot be checked for code run once per process"
    began = time.monotonic()
    # Each failure becomes the reason, which runs the whole group.
    try:
        hit = once(changed, began + IMPORT_BUDGET_SECONDS - clock["seconds"])
    except ModuleBudget:
        hit = f"{cap}{clock['seconds'] + time.monotonic() - began:.1f} s"
    except ScanError as error:
        hit = f"{why}: {error}"
    except Exception as error:
        # Only the type: the text could carry source.
        hit = f"{why} ({type(error).__name__})"
    clock["seconds"] += time.monotonic() - began
    if hit is None or isinstance(hit, str):
        return hit
    name, origin = hit
    return f"changes {name}, which {origin} reaches once per process"


def _signature(node):
    """What a call of an undecorated function sees of it: its kind,
    arguments (with their defaults), return annotation and type
    parameters, without its body."""
    return (
        type(node).__name__,
        ast.dump(node.args),
        ast.dump(node.returns) if node.returns else "",
        [ast.dump(item) for item in getattr(node, "type_params", ())],
    )


def _plain_data_classes(body):
    """Top-level classes whose instances only hold their arguments.

    That is a ``@dataclass`` class with no bases, or an undecorated class
    whose only base is ``NamedTuple``, with no keywords (``metaclass=``) and
    no ``__init__``, ``__new__`` or ``__post_init__`` of its own, such as
    the ``MenuItem`` rows of the Admin navigation tables: building one at
    import runs no code of the module's own. Any other base, local or
    imported, can run code of its own when an instance is built (an
    inherited ``__post_init__``), so its class is left out.
    """
    found = set()
    for node in body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [_decorator_name(item) for item in node.bases]
        data = any(_decorator_name(item) == "dataclass" for item in node.decorator_list)
        plain = (data and not bases) or (
            bases == ["NamedTuple"] and not node.decorator_list
        )
        methods = {
            item.name
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        if (
            plain
            and not node.keywords
            and not methods & {"__init__", "__new__", "__post_init__"}
        ):
            found.add(node.name)
    return found


def _simple_value(node, constructors):
    """Whether a module-level value only builds a constant or a table.

    It may call only ``PURE_CALLS`` and, by bare name, the module's plain
    data classes (``constructors``); a lambda, an assignment expression or
    any other call is module-level code.
    """
    for item in ast.walk(node):
        if isinstance(item, (ast.Lambda, ast.NamedExpr, ast.Await, ast.Yield)):
            return False
        if isinstance(item, ast.YieldFrom):
            return False
        if isinstance(item, ast.Call):
            named = isinstance(item.func, ast.Name) and item.func.id in constructors
            if not named and _decorator_name(item.func) not in PURE_CALLS:
                return False
    return True


def _simple_targets(node, constructors):
    """The names a simple module-level assignment binds, or none.

    ``NAME = value`` (or ``A = B = value``) and ``NAME: type = value`` whose
    value is ``_simple_value``; unpacking, augmented assignment and any
    other statement bind none here.
    """
    if (
        isinstance(node, ast.Assign)
        and all(isinstance(target, ast.Name) for target in node.targets)
        and _simple_value(node.value, constructors)
    ):
        return [target.id for target in node.targets]
    if (
        isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.value is not None
        and _simple_value(node.value, constructors)
    ):
        return [node.target.id]
    return []


# Bases (or metaclasses) of a class whose members are built while the
# class is created: an Enum, a Flag or a Django Choices.
ENUM_BASE = re.compile(r"(Enum|Flag|Choices)(Meta|Type)?$")
# The methods Enum creation runs for each member (#3031).
CREATION_METHODS = frozenset({"__init__", "__new__", "_generate_next_value_"})


def _creation_methods(tree):
    """``(qualified names, names used)`` of the methods that run when an
    Enum-like class is created (#3031).

    Creating an Enum builds each member, which runs its class's
    ``__new__`` and ``__init__``, and ``auto()`` calls
    ``_generate_next_value_``, though no code names the class. A class is
    Enum-like when a base or keyword's last name ends in ``Enum``, ``Flag``
    or ``Choices`` (``StrEnum``, ``IntFlag``, ``TextChoices``, ``EnumMeta``)
    or names an Enum-like class of the file. An imported Enum base named
    otherwise is not seen. The names the methods use let what they call
    count as reached too.
    """
    classes = []

    def walk(node, prefix):
        """Collect each class with its qualified name, as ``_functions``
        names them."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if isinstance(child, ast.ClassDef):
                    classes.append((f"{prefix}{child.name}", child))
                walk(child, f"{prefix}{child.name}.")
            else:
                walk(child, prefix)

    walk(tree, "")
    enums, grown = set(), True
    while grown:
        grown = False
        for _, node in classes:
            parents = {
                _decorator_name(item)
                for item in [*node.bases, *(word.value for word in node.keywords)]
            }
            if node.name not in enums and any(
                name in enums or (name and ENUM_BASE.search(name)) for name in parents
            ):
                enums.add(node.name)
                grown = True
    names, uses = set(), set()
    for qualified, node in classes:
        if node.name not in enums:
            continue
        for item in node.body:
            if (
                isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name in CREATION_METHODS
            ):
                names.add(f"{qualified}.{item.name}")
                uses |= _names(item.body)
    return names, uses


def _import_bodies(tree):
    """``_function_bodies`` plus each class: the names its whole body uses
    (methods included) and its bases and keywords.

    So reaching a class (an instance built, ``format`` or ``str`` of one, a
    ``sorted`` key) reaches every method it has, and its local bases'
    methods through their names. The module rule uses it, and so does
    ``global_change`` through ``import_time_method`` (#3023); only
    ``global_change``'s per-function checks (``_function_change``) keep
    ``_function_bodies``.
    """
    bodies = _function_bodies(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            bodies.setdefault(node.name, set()).update(
                _names([*node.bases, *node.keywords, *node.body])
            )
    return bodies


def _value_roots(node):
    """The names a simple value's evaluation can run code of (#2844).

    Every name but one a list or tuple element, a dict value or the whole
    value only stores: ``{"a": handler}`` calls nothing, while a call's
    arguments (a ``sorted`` key, an instance whose ``__format__`` runs) and
    a dict key or set element (hashed) may run their code.
    """
    if isinstance(node, ast.Name):
        return set()
    if isinstance(node, (ast.List, ast.Tuple)):
        return set().union(*(_value_roots(item) for item in node.elts))
    if isinstance(node, ast.Dict):
        found = _names([key for key in node.keys if key is not None])
        for key, value in zip(node.keys, node.values, strict=True):
            found |= _names([value]) if key is None else _value_roots(value)
        return found
    return _names([node])


def _annotations(node):
    """A function's argument and return annotations."""
    arguments = node.args
    every = [
        *arguments.posonlyargs,
        *arguments.args,
        arguments.vararg,
        *arguments.kwonlyargs,
        arguments.kwarg,
    ]
    found = [item.annotation for item in every if item and item.annotation]
    return [*found, node.returns] if node.returns else found


def _annotation_roots(annotations):
    """The names annotations can run code of when evaluated (#3031).

    Without ``from __future__ import annotations``, Python 3.12 evaluates a
    ``def``'s annotations when it runs and a module-level ``X: G[int] = 1``'s
    at import. A subscript runs ``G.__class_getitem__`` and a call runs its
    callee, so their names count (``G`` of ``G[int]``, a call's every
    name); a bare or dotted name (``a: Rule``) is only read, and a
    subscript's arguments only passed to it. A file evaluating none (the
    ``__future__`` import, a string) only follows more.
    """
    found = set()
    for item in annotations:
        for node in ast.walk(item):
            if isinstance(node, ast.Subscript):
                found |= _names([node.value])
            elif isinstance(node, ast.Call):
                found |= _names([node])
    return found


def _passed(nodes, pure):
    """The names default values or a simple value hand to code at import
    (second review of #3031).

    That is every name in a call other than a ``pure`` builder's
    (``PURE_CALLS`` and the module's plain data classes), which runs no
    code of the file's, and in a pure builder's given a ``key``
    (``sorted([LIMIT], key=register)`` calls ``register(LIMIT)``). So
    ``def page(size=register(LIMIT))`` reads a changed ``LIMIT`` at import
    (``register`` may keep it in a registry), while ``def f(y=LIMIT)``,
    ``Y = LIMIT + 1`` and ``timedelta(seconds=LIMIT)`` only copy it.
    """
    found = set()
    for item in nodes:
        for node in ast.walk(item):
            if isinstance(node, ast.Call) and (
                _decorator_name(node.func) not in pure
                or any(keyword.arg == "key" for keyword in node.keywords)
            ):
                found |= _names([node])
    return found


def _stored_views(node):
    """A copy of a statement with each ``STORING_CALLS`` view argument (a
    bare or dotted name, never a call such as ``View.as_view()``) blanked,
    as Django only stores it at import. Without such a call, the statement
    itself."""
    if not any(
        isinstance(item, ast.Call) and _decorator_name(item.func) in STORING_CALLS
        for item in ast.walk(node)
    ):
        return node
    node = copy.deepcopy(node)
    for item in ast.walk(node):
        if isinstance(item, ast.Call) and _decorator_name(item.func) in STORING_CALLS:
            if len(item.args) > 1 and isinstance(
                item.args[1], (ast.Name, ast.Attribute)
            ):
                item.args[1] = ast.Constant(None)
            for keyword in item.keywords:
                if keyword.arg == "view" and isinstance(
                    keyword.value, (ast.Name, ast.Attribute)
                ):
                    keyword.value = ast.Constant(None)
    return node


def _join(base, name):
    """``base.name`` for an import's module spec (``.`` alone for a bare
    relative import's package, so ``from . import x`` is ``.x``)."""
    return f"{base}{name}" if not base or base.endswith(".") else f"{base}.{name}"


def module_summary(tree):
    """Split a module's top-level code for the module rule (#2844).

    Returns a dict:

    * ``bindings``: each name an import or a simple assignment
      (``_simple_targets``) binds, to that statement's dump; ``import a.b``
      binds ``a``, and several plain ``import a.…`` statements bind it once;
    * ``values``: each simple assignment's name, to the names its value
      reads;
    * ``defs``: each undecorated top-level function, to its ``_signature``;
    * ``others``: every other top-level statement (classes, decorated
      functions, calls, star imports, other assignments, ``if``, ``try``),
      in order; the module docstring is left out;
    * ``twice``: names bound by more than one of the binding statements;
    * ``modules``: what the top-level imports load, as ``("module", spec)``
      for a module surely imported and ``("maybe", spec)`` for a name taken
      from one, which may be a submodule; a relative spec keeps its dots;
    * ``bodies``: ``_import_bodies``;
    * ``reached``: the functions and classes import-time code can run:
      those the other statements (``_import_time_roots``), a default value,
      what an annotation runs (``_annotation_roots``: ``G[int]``) or a
      simple value's evaluation (``_value_roots``: a ``sorted`` key or an
      instance's ``__format__`` runs code without a direct call) name,
      followed through ``bodies`` and through the simple values reached
      (a table of functions that module code calls), plus the qualified
      names of an Enum's methods run while it is created
      (``_creation_methods``, #3031);
    * ``reads``: names import-time code reads, other than through a simple
      assignment: what the other statements reference (so their own
      bindings count too), what the ``reached`` bodies use, and what a
      default value or a simple value hands to code (``_passed``);
    * ``calls``: ``reads`` with every view argument of a ``STORING_CALLS``
      call (a URL pattern) left out, plus the names default values,
      annotations and simple values' evaluation can run (``reached``'s
      roots: ``def f(a=C())``, a ``sorted`` key), for the names only calling can
      change (the readers ``ModuleRules`` follows into other files, and
      ``CheckoutScan.run_at_import``'s classes);
    * ``top``: every name the module binds at top level.
    """
    body = tree.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    constructors = _plain_data_classes(body)
    pure = PURE_CALLS | constructors
    bindings, values, defs, others = {}, {}, {}, []
    twice, roots, modules, passed = set(), set(), set(), set()

    def bind(name, dump):
        """Record one binding, noting a name bound before."""
        if name in bindings or name in defs:
            twice.add(name)
        bindings[name] = dump

    for node in body:
        targets = _simple_targets(node, constructors)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not (
            node.decorator_list
        ):
            if node.name in bindings or node.name in defs:
                twice.add(node.name)
            defs[node.name] = _signature(node)
            # A default value runs at import: what it calls is reached, and
            # so is what an annotation runs (``G[int]``).
            arguments = node.args
            defaults = [*arguments.defaults, *(i for i in arguments.kw_defaults if i)]
            roots |= _names(defaults)
            roots |= _annotation_roots(_annotations(node))
            passed |= _passed(defaults, pure)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(("module", alias.name))
                if alias.asname:
                    bind(alias.asname, f"import:{alias.name}")
                    continue
                # ``import a.b`` binds ``a``; ``import a.b`` and ``import
                # a.c`` bind the same package object, so not twice.
                first = alias.name.partition(".")[0]
                plain = bindings.get(first, "")
                if plain.startswith("plain:"):
                    loaded = {*plain.removeprefix("plain:").split(","), alias.name}
                    bindings[first] = "plain:" + ",".join(sorted(loaded))
                else:
                    bind(first, f"plain:{alias.name}")
        elif isinstance(node, ast.ImportFrom) and all(
            alias.name != "*" for alias in node.names
        ):
            base = "." * node.level + (node.module or "")
            modules.add(("module", base))
            for alias in node.names:
                modules.add(("maybe", _join(base, alias.name)))
                bind(alias.asname or alias.name, f"from:{base}:{alias.name}")
        elif targets:
            dump = ast.dump(node)
            for name in targets:
                bind(name, dump)
                values[name] = _names([node.value])
            roots |= _value_roots(node.value)
            passed |= _passed([node.value], pure)
            if isinstance(node, ast.AnnAssign):
                roots |= _annotation_roots([node.annotation])
        else:
            others.append(node)
    bodies = _import_bodies(tree)
    # The file's own code, which decorates (#3031); taken from the whole
    # body, as "others" leaves undecorated functions out.
    local = _local_callables(body)
    creation, creation_uses = _creation_methods(tree)

    def read_at_import(statements):
        """What ``statements`` and the functions they reach read, and the
        functions and classes reached."""
        found = _import_time_roots(statements, local) | creation_uses
        reached = _reached({**values, **bodies}, roots | found) & bodies.keys()
        for name in reached:
            found |= bodies[name]
        return found, reached

    reads, reached = read_at_import(others)
    stored = [_stored_views(node) for node in others]
    calls = reads if stored == others else read_at_import(stored)[0]
    # ``roots`` (undecorated functions' defaults and annotations, simple
    # values' calls) run at import too, as ``reached`` counts: without
    # them another file's ``def f(a=C())`` or ``X = sorted(items, key=C)``
    # would escape ``run_at_import`` and ``ModuleRules``' callers check
    # (first review of #3031). ``reads`` (constants) takes only the names
    # handed to code there (``_passed``: ``def page(size=register(LIMIT))``
    # may keep LIMIT in a registry); a default or simple value that only
    # copies a changed constant (``def f(y=LIMIT)``, ``Y = LIMIT + 1``)
    # stays narrow, as the file's own tests see the copy.
    calls = calls | roots
    reads = reads | passed
    top = bindings.keys() | defs.keys()
    top |= {
        node.name
        for node in others
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    return {
        "bindings": bindings,
        "values": values,
        "defs": defs,
        "others": others,
        "twice": twice,
        "modules": modules,
        "bodies": bodies,
        "reached": reached | creation,
        "reads": reads,
        "calls": calls,
        "top": top,
    }


def _derived(names, values, bodies=None):
    """``names`` plus each simple assignment (``values``: name to the names
    its value reads) and, with ``bodies``, each function or class whose
    body reads one of them, followed until none is left.

    A function reading a changed constant behaves differently too, so a
    module calling it at import reads the change (``ModuleRules``).
    """
    found = set(names)
    tables = (values, bodies or {})
    grown = True
    while grown:
        grown = False
        for table in tables:
            for target, refs in table.items():
                if target not in found and refs & found:
                    found.add(target)
                    grown = True
    return found


def _package(path):
    """The dotted parts of the package a Python file's relative imports
    start from (``src/`` dropped); empty for no path."""
    parts = PurePosixPath(path).with_suffix("").parts if path else ()
    return (parts[1:] if parts and parts[0] == "src" else parts)[:-1]


def _absolute(spec, package):
    """An import spec (``..a.b``) resolved from ``package`` (``_package``),
    or None for a relative spec without one."""
    level = len(spec) - len(spec.lstrip("."))
    if not level:
        return spec
    if not package or level > len(package):
        return None
    rest = spec[level:]
    return ".".join([*package[: len(package) - level + 1], *([rest] if rest else [])])


def _loaded_module(first, second, path=None, exists=None):
    """A module a top-level import starts or stops loading, or None.

    Importing a module can register code (models, signal receivers, system
    checks, template tags), so adding or removing that import is more than
    a name binding. Standard-library modules register nothing of ours and
    stay attributable. A name taken from a module (``from a import b``) is
    a module only when ``exists`` says ``a.b`` is a checkout file; without
    ``exists`` every such name may be one. A relative import that cannot
    be resolved (no ``path``) counts as a module.
    """
    package = _package(path)
    resolved = [
        {(kind, _absolute(spec, package) or spec) for kind, spec in summary["modules"]}
        for summary in (first, second)
    ]
    for kind, dotted in sorted(resolved[0] ^ resolved[1]):
        if dotted.startswith("."):
            return dotted
        if dotted.partition(".")[0] in sys.stdlib_module_names:
            continue
        if kind == "maybe" and exists is not None and not exists(dotted):
            continue
        return dotted
    return None


def _changed_method(before, after, reached):
    """The first changed, added or removed function, method or nested
    function whose top-level function or class import-time code can run
    (``reached``), or None.

    A top-level function counts too: one a reached class's method calls
    (``Throttle.__init__`` calling ``compute()``) runs at import, though
    no module statement names it (#3023). So does a nested class's method
    when any class or function it is defined in is reached
    (``_owner_reached``, #3031).
    """
    old_functions, new_functions = _functions(before), _functions(after)
    for name in sorted(old_functions.keys() | new_functions.keys()):
        old, new = old_functions.get(name, (None,)), new_functions.get(name, (None,))
        if old[0] != new[0] and _owner_reached(name, reached):
            return name
    return None


def _owner_reached(name, reached):
    """Whether a function's qualified name is reached (an Enum's
    ``__init__``, ``_creation_methods``) or a class or function it is
    defined in is: every non-leaf part counts, so a nested class an outer
    class body builds counts as well as the outer class (#3031). A
    top-level function is its own owner."""
    parts = name.split(".")
    return name in reached or any(part in reached for part in parts[:-1] or parts)


def module_change(old, new, path=None, exists=None):
    """Return ``(names, None)`` or ``(None, reason)`` (#2844 proposal 4).

    The module rule's verdict on a mapped file's change that
    ``global_change`` calls ``OUTSIDE_BODIES``. The change is attributable
    only when every top-level statement outside the binding kinds of
    ``module_summary`` (undecorated functions, imports, simple constants and
    tables) is unchanged, no import starts or stops loading a module other
    than the standard library's (``_loaded_module``, with ``path`` and
    ``exists``), and nothing that runs at import reads a changed name.

    ``names`` then maps each top-level name other files may read to how it
    changed. ``"changed"``: the imports and simple assignments that
    changed, appeared or went, the added or removed undecorated functions,
    and every simple assignment reading one (in either version); a file
    reading one of these needs its own tests. ``"reader"``: every other
    function or class whose body reads a changed name, a re-signed
    function, and a simple assignment holding one of them. Calling one
    runs this file's lines, so coverage credits every test that does to
    this file's map, except a call while another module is imported:
    ``ModuleRules`` checks only that for a reader.

    The reason names the first thing that
    stays whole-group: a changed class body, decorator, module-level call
    or other statement, a name bound twice, an import loading a module, a
    changed name module-level code or an import-time function reads, a
    change to a function or a method of a class that runs at import, and
    every per-function reason of ``global_change``.

    Moving statements is not judged: an order that breaks the import fails
    every test of the file, which the file's own tests are.
    """
    if old is None or new is None:
        return None, "was added or deleted"
    try:
        before, after = ast.parse(old), ast.parse(new)
    except (SyntaxError, ValueError):
        return None, "cannot be parsed"
    if reason := _function_change(before, after):
        return None, reason
    first, second = module_summary(before), module_summary(after)
    if twice := sorted(first["twice"] | second["twice"]):
        return None, f"binds {twice[0]} more than once at module level"
    if [_skeleton(copy.deepcopy(node)) for node in first["others"]] != [
        _skeleton(copy.deepcopy(node)) for node in second["others"]
    ]:
        return None, (
            f"{OUTSIDE_BODIES} other than undecorated functions, imports and "
            "simple assignments"
        )
    if loaded := _loaded_module(first, second, path, exists):
        return None, f"adds or removes an import of {loaded}, which can register code"
    changed = {
        name
        for kind in ("bindings", "defs")
        for name in first[kind].keys() | second[kind].keys()
        if first[kind].get(name) != second[kind].get(name)
    }
    defs = changed & (first["defs"].keys() | second["defs"].keys())
    resigned = {
        name for name in defs if name in first["defs"] and name in second["defs"]
    }
    values, bodies = (
        {
            name: first[kind].get(name, set()) | second[kind].get(name, set())
            for name in first[kind].keys() | second[kind].keys()
        }
        for kind in ("values", "bodies")
    )
    top = first["top"] | second["top"]
    found = _derived(changed, values, bodies)
    full = _derived(changed - resigned, values)
    # A reader this file's own import-time code reaches reads a changed
    # name there too, so a URL pattern here (``calls``) changes nothing.
    if read := sorted(found & (first["reads"] | second["reads"])):
        return None, f"changes {read[0]}, which code run at import reads"
    reached = first["reached"] | second["reached"]
    import_time = import_time_functions(before) | import_time_functions(after)
    if hit := sorted(defs & import_time):
        return None, f"changes {hit[0]}, which runs when the module is imported"
    if method := _changed_method(before, after, reached):
        return None, f"changes {method}, which can run when the module is imported"
    return {name: "changed" if name in full else "reader" for name in found & top}, None


def module_name(path):
    """A Python file's dotted module name (``src/`` dropped, ``__init__``
    as its package)."""
    parts = PurePosixPath(path).with_suffix("").parts
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def module_references(path, text):
    """How one Python file can refer to another module's names.

    Returns its tree; its imports, anywhere in the file (``("import",
    name, alias)`` or ``("from", resolved module, imported name, alias)``,
    relative imports resolved from the file's package, and each name a
    literal ``importlib.import_module("a.b")`` is assigned to as ``import
    a.b as m``); its attribute uses as ``(owner, attribute)``, the owner
    being the dotted name the attribute is read from (``nav.MENU`` is
    ``("nav", "MENU")``) or ``""``; as ``loaded``, each ``(module,
    attribute)`` read straight from such a call
    (``importlib.import_module("a.b").Rule`` is ``("a.b", "Rule")``); and
    the bare names and string constants it uses. Raises SyntaxError or
    ValueError for unparsable source.
    """
    tree = ast.parse(text)
    package = _package(path)
    loaders = _loaders(tree) if "import_module" in text else frozenset()
    imports, attributes, names, strings = [], set(), set(), set()
    loaded = set()
    for node in ast.walk(tree):
        kind = type(node)
        if kind is ast.Import:
            imports.extend(
                ("import", alias.name, alias.name, alias.asname) for alias in node.names
            )
        elif kind is ast.ImportFrom:
            base = node.module or ""
            if node.level:
                anchor = package[: len(package) - node.level + 1]
                base = ".".join([*anchor, *([base] if base else [])])
            imports.extend(
                ("from", base, alias.name, alias.asname) for alias in node.names
            )
        elif kind in (ast.Assign, ast.AnnAssign) and (
            spec := _literal_module(node.value, loaders)
        ):
            # ``m = importlib.import_module("a.b")`` binds ``m`` to ``a.b``
            # as ``import a.b as m`` does (#3031); so does each name of
            # ``m = n = ...`` and ``m: ModuleType = ...``.
            targets = node.targets if kind is ast.Assign else [node.target]
            imports.extend(
                ("import", spec, spec, target.id)
                for target in targets
                if isinstance(target, ast.Name)
            )
        elif kind is ast.Attribute:
            attributes.add((_dotted(node.value), node.attr))
            if owner := _loaded_owner(node.value, loaders):
                loaded.add((owner, node.attr))
        elif kind is ast.Name:
            names.add(node.id)
        elif kind is ast.Constant and isinstance(node.value, str):
            strings.add(node.value)
    return {
        "tree": tree,
        "imports": imports,
        "attributes": attributes,
        "loaded": loaded,
        "names": names,
        "strings": strings,
    }


def _loaders(tree):
    """The names ``importlib.import_module`` goes by in a file: its own
    (``import_module``, ``importlib.import_module``) and each alias ``from
    importlib import import_module as im`` binds."""
    return frozenset({"import_module"}) | {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "importlib"
        for alias in node.names
        if alias.name == "import_module" and alias.asname
    }


def _literal_module(value, loaders):
    """The module a call ``importlib.import_module("a.b")`` (under any of
    ``loaders``' names) loads, or None: a computed or relative module name,
    or any other value (None included), is not seen."""
    if (
        isinstance(value, ast.Call)
        and _decorator_name(value.func) in loaders
        and value.args
        and isinstance(value.args[0], ast.Constant)
        and isinstance(value.args[0].value, str)
        and not value.args[0].value.startswith(".")
    ):
        return value.args[0].value
    return None


def _loaded_owner(node, loaders):
    """The dotted module an attribute chain spells from a literal
    ``import_module`` call (``import_module("a").b`` is ``a.b``), or
    ``""``."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    spec = _literal_module(node, loaders) if loaders else None
    return ".".join([spec, *reversed(parts)]) if spec else ""


def _dotted(node):
    """``a.b.c`` for a chain of names and attributes, else ``""``."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


def local_names(references, module, name, where=None):
    """The names by which a file (``module_references``) refers to
    ``module``'s ``name``; empty when it does not (``_names_for``).

    ``where`` is the module's own file. A test-tree module is also found
    under each bare name pytest's import path can give it (#2981): every
    dotted suffix of its name, as each ``quality_paths.pytest_path`` entry
    holding it is one of its parent directories, so ``from rule_helpers
    import make`` and ``from stewardship.rule_helpers import make`` both
    refer to ``tests/stewardship/rule_helpers.py``'s ``make``. Counting a
    suffix no entry gives only follows more. A bare name counts only in
    imports, never as a string: a short one (``export``) is a common word,
    and a string holding it with the name beside it (``["export",
    "download"]``) would match files that never import the module.
    """
    forms = [module]
    if where is not None and where.startswith("tests/"):
        parts = module.split(".")
        forms = [".".join(parts[index:]) for index in range(len(parts))]
    return set().union(
        *(_names_for(references, form, name, form == module) for form in forms)
    )


def _names_for(references, module, name, spelled=True):
    """``local_names`` for one dotted name of the module; unless
    ``spelled``, strings naming the module do not count.

    ``from module import name [as alias]`` refers by the alias. Every other
    import binds a local name to a module path: ``import a.b`` binds ``a``
    to ``a``, ``import a.b as m`` binds ``m`` to ``a.b``, and ``from a
    import b [as m]`` binds ``b`` (or ``m``) to ``a.b``. An attribute chain
    read from such a name refers by the name when it spells ``module``
    (``m.name``, ``package.module.name``, ``pkg.sub.module.name`` through a
    parent package). A file holding the module or a parent package that
    way, or naming the module's dotted name in a string (``importlib``),
    refers by the name when it names it in a string (``getattr``,
    ``monkeypatch.setattr``); a string naming ``module.name``
    (``mock.patch``) refers by the name too. An attribute read straight
    from a literal ``importlib.import_module("module")`` call refers by the
    name (``loaded``). A star import always refers by the bare name: it
    rebinds every public name (and ``__all__`` decides which), so the
    importer is followed as a re-export. Other dynamic access (a computed
    name or module name, ``globals()``) is not seen.
    """
    bound, local, star = {}, set(), False
    for kind, base, imported, alias in references["imports"]:
        if kind == "import":
            target = base if alias else base.partition(".")[0]
            bound.setdefault(alias or target, set()).add(target)
        elif imported == "*":
            star = star or base == module
        else:
            if base == module and imported == name:
                local.add(alias or name)
            bound.setdefault(alias or imported, set()).add(f"{base}.{imported}")
    if star:
        local.add(name)
    strings = references["strings"]
    named = strings if spelled else frozenset()
    if f"{module}.{name}" in named or (module, name) in references["loaded"]:
        local.add(name)
    for owner, attribute in references["attributes"]:
        if attribute != name:
            continue
        head, _, rest = owner.partition(".")
        if any(
            (f"{target}.{rest}" if rest else target) == module
            for target in bound.get(head, ())
        ):
            local.add(name)
    holds = any(
        target == module or module.startswith(f"{target}.")
        for targets in bound.values()
        for target in targets
    )
    if (holds or module in named) and name in strings:
        local.add(name)
    return local


def _calls(nodes):
    """What running ``nodes`` calls: the bare names and ``(owner,
    attribute)`` pairs (``_dotted`` owner, ``""`` when not a plain chain)
    of every call's callee and every decorator (called with what it
    decorates).

    A nested ``def`` runs only when called, so its body is left out; its
    decorators and default values run where it is defined. A class body
    runs where it is defined, so it counts; a lambda's body is left out
    too (a test's parametrized action). A main guard never runs on import.
    A function only passed or stored (a URL pattern's view, a table of
    handlers, a callback, a ``sorted`` key) is not a call.
    """
    names, attributes, pending = set(), set(), list(nodes)

    def add(callee):
        """Record one callee."""
        if isinstance(callee, ast.Name):
            names.add(callee.id)
        elif isinstance(callee, ast.Attribute):
            attributes.add((_dotted(callee.value), callee.attr))

    while pending:
        node = pending.pop()
        if _is_main_guard(node) or isinstance(node, ast.Lambda):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                add(decorator)
                pending.append(decorator)
            if isinstance(node, ast.ClassDef):
                pending.extend([*node.bases, *node.keywords, *node.body])
            else:
                arguments = node.args
                pending.extend(arguments.defaults)
                pending.extend(i for i in arguments.kw_defaults if i is not None)
            continue
        if isinstance(node, ast.Call):
            add(node.func)
        pending.extend(ast.iter_child_nodes(node))
    return names, attributes


def once_facts(path, tree):
    """One file's part of ``CheckoutScan.once_map``.

    Returns ``imports`` (each local name an import binds, anywhere in the
    file, to ``("module", dotted)`` and ``("object", module, name)``
    targets), ``functions`` (each function's leaf name to what its bodies
    call, ``_calls``), ``classes`` (each class to its methods' leaf names
    and its bases, as ``_calls`` gives names) and ``roots``: ``(label,
    names, attributes)`` for each cached function and ``ready()``
    (``_once_roots``) and for what the file's import-time code calls.
    """
    package = _package(path)
    imports, functions, classes, roots = {}, {}, {}, {}
    for node in ast.walk(tree):
        if root := _once_root(node):
            roots.setdefault(root[1], root[0])
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = alias.name if alias.asname else alias.name.split(".")[0]
                imports.setdefault(alias.asname or target, set()).add(
                    ("module", target)
                )
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package[: len(package) - node.level + 1]
                base = ".".join([*anchor, *([base] if base else [])])
            for alias in node.names:
                if alias.name != "*":
                    imports.setdefault(alias.asname or alias.name, set()).update(
                        {
                            ("object", base, alias.name),
                            ("module", f"{base}.{alias.name}"),
                        }
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names, attributes = functions.setdefault(node.name, (set(), set()))
            found = _calls(node.body)
            names |= found[0]
            attributes |= found[1]
        elif isinstance(node, ast.ClassDef):
            methods = {
                item.name
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            bases = (
                {item.id for item in node.bases if isinstance(item, ast.Name)},
                {
                    (_dotted(item.value), item.attr)
                    for item in node.bases
                    if isinstance(item, ast.Attribute)
                },
            )
            classes[node.name] = (methods, bases)
    starts = [(label, {name}, set()) for label, name in sorted(roots.items())]
    calls = _calls(tree.body)
    if calls[0] or calls[1]:
        starts.append(("import-time code", *calls))
    return {
        "imports": imports,
        "functions": functions,
        "classes": classes,
        "roots": starts,
    }


class ModuleBudget(Exception):
    """The module-aware decision spent ``MODULE_BUDGET_SECONDS``."""


class ScanError(Exception):
    """A checkout file could not be scanned for who uses a name (#3031);
    the text names files (the one followed, and any it cannot parse) and
    the name only, never source."""


class CheckoutScan:
    """The checkout's Python files and who uses whose names, scanned once.

    Shared by the module rule (``ModuleRules``, #2844 proposal 4) and
    ``global_change``'s cross-module import-time check (``run_at_import``,
    #3031). ``sources()`` returns the test-tree modules a database test can
    reach (path to text), or None. The scans are kept in ``cache``. Past
    ``deadline`` (a ``time.monotonic`` value), a scan raises
    ``ModuleBudget``.
    """

    def __init__(self, root, sources, deadline=None, cache=None):
        """Keep the checkout, the test sources and a scan cache."""
        self.root = Path(root)
        self.sources = sources
        self.deadline = deadline
        self.cache = {} if cache is None else cache
        self.unparsable = None
        # A file's text at the map's commit; a rule that has it sets it.
        self.map_text = None

    def _check(self):
        """Raise ``ModuleBudget`` once the deadline has passed."""
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise ModuleBudget

    def unchanged_since_map(self, item):
        """Whether a checkout file's text is the same at the map's commit
        (so the map's lack of it means no database test ran its code)."""
        if self.map_text is None:
            return False
        known = self.cache.setdefault("module_map_texts", {})
        if item not in known:
            text = self.map_text(item)
            known[item] = text is not None and (
                text.splitlines() == self.texts()[item].splitlines()
            )
        return known[item]

    def texts(self):
        """Every checkout Python file a changed name can reach, to its text.

        That is every ``src`` file but Sync's, and every test-tree module
        a database test can reach (``sources``). None when the tree cannot
        be read.
        """
        if "module_texts" not in self.cache:
            found = {}
            try:
                for item in _python_files(self.root / "src"):
                    relative = item.relative_to(self.root).as_posix()
                    if not _matches(relative, SYNC_OWN):
                        found[relative] = item.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                found = None
            tests = self.sources()
            self.cache["module_texts"] = (
                None if found is None or tests is None else {**found, **tests}
            )
        return self.cache["module_texts"]

    def references(self, item):
        """``module_references`` of one checkout file, parsed once."""
        parsed = self.cache.setdefault("module_references", {})
        if item not in parsed:
            parsed[item] = module_references(item, self.texts()[item])
        return parsed[item]

    def summary(self, item):
        """``module_summary`` of one checkout file, made once."""
        made = self.cache.setdefault("module_summaries", {})
        if item not in made:
            made[item] = module_summary(self.references(item)["tree"])
        return made[item]

    def users(self, where, name):
        """Each other checkout file referring to ``where``'s ``name``, to
        the names it refers to it by (``local_names``); None when the tree
        cannot be read or a candidate cannot be parsed (kept as
        ``unparsable`` for ``unscannable``). Only files whose text holds the
        module's last part, and the name (as a word) or a star import, are
        parsed."""
        texts = self.texts()
        if texts is None:
            return None
        module, found = module_name(where), {}
        if "module_stars" not in self.cache:
            self.cache["module_stars"] = {
                item for item, text in texts.items() if STAR_IMPORT.search(text)
            }
        stars = self.cache["module_stars"]
        if "module_words" not in self.cache:
            # Each word to the files holding it, so a name's candidates are
            # found without searching every text again (#3031's reader
            # walk asks about many names). Every reference local_names
            # sees (an identifier, "module.name" or the name as a string)
            # holds the name as a word.
            words = {}
            for item, text in texts.items():
                for word in set(WORD.findall(text)):
                    words.setdefault(word, set()).add(item)
            self.cache["module_words"] = words
        words = self.cache["module_words"]
        # Every way to reach a module's name spells the module's last part
        # as a word (``.status``, ``import status``, "a.status.name") but
        # relative imports (``from . import name``, ``from .. import
        # name``), which reach a package's names and spell "from .".
        # The old substring test also let through files holding the stem
        # only inside a longer word, or (for a package, whose stem it left
        # empty) any file; local_names' parent-package rule then matched
        # some of them by a string equal to the name. Those were false
        # positives (no such file refers to the name), so the index drops
        # them and the module rule can come out narrower than before.
        stem = module.rpartition(".")[2]
        package = where.endswith("/__init__.py")
        candidates = (words.get(name, set()) | stars) - {where}
        for item in sorted(candidates):
            self._check()
            if item not in words.get(stem, ()) and not (
                package and "from ." in texts[item]
            ):
                continue
            try:
                local = local_names(self.references(item), module, name, where)
            except (SyntaxError, ValueError):
                self.unparsable = item
                return None
            if local:
                found[item] = local
        return found

    def unscannable(self, where, name):
        """Why ``users(where, name)`` returned None: it names the candidate
        that cannot be parsed, when that was the cause."""
        why = f"cannot scan which files use {name} of {where}"
        return f"{why}: {self.unparsable} cannot be parsed" if self.unparsable else why

    def run_at_import(self, where, names):
        """The first of ``where``'s top-level ``names`` that another
        checkout file's import-time code can run, as ``(name, file, the
        name it is read as there)``, or None (#3031).

        This is the module rule's reader walk (``ModuleRules``): every file
        referring to a name (``users``, through aliases, re-exports, star
        imports and the module object) is a hit when its import-time code
        (``module_summary``'s ``calls``: module-level code, class bodies,
        decorators, every function's default values, what annotations run,
        a simple value's calls such as a ``sorted`` key, and every function
        or class they reach) reads the name or a function, class or simple
        assignment of that file reading it. Otherwise those, and the name
        under each local alias, are followed into their own users in turn,
        so an instance built inside a function that another module calls
        at import is found as well (``V = K(make_c())`` with ``make_c``
        returning ``C()``). A test-tree module counts like a ``src`` one:
        its import-time code runs while pytest collects it, and it is found
        under its bare names too (``local_names``). Literal ``getattr``,
        ``vars`` and ``__dict__`` names and literal ``importlib.import_module``
        modules count (``module_references``); a name used in a way the scan
        cannot see (a computed ``getattr`` or import) is not followed.
        Raises ``ScanError``, naming the file it cannot parse, when a file
        cannot be scanned.
        """
        pending = [(where, name, name) for name in sorted(names, reverse=True)]
        seen = set()
        while pending:
            self._check()
            at, name, origin = pending.pop()
            if (at, name) in seen:
                continue
            seen.add((at, name))
            users = self.users(at, name)
            if users is None:
                raise ScanError(self.unscannable(at, name))
            for item, local in sorted(users.items()):
                summary = self.summary(item)
                every = _derived(local, summary["values"], summary["bodies"])
                if early := sorted(every & summary["calls"]):
                    # Name the use itself when import-time code reads it.
                    direct = sorted(local & summary["calls"])
                    return origin, item, (direct or early)[0]
                followed = local | (every & summary["top"])
                pending.extend((item, alias, origin) for alias in sorted(followed))
        return None

    def once_map(self):
        """Every checkout function that code run once per process reaches,
        as ``(file, leaf name)``, to what reaches it (#2844, break 07).

        Coverage credits code run once per process to the first test that
        ran it, or to none at import, so a changed function in this map
        cannot be attributed to its tests. The starts are each file's
        ``once_facts`` roots: cached functions, ``ready()`` and what
        import-time code calls (pytest imports a test module while it
        collects, before any test). From each, what runs is followed: a
        bare name to the file's own function or class (a class to all its
        methods and its bases), or through the file's imports to another
        checkout module's function, class or re-export; an attribute read
        from an imported module (``topics.load_topics``) to that module's
        name; and an attribute of a plain name no import binds
        (``self.helper``, ``row.check``) to the file's own function of that
        leaf name. Only calls count, and a decorator, which is called; a
        function only passed or stored is not followed, nor is a nested
        function's body. Calls on an object of another module's class
        (``service.run()``), on a call's result (``make().run()``), and
        computed names are not followed. Raises ``ScanError`` naming a file
        it cannot read or parse.
        """
        if "once_map" in self.cache:
            return self.cache["once_map"]
        texts = self.texts()
        if texts is None:
            raise ScanError("cannot read the checkout's Python files")
        modules = {module_name(item): item for item in texts}
        facts = {}

        def facts_of(item):
            """``once_facts`` of one checkout file, made once."""
            if item not in facts:
                self._check()
                try:
                    # A fresh parse: module_references' full walk is not
                    # needed here.
                    tree = ast.parse(texts[item])
                except (SyntaxError, ValueError):
                    raise ScanError(f"{item} cannot be parsed") from None
                facts[item] = once_facts(item, tree)
            return facts[item]

        reached, pending = {}, []

        def reach(item, name, origin):
            """Reach ``name`` as ``item`` binds it: a function, a class or an
            imported name."""
            known = facts_of(item)
            if name in known["functions"] and (item, name) not in reached:
                reached[(item, name)] = origin
                pending.append((item, *known["functions"][name], origin))
            if name in known["classes"] and (item, name) not in reached:
                reached[(item, name)] = origin
                methods, uses = known["classes"][name]
                pending.append((item, *uses, origin))
                for method in sorted(methods):
                    reach(item, method, origin)
            for target in sorted(known["imports"].get(name, ())):
                if target[0] == "object" and target[1] in modules:
                    reach(modules[target[1]], target[2], origin)

        def run(item, names, attributes, origin):
            """Follow what running some of ``item``'s code reads."""
            known = facts_of(item)
            for name in sorted(names):
                reach(item, name, origin)
            for owner, attribute in sorted(attributes):
                head, _, rest = owner.partition(".")
                spelled = {
                    ".".join([target[1], *([rest] if rest else [])])
                    for target in known["imports"].get(head, ())
                    if target[0] == "module"
                }
                for module in sorted(spelled & modules.keys()):
                    reach(modules[module], attribute, origin)
                if head and head not in known["imports"]:
                    # ``self.helper()``, ``row.check()``: an object the scan
                    # cannot type, taken as one of this file's own.
                    reach(item, attribute, origin)

        for item in sorted(texts):
            for label, names, attributes in facts_of(item)["roots"]:
                run(item, names, attributes, f"{label} in {item}")
                while pending:
                    run(*pending.pop())
        self.cache["once_map"] = reached
        return reached

    def run_once(self, where, names):
        """The first of ``where``'s changed function ``names`` (qualified)
        that ``once_map`` holds, as ``(name, what reaches it)``, or None."""
        reached = self.once_map()
        for name in sorted(names):
            origin = reached.get((where, name.rpartition(".")[2]))
            if origin is not None:
                return name, origin
        return None


class ModuleRules(CheckoutScan):
    """The module rule (#2844 proposal 4), shadow-measured only.

    ``select`` calls it, when given one, for each mapped file whose change
    ``global_change`` calls ``OUTSIDE_BODIES``. It returns ``(test indexes,
    database test files, entry)``, where the entry describes the judgement
    for the shadow report, or ``(None, None, reason)`` to run the whole
    group.

    ``module_change`` decides whether the change is attributable at all. If
    it is, the file's own mapped tests are selected, and for each changed
    name every file that refers to it (``users``):

    * a database test file is selected, and any other test-tree module
      selects the database test files importing it (``_refined``: a
      conftest or shared builder among them runs the whole group);
    * a ``src`` file whose import-time code reads the name, other than
      through a simple assignment, runs the whole group, as does one the
      map does not cover, unless ``map_text`` shows it unchanged since the
      map's commit (then no database test ran its code, and it adds none);
      a mapped one adds its mapped tests, and a grants or provisioning file
      (``SQL_RULE_INPUTS``) the ``sql_rules`` tests; the names it rebinds
      it under (by import, by a star import or by a simple assignment) are
      followed the same way in turn.

    A reader (a function or class reading a changed name, or a re-signed
    function) only matters where it is called while a module is imported:
    a ``src`` file whose import-time code reads it runs the whole group,
    and a test-tree module whose import-time code does is selected as
    above. Readers are followed through every rebinding, and every
    function or class reading a followed name is followed as a reader.

    ``versions(path)`` returns a file's ``(old, new)`` texts, as
    ``global_change`` compared them, and ``map_text(path)`` a file's text
    at the map's commit, or None (without it, every unmapped user runs the
    whole group). The checkout's scans are kept in ``cache``. Past
    ``deadline`` (a ``time.monotonic`` value), a judgement raises
    ``ModuleBudget``.
    """

    def __init__(
        self,
        root,
        test_map,
        versions,
        reach,
        sources,
        deadline=None,
        cache=None,
        map_text=None,
    ):
        """Keep the map's files, the scanners and a scan cache."""
        super().__init__(root, sources, deadline, cache)
        self.files = test_map["files"]
        self.versions, self.reach = versions, reach
        self.map_text = map_text

    def __call__(self, path):
        """Judge one mapped file's change outside function bodies.

        Each name is followed as ``"changed"`` or, when only calling it can
        differ, as a ``"reader"`` (``module_change``): a reader's users add
        no tests of their own, as coverage credits the calls to the file
        that changed, unless their import-time code reads it.
        """
        self._check()
        names, reason = module_change(*self.versions(path), path, self.exists)
        if names is None:
            return None, None, f"{path} {reason}"
        # A changed function body another file's import-time code can run
        # (#3031), as global_change judges one.
        before, after = (ast.parse(text) for text in self.versions(path))
        try:
            reason = _used_elsewhere(
                before,
                after,
                module_summary(before),
                module_summary(after),
                lambda starts: self.run_at_import(path, starts),
            )
        except ScanError as error:
            return None, None, f"{path}: {error}"
        if reason:
            return None, None, f"{path} {reason}"
        indexes, tests = set(self.files[path]), set()
        importers, unmapped, sql_rules = set(), set(), False
        pending = [
            (path, name, kind == "reader") for name, kind in sorted(names.items())
        ]
        # (file, name) to whether it was followed only as a reader.
        seen = {}
        while pending:
            self._check()
            where, name, reader = pending.pop()
            if (where, name) in seen and (reader or not seen[(where, name)]):
                continue
            seen[(where, name)] = reader
            users = self.users(where, name)
            if users is None:
                # A followed file's doubt names that file; lead with the
                # changed one (``select``). Always, even when ``where`` is
                # the changed file, so every form of this doubt reads
                # ``CHANGED: cannot scan ...``, as the import-time check's
                # ScanError above does.
                return None, None, f"{path}: {self.unscannable(where, name)}"
            for item, local in sorted(users.items()):
                summary = self.summary(item)
                full = set() if reader else _derived(local, summary["values"])
                every = _derived(local, summary["values"], summary["bodies"])
                early = (full & summary["reads"]) | ((every - full) & summary["calls"])
                early = sorted(early)
                if not item.startswith("src/"):
                    # A test module's import-time use runs with its tests,
                    # so it selects them, as a changed name's use does.
                    if not (full or early):
                        continue
                    if _shared(item):
                        why = f"{path}: {name} is used by shared test code {item}"
                        return None, None, why
                    found, why = _refined(item, self.reach)
                    if found is None:
                        # _refined names the test module using the name;
                        # lead with the changed file (``select``).
                        return None, None, f"{path}: {why}"
                    tests |= found
                    if _matches(item, DATABASE_TEST_FILES):
                        tests.add(item)
                    continue
                if early:
                    why = f"{path}: {item} reads {name} (as {early[0]}) at import"
                    return None, None, why
                if full:
                    if item in self.files:
                        indexes.update(self.files[item])
                        importers.add(item)
                    elif self.unchanged_since_map(item):
                        unmapped.add(item)
                    else:
                        why = f"{path}: {name} is used by {item}, which the map lacks"
                        return None, None, why
                    sql_rules = sql_rules or _matches(item, SQL_RULE_INPUTS)
                    pending.extend(
                        (item, alias, False)
                        for alias in sorted(local | (full & summary["top"]))
                    )
                # Its functions and classes reading the name are followed
                # as readers, under top-level names only.
                readers = (every - full) & summary["top"]
                readers |= local if reader else set()
                pending.extend((item, alias, True) for alias in sorted(readers))
        entry = {
            "rule": "module",
            "names": sorted(name for name, kind in names.items() if kind == "changed"),
            "readers": sorted(name for name, kind in names.items() if kind == "reader"),
            "tests": len(indexes),
            "files": sorted(tests),
            "importers": sorted(importers),
            "unmapped": sorted(unmapped),
            "sql_rules": sql_rules,
        }
        return indexes, tests, entry

    def exists(self, dotted):
        """Whether a dotted module name is a file of the checkout's src."""
        base = self.root.joinpath("src", *dotted.split("."))
        return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def cached_functions(tree):
    """The leaf names of a module's functions served from a cache
    (``CACHE_DECORATORS``)."""
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(_decorator_name(i) in CACHE_DECORATORS for i in node.decorator_list)
    }


def only_filtered(tree, names):
    """Whether a file does nothing with the local ``names`` but hand what
    they return straight to ``TOPIC_FILTER``.

    True for ``visible(actor, load_topics().values())`` and an import, false
    for ``found = load_topics()``, an alias or a name in a string.
    """
    handed = {
        id(item)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _decorator_name(node.func) == TOPIC_FILTER
        for argument in node.args
        for item in ast.walk(argument)
    }
    return all(
        id(node) in handed
        for node in ast.walk(tree)
        if (isinstance(node, ast.Name) and node.id in names)
        or (isinstance(node, ast.Attribute) and node.attr in names)
        or (isinstance(node, ast.Constant) and node.value in names)
    )


def calls_once(references, package):
    """Whether a file calls something of the dotted ``package`` in a cached
    function or while it is imported.

    ``references`` is its ``module_references``. Coverage credits such a
    call to the first test that makes it, or to none. Only a direct call
    counts, by a name an import of the package gives it.
    """
    bound = {
        item[3] or item[2]
        for item in references["imports"]
        if f"{item[1]}.".startswith(f"{package}.")
        or (item[0] == "from" and f"{item[1]}.{item[2]}" == package)
    }
    tree = references["tree"]
    names, attributes = _calls(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            _decorator_name(item) in CACHE_DECORATORS for item in node.decorator_list
        ):
            found = _calls(node.body)
            names |= found[0]
            attributes |= found[1]
    return bool(names & bound) or any(
        owner in bound or owner.partition(".")[0] in bound for owner, _ in attributes
    )


class TopicRules(CheckoutScan):
    """The help topic rule (#3854): which tests a changed topic can affect.

    Coverage cannot see a topic, but every use of one goes through the help
    package's functions. ``topics.load_topics`` reads every topic at once
    and is cached, so coverage credits it, and each other cached function,
    to the first test alone; the functions that call it run for every page
    and are credited to every test that runs them. So a changed, added or
    deleted topic selects, whatever changed in it:

    * the mapped tests of every module of the help package. That covers a
      page's Help control, the help centre, the topic pages and the Help
      panel, and which topics a role sees (``TOPIC_FILTER``);
    * the mapped tests of every other ``src`` file that uses one of the
      package's cached functions by any name (``users``), which could use
      a topic without running the package again. A file that only hands the
      topics to ``TOPIC_FILTER`` (``only_filtered``) adds nothing: the
      filter is in the package and is not cached;
    * the database test files that use one of those cached functions, or
      whose code names the topic's file or its directory (``_named``),
      with their importers.

    It returns ``(test indexes, database test files, entry)``, or ``(None,
    None, reason)`` to run the whole group, as ``TemplateRules`` does. The
    whole group runs when a file cannot be scanned, when the map lacks one
    of those ``src`` files and it is not the same at the map's commit
    (``unchanged_since_map``), when the package holds no cached function
    or its ``TOPIC_FILTER`` is gone or cached (the reasoning above no
    longer fits it), when another ``src`` file calls the package in a cached
    function of its own or while it is imported (``calls_once``), when none
    of the package's modules is mapped, or when shared test code uses or
    names a topic.

    A topic that breaks the package's own rules fails every page
    (``HelpTopicError``). Those tests are not all selected, but the ones
    that are fail, and so does the non-database baseline, which loads every
    topic (``test_admin_help_topics.py``) in every run.
    """

    def __init__(
        self,
        root,
        test_map,
        reach,
        mentions,
        sources,
        map_text=None,
        cache=None,
        deadline=None,
    ):
        """Keep the map's files, the scanners and a scan cache."""
        super().__init__(root, sources, deadline, cache)
        self.files = test_map["files"]
        self.reach, self.mentions = reach, mentions
        self.map_text = map_text
        self.readers = None

    def __call__(self, path):
        """Judge one changed help topic."""
        self._check()
        if self.readers is None:
            try:
                self.readers = self._readers()
            except ScanError as error:
                self.readers = str(error)
            except (SyntaxError, ValueError):
                self.readers = "a file that may read the topics cannot be parsed"
        if isinstance(self.readers, str):
            return None, None, f"{path}: {self.readers}"
        named, reason = _named(path, self.reach, self.mentions)
        if named is None:
            return None, None, reason
        indexes, tests, modules = self.readers
        entry = {
            "rule": "topic",
            "tests": len(indexes),
            "files": sorted(tests | named),
            "readers": sorted(modules),
        }
        return indexes, tests | named, entry

    def _readers(self):
        """``(test indexes, database test files, src files)`` of the topics'
        readers, the same for every topic; ScanError on any doubt."""
        texts = self.texts()
        if texts is None:
            raise ScanError("cannot read the checkout's Python files")
        package = {item for item in texts if item.startswith(HELP_PACKAGE)}
        cached = {
            item: cached_functions(self.references(item)["tree"]) for item in package
        }
        home = f"{HELP_PACKAGE}access.py"
        if not any(cached.values()):
            raise ScanError(f"{HELP_PACKAGE} caches no function")
        if home not in package or TOPIC_FILTER in cached[home]:
            raise ScanError(f"{home} has no uncached {TOPIC_FILTER}")
        if TOPIC_FILTER not in self.summary(home)["defs"]:
            raise ScanError(f"{home} has no uncached {TOPIC_FILTER}")
        dotted = module_name(f"{HELP_PACKAGE}__init__.py")
        for item, text in texts.items():
            if item in package or not item.startswith("src/"):
                continue
            if HELP_WORD.search(text) and calls_once(self.references(item), dotted):
                raise ScanError(f"{item} runs the help package once per process")
        readers, tests = set(package), set()
        for where, names in sorted(cached.items()):
            for name in sorted(names):
                users = self.users(where, name)
                if users is None:
                    raise ScanError(self.unscannable(where, name))
                for item, local in sorted(users.items()):
                    if item in package:
                        continue
                    if item.startswith("src/"):
                        tree = self.references(item)["tree"]
                        if not only_filtered(tree, local | {name}):
                            readers.add(item)
                        continue
                    if _shared(item):
                        raise ScanError(f"{name} is used by shared test code {item}")
                    found, why = _refined(item, self.reach)
                    if found is None:
                        raise ScanError(why)
                    tests |= found
                    if _matches(item, DATABASE_TEST_FILES):
                        tests.add(item)
        indexes = set()
        for item in sorted(readers):
            if item in self.files:
                indexes.update(self.files[item])
            elif not self.unchanged_since_map(item):
                raise ScanError(f"{item} may read the topics, and the map lacks it")
        if not package & self.files.keys():
            raise ScanError("no database test ran the help package")
        return indexes, tests, readers


def bounded(tool, budget=BUDGET_SECONDS):
    """Wrap ``tool`` so every call shares one deadline.

    Each call gets the smaller of its own limit and the time left. Once the
    budget is spent, calls are refused and logged with the limit and the
    elapsed time; the selector then runs the whole group.
    """
    start = time.monotonic()

    def call(root, *command):
        """Run one command inside what is left of the budget."""
        remaining = budget - (time.monotonic() - start)
        if remaining <= 0:
            print(
                f"quality_select: skipped '{' '.join(command)}': selection budget "
                f"{budget}s spent after {time.monotonic() - start:.1f}s",
                file=sys.stderr,
            )
            return None
        return tool(root, *command, timeout=min(TOOL_TIMEOUT_SECONDS, remaining))

    return call


def find_map(root, directory, count, tool=run_tool):
    """Download the newest usable map; return ``(map, commit, run)`` or None.

    Candidates are successful full runs of main, a release train or a
    release tag, newest first. Each candidate's commit is fetched, because it
    may not be on the checked-out history (a train head), and its artifact
    downloaded; the first candidate that yields a valid map wins.
    """
    listing = tool(
        root,
        "gh",
        "run",
        "list",
        "--workflow",
        "ci.yml",
        "--event",
        "workflow_dispatch",
        "--status",
        "success",
        "--limit",
        "50",
        "--json",
        "databaseId,headSha,headBranch,displayTitle",
    )
    try:
        runs = json.loads("\n".join(listing)) if listing is not None else []
    except ValueError:
        runs = []
    attempts = 0
    for run in runs:
        if run.get("displayTitle") not in FULL_RUNS or not _matches(
            run.get("headBranch", ""), MAP_BRANCHES
        ):
            continue
        if attempts == MAP_ATTEMPTS:
            break
        attempts += 1
        identifier, commit = str(run["databaseId"]), run["headSha"]
        target = Path(directory) / identifier
        if (
            tool(root, "git", "fetch", "--no-tags", "--depth=1", "origin", commit)
            is None
            or tool(
                root,
                "gh",
                "run",
                "download",
                identifier,
                "-n",
                MAP_ARTIFACT,
                "-D",
                str(target),
            )
            is None
        ):
            continue
        test_map = load_map(target / f"{MAP_ARTIFACT}.json", count)
        if test_map is not None:
            return test_map, commit, identifier
    return None


def own_base(root, tool):
    """The commit a pull request's own diff starts from, or None.

    A ``pull_request`` run checks out GitHub's test merge commit, whose
    first parent is the base branch head it was merged onto. Diffing that
    parent against the merge commit lists exactly the paths the pull
    request's own diff (its merge base to its head) lists, except a path
    main already changed the same way, which merging does not change; and
    unlike the merge base, the parent is inside decide's two-commit
    checkout. It is also the diff ``quality_paths.changed_paths`` uses to
    decide whether the PostgreSQL group runs at all. Anything but a
    two-parent HEAD (a dispatch's branch head, a shallow or failed git)
    returns None, so the own-diff decision runs the whole group.
    """
    return merge_parent(root, lambda where, *args: tool(where, "git", *args))


def diff_paths(root, tool, base):
    """List the paths HEAD changes from ``base``, unquoted, or None on failure.

    ``DIFF_PATHS`` asks git for raw paths separated by NUL. ``tool``
    returns its output split at line ends (``run_tool``), so the lines are
    joined with a newline again before splitting at NUL: that restores the
    output exactly unless a path itself holds a line end other than a
    newline (``\\r``, ``\\f`` and the like), which then reads as a newline,
    still unprintable, so ``carriers_only`` refuses it.
    """
    lines = tool(root, *DIFF_PATHS, base, "HEAD")
    if lines is None:
        return None
    return [path for path in "\n".join(lines).split("\0") if path]


def decide_both(root, directory, count, tool=None):
    """Return ``(strict, refined, found)`` for the checked-out branch head.

    ``strict`` and ``refined`` are ``(selection, reason)`` pairs from
    ``select`` without and with its refined rules; ``found`` describes the
    map (``run``, ``commit``, ``age_hours``), or is None when no map was
    usable. See ``decide_shadow``, which also makes the own-diff decision.
    """
    return decide_shadow(root, directory, count, tool)[:3]


def decide_shadow(root, directory, count, tool=None, own=False, base_ref=None):
    """Return ``(strict, refined, found, own_decision, template)``.

    The first three are ``decide_both``'s. ``own_decision`` is None unless
    ``own`` asks for the shadow decisions (#2844 step 2), and then a dict:
    ``strict``, ``refined`` and ``template`` pairs from the same map but
    only the pull request's own diff (``own_base``), the ``base`` commit
    (None when there was none), the own diff's ``paths`` (None likewise),
    its ``refused_paths`` (``path_refusals``: the own-diff paths
    ``carriers_only`` refuses, None when unknown or without an own diff)
    and the ``seconds`` its strict and refined decisions took. It is made
    after the map-commit decisions, so it can never change them or take
    their budget first, and an exception in it becomes an ``own diff
    error`` decision instead. ``base_ref`` is the
    pull request's base branch (``GITHUB_BASE_REF``): any but ``main``
    makes the own decision ``base is not main``.

    ``template`` is None unless ``own`` asks, and then the map-commit
    diff's template-aware decision (the refined rules plus
    ``TemplateRules``) as ``{"decision": pair, "seconds": ...}``, where the
    seconds cover both template-aware decisions. They come last, so they
    take nothing from the decisions before them, and an exception in them
    becomes a ``template rule error`` decision. Only the own-diff one runs
    the drift check, against the map's commit.

    The own decision also holds the module-aware decision (#2844 proposal
    4) as ``module``, with its ``module_seconds``: the own diff under the
    template-aware rules plus ``ModuleRules``, made after everything else
    under ``MODULE_BUDGET_SECONDS``. An exception in it becomes ``module
    rule error``, and its spent cap ``module rule over budget``; without an
    own diff it is the own refined decision.

    All tool calls share ``BUDGET_SECONDS`` (see ``bounded``), and every
    selection shares the import graph and the test sources; the map-commit
    selections also share each ``git show``, so the refined pass costs
    little more than parsing the import graph, and the own-diff pass a
    diff and a ``git show`` per mapped file it changed.
    """
    tool = tool or bounded(run_tool)

    def doubted(doubt):
        """Every decision runs the whole group for the same reason."""
        if not own:
            return doubt, doubt, None, None, None
        mine = {
            "strict": doubt,
            "refined": doubt,
            "template": doubt,
            "module": doubt,
            "base": None,
            "paths": None,
            "refused_paths": None,
            "seconds": 0.0,
            "module_seconds": 0.0,
        }
        return doubt, doubt, None, mine, {"decision": doubt, "seconds": 0.0}

    found = find_map(root, directory, count, tool)
    if found is None:
        return doubted((None, "no usable test map from a recent full run"))
    test_map, commit, identifier = found
    paths = diff_paths(root, tool, commit)
    if paths is None:
        return doubted((None, f"cannot diff against the map's commit {commit}"))
    graph = []  # Parsed once, and only when a test module changed.
    sources = {}  # Read once, and only when a data file or src file changed.
    codes = {}  # Each such source's _code_names, parsed when first needed.
    # The checkout's scans, shared by global_change's cross-module check
    # (#3031) and the template and module rules.
    cache = {}
    closure = []  # The database tests' closure, likewise.

    def database():
        """The test-tree files the database tests can load, on first use."""
        if not closure:
            closure.append(database_modules(root))
        return closure[0]

    def imported_by():
        """The test tree's import graph, parsed on first use.

        None, which runs the whole group for any changed test module, when
        the database tests' closure is unknown: one of them may import a
        name the graph cannot place (``quality_paths.unresolved``, #2981).
        """
        if not graph:
            graph.append(import_graph(root) if database() is not None else None)
        return graph[0]

    def importers(path):
        """The database test files importing one changed test module."""
        return importing_tests(path, imported_by())

    def reach(path):
        """Every test-tree module importing a changed one, for the refined rules.

        A deleted module cannot be traced: a test that still imports it
        would fail, and the checkout's graph has no edge to show which.
        """
        if not (root / path).is_file():
            return None
        return importers_of(path, imported_by())

    def test_sources():
        """Every test-tree module's source, read on first use, or None."""
        if not sources:
            try:
                sources.update(
                    {
                        item.relative_to(root).as_posix(): item.read_text("utf-8")
                        for item in _graph_files(root)
                    }
                )
            except (OSError, UnicodeDecodeError):
                return None
        return sources

    def mentions(path):
        """The test-tree modules whose code names a changed file."""
        texts = test_sources()
        if texts is None:
            return None
        wanted = needles(path)
        return {
            name
            for name, text in texts.items()
            # The plain search comes first: parsing every module is slow.
            if any(n in text for n in wanted)
            and names_in_code(name, text, wanted, codes, path.endswith(".py"))
        }

    # global_change's cross-module import-time check (#3031) scans the
    # checkout; each call sets its deadline from its diff's clock.
    scan = CheckoutScan(root, test_sources, cache=cache)

    def changed_since(base, since):
        """A memoized ``global_change`` of base's version against the checkout's.

        The map-commit decisions compare with the map's commit; the own-diff
        one with the pull request's base parent, so main's own changes to
        the file since the map are not judged as the pull request's. The
        returned function's ``versions`` gives the two texts it compared,
        for the module rule.
        """
        # The import-time class check's time, totalled over this diff's
        # files (IMPORT_BUDGET_SECONDS).
        verdicts, texts, clock = {}, {}, {"seconds": 0.0}

        def versions(path):
            """Base's version of a file and the checkout's, read once."""
            if path not in texts:
                old = tool(root, "git", "show", f"{base}:{path}")
                try:
                    new = (root / path).read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    new = None
                texts[path] = (None if old is None else "\n".join(old), new)
            return texts[path]

        def changed(path):
            """Compare base's version of a mapped file with the checkout's."""
            if path not in verdicts:

                def elsewhere(names, deadline):
                    """Which of the file's names another checkout file's
                    import-time code runs (#3031), within the cap."""
                    scan.deadline = deadline
                    return scan.run_at_import(path, names)

                def once(names, deadline):
                    """Which of the file's changed functions code run once
                    per process reaches (#2844), within the cap."""
                    scan.deadline = deadline
                    return scan.run_once(path, names)

                verdicts[path] = global_change(
                    *versions(path), since, clock, elsewhere, once
                )
            return verdicts[path]

        changed.versions = versions
        return changed

    def loaded(paths):
        """``select``'s ``database`` closure for one diff's paths (#2981)."""
        # Only a changed top-level test module consults the closure.
        top_level = any(_matches(path, TOP_LEVEL_TESTS) for path in paths)
        loads = database() if top_level else frozenset()
        if loads is not None:
            # A deleted one counts as loaded, as in the group decision
            # (quality_paths.decide_paths): an import inside a function,
            # such as tests.test_gone, leaves no unresolved name behind.
            loads |= {path for path in paths if not (root / path).exists()}
        return loads

    def both(paths, changed, prefix):
        """The strict and refined decisions for one diff, with ``prefix``."""
        paths = [path for path in paths if path]
        loads = loaded(paths)
        strict = select(paths, test_map, importers, changed, database=loads)
        refined = select(
            paths,
            test_map,
            importers,
            changed,
            reach=reach,
            mentions=mentions,
            database=loads,
        )
        return (strict[0], prefix + strict[1]), (refined[0], prefix + refined[1])

    def templated(paths, changed, prefix, rules, modules=None):
        """The template-aware decision for one diff, with ``prefix``, and
        with ``modules`` the module-aware one. Both judge help topics too
        (#3854), under the template rules' deadline."""
        paths = [path for path in paths if path]
        chosen_tests, reason = select(
            paths,
            test_map,
            importers,
            changed,
            reach=reach,
            mentions=mentions,
            workflow=ci_workflow,
            database=loaded(paths),
            templates=rules,
            modules=modules,
            topics=TopicRules(
                root,
                test_map,
                reach,
                mentions,
                test_sources,
                map_text,
                cache,
                rules.deadline,
            ),
        )
        return chosen_tests, prefix + reason

    source = f"map from run {identifier} ({commit[:12]})"
    on_map = changed_since(commit, "the map")
    try:
        ci_workflow = (root / CI_WORKFLOW).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        ci_workflow = None

    strict, refined = both(paths, on_map, f"{source}: ")
    stamp = tool(root, "git", "log", "-1", "--format=%ct", commit)
    try:
        age = round((time.time() - int(stamp[0])) / 3600, 1)
    except (TypeError, IndexError, ValueError):
        age = None
    found = {"run": identifier, "commit": commit, "age_hours": age}
    if not own:
        return strict, refined, found, None, None

    def own_pass():
        """Return ``(base, (strict, refined), own diff, changed, prefix)``.

        The last three are None when there is no own diff to judge.
        """
        if base_ref and base_ref != "main":
            # A pull request stacked on another branch: its base parent is
            # that branch's head, whose unmerged changes no main or nightly
            # run tested, so the own diff's safety argument does not hold.
            doubt = (None, "base is not main")
            return None, (doubt, doubt), None, None, None
        base = own_base(root, tool)
        mine = None
        if base is not None:
            mine = diff_paths(root, tool, base)
        if mine is None:
            why = (
                f"cannot diff the pull request's own changes from {base}"
                if base
                else "HEAD is not a pull request test merge commit, "
                "so it has no own diff"
            )
            doubt = (None, f"{source}: {why}")
            return base, (doubt, doubt), None, None, None
        changed = changed_since(base, "the pull request's base")
        prefix = f"{source}, own diff from {base[:12]}: "
        return base, both(mine, changed, prefix), mine, changed, prefix

    began = time.monotonic()
    refused = None
    try:
        base, pair, mine, on_base, prefix = own_pass()
        if mine is not None:
            listed = [path for path in mine if path]
            refused = path_refusals(root, listed, database, reach)
    except Exception as error:
        # Shadow only: a bug here must never cost the map-commit decision
        # its outputs, report and artifact, which main() writes afterwards.
        # Only the exception's type is kept; its text could carry paths.
        doubt = (None, f"own diff error: {type(error).__name__}")
        base, pair, mine, on_base, prefix = None, (doubt, doubt), None, None, None
        refused = None
    decision = {
        "strict": pair[0],
        "refined": pair[1],
        "template": pair[1],
        "module": pair[1],
        "base": base,
        # The own diff's paths, for the empty selection a pull request
        # applies (carriers_only); None when there was no own diff.
        "paths": None if mine is None else [path for path in mine if path],
        # Its paths carriers_only refuses (path_refusals); None when
        # unknown.
        "refused_paths": refused,
        "seconds": time.monotonic() - began,
        "module_seconds": 0.0,
    }

    def map_text(path):
        """A file's text at the map's commit, or None (the drift check)."""
        lines = tool(root, "git", "show", f"{commit}:{path}")
        return None if lines is None else "\n".join(lines)

    began = time.monotonic()
    deadline = began + TEMPLATE_BUDGET_SECONDS
    try:
        rules = TemplateRules(
            root, test_map, reach, mentions, test_sources, None, cache, deadline
        )
        template = templated(paths, on_map, f"{source}: ", rules)
        if mine is not None:
            rules = TemplateRules(
                root, test_map, reach, mentions, test_sources, map_text, cache, deadline
            )
            decision["template"] = templated(mine, on_base, prefix, rules)
    except Exception as error:
        # As for the own diff: the decisions before keep their outputs.
        # A spent template budget says so, with its limit and the time
        # spent (a timeout must log both).
        doubt = (
            None,
            f"template rule over budget: its {TEMPLATE_BUDGET_SECONDS} s cap "
            f"was spent after {time.monotonic() - began:.1f} s"
            if isinstance(error, (ModuleBudget, TemplateBudget))
            else f"template rule error: {type(error).__name__}",
        )
        template = doubt
        decision["template"] = doubt if mine is not None else decision["template"]
    seconds = time.monotonic() - began

    # The module-aware decision (#2844 proposal 4) comes last of all, from
    # the own diff only: the template-aware rules plus the module rule,
    # under its own cap. Like the template-aware ones, an error in it,
    # or its spent cap, is its own "all" and changes nothing before it.
    began = time.monotonic()
    deadline = began + MODULE_BUDGET_SECONDS
    try:
        if mine is not None:
            rules = TemplateRules(
                root, test_map, reach, mentions, test_sources, map_text, cache, deadline
            )
            modules = ModuleRules(
                root,
                test_map,
                on_base.versions,
                reach,
                test_sources,
                deadline,
                cache,
                map_text,
            )
            decision["module"] = templated(mine, on_base, prefix, rules, modules)
    except Exception as error:
        decision["module"] = (
            None,
            f"module rule over budget: its {MODULE_BUDGET_SECONDS} s cap "
            f"was spent after {time.monotonic() - began:.1f} s"
            if isinstance(error, (ModuleBudget, TemplateBudget))
            else f"module rule error: {type(error).__name__}",
        )
    decision["module_seconds"] = time.monotonic() - began
    return strict, refined, found, decision, {"decision": template, "seconds": seconds}


def decide(root, directory, count, tool=None):
    """Return the strict ``(selection, reason)`` for the checked-out head."""
    return decide_both(root, directory, count, tool)[0]


def known_selected(selection):
    """The tests the map knew that a selection runs, as ``chosen`` decides.

    Tests the map does not know (added since) run too but cannot be counted
    here without collecting the suite.
    """
    tests, files = set(selection["tests"]), set(selection["files"])
    return [
        node
        for node in selection["known"]
        if node in tests or node.split("::", 1)[0] in files
    ]


def _size(nodes):
    """Count tests, test files and estimated seconds of some test nodes."""
    return {
        "tests": len(nodes),
        "files": len({node.split("::", 1)[0] for node in nodes}),
        "seconds": round(sum(estimated_seconds(node) for node in nodes)),
    }


def _describe(decision, count):
    """Describe one ``(selection, reason)`` decision and a subset's size.

    Sizes are the map's known tests by count, file and estimated seconds
    (``quality_sharding.estimated_seconds``). ``would_jobs`` scales the
    fixed shard matrix by the selected share of the estimated seconds, never
    below the carrier jobs that run the non-database baseline: an estimate
    of what #2844's later job scaling could run, not a plan. A template-aware
    subset also has ``templates``: each judged template path's entry
    (``TemplateRules``) and the size and files of the tests only the
    template rule selected; a module-aware one has ``modules`` alike
    (``ModuleRules``).
    """
    selection, jobs = decision[0], job_count(count)
    described = {
        "decision": "all" if selection is None else "subset",
        "reason": decision[1],
    }
    if selection is not None:
        nodes = known_selected(selection)
        whole, part = _size(selection["known"]), _size(nodes)
        share = part["seconds"] / whole["seconds"] if whole["seconds"] else 1
        described |= {
            "whole": whole,
            "selected": part,
            "would_jobs": min(jobs, max(carriers(count), math.ceil(jobs * share))),
            "selected_files": sorted({node.split("::", 1)[0] for node in nodes}),
        }
        for key in ("templates", "modules"):
            if key in selection:
                only = selection[key]["only"]
                described[key] = {
                    "paths": selection[key]["paths"],
                    "only": _size(only),
                    "only_files": sorted({node.split("::", 1)[0] for node in only}),
                }
    return described


def _decision(strict, refined, count):
    """Describe one refined decision (``_describe``) and its strict twin."""
    return {
        **_describe(refined, count),
        "strict": {
            "decision": "all" if strict[0] is None else "subset",
            "reason": strict[1],
        },
    }


def shadow_report(strict, refined, count, elapsed, found, own=None, template=None):
    """Describe what the refined selections would run against the whole group.

    The top level is the map-commit decision (``_decision``), with the
    selector's time for it, the map and the shard matrix's job count.
    ``own`` is ``decide_shadow``'s own-diff decision, described the same
    way under ``"own"`` with its base commit and the extra seconds it took;
    ``"own"`` is None when it was not made. ``template`` is the map-commit
    template-aware decision (#2844 step 2), described (``_describe``) under
    ``"template"`` with the seconds both template-aware decisions took, and
    the own-diff one under ``"own"``'s ``"template"``; each is None when it
    was not made. The module-aware decision (#2844 proposal 4) is under
    ``"own"``'s ``"module"``, with the seconds it took, or None.
    """
    report = {
        "schema": MAP_SCHEMA,
        **_decision(strict, refined, count),
        "elapsed_seconds": round(elapsed, 1),
        "map": found,
        "jobs": job_count(count),
        "own": None,
        "template": None,
    }
    if own is not None:
        report["own"] = {
            **_decision(own["strict"], own["refined"], count),
            "base": own["base"],
            "elapsed_seconds": round(own["seconds"], 1),
            "template": None,
            "module": None,
        }
    try:
        _describe_templates(report, count, own, template)
    except Exception as error:
        # Shadow only: a template-aware decision that cannot be described
        # must not cost the decisions above their report.
        template_failed(error, own, template)
        _describe_templates(report, count, own, template)
    try:
        _describe_module(report, count, own)
    except Exception as error:
        # Likewise for the module-aware decision, apart from the others.
        module_failed(error, own)
        _describe_module(report, count, own)
    return report


def _describe_module(report, count, own):
    """Add the module-aware decision to ``shadow_report``'s ``report``."""
    if own is not None and own.get("module") is not None:
        report["own"]["module"] = {
            **_describe(own["module"], count),
            "elapsed_seconds": round(own.get("module_seconds", 0.0), 1),
        }


def module_failed(error, own):
    """Turn the module-aware decision into ``module rule error``.

    For a failure after ``decide_shadow``, as ``template_failed``: ``own``
    is changed in place, so nothing writes its selection, and only the
    exception's type is kept.
    """
    if own is not None and own.get("module") is not None:
        own["module"] = (None, f"module rule error: {type(error).__name__}")


def _describe_templates(report, count, own, template):
    """Add the template-aware decisions to ``shadow_report``'s ``report``."""
    if own is not None and own.get("template") is not None:
        report["own"]["template"] = _describe(own["template"], count)
    if template is not None:
        report["template"] = {
            **_describe(template["decision"], count),
            "elapsed_seconds": round(template["seconds"], 1),
        }


def template_failed(error, own, template):
    """Turn both template-aware decisions into ``template rule error``.

    For a failure after ``decide_shadow`` (describing, reporting or
    writing them): ``own`` and ``template`` are changed in place, so
    nothing writes their selections and the decisions before them keep
    their outputs. Only the exception's type is kept; its text could
    carry paths.
    """
    doubt = (None, f"template rule error: {type(error).__name__}")
    if own is not None and own.get("template") is not None:
        own["template"] = doubt
    if template is not None:
        template["decision"] = doubt


def _message(token, described, jobs, tail, twin="strict", rules="refined"):
    """One decision's log line: ``TOKEN all: reason`` or a subset's size.

    ``twin`` names the rules the subset line compares with: the strict
    rules for a refined decision, or else the decision of the ``rules``
    it extends: the refined rules for a template-aware one, the template
    rules for the module-aware one.
    """
    if described["decision"] == "all":
        return f"{token} all: {described['reason']}; {tail}"
    whole, part = described["whole"], described["selected"]
    other = (
        f"strict rules: {described['strict']['decision']}"
        if twin == "strict"
        else f"{rules} rules: {twin}"
    )
    return (
        f"{token} subset: {part['tests']:,} of {whole['tests']:,} known "
        f"tests in {part['files']:,} of {whole['files']:,} files, about "
        f"{part['seconds']:,} of {whole['seconds']:,} estimated seconds, about "
        f"{described['would_jobs']} of {jobs} jobs; {other}; {tail}"
    )


def shadow_message(report):
    """One ``CI_DATABASE_SHADOW`` line for the log, pr-ready and the summary."""
    timing = f"selector {report['elapsed_seconds']:.0f} s"
    if report["map"] and report["map"]["age_hours"] is not None:
        timing += f", map commit {report['map']['age_hours']:.0f} h old"
    return _message(SHADOW_LINE, report, report["jobs"], timing)


def own_message(report):
    """The ``CI_DATABASE_SHADOW_OWN`` line, or None without an own decision."""
    own = report.get("own")
    if own is None:
        return None
    tail = f"own diff added {own['elapsed_seconds']:.0f} s"
    return _message(SHADOW_OWN_LINE, own, report["jobs"], tail)


def template_messages(report):
    """The ``CI_DATABASE_SHADOW_TEMPLATE`` and ``..._OWN_TEMPLATE`` lines.

    Each template-aware decision's line, beside the refined decision it
    extends; none without template-aware decisions.
    """
    template = report.get("template")
    if template is None:
        return []
    tail = f"template rules added {template['elapsed_seconds']:.0f} s"
    lines = [
        _message(
            SHADOW_TEMPLATE_LINE, template, report["jobs"], tail, report["decision"]
        )
    ]
    own = report.get("own")
    if own is not None and own.get("template") is not None:
        lines.append(
            _message(
                SHADOW_OWN_TEMPLATE_LINE,
                own["template"],
                report["jobs"],
                tail,
                own["decision"],
            )
        )
    return lines


def module_message(report):
    """The ``CI_DATABASE_SHADOW_OWN_MODULE`` line, or None without a
    module-aware decision; it compares with the own template-aware one."""
    own = report.get("own")
    if own is None or own.get("module") is None:
        return None
    module, template = own["module"], own.get("template")
    twin, rules = (
        (template["decision"], "template") if template else (own["decision"], "refined")
    )
    tail = f"module rules added {module['elapsed_seconds']:.0f} s"
    return _message(SHADOW_OWN_MODULE_LINE, module, report["jobs"], tail, twin, rules)


def _module_outputs(report, own):
    """Return ``(selection, (outputs, messages))`` for the module-aware
    decision, its selection checked to serialize first (as
    ``_template_outputs``); ``(None, ([], []))`` without one."""
    if own is None or report["own"]["module"] is None:
        return None, ([], [])
    selection = own["module"][0]
    json.dumps(selection)
    output = f"database_shadow_own_module={report['own']['module']['decision']}"
    return selection, ([output], [module_message(report)])


def _template_outputs(report, own, template):
    """Return ``(selections, (outputs, messages))`` for the template-aware
    decisions: their selections for ``write_shadow`` (checked to serialize
    first, so a bad one fails here, not after the report is written), and
    their output and log lines. Empty without template-aware decisions.
    """
    if report["template"] is None:
        return (), ([], [])
    selections = (
        template["decision"][0],
        own["template"][0] if own and own.get("template") else None,
    )
    for chosen_tests in selections:
        json.dumps(chosen_tests)
    outputs = [f"database_shadow_template={report['template']['decision']}"]
    if own is not None and report["own"]["template"] is not None:
        decision = report["own"]["template"]["decision"]
        outputs.append(f"database_shadow_own_template={decision}")
    return selections, (outputs, template_messages(report))


def write_shadow(
    directory, report, selection, own_selection=None, templates=(), module=None
):
    """Write the shadow report, and each selection that narrowed.

    ``templates`` holds the template-aware selections, map-commit then own
    diff (``SHADOW_TEMPLATE_SELECTION``, ``SHADOW_OWN_TEMPLATE_SELECTION``),
    and ``module`` the module-aware one (``SHADOW_OWN_MODULE_SELECTION``).
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / SHADOW_REPORT).write_text(json.dumps(report), encoding="utf-8")
    for name, chosen_tests in (
        (SHADOW_SELECTION, selection),
        (SHADOW_OWN_SELECTION, own_selection),
        *zip(
            (SHADOW_TEMPLATE_SELECTION, SHADOW_OWN_TEMPLATE_SELECTION),
            templates,
            strict=False,
        ),
        (SHADOW_OWN_MODULE_SELECTION, module),
    ):
        if chosen_tests is not None:
            (directory / name).write_text(json.dumps(chosen_tests), encoding="utf-8")


def empty_selection(selection):
    """Whether a selection runs no database test the map knew, and no file.

    That is no mapped test, no changed or importing test file (a new test
    file the map does not know is in ``files``) and no ``sql_rules``
    widening. Tests added on main since the map, which a selection would
    still run, are left to the carriers' share: the own diff changed
    nothing they can reach (``carriers_only``).
    """
    return (
        selection is not None
        and not selection["tests"]
        and not selection["files"]
        and selection["sql_rules"] is not True
    )


def _code_names(text, lists=frozenset()):
    """What a Python source's code may load or read by name: two strings.

    The first joins its imports' names by NULs (each module and each name
    taken from one), the second its string and bytes constants. Code names
    a file in one of these only: a module in an import or in a string
    (``import_module("test_x")``), any file in a string (a path, a file
    name, a glob). A comment, a docstring or another bare string statement
    names one only in prose, as ``docs/specs/.../spec.md`` does in many test
    docstrings, and a function or variable may share a module's name; none
    of these count (#3159). Nor does a string in an assignment to one of
    ``lists`` (``COLLECTION_LISTS``, #3854). A NUL never occurs in a path,
    so no name spans two entries.
    """
    tree = ast.parse(text)
    imports, strings, prose = [], [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and all(
            isinstance(target, ast.Name) and target.id in lists
            for target in node.targets
        ):
            prose |= {id(item) for item in ast.walk(node.value)}
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(getattr(node, "module", None) or "")
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            # ast.walk visits a statement before the constants it holds.
            prose.add(id(node.value))
        elif isinstance(node, ast.Constant) and id(node) not in prose:
            if isinstance(node.value, bytes):
                strings.append(node.value.decode("latin-1"))
            elif isinstance(node.value, str):
                strings.append(node.value)
    return "\0".join(imports), "\0".join(strings)


def names_in_code(name, text, wanted, codes, python=False):
    """Whether a Python source's code holds one of the ``wanted`` strings
    (``needles``), in an import or a string (``_code_names``, #3854).

    Prose names nothing a test reads: "fixtures" in a docstring is an
    English word, not the directory of a changed test data file. Source
    that cannot be parsed counts as naming it. ``codes`` keeps each file's
    parsed names, by its ``name``.

    Unless the changed file is ``python``, no import can load it. An import
    then counts only when it may give the package the file lies in: a bare
    name (``from tests.stewardship import fixtures``) or a module of
    ``tests``, not one of another package (``pytest_django.fixtures``).
    """
    if name not in codes:
        try:
            codes[name] = _code_names(text)
        except (SyntaxError, ValueError):
            codes[name] = None
    if codes[name] is None:
        return True
    imports, strings = codes[name]
    if not python:
        imports = "\0".join(
            item
            for item in imports.split("\0")
            if "." not in item or item.startswith("tests.")
        )
    return any(needle in part for needle in wanted for part in (imports, strings))


def _link_targets(root):
    """Repository-relative targets of the symlinks under ``tests/``.

    pytest collects and reads a linked file or directory under its link's
    name, which no rule here follows, so ``path_refusals`` refuses a link's
    target as it refuses the link. A target outside the checkout is left
    out: no diff path can be it.
    """
    top, found = root.resolve(), set()
    for parent, directories, files in os.walk(root / "tests"):
        directories[:] = [
            name for name in directories if name not in ("node_modules", "__pycache__")
        ]
        for name in (*directories, *files):
            if Path(parent, name).is_symlink():
                try:
                    found.add(Path(parent, name).resolve().relative_to(top).as_posix())
                except ValueError:
                    continue
    return found


def _namer(sources, path, followed=frozenset()):
    """The first of ``sources`` that names ``path``, or None.

    ``sources`` maps each file to its imports and its strings
    (``_code_names``). Python is named by its stem as a whole word in
    either (``test_x`` does not name ``test_x_postgresql``), any file by its
    file name anywhere in a string, unless the string puts it in another
    directory (``_elsewhere``, #3854). An import in a ``followed`` source
    does not count: the import graph follows it.

    A helper of ``APART_TREES`` outside the browser tree is named otherwise
    (``_apart_named``): stems there are common words (``guard``, ``lines``).
    """
    pure = PurePosixPath(path)
    # The word search is slow, so a plain search comes first.
    stem = pure.stem if pure.suffix == ".py" else None
    word = re.compile(rf"(?<!\w){re.escape(pure.stem)}(?!\w)")
    name = re.compile(re.escape(pure.name))
    apart = (
        stem is not None
        and not stem.startswith("test_")
        and path.startswith(tuple(tree for tree in APART_TREES if tree != BROWSER_TREE))
    )

    def named(pattern, strings):
        """Whether a match in ``strings`` may mean this very file."""
        return any(
            not _elsewhere(strings, match.start(), pure.parent.name)
            for match in pattern.finditer(strings)
        )

    for item, (imports, strings) in sources.items():
        if item == path:
            continue
        if apart:
            if _apart_named(pure, imports, strings):
                return item
            continue
        if stem and item not in followed and stem in imports and word.search(imports):
            return item
        if stem and stem in strings and named(word, strings):
            return item
        if pure.name in strings and named(name, strings):
            return item
    return None


def _apart_named(pure, imports, strings):
    """Whether a source names a helper of ``APART_TREES`` outside the
    browser tree (#3854).

    It does when an import holds the helper's directory and its stem
    (``from tests.hosttools import guard``), when a string holds the two
    joined (``tests.hosttools.guard``, ``hosttools/guard``), or when a
    string holds its file name, ``guard.py``, not in another directory. A
    string that is only the stem does not count. A package's
    ``__init__.py`` goes by the package's name.
    """
    stem, parent, file = pure.stem, pure.parent.name, pure.name
    if stem == "__init__":
        stem, parent = parent, pure.parent.parent.name
        file = f"{stem}/{file}"

    def said(text, form):
        """Whether ``form`` is in ``text`` as whole words."""
        return re.search(rf"(?<!\w){form}(?!\w)", text) is not None

    word, place = re.escape(stem), re.escape(parent)
    if stem in imports and said(imports, word) and said(imports, place):
        return True
    if stem in strings and said(strings, rf"{place}[./]{word}"):
        return True
    return file in strings and any(
        not _elsewhere(strings, match.start(), parent)
        for match in re.finditer(re.escape(file), strings)
    )


def _elsewhere(strings, start, parent):
    """Whether the name at ``start`` is written in a directory that is not
    ``parent``, the changed file's own (#3854).

    ``tests/conftest.py`` in a string does not name
    ``tests/stewardship/browser/conftest.py``: a path ending in
    ``tests/conftest.py`` is a file of a directory called ``tests``. Only the
    text right before the slash tells, and it may be the end of the
    directory's name (a piece of an f-string, or after a wildcard), so a
    ``parent`` ending in it may still be meant. So may a name alone, after a
    bare slash, or after ``.``, ``..`` or a wildcard. (A symlink could give
    the directory another name; ``path_refusals`` refuses a symlink's
    target itself.)
    """
    directory = NAMED_DIRECTORY.search(strings, max(0, start - 256), start)
    return directory is not None and not parent.endswith(directory[1])


def _namers(root, loads):
    """The test-tree files whose naming a path counts, as ``_namer``'s sources.

    Those are the modules the database tests load (``loads``) and the
    test-tree helpers: any ``tests/**.py`` file not named ``test_*.py`` or
    ``conftest.py`` (pytest loads a conftest only for the tests under it,
    and the database tests' conftests are in ``loads``). A helper of
    ``APART_TREES`` counts only once one of the others names it, or another
    such helper that counts does: no database test runs the rest of those
    trees (#3159, #3854). Raises as reading or parsing a file does.
    """

    def read(names):
        """Each file's ``_code_names``, by its repository path."""
        return {
            name: _code_names(
                (root / name).read_text(encoding="utf-8"),
                COLLECTION_LISTS.get(name, frozenset()),
            )
            for name in names
        }

    helpers = {
        item.relative_to(root).as_posix()
        for item in _python_files(root / "tests")
        if not item.name.startswith("test_") and item.name != "conftest.py"
    }
    apart = {name for name in helpers - loads if name.startswith(APART_TREES)}
    sources = read(sorted((loads | helpers) - apart))
    fresh = sources
    while fresh:
        # A helper only a newly counted one names counts in the next round.
        named = {name for name in apart if _namer(fresh, name)}
        apart -= named
        fresh = read(sorted(named))
        sources = {**sources, **fresh}
    return sources


def _importing_namer(sources, path, loads, reach):
    """Why a test module the database tests load is refused, or None (#3159).

    The selection runs every database test file that imports a changed test
    module, even through another, and the module itself if it is a database
    test file; the baseline runs every other test module. So an import by a
    module the database tests load (``loads``) needs nothing more. The
    module is refused when:

    - the group rules leave it out of the PostgreSQL group, as a browser
      test, so the selection skips it;
    - a string, or the import of a helper outside ``loads``, names it;
    - one of those names a module that imports it, which may load both by a
      name the import graph does not record;
    - its importers (``reach``) cannot be traced;
    - shared test code (``_shared``: a conftest or a builder) imports it,
      which feeds tests coverage cannot name, as ``select`` and
      ``_refined`` judge it.
    """
    if "postgresql" not in needs(path, frozenset(), loads):
        return "which the database tests load"
    if (namer := _namer(sources, path, loads)) is not None:
        return f"which {namer} names"
    users = reach(path)
    if users is None:
        return "whose importers cannot be traced"
    if shared := _first_shared(users):
        return f"which shared test code {shared} imports"
    for user in sorted(users):
        if (namer := _namer(sources, user, loads)) is not None:
            return f"which {user} imports, which {namer} names"
    return None


def path_refusals(root, paths, closure, reach):
    """The own-diff paths ``carriers_only`` refuses, each with why, or None.

    The refined rules judge test-tree Python by import edges alone, and
    their named-file scan reads only paths the group rules send to the
    PostgreSQL group, and no test-tree Python file. So a file a database
    test loads by a name or path the import graph does not record
    (``importlib.import_module("test_x")``, ``spec_from_file_location``),
    runs by path (``fake_gmail_helper.py``, a subprocess script) or reads
    (a data file, a browser-tree file, a guide) may get an empty
    selection, though changing it changes what that test does (#2844
    reviews 1 and 2, and the verification of the fix). So every own-diff
    path outside Sync's own (``SYNC_OWN``) keeps every shard job when:

    - it is a symlink, or a symlink under ``tests/`` points at it or at a
      directory above it (``_link_targets``);
    - it is test-tree Python (``TEST_CODE``) that is deleted, that the
      database tests' closure holds (``closure()``, which is
      ``quality_paths.database_modules``), or that is a helper outside
      ``APART_TREES`` (any file not named ``test_*.py``: helpers are what
      tests run by path). A test module in the closure is refused only
      when ``_importing_namer`` says why: the selection already runs it
      and the database tests importing it (``reach``, as for ``select``);
    - it is Python whose stem is a word of an import or a string in the
      source of a closure module or a test-tree helper (``_namer``);
    - its file name appears in a string of such a source, other than under
      another directory's name (``_elsewhere``).

    ``_namers`` lists those sources: not a helper of ``APART_TREES`` that
    none of the others names. Comments, docstrings, the names of functions
    and variables, and the top conftest's lists of test files
    (``COLLECTION_LISTS``) never count (``_code_names``). A path the sources
    only build from pieces (``"test_" + name``, a directory and a glob), or
    name only as a copy in another directory, is not seen.

    Returns each refused path with why, in diff order; None, which refuses
    them all, when the closure is unknown or a source cannot be read or
    parsed.
    """
    judged = [path for path in paths if not _matches(path, SYNC_OWN)]
    if not judged:
        return []
    loads = closure()
    if loads is None:
        return None
    try:
        sources = _namers(root, loads)
        links = _link_targets(root)
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    refused = []
    for path in judged:
        pure = PurePosixPath(path)
        test_code = _matches(path, TEST_CODE)
        if (root / path).is_symlink() or any(
            path == link or path.startswith(f"{link}/") for link in links
        ):
            refused.append(f"{path}, a symlink or a symlink's target")
        elif test_code and not (root / path).is_file():
            refused.append(f"{path}, a deleted test-tree file")
        elif test_code and path in loads:
            why = "which the database tests load"
            if pure.name.startswith("test_"):
                why = _importing_namer(sources, path, loads, reach)
            if why is not None:
                refused.append(f"{path}, {why}")
        elif (
            test_code
            and not pure.name.startswith("test_")
            and not path.startswith(APART_TREES)
        ):
            refused.append(f"{path}, a test-tree helper (tests may run it by path)")
        elif (namer := _namer(sources, path)) is not None:
            refused.append(f"{path}, which {namer} names")
    return refused


def carriers_only(own, event, count):
    """Return ``(skipped jobs, reason)``: may a pull request skip shard jobs?

    The one selection a pull request applies (#2844): when the own-diff
    refined decision (``decide_shadow``'s ``own["refined"]``) is a subset
    that selects nothing (``empty_selection``), and the own diff changes no
    Python or help topic under ``src/`` (``APPLY_BLOCKERS``) and no
    template, only the
    carrier shard jobs run: they hold the non-database baseline, beside
    their partitions' share of the empty selection. The other jobs are
    returned, by number, to be left out of the shard matrix; an empty list
    keeps every job, and the reason says why. Only ``APPLY_EVENT`` applies
    it, so a push or a dispatch never does.

    Two more refusals keep paths the selector may have misjudged (#2844
    reviews 1 and 2, and the fix's verification): a path that is quoted
    (it starts with '"', as git's C-quoting does, which ``diff_paths``
    turns off) or unprintable, which no pattern can be trusted to match;
    and a path the database tests may load, run or read by a name or path
    the refined rules do not follow (``refused_paths``, from
    ``path_refusals``; also when unknown), whose empty selection proves
    nothing.
    """
    if event != APPLY_EVENT:
        return [], f"not a {APPLY_EVENT} run ({event or 'no event'})"
    if own is None:
        return [], "no own-diff decision was made"
    selection = own["refined"][0]
    if selection is None:
        return [], "the own-diff decision is all"
    if not empty_selection(selection):
        return [], (
            f"the own-diff selection is not empty ({len(selection['tests']):,} "
            f"mapped tests, {len(selection['files']):,} test files, unmapped "
            f"sql_rules tests {'included' if selection['sql_rules'] else 'skipped'})"
        )
    paths = own.get("paths")
    if not paths:
        return [], "the own diff lists no paths"
    for path in paths:
        if path.startswith('"') or not path.isprintable():
            return [], f"the own diff lists {path!r}, a quoted or unprintable path"
        if _matches(path, APPLY_BLOCKERS):
            kind = "Python under src/" if path.endswith(".py") else "a help topic"
            return [], f"the own diff changes {path}, {kind}"
        if _template_file(path):
            return [], f"the own diff changes {path}, a template"
    refused = own.get("refused_paths")
    if refused is None:
        return [], "cannot tell which changed files the database tests load or name"
    if refused:
        return [], f"the own diff changes {refused[0]}"
    light, jobs = carriers(count), job_count(count)
    if light >= jobs:
        return [], "every shard job carries the non-database baseline"
    return list(range(light + 1, jobs + 1)), (
        "the pull request's own diff selects no database test and changes "
        "no Python under src/ and no template"
    )


def apply_message(skipped, reason, count):
    """The ``CI_DATABASE_APPLY`` line: which shard jobs run, and why."""
    if not skipped:
        return f"{APPLY_LINE} whole group: {reason}; every shard job runs"
    light = carriers(count)
    left = f"{skipped[0]}-{skipped[-1]}" if len(skipped) > 1 else f"{skipped[0]}"
    return (
        f"{APPLY_LINE} carriers only: {reason}, so only shard jobs 1-{light} "
        f"(the non-database baseline) run and jobs {left} never start; "
        "complete pull-request evidence, never release evidence"
    )


def unseen_paths(own):
    """Why a selection proves nothing for the own diff's paths, or None.

    ``path_refusals`` lists the paths the refined rules cannot follow: a
    test-tree helper tests run by path (``fake_gmail_helper.py``), a file
    tests load or read by a name the import graph does not record, a
    deleted test-tree file, a symlink (#3081's reviews). No selection,
    empty or not, says anything about the tests such a path affects
    (#2844 review H1), so any of them outside ``src/``, an unknown list or
    a quoted or unprintable path (which no pattern can be trusted to
    match) runs the whole group. A refused path under ``src/`` does not:
    ``path_refusals`` refuses most of them only because test sources
    happen to name their stems, and coverage and the template map judge
    them.
    """
    paths, refused = own.get("paths"), own.get("refused_paths")
    if paths is None or refused is None:
        return "cannot tell which changed files the database tests load or name"
    for path in paths:
        if path.startswith('"') or not path.isprintable():
            return f"the own diff lists {path!r}, a quoted or unprintable path"
    # Each refusal starts with its path, then ", " and why.
    outside = next((item for item in refused if not item.startswith("src/")), None)
    return None if outside is None else f"the own diff changes {outside}"


def unknown_seconds(root, selection):
    """Estimated seconds of the selected test files the map knows no test of.

    A pull request that adds a database test file, or renames one (a
    delete and an add), runs every test in it, but the map knows none of
    them, so ``known_selected`` cannot size them (#2844 reviews, L2). Each
    test function in such a file counts once at its ``estimated_seconds``;
    parametrized cases count once too, which the partition target's margin
    covers. A file that cannot be read or parsed counts nothing: its
    collection fails the shard, which is red, never falsely green.
    """
    known = {node.split("::", 1)[0] for node in selection["known"]}
    total = 0
    for name in sorted(set(selection["files"]) - known):
        try:
            tree = ast.parse((Path(root) / name).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        total += sum(
            estimated_seconds(f"{name}::{node.name}")
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test")
        )
    return total


def apply_decision(own, event, count, head_ref=None, all_database=False, root=None):
    """What a ready pull request runs of the database group (#2844).

    The own diff's template-aware decision (``decide_shadow``'s
    ``own["template"]``) applies, with the whole group wherever that rule
    runs it, and also for any event but ``APPLY_EVENT`` (a push, every
    dispatch, so main, the nightly run and release evidence), a head branch
    in ``WHOLE_GROUP_BRANCHES``, or a pull request carrying
    ``ALL_DATABASE_LABEL``. So does an own diff with a path no selection
    can speak for (``unseen_paths``), empty selection or not. A selection
    runs in as few shard jobs as it needs: an empty one ``carriers_only``
    accepts in the carrier jobs alone, as before; any other at the
    partition count ``selected_count`` gives for its known tests' estimated
    seconds, plus, given the checkout ``root``, those of the selected test
    files the map knows nothing of (``unknown_seconds``), in that count's
    jobs.

    Returns a dict: ``selection`` (None for the whole group; else the
    selection with its partition ``count`` added, so the shards can check
    it), ``count`` (the partitions the shards run), ``jobs`` (how many
    shard jobs run), ``skipped`` (the shard jobs, by number, left out of
    the matrix) and ``reason``.
    """

    def whole(reason):
        """The whole group, every shard job, and why."""
        return {
            "selection": None,
            "count": count,
            "jobs": job_count(count),
            "skipped": [],
            "reason": reason,
        }

    if event != APPLY_EVENT:
        return whole(f"not a {APPLY_EVENT} run ({event or 'no event'})")
    if head_ref and _matches(head_ref, WHOLE_GROUP_BRANCHES):
        return whole(f"{head_ref} is a release-train or landing branch")
    if all_database:
        return whole(f"the pull request carries the {ALL_DATABASE_LABEL!r} label")
    if own is None or own.get("template") is None:
        return whole("no own-diff template-aware decision was made")
    selection, reason = own["template"]
    if selection is None:
        return whole(reason)
    if doubt := unseen_paths(own):
        return whole(doubt)
    if empty_selection(selection) and carriers_only(own, event, count)[0]:
        used, running = count, carriers(count)
    else:
        seconds = _size(known_selected(selection))["seconds"]
        if root is not None:
            seconds += unknown_seconds(root, selection)
        used = selected_count(seconds, count)
        running = job_count(used)
    return {
        "selection": {**selection, "count": used},
        "count": used,
        "jobs": running,
        "skipped": list(range(running + 1, job_count(count) + 1)),
        "reason": reason,
    }


def skip_value(jobs):
    """The ``database_skip_jobs`` output for the shard jobs left out: the
    matrix's exclude entries, ``[{"job":3},...]``, which the
    ``stewardship-postgresql`` gate checks exactly."""
    return json.dumps([{"job": job} for job in jobs], separators=(",", ":"))


def applied_message(decision):
    """The ``CI_DATABASE_APPLY`` line of ``apply_decision``'s decision.

    ``subset: N of M tests, J jobs; ...`` or ``all: reason; ...``, which
    tools/ci/pr_ready.py reports and checks against the shard jobs that ran.
    """
    selection = decision["selection"]
    if selection is None:
        return f"{APPLY_LINE} all: {decision['reason']}; every shard job runs"
    skipped = decision["skipped"]
    left = (
        f"jobs {skipped[0]}-{skipped[-1]} never start"
        if len(skipped) > 1
        else f"job {skipped[0]} never starts"
        if skipped
        else "no job is left out"
    )
    return (
        f"{APPLY_LINE} subset: {len(known_selected(selection)):,} of "
        f"{len(selection['known']):,} tests, {decision['jobs']} jobs ({left}); "
        f"{decision['reason']}; complete pull-request evidence, never release "
        "evidence"
    )


def failed_tests(directory):
    """The database tests the partitions under ``directory`` recorded failing.

    Each database run appends a failed phase's node ID to the sidecar beside
    its receipt (``quality_pytest.failures_path``: ``tests.json.failed``) as
    it happens, so a run stopped at its deadline still names its failures.
    """
    return sorted(
        {
            line.strip()
            for path in sorted(Path(directory).glob("partition-*/tests.json.failed"))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
    )


def misses(failed, selection):
    """The failed tests a (shadow) selection would not have run.

    A test the map did not know counts as selected, ``sql_rules`` or not:
    good enough for a measurement, and it never invents a miss.
    """
    return [node for node in failed if not chosen(node, False, selection)]


def report_misses(directory, path, token=SHADOW_LINE, label="shadow"):
    """Return the log and summary lines comparing failures with a selection.

    ``token`` and ``label`` name the selection: the map-commit shadow one
    by default, or the own-diff one (``SHADOW_OWN_LINE``), or a
    template-aware one. The last line
    is the count, for the job summary. ``write_shadow`` writes a selection
    only when its decision was ``subset``, so a selection missing beside
    the artifact's report means that decision was ``all``.

    When the selection's template rule judged changed templates, each miss
    line ends in `` template``: the miss may be the template rule's (a
    render the record did not credit), not coverage's, and is explained
    apart from coverage misses. Likewise `` module`` when its module rule
    judged changed files (a changed name read where the rule cannot see).
    """
    failed = failed_tests(directory)
    if not failed:
        return [f"{token} misses: no failed database test was recorded"]
    path = Path(path)
    if not path.exists() and (path.parent / SHADOW_REPORT).is_file():
        return [f"{token} misses: decision was all"]
    try:
        selection = load_selection(path)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [f"{token} misses: no {label} selection to compare ({error})"]
    missed = misses(failed, selection)
    blame = "".join(
        f" {word}"
        for key, word in (("templates", "template"), ("modules", "module"))
        if selection[key]
    )
    lines = [f"{token}_MISS {node}{blame}" for node in missed]
    lines.append(
        f"{token} misses: {len(missed):,} of {len(failed):,} failed "
        f"database tests fall outside the {label} selection"
        + (" (would-be misses: explain each before enabling)" if missed else "")
    )
    return lines


def _append(path, lines):
    """Append lines to a GitHub output or summary file, when one is named."""
    if path is not None and lines:
        with path.open("a", encoding="utf-8") as stream:
            stream.write("".join(f"{line}\n" for line in lines))


def main(argv=None):
    """Select database tests, report the shadow selection, or check misses.

    Selecting writes the selection file and ``database_selection=subset|all``,
    unless ``--shadow`` asks only to report. ``--report`` writes the shadow
    report directory and ``database_shadow=subset|all``, and under
    ``--shadow`` also the own-diff decision's ``database_shadow_own``.
    Under ``--shadow`` it also writes the template-aware decisions'
    ``database_shadow_template`` and ``database_shadow_own_template``
    (#2844 step 2), and the module-aware decision's
    ``database_shadow_own_module`` (proposal 4). ``--misses`` compares a
    shard's failed tests with ``--shadow-selection`` (and
    ``--own-selection``, ``--template-selection``,
    ``--own-template-selection`` and ``--own-module-selection``, when
    given) instead.

    ``--apply`` (with ``--shadow``, on a pull request only) applies the
    own diff's template-aware decision (``apply_decision``) while
    ``APPLY_PULL_REQUESTS`` is on: a selection writes the selection file,
    ``database_selection=subset``, ``database_count`` (the partitions the
    shards run) and, when jobs are left out, ``database_skip_jobs`` (the
    shard matrix's exclude entries); the whole group writes none of them.
    Either way it logs the ``CI_DATABASE_APPLY`` line (``applied_message``),
    and the applied decision's own shadow line is left out: shadow lines
    report only rules not applied. ``--all-database true`` says the pull
    request carries ``ALL_DATABASE_LABEL``. With the switch off, ``--apply``
    is ``--apply-empty``: only the empty own-diff selection applies
    (``carriers_only``), writing that selection,
    ``database_selection=subset`` and ``database_skip_jobs``, and the
    ``CI_DATABASE_APPLY`` line says whether it applied and why.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int)
    parser.add_argument("--map-directory", type=Path)
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--shadow",
        action="store_true",
        help="report the selection only; the whole group still runs (#2844)",
    )
    parser.add_argument(
        "--refine",
        action="store_true",
        help="apply the refined rules rather than the strict ones",
    )
    parser.add_argument(
        "--apply-empty",
        action="store_true",
        help=(
            "with --shadow, on a pull request: apply an empty own-diff "
            "selection, so only the carrier shard jobs run (#2844)"
        ),
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "with --shadow, on a pull request: apply the own diff's "
            "template-aware selection in as few shard jobs as it needs (#2844)"
        ),
    )
    parser.add_argument(
        "--all-database",
        choices=("true", "false"),
        default="false",
        help=f"whether the pull request carries the {ALL_DATABASE_LABEL!r} label",
    )
    parser.add_argument("--misses", type=Path, help="a shard's partitions")
    parser.add_argument("--shadow-selection", type=Path)
    parser.add_argument("--own-selection", type=Path, help="the own-diff selection")
    parser.add_argument(
        "--template-selection", type=Path, help="the template-aware selection"
    )
    parser.add_argument(
        "--own-template-selection",
        type=Path,
        help="the own diff's template-aware selection",
    )
    parser.add_argument(
        "--own-module-selection",
        type=Path,
        help="the own diff's module-aware selection",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    if args.misses is not None:
        if args.shadow_selection is None:
            parser.error("--misses needs --shadow-selection")
        blocks = [report_misses(args.misses, args.shadow_selection)]
        for path, token, label in (
            (args.own_selection, SHADOW_OWN_LINE, "own-diff"),
            (args.template_selection, SHADOW_TEMPLATE_LINE, "template-aware"),
            (
                args.own_template_selection,
                SHADOW_OWN_TEMPLATE_LINE,
                "own-diff template-aware",
            ),
            (
                args.own_module_selection,
                SHADOW_OWN_MODULE_LINE,
                "own-diff module-aware",
            ),
        ):
            if path is not None:
                blocks.append(report_misses(args.misses, path, token, label))
        print("\n".join(line for block in blocks for line in block))
        _append(args.summary, [block[-1] for block in blocks])
        return 0
    applying = args.apply or args.apply_empty
    if None in (args.count, args.map_directory) or (
        args.selection is None and (applying or not args.shadow)
    ):
        parser.error("selecting needs --count, --map-directory and --selection")
    if applying and not args.shadow:
        # Only a shadow run makes the own-diff decision it applies.
        parser.error("--apply and --apply-empty need --shadow")
    # The one switch (APPLY_PULL_REQUESTS): off, --apply is --apply-empty.
    switched = args.apply and APPLY_PULL_REQUESTS
    start = time.monotonic()
    budget = SHADOW_BUDGET_SECONDS if args.shadow else BUDGET_SECONDS
    # Only a shadow run makes the own-diff decision, so an affected
    # dispatch's applied selection and its timing stay as they were.
    strict, refined, found, own, template = decide_shadow(
        Path.cwd(),
        args.map_directory,
        args.count,
        tool=bounded(run_tool, budget),
        own=args.shadow,
        base_ref=os.environ.get("GITHUB_BASE_REF"),
    )
    total = time.monotonic() - start
    # Each decision is judged by the time it finished, in decide_shadow's
    # order: the map-commit decisions, the own diff's, the template-aware
    # ones, then the module-aware one (at ``total``).
    templated_at = total - (own.get("module_seconds", 0) if own else 0)
    own_at = templated_at - (template["seconds"] if template else 0)
    elapsed = own_at - (own["seconds"] if own else 0)
    if args.shadow and refined[0] is None and elapsed >= budget:
        # Say plainly that the shadow gave up, not that the change needs
        # every test; the real run is unaffected either way.
        refined = (
            None,
            f"shadow skipped: its {budget} s budget was spent; {refined[1]}",
        )
    skipped = f"shadow skipped: its {budget} s budget was spent; "
    if own and own["refined"][0] is None and own_at >= budget:
        own["refined"] = (None, skipped + own["refined"][1])
    # The template-aware decisions come last but one, so they are likelier
    # to meet a spent budget; they say so the same way.
    late = templated_at >= budget
    if template and template["decision"][0] is None and late:
        template["decision"] = (None, skipped + template["decision"][1])
    if own and own.get("template") and own["template"][0] is None and late:
        own["template"] = (None, skipped + own["template"][1])
    if own and own.get("module") and own["module"][0] is None and total >= budget:
        own["module"] = (None, skipped + own["module"][1])
    outputs, messages = [], []
    if not args.shadow:
        selection, reason = refined if args.refine else strict
        if selection is not None:
            args.selection.write_text(json.dumps(selection), encoding="utf-8")
        outputs.append(f"database_selection={'all' if selection is None else 'subset'}")
        messages.append(
            f"Database tests: {'whole group' if selection is None else 'selected'}; "
            f"{reason}"
        )
    if args.report is not None:
        report = shadow_report(
            strict, refined, args.count, elapsed, found, own, template
        )
        try:
            templates, template_lines = _template_outputs(report, own, template)
        except Exception as error:
            # As in shadow_report: a template-aware failure while reporting
            # degrades both to "template rule error", and the decisions
            # before them keep their outputs and artifact.
            template_failed(error, own, template)
            report = shadow_report(
                strict, refined, args.count, elapsed, found, own, template
            )
            templates, template_lines = _template_outputs(report, own, template)
        try:
            module, module_lines = _module_outputs(report, own)
        except Exception as error:
            # Likewise for the module-aware decision alone.
            module_failed(error, own)
            report = shadow_report(
                strict, refined, args.count, elapsed, found, own, template
            )
            module, module_lines = _module_outputs(report, own)
        own_selection = own["refined"][0] if own else None
        write_shadow(args.report, report, refined[0], own_selection, templates, module)
        outputs.append(f"database_shadow={report['decision']}")
        messages.append(shadow_message(report))
        if own is not None:
            outputs.append(f"database_shadow_own={report['own']['decision']}")
            messages.append(own_message(report))
        if switched:
            # The applied decision is reported by its CI_DATABASE_APPLY
            # line, not as a shadow (#2844).
            template_lines = (
                [
                    line
                    for line in template_lines[0]
                    if not line.startswith("database_shadow_own_template=")
                ],
                [
                    line
                    for line in template_lines[1]
                    if not line.startswith(f"{SHADOW_OWN_TEMPLATE_LINE} ")
                ],
            )
        outputs.extend(template_lines[0] + module_lines[0])
        messages.extend(template_lines[1] + module_lines[1])
    skipped, applied = [], False
    if switched:
        decision = apply_decision(
            own,
            os.environ.get("GITHUB_EVENT_NAME"),
            args.count,
            os.environ.get("GITHUB_HEAD_REF"),
            args.all_database == "true",
            Path.cwd(),
        )
        if decision["selection"] is not None:
            # The selection file first: if writing it fails, no output
            # names a selection and every shard job runs.
            args.selection.write_text(
                json.dumps(decision["selection"]), encoding="utf-8"
            )
            outputs += [
                "database_selection=subset",
                f"database_count={decision['count']}",
            ]
            if decision["skipped"]:
                outputs.append(f"database_skip_jobs={skip_value(decision['skipped'])}")
            applied = True
        messages.append(applied_message(decision))
    elif applying:
        skipped, why = carriers_only(
            own, os.environ.get("GITHUB_EVENT_NAME"), args.count
        )
        if skipped and not empty_selection(own["refined"][0]):
            # carriers_only checks this already. Checked again where the
            # file is written, so no later change here can leave shard jobs
            # out beside a selection that names tests: partitions 3 and up
            # would hold some of them, and they would never run (#2844
            # review 2).
            skipped, why = (
                [],
                ("selector fault: shard jobs left out of a non-empty selection"),
            )
        if skipped:
            # The selection file first: if writing it fails, no output
            # names a selection and every shard job runs.
            args.selection.write_text(json.dumps(own["refined"][0]), encoding="utf-8")
            # The count too: the stewardship-postgresql gate checks the
            # jobs left out against it, and refuses an empty one (#2844
            # reviews, M1). The shards already default to it.
            outputs += [
                "database_selection=subset",
                f"database_count={args.count}",
                f"database_skip_jobs={skip_value(skipped)}",
            ]
        messages.append(apply_message(skipped, why, args.count))
    if args.shadow and args.report is not None:
        if switched:
            messages.append(
                "Database tests: the own diff's template-aware selection applies "
                "(#2844); the shadow decisions above are only reported."
                if applied
                else "Database tests: every database test runs (#2844); the shadow "
                "decisions above are only reported."
            )
        else:
            messages.append(
                "Database tests: the empty own-diff selection applies (#2844); the "
                "shadow decisions above are only reported."
                if skipped
                else "Database tests: shadow only (#2844); every database test "
                "still runs."
            )
    print("\n".join([*outputs, *messages]))
    # Outputs before the summary: a failure only before the outputs are
    # written leaves them empty (every shard job runs); a failed summary
    # write after them fails the step with a consistent decision set.
    _append(args.output, outputs)
    _append(args.summary, messages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
