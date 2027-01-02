"""A test-only URLconf: Sync's routes plus pages that exercise the shell.

* ``/fixture/``: a page built on the shell that uses the in-place helper, with
  a ``data-inplace`` form updating the ``saved`` region and a second region
  ``clock`` holding a slow save. Its views answer through
  ``parishkit.sync.inplace`` the way a real page will (Settings and sign-in
  adopt the helper later).
* ``/fixture/ping/``: a regionless in-place action answering 204.
* ``/fixture/plain/``: an ordinary (not in-place) POST form's target.
* ``/fixture/poll/``: a page with a self-updating region (``data-poll``).
* ``/boom/``: a view that fails, to render the 500 page.
* ``/fixture/sign-in/<outcome>/``: the sign-in page reporting one outcome
  (``accounts.outcomes``), so the browser tests can see each without a
  provider round trip; the flow tests pin that each outcome is reached.
* ``/fixture/rotate-csrf/``: gives the browser a new CSRF secret through
  the server's own ``Set-Cookie``, as signing in again does.
* ``/fixture/csrf-cookie/``: answers with the CSRF secret the browser sent,
  so a test can prove a rotation reached the browser's cookie jar.

None of these is in Sync's own URLconf (``parishkit.sync.urls``): only the
``fixture_urls`` fixture serves them, and ``test_process.py`` checks that
each answers 404 under the production settings.

The unit tests and the browser tests share it (``fixture_urls`` fixture).
"""

import time

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse, HttpResponseRedirect
from django.middleware.csrf import rotate_token
from django.template import RequestContext, engines
from django.urls import include, path
from django.views.decorators.http import require_http_methods

from parishkit.sync import inplace

# State the fixture views share with the tests, reset by the fixture.
STATE = {
    "notes": [],
    "late": False,
    "pings": 0,
    "pings_started": 0,
    "live": "",
    "next": "",
    "polled": True,
}

REGIONS = {
    "saved": "sync_tests/saved.html",
    "clock": "sync_tests/clock.html",
}
POLL_REGIONS = {
    "live": "sync_tests/poll_live.html",
    "second": "sync_tests/poll_live.html",
    "outer": "sync_tests/poll_outer.html",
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


def live(request):
    """The polled region's content: ``STATE["live"]``, a template's text."""
    context = RequestContext(request)
    return engines["django"].engine.from_string(STATE["live"]).render(context)


@require_http_methods(["GET", "HEAD", "POST"])
def poll(request):
    """A page with a self-updating region, its reads and its actions.

    The region ``live`` (inside ``outer``, while ``STATE["polled"]``) shows
    the markup a test put in ``STATE["live"]``. A POST makes that
    ``STATE["next"]``, as a save would, or with ``refuse`` changes nothing
    and answers 409 with an error summary in the region.
    """
    refused = request.method == "POST" and "refuse" in request.POST
    if request.method == "POST" and not refused:
        STATE["live"] = STATE["next"]
    return inplace.respond(
        request,
        "sync_tests/poll.html",
        {
            "title": "Polled",
            "current": None,
            "live": live(request),
            "polled": STATE["polled"],
            "refused": refused,
        },
        regions=POLL_REGIONS,
        status=409 if refused else 200,
        status_text="Not saved." if refused else "Saved.",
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
        request,
        outcome,
        next_url="/",
        provider=current[0] if current else None,
        # A long one, as the page has to hold on a narrow screen too.
        address="pat.of.the.parish.office.and.hall@long-name-of-a-parish.example.org"
        if outcome == "not_allowlisted"
        else "",
    )


@login_not_required
@require_http_methods(["GET"])
def rotate_csrf(request):
    """Rotate the CSRF secret, as a sign-in does (Django's ``login``).

    The new secret reaches the browser as an ordinary ``Set-Cookie``, so
    the browser's own cookie rules apply: Firefox won't let a test replace
    the HttpOnly cookie with ``context.add_cookies``.
    """
    rotate_token(request)
    return HttpResponse("Rotated.", content_type="text/plain")


@login_not_required
@require_http_methods(["GET"])
def csrf_cookie(request):
    """Answer with the CSRF secret the browser sent (test-only)."""
    value = request.COOKIES.get(settings.CSRF_COOKIE_NAME, "")
    return HttpResponse(value, content_type="text/plain")


urlpatterns = [
    path("fixture/", fixture, name="fixture"),
    path("fixture/sign-in/<slug:outcome>/", sign_in_outcome, name="sign-in-outcome"),
    path("fixture/ping/", ping, name="ping"),
    path("fixture/plain/", plain, name="plain"),
    path("fixture/poll/", poll, name="poll"),
    path("fixture/rotate-csrf/", rotate_csrf, name="rotate-csrf"),
    path("fixture/csrf-cookie/", csrf_cookie, name="csrf-cookie"),
    path("boom/", boom, name="boom"),
    # Sync's root URLconf, so allauth's callback (the setup wizard's
    # redirect address) reverses here too.
    path("", include("parishkit.sync.urls")),
]
handler404 = "parishkit.sync.core.views.page_not_found"
handler500 = "parishkit.sync.core.views.server_error"
