"""``campaign shares``: Share options' read.

Process admission is replaced by the test's own Django assembly; everything
after it is the real command line on the restricted web login. The command
reads Share options through the page's own pieces, so its values match the
page's. Parish settings, Ministries and Parish logos are read with
``pk-admin get`` (#2780; test_admin_generic_settings_postgresql.py).
"""

from uuid import uuid4

import pytest

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.lifecycle import Action

from ..test_source_corpus import source
from .admin_cli_helpers.content import as_staff
from .admin_cli_helpers.report_email import revoke
from .admin_cli_helpers.sample import runner
from .admin_cli_helpers.settings import shares_draft
from .automation_builders import paired
from .campaign_builders import add_draft, command
from .test_source_families_postgresql import (
    publish,
    source_singletons,  # noqa: F401
)

pytestmark = pytest.mark.django_db(transaction=True)
READS = [("campaign", "shares")]


@pytest.fixture
def admin(auth_service, google, monkeypatch):
    """Commands over the authentication service the pages run on."""
    return runner(auth_service, monkeypatch)


def read(admin, secret, *argv):
    """Run one read and return its result, which must succeed."""
    code, document, _ = admin(*argv, secret=secret)
    assert code == 0, document
    return document["result"]


def test_campaign_shares_of_a_draft_then_a_live_campaign(admin):
    """A draft's options are editable; once activated they still read, with
    ``editable`` false, where the page refuses to open."""
    store = admin.service.store
    row, options = shares_draft(store)
    _, reader, _ = paired(admin.service, scope="read-only")
    events = AuditEvent.objects.count()
    result = read(admin, reader, "campaign", "shares")
    assert result == {
        "version": store.active().digest,
        "campaign_id": str(row.pk),
        "editable": True,
        "short_names_editable": True,
        "financial": True,
        "options": [
            {
                "id": item["id"],
                "name": item["label"],
                "short_name": item.get("short_label", ""),
                "free_text": item["free_text"],
            }
            for item in options
        ],
    }
    assert AuditEvent.objects.count() == events

    command(row, uuid4(), Action.ACTIVATE)
    result = read(admin, reader, "campaign", "shares", "--campaign", str(row.pk))
    assert result["campaign_id"] == str(row.pk)
    assert not result["editable"] and result["financial"]
    # A live campaign's short labels can still change (#1569).
    assert result["short_names_editable"]
    assert [item["id"] for item in result["options"]] == [
        item["id"] for item in options
    ]


def test_campaign_shares_without_the_financial_module(admin):
    """A census-only draft has no Share options to edit."""
    store = admin.service.store
    add_draft(store, store.active(), uuid4())
    _, secret, _ = paired(admin.service)
    result = read(admin, secret, "campaign", "shares")
    assert not result["editable"] and not result["financial"]
    assert not result["short_names_editable"]


@pytest.mark.parametrize("current", [False, True])
def test_campaign_shares_of_no_campaign_is_not_available(admin, current):
    """No current campaign, or an unknown one, is not available."""
    argv = ["campaign", "shares"]
    if current:
        shares_draft(admin.service.store)
        argv += ["--campaign", str(uuid4())]
    _, secret, _ = paired(admin.service)
    code, document, _ = admin(*argv, secret=secret)
    assert code == 1 and document["error"]["code"] == "not_available", document
    assert "result" not in document


@pytest.mark.parametrize("argv", READS)
def test_a_reader_who_is_not_an_administrator_is_denied(admin, monkeypatch, argv):
    """Staff cannot read the configuration pages: denied, nothing printed."""
    publish(source())
    shares_draft(admin.service.store)
    _, secret, _ = paired(admin.service)
    as_staff(monkeypatch)
    code, document, _ = admin(*argv, secret=secret)
    assert code == 1 and document["error"]["code"] == "denied", document
    assert "result" not in document


@pytest.mark.parametrize("argv", READS)
def test_an_ended_session_reads_nothing(admin, argv):
    """A revoked session is exit 5, and nothing is printed."""
    publish(source())
    shares_draft(admin.service.store)
    _, secret, _ = paired(admin.service)
    revoke(admin.service, secret)
    code, document, _ = admin(*argv, secret=secret)
    assert code == 5 and document["error"]["code"] == "session_ended", document
    assert "result" not in document


def test_an_ended_session_outranks_no_campaign(admin):
    """With no current campaign an ended session is still exit 5: the session
    is rechecked before the refusal is reported."""
    _, secret, _ = paired(admin.service)
    revoke(admin.service, secret)
    code, document, _ = admin("campaign", "shares", secret=secret)
    assert code == 5 and document["error"]["code"] == "session_ended", document
