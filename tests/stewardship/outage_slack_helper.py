"""A real Slack helper program whose Slack is a thread of its own (#4274 tests).

Run as ``python outage_slack_helper.py STATE_DIR HELPER``. It runs the
``main()`` of ``parishkit.stewardship.HELPER`` as production does, with the
real ``urllib3`` and TLS. Every name lookup goes to ``lookup()``
below, which knows only a server on this machine's own loopback address, so
nothing ever reaches a network. ``STATE_DIR/slack.pem`` is that server's
certificate and key, and the only authority the helper trusts.

``STATE_DIR/stage`` and ``STATE_DIR/how`` say where and how this helper ends,
as for ``outage_mail_helper.py``, whose events, faults and output pipe it
shares; ``how`` may also be ``fail``: that step fails, and the helper goes on.
Stages, in order: ``lookup``, ``connect`` (nobody listens), ``tls`` (no answer
to the handshake), ``authority`` (a certificate of somebody else), ``refused``
(the report can't be written), ``half``, ``reported``, ``request`` (Slack got
the whole request) and ``never`` (all goes well).
"""

import json
import socket
import ssl
import sys
import threading
from importlib import import_module
from types import SimpleNamespace

from outage_mail_helper import STATE, Output, reached, record

resolve = socket.getaddrinfo
PORTS = {}


def ends(stage):
    """End here if scripted; True if this step must only fail."""
    if (STATE / "stage").read_text() != stage:
        return False
    if (STATE / "how").read_text() == "fail":
        record("fail " + stage)
        return True
    reached(stage)
    return False


def lookup(host, port, *args, **kwargs):
    """The only name there is: Slack's, at this machine's own address."""
    record("lookup")
    if ends("lookup"):
        raise socket.gaierror("synthetic: no such name")
    assert (host, port) == ("slack.com", 443)
    place = "closed" if ends("connect") else "open"
    return resolve("127.0.0.1", PORTS[place], *args, **kwargs)


def slack(listener):
    """Slack's end: one TLS connection, one request, one answer."""
    peer, _ = listener.accept()
    if ends("tls"):
        peer.close()
        return
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(STATE / "slack.pem")
    try:
        peer = context.wrap_socket(peer, server_side=True)
        lines = peer.makefile("rb")
        first = lines.readline()
    except OSError:
        return
    if not first:
        return
    length = 0
    for line in iter(lines.readline, b"\r\n"):
        name, _, value = line.partition(b":")
        if name.lower() == b"content-length":
            length = int(value)
    channel = json.loads(lines.read(length))["channel"]
    record("request")
    if ends("request"):
        peer.close()
        return
    body = json.dumps({"ok": True, "channel": channel, "ts": "1234.5678"}).encode()
    peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)


def main():
    """Put the fakes in place, then run the named helper's own program."""
    listener = socket.create_server(("127.0.0.1", 0))
    PORTS["open"] = listener.getsockname()[1]
    with socket.create_server(("127.0.0.1", 0)) as closed:
        PORTS["closed"] = closed.getsockname()[1]
    threading.Thread(target=slack, args=(listener,), daemon=True).start()
    socket.getaddrinfo = lookup
    if not ends("authority"):
        import certifi

        # Before requests is imported, which reads it once.
        certifi.where = lambda: str(STATE / "slack.pem")
    record("start")
    text = sys.stdout
    sys.stdout = SimpleNamespace(
        buffer=Output(text.buffer), write=text.write, flush=text.flush
    )
    program = import_module("parishkit.stewardship." + sys.argv[2])
    sys.argv = [sys.argv[2]]
    return program.main()


if __name__ == "__main__":
    raise SystemExit(main())
