"""The submit reply that the Thank You page is drawn from.

It says nothing of the confirmation email (#4165) and has no recap of the
response (#3627), even for a Submit put onto a newer form (#3371), whose reply
carries only the lines for what could not be kept (``notes``).
``family-v1.js`` draws the page; the browser tests in
``browser/test_family_thank_you.py`` cover it. These tests need no database.
"""

import json
from contextlib import nullcontext
from dataclasses import fields

import pytest
from django.test import RequestFactory

from parishkit.stewardship.responses import views
from parishkit.stewardship.responses.submission import SubmissionResult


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


def test_an_ordinary_reply_only_says_accepted(monkeypatch):
    """Production and Testing reply alike: only ``accepted``, never the answers,
    a recap, or anything of the confirmation email or an address."""
    result = SubmissionResult(submission=object())
    status, reply, calls = _submit(monkeypatch, result)
    assert status == 200
    assert reply == {"accepted": True}
    assert calls == [{"members": {}}]


def test_the_reply_names_what_a_rebase_could_not_keep(monkeypatch):
    """A Submit put onto a newer form (#3371) that could not keep an answer
    says so, a line each, for the Thank You page's warning notice."""
    result = SubmissionResult(submission=object(), notes=("A line.",))
    status, reply, _calls = _submit(monkeypatch, result)
    assert status == 200
    assert reply == {"accepted": True, "notes": ["A line."]}


def test_a_submission_result_has_no_recap_and_no_email():
    """A Submit put onto a newer form (#3371) no longer says what was stored
    (#3627), nor any Submit who the confirmation email comes from (#4165): the
    result, and so the reply, has nothing to carry them."""
    names = {field.name for field in fields(SubmissionResult)}
    assert not {"recap", "confirmation"} & names


@pytest.mark.parametrize("told", [True, False])
def test_unsaved_ministries_still_reach_the_page(monkeypatch, told):
    """The "not saved" Ministry notice (#3307) keeps its reply fields."""
    recorded = []

    def record(request, error, *, route):
        recorded.append((error, route))
        return told

    monkeypatch.setattr(views, "record_submit_failure", record)
    refusal = RuntimeError("refused")
    result = SubmissionResult(submission=object(), ministry_refusal=refusal)
    status, reply, _calls = _submit(monkeypatch, result)
    assert status == 200
    assert reply == {"accepted": True, "unsaved": "ministry", "told": told}
    assert recorded == [(refusal, views.MINISTRY_ROUTE)]
