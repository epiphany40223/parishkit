"""The help centre and topic pages for the browser tests (#2614).

Both are the real templates and topics, drawn through the views' own contexts
with the real menu: the centre at its address as an Administrator during a
campaign, ``LEADER`` as a Ministry leader and ``STAFF`` as Staff before the
campaign, and each topic an Administrator reads at its own address.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import resolve, reverse

from parishkit.stewardship.accounts import admin_context, help_views
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.help import rendering, topics

PAGE = reverse("admin:help")
LEADER = PAGE + "?as=leader"
STAFF = PAGE + "?as=staff"
TOPIC = rendering.topic_url("before-the-campaign")
READERS = {
    PAGE: (Principal(UUID(int=1), frozenset({"administrator"})), "active"),
    LEADER: (
        Principal(UUID(int=2), frozenset({"ministry_leader"}), frozenset({7})),
        "active",
    ),
    STAFF: (Principal(UUID(int=3), frozenset({"staff"})), "draft"),
}


def _campaign(state):
    """A current campaign in ``state``, with what the menu reads."""
    return SimpleNamespace(
        pk=UUID(int=2614),
        state=state,
        active_configuration=SimpleNamespace(
            name="Stewardship 2055",
            ends_at=datetime(2154, 11, 10, tzinfo=UTC),
            values={"modules": ["financial", "ministry", "census"]},
        ),
    )


def _chrome(admin, actor, campaign, path):
    """The Admin layout for ``actor`` at ``path``, with its real menu and trail."""
    match = resolve(path.partition("?")[0])
    items = admin_context._navigation_items(
        actor,
        "administrator" in actor.roles,
        campaign,
        SimpleNamespace(mode="production"),
        parishsoft_data=True,
    )
    sections, breadcrumbs = navigation.build(match, items)
    return admin | {
        "admin": "administrator" in actor.roles,
        "testing": False,
        "sections": sections,
        "breadcrumbs": breadcrumbs,
        **admin_context.help_entry(actor, match),
    }


def components(context, admin):
    """The pages a browser test opens, keyed by exact path."""
    responses = {}
    for path, (actor, state) in READERS.items():
        campaign = _campaign(state)
        responses[path] = (
            "text/html",
            render_to_string(
                "stewardship/help-centre.html",
                context
                | {"admin_chrome": _chrome(admin, actor, campaign, path)}
                | help_views.centre_context(actor, campaign),
            ),
        )
    actor = READERS[PAGE][0]
    for topic in topics.load_topics().values():
        path = rendering.topic_url(topic.slug)
        responses[path] = (
            "text/html",
            render_to_string(
                "stewardship/help-topic.html",
                context
                | {"admin_chrome": _chrome(admin, actor, _campaign("active"), path)}
                | help_views.topic_context(actor, topic),
            ),
        )
    return responses
