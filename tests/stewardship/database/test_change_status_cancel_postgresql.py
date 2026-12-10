"""Change status's Cancel this change for a stuck live end-date change (#2808).

The page runs the shared cancellation (``live_end_date.cancel_end_edit``):
its checks, abort journal and page event; its form is posted through
``pk-admin post`` in test_admin_generic_campaign_postgresql.py, the
``config request cancel`` command having been retired (#2780). Each test
makes a real live end-date change on Campaign settings and stops the
configuration installer once its candidate is prepared, so the change is
stuck as an operator would find it.
"""

import json
import re
from html import unescape
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.actor_names import actor_names
from parishkit.stewardship.accounts.configuration_installation import (
    DatabaseMaterializer,
)
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import CampaignConfigurationAbort

from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import change
from .test_campaign_views_postgresql import post, requested
from .test_live_end_date_postgresql import (
    coherent,
    digest,
    drain,
    installed,
    journal_reason,
    live,
)
from .test_parish_views_postgresql import token

pytestmark = pytest.mark.django_db(transaction=True)

EVENT = "campaign_end_date_cancelled"
# A script's request, which refusals answer with JSON (the dialog's fetch).
SCRIPT = {"HTTP_ACCEPT": "application/json", "HTTP_SEC_FETCH_MODE": "cors"}
OFFER = 'data-confirm-open="change-cancel-dialog"'


def requested_change(store, *, interrupt="prepared", monkeypatch=None):
    """A signed-in Administrator's live end-date change and its id.

    The installer's first pass is stopped at checkpoint ``interrupt``
    (``prepared`` leaves the candidate prepared, still ``validating``), or
    not run at all when ``monkeypatch`` is None.
    """
    campaign = live(store)
    browser, _ = signed_in()
    url = reverse("admin:campaign_settings")
    review = post(
        browser,
        url,
        {
            "action": "preview",
            "end_date": "2054-11-15",
            "base_digest": digest(browser.get(url)),
        },
    )
    request_id = requested(
        post(browser, url, {"action": "confirm", "preview": token(review)})
    )
    if monkeypatch is not None:
        checkpoint = DatabaseMaterializer.checkpoint

        def interrupted(materializer, state, **kwargs):
            """The installer stops at ``interrupt``, before recording it."""
            if state == interrupt:
                raise RuntimeError("synthetic interruption")
            return checkpoint(materializer, state, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(DatabaseMaterializer, "checkpoint", interrupted)
            with pytest.raises(RuntimeError, match="synthetic interruption"):
                installed(store, request_id)
    return browser, request_id, campaign


def status_page(browser, request_id):
    """Change status's text, as the page draws it."""
    response = browser.get(reverse("admin:configuration_request", args=[request_id]))
    assert response.status_code == 200, response.content
    return unescape(response.content.decode())


def cancel(browser, request_id, reason, **extra):
    """Post the dialog's form as its fetch does: CSRF, the change and reason."""
    fields = {
        "request": str(request_id),
        "reason": reason,
        "csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value,
    }
    return browser.post(
        reverse("admin:configuration_request_cancel", args=[request_id]),
        fields | extra,
        **SCRIPT,
    )


def refusal(response):
    """A JSON refusal's status, code, message and marked field."""
    body = json.loads(response.content)
    [error] = body["errors"]
    return (
        response.status_code,
        error["code"],
        (body.get("refusal") or {}).get("message"),
        error["field_id"],
    )


def test_a_stuck_change_is_cancelled_from_change_status(
    auth_service, google, monkeypatch
):
    """The page offers Cancel this change only while the change is stuck
    and unjournaled; the post journals the reason and records the page's
    event; a repeat records nothing; another reason is a stale page; the
    installer then restores the previous settings and the page says Not
    applied, quoting the reason, with no Cancel."""
    store = auth_service.store
    browser, request_id, campaign = requested_change(store, monkeypatch=monkeypatch)
    before = store.active()
    page = status_page(browser, request_id)
    assert OFFER in page and 'id="change-cancel"' in page
    assert 'name="reason"' in page and 'maxlength="1024"' in page

    # A blank reason is marked at the dialog's field, and changes nothing.
    assert refusal(cancel(browser, request_id, "   ")) == (
        400,
        "invalid",
        "Give a reason of at most 1,024 characters.",
        "change-cancel-reason",
    )
    assert refusal(cancel(browser, request_id, "x" * 1025))[0] == 400
    assert not CampaignConfigurationAbort.objects.exists()

    reason = "The parish decided to keep the date."
    done = cancel(browser, request_id, f"  {reason}  ")
    assert done.status_code == 302, done.content
    assert done["Location"] == (
        reverse("admin:configuration_request", args=[request_id]) + "#change-status"
    )
    assert journal_reason(request_id) == reason
    [event] = AuditEvent.objects.filter(event_type=EVENT)
    assert (event.subject_id, event.campaign_reference) == (request_id, campaign.pk)
    assert event.actor_id == CampaignConfigurationAbort.objects.get().actor_id
    # It names the change's author even when that is the canceller (#2919).
    author = ConfigurationChangeRequest.objects.get(pk=request_id).actor_id
    assert event.actor_id == author
    assert event.auditcontext.context == {"author_id": str(author)}
    # The status says the cancellation is recorded, with no Cancel.
    page = status_page(browser, request_id)
    assert OFFER not in page and 'id="change-cancel"' not in page
    assert f"Cancellation recorded, with the reason “{reason}”" in page

    # The same reason again records nothing new; another is a stale page.
    assert cancel(browser, request_id, reason).status_code == 302
    assert AuditEvent.objects.filter(event_type=EVENT).count() == 1
    status, code, message, _ = refusal(cancel(browser, request_id, "Another"))
    assert (status, code) == (409, "stale_version")
    assert message.startswith("This change can no longer be cancelled")
    assert journal_reason(request_id) == reason

    # The installer restores the previous settings first.
    settled = drain(store)[request_id]
    assert (settled.state, settled.failure_code) == ("failed", "invalid_candidate")
    coherent(store)
    assert store.active() == before
    campaign.refresh_from_db()
    assert campaign.active_configuration.end_date.isoformat() == "2054-10-31"
    page = status_page(browser, request_id)
    assert "Not applied" in page and OFFER not in page
    assert f"An Administrator cancelled this change: {reason}" in page
    # A settled change can no longer be cancelled.
    assert refusal(cancel(browser, request_id, "Late"))[:2] == (409, "stale_version")


def test_a_change_never_prepared_offers_no_cancel(auth_service, google, monkeypatch):
    """A change still validating whose candidate was never prepared shows no
    Cancel, and a direct post is refused with the command's explanation."""
    from parishkit.stewardship.accounts import configuration_installation
    from parishkit.stewardship.campaigns.live_end_date import UNPREPARED_MESSAGE

    store = auth_service.store
    browser, request_id, _ = requested_change(store)

    def outage(*args, **kwargs):
        """A failure before the snapshot is written, on every pass."""
        raise RuntimeError("synthetic outage")

    with monkeypatch.context() as patch:
        patch.setattr(configuration_installation, "prepare_snapshot", outage)
        with pytest.raises(RuntimeError, match="synthetic outage"):
            installed(store, request_id)
        assert OFFER not in status_page(browser, request_id)
        assert refusal(cancel(browser, request_id, "Keep the date.")) == (
            400,
            "invalid",
            UNPREPARED_MESSAGE,
            None,
        )
    assert not CampaignConfigurationAbort.objects.exists()
    assert not AuditEvent.objects.filter(event_type=EVENT).exists()


def test_an_unexpected_form_is_refused(auth_service, google, monkeypatch):
    """A form with a field it does not have, or naming another change, is refused
    as an out-of-date page, and nothing is journaled."""
    store = auth_service.store
    browser, request_id, _ = requested_change(store, monkeypatch=monkeypatch)
    for extra in ({"extra": "1"}, {"request": str(uuid4())}):
        status, code, message, _ = refusal(cancel(browser, request_id, "Why", **extra))
        assert (status, code) == (400, "invalid")
        assert message.startswith("Nothing was done")
    assert not CampaignConfigurationAbort.objects.exists()
    assert OFFER in status_page(browser, request_id)


def test_a_change_not_started_offers_no_cancel(auth_service, google):
    """A change the installer has not picked up yet (staged) shows no
    Cancel: it is applied or refused within seconds. A post naming it is a
    stale page, and it stays staged."""
    from parishkit.stewardship.accounts.configuration_requests import _status
    from parishkit.stewardship.accounts.request_models import (
        ConfigurationChangeRequest,
    )

    store = auth_service.store
    browser, request_id, _ = requested_change(store)
    assert OFFER not in status_page(browser, request_id)
    assert refusal(cancel(browser, request_id, "Too early"))[:2] == (
        409,
        "stale_version",
    )
    assert _status(ConfigurationChangeRequest.objects.get(pk=request_id)).state == (
        "staged"
    )
    assert not AuditEvent.objects.filter(event_type=EVENT).exists()


def other_administrator(
    store, google, email="other@example.org", roles=("administrator",)
):
    """Sign in a second account (an Administrator unless ``roles`` says
    otherwise), after adding their login rule.

    The synthetic Google account is the first Administrator's again
    afterwards, for the next sign-in.
    """
    first = dict(google[0])
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address(email, roles=roles),
            }
        ],
    )
    google[0]["email"] = email
    google[0]["sub"] = f"synthetic-subject-{email}"
    other, _ = signed_in()
    google[0].update(first)
    return other


def test_another_administrators_stuck_change_is_cancelled(
    auth_service, google, monkeypatch
):
    """Another Administrator opens a stuck change from System logs and
    cancels it on Change status, which names who made it (#2874). The abort
    journal and the page's event name the one who cancelled; the request,
    their subject, keeps the one who made it. The installer then restores
    the previous settings, and the maker's own page says Not applied with
    the reason."""
    store = auth_service.store
    other = other_administrator(store, google)
    browser, request_id, campaign = requested_change(store, monkeypatch=monkeypatch)
    before = store.active()
    author = ConfigurationChangeRequest.objects.get(pk=request_id).actor_id
    [requested_event] = AuditEvent.objects.filter(
        event_type="campaign_end_date_requested"
    )
    assert requested_event.actor_id == author

    # System logs opens the change for the other Administrator.
    logs = other.get(reverse("admin:logs")).content.decode()
    change_page = reverse("admin:configuration_request", args=[request_id])
    assert f'href="{change_page}"' in logs and "Open this change" in logs

    page = status_page(other, request_id)
    assert OFFER in page and 'id="change-cancel"' in page
    assert "Applying this change…" in page and "Made by:" in page
    # It stands under System logs, which opened it.
    logs_url = reverse("admin:logs")
    assert f'<a href="{logs_url}">Return to System logs</a>' in page
    # The maker's own page says nothing of a maker, and returns to the
    # settings page the change was confirmed on.
    own = status_page(browser, request_id)
    assert "Made by:" not in own and "Return to System logs" not in own
    settings = reverse("admin:campaign_settings")
    assert f'<a href="{settings}">Return to Campaign settings</a>' in own

    reason = "Its maker is away; keep the date."
    done = cancel(other, request_id, reason)
    assert done.status_code == 302, done.content
    assert journal_reason(request_id) == reason
    abort = CampaignConfigurationAbort.objects.get()
    [event] = AuditEvent.objects.filter(event_type=EVENT)
    assert event.actor_id == abort.actor_id != author
    assert (event.subject_id, event.campaign_reference) == (request_id, campaign.pk)
    assert ConfigurationChangeRequest.objects.get(pk=request_id).actor_id == author
    # The event's context names the author, the request's actor (#2919),
    # which System logs shows by name beside the canceller in the Actor
    # column; the identifier stays in the stored context.
    assert event.auditcontext.context == {"author_id": str(author)}
    maker = actor_names([author])[str(author)]
    logs = unescape(other.get(reverse("admin:logs")).content.decode())
    row = logs[logs.index(f'id="log-audit-{event.pk}"') :]
    detail = row[row.index('<td class="log-detail-cell">') : row.index("</tr>")]
    assert f"<dt>Change made by</dt><dd>{maker.label}" in re.sub(
        r"<a [^>]*>", "", detail
    )
    assert str(author) not in detail
    assert f"Cancellation recorded, with the reason “{reason}”" in status_page(
        browser, request_id
    )

    settled = drain(store)[request_id]
    assert (settled.state, settled.failure_code) == ("failed", "invalid_candidate")
    coherent(store)
    assert store.active() == before
    campaign.refresh_from_db()
    assert campaign.active_configuration.end_date.isoformat() == "2054-10-31"
    page = status_page(browser, request_id)
    assert f"An Administrator cancelled this change: {reason}" in page
    assert "Not applied" in status_page(other, request_id)


def test_another_administrators_other_change_is_not_found(
    auth_service, google, monkeypatch
):
    """Only a live end-date change is opened for another Administrator: any
    other change of theirs is not found, on Change status and its Cancel,
    as before (#2874)."""
    store = auth_service.store
    other = other_administrator(store, google)
    _, request_id, _ = requested_change(store, monkeypatch=monkeypatch)
    author = ConfigurationChangeRequest.objects.get(pk=request_id).actor_id
    rule = change(
        store,
        store.active(),
        author,
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address("third@example.org"),
            }
        ],
    )
    url = reverse("admin:configuration_request", args=[rule.request_id])
    assert other.get(url).status_code == 404
    assert cancel(other, rule.request_id, "Not an end date").status_code == 404
    assert not CampaignConfigurationAbort.objects.exists()
    assert not AuditEvent.objects.filter(event_type=EVENT).exists()


def test_a_second_canceller_with_the_same_reason_is_a_stale_page(
    auth_service, google, monkeypatch
):
    """Once one Administrator's cancellation is recorded, another
    Administrator giving the same reason is refused as a stale page, not
    told a cancellation was recorded that does not name them; the first
    Administrator's repeat still records nothing new (#2874)."""
    store = auth_service.store
    other = other_administrator(store, google)
    browser, request_id, _ = requested_change(store, monkeypatch=monkeypatch)
    reason = "Keep the date."
    assert cancel(browser, request_id, reason).status_code == 302
    first = CampaignConfigurationAbort.objects.get()

    status, code, message, _ = refusal(cancel(other, request_id, reason))
    assert (status, code) == (409, "stale_version")
    assert message.startswith("This change can no longer be cancelled")
    # The maker's own repeat is the same cancellation: nothing new.
    assert cancel(browser, request_id, reason).status_code == 302
    assert CampaignConfigurationAbort.objects.get() == first
    [event] = AuditEvent.objects.filter(event_type=EVENT)
    assert event.actor_id == first.actor_id


def test_another_administrators_change_not_started_is_a_stale_page(
    auth_service, google
):
    """Another Administrator's change the installer has not picked up yet
    (staged) is refused as a stale page, as the reader's own is (#2874)."""
    store = auth_service.store
    other = other_administrator(store, google)
    _, request_id, _ = requested_change(store)
    assert OFFER not in status_page(other, request_id)
    assert refusal(cancel(other, request_id, "Too early"))[:2] == (
        409,
        "stale_version",
    )
    assert not CampaignConfigurationAbort.objects.exists()
    assert not AuditEvent.objects.filter(event_type=EVENT).exists()


def test_staff_cannot_open_or_cancel_another_administrators_change(
    auth_service, google, monkeypatch
):
    """Staff, without the configuration capability, are refused another
    Administrator's stuck change on Change status and its Cancel (#2874)."""
    store = auth_service.store
    staff = other_administrator(store, google, "staff@example.org", ("staff",))
    _, request_id, _ = requested_change(store, monkeypatch=monkeypatch)
    url = reverse("admin:configuration_request", args=[request_id])
    assert staff.get(url).status_code == 403
    assert cancel(staff, request_id, "Not mine to cancel").status_code == 403
    assert not CampaignConfigurationAbort.objects.exists()
    assert not AuditEvent.objects.filter(event_type=EVENT).exists()
