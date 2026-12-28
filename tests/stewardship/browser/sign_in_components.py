"""Admin sign-in, its refusals and Open form's two pages, in every state (#3076).

Each page is drawn as its view draws it: with no one signed in (the bare
shell), except Open form's two, which a signed-in person sees with the menu
and which also stand signed out here (an Admin session that has just ended).
``login_denial`` draws the refusals itself.

The pages above have no parish (before setup); the ``BRANDED`` ones show
the parish's logo and name at the top of the card (#3153), as the Family
sign-in card does, with ``menu_components``' logo or its wordmark, or the
name alone.
"""

from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.web.security import login_denial

from .hosted_file_components import IMAGE_TOKEN
from .menu_components import BRANDING, WIDE_BRANDING

SIGN_IN = "Administration sign-in"
LOCAL = "Local test sign-in"
HANDOFF = "Opening the Family form"
REFUSED = "Open form not available"

# The sign-in page, plain and with each notice it can show.
PLAIN = "/sign-in/plain"
ENDED = "/sign-in/ended"
CANCELLED = "/sign-in/setup-cancelled"
UNFINISHED = "/sign-in/sign-out-unfinished"
FAMILY_UNFINISHED = "/family-login/sign-out-unfinished"
FINISHING = "/sign-in/setup-cancelled-finishing"
# The local laptop environment's two forms of it, and its own sign-in page.
LAPTOP = "/sign-in/laptop"
LAPTOP_GOOGLE = "/sign-in/laptop-google"
LOCAL_LINK = "/sign-in/local-link"
# Open form's hand-off and refusal, signed in and signed out.
HANDOFF_SIGNED_IN = "/open-form/handoff"
HANDOFF_SIGNED_OUT = "/open-form/handoff-signed-out"
REFUSED_SIGNED_IN = "/open-form/refused"
REFUSED_SIGNED_OUT = "/open-form/refused-signed-out"

# Each refusal kind's path and heading.
DENIED = {
    "unavailable": ("/sign-in/unavailable", "Sign-in temporarily unavailable"),
    "no_access": ("/sign-in/no-access", "No access with this account"),
    "unfinished": ("/sign-in/unfinished", "Sign-in didn't finish"),
    "clock": ("/sign-in/clock", "Sign-in didn't finish"),
    "busy": ("/sign-in/busy", "Sign-in is busy right now"),
    "rate_limited": ("/sign-in/too-many", "Too many sign-in attempts"),
    "": ("/sign-in/denied", "Access unavailable"),
}
# A refusal that also shows the parish's own text, with a wide image.
PARISH_TEXT = "/sign-in/denied-parish-text"
PARISH_CONTENT = (
    "<p>Call the parish office for help.</p><ul><li>Weekdays, 9 to 5</li></ul>"
    f'<p><img src="/files/{IMAGE_TOKEN}" alt="A wide picture" width="1024" '
    'height="512"></p>'
)
# As long as the address field allows a local part, with nowhere to break.
ADDRESS = "a-very-long-mailbox-name-for-one-ministry-leader@mail.example.org"

# The parish's logo and name on the card (#3153): the sign-in page with the
# square logo, the wordmark and the name alone; a refusal drawn by
# login_denial; the local sign-in; and Open form's refusal, signed out and
# signed in (where the menu names the parish and the card's brand is not
# drawn).
SIGN_IN_LOGO = "/sign-in/logo"
SIGN_IN_WORDMARK = "/sign-in/wordmark"
SIGN_IN_NAME = "/sign-in/name-only"
NO_ACCESS_LOGO = "/sign-in/no-access-logo"
LOCAL_LOGO = "/sign-in/local-link-logo"
REFUSED_LOGO_SIGNED_OUT = "/open-form/refused-signed-out-logo"
REFUSED_LOGO_SIGNED_IN = "/open-form/refused-logo"
NAME_ONLY = {"parish_branding": {"name": "Saint Example Parish"}}
# A parish name with nowhere to break (the name allows 254 characters): the
# card must wrap it, not scroll sideways at 320 px. The Admin sign-in page
# and a refusal, with and without the logo, and the Family sign-in card's
# refusal beside them, which wrapped it already. Path -> the page (the
# sign-in page, or a refusal kind: "code" is the Family one), and whether
# the logo shows.
LONG_NAME = "Pfarreiengemeinschaftsverwaltungsgemeinschaft"
LONG_NAMES = {
    "/sign-in/long-name": ("login", False),
    "/sign-in/long-name-logo": ("login", True),
    "/sign-in/unfinished-long-name": ("unfinished", False),
    "/sign-in/unfinished-long-name-logo": ("unfinished", True),
    "/sign-in/family-long-name": ("code", False),
    "/sign-in/family-long-name-logo": ("code", True),
}
# Each branded page: its heading, and the brand's words on the card (None
# where the menu stands instead).
BRANDED = {
    SIGN_IN_LOGO: (SIGN_IN, "Saint Example Parish"),
    SIGN_IN_WORDMARK: (SIGN_IN, "Saint Example Parish"),
    SIGN_IN_NAME: (SIGN_IN, "Saint Example Parish"),
    NO_ACCESS_LOGO: ("No access with this account", "Saint Example Parish"),
    LOCAL_LOGO: (LOCAL, "Saint Example Parish"),
    REFUSED_LOGO_SIGNED_OUT: (REFUSED, "Saint Example Parish"),
    REFUSED_LOGO_SIGNED_IN: (REFUSED, None),
}

# The sign-in page's states: path -> its own context.
LOGINS = {
    PLAIN: {},
    ENDED: {"ended": True, "next": "/admin/users?page=2"},
    CANCELLED: {"setup_cancelled": True},
    UNFINISHED: {"signout_unfinished": True},
    FINISHING: {"setup_cancelled": True, "setup_finishing": True},
    LAPTOP: {"local_environment": True},
    LAPTOP_GOOGLE: {"local_environment": True, "google_sign_in": True},
}


def components(context, admin):
    """Each page state by its path, with and without the menu ``admin``."""
    drawn = {}

    def draw(path, template, **values):
        """Render ``template`` for ``path``."""
        page = render_to_string(f"stewardship/{template}.html", context | values)
        drawn[path] = ("text/html", page)

    for path, values in LOGINS.items():
        draw(path, "login", **values)
    draw(FAMILY_UNFINISHED, "family-login", signout_unfinished=True)
    draw(LOCAL_LINK, "local-sign-in", local_environment=True)
    handoff = {
        "secret": "A" * 43,
        "action": reverse("family:assisted"),
        "return_url": reverse("admin:timeline", args=[UUID(int=81)]),
    }
    draw(HANDOFF_SIGNED_OUT, "open-form-handoff", **handoff)
    draw(HANDOFF_SIGNED_IN, "open-form-handoff", admin_chrome=admin, **handoff)
    draw(REFUSED_SIGNED_OUT, "open-form-refused")
    draw(REFUSED_SIGNED_IN, "open-form-refused", admin_chrome=admin)

    def refusal(kind, content=""):
        """The refusal page of ``kind``, as ``login_denial`` answers it."""
        named = {"account": ADDRESS, "csrf_token": "x" * 64}
        extra = named if kind == "no_access" else {}
        response = login_denial(admin=True, kind=kind, public_content=content, **extra)
        return ("text/html", response.content.decode())

    for kind, (path, _heading) in DENIED.items():
        drawn[path] = refusal(kind)
    drawn[PARISH_TEXT] = refusal("", PARISH_CONTENT)

    draw(SIGN_IN_LOGO, "login", **BRANDING)
    draw(SIGN_IN_WORDMARK, "login", **WIDE_BRANDING)
    draw(SIGN_IN_NAME, "login", **NAME_ONLY)
    draw(LOCAL_LOGO, "local-sign-in", local_environment=True, **BRANDING)
    draw(REFUSED_LOGO_SIGNED_OUT, "open-form-refused", **BRANDING)
    draw(REFUSED_LOGO_SIGNED_IN, "open-form-refused", admin_chrome=admin, **BRANDING)
    # A refusal has no request: login_denial takes the parish from the
    # request's lookup, which a caller's branding stands in for here.
    drawn[NO_ACCESS_LOGO] = (
        "text/html",
        login_denial(
            admin=True,
            kind="no_access",
            account=ADDRESS,
            csrf_token="x" * 64,
            branding=BRANDING["parish_branding"],
        ).content.decode(),
    )

    for path, (kind, logo) in LONG_NAMES.items():
        branding = (BRANDING["parish_branding"] if logo else {}) | {"name": LONG_NAME}
        if kind == "login":
            draw(path, "login", parish_branding=branding)
        else:
            response = login_denial(admin=kind != "code", kind=kind, branding=branding)
            drawn[path] = ("text/html", response.content.decode())
    return drawn
