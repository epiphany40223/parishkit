#!/usr/bin/env python3
"""Release-time checks for a Sync image (#2209), run by sync-release.yml.

``locks``: every package Sync's image locks must be pinned at the same
version in the lock Sync's CI installed, so the release ships what CI
tested. requirements/sync.txt is checked against the lock that
requirements.txt's ``-c`` line names (Stewardship's today; #2494 may
separate them, and this follows that line rather than naming the file),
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

Exit status: 0 when the check passes, 1 when it refuses (or its inputs
cannot be read), 2 for a usage error. Standard library only.
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SYNC_LOCK = "requirements/sync.txt"
SYNC_BUILD_LOCK = "requirements/sync-build.txt"
# The build lock CI installs before the project (ci.yml, release.yml):
# #2494 changes this one constant if Stewardship separates its locks.
BUILD_CONSTRAINT = "requirements/stewardship-build.txt"
ACCEPTED = "deploy/sync/scan-accepted.json"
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
    args = parser.parse_args(argv)
    if args.command == "locks":
        return check_locks(args.root)
    today = datetime.datetime.now(datetime.UTC).date()
    return check_scan(args.image, args.report, args.accepted, today)


if __name__ == "__main__":
    sys.exit(main())
