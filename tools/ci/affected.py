#!/usr/bin/env python3
"""Decide, per product, which CI job groups a change's paths can affect.

ParishKit ships three products from one repository, Stewardship, Sync
(docs/specs/sync/spec.md, "CI and release", #2207) and Statements
(docs/specs/statements/spec.md, #3413). Every changed path belongs to one of
five kinds (``product_of``):

- ``sync``, ``stewardship`` or ``statements``: code and tests only that
  product uses;
- ``shared``: ``src/parishkit`` outside the product packages, and the
  top-level ``tests/*.py`` files;
- ``infrastructure``: everything else (workflows, packaging, requirements,
  tools, documentation, ...).

``affects(product, path)`` says whether a path can change what a product's
CI observes: its own paths, shared paths and infrastructure can; another
product's paths cannot, because the import-boundary test
(tests/test_import_boundary.py) keeps the products from importing each
other, and tests/conftest.py runs each product's tests in its own process.
Six deliberate exceptions, which both runs collect, read Stewardship's
files: tests/test_browser_pins.py reads tests/stewardship/browser/
package*.json to keep the products' axe-core pins equal (#2458),
tests/test_browser_floor.py reads every product's stylesheets to hold them
to the browser floor (UI-B-001, #2660), tests/test_prototypes.py checks
both products' UI prototypes under docs/specs (#2617),
tests/test_ui_irreversible_caution.py and tests/test_ui_duid_wording.py
read every product's templates and sources (UI-R-024, #3050; UI-R-050,
#3233), and tests/test_host_cosign_pins.py reads both products' cosign
pins (#3526), and Sync's rule for a public name beside the shared one
(#3655). A
Stewardship-only change there skips Sync's run but cannot slip through:
Stewardship's own run collects the same tests, so keep them collected in
both runs.
The predicate uses the path alone and the standard library only, so
tools/stewardship-ops/release_evidence.py can load this file by path under
a bare runner Python (#2208).

CI's decision (``decide``, run by ci.yml's ``decide`` job, #3334) wraps
``parishkit.stewardship.quality_paths`` rather than copying it. Stewardship's
heavy groups (``GROUPS``) come from that module over exactly the paths that
can affect Stewardship but Sync's own documentation (``stewardship_needs``,
#2860), which for a change with no such paths is every path, so
Stewardship's decisions are those it made before Sync existed. A Sync-only
change has no such path, and skips Stewardship's groups and its ``validate``
steps (the ``stewardship`` output). Sync's documentation is narrowed out
inside ``decide_paths`` only, like Sync's outputs below, so release
evidence is unchanged. Sync's three outputs narrow further
than ``affects`` does (#2665), inside ``decide_paths`` only, so release
evidence, which reads ``product_of`` and ``affects``, is unchanged:

- ``sync`` runs Sync's tests (sync-tests, sync-process, sync-podman) for
  its own paths and infrastructure, and for shared Python only when Sync's
  static import closure (``sync_modules``) reaches the module. Docs no Sync
  test reads (``sync_docs_safe``) run none of it.
- ``sync_browser`` runs the browser shards (sync-browser-engine,
  sync-browser) only for what Sync's web UI or its browser tests can see:
  Python their own import closure (``sync_browser_modules``) reaches, host
  tooling included once anything they load imports it, and non-Python
  paths but docs, Sync's host tooling and the image-only inputs
  (``sync_browser_needs``). Host tooling and tests-only changes skip them.
- ``sync_image`` (#2209) runs Sync's image job whenever ``sync_browser``
  does, for the image-only inputs, and for any other path Sync's image
  ships (``image_ships``, read from deploy/sync/Dockerfile.dockerignore
  itself), such as shared Python outside Sync's closure, which changes the
  image without changing Sync's tests. Sync's host package runs it too
  (``SYNC_HOST_IMAGE``, #2225 task 6.1): the image's build stage runs its
  build tool and ships the host command's zipapp, which packs the rest of
  the package and the shared one (``parishkit.hosttools``, #3521). Only
  the host tooling's tests (tests/sync/host, tests/hosttools) are left
  out (#2665 narrows #2209 there): nothing in the image runs them.

One output narrows validate itself: ``baseline`` is Stewardship's output
but false for a release pull request's change alone (``release_only``,
#3334), and so for a jobs=affected dispatch of its branch too, which
decide classifies the same way. Such a change sets version numbers and
adds changelog text, which neither compose-core nor the complete
non-database suite reads, so it runs no Stewardship group, and validate
runs only the tests that read those files instead of its fast contracts
and its half of that suite, and stewardship-baseline, the other half, is
skipped (#3573). Release evidence never reads it, and refuses a
jobs=affected run as evidence anyway: only a jobs=all dispatch counts.

Every ``sync_browser`` path is also a ``sync`` path. As in quality_paths,
every rule errs toward running: an unknown event, a failed diff, an empty
diff, an unparsable module or a deleted shared module runs the group.

Statements, a desktop app, has one output, ``statements``: its tests,
builds and releases run in its own workflow, statements.yml, which runs for
its paths alone. So a change to its paths alone runs no group of either
other product. ``statements`` runs only validate's shared tests that read
Statements' files, when no Stewardship step runs them anyway (#3413). It
imports no shared code (tests/test_import_boundary.py), so shared paths
never need it.
"""

import argparse
import ast
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

PRODUCTS = ("stewardship", "sync", "statements")
KINDS = (*PRODUCTS, "shared", "infrastructure")

# fnmatchcase's "*" also matches "/", so "dir/*" covers a whole subtree.
# Paths one product alone uses, checked before SHARED. Stewardship's list
# only spares Sync's tests (Stewardship's own groups come from quality_paths
# for every non-Sync path), so it names just what Sync's run cannot read.
OWNED = {
    "sync": (
        "src/parishkit/sync/*",
        "tests/sync/*",
        # Sync's image (#2209): its Dockerfile, ignore file, Caddy pin,
        # Caddyfile and smoke test, and the locks only that image installs.
        # Stewardship's image and runs read none of them, so a Sync lock or
        # Caddy bump does not run Stewardship's groups.
        "deploy/sync/*",
        "requirements/sync.txt",
        "requirements/sync-build.*",
        # Measures Sync's memory by hand (#2214): no job runs it.
        "tools/sync-memory/*",
    ),
    "stewardship": (
        "src/parishkit/stewardship/*",
        "tests/stewardship/*",
        "deploy/stewardship/*",
        # Stewardship's image policy (#3334), edited by every migration. Sync's
        # image reads SYNC_IMAGE_IGNORE instead, and no other Sync job reads
        # it (tests/sync/test_ci_scope.py). Release evidence still asks for a
        # fresh run of both products: the file is under no PRODUCT_ROOTS.
        ".dockerignore",
        "docs/specs/stewardship/*",
        "docs/plans/stewardship/*",
        "docs/guides/stewardship-*",
        # requirements/browser.* is not listed here or under Sync: both
        # products' browser jobs install it (#2458, renamed in #2463), so
        # it is infrastructure.
        "scripts/pk-stewardship/*",
        "tools/stewardship-*",
    ),
    # Statements (#3413): its package, tests, spec and own workflow, which
    # no other product's job reads.
    "statements": (
        "src/parishkit/statements/*",
        "tests/statements/*",
        "docs/specs/statements/*",
        ".github/workflows/statements.yml",
        # The lock only statements.yml installs, and its input.
        "requirements/statements.*",
    ),
}
SHARED = ("src/parishkit/*", "tests/*.py")

# Stewardship's heavy job groups (quality_paths.GROUPS), then the switches
# for each product's validate steps. Kept here so this module stays importable
# without quality_paths and its PyYAML dependency.
GROUPS = ("postgresql", "browser", "compose", "operational")
OUTPUTS = (
    *GROUPS,
    "stewardship",
    "sync",
    "sync_browser",
    "sync_image",
    "baseline",
    "statements",
)
# The outputs each product's CI work follows. Statements' own workflow does
# its work; its output only runs validate's shared tests of its files.
PRODUCT_OUTPUTS = {
    "stewardship": ("stewardship", "baseline", *GROUPS),
    "sync": ("sync", "sync_browser", "sync_image"),
    "statements": ("statements",),
}

# Documentation Sync's run reads (#2665), which runs Sync's tests (never its
# browser shards or image: neither reads docs/): the UI prototypes
# tests/sync/test_prototype_family_*.py and tests/test_prototypes.py check,
# the UI conventions spec tests/test_browser_floor.py reads, and the
# host-tooling spec and deployment tasks whose installer commands (the
# copy, its checksum check and the run) tests/sync/host/test_installer.py
# holds to installer.checked_run (#2225), and the deployment spec, whose
# table of the image's commands tests/sync/host/test_calls.py holds to what
# the host asks.
# tests/sync/test_ci_scope.py (run by sync-tests) fails when a module
# Sync's run loads names any other docs/ path. (tests/test_prototypes.py
# also reads Stewardship's prototypes; Stewardship's run collects it too,
# as the module docstring says.)
SYNC_READS_DOCS = (
    "docs/specs/sync/ui/prototypes/*",
    "docs/specs/ui-conventions/spec.md",
    "docs/specs/sync/host-tooling/spec.md",
    "docs/specs/sync/deployment/spec.md",
    "docs/specs/sync/deployment/tasks.md",
)
# Root files no Sync job reads, like the documentation below. README.md is
# the package's long description, so Sync's image ships it, and
# image_ships still runs the image job for it.
SYNC_DOCS_ROOT_FILES = ("README.md", "CLAUDE.md", "AGENTS.md")
# Documentation under docs/ that no Sync job reads (#2665, which ends the
# runs every Sync job made for a Markdown change, #2814's review N3).
# Other files under docs/ (images, prototypes elsewhere) still run Sync's
# tests, but never its browser shards or image.
#
# This is deliberately not release_evidence.py's docs_safe(), which the
# issue's 2026-12-04 note suggested reusing. That predicate answers a
# different question, whether a path can change what any product's full
# run built or tested, so it leaves out YAML under docs/ (Stewardship's
# tests read docs/development/*.yaml) and README.md (both images ship it).
# This one answers whether any Sync job reads the path, which the approved
# design (Sync PM, 2026-12-07) settles as below; the image's own rules
# still run sync-image for README.md. Do not align either list with the
# other.
SYNC_DOCS_SUFFIXES = (".md", ".yaml", ".yml")
# Sync's own documentation, which runs no Stewardship validate step or group
# (#2860), in the same pattern form as OWNED's Stewardship docs entries.
# The one test Stewardship's run collects that reads any of it is
# tests/test_prototypes.py (Sync's prototypes), which Sync's run collects
# too, and SYNC_READS_DOCS runs Sync's tests for those prototypes, as for
# the shared tests the module docstring names. test_ci_affected.py fails
# when a Python file outside Sync's trees names these paths in strings, or
# names a docs/ root itself, until reviewed; a reader that builds its path
# some other way is caught only by the nightly full run. Not in OWNED:
# product_of and affects stay as they were, so release evidence, which
# reads them, still asks a full Stewardship run again for a non-Markdown
# change here (Administrator, #2208).
SYNC_DOCS = ("docs/specs/sync/*", "docs/plans/sync/*", "docs/guides/sync-*")
# The commit message check's pinned commitlint, configuration and samples
# (#3241), which only CI's commits job (run on every pull request whatever
# its paths) and validate's tests/test_commitlint.py read: they run none of
# Sync's jobs, and quality_paths.COMMIT_CHECK, which tests hold equal, runs
# none of Stewardship's groups. Not in OWNED, like SYNC_DOCS: product_of
# and affects stay as they were, so release evidence is unchanged.
# Stewardship's whole-install test (#3688) is here for the same reason: its
# own workflow runs it, and validate has its unit test. So is the run by hand
# of chosen test files (#4408).
COMMIT_CHECK = (
    "tools/ci/commitlint/*",
    ".github/workflows/stewardship-install.yml",
    "tools/ci/stewardship_install_e2e.py",
    ".github/workflows/stewardship-chosen-tests.yml",
    "tools/ci/chosen_tests.py",
)
# What a Release Please pull request changes besides its changelog under
# docs/ (#3241): its record of the released versions, and each product's
# version file. validate's tests/test_release_please.py holds them to
# nothing but version numbers, so such a change runs no heavy job of either
# product (quality_paths.RELEASE_FILES, which tests hold equal), and release
# evidence from before it still counts (release_evidence.py's ignorable()).
# Exact paths, never patterns: this list is part of the evidence rule.
RELEASE_FILES = (
    ".release-please-manifest.json",
    "src/parishkit/stewardship/version.py",
    "src/parishkit/sync/version.py",
    "src/parishkit/statements/version.py",
)
# The changelogs Release Please writes beside them (each package's
# changelog-path in .github/release-please/, which tests/test_ci_affected.py
# holds equal). Documentation to every other rule here; only release_only
# names them.
RELEASE_CHANGELOGS = (
    "docs/changelog/stewardship.md",
    "docs/changelog/sync.md",
    "docs/changelog/statements.md",
)
# Sync's host tooling (#2225): run on the host as zipapps under the host's
# own Python, never by Sync's web application, and built from Sync's host
# package and the shared one every product's host tools are built from
# (parishkit.hosttools, #3521), with their tests. Its changes run Sync's
# tests. No browser root lies here, so host Python reaches the browser
# closure only if something the browser jobs load imports it, and then
# runs the browsers like any other module they load; its non-Python files
# never do.
SYNC_HOST = (
    *("src/parishkit/sync/host/*", "src/parishkit/hosttools/*"),
    *("tests/sync/host/*", "tests/hosttools/*"),
)
# What of it Sync's image job reads (#2225 task 6.1): the image's build
# stage runs Sync's tools.py, which has the shared build.py pack runtime.py
# and the modules of both packages into the host command's zipapp
# (tools.TOOLS), and the image ships that zipapp, which tests/sync/image
# checks byte for byte. A change to any of them can break the image build
# or that check, so it runs the image job. The whole packages, not a list:
# a module the zipapp comes to carry needs no change here
# (tests/sync/test_ci_scope.py ties the zipapp's files to this rule). Their
# tests stay out: the image runs none of them.
SYNC_HOST_IMAGE = ("src/parishkit/sync/host/*", "src/parishkit/hosttools/*")
# Inputs only Sync's image job reads: deploy/sync (the Dockerfile, its
# ignore file, Caddy, the smoke test, the host units the image carries),
# the two locks only the image installs, and the built-image tests, which
# only sync-image collects (tests/sync/image, #2665 review B1). The browser
# jobs read none of them. They run Sync's tests (Sync owns them) and its
# image job. tests/sync/test_ci_scope.py checks that every Sync job's own
# test directory runs that job.
SYNC_IMAGE_INPUTS = (
    "deploy/sync/*",
    "requirements/sync.txt",
    "requirements/sync-build.*",
    "tests/sync/image/*",
)

# The build-context ignore file of Sync's image: what it lists as admitted is
# what the image can ship, so image_ships reads it rather than a copy here.
SYNC_IMAGE_IGNORE = "deploy/sync/Dockerfile.dockerignore"
# The ignore syntax image_rules understands: clean relative paths (no
# leading or trailing "/", no empty, "." or ".." segment: Docker cleans
# those first) of word characters, ".", "-" and "*", where "*" matches within
# a segment and "**" stands only as a whole segment. Anything else could
# mean something else to Docker, so such a file counts as shipping every
# path (image_rules returns None).
IGNORE_SEGMENT = re.compile(r"[\w.*-]+")

# Where Sync's import closure starts: everything its test run can load, which
# is all of the Sync package (Django may import any of it), Sync's tests, the
# shared host modules' tests (tests/hosttools, which both products' runs
# collect, #3521, #3526), the root conftest and the shared tests the Sync run names
# (SYNC_SHARED_TESTS in tests/conftest.py). pathlib glob patterns; "**" spans
# directories.
SYNC_ROOTS = (
    "src/parishkit/sync/**/*.py",
    "tests/sync/**/*.py",
    "tests/hosttools/**/*.py",
    "tests/conftest.py",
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
)
# Where the browser closure starts (#2665): what Sync's browser jobs
# (pytest tests/sync/browser) can load, which is the Sync package but its
# host tooling (the live server's Django may import any of it), the
# browser tests and the conftests above them. The browser pin and floor
# tests are not roots: sync-tests runs them, not the browser jobs.
SYNC_BROWSER_ROOTS = (
    "src/parishkit/sync/**/*.py",
    "tests/sync/browser/**/*.py",
    "tests/sync/conftest.py",
    "tests/conftest.py",
)

# A dotted module path in a string (a settings entry, a plugin name, an
# import_string() target) is followed like an import.
DOTTED = re.compile(r"(?:parishkit|tests)(?:\.\w+)+")
# Sync's tests also name their fake modules as "sync.fake_module...."
# (pytest puts tests/ on the path), so in files under tests/sync "sync."
# strings count too (#2665 review S2). Only there: elsewhere a bare "sync."
# string is no module path (the legacy pk_sync_ps_to_* tools' config keys,
# "sync.lists" and the like), and the import-boundary test, which reads
# imported_names too, would take it for shared code importing Sync.
SYNC_TESTS_DOTTED = re.compile(r"(?:parishkit|tests|sync)(?:\.\w+)+")
SYNC_TESTS = "tests/sync/"

# Where an imported name may live: the installed package, the repository
# root (``tests.…``), and tests/ itself, which pytest puts on the import path
# (so ``import helpers`` in a test reaches tests/helpers.py).
IMPORT_BASES = ("src", ".", "tests")

# The modules Django imports from a package it is given as an app
# (django.setup(), admin autodiscovery, template tag libraries, the test
# database's migrations, call_command() targets), which no import statement
# names.
APP_MODULES = (
    "apps.py",
    "models.py",
    "models/*.py",
    "admin.py",
    "templatetags/*.py",
    "migrations/*.py",
    "management/commands/*.py",
)


def matches(path, patterns):
    """Whether path matches any of the fnmatchcase patterns."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def product_of(path):
    """Return the kind of one repository-relative path (one of ``KINDS``)."""
    for product, patterns in OWNED.items():
        if any(fnmatchcase(path, pattern) for pattern in patterns):
            return product
    if any(fnmatchcase(path, pattern) for pattern in SHARED):
        return "shared"
    return "infrastructure"


def affects(product, path):
    """Whether a change at ``path`` can affect any of ``product``'s CI jobs.

    Only another product's own paths cannot. Release evidence relies on
    this staying a pure function of the path (#2208).
    """
    if product not in PRODUCTS:
        raise ValueError(f"unknown product {product!r}")
    return product_of(path) in (product, "shared", "infrastructure")


def module_files(root, name):
    """Return the repository files a dotted module name can load.

    That is the module and every parent package, under each of
    ``IMPORT_BASES``, plus a package's Django app modules (``APP_MODULES``),
    since a settings entry naming a package makes Django import them. Names
    outside the repository (the standard library, dependencies) match no
    file.
    """
    parts = name.split(".")
    files = []
    for end in range(1, len(parts) + 1):
        for base in IMPORT_BASES:
            stem = (root / base).joinpath(*parts[:end])
            package = stem / "__init__.py"
            if package.is_file():
                files.append(package)
                files.extend(
                    path for pattern in APP_MODULES for path in stem.glob(pattern)
                )
            if stem.with_suffix(".py").is_file():
                files.append(stem.with_suffix(".py"))
    return files


def imported_names(path, root):
    """List the dotted names one file imports or names as a module string.

    Relative imports resolve from the file's package (a package's
    ``__init__`` is its own package). ``from a import b`` yields both ``a``
    and ``a.b``, since ``b`` may be a module. Which strings count is
    DOTTED's, or SYNC_TESTS_DOTTED's under tests/sync.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = path.relative_to(root).with_suffix("").parts
    if package[0] == "src":
        package = package[1:]
    package = package[:-1]
    names = []
    relative = path.relative_to(root).as_posix()
    dotted = SYNC_TESTS_DOTTED if relative.startswith(SYNC_TESTS) else DOTTED
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package[: len(package) - node.level + 1]
                base = ".".join([*anchor, *([base] if base else [])])
            names.append(base)
            names.extend(f"{base}.{alias.name}" for alias in node.names)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and dotted.fullmatch(node.value)
        ):
            names.append(node.value)
    return names


def sync_modules(root):
    """Return repository-relative Python files Sync's test run can reach.

    Stewardship files are not followed: Sync's run never loads them (see the
    module docstring). Returns None when any file is unreadable or
    unparsable, or when no root exists, which runs Sync for every shared
    Python change.
    """
    return import_closure(root, SYNC_ROOTS)


def sync_browser_modules(root):
    """Return repository-relative Python files Sync's browser jobs can reach.

    As sync_modules, from SYNC_BROWSER_ROOTS, and with no root under
    SYNC_HOST: host tooling is in this closure only if something the
    browser jobs load imports it. None runs the browser jobs for every
    Python change.
    """
    return import_closure(root, SYNC_BROWSER_ROOTS, exclude=SYNC_HOST)


def import_closure(root, roots, exclude=()):
    """Return the repository-relative Python files reachable from roots.

    roots are pathlib glob patterns; a root matching ``exclude`` is not one,
    though it may still be reached. Stewardship files are never followed.
    None when any file is unreadable or unparsable, or when no root exists.
    """
    pending = [
        path
        for pattern in roots
        for path in root.glob(pattern)
        if not matches(path.relative_to(root).as_posix(), exclude)
    ]
    seen = set()
    try:
        while pending:
            path = pending.pop()
            relative = path.relative_to(root).as_posix()
            if path in seen or product_of(relative) == "stewardship":
                continue
            seen.add(path)
            for name in imported_names(path, root):
                pending.extend(module_files(root, name))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    return frozenset(path.relative_to(root).as_posix() for path in seen) or None


def image_rules(root):
    """Sync's image ignore rules as ``(keep, regex)`` pairs, in file order.

    ``keep`` is True for a "!" re-include. None when the file cannot be
    read or uses syntax beyond IGNORE_SEGMENT, so callers run the image job.
    """
    try:
        lines = (root / SYNC_IMAGE_IGNORE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    rules = []
    for line in lines:
        if not line or line.startswith("#"):
            continue
        pattern = line.removeprefix("!")
        # An empty segment is a leading, trailing or doubled "/".
        if any(
            not IGNORE_SEGMENT.fullmatch(segment)
            or segment in (".", "..")
            or ("**" in segment and segment != "**")
            for segment in pattern.split("/")
        ):
            return None
        text = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?")
        text = text.replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
        rules.append((line.startswith("!"), re.compile(text)))
    return rules


def image_ships(path, rules):
    """Whether Docker's build context for Sync's image admits ``path``.

    As Docker does, each rule is checked against the path and each of its
    parent directories, the last matching rule decides, and a path no rule
    matches is admitted. Unknown rules (None) admit everything.
    """
    if rules is None:
        return True
    parts = path.split("/")
    candidates = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    verdict = True
    for keep, regex in rules:
        if any(regex.fullmatch(candidate) for candidate in candidates):
            verdict = keep
    return verdict


def stewardship_needs(path):
    """Whether one changed path runs Stewardship's validate steps and groups.

    What can affect Stewardship (``affects``) but Sync's own documentation
    (SYNC_DOCS, #2860), which no Stewardship-only test reads. The shared
    host modules' tests are Stewardship's too: its run collects them, as
    Sync's does (tests/conftest.py, #3526).
    """
    return affects("stewardship", path) and not matches(path, SYNC_DOCS)


def sync_needs(path, reachable):
    """Whether one changed path needs Sync's tests.

    ``reachable`` is Sync's closure (``sync_modules``) or None when unknown.
    Documentation no Sync test reads never runs them (#2665); shared
    non-Python files (data, templates) and other infrastructure always do,
    since Sync's run is a short step, so doubt costs little. The commit
    message check's files (COMMIT_CHECK) and Release Please's (RELEASE_FILES)
    never run them either. Every host tooling path (SYNC_HOST) runs them,
    the shared package's too, reached or not (#3521): their rules (standard
    library only, the structural tests) read the whole package, so a shared
    module nothing imports yet is held to them as when it was Sync's own.
    """
    if sync_docs_safe(path) or matches(path, COMMIT_CHECK) or path in RELEASE_FILES:
        return False
    if matches(path, SYNC_HOST):
        return True
    kind = product_of(path)
    if kind == "shared" and path.endswith(".py"):
        return reachable is None or path in reachable
    return affects("sync", path)


def sync_docs_safe(path):
    """Whether no Sync job reads path: documentation (#2665).

    Markdown and YAML under docs/ and the root files of
    SYNC_DOCS_ROOT_FILES, except what Sync's run reads (SYNC_READS_DOCS).
    """
    if matches(path, SYNC_READS_DOCS):
        return False
    if path in SYNC_DOCS_ROOT_FILES:
        return True
    return path.startswith("docs/") and path.endswith(SYNC_DOCS_SUFFIXES)


def sync_browser_needs(path, closure):
    """Whether one changed path needs Sync's browser shards (#2665).

    ``closure`` is the browser closure (``sync_browser_modules``) or None
    when unknown. Sync's and shared Python run them when the closure
    reaches it, host tooling included (#2665 review S1: no host file is a
    root, so the closure holds one only once the browser jobs import it).
    Any other path does unless it is the other product's, documentation
    (nothing under docs/ reaches a browser), a non-Python file of Sync's
    host tooling, an image-only input, the commit message check's
    (COMMIT_CHECK) or Release Please's (RELEASE_FILES). Callers also
    require ``sync``.
    """
    if (
        path in RELEASE_FILES
        or not affects("sync", path)
        or path.startswith("docs/")
        or sync_docs_safe(path)
        or matches(path, SYNC_IMAGE_INPUTS)
        or matches(path, COMMIT_CHECK)
    ):
        return False
    if path.endswith(".py") and product_of(path) in ("sync", "shared"):
        return closure is None or path in closure
    return not matches(path, SYNC_HOST)


def sync_image_needs(path, rules):
    """Whether one changed path needs Sync's image job beyond the browser's.

    The image-only inputs, the host package the image's build stage builds
    the host command from (SYNC_HOST_IMAGE), and anything else the image
    ships (``rules`` from image_rules) but the host tooling's tests, which
    nothing in the image runs (#2665 narrows #2209's "anything it ships"
    there), and Release Please's files (RELEASE_FILES).
    """
    if path in RELEASE_FILES:
        return False
    if matches(path, SYNC_IMAGE_INPUTS) or matches(path, SYNC_HOST_IMAGE):
        return True
    return image_ships(path, rules) and not matches(path, SYNC_HOST)


def release_only(paths):
    """Whether a change is a Release Please pull request's alone (#3334).

    That is every path one of RELEASE_FILES or RELEASE_CHANGELOGS:
    tests/test_release_please.py holds the first to nothing but version
    numbers, and the changelogs are text. A change with any other path is
    not one, and is classified as before.
    """
    return bool(paths) and all(
        path in RELEASE_FILES or path in RELEASE_CHANGELOGS for path in paths
    )


def statements_release(paths):
    """Whether a change is Statements' release pull request's alone (#3413).

    That is a release_only change whose version file or changelog is
    Statements' and no other product's. Of Stewardship's steps only
    tests/test_release_please.py reads them, or the manifest beside them,
    and validate's Statements step runs it too (tests/test_ci_affected.py
    holds every such reader there). The manifest alone could be any
    product's, so it is not one. Statements' code beside its release files
    is not one either and runs the Stewardship steps, which only costs:
    Release Please alone edits those files.
    """
    own = ("src/parishkit/statements/version.py", "docs/changelog/statements.md")
    return (
        release_only(paths)
        and any(path in own for path in paths)
        and all(
            path in own or path == ".release-please-manifest.json" for path in paths
        )
    )


def deleted_too(closure, paths, root):
    """closure plus every changed path missing from the checkout.

    A deleted module's former importers cannot be traced in this tree, so a
    deleted path counts as reached. None stays None (unknown).
    """
    if closure is None:
        return None
    return closure | {path for path in paths if not (root / path).exists()}


def decide_paths(paths, root, stewardship_groups=None, workflow_base=None):
    """Return ``{output: must_run}`` for one change's known paths.

    ``stewardship_groups(paths, root)`` classifies the paths that need
    Stewardship's steps (``stewardship_needs``); it defaults to
    ``quality_paths.decide_paths`` (imported here, because it needs PyYAML),
    given ``workflow_base``, ci.yml's text at the diff's base, which lets a
    Sync-only ci.yml change skip the PostgreSQL group (#2975).
    An empty change set runs everything: a diff
    that lists nothing is more likely a checkout problem than a no-op.
    """
    paths = [path for path in paths if path]
    if not paths:
        return dict.fromkeys(OUTPUTS, True)
    if stewardship_groups is None:
        from parishkit.stewardship.quality_paths import decide_paths as classify

        def stewardship_groups(changed, root):
            """quality_paths' decision, with ci.yml's base text."""
            return classify(changed, root, workflow_base)

    stewardship = [path for path in paths if stewardship_needs(path)]
    # A release pull request's change alone runs no Stewardship group.
    # quality_paths would run compose-core for it, since the version file
    # lies in the image's src/ mount, but compose-core reads no version:
    # the image's Python distribution has pyproject.toml's, and release.yml
    # checks the built image's own (#3334).
    release = release_only(paths)
    decision = (
        dict(stewardship_groups(stewardship, root))
        if stewardship and not release
        else dict.fromkeys(GROUPS, False)
    )
    # Any version file, Sync's too, needs the validate steps, whose
    # tests/test_release_please.py is all that checks it (RELEASE_FILES).
    # Statements' release alone runs it in validate's Statements step.
    ours = statements_release(paths)
    decision["stewardship"] = not ours and (
        bool(stewardship) or any(path in RELEASE_FILES for path in paths)
    )
    # validate's fast contracts and the complete non-database suite, which
    # it and stewardship-baseline share when the shards skip (#3573); a
    # release pull request's change alone replaces them with the tests that
    # read its files (ci.yml's "Tests that read the release files").
    decision["baseline"] = decision["stewardship"] and not release
    # Parsing modules takes a moment; only shared Python needs the closure.
    reachable = frozenset()
    if any(product_of(p) == "shared" and p.endswith(".py") for p in paths):
        reachable = deleted_too(sync_modules(root), paths, root)
    decision["sync"] = any(sync_needs(path, reachable) for path in paths)
    # The browser closure, only for Python sync_browser_needs would look up.
    browser = frozenset()
    if decision["sync"] and any(
        p.endswith(".py") and product_of(p) in ("sync", "shared") for p in paths
    ):
        browser = deleted_too(sync_browser_modules(root), paths, root)
    decision["sync_browser"] = decision["sync"] and any(
        sync_browser_needs(path, browser) for path in paths
    )
    # The image job also runs for its own inputs and what the image ships
    # beyond the browser's paths (#2209); the ignore file is read only when
    # that can matter.
    rules = None if decision["sync_browser"] else image_rules(root)
    decision["sync_image"] = decision["sync_browser"] or any(
        sync_image_needs(path, rules) for path in paths
    )
    # validate's shared tests that read Statements' files (#3413).
    decision["statements"] = ours or any(
        product_of(path) == "statements" for path in paths
    )
    return {output: decision[output] for output in OUTPUTS}


def decide(event, root, jobs="all", git=None):
    """Classify a pull request's or an "affected" dispatch's changed paths.

    The paths come from ``quality_paths.event_paths`` (the pull request's
    test merge commit, or the branch since its main merge base), and
    ci.yml's base text, when it changed, from ``quality_paths.base_workflow``
    (the same base). Every other event, and any git failure, runs every
    output.
    """
    from parishkit.stewardship import quality_paths

    git = git or quality_paths.run_git
    paths = quality_paths.event_paths(event, root, jobs, git)
    if paths is None:
        return dict.fromkeys(OUTPUTS, True)
    base = quality_paths.base_workflow(event, root, jobs, paths, git)
    return decide_paths(paths, root, workflow_base=base)


# The only ref a product=sync dispatch may run on (see main).
MAIN_REF = "refs/heads/main"


def for_product(decision, product):
    """Narrow a decision to one product's jobs (a one-product dispatch, #2208).

    ``all`` (or no product, as for a pull request) keeps it whole; a product
    turns every output of each other product off (``PRODUCT_OUTPUTS``).
    """
    if product not in PRODUCTS:
        return decision
    off = [
        out for other in PRODUCTS if other != product for out in PRODUCT_OUTPUTS[other]
    ]
    return {**decision, **dict.fromkeys(off, False)}


def main(argv=None):
    """Write ``output=true|false`` lines for the GitHub Actions step output.

    ``--paths`` classifies the given paths instead of a git diff, and first
    prints each path's kind, for checking a decision by hand. ``--product``
    narrows the decision to one product's jobs.

    Two more lines say which operational scenarios Stewardship's job runs,
    ``two`` or ``all``, and why (``quality_paths.operational_scenarios``,
    #4127); with ``two``, compose-core leaves out its two long steps (#4271).
    They are no switches, so they are not in ``OUTPUTS``.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--event")
    source.add_argument("--paths", nargs="+", metavar="PATH")
    # A pull request has no dispatch inputs, so the workflow passes "".
    parser.add_argument("--jobs", choices=("", "all", "affected"), default="all")
    parser.add_argument("--product", choices=("", "all", *PRODUCTS), default="all")
    # The dispatched ref: a one-product Sync dispatch is for main only.
    parser.add_argument("--ref", default="")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if (
        args.event == "workflow_dispatch"
        and args.product == "sync"
        and args.ref != MAIN_REF
    ):
        # It would skip every Stewardship job whatever the branch changes,
        # and its green checks could pass for Stewardship's. Branches use
        # product=all with jobs=affected instead (#2208).
        parser.error(
            f"product=sync dispatches are Sync evidence runs on "
            f"{MAIN_REF} only, not {args.ref or 'an unknown ref'}; dispatch a "
            "branch with product=all (the default) and jobs=affected"
        )
    from parishkit.stewardship import quality_paths

    root = Path.cwd()
    if args.paths:
        for path in args.paths:
            print(f"# {path}: {product_of(path)}")
        decision = decide_paths(args.paths, root)
        scenarios, reason = quality_paths.scenario_choice(args.paths, root)
    else:
        decision = decide(args.event, root, args.jobs)
        scenarios, reason = quality_paths.operational_scenarios(args.event, root)
    decision = for_product(decision, args.product)
    lines = [f"{output}={str(decision[output]).lower()}" for output in OUTPUTS]
    lines += [f"operational_scenarios={scenarios}", f"operational_reason={reason}"]
    for line in lines:
        print(line)
    if args.output is not None:
        with args.output.open("a", encoding="utf-8") as stream:
            stream.write("".join(f"{line}\n" for line in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
