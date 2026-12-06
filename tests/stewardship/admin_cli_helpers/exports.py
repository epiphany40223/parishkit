"""Helpers shared from ``test_admin_exports.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from uuid import UUID

from parishkit.stewardship import admin_exports

EXPORT = UUID("00000000-0000-4000-8000-000000000031")


CAMPAIGN = UUID("00000000-0000-4000-8000-000000000032")


CREATED = "2054-10-05T14:00:00+00:00"


def status(state, expires_at=None):
    """``export_state``'s status for the export, in ``state``."""
    return {
        "id": str(EXPORT),
        "campaign_id": str(CAMPAIGN),
        "report": "participation",
        "format": "csv",
        "state": state,
        "created_at": CREATED,
        "expires_at": expires_at,
    }


def queued():
    """An export the worker has not run yet: no file, Cancel offered."""
    return admin_exports.export_model(status("queued"), None, mutable=True)
