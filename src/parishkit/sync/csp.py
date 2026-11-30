"""The Content-Security-Policy every Sync response carries (UI-S-001).

Django 5.2 has no CSP support of its own, so this middleware sets one fixed
policy on every response, error pages and refusals included. Pages carry no
inline script, inline style, ``style`` attribute or event-handler attribute,
and load script, style, images and fonts only from Sync's own static files
(UI-S-002), so the policy needs neither ``'unsafe-inline'`` nor
``'unsafe-eval'``. ``connect-src 'self'`` admits the in-place helper's
``fetch`` calls; ``img-src 'self'`` covers the icon sprite's ``<use>``
references as well as images.

``form-action 'self'`` also governs the redirects that follow a form
submission (Chromium enforces it on the whole chain). The sign-in page's
button POSTs to Sync's own start view, which redirects to the identity
provider, so that one page allows the configured provider's authorization
origin as well (``accounts.outcomes`` sets ``csp_form_action`` on its
response; ``accounts.providers.AUTHORIZATION_ORIGINS`` knows the origin):
only that origin, never a wildcard, and only on the page that holds the
form. Every other response keeps ``form-action 'self'``.
"""

DIRECTIVES = (
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "font-src 'self'",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "base-uri 'none'",
    "object-src 'none'",
)


def policy(form_action: tuple[str, ...] = ()) -> str:
    """The policy, with ``form_action`` origins added to ``'self'``."""
    return "; ".join(
        " ".join(("form-action", "'self'", *form_action))
        if directive.startswith("form-action")
        else directive
        for directive in DIRECTIVES
    )


# The one policy every response carries unless it names a form-action origin.
POLICY = policy()


class ContentSecurityPolicyMiddleware:
    """Set the one policy on every response.

    It sits near the top of ``MIDDLEWARE`` so that responses produced by
    inner middleware (the CSRF failure view, the maintenance barrier, the
    sign-in redirect) and by Django's exception handling (404, 500) all pass
    through it on the way out.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        extra = tuple(getattr(response, "csp_form_action", ()))
        response["Content-Security-Policy"] = policy(extra) if extra else POLICY
        return response
