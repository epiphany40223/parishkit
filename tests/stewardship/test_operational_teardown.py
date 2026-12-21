"""The operational scenarios' teardown and timeout record, without Docker (#2894).

A timed-out ``docker compose run`` once left its one-off container on the
scenario's networks; ``down`` kept them, and the next scenarios failed with
"Pool overlaps". These tests fake ``subprocess.run`` and check that a
scenario's project is torn down after any outcome, by its exact name, with
its containers removed before ``down``, and that the timeout record says
what, limit and elapsed (PS-R-014). No Docker command runs.
"""

import subprocess
from types import SimpleNamespace

import pytest

from . import compose_commands
from . import test_operational_compose as operational

PROJECT = "parishkit-runtime-0123abcd"
LABEL = "label=com.docker.compose.project=" + PROJECT


class FakeDocker:
    """Record every command; answer from per-command overrides.

    ``containers`` and ``networks`` are the successive outputs of listing
    them; the last repeats. ``timeouts``, ``exits`` and ``raises`` are keyed
    by a run of whole words in the command, such as ``"docker rm"``.
    """

    def __init__(
        self, containers=("",), networks=("",), timeouts=(), exits=None, raises=None
    ):
        """Listing outputs, and the commands that time out, exit or raise."""
        self.commands = []
        self.containers = list(containers)
        self.networks = list(networks)
        self.timeouts = timeouts
        self.exits = exits or {}
        self.raises = raises or {}

    def __call__(self, command, **options):
        """Stand in for ``subprocess.run`` with its bounded keyword arguments."""
        assert options["timeout"] > 0
        self.commands.append(command)
        line = f" {' '.join(command)} "
        if any(f" {words} " in line for words in self.timeouts):
            raise subprocess.TimeoutExpired(command, options["timeout"])
        for words, error in self.raises.items():
            if f" {words} " in line:
                raise error
        stdout = ""
        if command[:2] == ["docker", "ps"]:
            stdout = self.answer(self.containers)
        elif command[:3] == ["docker", "network", "ls"]:
            stdout = self.answer(self.networks)
        for words, (code, stderr) in self.exits.items():
            if f" {words} " in line:
                return subprocess.CompletedProcess(command, code, stdout, stderr)
        return subprocess.CompletedProcess(command, 0, stdout, "")

    @staticmethod
    def answer(outputs):
        """The next listing output; the last one repeats."""
        return outputs.pop(0) if len(outputs) > 1 else outputs[0]


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """A fake clock: teardown's waits advance it instead of sleeping."""
    clock = SimpleNamespace(now=0.0)

    def sleep(seconds):
        """Pass the time at once."""
        clock.now += seconds

    fake = SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)
    # Teardown waits in test_operational_compose; compose_commands times
    # each Docker command.
    for module in (operational, compose_commands):
        monkeypatch.setattr(module, "time", fake)
    return clock


@pytest.fixture
def compose_file(tmp_path):
    """A written project file, as a scenario has after its first command."""
    path = tmp_path / "compose.json"
    path.write_text("{}")
    return path


def down(compose_file):
    """The full ``down`` command teardown must send for PROJECT."""
    return [
        "docker",
        "compose",
        "--project-name",
        PROJECT,
        "--file",
        str(compose_file),
        "down",
        "--remove-orphans",
        "--volumes",
        "--timeout",
        "10",
    ]


def test_compose_timeout_says_what_limit_and_elapsed(monkeypatch, tmp_path):
    """compose_run's timeout names the command, its limit and the elapsed time."""

    def expire(command, **options):
        """Time out the way subprocess.run does, with partial output."""
        raise subprocess.TimeoutExpired(
            command, options["timeout"], output="", stderr=b"applying 0142"
        )

    clock = iter([100.0, 191.5])
    monkeypatch.setattr(subprocess, "run", expire)
    monkeypatch.setattr(
        compose_commands, "time", SimpleNamespace(monotonic=lambda: next(clock))
    )
    compose_file = tmp_path / "c.json"
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        compose_commands.compose_run(
            compose_file, PROJECT, "run", "--rm", "migration", timeout=90
        )
    assert str(raised.value) == (
        f"Timed out: docker compose --project-name {PROJECT} --file "
        f"{compose_file} run --rm migration was stopped at its 90 s limit "
        "after 91.5 s elapsed\n--- last stderr ---\napplying 0142"
    )


def test_each_compose_step_shows_its_time_and_limit(monkeypatch, compose_file, clock):
    """One line per step, passed, failed or timed out, without its secrets."""
    lines = []
    monkeypatch.setattr(compose_commands, "show_step", lines.append)

    def docker(command, **options):
        """Take 71 s, then exit as the named service does, or time out."""
        clock.now += 71.04
        if "bootstrap" in command:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, int("web" in command), "", "")

    monkeypatch.setattr(subprocess, "run", docker)

    def run(*arguments, **options):
        """One Compose command of this project."""
        compose_commands.compose_run(compose_file, PROJECT, *arguments, **options)

    run("run", "--rm", "migration", timeout=240)
    secret = ("-e", "PGPASSWORD=hidden", "web", "python", "-c", "script", "argument")
    run("exec", "-T", *secret, check=False)
    psql = ("exec", "-T", "postgres", "psql")
    run(*psql, "-Atc", "SELECT hidden")
    run(*psql, "-U", "user", "-d", "dropped", "-Atc", "SELECT hidden")
    with pytest.raises(compose_commands.ComposeTimeout):
        run("run", "--rm", "bootstrap", "bootstrap", "--config", "/b.yaml")
    assert lines == [
        "COMPOSE_STEP run migration: 71.0 s of 240 s, exit 0",
        "COMPOSE_STEP exec web python: 71.0 s of 60 s, exit 1",
        "COMPOSE_STEP exec postgres psql: 71.0 s of 60 s, exit 0",
        "COMPOSE_STEP exec postgres psql user: 71.0 s of 60 s, exit 0",
        "COMPOSE_STEP run bootstrap bootstrap: 71.0 s of 60 s, timed out",
    ]


def test_timed_out_scenario_is_torn_down_by_project(
    monkeypatch, compose_file, tmp_path
):
    """After a timeout: containers by label, then down, volume, network check."""
    docker = FakeDocker(containers=("a1\nb2\n", ""))
    monkeypatch.setattr(subprocess, "run", docker)
    keys = tmp_path / "keys"
    keys.mkdir()
    scenario = operational.torn_down(
        PROJECT, compose_file, volumes=(PROJECT + "-state",), private=(keys,)
    )
    with pytest.raises(compose_commands.ComposeTimeout), scenario:
        compose_commands.compose_run(compose_file, PROJECT, "up")
        docker.timeouts = ("migration",)
        compose_commands.compose_run(compose_file, PROJECT, "run", "migration")
    assert docker.commands[2:] == [
        ["docker", "ps", "--all", "--quiet", "--filter", LABEL],
        ["docker", "rm", "--force", "--volumes", "a1", "b2"],
        ["docker", "ps", "--all", "--quiet", "--filter", LABEL],
        down(compose_file),
        ["docker", "volume", "rm", PROJECT + "-state"],
        ["docker", "network", "ls", "--quiet", "--filter", LABEL],
    ]
    assert not keys.exists()


def test_teardown_problems_are_notes_on_the_failure(monkeypatch, compose_file):
    """A failing teardown step never replaces the scenario's own failure."""
    docker = FakeDocker(networks=("n1\n",), timeouts=("down",))
    monkeypatch.setattr(subprocess, "run", docker)
    scenario = operational.torn_down(PROJECT, compose_file, volumes=("v",))
    with pytest.raises(AssertionError, match="scenario failed") as raised, scenario:
        raise AssertionError("scenario failed")
    notes = raised.value.__notes__
    assert len(notes) == 2
    assert notes[0].startswith("Teardown: compose down: Timed out: ")
    assert "120 s limit" in notes[0]
    assert notes[1] == "Teardown: networks left behind: n1"
    # The steps after the timed-out down still ran, removing the network by
    # its ID was tried, and no container was listed.
    assert ["docker", "volume", "rm", "v"] in docker.commands
    assert ["docker", "network", "rm", "n1"] in docker.commands
    assert not any(command[:2] == ["docker", "rm"] for command in docker.commands)


def test_teardown_problems_fail_a_passing_scenario(monkeypatch, compose_file):
    """A leak after a passing scenario fails it rather than the next one."""
    monkeypatch.setattr(subprocess, "run", FakeDocker(networks=("n1",)))
    scenario = operational.torn_down(PROJECT, compose_file)
    with pytest.raises(pytest.fail.Exception, match="networks left behind"), scenario:
        pass


def test_teardown_without_a_project_file_skips_down(monkeypatch, tmp_path):
    """No file means nothing started; Compose never searches the cwd for one."""
    docker = FakeDocker()
    monkeypatch.setattr(subprocess, "run", docker)
    with operational.torn_down(PROJECT, tmp_path / "absent.json", volumes=("v",)):
        pass
    assert docker.commands == [
        ["docker", "ps", "--all", "--quiet", "--filter", LABEL],
        ["docker", "volume", "rm", "v"],
        ["docker", "network", "ls", "--quiet", "--filter", LABEL],
    ]


def test_containers_being_removed_are_awaited_before_down(
    monkeypatch, compose_file, clock
):
    """A ``run --rm`` container still being removed is gone before ``down``.

    ``docker rm`` fails with "removal already in progress"; teardown polls
    until the label lists nothing, and that failure is then no leak.
    """
    docker = FakeDocker(
        containers=("a1\n", "a1\n", "a1\n", ""),
        exits={"docker rm": (1, "removal of container a1 is already in progress")},
    )
    monkeypatch.setattr(subprocess, "run", docker)
    with operational.torn_down(PROJECT, compose_file):
        pass
    listing = ["docker", "ps", "--all", "--quiet", "--filter", LABEL]
    assert docker.commands[:6] == [
        listing,
        ["docker", "rm", "--force", "--volumes", "a1"],
        listing,
        listing,
        listing,
        down(compose_file),
    ]
    assert clock.now == 2


def test_containers_that_outlive_the_wait_are_reported(
    monkeypatch, compose_file, clock
):
    """After 30 s the containers and the removal's error are teardown problems."""
    docker = FakeDocker(containers=("a1\n",), exits={"docker rm": (1, "stuck")})
    monkeypatch.setattr(subprocess, "run", docker)
    problems = operational.teardown_project(PROJECT, compose_file)
    assert problems == [
        "remove containers exited 1: stuck",
        "containers left after 30 s: a1",
    ]
    assert clock.now == 30
    # ``down`` is still tried.
    assert down(compose_file) in docker.commands


def test_networks_kept_by_down_are_removed_by_id(monkeypatch, compose_file):
    """A network ``down`` kept is removed by the exact label's IDs; no leak."""
    docker = FakeDocker(networks=("n1\nn2\n", ""))
    monkeypatch.setattr(subprocess, "run", docker)
    assert operational.teardown_project(PROJECT, compose_file) == []
    assert docker.commands[-3:] == [
        ["docker", "network", "ls", "--quiet", "--filter", LABEL],
        ["docker", "network", "rm", "n1", "n2"],
        ["docker", "network", "ls", "--quiet", "--filter", LABEL],
    ]


def test_unexpected_teardown_error_is_a_note(monkeypatch, compose_file):
    """A non-timeout error in a step (here OSError) never masks the failure."""
    docker = FakeDocker(raises={"down": OSError("docker went away")})
    monkeypatch.setattr(subprocess, "run", docker)
    scenario = operational.torn_down(PROJECT, compose_file, volumes=("v",))
    with pytest.raises(AssertionError, match="scenario failed") as raised, scenario:
        raise AssertionError("scenario failed")
    assert raised.value.__notes__ == ["Teardown: compose down: docker went away"]
    assert ["docker", "volume", "rm", "v"] in docker.commands


def test_failed_diagnostic_rerun_keeps_the_original_failure(monkeypatch, compose_file):
    """A failed one-off run is reported even when its diagnostic re-run times out."""
    docker = FakeDocker(
        exits={"migration migrate": (3, "migration failed")},
        timeouts=("--entrypoint",),
    )
    monkeypatch.setattr(subprocess, "run", docker)
    with pytest.raises(AssertionError, match="migration failed") as raised:
        compose_commands.compose_run(
            compose_file, PROJECT, "run", "--rm", "migration", "migrate"
        )
    (note,) = raised.value.__notes__
    assert note.startswith("Diagnostic re-run failed: Timed out: ")
    assert "--entrypoint python migration -c" in note
