"""Admin pages with their Help control and the help panel (#3196).

Real pages, drawn as their views draw them with the fixtures' signed-in
chrome and the page's Help address the chrome gives it: ``CONVERTED``, Share
options on admin-page.html, ``CLASSIC``, Parish settings on
admin-base.html, and ``REVIEW``, Review one at a time's Member page
(review_wizard_components' second page), whose Help opens its topic at a
section, and ``ERROR``, Users' stale-page refusal (error.html), which keeps
the failed page's Help. None draws an About panel. The panel's read of a topic is
answered by ``answer``, the real view's fragment, which a test routes.
"""

from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import help_views
from parishkit.stewardship.accounts.parish_views import ParishForm
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.share_forms import (
    ShareOptions,
    default_share_options,
)
from parishkit.stewardship.help import control, rendering, topics

from . import review_wizard_components as review
from .settings_components import share_preview_words

CONVERTED = "/page-help/share-options"
CLASSIC = "/page-help/parish-settings"
REVIEW = "/page-help/review-wizard"
ERROR = "/page-help/error"
# Each page's topic, which its Help control opens.
TOPICS = {
    CONVERTED: "share-options",
    CLASSIC: "parish-settings",
    REVIEW: "review-one-at-a-time",
    ERROR: "users",
}
# The same page without its Help control, as review_wizard_components
# serves it.
REVIEW_WITHOUT = review.PAGE_PATHS[1]
READER = Principal(UUID(int=1), frozenset({"administrator"}))


def answer(path):
    """``(status, headers, body)`` of the panel's read of ``path``, as
    ``help_views.help_topic`` answers it for an Administrator."""
    slug = path.removeprefix("/admin/help/").strip("/")
    topic = topics.load_topics().get(slug)
    if topic is None:
        return 404, {"Content-Type": "text/plain"}, ""
    response = help_views._panel_answer(help_views.panel_context(READER, topic))
    response["Cache-Control"] = "no-store"
    return 200, dict(response.items()), response.content.decode()


def components(context, admin):
    """The pages, keyed by path."""
    pages = {}
    form = ParishForm(
        initial={
            "name": "Sample Parish",
            "website": "https://example.org",
            "timezone": "America/New_York",
            "phone": "+12125551234",
            "base_digest": "a" * 64,
        }
    )
    pages[CLASSIC] = render_to_string(
        "stewardship/parish-settings.html",
        context
        | {
            "admin_chrome": admin | {"page_help": rendering.topic_url(TOPICS[CLASSIC])},
            "configuration": {"mode": "testing", "testing_recipient": "t@example.org"},
            "form": form,
            "page_url": CLASSIC,
            "refresh_url": CLASSIC,
            "errors": [],
        },
    )
    options = default_share_options()
    pages[CONVERTED] = render_to_string(
        "stewardship/share-settings.html",
        context
        | {
            "admin_chrome": admin
            | {"page_help": rendering.topic_url(TOPICS[CONVERTED])},
            "campaign": {
                "pk": UUID(int=3196),
                "active_configuration": {"name": "Sample campaign"},
            },
            "formset": ShareOptions(None, prefix="options", previous=options),
            "short_only": False,
            "preview_words": share_preview_words(),
            "base_digest": "a" * 64,
            "page_url": CONVERTED,
            "refresh_url": CONVERTED,
            "errors": [],
        },
    )
    configuration, page_chrome = review.chrome(admin, review.STAFF, {})
    match = SimpleNamespace(url_name="review_wizard_page", namespace="admin", kwargs={})
    pages[REVIEW] = render_to_string(
        "stewardship/review-wizard-page.html",
        context
        | {
            "admin_chrome": page_chrome
            | {"page_help": control.page_help(review.STAFF, match)},
            "principal": review.STAFF,
            "configuration": configuration,
        }
        | review.page_context(2),
    )
    pages[ERROR] = render_to_string(
        "stewardship/error.html",
        context
        | {
            "admin_chrome": admin | {"page_help": rendering.topic_url(TOPICS[ERROR])},
            "admin": True,
            "title": "This page is out of date",
            "error_messages": ["Reload the page and try again."],
            "home": "/admin/",
            "home_label": "Administration home",
        },
    )
    return {path: ("text/html", html) for path, html in pages.items()}
