"""``--html`` and ``--text``: the rendered page, masked (AUTO-R-005, AUTO-R-019).

Both modes print the page as the view rendered it, for debugging, under the
same secret rules as the page document: a CSRF token's value, a password
input's value and the value of every field the adapter names as secret are
replaced by a fixed mask before anything else happens, and the command line
then redacts the invocation's known secrets from the result as it does for
every output.
"""

from html import escape
from html.parser import HTMLParser

from .extract import BLOCKS, SILENT, Node, parse

MASK = "[redacted]"
# Elements that start a new line in ``--text``.
LINES = BLOCKS | {"p", "li", "br", "tr", "dt", "dd", "caption", "label"}


class _Masker(HTMLParser):
    """Copy a page through unchanged except for the values it must mask."""

    def __init__(self, csrf_fields, secret_names):
        """Keep character references as written, so the copy is the page."""
        super().__init__(convert_charrefs=False)
        self.csrf_fields = frozenset(csrf_fields)
        self.secret_names = frozenset(secret_names)
        self.parts = []
        self.masking = False

    def _masked(self, tag, values):
        """Whether an element's value is a secret or a token."""
        name = values.get("name")
        if tag == "textarea":
            return name in self.secret_names
        return tag == "input" and (
            name in self.csrf_fields
            or name in self.secret_names
            or (values.get("type") or "").lower() == "password"
        )

    def _start(self, tag, attrs, closing):
        """An opening tag: as written, or rebuilt with its value masked."""
        values = dict(attrs)
        raw = self.get_starttag_text()
        if self._masked(tag, values):
            if tag == "textarea":
                self.parts.append(raw + MASK)
                self.masking = True
                return
            if "value" in values:
                written = "".join(
                    f" {name}"
                    if value is None
                    else f' {name}="{escape(MASK if name == "value" else value)}"'
                    for name, value in attrs
                )
                raw = f"<{tag}{written}{closing}>"
        self.parts.append(raw)

    def handle_starttag(self, tag, attrs):
        """An opening tag."""
        self._start(tag, attrs, "")

    def handle_startendtag(self, tag, attrs):
        """A self-closing tag."""
        self._start(tag, attrs, " /")

    def handle_endtag(self, tag):
        """A closing tag; it ends a masked textarea's content."""
        if tag == "textarea":
            self.masking = False
        self.parts.append(f"</{tag}>")

    def _text(self, text):
        """Text, unless it is a masked textarea's content."""
        if not self.masking:
            self.parts.append(text)

    def handle_data(self, data):
        """Text as written."""
        self._text(data)

    def handle_entityref(self, name):
        """A named character reference as written."""
        self._text(f"&{name};")

    def handle_charref(self, name):
        """A numeric character reference as written."""
        self._text(f"&#{name};")

    def handle_comment(self, data):
        """A comment as written."""
        self.parts.append(f"<!--{data}-->")

    def handle_decl(self, decl):
        """A declaration (the doctype) as written."""
        self.parts.append(f"<!{decl}>")

    def handle_pi(self, data):
        """A processing instruction as written."""
        self.parts.append(f"<?{data}>")

    def unknown_decl(self, data):
        """A marked section as written."""
        self.parts.append(f"<![{data}]>")


def mask_html(html, *, csrf_fields, secret_names=()):
    """``html`` with every token and secret field value masked."""
    masker = _Masker(csrf_fields, secret_names)
    masker.feed(html)
    masker.close()
    return "".join(masker.parts)


def page_text(html):
    """The main region's visible text, a line per block, as a person reads it.

    Scripts, styles, templates and hidden elements are left out, and a
    ``<time>`` gives its ``datetime``, as in the page document.
    """
    root = parse(html)
    main = next((node for node in root.iter() if node.tag == "main"), None)
    body = next((node for node in root.iter() if node.tag == "body"), None)
    parts = []
    _walk(main or body or root, parts)
    lines = (" ".join(line.split()) for line in "".join(parts).splitlines())
    return "\n".join(line for line in lines if line)


def _walk(node, parts):
    """Collect ``node``'s visible text into ``parts``, breaking at blocks."""
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif not isinstance(child, Node) or child.tag in SILENT or child.hidden():
            continue
        elif child.tag == "time" and child.get("datetime"):
            parts.append(child.get("datetime"))
        else:
            breaks = child.tag in LINES
            if breaks:
                parts.append("\n")
            elif child.tag in {"td", "th"}:
                parts.append(" ")
            _walk(child, parts)
            if breaks:
                parts.append("\n")
