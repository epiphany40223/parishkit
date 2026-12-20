"""Stewardship's host tools as the shared build makes them (tier L).

``tools.TOOLS`` names Stewardship's one zipapp, the updater, of modules
of its package and the shared one (``parishkit.hosttools``); the shared
``build`` makes it, and its own tests are in ``tests/hosttools``. Here:
the tool carries every module its entry imports, ``tools.main`` builds
as ``build`` does, the zipapp is the same bytes from the same inputs,
and it starts the updater's own entry point.
"""

import ast
import io
import zipfile
from pathlib import Path

import pytest

from parishkit.hosttools import build
from parishkit.stewardship.host import tools

SOURCE = Path(build.__file__).resolve().parents[2]
EPOCH = 1_796_385_600  # 2026-12-04T12:00:00Z
UPDATER = tools.TOOLS["parishkit-stewardship-update"]


def imported(module):
    """The modules of ``parishkit`` that ``module`` (a full name) imports,
    as full names, read from its source (relative and absolute imports);
    a name that is not a module is left out."""
    path = SOURCE / (module.replace(".", "/") + ".py")
    package = module.rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            bases, names = [alias.name for alias in node.names], []
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                anchor = parts[: len(parts) - node.level + 1]
                base = ".".join([*anchor, *([node.module] if node.module else [])])
            else:
                base = node.module
            bases, names = [base], [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in [*bases, *names]:
            file = SOURCE / (name.replace(".", "/") + ".py")
            if name.startswith("parishkit.") and file.is_file():
                found.add(name)
    return found


@pytest.mark.parametrize("tool", tools.TOOLS.values(), ids=lambda tool: tool.name)
def test_every_tool_carries_every_module_its_entry_imports_and_no_other(tool):
    # runtime imports the tool's modules up front: one its entry needs but
    # the zipapp lacks would only fail on a host.
    needed, queue = set(), [tool.entry]
    while queue:
        module = queue.pop()
        if module not in needed:
            needed.add(module)
            queue.extend(imported(module))
    assert needed == set(tool.modules)


def test_its_tools_build_as_the_shared_build_does(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    out = tmp_path / "parishkit-stewardship-update"
    argv = ["parishkit-stewardship-update", "--release", "1.2.3", "--out", str(out)]
    assert tools.main(argv) == 0
    assert out.read_bytes() == build.zipapp(UPDATER, "1.2.3", SOURCE, EPOCH)
    assert out.read_bytes() == build.zipapp(UPDATER, "1.2.3", SOURCE, EPOCH)


def test_the_updater_starts_its_entry_point_with_its_release_stamped():
    data = build.zipapp(UPDATER, "1.52.0", SOURCE, EPOCH)
    assert data.startswith(b"#!/usr/bin/python3 -IS\n")
    archive = zipfile.ZipFile(io.BytesIO(data))
    main = archive.read("__main__.py").decode()
    assert "'parishkit.stewardship.host.update', '1.52.0',\n" in main
    # And the systems it is for, from the shared table (#3527).
    assert tools.PLATFORM[0] == "Ubuntu 24.04"
    assert f"        {tools.PLATFORM!r})\n" in main
    assert "parishkit/stewardship/host/update.py" in archive.namelist()
    # Nothing of Stewardship's web application travels with it.
    stewardship = {
        n for n in archive.namelist() if n.startswith("parishkit/stewardship/")
    }
    assert stewardship == {
        "parishkit/stewardship/__init__.py",
        *(
            f"parishkit/stewardship/host/{n}.py"
            for n in (
                *("__init__", "before", "change", "docker", "needs", "notice"),
                "paths",
                *("programs", "published", "release", "update"),
            )
        ),
    }
