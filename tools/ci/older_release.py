#!/usr/bin/env python3
"""Take out the newest Stewardship release before this checkout, so that the
whole-update test can update from it (#3842).

    older_release.py DIR

tools/ci/whole-update-test.sh runs this before it starts its container, which
has no network. It puts the release's src/ and tools/ in DIR, which must be
there and empty, and says which release it is.

The release is the newest one in the checkout's own history. CI's checkout is
shallow, so has no history: there it is the newest tag of origin's that is not
newer than the checkout's .release-please-manifest.json. Releases are made of
main alone, so that is the same one, and neither way can take one published
later: a pull request never fails for what another one released. A release's
own tag is passed over, so a checkout of it has the one before. (So has one
whose manifest's version has no tag yet: a release pull request's, or main's
until its tag is made.)

When all that the run is made of (RUN_OF) is as that release has it, there is
nothing older to run beside the checkout: DIR stays empty, and it says so. So
the run costs a pull request time only while something of it is unreleased.

Exits 0, or 1 when no release can be had, with the reason. Standard library
only. It changes no ref: a shallow checkout gets the tag's one commit, as
FETCH_HEAD.
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "release_tags", ROOT / "tools" / "release_tags.py"
)
release_tags = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_tags)

# Everything the whole-update test runs or is.
RUN_OF = (
    "src/parishkit/__init__.py",
    "src/parishkit/hosttools",
    "src/parishkit/schema_fingerprint.py",
    "src/parishkit/stewardship/__init__.py",
    "src/parishkit/stewardship/host",
    "tests/stewardship/test_prune_images_script.py",
    "tests/stewardship/test_upgrade_script.py",
    "tests/stewardship/test_whole_update.py",
    "tools/ci/older_release.py",
    "tools/ci/whole-update-test.sh",
    "tools/release_tags.py",
    "tools/stewardship-ops/predeploy.sql",
    "tools/stewardship-prune-images.sh",
    "tools/stewardship-upgrade-host.sh",
)
# Seconds for one call of git, and how often one that needs the network is
# made: at most 80 for those two together.
LIMIT, TRIES = 20, 2


class NoRelease(Exception):
    """No older release can be had, and why."""


def git(root, *args, tries=1, accepted=(0,)):
    """One call of git in ``root``, which never asks anybody anything; its
    finished process. ``accepted`` are the exit statuses that are answers."""
    for _ in range(tries):
        try:
            done = subprocess.run(
                ["git", *args],
                cwd=root,
                env=os.environ | {"GIT_TERMINAL_PROMPT": "0"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=LIMIT,
            )
        except subprocess.TimeoutExpired:
            why = f"TIMEOUT: stopped after {LIMIT} s (limit {LIMIT} s)"
        else:
            if done.returncode in accepted:
                return done
            why = done.stderr.decode(errors="replace").strip()
            why = f"exit status {done.returncode}: {why}"
        print(f"git {' '.join(args)}: {why}", file=sys.stderr)
    raise NoRelease(f"git {args[0]} failed (above)")


def newest(tags, most=None):
    """The newest release of ``tags``, none newer than the version ``most``."""
    for tag in release_tags.upgrade_starts(tags):
        if most is None or release_tags.tag_version(tag) <= most:
            return tag
    raise NoRelease("there is no tag of a release before this checkout")


def older(root):
    """The release's tag, and what git knows its commit by in ``root``."""
    shallow = git(root, "rev-parse", "--is-shallow-repository").stdout
    if shallow.strip() != b"true":
        before = ("tag", "--merged", "HEAD", "--no-contains", "HEAD")
        tag = newest(git(root, *before).stdout.decode().split())
        return tag, f"refs/tags/{tag}"
    wanted = f"refs/tags/{release_tags.TAG_PREFIX}*"
    listed = git(root, "ls-remote", "origin", wanted, tries=TRIES).stdout.decode()
    # A line each: a commit and its tag. A tag that is an object of its own has
    # that object there, and its commit in a second line, which ends in ^{}.
    head = git(root, "rev-parse", "HEAD").stdout.decode().strip()
    lines = [line.removesuffix("^{}").split() for line in listed.splitlines()]
    own = {ref for commit, ref in lines if commit == head}
    names = {ref.rpartition("/")[2] for _, ref in lines if ref not in own}
    manifest = json.loads((root / ".release-please-manifest.json").read_text())
    tag = newest(names, tuple(int(part) for part in manifest["."].split(".")))
    fetch = ("fetch", "--no-tags", "--depth=1", "origin", f"refs/tags/{tag}")
    git(root, *fetch, tries=TRIES)
    return tag, "FETCH_HEAD"


def take_out(root, to):
    """Put the release's files in ``to``, unless the run would be the same
    without them; return what to say."""
    tag, commit = older(root)
    # The files as they are here, committed or not, against that commit's.
    compared = ("diff", "--quiet", commit, "--", *RUN_OF)
    if git(root, *compared, accepted=(0, 1)).returncode == 0:
        return f"All that a whole update runs is as {tag} has it."
    # A zip file loses the files' modes, which nothing here needs.
    archive = git(root, "archive", "--format=zip", commit, "src", "tools").stdout
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        files.extractall(to)
    return f"The older release is {tag}."


def main(argv):
    """See the module's words."""
    if len(argv) != 1:
        sys.exit("usage: older_release.py DIR")
    try:
        print(take_out(ROOT, Path(argv[0])))
    except NoRelease as error:
        sys.exit(f"No older release to update from: {error}")


if __name__ == "__main__":
    main(sys.argv[1:])
