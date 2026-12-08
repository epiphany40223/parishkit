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
    """

    transport_aborted = False

    def abort_transport(self):
        """Stop delivery of this request's answer: the dispatcher discards it."""
        self.transport_aborted = True


def is_automation_request(request):
    """Whether ``request`` was built by the dispatcher (by class, nothing else)."""
    return type(request) is AutomationRequest
