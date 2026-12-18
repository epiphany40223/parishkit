"""Admin pages with their Help control and the help panel (#3196).

Real pages, drawn as their views draw them with the fixtures' signed-in
chrome and the page's Help address the chrome gives it: ``CONVERTED``, Share
options on admin-page.html, ``CLASSIC``, a page on admin-base.html at
Parish settings' topic (drawn from a template of its own since Parish
settings converted, #3072: the classic pages left are the setup wizard's,
which have no topic yet), and ``REVIEW``, Review one at a time's Member page
(review_wizard_components' second page), whose Help opens its topic at a
section, and ``ERROR``, Users' stale-page refusal (error.html), which keeps
the failed page's Help. None draws an About panel. ``GREYED`` are a converted and
a classic page before the first ParishSoft download, whose own link to
Ministries is greyed out, as is the one in the topic their Help opens
(#3202). The panel's read of a topic is
answered by ``answer``, the real view's fragment, which a test routes, with
that same menu.
"""

from types import SimpleNamespace
from uuid import UUID

from django.template import engines
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_context, help_views
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.share_forms import (
    ShareOptions,
    default_share_options,
)
from parishkit.stewardship.help import control, rendering, topics

from . import review_wizard_components as review
from .menu_components import CAMPAIGN
from .settings_components import share_preview_words

CONVERTED = "/page-help/share-options"
CLASSIC = "/page-help/parish-settings"
REVIEW = "/page-help/review-wizard"
ERROR = "/page-help/error"
# A page on each base, by its base, whose topic links a page greyed out now.
GREYED = {
    "admin-page.html": "/page-help/greyed-converted",
    "admin-base.html": "/page-help/greyed-classic",
}
# Each page's topic, which its Help control opens.
TOPICS = {
    CONVERTED: "share-options",
    CLASSIC: "parish-settings",
    REVIEW: "review-one-at-a-time",
    ERROR: "users",
    **dict.fromkeys(GREYED.values(), "users"),
}
# The same page without its Help control, as review_wizard_components
# serves it.
REVIEW_WITHOUT = review.PAGE_PATHS[1]
READER = Principal(UUID(int=1), frozenset({"administrator"}))

# A page whose own link to Ministries is greyed out too, with the Help control
# where its base has it.
GREYED_PAGE = (
    "{{% extends 'stewardship/{base}' %}}{{% load stewardship %}}"
    "{{% block heading %}}Users{{% endblock %}}{{% block content %}}{heading}"
    '<p id="own-links">The page links {{% menu_link "ministries" "Ministries" %}}'
    ' and <a href="/admin/">Home</a>.</p>{{% endblock %}}'
)
CLASSIC_HEADING = '<h1>Users</h1>{% include "stewardship/help-control.html" %}'
# A classic page at Parish settings' topic, its control after its heading.
CLASSIC_PAGE = (
    "{% extends 'stewardship/admin-base.html' %}{% block title %}Parish settings"
    '{% endblock %}{% block content %}<h1>Parish settings</h1>{% include "'
    "stewardship/help-control.html\" %}<p>The parish's name, website, time zone"
    " and telephone.</p>{% endblock %}"
)


def menu():
    """The chrome's menu before the first ParishSoft download, which greys
    out Ministries: the entries and the state ``menu_link`` reads."""
    configuration = SimpleNamespace(mode="testing")
    state = admin_context.menu_state(CAMPAIGN, configuration, False)
    items = admin_context._navigation_items(
        READER, True, CAMPAIGN, configuration, state.parishsoft_data
    )
    return {"entries": {item.name: item for item in items}, "menu_state": state}


def answer(path):
    """``(status, headers, body)`` of the panel's read of ``path``, as
    ``help_views.help_topic`` answers it for an Administrator before the
    first ParishSoft download. No request: the chrome it would add is given.
    """
    slug = path.removeprefix("/admin/help/").strip("/")
    topic = topics.load_topics().get(slug)
    if topic is None:
        return 404, {"Content-Type": "text/plain"}, ""
    context = help_views.panel_context(READER, topic) | {"admin_chrome": menu()}
    response = help_views._panel_answer(None, context)
    response["Cache-Control"] = "no-store"
    return 200, dict(response.items()), response.content.decode()


def components(context, admin):
    """The pages, keyed by path."""
    pages = {}
    pages[CLASSIC] = (
        engines["django"]
        .from_string(CLASSIC_PAGE)
        .render(
            context
            | {
                "admin_chrome": admin
                | {"page_help": rendering.topic_url(TOPICS[CLASSIC])}
            }
        )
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
    for base, path in GREYED.items():
        heading = CLASSIC_HEADING if base == "admin-base.html" else ""
        source = GREYED_PAGE.format(base=base, heading=heading)
        chrome = admin | menu() | {"page_help": rendering.topic_url(TOPICS[path])}
        pages[path] = (
            engines["django"]
            .from_string(source)
            .render(context | {"admin_chrome": chrome})
        )
    return {path: ("text/html", html) for path, html in pages.items()}
