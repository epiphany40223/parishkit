"""Read the help topics' Markdown files and check them.

Every topic is parsed once per process (``load_topics``). A file that does
not follow the rules in the package's docstring is reported by its name and
line. The checks here are those a topic needs to be drawn at all, so a broken
one can never ship (the tests load every topic); checks of wording and
coverage are in ``tests/stewardship/test_admin_help_topics.py``.
"""

import re
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from types import MappingProxyType

import yaml
from django.urls import NoReverseMatch, reverse
from markdown_it import MarkdownIt
from markdown_it.token import Token

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.integration_forms import LABELS
from parishkit.stewardship.accounts.users_schema import ROLE_LEVELS

# English only for now; another language is another folder of the same topics.
DIRECTORY = Path(__file__).parent / "en"
AUDIENCES = ("staff", "it")
PHASES = ("before", "during", "after", "any")
# The five topic groups (UI-R-009; Stewardship's UI spec, "Help topic
# groups"), in the help centre's order: the introduction, the campaign
# year's guides, a topic for each role, the questions and page help.
GROUPS = ("intro", "phase", "role", "faq", "page")
FIELDS = ("title", "audience", "summary", "pages", "roles", "phase", "group")
# ``covers`` and ``specs`` are only for the pull request help check
# (``coverage``), which reads the repository's files; none of them is read here.
OPTIONAL = ("steps", "covers", "specs")
# Pages one address pattern serves several of, each with its own help, by the
# argument that tells them apart.
ARGUMENTS = {"integration_settings": frozenset(LABELS)}

SLUG = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
# The end of a heading: its anchor, and the roles a section is kept to.
ANCHOR = re.compile(
    rf"\s*\{{#(?P<anchor>{SLUG.pattern})(?: roles=(?P<roles>[a-z_,]+))?\}}\Z"
)
PAGE_LINK, HELP_LINK = "page:", "help:"
ASK_IT = "Ask IT:"
# Everything a topic may hold. Anything else (an image, a rule, a table) has
# no place in the help panel's narrow column.
BLOCKS = frozenset(
    {
        "blockquote_close",
        "blockquote_open",
        "bullet_list_close",
        "bullet_list_open",
        "heading_close",
        "heading_open",
        "inline",
        "list_item_close",
        "list_item_open",
        "ordered_list_close",
        "ordered_list_open",
        "paragraph_close",
        "paragraph_open",
    }
)
INLINES = frozenset(
    {
        "code_inline",
        "em_close",
        "em_open",
        "hardbreak",
        "link_close",
        "link_open",
        "softbreak",
        "strong_close",
        "strong_open",
        "text",
    }
)
# A diagram (``_flow``): the word that opens its block, and its limits
# (Stewardship's UI spec, "Help topic groups", Diagrams).
FLOW = "flow"
FLOW_STEPS = (3, 7)
FLOW_BRANCHES = 2
FLOW_WORDS = 25
# The id of a diagram's name, which names its list. A topic has one diagram
# at most, and a page or a panel shows one topic, so it is unique there.
FLOW_ID = "help-flow"
# The deepest list: one in an item of another.
LIST_LEVEL = 2
# A YAML value written as plain text, the only kind a field or a name may be.
TEXT_TAG = "tag:yaml.org,2002:str"
# CommonMark with raw HTML off: a tag in a topic is drawn as its own text.
MARKDOWN = MarkdownIt("commonmark", {"html": False})


class HelpTopicError(ValueError):
    """The help topics break a rule; the message lists every ``file:line``."""


@dataclass(frozen=True)
class PageRef:
    """An Admin page as a topic names it: a registry key, and its argument."""

    key: str
    argument: str | None = None

    def __str__(self):
        """The reference as it is written in a topic."""
        return self.key if self.argument is None else f"{self.key}/{self.argument}"

    @classmethod
    def parse(cls, text):
        """The reference written as ``text``; ValueError when there is none."""
        key, slash, argument = text.partition("/")
        if key not in navigation.PAGES:
            raise ValueError(f"{key!r} isn't a page in the navigation registry")
        arguments = ARGUMENTS.get(key)
        if arguments and argument not in arguments:
            raise ValueError(
                f"page {key!r} is named with one of "
                + ", ".join(f"{key}/{name}" for name in sorted(arguments))
            )
        if slash and not arguments:
            raise ValueError(f"page {key!r} takes no argument")
        return cls(key, argument or None)

    def url(self):
        """The page's address; ValueError for a page no plain link can open."""
        arguments = [] if self.argument is None else [self.argument]
        if navigation.PAGES[self.key].linkable:
            try:
                return reverse(f"{navigation.NAMESPACE}:{self.key}", args=arguments)
            except NoReverseMatch:
                pass
        raise ValueError(f"page {str(self)!r} can't be opened by a link")


# The help's own pages, which no topic is the help of.
HELP_PAGES = frozenset({"help", "help_topic"})
# Every page a topic may be the help of.
PAGE_REFS = tuple(
    PageRef(key, argument)
    for key in navigation.PAGES
    if key not in HELP_PAGES
    for argument in sorted(ARGUMENTS.get(key, ())) or [None]
)


@dataclass(frozen=True)
class Section:
    """A topic's text under one ``##`` heading, or before the first one.

    ``roles`` are those that see it. ``tokens`` are the parsed Markdown, its
    heading included; their line numbers are the file's.
    """

    title: str
    roles: frozenset
    tokens: tuple

    @property
    def anchor(self):
        """The anchor of its ``##`` heading, or None before the first one."""
        return self.tokens[0].attrGet("id") if self.title else None


@dataclass(frozen=True)
class Topic:
    """One help topic, as its file says it.

    ``page_anchors`` maps those of its ``pages`` whose Help opens the topic
    at a ``##`` heading to that heading's anchor. ``steps`` maps the anchors
    of some ``##`` headings to a line about their section, ``anchors`` each
    heading's anchor to the roles that see it, and
    ``places`` each front matter field to the file line it is on. ``group``
    is one of ``GROUPS``, where the help centre shows it. ``covers``
    (repository paths) and ``specs`` (``path#anchor`` spec sections) say what
    else the topic describes, for the pull request help check (#3017).
    """

    slug: str
    title: str
    audience: str
    summary: str
    pages: tuple
    page_anchors: MappingProxyType
    roles: frozenset
    phase: str
    group: str
    steps: MappingProxyType
    covers: tuple
    specs: tuple
    sections: tuple
    anchors: MappingProxyType
    places: MappingProxyType


class _Problems(list):
    """The problems found in one file, as ``file:line: message``."""

    def __init__(self, name):
        """Start with none, for the file ``name``."""
        super().__init__()
        self.name = name

    def add(self, line, message):
        """Record one problem."""
        self.append(f"{self.name}:{line}: {message}")


def _value(node):
    """A field's value: text, texts in a list or by name, or None for other YAML.

    Read from the parsed nodes, so YAML never makes a date, a number or any
    other object of what a topic's author wrote, nor fails to.
    """
    if isinstance(node, yaml.ScalarNode):
        return node.value if node.tag == TEXT_TAG else None
    if isinstance(node, yaml.SequenceNode):
        items = [
            _value(item) if isinstance(item, yaml.ScalarNode) else None
            for item in node.value
        ]
        return None if None in items else items
    if isinstance(node, yaml.MappingNode):
        pairs = [
            (_value(name), _value(item))
            for name, item in node.value
            if isinstance(name, yaml.ScalarNode) and isinstance(item, yaml.ScalarNode)
        ]
        texts = dict(pairs)
        whole = len(texts) == len(node.value)
        return texts if whole and None not in {*texts, *texts.values()} else None
    return None


def _front_matter(text, problems):
    """``(values, lines, body offset)`` of a topic's front matter.

    ``values`` are the fields read, ``lines`` the file line each is on, and
    the offset is the number of file lines before the body. None after a
    problem that leaves nothing to read.
    """
    lines = text.split("\n")
    end = next((n for n, line in enumerate(lines[1:], 1) if line == "---"), None)
    if end is None or lines[0] != "---":
        problems.add(1, "the file must start with front matter between --- lines")
        return None
    # The first --- is left in as an empty line, so the marks count it.
    source = "\n".join(["", *lines[1:end]])
    try:
        node = yaml.compose(source, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        problems.add(
            mark.line + 1 if mark else 1,
            f"front matter isn't valid YAML: {getattr(error, 'problem', error)}",
        )
        return None
    except (ArithmeticError, RecursionError, ValueError) as error:
        # An impossible escape, or lists nested beyond reading: PyYAML's own
        # errors, which name no line.
        problems.add(
            1, f"front matter isn't valid YAML: {type(error).__name__}: {error}"
        )
        return None
    if not isinstance(node, yaml.MappingNode):
        problems.add(1, "front matter must be fields, such as title: Users")
        return None
    values, places = {}, {}
    for key, value in node.value:
        line, name = key.start_mark.line + 1, _value(key)
        if not isinstance(name, str):
            problems.add(line, "a field's name must be text, such as title")
            continue
        if name in places:
            problems.add(line, f"{name!r} is given twice")
        values[name], places[name] = _value(value), line
    return values, places, end + 1


def _roles(names, line, problems):
    """The known roles among ``names``; any other is a problem."""
    for name in names:
        if name not in ROLE_LEVELS:
            problems.add(
                line, f"{name!r} isn't a role; the roles are {', '.join(ROLE_LEVELS)}"
            )
    return frozenset(names) & frozenset(ROLE_LEVELS)


def _fields(values, places, problems):
    """The checked front matter fields, with a usable value after a problem."""

    def line(name):
        """The line to report a problem with field ``name`` at."""
        return places.get(name, 1)

    def names(name):
        """Field ``name`` as a list of different names."""
        value = values.get(name, [])
        if not isinstance(value, list):
            problems.add(line(name), f"{name!r} must be a list, such as [users]")
            return []
        if len(set(value)) != len(value):
            problems.add(line(name), f"{name!r} names something twice")
        return value

    for name in values:
        if name not in FIELDS + OPTIONAL:
            problems.add(
                line(name),
                f"{name!r} isn't a field; the fields are "
                + ", ".join(FIELDS + OPTIONAL),
            )
    for name in FIELDS:
        if name not in values:
            problems.add(1, f"{name!r} is missing")
    fields = {}
    for name in ("title", "summary"):
        value = values.get(name, "")
        if name in values and (not isinstance(value, str) or not value.strip()):
            problems.add(line(name), f"{name!r} must be text")
        fields[name] = " ".join(value.split()) if isinstance(value, str) else ""
    for name, choices in (
        ("audience", AUDIENCES),
        ("phase", PHASES),
        ("group", GROUPS),
    ):
        fields[name] = values.get(name, choices[0])
        if fields[name] not in choices:
            problems.add(line(name), f"{name!r} must be one of {', '.join(choices)}")
    fields["roles"] = _roles(names("roles"), line("roles"), problems)
    if "roles" in values and not fields["roles"]:
        problems.add(line("roles"), "'roles' must name at least one role")
    pages, anchors = [], {}
    for text in names("pages"):
        # A page's Help may open the topic at one of its ## headings
        # (review_wizard_page#pages); parse_topic checks that heading is there.
        reference, _hash, anchor = text.partition("#")
        try:
            page = PageRef.parse(reference)
        except ValueError as error:
            problems.add(line("pages"), str(error))
            continue
        if page in pages:
            problems.add(line("pages"), f"'pages' names {page} twice")
            continue
        pages.append(page)
        if anchor:
            anchors[page] = anchor
    fields["pages"] = tuple(pages)
    fields["page_anchors"] = MappingProxyType(anchors)
    fields["covers"], fields["specs"] = tuple(names("covers")), tuple(names("specs"))
    steps = values.get("steps", {})
    if not isinstance(steps, dict):
        problems.add(
            line("steps"),
            "'steps' must give anchors a line each, such as add: Who may sign in.",
        )
        steps = {}
    fields["steps"] = MappingProxyType(steps)
    return fields


def lines_of(token):
    """``(file line, child)`` for each child of an inline token."""
    line = token.map[0]
    for child in token.children or ():
        yield line, child
        if child.type in {"softbreak", "hardbreak"}:
            line += 1


def _words(children):
    """The words of inline tokens, without their marks and addresses."""
    breaks = {"softbreak", "hardbreak"}
    return "".join(" " if c.type in breaks else c.content for c in children)


def plain(token):
    """An inline token's words, without its marks and addresses."""
    return _words(token.children)


def _runs(token, kind):
    """``(file line, its tokens)`` of each outermost ``kind`` in an inline token."""
    depth, run, start = 0, [], None
    for line, child in lines_of(token):
        if child.type == f"{kind}_open":
            if depth == 0:
                run, start = [], line
            depth += 1
        elif child.type == f"{kind}_close":
            depth -= 1
            if depth == 0:
                yield start, run
                continue
        if depth:
            run.append(child)


def bold_runs(token):
    """``(file line, text)`` of each bold run in an inline token."""
    for line, run in _runs(token, "strong"):
        yield line, _words(run)


def links(token):
    """``(file line, address)`` of each link in an inline token."""
    for line, child in lines_of(token):
        if child.type == "link_open":
            yield line, child.attrGet("href")


def inlines(tokens):
    """``(inline token, whether it is in an Ask IT callout)``, in order."""
    depth = 0
    for token in tokens:
        depth += {"blockquote_open": 1, "blockquote_close": -1}.get(token.type, 0)
        if token.type == "inline":
            yield token, depth > 0


def _check_inline(token, problems):
    """Report what an inline token may not hold, with its line."""
    for line, child in lines_of(token):
        if child.type not in INLINES:
            problems.add(line, f"a help topic can't hold a {child.type}")
        if child.type == "text" and "**" in child.content:
            problems.add(line, "** here isn't bold, so it would be drawn")
    for line, run in _runs(token, "strong"):
        # The first token is the run's own opening.
        if any(child.type == "strong_open" for child in run[1:]):
            problems.add(line, "bold can't be inside bold")
    for line, run in _runs(token, "link"):
        if not _words(run).strip():
            problems.add(line, "a link must have words")


def _check_place(token, problems):
    """Report a block that can't be where it is, inside another, with its line.

    Nothing nests deeply enough for the parser to leave text out unsaid.
    """
    if token.type == "heading_open" and token.level:
        problems.add(token.map[0], "a heading can't be in a quote or a list")
    if token.type == "blockquote_open" and token.level:
        problems.add(token.map[0], "a quote can't be in a quote or a list")
    if token.type in {"bullet_list_open", "ordered_list_open"} and (
        token.level > LIST_LEVEL
    ):
        problems.add(token.map[0], "a list can be in a list, but no deeper")


def _flow_line(text, line):
    """One line of a diagram as an inline token, its ``Label:`` a bold lead-in."""
    label, colon, words = text.partition(": ")
    source = f"**{label}:** {words}" if colon else text
    return replace(MARKDOWN.parseInline(source)[0], map=[line, line + 1])


def _flow(fence, problems):
    """The tokens of a diagram, written as a fenced block::

        ```flow The name of the diagram
        Label: words of the first step.
        A step may have no label.
        Choice: a step may be followed by its two branches.
        - One branch: words.
        - Other branch: words.
        ```

    They are an ordinary paragraph and lists, so every check of a topic's
    words, links and bold reads them too; ``rendering`` allows their fixed
    classes, and stewardship-admin.css draws the boxes and arrows.
    """
    line = fence.map[0]
    name = fence.info.strip().removeprefix(FLOW).strip()
    rows = fence.content.split("\n")[:-1]
    if not name:
        problems.add(line, "a diagram needs its name after the word flow")
    if fence.level:
        problems.add(line, "a diagram can't be in a quote or a list")
    if fence.map[1] - line != len(rows) + 2:
        problems.add(line, "a diagram must end with its own ``` line")
    steps = []  # Each step's inline token, with its branches' tokens.
    for number, row in enumerate(rows, line + 1):
        text = row.removeprefix("- ")
        if not text.strip() or text[0].isspace():
            problems.add(number, "a diagram has one step on each line, not indented")
            continue
        token = _flow_line(text, number)
        _check_inline(token, problems)
        if len(plain(token).split()) > FLOW_WORDS:
            problems.add(number, f"a diagram's line has at most {FLOW_WORDS} words")
        if text == row:
            steps.append((token, []))
        elif not steps:
            problems.add(number, "a diagram's branch must follow a step")
        elif ": " not in text:
            problems.add(number, "a branch must be named, such as - Yes: words")
        else:
            steps[-1][1].append(token)
    choices = [branches for _step, branches in steps if branches]
    if len(choices) > 1:
        problems.add(line, "a diagram has at most one choice")
    if any(len(branches) != FLOW_BRANCHES for branches in choices):
        problems.add(line, f"a choice has {FLOW_BRANCHES} branches")
    least, most = FLOW_STEPS
    if len(steps) > most or (len(steps) < least and not choices):
        problems.add(
            line, f"a diagram has {least} to {most} steps, or fewer with a choice"
        )

    def tag(kind, name, nesting, **attrs):
        """An opening (1) or closing (-1) block token on the diagram's lines."""
        end = "open" if nesting > 0 else "close"
        return Token(
            f"{kind}_{end}", name, nesting, attrs=attrs, map=fence.map, block=True
        )

    # A list drawn without its numbers is still a list to every screen
    # reader when it has its role.
    named = {"class": FLOW, "role": "list", "aria-labelledby": FLOW_ID}
    choice = {"class": "flow-choice", "role": "list"}
    title = replace(MARKDOWN.parseInline(name)[0], map=[line, line + 1])
    _check_inline(title, problems)
    tokens = [
        tag("paragraph", "p", 1, **{"class": "flow-name", "id": FLOW_ID}),
        title,
        tag("paragraph", "p", -1),
        tag("ordered_list", "ol", 1, **named),
    ]
    for step, branches in steps:
        tokens += [tag("list_item", "li", 1), step]
        if branches:
            tokens.append(tag("bullet_list", "ul", 1, **choice))
            for branch in branches:
                tokens += [
                    tag("list_item", "li", 1),
                    branch,
                    tag("list_item", "li", -1),
                ]
            tokens.append(tag("bullet_list", "ul", -1))
        tokens.append(tag("list_item", "li", -1))
    return [*tokens, tag("ordered_list", "ol", -1)]


def _tokens(body, offset, problems):
    """The body's Markdown tokens, at the file's line numbers.

    A line of a token's ``map`` counts from 0 in the body and, here, from 1
    in the file. An inline token has its block's.
    """
    tokens, flows = [], 0
    for token in MARKDOWN.parse(body):
        if token.map:
            token = replace(token, map=[line + offset + 1 for line in token.map])
        if token.type == "fence" and token.info.split()[:1] == [FLOW]:
            tokens += _flow(token, problems)
            flows += 1
            if flows > 1:
                problems.add(token.map[0], "a topic has at most one diagram")
            continue
        if token.type not in BLOCKS:
            kind = token.type.removesuffix("_open").removesuffix("_close")
            if token.map:
                problems.add(token.map[0], f"a help topic can't hold a {kind}")
            continue
        if token.type == "inline":
            _check_inline(token, problems)
        _check_place(token, problems)
        tokens.append(token)
    for number, token in enumerate(tokens):
        if token.type == "blockquote_open":
            # The quote's first paragraph: its opening, then its text.
            text = tokens[number + 2] if len(tokens) > number + 2 else None
            runs = list(bold_runs(text)) if text and text.type == "inline" else []
            if not (runs and runs[0][1] == ASK_IT and text.content.startswith("**")):
                problems.add(token.map[0], f"a quote must start with **{ASK_IT}**")
    return tokens


def _heading(token, level, roles, problems):
    """``(anchor, the section's roles, the heading without its anchor)``.

    ``token`` is the heading's inline token and ``roles`` the topic's.
    """
    line = token.map[0]
    last = token.children[-1] if token.children else None
    found = ANCHOR.search(last.content) if last and last.type == "text" else None
    if level not in {"h2", "h3"}:
        problems.add(line, "a heading must be ## or ###; the title is the page's")
    if not found:
        problems.add(line, "a heading must end in its anchor, such as {#decide}")
        return None, roles, token
    kept = roles
    if found["roles"]:
        kept = _roles(found["roles"].split(","), line, problems)
        if level != "h2":
            problems.add(line, "only a ## heading keeps its section to some roles")
        elif not kept < roles:
            problems.add(line, "a section's roles must be some of the topic's, not all")
    words = replace(last, content=last.content[: found.start()])
    token = replace(token, children=[*token.children[:-1], words])
    if not plain(token).strip():
        problems.add(line, "a heading must have words before its anchor")
    return found["anchor"], kept, token


def _sections(tokens, roles, problems):
    """``(sections, anchors)``: the body split at its ``##`` headings."""
    anchors, sections, part = {}, [], []
    title, kept = "", roles

    def close():
        """Keep the section read so far, if it has any text."""
        if part:
            sections.append(Section(title, kept, tuple(part)))
            part.clear()

    opening = None
    for token in tokens:
        if token.type == "heading_open" and not token.level:
            opening = token
            continue
        if opening is not None:
            anchor, wanted, token = _heading(token, opening.tag, roles, problems)
            if opening.tag == "h2":
                close()
                title = plain(token)
                kept = wanted
            if anchor in anchors:
                problems.add(token.map[0], f"the anchor {anchor!r} is used twice")
            elif anchor:
                anchors[anchor] = kept
            part.append(replace(opening, attrs={"id": anchor} if anchor else {}))
            opening = None
        part.append(token)
    close()
    return tuple(sections), MappingProxyType(anchors)


def _check_group(fields, named, sections, places, problems):
    """Report what a topic's ``group`` rules out (Stewardship's UI spec,
    "Help topic groups").

    Only a page topic names pages, and it names one at least, so a page's
    Help control and the help centre's Page help find exactly the page
    topics. ``named`` is whether ``pages`` names any, read or not, so a
    page that is not in the registry is reported once, as itself. A guide
    of the campaign year has its phase; every other topic but a page topic
    is for any phase. A question topic's ``##`` headings are its
    questions, so each ends in a question mark.
    """
    group = fields["group"]
    if (group == "page") != named:
        problems.add(
            places.get("pages", 1),
            "a page topic (group: page) names at least one page, and no other "
            "topic names any",
        )
    if group == "phase" and fields["phase"] == "any":
        problems.add(
            places.get("phase", 1),
            "a topic of the campaign year (group: phase) has its phase: "
            "before, during or after",
        )
    if group in {"intro", "role", "faq"} and fields["phase"] != "any":
        problems.add(
            places.get("phase", 1), f"a topic of group {group!r} has phase: any"
        )
    if group == "faq":
        for section in sections:
            if section.title and not section.title.rstrip().endswith("?"):
                problems.add(
                    section.tokens[0].map[0],
                    "a question topic's ## heading is a question, ending in ?",
                )


def parse_topic(slug, text):
    """``(topic, problems)`` of one file; the topic is None when unreadable."""
    problems = _Problems(f"{slug}.md")
    if not SLUG.fullmatch(slug):
        problems.add(1, "a topic's file name is lower-case words joined by hyphens")
    front = _front_matter(text, problems)
    if front is None:
        return None, problems
    values, places, offset = front
    fields = _fields(values, places, problems)
    body = "\n".join(text.split("\n")[offset:])
    tokens = _tokens(body, offset, problems)
    sections, anchors = _sections(tokens, fields["roles"], problems)
    if not sections:
        problems.add(offset + 1, "the topic has no text")
    # A missing or unknown group is reported already; its rules would only
    # repeat that.
    if values.get("group") in GROUPS:
        named = bool(values.get("pages"))
        _check_group(fields, named, sections, places, problems)
    headed = {section.anchor for section in sections}
    for anchor in fields["steps"]:
        if anchor not in headed:
            problems.add(places["steps"], f"no ## heading has the anchor {anchor!r}")
    for page, anchor in fields["page_anchors"].items():
        if anchor not in headed:
            problems.add(
                places["pages"], f"{page}: no ## heading has the anchor {anchor!r}"
            )
    topic = Topic(
        slug=slug,
        sections=sections,
        anchors=anchors,
        places=MappingProxyType(places),
        **fields,
    )
    return topic, problems


def _read(path):
    """``(topic, problems)`` of the file at ``path``, which must be UTF-8 text."""
    source = path.read_bytes()
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError as error:
        problems = _Problems(path.name)
        problems.add(
            source.count(b"\n", 0, error.start) + 1, "the file must be UTF-8 text"
        )
        return None, problems
    return parse_topic(path.stem, text.replace("\r\n", "\n").replace("\r", "\n"))


def help_target(address):
    """``(topic, anchor or None)`` of a ``help:`` link's address."""
    slug, _hash, anchor = address.removeprefix(HELP_LINK).partition("#")
    return slug, anchor or None


def _check_link(address, topics):
    """Raise ValueError unless a link's address leads somewhere."""
    if address.startswith(PAGE_LINK):
        PageRef.parse(address.removeprefix(PAGE_LINK)).url()
    elif address.startswith(HELP_LINK):
        slug, anchor = help_target(address)
        if slug not in topics:
            raise ValueError(f"there is no help topic {slug!r}")
        if anchor is not None and anchor not in topics[slug].anchors:
            raise ValueError(f"help topic {slug!r} has no anchor {anchor!r}")
    elif not address.startswith("https://"):
        raise ValueError(f"a link must be page:, help: or https:, not {address!r}")


def read_topics(directory):
    """``(topics by name, problems)`` of every file in ``directory``."""
    topics, problems = {}, []
    for path in sorted(directory.glob("*.md")):
        topic, found = _read(path)
        problems += found
        if topic is not None:
            topics[topic.slug] = topic
    for topic in topics.values():
        found = _Problems(f"{topic.slug}.md")
        for section in topic.sections:
            for token, _callout in inlines(section.tokens):
                for line, address in links(token):
                    try:
                        _check_link(address, topics)
                    except ValueError as error:
                        found.add(line, str(error))
        problems += found
    return topics, problems


@cache
def load_topics():
    """Every topic by its name, read once per process.

    Raises HelpTopicError, listing every problem, if any file is wrong.
    """
    topics, problems = read_topics(DIRECTORY)
    if problems:
        raise HelpTopicError("\n".join(problems))
    return MappingProxyType(topics)


@cache
def page_topics():
    """``(topic name, anchor or None)`` of each page's topic, by its PageRef.

    The page's Help control opens that topic, at the anchor's ``##`` heading
    when its ``pages`` entry names one (UI-R-009, "Page help links"). A page
    has one topic at most (test_admin_help_topics.py).
    """
    return MappingProxyType(
        {
            page: (topic.slug, topic.page_anchors.get(page))
            for topic in load_topics().values()
            for page in topic.pages
        }
    )
