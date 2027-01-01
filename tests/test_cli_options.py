"""The shared options live in ``cli_options``; ``cli`` still offers them (#2214)."""

import pytest

from parishkit import cli, cli_options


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
