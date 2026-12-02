"""Explicit opt-in stock-image validation; never contact ACME or real providers."""

import http.client
import json
import os
import socket
import ssl
import subprocess
import time
import uuid

import pytest

from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.runtime_ingress import (
    ARCHIVE_REVIEW,
    ARCHIVE_REVIEW_LIMIT,
    HOSTED_FILE_UPLOAD,
    HOSTED_FILE_UPLOAD_LIMIT,
    ORDINARY_BODY_LIMIT,
    render_caddy,
    render_local_caddy,
)
from parishkit.stewardship.runtime_topology import CADDY_IMAGE

from .test_local_profile import configuration_for
from .test_runtime_topology import caddy_bytes, configuration_at

pytestmark = pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_RUNTIME_TESTS") != "1",
    reason="Requires explicitly opted-in disposable Docker runtime validation",
)


def test_stock_caddy_accepts_real_generated_configuration(tmp_path):
    """Adapt offline using the exact release digest and inspect resulting handlers."""
    configuration = configuration_at(tmp_path, production=True)
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--network",
            "none",
            "--read-only",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "NET_BIND_SERVICE",
            "--security-opt",
            "no-new-privileges:true",
            CADDY_IMAGE,
            "caddy",
            "adapt",
            "--config",
            "-",
            "--adapter",
            "caddyfile",
        ],
        input=render_caddy(configuration),
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    adapted = json.loads(result.stdout)
    assert adapted["admin"]["disabled"] is True
    servers = adapted["apps"]["http"]["servers"]
    assert len(servers) == 1
    server = next(iter(servers.values()))
    assert server["listen"] == [":8443"]
    assert server["protocols"] == ["h1", "h2"]
    assert server["read_header_timeout"] == 10_000_000_000
    assert server["write_timeout"] == 380_000_000_000
    for logger in adapted["logging"]["logs"].values():
        encoder = logger["encoder"]
        assert encoder["format"] == "filter"
        assert encoder["fields"]["request"]["filter"] == "delete"
        assert encoder["fields"]["resp_headers"]["filter"] == "delete"
    serialized = json.dumps(adapted)
    assert "172.29.241.10:8000" in serialized
    assert "health_checks" not in serialized
    assert "acme-v02.api.letsencrypt.org" in serialized
    # The maintenance page answers only proxy failures to reach web (#162);
    # Caddy's own 413 gets the too-large page (#2435).
    # Caddy nests both handle_errors blocks in the site's one error route.
    (site,) = server["errors"]["routes"]
    route, too_large = site["handle"][0]["routes"]
    assert "{http.error.status_code} in [502, 503]" in json.dumps(route)
    assert '"status_code":503' in json.dumps(route, separators=(",", ":"))
    assert "updating the site" in json.dumps(route)
    assert "{http.error.status_code} in [413]" in json.dumps(too_large)
    assert '"status_code":413' in json.dumps(too_large, separators=(",", ":"))
    assert "too large to send" in json.dumps(too_large)


def post_headers(port, path, length):
    """Send only a POST's headers, claiming ``length`` bytes, and read the answer.

    No body follows: since Caddy 2.11.8 ``request_body`` refuses an
    over-limit ``Content-Length`` before reading anything, and a request it
    passes on fails to reach the (absent) application, so either way Caddy
    answers without waiting for the body. Returns the status, the headers
    (lower-cased names) and up to 8 KiB of the body.
    """
    # Only the container's throwaway internal CA signs this certificate.
    context = ssl._create_unverified_context()
    raw = socket.create_connection(("127.0.0.1", port), timeout=20)
    with raw, context.wrap_socket(raw, server_hostname="localhost") as connection:
        connection.sendall(
            (
                f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
                "Content-Type: multipart/form-data; boundary=pk2435\r\n"
                f"Content-Length: {length}\r\nConnection: close\r\n\r\n"
            ).encode()
        )
        response = http.client.HTTPResponse(connection)
        response.begin()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, response.read(8192).decode()


@pytest.fixture(scope="module")
def local_caddy(tmp_path_factory):
    """Run the pinned Caddy image with the rendered LOCAL Caddyfile.

    LOCAL serves ``localhost`` under Caddy's internal CA, so nothing contacts
    ACME; its route block is Production's unchanged. Web does not exist, so
    a request Caddy passes on gets the maintenance page (after the 5-second
    dial timeout). Yields the published loopback port; the uniquely named
    container is removed by name afterwards.
    """
    root = tmp_path_factory.mktemp("caddy")
    caddyfile = root / "Caddyfile"
    caddyfile.write_text(
        render_local_caddy(configuration_for(DeploymentProfile.LOCAL, root))
    )
    name = f"pk-2435-caddy-{uuid.uuid4().hex[:12]}"

    def docker(*arguments, check=True):
        """Run one bounded docker command against this test's container."""
        return subprocess.run(
            ["docker", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            check=check,
        )

    try:
        docker(
            "create",
            "--name",
            name,
            "--read-only",
            "--mount",
            f"type=bind,source={caddyfile},target=/etc/caddy/Caddyfile,readonly",
            "--tmpfs",
            "/data:uid=10001,gid=10001",
            "--tmpfs",
            "/config:uid=10001,gid=10001",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--publish",
            "127.0.0.1::8443",
            CADDY_IMAGE,
            "caddy",
            "run",
            "--config",
            "/etc/caddy/Caddyfile",
            "--adapter",
            "caddyfile",
        )
        docker("start", name)
        port = int(docker("port", name, "8443/tcp").stdout.split(":")[-1])
        # Wait until Caddy has issued its internal certificate and listens;
        # an over-limit body is answered at once, without the dial timeout.
        deadline = time.monotonic() + 30
        while True:
            try:
                post_headers(port, "/", caddy_bytes(ORDINARY_BODY_LIMIT) + 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    logs = docker("logs", name, check=False)
                    raise AssertionError(
                        "Caddy did not start: " + logs.stdout + logs.stderr
                    ) from None
                time.sleep(0.5)
        yield port
    finally:
        docker("rm", "-fv", name, check=False)


@pytest.mark.parametrize(
    ("path", "limit", "view_bound"),
    [
        (HOSTED_FILE_UPLOAD, HOSTED_FILE_UPLOAD_LIMIT, "MAX_UPLOAD_REQUEST"),
        (ARCHIVE_REVIEW, ARCHIVE_REVIEW_LIMIT, "MAX_REVIEW_REQUEST"),
        ("/admin/parish/logos/", ORDINARY_BODY_LIMIT, None),
    ],
)
def test_stock_caddy_refuses_only_bodies_over_its_own_limit(
    local_caddy, path, limit, view_bound
):
    """A body just over a view's bound reaches the view; over Caddy's, 413 (#2435).

    Caddy 2.11.8+ answers an over-limit ``Content-Length`` at once. Just
    over the view's own bound, Caddy must pass the request on (here to the
    absent web, so the maintenance page answers), leaving the view to
    explain. Just over Caddy's limit, the answer is Caddy's own plain
    too-large page with its strict headers, not a bare 413.
    """
    # The views' own bounds, imported here as the unit tests do.
    from parishkit.stewardship.accounts.hosted_file_views import MAX_UPLOAD_REQUEST
    from parishkit.stewardship.reports.past_campaign_views import MAX_REVIEW_REQUEST

    bounds = {
        "MAX_UPLOAD_REQUEST": MAX_UPLOAD_REQUEST,
        "MAX_REVIEW_REQUEST": MAX_REVIEW_REQUEST,
    }
    if view_bound is not None:
        status, _, body = post_headers(local_caddy, path, bounds[view_bound] + 1)
        assert status == 503
        assert "updating the site" in body
    status, headers, body = post_headers(local_caddy, path, caddy_bytes(limit) + 1)
    assert status == 413
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert headers["cache-control"] == "no-store"
    assert headers["content-security-policy"].startswith("default-src 'none'")
    assert "retry-after" not in headers
    assert "That is too large to send" in body
    # At exactly Caddy's limit the request still passes.
    status, _, _ = post_headers(local_caddy, path, caddy_bytes(limit))
    assert status == 503
