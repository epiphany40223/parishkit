#!/usr/bin/env python3
"""Release-time checks for a Sync image (#2209), run by sync-release.yml.

``locks``: every package Sync's image locks must be pinned at the same
version in the lock Sync's CI installed, so the release ships what CI
tested. requirements/sync.txt is checked against the lock that
requirements.txt's ``-c`` line names (requirements/dev.txt since #2494;
this follows that line rather than naming the file),
and requirements/sync-build.txt against BUILD_CONSTRAINT, the build lock CI
installs. A package that differs or is missing there refuses the release,
naming the command that regenerates Sync's lock. There is deliberately no
pull-request-time equality test: Stewardship's lock may move first (a CVE
bump), and Sync then regenerates before its next release.

``scan``: the release's vulnerability gate. It reads one grype JSON report
(``grype ... --only-fixed -o json``) of the Sync image or of the Caddy image
it pairs with, and refuses the release on any High or Critical finding that
has a fixed version, unless ACCEPTED (deploy/sync/scan-accepted.json) lists
it for that image, package and installed version with the date and the
reason the Administrator accepted the risk, and its review-by date has not
passed. The acceptances for an image must be exactly what its scan gates:
an entry that matches no gated finding (the pin moved, or the finding was
fixed) refuses the release until it is removed, so no acceptance outlives
the finding it was made for or carries over to a different version. Every
finding is logged, accepted or not, so the release log shows what shipped.
The Security scan workflow (security-scan.yml) runs this same check, on
the same grype report, weekly and on pull requests that change Sync's image
files (#2516): there a refusal is the alert, and blocks nothing; here it
blocks the release.

``image``: what the image of this release has for a host is this checkout's
(task 15.2). A host runs those files as root, and the image's signature only
says which workflow built it. So the directory SHARE holds exactly the units,
the Caddyfile and the two tools, byte for byte the checkout's or built from it
again, all root's, with the modes the Dockerfile sets; and the image says that
it is of this version, commit, Caddy image and kind of machine. Nothing in the
image runs: a container is made, never started, and its files are copied out.
The updater's sha256, for the release's record, is printed and, given
--output ($GITHUB_OUTPUT), appended to that file as updater_sha256=.

``previous``: prints the tag of the release before this one, by GitHub's list
of published releases, or "none" before the first. A draft is none. With
--releasing it refuses a version that is not newer than every published one.

``again``: the version and the release before it, which an earlier job worked out
and --version and --previous give, are what this checkout and GitHub say now. For
a tag's run the tag names this version, and no release as new as it is published:
an approval may come long after another release.

Exit status: 0 when the check passes, 1 when it refuses (or its inputs
cannot be read), 2 for a usage error. Standard library only.
"""

import argparse
import datetime
import hashlib
import io
import json
import os
import re
import runpy
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
SYNC_LOCK = "requirements/sync.txt"
SYNC_BUILD_LOCK = "requirements/sync-build.txt"
# The build lock CI installs before the project (ci.yml, release.yml); #2494
# kept it shared, as the products' only build lock.
BUILD_CONSTRAINT = "requirements/stewardship-build.txt"
ACCEPTED = "deploy/sync/scan-accepted.json"
VERSION_FILE = "src/parishkit/sync/version.py"
IMAGES = ("sync", "caddy")
GATED_SEVERITIES = ("High", "Critical")
# Every severity and fix state grype reports. Anything else (null, a new
# word) refuses: an unrecognized value must never read as ungated.
SEVERITIES = {"Unknown", "Negligible", "Low", "Medium", *GATED_SEVERITIES}
FIX_STATES = {"fixed", "not-fixed", "wont-fix", "unknown"}
# What a lock pins: "name==version", before any marker or hash option.
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
ENTRY_KEYS = {
    "image",
    "vulnerability",
    "package",
    "version",
    "accepted_on",
    "review_by",
    "reason",
}

# What the image has for a host, and the tools that are built into it.
SHARE = PurePosixPath("/usr/local/share/parishkit-sync")
COMMAND, UPDATER = "parishkit-sync", "parishkit-sync-update"
EPOCH = "315532800"  # The Dockerfile's, for the same bytes.
# Sync's release tags, and no other product's.
TAG = re.compile(r"sync-v((?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2})")


def log(message):
    """One line of the check's log on stderr."""
    print(f"release_check: {message}", file=sys.stderr, flush=True)


def normalize(name):
    """A package name in PEP 503 normal form."""
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(text):
    """``{normalized name: {(version, marker)}}`` for one lock's text.

    A universal lock may pin one package more than once, under different
    markers, so each name maps to every (version, marker) it is pinned at.
    The marker is the text after ";" up to a line continuation or hash
    option, whitespace collapsed; "" when there is none.
    """
    found = {}
    for line in text.splitlines():
        match = PIN.match(line.strip())
        if not match:
            continue
        rest = line.strip()[match.end() :].split("--hash", 1)[0]
        rest = rest.rstrip().removesuffix("\\").strip()
        marker = " ".join(rest[1:].split()) if rest.startswith(";") else ""
        pinned = (match.group(2), marker)
        found.setdefault(normalize(match.group(1)), set()).add(pinned)
    return found


def shown(pinned):
    """Pins as text: "1.0", or "1.0 ; marker" for a marked one."""
    return ", ".join(
        f"{version} ; {marker}" if marker else version
        for version, marker in sorted(pinned)
    )


def regenerate_command(text):
    """The compile command a lock's header records, or None."""
    for line in text.splitlines():
        if "pip compile" in line:
            return line.lstrip("# ").strip()
    return None


def ci_constraint(root):
    """The lock requirements.txt's single ``-c`` line names, or None."""
    lines = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
    named = [line.split(None, 1)[1].strip() for line in lines if line.startswith("-c ")]
    return named[0] if len(named) == 1 else None


def lock_drift(root, lock, constraint):
    """The refusals for one Sync lock against the lock CI installed."""
    text = (root / lock).read_text(encoding="utf-8")
    against = pins((root / constraint).read_text(encoding="utf-8"))
    refusals = []
    for name, pinned in sorted(pins(text).items()):
        if name not in against:
            refusals.append(f"{lock}: {name} is not in {constraint}")
            continue
        theirs = against[name]
        if len(theirs) == 1:
            # CI could install only that version, whatever its marker.
            ((version, _marker),) = theirs
            same = {v for v, _m in pinned} == {version}
        else:
            # Pinned under several markers: which one CI installed depends on
            # the marker, so each of Sync's pins must be one of CI's exactly.
            same = pinned <= theirs
        if not same:
            refusals.append(
                f"{lock}: {name} {shown(pinned)} but {constraint} pins {shown(theirs)}"
            )
    if refusals:
        command = regenerate_command(text) or f"the command in {lock}'s header"
        refusals.append(f"regenerate {lock} with: {command}")
    return refusals


def check_locks(root):
    """Exit status of ``locks``: 0 when both Sync locks match CI's."""
    constraint = ci_constraint(root)
    if constraint is None:
        log("requirements.txt must name exactly one -c lock (what CI installs)")
        return 1
    try:
        refusals = lock_drift(root, SYNC_LOCK, constraint)
        refusals += lock_drift(root, SYNC_BUILD_LOCK, BUILD_CONSTRAINT)
    except OSError as error:
        log(f"cannot read a lock: {error}")
        return 1
    for refusal in refusals:
        log(f"refused: {refusal}")
    if not refusals:
        log(
            f"{SYNC_LOCK} matches {constraint}; "
            f"{SYNC_BUILD_LOCK} matches {BUILD_CONSTRAINT}"
        )
    return 1 if refusals else 0


def unique_keys(pairs):
    """A JSON object's pairs as a dict, refusing a repeated key: json keeps
    the last copy silently, which could hide an entry's field or a report's
    matches."""
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"repeated key {key!r}")
        data[key] = value
    return data


def strict_json(path):
    """A JSON file, with repeated keys refused (see unique_keys)."""
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def accepted_entries(path, today):
    """ACCEPTED's entries, checked: each names an image, a vulnerability, a
    package and its installed version, an accepted_on date not in the
    future, a review_by date after it and a reason, and no two name the same
    finding (a hidden copy could keep an expired acceptance alive). Raises
    ValueError naming the first entry that is not."""
    data = strict_json(path)
    entries = data.get("accepted") if isinstance(data, dict) else None
    if not isinstance(entries, list) or set(data) != {"accepted"}:
        raise ValueError('expected {"accepted": [...]}')
    seen = {}
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
            raise ValueError(f"entry {number} needs exactly {sorted(ENTRY_KEYS)}")
        if entry["image"] not in IMAGES:
            raise ValueError(f"entry {number}: image must be one of {IMAGES}")
        days = {}
        for key in ("accepted_on", "review_by"):
            try:
                days[key] = datetime.date.fromisoformat(entry[key])
            except (TypeError, ValueError):
                raise ValueError(f"entry {number}: {key} is not a date") from None
        if days["accepted_on"] > today:
            raise ValueError(f"entry {number}: accepted_on is in the future")
        if days["review_by"] <= days["accepted_on"]:
            raise ValueError(f"entry {number}: review_by is not after accepted_on")
        for key in ("vulnerability", "package", "version", "reason"):
            if not isinstance(entry[key], str) or not entry[key].strip():
                raise ValueError(f"entry {number}: {key} is empty")
        finding = (entry["image"], entry["vulnerability"], entry["package"])
        finding += (entry["version"],)
        if finding in seen:
            raise ValueError(f"entry {number} repeats entry {seen[finding]}")
        seen[finding] = number
    return entries


def gated(report):
    """The report's fixed High and Critical findings, as
    ``(vulnerability, package, version, severity, fixed in)``.

    Raises ValueError for a report that is not grype's JSON shape, or a
    match without the fields that classify it: a malformed report must
    refuse the release, never pass as a clean scan.
    """
    matches = report.get("matches") if isinstance(report, dict) else None
    if not isinstance(matches, list):
        raise ValueError("the report has no matches list (not grype JSON)")
    found = []
    for number, match in enumerate(matches, 1):
        try:
            vulnerability, artifact = match["vulnerability"], match["artifact"]
            vid, severity = vulnerability["id"], vulnerability["severity"]
            state = vulnerability["fix"]["state"]
            package, version = artifact["name"], artifact["version"]
        except (KeyError, TypeError):
            raise ValueError(
                f"match {number} lacks its id, severity, fix, name or version"
            ) from None
        # Acceptances match on these exact strings: a missing or non-string
        # value must not fall back to a placeholder an entry could name.
        for value in (vid, package, version):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"match {number}: {value!r} is not a name")
        if severity not in SEVERITIES or state not in FIX_STATES:
            raise ValueError(
                f"match {number} ({vid}): unknown severity {severity!r} "
                f"or fix state {state!r}"
            )
        if severity not in GATED_SEVERITIES or state != "fixed":
            continue
        fixed = ", ".join(vulnerability["fix"].get("versions") or []) or "?"
        found.append((vid, package, version, severity, fixed))
    return sorted(set(found))


def check_scan(image, report_path, accepted_path, today):
    """Exit status of ``scan``: 0 when every gated finding is accepted by an
    entry not past its review-by date, and every entry for the image
    matches a gated finding. ``today`` is the UTC date (main passes it)."""
    try:
        report = strict_json(Path(report_path))
        findings = gated(report)
        entries = accepted_entries(Path(accepted_path), today)
    except (OSError, ValueError) as error:
        log(f"refused: cannot read the scan inputs: {error}")
        return 1
    accepted = {
        (entry["vulnerability"], entry["package"], entry["version"]): entry
        for entry in entries
        if entry["image"] == image
    }
    unaccepted, matched = 0, set()
    for vulnerability, package, version, severity, fixed in findings:
        what = f"{image}: {package} {version} {vulnerability} {severity}"
        what += f" (fixed in {fixed})"
        key = (vulnerability, package, version)
        entry = accepted.get(key)
        matched.add(key)
        if entry is None:
            log(f"refused: {what}")
            unaccepted += 1
        elif datetime.date.fromisoformat(entry["review_by"]) < today:
            due = entry["review_by"]
            log(f"refused: {what}: its acceptance was due for review by {due}")
            unaccepted += 1
        else:
            log(f"accepted on {entry['accepted_on']}: {what}: {entry['reason']}")
    # An entry that matched nothing this scan gates is stale, so refused.
    stale = sorted(set(accepted) - matched)
    for vulnerability, package, version in stale:
        log(
            f"refused: {image}: the acceptance of {package} {version} "
            f"{vulnerability} matches no fixable High or Critical finding"
        )
    if unaccepted:
        log(
            f"{unaccepted} unaccepted finding(s) in the {image} image: re-pin "
            "to a fixed image or lock, or record (or re-check) the "
            "Administrator's acceptance, dated, with the reason and a "
            f"review-by date, in {ACCEPTED}"
        )
    if stale:
        log(
            f"{len(stale)} stale acceptance(s) for the {image} image: remove "
            f"them from {ACCEPTED}, which must match exactly what the scan gates"
        )
    if unaccepted or stale:
        return 1
    log(f"{image}: no unaccepted fixable High or Critical finding")
    return 0


class Unanswered(Exception):
    """A program gave no answer that can be used, which says nothing about what was
    asked."""


def answer(*command, env=None, limit=300):
    """What ``command`` prints. Its messages go to the log."""
    try:
        ran = subprocess.run(
            command, stdout=subprocess.PIPE, check=False, timeout=limit, env=env
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unanswered(f"{' '.join(command[:2])}: {error}") from None
    if ran.returncode:
        raise Unanswered(f"{' '.join(command[:2])} failed (exit {ran.returncode})")
    return ran.stdout


def built(name, version):
    """The host tool ``name`` as the Dockerfile builds it, from this checkout."""
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    environment["SOURCE_DATE_EPOCH"] = EPOCH
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / name
        # -B: no bytecode written into the checkout.
        command = (sys.executable, "-B", "-m", "parishkit.sync.host.tools", name)
        answer(*command, "--release", version, "--out", str(out), env=environment)
        return out.read_bytes()


def host_files(version):
    """What the image must have at SHARE, by path: each file's bytes, or None for a
    directory."""
    host = SHARE / "host"
    files = {SHARE: None, host: None}
    deploy = ROOT / "deploy/sync"
    for path in (deploy / "Caddyfile", *sorted((deploy / "host").iterdir())):
        files[host / path.name] = path.read_bytes()
    files[host / COMMAND] = built(COMMAND, version)
    files[SHARE / UPDATER] = built(UPDATER, version)
    return files


def shipped(image):
    """The entries of a tar archive of what ``image`` has at SHARE: each one's path,
    kind, owner, mode and bytes."""
    container = answer("docker", "create", image).decode().strip()
    try:
        archive = answer("docker", "cp", f"{container}:{SHARE}", "-")
    finally:
        try:
            answer("docker", "rm", container)
        except Unanswered as error:  # On a runner that is thrown away.
            log(f"container {container} is left behind: {error}")
    found = []
    try:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for entry in tar:
                kind = "file" if entry.isreg() else "directory" if entry.isdir() else ""
                data = tar.extractfile(entry).read() if entry.isreg() else None
                mode, owner = entry.mode & 0o7777, (entry.uid, entry.gid)
                found.append((SHARE.parent / entry.name, kind, owner, mode, data))
    except tarfile.TarError as error:
        raise Unanswered(f"docker cp gave no whole archive ({error})") from None
    return found


def file_differences(found, expected):
    """How the entries ``found`` differ from the files ``expected``."""
    seen = set()
    for path, kind, owner, mode, data in found:
        name = repr(str(path))  # The image's own word.
        if path in seen:
            yield f"{name} is there twice"
        seen.add(path)
        if path not in expected:
            yield f"{name} does not belong there"
            continue
        wanted = expected[path]
        if kind != ("directory" if wanted is None else "file"):
            yield f"{name} is of another kind"
            continue
        if owner != (0, 0):
            yield f"{name} is not root's"
        if mode != (0o755 if wanted is None else 0o644):
            yield f"{name} has the mode {mode:04o}"
        if data != wanted:
            yield f"{name} is not the checkout's"
    for path in expected.keys() - seen:
        yield f"{str(path)!r} is missing"


def says(image):
    """What ``image`` says of itself."""
    try:
        (found,) = json.loads(answer("docker", "image", "inspect", image))
        labels = found["Config"]["Labels"] or {}
        return {
            "the system": found["Os"],
            "the kind of machine": found["Architecture"],
            "the version": labels.get("org.opencontainers.image.version"),
            "the commit": labels.get("org.opencontainers.image.revision"),
            "the Caddy image": labels.get("io.parishkit.sync.caddy-image"),
        }
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise Unanswered(f"docker image inspect: {error!r}") from None


def check_image(image, version, commit, output):
    """Exit status of ``image``."""
    caddy = (ROOT / "deploy/sync/caddy-image").read_text().strip()
    wanted = dict(
        zip(
            ("the system", "the kind of machine", "the version", "the commit")
            + ("the Caddy image",),
            ("linux", "amd64", version, commit, caddy),
            strict=True,
        )
    )
    try:
        expected = host_files(version)
        wrong = [
            f"{what} is {found!r}, not {wanted[what]!r}"
            for what, found in says(image).items()
            if found != wanted[what]
        ]
        wrong += file_differences(shipped(image), expected)
    except (Unanswered, OSError, ValueError) as error:
        log(f"refused: the image could not be compared: {error}")
        log("this is not the image's fault; re-run this run's failed jobs")
        return 1
    for each in sorted(wrong):
        log(f"refused: the image is not this commit's: {each}")
    if wrong:
        log("never sign or use this image")
        return 1
    sha256 = hashlib.sha256(expected[SHARE / UPDATER]).hexdigest()
    log(f"the image's {len(expected) - 2} host files are this commit's")
    print(f"updater_sha256={sha256}")
    if output is not None:
        with open(output, "a", encoding="ascii") as stream:
            stream.write(f"updater_sha256={sha256}\n")
    return 0


def published(repository):
    """The versions of Sync's published releases, as GitHub lists them. The list has
    every product's, so an empty one is no answer."""
    command = ("gh", "api", "--paginate", f"repos/{repository}/releases?per_page=100")
    for pause in (5, 15, None):
        try:
            lines = answer(*command, "--jq", ".[] | [.tag_name, .draft] | @json")
            listed = [json.loads(line) for line in lines.splitlines()]
            if not listed or any(type(draft) is not bool for _, draft in listed):
                raise Unanswered("GitHub's list of releases is empty or malformed")
            tags = [TAG.fullmatch(tag) for tag, draft in listed if not draft]
            return [numbers(tag[1]) for tag in tags if tag]
        except (Unanswered, ValueError, TypeError) as error:
            log(f"cannot list the published releases: {error}")
        if pause is None:
            return None
        time.sleep(pause)


def numbers(version):
    """A dotted version as numbers."""
    return tuple(int(part) for part in version.split("."))


def before(version, releasing, repository):
    """The tag of the release before ``version``, or ``none``; None, once it is said
    why, if nothing says which, or if a ``releasing`` one is not the newest."""
    found = published(repository)
    if found is None:
        log("refused: nothing says which release came before; re-run the failed jobs")
        return None
    if releasing and found and max(found) >= numbers(version):
        newest = ".".join(map(str, max(found)))
        log(f"refused: sync-v{newest} is published, and {version} is not newer")
        return None
    older = [each for each in found if each < numbers(version)]
    return "sync-v" + ".".join(map(str, max(older))) if older else "none"


def check_previous(version, releasing, repository):
    """Exit status of ``previous``."""
    found = before(version, releasing, repository)
    if found is None:
        return 1
    print(found)
    return 0


def check_again(version, previous, environment, root=ROOT):
    """Exit status of ``again``, in a run with the ``environment`` GitHub gives it."""
    ours = runpy.run_path(str(root / VERSION_FILE))["VERSION"]
    if version != ours:
        log(f"refused: the validate job says {version!r}, and {VERSION_FILE} {ours}")
        return 1
    releasing = environment["GITHUB_EVENT_NAME"] == "push"
    tag = environment["GITHUB_REF_NAME"]
    if releasing and tag != f"sync-v{ours}":
        log(f"refused: this commit is version {ours}, and the tag is {tag}")
        return 1
    found = before(ours, releasing, environment["GITHUB_REPOSITORY"])
    if found is None:
        return 1
    if previous != found:
        log(f"refused: the release before {ours} is {found}, not {previous!r}")
        log("if one was published meanwhile, re-run all of this run's jobs")
        return 1
    log(f"this is version {ours}, and the release before it is {found}")
    return 0


def main(argv=None):
    """Run one check; the module docstring describes each."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    locks = sub.add_parser("locks")
    locks.add_argument("--root", type=Path, default=ROOT)
    scan = sub.add_parser("scan")
    scan.add_argument("--image", choices=IMAGES, required=True)
    scan.add_argument("--report", required=True)
    scan.add_argument("--accepted", default=str(ROOT / ACCEPTED))
    image = sub.add_parser("image")
    image.add_argument("name")
    image.add_argument("--version", required=True)
    image.add_argument("--commit", required=True)
    image.add_argument("--output")
    previous = sub.add_parser("previous")
    previous.add_argument("--version", required=True)
    previous.add_argument("--releasing", action="store_true")
    again = sub.add_parser("again")
    again.add_argument("--version", required=True)
    again.add_argument("--previous", required=True)
    args = parser.parse_args(argv)
    if args.command == "image":
        return check_image(args.name, args.version, args.commit, args.output)
    if args.command == "previous":
        repository = os.environ["GITHUB_REPOSITORY"]
        return check_previous(args.version, args.releasing, repository)
    if args.command == "again":
        return check_again(args.version, args.previous, os.environ)
    if args.command == "locks":
        return check_locks(args.root)
    today = datetime.datetime.now(datetime.UTC).date()
    return check_scan(args.image, args.report, args.accepted, today)


if __name__ == "__main__":
    sys.exit(main())
