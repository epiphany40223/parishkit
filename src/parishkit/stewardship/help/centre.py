"""What the help centre shows a reader, part by part, from the topics' groups.

The parts are those of Stewardship's UI spec, "The help centre", in the
order of the topic groups ("Help topic groups"; UI-R-009): Getting started
(the introduction's topics, then the campaign year's guides), By role,
Questions, Page help, and the glossary last. Topics are placed by their
``group`` and ``phase``, never by a list of their names, but for the
glossary and How Stewardship works, which leads the introduction.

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
from parishkit.stewardship.accounts.users_schema import ROLE_LEVELS

from . import access, rendering
from .topics import (
    HELP_LINK,
    PAGE_LINK,
    PageRef,
    help_target,
    inlines,
    links,
    load_topics,
    plain,
)

# How Stewardship works, which leads the introduction's topics.
START = "getting-started"
# The glossary, an introduction topic that the centre shows last, as a part
# of its own.
GLOSSARY = "glossary"
# The anchor of a guide's Common problems, which ends its phase's card
# rather than being one of its steps.
PROBLEMS = "problems"
# The campaign year's phases, in order.
YEAR = ("before", "during", "after")

# The headings of the parts that no topic names.
HEADINGS = {
    "start": _("Getting started"),
    "roles": _("By role"),
    "questions": _("Questions"),
    "pages": _("Page help"),
}
# The part of the centre (a HEADINGS key) that shows each topic group's
# topics, as "Linked from" heads them, so a reader meets the names the centre
# shows; the glossary is in a part of its own, last, under its title.
PARTS = {
    "intro": "start",
    "phase": "start",
    "role": "roles",
    "faq": "questions",
    "page": "pages",
}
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
    """A guide or role topic, with each of its headed sections as a step.

    A guide of the campaign year has its ``phase``, the other topics of that
    phase (``more``) and the link to its Common problems (``problems``).
    """

    title: str
    url: str
    summary: str
    phase: str
    steps: tuple
    more: tuple = ()
    problems: Item | None = None


@dataclass(frozen=True)
class Group:
    """One menu group's topics, under that group's name."""

    label: str
    items: tuple


@dataclass(frozen=True)
class Audience:
    """The page topics of one audience, by menu group."""

    key: str
    title: str
    label: str
    groups: tuple


@dataclass(frozen=True)
class Asked:
    """The questions of one audience, under its label."""

    key: str
    label: str
    items: tuple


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
    """All the centre shows one kind of reader, part by part.

    A part with nothing for the reader is empty, or None for the glossary,
    and the page leaves it out.
    """

    intro: tuple
    guides: tuple
    roles: tuple
    questions: tuple
    audiences: tuple
    glossary: Glossary | None

    @property
    def audience_keys(self):
        """The audiences of the questions and page topics the reader sees,
        which the audience filter chooses among."""
        return {part.key for part in (*self.questions, *self.audiences)}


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


def _guide(topic, reader, topics, *headings, more=()):
    """A guide or role topic and its steps: its sections that have a heading.

    A step is found by its card's words too: the topic's title, its summary
    and its text before the first heading, and the ``headings`` over it. A
    guide's Common problems (``PROBLEMS``) is not a step: it ends the card,
    as its own link. ``more`` are the other topics of a guide's phase.
    """
    sections = _sections(topic, reader)
    card = [*headings, topic.title, topic.summary]
    card += [_text(section) for section in sections if not section.title]
    steps, problems = [], None
    for section in sections:
        if section.title:
            summary = topic.steps.get(section.anchor, "")
            badge = _badge(section, topics)
            item = Item(
                section.title,
                rendering.topic_url(topic.slug, section.anchor),
                summary,
                search_words(*card, _text(section), summary, badge),
                badge,
            )
            if section.anchor == PROBLEMS and topic.group == "phase":
                problems = item
            else:
                steps.append(item)
    return Guide(
        topic.title,
        rendering.topic_url(topic.slug),
        topic.summary,
        topic.phase,
        tuple(steps),
        tuple(_item(other, reader, *headings, topic.title) for other in more),
        problems,
    )


def _year(seen, reader, topics):
    """``(guides, topics left)``: a card for each phase whose guide ``reader``
    sees, in the year's order, holding the other topics of its phase.

    A phase's guide is its topic with ``steps``. A topic of a phase whose
    guide the reader does not see is left for the introduction's list.
    """
    by_title = sorted(
        (topic for topic in seen if topic.group == "phase"),
        key=lambda topic: topic.title,
    )
    guides, left = [], []
    for phase in YEAR:
        here = [topic for topic in by_title if topic.phase == phase]
        guide = next((topic for topic in here if topic.steps), None)
        if guide is None:
            left += here
            continue
        others = [topic for topic in here if topic is not guide]
        heading = HEADINGS["start"]
        guides.append(_guide(guide, reader, topics, heading, more=others))
    return tuple(guides), left


def role_of(topic):
    """The role a role topic is for: the one of its roles with the fewest
    rights (Stewardship's UI spec, "Help topic groups")."""
    return next(role for role in ROLE_LEVELS if role in topic.roles)


def _roles(seen, reader, topics):
    """The role topics ``reader`` sees: their own role's first, then the
    others from the most rights to the fewest."""
    own = role_level(reader.roles)
    order = [own, *reversed(ROLE_LEVELS)]
    found = [topic for topic in seen if topic.group == "role"]
    found.sort(key=lambda topic: order.index(role_of(topic)))
    return tuple(_guide(topic, reader, topics, HEADINGS["roles"]) for topic in found)


def _questions(seen, reader):
    """Each question ``reader`` sees, by audience, linking its answer.

    A question is a ``##`` heading of a question topic (``group: faq``),
    found by its own words and its answer's.
    """
    parts = []
    for key, (_title, label) in AUDIENCES.items():
        items = [
            Item(
                section.title,
                rendering.topic_url(topic.slug, section.anchor),
                "",
                search_words(HEADINGS["questions"], label, _text(section)),
            )
            for topic in sorted(seen, key=lambda topic: topic.title)
            if topic.group == "faq" and topic.audience == key
            for section in _sections(topic, reader)
            if section.title
        ]
        if items:
            parts.append(Asked(key, label, tuple(items)))
    return tuple(parts)


def _audience(key, topics, reader):
    """One audience's page topics by menu group, in the menu's order, or None."""
    groups = {}
    for topic in topics:
        if topic.audience == key and topic.group == "page":
            # The group of the first page of it that the reader may open.
            sections = [
                navigation.PAGES[page.key].section
                for page in topic.pages
                if access.may_open(reader, page.key)
            ]
            groups.setdefault(sections[0] if sections else None, []).append(topic)
    if not groups:
        return None
    # A page outside the menu's groups (Home) comes first.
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
                    _item(topic, reader, HEADINGS["pages"], title, group)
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
    seen = access.visible(reader, topics.values())
    guides, left = _year(seen, reader, topics)
    # The introduction's topics, How Stewardship works first, and any topic
    # of a phase whose guide the reader does not see.
    intro = [
        topic for topic in seen if topic.group == "intro" and topic.slug != GLOSSARY
    ]
    intro = sorted(intro + left, key=lambda t: (t.slug != START, t.title))
    glossary = next((topic for topic in seen if topic.slug == GLOSSARY), None)
    return Centre(
        intro=tuple(_item(topic, reader, HEADINGS["start"]) for topic in intro),
        guides=guides,
        roles=_roles(seen, reader, topics),
        questions=_questions(seen, reader),
        audiences=tuple(
            found for key in AUDIENCES if (found := _audience(key, seen, reader))
        ),
        glossary=_glossary(glossary, reader, topics) if glossary else None,
    )


def centre(principal):
    """What the help centre shows ``principal``."""
    return _centre(access.reader_of(principal))


def _links_to(address, topic):
    """Whether a link's ``address`` leads to ``topic``: a ``help:`` link to
    it, or a ``page:`` link to one of its pages (Stewardship's UI spec,
    "Help topic groups", cross-links)."""
    if address.startswith(HELP_LINK):
        return help_target(address)[0] == topic.slug
    if address.startswith(PAGE_LINK):
        return PageRef.parse(address.removeprefix(PAGE_LINK)) in topic.pages
    return False


@cache
def _linked_from(slug, reader):
    """``(part's name, topics)`` of the topics ``reader`` sees that link to
    topic ``slug``, under the help centre's parts in its order; worked out
    once per process.

    A link counts only in a section ``reader`` sees, and only when they may
    follow it, as it is drawn for them (``rendering.link_target``).
    """
    topics = load_topics()
    target = topics[slug]
    found = {}
    for topic in access.visible(reader, topics.values()):
        addresses = [
            address
            for section in _sections(topic, reader)
            for token, _callout in inlines(section.tokens)
            for _line, address in links(token)
        ]
        if topic.slug != slug and any(
            _links_to(address, target)
            and rendering.link_target(address, reader, topics) is not None
            for address in addresses
        ):
            part = GLOSSARY if topic.slug == GLOSSARY else PARTS[topic.group]
            found.setdefault(part, []).append(topic)
    labels = dict(HEADINGS)
    if GLOSSARY in found:
        labels[GLOSSARY] = topics[GLOSSARY].title
    return tuple(
        (
            label,
            tuple(
                Item(topic.title, rendering.topic_url(topic.slug), topic.summary, "")
                for topic in sorted(found[part], key=lambda topic: topic.title)
            ),
        )
        for part, label in labels.items()
        if part in found
    )


def linked_from(slug, principal):
    """The topics ``principal`` sees that link to topic ``slug``, by the
    help centre's part: a topic's page ends with them ("Linked from";
    UI-R-009)."""
    return _linked_from(slug, access.reader_of(principal))


def phase_of(campaign):
    """The phase ``campaign`` is in by its own state, or None when not certain."""
    return PHASES.get(campaign.state) if campaign is not None else None
