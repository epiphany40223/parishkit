"""Stewardship's host tools as the shared build makes them (tier L).

``tools.TOOLS`` names Stewardship's two zipapps, the updater and the
installer (#3685), of modules of its package and the shared one
(``parishkit.hosttools``); the shared ``build`` makes them, and its own
tests are in ``tests/hosttools``. Here: each tool carries every module its
entry imports and no other, ``tools.main`` builds as ``build`` does, the
zipapp is the same bytes from the same inputs, it starts its own entry
point, and the image's build and the
release's check of it build it alike (#3582).
"""

import ast
import io
import re
import runpy
import subprocess
import types
import zipfile
from pathlib import Path

import pytest

from parishkit.hosttools import build
from parishkit.stewardship.host import (
    bootstrap,
    docker,
    installer,
    needs,
    paths,
    release,
    tools,
)

from .test_release import load

SOURCE = Path(build.__file__).resolve().parents[2]
EPOCH = 1_796_385_600  # 2026-12-04T12:00:00Z
UPDATER = tools.TOOLS["parishkit-stewardship-update"]
INSTALLER = tools.TOOLS["parishkit-stewardship-install"]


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


@pytest.mark.parametrize("tool", tools.TOOLS.values(), ids=lambda tool: tool.name)
def test_its_tools_build_as_the_shared_build_does(tmp_path, monkeypatch, tool):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    out = tmp_path / tool.name
    argv = [tool.name, "--release", "1.2.3", "--out", str(out)]
    assert tools.main(argv) == 0
    assert out.read_bytes() == build.zipapp(tool, "1.2.3", SOURCE, EPOCH)
    assert out.read_bytes() == build.zipapp(tool, "1.2.3", SOURCE, EPOCH)


def test_the_installer_is_a_zipapp_of_its_own():
    # A running updater replaces itself with the file of its own release, so
    # it carries nothing that only an installer runs.
    installers = {m for m in INSTALLER.modules if "install" in m.split(".")[-1]}
    assert f"{tools.SHARED}.install" in installers and len(installers) > 8
    assert installers.isdisjoint(UPDATER.modules)
    # Nor does the installer carry the updater's engine, or its notices.
    assert f"{tools.SHARED}.engine" not in INSTALLER.modules
    assert INSTALLER.name == installer.INSTALL.tool
    archive = zipfile.ZipFile(
        io.BytesIO(build.zipapp(INSTALLER, "1.90.0", SOURCE, EPOCH))
    )
    main = archive.read("__main__.py").decode()
    assert "'parishkit.stewardship.host.installer', '1.90.0',\n" in main


def test_the_one_command_script_has_the_installers_own_values(tmp_path):
    """The script (HT-R-008, #3215) accepts the systems that the installer it
    starts does, and pins the cosign that it uses."""
    built, out = tmp_path / "built", tmp_path / "made"
    built.write_bytes(b"the installer")
    argv = ["--release", "1.2.3", "--installer", str(built), "--out", str(out)]
    assert bootstrap.main(argv) == 0
    text = out.read_text()
    ((machine, (_, pin)),) = release.COSIGN_PINS.items()
    supported = [f"{r.os_id}:{r.version}:{machine}" for r in needs.NEEDS.releases]
    for name, value in (
        ("product", installer.INSTALL.layout.product),
        ("tool", installer.INSTALL.tool),
        ("supported", " ".join(supported)),
        ("cosign_version", release.COSIGN_VERSION),
        ("cosign_sha256", pin),
        ("signed_by", release.SIGNED_BY.identity("1.2.3")),
    ):
        assert f"\n    {name}='{value}'" in text, name


def test_a_script_for_no_release_is_not_made(tmp_path, capsys):
    out = tmp_path / "made"
    argv = ["--release", "1.2", "--installer", str(tmp_path / "none")]
    with pytest.raises(SystemExit):
        bootstrap.main([*argv, "--out", str(out)])
    assert "none" in capsys.readouterr().err and not out.exists()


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
                *("programs", "published", "release", "schema", "update"),
            )
        ),
    }


def dockerfile():
    """Stewardship's Dockerfile as Docker reads it, one line of words:
    comment lines dropped (also inside a continued RUN, where Docker
    drops them too), continuations joined."""
    text = (SOURCE.parent / "deploy/stewardship/Dockerfile").read_text()
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return " ".join("\n".join(lines).replace("\\\n", " ").split())


def test_the_image_and_the_releases_check_build_the_updater_alike():
    # The image carries the updater at paths.IMAGE_UPDATER (#3582), built by
    # the Dockerfile, and release_host_files.py compares it with a rebuild:
    # both build this tool, of version.py's version, at the build tool's
    # fixed earliest time, so the same source gives the same bytes.
    check = load("host_release_files", "tools/ci/release_host_files.py")
    target = paths.IMAGE_UPDATER
    assert target == check.DIRECTORY / "host" / check.UPDATER
    assert check.UPDATER == target.name == UPDATER.name
    assert int(check.EPOCH) == build.ZIP_EPOCH
    assert check.VERSION_FILE == SOURCE / "parishkit" / "stewardship" / "version.py"
    joined = dockerfile()
    assert 'runpy.run_path("src/parishkit/stewardship/version.py")' in joined
    assert (
        f"SOURCE_DATE_EPOCH={check.EPOCH} python -m {tools.__name__} "
        f'{UPDATER.name} --release "${{version}}" --out {target}'
    ) in joined
    assert f"chmod {check.UPDATER_MODE:04o} {target}" in joined


def test_the_releases_check_runs_the_build_the_dockerfile_runs(monkeypatch):
    # What the check's rebuild() runs, not only its constants: the module,
    # tool, epoch and release the Dockerfile's RUN gives, read from it.
    check = load("host_release_files", "tools/ci/release_host_files.py")
    built = re.search(
        r'SOURCE_DATE_EPOCH=([0-9]+) python -m (\S+) (\S+) --release "\$\{version\}" ',
        dockerfile(),
    )
    assert built is not None
    epoch, module, tool = built.groups()
    version = runpy.run_path(str(SOURCE / "parishkit/stewardship/version.py"))
    calls = []

    def run(command, env, check):
        """Stand in for the build tool, recording how it was run."""
        calls.append((command, env))
        Path(command[-1]).write_bytes(b"PK built")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(check, "subprocess", types.SimpleNamespace(run=run))
    assert check.rebuilt() == b"PK built"
    ((command, env),) = calls
    assert command[1:-1] == [
        *("-B", "-m", module, tool),
        *("--release", version["VERSION"], "--out"),
    ]
    assert Path(command[-1]).name == tool
    assert env["SOURCE_DATE_EPOCH"] == epoch
    assert env["PYTHONPATH"] == str(SOURCE)


def test_all_that_the_updater_ships_counts_as_the_whole_update_run():
    """``tools/ci/older_release.py`` leaves the whole update from an older
    release out while nothing it names has changed (#3842); a module it does
    not name would change with nothing run."""
    counted = load("ci_older_release", "tools/ci/older_release.py").RUN_OF
    shipped = [f"src/{name}" for name, _ in build.entries(UPDATER, "1.0.0", SOURCE)]
    shipped.remove("src/__main__.py")  # made by the build
    assert [name for name in shipped if not name.startswith(counted)] == []
    assert {*docker.HOST_FILES} <= {Path(path).name for path in counted}
