"""Whole-page states in Sync's frame: not found, server error, out of date.

UI-R-003 (friendly failures), UI-R-004 (the out-of-date wording).
"""

import pytest
from django.db import DatabaseError
from django.test import Client

from parishkit.sync.core import views


@pytest.mark.django_db
def test_not_found_is_in_frame_and_repeats_nothing_from_the_address(
    signed_in, fixture_urls
):
    """UI-R-003: a signed-in administrator keeps the sidebar; the page
    shows only fixed text and a way to the Dashboard."""
    response = signed_in.get("/no-such-page-k3j9/")
    assert response.status_code == 404
    body = response.content.decode()
    assert "<title>Page not found · ParishKit Sync</title>" in body
    assert '<h1 class="state-title">Page not found</h1>' in body
    assert "k3j9" not in body
    assert 'aria-label="Main"' in body
    assert 'href="/">Go to the Dashboard</a>' in body


@pytest.mark.django_db
def test_not_found_for_a_signed_out_visitor_has_no_sidebar(client, fixture_urls):
    """An unknown address is a not-found page, not a sign-in redirect, and
    it shows no navigation to someone who is not signed in."""
    response = client.get("/no-such-page/")
    assert response.status_code == 404
    body = response.content.decode()
    assert "Page not found" in body
    assert 'class="shell shell-bare"' in body
    assert 'aria-label="Main"' not in body


@pytest.mark.django_db
def test_not_found_for_the_helper_is_json(signed_in, fixture_urls):
    """UI-R-003: only script requests get JSON answers."""
    response = signed_in.get("/no-such-page/", headers={"X-ParishKit-Region": "r"})
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


@pytest.mark.django_db
def test_server_error_is_in_frame(signed_in, fixture_urls):
    """UI-R-003: a failed view shows Sync's page, never Django's."""
    signed_in.raise_request_exception = False
    response = signed_in.get("/boom/")
    assert response.status_code == 500
    body = response.content.decode()
    assert '<h1 class="state-title">Something went wrong</h1>' in body
    assert "boom" not in body and "Traceback" not in body
    assert 'aria-label="Main"' in body


@pytest.mark.django_db
def test_server_error_renders_without_a_database(signed_in, fixture_urls, monkeypatch):
    """The 500 page cannot itself fail on missing context: with the database
    gone the sidebar is left out and the page still renders."""
    from django.contrib.auth import middleware as auth_middleware

    def gone(request):
        raise DatabaseError("disk gone")

    monkeypatch.setattr(auth_middleware, "get_user", gone)
    signed_in.raise_request_exception = False
    response = signed_in.get("/boom/")
    assert response.status_code == 500
    body = response.content.decode()
    assert "Something went wrong" in body
    assert 'class="shell shell-bare"' in body


@pytest.mark.django_db
def test_server_error_falls_back_to_a_sentence(client, fixture_urls, monkeypatch):
    """If even the template fails, a plain sentence is the last resort."""

    def broken(*args, **kwargs):
        raise RuntimeError("template gone")

    monkeypatch.setattr(views, "render", broken)
    client.raise_request_exception = False
    response = client.get("/boom/")
    assert response.status_code == 500
    assert response["Content-Type"].startswith("text/plain")
    assert response.content.decode() == views.FALLBACK_500


@pytest.mark.django_db
def test_server_error_for_the_helper_is_json(client, fixture_urls):
    """A failed in-place request is told in JSON, for the status line."""
    client.raise_request_exception = False
    response = client.get("/boom/", headers={"X-ParishKit-Region": "r"})
    assert response.status_code == 500
    assert response.json()["error"] == "server_error"


@pytest.mark.django_db
def test_a_refused_form_says_the_page_is_out_of_date(signed_in):
    """UI-R-004: a CSRF failure is "This page is out of date" in frame, with
    the way back to the posted page, and no technical reason."""
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = signed_in.cookies
    response = strict.post(
        "/settings/", {"x": "1"}, headers={"Referer": "http://testserver/settings/"}
    )
    assert response.status_code == 403
    body = response.content.decode()
    assert '<h1 class="state-title">This page is out of date</h1>' in body
    assert 'href="http://testserver/settings/">Return to the previous page</a>' in body
    # Django's reason ("CSRF cookie not set.") is not shown.
    assert "CSRF" not in body and "cookie" not in body


@pytest.mark.parametrize(
    "referer, back",
    [
        ("", "/"),
        ("http://testserver/settings/", "http://testserver/settings/"),
        ("https://evil.example/settings/", "/"),
        ("//evil.example/x", "/"),
    ],
)
def test_the_way_back_is_the_same_origin_referer_or_the_dashboard(referer, back):
    """The POST target may be POST-only, so the sending page (Referer) is the
    way back, but only this site's own; otherwise the Dashboard."""
    from django.test import RequestFactory

    from parishkit.sync.core.shell import previous_page

    headers = {"Referer": referer} if referer else {}
    assert previous_page(RequestFactory().post("/settings/", headers=headers)) == back


@pytest.mark.django_db
def test_a_refused_in_place_form_gets_json(signed_in):
    """The helper shows the out-of-date words on the control's status line."""
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = signed_in.cookies
    response = strict.post("/settings/", {}, headers={"X-ParishKit-Region": "r"})
    assert response.status_code == 403
    assert response.json()["error"] == "out_of_date"
    assert "page changed after you opened it" in response.json()["message"]
