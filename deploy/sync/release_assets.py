#!/usr/bin/env python3
"""Make the files of a Sync release, run by sync-release.yml (task 15.2).

    release_assets.py --version X.Y.Z --image IMAGE --updater-sha256 SHA256
        --previous TAG --out DIR [--output FILE]

From this checkout alone, into DIR, a new directory:

- the installer, built by Sync's build tool, as the Dockerfile builds the updater;
- the one-command script, which names that installer by its sha256;
- release.json and SHA256SUMS, by tools/ci/release_record.py, which also checks them.

The same checkout and arguments always give the same bytes. IMAGE is the published
Sync image by its digest; the Caddy image is deploy/sync/caddy-image's. Nothing is
signed here: the workflow's sign job does that, and its build job makes the same files
once before, for a trial, with a digest that is made up.

Each file's sha256 is printed and, given --output ($GITHUB_OUTPUT), appended to FILE as
installer=, script=, record= and sums=.

Exit status: 0 when the files are made, 1 when they are refused, 2 for a usage error.
Standard library only.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "release_record", ROOT / "tools/ci/release_record.py"
)
release_record = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_record)
SYNC = release_record.SYNC
CADDY = ROOT / "deploy/sync/caddy-image"
# The time that the Dockerfile stamps on a tool's files too: the build tool's
# ZIP_EPOCH.
EPOCH = "315532800"


def run(module, *arguments):
    """Run a module of this checkout's host tools, its messages going to the log.
    ``ValueError`` if it fails."""
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    environment["SOURCE_DATE_EPOCH"] = EPOCH
    # -B: no bytecode written into the checkout.
    command = [sys.executable, "-B", "-m", f"parishkit.sync.host.{module}"]
    ran = subprocess.run([*command, *arguments], env=environment, check=False)
    if ran.returncode:
        raise ValueError(f"{module} failed (exit {ran.returncode})")


def make(args):
    """Make the files; the status of ``release_record.py write``, which says why
    when it refuses."""
    args.out.mkdir()
    with tempfile.TemporaryDirectory() as folder:
        files = {
            name: str(Path(folder) / name)
            for name in ("installer", "script", "services")
        }
        release = ("--release", args.version)
        run("tools", SYNC.installer, *release, "--out", files["installer"])
        made = ("--installer", files["installer"], "--out", files["script"])
        run("bootstrap", *release, *made)
        Path(files["services"]).write_text(
            json.dumps({"caddy": CADDY.read_text().strip()})
        )
        options = {
            "tag": SYNC.tag(args.version),
            "image": args.image,
            "updater-sha256": args.updater_sha256,
            "previous": args.previous,
            "out": str(args.out),
            **files,
        }
        given = [
            each for name, value in options.items() for each in (f"--{name}", value)
        ]
        return release_record.main(["--product", SYNC.name, "write", *given])


def main(argv=None):
    """Make the files and say each one's sha256."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--updater-sha256", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        status = make(args)
    except (OSError, ValueError) as error:
        print(f"::error::The release's files cannot be made: {error}")
        return 1
    if status:
        return status
    names = {
        "installer": release_record.installer_name(args.version, SYNC),
        "script": release_record.script_name(args.version, SYNC),
        "record": release_record.NAME,
        "sums": release_record.SUMS,
    }
    lines = []
    for key, name in names.items():
        sha256 = hashlib.sha256((args.out / name).read_bytes()).hexdigest()
        print(f"{sha256}  {name}")
        lines.append(f"{key}={sha256}\n")
    if args.output is not None:
        with open(args.output, "a", encoding="ascii") as stream:
            stream.writelines(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
