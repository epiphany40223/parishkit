"""The Admin session store's digest and its namespace selection (#995).

Database behavior (sign-in, replay, the SQL guard and migration 0057) is in
``database/test_admin_session_key_digests_postgresql.py``.
"""

import asyncio
import hashlib
from importlib import import_module

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.test import RequestFactory

from parishkit.stewardship.accounts.admin_session_store import (
    SessionStore,
    digest,
    stored_key,
)
from parishkit.stewardship.accounts.sessions import (
    READ_AUTHORITY,
    NamespacedCsrfMiddleware,
    NamespacedSessionMiddleware,
)


def test_digest_is_the_first_forty_hex_digits_of_sha256():
    """Forty digits fit Django's session_key and never equal a 32-character key."""
    key = "abcdefghijklmnopqrstuvwxyz012345"
    assert digest(key) == hashlib.sha256(key.encode()).hexdigest()[:40]
    assert digest(key) == "653bb1245e828fcda4fa53fcd5a3def5bd7654e6"
    assert len(digest(key)) == 40 != len(key)


def test_stored_key_is_only_an_admin_stores_digest():
    """A Family store, or none, names no Admin session row."""
    admin = SessionStore("abcdefghijklmnopqrstuvwxyz012345")
    assert stored_key(admin) == admin.stored_key == digest(admin.session_key)
    assert SessionStore().stored_key is None
    family = import_module(settings.SESSION_ENGINE).SessionStore(
        "abcdefghijklmnopqrstuvwxyz012345"
    )
    assert stored_key(family) is None
    assert stored_key(None) is None


@pytest.mark.parametrize(
    "call",
    [
        lambda store: store.aexists("abcdefghijklmnopqrstuvwxyz012345"),
        lambda store: store.adelete(),
        lambda store: store.acreate_model_instance({}),
        lambda store: store._aget_session_from_db(),
    ],
)
def test_async_methods_are_refused(call):
    """Django's inherited async methods would store an undigested key."""
    with pytest.raises(NotImplementedError):
        asyncio.run(call(SessionStore("abcdefghijklmnopqrstuvwxyz012345")))


@pytest.mark.parametrize(
    "path, admin", [("/admin/", True), ("/admin/setup", True), ("/", False)]
)
def test_middleware_picks_the_admin_store_only_for_admin_paths(path, admin):
    """Family requests keep Django's store, so Family sessions are unchanged."""
    seen = []

    def view(request):
        seen.append(type(request.session))
        return HttpResponse()

    NamespacedSessionMiddleware(view)(RequestFactory().get(path))
    assert (seen[0] is SessionStore) is admin
    if not admin:
        assert seen[0] is import_module(settings.SESSION_ENGINE).SessionStore


@pytest.mark.parametrize(
    "path, name, ends", [("/", "pk_family", False), ("/admin/", "pk_admin", True)]
)
def test_only_the_admin_cookie_carries_an_end_time(monkeypatch, path, name, ends):
    """The Family cookie goes when the browser closes (#3737), though its
    stored session has an end; the Admin cookie names that end."""

    def view(request):
        monkeypatch.setattr(type(request.session), "save", lambda self: None)
        request.session["synthetic"] = True
        request.session.set_expiry(4 * 60 * 60)
        return HttpResponse()

    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", True)
    cookie = NamespacedSessionMiddleware(view)(RequestFactory().get(path)).cookies[name]
    assert (cookie["max-age"], bool(cookie["expires"])) == (
        (4 * 60 * 60, True) if ends else ("", False)
    )
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Lax"
    assert cookie["path"] == path


def test_a_family_cookie_in_digest_form_opens_no_session():
    """An Admin digest presented as pk_family never loads that Admin row."""
    seen = []

    def view(request):
        seen.append(request.session.session_key)
        return HttpResponse()

    request = RequestFactory().get("/")
    request.COOKIES["pk_family"] = digest("abcdefghijklmnopqrstuvwxyz012345")
    NamespacedSessionMiddleware(view)(request)
    assert seen == [None]


def test_an_automatic_read_on_an_old_session_sends_no_cookie(monkeypatch):
    """What its view stored is kept, but a slow answer must not put the old
    key back over the new one a person's request brought meanwhile (#3991)."""
    saved = []

    def view(request):
        monkeypatch.setattr(
            type(request.session), "save", lambda self: saved.append(self)
        )
        request.session["synthetic"] = True
        setattr(request, READ_AUTHORITY, "changed")
        return HttpResponse()

    response = NamespacedSessionMiddleware(view)(RequestFactory().get("/admin/"))
    assert len(saved) == 1 and not response.cookies


@pytest.mark.parametrize(
    "method, mark, deleted",
    [("get", "passive", False), ("get", None, True), ("post", "passive", True)],
)
def test_an_automatic_read_never_deletes_an_ended_sessions_cookie(
    method, mark, deleted
):
    """A page left open goes on asking after its session's end (#4061); a slow
    answer must not take away the cookie of the next sign-in."""
    headers = {"HTTP_X_PARISHKIT_READ": mark} if mark else {}
    request = getattr(RequestFactory(), method)("/admin/", **headers)
    request.COOKIES["pk_admin"] = "abcdefghijklmnopqrstuvwxyz012345"

    def view(request):
        request.session = SessionStore()  # its row is gone
        return HttpResponse(status=401)

    response = NamespacedSessionMiddleware(view)(request)
    assert ("pk_admin" in response.cookies) is deleted


@pytest.mark.parametrize(
    "method, mark, held, sent",
    [
        ("get", "passive", "same", False),
        ("get", "passive", None, True),
        ("get", None, "same", True),
        ("post", "passive", "same", True),
    ],
)
def test_an_automatic_read_never_sends_the_same_csrf_cookie_again(
    method, mark, held, sent
):
    """Even one admitted before the roles changed, whose slow answer would
    put the old secret back over the new one (#3991); a missing cookie is set."""
    headers = {"HTTP_X_PARISHKIT_READ": mark} if mark else {}
    request = getattr(RequestFactory(), method)("/admin/", **headers)
    request.META["CSRF_COOKIE"] = secret = "s" * 32
    if held:
        request.COOKIES["pk_admin_csrf"] = secret
    response = HttpResponse()
    NamespacedCsrfMiddleware(lambda _: response)._set_csrf_cookie(request, response)
    assert ("pk_admin_csrf" in response.cookies) is sent
