"""The refusal for a current Admin session whose role lacks a page (#1924).

A signed-in Staff user or Ministry leader who opens an Administrator page
(from a bookmark or a pasted link) used to get the generic denial, which
says to sign in again. Signing in again cannot help: the role is the
reason. This refusal says so in fixed, reviewed words, naming the roles
that hold the page's capability, and links to Home instead of the sign-in
page. It is still a 403 with the closed ``denied`` code and refusal-log
reason. Only a current session reaches it: a missing or ended one gets the
signed-out refusal (``signed_out``), which says only to sign in, so a
visitor without one learns nothing new.
"""

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.namespaces import ADMIN_HOME
from parishkit.stewardship.web.refusals import (
    AccessDenied,
    UserFacingDenied,
    UserFacingSignedOut,
    annotate,
)

from .policy import (
    LEADER_CAPABILITIES,
    PLEDGE_CAPABILITIES,
    STAFF_CAPABILITIES,
    Capability,
    allows,
)

# The sentence for each role level a capability needs. Fixed literals only:
# never the capability's own name.
_FOR_ADMINISTRATORS = _(
    "This page is for Administrators. Your access doesn't include it."
)
_FOR_STAFF = _(
    "This page is for Administrators and Staff. Your access doesn't include it."
)
# A page (or a page's part) that needs the Family pledges designation
# (#3018): naming the designation tells a Staff member what to ask for.
_FOR_PLEDGES = _(
    "This page is for people designated to see individual Family pledges. "
    "Your access doesn't include it."
)


class RoleDenied(UserFacingDenied):
    """A current session whose role lacks the page's capability (HTTP 403).

    Its own type, so that views with their own error pages (System logs,
    Sent mail) can answer it with the shared role refusal (``response``)
    while every other ``PermissionError`` keeps their page. Signing in
    again cannot help, so the error page offers no Sign in again.
    """

    offers_sign_in = False


# The refusals a view with its own error page (System logs, System health,
# Sent mail) still answers with the shared typed 403 (``response``): a
# role that lacks the page (#1924), and an ended session, whose page load
# the browser-error middleware sends to the sign-in page (#2062). Every
# other ``PermissionError`` keeps the view's own page.
SHARED_REFUSALS = (RoleDenied, UserFacingSignedOut)


def signed_out():
    """The refusal for a request with no current Admin session.

    For an ended session (idle timeout, sign-out in another tab,
    revocation) and for none at all. A browser's page load (GET) with it
    goes to the sign-in page instead of an error page
    (``web.error_pages``, #2058); scripts and in-place regions still get
    this 403.
    """
    return UserFacingSignedOut(
        _(
            "Your sign-in has ended, for example after an hour without "
            "activity or after signing out in another tab."
        ),
        fix=_("Sign in again to continue."),
        link="/admin/login",
        link_label=_("Sign in"),
    )


def role_denied(capability):
    """The exception for a current principal that lacks ``capability``.

    Only a capability that no Ministry leader holds gets the role wording.
    A Ministry leader's capabilities are scoped to the Ministries it leads,
    so their refusals are about scope, not role, and keep the generic
    denial; so do the Family capabilities, which no Admin page checks. A
    capability of the Family pledges designation (#3018) names it.
    """
    if capability in LEADER_CAPABILITIES or capability in {
        Capability.FAMILY_READ,
        Capability.FAMILY_SUBMIT,
    }:
        return AccessDenied("Access is unavailable.")
    if capability in PLEDGE_CAPABILITIES:
        return role_denied_for("pledges")
    staff = capability in STAFF_CAPABILITIES
    return role_denied_for("staff" if staff else "administrator")


# Each refusal level's sentence.
_LEVEL_SENTENCES = {
    "staff": _FOR_STAFF,
    "administrator": _FOR_ADMINISTRATORS,
    "pledges": _FOR_PLEDGES,
}


def role_denied_for(level):
    """The role refusal for a page gated by role level, not one capability.

    ``level`` is ``"staff"`` (Administrators and Staff), ``"administrator"``
    (Administrators only) or ``"pledges"`` (the Family pledges designation,
    #3018). For pages that check a role or a set of sections directly, so
    they need not borrow an unrelated capability to name who may open them.
    The caller has already checked that the session is current.
    """
    if level not in _LEVEL_SENTENCES:
        raise ValueError("A role refusal level is staff, administrator or pledges.")
    return RoleDenied(
        _LEVEL_SENTENCES[level],
        fix=_(
            "Choose a page from the menu, or ask a parish Administrator if you "
            "need this one."
        ),
        link=ADMIN_HOME,
        # The answer renames it for a reader whose menu calls that page My
        # review work (web.error_pages._home_label, #3417).
        link_label=_("Go to Home"),
    )


def require_role(actor, level):
    """Return ``actor`` if it holds role ``level``, else raise its refusal.

    ``"administrator"`` needs the Administrator role; ``"staff"`` needs the
    Administrator or Staff role. ``None`` (no current session) gets the
    signed-out refusal, as in ``require``.
    """
    if actor is None:
        raise signed_out()
    allowed = {"administrator", level}
    if not allowed & actor.roles:
        raise role_denied_for(level)
    return actor


def require(actor, capability):
    """Return ``actor`` if it may use ``capability``, else raise its refusal.

    ``actor`` is ``authenticated_admin``'s result: ``None`` (no current
    session) gets the signed-out refusal, which tells the person to sign in
    again (#2058); a current principal without the capability gets
    ``role_denied``.
    """
    if actor is None:
        raise signed_out()
    if not allows(actor, capability):
        raise role_denied(capability)
    return actor


def response(error):
    """The typed 403 for a ``SHARED_REFUSALS`` error, for views that answer.

    For a ``RoleDenied`` the browser-error middleware shows people the
    standard error page (no Sign in again, a link home); for the signed-out
    refusal it sends a page load to the sign-in page (#2062). Scripts and
    in-place regions get the same refusal as JSON.
    """
    return annotate(
        validation_response(
            [FieldError(ErrorCode.DENIED)], status=403, refusal=error.refusal
        ),
        error,
    )


def signed_out_response():
    """The typed signed-out 403, for a view that finds no current session.

    For views that check ``authenticated_admin`` themselves rather than
    raising (Background work): a page load goes to the sign-in page, and
    scripts keep the 403 (#2062).
    """
    return response(signed_out())
