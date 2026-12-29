"""Which part of a review list a downloaded file holds (#4277).

Census changes', Ministry requests' and Pledges' XLSX and PDF say it, so whoever
types from a file, or shares the work out, can tell one list from another. The CSV
is the table alone (#966). Only the Stage and the Ministry are named: a search text
may name a Family, so the line says only that the list is shorter still.
"""

from parishkit.stewardship.pipeline import TERMS, Decision, Stage

# The Stage choices that are not a stage of the pipeline.
CHOICES = {
    "all": "Every stage",
    "not_seen": TERMS["not_seen"],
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
