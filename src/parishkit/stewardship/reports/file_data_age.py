"""How old the ParishSoft data in a downloaded file is (#4239).

Census changes' and Memberships to renew's XLSX and PDF say it as their pages
do, so whoever types from a file knows which entries it can't show yet. The
CSV is the table alone (#966).
"""

from parishkit.stewardship.web import dates

# The label of the time a file's ParishSoft data was read, as the pages word it.
DATA_AS_OF = "ParishSoft data as of"


def data_details(data_as_of, zone):
    """The XLSX "Report information" row for ``data_as_of``; none before a load."""
    return () if data_as_of is None else ((DATA_AS_OF, data_as_of.astimezone(zone)),)


def data_lines(data_as_of, zone):
    """The PDF header's line for ``data_as_of``; none before a load."""
    if data_as_of is None:
        return ()
    return (f"{DATA_AS_OF} {dates.display_text(data_as_of.astimezone(zone))}.",)
