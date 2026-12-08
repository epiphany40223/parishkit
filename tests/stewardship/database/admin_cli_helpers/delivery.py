"""Helpers shared from ``test_admin_delivery_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes. The
``delivery`` commands themselves are retired; their pages' tests share
these.
"""

NOTE = "private-evidence-marker from the provider console"


def credentials():
    """The Family's code and link rows a retry must never change (hard rule)."""
    from parishkit.stewardship.campaigns.credential_models import (
        FamilyAccessToken,
        FamilyCampaign,
    )

    return (
        list(FamilyCampaign.objects.values_list("pk", "code_ciphertext")),
        list(
            FamilyAccessToken.objects.order_by("pk").values_list(
                "pk", "generation_id", "destroyed_at"
            )
        ),
    )
