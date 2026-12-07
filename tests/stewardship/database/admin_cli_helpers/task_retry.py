"""Helpers shared from ``test_admin_task_retry_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import contextlib
import io
import json

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.deployment import ServiceRole

from ..automation_builders import pairing, start
from ..test_background_grants_postgresql import task_login
from .status import without_web_runtimes


def runner(service, monkeypatch, family_keys=None):
    """Run admin commands in this process over ``service``.

    ``run(*argv, secret)`` returns ``(exit code, document, standard error)``
    for a command that prints exactly one document. ``family_keys`` stands
    in for ``admin_cli.load_keyrings`` of ``FAMILY_KEYRINGS``, the only
    keyrings a delivery retry loads (None: this process has none).
    """
    monkeypatch.setattr(
        "parishkit.stewardship.observability.configure_logging", lambda: None
    )
    monkeypatch.setattr(
        "parishkit.stewardship.deployment.load_deployment", lambda path: object()
    )

    @contextlib.contextmanager
    def admitted(configuration):
        """The test's Django and Valkey stand in for the web's own assembly."""
        yield admin_cli.AdminRuntime(
            store=service.store,
            pairing=automation.PairingStore(
                service.limiter.client, service.limiter.namespace
            ),
            public_origin="https://campaign.example.org",
            setup_complete=service.setup_complete,
            keyrings=None if family_keys is None else keyrings,
        )

    def keyrings(names):
        """The Family retry's keyrings, and only those."""
        assert tuple(names) == admin_cli.FAMILY_KEYRINGS, names
        return family_keys()

    monkeypatch.setattr(admin_cli, "ADMISSION", admitted)

    def run(*argv, secret, answer=b""):
        """One command as the wrapper runs it, on the restricted web login.

        ``answer`` follows the preamble on standard input: a prompt's typed
        line, or a ``-`` input.
        """
        out, err = io.StringIO(), io.StringIO()
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            without_web_runtimes(),
        ):
            code = admin_cli.main(
                [*argv, "--config", "web.yaml", "--session-stdin"],
                stdin=io.BytesIO(
                    f"pk-admin-session/1 {secret} {'a' * 64}\n".encode() + answer
                ),
                stdout=out,
                stderr=err,
            )
        [document] = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, document, err.getvalue()

    run.service = service
    return run


def approved_by_browser(service):
    """A full-scope session approved from the one signed-in browser session.

    The export scenario's policy has its own Administrator record, so the
    approval uses the browser's session directly rather than an address.
    """
    from django.db import transaction

    from parishkit.stewardship.accounts.models import PortalSession

    secret, code = start(service)
    portal = PortalSession.objects.get(revoked_at__isnull=True)
    principal = current_principal(service.store, portal.principal_id)
    with transaction.atomic():
        automation.approve(
            principal, portal, pairing(service).request(code), scope="full", days=30
        )
    return secret
