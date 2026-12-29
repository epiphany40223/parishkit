"""Family and Admin CSRF state is as separate as their session cookies."""

import re
from copy import deepcopy

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

from parishkit.stewardship.accounts.authentication import AuthRuntime
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.sessions import (
    NamespacedCsrfMiddleware,
    cleanup_family_sessions,
)
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilySession

from ..error_page_ways import ways
from .auth_builders import signed_in, start
from .response_builders import login
from .test_family_auth_postgresql import family_service as family_service

pytestmark = pytest.mark.django_db(transaction=True)
JSON = {"content_type": "application/json", "HTTP_ACCEPT": "application/json"}
# What a browser sends with a form it posts as a page.
PAGE = {
    "HTTP_ACCEPT": "text/html",
    "HTTP_SEC_FETCH_MODE": "navigate",
    "HTTP_ORIGIN": "http://testserver",
}
OUT_OF_DATE = "<h1>This page is out of date</h1>"
USERS = "http://testserver/admin/users/"


def page_token(client, path):
    """Read the token a real page renders, as the browser scripts do."""
    response = client.get(path)
    assert response.status_code == 200
    return re.search(
        r'name="csrfmiddlewaretoken" value="([^"]+)"', response.content.decode()
    ).group(1)


def admin_login(client):
    """Complete the ordinary Google sign-in inside an existing browser."""
    query = start(client)
    response = client.get(
        "/admin/oauth/callback", {"code": "synthetic-code", "state": query["state"][0]}
    )
    assert response.status_code == 302
    assert "pk_admin" in client.cookies


def keepalive(client, token):
    """The Family tab's empty CSRF-protected activity claim."""
    return client.post("/family/keepalive", b"", HTTP_X_CSRFTOKEN=token, **JSON)


def test_family_page_token_survives_admin_login(family_service, google):
    """A staff helper's sign-in in the same browser leaves the Family tab working."""
    client, response = login(family_service.code)
    assert response.status_code == 302
    token = page_token(client, "/family/")
    family_secret = client.cookies["pk_family_csrf"].value
    admin_login(client)
    assert client.cookies["pk_family_csrf"].value == family_secret
    assert client.cookies["pk_admin_csrf"].value != family_secret
    assert keepalive(client, token).status_code == 200


def test_admin_page_token_survives_family_login(family_service, google):
    """A Family sign-in in the same browser leaves open Admin pages working."""
    client = Client(enforce_csrf_checks=True)
    admin_login(client)
    token = page_token(client, "/admin/")
    admin_secret = client.cookies["pk_admin_csrf"].value
    _, response = login(family_service.code, client)
    assert response.status_code == 302
    assert client.cookies["pk_admin_csrf"].value == admin_secret
    logout = client.post("/admin/logout", {"csrfmiddlewaretoken": token})
    assert logout.status_code == 302


def test_admin_session_survives_opening_a_family_form(family_service, google):
    """Staff open a Family's form in a new tab; both sessions then coexist.

    The directory's "Open form" link lands on the Family sign-in with the code
    in the fragment, so the sign-in itself is the ordinary code POST. Admin
    pages keep answering with the Admin cookie, Family pages with the Family
    cookie, and a second Family sign-in replaces only the Family session.
    """
    client = Client(enforce_csrf_checks=True)
    admin_login(client)
    admin_cookie = client.cookies["pk_admin"].value
    _, response = login(family_service.code, client)
    assert response.status_code == 302 and response["Location"] == "/family/"
    assert client.get("/family/").status_code == 200
    assert client.get("/admin/").status_code == 200
    assert client.cookies["pk_admin"].value == admin_cookie
    _, response = login(family_service.code, client)
    assert response.status_code == 302
    assert FamilySession.objects.count() == 2
    assert FamilySession.objects.filter(revoked_at__isnull=True).count() == 1
    assert client.cookies["pk_admin"].value == admin_cookie
    assert client.get("/admin/").status_code == 200
    assert client.get("/family/").status_code == 200


def test_login_still_rotates_its_own_namespace_token(family_service, google):
    """A pre-login token cannot be replayed after sign-in within one namespace."""
    client = Client(enforce_csrf_checks=True)
    assert client.get("/").status_code == 200
    before = client.cookies["pk_family_csrf"].value
    response = client.post(
        "/", {"code": family_service.code, "csrfmiddlewaretoken": before}
    )
    assert response.status_code == 302
    assert client.cookies["pk_family_csrf"].value != before
    assert keepalive(client, before).status_code == 403
    assert client.get("/admin/login").status_code == 200
    anonymous = client.cookies["pk_admin_csrf"].value
    admin_login(client)
    assert client.cookies["pk_admin_csrf"].value != anonymous
    stale = client.post("/admin/logout", {"csrfmiddlewaretoken": anonymous})
    assert stale.status_code == 403


def test_stale_family_token_after_second_sign_in_cannot_act(family_service):
    """A second Family sign-in replaces the tab's session; its old token is refused.

    Family CSRF rotates only on a Family login, which also revokes every
    earlier Family session in the browser. The old tab must not act on the
    newer session, so its stale token gets the plain 403 with no recovery.
    """
    client, _ = login(family_service.code)
    first = FamilySession.objects.get()
    token = page_token(client, "/family/")
    second = client.post(
        "/",
        {
            "code": family_service.code,
            "csrfmiddlewaretoken": client.cookies["pk_family_csrf"].value,
        },
    )
    assert second.status_code == 302
    replacement = FamilySession.objects.get(revoked_at__isnull=True)
    assert replacement.pk != first.pk
    first.refresh_from_db()
    assert first.revoked_at is not None
    before = replacement.last_activity_at
    refused = keepalive(client, token)
    assert refused.status_code == 403
    assert refused.content == b"Access is not authorized.\n"
    replacement.refresh_from_db()
    assert replacement.last_activity_at == before


def test_a_stale_tabs_sign_out_ends_nothing(family_service):
    """#3207: Cancel and sign out ends only the session its form was drawn for.

    A sign-in in another tab (here the Family's link; another household's
    is the same sign-in) replaces the browser's session and its token. The
    first tab's check (the keepalive) and its sign-out are refused before
    either view runs, as is a sign-out with no token, so the newer session
    keeps working with nothing recorded against it; the current tab's own
    sign-out ends it as before.
    """
    client, _ = login(family_service.code)
    stale = page_token(client, "/family/")
    assert client.get(f"/access/{family_service.token}").status_code == 302
    newer = FamilySession.objects.get(revoked_at__isnull=True)
    current = page_token(client, "/family/")
    assert keepalive(client, stale).status_code == 403
    for fields in ({"csrfmiddlewaretoken": stale}, {}):
        refused = client.post("/family/logout", fields)
        assert refused.status_code == 403
        assert refused.content == b"Access is not authorized.\n"
    newer.refresh_from_db()
    assert newer.revoked_at is None
    assert (
        not AuditEvent.objects.filter(subject_id=newer.pk)
        .exclude(event_type="family_login")
        .exists()
    )
    assert client.get("/family/").status_code == 200
    assert keepalive(client, current).status_code == 200
    out = client.post("/family/logout", {"csrfmiddlewaretoken": current})
    assert out.status_code == 302 and out["Location"] == "/"
    newer.refresh_from_db()
    assert newer.revoked_at is not None
    assert AuditEvent.objects.filter(
        event_type="family_logout", subject_id=newer.pk
    ).exists()


BACKGROUND = {"HTTP_X_PARISHKIT_SIGN_OUT": "background"}


def test_a_background_sign_out_ends_the_session_and_changes_no_cookie(family_service):
    """#4242: the mark changes only the answer's cookies. The token is checked
    as before, and the session is over although its cookie stays."""
    client, _ = login(family_service.code)
    token = page_token(client, "/family/")
    row = FamilySession.objects.get()
    for wrong in ({}, {"HTTP_X_CSRFTOKEN": "b" * 64}):
        assert client.post("/family/logout", **wrong, **BACKGROUND).status_code == 403
    row.refresh_from_db()
    assert row.revoked_at is None
    out = client.post("/family/logout", HTTP_X_CSRFTOKEN=token, **BACKGROUND)
    assert out.status_code == 302 and out["Location"] == "/"
    assert not out.cookies
    row.refresh_from_db()
    assert row.revoked_at is not None
    assert AuditEvent.objects.filter(
        event_type="family_logout", subject_id=row.pk
    ).exists()
    assert client.cookies["pk_family"].value == row.session_id
    assert keepalive(client, token).status_code == 403
    assert client.get("/family/")["Location"] == "/"


@pytest.mark.parametrize("mark", [{}, {"HTTP_X_PARISHKIT_SIGN_OUT": "other"}])
def test_any_other_sign_out_deletes_its_cookie(family_service, mark):
    """#4242: without the mark, or with an unknown one, nothing changed."""
    client, _ = login(family_service.code)
    token = page_token(client, "/family/")
    out = client.post("/family/logout", HTTP_X_CSRFTOKEN=token, **mark)
    assert out.status_code == 302
    assert out.cookies["pk_family"].value == ""
    assert out.cookies["pk_family"]["max-age"] == 0
    assert FamilySession.objects.get().revoked_at is not None


@pytest.mark.parametrize("purged", [False, True])
def test_a_sign_in_survives_a_slow_background_sign_out(family_service, purged):
    """#4242: the sign-out left with the old cookies and is answered after a
    new sign-in in the same browser, also once the old session is deleted."""
    client, _ = login(family_service.code)
    token = page_token(client, "/family/")
    slow = Client(enforce_csrf_checks=True)
    slow.cookies = deepcopy(client.cookies)
    assert client.get(f"/access/{family_service.token}").status_code == 302
    newer = FamilySession.objects.get(revoked_at__isnull=True)
    if purged:
        assert cleanup_family_sessions() == 1
    out = slow.post("/family/logout", HTTP_X_CSRFTOKEN=token, **BACKGROUND)
    assert out.status_code == 302 and not out.cookies
    # The browser takes over whatever the answer sets or deletes.
    client.cookies.update(out.cookies)
    newer.refresh_from_db()
    assert newer.revoked_at is None
    assert keepalive(client, page_token(client, "/family/")).status_code == 200


def test_a_stale_family_tabs_sign_out_gets_the_family_card(family_service):
    """#3456: the same refused sign-out, posted as a page, says what happened
    on the Family card. It still ends nothing, and the newer tab still works."""
    client, _ = login(family_service.code)
    stale = page_token(client, "/family/")
    assert client.get(f"/access/{family_service.token}").status_code == 302
    newer = FamilySession.objects.get(revoked_at__isnull=True)
    current = page_token(client, "/family/")
    for fields in ({"csrfmiddlewaretoken": stale}, {}):
        refused = client.post("/family/logout", fields, **PAGE)
        body = refused.content.decode()
        assert refused.status_code == 403 and not refused.cookies
        assert OUT_OF_DATE in body and '<body class="fam fam-card">' in body
        assert "continue there. If not, go to the sign-in page to start" in body
    newer.refresh_from_db()
    assert newer.revoked_at is None
    assert keepalive(client, current).status_code == 200


def test_a_stale_family_code_form_gets_the_family_card(family_service):
    """The sign-in page left open while another tab signed in: its code is
    not used, and not shown."""
    client = Client(enforce_csrf_checks=True)
    stale = page_token(client, "/")
    login(family_service.code, client)
    sessions = FamilySession.objects.count()
    refused = client.post(
        "/", {"code": family_service.code, "csrfmiddlewaretoken": stale}, **PAGE
    )
    body = refused.content.decode()
    assert refused.status_code == 403
    assert OUT_OF_DATE in body and family_service.code not in body
    assert FamilySession.objects.count() == sessions


@pytest.mark.parametrize(
    "path,cookie,address,label",
    [
        ("/admin/login", "pk_admin_csrf", "/admin/", "Go to Home"),
        ("/", "pk_family_csrf", "/", "Go to the sign-in page"),
    ],
)
def test_a_browser_that_blocks_cookies_is_told_so(
    auth_service, family_service, path, cookie, address, label
):
    """Each sign-in form posted without its cookie names the cause every time,
    since trying again alone comes back here, and no sign-in starts."""
    client = Client(enforce_csrf_checks=True)
    for _attempt in range(2):
        token = page_token(client, path)
        del client.cookies[cookie]
        refused = client.post(
            path,
            {"code": family_service.code, "csrfmiddlewaretoken": token},
            HTTP_REFERER=f"http://testserver{path}",
            **PAGE,
        )
        body = refused.content.decode()
        assert refused.status_code == 403 and not refused.cookies
        assert "<h1>This website needs cookies</h1>" in body
        # Only the Family's page first sends a mail app's reader to the
        # phone's own browser (#4286).
        advice = (
            "If you opened this page from an email app"
            if cookie == "pk_family_csrf"
            else "Make sure your browser settings allow cookies"
        )
        assert advice in body
        assert re.search(f'<a [^>]*href="{address}"[^>]*>{label}</a>', body)
    assert not FamilySession.objects.exists()


def test_a_stale_admin_tabs_sign_out_says_so_and_ends_nothing(auth_service, google):
    """#3456, and #3207 for the Admin portal: signing in again leaves the old
    tab's form out of date. Its page has the signed-in menu, whose own Sign
    out then works, and the way back; the session and the newer tab's token
    are untouched."""
    client, _ = signed_in()
    stale = page_token(client, "/admin/")
    signed_in(client)
    current = page_token(client, "/admin/")
    cookies = {
        name: client.cookies[name].value for name in ("pk_admin", "pk_admin_csrf")
    }
    live = PortalSession.objects.get(revoked_at__isnull=True)
    refused = client.post(
        "/admin/logout", {"csrfmiddlewaretoken": stale}, HTTP_REFERER=USERS, **PAGE
    )
    body = refused.content.decode()
    assert refused.status_code == 403 and not refused.cookies
    assert OUT_OF_DATE in body and 'id="sidebar"' in body
    assert ways(body) == [("primary", "/admin/users/", "Return to the previous page")]
    before = live.last_activity_at
    live.refresh_from_db()
    assert live.revoked_at is None and live.last_activity_at == before
    assert {name: client.cookies[name].value for name in cookies} == cookies
    menu = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', body)[1]
    for token in (current, menu):
        renewed = client.post(
            "/admin/session/renew", {"csrfmiddlewaretoken": token}, **PAGE
        )
        assert renewed.status_code < 400
    out = client.post("/admin/logout", {"csrfmiddlewaretoken": menu}, **PAGE)
    assert out.status_code == 302
    live.refresh_from_db()
    assert live.revoked_at is not None


def test_an_ended_session_or_outage_still_draws_the_admin_page(
    auth_service, google, monkeypatch
):
    """With the session gone, or the settings unreadable, the same words
    stand on the page without the menu, and no cookie changes."""
    from django.db import DatabaseError

    from parishkit.stewardship.web import error_pages

    client, _ = signed_in()
    stale = page_token(client, "/admin/")
    signed_in(client)

    def assert_bare():
        """The out-of-date page with no menu."""
        refused = client.post(
            "/admin/logout", {"csrfmiddlewaretoken": stale}, HTTP_REFERER=USERS, **PAGE
        )
        body = refused.content.decode()
        assert refused.status_code == 403 and not refused.cookies
        assert OUT_OF_DATE in body and 'id="sidebar"' not in body
        assert [way[1] for way in ways(body)] == ["/admin/users/", "/admin/"]

    def down():
        """An outage at the session check's first read."""
        raise DatabaseError("private outage")

    with monkeypatch.context() as patch:
        patch.setattr(error_pages, "_restore_review", down)
        assert_bare()
    secret = client.cookies["pk_admin_csrf"].value
    client.post("/admin/logout", {"csrfmiddlewaretoken": secret})
    client.cookies["pk_admin_csrf"] = secret
    assert_bare()


def test_before_setup_is_finished_the_page_is_still_drawn(
    auth_service, google, settings
):
    """A person setting the portal up gets the same words in both portals."""
    client, _ = signed_in()
    stale = page_token(client, "/admin/")
    signed_in(client)
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, service.limiter, lambda: False
    )
    client.cookies["pk_family_csrf"] = "a" * 32
    for path in ("/admin/setup", "/family/logout"):
        refused = client.post(path, {"csrfmiddlewaretoken": stale}, **PAGE)
        assert refused.status_code == 403 and not refused.cookies
        assert OUT_OF_DATE in refused.content.decode()


def test_real_family_session_end_is_not_a_csrf_failure(family_service):
    """A signed-out Family with a valid token gets session_ended, not CSRF."""
    client, _ = login(family_service.code)
    token = page_token(client, "/family/")
    logout = client.post("/family/logout", {"csrfmiddlewaretoken": token})
    assert logout.status_code == 302
    body = b"{}"
    response = client.post("/family/form", body, HTTP_X_CSRFTOKEN=token, **JSON)
    assert response.status_code == 403
    assert response.json() == {"error": "session_ended"}


def test_malformed_namespace_cookie_is_replaced(family_service):
    """An injected malformed secret is never trusted; a well-formed one replaces it."""
    client, _ = login(family_service.code)
    client.cookies["pk_family_csrf"] = "not-a-secret"
    assert client.get("/").status_code in {200, 302}
    secret = client.cookies["pk_family_csrf"].value
    assert re.fullmatch(r"[A-Za-z0-9]{32}", secret)


@pytest.mark.parametrize("secure", [False, True])
def test_namespace_cookie_attributes(family_service, settings, secure):
    """The test cookie jar ignores Path, so assert each Set-Cookie directly."""
    settings.CSRF_COOKIE_SECURE = secure
    settings.CSRF_COOKIE_DOMAIN = "testserver" if secure else None
    for path, name, scope in (
        ("/", "pk_family_csrf", "/"),
        ("/admin/login", "pk_admin_csrf", "/admin/"),
    ):
        response = Client().get(path)
        assert response.status_code == 200
        cookie = response.cookies[name]
        assert cookie["path"] == scope
        assert cookie["httponly"] is True
        assert cookie["samesite"] == "Lax"
        assert bool(cookie["secure"]) is secure
        assert cookie["domain"] == ("testserver" if secure else "")
        assert "csrftoken" not in response.cookies


@pytest.mark.parametrize(
    "override",
    [
        {"CSRF_USE_SESSIONS": True},
        {"CSRF_COOKIE_NAME": "other"},
        {"CSRF_COOKIE_PATH": "/family/"},
    ],
)
def test_unsupported_csrf_settings_refuse_to_load(settings, override):
    """Settings the namespaced cookies would silently ignore fail at load time."""
    for key, value in override.items():
        setattr(settings, key, value)
    with pytest.raises(ImproperlyConfigured):
        NamespacedCsrfMiddleware(lambda request: None)
