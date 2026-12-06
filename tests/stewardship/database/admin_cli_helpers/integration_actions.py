"""Helpers shared from ``test_admin_integration_actions_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from datetime import timedelta
from uuid import uuid4

from django.utils import timezone

from parishkit.stewardship.accounts.secret_requests import stage_secret_request


def staged(row):
    """Stage a synthetic ParishSoft key change (no key); return its id."""
    request_id = uuid4()
    stage_secret_request(
        request_id=request_id,
        target="parishsoft",
        staging_reference=uuid4(),
        actor_id=row.principal_id,
        reauthenticated_at=timezone.now() - timedelta(minutes=1),
        expires_at=timezone.now() + timedelta(minutes=10),
        expected_fingerprint="a" * 64,
        correlation_id=uuid4(),
    )
    return request_id
