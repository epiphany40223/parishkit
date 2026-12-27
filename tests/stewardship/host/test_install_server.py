"""The backup networks' firewall rule with its unit, and the directories of the
updater's status and of its policy, as Stewardship's installer puts them on a
server (tier L, #3674, #3214).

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
POLICY = paths.POLICY_DIR
RULE = "-A INPUT -s 172.29.242.0/24 -j DROP"
NAME = "stewardship-offline-input-drop.service"
S, FIREWALL = "/usr/bin/systemctl", "/usr/sbin/iptables"
RELOAD, ENABLE = (S, "daemon-reload"), (S, "enable", NAME)
RESTART, RULES = (S, "restart", NAME), (FIREWALL, "-w", "5", "-S", "INPUT")
GIVE = ("/usr/bin/install", "-d", "-o", "10001", "-g", "10001", "-m", "00755")
GIVE = (*GIVE, "/etc/parishkit-stewardship/policy")
CLOSE = ("/usr/bin/install", "-d", "-o", "0", "-g", "0", "-m", "00700")
CLOSE = (*CLOSE, "/etc/parishkit-stewardship")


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


def shaped(host, path, *shape):
    """Have the directory ``path`` with this mode, owner and group."""
    node = host.plant_dir(path)
    node.mode, node.uid, node.gid = node.synced_meta = shape


def test_the_policys_directory_is_the_sites_and_its_parent_roots():
    site = installed()
    for host in (site.host, *site.host.reboots()):
        assert host.stat(POLICY.parent) == ("dir", 0o700, 0, 0)
        assert host.stat(POLICY) == ("dir", 0o755, 10001, 10001)
    # Only one that is not right is put right.
    assert site.again() == FIELDS
    assert not {GIVE, CLOSE} & {call.argv for call in site.host.calls}


@pytest.mark.parametrize(
    "shape",
    [
        *((0o755, 0, 0), (0o700, 0, 0), (0o777, 10001, 10001), (0o755, 10001, 0)),
        (0o2755, 10001, 10001),  # web itself can set this bit
    ],
)
@pytest.mark.parametrize("make", [Site, installed])
def test_a_policys_directory_of_another_owner_or_mode_is_put_right(make, shape):
    """By hand, or by Docker, it was root's. The policy in it stays as it is."""
    site, file = make(), POLICY / "update-policy.json"
    shaped(site.host, POLICY, *shape)
    site.host.plant(file, b"{}\n", mode=0o644)
    assert (site.run() if make is Site else site.again()) == FIELDS
    assert [call.argv for call in site.host.calls].count(GIVE) == 1
    assert site.notes == []
    for host in site.host.reboots():
        assert host.stat(POLICY) == ("dir", 0o755, 10001, 10001)
        assert host.stat(file) == ("file", 0o644, 0, 0)
        assert host.read(file) == b"{}\n"


@pytest.mark.parametrize(
    "plant",
    [
        lambda host, path: host.plant_link(path, "/srv"),
        lambda host, path: host.plant(path),
    ],
)
@pytest.mark.parametrize("path", [POLICY, POLICY.parent])
def test_a_link_or_a_file_at_the_policys_directory_is_refused(plant, path):
    """Or at its parent: what a link leads to is never given away."""
    site = installed()
    del site.host._lookup(path.parent).entries[path.name]
    plant(site.host, path)
    assert f"{path} is a link or a file" in site.failure()
    assert not {GIVE, CLOSE} & {call.argv for call in site.host.calls}


@pytest.mark.parametrize(
    "shape", [(0o755, 0, 0), (0o755, 10001, 10001), (0o777, 0, 0), (0o2700, 0, 0)]
)
def test_the_policys_parent_is_put_right_before_the_directory(shape):
    """Else another account could reach what web puts in the directory, or put
    a link in its place."""
    site = installed()
    shaped(site.host, POLICY.parent, *shape)
    shaped(site.host, POLICY, 0o755, 0, 0)
    assert site.again() == FIELDS
    calls = [call.argv for call in site.host.calls]
    assert [argv for argv in calls if argv in (GIVE, CLOSE)] == [CLOSE, GIVE]
    for host in site.host.reboots():
        assert host.stat(POLICY.parent) == ("dir", 0o700, 0, 0)
        assert host.stat(POLICY) == ("dir", 0o755, 10001, 10001)


@pytest.mark.parametrize("outcome", [Outcome(1, b"no such user"), Outcome(0)])
def test_a_policys_directory_that_stays_wrong_stops_the_run(outcome):
    """The program failed, or did nothing."""
    site = installed()
    shaped(site.host, POLICY, 0o755, 0, 0)
    site.ends[GIVE] = outcome
    said = site.failure()
    commands = f'"sudo chown 10001:10001 {POLICY}" and "sudo chmod 00755 {POLICY}"'
    assert ("status 1: no such user" if outcome.status else commands) in said
    site.ends.clear()
    assert site.again() == FIELDS
    assert site.tree() == WHOLE.tree()


@pytest.mark.parametrize(
    "argv",
    [
        (*GIVE[:-1], "/etc"),
        (*GIVE[:-1], "/etc/parishkit-stewardship"),
        (*CLOSE[:-1], "/etc"),
        (*GIVE, "/etc"),
        (*RULES[:-1], "FORWARD"),
        (FIREWALL, "-w", "5", "-F", "INPUT"),
        (S, "stop", NAME),
        (S, "restart", "docker.service"),
        (*ENABLE, "--now"),
        ("/usr/bin/bash", "-c", " ".join(RULES)),
    ],
)
def test_the_lock_holder_takes_no_other_call(argv):
    assert all(map(install_setup.holds, (RELOAD, ENABLE, RESTART, RULES, GIVE, CLOSE)))
    assert not install_setup.holds(argv)
