"""The backup networks' firewall rule with its unit, and the updater's status
directory, as Stewardship's installer puts them on a server (tier L, #3674).

The server is ``test_install_setup``'s, whose test of a run killed at any
moment covers these pieces too. That systemd and ``iptables`` answer so is
for a real server to show.
"""

import re
from pathlib import Path

import pytest
from hosttools.fakeprogram import Outcome

from parishkit.stewardship.host import install_server, install_setup, paths
from parishkit.stewardship.runtime_network import DEFAULT_OFFLINE

from .test_install_setup import FIELDS, UFW, WHOLE, Site, installed

REPOSITORY = Path(__file__).resolve().parents[3]
UNIT, STATUS = paths.INPUT_DROP, paths.FILES.status_dir
RULE = "-A INPUT -s 172.29.242.0/24 -j DROP"
NAME = "stewardship-offline-input-drop.service"
S, FIREWALL = "/usr/bin/systemctl", "/usr/sbin/iptables"
RELOAD, ENABLE = (S, "daemon-reload"), (S, "enable", NAME)
RESTART, RULES = (S, "restart", NAME), (FIREWALL, "-w", "5", "-S", "INPUT")


def test_the_unit_is_written_turned_on_and_started_and_its_rule_is_first():
    site = Site()
    assert site.run() == FIELDS
    assert site.host.stat(UNIT) == ("file", 0o644, 0, 0)
    assert site.host.read(UNIT).decode() == site.unit == install_server.UNIT
    assert site.enabled and site.rules == [RULE, UFW]
    assert [call.argv for call in site.host.calls][-4:] == [
        *(RELOAD, ENABLE, RESTART, RULES)
    ]
    assert site.host.stat(STATUS) == ("dir", 0o750, 0, 10001)
    for host in site.host.reboots():
        assert host.read(UNIT).decode() == install_server.UNIT
        assert host.stat(STATUS) == ("dir", 0o750, 0, 10001)


@pytest.mark.parametrize("rules", [[UFW], [UFW, RULE], [RULE, UFW, RULE], []])
def test_a_rule_that_is_gone_later_or_there_twice_is_first_again(rules):
    site = installed()
    site.rules = list(rules)
    assert site.again() == FIELDS
    assert site.rules[0] == RULE
    # Of a rule that is there, one copy went before the new one came.
    assert site.rules.count(RULE) == max(1, rules.count(RULE))
    assert site.notes == []


@pytest.mark.parametrize(
    ("rules", "words"),
    [
        ([UFW, RULE], f'another rule now comes before it: "{UFW}". Another'),
        # Any rule before it, even one that an upgrade would let pass.
        (["-A INPUT -i lo -j ACCEPT", RULE], '"-A INPUT -i lo -j ACCEPT"'),
        ([RULE.replace("DROP", "ACCEPT"), RULE], "-j ACCEPT"),
        ([RULE.replace("242", "24"), RULE], "172.29.24.0/24"),
        ([], "the firewall does not list it. Run the"),
    ],
)
def test_a_rule_that_is_not_first_after_the_start_stops_the_run(rules, words):
    site = installed()
    listed = "\n".join(["-P INPUT DROP", *rules, ""]).encode()
    site.ends[RULES] = Outcome(0, listed)
    found = site.failure()
    assert "away from this server was added, but " in found and words in found
    assert found.endswith("a second time, ask for help and show this message.")


@pytest.mark.parametrize("argv", [RELOAD, ENABLE, RESTART, RULES])
def test_a_call_that_fails_stops_the_run_and_the_next_finishes(argv):
    site = Site()
    site.ends[argv] = Outcome(1, b"Job failed")
    with pytest.raises(install_setup.HookFailed, match="status 1: Job failed") as why:
        site.run()
    # Only the restart takes the old rule away.
    assert ("The rule may be missing now" in str(why.value)) is (argv == RESTART)
    site.ends.clear()
    assert site.again() == FIELDS
    assert site.tree() == WHOLE.tree()


@pytest.mark.parametrize(
    "plant",
    [
        lambda host: host.plant(UNIT, b"[Unit]\n", mode=0o644),
        lambda host: host.plant(UNIT, b"", mode=0o644),
        lambda host: host.plant(UNIT, install_server.UNIT.encode(), mode=0o666),
        # As ``systemctl mask`` leaves it.
        lambda host: host.plant_link(UNIT, "/dev/null"),
    ],
)
def test_a_unit_that_somebody_changed_is_written_again_and_told(plant):
    site = installed()
    site.host.durable().remove(UNIT)
    plant(site.host)
    assert site.again() == FIELDS
    assert site.tree() == WHOLE.tree()
    assert site.notes == [
        f"{UNIT}, which starts Stewardship's firewall rule, was changed or damaged. "
        "It is now written again as this release needs it."
    ]


def test_the_runbooks_unit_is_this_one():
    text = (REPOSITORY / "docs/guides/stewardship-backup-runbook.md").read_text()
    (unit,) = re.findall(
        rf"sudo tee {UNIT} >/dev/null <<'EOF'\n(.*?)EOF\n", text, re.DOTALL
    )
    assert unit.replace("OFFLINE_BLOCK", DEFAULT_OFFLINE) == install_server.UNIT
    assert f"-A INPUT -s {DEFAULT_OFFLINE} -j DROP" == install_server.RULE == RULE


def test_the_upgrade_finds_the_unit_and_the_rule():
    script = (REPOSITORY / "tools/stewardship-upgrade-host.sh").read_text()
    assert f"input_drop_unit={UNIT.name}\n" in script
    # The rule it looks for, and the line of the unit.
    assert '$0 == "-A INPUT -s " block " -j DROP" { found = 1; exit }' in script
    (form,) = re.findall(r'grep -qE "(\^ExecStart=.*)" <<<"\$unit"', script)
    form = form.replace(r"${1//./\\.}", re.escape(DEFAULT_OFFLINE)).replace(r"\$", "$")
    assert re.search(form, install_server.UNIT, re.MULTILINE)


@pytest.mark.parametrize(
    "shape",
    [(0o755, 0, 0), (0o750, 0, 0), (0o700, 0, 10001), (0o750, 10001, 10001)],
)
def test_a_status_directory_of_another_owner_or_mode_is_refused(shape):
    site = Site()
    site.host.plant_dir(STATUS, *shape)
    site.host.plant(STATUS / "update-status.json")
    with pytest.raises(install_setup.HookFailed) as failed:
        site.run()
    commands = f'"sudo chown 0:10001 {STATUS}" and "sudo chmod 750 {STATUS}"'
    assert commands in str(failed.value)
    assert site.host.names(STATUS) == ["update-status.json"]


def test_a_link_at_the_status_directory_is_refused():
    site = Site()
    site.host.plant_link(STATUS, "/srv")
    with pytest.raises(install_setup.HookFailed, match="is a link or a file"):
        site.run()


@pytest.mark.parametrize(
    "argv",
    [
        (*RULES[:-1], "FORWARD"),
        (FIREWALL, "-w", "5", "-F", "INPUT"),
        (S, "stop", NAME),
        (S, "restart", "docker.service"),
        (*ENABLE, "--now"),
        ("/usr/bin/bash", "-c", " ".join(RULES)),
    ],
)
def test_the_lock_holder_takes_no_other_call(argv):
    assert all(map(install_setup.holds, (RELOAD, ENABLE, RESTART, RULES)))
    assert not install_setup.holds(argv)
