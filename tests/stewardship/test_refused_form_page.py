"""A form refused by its CSRF check is answered with a page (#3456).

Each request goes through the real middleware stack, with no database: who
is told what, how an out-of-date form and a missing cookie are told from a
possibly forged post, and that the check itself is as strict, and as quiet,
as before. Real sessions, the menu, the sign-in forms and the other tabs are in
``database/test_csrf_namespaces_postgresql.py``; the look is in
``browser/test_admin_error_pages.py`` and ``browser/test_family_error_pages.py``.
"""

import html
import json
import re
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.conf import settings as django_settings
from django.db import DatabaseError
from django.http import HttpResponse
from django.middleware.csrf import _mask_cipher_secret
from django.test import Client
from django.urls import path

from parishkit.stewardship.accounts.sessions import csrf_header_only
from parishkit.stewardship.urls import urlpatterns as real_urlpatterns
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.security import RefusedForm

from .error_page_ways import ways

PAGE = {"HTTP_ACCEPT": "text/html,*/*;q=0.8", "HTTP_SEC_FETCH_MODE": "navigate"}
SCRIPTS = {
    "json": {"HTTP_ACCEPT": "application/json", "HTTP_X_REQUESTED_WITH": "fetch"},
    "fetch": {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "same-origin"},
    "bare": {},
    # An Accept header that Django cannot parse: its charset is unknown.
    "unreadable": {"HTTP_ACCEPT": "text/html; a*=bogus'x'%ff"},
}
PLAIN = b"Access is not authorized.\n"
OWN, FOREIGN = "https://testserver", "https://attacker.example"
SECRET, OLD_SECRET = "a" * 32, "b" * 32
# What the form sends besides its token: never shown and never logged.
POSTED = "zz-posted-private-value"
VIEWS_RUN = []


def _probe(request):
    """A view that records that it ran."""
    VIEWS_RUN.append(request.path)
    return HttpResponse("ran")


@csrf_header_only
def _header_probe(request):
    """The same, reading its token from the header alone."""
    return _probe(request)


# The real addresses, with one probe on each portal, and one whose token may
# only come in the header.
urlpatterns = [
    path("admin/probe", _probe),
    path("admin/probe-header", _header_probe),
    path("family/probe", _probe),
    *real_urlpatterns,
]
PORTALS = {"admin": "/admin/probe", "family": "/family/probe"}


@pytest.fixture(autouse=True)
def stack(settings):
    """The real middleware, less the access gate: it answers before any view
    here, which would hide a view that should not have run."""
    settings.ROOT_URLCONF = __name__
    settings.MIDDLEWARE = [
        name for name in django_settings.MIDDLEWARE if "AccessGate" not in name
    ]
    VIEWS_RUN.clear()


def token(secret=SECRET):
    """A form's token for ``secret``, as a page carries it."""
    return _mask_cipher_secret(secret)


def send(
    portal,
    *,
    sent=None,
    cookie=SECRET,
    secure=True,
    headers=PAGE,
    address=None,
    **extra,
):
    """Post a form with ``sent`` as its token from a browser holding ``cookie``."""
    client = Client(enforce_csrf_checks=True)
    if cookie is not None:
        client.cookies[f"pk_{portal}_csrf"] = cookie
    fields = {"note": POSTED}
    if sent is not None:
        fields["csrfmiddlewaretoken"] = sent
    target = address or PORTALS[portal]
    return client.post(
        f"{target}?q={POSTED}", fields, secure=secure, **headers, **extra
    )


# Refusals of a form known to come from this site, only out of date.
OUT_OF_DATE = {
    "old token": {"sent": token(OLD_SECRET), "HTTP_ORIGIN": OWN},
    "old unmasked token": {"sent": OLD_SECRET, "HTTP_ORIGIN": OWN},
    "old token in the header": {"HTTP_X_CSRFTOKEN": OLD_SECRET, "HTTP_ORIGIN": OWN},
    "no token": {"HTTP_ORIGIN": OWN},
    "old token, referrer only": {
        "sent": token(OLD_SECRET),
        "HTTP_REFERER": f"{OWN}/elsewhere",
    },
    "old token over HTTP": {
        "sent": token(OLD_SECRET),
        "secure": False,
        "HTTP_ORIGIN": "http://testserver",
    },
}
# The browser sent no CSRF cookie with this site's own form.
NO_COOKIE = {
    "no cookie": {"sent": token(), "cookie": None, "HTTP_ORIGIN": OWN},
    "no cookie or token": {"cookie": None, "HTTP_ORIGIN": OWN},
    "no cookie, referrer only": {
        "sent": token(),
        "cookie": None,
        "HTTP_REFERER": f"{OWN}/elsewhere",
    },
}
# Every other refusal: perhaps a forged post, or a cause that is not certain.
NEUTRAL = {
    "foreign origin": {"sent": token(), "HTTP_ORIGIN": FOREIGN},
    "foreign origin, old token": {"sent": token(OLD_SECRET), "HTTP_ORIGIN": FOREIGN},
    "foreign origin, no token": {"HTTP_ORIGIN": FOREIGN},
    "foreign origin, no cookie": {"cookie": None, "HTTP_ORIGIN": FOREIGN},
    "foreign origin, own referrer": {
        "sent": token(OLD_SECRET),
        "HTTP_ORIGIN": FOREIGN,
        "HTTP_REFERER": f"{OWN}/admin/users/",
    },
    "foreign referrer, no cookie": {"cookie": None, "HTTP_REFERER": f"{FOREIGN}/"},
    "no origin or referrer, no cookie": {"sent": token(), "cookie": None},
    "HTTP, no cookie": {"sent": token(), "cookie": None, "secure": False},
    "null origin": {"sent": token(OLD_SECRET), "HTTP_ORIGIN": "null"},
    "foreign referrer": {"sent": token(OLD_SECRET), "HTTP_REFERER": f"{FOREIGN}/"},
    "malformed referrer": {"sent": token(OLD_SECRET), "HTTP_REFERER": "http://[bad"},
    "no origin or referrer": {"sent": token(OLD_SECRET)},
    "HTTP, so never checked": {"sent": token(OLD_SECRET), "secure": False},
    "malformed token": {"sent": f"<b>{POSTED}</b>", "HTTP_ORIGIN": OWN},
    "malformed cookie": {"sent": token(), "cookie": "bad", "HTTP_ORIGIN": OWN},
}
OLD, COOKIE, OTHER = RefusedForm
CASES = {
    name: (case, cause)
    for cause, cases in ((OLD, OUT_OF_DATE), (COOKIE, NO_COOKIE), (OTHER, NEUTRAL))
    for name, case in cases.items()
}
TITLES = {
    OLD: "This page is out of date",
    COOKIE: "This website needs cookies",
    OTHER: "Request not accepted",
}
MESSAGES = {
    OLD: "Nothing was done, and anything you typed in the form was not saved. This "
    "can happen when you sign in again in another tab or window after you open a "
    "page.",
    COOKIE: "Nothing was done, and anything you typed in the form was not saved. "
    "Your browser did not send a cookie that this website needs.",
    OTHER: "Nothing was done. This request could not be accepted.",
}
FIXES = {
    ("admin", OLD): "Open the page again, then try again.",
    ("admin", COOKIE): "Make sure your browser settings allow cookies for this "
    "website, then open the page again.",
    ("admin", OTHER): "Use the button below to continue.",
    ("family", OLD): "If your form is open in another tab or window, continue "
    "there. If not, go to the sign-in page to start again.",
    ("family", COOKIE): "If you opened this page from an email app, open it in "
    "your phone's own browser and enter your Family code there. Otherwise, "
    "allow cookies for this website, then go to the sign-in page to start "
    "again.",
    ("family", OTHER): "Go to the sign-in page to continue.",
}
# Words about the check itself, which no one is shown; only a missing cookie's
# page speaks of cookies.
INTERNAL = re.compile(r"csrf|token|origin|referr?er|forg", re.I)


def words(body):
    """The text of the page's <main>, as read."""
    main = re.search(r"<main\b.*?</main>", body, re.S)[0]
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", main)).split())


@pytest.mark.parametrize("portal", PORTALS)
@pytest.mark.parametrize("name", CASES)
def test_a_person_gets_a_page_and_no_view_runs(portal, name):
    """A 403 page in the portal's own layout, its words by the cause alone:
    to try again only for a form known to come from this site, and about
    cookies only when none was sent. Nothing posted, and nothing about the
    check, is in the page or a header."""
    case, cause = CASES[name]
    response = send(portal, **case)
    body = response.content.decode()
    assert VIEWS_RUN == []
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert response["Content-Type"].startswith("text/html")
    assert f"<h1>{TITLES[cause]}</h1>" in body
    shown = words(body)
    assert MESSAGES[cause] in shown
    assert FIXES[portal, cause] in shown
    assert body.count('<div class="notice notice-danger" role="alert">') == 1
    assert ("again" in shown) is (cause is not OTHER)
    assert ("cookie" in shown) is (cause is COOKIE)
    assert not INTERNAL.search(shown)
    headers = json.dumps(dict(response.headers))
    for private in (POSTED, "attacker", "CSRF", "csrfmiddleware", "incorrect"):
        assert private not in body and private not in headers
    if portal == "admin":
        assert ways(body) == [("primary", "/admin/", "Go to Home")]
        assert 'id="sidebar"' not in body
    else:
        assert '<body class="fam fam-card">' in body
        assert "/admin/" not in body
        links = re.findall(r'<a href="([^"]*)"[^>]*>([^<]*)</a>', body)
        assert ("/", "Go to the sign-in page") in links


@pytest.mark.parametrize("portal", PORTALS)
@pytest.mark.parametrize("name", CASES)
def test_the_answer_sets_no_cookie(portal, name):
    """Another tab's forms keep working: the refusal sends no secret, new or
    the same, as the plain answer never has. A post from another site arrives
    without the cookie, so a new secret would replace the one the person's
    open tabs hold."""
    for headers in (PAGE, SCRIPTS["json"]):
        assert not send(portal, headers=headers, **CASES[name][0]).cookies


@pytest.mark.parametrize("portal", PORTALS)
@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_script_keeps_the_plain_answer(portal, name, script):
    """The same one line, type and status as before, whatever the cause."""
    response = send(portal, headers=SCRIPTS[script], **CASES[name][0])
    assert VIEWS_RUN == []
    assert response.status_code == 403
    assert response.content == PLAIN
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
    assert not response.has_header("Vary")


@pytest.mark.parametrize("portal", PORTALS)
def test_a_good_form_still_reaches_its_view(portal):
    """The probes do run when the check passes, so the tests above see one
    that should not have run."""
    response = send(portal, sent=token(), HTTP_ORIGIN=OWN)
    assert response.content == b"ran"
    assert [PORTALS[portal]] == VIEWS_RUN


@pytest.mark.parametrize("portal", PORTALS)
@pytest.mark.parametrize("name", CASES)
def test_nothing_posted_is_logged(portal, name, caplog):
    """No log line, of ours or Django's, holds a posted value, and the one
    refusal line of an Admin form keeps the closed reason."""
    from parishkit.logging import STRUCTURED_EXTRA_FIELD
    from parishkit.stewardship.observability import Event

    with caplog.at_level("DEBUG"):
        send(portal, **CASES[name][0])
    for record in caplog.records:
        extra = getattr(record, STRUCTURED_EXTRA_FIELD, {})
        assert POSTED not in record.getMessage()
        assert POSTED not in json.dumps(extra, default=str)
    lines = [r for r in caplog.records if r.msg is Event.ADMIN_INPUT_REFUSED]
    # A Family address has no refusal log; the Admin line has no one signed in.
    assert len(lines) == (portal == "admin")
    for line in lines:
        refusal = getattr(line, STRUCTURED_EXTRA_FIELD)["refusal"]
        assert refusal["reason"] == "csrf_failed"
    assert not [r for r in caplog.records if r.msg is Event.REPORT_SHAPING_FAILED]


@pytest.mark.parametrize(
    "referer,back",
    [
        (f"{OWN}/admin/users/?page=2", "/admin/users/?page=2"),
        (f"{OWN}/admin/probe", "/admin/probe"),
        (f"{FOREIGN}/admin/users/", None),
        (f"{OWN}/admin/login", None),
        (f"{OWN}/family/", None),
    ],
)
@pytest.mark.parametrize("cookie", [SECRET, None])
def test_this_sites_own_form_leads_back_to_its_page(cookie, referer, back):
    """The way back is the checked same-origin referrer (SEC-R-002), even
    when the form posts to its own page; without one, Home."""
    response = send(
        "admin",
        sent=token(OLD_SECRET),
        cookie=cookie,
        HTTP_ORIGIN=OWN,
        HTTP_REFERER=referer,
    )
    home = "/admin/", "Go to Home"
    expected = (
        [("primary", back, "Return to the previous page"), ("secondary", *home)]
        if back
        else [("primary", *home)]
    )
    assert ways(response.content.decode()) == expected


def test_a_neutral_refusal_offers_only_home():
    """Not even the way back to this site's own page: it would invite a
    second try."""
    response = send(
        "admin",
        sent=token(OLD_SECRET),
        HTTP_ORIGIN=FOREIGN,
        HTTP_REFERER=f"{OWN}/admin/users/",
    )
    assert ways(response.content.decode()) == [("primary", "/admin/", "Go to Home")]


@pytest.mark.parametrize("portal", PORTALS)
def test_an_unreadable_accept_header_is_no_server_error(portal):
    """An address with no page stays a 404 in the form scripts get, not a 500
    (``page_request``); a refused form's is in the script cases above."""
    response = Client().get(f"/{portal}/no-such-page", **SCRIPTS["unreadable"])
    assert response.status_code == 404
    assert json.loads(response.content)["errors"]


@pytest.mark.parametrize("address", ["/", "/family/logout", "/about/"])
def test_every_address_outside_admin_is_the_familys(address):
    """ "/" takes the Family code, so its stale form gets the Family card too."""
    response = send("family", sent=token(OLD_SECRET), HTTP_ORIGIN=OWN, address=address)
    body = response.content.decode()
    assert response.status_code == 403
    assert '<body class="fam fam-card">' in body
    assert FIXES["family", OLD] in words(body)


@pytest.mark.parametrize(
    "case,cause",
    [
        ({"HTTP_X_CSRFTOKEN": OLD_SECRET}, OLD),
        ({}, OLD),
        ({"cookie": None, "HTTP_X_CSRFTOKEN": OLD_SECRET}, COOKIE),
        ({"HTTP_X_CSRFTOKEN": "short"}, OTHER),
        # The form's own token is not looked at, so the header is missing.
        ({"sent": token()}, OLD),
    ],
)
def test_a_header_only_view_tells_them_apart_too(case, cause):
    """The same split for a view that reads its token from the header alone."""
    response = send("admin", address="/admin/probe-header", HTTP_ORIGIN=OWN, **case)
    assert VIEWS_RUN == []
    assert TITLES[cause] in response.content.decode()


def _shaping_lines(caplog):
    """The display-failure lines' structured fields."""
    from parishkit.logging import STRUCTURED_EXTRA_FIELD
    from parishkit.stewardship.observability import Event

    return [
        getattr(r, STRUCTURED_EXTRA_FIELD)
        for r in caplog.records
        if r.msg is Event.REPORT_SHAPING_FAILED
    ]


@pytest.mark.parametrize("portal", PORTALS)
@pytest.mark.parametrize("error", [RuntimeError, DatabaseError, KeyError])
def test_a_page_that_cannot_be_drawn_leaves_the_plain_answer(
    portal, error, monkeypatch, caplog
):
    """Whatever goes wrong, the refusal stands as it always was, and one
    WARNING names only the failure's type."""

    def fail(*args, **kwargs):
        """Fail every attempt at drawing."""
        raise error("private detail")

    monkeypatch.setattr(error_pages, "render_to_string", fail)
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        response = send(portal, sent=token(OLD_SECRET), HTTP_ORIGIN=OWN)
    assert response.status_code == 403 and response.content == PLAIN
    assert response["Cache-Control"] == "no-store"
    assert not response.cookies
    steps = [line["shaping"] for line in _shaping_lines(caplog)]
    assert steps[-1] == "refused_form_page" and steps.count("refused_form_page") == 1
    assert "private detail" not in json.dumps(_shaping_lines(caplog), default=str)


def test_an_outage_drops_the_menu_not_the_page(monkeypatch, caplog):
    """A signed-in person's menu that cannot be read leaves the same words on
    the page without it, and the same secret."""
    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.accounts.policy import Principal

    def admit(request):
        """The read-only check's answer for a live Administrator."""
        request.principal = Principal(uuid4(), roles=frozenset({"administrator"}))
        request.portal_session = object()

    def down(*names):
        """The menu's first read, during an outage."""
        raise DatabaseError("private outage")

    monkeypatch.setattr(error_pages, "_admit_for_chrome", admit)
    monkeypatch.setattr(
        admin_context,
        "SystemConfiguration",
        SimpleNamespace(objects=SimpleNamespace(select_related=down)),
    )
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        response = send("admin", sent=token(OLD_SECRET), HTTP_ORIGIN=OWN)
    body = response.content.decode()
    assert response.status_code == 403
    assert TITLES[OLD] in body and 'id="sidebar"' not in body
    assert not response.cookies
    assert [line["shaping"] for line in _shaping_lines(caplog)] == ["error_page_menu"]


@pytest.mark.parametrize("name", ["foreign origin", "no cookie"])
def test_only_an_out_of_date_form_with_its_cookie_checks_the_session(name, monkeypatch):
    """A possibly forged post costs no session check, nor does a page that
    sets no cookie for the menu's forms to work with."""

    def refuse(request):
        """Fail the test: no session may be checked."""
        raise AssertionError("Session checked")

    monkeypatch.setattr(error_pages, "_admit_for_chrome", refuse)
    response = send("admin", **CASES[name][0])
    assert TITLES[CASES[name][1]] in response.content.decode()
