"""The zipapp build: its contents, its refusals and its reproducibility."""

import ast
import dataclasses
import inspect
import io
import os
import runpy
import shutil
import zipfile
import zipimport
from pathlib import Path

import pytest

from parishkit.hosttools import build, runtime, selfupdate

# The source tree: build is in src/parishkit/hosttools.
SOURCE = Path(build.__file__).resolve().parents[2]
SHARED = "parishkit.hosttools"
# A product's platform words (``platforms.runtime_words``), no real one's.
PLATFORM = ("Examplix 9", "On Examplix, install them with: exm add python3")
TOOL = build.Tool(
    "example",
    modules=(f"{SHARED}.layout", f"{SHARED}.output"),
    entry=f"{SHARED}.output",
    needs=("ssl",),
    platform=PLATFORM,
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
            "parishkit/hosttools/__init__.py",
            "parishkit/hosttools/layout.py",
            "parishkit/hosttools/output.py",
        ]
    )
    shared = SOURCE / "parishkit" / "hosttools"
    assert archive(data).read("parishkit/hosttools/layout.py") == (
        (shared / "layout.py").read_bytes()
    )


# A product's host package beside the shared one, in a tree of its own:
# a tool carries modules of both, each package nested with its parents.
PRODUCT = {
    "parishkit/__init__.py": b"",
    "parishkit/example/__init__.py": b'"""A product."""\n',
    "parishkit/example/host/__init__.py": b'"""Its host tools."""\n',
    "parishkit/example/host/tool.py": b"from parishkit.hosttools import output\n",
    "parishkit/hosttools/__init__.py": b'"""Shared."""\n',
    "parishkit/hosttools/output.py": b"X = 1\n",
    "parishkit/hosttools/runtime.py": b"def run(*args):\n    pass\n",
}
BOTH = build.Tool(
    "both",
    ("parishkit.example.host.tool", f"{SHARED}.output"),
    "parishkit.example.host.tool",
    platform=PLATFORM,
)


def test_a_tool_carries_modules_of_two_packages_with_their_parents(tmp_path):
    for name, data in PRODUCT.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
    built = archive(build.zipapp(BOTH, "1.2.3", tmp_path, EPOCH))
    assert built.namelist() == sorted(
        ["__main__.py", *(name for name in PRODUCT if not name.endswith("runtime.py"))]
    )
    for name, data in PRODUCT.items():
        if not name.endswith("runtime.py"):
            assert built.read(name) == data
    assert build.parents(BOTH) == [
        "parishkit/__init__.py",
        "parishkit/example/__init__.py",
        "parishkit/example/host/__init__.py",
        "parishkit/hosttools/__init__.py",
    ]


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
        ("parishkit.hosttools.layout", "parishkit.hosttools.output"),
        "parishkit.hosttools.output",
        "1.2.3",
        PLATFORM,
    ]


def test_the_package_imports_from_the_zipapp(tmp_path):
    # Found inside the archive, nested, without importing it here.
    path = tmp_path / "example.pyz"
    path.write_bytes(build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH))
    nested = zipimport.zipimporter(f"{path}/parishkit/hosttools")
    assert nested.find_spec("layout") is not None
    assert nested.find_spec("output") is not None
    assert nested.find_spec("build") is None
    assert zipimport.zipimporter(str(path)).find_spec("parishkit") is not None


def test_the_stamped_release_is_read_back_from_the_built_bytes():
    # --install-self reads the installed updater's release from its file,
    # never running it (selfupdate.stamped); the module that reads it is
    # in the zipapp too, and its own text is no stamp.
    tool = dataclasses.replace(TOOL, modules=(*TOOL.modules, f"{SHARED}.selfupdate"))
    data = build.zipapp(tool, "1.62.0", SOURCE, EPOCH)
    assert selfupdate.stamped(data) == "1.62.0"


def test_main_is_runtime_then_the_stamped_call():
    main = archive(build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)).read("__main__.py")
    runtime = (SOURCE / "parishkit" / "hosttools" / "runtime.py").read_bytes()
    assert main.startswith(runtime.rstrip(b"\n"))
    stamped = main[len(runtime.rstrip(b"\n")) :].decode("ascii")
    assert stamped == (
        "\n\n# Stamped in by parishkit.hosttools.build.\n"
        'if __name__ == "__main__":\n'
        "    run('example', ('ssl',), ('parishkit.hosttools.layout', "
        "'parishkit.hosttools.output'),\n"
        "        'parishkit.hosttools.output', '1.2.3',\n"
        "        ('Examplix 9', 'On Examplix, install them with: exm add python3'))\n"
    )


def copy_sources(root, mode):
    """Copy the package's sources to ``root``, with other times and modes."""
    for path in ["parishkit/__init__.py", "parishkit/hosttools"]:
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


OUTPUT = f"{SHARED}.output"
PRODUCT_HOST = "parishkit.example.host"


def made(*names, entry="output", needs=()):
    """A tool of the shared package's modules, named short."""
    return build.Tool(
        "t",
        tuple(f"{SHARED}.{name}" for name in names),
        f"{SHARED}.{entry}",
        needs,
        platform=PLATFORM,
    )


def platformed(*modules, entry=None, **settings):
    """A tool of these full module names, with the test's platform."""
    return build.Tool("t", modules, entry or modules[-1], platform=PLATFORM, **settings)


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
        (made("layout", entry="output"), "1.2.3", "is not in its modules"),
        (made("build", "output"), "1.2.3", "may not carry"),
        (made("runtime", "output"), "1.2.3", "may not carry"),
        # A product's tools module, which runs build, never travels either.
        (platformed(f"{PRODUCT_HOST}.tools", OUTPUT), "1.2.3", "carry"),
        (made("testmode", "output"), "1.2.3", "published"),
        (made("e2e", "output"), "1.2.3", "published"),
        (platformed("../x", OUTPUT), "1.2.3", "not a dotted name"),
        (platformed("parishkit..x", OUTPUT), "1.2.3", "dotted"),
        (platformed("os", OUTPUT), "1.2.3", "not a dotted name in"),
        # The platform words are stamped into __main__.py, ASCII, and said
        # in a refusal: two plain printable strings.
        *(
            (
                build.Tool("t", (OUTPUT,), OUTPUT, platform=platform),
                "1.2.3",
                "platform must be",
            )
            for platform in (
                (),
                ("Examplix 9",),
                ("Examplix 9", ""),
                ("Examplix 9", "x", "y"),
                ("Examplix\n9", "x"),
                ("Exampl\u00efx 9", "x"),
                ["Examplix 9", "x"],
                ("Examplix 9", None),
            )
        ),
        (made("output", needs=("yaml",)), "1.2.3", "standard"),
        (made("output", needs=("parishkit.hosttools.layout",)), "1.2.3", "standard"),
    ],
)
def test_a_tool_or_release_that_must_not_be_built_is_refused(tool, release, refusal):
    with pytest.raises(ValueError, match=refusal):
        build.zipapp(tool, release, SOURCE, EPOCH)


def test_every_tool_names_its_platform():
    # No default: the shared package names no product's systems (#3527).
    with pytest.raises(TypeError, match="platform"):
        build.Tool("t", (OUTPUT,), OUTPUT)


def test_a_release_of_nine_digits_a_part_may_be_built():
    build.check(TOOL, "999999999.999999999.999999999")


def test_only_the_test_stamped_build_carries_test_modules():
    # The modules arrive in later pull requests; the check comes first.
    tool = platformed(*made("testmode", "output").modules, published=False)
    build.check(tool, "1.2.3")


TOOLS = {"example": TOOL}
PROG = f"python -m {PRODUCT_HOST}.tools"


def test_main_writes_the_zipapp(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    out = tmp_path / "example.pyz"
    argv = ["example", "--release", "1.2.3", "--out", str(out)]
    assert build.main(argv, TOOLS, PROG) == 0
    assert out.read_bytes() == build.zipapp(TOOL, "1.2.3", SOURCE, EPOCH)


def test_main_builds_only_the_tools_it_is_given(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    with pytest.raises(SystemExit):
        build.main(
            ["other", "--release", "1.2.3", "--out", str(tmp_path / "x")], TOOLS, PROG
        )
    assert PROG in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize(
    "epoch", [None, "", "1.5", "-1", "\u00b2", "\u0661", "99999999999", "0"]
)
def test_main_needs_the_source_date_in_ascii_digits(
    tmp_path, monkeypatch, capsys, epoch
):
    if epoch is None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    else:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", epoch)
    with pytest.raises(SystemExit):
        build.main(
            ["example", "--release", "1.2.3", "--out", str(tmp_path / "x")], TOOLS, PROG
        )
    said = capsys.readouterr().err
    assert "SOURCE_DATE_EPOCH" in said
    # The time a product's image build stage gives (each product's tests
    # hold its Dockerfile to it), not the commit's.
    assert "(the image builds with 315532800)" in said and "commit" not in said
    assert not (tmp_path / "x").exists()


def test_main_refuses_a_bad_release_as_a_usage_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    with pytest.raises(SystemExit) as stopped:
        build.main(
            ["example", "--release", "v1.2.3", "--out", str(tmp_path / "x")],
            TOOLS,
            PROG,
        )
    assert stopped.value.code == 2
    assert "not X.Y.Z" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


def test_run_alone_it_refuses_and_names_a_products_tools_module(capsys):
    # The old ``python -m ...sync.host.build`` translated to this package
    # must not exit 0 with no zipapp written.
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(build.__file__, run_name="__main__")
    assert stopped.value.code == 2
    assert "run a product's tools module instead" in capsys.readouterr().err
