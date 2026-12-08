"""Helpers shared from the retired ``test_admin_logs_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import io
import json

from parishkit.stewardship import admin_cli
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.deployment import ServiceRole

from ..test_background_grants_postgresql import task_login
from .status import without_web_runtimes


def counted(event_type):
    """The ``count`` of each recorded event of this type, oldest first."""
    return [
        context["count"]
        for context in AuditContext.objects.filter(event__event_type=event_type)
        .order_by("event__created_at", "event__id")
        .values_list("context", flat=True)
    ]


def stream(admin, *argv, secret):
    """A streaming command: (exit code, standard output bytes, its document).

    The document is the one line on standard error (logging is off in
    these tests); standard output holds the file alone.
    """
    raw, err = io.BytesIO(), io.StringIO()
    stdout = io.TextIOWrapper(raw, encoding="utf-8")
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        without_web_runtimes(),
    ):
        code = admin_cli.main(
            [*argv, "--config", "web.yaml", "--session-stdin"],
            stdin=io.BytesIO(f"pk-admin-session/1 {secret} {'a' * 64}\n".encode()),
            stdout=stdout,
            stderr=err,
        )
    stdout.flush()
    [document] = [json.loads(line) for line in err.getvalue().splitlines()]
    return code, raw.getvalue(), document
