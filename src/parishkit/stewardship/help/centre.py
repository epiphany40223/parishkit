"""What the help centre shows a reader: the guide, the topics and the glossary.

Everything here comes from the topics' files, through the role filter
(``access``) and the drawing (``rendering``), and is the same for everyone who
reads help as one stand-in (``access.reader_of``), so it is worked out once
per process for each. The campaign's phase, which changes, is the view's.
"""

import re
import unicodedata
from dataclasses import dataclass, replace
from functools import cache

from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import role_level

from . import access, rendering
from .topics import HELP_LINK, help_target, inlines, links, load_topics, plain

# The topics the centre shows in places of their own, not in its lists.
START = "getting-started"
GUIDES = {
    "before": "before-the-campaign",
    "during": "during-the-campaign",
    "after": "after-the-campaign",
}
LEADERS = "for-ministry-leaders"
GLOSSARY = "glossary"
PLACED = frozenset({START, *GUIDES.values(), LEADERS, GLOSSARY})

# The headings of the parts that no topic names.
HEADINGS = {"start": _("Getting started"), "topics": _("Topics")}
AUDIENCES = {
    "staff": (_("Running the campaign"), _("For Staff and Ministry leaders")),
    "it": (_("Setting up and keeping it running"), _("For IT staff")),
}
# The phase of each campaign state whose phase is certain. A campaign being
# purged, or none at all, is in no phase, so nothing is marked.
PHASES = {
    "draft": "before",
    "scheduled": "before",
    "active": "during",
    "closed": "after",
    "archived": "after",
}


@dataclass(frozen=True)
class Item:
    """One thing the centre lists: its link, its summary and its search words.

    ``badge`` says that a step is, or may need, the IT staff's.
    """

    title: str
    url: str
    summary: str
    words: str
    badge: str = ""


@dataclass(frozen=True)
class Guide:
    """A guide topic, with each of its sections as a step."""

    title: str
    url: str
    summary: str
    phase: str
    steps: tuple


@dataclass(frozen=True)
class Group:
    """One menu group's topics, under that group's name."""

    label: str
    items: tuple


@dataclass(frozen=True)
class Audience:
    """The topics of one audience, by menu group."""

    key: str
    title: str
    label: str
    groups: tuple


@dataclass(frozen=True)
class Term:
    """A glossary entry: its name, its id, its drawn text and its search words.

    ``used_in`` are the titles of the topics whose text uses its name.
    """

    title: str
    id: str
    html: str
    used_in: tuple
    words: str


@dataclass(frozen=True)
class Glossary:
    """The glossary topic, with each of its sections as a term."""

    title: str
    summary: str
    terms: tuple


@dataclass(frozen=True)
class Centre:
    """All the centre shows one kind of reader; a missing part is None or empty."""

    start: Item | None
    guides: tuple
    leaders: Guide | None
    audiences: tuple
    glossary: Glossary | None


def search_words(*texts):
    """The different words of ``texts``, for the search: lower case, no accents.

    Each follows a space, so the script looks for ``" " + typed`` to match
    the start of a word. ``help-centre-v1.js`` splits what is typed the same
    way.
    """
    text = unicodedata.normalize("NFKD", " ".join(map(str, texts)))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return "".join(f" {word}" for word in sorted(set(re.findall(r"[^\W_]+", text))))


def _sections(topic, reader):
    """The topic's sections ``reader`` sees."""
    role = role_level(reader.roles)
    return [section for section in topic.sections if role in section.roles]


def _text(section):
    """A section's words, its heading included."""
    return " ".join(plain(token) for token, _callout in inlines(section.tokens))


def audience_label(topic):
    """Who ``topic`` is for: its audience, or the Administrators who alone read it."""
    if topic.audience == "staff" and topic.roles == {"administrator"}:
        return _("For Administrators")
    return AUDIENCES[topic.audience][1]


def _item(topic, reader, *headings):
    """A topic as the centre lists it under ``headings``.

    It is found by any word its reader sees in it or over it.
    """
    return Item(
        topic.title,
        rendering.topic_url(topic.slug),
        topic.summary,
        search_words(
            *headings,
            topic.title,
            topic.summary,
            audience_label(topic),
            *(_text(section) for section in _sections(topic, reader)),
        ),
    )


def _badge(section, topics):
    """A step's badge: IT staff's where Ask IT sends them to a topic of theirs."""
    callouts = [token for token, callout in inlines(section.tokens) if callout]
    addresses = [address for token in callouts for _line, address in links(token)]
    if any(
        topics[help_target(address)[0]].audience == "it"
        for address in addresses
        if address.startswith(HELP_LINK)
    ):
        return _("IT staff")
    return _("Ask IT") if callouts else ""


def _guide(topic, reader, topics, *headings):
    """A guide topic and its steps: its sections that have a heading.

    A step is found by its card's words too: the guide's title, its summary
    and its text before the first heading, and the ``headings`` over it.
    """
    sections = _sections(topic, reader)
    card = [*headings, topic.title, topic.summary]
    card += [_text(section) for section in sections if not section.title]
    steps = []
    for section in sections:
        if section.title:
            summary = topic.steps.get(section.anchor, "")
            badge = _badge(section, topics)
            steps.append(
                Item(
                    section.title,
                    rendering.topic_url(topic.slug, section.anchor),
                    summary,
                    search_words(*card, _text(section), summary, badge),
                    badge,
                )
            )
    return Guide(
        topic.title,
        rendering.topic_url(topic.slug),
        topic.summary,
        topic.phase,
        tuple(steps),
    )


def _audience(key, topics, reader):
    """One audience's topics by menu group, in the menu's order, or None."""
    groups = {}
    for topic in topics:
        if topic.audience == key and topic.slug not in PLACED:
            # The group of the first page of it that the reader may open.
            sections = [
                navigation.PAGES[page.key].section
                for page in topic.pages
                if access.may_open(reader, page.key)
            ]
            groups.setdefault(sections[0] if sections else None, []).append(topic)
    if not groups:
        return None
    # A page outside the menu's groups (Home) and a topic of no page come first.
    order = [(None, _("General")), *navigation.SECTION_LABELS.items()]
    title, label = AUDIENCES[key]
    return Audience(
        key,
        title,
        label,
        tuple(
            Group(
                group,
                tuple(
                    _item(topic, reader, HEADINGS["topics"], title, group)
                    for topic in sorted(groups[section], key=lambda topic: topic.title)
                ),
            )
            for section, group in order
            if section in groups
        ),
    )


def _used_in(term, reader, topics):
    """The titles of the topics whose text, as ``reader`` sees it, uses ``term``."""
    name = re.compile(rf"\b{re.escape(term)}s?\b", re.IGNORECASE)
    return tuple(
        sorted(
            topic.title
            for topic in access.visible(reader, topics.values())
            if topic.slug != GLOSSARY
            and any(name.search(_text(section)) for section in _sections(topic, reader))
        )
    )


def _glossary(topic, reader, topics):
    """The glossary: each section's text as a term, without its heading.

    A term that names another leads to it on the same page.
    """
    terms, own = [], f'href="{rendering.topic_url(topic.slug)}#'
    for section in _sections(topic, reader):
        if section.title:
            # The heading's three tokens; the page draws its own <dt>.
            body = replace(section, tokens=section.tokens[3:])
            html = rendering.draw(replace(topic, sections=(body,)), reader, topics)
            terms.append(
                Term(
                    section.title,
                    rendering.anchor_id(topic.slug, section.anchor),
                    mark_safe(rendering.sanitize(html).replace(own, 'href="#')),
                    _used_in(section.title, reader, topics),
                    search_words(topic.title, topic.summary, _text(section)),
                )
            )
    return Glossary(topic.title, topic.summary, tuple(terms))


@cache
def _centre(reader):
    """The centre as ``reader``, a stand-in, sees it; worked out once per process."""
    topics = load_topics()
    seen = {topic.slug: topic for topic in access.visible(reader, topics.values())}
    return Centre(
        start=(
            _item(seen[START], reader, HEADINGS["start"]) if START in seen else None
        ),
        guides=tuple(
            _guide(seen[slug], reader, topics, HEADINGS["start"])
            for slug in GUIDES.values()
            if slug in seen
        ),
        leaders=_guide(seen[LEADERS], reader, topics) if LEADERS in seen else None,
        audiences=tuple(
            found
            for key in AUDIENCES
            if (found := _audience(key, seen.values(), reader))
        ),
        glossary=(
            _glossary(seen[GLOSSARY], reader, topics) if GLOSSARY in seen else None
        ),
    )


def centre(principal):
    """What the help centre shows ``principal``."""
    return _centre(access.reader_of(principal))


def phase_of(campaign):
    """The phase ``campaign`` is in by its own state, or None when not certain."""
    return PHASES.get(campaign.state) if campaign is not None else None
