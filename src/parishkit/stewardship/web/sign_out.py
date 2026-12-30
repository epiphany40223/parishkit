"""A plain visit to a sign-out address (#4011).

Only the button's POST signs anybody out. A browser comes by GET when the page
shown while web is stopped loads itself again at the address the button posted to,
and that sign-out never ran. The visit goes to the matching sign-in page, and one
whose browser still sent a session cookie says there that signing out did not finish.
"""

from django.http import HttpResponseRedirect

from .namespaces import cookie_namespace, is_admin

# The fixed flag of the sign-in page's notice; its value never varies.
FLAG = "signout"
UNFINISHED = "unfinished"


def unfinished_address(*, admin=False):
    """The fixed sign-in address whose page says that signing out didn't finish.

    That page shows it only to a browser that still has the session's cookie.
    """
    return f"{'/admin/login' if admin else '/'}?{FLAG}={UNFINISHED}"


def _has_cookie(request):
    """Whether the browser sent this namespace's session cookie; it is not read."""
    return bool(request.COOKIES.get(cookie_namespace(request)[0]))


def unfinished_redirect(request):
    """The answer to a GET or HEAD of a sign-out address. It reads no session, and
    nothing the browser sends chooses the address (SEC-R-002).
    """
    admin = is_admin(request)
    if _has_cookie(request):
        return HttpResponseRedirect(unfinished_address(admin=admin))
    return HttpResponseRedirect("/admin/login" if admin else "/")


def is_unfinished(request):
    """Whether a sign-in page shows the notice, with its Sign out button."""
    return request.GET.get(FLAG) == UNFINISHED and _has_cookie(request)
