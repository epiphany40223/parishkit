"""The request class only the automation dispatcher builds.

Kept apart from ``dispatch`` so a product's request-handling code can
recognize an automation request without importing the dispatcher (which
loads Django's request factory). A web server builds ``WSGIRequest``
objects, never this subclass, so a product that admits the automation
path only for ``is_automation_request`` cannot be reached from the web by
any header, cookie or body (AUTO-R-003).
"""

from django.core.handlers.wsgi import WSGIRequest


class AutomationRequest(WSGIRequest):
    """A request the dispatcher built in process; a web server never makes one.

    Its response's transport is the dispatcher itself, which reads a
    streamed answer in this process. A product's guarded stream stops that
    transport at a deadline (as the web's server socket is shut down) with
    ``abort_transport``; the dispatcher then refuses what it read, so a
    page cut short is never extracted as if it were whole.

    ``view_started`` says whether the page's view was called, and
    ``view_answer`` is the response it returned, before any middleware
    replaced it. The dispatcher's handler sets both, so a POST answered or
    stopped before its view (maintenance, an outage while admitting the
    session) is known to have changed nothing (#3754).
    """

    transport_aborted = False
    view_started = False
    view_answer = None

    def abort_transport(self):
        """Stop delivery of this request's answer: the dispatcher discards it."""
        self.transport_aborted = True


def is_automation_request(request):
    """Whether ``request`` was built by the dispatcher (by class, nothing else)."""
    return type(request) is AutomationRequest
