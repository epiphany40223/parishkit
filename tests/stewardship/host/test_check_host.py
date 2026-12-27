"""``parishkit-stewardship-update --check-host`` against the fake host
(tier L; HT-R-036, #3527).

The shared checks themselves are the shared tests'
(``tests/hosttools/test_platforms.py``). Here: each kind of need missing,
stopped, too old or unreadable, through the tool's own ``main``; what the
mode may call, and that it writes nothing; the entries of ``needs`` held
to what uses them; and the built zipapp, which carries the mode.
"""

import contextlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest
from hosttools.fakecosign import CACHE
from hosttools.fakecurl import scripted
from hosttools.test_platforms import (
    DEBIAN_STEPS,
    EVERY_FAMILYS_STEPS,
    RHEL_STEPS,
    Answers,
    answer,
    change,
    gone,
    kex,
    supported,
)
from hosttools.test_supervise import Fake

from parishkit.hosttools import build, platforms, releases
from parishkit.hosttools.layout import (
    OS_RELEASE_FALLBACK,
    SSHD,
    TIMEDATECTL,
    product_dirs,
)
from parishkit.hosttools.supervise import Call, Supervisor
from parishkit.stewardship.host import (
    needs,
    paths,
    programs,
    release,
    tools,
    update,
)

from .stewardshiphost import StewardshipHost
from .test_update import RUNNING, started

ROOT = Path(__file__).resolve().parents[3]
HOST_HALF = (ROOT / "tools/stewardship-upgrade-host.sh").read_text()
ENGINE = ("version", "--format", "{{.Server.Version}}")
COMPOSE = ("compose", "version", "--short")
RUNS = ("is-active", "docker.service")
VERSION = ("--version",)
# What each program the mode runs says on a healthy server.
SAID = {
    paths.SYSTEMCTL: {RUNS: answer("active\n")},
    paths.DOCKER: {ENGINE: answer("28.1.1\n"), COMPOSE: answer("v2.35.1\n")},
    paths.IPTABLES: {VERSION: answer("iptables v1.8.10 (nf_tables)\n")},
    paths.TIMEOUT: {VERSION: answer("timeout (GNU coreutils) 9.4\nCopyright\n")},
}
ASKED = ("docker", "docker compose", "jq", "flock", "iptables", "timeout", "curl")
LABELS = (*ASKED, "ss", "ip")
# How the update policy's lines begin (#3639).
POLICY_SAYS = "Update policy"


def server():
    """A server every check passes, where the updater was never set up
    and the site does not run: nothing of Stewardship's is on it."""
    host = StewardshipHost(call_check=programs.check_host)
    answers = {one.path: {} for one in needs.PROGRAMS}
    answers |= {path: dict(said) for path, said in SAID.items()}
    curl = host.programs[str(paths.CURL)]
    supported(host, answers, needs.ENDPOINTS)
    host.programs[str(paths.CURL)] = curl
    zone = answer("America/New_York\n")
    host.programs[str(TIMEDATECTL)].answers[platforms.ZONE_ASKED] = zone
    for directory in ("/run", "/var/log", paths.LIB_DIR.parent):
        host.plant_dir(directory)
    return host


def says(host, path, arguments, text, status=0):
    """Make the program at ``path`` answer ``arguments`` otherwise."""
    host.programs[str(path)].answers[arguments] = answer(text, status)


def check_host(host):
    """Run the mode; return its status and its lines, each check's by its
    name, having shown that it changed nothing: no log, no lock's file,
    nothing left open. The update policy's lines after them, which every
    run has, are ``policy_lines``'."""
    before = host.snapshot()
    status, out, errors = started(host, "--check-host", check=programs.check_host)
    assert errors == ""
    assert host.snapshot() == before and not host._handles
    checks, policy_said = out.split(POLICY_SAYS)
    assert policy_said
    *lines, last = checks.splitlines()
    found = {}
    for line in lines:
        verdict, rest = line.split(": ", 1)
        name = next(n for n in (*needs.ENDPOINTS, rest.split(": ")[0]) if n in rest)
        found[name] = (verdict, rest.removeprefix(f"{name}: "))
    return status, found, last


def policy_lines(host):
    """The update policy's lines, after its heading's first words."""
    _, out, _ = started(host, "--check-host", check=programs.check_host)
    return out.split(POLICY_SAYS)[1].splitlines()


def refused(found):
    """The names of the checks that refused."""
    return [name for name, (verdict, _) in found.items() if verdict == "refused"]


def test_a_healthy_server_passes_and_nothing_is_changed():
    host = server()
    status, found, last = check_host(host)
    assert (status, last) == (0, "Every check passed. Nothing was changed.")
    ours = (*LABELS, "Clock", *needs.ENDPOINTS)
    assert tuple(found)[-len(ours) :] == ours
    assert found["docker"] == ("ok", "docker 28.1.1")
    assert found["docker compose"] == ("ok", "docker compose 2.35.1")
    # Every call it made, whole: no more than its check lets through.
    lookups = {call.argv for call in host.calls if call.argv[0] != str(paths.CURL)}
    assert lookups == {
        ("/usr/bin/ssh", "-Q", "kex"),
        ("/usr/sbin/sshd", "-T"),
        ("/usr/bin/timedatectl", "show", "--property=NTPSynchronized", "--value"),
        # The default policy's window is in the server's zone (#3639).
        ("/usr/bin/timedatectl", "show", "--property=Timezone", "--value"),
        ("/usr/bin/systemctl", *RUNS),
        ("/usr/bin/docker", *ENGINE),
        ("/usr/bin/docker", *COMPOSE),
        ("/usr/sbin/iptables", "--version"),
        ("/usr/bin/timeout", "--version"),
    }
    asked = [call.argv for call in host.calls if call.argv[0] == str(paths.CURL)]
    assert [argv[-1] for argv in asked] == list(needs.ENDPOINTS)
    assert all("--head" in argv and "--location" not in argv for argv in asked)
    # But GNU's timeout by its other name, which Ubuntu 24.04 lacks (#3671).
    assert needs.on(host.durable()) == needs.NEEDS
    other = {programs.GNU_TIMEOUT_CALL}
    assert lookups | set(asked) == programs.HOST_CHECKS - other


def test_it_prints_stewardships_policy_where_the_updater_was_never_set_up():
    # #3639: the default installs updates, which a person is told here.
    heading, missing, plain, *settings, hold = policy_lines(server())
    path = "/etc/parishkit-stewardship/policy/update-policy.json"
    assert heading == ":"
    assert missing.startswith(f"There is no {path}; the default policy is used.")
    assert plain.startswith("This policy lets updates install by themselves")
    assert plain.split()[-1] in update.UNITS
    assert any("02:00 and 05:00 (time zone America/New_York)" in s for s in settings)
    assert hold == "  Campaign hold: off"


@pytest.mark.parametrize("uid", [0, paths.ACCOUNT_UID])
def test_its_policy_file_is_roots_or_the_portals(uid):
    # #3214: the directory given to the portal, the file still a person's.
    host = server()
    directory = update.POLICY.path.parent
    host.plant_dir(directory.parent)
    host.plant_dir(directory, mode=0o755, uid=paths.ACCOUNT_UID)
    window = {"start": "01:00", "end": "04:00", "time_zone": "America/New_York"}
    fields = {"format": 1, "check": True, "install": True, "cadence": "daily"}
    fields |= {"window": window, "deferral_days": 5, "campaign_hold": True}
    data = json.dumps(fields).encode()
    host.plant(update.POLICY.path, data, mode=0o644, uid=uid)
    heading, *lines = policy_lines(host)
    assert heading == f" (from {update.POLICY.path}):"
    assert "  Wait after a release is published: 5 days" in "\n".join(lines)
    assert lines[-1] == "  Campaign hold: on"


def test_a_policy_file_of_another_owner_is_damaged_and_never_refuses():
    host = server()
    host.plant(update.POLICY.path, b"{}\n", mode=0o644, uid=1000)
    _, warning, fix, plain, *_ = policy_lines(host)
    assert warning.startswith(f"warning: {update.POLICY.path} cannot be used: ")
    assert "belongs to user 1000, not root or user 10001" in warning
    assert fix.startswith("To fix this, ")
    assert plain.startswith("Until then, the updater's timer may only look")
    assert check_host(host)[0] == 0


# Each case: what it changes on a healthy server, the checks that then
# refuse, and words the first one's text must have.
CASES = {
    "no Docker at all": (
        lambda host: gone(host, paths.DOCKER),
        ["docker", "docker compose"],
        "/usr/bin/docker is not installed. Stewardship runs in Docker. Install the",
    ),
    "a Docker that runs but does not answer": (
        lambda host: says(host, paths.DOCKER, ENGINE, "Cannot connect\n", 1),
        ["docker"],
        "(docker exited with status 1: Cannot connect). Stewardship runs in Docker. "
        "Its log may say why: sudo journalctl --unit docker.service.",
    ),
    # 23.0.11 has the fix, but cannot start the services (#3560).
    "a Docker with the fix but without start_interval": (
        lambda host: says(host, paths.DOCKER, ENGINE, "23.0.11\n"),
        ["docker"],
        "docker is 23.0.11, but Docker Engine 26.0.0 or newer (or 25.0.5 or a later "
        "25) is needed. Stewardship runs in Docker. Upgrade the docker-ce or "
        "docker.io package.",
    ),
    "a pre-release of the fix": (
        lambda host: says(host, paths.DOCKER, ENGINE, "26.0.0-rc2\n"),
        ["docker"],
        "docker answered 26.0.0-rc2, but Docker Engine 26.0.0",
    ),
    "no Compose plugin": (
        lambda host: says(
            host,
            paths.DOCKER,
            COMPOSE,
            "docker: 'compose' is not a docker command\n",
            1,
        ),
        ["docker compose"],
        "Install the docker-compose-plugin (with docker-ce) or docker-compose-v2",
    ),
    "a Compose that reads start_interval but drops it": (
        lambda host: says(host, paths.DOCKER, COMPOSE, "2.23.3\n"),
        ["docker compose"],
        "docker compose is 2.23.3, but Docker Compose 2.24.0 or newer is needed",
    ),
    "an iptables that does not start": (
        lambda host: says(host, paths.IPTABLES, VERSION, "", 127),
        ["iptables"],
        "Install the iptables package, or reinstall it if it is there.",
    ),
    "a timeout that is not GNU's": (
        lambda host: says(host, paths.TIMEOUT, VERSION, "timeout (uutils) 0.2\n"),
        ["timeout"],
        "timeout answered timeout (uutils) 0.2, but GNU's timeout is needed",
    ),
    "no jq": (
        lambda host: gone(host, paths.JQ),
        ["jq"],
        "/usr/bin/jq is not installed. An update reads Docker's answers with it. "
        "Install the jq package.",
    ),
    "Google out of reach": (
        lambda host: host.curl.defaults.update(
            {"https://www.googleapis.com/": scripted(7, b"", b"000")}
        ),
        ["https://www.googleapis.com/"],
        "could not connect",
    ),
    # Docker beside Podman (P-14).
    "Sync on the server": (
        lambda host: host.plant_dir(product_dirs("sync")[0]),
        ["Other products"],
        "Sync runs on podman",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_each_need_not_met_is_refused_and_the_rest_still_checked(case):
    change, names, words = CASES[case]
    host = server()
    change(host)
    status, found, last = check_host(host)
    assert (status, refused(found)) == (1, names)
    assert words in found[names[0]][1]
    assert last.startswith(f"{len(names)} of {len(found)} checks refused this host.")


GNUS = "timeout (GNU coreutils) 9.7\n"
UUTILS = "timeout (uutils coreutils) 0.10.0\n"
REFUSES_UUTILS = (
    "timeout answered timeout (uutils coreutils) 0.10.0, but GNU's timeout is "
    "needed. An update uses it to stop a step that takes too long. Install a "
    "released version of the {} package."
)


@pytest.mark.parametrize(
    ("release", "timeout", "gnutimeout", "asked", "found"),
    [
        # Ubuntu 24.04: the call, result and words from before #3671.
        ("24.04", GNUS, None, "timeout", ("ok", GNUS.strip())),
        (
            "24.04",
            None,
            None,
            None,
            (
                "refused",
                "/usr/bin/timeout is not "
                "installed. An update uses it to stop a step that takes too long. "
                "Install the coreutils package.",
            ),
        ),
        (
            "24.04",
            UUTILS,
            None,
            "timeout",
            ("refused", REFUSES_UUTILS.format("coreutils")),
        ),
        # 26.04, as Ubuntu ships it; without GNU's; with one that is not.
        ("26.04", UUTILS, GNUS, "gnutimeout", ("ok", GNUS.strip())),
        (
            "26.04",
            UUTILS,
            None,
            "timeout",
            ("refused", REFUSES_UUTILS.format("gnu-coreutils")),
        ),
        (
            "26.04",
            GNUS,
            UUTILS,
            "gnutimeout",
            ("refused", "gnu" + REFUSES_UUTILS.format("gnu-coreutils")),
        ),
    ],
)
def test_the_timeout_asked_is_the_one_the_host_half_would_run(
    release, timeout, gnutimeout, asked, found
):
    """#3671: only the one it would run is asked, and it must be GNU's."""
    host = server()
    change(host, OS_RELEASE_FALLBACK, f'ID=ubuntu\nVERSION_ID="{release}"\n'.encode())
    gone(host, paths.TIMEOUT)
    for path, said in ((paths.TIMEOUT, timeout), (paths.GNU_TIMEOUT, gnutimeout)):
        if said is not None:
            host.plant(path, b"\x7fELF", mode=0o755)
            host.programs[str(path)] = Answers({VERSION: answer(said)})
    _, checks, _ = check_host(host)
    name = asked or "timeout"
    assert checks[name] == found
    assert sum("timeout" in check for check in checks) == 1
    calls = [call.argv for call in host.calls if "timeout" in call.argv[0]]
    assert calls == ([(f"/usr/bin/{asked}", "--version")] if asked else [])


def test_the_host_half_chooses_between_the_same_two_timeouts():
    chosen = re.findall(
        r"(?m)^timeout_cmd=\$\(command -v (\S+) \|\| echo (\S+)\)$", HOST_HALF
    )
    assert chosen == [(paths.GNU_TIMEOUT.name, paths.TIMEOUT.name)]


def test_a_stopped_docker_is_never_asked_anything():
    # Any docker command can start it through its socket, and the site too.
    host = server()
    says(host, paths.SYSTEMCTL, RUNS, "inactive\n", 3)
    status, found, _ = check_host(host)
    assert (status, refused(found)) == (1, ["docker", "docker compose"])
    for name in refused(found):
        assert found[name][1].startswith(
            "docker is not running (docker.service is inactive). "
        )
        assert "Start it (sudo systemctl start docker.service)" in found[name][1]
    assert str(paths.DOCKER) not in {call.argv[0] for call in host.calls}


def test_advice_to_change_dockers_version_says_that_it_stops_the_site():
    host = server()
    says(host, paths.DOCKER, ENGINE, "24.0.9\n")
    _, found, _ = check_host(host)
    assert "stops the site for a while" in found["docker"][1]
    guide, title = "stewardship-backup-runbook.md", "Upgrading Docker Engine"
    assert f'"{title}" in docs/guides/{guide}' in found["docker"][1]
    assert f"# {title}\n" in (ROOT / "docs/guides" / guide).read_text()


@pytest.mark.parametrize(
    ("answer", "version"),
    # The oldest that will do, and Ubuntu's.
    [("2.24.0", "2.24.0"), ("2.37.1+ds1-0ubuntu2~24.04.1", "2.37.1")],
)
def test_an_installed_server_with_a_good_compose_passes(answer, version):
    host = server()
    for directory in product_dirs("stewardship"):
        host.plant_dir(directory)
    says(host, paths.DOCKER, COMPOSE, f"{answer}\n")
    status, found, _ = check_host(host)
    assert (status, found["Other products"][0]) == (0, "ok")
    assert found["docker compose"] == ("ok", f"docker compose {version}")


def test_a_warning_alone_passes():
    host = server()
    host.plant("/sys/fs/selinux/enforce", b"0", mode=0o644)
    status, found, last = check_host(host)
    assert status == 0 and found["SELinux"][0] == "warning"
    assert last == "Every check passed, 1 with a warning. Nothing was changed."


@pytest.mark.parametrize(
    ("content", "steps"),
    [
        # In the supported set but not Stewardship's releases: the host's
        # family's steps alone, as before the other rows joined (#3611).
        (b'ID=ubuntu\nVERSION_ID="26.04"\n', DEBIAN_STEPS),
        (b'ID="rhel"\nVERSION_ID="10.1"\n', RHEL_STEPS),
        # In no row of it: every family's.
        (b"ID=examplix\nVERSION_ID=9\n", EVERY_FAMILYS_STEPS),
    ],
)
def test_on_a_release_it_does_not_support_its_steps_are_the_hosts_familys(
    content, steps
):
    host = server()
    change(host, OS_RELEASE_FALLBACK, content)
    host.plant("/sys/fs/selinux/enforce", b"1\n", mode=0o644)
    kex(host, SSHD, "Missing privilege separation directory", 255)
    status, found, _ = check_host(host)
    assert status == 1
    assert refused(found)[:3] == ["Release", "SELinux", "Post-quantum SSH"]
    assert "built and tested for Ubuntu 24.04 only" in found["Release"][1]
    text = found["SELinux"][1] + " " + found["Post-quantum SSH"][1]
    for words in steps:
        assert words in text


def test_its_releases_hold_nothing_still_to_confirm():
    # A release whose end is an estimate (Debian 13's) or whose row is
    # still to confirm on a real image would be said as if it were firm
    # (the supported set and the end-of-support warning print its date):
    # adding one to Stewardship's releases must be a change to this test.
    assert needs.NEEDS.releases == (platforms.UBUNTU_2404,)
    assert all(not release.unconfirmed for release in needs.NEEDS.releases)


def test_it_is_given_alone():
    host = server()
    status, out, errors = started(host, "--check-host", "--now")
    assert (status, out, host.calls) == (64, "", [])
    assert "--check-host takes no other argument" in errors


@pytest.mark.parametrize(
    "argv",
    [
        ("/usr/bin/systemctl", "start", "docker.service"),
        ("/usr/bin/docker", "compose", "up", "--detach"),
        ("/usr/bin/docker", *ENGINE, "more"),
        (str(paths.CURL), "-q", needs.ENDPOINTS[0]),
        (*platforms.ZONE_CALL, "--all"),
        (str(TIMEDATECTL), "set-timezone", "UTC"),
    ],
)
def test_its_check_refuses_every_call_but_the_platform_checks(argv):
    with pytest.raises(programs.Unsafe, match="not a call the check of this host"):
        programs.check_host(Call("x", argv, 5, 1))


def test_its_check_refuses_its_own_calls_given_anything_more():
    given = ({"env": (("DOCKER_HOST", "x"),)}, {"program_fd": 9}, {"locks": (5,)})
    for argv in (("/usr/bin/docker", *ENGINE), platforms.ZONE_CALL):
        programs.check_host(Call("x", argv, 5, 1))
        for more in given:
            with pytest.raises(programs.Unsafe):
                programs.check_host(Call("x", argv, 5, 1, **more))


def test_no_other_mode_gains_a_program_by_it():
    for argv in programs.HOST_CHECKS:
        if argv[0] != str(paths.CURL):
            with pytest.raises(programs.Unsafe, match="runs only"):
                programs.check(Call("x", argv, 5, 1))


def test_dockers_floors_and_form_of_a_version_are_the_host_halfs():
    # engine_fixed, read as text: its newest floor, each older series'
    # patch, and the form of a version it takes.
    body = HOST_HALF.split("\nengine_fixed() {\n")[1].split("\n}\n")[0]
    (newest,) = re.findall(r'"\$major" -ge (\d+) \]; then return 0', body)
    older = re.findall(
        r'(\d+)\) \[ "\$minor" -gt 0 \] \|\| \[ "\$patch" -ge (\d+) \]', body
    )
    floors = ((int(newest), 0, 0), *((int(m), 0, int(p)) for m, p in older))
    assert floors == needs.DOCKER_FLOORS
    # It has no other case than those, but the one that refuses the rest.
    assert body.count(";;") == len(older) + 1 and " *) return 1 ;;" in body
    (form,) = re.findall(r"\$1 =~ \^(\S+)\$ \]\]", body)
    ours = needs.DOCKER_VERSION
    assert re.sub(r"[()]|\?:", "", ours) == re.sub(r"[()]", "", form)
    for program in needs.PROGRAMS:
        for floor in program.floors:
            assert ".".join(str(part) for part in floor) in program.wanted


def test_composes_floor_and_form_of_a_version_are_the_host_halfs():
    # compose_new_enough, read as text. It compares no patch number, so the
    # floor's must be 0.
    body = HOST_HALF.split("\ncompose_new_enough() {\n")[1].split("\n}\n")[0]
    newer, same, minor = re.findall(
        r'\[ "\$\{BASH_REMATCH\[[12]\]\}" (-\w\w \d+) \]', body
    )
    (compose,) = (one for one in needs.PROGRAMS if one.label == "docker compose")
    ((major, least, patch),) = compose.floors
    assert (newer, same, minor) == (f"-gt {major}", f"-eq {major}", f"-ge {least}")
    assert patch == 0
    (form,) = re.findall(r"\$1 =~ \^(\S+)\$ \]\]", body)
    assert re.sub(r"[()]|\?:", "", compose.pattern) == re.sub(r"[()]", "", form)
    # What it says is needed is what the updater says.
    assert f"will not do: {major}.{least}.{patch} or later is needed." in HOST_HALF


# How the host half runs each program: the call itself, since its messages
# name most of them too.
HOST_HALF_RUNS = {
    "docker": "docker version --format '{{.Server.Version}}') ||",
    "docker compose": 'dc=(docker compose -f "$compose" ',
    "jq": "$(jq -r ",
    "flock": 'flock -E 75 -w "$limit" 9 ||',
    "iptables": " iptables -w 5 -S INPUT); then",
    "timeout": " || echo timeout)",
    "curl": "$(curl -",
    "ss": " ss -Htlnu); then",
    "ip": "$(ip -4 route show) ||",
}


def test_every_program_is_one_the_host_half_runs():
    code = re.sub(r"(?m)^\s*#.*$", "", HOST_HALF)
    assert tuple(HOST_HALF_RUNS) == LABELS == tuple(p.label for p in needs.PROGRAMS)
    for label, call in HOST_HALF_RUNS.items():
        assert call in code, label


def source(name):
    """The text of one of Stewardship's modules."""
    return (ROOT / "src/parishkit/stewardship" / name).read_text()


def test_every_host_named_elsewhere_that_an_update_reaches_is_an_endpoint():
    # What no test holds: the two redirect targets and Docker Hub's hosts,
    # which nothing else in the repository names.
    host_of = re.compile(r"https://([^/]+)/")
    urls = [releases.LIST_URL, releases.ASSET_URL, release.PINNED.url("amd64")]
    urls += [f"https://{release.REPOSITORY}/", f"https://{CACHE[2]}/"]
    # The backup's off-site copy, and its tokens.
    urls += re.findall(r'^(?:API|UPLOAD) = "(.+)"$', source("backup_drive.py"), re.M)
    urls += re.findall(
        r'^GOOGLE_TOKEN_URI = "(.+)"$',
        source("accounts/integration_candidates.py"),
        re.M,
    )
    assert len(urls) == 8
    named = [host_of.match(url)[1] for url in needs.ENDPOINTS]
    assert {host_of.match(url)[1] for url in urls} <= set(named)
    assert len(named) == len(set(named))
    # The images Stewardship pins beside its own are Docker Hub's: none
    # names a registry (a first part with a dot or a port).
    topology = source("runtime_topology.py")
    images = re.findall(
        r'^(?:POSTGRES|VALKEY|CADDY)_IMAGE = \(\n +"([^"]+)@', topology, re.M
    )
    assert len(images) == 3
    for image in images:
        first, slash, _ = image.partition("/")
        assert not (slash and re.search("[.:]", first)), image


@contextlib.contextmanager
def coverage_paused():
    """Stop coverage measurement while code runs from the built archive.

    CI measures coverage by package name, so modules imported from the
    zipapp would be recorded under the archive's temporary path, and CI's
    combine step refuses any measured file outside the checkout (it guards
    against aliased sources). The archive's modules are the repository's
    own, already measured by the other tests.
    """
    try:
        import coverage
    except ImportError:
        yield
        return
    current = coverage.Coverage.current()
    if current is None:
        yield
        return
    current.stop()
    try:
        yield
    finally:
        current.start()


def test_the_built_zipapp_carries_the_mode_and_runs_it(tmp_path):
    # Every module imported from the archive, by its own launcher, then
    # the mode run over the fake host: one the zipapp lacks would fail.
    tool = tools.TOOLS["parishkit-stewardship-update"]
    path = tmp_path / tool.name
    path.write_bytes(build.zipapp(tool, RUNNING, ROOT / "src", 0))
    main = zipfile.ZipFile(path).read("__main__.py")
    launcher = {"__name__": "launcher"}
    exec(compile(main, "__main__.py", "exec"), launcher)
    host, out = server(), io.StringIO()
    # The fake host raises the repository's own ``durable.Untrusted``, which
    # the archive's modules do not know: the walk to the policy must pass.
    host.plant_dir(product_dirs("stewardship")[1])

    def machine(check, held):
        """``entry.machine``: the fake host, under the archive's check."""
        host.call_check = check
        return host, Supervisor(Fake(), None, held=held)

    ours = [name for name in sys.modules if name.split(".")[0] == "parishkit"]
    assert set(tool.modules) <= set(ours)  # so each is put back after
    with coverage_paused(), pytest.MonkeyPatch.context() as patched:
        for name in ours:
            patched.delitem(sys.modules, name)
        patched.setattr(sys, "path", [str(path), *sys.path])
        patched.setattr(sys, "argv", [tool.name, "--check-host"])
        patched.setattr(sys, "stdout", out)
        entry = launcher["importlib"].import_module("parishkit.hosttools.entry")
        patched.setattr(entry, "start", lambda: None)
        patched.setattr(entry, "machine", machine)
        status = launcher["launch"](tool.modules, tool.entry, RUNNING)
        loaded = {
            name: module.__file__
            for name, module in sys.modules.items()
            if name.split(".")[0] == "parishkit"
        }
    # Nothing came from the repository instead.
    assert set(tool.modules) <= set(loaded)
    assert all(file.startswith(f"{path}/") for file in loaded.values()), loaded
    checks, policy_said = out.getvalue().split(POLICY_SAYS)
    assert (status, checks.splitlines()[-1]) == (
        0,
        "Every check passed. Nothing was changed.",
    )
    assert "the default policy is used" in policy_said
