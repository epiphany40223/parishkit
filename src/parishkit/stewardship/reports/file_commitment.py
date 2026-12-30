"""The commitment period in a file that people type from into ParishSoft (#4334).

Ministry requests' and Pledges' XLSX and PDF say it, and so does the List for typing
(#4306), because every entry takes its dates from it and whoever types from paper has
only the paper. The CSV is the table alone (#966).
"""

from parishkit.stewardship.campaigns.configuration import commitment_start
from parishkit.stewardship.campaigns.intervals import financial_period_end
from parishkit.stewardship.web.presentation import parish_date

COMMITMENT_PERIOD = "Commitment period"


def commitment_period(values, style=None):
    """The period of a campaign configuration's ``values`` in words, or "" without one.

    ``style`` is the parish's date format. Worded as the Family form words it.
    """
    start = commitment_start(values)
    if start is None:
        return ""
    end = financial_period_end(start)
    return f"{parish_date(start, style)} – {parish_date(end, style)}"


def period_details(period):
    """The "Report information" row for ``commitment_period``'s words, if any."""
    return ((COMMITMENT_PERIOD, period),) if period else ()


def with_period(line, period):
    """A PDF header's ``line``, then the period, if any.

    It joins a line that is there already: a line of its own would make the header
    of every page taller, and so move the page breaks.
    """
    return f"{line} {COMMITMENT_PERIOD}: {period}." if period else line
