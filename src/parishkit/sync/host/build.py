"""Build a host tool's zipapp, reproducibly.

Each tool is one zipapp composed from a named list of this package's
modules (docs/specs/sync/host-tooling/spec.md, Delivery):

- its first line is ``#!/usr/bin/python3 -IS``;
- ``__main__.py`` is ``runtime``'s source followed by a launcher with the
  tool's name, release, needed standard modules, modules and entry point
  stamped in, so the host checks run before any module of the package is
  imported, and the tool can only run the release it was built for;
- the package stays nested (``parishkit/sync/host/...``) so none of its
  modules can shadow a standard one;
- the bytes depend only on the sources, the tool and the release: entries
  are stored (not compressed), sorted, with one fixed time
  (``SOURCE_DATE_EPOCH``) and fixed modes, so CI can rebuild a release
  asset and compare.

The build tool runs on a developer's machine or in CI, never on a host,
and is never put in a zipapp. Usage (with ``SOURCE_DATE_EPOCH`` set):
``python -m parishkit.sync.host.build TOOL --release X.Y.Z --out FILE``.
"""

import argparse
import dataclasses
import io
import os
import re
import sys
import time
import zipfile
from pathlib import Path

SHEBANG = b"#!/usr/bin/python3 -IS\n"
PACKAGE = "parishkit.sync.host"

# The package's parents travel with it: importing the package runs them.
# The import rules keep both standard-library only.
PARENTS = ("parishkit/__init__.py", "parishkit/sync/__init__.py")

# Modules only the test-stamped build may carry (R-REF-8, R-OTH-21), and
# modules no tool carries as a module.
TEST_ONLY = frozenset({"testmode", "e2e"})
NEVER = frozenset({"build", "runtime"})

# A release, X.Y.Z, each part at most nine digits, as state.VERSION holds
# it: a longer one's installer would refuse its own state.json.
RELEASE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
DIGITS = re.compile(r"[0-9]+")

# A zip file can hold only times from 1980 to 2107.
ZIP_EPOCH = 315532800
ZIP_END = 4354819199


@dataclasses.dataclass(frozen=True)
class Tool:
    """One zipapp: its name, its modules and where it starts.

    ``modules`` are module names within the package; ``entry`` is the one
    whose ``main(release)`` runs the tool; ``needs`` are the standard
    modules ``runtime`` checks for first. Only a tool with ``published``
    false (the test-stamped build) may carry ``TEST_ONLY`` modules.
    """

    name: str
    modules: tuple[str, ...]
    entry: str
    needs: tuple[str, ...] = ()
    published: bool = True


# Each tool's pull request adds it here (the end-to-end test in 8.1). The
# host command is built into Sync's image (deploy/sync/Dockerfile) and
# installed from it; the installer is a release asset (9.1). Neither
# needs ``ssl``: the installer downloads with curl (R-OTH-8), so B-27's
# check for it, made for an HTTPS client of its own, is gone. Its
# successor is 7.2b's apt step, which installs curl and ca-certificates
# before any download: a host without them gets them, not a refusal.
TOOLS: dict[str, Tool] = {
    "parishkit-sync": Tool(
        "parishkit-sync",
        (
            *("backup", "command", "durable", "flow", "host", "layout", "locks"),
            *("oneoff", "output", "paths", "state", "supervise", "syscalls"),
        ),
        "command",
    ),
    "parishkit-sync-install": Tool(
        "parishkit-sync-install",
        (
            *("backup", "download", "durable", "flow", "host", "installer"),
            *("layout", "locks", "oneoff", "output", "packages", "paths"),
            *("preflight", "release", "state", "supervise", "syscalls"),
        ),
        "installer",
    ),
}


def check(tool, release):
    """Refuse a tool or release the zipapp must not be built from."""
    if not RELEASE.fullmatch(release):
        raise ValueError(f"release {release!r} is not X.Y.Z")
    if not all(name.isidentifier() for name in tool.modules):
        raise ValueError(f"{tool.name}: a module name is not an identifier")
    for need in tool.needs:
        top = need.split(".")[0]
        if top not in sys.stdlib_module_names or top == "parishkit":
            # They are imported before the checks finish: standard only.
            raise ValueError(f"{tool.name}: needs {need!r}, not a standard module")
    if tool.entry not in tool.modules:
        raise ValueError(f"{tool.name}: entry {tool.entry!r} is not in its modules")
    if NEVER & set(tool.modules):
        raise ValueError(
            f"{tool.name}: may not carry {sorted(NEVER & set(tool.modules))}"
        )
    if tool.published and TEST_ONLY & set(tool.modules):
        raise ValueError(
            f"{tool.name}: a published tool may not carry "
            f"{sorted(TEST_ONLY & set(tool.modules))}"
        )


def launcher(tool, release, runtime_source):
    """Return ``__main__.py``: ``runtime``'s source, then the stamped call.

    The stamped values are written with ``repr`` of plain strings and
    tuples, which every Python 3 parses.
    """
    modules = tuple(f"{PACKAGE}.{name}" for name in tool.modules)
    call = (
        "\n\n# Stamped in by parishkit.sync.host.build.\n"
        'if __name__ == "__main__":\n'
        f"    run({tool.name!r}, {tuple(tool.needs)!r}, {modules!r},\n"
        f"        {PACKAGE + '.' + tool.entry!r}, {release!r})\n"
    )
    return runtime_source.rstrip(b"\n") + call.encode("ascii")


def entries(tool, release, source):
    """Return the zipapp's entries as sorted (name, bytes) pairs.

    ``source`` is the directory holding the ``parishkit`` package (the
    repository's ``src``).
    """
    check(tool, release)
    host = source / "parishkit" / "sync" / "host"
    files = {name: (source / name).read_bytes() for name in PARENTS}
    files["parishkit/sync/host/__init__.py"] = (host / "__init__.py").read_bytes()
    for name in tool.modules:
        files[f"parishkit/sync/host/{name}.py"] = (host / f"{name}.py").read_bytes()
    files["__main__.py"] = launcher(tool, release, (host / "runtime.py").read_bytes())
    return sorted(files.items())


def zipapp(tool, release, source, epoch):
    """Return the zipapp's bytes; the same inputs always give the same bytes."""
    stamp = time.gmtime(min(max(int(epoch), ZIP_EPOCH), ZIP_END))[:6]
    buffer = io.BytesIO()
    buffer.write(SHEBANG)
    # Written after the shebang, so the archive's offsets count it.
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, data in entries(tool, release, source):
            info = zipfile.ZipInfo(name, stamp)
            info.create_system = 3  # Unix, so the mode below is read
            info.external_attr = 0o100644 << 16  # a plain file, rw-r--r--
            archive.writestr(info, data)
    return buffer.getvalue()


def main(argv=None):
    """Build one tool's zipapp to ``--out``."""
    parser = argparse.ArgumentParser(prog="python -m parishkit.sync.host.build")
    parser.add_argument("tool", choices=sorted(TOOLS))
    parser.add_argument("--release", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "")
    if not DIGITS.fullmatch(epoch) or not ZIP_EPOCH <= int(epoch) <= ZIP_END:
        # The image's build stage uses ZIP_EPOCH, a fixed time, not the
        # commit's (deploy/sync/Dockerfile); any time a zip file can hold
        # gives the same bytes from the same inputs.
        parser.error(
            f"set SOURCE_DATE_EPOCH to the zipapp's fixed time, in seconds from "
            f"{ZIP_EPOCH} to {ZIP_END} (the image builds with {ZIP_EPOCH})"
        )
    source = Path(__file__).resolve().parents[3]
    try:
        data = zipapp(TOOLS[args.tool], args.release, source, int(epoch))
    except ValueError as error:
        parser.error(str(error))
    args.out.write_bytes(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
