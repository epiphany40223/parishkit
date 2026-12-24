"""The rule for an email nothing will send without a person (#3734).

What the rule says of every pair of states, that the raw SQL names the same
states, and that every raw reader takes its state through it. What each page
then shows of a real email is in database/test_stuck_mail_postgresql.py.
"""

import itertools

import pytest

from parishkit.stewardship.jobs import send_history, send_progress
from parishkit.stewardship.jobs.models import TASK_STATES
from parishkit.stewardship.jobs.stuck_mail import (
    SHOWN_STATE_SQL,
    STUCK,
    STUCK_SQL,
    WAITING_STATES,
    is_stuck,
)
from parishkit.stewardship.reports import timelines

STATES = (
    "pending",
    "retry_wait",
    "submitting",
    "delivered",
    "delivery_unknown",
    "permanent_failure",
    "cancelled",
)


@pytest.mark.parametrize(
    ("state", "task"), list(itertools.product(STATES, (None, *TASK_STATES)))
)
def test_only_a_waiting_email_whose_task_failed_is_stuck(state, task):
    """One that a task still tries by itself (queued, running, waiting to
    retry, or whose worker was lost) never is, nor is a settled one."""
    expected = state in {"pending", "retry_wait"} and task == "failed"
    assert is_stuck(state, task) is expected


def test_the_sql_names_the_same_states():
    """The raw statement's twin of ``WAITING_STATES``, on the newest run."""
    states = ",".join(f"'{state}'" for state in WAITING_STATES)
    assert f"{{m}}.state IN ({states})" in STUCK_SQL
    assert "ORDER BY run.retry_sequence DESC LIMIT 1" in STUCK_SQL
    assert f"THEN '{STUCK}' ELSE {{m}}.state END" in SHOWN_STATE_SQL


def test_every_raw_reader_takes_the_shown_state():
    """The send's counts, its history and the Family's Timeline (both of its
    kinds of email) read the state through the rule."""
    shown = SHOWN_STATE_SQL.format(m="m")
    for statement in (
        send_progress._COUNTS,
        send_history._EMAIL_STATES,
        timelines._EMAILS,
    ):
        assert shown in statement
    assert timelines._EMAILS.count(shown) == 2
    assert "m.state IN ('permanent_failure','stuck') THEN 'failed'" in (
        send_progress._COUNTS
    )
