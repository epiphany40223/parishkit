"""The deprecated commands' ``--watch`` loop, on ``export status``.

#2780 retired ``task show`` and then ``config request show``, whose suites
proved the loop every remaining watch command shares (``admin_cli.watch``):
a timeout's log line naming the command and its record, the command
session's heartbeat, a session revoked between polls (exit 5) and Ctrl-C
(exit 7 with the last state). These are the same cases on a queued report
export, which stays non-terminal while no worker runs. Process admission is
replaced by the test's own Django assembly; everything after it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import time
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.logging import STRUCTURED_EXTRA_FIELD
from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.automation_models import (
    AutomationLogin,
    AutomationSession,
)
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy import current_principal

from .admin_cli_helpers.status import runner
from .admin_cli_helpers.task_retry import approved_by_browser
from .test_export_jobs_postgresql import scenario  # noqa: F401
from .test_export_views_postgresql import create, http_scenario  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def admin(http_scenario, settings, monkeypatch):
    """Commands over the export scenario's service; ``admin(*argv, secret)``
    returns (exit code, every document printed)."""
    return runner(settings.STEWARDSHIP_AUTH_RUNTIME, monkeypatch)


def staged(admin, http_scenario):
    """A queued export no worker renders: (secret, request id).

    The session is approved from the scenario's signed-in browser, so it
    follows that Administrator's own export.
    """
    request = create(http_scenario)
    return approved_by_browser(admin.service), str(request.pk)


def watch(admin, request_id, secret, *more):
    """``export status REQUEST_ID --watch 2`` with ``more`` options."""
    argv = ("export", "status", request_id, "--watch", "2", *more)
    return admin(*argv, secret=secret)


def test_a_watch_times_out_with_the_last_state_and_logs_what_it_followed(
    admin, http_scenario, monkeypatch, caplog
):
    """An export that stays queued: non-final documents, then exit 7; the
    session was kept alive, and the timeout names the command and record."""
    secret, request_id = staged(admin, http_scenario)
    # The command line's own clock advances five seconds per reading and
    # never sleeps; nothing else in the process sees this clock.
    clock = iter(range(0, 10_000, 5))
    monkeypatch.setattr(
        admin_cli,
        "time",
        SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda seconds: None),
    )
    beats = []
    real = automation.heartbeat
    monkeypatch.setattr(
        automation, "heartbeat", lambda row: beats.append(real(row)) or beats[-1]
    )
    monkeypatch.setattr(admin_cli, "HEARTBEAT_SECONDS", 5)
    code, documents = watch(admin, request_id, secret, "--timeout", "12")
    assert code == 7, documents
    *polls, last = documents
    assert polls and all(not item["final"] and item["ok"] for item in polls)
    assert last["final"] and not last["ok"]
    assert last["error"]["code"] == "watch_timeout"
    assert last["result"]["state"] == "queued"
    assert beats and all(beats)
    [logged] = [
        getattr(record, STRUCTURED_EXTRA_FIELD)
        for record in caplog.records
        if getattr(record, STRUCTURED_EXTRA_FIELD, {}).get("timeout")
        == "automation_watch"
    ]
    assert logged["limit_seconds"] == 12 and logged["elapsed_seconds"] >= 12
    assert logged["watched_command"] == "export status"
    assert logged["subject_id"] == UUID(request_id)


def test_a_session_revoked_during_a_watch_stops_it_with_exit_5(
    admin, http_scenario, monkeypatch
):
    """Each poll admits again: a revocation between polls ends the watch."""
    secret, request_id = staged(admin, http_scenario)
    row = AutomationSession.objects.get(secret_digest=automation.secret_digest(secret))

    def revoke(seconds):
        """The Administrator revokes the session in the portal meanwhile."""
        if AutomationSession.objects.get(pk=row.pk).revoked_at is None:
            actor = current_principal(admin.service.store, row.principal_id)
            automation.revoke(row.pk, actor, reason="revoked_by_owner")

    monkeypatch.setattr(
        admin_cli, "time", SimpleNamespace(monotonic=time.monotonic, sleep=revoke)
    )
    code, documents = watch(admin, request_id, secret)
    assert code == 5, documents
    assert documents[0]["final"] is False and documents[0]["ok"]
    assert documents[-1]["error"]["code"] == "session_ended"


def test_ctrl_c_ends_a_watch_with_the_last_state(admin, http_scenario, monkeypatch):
    """No traceback: a final document, exit 7, and the command session closed."""
    secret, request_id = staged(admin, http_scenario)

    def interrupted(seconds):
        """The operator presses Ctrl-C while the watch waits."""
        raise KeyboardInterrupt

    monkeypatch.setattr(
        admin_cli, "time", SimpleNamespace(monotonic=time.monotonic, sleep=interrupted)
    )
    code, documents = watch(admin, request_id, secret)
    assert code == 7, documents
    last = documents[-1]
    assert last["final"] and last["error"]["code"] == "watch_interrupted"
    assert last["result"]["state"] == "queued"
    row = AutomationSession.objects.get(secret_digest=automation.secret_digest(secret))
    commands = PortalSession.objects.filter(
        pk__in=AutomationLogin.objects.filter(automation_session=row).values(
            "portal_session_id"
        )
    )
    assert commands and all(command.revoked_at is not None for command in commands)
