"""Closed no-image weekly report markup for the isolated mail boundary."""

import nh3

from .content import TAGS
from .report_markup import LAYOUT_ATTRIBUTES, LAYOUT_TAGS, layout_attribute

# A reference parish can submit thousands of distinct requests in one interval.
# Every report email has this bound, with images (``digest_content``) or without;
# ordinary authored prose has its own. The database admits the same 8 MiB.
MAX_WEEKLY_BODY_BYTES = 8 * 1024 * 1024


def validate_weekly_body(html, text):
    """Validate compiled bodies without repairing, interpreting, or logging them."""
    try:
        if any(
            type(value) is not str
            or not value.strip()
            or "\x00" in value
            or len(value.encode("utf-8")) > MAX_WEEKLY_BODY_BYTES
            for value in (html, text)
        ):
            raise ValueError
        clean = nh3.clean(
            html,
            # The desktop report layout (#720): closed styles and table
            # attributes only; still no images.
            tags=TAGS | LAYOUT_TAGS,
            attributes=LAYOUT_ATTRIBUTES,
            attribute_filter=layout_attribute,
            url_schemes={"https", "http", "mailto", "tel"},
            link_rel="noopener noreferrer",
            strip_comments=True,
        )
        if clean != html:
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("Invalid compiled weekly digest content.") from None
