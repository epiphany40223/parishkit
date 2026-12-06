"""Helpers shared from ``test_admin_export_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import io
import json

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.deployment import ServiceRole

from ..test_background_grants_postgresql import task_login
from .status import without_web_runtimes


def stream(*argv, secret):
    """``export download --stream``: (exit code, standard output bytes, document).

    The document is the one line on standard error; standard output holds
    the file alone.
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
    [document] = [
        json.loads(line) for line in err.getvalue().splitlines() if '"schema"' in line
    ]
    return code, raw.getvalue(), document


def download(export_id, secret):
    """``export download EXPORT_ID --stream`` for this session."""
    return stream("export", "download", str(export_id), "--stream", secret=secret)


def read_only_session(service):
    """A read-only session approved from the scenario's signed-in browser.

    As ``approved_by_browser``, whose approval this is with the lower scope.
    """
    from django.db import transaction

    from parishkit.stewardship.accounts.models import PortalSession

    from ..automation_builders import pairing, start

    secret, code = start(service, scope="read-only")
    portal = PortalSession.objects.get(revoked_at__isnull=True)
    principal = current_principal(service.store, portal.principal_id)
    with transaction.atomic():
        automation.approve(
            principal,
            portal,
            pairing(service).request(code),
            scope="read_only",
            days=30,
        )
    return secret
