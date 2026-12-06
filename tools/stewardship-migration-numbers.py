#!/usr/bin/env python3
"""Check a branch's new frozen-migration numbers before it is pushed (#2791).

Stewardship's frozen SQL files (``src/parishkit/stewardship/schema/
migrations/NNNN_*.sql``) form one consecutive repository-wide sequence, so
two pull requests that both take the next number collide in CI
(``test_frozen_files_form_one_consecutive_sequence``) and cost a full run, a
rebase and a rerun each. The coordinator therefore assigns numbers in a
committed registry, ``docs/plans/stewardship/migration-numbers.toml``, and
workers run this check before pushing. A new frozen file on the branch (one
the base does not have) fails when its number:

- is already on ``origin/main`` (or the base) under another file name;
- is reserved in the registry, as committed on this branch or on
  ``origin/main``, for a different branch;
- is used by another open pull request (best effort, through ``gh``;
  skipped with ``--offline`` or when ``gh`` fails).

A number the registry does not reserve for this branch only warns, and so
does a gap: numbers below the branch's that are not on main yet, which the
sequence test also refuses until they merge (each is named with its
holder). The registry copy on ``origin/main`` wins over the branch's own
for any number both list. Every conflict message names the next free
number, which ``--next`` prints alone on standard output for the
coordinator; warnings go to standard error.

A branch stacked on another pull request's branch passes that branch as
``--base`` (for example ``--base origin/pr/topic``), so the frozen file it
inherits is not counted as its own. An open pull request's file with the
same name as the branch's is treated as that inherited file, not a
conflict.

Every git and gh call runs through the pre-flight tool's ``limited()``
runner (process-safety rules ``PS-R-…``), loaded by path. Like the
pre-flight tool this is a developer tool run at a terminal, and its record
of a stopped call is its terminal output (the recorded PS-R-014 exception
in the operations spec). Calls inherit the caller's environment (``PATH``,
``HOME`` and the git and gh configuration and credentials) with ``LC_ALL``,
``GIT_TERMINAL_PROMPT`` and ``GH_PROMPT_DISABLED`` set, so neither program
waits for a person (PS-R-002, PS-R-012).

Exit status: 0 when nothing conflicts, 1 on a conflict, 2 when the check
cannot run (a bad registry, an unknown base, a detached HEAD without
``--branch``), and 128 plus the signal on HUP, INT or TERM.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = "src/parishkit/stewardship/schema/migrations"
REGISTRY = "docs/plans/stewardship/migration-numbers.toml"
MAIN = "origin/main"
# A frozen file's name: a four-digit prefix, a topic and ".sql".
FROZEN = re.compile(r"(\d{4})_[^/]+\.sql")
STATUSES = ("reserved", "merged")
# Each registry field and its type; "pr" is the only optional one.
FIELDS = {"number": int, "issue": int, "branch": str, "status": str, "pr": int}
OPTIONAL = ("pr",)
# Time limits in seconds (PS-R-012). gh pr list lists every open pull request
# with its files, which takes a few seconds on a good connection.
GIT_LIMIT = 120
GH_LIMIT = 90
# gh pr list returns at most this many pull requests.
PR_LIMIT = 200


def load_preflight():
    """Load tools/stewardship-preflight.py for its process-safety runner.

    Both tools are standalone scripts outside the installed package, so the
    runner is loaded by its path next to this file, and registered in
    ``sys.modules`` so its dataclasses resolve their own module.
    """
    name = "stewardship_preflight"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parent / "stewardship-preflight.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


preflight = load_preflight()


class CheckError(Exception):
    """The check cannot run; its text says why (exit status 2)."""


@dataclass(frozen=True)
class Reservation:
    """One registry entry: a number assigned to a branch for an issue."""

    number: int
    issue: int
    branch: str
    status: str
    pr: int | None = None

    def describe(self) -> str:
        """Name the holder for a message: branch, issue and any PR."""
        pr = f", PR #{self.pr}" if self.pr else ""
        return f"branch {self.branch} (issue #{self.issue}{pr})"


def parse_registry(text: str, source: str) -> list[Reservation]:
    """Parse and validate the registry's TOML text.

    Every entry needs ``number``, ``issue``, ``branch`` and ``status`` of
    the right types, may have ``pr``, and nothing else; numbers are unique
    and ascending. ``source`` names the copy in error messages. Raises
    ``CheckError`` on the first problem.
    """
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise CheckError(f"{source}: not valid TOML: {error}") from None
    if set(data) - {"reservation"}:
        raise CheckError(f"{source}: only [[reservation]] tables are allowed")
    entries = data.get("reservation", [])
    if not isinstance(entries, list):
        raise CheckError(f"{source}: reservation must be [[reservation]] tables")
    reservations = []
    for index, entry in enumerate(entries, start=1):
        where = f"{source}: reservation {index}"
        if not isinstance(entry, dict):
            raise CheckError(f"{where}: must be a [[reservation]] table")
        unknown = sorted(set(entry) - set(FIELDS))
        missing = [k for k in FIELDS if k not in entry and k not in OPTIONAL]
        if unknown or missing:
            raise CheckError(f"{where}: unknown {unknown}, missing {missing}")
        for key, kind in FIELDS.items():
            # bool is an int subclass; TOML true is not a number.
            value = entry.get(key)
            if key in entry and (type(value) is not kind or value in (0, "")):
                raise CheckError(f"{where}: {key} must be a non-empty {kind.__name__}")
        if entry["status"] not in STATUSES:
            raise CheckError(f"{where}: status must be one of {', '.join(STATUSES)}")
        if not 2 <= entry["number"] <= 9999:
            raise CheckError(f"{where}: number must be from 2 to 9999")
        reservations.append(Reservation(**entry))
    numbers = [r.number for r in reservations]
    if numbers != sorted(set(numbers)):
        raise CheckError(f"{source}: numbers must be unique and ascending: {numbers}")
    return reservations


def frozen_files(paths) -> dict[str, int]:
    """Map each frozen file's name to its number; other paths are skipped."""
    files = {}
    for path in paths:
        match = FROZEN.fullmatch(Path(path).name)
        if match:
            files[Path(path).name] = int(match[1])
    return files


def call(command: list[str], limit: float) -> subprocess.CompletedProcess:
    """Run one program in this checkout under the pre-flight runner.

    The environment is the caller's with the locale fixed and both git and
    gh told never to prompt (PS-R-002, PS-R-012). Tests replace this.
    """
    env = {
        **os.environ,
        "LC_ALL": "C",
        "GIT_TERMINAL_PROMPT": "0",
        "GH_PROMPT_DISABLED": "1",
    }
    return preflight.limited(command, limit, what=" ".join(command[:3]), env=env)


def git(*args: str) -> str:
    """Run git and return its output; a failure or timeout is a CheckError."""
    try:
        completed = call(["git", *args], GIT_LIMIT)
    except (OSError, preflight.TimedOut) as error:
        raise CheckError(f"git {' '.join(args)}: {error}") from None
    if completed.returncode:
        detail = completed.stderr.strip()
        raise CheckError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout


def tree_files(ref: str) -> dict[str, int]:
    """Return the frozen files committed at ``ref``."""
    return frozen_files(
        git("ls-tree", "--name-only", ref, "--", f"{MIGRATIONS}/").split()
    )


def registry_at(ref: str) -> list[Reservation]:
    """Return the registry as committed at ``ref``; none when it has none."""
    if not git("ls-tree", "--name-only", ref, "--", REGISTRY).strip():
        return []
    return parse_registry(
        git("cat-file", "blob", f"{ref}:{REGISTRY}"), f"{ref}:{REGISTRY}"
    )


def warn(message: str) -> None:
    """Print a warning on standard error, so ``--next`` prints only a number."""
    print(f"warning: {message}", file=sys.stderr)


def merged_registry(main: list[Reservation], head: list[Reservation]):
    """Combine the two registry copies; ``origin/main``'s wins per number.

    The coordinator's latest assignments are on main, so a branch's older
    copy cannot keep a reassigned number held. The branch's copy adds only
    numbers main does not list (its own entry, or a stacked parent's).
    """
    numbers = {r.number for r in main}
    return sorted(
        main + [r for r in head if r.number not in numbers], key=lambda r: r.number
    )


def open_pr_files(branch: str) -> list[tuple[int, str, str, int]] | None:
    """List other open pull requests' frozen files, or None if gh fails.

    Each item is (PR number, head branch, file name, file number). The
    branch's own pull request is left out. Best effort: a missing gh, a
    failure (offline, not signed in) or a timeout warns and returns None.
    gh reports at most 100 files per pull request, so a very large one may
    hide its migration from this check; a full page of pull requests warns.
    """
    skipping = "skipping the open pull request check"
    command = ["gh", "pr", "list", "--state", "open", "--limit", str(PR_LIMIT)]
    command += ["--json", "number,headRefName,files"]
    try:
        completed = call(command, GH_LIMIT)
    except (OSError, preflight.TimedOut) as error:
        warn(f"{skipping}: {error}")
        return None
    if completed.returncode:
        warn(f"{skipping}: {completed.stderr.strip()}")
        return None
    found = []
    try:
        prs = json.loads(completed.stdout)
        if not isinstance(prs, list):
            raise TypeError(f"expected a list, got {type(prs).__name__}")
        for pr in prs:
            if pr["headRefName"] == branch:
                continue
            paths = [f["path"] for f in pr.get("files") or []]
            mine = [p for p in paths if p.startswith(f"{MIGRATIONS}/")]
            for name, number in frozen_files(mine).items():
                found.append((pr["number"], pr["headRefName"], name, number))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        warn(f"{skipping}: unexpected gh output: {error!r}")
        return None
    if len(prs) >= PR_LIMIT:
        warn(f"gh listed {len(prs)} open pull requests; later ones were not seen")
    return found


def next_free(*numbers) -> int:
    """Return one past the highest number in any of the given collections."""
    return max((n for group in numbers for n in group), default=1) + 1


def conflicts(
    new: dict[str, int],
    taken: dict[str, int],
    reservations: list[Reservation],
    others: list[tuple[int, str, str, int]],
    branch: str,
    base: str,
) -> list[str]:
    """Return one message per conflict of the branch's new frozen files.

    ``new`` is the branch's new files, ``taken`` the files already on the
    base and ``origin/main``, ``reservations`` every registry entry read,
    and ``others`` other open pull requests' files (see ``open_pr_files``).
    """
    problems = []
    for name, number in sorted(new.items()):
        prefix = f"{name}: {number:04d}"
        if [n for n, num in new.items() if num == number and n != name]:
            problems.append(f"{prefix} is used by two new files on this branch")
        for other, num in sorted(taken.items()):
            if num == number and other != name:
                problems.append(f"{prefix} is already on {base} or {MAIN} as {other}")
        # The same entry may come from both registry copies; name it once.
        holders = {r for r in reservations if r.number == number}
        for held in sorted(holders, key=lambda r: r.branch):
            if held.branch != branch:
                hint = (
                    f" (if this branch is stacked on {held.branch}, pass"
                    f" --base origin/{held.branch})"
                    if held.status == "reserved"
                    else ""
                )
                problems.append(
                    f"{prefix} is reserved for {held.describe()} in {REGISTRY}{hint}"
                )
        for pr, head, other, num in others:
            if num == number and other != name:
                problems.append(
                    f"{prefix} is used by open PR #{pr} ({head}) as {other}"
                )
    return problems


def gaps(new, taken, reservations, others) -> list[str]:
    """Describe the numbers missing between ``taken`` and the new files.

    The sequence test fails on a gap as well as on a duplicate, so a
    branch whose reserved number is ahead of main merges only after the
    numbers below it; each is named with whoever holds it.
    """
    top = max(taken.values(), default=1)
    missing = [n for n in range(top + 1, max(new.values())) if n not in new.values()]
    described = []
    for number in missing:
        holders = [r.describe() for r in reservations if r.number == number]
        holders += [
            f"open PR #{pr} ({head})" for pr, head, _, n in others if n == number
        ]
        described.append(f"{number:04d} ({', '.join(holders) or 'unassigned'})")
    return described


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--base",
        default=MAIN,
        help="ref the branch's new files are counted against (default: %(default)s)",
    )
    parser.add_argument(
        "--branch",
        help="branch name to match reservations and pull requests against; the"
        " files are always HEAD's (default: the current branch)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not fetch origin main or ask gh for open pull requests",
    )
    parser.add_argument(
        "--next", action="store_true", help="print only the next free number"
    )
    args = parser.parse_args(argv)
    if args.base.startswith("-"):
        parser.error("--base must not start with '-'")  # PS-R-001
    return args


def check(args: argparse.Namespace, out=None) -> int:
    """Run the check (or ``--next``) and return the exit status.

    ``out`` receives ``--next``'s number; everything else is printed to
    standard output (which ``main()`` points at standard error for
    ``--next``).
    """
    if not args.offline:
        try:
            git("fetch", "--quiet", "origin", "main")
        except CheckError as error:
            warn(f"checking against the local {MAIN}: {error}")
    branch = args.branch or git("rev-parse", "--abbrev-ref", "HEAD").strip()
    if branch == "HEAD":
        raise CheckError("HEAD is detached; name the branch with --branch")
    base_files = tree_files(args.base)
    taken = tree_files(MAIN) | base_files
    reservations = merged_registry(registry_at(MAIN), registry_at("HEAD"))
    others = [] if args.offline else open_pr_files(branch) or []
    known = (taken.values(), [r.number for r in reservations], [o[3] for o in others])
    if args.next:
        print(f"{next_free(*known):04d}", file=out or sys.stdout)
        return 0
    new = {n: num for n, num in tree_files("HEAD").items() if n not in base_files}
    if not new:
        print(f"No new frozen migration files on {branch} against {args.base}.")
        return 0
    problems = conflicts(new, taken, reservations, others, branch, args.base)
    mine = {r.number for r in reservations if r.branch == branch}
    for name, number in sorted(new.items()):
        if number not in mine:
            warn(
                f"{name}: {number:04d} is not reserved for {branch} in"
                f" {REGISTRY}; ask the coordinator to reserve it"
            )
    missing = gaps(new, taken, reservations, others)
    if missing:
        warn(
            f"{', '.join(missing)} not on {args.base} or {MAIN} yet: the"
            " consecutive-sequence test fails here until they merge, so this"
            " branch merges after them (or stack it on their branch and pass"
            " --base)"
        )
    if problems:
        for problem in problems:
            print(f"CONFLICT {problem}")
        free = next_free(*known)
        print(
            f"The next free number is {free:04d}. Ask the coordinator to reserve"
            " it, then rename the file and update its digest pin, both"
            " .dockerignore lines and the Django migration's dependency."
        )
        return 1
    print(f"OK: {', '.join(sorted(new))} on {branch} conflict with nothing known.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the check; 2 when it cannot run."""
    args = parse_args(argv)
    real = sys.stdout
    # --next prints only the number; the runner's own records and every
    # other line go to standard error.
    quiet = contextlib.redirect_stdout(sys.stderr) if args.next else None
    try:
        with quiet or contextlib.nullcontext():
            return check(args, real)
    except CheckError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


def entry() -> int:
    """Run ``main()`` with signals handled; 128 plus the signal on one.

    By the time ``Interrupted`` arrives here, ``limited()`` has stopped the
    current call's group and printed what it stopped (PS-R-016).
    """
    preflight.handle_signals()
    try:
        return main()
    except preflight.Interrupted as interrupt:
        print(f"Interrupted by {signal.Signals(interrupt.signum).name}")
        return 128 + interrupt.signum


if __name__ == "__main__":
    sys.exit(entry())
