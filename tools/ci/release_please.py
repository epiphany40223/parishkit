#!/usr/bin/env python3
"""Check that Release Please will read what a change says (#3241).

Release Please sets each product's version and changelog from ``main``'s
history, and drops what it cannot read without a word (docs/specs/intro/
spec.md, "What Release Please reads"). Two checks make that loud:

    release_please.py title PULL_JSON

ci.yml's ``commits`` job, in a checkout of the pull request's test merge
commit: PULL_JSON holds GitHub's record of the pull request. Its title, or its
commit override block when it has one, must be commit headers that rank no
lower than its strongest commit. tools/ci/pr_ready.py asks ``problems()`` the
same again just before a merge, since editing a title starts no CI run.

    release_please.py depth PRODUCT

release-please.yml's build, in a checkout of main with its tags: the manifest
must not be behind the product's newest release tag, or Release Please would
release a version again; and no commit since the product's last release that
changes the product's files may lie beyond the commits Release Please reads.

    release_please.py missed PRODUCT COMMIT

release.yml, of a release's merge commit: a release pull request may be merged
before Release Please rebuilt it for main's newest changes, which are then in
the release but in no changelog. It prints them as a section for the release
notes (nothing when there are none), and refuses a breaking one, which would
ship under a version that does not say so.

    release_please.py once < SECTION

changelog-once.cjs, beside this file, while Release Please rebuilds a release
pull request: prints a version's changelog section with each change listed
once (#3444; once()).

Each exits 0, or 1 with an ``::error::`` line per problem. Standard library
only: the jobs that run it install no Python packages.
"""

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRODUCTS = ("stewardship", "sync", "statements")
MANIFEST = ".release-please-manifest.json"
COMMITLINT = ROOT / "tools" / "ci" / "commitlint"
CONVENTIONS = json.loads((COMMITLINT / "conventions.json").read_text())
SPEC = "docs/specs/intro/spec.md#what-release-please-reads"
BEGIN, END = "BEGIN_COMMIT_OVERRIDE", "END_COMMIT_OVERRIDE"
# What starts each commit in commit_files' git log, which no path can be.
COMMIT_MARK = "commit:/"
# A commit header as Release Please reads it, whatever its type.
HEADER = re.compile(r"(?P<type>\w+)(?:\([^()\s]+\))?(?P<breaking>!)?: \S.*")
BREAKING = re.compile(r"^BREAKING[ -]CHANGE: ", re.MULTILINE)
# A changelog entry as Release Please writes it: its words, its commit, and
# links to the issues the commit refers to.
ENTRY = re.compile(
    r"(?P<entry>(?P<words>\* .+) \(\[[0-9a-f]+\]\(\S+/commit/(?P<sha>[0-9a-f]{40})\)\))"
    r"(?:, refs (?P<issues>\[\S+\]\(\S+\)(?: \[\S+\]\(\S+\))*))?"
)
# What a change does to the version, weakest first. Release Please lists fix,
# perf and revert in a changelog and raises the patch number; a product with
# nothing above "none" gets no release.
RANKS = ("none", "patch", "minor", "major")
TYPE_RANKS = {"feat": 2, "fix": 1, "perf": 1, "revert": 1}


def package(product):
    """A product's configuration, and its one package's path and settings."""
    config = json.loads(
        (ROOT / ".github" / "release-please" / f"{product}.json").read_text()
    )
    ((path, settings),) = config["packages"].items()
    return config, path, settings


def counts_for(product, path):
    """Whether Release Please counts a changed path for product, as its
    CommitSplit and CommitExclude do."""
    _, root, settings = package(product)
    inside = root == "." or path.startswith(f"{root}/")
    return inside and not any(
        path.startswith(f"{excluded}/")
        for excluded in settings.get("exclude-paths", ())
    )


def rank(message):
    """A commit message's index in RANKS; 0 when it has no header Release
    Please can read, such as an old-style one."""
    match = HEADER.fullmatch(message.strip().split("\n")[0].strip())
    if not match:
        return 0
    if match["breaking"] or BREAKING.search(message):
        return 3
    return TYPE_RANKS.get(match["type"], 0)


def override(body):
    """The entries of a description's commit override block, and what is
    wrong with it; ``([], [])`` when it has none.

    Release Please takes whatever follows the first mention of the opening
    marker, even in prose, instead of the title and of every commit. So a
    mention anywhere must be a real block: each marker once, alone on its
    line, with commit headers between them, one to a paragraph.
    """
    if BEGIN not in body and END not in body:
        return [], []
    lines = [line.rstrip() for line in body.splitlines()]
    marks = [line for line in lines if BEGIN in line or END in line]
    if marks != [BEGIN, END] or body.count(BEGIN) + body.count(END) != 2:
        return [], [
            "the description names a commit override marker outside a block, "
            "which hides this pull request from Release Please; write about "
            f"it in other words, or put {BEGIN} and {END} once each, alone on "
            "their lines, around the commit headers"
        ]
    text = "\n".join(lines[lines.index(BEGIN) + 1 : lines.index(END)])
    entries = []
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        if HEADER.fullmatch(paragraph.split("\n")[0]):
            entries.append(paragraph)
        elif entries:
            # An entry's body or footer.
            entries[-1] += f"\n\n{paragraph}"
        else:
            return [], [
                "the commit override block must start with a commit header, "
                "type(scope): description"
            ]
    return entries, []


def problems(title, body, messages, paths=None):
    """Why Release Please would misread a pull request, one line each.

    messages are its commits'; one without a readable header, which only a
    grandfathered pull request can have, cannot be ranked and is left out.
    paths, when given, are the files it changes.
    """
    entries, found = override(body or "")
    if found:
        return found
    for header in (title, *(entry.split("\n")[0] for entry in entries)):
        match = HEADER.fullmatch(header)
        if not match or match["type"] not in CONVENTIONS["types"]:
            found.append(f"'{header}' is not a commit header, type(scope): description")
    if found:
        return found
    strongest = max([rank(title), *map(rank, messages)])
    if entries and max(map(rank, entries)) < strongest:
        found.append(
            "the commit override block replaces the title and every commit, "
            f"but its strongest entry gives a {RANKS[max(map(rank, entries))]} "
            f"version change and theirs a {RANKS[strongest]} one"
        )
    elif not entries and rank(title) < strongest:
        strong = next(m for m in messages if rank(m) == strongest)
        found.append(
            f"its type gives a {RANKS[rank(title)]} version change, but the "
            f"commit '{strong.split(chr(10))[0]}' gives a {RANKS[strongest]} "
            "one, which can be lost; give the title the type of the strongest "
            "commit"
        )
    elif not entries and strongest == 3:
        # Release Please cannot parse "!" in a merge commit's body.
        found.append(
            f"a breaking change also needs a {BEGIN} block in the "
            "description, or its major version is lost"
        )
    if paths is not None and strongest == 3:
        products = [p for p in PRODUCTS if any(counts_for(p, path) for path in paths)]
        if len(products) > 1:
            found.append(
                "a breaking change gives a major version to every product "
                f"whose files it touches, here {' and '.join(products)}; leave "
                "one product's own files in this pull request and move the "
                "rest to another"
            )
    return found


def git(*args):
    """A git command's standard output, in the current checkout. One still
    running after a minute, half of changelog-once.cjs's limit, is killed."""
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, timeout=60
    ).stdout


def commitlint(header):
    """Whether commitlint accepts header, printing what it says. The sign-off
    it wants stands in for the commit's; the header alone is judged."""
    return (
        subprocess.run(
            [
                str(COMMITLINT / "node_modules/.bin/commitlint"),
                "--config",
                str(COMMITLINT / "commitlint.config.mjs"),
                "--verbose",
            ],
            input=f"{header}\n\nSigned-off-by: Title Check <title@example.org>\n",
            text=True,
            check=False,
        ).returncode
        == 0
    )


def check_title(record):
    """The problems of the pull request in record (GitHub's JSON), whose test
    merge commit is checked out."""
    title, body = record["title"], record["body"] or ""
    log = git("log", "--no-merges", "--format=%B%x00", "HEAD^1..HEAD^2")
    messages = [message.strip() for message in log.split("\0") if message.strip()]
    diff = git("diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD")
    found = problems(title, body, messages, [p for p in diff.split("\0") if p])
    entries, _ = override(body)
    for header in (title, *(entry.split("\n")[0] for entry in entries)):
        if not commitlint(header):
            found.append(f"commitlint refuses '{header}' (see above)")
    return found


def numbers(version):
    """A version's three numbers, to compare; None for any other text."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    return match and tuple(map(int, match.groups()))


def tag_prefixes(product):
    """Every prefix product's release tags have had (tools/release_tags.py,
    loaded by path, as the other tools do)."""
    path = Path(__file__).resolve().parents[1] / "release_tags.py"
    spec = importlib.util.spec_from_file_location("release_tags", path)
    tags = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tags)
    return {
        "stewardship": tags.PREFIXES,
        "sync": (tags.SYNC_TAG_PREFIX,),
        "statements": (tags.STATEMENTS_TAG_PREFIX,),
    }[product]


def newest_tag(product):
    """Product's release tag with the highest version, and that version;
    (None, None) when it has none. Every published release has a tag."""
    prefixes = tag_prefixes(product)
    found = [
        (numbers(tag.removeprefix(prefix)), tag, tag.removeprefix(prefix))
        for tag in git("tag", "--list").split()
        for prefix in prefixes
        if tag.startswith(prefix) and numbers(tag.removeprefix(prefix))
    ]
    return max(found)[1:] if found else (None, None)


def check_depth(product):
    """Why a build of product's release pull request would be wrong, if it
    would: Release Please counts up from the manifest's version, and reads
    back to the tag that names, or to bootstrap-sha when there is none, and
    stops early at its depth."""
    config, path, settings = package(product)
    version = json.loads((ROOT / MANIFEST).read_text())[path]
    tag, newest = newest_tag(product)
    # Only a release made without Release Please, or a wrong edit, does this.
    # (A failed release keeps its tag, level with the manifest; should that tag
    # ever be deleted, the manifest is ahead, as it should be.)
    if tag and numbers(newest) > numbers(version):
        return [
            f"{tag} is tagged, but {MANIFEST} says {product}'s last release is "
            f"{version}, so a version already used would be released again: in "
            f'one pull request, set "{path}" to {newest} in {MANIFEST} and '
            f"VERSION to {newest} in {settings['extra-files'][0]['path'].lstrip('/')}"
        ]
    since = f"{product}-v{version}"
    tags = git("tag", "--list", since).split()
    start = f"refs/tags/{since}" if tags else config["bootstrap-sha"]
    commits = read_commits(start)
    depth = config["commit-search-depth"]
    print(
        f"{product}: {len(commits)} commits since {start}; Release Please reads {depth}"
    )
    # Release Please keeps only the commits that change the product's files,
    # so only one of those beyond the depth is lost (#3413). A product that
    # releases rarely may lag far behind main without losing anything.
    mainline = set(git("rev-list", "--first-parent", f"{start}..HEAD").split())
    lost = [
        (number, sha)
        for number, (sha, files) in enumerate(commits, start=1)
        if number > depth
        and sha in mainline
        and any(counts_for(product, file) for file in files)
        and strongest(message(sha))
    ]
    if not lost:
        return []
    number, sha = lost[-1]
    return [
        f"{sha} changes {product}'s files, but it is commit {number} counting "
        f"back from main's head since {product}'s last release ({start}), and "
        f"Release Please reads only {depth}, so it would be lost: raise "
        f"commit-search-depth in .github/release-please/{product}.json to at "
        f"least {number} for this release ({SPEC} has the limits)"
    ]


def read_commits(start):
    """The commits Release Please reads back from main's head to start, in
    its order, with their files (commit_files()).

    It reads main's history newest first, by commit date as git log lists
    it, and stops at start. A branch commit dated before start but merged
    after it comes after start in that order, so it is never read; the
    merge commit that brought it in carries its change (the spec's "What
    Release Please reads"). Only a commit of main itself, a first-parent
    one, beyond the depth can be lost.
    """
    commits = commit_files(start)
    stop = git("rev-parse", f"{start}^{{commit}}").strip()
    order = git("rev-list", f"--max-count={len(commits) + 1}", "HEAD").split()
    read = order[: order.index(stop)] if stop in order else order
    files = dict(commits)
    return [(sha, files[sha]) for sha in read if sha in files]


def message(sha):
    """A commit's message as Release Please reads it: for GitHub's merge
    commit, the pull request's title and body, without GitHub's first
    paragraph."""
    text = git("log", "-1", "--format=%B", sha).strip()
    if text.startswith("Merge pull request #"):
        text = text.partition("\n\n")[2]
    return text


def strongest(text):
    """The strongest rank of a message's header, or of any of its
    paragraphs (a merge commit's body may list several commit headers); 0
    when nothing in it changes a release's version or changelog."""
    return max(rank(part) for part in [text, *text.split("\n\n")])


def commit_files(start):
    """Each commit after start, newest first, with the files it changes: a
    merge's against its first parent, as check_missed reads them. One git
    command, without blobs (the build's checkout has none) or renames, which
    would need them."""
    log = git(
        "log",
        f"--format=%x00{COMMIT_MARK}%H",
        "--name-only",
        "--no-renames",
        "--diff-merges=first-parent",
        "-z",
        f"{start}..HEAD",
    )
    commits = []
    for field in log.split("\0"):
        field = field.strip("\n")
        if field.startswith(COMMIT_MARK):
            commits.append((field.removeprefix(COMMIT_MARK), []))
        elif field:
            commits[-1][1].append(field)
    return commits


def check_missed(product, commit):
    """A release notes section for what main gained, for product, between the
    release pull request's base and its merge, and the problems of it.

    Each first-parent commit of main there is judged by its own text, as
    Release Please would; a breaking change anywhere under it counts, unless
    this is a major version anyway. The checkout holds commit's tree.
    """
    manifest = json.loads((ROOT / MANIFEST).read_text())
    major = manifest[package(product)[1]].endswith(".0.0")
    merged = git("rev-list", "--parents", "-n", "1", commit).split()[1:]
    base = git("merge-base", *merged).strip() if len(merged) == 2 else merged[0]
    lines, found = [], []
    missed = git("rev-list", "--first-parent", "--reverse", f"{base}..{merged[0]}")
    for sha in missed.split():
        diff = git("diff", "--name-only", "--no-renames", "-z", f"{sha}^1", sha)
        if not any(counts_for(product, path) for path in diff.split("\0") if path):
            continue
        text = message(sha)
        commits = git("log", "--no-merges", "--format=%B%x00", f"{sha}^1..{sha}")
        breaking = 3 in map(rank, [text, *(m.strip() for m in commits.split("\0"))])
        if breaking and not major:
            found.append(
                f"{sha} is a breaking change that merged after {product}'s "
                "release pull request was last rebuilt, so this version does "
                "not show it; release it under a major version instead"
            )
        elif rank(text):
            lines.append(f"* {text.splitlines()[0]} ({sha})")
    if lines:
        lines = [
            "",
            "### Also in this release",
            "",
            "Merged after the release pull request was last rebuilt, so not "
            "in the changelog above:",
            "",
            *lines,
        ]
    return lines, found


def once(section):
    """A version's changelog section without the entries that repeat another.

    Release Please lists a pull request's merge commit, by its title, and each
    commit in it that is newer than the last release, so a pull request whose
    one commit its title repeats is there twice. An entry goes only when a
    merge commit that brought its commit in has an entry under the same
    heading with the same words. That one then also shows the issues the
    other referred to. Every other line stays as it is: two pull requests
    with one title, a commit that says something its title does not, and a
    breaking change's note, which names no commit.
    """
    lines = section.split("\n")
    heading, entries, issues = "", {}, {}
    for number, line in enumerate(lines):
        if line.startswith("### "):
            heading = line
        elif match := ENTRY.fullmatch(line):
            entries[number] = (heading, match["words"]), match["sha"], match["entry"]
            issues[number] = (match["issues"] or "").split()
    # What each listed commit brought in: nothing, unless it is a merge.
    brought = {
        sha: set(git("rev-list", f"{sha}^1..{sha}").split()) - {sha}
        for _, sha, _ in entries.values()
    }
    repeats = set()
    for number, (words, sha, _) in entries.items():
        twins = {
            other: len(brought[merge])
            for other, (same, merge, _) in entries.items()
            if words == same and sha in brought[merge]
        }
        if not twins:
            continue
        repeats.add(number)
        # The outermost, where a merged branch held merges of its own.
        kept = max(twins, key=twins.get)
        if new := [link for link in issues[number] if link not in issues[kept]]:
            issues[kept] += new
            lines[kept] = f"{entries[kept][2]}, refs {' '.join(issues[kept])}"
    return "\n".join(line for n, line in enumerate(lines) if n not in repeats)


def main(argv=None):
    """Run one check; the module docstring describes each."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("title").add_argument("record", type=Path)
    sub.add_parser("depth").add_argument("product", choices=PRODUCTS)
    missed = sub.add_parser("missed")
    missed.add_argument("product", choices=PRODUCTS)
    missed.add_argument("commit")
    sub.add_parser("once")
    args = parser.parse_args(argv)
    if args.command == "once":
        sys.stdout.write(once(sys.stdin.read()))
        return 0
    if args.command == "title":
        found = check_title(json.loads(args.record.read_text()))
        what, then = "Pull request title", f" ({SPEC}); then re-run this job."
    elif args.command == "depth":
        found, what, then = check_depth(args.product), "Release Please", ""
    else:
        lines, found = check_missed(args.product, args.commit)
        what, then = "This release", ""
        print("\n".join(lines), end="\n" if lines else "")
    sys.stdout.flush()
    for problem in found:
        print(f"::error::{what}: {problem}{then}")
    return 1 if found else 0


if __name__ == "__main__":
    # commitlint's packages, which title starts, never see the job's token.
    os.environ.pop("GH_TOKEN", None)
    sys.exit(main())
