#!/usr/bin/env python3
"""Fail once a grype ignore entry's "review by" date has passed (#2692).

Stewardship's grype configurations (.grype.yaml and the per-image
deploy/stewardship/grype-*.yaml files) record, in each group's comment and
in each entry's reason, the date by which someone must re-check the ignored
findings. The Security scan workflow runs this check so that an exception
cannot quietly outlive its review: once a date is in the past (UTC), the
check prints the file, line, group and owner issue and exits non-zero.

A date is valid through its own day (UTC): the check passes on the date
itself and fails from the next day, so with the scan's Monday schedule the
first Monday run after the date fails. That is the next day only for a
Sunday date; a Monday date gets almost a week more, so choose the date
with the schedule in mind.

The check is strict so that a date cannot be skipped silently: every
"review by" phrase (also "review-by" and "review by:", any case; the date
may wrap onto the next comment line) must be followed by a real
YYYY-MM-DD date, or the check fails it as unreadable; and a file with
ignore entries must carry at least one date.

The dates live in comments and free text, so this reads the files as text
with the standard library only; it needs neither PyYAML nor the project
installed, and runs under the runner's bare python3.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

# Every "review by" phrase ("review-by", "Review by:"), with the date that
# should follow it. The date may wrap onto the next line, in a comment
# ("review by\n  #   2027-01-31") or a folded reason. Group 1 is None when
# no YYYY-MM-DD follows, which the check fails as unreadable.
REVIEW_BY = re.compile(
    r"review[\s-]+by\b\s*:?(?:\s*(?:#\s*)?(\d{4}-\d{2}-\d{2})\b)?", re.IGNORECASE
)
# What follows a phrase with no date, on the line the match ends on, for
# the error message.
FOLLOWING = re.compile(r"[ \t#]*(\S{0,20})")
# An ignore entry: a list item that names a vulnerability.
ENTRY = re.compile(r"^\s*-\s*vulnerability:", re.MULTILINE)
ISSUE = re.compile(r"(?:issues/|#)(\d+)")
# A group starts at a "# --- title ---" comment line.
GROUP = re.compile(r"^\s*#\s*---\s*(.*?)\s*-*\s*$", re.MULTILINE)


def owner_of(text: str, start: int, end: int) -> str | None:
    """The owner issue of the review-by date that spans ``text[start:end]``.

    Prefer an issue named after the date on its line ("review by 2027-01-31
    (#2497)"), then one on the next line (a group comment puts the issue URL
    there), then one before the date on its line ("#2535, review by ...").
    """
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    next_end = text.find("\n", line_end + 1)
    next_end = len(text) if next_end < 0 else next_end
    for part in (
        text[end:line_end],
        text[line_end:next_end],
        text[line_start:start],
    ):
        if match := ISSUE.search(part):
            return f"#{match.group(1)}"
    return None


def review_dates(text: str) -> list[dict]:
    """Every "review by" date in ``text``, with its line, group and owner.

    The group is the nearest "# --- title ---" heading above the date. A
    phrase with no YYYY-MM-DD after it, or a date that is not a real
    calendar date (2027-02-30), comes back with ``date`` set to None and
    ``text`` holding what was written, so the caller refuses it rather than
    skips it.
    """
    headings = [(m.start(), m.group(1)) for m in GROUP.finditer(text)]
    found = []
    for match in REVIEW_BY.finditer(text):
        written = match.group(1)
        try:
            when = date.fromisoformat(written) if written else None
        except ValueError:
            when = None
        # A dated phrase's line is the date's (it may wrap); otherwise the
        # phrase's, with the text after it as what was written.
        at = match.start(1) if written else match.start()
        if written is None:
            written = FOLLOWING.match(text, match.end()).group(1)
        above = [title for offset, title in headings if offset < match.start()]
        found.append(
            {
                "line": text.count("\n", 0, at) + 1,
                "text": written,
                "date": when,
                "group": above[-1] if above else None,
                "owner": owner_of(text, match.start(), match.end()),
            }
        )
    return found


def problems(path: str, text: str, today: date) -> list[str]:
    """A message for each expired or unreadable review-by date in one file,
    and one if the file has ignore entries but no date at all."""
    dates = review_dates(text)
    messages = []
    if ENTRY.search(text) and not dates:
        messages.append(f"{path}: ignore entries without any review-by date")
    for entry in dates:
        where = (
            f"{path}:{entry['line']}: group {entry['group'] or '(none)'}, "
            f"owner {entry['owner'] or '(unknown)'}"
        )
        if entry["date"] is None:
            messages.append(f"{where}: unreadable review-by date {entry['text']!r}")
        elif entry["date"] < today:
            messages.append(
                f"{where}: review-by date {entry['date']} has passed; re-check "
                "upstream, then drop the entries (re-pin) or re-confirm them "
                "and move the date"
            )
    return messages


def main(argv: list[str] | None = None, today: date | None = None) -> int:
    """Check each named file; print every problem and return 1 if any."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args(argv)
    today = today or datetime.now(UTC).date()
    messages, count = [], 0
    for path in args.files:
        # A missing or unreadable file (say, a renamed grype file the
        # workflow still names) fails the check with a clear annotation
        # rather than a traceback.
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError) as error:
            messages.append(f"{path}: cannot read: {error}")
            continue
        count += len(review_dates(text))
        messages += problems(str(path), text, today)
    for message in messages:
        print(f"::error::{message}")
    if not messages:
        print(f"{count} review-by dates checked against {today} (UTC); none passed")
    return 1 if messages else 0


if __name__ == "__main__":
    sys.exit(main())
