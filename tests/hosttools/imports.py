"""What a host package's file imports, for the import rules of each.

The shared package's own rules are in ``test_imports.py`` here; each
product's host tests check their own package with the same helpers
(Sync's, ``tests/sync/host/test_imports.py``). Everything here is static:
the files are parsed, never imported.
"""

import ast
import os
import re
import sys
from pathlib import Path

from . import words

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src"
SHARED = SOURCE / "parishkit" / "hosttools"
SHARED_NAME = "parishkit.hosttools"
SHARED_TESTS = ROOT / "tests" / "hosttools"
# The top-level package, built rather than written out:
# tools/ci/affected.py follows a literal dotted ``parishkit.…`` string in
# host tests as an import, so "parishkit.cli" in a test would put cli and
# what it names into Sync's import closure.
TOP = SHARED_NAME.split(".")[0]


def imports(path, source=SOURCE):
    """Return the absolute module names one file imports.

    A relative import is resolved from the file's own package under
    ``source`` (a file elsewhere has none).
    """
    package = ()
    if path.is_relative_to(source):
        package = path.relative_to(source).with_suffix("").parts[:-1]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*base, *([node.module] if node.module else [])])
            # ``from a import b`` may import module ``a.b``.
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


# Standard modules Ubuntu 24.04's python3 (3.12) lacks: those Debian
# splits into packages of their own, and those newer Pythons added. The
# rest is judged by the running interpreter's list, which is 3.12's in CI.
NOT_ON_THE_HOST = frozenset(
    words(
        "ensurepip idlelib lib2to3 test tkinter turtle turtledemo venv "
        "dbm.gnu dbm.sqlite3 annotationlib compression _colorize _pyrepl"
    )
)


def within(name, packages):
    """Whether a dotted name is one of ``packages`` or inside one."""
    return any(name == m or name.startswith(f"{m}.") for m in packages)


def foreign(names, own):
    """Return the names that are neither standard nor in the ``own``
    packages. A standard module the host's python3 may lack counts as
    foreign."""
    return {
        name
        for name in names
        if (
            name.split(".")[0] not in sys.stdlib_module_names
            or name.split(".")[0] in NOT_ON_THE_HOST
            or within(name, NOT_ON_THE_HOST)
        )
        and not within(name, own)
    }


def bound(path):
    """Return the ``parishkit`` modules one file imports by a plain
    ``import``. That binds ``parishkit``, through which every module
    already imported (in a zipapp, a product's among them) is an
    attribute away, unseen by ``imports``; the shared modules import one
    another relatively instead."""
    return {
        alias.name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Import)
        for alias in node.names
        if within(alias.name, (TOP,))
    }


# Directories that hold no code of this repository's.
NOT_CODE = frozenset(words(".git .venv venv node_modules __pycache__ build dist"))


def python_files(*allowed):
    """Every Python file of the repository but those under ``allowed``."""
    for directory, subdirectories, names in os.walk(ROOT):
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if name not in NOT_CODE and not name.startswith(".")
        )
        here = Path(directory)
        if any(here.is_relative_to(directory) for directory in allowed):
            continue
        yield from (here / name for name in sorted(names) if name.endswith(".py"))


def users(name, *allowed):
    """The repository's Python files outside ``allowed`` that import the
    package ``name`` or a module of it. Every directory is scanned, so a
    new one is covered by default.

    Only a file that has the package's last name as a word, in itself or in its
    path (for a relative import), is parsed: no other can import it, and to
    parse them all takes long."""
    word = re.compile(rf"\b{re.escape(name.rpartition('.')[2])}\b")
    found = []
    for path in python_files(*allowed):
        place = str(path.relative_to(ROOT))
        if not word.search(place) and not word.search(path.read_text("utf-8")):
            continue
        if any(within(each, (name,)) for each in imports(path)):
            found.append(place)
    return found
