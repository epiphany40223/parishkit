"""Draw a help topic as sanitized HTML.

A topic is drawn once per process for each kind of reader that sees it
(``access.reader_of``: a role, and whether a Ministry leader leads any
Ministry), from the parsed Markdown (raw HTML off) with a short token pass
for headings' anchors and for ``page:`` and ``help:`` links; nh3 then keeps
only the few tags a topic uses. Nothing here writes a script, a style or an
event handler, so the portal's content security policy is unchanged.
"""

from dataclasses import replace
from functools import cache
from types import MappingProxyType

import nh3
from django.urls import reverse
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts.policy import role_level

from .access import may_open, reader_of, sees
from .topics import (
    HELP_LINK,
    MARKDOWN,
    PAGE_LINK,
    PageRef,
    help_target,
    load_topics,
)

TAGS = frozenset(
    {
        "a",
        "blockquote",
        "br",
        "code",
        "em",
        "h2",
        "h3",
        "h4",
        "h5",
        "li",
        "ol",
        "p",
        "strong",
        "ul",
    }
)
ATTRIBUTES = {
    "a": {"href"},
    **{tag: {"id"} for tag in ("h2", "h3", "h4", "h5")},
    "ol": {"start"},
}
# In the help panel the panel's heading is an h2 and the topic's title an h3
# (UI-R-006, the panel's answer), so a topic's ## and ### headings are drawn
# a level lower there than on its own page.
PANEL_LEVELS = MappingProxyType({"h2": "h4", "h3": "h5"})


def anchor_id(slug, anchor):
    """The HTML id of a topic's heading, its own on any page that shows it."""
    return f"help-{slug}-{anchor}"


def topic_url(slug, anchor=None):
    """A topic's address in the help centre, at one of its headings if given."""
    fragment = f"#{anchor_id(slug, anchor)}" if anchor else ""
    return reverse("admin:help_topic", args=[slug]) + fragment


def link_target(address, reader, topics):
    """The address a link leads to for ``reader``, or None where it may not go."""
    if address.startswith(PAGE_LINK):
        page = PageRef.parse(address.removeprefix(PAGE_LINK))
        return page.url() if may_open(reader, page.key) else None
    if address.startswith(HELP_LINK):
        slug, anchor = help_target(address)
        topic = topics[slug]
        roles = topic.anchors[anchor] if anchor else topic.roles
        shown = sees(reader, topic) and role_level(reader.roles) in roles
        return topic_url(slug, anchor) if shown else None
    return address


def _inline(token, reader, topics):
    """An inline token with its links resolved for ``reader``.

    A link ``reader`` may not follow loses its tags and keeps its words, so a
    person reads what to ask for without meeting a refusal.
    """
    children, dropped = [], False
    for child in token.children:
        if child.type == "link_open":
            target = link_target(child.attrGet("href"), reader, topics)
            dropped = target is None
            child = replace(child, attrs={"href": target})
        if not (dropped and child.type in {"link_open", "link_close"}):
            children.append(child)
    return replace(token, children=children)


def draw(topic, reader, topics, levels=MappingProxyType({})):
    """The topic's HTML for ``reader``, before it is sanitized.

    ``levels`` maps a heading's tag to the one it is drawn as
    (``PANEL_LEVELS`` in the help panel).
    """
    tokens = []
    for section in topic.sections:
        if role_level(reader.roles) not in section.roles:
            continue
        for token in section.tokens:
            if token.type == "inline":
                token = _inline(token, reader, topics)
            elif token.attrGet("id"):
                anchor = anchor_id(topic.slug, token.attrGet("id"))
                token = replace(token, attrs={"id": anchor})
            if token.type in {"heading_open", "heading_close"}:
                token = replace(token, tag=levels.get(token.tag, token.tag))
            tokens.append(token)
    return MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})


def sanitize(html):
    """Only a topic's few tags and attributes, and https or portal addresses."""
    return nh3.clean(
        html,
        tags=set(TAGS),
        attributes=ATTRIBUTES,
        url_schemes={"https"},
        link_rel=None,
    )


@cache
def _html(slug, reader, panel):
    """A topic's HTML for ``reader``, drawn once per process for each place."""
    topics = load_topics()
    levels = PANEL_LEVELS if panel else MappingProxyType({})
    return sanitize(draw(topics[slug], reader, topics, levels))


def topic_html(slug, principal, *, panel=False):
    """Topic ``slug`` as HTML safe to show, with the sections ``principal`` sees.

    Empty for a topic ``principal`` does not see. The title, the summary and
    the audience's label are the page's to draw. With ``panel``, its
    headings are a level lower, for the help panel (``PANEL_LEVELS``).
    """
    if not sees(principal, load_topics()[slug]):
        return mark_safe("")
    return mark_safe(_html(slug, reader_of(principal), panel))
