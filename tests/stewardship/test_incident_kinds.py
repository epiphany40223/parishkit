"""Python and the database agree on what opens, ends and is told later (#3766).

The database checks each log entry the collector says it took in. If the two lists
of kinds disagree about one event, the whole page is refused, and no alert that
starts from the log goes out. These read the installed text; the database tests
take one entry of every event through the real collector.
"""

import re
from pathlib import Path

import pytest

from parishkit.stewardship import system_health
from parishkit.stewardship.audit.critical_events import LABELS
from parishkit.stewardship.jobs import operational_policy, operational_sources
from parishkit.stewardship.jobs.operational_content import (
    RESOLVED_INSTRUCTIONS,
    TITLES,
    IncidentKind,
)
from parishkit.stewardship.observability import Event

SQL = (
    Path(system_health.__file__).parent / "schema/operational_incidents.sql"
).read_text(encoding="utf-8")
NEW = (Event.BACKUP_KEY_UNUSABLE, Event.RETRY_REFUSAL_UNRECORDED)


def body(name):
    """The text of one function of the installed file."""
    start = SQL.index(f"CREATE FUNCTION public.{name}(")
    return SQL[start : SQL.index("$$;", start)]


def lists(text):
    """Each list of kinds that a function compares a kind with."""
    return [
        set(re.findall(r"'(\w+)'", found))
        for found in re.findall(r"\.kind (?:NOT )?IN\s*\(([^)]*)\)", text)
    ]


@pytest.mark.parametrize("event", list(Event))
def test_every_event_opens_the_kind_the_database_expects(event, monkeypatch):
    """Named on both sides, or system_failure on both."""
    opened = []
    monkeypatch.setattr(
        operational_sources,
        "record_observation",
        lambda kind, *args, **options: opened.append(kind),
    )
    operational_sources.critical_log(event)
    binding = body("stewardship_ops_log_receipt_binding_v1")
    case = binding[binding.index("CASE l.event") : binding.index(" END\n")]
    named = dict(re.findall(r"WHEN '(\w+)' THEN '(\w+)'", case))
    assert case.endswith("ELSE 'system_failure'")
    assert opened == [named.get(event.value, "system_failure")]


def test_the_database_names_no_event_that_python_does_not():
    """The other way round."""
    binding = body("stewardship_ops_log_receipt_binding_v1")
    case = binding[binding.index("CASE l.event") : binding.index(" END\n")]
    named = re.findall(r"WHEN '(\w+)' THEN", case)
    assert named == [event.value for event in operational_sources.EVENT_KINDS]


def test_only_the_two_new_kinds_are_admitted_under_their_old_one():
    """What the release before files, if it runs on this schema."""
    binding = body("stewardship_ops_log_receipt_binding_v1")
    (older,) = re.findall(
        r"OR \(i\.kind='system_failure'\s+AND l\.event IN \(([^)]*)\)\)", binding
    )
    assert re.findall(r"'(\w+)'", older) == [event.value for event in NEW]


def test_the_triggers_have_pythons_lists_and_its_six_hours():
    """The kinds that end by quiet, and those told once a pause is over."""
    quiet = set(operational_policy.QUIET_KINDS)
    state = body("stewardship_ops_incident_state_v1")
    _, silent, later, about_to_end = lists(state)
    assert (silent, about_to_end) == (quiet, quiet)
    assert later == set(operational_policy.TOLD_LATER_KINDS)
    assert lists(body("stewardship_ops_incident_notice_v1")) == [quiet]
    (hours,) = re.findall(r"make_interval\(hours=>(\d+)\)", state)
    assert int(hours) * 3600 == operational_policy.QUIET.total_seconds()


def test_a_quiet_end_never_says_that_the_problem_is_solved():
    """System logs then reads "Ended", not "Recovered"."""
    for kind in operational_policy.QUIET_KINDS:
        assert "does not show that the cause is gone" in RESOLVED_INSTRUCTIONS[kind]


def test_the_new_kinds_have_the_banners_words():
    """One name for one problem, in the alert and on Home."""
    for event in NEW:
        assert TITLES[IncidentKind(event.value)] == LABELS[event.value]
