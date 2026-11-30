"""A test-only URLconf: Sync's routes plus pages that exercise the shell.

* ``/fixture/``: a page built on the shell that uses the in-place helper, with
  a ``data-inplace`` form updating the ``saved`` region and a second region
  ``clock`` holding a slow save. Its views answer through
  ``parishkit.sync.inplace`` the way a real page will (Settings and sign-in
  adopt the helper later).
* ``/fixture/ping/``: a regionless in-place action answering 204.
* ``/fixture/plain/``: an ordinary (not in-place) POST form's target.
* ``/boom/``: a view that fails, to render the 500 page.
* ``/fixture/sign-in/<outcome>/``: the sign-in page reporting one outcome
  (``accounts.outcomes``), so the browser tests can see each without a
  provider round trip; the flow tests pin that each outcome is reached.

The unit tests and the browser tests share it (``fixture_urls`` fixture).
"""

import time

from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse, HttpResponseRedirect
from django.urls import include, path
from django.views.decorators.http import require_http_methods

from parishkit.sync import inplace

# State the fixture views share with the tests, reset by the fixture.
STATE = {"notes": [], "late": False, "pings": 0, "pings_started": 0}

REGIONS = {
    "saved": "sync_tests/saved.html",
    "clock": "sync_tests/clock.html",
}


def context(request):
    """The fixture page's context."""
    return {
        "title": "Fixture",
        "current": None,
        "notes": STATE["notes"],
        "late": STATE["late"],
        "query": request.GET.get("q", ""),
    }


@require_http_methods(["GET", "HEAD", "POST"])
def fixture(request):
    """The fixture page, its region reads and its in-place saves.

    A note of ``conflict`` is refused as out of date with the region's HTML
    (the UI spec's in-place "This page is out of date" state); ``refuse``
    gets the JSON form of the same refusal; anything else is saved.
    """
    if request.method == "POST":
        note = request.POST.get("note", "")
        if note == "conflict":
            return inplace.respond(
                request,
                "sync_tests/page.html",
                context(request) | {"conflict": True},
                regions=REGIONS,
                status=409,
            )
        if note == "refuse":
            return inplace.refuse(request, 409, "out_of_date", "Someone else saved.")
        STATE["notes"].append(note)
        return inplace.respond(
            request,
            "sync_tests/page.html",
            context(request),
            regions=REGIONS,
            # Non-ASCII words prove the status header's encoding.
            status_text="Saved… it’s done." if note == "fancy" else "Saved.",
        )
    return inplace.respond(
        request, "sync_tests/page.html", context(request), regions=REGIONS
    )


@require_http_methods(["POST"])
def ping(request):
    """A regionless action: nothing to re-render, so 204 with a status.

    ``delay`` (seconds) makes it slow, for tests of what happens meanwhile;
    ``pings_started`` tells them the request has reached the server.
    """
    STATE["pings_started"] += 1
    time.sleep(float(request.POST.get("delay", 0)))
    STATE["pings"] += 1
    response = HttpResponse(status=204)
    response[inplace.STATUS_HEADER] = "Pinged."
    return response


@require_http_methods(["POST"])
def plain(request):
    """An ordinary form post, answered the old-fashioned way."""
    STATE["pings"] += 1
    return HttpResponseRedirect("/fixture/")


@login_not_required
def boom(request):
    """A view that fails, so the 500 page can be rendered."""
    raise RuntimeError("boom")


@login_not_required
def sign_in_outcome(request, outcome):
    """The sign-in page showing ``outcome``, with its real status."""
    from parishkit.sync.accounts import outcomes, signin

    current = signin.configured_provider()
    return outcomes.page(
        request, outcome, next_url="/", provider=current[0] if current else None
    )


urlpatterns = [
    path("fixture/", fixture, name="fixture"),
    path("fixture/sign-in/<slug:outcome>/", sign_in_outcome, name="sign-in-outcome"),
    path("fixture/ping/", ping, name="ping"),
    path("fixture/plain/", plain, name="plain"),
    path("boom/", boom, name="boom"),
    # Sync's root URLconf, so allauth's callback (the setup wizard's
    # redirect address) reverses here too.
    path("", include("parishkit.sync.urls")),
]
handler404 = "parishkit.sync.core.views.page_not_found"
handler500 = "parishkit.sync.core.views.server_error"
