"""Administrator session lifetime: 60 minutes idle, 12 hours absolute.

The same limits as Stewardship's Admin portal (Administrator decision on
#2212). Sign-in records when the session began; every request the
administrator makes renews its idle deadline, at most once a minute so
page loads do not each write the database.

A page's automatic refresh is not the administrator acting, so it must not
keep a forgotten tab signed in forever. Such requests (GET or HEAD only)
send ``X-ParishKit-Read: passive`` (UI-S-003; ``parishkit.sync.inplace``
defines the header): they are served as usual but never renew the session.
Once a session has expired here, it continues as signed out, and
``inplace.LoginRequiredMiddleware`` answers the page's script with 401 JSON
rather than a redirect to the HTML sign-in page.

A view marked ``session_exempt`` (the setup pages' passive state read) is
left out entirely: nothing evaluates the session for it, so it never
renews, ends or creates one, whoever asks. It must also be
``login_not_required`` and answer the same to everyone.
"""

from datetime import timedelta

from django.contrib.auth import logout
from django.urls import Resolver404, resolve
from django.utils import timezone

from parishkit.sync import inplace

from . import outcomes

IDLE = timedelta(minutes=60)
ABSOLUTE = timedelta(hours=12)
# How stale the recorded activity may get before a request rewrites it.
RENEW_EVERY = timedelta(minutes=1)

SIGNED_IN_AT = "sync_signed_in_at"
ACTIVE_AT = "sync_active_at"


def now() -> float:
    """The current time as a POSIX timestamp (a seam for tests)."""
    return timezone.now().timestamp()


def passive(request) -> bool:
    """Say whether ``request`` is an automatic refresh that must not renew.

    The in-place helper's definition: only GET and HEAD qualify, so a POST
    is always the administrator's own action, whatever header it carries.
    """
    return inplace.is_passive(request)


def session_exempt(view):
    """Mark a view that never touches the session (see the module doc)."""
    view.session_exempt = True
    return view


def exempt(request) -> bool:
    """Say whether ``request`` is for a ``session_exempt`` view.

    Resolved here, before anything evaluates ``request.user`` (which loads
    the session): this middleware runs ahead of view resolution, and must
    neither renew nor end the session of such a request. An address that
    resolves to no view is not exempt.
    """
    try:
        match = resolve(request.path_info, getattr(request, "urlconf", None))
    except Resolver404:
        return False
    return getattr(match.func, "session_exempt", False)


def begin(request) -> None:
    """Start the lifetime of a session that has just signed in."""
    request.session[SIGNED_IN_AT] = request.session[ACTIVE_AT] = now()


def expired(session, at: float) -> bool:
    """Say whether a session has passed either deadline at time ``at``.

    A session without the timestamps (one that was not started by sign-in)
    counts as expired.
    """
    signed_in = session.get(SIGNED_IN_AT)
    active = session.get(ACTIVE_AT)
    if not isinstance(signed_in, float | int) or not isinstance(active, float | int):
        return True
    return (
        at - signed_in >= ABSOLUTE.total_seconds()
        or at - active >= IDLE.total_seconds()
    )


class SessionPolicyMiddleware:
    """End expired sessions and renew active ones.

    Runs after authentication and before the sign-in requirement, so an
    expired session continues as signed out (a redirect for a person, 401
    JSON for the page's script).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if exempt(request):
            return self.get_response(request)
        if request.user.is_authenticated:
            at = now()
            if expired(request.session, at):
                logout(request)
                # The sign-in page then says the session ended (UI spec,
                # "Sign-in"), once: the view pops the flag.
                request.session[outcomes.SESSION_KEY] = outcomes.EXPIRED
            elif not passive(request) and (
                at - request.session[ACTIVE_AT] >= RENEW_EVERY.total_seconds()
            ):
                request.session[ACTIVE_AT] = at
        return self.get_response(request)
