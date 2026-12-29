"""All resolved portal routes share setup/current-role/maintenance admission."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from parishkit.stewardship.accounts import family_maintenance
from parishkit.stewardship.accounts.authentication import AuthRuntime
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent

from ..policy_factory import address, domain
from .auth_builders import signed_in
from .campaign_builders import change, restored_runtime
from .test_family_maintenance_postgresql import change as switch_portal
from .user_builders import web

pytestmark = pytest.mark.django_db(transaction=True)


def test_missing_setup_marker_never_infers_completion_from_prepared_yaml(
    auth_service, google, settings
):
    """An Admin is routed to setup; the future wizard is not represented as complete."""
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        auth_service.store, auth_service.limiter
    )
    browser, response = signed_in()
    assert response.status_code == 302
    redirected = browser.get("/admin/")
    assert redirected.status_code == 302
    assert redirected["Location"] == "/admin/setup"
    setup = browser.get("/admin/setup")
    assert setup.status_code == 503
    assert b"not configured yet" in setup.content
    assert b"/admin/logout" in setup.content
    # Object lookup and report production cannot run while setup is incomplete.
    report = browser.get(reverse("admin:family_directory"))
    assert report.status_code == 302 and report["Location"] == "/admin/setup"


@pytest.mark.parametrize(
    "path", ["/", "/family/", "/family/keepalive", "/access/opaque"]
)
def test_incomplete_setup_blocks_family_routes_and_partial_posts(
    auth_service, settings, path
):
    """No Family lookup/session/workflow is reached in an unconfigured deployment."""
    settings.STEWARDSHIP_AUTH_RUNTIME = replace(
        auth_service, setup_complete=lambda: False
    )
    for method in ("get", "post"):
        response = getattr(Client(), method)(path)
        assert response.status_code == 503
        assert b"not configured yet" in response.content
        assert b"/admin/login" not in response.content


@pytest.mark.parametrize(
    "state", ["closed", "restored", "not set up", "no Google sign-in"]
)
def test_the_sign_in_page_answers_200_in_every_state_of_a_healthy_site(
    auth_service, google, settings, monkeypatch, state
):
    """The upgrade script asks this page whether the site works (#3660).

    ``/`` answers 503 on a healthy site, so it cannot tell. The script asks up
    to six times, which leaves no session and no audit event behind.
    """
    # This test's own copy of the switch's cached state.
    monkeypatch.setattr(
        family_maintenance, "_cache", {**family_maintenance._cache, "at": None}
    )
    gate = nullcontext()
    if state == "closed":
        browser, _ = signed_in()
        assert switch_portal(browser, "close").status_code == 302
    elif state == "restored":
        gate = restored_runtime(timezone.now() - timedelta(hours=1))
    elif state == "not set up":
        settings.STEWARDSHIP_AUTH_RUNTIME = replace(
            auth_service, setup_complete=lambda: False
        )
    else:
        settings.SOCIALACCOUNT_PROVIDERS = {}

    def ask(path):
        """One request without cookies, as curl's, under the real web login."""
        with web():
            return Client().get(path)

    def kept():
        """How many sessions and audit events there are."""
        models = (PortalSession, Session, AuditEvent)
        return [model.objects.count() for model in models]

    with gate:
        if state != "no Google sign-in":
            assert ask("/").status_code == 503
        # The first may also record that the limiter's store was seen.
        assert ask("/admin/login").status_code == 200
        before = kept()
        assert [ask("/admin/login").status_code for _ in range(5)] == [200] * 5
        assert kept() == before


def test_non_admin_cannot_enter_setup_or_maintenance_workflows(
    auth_service, google, settings
):
    """A direct endpoint request cannot give Staff setup authority."""
    rule = address("staff@example.org", ("staff",))
    change(
        auth_service.store,
        auth_service.store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, _ = signed_in()
    settings.STEWARDSHIP_AUTH_RUNTIME = replace(
        auth_service, setup_complete=lambda: False
    )
    for path in ("/admin/", "/admin/setup", "/admin/maintenance"):
        response = browser.get(path)
        assert response.status_code == 503
        assert b"not configured yet" in response.content
    with restored_runtime(timezone.now() - timedelta(hours=1)):
        response = browser.get("/admin/maintenance")
        assert response.status_code == 503
        # Staff get the plain notice, never the Restore review (#537).
        assert b"The site is being restored" in response.content
        assert b"Release the site" not in response.content


@pytest.mark.parametrize("signed_domain", [None, "wrong.example", "example.org"])
def test_http_hosted_domain_rules_admit_no_one_after_the_users_swap(
    auth_service, google, signed_domain
):
    """A hosted-domain rule grants nothing through the actual Google callback.

    An email suffix alone never did; since the users swap (#952 slice 4) the
    SQL session guard reads only users, so even a signed matching domain is
    refused there, whatever a sign-in-rules configuration still says.
    """
    rule = domain()
    change(
        auth_service.store,
        auth_service.store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    google[0].pop("hd", None)
    if signed_domain is not None:
        google[0]["hd"] = signed_domain
    _, response = signed_in()
    assert response.status_code == 403
    assert not PortalSession.objects.exists()


def test_current_marker_changes_and_invalid_marker_results_fail_closed(
    auth_service, google, settings
):
    """Read setup completion on each request and reject merely truthy values."""
    marker = [True]
    settings.STEWARDSHIP_AUTH_RUNTIME = replace(
        auth_service, setup_complete=lambda: marker[0]
    )
    browser, _ = signed_in()
    assert browser.get("/admin/").status_code == 200
    assert browser.get("/admin/setup")["Location"] == "/admin/"
    marker[0] = False
    assert browser.get("/admin/")["Location"] == "/admin/setup"
    marker[0] = "synthetic-private-value"
    response = browser.get("/admin/")
    assert response.status_code == 503
    assert b"synthetic-private-value" not in response.content
    # An outage reads as temporary on Admin and Family routes alike.
    assert b"Sign-in is temporarily unavailable." in response.content
    for path in ("/", "/family/", "/access/opaque"):
        response = Client().get(path)
        assert response.status_code == 503 and response["Retry-After"] == "5"
        # An opened link was not checked, so its page says so (#4293).
        words = b", so we couldn't check your link." if "access" in path else b"."
        assert b"Sign-in is temporarily unavailable" + words in response.content
        assert b"synthetic-private-value" not in response.content


def test_wsgi_script_name_cannot_bypass_setup_or_cookie_namespace(
    auth_service, google, settings
):
    """Routing/security use PATH_INFO even when a server supplies SCRIPT_NAME."""
    browser, _ = signed_in()
    settings.STEWARDSHIP_AUTH_RUNTIME = replace(
        auth_service, setup_complete=lambda: False
    )
    response = browser.get("/admin/", SCRIPT_NAME="/prefix")
    assert response.status_code == 302
    assert response["Location"] == "/admin/setup"
    assert "pk_family" not in response.cookies
    denied = browser.get("/family/", SCRIPT_NAME="/prefix")
    assert denied.status_code == 503
