"""A census answer taken back after Staff entered it in ParishSoft (#3281).

A Family's answer equal to ParishSoft's stored value normally makes no
change. When Staff have entered a value there since it was last read, the
stored value is old, so the same answer takes the entered value back and must
reach Staff (review pipeline spec, "Taken back after it was entered").

``stewardship_census_entry_taken_back_v1`` (frozen file 0244) is the one
reading of it. The derived guard asks the same function, so the application
and the database cannot disagree.
"""

from django.db import connection

from .comparison import canonical_value
from .member_requests import TERMINAL_NAMES


def answered_as_parishsoft(field, answer):
    """Whether ``answer`` is the value ParishSoft is known to have for ``field``."""
    return field.source.available and canonical_value(
        field.kind, answer
    ) == canonical_value(field.kind, field.source.value)


def entries_taken_back(submission, answers):
    """The ``(entity, key, field)`` of each answer that takes an entry back.

    ``answers`` are ``submission``'s ``(FieldInput, answer)`` pairs. Only a
    household or ordinary Member field answered with ParishSoft's known value
    can be one. One query, and none for a Family's first response.
    """
    if submission.prior_submission_id is None:
        return frozenset()
    keys = [
        (field.entity, str(field.identity), field.field)
        for field, answer in answers
        if field.entity in {"family", "member"}
        and field.field not in TERMINAL_NAMES
        and answered_as_parishsoft(field, answer)
    ]
    if not keys:
        return frozenset()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT asked.entity, asked.key, asked.field"
            " FROM unnest(%s::text[], %s::text[], %s::text[])"
            " asked(entity, key, field)"
            " WHERE EXISTS (SELECT 1 FROM stewardship_census_entry_taken_back_v1("
            "%s, asked.entity, asked.key, asked.field))",
            [*map(list, zip(*keys, strict=True)), submission.pk],
        )
        return frozenset(cursor.fetchall())
