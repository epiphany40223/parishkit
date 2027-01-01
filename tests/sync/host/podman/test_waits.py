"""The waits' loops and the network's restart, with the real systemd and Podman
(the deployment plan's "How the hooks wait"; host-tooling spec, Tiers).

The fakes answer as these do; this proves, on the runner's systemd and Podman:

- what each loop of ``oneoff.WAITS`` reads: ``systemctl show``'s properties, a
  container's health, and ``podman ps`` by a container's name;
- that restarting a network's service makes again a network that somebody
  removed, and that starting it does not;
- that the start hold's condition keeps a container's unit from starting.

It installs two units of its own in ``/run/containers/systemd``, a network and a
container, by names of this run's alone, and stops and removes both, and the
network, by exact name. It sends no signal itself (the conftest refuses each):
systemd and Podman stop the container.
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

QUADLETS = Path("/run/containers/systemd")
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
        path.write_text(text.replace("@NAME@", name))
        service = f"{name}{'-network' if kind == 'network' else ''}.service"
        made.append((path, service))
        done(SYSTEMCTL, "daemon-reload")
        return name, service

    yield install
    failed = []
    for path, service in made:
        failed.append(call(SYSTEMCTL, "stop", service))
        path.unlink()
        if path.suffix == ".network":
            failed.append(call(PODMAN, "network", "rm", name))
    failed.append(call(SYSTEMCTL, "daemon-reload"))
    assert not [each for each in failed if each[0] != 0], failed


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
