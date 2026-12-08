"""Helpers shared from ``test_admin_reads.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import re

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
