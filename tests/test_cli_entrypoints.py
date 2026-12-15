import re
import tomllib
from importlib import import_module
from importlib.metadata import version
from pathlib import Path

EXPECTED_ENTRYPOINTS = {
    "pk-cron-runner": "parishkit.cli:run_main",
    "pk-query-ps-memfam": "parishkit.cli:print_member_main",
    "pk-print-ps-ministries": "parishkit.cli:print_ministries_main",
    "pk-validate-gcalendar-reservations": "parishkit.cli:calendar_reservations_main",
    "pk-create-ps-ministry-rosters": "parishkit.cli:create_ministry_rosters_main",
    "pk-sync-ps-to-ggroup": "parishkit.cli:sync_google_group_main",
    "pk-sync-ps-to-cc": "parishkit.cli:sync_ps_to_cc_main",
    "pk-parishsoft-api-watch": "parishkit.cli:parishsoft_api_watch_main",
    "pk-stewardship": "parishkit.stewardship.cli:main",
    "parishkit-sync": "parishkit.sync.cli:main",
}


def test_console_entrypoints_are_registered():
    """pyproject.toml declares exactly the expected console script entry points."""
    with (Path(__file__).parents[1] / "pyproject.toml").open("rb") as stream:
        pyproject = tomllib.load(stream)

    assert pyproject["project"]["scripts"] == EXPECTED_ENTRYPOINTS


def test_placeholder_entrypoints_report_versions(capsys):
    """Each entry point prints "<tool> <version>" for --version and exits 0.

    The version is the distribution's, except the two products', which
    release on their own tags and keep their own numbers (#2209, #3241);
    each product's own tests check its number, so here it only has to be an
    X.Y.Z.
    """
    for entrypoint in EXPECTED_ENTRYPOINTS.values():
        module_name, function_name = entrypoint.split(":", maxsplit=1)
        cli_function = getattr(import_module(module_name), function_name)
        assert cli_function(["--version"]) == 0

    output = capsys.readouterr().out
    for tool_name in EXPECTED_ENTRYPOINTS:
        if tool_name in ("pk-stewardship", "parishkit-sync"):
            assert re.search(rf"^{tool_name} \d+\.\d+\.\d+$", output, re.M)
        else:
            assert f"{tool_name} {version('parishkit')}" in output
