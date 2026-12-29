"""Execute hardened stock Caddy against only the fixture's synthetic local CA."""

import json
import subprocess
import time

from parishkit.stewardship.runtime_network import OFFLINE_PROFILES


def inspect_service(file, project, service, run):
    """Inspect only the exact container resolved by this UUID Compose project."""
    identifier = run(file, project, "ps", "-q", service).stdout.strip()
    result = subprocess.run(
        ["docker", "inspect", identifier],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(result.stdout)[0]


def request_ingress(file, project, configuration, run, path, *, check=True):
    """Ask Caddy for PATH from web's namespace, by the synthetic hostname and SNI."""
    # Only the disposable locally issued certificate uses an unverified client;
    # production trust/TLS configuration is unchanged by this fixture.
    probe = (
        "import http.client, json, socket, ssl, sys\n"
        "context = ssl._create_unverified_context()\n"
        "connection = context.wrap_socket(socket.create_connection((sys.argv[1], 8443),"
        " timeout=3), server_hostname='parish.example')\n"
        "connection.sendall(('GET ' + sys.argv[2] + ' HTTP/1.1\\r\\n'"
        " 'Host: parish.example\\r\\nAuthorization: Bearer private-header-canary\\r\\n'"
        " 'X-Forwarded-For: 192.0.2.99, 198.51.100.99\\r\\n'"
        " 'Cookie: private-cookie-canary\\r\\nConnection: close\\r\\n\\r\\n')"
        ".encode())\n"
        "response = http.client.HTTPResponse(connection)\nresponse.begin()\n"
        "print(json.dumps({'status': response.status, "
        "'body': response.read().decode()}))\n"
    )
    return run(
        file,
        project,
        "exec",
        "-T",
        "web",
        "python",
        "-c",
        probe,
        configuration.runtime_network.caddy,
        path,
        check=check,
    )


def start_ingress(file, project, configuration, run, *, background):
    """Start Caddy, and prove what ``/status`` says of this stack (#3764).

    ``background`` is whether the stack runs the background services. Call it
    before anything stops Valkey: the worker and mail dispatch restart until
    it is back, and after four starts they count as restarting for three
    minutes more, so a later check would wait that long for "ok" (#4231).
    """
    run(file, project, "up", "--detach", "caddy")
    deadline = time.monotonic() + 30
    while request_ingress(
        file, project, configuration, run, "/health/live", check=False
    ).returncode:
        if time.monotonic() >= deadline:
            logs = run(file, project, "logs", "caddy")
            raise AssertionError(
                "Synthetic ingress failed: " + logs.stdout + logs.stderr
            )
        time.sleep(0.5)

    def status():
        """The one health answer that Caddy passes on."""
        return json.loads(
            request_ingress(file, project, configuration, run, "/status").stdout
        )

    # "ok" from a whole stack, "not ok" from one without its background
    # services. A service whose first report failed on a slow machine makes
    # the next within about 90 seconds, and web keeps an answer for 15.
    healthy = {"status": 200, "body": "ok\n"}
    deadline = time.monotonic() + (120 if background else 0)
    while (answer := status()) != healthy:
        assert answer == {"status": 503, "body": "not ok\n"}, answer
        if time.monotonic() >= deadline:
            break
        time.sleep(2)
    if (answer == healthy) is not background:
        # Web's log names the part that failed; the answer never does.
        logs = run(file, project, "logs", "--tail", "50", "web")
        raise AssertionError(f"/status said {answer}: " + logs.stdout + logs.stderr)


def check_ingress(file, project, configuration, run):
    """Prove live route/privacy/network/filesystem and persistent certificate state.

    ``start_ingress`` has started Caddy.
    """

    def request(path):
        """One answer through Caddy."""
        return request_ingress(file, project, configuration, run, path)

    for path in ("/health/live", "/health/ready", "/metrics", "/metrics/private"):
        assert json.loads(request(path).stdout)["status"] == 404
    # Valkey was stopped just before. Each web process opens sign-in by its own
    # health check, every 5 seconds, so one may lag the readiness seen before.
    deadline = time.monotonic() + 30
    while True:
        response = json.loads(request("/admin/login?private-query-canary").stdout)
        if response["status"] != 503 or time.monotonic() >= deadline:
            break
        time.sleep(1)
    assert response["status"] in {200, 302}, response
    assert json.loads(request("/private-path-canary").stdout)["status"] == 404
    assert json.loads(request("/static/synthetic.txt").stdout) == {
        "status": 200,
        "body": "Synthetic static fixture",
    }
    inspected = inspect_service(file, project, "caddy", run)
    assert inspected["Config"]["User"] == "10001:10001"
    host = inspected["HostConfig"]
    assert host["ReadonlyRootfs"] is True
    assert host["Init"] is True
    assert host["CapDrop"] == ["ALL"]
    assert [value.removeprefix("CAP_") for value in host["CapAdd"]] == [
        "NET_BIND_SERVICE"
    ]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    redirect = run(
        file,
        project,
        "exec",
        "-T",
        "web",
        "python",
        "-c",
        "import http.client, json, sys\n"
        "client=http.client.HTTPConnection(sys.argv[1],8080,timeout=3)\n"
        "client.request('GET','/admin/login',headers={'Host':'parish.example'})\n"
        "response=client.getresponse()\n"
        "print(json.dumps({'status':response.status,"
        "'location':response.getheader('Location')}))\n",
        configuration.runtime_network.caddy,
    )
    assert json.loads(redirect.stdout) == {
        "status": 308,
        "location": "https://parish.example/admin/login",
    }
    boundaries = run(
        file,
        project,
        "exec",
        "-T",
        "caddy",
        "sh",
        "-c",
        "test $(id -u) = 10001 && test $(id -g) = 10001 && "
        "touch /data/write-probe /config/write-probe && "
        "! touch /etc/forbidden-probe && ! touch /srv/static/forbidden-probe && "
        "awk '/^NoNewPrivs:/ {if ($2 != 1) exit 1; found=1} "
        "END {if (!found) exit 1}' /proc/self/status",
    )
    assert boundaries.returncode == 0
    # Prove the connectivity tool and flags work before treating a nonzero exit
    # as network denial; an unavailable command is not isolation evidence.
    run(
        file,
        project,
        "exec",
        "-T",
        "caddy",
        "nc",
        "-z",
        "-w",
        "1",
        configuration.runtime_network.web(0),
        "8000",
    )
    for service, port in (("postgres", "5432"), ("valkey", "6379")):
        target = inspect_service(file, project, service, run)
        addresses = target["NetworkSettings"]["Networks"]
        # PostgreSQL is also on each one-shot profile's own network (#2111);
        # Caddy reaches none of its addresses.
        expected = {"backend"} | (
            {f"offline-{name}" for name in OFFLINE_PROFILES}
            if service == "postgres"
            else set()
        )
        assert {name.removeprefix(project + "_") for name in addresses} == expected
        for network in addresses.values():
            denied = run(
                file,
                project,
                "exec",
                "-T",
                "caddy",
                "nc",
                "-z",
                "-w",
                "1",
                network["IPAddress"],
                port,
                check=False,
            )
            assert denied.returncode != 0
            assert denied.returncode != 127
    run(file, project, "stop", "--timeout", "10", "web")
    # With web down, Caddy answers with its own maintenance page (#162).
    down = json.loads(request_from_caddy_host(file, project, configuration, run).stdout)
    assert down["status"] == 503
    assert down["retry_after"] == "120"
    assert "updating the site" in down["body"]
    run(file, project, "up", "--detach", "web")
    certificate = run(
        file,
        project,
        "exec",
        "-T",
        "caddy",
        "sha256sum",
        "/data/caddy/pki/authorities/local/root.crt",
    ).stdout
    original_logs = run(file, project, "logs", "caddy")
    run(file, project, "up", "--detach", "--force-recreate", "caddy")
    assert (
        run(
            file,
            project,
            "exec",
            "-T",
            "caddy",
            "sha256sum",
            "/data/caddy/pki/authorities/local/root.crt",
        ).stdout
        == certificate
    )
    for directory in ("data", "config"):
        run(
            file,
            project,
            "exec",
            "-T",
            "caddy",
            "test",
            "-f",
            f"/{directory}/write-probe",
        )
    logs = run(file, project, "logs", "caddy")
    for marker in ("private-header", "private-cookie", "private-query", "private-path"):
        assert marker not in (
            original_logs.stdout + original_logs.stderr + logs.stdout + logs.stderr
        )


def request_from_caddy_host(file, project, configuration, run):
    """Observe a real proxy error from a one-off web-network client, not the app."""
    probe = (
        "import http.client,json,socket,ssl,sys\n"
        "context=ssl._create_unverified_context()\n"
        "connection=context.wrap_socket(socket.create_connection((sys.argv[1],8443),"
        "timeout=10),server_hostname='parish.example')\n"
        "connection.sendall(b'GET /private-path-canary?private-query-canary "
        "HTTP/1.1\\r\\n'"
        "b'Host: parish.example\\r\\nCookie: private-cookie-canary\\r\\n'"
        "b'Connection: close\\r\\n\\r\\n')\n"
        "response=http.client.HTTPResponse(connection)\nresponse.begin()\n"
        "print(json.dumps({'status':response.status,"
        "'retry_after':response.getheader('Retry-After'),"
        "'body':response.read(4096).decode('utf-8','replace')}))\n"
    )
    return run(
        file,
        project,
        "run",
        "--rm",
        "--entrypoint",
        "python",
        "web",
        "-c",
        probe,
        configuration.runtime_network.caddy,
    )
