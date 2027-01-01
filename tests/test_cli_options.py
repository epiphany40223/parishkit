"""The shared options live in ``cli_options``; ``cli`` still offers them (#2214)."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from parishkit import cli, cli_options

ROOT = Path(__file__).resolve().parents[1]

# All of the package that the runner needs, itself included. Sync will use its
# run_job (#2214): add a file only if Sync's tests should run for it too.
RUNNER_FILES = {
    "src/parishkit/__init__.py",
    "src/parishkit/child_start.py",
    "src/parishkit/cli_arguments.py",
    "src/parishkit/cli_options.py",
    "src/parishkit/config.py",
    "src/parishkit/logging.py",
    "src/parishkit/notify/__init__.py",
    "src/parishkit/notify/base.py",
    "src/parishkit/notify/slack.py",
    "src/parishkit/paths.py",
    "src/parishkit/pk_cron_runner.py",
}


@pytest.mark.parametrize(
    "name",
    [
        "OPT_ROOT",
        "DEFAULT_CONFIG_DIR",
        "DEFAULT_CREDENTIALS_DIR",
        "DEFAULT_CACHE_DIR",
        "DEFAULT_LOG_DIR",
        "DEFAULT_REPORTS_DIR",
        "DEFAULT_RUN_DIR",
        "DEFAULT_PS_API_KEY_FILE",
        "DEFAULT_PS_CACHE_DIR",
        "DEFAULT_TIMEZONE",
        "CommonOptions",
        "default_config_dir",
        "default_credentials_dir",
        "default_cache_dir",
        "default_log_dir",
        "default_reports_dir",
        "default_run_dir",
        "default_ps_api_key_file",
        "default_ps_cache_dir",
        "validate_timezone",
        "parser_with_common_options",
        "resolve_common_options",
        "require_explicit_write_mode",
        "_CACHE_LIMIT_PATTERN",
        "_cli_path",
        "_config_bool",
        "_config_path",
        "_config_str",
        "_get_section",
        "_optional_path",
        "_validate_cache_limit",
        "_validate_organization_id",
    ],
)
def test_cli_offers_the_same_object(name):
    """The tools import the public ones from ``parishkit.cli``. Nothing in the
    repository uses the private ones there, but they too are as they were."""
    assert getattr(cli, name) is getattr(cli_options, name)


def test_the_runner_reaches_only_these_files():
    """What CI follows from the runner, also an import inside a function: a
    change to any of these runs Sync's tests once Sync uses ``run_job``."""
    spec = importlib.util.spec_from_file_location(
        "ci_affected", ROOT / "tools" / "ci" / "affected.py"
    )
    affected = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(affected)
    reached = affected.import_closure(ROOT, ("src/parishkit/pk_cron_runner.py",))
    assert reached == RUNNER_FILES


def test_the_runner_loads_only_these_files():
    """The same when it runs, of ParishKit's own modules: no other tool, none
    for a provider or for email. Libraries from elsewhere aren't looked at.
    A new process shows it, as pytest has loaded them all here."""
    code = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))
import parishkit.pk_cron_runner
for name, module in sys.modules.items():
    if name.partition(".")[0] == "parishkit":
        print(Path(module.__file__).relative_to(root))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(ROOT)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert set(result.stdout.split()) == RUNNER_FILES
