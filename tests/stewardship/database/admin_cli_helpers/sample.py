"""Helpers shared from ``test_admin_test_sample_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import contextlib
import io
import json

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.deployment import ServiceRole

from ..test_background_grants_postgresql import task_login
from .status import without_web_runtimes


def runner(service, monkeypatch):
    """Run admin commands in this process over ``service``; ``run`` answers prompts.

    ``run(*argv, secret, answer=b"")`` returns ``(exit code, document,
    standard error)``; ``answer`` follows the preamble on standard input.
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
        )

    monkeypatch.setattr(admin_cli, "ADMISSION", admitted)

    def run(*argv, secret, answer=b""):
        """One command as the wrapper runs it, on the restricted web login."""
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
