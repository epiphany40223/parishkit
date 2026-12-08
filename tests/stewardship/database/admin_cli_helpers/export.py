"""Helpers shared from ``test_admin_export_cli_postgresql.py`` (#2780).

Moved so other test files no longer import from an Admin command line test
file that the command line retirement changes; ``export download``'s
streaming helpers went with the command (#2780: the export's page saves the
file through ``pk-admin post --out``).
"""

from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.policy import current_principal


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
