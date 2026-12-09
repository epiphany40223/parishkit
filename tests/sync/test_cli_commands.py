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
import os
import sys
from pathlib import Path

import pytest
from django.core.management.base import BaseCommand

from parishkit.sync import cli, runtime

ROOT = Path(__file__).resolve().parents[2]
# Read, never imported: nothing outside tests/sync/host imports the host
# package (tests/sync/host/test_imports.py).
HOST_COMMAND = ROOT / "src" / "parishkit" / "sync" / "host" / "command.py"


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
INSTALLERS = {"restore": ["/parishkit/restore/sync.sqlite3"]}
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
        {"path": "/parishkit/backup/sync.sqlite3"},
    ),
]
# The installer's, with the arguments its one-off gives.
REAL_INSTALLERS = [
    (
        "restore",
        ["/parishkit/restore/sync.sqlite3"],
        {"path": "/parishkit/restore/sync.sqlite3"},
    ),
]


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
    with pytest.raises(SystemExit) as stopped:
        sync(tmp_path, "help", "--pythonpath", "/tmp/attacker")
    assert stopped.value.code == 1
    assert executed == []
