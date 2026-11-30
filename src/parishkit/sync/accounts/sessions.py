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

from datetime import UTC, datetime, timedelta

from django.contrib.auth import logout
from django.urls import Resolver404, resolve
from django.utils import timezone

from parishkit.sync import inplace

from . import outcomes

IDLE = timedelta(minutes=60)
ABSOLUTE = timedelta(hours=12)
# How stale the recorded activity may get before a request rewrites it.
RENEW_EVERY = timedelta(minutes=1)
# How recent a step-up's fresh authentication at the provider must be to
# reveal a credential (credential-store spec, "Display and reveal"), and
# how far ahead of ours the provider's clock may be in ``auth_time``.
RECENT = timedelta(minutes=5)
SKEW = 60

SIGNED_IN_AT = "sync_signed_in_at"
ACTIVE_AT = "sync_active_at"
# A step-up's validated, fresh ``auth_time``, and the mark that the last
# step-up came back without one (``step_up``).
REAUTH_AT = "sync_reauth_at"
REAUTH_UNCONFIRMED = "sync_reauth_unconfirmed"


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


def step_up(request, auth_time: object) -> bool:
    """Record a step-up sign-in's fresh authentication, if the provider gave one.

    A step-up is the sign-in the credential page's "Sign in again to
    reveal" starts (``signin.start`` with ``reauth``): it asks the provider
    for a fresh authentication (``max_age=0``), and ``auth_time``, from the
    verified ID token, is when the provider last authenticated the person.
    Only a time within ``RECENT`` before now (up to ``SKEW`` after it, for
    a provider clock ahead of ours) opens Reveal (``REAUTH_AT``); a missing
    or older one leaves Reveal closed and marks the session
    (``REAUTH_UNCONFIRMED``) so the page can say why. The sign-in itself
    succeeds either way. Returns whether it was fresh.
    """
    at = now()
    fresh = (
        isinstance(auth_time, int | float)
        and not isinstance(auth_time, bool)
        and -SKEW <= at - auth_time < RECENT.total_seconds()
    )
    if fresh:
        request.session[REAUTH_AT] = min(float(auth_time), at)
        request.session.pop(REAUTH_UNCONFIRMED, None)
    else:
        request.session.pop(REAUTH_AT, None)
        request.session[REAUTH_UNCONFIRMED] = True
    return fresh


def reauthenticated_at(request) -> datetime | None:
    """When a step-up last authenticated this session (``step_up``), if ever."""
    at = request.session.get(REAUTH_AT)
    if not isinstance(at, float | int):
        return None
    return datetime.fromtimestamp(at, UTC)


def reauthenticated_recently(request) -> bool:
    """Whether a step-up authenticated this session within ``RECENT``.

    What Reveal needs. Never ``SIGNED_IN_AT``: an ordinary sign-in only
    picks an account, so it proves nothing about who is at the browser.
    """
    at = request.session.get(REAUTH_AT)
    return isinstance(at, float | int) and 0 <= now() - at < RECENT.total_seconds()


def reauth_unconfirmed(request) -> bool:
    """Whether the last step-up came back without a fresh authentication."""
    return request.session.get(REAUTH_UNCONFIRMED) is True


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
