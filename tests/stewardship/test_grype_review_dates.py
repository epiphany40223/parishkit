"""The Security scan's grype review-by date check (#2692).

The check is tools/stewardship-grype-review-dates.py.
Every test passes a fixed "today", so no test depends on the real date: the
real files' dates may pass without breaking CI, which is the scan's job.
"""

from __future__ import annotations

import sys
from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "tools" / "stewardship-grype-review-dates.py"
# Stewardship's grype configurations, as security-scan.yml passes them.
CONFIGS = (
    ROOT / ".grype.yaml",
    *sorted((ROOT / "deploy/stewardship").glob("grype-*.yaml")),
)


def load_check():
    """Import the standalone check script as a module."""
    spec = spec_from_file_location("stewardship_grype_review_dates", SCRIPT)
    module = module_from_spec(spec)
    sys.modules[module.__name__] = module
    spec.loader.exec_module(module)
    return module


check = load_check()

SAMPLE = """\
# Header prose about each group's review date is not a date.
ignore:
  # --- Caddy image: Alpine packages ---------------------------------
  #
  # Added 2026-12-01; review by 2027-01-31;
  # https://github.com/epiphany40223/parishkit/issues/2497
  - vulnerability: CVE-1
    reason: >-
      Unreachable. #2450, review by
      2027-01-31 (#2497).

  # --- PostgreSQL image -----------------------------------------------
  - vulnerability: CVE-2
    reason: Unreachable. #2692, Review by 2027-01-04.
"""


def test_parser_finds_each_date_with_its_line_group_and_owner():
    """Dates in group comments and reasons, wrapped or not, are all found."""
    found = [
        (entry["line"], entry["date"], entry["group"], entry["owner"])
        for entry in check.review_dates(SAMPLE)
    ]
    assert found == [
        (5, date(2027, 1, 31), "Caddy image: Alpine packages", "#2497"),
        (10, date(2027, 1, 31), "Caddy image: Alpine packages", "#2497"),
        (14, date(2027, 1, 4), "PostgreSQL image", "#2692"),
    ]


def test_dates_pass_through_their_own_day_and_fail_the_day_after():
    """A review-by date is still good on that UTC day, expired the next."""
    assert check.problems("f", SAMPLE, date(2027, 1, 4)) == []
    messages = check.problems("f", SAMPLE, date(2027, 1, 5))
    assert len(messages) == 1
    assert messages[0].startswith("f:14: group PostgreSQL image, owner #2692: ")
    assert "2027-01-04 has passed" in messages[0]
    assert len(check.problems("f", SAMPLE, date(2027, 2, 1))) == 3


def test_an_impossible_date_is_refused_not_skipped():
    """A typo such as 2027-02-30 fails rather than silently never expiring."""
    (message,) = check.problems("f", "# review by 2027-02-30 #1\n", date(2026, 1, 1))
    assert "unreadable review-by date '2027-02-30'" in message


def test_wrapped_hyphenated_and_colon_forms_are_read():
    """A date wrapped onto the next comment line, "review-by" and
    "review by:" are all read, whatever the case."""
    text = """\
  # Added 2026-12-05; review by
  #   2027-01-03; #1
  # Review-by 2027-01-04 (#2)
  # review by: 2027-01-05 (#3)
  # REVIEW-BY:
  # 2027-01-06 (#4)
"""
    found = [
        (entry["line"], entry["date"], entry["owner"])
        for entry in check.review_dates(text)
    ]
    assert found == [
        (2, date(2027, 1, 3), "#1"),
        (3, date(2027, 1, 4), "#2"),
        (4, date(2027, 1, 5), "#3"),
        (6, date(2027, 1, 6), "#4"),
    ]
    assert check.problems("f", text, date(2027, 1, 3)) == []
    (message,) = check.problems("f", text, date(2027, 1, 4))
    assert message.startswith("f:2: ")


@pytest.mark.parametrize(
    "text,written",
    (
        ("# review by January 3 #1\n", "January"),
        ("# review-by 2027-1-3 #1\n", "2027-1-3"),
        ("# review by: 2027-01-031 #1\n", "2027-01-031"),
        ("# review by\n#\n# 2027-01-03 #1\n", ""),
        ("# Review by the Administrator #1\n", "the"),
    ),
)
def test_a_review_by_without_a_date_is_refused_not_skipped(text, written):
    """A "review by" phrase that no YYYY-MM-DD follows fails as unreadable,
    so a malformed date cannot silently never expire."""
    (message,) = check.problems("f", text, date(2026, 1, 1))
    assert message == (
        f"f:1: group (none), owner #1: unreadable review-by date {written!r}"
    )


def test_a_file_with_ignore_entries_needs_a_review_date():
    """Ignore entries with no review date at all fail; an empty file passes."""
    text = "ignore:\n  - vulnerability: CVE-1\n    reason: Unreachable.\n"
    assert check.problems("f", text, date(2026, 1, 1)) == [
        "f: ignore entries without any review-by date"
    ]
    assert check.problems("f", "ignore: []\n", date(2026, 1, 1)) == []


def test_main_reports_and_exits_by_the_given_day(tmp_path, capsys):
    """main prints a GitHub error per expired date and returns 1, else 0."""
    config = tmp_path / "grype.yaml"
    config.write_text(SAMPLE)
    assert check.main([str(config)], today=date(2027, 1, 4)) == 0
    assert "3 review-by dates checked" in capsys.readouterr().out
    assert check.main([str(config)], today=date(2027, 1, 5)) == 1
    out = capsys.readouterr().out
    assert out.startswith(f"::error::{config}:14: group PostgreSQL image")


def test_main_fails_cleanly_on_a_missing_file(tmp_path, capsys):
    """A file it cannot read fails the check with an annotation, not a traceback."""
    config = tmp_path / "grype.yaml"
    config.write_text(SAMPLE)
    missing = tmp_path / "grype-missing.yaml"
    assert check.main([str(config), str(missing)], today=date(2027, 1, 4)) == 1
    assert capsys.readouterr().out.startswith(f"::error::{missing}: cannot read:")


def test_every_group_in_the_real_configurations_has_a_dated_owner():
    """Each ignore group names a review-by date and an owner issue.

    A file that ignores nothing, as the PostgreSQL image's does now (#2950),
    has no group and no date.

    Only the shape is checked, never the real date against today: the
    Security scan, not CI, fails when a date passes.
    """
    assert len(CONFIGS) >= 2
    for config in CONFIGS:
        text = config.read_text()
        dates = check.review_dates(text)
        groups = {match.group(1) for match in check.GROUP.finditer(text)}
        assert bool(groups) == bool(check.ENTRY.search(text)), config
        assert groups == {entry["group"] for entry in dates}, config
        for entry in dates:
            assert entry["date"] and entry["owner"], (config, entry)
