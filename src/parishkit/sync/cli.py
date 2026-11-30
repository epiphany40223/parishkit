"""The ``parishkit-sync`` command: run the portal or a management command.

Usage::

    parishkit-sync [--config FILE] [--data-dir DIR] [--database FILE]
                   [--secret-key-file FILE] [--maintenance-file FILE]
                   COMMAND [ARGS...]

``serve`` runs gunicorn with ``parishkit.sync.gunicorn_conf``. Any other
command is a Django management command (``migrate``, ``check``,
``runserver``, and later ``recover``). The options come before the command
and override the bootstrap file (see ``parishkit.sync.runtime``).
"""

import argparse
import os
import sys
from collections.abc import Sequence
from importlib.metadata import version

from parishkit.config import ConfigError
from parishkit.sync import runtime

SETTINGS_PACKAGE = "parishkit.sync.settings"
SETTINGS = SETTINGS_PACKAGE + ".production"


def build_parser() -> argparse.ArgumentParser:
    """Build the parser for the global options and the command."""
    parser = argparse.ArgumentParser(
        prog="parishkit-sync",
        description="Run the ParishKit Sync portal or one of its commands.",
    )
    parser.add_argument(
        "--config",
        help="bootstrap YAML file (default: $PARISHKIT_SYNC_CONFIG, else "
        "$PARISHKIT_ROOT/config/sync.yaml)",
    )
    for key in runtime.PATH_KEYS:
        parser.add_argument(
            "--" + key.replace("_", "-"),
            dest=key,
            help=f"override the bootstrap file's {key}",
        )
    parser.add_argument("--version", action="store_true", help="print the version")
    parser.add_argument(
        "command", nargs="?", help="serve, or a Django management command"
    )
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser


def parse(argv: Sequence[str]) -> tuple[runtime.Bootstrap | None, str, list[str]]:
    """Parse ``argv`` and load the bootstrap it names; return it and the command.

    ``--version`` is answered without reading any configuration, like every
    ParishKit tool: the command is then ``"--version"`` and the bootstrap
    ``None``.
    """
    parser = build_parser()
    options = parser.parse_args(argv)
    if options.version:
        return None, "--version", []
    if options.command is None:
        parser.error("a command is required")
    bootstrap = runtime.load(
        options.config,
        overrides={key: getattr(options, key) for key in runtime.PATH_KEYS},
    )
    return bootstrap, options.command, options.args


def serve() -> int:
    """Run gunicorn in this process, so its forked worker inherits the bootstrap.

    First the static files manifest is checked (``core.checks``): without
    it every page would fail while the health check passed, so starting is
    refused with a clear message instead. gunicorn is imported only here,
    so ``--version`` and management commands do not need it.
    """
    import django

    django.setup()
    from parishkit.sync.core.checks import HINT, manifest_problems

    problems = manifest_problems()
    if problems:
        for problem in problems:
            print(f"parishkit-sync: {problem} {HINT}", file=sys.stderr)
        return 2
    from parishkit.sync.server import SyncApplication

    SyncApplication().run()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``parishkit-sync``."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        bootstrap, command, args = parse(argv)
    except ConfigError as exc:
        print(f"parishkit-sync: {exc}", file=sys.stderr)
        return 2
    if bootstrap is None:
        print(f"parishkit-sync {version('parishkit')}")
        return 0
    # An inherited settings module must be one of Sync's: a shell or image
    # that exports Stewardship's would otherwise run this command against
    # Stewardship's settings and database without any error.
    inherited = os.environ.setdefault("DJANGO_SETTINGS_MODULE", SETTINGS)
    if not inherited.startswith(SETTINGS_PACKAGE + "."):
        print(
            f"parishkit-sync: DJANGO_SETTINGS_MODULE is {inherited!r}, not a "
            f"{SETTINGS_PACKAGE} module; unset it",
            file=sys.stderr,
        )
        return 2
    runtime.install(bootstrap)
    if command == "serve":
        return serve()
    if command == "migrate":
        # The only command that may create the database file.
        runtime.initialize_database(bootstrap.database)
    from django.core.management import execute_from_command_line

    execute_from_command_line(["parishkit-sync", command, *args])
    return 0
