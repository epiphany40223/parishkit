"""WSGI response-lifetime adapters for the campaign storage read barriers.

These synchronous adapters must be entered, consumed and closed on one WSGI
thread. Authentication/session activity and report intent writes precede entry;
terminal audit writes follow guard closure. Later middleware must not write
through the response-owned read-only connection.
No fallback silently converts a guarded response to ASGI or a buffered iterator.
The one buffered reader is the automation dispatcher (#2779), which reads a
request it built whole, on its thread and under the guard, as its transport,
and discards an answer the guard's deadline aborted.
"""

import socket
from contextlib import suppress
from threading import Event, Lock

from django.conf import settings
from django.http import StreamingHttpResponse

from parishkit.automation.requests import is_automation_request
from parishkit.stewardship.campaigns.read_guards import (
    CampaignReadGuard,
    DownloadPool,
    GuardedResponse,
    ReadUnavailable,
)
from parishkit.stewardship.observability import correlation, current_correlation

from .exports import download_headers
from .pdf_deadline import drawing_within
from .security import private_response


def unavailable():
    """Use a stable, accessible retry response without exposing internal reasons."""
    response = private_response(
        "This information is temporarily unavailable. Please retry.\n", status=503
    )
    response["Retry-After"] = "5"
    return response


def _socket_abort(request):
    """Use the server-owned socket, never a header or browser-supplied callback.

    A request the automation dispatcher built in this process (recognized
    by its class alone, which no web server creates) has the dispatcher as
    its transport: its abort makes the dispatcher discard the answer, as
    shutting the socket stops a browser's (#2779). Every web request still
    needs its server's socket.
    """
    if is_automation_request(request):
        return request.abort_transport
    channel = request.META.get("gunicorn.socket")
    if not isinstance(channel, socket.socket):
        raise ReadUnavailable("This server cannot enforce guarded response deadlines.")

    def abort():
        """Interrupt blocked socket writes before returning capacity to the pool."""
        # Already-disconnected transports cannot emit further bytes.
        with suppress(OSError):
            channel.shutdown(socket.SHUT_RDWR)
        # The WSGI server owns descriptor lifetime. Shutdown stops writes without
        # making its descriptor available for reuse while the server unwinds.

    return abort


class _Content:
    """Serialize producer steps with timeout cancellation without thread handoff."""

    def __init__(self, request, campaigns, authorize, open_content, pool, on_close):
        self.stopped, self.producing = Event(), Lock()
        self.completed, self.finalized, self.on_close = False, False, on_close
        self.correlation_id = current_correlation()
        self.transport_abort = _socket_abort(request)
        self.guard = CampaignReadGuard(
            campaigns, authorize=authorize, abort=self.abort, pool=pool
        )

        def opened():
            """A PDF drawn here ends before the guard does (#3977)."""
            with drawing_within(self.guard):
                return open_content()

        with self.producing:
            self.response = GuardedResponse(self.guard, opened)

    def __iter__(self):
        return self

    def __next__(self):
        """A cancelled producer may not start again, even after a lock is released."""
        with correlation(self.correlation_id), self.producing:
            if self.stopped.is_set():
                self.close()
                raise StopIteration
            try:
                return next(self.response)
            except StopIteration:
                self.completed = True
                self.close()
                raise
            except BaseException:
                self.close()
                raise

    def abort(self):
        """Prove both transport and producer stopped before claiming cancellation.

        Cancellation of SQL precedes waiting for the producer so a blocked query
        can unwind. A misbehaving CPU producer cannot be killed safely: failure
        leaves local capacity reserved until its owning thread finally closes.
        """
        from psycopg import Error

        self.stopped.set()
        self.transport_abort()
        if self.guard._raw is not None:
            with suppress(Error):
                self.guard._raw.cancel()
        if not self.producing.acquire(timeout=1):
            raise ReadUnavailable("The response producer has not stopped.")
        self.producing.release()

    def close(self):
        """WSGI close/disconnect calls this on the owner; repeated calls are safe."""
        self.stopped.set()
        try:
            self.response.close()
        except BaseException:
            self.completed = False
            raise
        finally:
            if not self.finalized:
                self.finalized = True
                if self.on_close is not None:
                    with correlation(self.correlation_id):
                        self.on_close(self.completed)


def campaign_response(
    request,
    campaigns,
    *,
    authorize,
    open_content,
    filename=None,
    content_type="text/html; charset=utf-8",
    pool=None,
    on_close=None,
):
    """Authorize before headers; keep guard through bytes and transport disconnect.

    ``open_content`` must open files/query data only when called under this guard.
    Filename selects bounded download admission; HTML uses the interactive class.
    An HTML page is one piece, whole: only then are its times made readable on
    the way out (``first_times.readable``, #3994).
    Missing transport support fails before querying or opening private content.
    Optional on_close receives whether the producer exhausted normally, after
    the read-only guard closes; it may record a terminal server-side audit, not
    proof that a remote browser received or displayed every byte. Admission
    failures before response creation remain the calling view's responsibility.
    """
    headers = (
        download_headers(filename, content_type=content_type)
        if filename is not None
        else {"Cache-Control": "no-store", "Content-Type": content_type}
    )
    try:
        if filename is not None and pool is None:
            pool = getattr(settings, "STEWARDSHIP_DOWNLOAD_POOL", None)
            if not isinstance(pool, DownloadPool):
                raise ReadUnavailable("Operational download admission is unavailable.")
        content = _Content(
            request,
            campaigns,
            authorize,
            open_content,
            pool if filename is not None else None,
            on_close,
        )
    except ReadUnavailable:
        return unavailable()
    return StreamingHttpResponse(content, headers=headers)
