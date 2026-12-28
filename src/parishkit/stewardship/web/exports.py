"""Safe export cells and filenames; authorization belongs to the report owner."""

import csv
import io
import re
import unicodedata
from contextlib import contextmanager
from urllib.parse import quote

from . import dates
from .refusals import only_reads

# The format every export form preselects, and every page download takes
# when none is given (#1190): the Administrator's one rule is XLSX. CSV
# stays offered wherever it was.
DEFAULT_EXPORT_FORMAT = "xlsx"

# Every synchronous page download: a view that writes a CSV, XLSX or PDF
# straight from its page instead of through the export worker. The name is
# the download's case in the one-column-set guard (#966,
# tests/stewardship/test_export_columns.py), which fails until every
# registered name is checked there or listed as a documented exception.
PAGE_DOWNLOADS = {}


def page_download(name):
    """Register a page-download view under ``name`` and mark it.

    The ``page_download`` attribute lets the guard find the view among the
    URL patterns, so a route to an unregistered download view is caught too.
    A page download only reads, so it is marked so (``refusals.only_reads``);
    an export that queues work is not one.
    """

    def register(view):
        """Record ``view`` once under ``name``."""
        if PAGE_DOWNLOADS.setdefault(name, view) is not view:
            raise ValueError(f"Page download {name!r} is already registered.")
        view.page_download = name
        return only_reads()(view)

    return register


def csv_cell(value):
    """Neutralize spreadsheet formulas, including control/whitespace prefixes.

    Dates and display-zone timestamps become ISO 8601 text (see dates.csv_text).
    """
    value = dates.csv_text(value)
    text = "" if value is None else str(value)
    start = 0
    while start < len(text) and (
        text[start].isspace() or unicodedata.category(text[start])[0] in {"C", "Z"}
    ):
        start += 1
    if text[start:].startswith(("=", "+", "-", "@")) or text.startswith(
        ("\t", "\r", "\n")
    ):
        return "'" + text
    return text


@contextmanager
def csv_writer(output):
    """A ``csv.writer`` over the binary stream ``output``: every CSV's one way out.

    The file opens with UTF-8's byte-order mark, once: without it Excel on
    Windows reads a double-clicked CSV in the PC's old code page and garbles
    accented names (#4067). A program that reads a file decodes it as
    ``utf-8-sig``. Newlines are CRLF on every host. ``output`` stays open and
    is the caller's; each row is written through, so a long file is never held
    here.
    """
    wrapper = io.TextIOWrapper(
        output, encoding="utf-8-sig", newline="", write_through=True
    )
    try:
        yield csv.writer(wrapper, lineterminator="\r\n")
        wrapper.flush()
    finally:
        wrapper.detach()


def download_headers(filename, *, content_type):
    """Never reflect path separators/control characters into response headers."""
    if (
        type(filename) is not str
        or not filename
        or len(filename) > 180
        or re.search(r"[\x00-\x1f\x7f/\\]", filename)
        or any(unicodedata.category(char).startswith("C") for char in filename)
        or filename in {".", ".."}
    ):
        raise ValueError("Invalid download filename.")
    if content_type not in {
        "text/csv",
        "application/pdf",
        "image/png",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/json",
        "application/x-ndjson",
        "text/plain",
    }:
        raise ValueError("Unsupported download content type.")
    fallback = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    return {
        "Content-Type": content_type,
        "Content-Disposition": (
            f'attachment; filename="{fallback}"; '
            f"filename*=UTF-8''{quote(filename, safe='')}"
        ),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
