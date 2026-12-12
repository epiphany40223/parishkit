"""A synthetic past-years comparison for the comparison and digest tests."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from parishkit.stewardship.reports.comparison import (
    Band,
    Comparison,
    Day,
    Distribution,
    Renewal,
    Year,
)

START = date(2054, 10, 4)


# A note an archive might carry; it must never reach a download.
NOTE = "Private conversion note <about one Family>"


def series(families, *, active=200, per=100, pledging=True):
    """Days 1 to len(families): each Family pledging ``per`` dollars."""
    return tuple(
        Day(
            number,
            START + timedelta(days=number - 1),
            count,
            active,
            count if pledging else None,
            Decimal(per * count) if pledging else None,
        )
        for number, count in enumerate(families, start=1)
    )


def bands(*counts):
    """A distribution with these band counts, $100 per Family per band."""
    rows = tuple(
        Band(index + 1, count, Decimal(100 * (index + 1) * count))
        for index, count in enumerate(counts)
    )
    total = sum((row.total for row in rows), Decimal(0))
    quartiles = (Decimal("150.00"), Decimal("250.00"), Decimal("400.00"))
    return Distribution(sum(counts), total, rows, quartiles)


def year(value, days, *, day=3, final=True, distribution=None, current=False):
    """A year with its series; ``at_day`` is ``day`` (carried when past it)."""
    if day <= len(days):
        at = days[day - 1]
    elif final and days:
        at = replace(days[-1], carried=True)
    else:
        at = None
    return Year(
        value,
        f"Stewardship {value}",
        current=current,
        final=final,
        start_date=START,
        days=len(days),
        at_day=at,
        end=days[-1] if days else None,
        renewal=Renewal(4, 10) if current else Renewal(reason="No past year."),
        distribution=distribution,
        notes=(("Source", NOTE),),
        series=days,
    )


def comparison(*, financial=True, day=3, withheld_last=True):
    """Day 3 of 2055 against four imported years.

    2054 (last year) has a band of 4, so it is withheld unless
    ``withheld_last`` is false; 2053 is plain; 2052 is partial (its
    quartiles stay inside); 2051 ended after two days, so its day-3
    figures are carried "(final)", and has 3 pledging Families.
    """
    last = bands(10, 4, 6) if withheld_last else bands(10, 12, 6)
    imported = (
        year(2054, series([10, 20, 30, 40]), day=day, distribution=last),
        year(2053, series([5, 10, 15]), day=day, distribution=bands(5, 6, 7)),
        year(2052, series([8, 16, 24]), day=day, final=False, distribution=bands(9)),
        year(2051, series([1, 3], per=50), day=day, distribution=bands(1, 1, 1)),
    )
    current = year(
        2055,
        series([12, 24, 36], per=200),
        day=day,
        final=False,
        current=True,
        distribution=bands(3, 4, 5),
    )
    if not financial:
        strip = lambda found: replace(  # noqa: E731
            found,
            distribution=None,
            series=tuple(replace(d, pledging=None, pledged=None) for d in found.series),
            at_day=found.at_day and replace(found.at_day, pledging=None, pledged=None),
            end=found.end and replace(found.end, pledging=None, pledged=None),
        )
        imported = tuple(strip(found) for found in imported)
        current = strip(current)
    return Comparison(
        "Stewardship 2055",
        day,
        START + timedelta(days=day - 1),
        financial,
        "current",
        current,
        imported,
        imported[0],
        latest_day=3,
    )


CHECKSUM = "0123456789abcdef" * 4


def found(**options):
    """Slice 6's day-3 comparison, with each imported year's checksum."""
    value = comparison(**options)
    return replace(
        value,
        checksums=tuple((item.year, CHECKSUM) for item in value.imported),
    )
