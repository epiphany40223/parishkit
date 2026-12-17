"""The Thank You page's confirmation email line comes from the submit reply (#3092).

The rest of the recap (the pledge and the Ministries joined) is drawn by
``family-v1.js`` from the answers the tab sent; the browser tests in
``browser/test_family_thank_you.py`` cover it. These tests need no database.
"""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from django.test import RequestFactory

from parishkit.stewardship.responses import receipts, views
from parishkit.stewardship.responses.submission import SubmissionResult

FROM = {"name": "Sample Parish Stewardship", "address": "stewardship@example.org"}


def _integrations(monkeypatch, settings):
    """Answer the applied email settings query with ``settings`` (or none)."""
    rows = SimpleNamespace(
        values_list=lambda *args, **kwargs: SimpleNamespace(first=lambda: settings)
    )
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda **kwargs: rows))
    monkeypatch.setattr(receipts, "AppliedIntegration", fake)
    monkeypatch.setattr(
        receipts, "configured_sender_name", lambda configuration_id: FROM["name"]
    )


def test_a_queued_receipt_names_its_configured_from(monkeypatch):
    _integrations(
        monkeypatch, {"sender": FROM["address"], "reply_to": "office@example.org"}
    )
    queued = SimpleNamespace(disposition="queued")
    assert receipts.receipt_sender(queued, 1) == FROM | {"held": False}


def test_a_paused_delivery_marks_the_receipt_held(monkeypatch):
    """A receipt queued while delivery is paused waits for resume: the page
    then says it will be sent, not that it is on its way."""
    _integrations(monkeypatch, {"sender": FROM["address"]})
    queued = SimpleNamespace(disposition="queued")
    assert receipts.receipt_sender(queued, 1, held=True) == FROM | {"held": True}


@pytest.mark.parametrize(
    ("disposition", "settings"),
    [
        # No deliverable Family-head address: no receipt, so no email line.
        ("no_deliverable_recipient", {"sender": FROM["address"]}),
        # No outgoing mail is configured to send the queued receipt.
        ("queued", None),
        ("queued", {"reply_to": "office@example.org"}),
    ],
)
def test_no_from_when_no_receipt_is_sent(monkeypatch, disposition, settings):
    _integrations(monkeypatch, settings)
    receipt = SimpleNamespace(disposition=disposition)
    assert receipts.receipt_sender(receipt, 1) is None


@pytest.mark.parametrize("confirmation", [FROM, None])
def test_the_accepted_reply_carries_the_confirmation_from(monkeypatch, confirmation):
    """Production and Testing reply alike: only ``accepted`` and the From (or
    null), never the answers, the recipients or the Family's addresses."""
    calls = []

    def submit_family(request, service, *, baseline_id, payload, card_answers):
        calls.append(payload)
        return SubmissionResult(submission=object(), confirmation=confirmation)

    monkeypatch.setattr(views, "submit_family", submit_family)
    monkeypatch.setattr(views, "runtime", lambda: None)
    monkeypatch.setattr(views, "work_transaction", nullcontext)
    body = {
        "baseline": "00000000-0000-4000-8000-000000000001",
        "answers": {"members": {}},
    }
    request = RequestFactory().post(
        "/family/submit", json.dumps(body), content_type="application/json"
    )
    response = views.submit(request)
    assert response.status_code == 200
    assert json.loads(response.content) == {
        "accepted": True,
        "confirmation": confirmation,
    }
    assert calls == [{"members": {}}]
