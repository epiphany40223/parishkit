"""The ``parishkit-sync`` command: run the portal or a management command.

Usage::

    parishkit-sync [--config FILE] [--data-dir DIR] [--database FILE]
                   [--secret-key-file FILE] [--maintenance-file FILE]
                   [--static-root DIR] [--keyring-dir DIR]
                   COMMAND [ARGS...]

``bootstrap`` prints the bootstrap file as this release reads it, for the
host's tools. ``serve`` runs gunicorn with ``parishkit.sync.gunicorn_conf``.
``create-key`` runs on the host (the installer calls it): it writes a new
credential master key into the keyring directory, without Django or the
database. ``maintenance`` raises and lowers the update flag, also without
them (``parishkit.sync.maintenance_flag``). Any other command is a Django
management command (``migrate``,
``check``, ``runserver``, ``recover``, ``setup``, the host key commands
``rotate-key`` and ``delete-key``, spelled with hyphens like
``create-key``, ``backup`` and ``restore``, which the host command's
backup and the installer's restore run in their one-offs, and
``host-event`` and ``check-database``, the updater's), run with Sync's
settings fixed: Django's ``--settings``
and ``--pythonpath`` are refused (``run_command``). A command this release
does not know exits 4 (``maintenance_flag.UNKNOWN``), so that a newer
updater can tell that from a failure; 2 means a wrong call alone, so a
configuration that cannot be read exits 1. The options come before
the command and override the bootstrap file (see
``parishkit.sync.runtime``).
"""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from shlex import quote

from parishkit.config import ConfigError
from parishkit.sync import maintenance_flag, runtime, startcheck
from parishkit.sync.startcheck import UNOPENED
from parishkit.sync.version import VERSION

SETTINGS_PACKAGE = "parishkit.sync.settings"
SETTINGS = SETTINGS_PACKAGE + ".production"


# The Django commands behind hyphenated ``parishkit-sync`` commands.
HYPHENATED = {
    "rotate-key": "rotate_key",
    "delete-key": "delete_key",
    "host-event": "host_event",
    "schema-fingerprint": "schema_fingerprint",
    "check-database": "check_database",
}
# The updater's commands that undo or record an update, which may be what
# spoiled the bootstrap file: they read its paths and nothing else of it.
OUTLASTS = ("maintenance", "host-event")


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
        paths_only=options.command in OUTLASTS,
    )
    return bootstrap, options.command, options.args


def show_bootstrap(bootstrap: runtime.Bootstrap, args: Sequence[str]) -> int:
    """Print the bootstrap file's values as this release reads it, one line.

    The host's tools change one of them (``trusted_proxies``) and ask this of
    the old and the new file, so that no other value changes unseen. It is a
    contract with them (deployment spec, The image's commands for the host).
    """
    if args:
        print("parishkit-sync: bootstrap takes no arguments", file=sys.stderr)
        return maintenance_flag.USAGE
    values = {
        key: [str(each) for each in value] if isinstance(value, tuple) else str(value)
        for key, value in vars(bootstrap).items()
    }
    print(json.dumps({"format": maintenance_flag.FORMAT, "bootstrap": values}))
    return 0


def serve() -> int:
    """Run gunicorn in this process, so its forked worker inherits the bootstrap.

    First the static files manifest is checked (``core.checks``): without
    it every page would fail while the health check passed, so starting is
    refused with a clear message instead. Then the database, before anything
    writes to it (``startcheck``): a newer release's is refused. Then the
    modules are checked and their config upgraded (``prepare_modules``).
    gunicorn is imported only here, so ``--version`` and management commands
    do not need it.

    This process becomes gunicorn's master, which forks the worker, so its
    log records are written without the writer thread
    (``logbook.writer.without_thread``).
    """
    import django

    from parishkit.sync.logbook import writer

    writer.without_thread()
    django.setup()
    from parishkit.sync.core.checks import HINT, manifest_problems

    problems = manifest_problems()
    if problems:
        for problem in problems:
            print(f"parishkit-sync: {problem} {HINT}", file=sys.stderr)
        return 2
    if (found := startcheck.refusal()) is not None:
        print(f"parishkit-sync: {found.text}", file=sys.stderr)
        return 2
    if (refusal := prepare_modules()) is not None:
        print(f"parishkit-sync: {refusal}", file=sys.stderr)
        return 2
    from parishkit.sync.server import SyncApplication

    SyncApplication().run()
    return 0


def create_key(bootstrap: runtime.Bootstrap, args: Sequence[str]) -> int:
    """Write a new master key into the keyring and say how to escrow it.

    Prints the key's ID, file and fingerprint and the command that shows the
    key, never the key itself, so the terminal log and scrollback stay clean.
    """
    from parishkit.sync.secrets.keyring import KeyringError, create

    if args:
        print("parishkit-sync: create-key takes no arguments", file=sys.stderr)
        return 2
    try:
        key = create(bootstrap.keyring_dir)
    except (KeyringError, OSError) as exc:
        print(f"parishkit-sync: {exc}", file=sys.stderr)
        return 1
    # This runs on the host, so the file it wrote is the one to show; the
    # bootstrap's keyring_host_dir is for the escrow step in the container.
    path = bootstrap.keyring_dir / f"{key.id}.key"
    print(f"Created master key {key.id}")
    print(f"  file:        {path}")
    print(f"  fingerprint: {key.fingerprint}")
    print("Copy it into the parish password manager now; a backup of the")
    print(f"database is useless without it. To show it: sudo cat {quote(str(path))}")
    if bootstrap.keyring_host_dir.rstrip("/") != str(bootstrap.keyring_dir):
        print(
            f"Note: this configuration says the keyring is at "
            f"{bootstrap.keyring_host_dir} on the host, not {bootstrap.keyring_dir}; "
            "check that the key went where the container will read it.",
            file=sys.stderr,
        )
    return 0


UNMIGRATED = (
    "module config upgrades could not use the database. Run "
    "sudo parishkit-sync migrate, then start again."
)
UNUSABLE = (
    "module config upgrades could not use the database: it may be locked, "
    "full or read-only, or need sudo parishkit-sync migrate. Fix that, then "
    "start again."
)


def prepare_modules() -> str | None:
    """Check the installed modules and upgrade their config before serving.

    Returns why serving must not start, or ``None``:

    * a manifest the core cannot run (the ``sync_modules.E001`` check's
      problem, which ``serve`` would otherwise never run);
    * a database that cannot be opened (``UNOPENED``): on an existing
      installation that is a lost or unmounted data volume or a wrong
      path, so the words never steer toward ``migrate``, which would
      create a fresh, empty database in its place;
    * a database that opens but lacks the module framework's tables
      (``UNMIGRATED``): ``migrate`` has not run. The tables are looked for
      even when no module is installed (then the upgrades touch nothing);
    * a database error during the upgrades (``UNUSABLE``): locked, full,
      read-only, or missing a column. It is never blamed on a module
      (``upgrades.attempt``), so no module is turned off for it.

    A module whose own upgrade fails does not stop the portal: it is
    recorded for the health check and the administrators (modules spec,
    Config upgrades). The log records this logs are written, then database
    connections are closed, so gunicorn's worker never inherits one across
    its fork.
    """
    from django.db import DatabaseError, connections

    from parishkit.sync import logbook
    from parishkit.sync.modules import registry
    from parishkit.sync.modules.manifest import ManifestError
    from parishkit.sync.modules.upgrades import upgrade_all

    try:
        registry.load()
        try:
            ready = module_tables_exist()
        except DatabaseError:
            return UNOPENED
        if not ready:
            return UNMIGRATED
        upgrade_all()
    except ManifestError as error:
        return f"{error}. Fix the module or remove it from SYNC_MODULES."
    except DatabaseError:
        return UNUSABLE
    finally:
        # serve's records wait for this flush (no writer thread in the
        # master); it needs a connection, so it comes before closing them.
        logbook.flush()
        connections.close_all()
    return None


def module_tables_exist() -> bool:
    """Whether the database has the module framework's tables (``migrate``
    has run). Raises ``DatabaseError`` when it cannot be opened at all, as
    a missing file cannot (it is opened ``mode=rw``)."""
    from django.apps import apps
    from django.db import connection

    needed = {
        model._meta.db_table
        for model in apps.get_app_config("sync_modules").get_models()
    }
    return needed <= set(connection.introspection.table_names())


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``parishkit-sync``."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        bootstrap, command, args = parse(argv)
    except ConfigError as exc:
        # Never 2: the call is right, and may succeed once the file is put
        # right, whatever the command.
        print(f"parishkit-sync: {exc}", file=sys.stderr)
        return maintenance_flag.FAILED
    if bootstrap is None:
        print(f"parishkit-sync {VERSION}")
        return 0
    if command == "create-key":
        return create_key(bootstrap, args)
    if command == "bootstrap":
        return show_bootstrap(bootstrap, args)
    if command == "maintenance":
        return maintenance_flag.main(bootstrap.maintenance_file, args)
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
        return maintenance_flag.FAILED
    runtime.install(bootstrap)
    if command == "serve":
        return serve()
    if command == "migrate":
        # The only command that may create the database file.
        runtime.initialize_database(bootstrap.database)
    from parishkit.sync import logbook

    # Host key commands are spelled with hyphens, like create-key.
    command = HYPHENATED.get(command, command)
    # Records from a host command say so, and are written before it exits
    # (normally or not): the log writer is only a buffer.
    try:
        with logbook.context(source="host"):
            return run_command(command, args)
    finally:
        logbook.flush()


# Django's global options that name code to import: a settings module, and
# a directory put first on sys.path. Every command's own parser accepts
# them, so they are refused in every spelling it reads, abbreviations and
# empty values included (the host-tooling spec's "The host command").
CODE_OPTIONS = ("settings", "pythonpath")


def run_command(command: str, args: Sequence[str]) -> int:
    """Run the Django management command ``command`` with ``args``, with
    the settings module ``main`` fixed; 2 if ``args`` give a ``CODE_OPTIONS``,
    4 if this release has no such command, and the refusal's status if it
    writes and may not use the database (``startcheck``).

    Not ``execute_from_command_line``: it reads ``--settings`` and
    ``--pythonpath`` from the arguments, in any position, before anything
    else, so a caller allowed only to run one command (through ``sudo``
    and the host command, with the keyring writable) could import its own
    code. Here no global option is parsed: Django is set up with the
    settings ``main`` checked, the command found
    (``ManagementUtility.fetch_command``, which says an unknown one), and
    ``args`` parsed by the command's own parser, the one
    ``run_from_argv`` uses, so a ``CODE_OPTIONS`` is seen in exactly the
    spellings that would apply it. Arguments that parser refuses are left
    to ``run_from_argv``, whose same parse says so and exits before it
    applies any option; ``--help`` and ``--version`` are answered by this
    parse, as by that one. ``help`` alone lists the
    commands, as Django's does (one command's help is ``COMMAND --help``);
    with anything after it, it is an unknown command.
    """
    import django
    from django.core.management import CommandError, ManagementUtility

    django.setup()
    argv = ["parishkit-sync", command, *args]
    utility = ManagementUtility(argv)
    if argv[1:] == ["help"]:
        # The list of commands, which an unknown command's message points to.
        print(utility.main_help_text())
        return 0
    try:
        found = utility.fetch_command(command)
    except SystemExit:
        return maintenance_flag.UNKNOWN
    try:
        options = vars(found.create_parser(argv[0], command).parse_args(args))
    except CommandError:
        options = {}
    given = [name for name in CODE_OPTIONS if options.get(name) is not None]
    if given:
        print(
            f"parishkit-sync: --{given[0]} is not accepted; Sync's settings "
            "and code are fixed",
            file=sys.stderr,
        )
        return 2
    if command in startcheck.WRITES and (no := startcheck.refusal(command)):
        print(f"parishkit-sync: {no.text}", file=sys.stderr)
        return no.status
    found.run_from_argv(argv)
    return 0
