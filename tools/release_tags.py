"""Stewardship release tag names (#2203), in one place for the release tools.

Releases up to v1.23.0 were tagged ``vX.Y.Z``; from v1.24.0 they are tagged
``stewardship-vX.Y.Z``, so that another product can release from the same
repository under its own prefix (#2208). Every tool that looks for earlier
releases accepts both prefixes for good: release_evidence.py ranks them by
version, and the upgrade-parity test takes the nearest under either. The old
tags stay the history that the release-order guard and rollbacks read.
Release Please makes new tags (#3241; .github/release-please/),
always with ``TAG_PREFIX``; a release is never tagged twice.

The tools are standalone scripts, so they load this file by path (with
importlib.util.spec_from_file_location) rather than from a package.
"""

import re

# The prefix new release tags get, then the prefixes still recognized,
# preferred in this order when one version carries more than one of them.
TAG_PREFIX = "stewardship-v"
PREFIXES = (TAG_PREFIX, "v")
# Sync's release tags (#2209), sync-vX.Y.Z on Sync's own version
# (src/parishkit/sync/version.py), which start .github/workflows/sync-release.yml.
# Deliberately not in PREFIXES: Stewardship's tools (TAG_RE, GLOBS,
# newest_first) never read a Sync tag as a Stewardship release.
SYNC_TAG_PREFIX = "sync-v"
# Statements' release tags (#3413), statements-vX.Y.Z on its own version
# (src/parishkit/statements/version.py), which start
# .github/workflows/statements.yml. Not in PREFIXES either, for the same
# reason.
STATEMENTS_TAG_PREFIX = "statements-v"
# Stewardship release tags whose release failed for good and was never
# published. The tag stays (docs/specs/intro/spec.md, "A release that fails
# after its tag"), but no site ever ran it, so whatever compares with the
# previous release skips it. The pull request that mends the failure adds it in
# its first commit. The upgrade-parity test refuses an entry that is no tag.
UNPUBLISHED_TAGS = ()
# The floor (host-tooling spec, HT-R-015; #3517): the oldest Stewardship
# release a new release is tested to install over, and so the
# min_from_version every release record names. A version, never newer than
# the release before the one being made (release_record.py refuses one that
# is), and a release that was published, withdrawn or not (release.yml's
# check-tag refuses a draft or a missing one; a withdrawn floor still has
# hosts on it). The upgrade-parity test upgrades from it as well as from the
# previous release. It started at 1.52.0, the first signed release
# (Administrator, 2026-12-19). Raise it only in the pull request that needs
# it, saying why: a host below it can then reach no later release by
# itself. Expected reasons: a major version with manual prerequisites is
# published (raise it to that release before the next one merges, or the
# next is refused), or the floor's tree no longer runs its migrations under
# the current dependencies (a newer Django, say), which fails the parity test
# from the floor.
UPGRADE_FLOOR = "1.52.0"
# Shell globs for git tag --list, git describe --match and git ls-remote.
GLOBS = tuple(f"{prefix}*" for prefix in PREFIXES)
TAG_RE = re.compile(
    r"^(?P<prefix>"
    + "|".join(re.escape(prefix) for prefix in PREFIXES)
    + r")(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)$"
)


def tag_for(version):
    """The tag name a new release of the dotted version gets."""
    return f"{TAG_PREFIX}{version}"


def tag_version(tag):
    """A release tag's (major, minor, patch), or None for any other name."""
    match = TAG_RE.match(tag)
    if not match:
        return None
    return tuple(int(match.group(part)) for part in ("major", "minor", "patch"))


def upgrade_starts(tags):
    """The release tags in tags that the next release may upgrade from, newest
    first: all but those of releases that UNPUBLISHED_TAGS takes out.

    One rule for the release workflow (release_evidence.py previous-release),
    which takes the first that is an ancestor, and the container test of the
    upgrade (#3496), which takes the first that has a release record.
    """
    ranked = newest_first(tags, one_per_version=False)
    return [tag for tag in ranked if tag not in UNPUBLISHED_TAGS]


def newest_first(tags, one_per_version=True):
    """Release tags from an iterable of names, highest version first.

    Names that are not release tags are dropped. Within one version the
    preferred prefix comes first. When a version has tags under more than one
    prefix (which the release tools never create), one_per_version keeps only
    that first tag, so the version counts once; a caller that filters the
    result further (by ancestry, say) passes False and keeps them all, so a
    tag it rejects cannot hide another tag of the same version.
    """
    ranked = sorted(
        (tag for tag in tags if tag_version(tag) is not None),
        key=lambda tag: (
            tuple(-part for part in tag_version(tag)),
            PREFIXES.index(TAG_RE.match(tag).group("prefix")),
        ),
    )
    if not one_per_version:
        return ranked
    kept = {}
    for tag in ranked:
        kept.setdefault(tag_version(tag), tag)
    return list(kept.values())
