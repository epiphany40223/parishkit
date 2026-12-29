"""A real mail helper program whose internet is a script (#4267 tests).

Run as ``python outage_mail_helper.py STATE_DIR HELPER [--session]``. It runs
the ``main()`` of ``parishkit.stewardship.HELPER`` as production does. Only
Google's token, the name lookup and the relay are fakes, so nothing ever
reaches a network: every lookup goes to ``lookup()`` below, and the relay is a
thread at the other end of a socket pair that the real ``smtplib`` talks to.

``STATE_DIR/stage`` names where this helper ends, and ``STATE_DIR/how`` how:
``hang`` (the parent must kill it) or ``exit``. Stages, in order: ``lookup``,
``mail``, ``rcpt`` (the relay took the address, no more), ``refused`` (the
report can't be written), ``half`` (half of the report was written),
``reported`` (the report is out, DATA is not), ``data`` (the relay got the DATA
command), ``content`` (it got the whole email) and ``never`` (all goes well).
``events.jsonl`` keeps what happened, above all each DATA the relay received.
"""

import json
import os
import smtplib
import socket
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

STATE = Path(sys.argv[1])


def record(event):
    """Append one event."""
    with open(STATE / "events.jsonl", "a") as log:
        log.write(json.dumps(event) + "\n")


def reached(stage):
    """End this helper here when ``stage`` is the scripted one."""
    if (STATE / "stage").read_text() != stage:
        return
    record("end " + stage)
    if (STATE / "how").read_text() == "exit":
        os._exit(3)
    time.sleep(3600)


def lookup(*args, **kwargs):
    """Every name lookup: it hangs when scripted, else says there is no name."""
    record("lookup")
    reached("lookup")
    raise socket.gaierror("synthetic: no network in tests")


def relay(peer):
    """The relay's end of the socket pair: a minimal SMTP conversation."""
    lines = peer.makefile("rb")

    def say(text):
        peer.sendall(text.encode() + b"\r\n")

    say("220 relay")
    for line in lines:
        command = line.split()[0].upper().decode()
        if command == "MAIL":
            reached("mail")
        if command == "RCPT":
            reached("rcpt")
        if command == "DATA":
            record("DATA")
            reached("data")
            say("354 go ahead")
            for content in lines:
                if content == b".\r\n":
                    break
            record("content")
            reached("content")
        say("235 ok" if command == "AUTH" else "250 ok")


class Relay(smtplib.SMTP):
    """The standard library's own client, connected to the thread above."""

    def _get_socket(self, host, port, timeout):
        ours, theirs = socket.socketpair()
        ours.settimeout(timeout)
        threading.Thread(target=relay, args=(theirs,), daemon=True).start()
        return ours


def open_scripted_relay(factory, name, *, began=None):
    """Look the relay's name up, then connect to the thread instead."""
    if (STATE / "stage").read_text() == "lookup":
        socket.getaddrinfo("smtp-relay.gmail.com", 465)
    return Relay("relay.invalid", 25, local_hostname=name, timeout=10)


class Output:
    """The helper's output pipe, with the scripted faults of the report."""

    def __init__(self, raw):
        self.raw = raw

    def write(self, value):
        if value.startswith(b"data"):
            record("report")
            stage = (STATE / "stage").read_text()
            if stage == "refused":
                raise OSError("synthetic: the pipe is broken")
            if stage == "half":
                self.raw.write(value[:2])
                self.raw.flush()
                reached("half")
        return self.raw.write(value)

    def flush(self):
        self.raw.flush()
        if (STATE / "events.jsonl").read_text().endswith('"report"\n'):
            reached("reported")


def main():
    """Put the fakes in place, then run the named helper's own program."""
    socket.getaddrinfo = lookup
    from parishkit.stewardship import family_delivery, readiness_delivery

    def credentials(*args):
        return SimpleNamespace(
            token="synthetic", expiry=datetime.now(UTC) + timedelta(hours=1)
        )

    for module in (family_delivery, readiness_delivery):
        module._credentials = credentials
        module.open_relay = open_scripted_relay
    record("start")
    text = sys.stdout
    sys.stdout = SimpleNamespace(
        buffer=Output(text.buffer), write=text.write, flush=text.flush
    )
    program = import_module("parishkit.stewardship." + sys.argv[2])
    sys.argv = [sys.argv[2], *sys.argv[3:]]
    return program.main()


if __name__ == "__main__":
    raise SystemExit(main())
