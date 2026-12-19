"""Read an Admin error page's ways on from its markup (#3417).

The page offers one primary button and at most one secondary
(``web.error_pages._actions``), in one ``.actions`` paragraph of its own
content. The Admin base also draws a hidden session-ended dialog with its
own sign-in button, so only the error page's content is read.
"""

import html
import re

# The error page's actions row, inside its own content.
_ROW = re.compile(
    r'<div class="error-page">.*?<p class="actions">(.*?)</p>\s*</div>', re.S
)
_LINK = re.compile(r"<a ([^>]*)>([^<]*)</a>")
_ATTRIBUTE = re.compile(r'([a-z-]+)="([^"]*)"')


def ways(body):
    """The page's ways on, in order, as ``(kind, url, words)``.

    ``kind`` is "primary" for the filled button and "secondary" otherwise;
    an empty list when the page offers none.
    """
    row = _ROW.search(body)
    if row is None:
        return []
    found = []
    for attributes, words in _LINK.findall(row[1]):
        named = dict(_ATTRIBUTE.findall(attributes))
        primary = "btn-primary" in named.get("class", "").split()
        found.append(
            (
                "primary" if primary else "secondary",
                html.unescape(named["href"]),
                html.unescape(words),
            )
        )
    return found
