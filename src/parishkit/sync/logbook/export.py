"""Exports of the Logs and Audit pages' filtered records, as CSV or JSON Lines.

``lines(kind, fmt, chunks)`` turns ``query.export``'s chunks into text, one
string per chunk, for a ``StreamingHttpResponse``: nothing is built in
memory beyond one chunk. CSV has a header row, and every cell that a
spreadsheet would run as a formula gets a leading ``'`` (``protect``).

Logging spec, Search and export.
"""

import csv
import io
import json
from collections.abc import Iterable, Iterator

from .query import AUDIT, as_dict

FORMATS = {
    "csv": "text/csv; charset=utf-8",
    "jsonl": "application/x-ndjson; charset=utf-8",
}
COLUMNS = {
    "logs": (
        "id",
        "at",
        "level",
        "logger",
        "module",
        "job",
        "run",
        "step",
        "source",
        "message",
        "fields",
    ),
    AUDIT: ("id", "at", "actor", "action", "target", "outcome", "module", "details"),
}
# What a spreadsheet may read as the start of a formula (OWASP's CSV
# injection list): a tab or carriage return can hide one after it.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def protect(cell) -> str:
    """``cell`` as CSV text, with a leading ``'`` if it could start a formula.

    Dicts and lists (a log record's fields, an audit record's details) are
    written as JSON first.
    """
    if isinstance(cell, dict | list):
        cell = json.dumps(cell, ensure_ascii=False)
    text = str(cell)
    return "'" + text if text.startswith(FORMULA_STARTS) else text


def filename(kind: str, fmt: str, day) -> str:
    """The download's name, such as ``sync-logs-2026-11-30.csv``."""
    return f"sync-{kind}-{day.isoformat()}.{fmt}"


def lines(kind: str, fmt: str, chunks: Iterable[list]) -> Iterator[str]:
    """Yield the export's text, one string per chunk (CSV: header first)."""
    columns = COLUMNS[kind]
    if fmt == "csv":
        yield _csv([columns])
    for chunk in chunks:
        records = [as_dict(kind, record) for record in chunk]
        if fmt == "csv":
            yield encodable(_csv([protect(r[c]) for c in columns] for r in records))
        else:
            yield encodable(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
            )


def encodable(text: str) -> str:
    """``text`` with any lone surrogate written as its ``\\udXXX`` escape.

    A stored record can hold one (JSON escapes it as ``\\ud800``, and
    loading it gives the lone character back). UTF-8 cannot encode it, so
    the streamed answer would fail after its 200 status and the download
    would stop short; the escape keeps every other character as it is.
    """
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _csv(rows) -> str:
    """``rows`` as CSV text (RFC 4180 line endings, as spreadsheets expect)."""
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue()
