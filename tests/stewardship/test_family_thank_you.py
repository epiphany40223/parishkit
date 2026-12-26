"""The Thank You page's confirmation email line comes from the submit reply (#3092).

The page has no recap of the response (#3627): the reply carries none, even for
a Submit put onto a newer form (#3371), whose reply carries only the lines for
what could not be kept (``notes``). ``family-v1.js`` draws the page; the
browser tests in ``browser/test_family_thank_you.py`` cover it. These tests need
no database.
"""

import json
from contextlib import nullcontext
from dataclasses import fields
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


def _submit(monkeypatch, result):
    """POST a Submit to the view, whose ``submit_family`` returns ``result``.

    Returns the reply's status and JSON body, and the answers it was given.
    """
    calls = []

    def submit_family(request, service, *, baseline_id, payload, card_answers):
        calls.append(payload)
        return result

    monkeypatch.setattr(views, "submit_family", submit_family)
    monkeypatch.setattr(views, "runtime", lambda: None)
    monkeypatch.setattr(views.FamilyWaits, "transaction", nullcontext)
    body = {
        "baseline": "00000000-0000-4000-8000-000000000001",
        "answers": {"members": {}},
    }
    request = RequestFactory().post(
        "/family/submit", json.dumps(body), content_type="application/json"
    )
    response = views.submit(request)
    return response.status_code, json.loads(response.content), calls


@pytest.mark.parametrize("confirmation", [FROM, None])
def test_the_accepted_reply_carries_the_confirmation_from(monkeypatch, confirmation):
    """Production and Testing reply alike: only ``accepted`` and the From (or
    null), never the answers, a recap, the recipients or the Family's
    addresses."""
    result = SubmissionResult(submission=object(), confirmation=confirmation)
    status, reply, calls = _submit(monkeypatch, result)
    assert status == 200
    assert reply == {"accepted": True, "confirmation": confirmation}
    assert calls == [{"members": {}}]


def test_the_reply_names_what_a_rebase_could_not_keep(monkeypatch):
    """A Submit put onto a newer form (#3371) that could not keep an answer
    says so, a line each, for the Thank You page's warning notice."""
    result = SubmissionResult(
        submission=object(), confirmation=FROM, notes=("A line.",)
    )
    status, reply, _calls = _submit(monkeypatch, result)
    assert status == 200
    assert reply == {"accepted": True, "confirmation": FROM, "notes": ["A line."]}


def test_a_submission_result_has_no_recap():
    """A Submit put onto a newer form (#3371) no longer says what was stored
    (#3627): the result, and so the reply, has nothing to carry it."""
    assert "recap" not in {field.name for field in fields(SubmissionResult)}


@pytest.mark.parametrize("told", [True, False])
def test_unsaved_ministries_still_reach_the_page(monkeypatch, told):
    """The "not saved" Ministry notice (#3307) keeps its reply fields, beside
    the email line's From, and no recap."""
    recorded = []

    def record(request, error, *, route):
        recorded.append((error, route))
        return told

    monkeypatch.setattr(views, "record_submit_failure", record)
    refusal = RuntimeError("refused")
    result = SubmissionResult(
        submission=object(), confirmation=FROM, ministry_refusal=refusal
    )
    status, reply, _calls = _submit(monkeypatch, result)
    assert status == 200
    assert reply == {
        "accepted": True,
        "confirmation": FROM,
        "unsaved": "ministry",
        "told": told,
    }
    assert recorded == [(refusal, views.MINISTRY_ROUTE)]
