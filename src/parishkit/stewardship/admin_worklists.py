"""The Additional information worklist's Stage and date query (#1735).

What is left of the worklist commands since #2780 retired ``information
list``, ``information decide`` and ``limitations decide`` for ``pk-admin
get``/``post`` on the Additional information and Limitations worklists
(``admin:information_queue``, ``admin:limitations_report``), whose rows'
decisions are forms of their own. ``report information --stage`` and
``export information --stage``, which stay until the Administrator decides
on their submitted-date filters (#2780), read the worklist through the
page's own query here. This module goes with them.
"""

# The worklist's Stage choices (``information_worklist.STAGE_CHOICES`` with
# Every stage), spelled out because the parser is built before Django is
# set up; a test keeps them equal.
INFORMATION_STAGES = ("to_review", "to_handle", "ignored", "handled", "history", "all")


def information_query(stage, dates):
    """The worklist's query for ``stage`` and the page's date filters.

    ``dates`` holds ``start``, ``end`` and ``zone`` (None when not given);
    the page's own parser refuses a bad value (``invalid``).
    """
    from .reports.information_worklist import WorklistQuery

    values = {key: value for key, value in dates.items() if value is not None}
    return WorklistQuery.parse({"stage": stage, **values})


def information_filters(query):
    """The filters a document prints: the Stage and dates, never a search."""
    return {key: value for key, value in query.form_values().items() if key != "search"}
