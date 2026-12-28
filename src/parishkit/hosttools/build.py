"""Build a host tool's zipapp, reproducibly.

Each tool is one zipapp composed from a named list of modules, its
product's own and this package's (docs/specs/sync/host-tooling/spec.md,
Delivery). Each product names its tools (``Tool``) in a module of its
own (Sync's is ``parishkit.sync.host.tools``) and builds them with
``main``:

- its first line is ``#!/usr/bin/python3 -IS``;
- ``__main__.py`` is ``runtime``'s source followed by a launcher with the
  tool's name, release, needed standard modules, modules, entry point and
  platform words stamped in, so the host checks run before any module of
  the package is imported, name the product's supported systems, and the
  tool can only run the release it was built for;
- the packages stay nested (``parishkit/hosttools/...``,
  ``parishkit/sync/host/...``), each with its parents' ``__init__.py``,
  so none of their modules can shadow a standard one;
- the bytes depend only on the sources, the tool and the release: entries
  are stored (not compressed), sorted, with one fixed time
  (``SOURCE_DATE_EPOCH``) and fixed modes, so CI can rebuild a release
  asset and compare.

The build tool runs on a developer's machine or in CI, never on a host,
and is never put in a zipapp. Usage, through a product's module (with
``SOURCE_DATE_EPOCH`` set):
``python -m parishkit.sync.host.tools TOOL --release X.Y.Z --out FILE``.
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
# This package, whose runtime starts every zipapp, and the top-level
# package every module a zipapp carries is in.
PACKAGE = "parishkit.hosttools"
TOP = "parishkit"

# Modules only the test-stamped build may carry (R-REF-8, R-OTH-21), and
# modules no tool carries, each by its last name in whatever package:
# this one's build and runtime (whose source starts ``__main__.py``
# instead), and each product's tools module, which runs build on a
# developer's machine or in CI, never on a host; and the bootstrap modules,
# which stamp the script that fetches a zipapp.
TEST_ONLY = frozenset({"testmode", "e2e"})
NEVER = frozenset({"bootstrap", "build", "runtime", "tools"})

# A release, X.Y.Z, each part at most nine digits, as a product's
# recorded state holds it (Sync's state.VERSION): a longer one's
# installer would refuse its own record.
RELEASE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
DIGITS = re.compile(r"[0-9]+")

# A zip file can hold only times from 1980 to 2107.
ZIP_EPOCH = 315532800
ZIP_END = 4354819199


@dataclasses.dataclass(frozen=True)
class Tool:
    """One zipapp: its name, its modules and where it starts.

    ``modules`` are full module names (``parishkit.hosttools.durable``,
    ``parishkit.sync.host.command``), imported in this order; ``entry``
    is the one whose ``main(release)`` runs the tool; ``needs`` are the
    standard modules ``runtime`` checks for first. Only a tool with
    ``published`` false (the test-stamped build) may carry ``TEST_ONLY``
    modules. ``platform``, which every tool must be given, is what
    ``runtime``'s refusals say of the systems it is for: the product's
    supported set in words and how to install the standard modules there
    (``platforms.runtime_words``), each plain printable ASCII.
    """

    name: str
    modules: tuple[str, ...]
    entry: str
    needs: tuple[str, ...] = ()
    published: bool = True
    platform: tuple[str, str] = dataclasses.field(kw_only=True)


def check(tool, release):
    """Refuse a tool or release the zipapp must not be built from."""
    if not RELEASE.fullmatch(release):
        raise ValueError(f"release {release!r} is not X.Y.Z")
    if not all(
        name.startswith(f"{TOP}.")
        and all(part.isidentifier() for part in name.split("."))
        for name in tool.modules
    ):
        raise ValueError(f"{tool.name}: a module name is not a dotted name in {TOP}")
    for need in tool.needs:
        top = need.split(".")[0]
        if top not in sys.stdlib_module_names or top == "parishkit":
            # They are imported before the checks finish: standard only.
            raise ValueError(f"{tool.name}: needs {need!r}, not a standard module")
    if tool.entry not in tool.modules:
        raise ValueError(f"{tool.name}: entry {tool.entry!r} is not in its modules")
    if not (
        isinstance(tool.platform, tuple)
        and len(tool.platform) == 2
        and all(
            isinstance(words, str) and words and words.isascii() and words.isprintable()
            for words in tool.platform
        )
    ):
        # Stamped into __main__.py, which is ASCII, and said in a refusal.
        raise ValueError(
            f"{tool.name}: platform must be two plain printable ASCII strings"
        )
    never = sorted(name for name in tool.modules if name.rsplit(".", 1)[-1] in NEVER)
    if never:
        raise ValueError(f"{tool.name}: may not carry {never}")
    test_only = sorted(
        name for name in tool.modules if name.rsplit(".", 1)[-1] in TEST_ONLY
    )
    if tool.published and test_only:
        raise ValueError(f"{tool.name}: a published tool may not carry {test_only}")


def parents(tool):
    """Return the ``__init__.py`` of every package ``tool``'s modules are
    in, and of each package above it, as paths in the zipapp: importing a
    module runs them, so they travel with it. The import rules keep them
    standard-library only."""
    found = set()
    for name in tool.modules:
        parts = name.split(".")[:-1]
        for end in range(1, len(parts) + 1):
            found.add("/".join(parts[:end]) + "/__init__.py")
    return sorted(found)


def launcher(tool, release, runtime_source):
    """Return ``__main__.py``: ``runtime``'s source, then the stamped call.

    The stamped values are written with ``repr`` of plain strings and
    tuples, which every Python 3 parses.
    """
    call = (
        f"\n\n# Stamped in by {PACKAGE}.build.\n"
        'if __name__ == "__main__":\n'
        f"    run({tool.name!r}, {tuple(tool.needs)!r}, {tuple(tool.modules)!r},\n"
        f"        {tool.entry!r}, {release!r},\n"
        f"        {tuple(tool.platform)!r})\n"
    )
    return runtime_source.rstrip(b"\n") + call.encode("ascii")


def entries(tool, release, source):
    """Return the zipapp's entries as sorted (name, bytes) pairs.

    ``source`` is the directory holding the ``parishkit`` package (the
    repository's ``src``).
    """
    check(tool, release)
    files = {name: (source / name).read_bytes() for name in parents(tool)}
    for name in tool.modules:
        path = name.replace(".", "/") + ".py"
        files[path] = (source / path).read_bytes()
    runtime = source / PACKAGE.replace(".", "/") / "runtime.py"
    files["__main__.py"] = launcher(tool, release, runtime.read_bytes())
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


def main(argv, tools, prog):
    """Build one of a product's ``tools`` (its name to its ``Tool``) to
    ``--out``; ``prog`` is how the product's module is run, for usage."""
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("tool", choices=sorted(tools))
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
    source = Path(__file__).resolve().parents[2]
    try:
        data = zipapp(tools[args.tool], args.release, source, int(epoch))
    except ValueError as error:
        parser.error(str(error))
    args.out.write_bytes(data)
    return 0


if __name__ == "__main__":
    # Run alone, there is no tool to build: each product's tools module
    # runs main with its own. A usage error, never a silent success.
    argparse.ArgumentParser(prog=f"python -m {PACKAGE}.build").error(
        "run a product's tools module instead "
        "(Sync's: python -m parishkit.sync.host.tools)"
    )
