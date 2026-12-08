"""The test email pages' signed reviews never hold the Testing recipient.

A review token is signed, not encrypted, so anyone holding it can read its
binding: the sample test (``campaign_mail.MailPreview``) and the
chosen-Family test (``campaign_family_test.FamilyTestPreview``) bind the
recipient by digest only. Moved from the retired ``test`` commands' tests
(#2780).
"""

from types import SimpleNamespace
from uuid import UUID

CAMPAIGN = UUID("00000000-0000-4000-8000-000000000001")
REVISION = UUID("00000000-0000-4000-8000-000000000003")
KEY = UUID("00000000-0000-4000-8000-00000000000f")


def test_the_sample_token_binds_the_recipient_by_digest():
    """The page's token is signed, not encrypted: it never holds the address."""
    import json

    from parishkit.stewardship.accounts.campaign_mail import (
        MailPreview,
        recipient_digest,
    )

    row = SimpleNamespace(
        requested_by_id=UUID(int=1),
        request_key=KEY,
        configuration_id=UUID(int=2),
        campaign_id=CAMPAIGN,
        template_id=UUID(int=3),
        fingerprint="f",
    )
    sample = SimpleNamespace(recipient=" Test@Example.org ")
    binding = MailPreview(row, sample, "digest").binding()
    assert "example.org" not in json.dumps(binding).lower()
    assert binding["recipient"] == recipient_digest("test@example.org")
    assert recipient_digest("other@example.org") != binding["recipient"]


def test_the_families_token_binds_the_recipient_by_digest():
    """The chosen-Family token is signed, not encrypted: no address in it."""
    import json

    from parishkit.stewardship.accounts.campaign_family_test import (
        FamilyTestPreview,
    )
    from parishkit.stewardship.accounts.campaign_mail import recipient_digest

    preview = FamilyTestPreview(
        campaign=SimpleNamespace(pk=CAMPAIGN, readiness_revision=1),
        template=SimpleNamespace(record_id=REVISION),
        configuration=SimpleNamespace(digest="d"),
        request_key=KEY,
        actor_id=UUID(int=1),
        epoch_id=None,
        families=(),
        in_progress=0,
        testing_recipient="test@example.org",
    )
    binding = preview.binding()
    assert "example.org" not in json.dumps(binding)
    assert binding["recipient"] == recipient_digest("test@example.org")
