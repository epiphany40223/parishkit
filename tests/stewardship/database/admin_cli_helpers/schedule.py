"""Helpers shared from ``test_admin_schedule_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import io
import json

import pytest

from parishkit.stewardship import admin_cli
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from ..test_background_grants_postgresql import task_login
from .status import runner, without_web_runtimes

EVENT = "admin_cmd_schedule_confirm"


@pytest.fixture
def admin(auth_service, monkeypatch):
    """Run admin commands in this process; ``admin(*argv, secret, stdin)``.

    ``stdin`` is what the wrapper forwards after the preamble for a ``-``
    input. Returns ``(exit code, documents)``.
    """
    base = runner(auth_service, monkeypatch)

    def run(*argv, secret, stdin=b""):
        """One command as the wrapper runs it, on the restricted web login."""
        out = io.StringIO()
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            without_web_runtimes(),
        ):
            code = admin_cli.main(
                [*argv, "--config", "web.yaml", "--session-stdin"],
                stdin=io.BytesIO(
                    f"pk-admin-session/1 {secret} {'a' * 64}\n".encode() + stdin
                ),
                stdout=out,
                stderr=io.StringIO(),
            )
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    run.service = base.service
    return run


def one(admin, *argv, secret, stdin=b""):
    """A command that prints exactly one document; returns (code, document)."""
    code, documents = admin(*argv, secret=secret, stdin=stdin)
    assert len(documents) == 1, documents
    return code, documents[0]


def reminder_id(store, campaign):
    """The saved reminder schedule's id."""
    return next(
        row["id"]
        for row in store.active().document()["sections"]["schedules"]
        if row["values"]["kind"] == "reminder"
        and row["values"]["campaign_id"] == str(campaign.pk)
    )


def preview(admin, secret, document, *, version=None, campaign=None):
    """``schedule preview`` of ``document`` against the applied version."""
    argv = [
        "schedule",
        "preview",
        "--expected-version",
        version or admin.service.store.active().digest,
        "--changes",
        "-",
    ]
    if campaign is not None:
        argv += ["--campaign", campaign]
    return one(admin, *argv, secret=secret, stdin=json.dumps(document).encode())


def confirm(admin, secret, token, *, campaign=None):
    """``schedule confirm`` with the token on standard input."""
    argv = ["schedule", "confirm", "--token", "-"]
    if campaign is not None:
        argv += ["--campaign", campaign]
    return one(admin, *argv, secret=secret, stdin=token.encode() + b"\n")


def later(store, campaign):
    """A change moving the reminder to 10:30 on its own day."""
    return {"schedules": [{"id": reminder_id(store, campaign), "time": "10:30:00"}]}


def events():
    """The command events recorded so far."""
    return list(AuditEvent.objects.filter(event_type=EVENT))
