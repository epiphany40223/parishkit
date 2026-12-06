"""Helpers shared from ``test_admin_census_resolve_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.responses.models import ProposedChange


def rows():
    """The scenario's By-hand address change and automatic name change."""
    found = {row.field: row for row in ProposedChange.objects.all()}
    return found["home_address"], found["first_name"]


def count(event_type):
    """How many events of ``event_type`` have been recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()
