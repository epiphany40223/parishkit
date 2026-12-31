"""Which part of a review list a downloaded file holds (#4277).

Census changes', Ministry requests', Pledges' and Additional information's (#4447)
XLSX and PDF say it, so whoever types from a file, or shares the work out, can tell
one list from another. The CSV is the table alone (#966). Only the Stage and the
Ministry are named: a search text may name a Family, so the line says only that the
list is shorter still.

Financial stewardship's and a Ministry's own list have filters of their own instead
of a Stage: ``filters_and_sort`` words those, and leaves the search text out too.
"""

import re

from parishkit.stewardship.pipeline import Decision, Stage
from parishkit.stewardship.web.review_worklist import FLAGS

# The Stage choices that are not a stage of the pipeline.
CHOICES = {
    "all": "Every stage",
    **FLAGS,
    "accepted": Decision.ACCEPTED.label,
}
NARROWED = "A search or another filter shortens this list too."


def filter_line(stage, *, ministry=None, narrowed=False):
    """The applied filters in words.

    ``stage`` is the Stage choice's value or its own label, empty for an older
    form without one. ``ministry`` is the chosen Ministry's name, empty for every
    Ministry, and None on a list with no such filter. ``narrowed`` says that a
    search or another filter is on.
    """
    parts = []
    if stage in CHOICES:
        parts.append(f"Stage: {CHOICES[stage]}.")
    elif stage:
        known = stage in {item.value for item in Stage}
        parts.append(f"Stage: {Stage(stage).label if known else stage}.")
    if ministry is not None:
        parts.append(f"Ministry: {ministry or 'Every Ministry'}.")
    if narrowed:
        parts.append(NARROWED)
    return " ".join(parts)


# A stored option's id, which says nothing to a reader.
OPTION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def filters_and_sort(filters):
    """A capture's ``filters`` in plain words, for a report without a Stage.

    Search and sort are always stated, the search only as on or off; any other
    filter only when it narrows the report (not blank and not "any"), and the
    zone of its days only with a day.
    """

    def words(key, value):
        """One filter's value as words."""
        if key == "search":
            return "yes" if value else "none"
        text = str(value or "none")
        if key == "zone":
            return text
        return "one chosen" if OPTION_ID.fullmatch(text) else text.replace("_", " ")

    dated = any(
        value for key, value in filters.items() if key.endswith(("start", "end"))
    )
    parts = [
        f"{key.replace('_', ' ').capitalize()}: {words(key, value)}"
        for key, value in sorted(filters.items())
        if key in {"search", "sort"}
        or (value not in (None, "", "any") and (key != "zone" or dated))
    ]
    return " · ".join(parts) or "None"
