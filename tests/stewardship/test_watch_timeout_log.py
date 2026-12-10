"""A watch timeout says which page and record it followed (#807, #2779).

``emit`` accepts the two fields only beside ``automation_watch``, the page
only as a route name and the record only as a UUID; the formatter re-checks
both. #2780 retired the per-page commands' own ``--watch`` and with it the
``watched_command`` field: the generic ``get --watch`` names its page.
"""

import json
import logging
from uuid import uuid4

import pytest

from parishkit.logging import STRUCTURED_EXTRA_FIELD
from parishkit.stewardship import observability
from parishkit.stewardship.observability import Event, emit


def formatted(caplog):
    """The formatted lines so far."""
    return [
        json.loads(observability.SafeJsonFormatter().format(record))
        for record in caplog.records
    ]


def test_the_timeout_line_carries_the_page_and_record(caplog):
    """Both fields reach the formatted line with the limit and elapsed time."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    subject = uuid4()
    emit(
        Event.TASK_TIMED_OUT,
        level=logging.WARNING,
        timeout="automation_watch",
        limit_seconds=30,
        elapsed_seconds=31,
        watched_page="report_export",
        subject_id=subject,
    )
    [line] = formatted(caplog)
    assert line["extra"]["watched_page"] == "report_export"
    assert line["extra"]["subject_id"] == str(subject)
    assert (line["extra"]["limit_seconds"], line["extra"]["elapsed_seconds"]) == (
        30,
        31,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"timeout": "automation_watch", "watched_page": "rm -rf /"},
        {"timeout": "automation_watch", "subject_id": "not-a-uuid"},
        {"timeout": "lease", "watched_page": "report_export"},
        {"subject_id": uuid4()},
    ],
)
def test_emit_refuses_anything_else(fields):
    """A page that is not a route name, a non-UUID record, or either field
    without a watch's timeout is refused."""
    with pytest.raises(ValueError):
        emit(Event.TASK_TIMED_OUT, level=logging.WARNING, **fields)


def test_the_retired_watched_command_field_is_gone():
    """No caller may name a per-page command any more (#2780)."""
    with pytest.raises(TypeError):
        emit(
            Event.TASK_TIMED_OUT,
            level=logging.WARNING,
            timeout="automation_watch",
            watched_command="export status",
        )


def test_the_formatter_drops_hand_built_values(caplog):
    """A record built around emit cannot smuggle text through either field,
    nor through the retired ``watched_command``."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    logging.getLogger("parishkit.stewardship").warning(
        Event.TASK_TIMED_OUT,
        extra={
            STRUCTURED_EXTRA_FIELD: {
                "timeout": "automation_watch",
                "watched_command": "export status",
                "watched_page": "free text here",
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
