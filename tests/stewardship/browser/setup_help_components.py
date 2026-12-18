"""Setup wizard pages with their Help control, in the setup chrome (#3196).

Real setup pages drawn as their views draw them, with the chrome they get
while setup is pending: no menu, no Help in the sidebar's foot (the help
centre is closed until setup completes), and the page's own Help control at
its section of the Set up Stewardship topic, as ``control.page_help`` gives
an Administrator during setup. ``HELP_PAGES`` maps each page's path to its
route and argument, so a test can check the address it opens.
"""

from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.setup_credential_views import SetupCredentialForm
from parishkit.stewardship.accounts.setup_forms import FORMS
from parishkit.stewardship.accounts.setup_wizard import BY_KEY
from parishkit.stewardship.help import control

OVERVIEW = "/page-help/setup"
PARISH = "/page-help/setup-parish"
GOOGLE = "/page-help/setup-google-workspace"
FINISHING = "/page-help/setup-finishing"
# Each page's route and its one argument, as the setup wizard names them.
HELP_PAGES = {
    OVERVIEW: ("setup", None),
    PARISH: ("setup_step", "parish"),
    GOOGLE: ("setup_credential", "google_workspace"),
    FINISHING: ("setup_finishing", None),
}
ADMINISTRATOR = Principal(UUID(int=1), frozenset({"administrator"}))


def address(path):
    """The Help address of the page at ``path``, as the setup chrome gives it."""
    route, argument = HELP_PAGES[path]
    match = SimpleNamespace(
        url_name=route,
        namespace="admin",
        kwargs={"arg": argument} if argument else {},
    )
    return control.page_help(ADMINISTRATOR, match, "setup")


def components(context, admin, setup_draft, finishing):
    """The four pages, keyed by path."""

    def chrome(path):
        """The setup chrome, with the page's own Help address."""
        return admin | {
            "setup_pending": True,
            "setup_url": "/admin/setup",
            "sections": [],
            "breadcrumbs": [],
            "help_url": None,
            "page_help": address(path),
        }

    pages = {
        OVERVIEW: (
            "setup.html",
            {"draft": setup_draft, "wizard": None, "expired": False},
        ),
        PARISH: (
            "setup-step.html",
            {
                "draft": setup_draft,
                "form": FORMS["parish"](),
                "step": "parish",
                "step_label": BY_KEY["parish"].label,
            },
        ),
        GOOGLE: (
            "setup-credential.html",
            {
                "draft": setup_draft,
                "form": SetupCredentialForm("google_workspace"),
                "target": "google_workspace",
                "label": "Google Workspace",
                "step_label": BY_KEY["google_workspace"].label,
            },
        ),
        FINISHING: ("setup-cancel.html", finishing),
    }
    return {
        path: (
            "text/html",
            render_to_string(
                f"stewardship/{template}",
                context | values | {"admin_chrome": chrome(path)},
            ),
        )
        for path, (template, values) in pages.items()
    }
