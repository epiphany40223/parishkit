"""Helpers shared from ``test_admin_status_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import contextlib
import io
import json

import pytest

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from ..automation_builders import paired
from ..test_background_grants_postgresql import task_login


def runner(service, monkeypatch):
    """Run admin commands in this process over ``service``'s store and Valkey.

    Process admission is replaced by the test's own assembly; the returned
    ``run(*argv, secret=...)`` gives ``(exit code, documents)``.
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

    def run(*argv, secret, answer=b"", stderr=None):
        """One command as the wrapper runs it, on the restricted web login.

        The command process assembles no web runtimes, so none is visible
        while it runs: a read that reached for one would fail here as it
        would in the container. ``answer`` follows the preamble on standard
        input, as a prompt's typed line does; ``stderr`` collects the
        prompt's text when given.
        """
        out = io.StringIO()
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
                stderr=io.StringIO() if stderr is None else stderr,
            )
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    run.service = service
    return run


@pytest.fixture
def admin(auth_service, monkeypatch):
    """Run admin commands in this process; returns (code, documents)."""
    return runner(auth_service, monkeypatch)


@contextlib.contextmanager
def without_web_runtimes():
    """Hide the web's request runtimes, which the per-page commands never
    have; the generic interface's adapter installs its own."""
    from django.test import override_settings

    with override_settings(
        STEWARDSHIP_AUTH_RUNTIME=None,
        STEWARDSHIP_FAMILY_RUNTIME=None,
        STEWARDSHIP_HEALTH_RUNTIME=None,
    ):
        yield


def session(admin, **options):
    """An approved automation session; returns its secret."""
    _, secret, _ = paired(admin.service, **options)
    return secret


def views(event_type):
    """How many view events of this type have been recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()


def one(admin, *argv, secret):
    """A command that prints exactly one document; returns (code, document)."""
    code, documents = admin(*argv, secret=secret)
    assert len(documents) == 1, documents
    return code, documents[0]
