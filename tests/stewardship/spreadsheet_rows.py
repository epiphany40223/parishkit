"""Compare a review list's XLSX rows with its CSV's (#4067).

The two files hold the same rows, but a time, an amount and an age are text in
the CSV and a date cell or a number cell in the XLSX.
"""

from datetime import datetime, timedelta


def _as_in_csv(value, text, zone):
    """``text``, the CSV's cell, if the XLSX's ``value`` says the same.

    Otherwise the value in the CSV's words, for a readable difference. The CSV
    drops a time's fraction of a second, which a date cell keeps, rounded to
    the millisecond, so a time may be up to a second later than its text.
    """
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = value.replace(tzinfo=zone)
        try:
            later = value - datetime.fromisoformat(text)
        except ValueError:
            later = None
        same = later is not None and timedelta(0) <= later <= timedelta(seconds=1)
        return text if same else value.isoformat()
    if isinstance(value, int | float) and str(value) != text:
        return f"${value:,.2f}"
    return str(value)


def assert_same_rows(sheet, table, zone):
    """``sheet``, a worksheet with times in ``zone``, holds the CSV's ``table``."""
    found = [
        [_as_in_csv(value, text, zone) for value, text in zip(*pair, strict=True)]
        for pair in zip(sheet.iter_rows(values_only=True), table, strict=True)
    ]
    assert found == table
