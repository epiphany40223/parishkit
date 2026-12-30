"""Bounded allowlist HTML, inert substitutions and re-encoded parish graphics."""

import re
import struct
import warnings
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from io import BytesIO
from itertools import product
from uuid import uuid4

import nh3
from django.utils.translation import gettext_lazy as _
from PIL import Image, ImageOps

from parishkit.stewardship.graphemes import shortened

MAX_TEXT_BYTES = 128 * 1024
# An email subject's most characters, as the outbox and its tables have it.
MAX_SUBJECT = 254
# What may never reach an email header: every control character and every kind
# of line break (Unicode's line and paragraph separators are no controls).
_NOT_IN_HEADER = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
# What Pillow raises for bytes that are no picture. Beside its own errors, broken
# parts of a PNG or of a photo's EXIF data come out as Python's own.
UNREADABLE_IMAGE = (
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    LookupError,
    TypeError,
    AttributeError,
    ArithmeticError,
    struct.error,
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
)
TAGS = {
    "p",
    "br",
    "strong",
    "em",
    "ul",
    "ol",
    "li",
    "h2",
    "h3",
    "blockquote",
    "a",
    "img",
}
PLACEHOLDERS = frozenset(
    {
        "parish_name",
        "parish_website",
        "parish_phone",
        "parish_email",
        "online_giving_url",
        "family_name",
        # The heads of household, and its older name, which stored templates
        # still use; every active Member (#471). See family_names.
        "head_salutation",
        "family_member_names",
        "all_family_member_names",
        "family_code",
        "family_url",
        "generic_family_url",
        "campaign_name",
        "campaign_start",
        "campaign_end",
        "campaign_timezone",
        "campaign_year",
        "financial_period",
        "financial_start",
        "financial_end",
        "pronoun",
        # How many campaign Families had responded, one number per send
        # (#3261); invitations and reminders only, see FAMILY_SEND_PLACEHOLDERS.
        "families_responded",
    }
)
PLACEHOLDER = re.compile(r"{{\s*([a-z_]+)\s*}}")
# A hosted file (#346): {{ file.<slug> }}, with only spaces inside the braces
# so stored text and the database's in-use search match exactly.
FILE_PLACEHOLDER = re.compile(r"{{ *file\.([a-z0-9]+(?:-[a-z0-9]+)*) *}}")
# A hosted file's public link path (see accounts.hosted_files).
_FILE_LINK = r"/files/[A-Za-z0-9_-]{43}"
# What a placeholder for a file that no longer exists expands to: a link
# that shows the "This file isn't available" page and is never an image source.
UNAVAILABLE_FILE_PATH = "/files/unavailable"
# A form part (#1063): {{ part.<name> }}, what the system draws within a page's
# text. It counts only alone in a paragraph outside any list or quotation
# (``cut_at_parts``), and only a page's text may hold one.
PART_PLACEHOLDER = re.compile(r"{{ *part\.([a-z]+(?:_[1-9][0-9]*)?) *}}")
_PART_PARAGRAPH = re.compile(rf"<p>\s*{PART_PLACEHOLDER.pattern}\s*</p>")
# One tag of sanitized HTML, whose attribute values may hold a bare "<" or ">".
_ANY_TAG = re.compile(r'<(/?)([a-z][a-z0-9]*)(?:[^">]|"[^"]*")*>')
MAX_ALT = 250
MAX_IMAGE_WIDTH = 2048
FAMILY_CREDENTIAL_PLACEHOLDERS = frozenset({"family_code", "family_url"})
# What names one Family's people; never an Admin digest value.
FAMILY_NAME_PLACEHOLDERS = frozenset(
    {
        "family_name",
        "head_salutation",
        "family_member_names",
        "all_family_member_names",
    }
)
# Facts of one scheduled send (#3261), fixed for all its Families
# (jobs/family_mail_counts): only an invitation or reminder has them. A Family
# page, a confirmation email or a report belongs to no send, so each refuses
# them.
FAMILY_SEND_PLACEHOLDERS = frozenset({"families_responded"})
FAMILY_SEND_EMAILS = frozenset({"initial", "reminder"})
# What every editor that refuses one says, at the field that uses it.
SEND_ONLY_MESSAGE = _(
    "families_responded works only in an Initial invitation or a Reminder. "
    "Remove it here."
)
ADMIN_DIGEST_PLACEHOLDERS = (
    PLACEHOLDERS
    - FAMILY_SEND_PLACEHOLDERS
    - FAMILY_NAME_PLACEHOLDERS
    - FAMILY_CREDENTIAL_PLACEHOLDERS
    - {"generic_family_url", "pronoun"}
)
FAMILY_CODE_MARKER = "PARISHKIT_REDACTED_FAMILY_CODE"
FAMILY_LINK_MARKER = "https://parishkit.invalid/redacted-family-link"
# Keep identical to the non-sendable seed in stewardship_receipt_seed_v1.
RECEIPT_ALLOCATION_MARKER = "PARISHKIT_PENDING_RECEIPT"
DIGEST_ALLOCATION_MARKER = "PARISHKIT_PENDING_DAILY_DIGEST"
SHARE_PLACEHOLDERS = frozenset(
    {
        "parish_name",
        "pronoun",
        "campaign_year",
        "financial_period",
        "financial_start",
        "financial_end",
    }
)


def bounded_text(value):
    """Bound UTF-8 input before parsing; invalid surrogates are rejected safely."""
    try:
        if (
            type(value) is not str
            or len(value.encode("utf-8")) > MAX_TEXT_BYTES
            or "\x00" in value
        ):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("Content must be bounded valid text.") from None
    return value


# Line and section wrappers that browsers' editable regions and pasted
# documents use instead of <p>. They are never stored: _normalize turns them
# into paragraphs so their line and paragraph structure survives sanitizing.
_WRAPPERS = frozenset({"div", "section", "article", "header", "footer", "main"})
# A table and its parts. Never stored either: _untabled keeps the words of its
# cells apart (#4304), and removed_markup still names the table as removed.
_TABLES = frozenset(
    {"table", "caption", "thead", "tbody", "tfoot", "tr", "th", "td"},
)
# Presentational spellings of allowed tags, renamed rather than stripped.
_RENAMES = {"b": "strong", "i": "em", "h1": "h2", "h4": "h3", "h5": "h3", "h6": "h3"}
_BLOCKS = frozenset({"p", "h2", "h3", "ul", "ol", "blockquote"})
# Any tag that _normalize must rewrite, in nh3's canonical serialization.
_REWRITTEN = re.compile(
    "<(?:" + "|".join(sorted(_WRAPPERS | {"table"} | _RENAMES.keys())) + r")[\s>]"
)
_MARKUP = re.compile(r"<[A-Za-z!/?]")
_BR = ("br", [], [])
# Elements with no content or end tag.
_VOID = frozenset({"br", "img"})


# Elements whose content is dropped along with the tag, and allowed link
# schemes; removed_markup reports against the same policy.
_DROPPED_WITH_CONTENT = frozenset(
    {"script", "style", "iframe", "object", "svg", "math"}
)
_LINK_SCHEMES = frozenset({"https", "http", "mailto", "tel"})


def _image_source(value, origin):
    """Whether ``value`` is an accepted inline image source (#346).

    Without an origin (content being authored or stored) only the canonical
    file placeholder is accepted; with one (rendered output and the delivery
    checks) only this deployment's hosted-file link is.
    """
    if origin is None:
        return FILE_PLACEHOLDER.fullmatch(value) is not None
    return re.fullmatch(re.escape(origin) + _FILE_LINK, value) is not None


def _attribute_filter(origin):
    """Keep only valid hosted-image attributes; links pass unchanged."""

    def keep(element, attribute, value):
        if element != "img":
            return value
        if attribute == "src":
            return value if _image_source(value, origin) else None
        if attribute == "alt":
            return value if len(value) <= MAX_ALT else None
        if attribute == "width":
            valid = value.isascii() and value.isdecimal() and len(value) <= 4
            return value if valid and 1 <= int(value) <= MAX_IMAGE_WIDTH else None
        return None

    return keep


# One image tag as nh3 writes it: each attribute double-quoted, and a value
# never holds a raw quote (it may hold ">", so match attribute by attribute).
_IMAGE_TAG = re.compile(r'<img((?:\s+[a-z-]+="[^"]*")*)\s*/?>')
_ATTRIBUTE = re.compile(r'\s+([a-z-]+)="([^"]*)"')


def _image_attributes(tag):
    """The attributes of one ``_IMAGE_TAG`` match, as a dict."""
    return dict(_ATTRIBUTE.findall(tag[1]))


def _drop_sourceless(html):
    """Remove each image whose source was not a hosted image (nh3 kept the tag)."""
    return _IMAGE_TAG.sub(
        lambda tag: tag[0] if "src" in _image_attributes(tag) else "", html
    )


def _clean(value, tags, origin=None):
    """The one nh3 policy: no styles, forms, handlers or unsafe schemes.

    The only images are hosted ones (see ``_image_source``).
    """
    clean = nh3.clean(
        value,
        tags=tags,
        attributes={"a": {"href", "title"}, "img": {"src", "alt", "width"}},
        attribute_filter=_attribute_filter(origin),
        url_schemes=set(_LINK_SCHEMES),
        clean_content_tags=set(_DROPPED_WITH_CONTENT),
        link_rel="noopener noreferrer",
        strip_comments=True,
    )
    return _drop_sourceless(clean)


def _plain_paragraphs(value):
    """Markup-free text with line breaks: blank lines separate paragraphs.

    Someone may type or paste ordinary text into the HTML source box. HTML
    would collapse its line breaks into one run-on paragraph, so blank lines
    become paragraphs and single line breaks become <br>. Text is not escaped
    here; the following nh3 pass parses it exactly as it would have anyway.
    """
    paragraphs = re.split(r"\n[ \t]*\n\s*", value.replace("\r\n", "\n").strip())
    return "".join(
        "<p>" + "<br>".join(paragraph.split("\n")) + "</p>"
        for paragraph in paragraphs
        if paragraph.strip()
    )


class _Tree(HTMLParser):
    """Parse nh3's well-formed output into (tag, attrs, children) and strings."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = ("", [], [])
        self.stack = [self.root]

    def handle_data(self, data):
        self.stack[-1][2].append(data)

    def handle_starttag(self, tag, attrs):
        node = (_RENAMES.get(tag, tag), attrs, [])
        self.stack[-1][2].append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        tag = _RENAMES.get(tag, tag)
        if tag not in _VOID and any(node[0] == tag for node in self.stack[1:]):
            while self.stack.pop()[0] != tag:
                pass


def _serialize(nodes):
    """Write a normalized tree back as HTML for the final nh3 pass."""
    parts = []
    for node in nodes:
        if isinstance(node, str):
            parts.append(escape(node, quote=False))
            continue
        tag, attrs, children = node
        parts.append(
            "<"
            + tag
            + "".join(
                f' {name}="{escape(value or "", quote=True)}"' for name, value in attrs
            )
            + ">"
        )
        if tag not in _VOID:
            parts.append(_serialize(children) + f"</{tag}>")
    return "".join(parts)


def _is_block(node):
    """True for a paragraph-level element or a wrapper standing in for one."""
    return not isinstance(node, str) and node[0] in _BLOCKS | _WRAPPERS


def _meaningful(nodes):
    """True when inline content has visible text, not only spaces and <br>."""
    return any(
        (
            node.replace("\xa0", " ").strip()
            if isinstance(node, str)
            else node[0] != "br"
        )
        for node in nodes
    )


def _trim_breaks(nodes):
    """Drop <br> and blank text at the edges of a line wrapper's content."""
    nodes = list(nodes)
    for index in (0, -1):
        while nodes and (
            nodes[index] == _BR
            or (isinstance(nodes[index], str) and not nodes[index].strip())
        ):
            nodes.pop(index)
    return nodes


def _inline(nodes):
    """Normalize inline content; nested wrappers or blocks become line breaks."""
    result = []
    for node in nodes:
        if isinstance(node, str):
            result.append(node)
        elif node[0] in {"ul", "ol"}:
            result.append(_block(node))
        elif _is_block(node):
            inner = _trim_breaks(_inline(node[2]))
            if result and _meaningful(inner) and result[-1] != _BR:
                result.append(_BR)
            result.extend(inner)
        else:
            result.append((node[0], node[1], _inline(node[2])))
    return result


def _block(node):
    """Normalize one block element's children according to its content model."""
    tag, attrs, children = node
    if tag == "blockquote":
        return (tag, attrs, _flow(children))
    if tag in {"ul", "ol"}:
        return (
            tag,
            attrs,
            [
                _block(child)
                if not isinstance(child, str) and child[0] == "li"
                else child
                for child in children
            ],
        )
    return (tag, attrs, _inline(children))


def _flow(nodes, *, wrapped=False):
    """Normalize a container (the document, a blockquote or a wrapper) of blocks.

    A container without wrappers (other than a wrapper's own content, which
    is ``wrapped``) is only normalized below it, so canonical
    content (and a concatenation of canonical parts, such as a TEST banner
    and a template) is left exactly as it is. Where a wrapper is present,
    wrappers of inline content become paragraphs, wrappers of blocks are
    unwrapped, loose inline runs beside them become paragraphs, and runs of
    only spaces or <br> (an editor's blank line) are dropped.
    """
    if not wrapped and not any(
        not isinstance(node, str) and node[0] in _WRAPPERS for node in nodes
    ):
        return [
            node
            if isinstance(node, str)
            else _block(node)
            if _is_block(node)
            else (node[0], node[1], _inline(node[2]))
            for node in nodes
        ]
    result, run = [], []

    def flush():
        """Close the pending inline run as a paragraph, or keep only its spaces."""
        if _meaningful(run):
            result.append(("p", [], _trim_breaks(_inline(run))))
        else:
            result.extend(node for node in run if isinstance(node, str))
        run.clear()

    for node in nodes:
        if not _is_block(node):
            run.append(node)
            continue
        flush()
        if node[0] not in _WRAPPERS:
            result.append(_block(node))
        elif any(_is_block(child) for child in node[2]):
            result.extend(_flow(node[2], wrapped=True))
        else:
            run.extend(node[2])
            flush()
    flush()
    return result


def _spaces(node):
    """True for text of only spaces, such as the source's own indentation."""
    return isinstance(node, str) and not node.strip()


def _blank(nodes):
    """True when nothing in these nodes shows: no words and no image."""
    return all(
        _spaces(node) if isinstance(node, str) else node[0] != "img" and _blank(node[2])
        for node in nodes
    )


def _cell(nodes):
    """A table cell's content without the spaces and <br> at its edges."""
    nodes = [] if _blank(nodes) else _trim_breaks(_untabled(nodes))
    if nodes and isinstance(nodes[0], str):
        nodes[0] = nodes[0].lstrip()
    if nodes and isinstance(nodes[-1], str):
        nodes[-1] = nodes[-1].rstrip()
    return nodes


def _joined(groups, separator):
    """One list of the groups that hold something, with ``separator`` between.

    A block needs none before it: _flow and _inline set it apart themselves.
    """
    result = []
    for nodes in filter(None, groups):
        if result and not _is_block(nodes[0]):
            result.append(separator)
        result.extend(nodes)
    return result


def _rows(table):
    """Each row of a table as one list of nodes, its cells a space apart."""
    for part in table[2]:
        if isinstance(part, str):
            continue  # The parser leaves only spaces between rows.
        if part[0] == "tr":
            cells = (_cell(cell[2]) for cell in part[2] if not isinstance(cell, str))
            yield _joined(cells, " ")
        elif part[0] == "caption":
            yield _cell(part[2])
        else:
            yield from _rows(part)


def _untabled(nodes):
    """Replace each table by a wrapper of its words, for _flow (#4304).

    No table is allowed, and dropping its tags alone would run the words of its
    cells together. So a space follows each cell and a line break each row. A
    cell's paragraphs, lists and headings stay what they are.
    """
    result = []
    for index, node in enumerate(nodes):
        if isinstance(node, str):
            result.append(node)
        elif node[0] != "table":
            result.append((node[0], node[1], _untabled(node[2])))
        elif content := _joined(_rows(node), _BR):
            result.append(("div", [], content))
            # In a list item, words after the table start on a new line. _flow
            # drops this break where the table becomes a paragraph.
            seen = (item for item in nodes[index + 1 :] if not _spaces(item))
            if next(seen, _BR) != _BR:
                result.append(_BR)
    return result


def _normalize(clean):
    """Rewrite wrappers, presentational tags and tables in nh3 output (see _flow)."""
    parser = _Tree()
    parser.feed(clean)
    parser.close()
    return _serialize(_flow(_untabled(parser.root[2])))


def text_html(value):
    """Escape plain text for HTML exactly as the sanitizer writes text.

    Server-built fragments (receipt facts, Testing banners) are compared
    against sanitizer output by the delivery check, so they must match it:
    quotes stay literal, a non-breaking space (common in names pasted from
    word processors) is written as ``&nbsp;``, and CR or CRLF line endings
    become LF, as the HTML parser normalizes them.
    """
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return escape(value, quote=False).replace("\u00a0", "&nbsp;")


def sanitize_html(value, *, origin=None):
    """No styles, forms, event handlers, executable URL schemes or foreign images.

    Structure survives: browser line wrappers (<div>) become paragraphs and
    <b>/<i> become <strong>/<em> before the allowlist would strip them to bare
    text, the words of a table's cells stay apart (_untabled), and markup-free
    text keeps its paragraphs. Content that is already canonical passes through
    unchanged, so stored content stays a fixed point.
    An ``<img>`` survives only as a hosted image (#346): a file placeholder in
    stored content, or, when ``origin`` is given (rendered output and the
    delivery checks), this deployment's hosted-file link.
    """
    value = bounded_text(value)
    if "\n" in value and not _MARKUP.search(value):
        value = _plain_paragraphs(value)
    staged = _clean(value, TAGS | _WRAPPERS | _TABLES | _RENAMES.keys(), origin)
    if _REWRITTEN.search(staged):
        try:
            value = _normalize(staged)
        except RecursionError:
            # Some hundred tables or wrappers inside one another, which no text
            # has: refused like any other source that can't be read.
            raise ValueError("Content has too many tags in one another.") from None
    clean = bounded_text(_clean(value, TAGS, origin))
    # Stripping every tag (a lone <span>, a comment, "<family name>") can
    # leave markup-free text with line breaks. Give it paragraphs now, as the
    # next pass would, so the result is a fixed point: the preview step and
    # the render-time canonical checks both require one (#301).
    if "\n" in clean and not _MARKUP.search(clean):
        clean = bounded_text(_clean(_plain_paragraphs(clean), TAGS, origin))
    return clean


# A link to the sign-in page, and words that are a web address themselves: with
# a slash or a second dot, as "St.Mary" is none.
_SIGN_IN_LINK = re.compile(r"{{\s*generic_family_url\s*}}")
_WRITTEN_ADDRESS = re.compile(
    r"(?=\S*/|\S*\.\S*\.)"
    r"(?:https?://)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?::\d+)?(?:/\S*)?",
    re.IGNORECASE,
)


class _PlainText(HTMLParser):
    """Extract readable text only after sanitization, preserving block boundaries.

    Paragraphs are separated by a blank line, list items start with "- " (or
    "1. " in numbered lists) and each link is written "label: URL" so its
    target survives in the plain-text alternative. An image is written as its
    description, "[Image: ...]", and one that is only decoration not at all
    (#3268); ``images`` False leaves every image out, as before that. A link to
    the sign-in page whose words are a typed address is written as the
    placeholder alone (#4400), which is that address and always the right one;
    ``once`` False writes both, as before that.
    """

    def __init__(self, *, images=True, once=True):
        super().__init__(convert_charrefs=True)
        self.images = images
        self.once = once
        self.parts = []
        self.lists = []
        self.link = None

    def handle_data(self, data):
        self.parts.append(data)
        if self.link is not None:
            self.link[1].append(data)

    def handle_starttag(self, tag, attrs):
        # A nested list continues its item's lines; only the outermost list
        # is set apart from surrounding paragraphs.
        if tag in {"p", "br", "h2", "h3", "blockquote"} or (
            tag in {"ul", "ol"} and not self.lists
        ):
            self.parts.append("\n")
        if tag in {"ul", "ol"}:
            self.lists.append(0 if tag == "ol" else None)
        elif tag == "li":
            depth = max(len(self.lists) - 1, 0)
            number = self.lists[-1] if self.lists else None
            if number is not None:
                self.lists[-1] = number = number + 1
            self.parts.append("\n" + "  " * depth + (f"{number}. " if number else "- "))
        elif tag == "a":
            self.link = (dict(attrs).get("href") or "", [], len(self.parts))
        elif tag == "img" and self.images:
            words = " ".join((dict(attrs).get("alt") or "").split())
            if words:
                self.handle_data(f"[Image: {words}]")

    def handle_endtag(self, tag):
        if tag in {"ul", "ol"} and self.lists:
            self.lists.pop()
        if tag in {"p", "h2", "h3", "blockquote"} or (
            tag in {"ul", "ol"} and not self.lists
        ):
            self.parts.append("\n")
        elif tag == "a" and self.link is not None:
            href, words, start = self.link
            words = "".join(words)
            label = words.strip()
            self.link = None
            if (
                self.once
                and _SIGN_IN_LINK.fullmatch(href)
                and _WRITTEN_ADDRESS.fullmatch(label)
            ):
                self.parts[start:] = [words.replace(label, href)]
                return
            # A bare "mailto:"/"tel:" target repeats the visible address.
            target = re.sub(r"^(mailto|tel):", "", href)
            if href and target != label:
                self.parts.append(": " + href if label else href)


_SCHEME = re.compile(r"^\s*([a-z][a-z0-9+.-]*):", re.IGNORECASE)


class _Markup(HTMLParser):
    """Record the raw tags, attributes and comments of unsanitized input.

    Only parsed, never rendered: this reports what the sanitizer will drop.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.comments = False
        # Depth inside an element dropped with its content: its descendants
        # vanish with it, so they are not reported separately.
        self.dropped = 0

    def handle_starttag(self, tag, attrs):
        if not self.dropped:
            self.tags.append((tag, attrs))
        if tag in _DROPPED_WITH_CONTENT:
            self.dropped += 1

    def handle_endtag(self, tag):
        if tag in _DROPPED_WITH_CONTENT and self.dropped:
            self.dropped -= 1

    def handle_startendtag(self, tag, attrs):
        if not self.dropped:
            self.tags.append((tag, attrs))

    def handle_comment(self, data):
        self.comments = True


def removed_markup(value):
    """Describe, in plain words, the markup that sanitize_html drops from value.

    The live visual editor shows this beside the sanitized preview, so an
    Admin who pastes HTML knows why an element, attribute or link vanished.
    Structure-preserving rewrites (div to paragraph, b to strong) are not
    removals and are not reported. The result is sorted and bounded.
    """
    parser = _Markup()
    parser.feed(bounded_text(value))
    parser.close()
    kept = TAGS | _WRAPPERS | _RENAMES.keys()
    removed = set()
    for tag, attrs in parser.tags:
        if tag not in kept:
            removed.add(
                f"<{tag}> element and its content"
                if tag in _DROPPED_WITH_CONTENT
                else f"<{tag}> element"
            )
            continue
        if tag == "img":
            values = dict(attrs)
            if not _image_source(values.get("src") or "", None):
                removed.add("image not from the hosted file library")
                continue
            for name in values.keys() - {"src", "alt", "width"}:
                removed.add(f"{name} attribute")
            continue
        for name, attribute in attrs:
            if tag == "a" and name in {"href", "title", "rel"}:
                scheme = _SCHEME.match(attribute or "") if name == "href" else None
                if scheme and scheme.group(1).lower() not in _LINK_SCHEMES:
                    removed.add(f"{scheme.group(1).lower()}: link target")
                continue
            removed.add(f"{name} attribute")
    if parser.comments:
        removed.add("HTML comments")
    return sorted(removed)[:20]


@dataclass(frozen=True)
class SafeContent:
    """The owning immutable content record stores these already-sanitized values."""

    html: str
    text: str


def prepare_content(html, *, text=None, origin=None, once=True):
    """Sanitize before storage; allow independently edited, bounded plain text.

    ``origin`` admits rendered hosted-image links (see ``sanitize_html``);
    content being stored never passes one. ``once`` False makes the plain text
    as before #4400 (see ``_PlainText``).
    """
    clean = sanitize_html(html, origin=origin)
    parser = _PlainText(once=once)
    parser.feed(clean)
    plain = bounded_text(text) if text is not None else _generated(parser.parts)
    return SafeContent(clean, plain)


def _generated(parts):
    """The plain text generated from sanitized HTML's extracted parts.

    Lines holding only spaces or tabs come from the source's own indentation
    (an indented list, say), so they are dropped, and trailing whitespace is
    stripped from the rest (#385); then runs of blank lines collapse to one.
    Empty lines are kept: they are the generator's own paragraph breaks.
    """
    lines = "\n".join(
        line.rstrip() for line in "".join(parts).split("\n") if not line or line.strip()
    )
    return re.sub(r"\n{3,}", "\n\n", lines).strip()


def _legacy_generated(parts):
    """The plain text the generator wrote before #385 kept whitespace-only lines."""
    return re.sub(r"\n{3,}", "\n\n", "".join(parts)).strip()


def generated_text_matches(html, text):
    """Whether ``text`` is what ``html`` generates, now or in an earlier way.

    Content saved with generated plain text before the generator stopped
    keeping whitespace-only lines (#385), or before it wrote images (#3268) or
    a typed sign-in address once (#4400), still counts as generated, so it does
    not suddenly look hand-edited.
    """
    clean = sanitize_html(html)
    for images, once in product((True, False), repeat=2):
        parser = _PlainText(images=images, once=once)
        parser.feed(clean)
        if text in {_generated(parser.parts), _legacy_generated(parser.parts)}:
            return True
    return False


def file_references(value):
    """The hosted-file slugs a template names with ``{{ file.<slug> }}``."""
    return frozenset(FILE_PLACEHOLDER.findall(bounded_text(value)))


def image_references(html):
    """The slugs sanitized HTML shows as inline images, and whether one lacks alt.

    Only images whose source is a file placeholder survive sanitizing, so
    this sees every inline image in stored content.
    """
    slugs, missing_alt = set(), False
    for tag in _IMAGE_TAG.finditer(html):
        attributes = _image_attributes(tag)
        source = attributes.get("src", "")
        if FILE_PLACEHOLDER.fullmatch(source):
            slugs.add(FILE_PLACEHOLDER.fullmatch(source)[1])
            missing_alt = missing_alt or "alt" not in attributes
    return frozenset(slugs), missing_alt


def described_credentials(html):
    """The Family code and link placeholders in images' descriptions (#3268).

    There they would count as given, though no reader sees them beside the
    picture.
    """
    words = " ".join(
        _image_attributes(tag).get("alt", "") for tag in _IMAGE_TAG.finditer(html)
    )
    return sorted(FAMILY_CREDENTIAL_PLACEHOLDERS & set(PLACEHOLDER.findall(words)))


def redraw_images(html, draw):
    """Sanitized HTML with each hosted image's tag written again by ``draw``.

    ``draw(slug, attributes)`` gets the image's slug and its attributes, whose
    values are escaped already, and returns the attributes to write, escaped
    too. Only for a copy that is shown: stored content keeps the sanitizer's
    own tags.
    """

    def tag(match):
        attributes = _image_attributes(match)
        named = FILE_PLACEHOLDER.fullmatch(attributes.get("src", ""))
        if not named:
            return match[0]
        written = draw(named[1], attributes)
        return (
            "<img"
            + "".join(f' {name}="{value}"' for name, value in written.items())
            + ">"
        )

    return _IMAGE_TAG.sub(tag, html)


def validate_template(value, *, subject=False):
    """Only simple named placeholders; never evaluate Django/Jinja expressions.

    Returns the named placeholders. Hosted-file placeholders (#346) are
    accepted in bodies and returned separately by ``file_references``; a
    subject cannot carry one.
    """
    bounded_text(value)
    if subject and (len(value) > MAX_SUBJECT or any(char in value for char in "\r\n")):
        raise ValueError("Invalid email subject.")
    names = set(PLACEHOLDER.findall(value))
    remainder = PLACEHOLDER.sub("", value)
    files = FILE_PLACEHOLDER.findall(remainder)
    remainder = FILE_PLACEHOLDER.sub("", remainder)
    if (
        (subject and files)
        or names - PLACEHOLDERS
        or any(marker in remainder for marker in ("{{", "}}", "{%", "%}", "{#", "#}"))
    ):
        raise ValueError("Unsupported template placeholder.")
    return frozenset(names)


def names_placeholder(name, *parts):
    """Whether any template part (None is allowed) uses the placeholder ``name``."""
    return any(name in PLACEHOLDER.findall(part or "") for part in parts)


def offered_placeholders(kind, slot):
    """The placeholders an editor offers for one page or email, sorted."""
    if kind == "email" and slot in FAMILY_SEND_EMAILS:
        return sorted(PLACEHOLDERS)
    names = PLACEHOLDERS - FAMILY_SEND_PLACEHOLDERS
    if (kind, slot) == ("email", "confirmation"):
        # A receipt refuses them (validate_receipt_content).
        names -= FAMILY_CREDENTIAL_PLACEHOLDERS
    return sorted(names)


def cut_at_parts(html):
    """Sanitized HTML cut at its form parts: ``[html, part, html, ...]`` (#1063).

    Every second item is a part's name, and HTML without one is a list of one. A
    part is a paragraph of its own at the top level, so each piece is whole
    HTML. The tags are walked, not only searched, so that neither a list's
    paragraph nor an image's description that looks like one is a part.
    """
    pieces, start, depth = [], 0, 0
    for tag in _ANY_TAG.finditer(html):
        if tag[2] in _VOID:
            continue
        if tag[1]:
            depth -= 1
            continue
        part = None if depth else _PART_PARAGRAPH.match(html, tag.start())
        if part:
            pieces += [html[start : tag.start()], part[1]]
            start = part.end()
        depth += 1
    return [*pieces, html[start:]]


def without_parts(html, text="", allowed=None):
    """A page's HTML and generated plain text without its form parts (#1063).

    With ``allowed``, the parts this page may place, another or a second one is
    refused. A part anywhere else than ``cut_at_parts`` finds it stays, so that
    ``validate_template`` refuses it as it does any unknown placeholder.
    """
    pieces = cut_at_parts(html)
    names = pieces[1::2]
    if allowed is not None and (
        len(names) != len(set(names)) or not allowed.issuperset(names)
    ):
        raise ValueError("Unsupported form part.")
    text = PART_PLACEHOLDER.sub(
        lambda match: "" if match[1] in names else match[0], text
    )
    return "".join(pieces[::2]), text


def without_part(html, name):
    """A page's HTML without the one form part ``name``; the others keep their place."""
    first, *rest = cut_at_parts(html)
    return first + "".join(
        ("" if part == name else f"<p>{{{{ part.{part} }}}}</p>") + piece
        for part, piece in zip(rest[::2], rest[1::2], strict=True)
    )


def validate_page_content(html, text):
    """A Family page belongs to no send, so it has no facts of one (#3261)."""
    if any(validate_template(part) & FAMILY_SEND_PLACEHOLDERS for part in (html, text)):
        raise ValueError("Pages cannot contain facts of one email send.")


@dataclass(frozen=True)
class HostedLinks:
    """The public link of every hosted file (#346), for one render.

    ``origin`` is the deployment's public origin and ``urls`` maps each slug
    to its absolute link. A slug with no file (possible only after a restore,
    or for a reopened archived campaign) links to the unavailable page.
    """

    origin: str
    urls: dict

    def url(self, slug):
        """The absolute link for ``slug``."""
        return self.urls.get(slug) or self.origin + UNAVAILABLE_FILE_PATH


def subject_line(value, limit=MAX_SUBJECT):
    """A finished subject as one line of at most ``limit`` characters (#4180).

    A name from ParishSoft may hold a line break, and a large household's names
    may be long; neither may cost the Family its email. Each run of control
    characters and line breaks becomes one space (never nothing, which could
    join two harmless halves into a reserved marker), and a long subject ends
    in "…". The same text always gives the same subject, as a retry needs, and
    one that was right already stays as it is.
    """
    return shortened(_NOT_IN_HEADER.sub(" ", value), limit)


def render_template(value, substitutions, *, html=False, subject=False, files=None):
    """Escape every substitution, then sanitize again at the output boundary.

    ``files`` (``HostedLinks``) expands hosted-file placeholders; content that
    names a file cannot render without it. A subject comes out as one line
    within its limit (``subject_line``).
    """
    names = validate_template(value, subject=subject)
    if not names <= substitutions.keys():
        raise ValueError("A required template substitution is missing.")
    if file_references(value):
        if not isinstance(files, HostedLinks):
            raise ValueError("Hosted file links are required.")
        value = FILE_PLACEHOLDER.sub(
            lambda match: escape(files.url(match[1]), quote=True), value
        )
    replacements = {
        name: escape(bounded_text(substitutions[name]), quote=True)
        if html
        else bounded_text(substitutions[name])
        for name in names
    }
    # Count the exact UTF-8 expansion before allocating the combined result.
    # Each escaped replacement is individually bounded by six times the input;
    # repeated placeholders must never multiply that into a gigabyte buffer.
    lengths = {name: len(text.encode("utf-8")) for name, text in replacements.items()}
    total = len(value.encode("utf-8"))
    for match in PLACEHOLDER.finditer(value):
        total += lengths[match[1]] - len(match[0].encode("utf-8"))
    if total > MAX_TEXT_BYTES:
        raise ValueError("Template output exceeds the content limit.")
    rendered = PLACEHOLDER.sub(lambda match: replacements[match[1]], value)
    bounded_text(rendered)
    if subject:
        rendered = subject_line(rendered)
    if not html:
        return rendered
    return sanitize_html(rendered, origin=files.origin if files else None)


def family_email_problems(subject, html, text):
    """Every way an invitation/reminder breaks the access contract, per part.

    Returns ``(part, problem, names)`` tuples in a fixed order: ``part`` is
    "subject", "html" or "text"; ``problem`` is "credential" (an access
    placeholder in the subject), "reserved" (a reserved system marker) or
    "missing" (a required placeholder absent from a body); ``names`` are the
    placeholders concerned. Editors turn these into specific messages.
    """
    problems = []
    names = validate_template(subject, subject=True) & FAMILY_CREDENTIAL_PLACEHOLDERS
    if names:
        problems.append(("subject", "credential", tuple(sorted(names))))
    for part, value in (("subject", subject), ("html", html), ("text", text)):
        if FAMILY_CODE_MARKER in value or FAMILY_LINK_MARKER in value:
            problems.append((part, "reserved", ()))
    for part, value in (("html", html), ("text", text)):
        missing = FAMILY_CREDENTIAL_PLACEHOLDERS - validate_template(value)
        if missing:
            problems.append((part, "missing", tuple(sorted(missing))))
    return problems


def validate_family_email(subject, html, text):
    """Share the invitation/reminder contract across editing, apply and rendering.

    Access credentials belong in both body alternatives, never a subject/header.
    Generated plaintext is checked after HTML extraction, so an href-only link
    cannot silently disappear from that alternative. Authors can edit the plain
    text explicitly when extraction cannot preserve the required placeholders.
    """
    messages = {
        "credential": "Family credentials belong in email bodies, not subjects.",
        "reserved": "Family email contains a reserved placeholder.",
        "missing": "Each Family email body requires its code and link.",
    }
    problems = family_email_problems(subject, html, text)
    if problems:
        raise ValueError(messages[problems[0][1]])


def validate_receipt_content(subject, html, text):
    """Receipts never substitute access credentials, including in optional prose.

    Nor do they carry the facts of a scheduled send, which a receipt is not
    part of (#3261).

    Use this at authoring, configuration apply and rendering. Reserved markers
    are forbidden too: a receipt is never a credential-bearing dispatch input.
    An empty subject is allowed for the separately authored body-only block;
    the email template and final envelope enforce a nonempty subject.
    """
    for value, header in ((subject, True), (html, False), (text, False)):
        names = validate_template(value, subject=header)
        if names & FAMILY_CREDENTIAL_PLACEHOLDERS:
            raise ValueError("Submission receipts cannot contain access credentials.")
        if names & FAMILY_SEND_PLACEHOLDERS:
            raise ValueError("Submission receipts belong to no email send.")
        if any(
            marker in value
            for marker in (
                FAMILY_CODE_MARKER,
                FAMILY_LINK_MARKER,
                RECEIPT_ALLOCATION_MARKER,
            )
        ):
            raise ValueError("Submission receipts cannot contain reserved markers.")


def validate_admin_digest_content(subject, html, text):
    """Digest templates use public parish/campaign facts, never a chosen Family.

    Hosted files (#346) are for parishioners, so Admin digests carry none.
    """
    for value, header in ((subject, True), (html, False), (text, False)):
        if not validate_template(value, subject=header) <= ADMIN_DIGEST_PLACEHOLDERS:
            raise ValueError("Admin digests require public campaign placeholders.")
        if file_references(value) or "<img" in value:
            raise ValueError("Admin digests cannot link hosted files.")
        if any(
            marker in value
            for marker in (
                FAMILY_CODE_MARKER,
                FAMILY_LINK_MARKER,
                RECEIPT_ALLOCATION_MARKER,
                DIGEST_ALLOCATION_MARKER,
            )
        ):
            raise ValueError("Admin digests cannot contain reserved markers.")


def validate_share_label(value):
    """Share options permit only non-private parish, period and pronoun values."""
    if type(value) is not str or not value.strip() or len(value) > 1024:
        raise ValueError("A bounded share-option label is required.")
    if not validate_template(value) <= SHARE_PLACEHOLDERS or file_references(value):
        raise ValueError("Unsupported share-option placeholder.")
    return value


@dataclass(frozen=True)
class Graphic:
    """Validated bytes with a random server filename, no retained upload metadata."""

    name: str
    content_type: str
    data: bytes
    width: int
    height: int


# Each Parish logo size's output bound, (width, height) in pixels: every
# stored file is fitted within it and never enlarged. The menu logo may be a
# wide wordmark (#1062), up to 4 times as wide as its 128-pixel height, so it
# stays sharp drawn up to 256 x 64 CSS pixels in the header on a
# high-density screen; the others fit a square. The branding asset insert
# guard (schema migration 0074) enforces the same bounds.
LOGO_SIZES = {
    "large": (1024, 1024),
    "menu": (512, 128),
    "icon": (128, 128),
    "favicon": (32, 32),
}


def prepare_graphics(upload):
    """Bounded PNG/JPEG/WebP input; static PNG variants strip EXIF and active data.

    Returns all four logo sizes, each fitted within its ``LOGO_SIZES`` bound
    from the one upload.
    """
    return _normalized_variants(upload, tuple(LOGO_SIZES.items()))


# Campaign artwork (#248): one normalized PNG, fitted within this many pixels
# per side. A banner is shown up to about 600 CSS px wide; a section icon at
# about 96 CSS px, so 256 stays sharp on high-density phone screens.
ARTWORK_SIZES = {"banner": 1024, "section": 256}


def prepare_artwork(upload, label):
    """Normalize one campaign banner or section icon like a logo upload.

    A banner must be wide (at least 2:1) and an icon roughly square (at most
    2:1 either way), so neither can crowd a phone screen or a Family page.
    """
    if label not in ARTWORK_SIZES:
        raise ValueError("Unknown artwork kind.")
    size = ARTWORK_SIZES[label]
    graphics = _normalized_variants(upload, ((label, (size, size)),))
    graphic = graphics[label]
    ratio = graphic.width / graphic.height
    if (label == "banner" and ratio < 2) or (
        label == "section" and not 0.5 <= ratio <= 2
    ):
        raise ValueError("Upload does not have the expected shape.")
    return graphics


@dataclass(frozen=True)
class ImageFacts:
    """What an uploaded image is, before any slot's rule judges it (#1062).

    ``format`` is the decoder's name (``PNG``, ``JPEG`` or ``WEBP``); width
    and height are as displayed, after any EXIF rotation; ``frames`` is how
    many frames it has (more than one is an animation).
    """

    format: str
    width: int
    height: int
    frames: int


# EXIF orientations that turn the stored image a quarter turn, so the
# displayed width and height are the stored ones swapped.
_QUARTER_TURNS = frozenset({5, 6, 7, 8})


def image_facts(data):
    """Read an upload's format, displayed size and frame count without
    decoding its pixels; raise ValueError unless it is a readable PNG, JPEG
    or WebP image within the decoder's own decompression-bomb bound.

    Only the header is read. An image over ``MAX_IMAGE_PIXELS`` is answered
    as soon as its size is known: reading a PNG's EXIF loads (decodes) the
    whole image, so a small, highly compressed upload of huge dimensions
    could otherwise take hundreds of megabytes before being refused. Its
    rotation does not matter then, since the pixel count is the same.
    """
    formats = ("PNG", "JPEG", "WEBP")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            # verify() must come straight after opening, and leaves the image
            # unusable, so the facts are read from a second opening.
            with Image.open(BytesIO(data), formats=formats) as probe:
                probe.verify()
            with Image.open(BytesIO(data), formats=formats) as probe:
                # The JPEG decoder also opens other formats, such as MPO
                # (multi-picture) files; only the three named are accepted.
                if probe.format not in formats:
                    raise ValueError
                width, height = probe.size
                frames = getattr(probe, "n_frames", 1)
                if (
                    width * height <= MAX_IMAGE_PIXELS
                    and probe.getexif().get(0x0112) in _QUARTER_TURNS
                ):
                    width, height = height, width
                return ImageFacts(probe.format, width, height, frames)
    except UNREADABLE_IMAGE:
        raise ValueError("Upload must be a readable PNG, JPEG or WebP image.") from None


def prepare_slot_graphic(data, label, bound):
    """Normalize one separately uploaded logo size (#1062) like any logo:
    re-encoded from a fresh pixel buffer and fitted within ``bound``
    (width, height) pixels, never enlarged. The slot's own rules are
    checked first by the caller (``branding_slots``)."""
    return _normalized_variants(BytesIO(data), ((label, bound),))[label]


def _normalized_variants(upload, sizes):
    """Decode one bounded upload once and emit fresh PNGs fitted to each size.

    ``sizes`` pairs each output label with its (width, height) bound. Every
    output is re-encoded from a fresh pixel buffer, so EXIF, ICC and text
    chunks from the upload are never kept.
    """
    try:
        data = upload.read(MAX_IMAGE_BYTES + 1)
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_IMAGE_BYTES:
            raise ValueError
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as probe:
                if (
                    probe.format not in {"PNG", "JPEG", "WEBP"}
                    or probe.width * probe.height > MAX_IMAGE_PIXELS
                    or getattr(probe, "n_frames", 1) != 1
                ):
                    raise ValueError
                probe.verify()
            with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as source:
                source.load()
                normalized = ImageOps.exif_transpose(source).convert("RGBA")
                # Every output is at most 1,024 pixels per side. Bound the pixel
                # copy before discarding metadata rather than making several
                # full-resolution RGBA buffers from an accepted 16 MP upload.
                normalized.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                # A fresh pixel buffer deliberately discards EXIF/ICC/text data.
                clean = Image.frombytes("RGBA", normalized.size, normalized.tobytes())
        result = {}
        for label, bound in sizes:
            variant = clean.copy()
            variant.thumbnail(bound, Image.Resampling.LANCZOS)
            output = BytesIO()
            variant.save(output, format="PNG")
            result[label] = Graphic(
                f"{uuid4().hex}.png", "image/png", output.getvalue(), *variant.size
            )
        return result
    except UNREADABLE_IMAGE:
        raise ValueError("Upload must be a supported, bounded static image.") from None


# Widest banner a Family email shows; most email layouts are about 600px wide.
EMAIL_BANNER_WIDTH = 600


def email_banner(image, alt):
    """Server-built banner image for the top of a Family email (#248).

    ``image`` is ``{"url", "width", "height"}`` for a published campaign
    banner, or ``None`` for no banner. Parish content itself never carries
    images; this markup comes only from here. Email clients need absolute
    HTTPS image addresses, so any other address yields no banner at all.
    The inline style keeps the banner fluid on narrow phone mail clients.
    """
    if not image:
        return ""
    url = image["url"]
    if type(url) is not str or not url.startswith("https://") or '"' in url:
        return ""
    width = min(image["width"], EMAIL_BANNER_WIDTH)
    height = max(1, round(image["height"] * width / image["width"]))
    return (
        f'<p><img src="{escape(url, quote=True)}" alt="{escape(alt, quote=True)}" '
        f'width="{width}" height="{height}" style="display:block;width:100%;'
        f'max-width:{width}px;height:auto;border:0"></p>'
    )


# The fixed Testing notice route_family_mail() puts before any banner; its
# description text is escaped, so it contains no "<".
_TEST_NOTICE = r"(?:<h2>TEST</h2><p>[^<]*</p>)?"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def without_email_banner(html, origin):
    """Remove the one server-built campaign banner (#248) before content checks.

    Family email HTML is otherwise exactly sanitized parish content, which
    never admits images. Only exactly what email_banner() builds is allowed,
    only once, only first (after the fixed Testing notice, if any), only from
    this deployment's public HTTPS ``origin``, and only a wide image (at least
    twice as wide as tall), so it can never serve as a hidden tracking pixel.
    Anything else is left in place and fails the sanitizer comparison.
    """
    if type(origin) is not str or not re.fullmatch(
        r"https://[A-Za-z0-9.\-]+(?::[0-9]{1,5})?", origin
    ):
        return html
    match = re.match(
        _TEST_NOTICE
        + r'(<p><img src="'
        + re.escape(origin)
        + r"/branding/"
        + _UUID
        + r'\.png" alt="[^"<>]*" width="([0-9]{1,4})" height="([0-9]{1,4})" '
        r'style="display:block;width:100%;max-width:\2px;height:auto;border:0">'
        r"</p>)",
        html,
    )
    if not match or int(match.group(2)) < 2 * int(match.group(3)):
        return html
    return html[: match.start(1)] + html[match.end(1) :]
