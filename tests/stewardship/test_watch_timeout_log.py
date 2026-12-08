"""A watch timeout says which command and record it followed (#807).

``emit`` accepts the two fields only beside ``automation_watch``, the
command only as a watchable catalog name and the record only as a UUID;
the formatter re-checks both.
"""

import json
import logging
from uuid import uuid4

import pytest

from parishkit.logging import STRUCTURED_EXTRA_FIELD
from parishkit.stewardship import admin_cli, observability
from parishkit.stewardship.observability import Event, emit


def formatted(caplog):
    """The formatted lines so far."""
    return [
        json.loads(observability.SafeJsonFormatter().format(record))
        for record in caplog.records
    ]


def test_every_watch_declares_its_subject_or_none():
    """Each watchable command names a UUID argument it parses, or follows no
    single record; the watchable set is exactly the catalog's."""
    from argparse import ArgumentParser

    watching = [spec for spec in admin_cli.COMMANDS if spec.watch]
    assert observability.watch_commands() == {spec.name for spec in watching}
    for spec in watching:
        if spec.watch_subject is None:
            continue
        parser = ArgumentParser()
        for option in spec.options:
            option(parser)
        actions = {action.dest: action for action in parser._actions}
        assert actions[spec.watch_subject].type is admin_cli._uuid, spec.name
    # #2780 retired the last deprecated watch, ``export status``: the
    # generic ``get --watch`` names its page instead (below).
    assert not watching
    for spec in admin_cli.COMMANDS:
        assert spec.watch or spec.watch_subject is None, spec.name


@pytest.fixture
def watchable(monkeypatch):
    """A watchable command name, as a deprecated watch's catalog entry was."""
    monkeypatch.setattr(
        observability, "watch_commands", lambda: frozenset({"export status"})
    )


def test_the_timeout_line_carries_the_command_and_record(caplog, watchable):
    """Both fields reach the formatted line with the limit and elapsed time."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    subject = uuid4()
    emit(
        Event.TASK_TIMED_OUT,
        level=logging.WARNING,
        timeout="automation_watch",
        limit_seconds=30,
        elapsed_seconds=31,
        watched_command="export status",
        subject_id=subject,
    )
    [line] = formatted(caplog)
    assert line["extra"]["watched_command"] == "export status"
    assert line["extra"]["subject_id"] == str(subject)
    assert (line["extra"]["limit_seconds"], line["extra"]["elapsed_seconds"]) == (
        30,
        31,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"timeout": "automation_watch", "watched_command": "schedule show"},
        {"timeout": "automation_watch", "watched_command": "rm -rf /"},
        {"timeout": "automation_watch", "subject_id": "not-a-uuid"},
        {"timeout": "lease", "watched_command": "export status"},
        {"subject_id": uuid4()},
    ],
)
def test_emit_refuses_anything_else(fields, watchable):
    """A non-watchable or unknown command, a non-UUID record, or either field
    without a watch's timeout is refused."""
    with pytest.raises(ValueError):
        emit(Event.TASK_TIMED_OUT, level=logging.WARNING, **fields)


def test_the_formatter_drops_hand_built_values(caplog):
    """A record built around emit cannot smuggle text through either field."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    logging.getLogger("parishkit.stewardship").warning(
        Event.TASK_TIMED_OUT,
        extra={
            STRUCTURED_EXTRA_FIELD: {
                "timeout": "automation_watch",
                "watched_command": "free text here",
                "subject_id": "also text",
            }
        },
    )
    [line] = formatted(caplog)
    assert line["extra"] == {"timeout": "automation_watch"}


def test_a_generic_watch_names_its_page(caplog):
    """``watched_page`` is a route name, only beside a watch's timeout, and
    the formatter keeps it (#2779)."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    emit(
        Event.TASK_TIMED_OUT,
        level=logging.WARNING,
        timeout="automation_watch",
        limit_seconds=30,
        elapsed_seconds=31,
        watched_page="configuration_request",
    )
    [line] = formatted(caplog)
    assert line[STRUCTURED_EXTRA_FIELD]["watched_page"] == "configuration_request"
    for fields in (
        {"timeout": "automation_watch", "watched_page": "not a name!"},
        {"timeout": "provider_request", "watched_page": "index"},
    ):
        with pytest.raises(ValueError):
            emit(Event.TASK_TIMED_OUT, level=logging.WARNING, **fields)
