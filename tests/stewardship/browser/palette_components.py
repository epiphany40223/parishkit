"""Pages drawn in each of the six palettes (#3012).

``settings(code)`` is Parish settings with that palette in force and chosen;
``FAMILY`` the Family sign-in page in Forest green; ``CHARTS`` Campaign
comparison, whose charts use the accent, in Purple. ``REVIEW`` answers Parish
settings' Review of a change from teal to Purple.
"""

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.parish_views import PALETTE_NOTE, ParishForm
from parishkit.stewardship.web.design_tokens import PALETTES, using_palette

from . import comparison_components
from .settings_components import PARISH, VALUES

REVIEW = "/palettes/review"
FAMILY = "/palettes/green/family"
CHARTS = "/palettes/purple/charts"


def settings(code):
    """Parish settings in palette ``code``."""
    return f"/palettes/{code}/settings"


def components(context, admin):
    """Every page above, rendered by the real templates."""
    pages = {
        REVIEW: (
            "text/html",
            render_to_string(
                "stewardship/parish-settings-review.html",
                {
                    "review": {
                        "changes": [
                            {
                                "label": "Colors",
                                "before": PALETTES["teal"].name,
                                "after": PALETTES["purple"].name,
                            }
                        ],
                        "notes": [PALETTE_NOTE],
                        "preview": "synthetic-signed-intent",
                    }
                },
            ),
        )
    }
    for code in PALETTES:
        with using_palette(code):
            form = ParishForm(
                initial=VALUES | {"palette": code, "base_digest": "a" * 64}
            )
            pages[settings(code)] = (
                "text/html",
                render_to_string(
                    "stewardship/parish-settings.html",
                    context
                    | {
                        "admin_chrome": admin,
                        "configuration": {
                            "mode": "testing",
                            "testing_recipient": "testing@example.org",
                        },
                        "form": form,
                        "page_url": PARISH,
                        "refresh_url": settings(code),
                        "errors": [],
                    },
                ),
            )
    with using_palette("green"):
        pages[FAMILY] = (
            "text/html",
            render_to_string("stewardship/family-login.html", context),
        )
    with using_palette("purple"):
        drawn = comparison_components.components(context, admin)
        pages[CHARTS] = drawn["/campaign-comparison"]
    return pages
