"""The read models of ``pk-stewardship admin`` and their documents (ADM-11 PR 3).

Pure tests: a golden document for each read model left after #2780 retired
the others, built through the same projection functions the commands use;
an exact allowlist of every member name each document may carry, at any
depth, with a personal-data pattern no member may match; and the JSON
conversion of instants and identifiers. The commands against a real
database are in database/test_admin_status_cli_postgresql.py.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship import admin_cli, admin_reads

from .admin_cli_helpers.reads import (
    FORBIDDEN,
    REVIEWED_AT,
    SERIES,
    SERIES_RULE,
    members,
)
from .campaign_factory import campaign as campaign_record
from .campaign_factory import schedule as schedule_record

NOW = datetime(2054, 10, 5, 14, tzinfo=UTC)
CAMPAIGN = UUID("00000000-0000-4000-8000-000000000001")
# Accept this change once (ADM-13 PR 5b): an acceptance.
ACCEPTANCE = UUID("00000000-0000-4000-8000-0000000000a5")
TASK = UUID("00000000-0000-4000-8000-000000000002")
SCHEDULE = "00000000-0000-4000-8000-000000000003"
TEMPLATE = "00000000-0000-4000-8000-000000000004"
DEFINITION = UUID("00000000-0000-4000-8000-000000000005")
REVISION = UUID("00000000-0000-4000-8000-000000000006")


def iso(value):
    """An instant as documents print it."""
    return value.astimezone(UTC).isoformat()


# The finished send above, as every send document shows it.


SERIES_CONFIGURATION = SimpleNamespace(
    active_configuration=SimpleNamespace(
        canonical_document={
            "sections": {
                "schedule_series": [
                    {
                        "id": SERIES,
                        "values": {
                            "campaign_id": str(CAMPAIGN),
                            "rule": SERIES_RULE,
                            "schedules": [SCHEDULE],
                        },
                    },
                    {
                        "id": "00000000-0000-4000-8000-0000000000a2",
                        "values": {
                            "campaign_id": "00000000-0000-4000-8000-0000000000ff",
                            "rule": SERIES_RULE,
                            "schedules": [SCHEDULE],
                        },
                    },
                ]
            }
        }
    )
)


def schedule_show():
    """The applied invitation schedule of a fixed draft."""
    owner = campaign_record()
    row = schedule_record(owner["id"], date="2054-10-02", template_version=TEMPLATE)
    row["id"] = SCHEDULE
    values = owner["values"]
    return admin_reads.ScheduleShow(
        campaign_id=CAMPAIGN,
        version="f" * 64,
        editable=True,
        window={
            "start_date": values["start_date"],
            "end_date": values["end_date"],
            "timezone": values["timezone"],
        },
        schedules=[admin_reads.schedule_entry(row, values, now=REVIEWED_AT)],
        series=admin_reads.campaign_series(SERIES_CONFIGURATION, CAMPAIGN),
    )


GOLDEN = {
    "schedule show": (
        schedule_show,
        {
            "campaign_id": str(CAMPAIGN),
            "version": "f" * 64,
            "editable": True,
            "window": {
                "start_date": "2054-10-01",
                "end_date": "2054-10-31",
                "timezone": "America/New_York",
            },
            "schedules": [
                {
                    "id": SCHEDULE,
                    "kind": "initial",
                    "date": "2054-10-02",
                    "time": "09:00:00",
                    "weekday": None,
                    "subject": "Campaign invitation",
                    "template_version": TEMPLATE,
                    "comparison": False,
                    "skip_dates": [],
                    "resolved": [
                        {
                            "key": "once",
                            "due_at": "2054-10-02T13:00:00+00:00",
                        }
                    ],
                    "more": False,
                }
            ],
            "series": [{"id": SERIES, "rule": SERIES_RULE, "schedules": [SCHEDULE]}],
        },
    ),
}


# Every member name each document may carry, at any depth: the allowlist.
# A new member must be added here deliberately, after checking it carries
# no personal data.
ALLOWED = {
    "schedule show": {
        "campaign_id",
        "version",
        "editable",
        "window",
        "start_date",
        "end_date",
        "timezone",
        "schedules",
        "id",
        "kind",
        "date",
        "time",
        "weekday",
        "subject",
        "template_version",
        "comparison",
        "skip_dates",
        "resolved",
        "key",
        "due_at",
        "more",
        # Remembered reminder series (#469) and their repeat rules.
        "series",
        "rule",
        "frequency",
        "start",
        "end",
        "weekdays",
    },
}


@pytest.mark.parametrize("command", sorted(GOLDEN))
def test_each_document_is_its_golden_projection(command):
    """The exact document, from the same projection functions the commands use."""
    build, expected = GOLDEN[command]
    assert build().to_document() == expected


@pytest.mark.parametrize("command", sorted(GOLDEN))
def test_each_documents_members_are_exactly_its_allowlist(command):
    """Across its documents, a command's members at any depth equal its allowlist.

    Equality, not inclusion: an allowlisted member that no document shows
    would go unchecked, so every one appears in the golden document.
    No allowlisted name matches the personal-data pattern; ``name`` (the
    campaign's) and ``subject`` (a schedule's email subject) are
    configuration, never a Family's.
    """
    documents = [GOLDEN[command][0]().to_document()]
    found = {name for document in documents for name in members(document)}
    assert found == ALLOWED[command], command
    for name in ALLOWED[command]:
        assert FORBIDDEN.search(name) is None, (command, name)
    text = json.dumps(documents)
    assert "@" not in text and "Choir" not in text


def test_every_command_has_a_golden_document_and_an_allowlist():
    """The read commands, no more and no fewer.

    ``status`` and ``system health`` are retired (``pk-admin get index`` and
    ``get system_health``, #2780). A preview (any command whose result has
    ``preview``) would have no golden read document: it prints a signed
    binding (``preview.token``), which this allowlist's personal-data
    pattern refuses.
    """
    reads = {
        spec.name
        for spec in admin_cli.COMMANDS
        if spec.pr == 3
        and not spec.changes_state
        and "preview" not in spec.result_fields
    }
    assert reads == set(GOLDEN) == set(ALLOWED)


def test_catalog_result_fields_are_each_models_fields():
    """The catalog lists exactly the projection's top-level members."""
    entries = {entry["name"]: entry for entry in admin_cli.catalog()}
    for command, (build, _) in GOLDEN.items():
        assert entries[command]["result_fields"] == list(build().field_names())


@pytest.mark.parametrize(
    "value,expected",
    [
        (datetime(2054, 10, 5, 9, tzinfo=UTC), "2054-10-05T09:00:00+00:00"),
        (date(2054, 10, 5), "2054-10-05"),
        (TASK, str(TASK)),
        (Decimal("12.5"), 12.5),
        ((1, [TASK]), [1, [str(TASK)]]),
        ({"a": None}, {"a": None}),
    ],
)
def test_plain_converts_instants_and_identifiers(value, expected):
    """Instants in UTC ISO 8601, UUIDs as strings, containers member by member."""
    assert admin_reads.plain(value) == expected


def test_a_local_instant_is_printed_in_utc():
    """An instant from another zone is converted, never printed as local time."""
    from zoneinfo import ZoneInfo

    local = datetime(2054, 10, 5, 9, tzinfo=ZoneInfo("America/New_York"))
    assert admin_reads.plain(local) == "2054-10-05T13:00:00+00:00"
