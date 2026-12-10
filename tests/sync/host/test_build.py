"""The zipapp build: its contents, its refusals and its reproducibility."""

import ast
import inspect
import io
import os
import shutil
import zipfile
import zipimport
from pathlib import Path

import pytest

from parishkit.sync.host import build, runtime

SOURCE = Path(build.__file__).resolve().parents[3]
TOOL = build.Tool(
    "example", modules=("paths", "output"), entry="output", needs=("ssl",)
)
EPOCH = 1_796_385_600  # 2026-12-04T12:00:00Z


def archive(data):
    """Open a built zipapp's bytes as a zip archive."""
    return zipfile.ZipFile(io.BytesIO(data))


def test_the_zipapp_holds_the_package_nested_and_a_stamped_main():
    data = build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)
    assert data.startswith(b"#!/usr/bin/python3 -IS\n")
    names = archive(data).namelist()
    assert (
        names
        == sorted(names)
        == [
            "__main__.py",
            "parishkit/__init__.py",
            "parishkit/sync/__init__.py",
            "parishkit/sync/host/__init__.py",
            "parishkit/sync/host/output.py",
            "parishkit/sync/host/paths.py",
        ]
    )
    host = SOURCE / "parishkit" / "sync" / "host"
    assert archive(data).read("parishkit/sync/host/paths.py") == (
        (host / "paths.py").read_bytes()
    )


def test_every_entry_is_stored_with_one_time_and_mode():
    for info in archive(build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)).infolist():
        assert info.compress_type == zipfile.ZIP_STORED
        assert info.date_time == (2026, 12, 4, 12, 0, 0)
        assert info.external_attr >> 16 == 0o100644
        assert info.create_system == 3


def test_a_time_outside_the_zip_formats_years_is_held_at_its_ends():
    for info in archive(build.zipapp(TOOL, "1.2.3", SOURCE, 0)).infolist():
        assert info.date_time == (1980, 1, 1, 0, 0, 0)
    for info in archive(build.zipapp(TOOL, "1.2.3", SOURCE, 10**10)).infolist():
        assert info.date_time[0] == 2107


def test_main_compiles_and_calls_run_as_it_takes_arguments():
    # Compiled here, and its stamped call bound to runtime.run's own
    # parameters. Whether an old Python parses it is 5.1c's structural test.
    main = archive(build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)).read("__main__.py")
    tree = ast.parse(main)
    compile(tree, "__main__.py", "exec")
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "run"
    ]
    assert len(calls) == 1
    args = [ast.literal_eval(arg) for arg in calls[0].args]
    inspect.signature(runtime.run).bind(*args)
    assert args == [
        "example",
        ("ssl",),
        ("parishkit.sync.host.paths", "parishkit.sync.host.output"),
        "parishkit.sync.host.output",
        "1.2.3",
    ]


def test_the_package_imports_from_the_zipapp(tmp_path):
    # Found inside the archive, nested, without importing it here.
    path = tmp_path / "example.pyz"
    path.write_bytes(build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH))
    nested = zipimport.zipimporter(f"{path}/parishkit/sync/host")
    assert nested.find_spec("paths") is not None
    assert nested.find_spec("output") is not None
    assert nested.find_spec("build") is None
    assert zipimport.zipimporter(str(path)).find_spec("parishkit") is not None


def test_main_is_runtime_then_the_stamped_call():
    main = archive(build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)).read("__main__.py")
    runtime = (SOURCE / "parishkit" / "sync" / "host" / "runtime.py").read_bytes()
    assert main.startswith(runtime.rstrip(b"\n"))
    stamped = main[len(runtime.rstrip(b"\n")) :].decode("ascii")
    assert stamped == (
        "\n\n# Stamped in by parishkit.sync.host.build.\n"
        'if __name__ == "__main__":\n'
        "    run('example', ('ssl',), ('parishkit.sync.host.paths', "
        "'parishkit.sync.host.output'),\n"
        "        'parishkit.sync.host.output', '1.2.3')\n"
    )


def copy_sources(root, mode):
    """Copy the package's sources to ``root``, with other times and modes."""
    for path in [*build.PARENTS, "parishkit/sync/host"]:
        source, target = SOURCE / path, root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(
                source, target, ignore=shutil.ignore_patterns("__pycache__")
            )
        else:
            shutil.copyfile(source, target)
    for path in root.rglob("*.py"):
        path.chmod(mode)
        os.utime(path, (EPOCH + mode, EPOCH + mode))


def test_the_same_sources_give_the_same_bytes_anywhere(tmp_path):
    first, second = tmp_path / "first" / "src", tmp_path / "elsewhere" / "src"
    copy_sources(first, 0o600)
    copy_sources(second, 0o755)
    built = [build.zipapp(TOOL, "1.2.3", root, EPOCH) for root in (first, second)]
    assert built[0] == built[1] == build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)
    assert build.zipapp(TOOL, "1.2.4", first, EPOCH) != built[0]


@pytest.mark.parametrize(
    ("tool", "release", "refusal"),
    [
        (TOOL, "1.2", "not X.Y.Z"),
        (TOOL, "1.2.3\n", "not X.Y.Z"),
        (TOOL, "v1.2.3", "not X.Y.Z"),
        (TOOL, "01.2.3", "not X.Y.Z"),
        (TOOL, "1.02.3", "not X.Y.Z"),
        (TOOL, "1.2.03", "not X.Y.Z"),
        # Nine digits a part at most, as state.VERSION holds (N-b).
        (TOOL, "1234567890.2.3", "not X.Y.Z"),
        (TOOL, "1.2.1000000000", "not X.Y.Z"),
        (build.Tool("t", ("paths",), "output"), "1.2.3", "is not in its modules"),
        (build.Tool("t", ("build", "output"), "output"), "1.2.3", "may not carry"),
        (build.Tool("t", ("runtime", "output"), "output"), "1.2.3", "may not carry"),
        (build.Tool("t", ("testmode", "output"), "output"), "1.2.3", "published"),
        (build.Tool("t", ("e2e", "output"), "output"), "1.2.3", "published"),
        (build.Tool("t", ("../x", "output"), "output"), "1.2.3", "identifier"),
        (build.Tool("t", ("output",), "output", ("yaml",)), "1.2.3", "standard"),
        (
            build.Tool("t", ("output",), "output", ("parishkit.sync.host.paths",)),
            "1.2.3",
            "standard",
        ),
    ],
)
def test_a_tool_or_release_that_must_not_be_built_is_refused(tool, release, refusal):
    with pytest.raises(ValueError, match=refusal):
        build.zipapp(tool, release, SOURCE, EPOCH)


def test_a_release_of_nine_digits_a_part_may_be_built():
    build.check(TOOL, "999999999.999999999.999999999")


def imported(module):
    """The package's modules ``module`` imports (``from . import X`` and
    ``from .X import Y``), read from its source."""
    host = SOURCE / "parishkit" / "sync" / "host"
    tree = ast.parse((host / f"{module}.py").read_text())
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            if node.module:
                found.add(node.module)
            else:
                found.update(alias.name for alias in node.names)
    return found


@pytest.mark.parametrize("tool", build.TOOLS.values(), ids=lambda tool: tool.name)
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


def test_only_the_test_stamped_build_carries_test_modules():
    # The modules arrive in later pull requests; the check comes first.
    tool = build.Tool("t", ("testmode", "output"), "output", published=False)
    build.check(tool, "1.2.3")


def test_main_writes_the_zipapp(tmp_path, monkeypatch):
    monkeypatch.setitem(build.TOOLS, "example", TOOL)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    out = tmp_path / "example.pyz"
    assert build.main(["example", "--release", "1.2.3", "--out", str(out)]) == 0
    assert out.read_bytes() == build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)


@pytest.mark.parametrize(
    "epoch", [None, "", "1.5", "-1", "\u00b2", "\u0661", "99999999999", "0"]
)
def test_main_needs_the_source_date_in_ascii_digits(
    tmp_path, monkeypatch, capsys, epoch
):
    monkeypatch.setitem(build.TOOLS, "example", TOOL)
    if epoch is None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    else:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", epoch)
    with pytest.raises(SystemExit):
        build.main(["example", "--release", "1.2.3", "--out", str(tmp_path / "x")])
    said = capsys.readouterr().err
    assert "SOURCE_DATE_EPOCH" in said
    # The time the image's build stage gives (deploy/sync/Dockerfile), not
    # the commit's: the message and the build agree.
    assert "(the image builds with 315532800)" in said and "commit" not in said
    assert not (tmp_path / "x").exists()


def test_the_images_build_uses_the_fixed_epoch_the_message_names():
    # deploy/sync/Dockerfile builds the host command with ZIP_EPOCH, the
    # time main's message names; a change to either must change both.
    dockerfile = (SOURCE.parent / "deploy" / "sync" / "Dockerfile").read_text()
    assert f"SOURCE_DATE_EPOCH={build.ZIP_EPOCH} " in dockerfile
    assert dockerfile.count("SOURCE_DATE_EPOCH=") == 1


def test_main_refuses_a_bad_release_as_a_usage_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(build.TOOLS, "example", TOOL)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    with pytest.raises(SystemExit) as stopped:
        build.main(["example", "--release", "v1.2.3", "--out", str(tmp_path / "x")])
    assert stopped.value.code == 2
    assert "not X.Y.Z" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()
