"""Helpers shared from ``test_admin_delivery_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import json

import pytest

from .task_retry import runner

NOTE = "private-evidence-marker from the provider console"


@pytest.fixture
def admin(auth_service, monkeypatch):
    """Commands over the shared authentication service."""
    return runner(auth_service, monkeypatch)


def private(document):
    """Whether a document carries a recipient, a DUID or the evidence note."""
    text = json.dumps(document)
    return "@" in text or "family_duid" in text or "private-evidence" in text


def resolve(admin, secret, message, action, key, *, version=None):
    """``delivery resolve`` with the evidence note inline."""
    return admin(
        "delivery",
        "resolve",
        str(message.pk),
        "--action",
        action,
        "--expected-version",
        str(version or message.version),
        "--note",
        NOTE,
        "--request-key",
        str(key),
        secret=secret,
    )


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
