"""Sync's host tools as the shared build makes them (tier L).

``tools.TOOLS`` names Sync's zipapps, each of modules of Sync's
package and the shared one (``parishkit.hosttools``); the shared
``build`` makes them, and its own tests are in ``test_build.py``. Here:
each tool carries every module its entry imports, ``tools.main`` builds
as ``build`` does, and Sync's image builds its host command with the
epoch ``build``'s message names.
"""

import ast
import io
import zipfile
from pathlib import Path

import pytest

from parishkit.hosttools import build, selfupdate
from parishkit.sync.host import installer, tools

# The source tree: build is in src/parishkit/hosttools.
SOURCE = Path(build.__file__).resolve().parents[2]
EPOCH = 1_796_385_600  # 2026-12-04T12:00:00Z


def imported(module):
    """The modules of ``parishkit`` that ``module`` (a full name) imports,
    as full names, read from its source: relative imports (``from . import
    X``, ``from .X import Y``) and absolute ones (``from parishkit.hosttools
    import X``, ``import parishkit.hosttools.X``). A name that is not a
    module (``from .X import Y``'s ``Y``) is left out."""
    path = SOURCE / (module.replace(".", "/") + ".py")
    package = module.rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            bases = [alias.name for alias in node.names]
            names = []
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                anchor = parts[: len(parts) - node.level + 1]
                base = ".".join([*anchor, *([node.module] if node.module else [])])
            else:
                base = node.module
            bases = [base]
            names = [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in [*bases, *names]:
            file = SOURCE / (name.replace(".", "/") + ".py")
            if name.startswith("parishkit.") and file.is_file():
                found.add(name)
    return found


@pytest.mark.parametrize("tool", tools.TOOLS.values(), ids=lambda tool: tool.name)
def test_every_tool_carries_every_module_its_entry_imports(tool):
    # runtime imports the tool's modules up front: one its entry needs but
    # the zipapp lacks would only fail on a host.
    needed, queue = set(), [tool.entry]
    while queue:
        module = queue.pop()
        if module not in needed:
            needed.add(module)
            queue.extend(imported(module))
    assert needed <= set(tool.modules)


def test_syncs_tools_say_what_they_said_before_the_table(tmp_path):
    # Sync's tools name Ubuntu 24.04 alone, in the words their runtime
    # checks said before the shared table gave them (#3527).
    assert tools.PLATFORM == (
        "Ubuntu 24.04",
        "On Ubuntu, install them with: sudo apt-get install python3 libpython3-stdlib",
    )
    for tool in tools.TOOLS.values():
        assert tool.platform == tools.PLATFORM


@pytest.mark.parametrize("tool", tools.TOOLS)
def test_syncs_tools_build_as_the_shared_build_does(tool, tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    out = tmp_path / tool
    assert tools.main([tool, "--release", "1.2.3", "--out", str(out)]) == 0
    expected = build.zipapp(tools.TOOLS[tool], "1.2.3", SOURCE, EPOCH)
    assert out.read_bytes() == expected
    # An updater that hands over reads no more than this.
    assert len(expected) < selfupdate.LIMIT // 8


def test_the_installer_is_a_zipapp_of_its_own():
    # A running updater replaces itself with its release's, so it carries nothing
    # that only an installer runs; nor the installer any of an update's run.
    updater = {*tools.TOOLS["parishkit-sync-update"].modules}
    made = tools.TOOLS[installer.INSTALL.tool]
    installers = {name for name in made.modules if "install" in name.split(".")[-1]}
    assert f"{tools.SHARED}.install" in installers and len(installers) > 8
    assert installers.isdisjoint(updater)
    of_an_update = tools.named("engine", "updater", "update", "before", "published")
    assert updater >= {*of_an_update} and not {*of_an_update} & {*made.modules}
    archive = zipfile.ZipFile(io.BytesIO(build.zipapp(made, "1.2.3", SOURCE, EPOCH)))
    main = archive.read("__main__.py").decode()
    assert "'parishkit.sync.host.installer', '1.2.3',\n" in main


def test_the_images_build_uses_the_fixed_epoch_the_message_names():
    # deploy/sync/Dockerfile builds its tools with ZIP_EPOCH, the time
    # main's message names; a change to either must change both. The installer
    # is no part of the image.
    dockerfile = (SOURCE.parent / "deploy" / "sync" / "Dockerfile").read_text()
    for tool in tools.TOOLS:
        command = f"python -m parishkit.sync.host.tools {tool} --release "
        built = f'{command}"${{VERSION}}" --out /host/{tool}' in dockerfile
        assert built is (tool != installer.INSTALL.tool)
        assert built or tool not in dockerfile
    assert f"SOURCE_DATE_EPOCH={build.ZIP_EPOCH} " in dockerfile
    assert dockerfile.count("SOURCE_DATE_EPOCH=") == 1
