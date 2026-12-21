#!/usr/bin/env python3
"""Compare the host files in a Stewardship image with this checkout's (#3473).

    release_host_files.py IMAGE [--output FILE]

A host will run these files as root, out of an image it has verified, and the
signature only says that the release workflow built that image. So release.yml
asks this of the digest it pushed, before anything is signed: the directory
holds exactly the three files, byte for byte the checkout's, and the updater's
zipapp (#3582), byte for byte a rebuild from the checkout, all root's, with the
modes the Dockerfile sets (docs/specs/stewardship/operations/spec.md, "Compose
files and images"). compose-core asks the same of the image it builds
(test_compose.py), so a pull request finds what would stop a release.

The zipapp is rebuilt as the Dockerfile builds it: this checkout's build tool
run by the Python that runs this script (the runner's, 3.12, as the image's
is), with this checkout's Stewardship version (version.py) and the build
tool's fixed earliest time. The sha256 of the image's copy, which the
release record names (host-tooling spec, "The release record"), is printed
last and, given --output (release.yml's $GITHUB_OUTPUT), appended to FILE
as ``updater_sha256=SHA256``, once every check has passed.

Nothing in the image runs, as whatever changed a file could also change the
programs that would check it: the container is created, never started, and
`docker cp` hands its directory over as a tar archive, read here in memory.

Exits 0, or 1 with an ``::error::`` line for each difference, or for a docker
command or a rebuild that failed. Standard library only, as the job installs
no packages.
"""

import hashlib
import io
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
SHARE = PurePosixPath("/usr/local/share")
DIRECTORY = SHARE / "parishkit-stewardship"
HOST_FILES = {
    "tools/stewardship-upgrade-host.sh": 0o555,
    "tools/stewardship-prune-images.sh": 0o555,
    "tools/stewardship-ops/predeploy.sql": 0o444,
}
# The updater's zipapp, its mode there, and how the Dockerfile builds it:
# the tool's name, the time stamped on its entries (the build tool's
# ZIP_EPOCH) and where its version comes from.
UPDATER = "parishkit-stewardship-update"
UPDATER_MODE = 0o555
EPOCH = "315532800"
VERSION_FILE = ROOT / "src" / "parishkit" / "stewardship" / "version.py"


class DockerFailed(Exception):
    """A docker command failed, which says nothing about the files."""


class NotRebuilt(Exception):
    """The updater could not be rebuilt here, which says nothing about the
    image."""


def docker(*arguments):
    """Run docker, with its messages going to the log; return its output."""
    result = subprocess.run(["docker", *arguments], stdout=subprocess.PIPE, check=False)
    if result.returncode:
        raise DockerFailed(
            f"docker {arguments[0]} failed (exit {result.returncode}; "
            "its own message is in the log)"
        )
    return result.stdout


def rebuilt():
    """The updater's zipapp built from this checkout as the Dockerfile builds
    it, by the checkout's own build tool, its messages going to the log."""
    version = runpy.run_path(str(VERSION_FILE))["VERSION"]
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / UPDATER
        # -B: no bytecode written into the checkout.
        command = [sys.executable, "-B", "-m", "parishkit.stewardship.host.tools"]
        command += [UPDATER, "--release", version, "--out", str(out)]
        environment = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "SOURCE_DATE_EPOCH": EPOCH,
        }
        result = subprocess.run(command, env=environment, check=False)
        if result.returncode or not out.is_file():
            raise NotRebuilt(
                f"the build tool failed (exit {result.returncode}; its own message "
                "is in the log)"
            )
        return out.read_bytes()


def shipped(image):
    """What the image holds at DIRECTORY, by path: kind, owner, mode, bytes."""
    container = docker("create", image).decode().strip()
    try:
        archive = docker("cp", f"{container}:{DIRECTORY}", "-")
    finally:
        # A container left on a runner that is thrown away harms nothing, so
        # it must not cost a release its version.
        try:
            docker("rm", container)
        except DockerFailed as error:
            print(f"::warning::{error}; container {container} is left behind")
    found = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for entry in tar:
                kind = "file" if entry.isreg() else "directory" if entry.isdir() else ""
                content = tar.extractfile(entry).read() if entry.isreg() else None
                # Older daemons put the file type's bits in the mode as well.
                found[SHARE / entry.name] = (
                    kind,
                    f"{entry.uid}:{entry.gid}",
                    f"{entry.mode & 0o7777:04o}",
                    content,
                )
    except tarfile.TarError as error:
        raise DockerFailed(f"docker cp gave no whole tar archive ({error})") from error
    return found


def differences(found, updater):
    """Say how what shipped() found differs from what the image must hold,
    the updater's zipapp being the bytes ``updater``."""
    checkout = "the checkout's content"
    expected = dict.fromkeys(
        (DIRECTORY, DIRECTORY / "host"), ("directory", 0o755, None, None)
    )
    for name, mode in HOST_FILES.items():
        path = DIRECTORY / "host" / PurePosixPath(name).name
        expected[path] = ("file", mode, (ROOT / name).read_bytes(), checkout)
    expected[DIRECTORY / "host" / UPDATER] = (
        *("file", UPDATER_MODE, updater),
        "the content of a rebuild from the checkout",
    )
    for path in sorted(found.keys() - expected.keys()):
        # Quoted: the name is the image's, and the log obeys "::" lines.
        yield f"{str(path)!r} does not belong there"
    for path, (kind, mode, content, source) in expected.items():
        if path not in found:
            yield f"{path} is missing"
            continue
        found_kind, owner, found_mode, found_content = found[path]
        if found_kind != kind:
            yield f"{path} is not a {kind}"
            continue
        if owner != "0:0":
            yield f"{path} is owned by {owner}, not 0:0"
        if found_mode != f"{mode:04o}":
            yield f"{path} has mode {found_mode}, not {mode:04o}"
        if found_content != content:
            yield f"{path} does not have {source}"


def main(arguments):
    """Check the one image named; return the exit status."""
    output = None
    if len(arguments) == 3 and arguments[1] == "--output":
        arguments, output = arguments[:1], arguments[2]
    if len(arguments) != 1 or arguments[0].startswith("-"):
        print("usage: release_host_files.py IMAGE [--output FILE]", file=sys.stderr)
        return 2
    try:
        updater = rebuilt()
    except NotRebuilt as error:
        print(
            f"::error::The updater could not be rebuilt from this checkout: {error}. "
            "Nothing was asked of the image. Unless that message says the build "
            "tool refused this checkout, re-run this run's failed jobs."
        )
        return 1
    try:
        found = shipped(arguments[0])
        wrong = list(differences(found, updater))
    except DockerFailed as error:
        print(
            f"::error::The image's host files could not be read: {error}. Unless "
            f"that message says {DIRECTORY} does not exist, this is not the "
            "image's fault: re-run this run's failed jobs."
        )
        return 1
    for difference in wrong:
        print(f"::error::The image's host files are not this checkout's: {difference}")
    if wrong:
        print(
            "Never sign or use this image. The build must copy these files "
            "unchanged, so find out what changed them before building again."
        )
        return 1
    # Of the copy taken out of the image, the bytes a host takes and checks
    # (HT-R-049), not of the rebuild: they are equal only because the check
    # above held them so.
    sha256 = hashlib.sha256(found[DIRECTORY / "host" / UPDATER][3]).hexdigest()
    print(
        f"The image's {len(HOST_FILES)} host files and its updater are this "
        f"checkout's; the updater's sha256 is {sha256}."
    )
    if output is not None:
        with open(output, "a", encoding="ascii") as stream:
            stream.write(f"updater_sha256={sha256}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
