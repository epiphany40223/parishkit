"""This directory's tier lists, and the shared gate with no gated
directories (tier S).

The gate's own rules, gated directories included, are tested through
a product's gate, which is the shared one with the product's settings
(Sync's, ``tests/sync/host/test_tiers.py``); here, this directory's
lists and its wiring.
"""

from pathlib import Path

import pytest

from . import nested, tiers

HERE = tiers.HERE


def test_every_python_file_here_is_on_exactly_one_list():
    files = {
        path.relative_to(HERE).as_posix()
        for path in HERE.rglob("*.py")
        if "__pycache__" not in path.parts
    }
    lists = (tiers.LOGIC, tiers.STRUCTURAL, tiers.HELPERS)
    assert files == set().union(*lists)
    assert sum(len(names) for names in lists) == len(files)


def test_the_tier_lists_name_only_test_modules():
    for name in tiers.LOGIC | tiers.STRUCTURAL:
        assert name.rsplit("/", 1)[-1].startswith("test_"), name
    for name in tiers.HELPERS:
        assert not name.rsplit("/", 1)[-1].startswith("test_"), name


def test_a_gate_without_gated_directories_leaves_out_only_the_unlisted(
    tmp_path, monkeypatch, capsys
):
    files = {
        "test_listed.py": "def test_listed():\n    pass\n",
        "test_unlisted.py": "raise RuntimeError('imported')\n",
        "process/test_p.py": "def test_p():\n    pass\n",
    }
    gate = tiers.Gate(tmp_path, {"test_listed.py", "process/test_p.py"}, "darwin", {})
    status, reports = nested.run(tmp_path, monkeypatch, files, plugins=[gate])
    assert status == pytest.ExitCode.OK
    assert set(reports.tests) == {"test_listed", "test_p"}
    assert "Shared host tests left out here: " in capsys.readouterr().out
    # On Linux, everything is collected: no directory here is gated.
    assert tiers.Gate(tmp_path, set(), "linux", {}).left_out(tmp_path / "x.py") is None


def test_this_directory_is_gated(request):
    # conftest.py wires the gate for this directory, with its lists.
    conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None)
        and Path(plugin.__file__).resolve() == (HERE / "conftest.py").resolve()
    )
    gate = conftest.GATE
    assert gate.root == HERE and gate.gated == ()
    assert gate.eligible == tiers.LOGIC | tiers.STRUCTURAL | tiers.HELPERS
