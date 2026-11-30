"""Trust forwarded headers only from the configured reverse-proxy network.

Caddy terminates HTTPS and forwards each request to gunicorn on a private
Podman network, adding ``X-Forwarded-Proto``, ``X-Forwarded-Host`` and
``X-Forwarded-For``. Django's ``SECURE_PROXY_SSL_HEADER`` and
``USE_X_FORWARDED_HOST`` trust those headers unconditionally, so this
middleware runs first and deletes every forwarding header unless the peer
address is inside ``SYNC_TRUSTED_PROXIES``. A client that reaches gunicorn
any other way therefore cannot claim HTTPS, another host name or another
client address.
"""

import ipaddress

from django.conf import settings

# Every header a client could use to claim a different scheme, host, port or
# client address. Django reads only some of them today; stripping them all
# keeps a later setting change from silently trusting one.
FORWARDING_HEADERS = (
    "HTTP_FORWARDED",
    "HTTP_X_FORWARDED_FOR",
    "HTTP_X_FORWARDED_HOST",
    "HTTP_X_FORWARDED_PORT",
    "HTTP_X_FORWARDED_PROTO",
)


def _address(value: str):
    """Parse an IP address, returning ``None`` if ``value`` is not one."""
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def is_trusted(peer: str) -> bool:
    """Say whether ``peer`` (REMOTE_ADDR) is inside a trusted proxy network."""
    address = _address(peer)
    return address is not None and any(
        address in network for network in settings.SYNC_TRUSTED_PROXIES
    )


class ProxyTrustMiddleware:
    """Strip forwarding headers from untrusted peers; adopt the client address.

    For a trusted peer, ``REMOTE_ADDR`` becomes the last ``X-Forwarded-For``
    entry: the address Caddy itself saw (Caddy replaces, rather than
    appends to, the header it receives from an untrusted client). A missing
    or malformed entry leaves the proxy's own address in place.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        meta = request.META
        if is_trusted(meta.get("REMOTE_ADDR", "")):
            forwarded = meta.get("HTTP_X_FORWARDED_FOR", "").split(",")[-1]
            client = _address(forwarded)
            if client is not None:
                meta["REMOTE_ADDR"] = str(client)
        else:
            for header in FORWARDING_HEADERS:
                meta.pop(header, None)
        return self.get_response(request)
