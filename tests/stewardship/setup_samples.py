"""Synthetic first setup values, drafts and stepper for tests."""

import json
from types import SimpleNamespace
from uuid import uuid4

from parishkit.stewardship.accounts.integration_candidates import GOOGLE_TOKEN_URI
from parishkit.stewardship.accounts.setup_policy import SetupState
from parishkit.stewardship.accounts.setup_wizard import build

VALUES = {
    "parish": {
        "name": "Sample Parish",
        "website": "https://parish.example.org/",
        "timezone": "America/New_York",
        "phone": "+12125551234",
        "online_giving_url": "",
    },
    "access": {
        "staff_addresses": ["staff@example.net"],
        "ministry_addresses": ["chair@example.net"],
        "admin_addresses": ["another@example.net"],
    },
    "mail": {
        "delegated_email": "mail@example.org",
        "sender": "mail@example.org",
        "sender_name": "St. Example Stewardship",
        "reply_to": "office@example.org",
    },
    "slack": {"enabled": False, "channel_id": ""},
    "testing": {"testing_recipient": "testing@example.org"},
}


def draft(
    sections=None,
    *,
    state=SetupState.COLLECTING,
    checked=False,
):
    """A detached stand-in carrying only what the stepper reads.

    ``checked`` is whether the parish data check of the current connection
    is ready (#2201).
    """
    return SimpleNamespace(
        status=SimpleNamespace(state=state, attempt_id=uuid4(), version=3),
        sections=sections or {},
        source_checked=checked,
    )


def wizard(current, *, slack=False, tests=frozenset()):
    """The stepper of an otherwise complete draft on ``current``."""
    sections = VALUES | {
        "branding": {"bundle_id": str(uuid4())},
        "slack": {"enabled": slack, "channel_id": "C0123456789" if slack else ""},
    }
    credentials = {"parishsoft": True, "google_workspace": True, "slack": True}
    return build(
        draft(sections, checked=True),
        current,
        credentials=credentials,
        tests=tests,
    )


def account(**overrides):
    """Synthetic service-account shape; key parsing is independently exercised."""
    return json.dumps(
        {
            "type": "service_account",
            "private_key": "synthetic-private-value",
            "client_email": "service@example.iam.gserviceaccount.com",
            "client_id": "123456789",
            "token_uri": GOOGLE_TOKEN_URI,
            **overrides,
        }
    ).encode()
