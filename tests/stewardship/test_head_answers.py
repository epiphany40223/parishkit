"""An answer to HEAD reaches Gunicorn without its body (#4266).

Each request goes through Gunicorn's own parser, its worker's own loop and its
own Response, over a real socket, to Django with the site's middleware.
"""

import logging
import os
import re
import socket
from types import SimpleNamespace

import pytest
from django.core.wsgi import get_wsgi_application
from django.http import (
    FileResponse,
    HttpResponse,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.urls import include, path

from parishkit.stewardship.web.head_answers import without_head_bodies

pytest.importorskip("gunicorn")

from gunicorn.config import Config  # noqa: E402
from gunicorn.glogging import Logger  # noqa: E402
from gunicorn.http import get_parser  # noqa: E402

from parishkit.stewardship.web_worker import DrainingThreadWorker  # noqa: E402

WARNING = "WSGI app sent body bytes on a no-body response"
# What the views below did, for the test that asks.
seen = SimpleNamespace(events=[], file=None, opened=None)


class Stream:
    """A streamed body that says how far it was produced and that it was closed."""

    def __init__(self, pieces):
        self.pieces = iter(pieces)

    def __iter__(self):
        return self

    def __next__(self):
        try:
            piece = next(self.pieces)
        except StopIteration:
            seen.events.append("finished")
            raise
        if isinstance(piece, Exception):
            raise piece
        return piece

    def close(self):
        seen.events.append("closed")


def page(request):
    """An ordinary page that knows its length."""
    return HttpResponse("A page.", headers={"Content-Length": "7"})


def stream(request):
    return StreamingHttpResponse(Stream([b"one", b"", b"two"]))


def broken_stream(request):
    return StreamingHttpResponse(Stream([b"one", ValueError("broken")]))


def file(request):
    seen.opened = seen.file.open("rb")
    return FileResponse(seen.opened, content_type="image/png")


def error(request):
    return HttpResponse("It failed.", status=500)


def redirect(request):
    return HttpResponseRedirect("/page")


urlpatterns = [
    path("page", page),
    path("stream", stream),
    path("broken-stream", broken_stream),
    path("file", file),
    path("error", error),
    path("redirect", redirect),
    path("", include("parishkit.stewardship.urls")),
]


@pytest.fixture
def ask(settings, tmp_path, caplog):
    """Ask one address of the site, with or without the wrapper.

    The answer is its raw bytes as (status line and headers, body), without
    the two headers that differ each time.
    """
    settings.ROOT_URLCONF = __name__
    seen.events, seen.opened = [], None
    seen.file = tmp_path / "picture.png"
    seen.file.write_bytes(b"picture")
    config = Config()
    config.set("accesslog", None)
    worker = DrainingThreadWorker(0, os.getppid(), [], None, 30, config, Logger(config))
    django = get_wsgi_application()
    caplog.set_level(logging.WARNING)

    def send(method, address, *, wrapped=True):
        worker.wsgi = without_head_bodies(django) if wrapped else django
        server, client = socket.socketpair()
        with server, client:
            client.settimeout(10)
            client.sendall(
                f"{method} {address} HTTP/1.1\r\nHost: localhost\r\n"
                "Content-Length: 0\r\n\r\n".encode()
            )
            peer = ("127.0.0.1", 40000)
            request = next(get_parser(config, server, peer))
            connection = SimpleNamespace(
                sock=server, client=peer, server=("127.0.0.1", 8000)
            )
            try:
                worker.handle_request(request, connection)
            except StopIteration:
                seen.events.append("connection ended")
            server.close()
            answer = b"".join(iter(lambda: client.recv(65536), b""))
        head, _, body = answer.partition(b"\r\n\r\n")
        return re.sub(rb"\r\n(Date|X-Correlation-ID): [^\r]*", b"", head), body

    yield send
    worker.tmp.close()


def warned(caplog):
    """Whether Gunicorn complained of a body since the last call."""
    found = any(WARNING in record.getMessage() for record in caplog.records)
    caplog.clear()
    return found


ADDRESSES = [
    ("/page", b"200"),
    ("/status", b"503"),
    ("/health/live", b"200"),
    ("/stream", b"200"),
    ("/file", b"200"),
    ("/error", b"500"),
    ("/no-such-page", b"404"),
]


@pytest.mark.parametrize(("address", "status"), ADDRESSES)
def test_head_has_the_same_headers_and_no_warning(ask, caplog, address, status):
    """Without the wrapper Gunicorn warns, so this test can see the warning."""
    before = ask("HEAD", address, wrapped=False)
    assert warned(caplog)
    after = ask("HEAD", address)
    assert not warned(caplog)
    assert after == before
    assert after[0].split()[1] == status and after[1] == b""


@pytest.mark.parametrize("address", [address for address, _ in ADDRESSES])
def test_get_is_the_same_byte_for_byte(ask, address):
    answer = ask("GET", address)
    assert answer == ask("GET", address, wrapped=False)
    assert answer[1]


def test_head_keeps_the_length_that_get_has(ask):
    for address in ("/page", "/file"):
        for method in ("GET", "HEAD"):
            assert b"\r\nContent-Length: 7" in ask(method, address)[0]


def test_a_redirect_and_a_refused_method_are_untouched(ask, caplog):
    for method, address, status in (
        ("HEAD", "/redirect", b"302"),
        ("DELETE", "/status", b"405"),
    ):
        answer = ask(method, address)
        assert answer == ask(method, address, wrapped=False)
        assert answer[0].split()[1] == status
    assert not warned(caplog)


def test_a_stream_is_produced_to_its_end_and_closed(ask):
    """A guarded page's audit entry says whether its producer finished."""
    for wrapped in (False, True):
        seen.events.clear()
        ask("HEAD", "/stream", wrapped=wrapped)
        assert seen.events == ["finished", "closed"]


def test_a_stream_that_breaks_ends_as_before(ask):
    """The headers were sent, so the connection ends and no second answer comes."""
    answers = []
    for wrapped in (False, True):
        seen.events.clear()
        answers.append(ask("HEAD", "/broken-stream", wrapped=wrapped))
        assert seen.events == ["closed", "connection ended"]
    assert answers[0] == answers[1]
    assert answers[1][0].split()[1] == b"200"


def test_a_file_is_closed_and_not_read(ask, monkeypatch):
    ask("HEAD", "/file")
    assert seen.opened.closed

    class Unread:
        """A file wrapper whose content nobody may ask for."""

        closed = False

        def __iter__(self):
            pytest.fail("read")

        def close(self):
            self.closed = True

    body = Unread()
    environ = {"REQUEST_METHOD": "HEAD", "wsgi.file_wrapper": Unread}
    answer = without_head_bodies(lambda environ, start: body)(environ, None)
    assert list(answer) == []
    answer.close()
    assert body.closed


def test_a_body_without_close_and_another_method():
    """A plain list has no ``close``; only HEAD's body is wrapped."""
    body = [b"one"]
    application = without_head_bodies(lambda environ, start: body)
    answer = application({"REQUEST_METHOD": "HEAD"}, None)
    assert list(answer) == [b""]
    answer.close()
    for method in ("GET", "POST", "head"):
        assert application({"REQUEST_METHOD": method}, None) is body
