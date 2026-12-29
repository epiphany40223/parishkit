"""Which code points a reader sees as one character.

Python has no grapheme segmentation, so this is a close approximation. The
module imports nothing of the product, so any part of it may use it.
"""

import unicodedata

# Code points that attach to the one before them in what a reader sees as
# one character: variation selectors, emoji skin-tone modifiers, the tag
# characters of some flags, and the supplementary variation selectors
# (combining marks go by category).
ATTACHED = (
    (0xFE00, 0xFE0F),
    (0x1F3FB, 0x1F3FF),
    (0xE0020, 0xE007F),
    (0xE0100, 0xE01EF),
)
ZERO_WIDTH_JOINER = "\N{ZERO WIDTH JOINER}"
# Two regional indicator letters make one flag.
REGIONAL = (0x1F1E6, 0x1F1FF)


def attached(char):
    """Whether ``char`` joins the character before it."""
    point = ord(char)
    return unicodedata.category(char) in ("Mn", "Mc", "Me") or any(
        low <= point <= high for low, high in ATTACHED
    )


def regional(char):
    """Whether ``char`` is one of the two letters of a flag."""
    return REGIONAL[0] <= ord(char) <= REGIONAL[1]


def _splits(text, end):
    """Whether a cut at ``end`` would leave a part of a character behind."""
    if attached(text[end]) or ZERO_WIDTH_JOINER in text[end - 1 : end + 1]:
        return True
    if not regional(text[end]):
        return False
    start = end
    while start and regional(text[start - 1]):
        start -= 1
    return (end - start) % 2 == 1


def shortened(text, limit):
    """``text``, or its beginning with "…" if it has more than ``limit`` code points.

    The cut falls between two characters as a reader sees them, never inside an
    emoji or between a letter and its accent.
    """
    if len(text) <= limit:
        return text
    end = max(limit - 1, 0)
    while end and _splits(text, end):
        end -= 1
    return text[:end].rstrip() + "…"
