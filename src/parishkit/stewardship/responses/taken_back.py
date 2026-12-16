"""Census answers and reports taken back after Staff entered them in ParishSoft.

An answer (#3281): a Family's answer equal to ParishSoft's stored value normally
makes no change. When Staff have entered a value there since it was last read,
the stored value is old, so the same answer takes the entered value back and
must reach Staff (review pipeline spec, "Taken back after it was entered").

``stewardship_census_entry_taken_back_v1`` (frozen file 0244) is the one
reading of it. The derived guard asks the same function, so the application
and the database cannot disagree.

A report (#3292): a Member moved or deceased, a death date and a New Member are
given or left out, so taking one back leaves no answer. The change that records
it says No (moved, deceased) or nothing, and
``stewardship_census_report_taken_back_v1`` (frozen file 0245) is its one
reading, used in the same way ("Reports taken back after they were entered").
"""

from django.db import connection

from .comparison import canonical_value
from .member_requests import TERMINAL_NAMES

# The reports, by entity and field, with the value that says there is none.
NO_REPORT = {
    ("member", "moved_household"): False,
    ("member", "deceased_status"): False,
    ("member", "death_date"): None,
    ("proposed_member", "new_member"): None,
}


def takes_report_back(row):
    """Whether a change says that a report is taken back.

    ``row`` is a ``ProposedChange``. No other change of these fields can: a
    Family gives a report as Yes, a date or a Member. One a reviewer gave a date
    (Edit) is an ordinary change of the date.
    """
    carried = row.admin_value if row.admin_value_set else row.submitted_value
    return says_no_report(row.entity_kind, row.field, carried)


def says_no_report(entity, field, value):
    """Whether ``value`` for a report's field says that there is none.

    As the Family's answer on a stored change, that change took a report back:
    the census guard admits no other.
    """
    return (entity, field) in NO_REPORT and value in (None, False)


def still_taken_back(row, answers):
    """Whether ``row``, an open change that takes a report back, stays as it is
    under a response (its ``answers``) that does not give the report.

    Not a move once the Family reports the Member deceased: it would ask Staff to
    bring back somebody who has died. One Staff ignored stays Ignored.
    """
    if not takes_report_back(row):
        return False
    answer = answers["members"].get(row.entity_key) or {}
    return (
        row.field != "moved_household"
        or row.decision == "ignored"
        or "deceased_status" not in answer
    )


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


def reports_taken_back(submission, changes):
    """The entered reports ``submission`` takes back, as a list of identities.

    ``changes`` is the Family's newest change of each field the response does
    not answer, by identity (entity, key, field). One query, and none without a
    report among them.
    """
    keys = [key for key in changes if (key[0], key[2]) in NO_REPORT]
    if not keys:
        return []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT asked.entity, asked.key, asked.field"
            " FROM unnest(%s::text[], %s::text[], %s::text[])"
            " asked(entity, key, field)"
            " WHERE EXISTS (SELECT 1 FROM stewardship_census_report_taken_back_v1("
            "%s, asked.entity, asked.key, asked.field))",
            [*map(list, zip(*keys, strict=True)), submission.pk],
        )
        return cursor.fetchall()
