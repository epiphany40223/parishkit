"""``parishkit-sync``'s Django commands run with Sync's settings fixed.

Django's ``--settings`` and ``--pythonpath`` name code to import, and its
``execute_from_command_line`` reads them from a command's arguments. The
host command passes a caller's arguments to Sync inside a one-off, with
the keyring read-write for a key command, so a caller allowed only to run
the host command must not reach them: ``cli.run_command`` refuses them in
every spelling the command's own parser reads, before anything runs (the
host-tooling spec's "The host command", #2225 review N4). The commands'
own arguments, as the host command passes them, still reach the command.

``BaseCommand.execute`` is recorded instead of run, and ``django.setup``
is not run again (pytest-django has set Django up), so nothing here
touches a database, a keyring or a prompt.
"""

import ast
import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import fields
from pathlib import Path

import pytest
from django.core.management.base import BaseCommand

from parishkit.sync import cli, maintenance_flag, runtime

ROOT = Path(__file__).resolve().parents[2]
# Read, never imported: nothing outside tests/sync/host imports the host
# package (tests/sync/host/test_imports.py).
SOURCE = ROOT / "src" / "parishkit" / "sync"
HOST_COMMAND = SOURCE / "host" / "command.py"


def host_commands():
    """The host command's ``COMMANDS``, read from its source."""
    tree = ast.parse(HOST_COMMAND.read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and [t.id for t in node.targets] == [
            "COMMANDS"
        ]:
            return ast.literal_eval(node.value)
    raise AssertionError("command.py has no COMMANDS")


@pytest.fixture
def executed(tmp_path, monkeypatch):
    """What reaches ``BaseCommand.execute``: (the command, its options).

    ``sys.path`` and the environment are restored afterwards, so a guard
    that let an option through cannot leak into other tests."""
    ran = []
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setattr("django.setup", lambda: None)
    monkeypatch.setattr(
        BaseCommand,
        "execute",
        lambda self, *args, **options: ran.append((self, options)),
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", os.environ["DJANGO_SETTINGS_MODULE"])
    return ran


def sync(tmp_path, command, *args):
    """Run ``parishkit-sync`` as the host command's one-off does: the
    keyring named first, then the command and the caller's arguments."""
    return cli.main(
        [
            "--data-dir",
            str(tmp_path),
            "--keyring-dir",
            str(tmp_path / "keys"),
            command,
            *args,
        ]
    )


# Each Django command the host command runs, with arguments it needs, so
# that only the option under test could stop it.
NEEDS = {
    "setup": [],
    "recover": ["setup-token"],
    "rotate-key": [],
    "delete-key": ["k1"],
    "migrate": [],
    # The host command gives its backup's one-off this path, and nothing
    # of the caller's (the host-tooling spec's Backup and restore).
    "backup": ["/parishkit/backup/sync.sqlite3"],
}
# The installer's own one-offs' Django commands, which the host command
# never runs: the restore (R-OTH-12).
# Nor does it run the updater's record of an event.
INSTALLERS = {"restore": ["/parishkit/restore/sync.sqlite3"], "host-event": []}
GUARDED = {**NEEDS, **INSTALLERS}
# Every spelling of the two options the command's own parser accepts:
# space and = forms, abbreviations, an empty value. The directory need
# not exist: nothing may read it.
FORMS = [
    ["--settings", "attacker.settings"],
    ["--settings=attacker.settings"],
    ["--settings="],
    ["--sett", "attacker.settings"],
    ["--set=attacker.settings"],
    ["--se", "attacker.settings"],
    ["--pythonpath", "/tmp/attacker"],
    ["--pythonpath=/tmp/attacker"],
    ["--pythonpath="],
    ["--pythonp", "/tmp/attacker"],
    ["--py=/tmp/attacker"],
    ["--py", "/tmp/attacker"],
]


def test_every_django_command_the_host_command_runs_is_covered():
    """NEEDS names every command the host command runs but create-key,
    which never reaches Django."""
    assert set(NEEDS) | {"create-key"} == set(host_commands())


def shown_texts():
    """Each text of Sync's that a person may be shown, with its file: its pages, and
    the strings of its code but for docstrings."""
    for page in sorted(SOURCE.rglob("*.html")):
        yield page, page.read_text()
    for module in sorted(SOURCE.rglob("*.py")):
        tree = ast.parse(module.read_text())
        # A string that is a statement of its own is a docstring.
        alone = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or id(node) in alone:
                continue
            if isinstance(node.value, str):
                yield module, node.value


def test_every_text_that_names_a_host_command_has_its_sudo():
    """The host command refuses anybody but root, so a text that says what to run
    gives it with ``sudo``, ready to copy."""
    commands = "|".join(map(re.escape, host_commands()))
    named = re.compile(rf"(\S+\s+)?parishkit-sync\s+(?:{commands})\b")
    found = [(path, m) for path, text in shown_texts() for m in named.finditer(text)]
    assert len(found) >= 10
    bare = [
        (path.name, match[0])
        for path, match in found
        if not (match[1] or "").rstrip().endswith("sudo")
    ]
    assert bare == []


@pytest.mark.parametrize("form", FORMS, ids=lambda form: "".join(form))
@pytest.mark.parametrize("command", sorted(GUARDED))
def test_a_code_option_is_refused_before_anything_runs(
    tmp_path, executed, capsys, command, form
):
    """``--settings`` and ``--pythonpath``, in any spelling, stop the
    command with the usage status: it never runs, and neither the
    settings module nor ``sys.path`` changes."""
    path, settings = list(sys.path), os.environ["DJANGO_SETTINGS_MODULE"]
    assert sync(tmp_path, command, *form, *GUARDED[command]) == 2
    assert executed == []
    assert sys.path == path
    assert os.environ["DJANGO_SETTINGS_MODULE"] == settings
    name = "settings" if form[0].startswith("--s") else "pythonpath"
    assert f"--{name} is not accepted" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command, args",
    [
        ("delete-key", ["k1", "--py", "/tmp/attacker"]),
        ("migrate", ["--noinput", "--settings", "attacker.settings"]),
        ("rotate-key", ["--verbosity", "2", "--set=attacker.settings"]),
        ("backup", ["/parishkit/backup/sync.sqlite3", "--settings=attacker"]),
        ("restore", ["/parishkit/restore/sync.sqlite3", "--pythonpath=/tmp/x"]),
    ],
)
def test_a_code_option_after_the_commands_own_arguments_is_refused(
    tmp_path, executed, command, args
):
    """The position does not matter: after the command's own arguments
    it is refused just the same."""
    assert sync(tmp_path, command, *args) == 2
    assert executed == []


@pytest.mark.parametrize(
    "command, args",
    [
        ("recover", ["setup-token", "--pythonpath", "/tmp/attacker"]),
        ("migrate", ["--bogus"]),
        ("delete-key", []),
    ],
)
def test_arguments_the_command_refuses_stop_it_before_any_option_applies(
    tmp_path, executed, capsys, command, args
):
    """Arguments the command's own parser refuses (here past ``recover``'s
    action, which takes no such option) end with its usage error, before
    any option applies."""
    path = list(sys.path)
    with pytest.raises(SystemExit) as stopped:
        sync(tmp_path, command, *args)
    assert stopped.value.code == 2
    assert executed == []
    assert sys.path == path
    assert "error:" in capsys.readouterr().err


# The host command's commands with their real arguments, and what the
# command must be given for each.
REAL = [
    ("setup", [], {}),
    ("recover", ["setup-token"], {"action": "setup-token"}),
    ("recover", ["add", "admin@example.org"], {"address": "admin@example.org"}),
    (
        "recover",
        ["reset-binding", "admin@example.org"],
        {"action": "reset-binding", "address": "admin@example.org"},
    ),
    ("rotate-key", [], {}),
    ("delete-key", ["k1"], {"key_id": "k1"}),
    ("migrate", [], {}),
    ("migrate", ["--noinput"], {"interactive": False}),
    (
        "migrate",
        ["--verbosity", "2", "--traceback", "--no-color", "--skip-checks"],
        {"verbosity": 2, "traceback": True, "no_color": True, "skip_checks": True},
    ),
    (
        "backup",
        ["/parishkit/backup/sync.sqlite3"],
        {"path": "/parishkit/backup/sync.sqlite3", "keep_sessions": False},
    ),
]
# The installer's, with the arguments its one-off gives.
REAL_INSTALLERS = [
    (
        "backup",
        ["--keep-sessions", "/parishkit/backup/sync.sqlite3"],
        {"path": "/parishkit/backup/sync.sqlite3", "keep_sessions": True},
    ),
    (
        "restore",
        ["/parishkit/restore/sync.sqlite3"],
        {"path": "/parishkit/restore/sync.sqlite3"},
    ),
    ("host-event", [], {}),
]


def test_the_host_command_offers_neither_of_the_updaters_commands():
    """A person never raises the flag or writes an update's record."""
    assert not {"maintenance", "host-event"} & set(host_commands())


def test_the_real_arguments_cover_every_command():
    """Every host command is run below with its real arguments."""
    assert {command for command, _, _ in REAL} | {"create-key"} == set(host_commands())


@pytest.mark.parametrize(
    "command, args, given",
    REAL + REAL_INSTALLERS,
    ids=lambda case: str(case).replace(" ", ""),
)
def test_a_commands_own_arguments_still_reach_it(
    tmp_path, executed, command, args, given
):
    """Each command runs once, as its own parser reads its arguments,
    with no settings module or path of the caller's."""
    assert sync(tmp_path, command, *args) == 0
    ((found, options),) = executed
    django_name = cli.HYPHENATED.get(command, command)
    assert type(found).__module__.endswith(f".commands.{django_name}")
    assert options.items() >= given.items()
    assert (options["settings"], options["pythonpath"]) == (None, None)


def test_bootstrap_says_what_this_release_reads(tmp_path, executed, capsys):
    """Every value of the file, in one line that the host's tools compare;
    it reaches neither Django nor the database."""
    text = "bind: a:1\nallowed_hosts: [x.example]\ntrusted_proxies: [10.0.0.5/24]\n"
    path = tmp_path / "sync.yaml"
    path.write_text(f"data_dir: {tmp_path}\n{text}")
    assert cli.main(["--config", str(path), "bootstrap"]) == 0
    (line,) = capsys.readouterr().out.splitlines()
    said = json.loads(line)
    assert said["format"] == 1 and line.isascii()
    values = said["bootstrap"]
    assert values.keys() == {each.name for each in fields(runtime.Bootstrap)}
    assert values["trusted_proxies"] == ["10.0.0.0/24"]
    assert values["allowed_hosts"] == ["x.example"]
    assert (values["bind"], values["data_dir"]) == ("a:1", str(tmp_path))
    assert cli.main(["--config", str(path), "bootstrap", "more"]) == 2
    assert executed == []


def test_create_key_never_reaches_django(tmp_path, executed):
    """``create-key``, the one host command that is not Django's, still
    writes its key, with no Django command run."""
    assert sync(tmp_path, "create-key") == 0
    assert executed == []
    assert list((tmp_path / "keys").glob("*.key"))


def test_django_is_set_up_with_syncs_settings_before_the_command_runs(
    tmp_path, monkeypatch, executed
):
    """Django is set up from the settings ``main`` checked, not any the
    arguments name, before the command is found."""
    seen = []
    monkeypatch.setattr(
        "django.setup",
        lambda: seen.append((os.environ["DJANGO_SETTINGS_MODULE"], len(executed))),
    )
    assert sync(tmp_path, "migrate") == 0
    assert seen == [(os.environ["DJANGO_SETTINGS_MODULE"], 0)]
    assert seen[0][0].startswith(cli.SETTINGS_PACKAGE + ".")


def test_help_lists_the_commands_without_reading_any_option(tmp_path, executed, capsys):
    """``help``, which an unknown command's message names, lists the
    commands; with anything after it, it is an unknown command, never
    Django's help, which reads the global options."""
    assert sync(tmp_path, "help") == 0
    assert "rotate_key" in capsys.readouterr().out
    assert sync(tmp_path, "help", "--pythonpath", "/tmp/attacker") == 4
    assert executed == []


# The updater's commands (deployment spec, The image's commands for the host).
CONTRACT = [
    ["maintenance", "on", "why"],
    ["maintenance", "off"],
    ["host-event"],
    ["bootstrap"],
    ["migrate"],
    ["collectstatic", "--noinput"],
    ["check-database"],
]
# A bootstrap as a later release might have it, and one it might leave.
LATER = "drain_limit: 600\nbind: {address: x}\ntrusted_proxies: [nowhere]\n"


def configured(tmp_path, text, *command):
    """Run a command with a bootstrap file of ``text``."""
    path = tmp_path / "sync.yaml"
    path.write_text(text)
    return cli.main(["--config", str(path), *command])


@pytest.mark.parametrize("command", CONTRACT, ids=" ".join)
@pytest.mark.parametrize(
    "text",
    ["data_dir: [", "data_dir: 5\n", "a\n", "bind: a\nbind: b\n"],
    ids=["cut", "path", "text", "twice"],
)
def test_a_configuration_that_cannot_be_read_is_a_failure_to_try_again(
    tmp_path, executed, capsys, command, text
):
    """1, never 2: the updater deletes what gets a 2, and never repeats it."""
    assert configured(tmp_path, text, *command) == 1
    done = capsys.readouterr()
    assert done.out == "" and done.err.startswith("parishkit-sync: ")
    assert executed == []


@pytest.mark.parametrize("command", CONTRACT, ids=" ".join)
def test_what_undoes_or_records_an_update_outlasts_a_newer_configuration(
    tmp_path, executed, command
):
    """The flag and the event need the file's paths alone. So a key that only
    a newer release knows, or a value only it can read, stops neither; the
    rest, which run the release, fail (1)."""
    data = tmp_path / "volume"
    data.mkdir()
    flag = data / "maintenance"
    flag.touch()
    status = configured(tmp_path, f"data_dir: {data}\n{LATER}", *command)
    outlasts = command[0] in ("maintenance", "host-event")
    assert status == (0 if outlasts else 1)
    assert flag.exists() is (command != ["maintenance", "off"])
    if command == ["host-event"]:
        ((found, _),) = executed
        assert type(found).__module__.endswith(".host_event")
        assert runtime.current().database == data / "sync.sqlite3"
        assert runtime.current().allowed_hosts == ()


@pytest.mark.parametrize("command", [CONTRACT[2], *CONTRACT[4:]], ids=" ".join)
def test_settings_that_are_not_syncs_are_a_failure_too(
    tmp_path, executed, monkeypatch, command
):
    """1: the environment is at fault, not the call."""
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "otherproject.settings")
    assert sync(tmp_path, *command) == 1
    assert executed == []


def real(tmp_path, *command):
    """Run the real program on the data directory ``tmp_path``."""
    program = "import sys; from parishkit.sync.cli import main; sys.exit(main())"
    return subprocess.run(
        [sys.executable, "-c", program, "--data-dir", str(tmp_path), *command],
        env={"PYTHONPATH": str(ROOT / "src"), "PARISHKIT_ROOT": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_settings_that_cannot_be_loaded_are_a_failure_too(tmp_path):
    """The real program, with a secret key file that is empty: 1."""
    (tmp_path / "secret_key").touch()
    done = real(tmp_path, "host-event")
    assert done.returncode == 1 and "secret key file is empty" in done.stderr
    assert done.stdout == ""


def test_why_migrate_fails_is_in_the_last_line(tmp_path):
    """The two forms that the host tools look for (their ``failed``): a refusal's
    one line, and what Django says of a migration that fails."""
    database = tmp_path / "sync.sqlite3"
    database.write_bytes(b"This is no database. " * 20)
    done = real(tmp_path, "migrate")
    assert done.returncode == 1
    (line,) = done.stderr.splitlines()
    assert line.startswith("parishkit-sync: ")
    assert "file is not a database" in line
    database.unlink()
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE django_content_type (id integer)")
    done = real(tmp_path, "migrate")
    assert done.returncode == 1
    lines = done.stderr.splitlines()
    assert lines[0] == "Traceback (most recent call last):"
    assert lines[-1] == (
        'django.db.utils.OperationalError: table "django_content_type" already exists'
    )


def test_migrate_leaves_a_newer_releases_database_as_it_is(tmp_path):
    """A status of its own, and nothing changed: it only goes forward, so an updater
    that goes back restores the snapshot first."""
    database = tmp_path / "sync.sqlite3"

    def dump():
        with contextlib.closing(sqlite3.connect(database)) as connection:
            return list(connection.iterdump())

    assert real(tmp_path, "migrate").returncode == 0
    with contextlib.closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE sync_newer (id integer)")
        connection.execute(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('sync_audit', '9999_newer', '2030-01-01')"
        )
    newer = dump()
    done = real(tmp_path, "migrate")
    assert done.returncode == maintenance_flag.NEWER, done.stderr
    assert done.stdout == "" and "sync_audit.9999_newer" in done.stderr
    assert dump() == newer


def test_static_files_are_collected_again_without_a_question(
    tmp_path, settings, monkeypatch
):
    """Each update collects into the directory the last one filled, with no
    input to answer from: as Django would ask, only ``--noinput`` can."""
    settings.STATIC_ROOT = tmp_path / "static"
    monkeypatch.setattr("django.setup", lambda: None)
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("it asked"))
    for _ in range(2):
        assert sync(tmp_path, "collectstatic", "--noinput") == 0
    assert any(settings.STATIC_ROOT.iterdir())
    with pytest.raises(pytest.fail.Exception, match="it asked"):
        sync(tmp_path, "collectstatic")


def test_a_command_this_release_lacks_has_a_status_of_its_own(
    tmp_path, executed, capsys
):
    """4, which no failure uses: a newer updater can tell "this release has
    no such command" from "it failed" (deployment spec)."""
    assert sync(tmp_path, "quiesce-everything") == 4
    assert "Unknown command" in capsys.readouterr().err
    # The file is read first: 1 while it cannot be, as for any command.
    assert configured(tmp_path, LATER, "quiesce-everything") == 1
    assert executed == []
