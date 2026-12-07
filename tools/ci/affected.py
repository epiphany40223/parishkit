#!/usr/bin/env python3
"""Decide, per product, which CI job groups a change's paths can affect.

ParishKit ships two products from one repository, Stewardship and Sync
(docs/specs/sync/spec.md, "CI and release", #2207). Every changed path
belongs to one of four kinds (``product_of``):

- ``sync`` or ``stewardship``: code and tests only that product uses;
- ``shared``: ``src/parishkit`` outside both product packages, and the
  top-level ``tests/*.py`` files;
- ``infrastructure``: everything else (workflows, packaging, requirements,
  tools, documentation, ...).

``affects(product, path)`` says whether a path can change what a product's
CI observes: its own paths, shared paths and infrastructure can; the other
product's paths cannot, because the import-boundary test
(tests/test_import_boundary.py) keeps the products from importing each
other, and tests/conftest.py runs each product's tests in its own process.
Three deliberate exceptions, which both runs collect, read Stewardship's
files: tests/test_browser_pins.py reads tests/stewardship/browser/
package*.json to keep the products' axe-core pins equal (#2458),
tests/test_browser_floor.py reads every product's stylesheets to hold them
to the browser floor (UI-B-001, #2660), and tests/test_prototypes.py checks
both products' UI prototypes under docs/specs (#2617). A
Stewardship-only change there skips Sync's run but cannot slip through:
Stewardship's own run collects the same tests, so keep them collected in
both runs.
The predicate uses the path alone and the standard library only, so
tools/stewardship-ops/release_evidence.py can load this file by path under
a bare runner Python (#2208).

CI's decision (``decide``, run by the ``validate`` job) wraps
``parishkit.stewardship.quality_paths`` rather than copying it. Stewardship's
heavy groups (``GROUPS``) come from that module over exactly the paths that
can affect Stewardship, which for a change with no Sync paths is every path,
so Stewardship's decisions are those it made before Sync existed. A Sync-only
change has no such path, and skips Stewardship's groups and its ``validate``
steps (the ``stewardship`` output). The ``sync`` output runs Sync's tests for
its own paths and infrastructure, and for shared Python only when Sync's
static import closure (``sync_modules``) reaches the module. The
``sync_image`` output (#2209) runs Sync's image job whenever ``sync`` does
and also for any path Sync's image ships (``image_ships``, read from
deploy/sync/Dockerfile.dockerignore itself), such as shared Python outside
that closure, which changes the image without changing Sync's tests. As in
quality_paths, every rule errs toward running: an unknown event, a failed
diff, an empty diff, an unparsable module or a deleted shared module runs
the group.
"""

import argparse
import ast
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

PRODUCTS = ("stewardship", "sync")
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
    ),
    "stewardship": (
        "src/parishkit/stewardship/*",
        "tests/stewardship/*",
        "deploy/stewardship/*",
        "docs/specs/stewardship/*",
        "docs/plans/stewardship/*",
        "docs/guides/stewardship-*",
        # requirements/stewardship-browser.* is not listed: Sync's
        # sync-browser job installs it too (#2458), so it is infrastructure.
        "scripts/pk-stewardship/*",
        "tools/stewardship-*",
    ),
}
SHARED = ("src/parishkit/*", "tests/*.py")

# Stewardship's heavy job groups (quality_paths.GROUPS), then the switches
# for each product's validate steps. Kept here so this module stays importable
# without quality_paths and its PyYAML dependency.
GROUPS = ("postgresql", "browser", "compose", "operational")
OUTPUTS = (*GROUPS, *PRODUCTS, "sync_image")
# The outputs each product's CI work follows.
PRODUCT_OUTPUTS = {
    "stewardship": ("stewardship", *GROUPS),
    "sync": ("sync", "sync_image"),
}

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
# root conftest and the shared tests the Sync run names (SYNC_SHARED_TESTS in
# tests/conftest.py). pathlib glob patterns; "**" spans directories.
SYNC_ROOTS = (
    "src/parishkit/sync/**/*.py",
    "tests/sync/**/*.py",
    "tests/conftest.py",
    "tests/test_import_boundary.py",
    "tests/test_browser_pins.py",
    "tests/test_browser_floor.py",
    "tests/test_prototypes.py",
)

# A dotted module path in a string (a settings entry, a plugin name, an
# import_string() target) is followed like an import.
DOTTED = re.compile(r"(?:parishkit|tests)(?:\.\w+)+")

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

    Only the other product's own paths cannot. Release evidence relies on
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
    and ``a.b``, since ``b`` may be a module.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = path.relative_to(root).with_suffix("").parts
    if package[0] == "src":
        package = package[1:]
    package = package[:-1]
    names = []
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
            and DOTTED.fullmatch(node.value)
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
    pending = [path for pattern in SYNC_ROOTS for path in root.glob(pattern)]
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


def sync_needs(path, reachable):
    """Whether one changed path needs Sync's tests.

    ``reachable`` is Sync's closure (``sync_modules``) or None when unknown.
    Shared non-Python files (data, templates) and infrastructure always run
    them; Sync's run is a short step, so doubt costs little.
    """
    kind = product_of(path)
    if kind == "shared" and path.endswith(".py"):
        return reachable is None or path in reachable
    return kind != "stewardship"


def decide_paths(paths, root, stewardship_groups=None):
    """Return ``{output: must_run}`` for one change's known paths.

    ``stewardship_groups(paths, root)`` classifies the paths that can affect
    Stewardship; it defaults to ``quality_paths.decide_paths`` (imported here,
    because it needs PyYAML). An empty change set runs everything: a diff
    that lists nothing is more likely a checkout problem than a no-op.
    """
    paths = [path for path in paths if path]
    if not paths:
        return dict.fromkeys(OUTPUTS, True)
    if stewardship_groups is None:
        from parishkit.stewardship.quality_paths import decide_paths as classify

        stewardship_groups = classify
    stewardship = [path for path in paths if affects("stewardship", path)]
    decision = (
        dict(stewardship_groups(stewardship, root))
        if stewardship
        else dict.fromkeys(GROUPS, False)
    )
    decision["stewardship"] = bool(stewardship)
    # Parsing modules takes a moment; only shared Python needs the closure.
    reachable = frozenset()
    if any(product_of(p) == "shared" and p.endswith(".py") for p in paths):
        reachable = sync_modules(root)
        if reachable is not None:
            # A deleted module's former importers cannot be traced here.
            reachable |= {path for path in paths if not (root / path).exists()}
    decision["sync"] = any(sync_needs(path, reachable) for path in paths)
    # Sync's image job also runs for what the image ships beyond Sync's
    # closure (#2209); the ignore file is read only when that can matter.
    rules = None if decision["sync"] else image_rules(root)
    decision["sync_image"] = decision["sync"] or any(
        image_ships(path, rules) for path in paths
    )
    return {output: decision[output] for output in OUTPUTS}


def decide(event, root, jobs="all", git=None):
    """Classify a pull request's or an "affected" dispatch's changed paths.

    The paths come from ``quality_paths.event_paths`` (the pull request's
    test merge commit, or the branch since its main merge base). Every other
    event, and any git failure, runs every output.
    """
    from parishkit.stewardship import quality_paths

    paths = quality_paths.event_paths(event, root, jobs, git or quality_paths.run_git)
    if paths is None:
        return dict.fromkeys(OUTPUTS, True)
    return decide_paths(paths, root)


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
    root = Path.cwd()
    if args.paths:
        for path in args.paths:
            print(f"# {path}: {product_of(path)}")
        decision = decide_paths(args.paths, root)
    else:
        decision = decide(args.event, root, args.jobs)
    decision = for_product(decision, args.product)
    lines = [f"{output}={str(decision[output]).lower()}" for output in OUTPUTS]
    for line in lines:
        print(line)
    if args.output is not None:
        with args.output.open("a", encoding="utf-8") as stream:
            stream.write("".join(f"{line}\n" for line in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
