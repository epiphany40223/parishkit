"""The order of the Family form's pages (#1063), through the real installer.

Pages and emails reviews and applies it on a draft; the form then follows it.
Once the campaign is live, Python's admission and SQL's campaign pointer guard
each refuse a change on their own.
"""

import re
from uuid import uuid4

import pytest
from django.db import DatabaseError
from django.urls import reverse

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.request_patch import build_candidate
from parishkit.stewardship.campaigns import admission
from parishkit.stewardship.campaigns.family_pages import BUILT_IN, KEY, page_order
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.responses.inputs import definition_digest

from .auth_builders import signed_in
from .campaign_builders import change, command
from .test_campaign_views_postgresql import apply, post
from .test_parish_views_postgresql import token
from .test_share_views_postgresql import setup as financial_draft

pytestmark = pytest.mark.django_db(transaction=True)

OWN = ["closing", "people", "financial", "additional"]
PATH = "/admin/campaign/content/order/"


def values_of(row):
    """The campaign's applied values, read again."""
    row.refresh_from_db()
    return row.active_configuration.values


def listed(browser):
    """The Family pages list: each row's page, and the whole page's text."""
    text = browser.get(reverse("admin:content_catalog")).content.decode()
    return re.findall(r'data-page="(\w+)"', text), text


def review(browser, store, order, **extra):
    """Post the list's Save with the pages in ``order``."""
    data = {
        "action": "preview",
        "base_digest": store.active().digest,
        "page": list(order),
    }
    return post(browser, PATH, data | extra)


def test_an_order_is_saved_followed_and_then_locked(auth_service, google, monkeypatch):
    """Save changes the form's order and digest, the usual order brings both
    back with no value left, and a live campaign's order is locked twice."""
    store = auth_service.store
    row, _, _ = financial_draft(store)
    browser, _ = signed_in()
    before = values_of(row)
    digest = definition_digest(before)
    assert KEY not in before
    assert listed(browser)[0] == ["welcome", *BUILT_IN, "review", "thank_you"]

    # What isn't the whole list, or changes nothing, is refused.
    requests = ConfigurationChangeRequest.objects.count()
    for order in (OWN[:3], [*OWN, "closing"], [*OWN[:3], "own-1"]):
        refused = review(browser, store, order)
        assert refused.status_code == 400
        assert "isn't complete" in refused.json()["refusal"]["message"]
    assert b"already in this order" in review(browser, store, BUILT_IN).content
    assert review(browser, store, OWN, base_digest="0" * 64).status_code == 409
    assert review(browser, store, OWN, titles="x").status_code == 400
    assert ConfigurationChangeRequest.objects.count() == requests

    preview = review(browser, store, OWN)
    names = re.findall(r"<li>([^<]+?) *<", preview.content.decode())
    assert [name.strip() for name in names[7:10]] == [
        "Welcome",
        "Closing page",
        "Family information and people",
    ]
    response = post(browser, PATH, {"action": "confirm", "preview": token(preview)})
    apply(store, response)
    status = browser.get(response["Location"]).content.decode()
    assert f'<a href="{reverse("admin:content_catalog")}">' in status
    assert values_of(row) == before | {KEY: {"order": OWN}}
    assert page_order(values_of(row)) == tuple(OWN)
    assert definition_digest(values_of(row)) != digest
    pages, text = listed(browser)
    assert pages == ["welcome", *OWN, "review", "thank_you"]
    assert "data-page-position" in text

    preview = review(browser, store, BUILT_IN)
    apply(
        store,
        post(browser, PATH, {"action": "confirm", "preview": token(preview)}),
    )
    assert values_of(row) == before
    assert definition_digest(before) == digest

    # A review signed before go-live is refused after it, as is a new one.
    signed = token(review(browser, store, OWN))
    command(row, uuid4(), Action.ACTIVATE)
    assert values_of(row) == before and row.structural_locked
    late = post(browser, PATH, {"action": "confirm", "preview": signed})
    assert late.status_code == 409
    assert b"can no longer change" in review(browser, store, OWN).content
    pages, text = listed(browser)
    assert pages == ["welcome", *BUILT_IN, "review", "thank_you"]
    assert "The order is locked" in text and "data-page-position" not in text

    # Beyond the page: Python's admission refuses it, and so does SQL alone.
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(row.pk),
            "values": {KEY: {"order": OWN}},
        }
    ]
    made = build_candidate(store.active(), patch, candidate_id=uuid4())
    with pytest.raises(ConfigError, match="structural settings are locked"):
        admission.validate_installation(made.candidate.document())
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    with pytest.raises(DatabaseError, match="Live structural settings are locked"):
        change(store, store.active(), uuid4(), patch)
    assert values_of(row) == before
