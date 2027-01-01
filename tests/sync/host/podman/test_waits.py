"""The waits' loops and the network's restart, with the real systemd and Podman
(the deployment plan's "How the hooks wait"; host-tooling spec, Tiers).

The fakes answer as these do; this proves, on the runner's systemd and Podman:

- what each loop of ``oneoff.WAITS`` reads: ``systemctl show``'s properties, a
  container's health, and ``podman ps`` by a container's name;
- that systemd keeps its count of a service's restarts when a stop ends a crash
  loop, and through the next start, and that ``reset-failed`` clears it;
- that restarting a network's service makes again a network that somebody
  removed, and that starting it does not;
- that the start hold's condition keeps a container's unit from starting.

Podman 4.9.3's generator reads the units of ``/etc/containers/systemd`` and
``/usr/share/containers/systemd`` alone. So each test installs one unit of its
own, a network or a container, in the first, by a name of this test's alone. It
fails if a file of that name is there already. Afterwards it stops that unit and
removes exactly it, and the network. The directory stays. It sends no signal
itself (the conftest refuses each): systemd and Podman stop the container, and
``timeout`` ends a wait that would go on.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")

import os  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.sync.host import oneoff, paths  # noqa: E402

from .spawn import IMAGE, PODMAN  # noqa: E402
from .test_installer_facts import call, image  # noqa: E402, F401 (a fixture)

QUADLETS = Path(paths.QUADLET_DIR)
SYSTEMCTL = str(paths.SYSTEMCTL)


def done(program, *arguments):
    """Run a program that must end with 0; return its output."""
    status, output, errors = call(program, *arguments)
    assert status == 0, (arguments, output, errors)
    return output


@pytest.fixture
def unit():
    """Install a unit: its name is this run's alone. What it made goes."""
    made = []
    name = f"pk-waits-fact-{os.getpid()}-{time.time_ns()}"

    def install(kind, text):
        QUADLETS.mkdir(parents=True, exist_ok=True)
        path = QUADLETS / f"{name}.{kind}"
        service = f"{name}{'-network' if kind == 'network' else ''}.service"
        if (path, service) in made:
            path.write_text(text.replace("@NAME@", name))
        else:
            with path.open("x") as file:  # Never one that is there already.
                made.append((path, service))
                file.write(text.replace("@NAME@", name))
        done(SYSTEMCTL, "daemon-reload")
        return name, service

    yield install
    steps = []
    for path, service in made:
        remove = ("network", "rm") if path.suffix == ".network" else ("rm", "--ignore")
        steps += [
            lambda service=service: done(SYSTEMCTL, "stop", service),
            path.unlink,
            lambda remove=remove: done(PODMAN, *remove, "--force", name),
        ]
    each_of([*steps, lambda: done(SYSTEMCTL, "daemon-reload")])


def each_of(steps):
    """Take every step, also after one that failed or hung; then fail."""
    if steps:
        try:
            steps[0]()
        finally:
            each_of(steps[1:])


def waited(name, service, hold="/nonexistent"):
    """Run a wait's own loop for one service; its status and last line."""
    argv = (*oneoff.WAITS[name][:-1], str(hold), service)
    status, output, errors = call(*argv)
    return status, (output + errors).strip().rpartition("\n")[2]


def test_restarting_the_networks_service_makes_a_removed_network_again(unit):
    name, service = unit("network", "[Network]\nNetworkName=@NAME@\n")
    assert waited("idle", service) == (0, "")
    done(SYSTEMCTL, "--no-block", "restart", service)
    assert waited("up", service)[0] == 0
    done(PODMAN, "network", "inspect", name)
    # As systemd sees it nothing has changed, so a start does nothing.
    done(PODMAN, "network", "rm", name)
    done(SYSTEMCTL, "start", service)
    assert call(PODMAN, "network", "inspect", name)[0] != 0
    done(SYSTEMCTL, "--no-block", "restart", service)
    assert waited("up", service)[0] == 0
    done(PODMAN, "network", "inspect", name)
    # And with the network there, a restart leaves it.
    done(SYSTEMCTL, "--no-block", "restart", service)
    assert waited("up", service)[0] == 0
    done(PODMAN, "network", "inspect", name)


def test_the_waits_read_a_real_container_from_held_to_healthy_to_down(
    unit,
    image,  # noqa: F811 (the fixture)
    tmp_path,
):
    hold = tmp_path / "hold"
    hold.touch()
    name, service = unit(
        "container",
        f"[Unit]\nConditionPathExists=!{hold}\n"
        f"[Container]\nContainerName=@NAME@\nImage={IMAGE}\nExec=sleep 600\n"
        "HealthCmd=true\nHealthInterval=2s\nPodmanArgs=--stop-timeout=1\n",
    )
    filters = ("ps", "--quiet", "--filter", f"name=^(systemd-)?{name}$")
    done(SYSTEMCTL, "--no-block", "start", service)
    assert waited("healthy", service, hold) == (1, f"{service} did not start")
    assert waited("down", service) == (0, "")
    hold.unlink()
    done(SYSTEMCTL, "--no-block", "start", service)
    assert waited("healthy", service, hold)[0] == 0
    assert done(PODMAN, *filters).strip()
    assert waited("healthy", service, tmp_path) == (1, f"{tmp_path} is there again")
    done(SYSTEMCTL, "--no-block", "stop", service)
    assert waited("down", service)[0] == 0
    assert done(PODMAN, *filters) == ""
    # A container of that name with no service: the wait goes on, and names it.
    run = ("run", "--detach", "--pull=never", "--stop-timeout=1", "--name", name)
    done(PODMAN, *run, IMAGE, "sleep", "600")
    argv = (*oneoff.WAITS["down"][:-1], str(hold), service)
    status, output, errors = call("/usr/bin/timeout", "6", *argv)
    assert (status, output) == (124, f"Waiting for {service}={name}\n"), errors
    done(PODMAN, "rm", "--force", name)
    assert waited("down", service) == (0, "")


def shown(service):
    """The properties that the loops read, as systemd gives them."""
    asked = "--property=ActiveState,SubState,Job,NRestarts"
    lines = done(SYSTEMCTL, "show", asked, service).splitlines()
    return dict(line.split("=", 1) for line in lines)


@pytest.mark.parametrize("reset", [False, True])
def test_a_stop_in_a_crash_loop_keeps_the_count_that_reset_failed_clears(
    unit,
    image,  # noqa: F811 (the fixture)
    reset,
):
    text = (
        f"[Container]\nContainerName=@NAME@\nImage={IMAGE}\nExec=@EXEC@\n"
        "HealthCmd=true\nHealthInterval=2s\nPodmanArgs=--stop-timeout=1\n"
        "[Service]\nRestart=always\nRestartSec=5s\n"
        # Wanted, as Sync's units are: systemd unloads a stopped one that nothing
        # wants, and its count with it.
        "[Install]\nWantedBy=multi-user.target\n"
    )
    _, service = unit("container", text.replace("@EXEC@", "false"))
    done(SYSTEMCTL, "--no-block", "start", service)
    deadline = time.monotonic() + 60
    while (now := shown(service)).get("SubState") != "auto-restart" or (
        now["NRestarts"] == "0"
    ):
        assert time.monotonic() < deadline, now
        time.sleep(0.2)
    done(SYSTEMCTL, "--no-block", "stop", service)
    assert waited("down", service)[0] == 0
    kept = shown(service)
    assert kept["NRestarts"] != "0", kept
    # The next release is a good one.
    unit("container", text.replace("@EXEC@", "sleep 600"))
    if reset:
        done(SYSTEMCTL, "--no-block", "reset-failed", service)
    done(SYSTEMCTL, "--no-block", "start", service)
    status, said = waited("healthy", service)
    if not reset:
        assert (status, said) == (1, f"{service} stopped again after it was started")
        # It runs well all the same, so this is ``barrier_off``'s case too: the
        # start of one that runs does nothing.
        done(SYSTEMCTL, "--no-block", "reset-failed", service)
        done(SYSTEMCTL, "--no-block", "start", service)
        status, said = waited("healthy", service)
    assert status == 0, said
    # One that systemd does not know is an error, which the tools pass over.
    assert call(SYSTEMCTL, "reset-failed", f"no-{service}")[0] != 0
