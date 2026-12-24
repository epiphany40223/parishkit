"""The exceptional cancellation page retains real sessions, CSRF and web grants."""

# Shared fixtures are deliberately injected by pytest under their imported names.
# ruff: noqa: F811

import pytest
from django.test import Client

from parishkit.stewardship.accounts.setup_models import (
    SetupAttempt,
    SetupConfigurationAbort,
)

from .role_grants import web_login
from .setup_builders import login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_setup_configuration_postgresql import frozen, selected
from .test_setup_views_postgresql import post, setup_http  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def client_for(request):
    """Reuse a genuinely issued original session, never inject a principal UUID."""
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = request.session.session_key
    return browser


def test_original_browser_can_cancel_selected_yaml_with_actual_web_grants(
    setup_http,
):
    """GET is passive, POST records expiry, and neither action restores files."""
    request, attempt, _, candidate = selected(setup_http)
    browser = client_for(request)
    with web_login():
        response = browser.get("/admin/setup/finishing")
        assert response.status_code == 200, response.content
        assert b"Cancel initial setup" in response.content
        # The page binds the original session but no longer lists its time
        # limits; the shared Admin inactivity dialog warns instead.
        assert response.context["deadlines"].session_id == attempt.session_id
        assert b"Final setup must complete before these deadlines" not in (
            response.content
        )
        assert b"Example Parish" not in response.content
        assert response["Cache-Control"] == "no-store"
        assert SetupAttempt.objects.get(pk=attempt.pk).state == "frozen"
        assert browser.get("/admin/setup/parish").status_code == 503
        assert (
            browser.post(
                "/admin/setup/finishing", {"attempt": str(attempt.pk)}
            ).status_code
            == 403
        )
        assert SetupAttempt.objects.get(pk=attempt.pk).state == "frozen"
        response = post(browser, "/admin/setup/finishing", {"attempt": str(attempt.pk)})
        assert response.status_code == 302, response.content
        assert response["Location"] == "/admin/setup/finishing"
        assert SetupAttempt.objects.get(pk=attempt.pk).state == "expired"
        page = browser.get("/admin/setup/finishing").content
        assert b"Cancellation is recorded" in page
        # Automatic pickup (#2228): the keys are let go without recreating
        # containers, so the page says nothing is needed, not "restore keys".
        assert b"nothing you need to do" in page
        assert b"already recreated" not in page
        assert not SetupConfigurationAbort.objects.exists()
    assert setup_http.store.active() == candidate


def test_anonymous_and_another_admin_session_cannot_use_cancellation_exception(
    setup_http,
):
    """The middleware exception does not itself authenticate or disclose staging."""
    another = login(setup_http)
    _, attempt, _, _ = selected(setup_http)
    with web_login():
        for address in (
            "/admin/setup/finishing",
            "/admin/setup/finishing?format=status",
        ):
            assert Client().get(address).status_code == 403
            response = client_for(another).get(address)
            assert response.status_code == 404
            assert b"This sign-in has no setup that is finishing" in response.content
            assert b"If you have signed in again since" in response.content
            assert str(attempt.pk).encode() not in response.content
        assert SetupAttempt.objects.get(pk=attempt.pk).state == "frozen"


def test_the_start_page_says_another_sign_ins_setup_is_finishing(setup_http):
    """Before the new configuration is selected the start page still opens
    for another sign-in, and says setup may finish by itself (#3778)."""
    another = client_for(login(setup_http))
    _, attempt = frozen(setup_http)
    with web_login():
        page = another.get("/admin/setup")
        assert page.status_code == 200, page.content
        assert page.context["elsewhere"].finishing is True
        assert b"Setup is finishing in another sign-in." in page.content
        assert str(attempt.pk).encode() not in page.content
        refused = post(another, "/admin/setup", {"action": "start"})
        assert refused.status_code == 409
    assert SetupAttempt.objects.get().state == "frozen"


def test_sign_out_and_cancel_cancels_a_finishing_attempt(
    setup_http,
):
    """The finishing attempt's cancelling Sign out (#2272) is Cancel setup, then out."""
    other = login(setup_http)
    request, attempt, _, _ = selected(setup_http)
    browser = client_for(request)
    with web_login():
        page = browser.get("/admin/setup/finishing").content
        assert f'data-signout-attempt="{attempt.pk}"'.encode() in page
        # Another Administrator's logout cannot cancel it.
        stranger = client_for(other)
        stranger.get("/admin/login")  # draws a CSRF cookie
        post(stranger, "/admin/logout", {"cancel_setup": str(attempt.pk)})
        assert SetupAttempt.objects.get(pk=attempt.pk).state == "frozen"
        response = post(browser, "/admin/logout", {"cancel_setup": str(attempt.pk)})
        assert response["Location"] == "/admin/login?setup=cancelled-finishing"
        row = SetupAttempt.objects.get(pk=attempt.pk)
        assert row.state == "expired" and row.expiry_reason == "cancelled"
        login_page = browser.get(response["Location"]).content
        assert b"Setup was cancelled." in login_page
        assert b"Background cleanup" in login_page
        assert b"recreate" not in login_page
