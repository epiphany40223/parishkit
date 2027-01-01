"""Shared command-line helpers for ParishKit tools.

Argument registration is re-exported from ``parishkit.cli_arguments``. Consumers
that need only parser flags can import that module without loading providers.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from importlib.metadata import version

from parishkit.cli_arguments import (  # noqa: F401
    DEFAULT_PS_CACHE_LIMIT,
    DEFAULT_SLACK_LOG_LEVEL,
    add_common_arguments,
)

# The shared options, which live in a module of their own.
from parishkit.cli_options import (  # noqa: F401
    _CACHE_LIMIT_PATTERN,
    DEFAULT_CACHE_DIR,
    DEFAULT_CONFIG_DIR,
    DEFAULT_CREDENTIALS_DIR,
    DEFAULT_LOG_DIR,
    DEFAULT_PS_API_KEY_FILE,
    DEFAULT_PS_CACHE_DIR,
    DEFAULT_REPORTS_DIR,
    DEFAULT_RUN_DIR,
    DEFAULT_TIMEZONE,
    OPT_ROOT,
    CommonOptions,
    _cli_path,
    _config_bool,
    _config_path,
    _config_str,
    _get_section,
    _optional_path,
    _validate_cache_limit,
    _validate_organization_id,
    default_cache_dir,
    default_config_dir,
    default_credentials_dir,
    default_log_dir,
    default_ps_api_key_file,
    default_ps_cache_dir,
    default_reports_dir,
    default_run_dir,
    parser_with_common_options,
    require_explicit_write_mode,
    resolve_common_options,
    validate_timezone,
)
from parishkit.config import ConfigError
from parishkit.constant_contact import CCAPIError
from parishkit.google.auth import GoogleAPIError
from parishkit.parishsoft import ParishSoftAPIError
from parishkit.retry import RetryError


def _placeholder_main(tool_name: str, argv: Sequence[str] | None = None) -> int:
    """Entry point for not-yet-implemented tools.

    Answers ``--version`` so packaging/install can be verified, but otherwise
    exits with an error explaining the command is unimplemented.
    """
    parser = argparse.ArgumentParser(prog=tool_name)
    parser.add_argument(
        "--version",
        action="store_true",
        help="show that the console entry point is installed",
    )
    args = parser.parse_args(argv)
    if args.version:
        print(f"{tool_name} {version('parishkit')}")
        return 0

    parser.error("this command has not been implemented yet")
    return 2


def run_user_facing(action: Callable[[], int]) -> int:
    """Run a command body, turning expected failures into a clean exit.

    Returns the action's own exit code on success. Known operational errors
    (bad config, I/O, ParishSoft API, exhausted retries) are reported as a
    single ``ERROR:`` line on stderr and converted to exit code 2 instead of a
    traceback. Unexpected exceptions propagate so genuine bugs stay visible.
    """

    try:
        return action()
    except (
        ConfigError,
        OSError,
        ParishSoftAPIError,
        GoogleAPIError,
        CCAPIError,
        RetryError,
    ) as exc:
        logging.getLogger("parishkit").error("%s", exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def run_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the runner tool.

    Imports the tool module lazily so the shared CLI package stays cheap to
    import for tools that do not need it, then delegates to its ``main``.
    """
    from parishkit.pk_cron_runner import main

    return main(list(argv) if argv is not None else None)


def print_member_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the print-member tool (lazy import + delegate)."""
    from parishkit.pk_query_ps_memfam import main

    return main(list(argv) if argv is not None else None)


def print_ministries_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the print-ministries tool (lazy import + delegate)."""
    from parishkit.pk_print_ps_ministries import main

    return main(list(argv) if argv is not None else None)


def calendar_reservations_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the calendar-reservations tool.

    Lazily imports the tool module (which pulls in Google client libraries)
    only when the command actually runs, then delegates to its ``main``.
    """
    from parishkit.pk_validate_gcalendar_reservations import main

    return main(list(argv) if argv is not None else None)


def create_ministry_rosters_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the create-ministry-rosters tool.

    Lazy import + delegate, so the shared CLI package does not pull in this
    tool's dependencies until it runs.
    """
    from parishkit.pk_create_ps_ministry_rosters import main

    return main(list(argv) if argv is not None else None)


def sync_google_group_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the sync-google-group tool (lazy import + delegate)."""
    from parishkit.pk_sync_ps_to_ggroup import main

    return main(list(argv) if argv is not None else None)


def sync_ps_to_cc_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the ParishSoft-to-Constant-Contact sync tool.

    Lazy import + delegate, keeping this tool's dependencies out of the shared
    CLI import path until the command runs.
    """
    from parishkit.pk_sync_ps_to_cc import main

    return main(list(argv) if argv is not None else None)


def parishsoft_api_watch_main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for the ParishSOFT API watch tool (#2088).

    Lazy import + delegate, so the shared CLI package does not load the
    tool until the command runs.
    """
    from parishkit.parishsoft_api_watch import main

    return main(list(argv) if argv is not None else None)
