"""Credential-free hostile ingress, security headers and private error tests."""

from types import SimpleNamespace

import pytest
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django.urls import reverse

from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.web.security import (
    CSP,
    CSP_BLOB_IMAGES,
    SEARCHABLE_PATHS,
    SecurityBoundaryMiddleware,
    browser_settings,
    resolve_client,
)


def test_production_browser_profile_redirects_and_preserves_hsts_on_denials(client):
    """Startup consumes this primitive later; a 404 must not lose transport policy."""
    profile = browser_settings(
        SimpleNamespace(
            profile=DeploymentProfile.PRODUCTION,
            public_origin="https://testserver",
        )
    )
    with override_settings(**profile):
        assert client.get("/unknown").status_code == 301
        response = client.get("/unknown", secure=True)
        assert response.status_code == 404
        assert response["Strict-Transport-Security"] == "max-age=31536000"
        assert client.get("/health/live").status_code == 200
    assert profile["SESSION_COOKIE_SECURE"] and profile["CSRF_COOKIE_SECURE"]
    assert profile["SECURE_PROXY_SSL_HEADER"] is None


@pytest.mark.parametrize(
    "origin",
    [
        "http://example.org",
        "https://user@example.org",
        "https://example.org/path",
        "https://example.org/?secret",
    ],
)
def test_production_origin_cannot_downgrade_or_contain_private_values(origin):
    with pytest.raises(ValueError):
        browser_settings(
            SimpleNamespace(profile=DeploymentProfile.PRODUCTION, public_origin=origin)
        )


@pytest.mark.parametrize(
    "url", ["/", "/admin/login", "/missing", "/access/private-token", "/health/live"]
)
def test_security_headers_cover_success_and_errors(client, url):
    """Every response receives the same restrictive browser envelope."""
    response = client.get(url)
    assert response["Cache-Control"] == "no-store"
    # no-referrer would make browsers send "Origin: null" with form POSTs,
    # failing CSRF; only access-token URLs, which hold no form, keep it.
    expected = "no-referrer" if url.startswith("/access/") else "same-origin"
    assert response["Referrer-Policy"] == expected
    assert response["X-Frame-Options"] == "DENY"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in response["Content-Security-Policy"]
    assert "unsafe-inline" not in response["Content-Security-Policy"]


def _answer(path, **changes):
    """The middleware's answer at ``path`` to a view's response of this kind."""
    return SecurityBoundaryMiddleware(lambda _: own_cached(**changes))(
        RequestFactory().get(path)
    )


def test_search_engines_may_keep_only_the_public_pages():
    """#4404: noindex on every address but the sign-in page and the three
    information pages, whose addresses are the ones the site really serves."""
    pages = {reverse(f"public:{name}") for name in ("about", "privacy", "terms")}
    assert {"/"} | pages == SEARCHABLE_PATHS
    for path in SEARCHABLE_PATHS:
        assert not _answer(path).has_header("X-Robots-Tag"), path
        assert not _answer(path + "?fbclid=x").has_header("X-Robots-Tag"), path
    for path in (
        "/access/private-token",
        "/admin/",
        "/admin/login",
        "/family/",
        "/files/token",
        "/branding/x.png",
        "/static/stewardship/ui-v1.js",
        "/about",
        "/about/more",
    ):
        for status in (200, 302, 304, 400, 403, 404, 429, 500, 503):
            found = _answer(path, status=status)
            assert found["X-Robots-Tag"] == "noindex, nofollow", (path, status)


def test_an_answer_before_any_view_is_noindex_too(client):
    """A refused host, an internal route and an unknown address are answered by
    the middleware itself or by Django, and leave with the same header."""
    refused = client.get("/admin/", HTTP_HOST="private-invalid.example")
    internal = client.get("/metrics", REMOTE_ADDR="203.0.113.1")
    unknown = client.get("/wp-login.php")
    assert [refused.status_code, internal.status_code, unknown.status_code] == [
        400,
        404,
        404,
    ]
    for response in (refused, internal, unknown):
        assert response["X-Robots-Tag"] == "noindex, nofollow"


@pytest.mark.parametrize("debug", [False, True])
def test_unknown_secret_path_is_not_reflected_even_with_debug(client, debug):
    """Development trace pages are not an exception to credential redaction."""
    with override_settings(DEBUG=debug):
        response = client.get("/private-secret-path?token=private-query")
    assert response.status_code == 404 and response.content == b"Not Found\n"


def test_host_checked_even_when_view_never_uses_it(client):
    """An attacker-controlled Host cannot reach a plain scaffold endpoint."""
    response = client.get("/", HTTP_HOST="private-invalid.example")
    assert response.status_code == 400
    assert b"private-invalid" not in response.content


@pytest.mark.parametrize("path", ["/admin/login", "/health/live"])
@pytest.mark.parametrize("peer", ["127.0.0.1", "203.0.113.1"])
@override_settings(
    ALLOWED_HOSTS=["parish.example", "127.0.0.1"],
    STEWARDSHIP_CANONICAL_HOST="parish.example",
    STEWARDSHIP_INTERNAL_NETWORKS=("127.0.0.0/8",),
)
def test_loopback_host_exception_is_only_for_admitted_internal_probes(path, peer):
    """Global Django host admission must not expose app routes on a probe alias."""
    reached = []

    def view(request):
        reached.append(request.path)
        return HttpResponse("ok")

    request = RequestFactory().get(path, HTTP_HOST="127.0.0.1", REMOTE_ADDR=peer)
    response = SecurityBoundaryMiddleware(view)(request)
    allowed = path == "/health/live" and peer == "127.0.0.1"
    assert response.status_code == (200 if allowed else 400)
    assert bool(reached) is allowed


def test_untrusted_forwarding_is_not_a_client_identity():
    """Direct peers cannot select the limiter address or request scheme."""
    request = RequestFactory().get(
        "/",
        REMOTE_ADDR="203.0.113.1",
        HTTP_X_FORWARDED_FOR="127.0.0.1",
        HTTP_X_FORWARDED_PROTO="https",
    )
    resolve_client(request)
    assert str(request.client_address) == "203.0.113.1"
    assert not request.is_secure() and not request.internal_request
    assert "HTTP_X_FORWARDED_FOR" not in request.META


@override_settings(
    STEWARDSHIP_PROXY_HOPS=1, STEWARDSHIP_TRUSTED_PROXY_NETWORKS=("10.0.0.0/24",)
)
def test_exact_trusted_hop_sets_address_and_scheme():
    """A configured WSGI peer plus one canonical hop is the sole forwarding input."""
    request = RequestFactory().get(
        "/",
        REMOTE_ADDR="10.0.0.2",
        HTTP_X_FORWARDED_FOR="2001:db8::1",
        HTTP_X_FORWARDED_PROTO="https",
    )
    resolve_client(request)
    assert str(request.client_address) == "2001:db8::1" and request.is_secure()
    assert not request.internal_request


@pytest.mark.parametrize(
    "headers",
    [
        {"HTTP_X_FORWARDED_FOR": "1.2.3.4, 5.6.7.8"},
        {"HTTP_X_FORWARDED_FOR": "bad"},
        {"HTTP_X_FORWARDED_PROTO": "https,http"},
        {"HTTP_FORWARDED": "for=1.2.3.4"},
    ],
)
@override_settings(
    STEWARDSHIP_PROXY_HOPS=1, STEWARDSHIP_TRUSTED_PROXY_NETWORKS=("10.0.0.0/24",)
)
def test_ambiguous_trusted_forwarding_fails_before_the_view(headers):
    """Neither a multi-hop chain nor conflicting formats are guessed into trust."""
    arguments = {
        "REMOTE_ADDR": "10.0.0.2",
        "HTTP_X_FORWARDED_FOR": "1.2.3.4",
        "HTTP_X_FORWARDED_PROTO": "https",
    } | headers
    request = RequestFactory().get("/", **arguments)
    response = SecurityBoundaryMiddleware(lambda _: pytest.fail("View reached"))(
        request
    )
    assert response.status_code == 400


@pytest.mark.parametrize("url", ["/health/live", "/health/ready", "/metrics"])
def test_internal_routes_hidden_from_public_and_forwarded_requests(client, url):
    """Ingress protection also exists in the app, not solely the Caddy matcher."""
    assert client.get(url, REMOTE_ADDR="203.0.113.1").status_code == 404
    assert client.get(url, HTTP_X_FORWARDED_FOR="203.0.113.1").status_code == 404


def test_framework_error_content_is_normalized():
    """A framework trace or CSRF explanation cannot reveal seeded private input."""
    request = RequestFactory().get("/")
    response = SecurityBoundaryMiddleware(
        lambda _: HttpResponse("private-value", status=500)
    )(request)
    assert response.status_code == 500 and b"private-value" not in response.content


PUBLIC_CACHE = "public, max-age=31536000, immutable"


def own_cached(**changes):
    """A view response that asks to keep its own public caching (#355)."""
    response = HttpResponse(status=changes.pop("status", 200))
    response["Cache-Control"] = PUBLIC_CACHE
    response.stewardship_own_policy = changes.pop("marked", True)
    if changes.pop("cookie", False):
        response.set_cookie("pk_family_session", "value")
    if "vary" in changes:
        response["Vary"] = changes.pop("vary")
    return response


@pytest.mark.parametrize(
    ("path", "changes", "kept"),
    [
        ("/branding/x.png", {}, True),
        ("/files/token", {}, True),
        ("/branding/x.png", {"status": 304}, True),
        ("/branding/x.png", {"marked": False}, False),
        ("/admin/parish/logos/assets/x.png", {}, False),
        ("/family/form", {}, False),
        ("/branding/x.png", {"status": 403}, False),
        ("/branding/x.png", {"status": 302}, False),
        ("/branding/x.png", {"cookie": True}, False),
        ("/branding/x.png", {"vary": "Accept-Encoding, Cookie"}, False),
    ],
    ids=[
        "branding",
        "hosted-file",
        "not-modified",
        "unmarked",
        "private-branding",
        "family-page",
        "error",
        "redirect",
        "sets-cookie",
        "varies-on-cookie",
    ],
)
def test_only_public_byte_routes_keep_their_own_caching(path, changes, kept):
    """A cacheable header survives only on a marked, cookie-free public route."""
    response = SecurityBoundaryMiddleware(lambda _: own_cached(**changes))(
        RequestFactory().get(path)
    )
    assert response["Cache-Control"] == (PUBLIC_CACHE if kept else "no-store")


def test_only_a_page_asking_for_blob_images_gets_them():
    """Setup's logo preview draws the chosen file from a blob: URL (#2270);
    that response alone widens img-src, and nothing else in the policy."""
    assert "blob:" not in CSP
    assert CSP_BLOB_IMAGES.replace(" blob:", "") == CSP
    for asked, policy in ((True, CSP_BLOB_IMAGES), (False, CSP)):
        response = HttpResponse("ok")
        response.stewardship_blob_images = asked
        middleware = SecurityBoundaryMiddleware(lambda request, r=response: r)
        request = RequestFactory().get("/", HTTP_HOST="testserver")
        with override_settings(ALLOWED_HOSTS=["testserver"]):
            answered = middleware(request)
        assert answered["Content-Security-Policy"] == policy
