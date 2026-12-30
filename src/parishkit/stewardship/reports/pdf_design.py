"""The shared look of every Admin portal PDF: page frame, type, tables, cards.

Every report PDF is drawn with matplotlib (already the export renderer) on a
landscape US Letter page, in points measured from the page's top-left corner.
Each page carries the same frame: the parish name and report title with the
capture time in the header, and the privacy line, any Testing-mode note and
"Page N of M" in the footer. Inside the frame a report draws one of three
bodies: a table (``table_pages``/``draw_table``), field/value record cards
(``record_pages``/``draw_record_page``, via ``write_records``) or a grid of
address cards (``card_pages``/``draw_cards``). The Family timeline draws an
infographic body of its own on the same frame (``timeline_pdf``).

Text is set in the DejaVu fonts matplotlib bundles, so no font is installed
or downloaded. Wrapping measures each glyph's advance in those fonts and is
lossless: every character of every value is drawn, nothing is elided, and
characters the fonts cannot show become visible escapes (``visible_text``).
The colors are the Admin portal's (``design_tokens``): dark ink on white or
very light tints, so pages print cleanly in grayscale. Each page's ``Canvas``
draws them in the current palette (#3012).
"""

import re
from dataclasses import dataclass, replace
from functools import cache, cached_property
from itertools import chain, zip_longest
from pathlib import Path
from threading import Lock
from typing import NamedTuple

from parishkit.stewardship.web import dates, pdf_deadline
from parishkit.stewardship.web.design_tokens import current_palette

# The design tokens a page draws in, by name: ``Canvas.color`` gives each its
# value in the page's palette, so hand these to the canvas, never to
# matplotlib. Text colors meet WCAG AA on white and on the light fills; the
# fills print light in grayscale.
INK = "ink"
MUTED = "muted"
ACCENT = "accent"
ACCENT_STRONG = "accent-strong"
ACCENT_SOFT = "accent-soft"
PAPER_SOFT = "paper-soft"
BORDER = "border"
GOLD = "gold"
WARNING_INK = "warning-ink"

# Landscape US Letter, in points.
PAGE_WIDTH, PAGE_HEIGHT = 792.0, 612.0
MARGIN = 36.0
BODY_WIDTH = PAGE_WIDTH - 2 * MARGIN

# Type scale (points).
TITLE_SIZE = 17.0
EYEBROW_SIZE = 7.5
EYEBROW_PITCH = 9.0
DETAIL_SIZE = 8.0
# A one-subject report's heading under the title (the timeline's Family).
SUBJECT_SIZE = 13.0
SUBJECT_PITCH = 16.0
BODY_SIZE = 8.75
LABEL_SIZE = 8.0
FOOTER_SIZE = 7.5
# Baseline-to-baseline distance for body text and for the smaller lines.
LINE_PITCH = 11.5
SMALL_PITCH = 10.0

FONT_FILES = {
    "regular": "DejaVuSans.ttf",
    "bold": "DejaVuSans-Bold.ttf",
    "serif": "DejaVuSerif-Bold.ttf",
    # A Family code, set apart from the words around it (timeline_pdf).
    "mono": "DejaVuSansMono-Bold.ttf",
}


@cache
def font_path(face):
    """The bundled matplotlib font file for a face name in ``FONT_FILES``."""
    from matplotlib import get_data_path

    return str(Path(get_data_path()) / "fonts/ttf" / FONT_FILES[face])


# An FT2Font isn't safe to use from two threads, and every thread shares these (#3979).
# It is held for one use only: the drawing lock (``charts.rendering_style``) would make
# a list wait for another PDF's whole drawing before it is even laid out.
_FONT_LOCK = Lock()


@cache
def _font(face):
    """A FreeType face at 1 pt per em, for glyph advances and coverage.

    Get and use it only while holding ``_FONT_LOCK``.
    """
    from matplotlib.ft2font import FT2Font

    font = FT2Font(font_path(face))
    # At 72 dpi one pixel is one point, so advances come out in points per
    # point of type size.
    font.set_size(100, 72)
    return font


@cache
def charmap(face):
    """The code points one face can draw."""
    with _FONT_LOCK:
        return frozenset(_font(face).get_charmap())


@cache
def pdf_glyphs():
    """Characters both body faces can draw; anything else is escaped.

    Values are drawn in the regular and the bold face (a bold label, a bold
    addressee), so a character must be in both to be safe everywhere.
    """
    return charmap("regular") & charmap("bold")


_ADVANCES = {face: {} for face in FONT_FILES}


def text_width(text, size, face="regular"):
    """The drawn width of ``text`` in points, from the font's glyph advances.

    Kerning is ignored; it only ever narrows DejaVu text, so a measured line
    never overflows its column. Each character's advance is loaded once; a
    known one is read without the lock.
    """
    advances = _ADVANCES[face]
    total = 0.0
    for character in text:
        advance = advances.get(character)
        if advance is None:
            with _FONT_LOCK:
                glyph = _font(face).load_char(ord(character))
                advance = glyph.linearHoriAdvance / 65536 / 100
            advances[character] = advance
        total += advance
    return total * size


_WORDS = re.compile(r"\s+|\S+")
_MONTH = "|".join(f"{month}|{month[:3]}" for month in dates.MONTHS)
# Values with spaces in them that are read and typed as one (#4042): a telephone
# number as ``presentation.phone`` writes it, a date and a time as ``dates`` does.
_VALUES = "|".join(
    (
        r"(?:\+1 )?\(\d{3}\) \d{3}-\d{4}(?: ext\. \d+)?",
        r"\+\d{1,3}(?: \d[\d-]*)+(?: ext\. \d+)?",
        rf"(?:{_MONTH}) \d{{1,2}}, \d{{4}}",
        rf"\d{{1,2}} (?:{_MONTH}) \d{{4}}",
        r"\d{1,2}:\d{2} [AP]M",
    )
)
# Any punctuation after a value stays with it, as it does with a word.
_TOKENS = re.compile(rf"\s+|[(\[\"']*(?:{_VALUES})\S*|\S+")


def _tokens(paragraph, width, size, face):
    """Each run of spaces, word or whole value of ``paragraph``, with its width.

    A value too wide for a line of ``width`` points comes as its words.
    """
    for token in _TOKENS.findall(paragraph):
        wide = text_width(token, size, face)
        if wide > width and " " in token and not token.isspace():
            for word in _WORDS.findall(token):
                yield word, text_width(word, size, face)
        else:
            yield token, wide


def wrap_text(text, width, size, face="regular"):
    """Wrap text to ``width`` points without losing a single character.

    Newlines start new lines (blank lines stay blank); tabs expand. Words,
    and the values of ``_VALUES``, move whole to the next line; only a word
    wider than the column breaks between characters. Whitespace is kept (a
    run at a line end simply hangs invisibly), so each paragraph's lines
    rejoin to exactly its text.
    """
    lines = []
    for paragraph in text.expandtabs().split("\n"):
        line, used = "", 0.0
        for token, token_width in _tokens(paragraph, width, size, face):
            if used + token_width <= width or token.isspace():
                line, used = line + token, used + token_width
                continue
            if line and token_width <= width:
                lines.append(line)
                line, used = token, token_width
                continue
            # Too wide for any line: break it between characters.
            for character in token:
                advance = text_width(character, size, face)
                if line and used + advance > width:
                    lines.append(line)
                    line, used = "", 0.0
                line, used = line + character, used + advance
        lines.append(line)
    return lines


# Characters that only lay text out, as a page draws them (#4365): a tab, from a list
# pasted out of a spreadsheet, and Unicode's own line and paragraph separators.
_LAYOUT = {"\t": "    ", "\u2028": "\n", "\u2029": "\n"}


def safe(value):
    """Report text for a value: parish date format, unsupported glyphs escaped.

    A whole number (an age) is grouped as on the page. ``_LAYOUT``'s characters
    become spaces or a line break, not codes.
    """
    from .information_rendering import FixedText, visible_text

    if type(value) is int:
        return f"{value:,}"
    text = dates.display_text(value)
    # The product's own words must stay FixedText, which translate() would lose.
    if not isinstance(text, FixedText):
        text = text.translate(str.maketrans(_LAYOUT))
    return visible_text(text, supported=pdf_glyphs())


def detail(metadata, key, default=""):
    """One report detail from a document's ``metadata`` pairs, or ``default``."""
    return next((value for name, value in metadata if name == key), default)


def _stamp_key(metadata):
    """The detail the header's right-hand time line states: capture, else request."""
    return next(
        (name for name in ("Captured at", "Requested at") if detail(metadata, name)),
        None,
    )


@dataclass(frozen=True)
class PdfFrame:
    """The header and footer every page of one report shares.

    ``eyebrow`` is the small line above the title (the parish and campaign,
    wrapped when long), ``stamp`` the right-aligned capture line with the
    display time zone, ``subject`` an optional heading under the title
    naming whom a one-subject report is about (the timeline's Family, #1841),
    ``details`` the short summary lines under it (counts, filters),
    ``notice`` the privacy line and ``note`` an optional Testing-mode line.
    All are plain values; ``safe`` escapes them.
    """

    title: str
    eyebrow: str = ""
    stamp: str = ""
    details: tuple[str, ...] = ()
    notice: str = ""
    note: str = ""
    subject: str = ""

    @classmethod
    def for_document(cls, document, *, details=(), stamp_key=None, subject=""):
        """The frame for a report document with the usual metadata pairs."""
        metadata = document.metadata
        key = stamp_key or _stamp_key(metadata)
        zone = detail(metadata, "Display time zone")
        stamp = (
            f"{key.removesuffix(' at')} {dates.display_text(detail(metadata, key))}"
            + (f" ({zone})" if zone else "")
            if key
            else ""
        )
        campaign = detail(metadata, "Campaign")
        return cls(
            title=document.title,
            eyebrow=" · ".join(
                filter(None, (detail(metadata, "Parish"), campaign and str(campaign)))
            ),
            stamp=stamp,
            details=tuple(details),
            notice=detail(metadata, "Privacy"),
            note=detail(metadata, "Testing mode"),
            subject=subject,
        )

    def _title_face(self):
        """The serif title face when it can draw every character, else sans bold."""
        serif = charmap("serif")
        return "serif" if all(ord(c) in serif for c in safe(self.title)) else "bold"

    @cached_property
    def eyebrow_lines(self):
        """The wrapped parish and campaign line (uppercased before escaping)."""
        if not self.eyebrow:
            return []
        return wrap_text(safe(self.eyebrow.upper()), BODY_WIDTH, EYEBROW_SIZE, "bold")

    @property
    def _shift(self):
        """How far extra eyebrow lines push the title and details down."""
        return EYEBROW_PITCH * max(len(self.eyebrow_lines) - 1, 0)

    @cached_property
    def subject_lines(self):
        """The wrapped subject heading (all of it, never cut)."""
        if not self.subject:
            return []
        return wrap_text(safe(self.subject), BODY_WIDTH, SUBJECT_SIZE, "bold")

    @cached_property
    def header_lines(self):
        """The wrapped detail lines under the title (all of them, never cut)."""
        return [
            line
            for text in self.details
            for line in wrap_text(safe(text), BODY_WIDTH, DETAIL_SIZE)
        ]

    @cached_property
    def footer_lines(self):
        """The wrapped privacy and Testing-mode lines (privacy first)."""
        width = BODY_WIDTH - 90  # leave room for "Page N of M"
        return [
            *(
                ("notice", line)
                for line in (
                    wrap_text(safe(self.notice), width - 10, FOOTER_SIZE, "bold")
                    if self.notice
                    else ()
                )
            ),
            *(
                ("note", line)
                for line in (
                    wrap_text(safe(self.note), width, FOOTER_SIZE) if self.note else ()
                )
            ),
        ]

    @property
    def body_top(self):
        """Where the body starts: below the title, subject, details and rule."""
        return (
            74.0
            + self._shift
            + SUBJECT_PITCH * len(self.subject_lines)
            + SMALL_PITCH * len(self.header_lines)
            + 12.0
        )

    @property
    def body_bottom(self):
        """Where the body must end: above the footer rule and its lines."""
        return PAGE_HEIGHT - 26.0 - SMALL_PITCH * max(len(self.footer_lines), 1) - 8.0

    @property
    def body_height(self):
        """The usable body height of every page, in points."""
        return self.body_bottom - self.body_top

    def draw(self, canvas, number, count):
        """Draw the header band and the footer of one page."""
        for index, line in enumerate(self.eyebrow_lines):
            y = 34 + EYEBROW_PITCH * index
            canvas.text(MARGIN, y, line, EYEBROW_SIZE, "bold", MUTED)
        title_y = 58 + self._shift
        canvas.text(
            MARGIN,
            title_y,
            safe(self.title),
            TITLE_SIZE,
            self._title_face(),
            ACCENT_STRONG,
        )
        if self.stamp:
            canvas.text(
                PAGE_WIDTH - MARGIN,
                title_y,
                safe(self.stamp),
                DETAIL_SIZE,
                "regular",
                MUTED,
                ha="right",
            )
        y = 74.0 + self._shift
        # The subject's larger type sits a little lower than a detail line
        # would, clear of the title's descenders.
        for line in self.subject_lines:
            canvas.text(MARGIN, y + 2, line, SUBJECT_SIZE, "bold", INK)
            y += SUBJECT_PITCH
        for line in self.header_lines:
            canvas.text(MARGIN, y, line, DETAIL_SIZE, "regular", INK)
            y += SMALL_PITCH
        canvas.hline(MARGIN, PAGE_WIDTH - MARGIN, y - 4, ACCENT, 1.5)
        # Footer: a hairline, then the privacy and Testing-mode lines with the
        # page position on the right of the first line.
        top = self.body_bottom + 8.0
        canvas.hline(MARGIN, PAGE_WIDTH - MARGIN, top, BORDER, 0.75)
        y = top + 13.0
        canvas.text(
            PAGE_WIDTH - MARGIN,
            y,
            f"Page {number:,} of {count:,}",
            DETAIL_SIZE,
            "bold",
            MUTED,
            ha="right",
        )
        for kind, line in self.footer_lines:
            if kind == "notice":
                # A small gold marker plus the words: never color alone.
                canvas.rect(MARGIN, y - 6.5, 5, 5, GOLD)
                canvas.text(MARGIN + 10, y, line, FOOTER_SIZE, "bold", WARNING_INK)
            else:
                canvas.text(MARGIN, y, line, FOOTER_SIZE, "regular", MUTED)
            y += SMALL_PITCH

    def write(self, output, pages, page_count, draw_body, *, requested_at=None):
        """Draw each already paginated page inside this frame; return the count.

        ``pages`` may be a generator: only one page is held at a time, and
        each figure is released after it is saved. A PDF drawn on request
        ends in ``PdfTooLong`` when its time isn't enough (``pdf_deadline``).
        """
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.figure import Figure

        from .charts import rendering_style

        with (
            rendering_style(),
            PdfPages(
                output,
                metadata={
                    "Title": safe(self.title),
                    "CreationDate": requested_at,
                    "ModDate": requested_at,
                },
            ) as pdf,
        ):
            for number, page in enumerate(pdf_deadline.in_time(pages, page_count), 1):
                figure = Figure(
                    figsize=(PAGE_WIDTH / 72, PAGE_HEIGHT / 72), facecolor="white"
                )
                try:
                    canvas = Canvas(figure)
                    self.draw(canvas, number, page_count)
                    draw_body(canvas, page)
                    pdf.savefig(figure)
                finally:
                    figure.clear()
        return page_count


class Canvas:
    """Draw on a matplotlib figure in points from the page's top-left corner."""

    def __init__(self, figure):
        """Wrap one page figure, drawn in the current palette."""
        self.figure = figure
        self.palette = current_palette()

    def color(self, name):
        """A token's value in the page's palette; "white" and None as they are."""
        return self.palette.light.get(name, name)

    def text(self, x, y, text, size, face="regular", color=INK, *, ha="left"):
        """Draw one line of text with its baseline at ``y``."""
        if text and ha == "left":
            self.figure.add_artist(
                _text_line()(
                    (x / PAGE_WIDTH, 1 - y / PAGE_HEIGHT),
                    text,
                    _properties(face, size),
                    self.color(color),
                    transform=self.figure.transFigure,
                )
            )
        elif text:
            self.figure.text(
                x / PAGE_WIDTH,
                1 - y / PAGE_HEIGHT,
                text,
                fontproperties=_properties(face, size),
                color=self.color(color),
                ha=ha,
                va="baseline",
            )

    def rect(self, x, y, width, height, color, edge=None):
        """Fill a rectangle with its top-left corner at (x, y); ``edge`` outlines it."""
        from matplotlib.patches import Rectangle

        self.figure.add_artist(
            Rectangle(
                (x / PAGE_WIDTH, 1 - (y + height) / PAGE_HEIGHT),
                width / PAGE_WIDTH,
                height / PAGE_HEIGHT,
                transform=self.figure.transFigure,
                facecolor=self.color(color),
                edgecolor=self.color(edge) or "none",
                linewidth=0.75 if edge else 0,
            )
        )

    def marker(self, x, y, shape, color, size, *, fill=None):
        """Draw one matplotlib marker (``"o"``, ``"s"``, ``"^"`` ...) centred at (x, y).

        ``size`` is the marker's width in points; ``color`` is its edge and
        ``fill`` its face (``color`` when None, so the marker is solid).
        """
        from matplotlib.lines import Line2D

        self.figure.add_artist(
            Line2D(
                (x / PAGE_WIDTH,),
                (1 - y / PAGE_HEIGHT,),
                transform=self.figure.transFigure,
                marker=shape,
                markersize=size,
                markerfacecolor=self.color(fill or color),
                markeredgecolor=self.color(color),
                markeredgewidth=1.0,
                linestyle="none",
            )
        )

    def hline(self, x0, x1, y, color, width):
        """Draw a horizontal rule ``width`` points thick."""
        from matplotlib.lines import Line2D

        self.figure.add_artist(
            Line2D(
                (x0 / PAGE_WIDTH, x1 / PAGE_WIDTH),
                (1 - y / PAGE_HEIGHT,) * 2,
                transform=self.figure.transFigure,
                color=self.color(color),
                linewidth=width,
                solid_capstyle="butt",
            )
        )


@cache
def _text_line():
    """The artist class of one left-aligned line (matplotlib loads on first use)."""
    from matplotlib.artist import Artist

    class TextLine(Artist):
        """A line drawn where it stands.

        matplotlib's ``Text`` first shapes every line only to measure it, which a
        line that starts at its point doesn't need: a fifth of a PDF's time.
        """

        zorder = 3  # above the fills and rules, as matplotlib's Text

        def __init__(self, point, text, font, color, **options):
            """Keep what ``draw`` needs."""
            super().__init__()
            self.line = point, text, font, color
            self.set(**options)

        def draw(self, renderer):
            """Hand the line to the PDF."""
            point, text, font, color = self.line
            context = renderer.new_gc()
            context.set_foreground(color)
            x, y = self.get_transform().transform(point)
            renderer.draw_text(context, x, y, text, font, 0)
            context.restore()

    return TextLine


@cache
def _properties(face, size):
    """One shared FontProperties per face and size (matplotlib copies it)."""
    from matplotlib.font_manager import FontProperties

    return FontProperties(fname=font_path(face), size=size)


# --- Tables ---------------------------------------------------------------

CELL_PAD = 5.0
ROW_PAD = 3.5
# The thickness of the rule under a table page's last row.
CLOSING_RULE = 0.75
# A table cell that is only this character is drawn as a square to tick with a
# pencil, larger than the letter.
TICK_BOX = "☐"
TICK_SIZE = 10.0


@dataclass(frozen=True)
class Table:
    """Column headings and widths (points) for one table PDF.

    ``scale`` sets the table's type smaller than the body text (1, the
    default, is the body size): a wide table of short figures, such as the
    Campaign comparison's fifteen columns, reads better a little smaller
    than with its amounts broken across lines. Its line pitches scale with
    it. ``whole`` is False when the page is too narrow for every column to
    hold its longest word (``fitted``).
    """

    headings: tuple[str, ...]
    widths: tuple[float, ...]
    scale: float = 1.0
    whole: bool = True

    @classmethod
    def fitted(cls, headings, rows, weights=None, *, scale=1.0):
        """Share the body width by ``weights``, no column narrower than it needs.

        A column needs its longest word or value (``_TOKENS``), of its heading
        or of any row, so no amount, DUID or date breaks over two lines
        (#4042). Without ``weights`` the columns share in proportion to those
        needs. Where the page can't hold them all, a need above a third of the
        page is cut to that, so one endless word can't narrow every column;
        where that isn't enough, the widest columns give way to one common
        width. So only the longest words break.
        """
        needs = [
            max(
                _longest((heading,), LABEL_SIZE * scale, "bold"),
                # A value that comes back in many rows is measured once.
                _longest({row[index] for row in rows}, BODY_SIZE * scale),
            )
            + 2 * CELL_PAD
            + 0.5  # so that adding up the glyphs again can't overflow
            for index, heading in enumerate(headings)
        ]
        whole = sum(needs) <= BODY_WIDTH
        eased = needs if whole else [min(need, BODY_WIDTH / 3) for need in needs]
        if sum(eased) <= BODY_WIDTH:
            widths = _shared(eased, weights or eased)
        else:
            widths = _capped(needs)
        return cls(tuple(headings), tuple(widths), scale, whole)

    @property
    def size(self):
        """The body cells' type size."""
        return BODY_SIZE * self.scale

    @property
    def pitch(self):
        """The body cells' baseline-to-baseline distance."""
        return LINE_PITCH * self.scale

    def cells(self, values, size=None, face="regular"):
        """Each value wrapped to its column's text width."""
        return tuple(
            wrap_text(safe(value), width - 2 * CELL_PAD, size or self.size, face)
            for value, width in zip(values, self.widths, strict=True)
        )

    @property
    def heading_cells(self):
        """The wrapped, bold column headings."""
        return self.cells(self.headings, LABEL_SIZE * self.scale, "bold")

    @property
    def heading_height(self):
        """The repeated heading row's height."""
        return _row_height(self.heading_cells, SMALL_PITCH * self.scale)


def _longest(values, size, face="regular"):
    """The width of the longest word, or value kept whole, of ``values``."""
    tokens = {token for value in values for token in _TOKENS.findall(safe(value))}
    return max(
        (text_width(token, size, face) for token in tokens if not token.isspace()),
        default=0.0,
    )


def _shared(needs, weights):
    """The body width shared by ``weights``, each column at least its need.

    For needs that fit the page together.
    """
    fixed = {}
    while True:
        # The columns whose share is too small take their need, which leaves
        # the others less to share, so look again.
        left = BODY_WIDTH - sum(fixed.values())
        total = sum(w for index, w in enumerate(weights) if index not in fixed)
        widths = [
            fixed.get(index, left * weight / total if total else 0.0)
            for index, weight in enumerate(weights)
        ]
        short = {
            index: need
            for index, need in enumerate(needs)
            if index not in fixed and widths[index] < need - 1e-6
        }
        if not short:
            return widths
        fixed |= short


def _capped(needs):
    """The needs, the widest cut to one common width that makes them fit."""
    left = BODY_WIDTH
    for position, need in enumerate(sorted(needs)):
        cap = left / (len(needs) - position)
        if need >= cap:
            break
        left -= need
    return [min(need, cap) for need in needs]


def _row_height(cells, pitch=LINE_PITCH):
    """A row tall enough for its tallest cell, with padding above and below."""
    return max(len(cell) for cell in cells) * pitch + 2 * ROW_PAD


def table_pages(table, rows, frame):
    """Paginate rows (lists of values) under a repeated heading row.

    A row moves whole to the next page; a row taller than a whole page
    (a Family with very many phone numbers) splits between lines rather
    than drawing past the footer. Each page is a list of (index, cells).
    """
    # Half the closing rule's thickness hangs below the last row, so a page
    # filled exactly (a split row always is) must leave room for it.
    room = frame.body_height - table.heading_height - CLOSING_RULE / 2
    most = max(int((room - 2 * ROW_PAD) // table.pitch), 1)
    page, used = [], 0.0
    for index, values in enumerate(rows):
        cells = table.cells(values)
        tall = max(len(cell) for cell in cells)
        for start in range(0, max(tall, 1), most):
            piece = tuple(cell[start : start + most] or [""] for cell in cells)
            height = _row_height(piece, table.pitch)
            if page and used + height > room:
                yield page
                page, used = [], 0.0
            page.append((index, piece))
            used += height
    yield page


def draw_table(table, frame):
    """A ``draw_body`` callable that draws one page of ``table_pages``."""

    def draw(canvas, page):
        """Heading row, then zebra-striped rows of wrapped cells."""
        y = frame.body_top
        _draw_row(canvas, table, y, table.heading_cells, ACCENT_SOFT, heading=True)
        y += table.heading_height
        canvas.hline(MARGIN, PAGE_WIDTH - MARGIN, y, ACCENT, 1.0)
        for index, cells in page:
            fill = PAPER_SOFT if index % 2 else None
            y += _draw_row(canvas, table, y, cells, fill)
        if page:
            canvas.hline(MARGIN, PAGE_WIDTH - MARGIN, y, BORDER, CLOSING_RULE)
        else:
            canvas.text(
                MARGIN + CELL_PAD, y + 16, "No rows match.", BODY_SIZE, "regular", MUTED
            )

    return draw


def _draw_row(canvas, table, y, cells, fill, *, heading=False):
    """Draw one row at ``y`` and return its height."""
    pitch = (SMALL_PITCH if heading else LINE_PITCH) * table.scale
    height = _row_height(cells, pitch)
    if fill:
        canvas.rect(MARGIN, y, BODY_WIDTH, height, fill)
    x = MARGIN
    for cell, width in zip(cells, table.widths, strict=True):
        for number, line in enumerate(cell):
            if line == TICK_BOX:
                top = y + ROW_PAD + (pitch - TICK_SIZE) / 2
                canvas.rect(x + CELL_PAD, top, TICK_SIZE, TICK_SIZE, "white", INK)
                continue
            canvas.text(
                x + CELL_PAD,
                y + ROW_PAD + pitch * (number + 1) - 3,
                line,
                (LABEL_SIZE if heading else BODY_SIZE) * table.scale,
                "bold" if heading else "regular",
                ACCENT_STRONG if heading else INK,
            )
        x += width
    return height


# --- Record cards ---------------------------------------------------------
#
# Field/value reports (additional information, financial, Ministry, Family
# test names) print one card per record. A card shows the same
# columns as the CSV and XLSX (#966; none of them carries internal
# references): it titles itself with the record's name, DUID and status,
# leaves out blank fields, and nests workflow history under its item
# (``row_records``). A report whose reader wants another title or order than
# its columns' says so in a ``CardLayout``. The report-information card leads
# with count tiles and states only what the page header and footer do not
# (``report_record``). Every value a card does show is drawn in full.

# Report details the report-information card has left out since #929: the
# time zones (the page stamp names the display zone). These are report
# details, never table columns, so a card still shows every column. (The
# digest-resolution note left with the digests, #2102.)
HIDDEN_FIELDS = frozenset({"Display time zone", "Campaign date-filter time zone"})
# Report details the page frame already shows on every page (the parish and
# campaign line, the title, the filters in words and the commitment period under
# it, the privacy and Testing-mode footer lines).
FRAME_FIELDS = frozenset(
    {
        "Report",
        "Parish",
        "Campaign",
        "Commitment period",
        "Filters",
        "Privacy",
        "Testing mode",
    }
)
# A card's title is its name field, then that record's DUID, then its status.
NAME_FIELDS = ("Family", "Member", "Ministry")
TAG_FIELDS = ("Disposition", "State", "Status", "Family status", "Activity")
# A nested workflow revision is titled by when and by whom it changed; the
# item fields its spreadsheet row repeats (to identify the item without an
# internal reference) are already on the card above it.
CHANGE_FIELDS = ("Changed at", "Changed by")
REPEATED_FIELDS = frozenset(
    {
        "Phones",
        "Emails",
        "Submitted",
        "Replaced by request submitted",
        "Submitted text",
        "Stage",
    }
)
FORMAT_LABEL = "Text representation"

LABEL_WIDTH = 125.0
CARD_INSET = 12.0
INDENT = 16.0
VALUE_X = MARGIN + CARD_INSET + LABEL_WIDTH
VALUE_WIDTH = PAGE_WIDTH - MARGIN - CARD_INSET - VALUE_X
# The right half of a line holding two short fields.
RIGHT_LABEL_X = PAGE_WIDTH / 2 + CARD_INSET / 2
RIGHT_VALUE_X = RIGHT_LABEL_X + LABEL_WIDTH
HALF_VALUE_WIDTH = min(
    RIGHT_LABEL_X - CARD_INSET - VALUE_X,
    PAGE_WIDTH - MARGIN - CARD_INSET - RIGHT_VALUE_X,
)
CARD_TITLE_SIZE = 10.0
TITLE_PITCH = 14.0
TITLE_PAD = 5.0
BODY_PAD = 5.0
FIELD_GAP = 3.0
CARD_SPACING = 10.0
SUB_LEAD = 7.0
STAT_COLUMNS = 4
STAT_GAP = 8.0
STATS_HEIGHT = 46.0
STAT_SIZE = 15.0
CONTINUED_TITLE = " (continued)"


@dataclass(frozen=True)
class Record:
    """One printed card.

    ``title`` and ``tag`` (a status chip) head the card; ``stats`` are count
    tiles; ``fields`` are (label, value) pairs; ``children`` are nested
    (title, fields) blocks such as workflow revisions. ``style`` is
    ``"info"`` for a report-information or Ministry-details card. ``starts``
    are the labels of fields that never share the line of the field before,
    and ``below`` a (label, heading) that puts the heading above that field.
    """

    title: str = ""
    tag: str = ""
    fields: tuple = ()
    children: tuple = ()
    stats: tuple = ()
    style: str = "card"
    starts: frozenset = frozenset()
    below: tuple = ()


@dataclass(frozen=True)
class CardLayout:
    """How one report's cards differ from ``row_records``' own choices.

    ``title`` is the name field the card is titled by and ``tag`` the field
    in its chip. ``lines`` are the other fields in reading order, in groups
    that each start a line; without them the fields keep the columns' order.
    ``below`` is a (field, heading): the heading stands above that field on
    every card, so what follows isn't taken for what comes first (#4042).
    """

    title: str = ""
    tag: str = ""
    lines: tuple[tuple[str, ...], ...] = ()
    below: tuple[str, ...] = ()


PLAIN_CARD = CardLayout()


class RecordLine(NamedTuple):
    """One drawn line of a card body.

    ``kind`` is ``"field"`` (label and value text), ``"sub"`` (a nested
    block's heading) or ``"stats"`` (a row of count tiles in ``text``).
    ``label`` is blank on a field's continuation lines. ``lead`` is space
    above the text and ``height`` the whole line, so pagination and drawing
    agree exactly. ``right`` is a second (label, text) field set beside this
    one in the card's right half.
    """

    kind: str
    label: str
    text: object
    depth: int = 0
    lead: float = 0.0
    height: float = LINE_PITCH
    right: tuple | None = None


class Piece(NamedTuple):
    """The part of one card drawn on one page."""

    record: Record
    titles: tuple[str, ...]
    lines: tuple[RecordLine, ...]
    chip: str


def _blank(value):
    """A field with nothing in it (absent money is blank; zero is not)."""
    return value is None or value == ""


@cache
def _plain_characters():
    """Characters a PDF draws as themselves: no escape, no doubled backslash.

    The mirror of ``safe``: format and control characters are escaped even
    when the font maps them, except those that only lay text out.
    """
    from unicodedata import category

    return frozenset(
        character
        for character in map(chr, pdf_glyphs())
        if character != "\\" and category(character) not in {"Cc", "Cf"}
    ) | {"\n", *_LAYOUT}


def needs_escape(values):
    """Whether any value would print with an escape or a doubled backslash."""
    from .information_rendering import plain

    plain_characters = _plain_characters()
    return any(
        not plain_characters.issuperset(text)
        for text in (dates.display_text(plain(value)) for value in values)
        if isinstance(text, str)
    )


def escape_note(*rows):
    """The line under a title that explains the codes, if a value has one.

    For a report without a report-information card (``report_record``): the
    ``PdfFrame.details`` to add, none when every value of ``rows`` prints as
    it is.
    """
    from .information_rendering import FORMAT_NOTE, FixedText

    if not needs_escape(chain.from_iterable(rows)):
        return ()
    return (FixedText(f"{FORMAT_LABEL}: {FORMAT_NOTE}"),)


def humanize_filters(value):
    """A captured filters/sort JSON object in plain words.

    Search and sort are always stated; any other filter only when it narrows
    the report (not blank and not "any"). Nested objects are flattened, and
    text that is not a JSON object is returned unchanged.
    """
    import json

    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return value
    if not isinstance(parsed, dict):
        return value

    def items(mapping):
        """Each (key, value) pair, nested objects' pairs in place."""
        for key, item in mapping.items():
            if isinstance(item, dict):
                yield from items(item)
            else:
                yield key, item

    def words(item):
        """One filter value as words."""
        if isinstance(item, list):
            return ", ".join(map(str, item)) or "none"
        if isinstance(item, bool):
            return "yes" if item else "no"
        return str(item).replace("_", " ") if item not in (None, "") else "none"

    parts = [
        f"{key.replace('_', ' ').capitalize()}: {words(item)}"
        for key, item in items(parsed)
        if key in {"search", "sort"} or item not in (None, "", "any", [])
    ]
    return " · ".join(parts) or "None"


def _count(value):
    """Whether a report detail is a count or an amount, shown as a tile.

    Counts are written with thousands separators, so a bare year such as
    "2027" is not one.
    """
    from .money import MoneyAmount

    return isinstance(value, MoneyAmount) or (
        isinstance(value, str) and re.fullmatch(r"\d{1,3}(,\d{3})*", value) is not None
    )


def report_record(metadata, *, values=(), stamp_key=None, format_note=True):
    """The report-information card: count tiles, then the remaining details.

    Leaves out what the page frame already shows (parish, campaign, title,
    capture time, privacy and Testing-mode lines) and the internal fields.
    The text-representation note appears only when ``values`` (every cell
    of the report) or the details need an escape, and ``format_note``
    allows it (a Ministry leader's Ministry requests file does not, #2406).
    """
    stamp = stamp_key or _stamp_key(metadata)
    skip = HIDDEN_FIELDS | FRAME_FIELDS | {stamp}
    shown = [(label, value) for label, value in metadata if label not in skip]
    fields = [
        (label, humanize_filters(value) if label == "Filters and sort" else value)
        for label, value in shown
        if not _count(value)
    ]
    if format_note and needs_escape(chain((value for _, value in metadata), values)):
        from .information_rendering import FORMAT_NOTE

        fields.append((FORMAT_LABEL, FORMAT_NOTE))
    return Record(
        title="About this report",
        stats=tuple((label, value) for label, value in shown if _count(value)),
        fields=tuple(fields),
        style="info",
    )


def _identity(values, layout=PLAIN_CARD):
    """The fields that title a record: its name, its DUID and its status.

    Each is a field name, or None when the record has no such field. The name
    is the layout's, else the first of ``NAME_FIELDS``; one that is blank with
    its DUID gives way to the next, so a card is never without a title.
    """
    names = [name for name in (layout.title, *NAME_FIELDS) if name in values]
    name_field = next(
        (name for name in names if values[name] or values.get(f"{name} DUID")),
        names[0] if names else None,
    )
    duid_field = next(
        (
            field
            for field in (f"{name_field} DUID", "Family DUID", "Member DUID")
            if field in values
        ),
        None,
    )
    tag_field = next(
        (field for field in (layout.tag, *TAG_FIELDS) if field in values), None
    )
    return name_field, duid_field, tag_field


def detail_record(pairs, *, style="card", layout=PLAIN_CARD):
    """One card from (label, value) pairs, titled by its name, DUID and status."""
    values = dict(pairs)
    name_field, duid_field, tag_field = _identity(values, layout)
    name = str(values.get(name_field) or "") if name_field else ""
    duid = str(values.get(duid_field) or "") if duid_field else ""
    # A DUID cell can hold words instead ("New Member" for a Member added
    # on the form), which read on their own without the "DUID" label.
    tag = f"DUID {duid}" if duid.isdigit() else duid
    title = f"{name} ({tag})" if name and tag else name or tag
    used = {name_field, duid_field, tag_field}
    starts = set()
    if layout.lines:
        order = tuple(chain.from_iterable(layout.lines))
        # A column the layout doesn't name still prints, last.
        pairs = [(label, values[label]) for label in dict.fromkeys((*order, *values))]
        for line in layout.lines:
            # A blank field isn't drawn, so the first one drawn starts the line.
            starts.update([name for name in line if not _blank(values[name])][:1])
    return Record(
        title=title,
        tag=str(values.get(tag_field) or "") if tag_field else "",
        fields=tuple((label, value) for label, value in pairs if label not in used),
        style=style,
        starts=frozenset(starts),
        below=layout.below,
    )


def _revision(pairs, used):
    """A workflow revision nested under its item: (heading, fields)."""
    values = dict(pairs)
    changed = " by ".join(
        part
        for part in (
            dates.display_text(values.get("Changed at", "")),
            values.get("Changed by", ""),
        )
        if part
    )
    heading = f"Earlier workflow{f' · changed {changed}' if changed else ''}"
    skip = used | REPEATED_FIELDS | set(CHANGE_FIELDS)
    return heading, tuple(pair for pair in pairs if pair[0] not in skip)


def row_records(headings, rows, layout=PLAIN_CARD):
    """One card per record row, built lazily (one record held at a time).

    A row with a ``Changed at`` time (an earlier workflow; an item row
    leaves it blank) nests under the card before it, its item. A row
    continuing the previous record (the same name and DUID with a
    "(continued)" value, as financial share wording does) adds its fields
    to that card. ``layout`` says how this report's cards differ.
    """
    from .financial_documents import CONTINUED

    current = None
    for row in rows:
        pairs = tuple(zip(headings, row, strict=True))
        values = dict(pairs)
        record = detail_record(pairs, layout=layout)
        if current is not None and values.get("Changed at"):
            used = set(_identity(values, layout))
            current = replace(
                current, children=(*current.children, _revision(pairs, used))
            )
            continue
        if (
            current is not None
            and record.title == current.title
            and not record.tag
            # Such a layout's rows are whole records: words a Family typed
            # may begin so too.
            and not layout.lines
            and any(
                isinstance(value, str) and value.startswith(CONTINUED) for value in row
            )
        ):
            current = replace(current, fields=(*current.fields, *record.fields))
            continue
        if current is not None:
            yield current
        current = record
    if current is not None:
        yield current


def _field_lines(fields, depth, starts=frozenset()):
    """Wrap each field's label and value into card lines, losslessly.

    A blank field is left out. Two neighboring fields that each fit on one
    line share a line, side by side, so short values (dates, Yes/No,
    amounts) do not leave most of the card empty; a longer field takes the
    full width, and one of ``starts`` always begins a line.
    """
    from .information_rendering import plain

    label_width = LABEL_WIDTH - 8 - depth * INDENT
    cells = []
    for label, value in fields:
        if _blank(value):
            continue
        labels = wrap_text(safe(label), label_width, LABEL_SIZE, "bold")
        text = safe(plain(value))
        # One line in half the width: a single label line and a value with
        # no line break (checked first: a newline has no glyph to measure).
        half = (
            len(labels) == 1
            and "\n" not in text
            and text_width(text, BODY_SIZE) <= HALF_VALUE_WIDTH
        )
        cells.append((labels, text, half, half and label not in starts))
    index = 0
    while index < len(cells):
        labels, text, half, _ = cells[index]
        if half and index + 1 < len(cells) and cells[index + 1][3]:
            right_labels, right_text, *_ = cells[index + 1]
            yield RecordLine(
                "field",
                labels[0],
                text,
                depth,
                0.0,
                LINE_PITCH + FIELD_GAP,
                (right_labels[0], right_text),
            )
            index += 2
            continue
        index += 1
        values = wrap_text(text, VALUE_WIDTH, BODY_SIZE)
        total = max(len(labels), len(values))
        for number, (name, line) in enumerate(
            zip_longest(labels, values, fillvalue="")
        ):
            gap = FIELD_GAP if number == total - 1 else 0.0
            yield RecordLine("field", name, line, depth, 0.0, LINE_PITCH + gap)


def record_body(record):
    """Every body line of one card, in drawing order."""
    lines = [
        RecordLine(
            "stats",
            "",
            record.stats[start : start + STAT_COLUMNS],
            0,
            0.0,
            STATS_HEIGHT,
        )
        for start in range(0, len(record.stats), STAT_COLUMNS)
    ]
    fields = record.fields
    if record.below:
        label, heading = record.below
        cut = [name for name, _ in fields].index(label)
        lines.extend(_field_lines(fields[:cut], 0, record.starts))
        lead = SUB_LEAD if lines else 0.0
        lines.append(RecordLine("sub", "", heading, 1, lead, lead + LINE_PITCH))
        fields = fields[cut:]
    lines.extend(_field_lines(fields, 0, record.starts))
    width = BODY_WIDTH - 2 * CARD_INSET - INDENT
    for heading, fields in record.children:
        for number, text in enumerate(
            wrap_text(safe(heading), width, LABEL_SIZE, "bold")
        ):
            lead = SUB_LEAD if not number else 0.0
            lines.append(RecordLine("sub", "", text, 1, lead, lead + LINE_PITCH))
        lines.extend(_field_lines(fields, 1))
    return tuple(lines)


def _chip(record):
    """The status chip text, or "" when the record has none or it is too wide.

    A tag wider than a third of the card joins the title instead.
    """
    # One line, and a line break has no width to measure (#4365).
    tag = safe(record.tag).replace("\n", " ")
    if tag and text_width(tag, LABEL_SIZE, "bold") + 12 <= BODY_WIDTH / 3:
        return tag
    return ""


def _titles(record, chip, continued, most):
    """The wrapped title lines of one card piece, at most ``most`` of them.

    A title too long for ``most`` lines (a Family name thousands of
    characters long) is cut with an ellipsis so the title band, plus at
    least one body line, always fits a page. A "(continued)" piece carries
    only the title's first line, marked as continued.
    """
    title = record.title
    if record.tag and not chip:
        title = f"{title} · {record.tag}"
    width = BODY_WIDTH - 2 * CARD_INSET
    if chip:
        width -= text_width(chip, LABEL_SIZE, "bold") + 20
    lines = wrap_text(safe(title), width, CARD_TITLE_SIZE, "bold")
    if continued:
        most = 1
    cut = len(lines) > most
    tail = ("…" if cut else "") + (CONTINUED_TITLE if continued else "")
    if not tail:
        return tuple(lines)
    lines = lines[:most]
    # Drop characters from the last kept line until the marks fit after it.
    last = lines[-1].rstrip()
    while last and text_width(last + tail, CARD_TITLE_SIZE, "bold") > width:
        last = last[:-1].rstrip()
    lines[-1] = last + tail
    return tuple(lines)


def _title_room(lines, room):
    """How many title lines fit a page body of ``room`` points with a body line.

    The band's padding, the body's padding and the record's tallest body
    line are reserved first; at least one title line is always allowed.
    """
    reserve = 2 * TITLE_PAD
    if lines:
        reserve += 2 * BODY_PAD + max(line.height for line in lines)
    return max(int((room - reserve) // TITLE_PITCH), 1)


def _title_height(titles):
    """The title band's height."""
    return len(titles) * TITLE_PITCH + 2 * TITLE_PAD if titles else 0.0


def piece_height(piece):
    """One card piece's whole height: title band, padding and lines."""
    body = sum(line.height for line in piece.lines)
    # A card with no fields (a test-names Family) is just its title band.
    return _title_height(piece.titles) + (body + 2 * BODY_PAD if piece.lines else 0)


def record_pages(records, frame):
    """Place cards on pages; each page is a list of ``Piece``.

    A card that fits the space left moves whole; one that does not starts a
    new page. Only a card taller than a whole page splits, between lines,
    and each later piece repeats its title's first line marked
    "(continued)". A title too tall for a page is cut (see ``_titles``). A
    nested heading is never left alone at the bottom of a piece.
    """
    room = frame.body_height
    page, used, yielded = [], 0.0, False
    for record in records:
        lines = record_body(record)
        chip = _chip(record)
        most = _title_room(lines, room)
        continued = False
        while True:
            titles = _titles(record, chip, continued, most)
            overhead = _title_height(titles) + (2 * BODY_PAD if lines else 0.0)
            spacing = CARD_SPACING if page else 0.0
            space = room - used - spacing - overhead
            whole = sum(line.height for line in lines)
            if (
                whole > space
                and page
                and (whole + overhead <= room or space < 3 * LINE_PITCH)
            ):
                yield page
                page, used, yielded = [], 0.0, True
                continue
            count, total = 0, 0.0
            for line in lines:
                if total + line.height > space and count:
                    break
                count, total = count + 1, total + line.height
            if count < len(lines) and count > 1 and lines[count - 1].kind == "sub":
                count -= 1
            piece = Piece(record, titles, lines[:count], chip)
            page.append(piece)
            used += spacing + piece_height(piece)
            lines, continued = lines[count:], True
            if not lines:
                break
            yield page
            page, used, yielded = [], 0.0, True
    if page or not yielded:
        yield page


def draw_record_page(canvas, page, frame):
    """Draw one page of card pieces, top to bottom."""
    y = frame.body_top
    if not page:
        canvas.text(MARGIN, y + 16, "No rows match.", BODY_SIZE, "regular", MUTED)
    for index, piece in enumerate(page):
        if index:
            y += CARD_SPACING
        y += _draw_piece(canvas, piece, y)


def _draw_piece(canvas, piece, top):
    """Draw one card piece at ``top`` and return its height."""
    info = piece.record.style == "info"
    height = piece_height(piece)
    band = _title_height(piece.titles)
    left, right = MARGIN, PAGE_WIDTH - MARGIN
    canvas.rect(left, top, BODY_WIDTH, height, ACCENT_SOFT if info else "white", BORDER)
    if band:
        canvas.rect(left, top, BODY_WIDTH, band, ACCENT if info else ACCENT_SOFT)
    canvas.rect(left, top, 3, height, ACCENT_STRONG if info else ACCENT)
    for number, title in enumerate(piece.titles):
        canvas.text(
            left + CARD_INSET,
            top + TITLE_PAD + TITLE_PITCH * (number + 1) - 3.5,
            title,
            CARD_TITLE_SIZE,
            "bold",
            "white" if info else ACCENT_STRONG,
        )
    if piece.chip:
        width = text_width(piece.chip, LABEL_SIZE, "bold") + 12
        x = right - CARD_INSET - width
        canvas.rect(x, top + TITLE_PAD + 1, width, TITLE_PITCH - 2, "white", ACCENT)
        canvas.text(
            x + 6,
            top + TITLE_PAD + TITLE_PITCH - 4.5,
            piece.chip,
            LABEL_SIZE,
            "bold",
            ACCENT_STRONG,
        )
    y = top + band + BODY_PAD
    for line in piece.lines:
        _draw_line(canvas, line, y)
        y += line.height
    return height


def _draw_line(canvas, line, top):
    """Draw one card body line whose box starts at ``top``."""
    baseline = top + line.lead + LINE_PITCH - 3
    x = MARGIN + CARD_INSET + line.depth * INDENT
    if line.kind == "stats":
        _draw_stats(canvas, line.text, top)
    elif line.kind == "sub":
        canvas.rect(MARGIN + CARD_INSET, baseline - 7, 4, 4, ACCENT)
        canvas.text(x, baseline, line.text, LABEL_SIZE, "bold", ACCENT_STRONG)
    else:
        if line.right:
            label, text = line.right
            _draw_field(canvas, label, text, RIGHT_LABEL_X, RIGHT_VALUE_X, baseline)
        _draw_field(canvas, line.label, line.text, x, VALUE_X, baseline)


def _draw_field(canvas, label, text, label_x, value_x, baseline):
    """One label and its value."""
    canvas.text(label_x, baseline, label, LABEL_SIZE, "bold", MUTED)
    canvas.text(value_x, baseline, text, BODY_SIZE, "regular", INK)


def fit_size(text, size, width, face):
    """The type size (at most ``size``) at which one line of text fits ``width``."""
    measured = text_width(text, size, face)
    return size if measured <= width else size * width / measured


def _draw_stats(canvas, stats, top):
    """A row of count tiles: a large figure over its small label."""
    width = (BODY_WIDTH - 2 * CARD_INSET - (STAT_COLUMNS - 1) * STAT_GAP) / STAT_COLUMNS
    from .information_rendering import plain

    for column, (label, value) in enumerate(stats):
        x = MARGIN + CARD_INSET + column * (width + STAT_GAP)
        canvas.rect(x, top + 4, width, STATS_HEIGHT - 8, "white", BORDER)
        figure, name = safe(plain(value)), safe(label)
        canvas.text(
            x + 8,
            top + 24,
            figure,
            fit_size(figure, STAT_SIZE, width - 16, "bold"),
            "bold",
            ACCENT_STRONG,
        )
        canvas.text(
            x + 8,
            top + 35,
            name,
            fit_size(name, LABEL_SIZE, width - 16, "regular"),
            "regular",
            MUTED,
        )


def write_records(output, frame, records, *, requested_at=None):
    """Count, then draw, the pages of ``records()`` inside ``frame``.

    ``records`` is called once per pass and may return a generator, so only
    one card and one page are held at a time.
    """
    count = sum(1 for _ in record_pages(records(), frame))
    return frame.write(
        output,
        record_pages(records(), frame),
        count,
        lambda canvas, page: draw_record_page(canvas, page, frame),
        requested_at=requested_at,
    )


# --- Address cards --------------------------------------------------------

CARD_COLUMNS = 3
CARD_PAD = 10.0
CARD_GAP = 12.0
CARD_WIDTH = (BODY_WIDTH - CARD_GAP * (CARD_COLUMNS - 1)) / CARD_COLUMNS


class CardLine(NamedTuple):
    """One line of an address card and how it is set."""

    text: str
    face: str = "regular"
    color: str = INK
    size: float = BODY_SIZE


def card_lines(lines):
    """Wrap (text, emphasis) pairs to the card width; emphasis sets the type.

    ``"title"`` is the bold first line, ``"muted"`` a small trailing line,
    anything else ordinary text.
    """
    looks = {
        "title": ("bold", INK, BODY_SIZE),
        "muted": ("regular", MUTED, LABEL_SIZE),
        "warning": ("bold", WARNING_INK, BODY_SIZE),
    }
    result = []
    for text, emphasis in lines:
        face, color, size = looks.get(emphasis, ("regular", INK, BODY_SIZE))
        result.extend(
            CardLine(line, face, color, size)
            for line in wrap_text(safe(text), CARD_WIDTH - 2 * CARD_PAD, size, face)
        )
    return tuple(result)


def card_pages(cards, frame):
    """Place cards three across; a row is as tall as its tallest card.

    A card taller than a page splits so nothing draws past the footer.
    Each page is a list of rows, each a tuple of up to three cards.
    """
    most = max(int((frame.body_height - 2 * CARD_PAD) // LINE_PITCH), 1)
    pieces = [
        card[start : start + most]
        for card in cards
        for start in range(0, max(len(card), 1), most)
    ]
    page, used = [], 0.0
    for start in range(0, len(pieces), CARD_COLUMNS):
        row = tuple(pieces[start : start + CARD_COLUMNS])
        height = _card_height(row)
        if page and used + height > frame.body_height:
            yield page
            page, used = [], 0.0
        page.append(row)
        used += height + CARD_GAP
    yield page


def _card_height(row):
    """A card row's height: its tallest card plus padding."""
    return max(len(card) for card in row) * LINE_PITCH + 2 * CARD_PAD


def draw_cards(canvas, page, frame):
    """Draw one page of address-card rows."""
    y = frame.body_top
    if not page:
        canvas.text(MARGIN, y + 16, "No Families match.", BODY_SIZE, "regular", MUTED)
    for row in page:
        height = _card_height(row)
        for column, card in enumerate(row):
            x = MARGIN + column * (CARD_WIDTH + CARD_GAP)
            canvas.rect(x, y, CARD_WIDTH, height, PAPER_SOFT)
            canvas.rect(x, y, 3, height, ACCENT)
            for number, line in enumerate(card):
                canvas.text(
                    x + CARD_PAD,
                    y + CARD_PAD + LINE_PITCH * (number + 1) - 3,
                    line.text,
                    line.size,
                    line.face,
                    line.color,
                )
        y += height + CARD_GAP
