"""Name what is wrong with a placeholder, where, and what was probably meant.

``web.content`` decides whether a text may be saved; its checks stop at the
first problem and say only that there is one. ``placeholder_problems`` reads
a text those checks refused and says, for each mistake, which placeholder it
is, the words beside it and the nearest one that exists (#3268). It never
decides anything: a text it finds nothing wrong with, though refused, is
answered in general words.
"""

import re
from difflib import get_close_matches
from html.parser import HTMLParser

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.family_pages import PARTS
from parishkit.stewardship.web.content import (
    FAMILY_SEND_PLACEHOLDERS,
    FILE_PLACEHOLDER,
    MAX_TEXT_BYTES,
    PART_PLACEHOLDER,
    PLACEHOLDER,
    PLACEHOLDERS,
    cut_at_parts,
)

# How many mistakes one field lists, and how many characters of the words
# beside a mistake it quotes.
MOST = 5
NEAR = 30
# Two braces, anything without braces, two braces.
_BRACED = re.compile(r"\{\{[^{}]*\}\}")
# Braces left once every pair is taken out, and the markers of the template
# languages the sanitizer also refuses.
_STRAY = re.compile(r"\{\{|\}\}|\{%|%\}|\{#|#\}")
_LINE_TAGS = frozenset({"p", "br", "li", "h2", "h3", "ul", "ol", "blockquote"})


class _Lines(HTMLParser):
    """HTML as a reader sees it: its lines of text, and its links' addresses."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = [""]
        self.addresses = []

    def handle_data(self, data):
        self.lines[-1] += data.replace("\n", " ")

    def handle_starttag(self, tag, attrs):
        if tag in _LINE_TAGS:
            self.lines.append("")
        self.addresses += [value for _name, value in attrs if value]

    def handle_endtag(self, tag):
        if tag in _LINE_TAGS:
            self.lines.append("")


def size_problem(value):
    """The refusal of a text over the size limit (or one that holds a
    character no text may), in plain words."""
    size = len(value.encode("utf-8", "replace"))
    if size > MAX_TEXT_BYTES:
        return _(
            "This text is too long: %(size)s KB, and the most is %(most)s KB. "
            "Shorten it."
        ) % {"size": -(-size // 1024), "most": MAX_TEXT_BYTES // 1024}
    return _(
        "This text holds a character that can't be saved. Delete the part you "
        "pasted last and type it instead."
    )


def _near(line, start, end):
    """Where a mistake is: the words just before it, or just after it."""
    before = " ".join(line[:start].split())
    after = " ".join(line[end:].split())
    if before:
        words = before[-NEAR:]
        if len(before) > NEAR and " " in words:
            words = words.split(" ", 1)[1]
        return _("after “%(words)s”") % {"words": words}
    if after:
        words = after[:NEAR]
        if len(after) > NEAR and " " in words:
            words = words.rsplit(" ", 1)[0]
        return _("before “%(words)s”") % {"words": words}
    return ""


def _nearest(words, known):
    """The known placeholder someone most likely meant, or None."""
    name = re.sub(r"[\W_]+", "_", words.strip("{} ").lower()).strip("_")
    found = get_close_matches(name, sorted(known), n=1, cutoff=0.6)
    return found[0] if found else None


def _unknown(words, where, known):
    """The sentence for one braced text that is no placeholder here."""
    shown = " ".join(words.split())
    name = PLACEHOLDER.fullmatch(words)
    if name and name[1] in PLACEHOLDERS:
        return _("%(shown)s can't be used here. Remove it.") % {"shown": shown}
    subject = f"{shown}, {where}," if where else shown
    meant = _nearest(words, known)
    if meant:
        return _("%(subject)s isn't a placeholder. Did you mean %(meant)s?") % {
            "subject": subject,
            "meant": "{{ " + meant + " }}",
        }
    return _("%(subject)s isn't a placeholder. Check its spelling, or remove it.") % {
        "subject": subject
    }


def _line_problems(line, known):
    """Each mistake in one line of text, in order."""
    found = []
    for match in _BRACED.finditer(line):
        name = PLACEHOLDER.fullmatch(match[0])
        if FILE_PLACEHOLDER.fullmatch(match[0]) or (
            # families_responded has its own refusal (SEND_ONLY_MESSAGE).
            name and name[1] in known | FAMILY_SEND_PLACEHOLDERS
        ):
            continue
        where = _near(line, *match.span())
        found.append((match.start(), _unknown(match[0], where, known)))
    # Same length, so a place in it is a place in the line.
    rest = _BRACED.sub(lambda match: " " * len(match[0]), line)
    for match in _STRAY.finditer(rest):
        where = _near(line, *match.span())
        marker = f"{match[0]}, {where}," if where else match[0]
        found.append(
            (
                match.start(),
                _(
                    "%(marker)s has no match. A placeholder has two braces on each "
                    "side, like {{ parish_name }}."
                )
                % {"marker": marker},
            )
        )
    return [message for _start, message in sorted(found, key=lambda item: item[0])]


def part_problems(html, allowed):
    """What is wrong with the form parts (#1063) of a text, in order.

    ``allowed`` are the parts that this text may place, each once and in a
    paragraph of its own (``cut_at_parts``); an email may place none.
    """
    names = PART_PLACEHOLDER.findall(html)
    placed = cut_at_parts(html)[1::2]
    found = []
    for name in names:
        shown = {"shown": "{{ part." + name + " }}"}
        if name in allowed:
            if names.count(name) > 1:
                message = _(
                    "%(shown)s is in this text more than once. Keep one of them."
                )
            elif name not in placed:
                message = _(
                    "%(shown)s must be alone in a paragraph, outside any list or "
                    "quotation. Remove what stands beside it, or remove it and "
                    "choose Form part."
                )
            else:
                continue
        # Every campaign has the same parts, though not on the same pages.
        elif any(name in parts for parts in PARTS.values()):
            message = _("%(shown)s can't be used in this text. Remove it.")
        else:
            message = _("%(shown)s isn't a form part. Remove it.")
        if (message := message % shown) not in found:
            found.append(message)
    return found[:MOST]


def placeholder_problems(value, known, *, html=False):
    """What is wrong with the placeholders of a refused text, in order.

    ``known`` are the names this text accepts. ``html`` says the text is
    sanitized HTML, which is read as its words and its links' addresses.
    """
    lines = value.splitlines()
    if html:
        parser = _Lines()
        parser.feed(value)
        parser.close()
        lines = parser.lines + parser.addresses
    known = frozenset(known)
    found = []
    for line in lines:
        found += [
            message for message in _line_problems(line, known) if message not in found
        ]
    if found or not html:
        return found[:MOST]
    if _line_problems(value.replace("\n", " "), known):
        # The words are right and the HTML is not: a tag between the braces.
        return [
            _(
                "Part of a placeholder is bold, italic or a link on its own. "
                "Delete that placeholder and put it in again."
            )
        ]
    return []
