"""Helpers shared from ``test_admin_reads.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import re
from datetime import UTC, datetime

# A review's clock before the factory campaign, so each of its sends is
# still ahead (schedules list their sends from now, #1129).
REVIEWED_AT = datetime(2054, 9, 1, tzinfo=UTC)


# Member names that would carry Family-level personal data, credentials or
# signed controls. No document may have one at any depth.
FORBIDDEN = re.compile(
    r"email|phone|address|duid|family_name|code|token|secret|digest|control"
    r"|password|cipher|substitution|label|reason"
)


def members(value):
    """Every member name in a JSON document, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from members(item)
    elif isinstance(value, list):
        for item in value:
            yield from members(item)


# A remembered reminder series (#469) of the campaign, and one of another.
SERIES_RULE = {
    "frequency": "weekly",
    "start": "2054-10-05",
    "end": "2054-10-19",
    "weekdays": [0],
}


SERIES = "00000000-0000-4000-8000-0000000000a1"
