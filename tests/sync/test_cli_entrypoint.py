"""The ``parishkit-sync`` console entry point, checked in Sync's own run.

``tests/test_cli_entrypoints.py`` sweeps every entry point, but only
Stewardship's run collects it, and a change under ``src/parishkit/sync``
does not start that run (#2747). These tests keep Sync's entry point
covered by Sync's job. They import the command and call it with
``--version`` only, which reads no configuration and starts nothing.
"""

import tomllib
from pathlib import Path

from parishkit.sync import cli
from parishkit.sync.version import VERSION

PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"


def test_pyproject_declares_the_entry_point():
    """pyproject maps ``parishkit-sync`` to ``main`` in Sync's CLI module."""
    with PYPROJECT.open("rb") as stream:
        scripts = tomllib.load(stream)["project"]["scripts"]

    module_name, function_name = scripts["parishkit-sync"].split(":")
    assert module_name == cli.__name__
    assert getattr(cli, function_name) is cli.main


def test_version_prints_syncs_own_version(capsys):
    """``--version`` exits 0 and prints Sync's own version, alone."""
    assert cli.main(["--version"]) == 0

    captured = capsys.readouterr()
    assert captured.out == f"parishkit-sync {VERSION}\n"
    assert captured.err == ""
