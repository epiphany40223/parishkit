"""The host files the Sync image ships for the installer and updater (#2225).

deploy/sync/host/ holds the Podman quadlets. The image copies them, with
deploy/sync/Caddyfile, into /usr/local/share/parishkit-sync/host/. The
installer and updater (#2226) copy them out of the verified image, fill in
the placeholders and install the quadlets in /etc/containers/systemd/ (and
the Caddyfile in /etc/parishkit-sync/). These tests
keep the units in step with deploy/sync/smoke.sh, which CI and the release
run: the same hardening, the same mounts, and only Caddy publishing
ports. They also keep the health checks and restart limits safe.
"""

import re
import shlex
import subprocess
from collections import defaultdict
from pathlib import Path

import pytest

from parishkit.sync import healthcheck, runtime

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy" / "sync"
HOST = DEPLOY / "host"
SMOKE = DEPLOY / "smoke.sh"
PLACEHOLDERS = {"@SYNC_IMAGE@", "@CADDY_IMAGE@", "@SYNC_HOST@"}
UNITS = {
    "parishkit-sync.network",
    "parishkit-sync-data.volume",
    "parishkit-sync-static.volume",
    "parishkit-sync-caddy-data.volume",
    "parishkit-sync-caddy-config.volume",
    "parishkit-sync.container",
    "parishkit-sync-caddy.container",
}
# Each hardening key of a [Container] section, and the run flags it stands
# for in smoke.sh.
HARDENING = {
    ("DropCapability", "all"): ["--cap-drop", "ALL"],
    ("AddCapability", "NET_BIND_SERVICE"): ["--cap-add", "NET_BIND_SERVICE"],
    ("NoNewPrivileges", "true"): ["--security-opt", "no-new-privileges"],
    ("ReadOnly", "true"): ["--read-only"],
    ("Tmpfs", "/tmp"): ["--tmpfs", "/tmp"],
}
HARDENING_KEYS = {key for key, _ in HARDENING}


def unit(name):
    """A unit file's settings, as {section: {key: [values in order]}}.

    systemd and quadlet allow a key more than once (Volume=, PublishPort=),
    so each key keeps every value.
    """
    sections = defaultdict(lambda: defaultdict(list))
    section = None
    for line in (HOST / name).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = line.strip("[]")
            continue
        key, _, value = line.partition("=")
        sections[section][key].append(value)
    return sections


def smoke_array(name):
    """A bash array assigned in smoke.sh, such as HARDENED, as its words."""
    (body,) = re.findall(rf"^{name}=\((.*?)\)$", SMOKE.read_text(), re.M | re.S)
    return shlex.split(body)


def hardening(container):
    """The run flags a [Container] section's hardening keys stand for."""
    flags = []
    for key, values in container.items():
        if key in HARDENING_KEYS:
            for value in values:
                flags += HARDENING[(key, value)]
    return flags


def pairs(flags):
    """Run flags as a set of (flag, argument) pairs, so order doesn't matter."""
    words = iter(flags)
    out = set()
    for word in words:
        takes = word in {"--cap-drop", "--cap-add", "--security-opt", "--tmpfs"}
        out.add((word, next(words) if takes else None))
    return out


def committed_host_files():
    """The committed (or staged) files in deploy/sync/host/: what a clean
    checkout builds from. An untracked stray in a working tree is not one,
    and the image's ignore file keeps it out of the build."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "deploy/sync/host"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [Path(path) for path in out.split()]


def test_the_host_files_are_exactly_the_units():
    """Nothing else lands in /etc/containers/systemd/ by accident."""
    assert {path.name for path in committed_host_files()} == UNITS


@pytest.mark.parametrize(
    ("name", "array"),
    [
        ("parishkit-sync.container", "HARDENED"),
        ("parishkit-sync-caddy.container", "CADDY_HARDENED"),
    ],
)
def test_each_container_is_hardened_exactly_as_the_smoke_test_runs_it(name, array):
    """The quadlet's hardening is the smoke test's flags, no more and no
    fewer, so what CI and the release prove is what the VM runs (#2225's
    comment of 2026-12-01: --tmpfs /tmp is needed with --read-only)."""
    container = unit(name)["Container"]
    assert pairs(hardening(container)) == pairs(smoke_array(array))
    assert ("--tmpfs", "/tmp") in pairs(smoke_array(array))


def smoke_run(name):
    """smoke.sh's ``run -d`` command for a server (sync or caddy), as one line."""
    text = re.sub(r"\\\n\s*", " ", SMOKE.read_text())
    marker = f'run -d --name "$TAG-{name}"'
    (found,) = [line for line in text.splitlines() if marker in line]
    return found


def test_the_smoke_test_runs_each_server_with_its_hardening():
    """The arrays compared above are what smoke.sh actually runs the two
    servers with, so CI and the release prove the hardening the VM runs."""
    assert '"${HARDENED[@]}"' in smoke_run("sync")
    assert '"${CADDY_HARDENED[@]}"' in smoke_run("caddy")
    assert "HARDENED" not in smoke_run("caddy").replace("CADDY_HARDENED", "")


def test_the_smoke_test_reads_health_settings_from_the_units():
    """smoke.sh takes each container's HealthCmd and HealthTimeout from its
    unit file rather than keeping copies of its own."""
    text = SMOKE.read_text()
    assert 'value=$(sed -n "s/^$2=//p" "$HERE/host/$1")' in text
    assert 'check=$(unit_value "$unit" HealthCmd)' in text
    assert 'limit=$(unit_value "$unit" HealthTimeout)' in text


def test_the_smoke_test_runs_each_check_in_its_container_within_its_timeout():
    """Each unit's check runs in that unit's running container, bounded by
    its HealthTimeout as Podman bounds it, so a check that fails or is too
    slow fails CI and the release rather than a VM."""
    text = SMOKE.read_text()
    assert '"parishkit-sync.container:$TAG-sync"' in text
    assert '"parishkit-sync-caddy.container:$TAG-caddy"' in text
    assert 'limited "$unit\'s health check ($check)" "${limit%s}"' in text
    assert '"$RT" exec "${pair#*:}" sh -c "$check"' in text


def test_the_smoke_test_checks_caddy_stopped_after_the_passing_checks():
    """Caddy's check is also run against a stopped Caddy (its behaviour is
    tested in test_image.py), once, after the checks that must pass."""
    text = SMOKE.read_text()
    call = "\ncaddy_check_fails_when_stopped\n"
    assert text.count(call) == 1
    assert text.index(call) > text.index('"$RT" exec "${pair#*:}" sh -c "$check"')


def test_the_smoke_test_reads_syncs_log_on_its_own_before_searching_it():
    """Sync's log is read by its own bounded call, so a read that fails
    fails the run; only then is it searched for a refused host."""
    text = SMOKE.read_text()
    read = '"$RT" logs "$TAG-sync" >"$WORK/sync.log" 2>&1'
    (line,) = [line for line in text.splitlines() if read in line]
    assert line.startswith('limited "reading Sync\'s log"')
    assert (
        "if grep -i 'DisallowedHost\\|Invalid HTTP_HOST' \"$WORK/sync.log\"; then"
        in text
    )
    assert '"$RT" logs "$TAG-sync" 2>&1 |' not in text


def test_the_containers_use_only_known_keys():
    """A key added to a unit is a decision this test makes visible: a new
    option (another capability, a host mount) must be added here too."""
    common = {
        "ContainerName",
        "Image",
        "Pull",
        "Network",
        "Volume",
        "HealthCmd",
        "HealthInterval",
        "HealthTimeout",
        "HealthRetries",
        "HealthStartPeriod",
        "HealthOnFailure",
    }
    sync = unit("parishkit-sync.container")
    caddy = unit("parishkit-sync-caddy.container")
    assert set(sync["Container"]) == (
        common | (HARDENING_KEYS - {"AddCapability"}) | {"PodmanArgs"}
    )
    assert sync["Container"]["PodmanArgs"] == ["--stop-timeout=30"]
    assert set(caddy["Container"]) == (
        common | HARDENING_KEYS | {"PublishPort", "Environment"}
    )
    # The other sections too: an ExecStartPre= or a new dependency is a
    # decision as much as a new container option.
    for sections in (sync, caddy):
        assert set(sections) == {"Unit", "Container", "Service", "Install"}
        assert set(sections["Unit"]) == {
            *("Description", "Wants", "After", "ConditionPathExists")
        }
        assert set(sections["Service"]) - {"CPUWeight"} == {
            "Restart",
            "RestartSec",
            "RestartSteps",
            "RestartMaxDelaySec",
            "TimeoutStartSec",
            "TimeoutStopSec",
        }
        assert set(sections["Install"]) == {"WantedBy"}


def test_sync_stays_usable_when_caddy_is_busy():
    """Caddy has half of systemd's default weight, 100, which Sync keeps."""
    caddy = unit("parishkit-sync-caddy.container")["Service"]
    assert caddy["CPUWeight"] == ["50"]
    assert "CPUWeight" not in unit("parishkit-sync.container")["Service"]


def test_only_caddy_publishes_ports_and_only_over_tcp():
    """Sync's gunicorn is reachable on the private network only. Caddy
    publishes 80 and 443 over TCP; HTTP/3 is off (the Caddyfile), so
    nothing listens on UDP."""
    sync = unit("parishkit-sync.container")["Container"]
    caddy = unit("parishkit-sync-caddy.container")["Container"]
    assert "PublishPort" not in sync
    assert caddy["PublishPort"] == ["80:80", "443:443"]
    assert not [
        line
        for line in (HOST / "parishkit-sync-caddy.container").read_text().splitlines()
        if "udp" in line.lower() and not line.startswith("#")
    ]


def test_the_images_are_placeholders_run_by_digest_and_never_pulled():
    """The installer fills in the verified digests; nothing pulls at start,
    so what runs is exactly what was verified."""
    sync = unit("parishkit-sync.container")["Container"]
    caddy = unit("parishkit-sync-caddy.container")["Container"]
    assert sync["Image"] == ["@SYNC_IMAGE@"] and caddy["Image"] == ["@CADDY_IMAGE@"]
    assert sync["Pull"] == ["never"] and caddy["Pull"] == ["never"]


def test_the_only_placeholders_are_the_ones_the_installer_fills():
    """An unknown @NAME@ would reach systemd unfilled."""
    found = set()
    for name in UNITS:
        found |= set(re.findall(r"@[A-Z_]+@", (HOST / name).read_text()))
    assert found == PLACEHOLDERS


def test_sync_mounts_what_the_smoke_test_mounts_with_the_keyring_read_only():
    """The data and static volumes, the bootstrap file, the keyring and what the
    updater says, at the smoke test's paths; the last three read-only."""
    volumes = unit("parishkit-sync.container")["Container"]["Volume"]
    assert volumes == [
        "parishkit-sync-data.volume:/parishkit/sync",
        "parishkit-sync-static.volume:/parishkit/sync/static",
        "/etc/parishkit-sync/sync.yaml:/parishkit/config/sync.yaml:ro",
        "/etc/parishkit-sync/keys:/parishkit/credentials/sync-keys:ro",
        "/var/lib/parishkit-sync/status:/parishkit/updates:ro",
    ]
    smoke = SMOKE.read_text()
    for target in (
        ':/parishkit/sync"',
        ':/parishkit/sync/static"',
        ':/parishkit/config/sync.yaml:ro"',
        ':/parishkit/credentials/sync-keys:ro"',
        ':/parishkit/updates:ro"',
    ):
        assert target in smoke, target


def test_caddy_mounts_and_upstream_match_the_smoke_test():
    """The Caddyfile and static files read-only, its own two volumes, and
    Sync reached by its container name on the private network."""
    caddy = unit("parishkit-sync-caddy.container")["Container"]
    assert caddy["Volume"] == [
        "/etc/parishkit-sync/Caddyfile:/etc/caddy/Caddyfile:ro",
        "parishkit-sync-static.volume:/srv/static:ro",
        "parishkit-sync-caddy-data.volume:/data",
        "parishkit-sync-caddy-config.volume:/config",
    ]
    smoke = SMOKE.read_text()
    for target in (
        ':/etc/caddy/Caddyfile:ro"',
        ':/srv/static:ro"',
        '-caddy-data:/data"',
        '-caddy-config:/config"',
    ):
        assert target in smoke, target
    # Caddy reaches Sync by the unit's container name, and the smoke test
    # reaches it by the same name (an alias on its own network), so CI and
    # the release prove the upstream the VM uses.
    (sync_name,) = unit("parishkit-sync.container")["Container"]["ContainerName"]
    # The port is the one Sync binds by default (runtime.DEFAULT_BIND),
    # which the units rely on, not a copy that could drift from it.
    port = healthcheck.address(runtime.DEFAULT_BIND)[1]
    assert caddy["Environment"] == [
        "SYNC_HOST=@SYNC_HOST@",
        f"SYNC_UPSTREAM={sync_name}:{port}",
    ]
    assert f"--network-alias {sync_name} " in smoke_run("sync")
    assert f"-e SYNC_UPSTREAM={sync_name}:{port} " in smoke_run("caddy")


def test_every_referenced_unit_exists_and_names_its_object():
    """Each .volume and .network a container uses is a host file whose
    VolumeName or NetworkName is the file's own name, so the updater
    (#2226) and the documentation can name the objects."""
    for name in ("parishkit-sync.container", "parishkit-sync-caddy.container"):
        container = unit(name)["Container"]
        refs = [v.split(":")[0] for v in container["Volume"] if not v.startswith("/")]
        refs += container["Network"]
        for ref in refs:
            assert ref in UNITS, ref
    for name in UNITS - {"parishkit-sync.container", "parishkit-sync-caddy.container"}:
        stem, kind = name.rsplit(".", 1)
        key = {"volume": "VolumeName", "network": "NetworkName"}[kind]
        assert unit(name)[kind.capitalize()][key] == [stem]


def test_caddys_health_check_runs_no_tls_client():
    """A plain HTTP request with busybox nc, which needs Caddy to answer
    (a bare TCP connect passes for a hung Caddy). The Administrator's
    acceptance of Caddy findings (reasons under #2497) may rest on nothing
    that links OpenSSL or zlib running in the Caddy container. The image
    does contain curl, busybox wget (which runs ssl_client for HTTPS) and
    ssl_client, so the check must use none of them, nor any TLS client."""
    (command,) = unit("parishkit-sync-caddy.container")["Container"]["HealthCmd"]
    assert command == (
        "(echo GET / HTTP/1.0; echo) | nc -w 3 127.0.0.1 80 | grep -q ^HTTP/"
    )
    # Nothing systemd would expand in ExecStart, where quadlet puts it.
    assert "$" not in command and "%" not in command and "\\" not in command
    for word in ("curl", "wget", "ssl_client", "openssl", "https"):
        assert word not in command


def test_syncs_health_check_is_the_liveness_module():
    """Plain HTTP inside the container, and no Django start-up every
    minute (the module reads only the bootstrap file)."""
    (command,) = unit("parishkit-sync.container")["Container"]["HealthCmd"]
    assert command == "python3 -m parishkit.sync.healthcheck"
    assert (ROOT / "src/parishkit/sync/healthcheck.py").is_file()


def seconds(text):
    """A systemd or Podman duration such as 60s or 10min, in seconds."""
    number, suffix = re.fullmatch(r"(\d+)(s|min)", text).groups()
    return int(number) * (60 if suffix == "min" else 1)


@pytest.mark.parametrize(
    "name", ["parishkit-sync.container", "parishkit-sync-caddy.container"]
)
def test_a_failing_container_never_restarts_in_a_tight_loop(name):
    """A health check that always fails kills the container only after the
    start period and three failed checks a minute apart. systemd's restart
    delay starts at 10 seconds and grows with each automatic restart, up to
    2 minutes, so even a container that exits at once soon restarts at
    most every 2 minutes. systemd counts the restarts until the unit is
    next started by hand (as the installer and updater do), not per
    incident."""
    sections = unit(name)
    container, service = sections["Container"], sections["Service"]
    assert container["HealthOnFailure"] == ["kill"]
    assert seconds(container["HealthStartPeriod"][0]) >= 60
    assert seconds(container["HealthInterval"][0]) >= 60
    assert int(container["HealthRetries"][0]) >= 3
    # Whole seconds, as smoke.sh reads it for its own limit ("10s" -> 10).
    assert re.fullmatch(r"[0-9]+s", container["HealthTimeout"][0])
    assert seconds(container["HealthTimeout"][0]) < seconds(
        container["HealthInterval"][0]
    )
    assert service["Restart"] == ["always"]
    assert seconds(service["RestartSec"][0]) >= 10
    assert int(service["RestartSteps"][0]) >= 1
    # Not long either: systemd never lets the count decay, so a long-lived
    # host's later restarts all wait the ceiling.
    assert 60 <= seconds(service["RestartMaxDelaySec"][0]) <= 300
    assert sections["Install"]["WantedBy"] == ["multi-user.target"]


def test_the_image_ships_the_host_files():
    """The final stage copies the Caddyfile and the host directory as root's
    files (before USER), and the ignore file admits exactly those."""
    dockerfile = (DEPLOY / "Dockerfile").read_text().splitlines()
    copy = (
        "COPY deploy/sync/Caddyfile deploy/sync/host/"
        " /usr/local/share/parishkit-sync/host/"
    )
    assert copy in dockerfile
    # The host command, built in the builder stage, joins them (#2225).
    command = (
        "COPY --from=build /host/parishkit-sync"
        " /usr/local/share/parishkit-sync/host/parishkit-sync"
    )
    # The updater is beside them (#2226): what installs them refuses a file
    # in their directory that it does not know.
    updater = (
        "COPY --from=build /host/parishkit-sync-update"
        " /usr/local/share/parishkit-sync/parishkit-sync-update"
    )
    modes = "RUN chmod -R u=rwX,go=rX /usr/local/share/parishkit-sync"
    for line in (copy, command, updater):
        assert dockerfile.index(line) < dockerfile.index(modes)
    assert dockerfile.index(modes) < dockerfile.index("USER 10001:10001")
    ignore = (DEPLOY / "Dockerfile.dockerignore").read_text().splitlines()
    # The shipped kinds only: a stray file in host/ never reaches a build.
    rules = [line for line in ignore if "deploy/" in line]
    assert rules == [
        "!deploy/sync/Caddyfile",
        "!deploy/sync/host/*.container",
        "!deploy/sync/host/*.volume",
        "!deploy/sync/host/*.network",
        "deploy/sync/host/*/**",
    ]
    # Every committed host file is one of the admitted kinds.
    assert {path.suffix for path in committed_host_files()} == {
        ".container",
        ".volume",
        ".network",
    }
