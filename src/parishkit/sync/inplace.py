"""The server side of the in-place helper (``static/sync/sync.js``).

The Sync UI spec's "The in-place helper" has a control marked
``data-inplace`` send its request with ``fetch`` and the server answer with
the HTML of one region of the page, which the helper swaps in (UI-R-010).
The page's maintenance re-check is a passive read (UI-S-003); self-updating
regions (``data-poll``) arrive with #2460. This module gives views what they
need to take part:

* ``region(request)``: the region id a script request names, if any;
* ``respond(...)``: render the whole page, or only the region asked for;
* ``is_passive(request)``: whether a request is a passive read (the state
  re-check), which must never renew the session (the idle timeout that
  sign-in adds consults it);
* ``refuse(...)``: a JSON refusal only script requests receive (UI-R-003,
  "only script requests get JSON answers");
* ``fingerprint(value)``: the version a form carries of what it showed as
  saved, so a save based on an older one is refused as out of date
  (UI-R-004); the setup wizard's steps use it too;
* ``LoginRequiredMiddleware``: Django's, except that a script request
  without a session gets HTTP 401 ``{"error": "signed_out"}`` instead of a
  redirect, so the page can say so in place.

The headers are the contract listed at the top of ``sync.js``.
"""

import hashlib
import json
from urllib.parse import quote

from django.contrib.auth import middleware as auth_middleware
from django.http import JsonResponse
from django.shortcuts import render

INPLACE_HEADER = "X-ParishKit-Inplace"
REGION_HEADER = "X-ParishKit-Region"
READ_HEADER = "X-ParishKit-Read"
STATUS_HEADER = "X-ParishKit-Status"

SIGNED_OUT = "Your session ended. Sign in again to continue."


def region(request) -> str | None:
    """Return the id of the region a script request asks for, or ``None``."""
    return request.headers.get(REGION_HEADER) or None


def is_passive(request) -> bool:
    """Whether ``request`` is a page's passive re-check (UI-S-003).

    Only a GET or HEAD qualifies: a POST is never passive, whatever header
    it carries, because it is always something the person did.
    """
    return request.method in ("GET", "HEAD") and (
        request.headers.get(READ_HEADER) == "passive"
    )


def is_script_request(request) -> bool:
    """Whether the in-place helper, not the browser itself, sent ``request``.

    Every submission the helper sends carries the in-place marker (with or
    without a region), and its passive re-check the read header; the page
    shows the answer in place, so such a request gets JSON for a refusal
    rather than a page or a redirect.
    """
    return any(
        header in request.headers
        for header in (INPLACE_HEADER, REGION_HEADER, READ_HEADER)
    )


def respond(
    request,
    template,
    context,
    *,
    regions,
    status=200,
    status_text=None,
):
    """Render the page, or only the region a script request names.

    ``regions`` maps each region id the page can answer for to the template
    that renders that region's content (the same template the page includes
    inside the region element). A script request for one of them gets just
    that content, with the region id echoed so the helper knows it may swap;
    any other request gets the whole page. ``status_text`` is put on the
    control's status line by the helper; it travels percent-encoded in
    ``X-ParishKit-Status`` (HTTP headers carry only Latin-1, and the helper
    decodes it with ``decodeURIComponent``), so "Saved…" and typographic
    quotes are fine.
    """
    wanted = region(request)
    if wanted not in regions:
        return render(request, template, context, status=status)
    response = render(request, regions[wanted], context, status=status)
    response[REGION_HEADER] = wanted
    if status_text:
        response[STATUS_HEADER] = encode_status(status_text)
    return response


def encode_status(text: str) -> str:
    """Percent-encode status words for the ``X-ParishKit-Status`` header."""
    return quote(text, safe="")


def refuse(request, status, error, message):
    """Answer a script request with a JSON refusal the helper shows in place."""
    return JsonResponse({"error": error, "message": message}, status=status)


class LoginRequiredMiddleware(auth_middleware.LoginRequiredMiddleware):
    """Send a signed-out browser to sign in, but tell a script request instead.

    A page's re-check or save after the session ended must not be redirected
    to the sign-in page (UI-S-003): the helper pins the "Your session ended"
    warning without losing edits.
    """

    def process_view(self, request, view_func, view_args, view_kwargs):
        """Leave a ``session_exempt`` view alone before asking who is signed
        in: Django's check reads ``request.user`` first, which would load
        the session such a view must never touch."""
        if getattr(view_func, "session_exempt", False):
            return None
        return super().process_view(request, view_func, view_args, view_kwargs)

    def handle_no_permission(self, request, view_func):
        """Answer 401 ``signed_out`` to the helper, a redirect to a person."""
        if is_script_request(request):
            return refuse(request, 401, "signed_out", SIGNED_OUT)
        return super().handle_no_permission(request, view_func)


def fingerprint(value) -> str:
    """A short, stable fingerprint of ``value`` (JSON-serializable; other
    values, such as times, by their text).

    A form carries the fingerprint of what it showed as saved; the view
    compares it with the current one before saving (UI-R-004). Build it
    from saved values and change times only, never a secret: it is
    rendered in the page.
    """
    text = json.dumps(value, default=str, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]
