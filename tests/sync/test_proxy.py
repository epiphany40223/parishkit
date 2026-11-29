"""Forwarded headers count only from the trusted proxy network."""

import ipaddress

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from parishkit.sync.proxy import FORWARDING_HEADERS, ProxyTrustMiddleware

FORWARDED = {
    "HTTP_X_FORWARDED_PROTO": "https",
    "HTTP_X_FORWARDED_HOST": "sync.example.org",
    "HTTP_X_FORWARDED_FOR": "198.51.100.7",
    "HTTP_X_FORWARDED_PORT": "443",
    "HTTP_FORWARDED": "for=198.51.100.7;proto=https",
}


@pytest.fixture(autouse=True)
def trusted(settings):
    """Trust one IPv4 and one IPv6 private network, as a Podman network would."""
    settings.SYNC_TRUSTED_PROXIES = (
        ipaddress.ip_network("10.89.0.0/24"),
        ipaddress.ip_network("fd00:89::/64"),
    )
    settings.ALLOWED_HOSTS = ["sync.example.org", "testserver"]


def run(peer, **headers):
    """Pass a request from ``peer`` through the middleware; return the request."""
    request = RequestFactory().get("/", REMOTE_ADDR=peer, **headers)
    seen = {}

    def view(req):
        seen["request"] = req
        return HttpResponse()

    ProxyTrustMiddleware(view)(request)
    return seen["request"]


@pytest.mark.parametrize("peer", ["10.89.0.2", "fd00:89::2"])
def test_trusted_peer_keeps_scheme_and_host(peer):
    """A trusted peer's scheme, host and client address are adopted."""
    request = run(peer, **FORWARDED)
    assert request.is_secure()
    assert request.get_host() == "sync.example.org"
    assert request.META["REMOTE_ADDR"] == "198.51.100.7"


@pytest.mark.parametrize("peer", ["203.0.113.9", "10.89.1.2", "fd00:90::2", "", "x"])
def test_untrusted_peer_loses_every_forwarding_header(peer):
    """Anyone else cannot claim HTTPS, a host name or a client address."""
    request = run(peer, **FORWARDED)
    for header in FORWARDING_HEADERS:
        assert header not in request.META
    assert not request.is_secure()
    assert request.get_host() == "testserver"
    assert request.META["REMOTE_ADDR"] == peer


def test_nothing_is_trusted_by_default(settings):
    """With no trusted networks configured, even a private peer is stripped."""
    settings.SYNC_TRUSTED_PROXIES = ()
    request = run("10.89.0.2", **FORWARDED)
    assert not request.is_secure()
    assert "HTTP_X_FORWARDED_FOR" not in request.META


def test_last_forwarded_for_entry_is_the_client():
    """Only the entry the proxy itself added counts, not client-supplied ones."""
    request = run("10.89.0.2", HTTP_X_FORWARDED_FOR="1.2.3.4, 198.51.100.7")
    assert request.META["REMOTE_ADDR"] == "198.51.100.7"


@pytest.mark.parametrize("value", ["", "garbage", "198.51.100.7, nope"])
def test_malformed_forwarded_for_keeps_the_proxy_address(value):
    """A missing or malformed client address leaves the proxy's address."""
    request = run("10.89.0.2", HTTP_X_FORWARDED_FOR=value)
    assert request.META["REMOTE_ADDR"] == "10.89.0.2"
