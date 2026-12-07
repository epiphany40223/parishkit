"""Helpers shared from ``test_admin_settings_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from uuid import uuid4

from parishkit.stewardship.accounts.share_forms import default_share_options
from parishkit.stewardship.campaigns.models import Campaign

from ...campaign_factory import campaign, financial
from ..campaign_builders import add_draft


def shares_draft(store):
    """A real applied current draft with the financial module and options."""
    options = default_share_options()
    result, _, _ = add_draft(
        store,
        store.active(),
        uuid4(),
        campaign(modules=["financial"], financial=financial(), share_options=options),
    )
    assert result.state == "applied"
    return Campaign.objects.get(), options
