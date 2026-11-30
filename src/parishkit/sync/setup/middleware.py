"""Until first-run setup has finished, pages say so instead of working.

Before setup there is no identity provider and nobody can sign in, so a
page would only send the browser to a sign-in that cannot work. Every view
not marked ``setup_exempt`` (the setup wizard and the health check) gets
the "setup isn't finished" page instead, which links to the wizard; an
automatic page refresh gets 409 JSON it can act on. Neither is a 5xx:
Django logs those as errors, and an unfinished setup is not one.
"""

from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse

from parishkit.sync.accounts.sessions import passive


def setup_exempt(view):
    """Mark a view that works before setup has finished."""
    view.setup_exempt = True
    return view


class SetupRequiredMiddleware:
    """Answer every non-exempt view with "setup isn't finished" until it is."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        """Let the view run once setup has finished, or if it is exempt."""
        from parishkit.sync.core.models import CoreSettings

        if getattr(view_func, "setup_exempt", False) or CoreSettings.setup_finished():
            return None
        if passive(request):
            return JsonResponse({"error": "setup_unfinished"}, status=409)
        return render(
            request,
            "sync/setup_unfinished.html",
            {
                "title": "Setup isn't finished",
                # Its passive read, so the update notice lifts in place.
                "state_url": reverse("sync:setup-state"),
            },
        )
