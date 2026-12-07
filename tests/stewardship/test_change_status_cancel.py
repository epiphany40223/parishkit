"""Change status's Cancel this change, without a database (#2808).

The shared reason check, the page's markup (the kept button in the live
region, the complete server-rendered form and its dialog) and the view's
refusals, with the shared cancellation stubbed. The cancellation itself is
tested against PostgreSQL in ``test_change_status_cancel_postgresql.py``.
"""

import json
import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import reverse

from parishkit.stewardship.accounts import ministry_views
from parishkit.stewardship.campaigns import live_end_date
from parishkit.stewardship.storage import StaleRecordError

REQUEST = UUID(int=2808)
URL = reverse("admin:configuration_request_cancel", args=[REQUEST])
ACTOR = SimpleNamespace(identity=UUID(int=1))


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("Keep the date.", "Keep the date."),
        ("  padded \n", "padded"),
        ("x" * 1024,) * 2,
    ],
)
def test_a_reason_is_trimmed_and_kept(given, kept):
    """A reason keeps its words without the space around them."""
    assert live_end_date.cancel_reason(given) == kept


@pytest.mark.parametrize("given", [None, "", "   \n", "x" * 1025])
def test_a_blank_or_long_reason_is_refused(given):
    """Blank once trimmed, or longer than the abort journal's 1,024."""
    with pytest.raises(ValueError, match="at most 1024 characters"):
        live_end_date.cancel_reason(given)


def page(cancel=None, reason=None, state="validating"):
    """Change status as the view draws it, for ``cancel_offer``'s answer."""
    return render_to_string(
        "stewardship/configuration-request.html",
        {
            "receipt": SimpleNamespace(state=state, request_id=REQUEST),
            "cancel": cancel,
            "cancel_reason": reason,
            "cancel_limit": live_end_date.REASON_LIMIT,
            "cancel_limit_text": "1,024",
        },
    )


def region(html):
    """The live status region's markup."""
    return re.search(r"<section[^>]*data-live-status.*?</section>", html, re.S)[0]


def test_an_offer_draws_the_kept_button_and_the_complete_form():
    """The button is a kept element of the live region; the form, outside
    it, holds every field its post needs (the server-rendered form is the
    source of truth for automation), and its dialog is a destructive
    confirmation that waits for the reason and is not followed as a change.
    The kept element also holds the form as the template a poll copies out
    of the region, for a page that opened before the offer."""
    html = page("offer")
    live = region(html)
    button = re.search(r"<button[^>]*data-confirm-open[^>]*>", live)[0]
    assert 'type="button"' in button
    assert 'data-confirm-open="change-cancel-dialog"' in button
    assert 'name="request"' in button and f'value="{REQUEST}"' in button
    assert "Cancel this change" in live
    kept = live[live.index('data-live-keep="change-cancel"') :]
    template = re.search(
        r'<template data-live-mirror="change-cancel">(.*?)</template>', kept, re.S
    )[1]
    outside = html[html.index("</section>") :]
    target = re.search(
        r'<div data-live-mirror-target="change-cancel" data-live-mirror-enhance>'
        r"(.*)</div>\s*<p>",
        outside,
        re.S,
    )[1]
    assert target.startswith('<form id="change-cancel"')
    # The copy is the same form (only its CSRF token, absent here, differs).
    assert template == target
    form = re.search(r'<form id="change-cancel".*?</form>', target, re.S)[0]
    assert f'action="{URL}#change-status"' in form
    assert "data-require-complete" in form
    assert f'<input type="hidden" name="request" value="{REQUEST}">' in form
    reason = re.search(r"<textarea[^>]*>", form)[0]
    assert 'name="reason"' in reason and 'maxlength="1024"' in reason
    assert "required" in reason and "data-confirm-reset" in reason
    assert '<label for="change-cancel-reason">Reason (required)</label>' in form
    assert "At most 1,024 characters." in form
    # The errorlist the server's field refusal fills.
    assert 'class="errorlist" id="change-cancel-reason-error"' in form
    dialog = re.search(r"<dialog[^>]*>", form)[0]
    assert "data-confirm-no-follow" in dialog and "data-confirm-answer-page" in dialog
    assert 'data-confirm-fallback="change-cancel-done"' in dialog
    accept = re.search(r"<button[^>]*data-confirm-accept[^>]*>", form)[0]
    assert 'type="submit"' in accept and "button-danger" in accept
    assert 'aria-describedby="change-cancel-hint"' in accept
    assert "Cancel the change" in form and "Keep the change" in form
    assert "Cancel this end-date change?" in form


def test_a_recorded_cancellation_says_so_with_its_reason():
    """Once journaled, the region quotes the reason on the line the dialog
    focuses, and offers no Cancel; the reason is escaped."""
    html = page("recorded", reason="Keep <the> date")
    live = region(html)
    assert 'id="change-cancel-done" tabindex="-1"' in live
    assert "Cancellation recorded, with the reason “Keep &lt;the&gt; date”." in live
    assert "data-confirm-open" not in html and 'id="change-cancel"' not in html


@pytest.mark.parametrize("state", ["staged", "validating", "applied", "failed"])
def test_no_offer_draws_nothing(state):
    """Without an offer (another change, a settled one, Create the campaign's
    status) the page has neither the button nor the form."""
    html = page(None, state=state)
    assert "data-confirm-open" not in html and 'id="change-cancel' not in html
    # The empty target a later poll's copy fills.
    assert (
        '<div data-live-mirror-target="change-cancel" data-live-mirror-enhance></div>'
        in html
    )


def test_the_reason_limit_is_the_journal_limit():
    """The command's and the page's limit is the abort journal's column."""
    from parishkit.stewardship.campaigns.models import CampaignConfigurationAbort

    field = CampaignConfigurationAbort._meta.get_field("reason")
    assert field.max_length in (None, live_end_date.REASON_LIMIT)
    assert live_end_date.REASON_LIMIT == 1024


@pytest.fixture
def stubbed(monkeypatch):
    """The view with its runtime, admission and lookup stubbed; the calls."""
    calls = []
    monkeypatch.setattr(ministry_views, "runtime", lambda: SimpleNamespace())
    monkeypatch.setattr(
        ministry_views, "admin_principal", lambda request, service: ACTOR
    )
    monkeypatch.setattr(
        ministry_views,
        "request_status",
        lambda **kwargs: (
            calls.append(("status", kwargs)) or SimpleNamespace(state="validating")
        ),
    )
    return calls


def posted(fields):
    """Run the view on a POST of ``fields``; the response."""
    request = RequestFactory().post(URL, fields)
    return ministry_views.configuration_request_cancel(request, REQUEST)


def answer(response):
    """A JSON refusal's status, code, message and marked field."""
    body = json.loads(response.content)
    [error] = body["errors"]
    return (
        response.status_code,
        error["code"],
        (body.get("refusal") or {}).get("message"),
        error["field_id"],
    )


def test_a_cancellation_redirects_to_change_status(stubbed, monkeypatch):
    """The reader's own change is looked up, then the shared cancellation
    runs with the trimmed reason; the answer is Change status."""

    def cancel(request_id, **kwargs):
        stubbed.append(("cancel", request_id, kwargs["reason"], kwargs["actor_id"]))
        return True, None

    monkeypatch.setattr(live_end_date, "cancel_end_edit", cancel)
    response = posted({"request": str(REQUEST), "reason": " Keep it. "})
    assert response.status_code == 302
    assert response["Location"] == (
        reverse("admin:configuration_request", args=[REQUEST]) + "#change-status"
    )
    assert stubbed == [
        ("status", {"request_id": REQUEST, "actor_id": ACTOR.identity}),
        ("cancel", REQUEST, "Keep it.", ACTOR.identity),
    ]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            live_end_date.NoEndChange("x"),
            (
                409,
                "not_available",
                "Only a live campaign's end-date change can be cancelled here.",
                None,
            ),
        ),
        (
            live_end_date.Unprepared("x"),
            (400, "invalid", live_end_date.UNPREPARED_MESSAGE, None),
        ),
        (
            StaleRecordError("x"),
            (409, "stale_version", str(ministry_views.CANCEL_STALE), None),
        ),
        (LookupError("not the reader's"), (404, "unavailable", None, None)),
    ],
)
def test_each_refusal_is_said_plainly(stubbed, monkeypatch, error, expected):
    """The shared cancellation's refusals in the page's words and codes,
    which are the command's codes too."""

    def cancel(*args, **kwargs):
        raise error

    monkeypatch.setattr(live_end_date, "cancel_end_edit", cancel)
    assert answer(posted({"request": str(REQUEST), "reason": "Why"})) == expected


@pytest.mark.parametrize(
    "fields",
    [
        {"request": str(REQUEST), "reason": "Why", "extra": "1"},
        {"request": str(UUID(int=1)), "reason": "Why"},
        {"reason": "Why"},
        {"request": str(REQUEST)},
    ],
)
def test_an_unexpected_form_is_refused_before_anything(stubbed, monkeypatch, fields):
    """A field the form does not have, or one left out, is an out-of-date
    page; nothing is looked up or cancelled."""
    monkeypatch.setattr(live_end_date, "cancel_end_edit", pytest.fail)
    status, code, message, _ = answer(posted(fields))
    assert (status, code) == (400, "invalid")
    assert message.startswith("Nothing was done")
    assert stubbed == []


def test_a_bad_reason_is_marked_at_the_dialogs_field(stubbed, monkeypatch):
    """A reason blank once trimmed is refused at the reason field, before
    the change is looked up."""
    monkeypatch.setattr(live_end_date, "cancel_end_edit", pytest.fail)
    assert answer(posted({"request": str(REQUEST), "reason": "  "})) == (
        400,
        "invalid",
        "Give a reason of at most 1,024 characters.",
        "change-cancel-reason",
    )
    assert stubbed == []


def test_a_reader_without_access_is_denied(monkeypatch):
    """The admission's refusal comes first, before the form is read."""
    from parishkit.stewardship.web.refusals import AccessDenied

    def denied(request, service):
        raise AccessDenied("no")

    monkeypatch.setattr(ministry_views, "runtime", lambda: SimpleNamespace())
    monkeypatch.setattr(ministry_views, "admin_principal", denied)
    monkeypatch.setattr(live_end_date, "cancel_end_edit", pytest.fail)
    assert posted({"unexpected": "1"}).status_code == 403


def test_only_post_is_accepted():
    """A GET of the action's address is refused."""
    request = RequestFactory().get(URL)
    assert (
        ministry_views.configuration_request_cancel(request, REQUEST).status_code == 405
    )


def test_a_change_not_started_is_a_stale_page(stubbed, monkeypatch):
    """The page offers no Cancel for a staged change, so a post naming one
    is refused as a stale page and nothing is cancelled."""
    monkeypatch.setattr(
        ministry_views,
        "request_status",
        lambda **kwargs: SimpleNamespace(state="staged"),
    )
    monkeypatch.setattr(live_end_date, "cancel_end_edit", pytest.fail)
    status, code, message, _ = answer(
        posted({"request": str(REQUEST), "reason": "Why"})
    )
    assert (status, code) == (409, "stale_version")
    assert message == str(ministry_views.CANCEL_STALE)
