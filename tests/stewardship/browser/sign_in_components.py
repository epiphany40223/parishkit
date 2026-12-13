"""Admin sign-in, its refusals and Open form's two pages, in every state (#3076).

Each page is drawn as its view draws it: with no one signed in (the bare
shell), except Open form's two, which a signed-in person sees with the menu
and which also stand signed out here (an Admin session that has just ended).
``login_denial`` draws the refusals itself.
"""

from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.web.security import login_denial

from .hosted_file_components import IMAGE_TOKEN

SIGN_IN = "Administration sign-in"
LOCAL = "Local test sign-in"
HANDOFF = "Opening the Family form"
REFUSED = "Open form not available"

# The sign-in page, plain and with each notice it can show.
PLAIN = "/sign-in/plain"
ENDED = "/sign-in/ended"
CANCELLED = "/sign-in/setup-cancelled"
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

# The sign-in page's states: path -> its own context.
LOGINS = {
    PLAIN: {},
    ENDED: {"ended": True, "next": "/admin/users?page=2"},
    CANCELLED: {"setup_cancelled": True},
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
    return drawn
