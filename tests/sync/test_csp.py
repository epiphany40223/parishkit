"""UI-S-001: a strict Content-Security-Policy on every response, and pages
with no inline script, inline style, ``style`` attribute or event handler.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.test import Client

import parishkit.sync as sync
import parishkit.sync.core as core
import parishkit.ui as ui
from parishkit.sync import csp
from parishkit.sync.core import shell
from parishkit.sync.core.settings_sections import SECTIONS

# Resolved from the package, so the checks hold from any working directory.
CORE = Path(core.__file__).parent
# Sync's static files, and the shared family layer's, which its pages load.
STATIC = CORE / "static" / "sync"
FAMILY = Path(ui.__file__).parent / "static" / "parishkit"


def templates():
    """Every Sync template, from every Sync app (core, accounts, ...)."""
    return sorted(Path(sync.__file__).parent.rglob("templates/sync/*.html"))


class InlineFinder(HTMLParser):
    """Collect everything a strict CSP would block."""

    def __init__(self):
        super().__init__()
        self.found = []
        self.in_inline_script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and "src" not in attrs:
            self.found.append("inline <script>")
            self.in_inline_script = True
        if tag == "style":
            self.found.append("<style>")
        for name in attrs:
            if name == "style" or name.startswith("on"):
                self.found.append(f"{tag}[{name}]")

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_inline_script = False


def inline_parts(html):
    """Return the CSP-hostile parts of ``html``."""
    finder = InlineFinder()
    finder.feed(html)
    return finder.found


def assert_policy(response):
    """The one policy, with nothing unsafe and no framing."""
    policy = response["Content-Security-Policy"]
    assert policy == csp.POLICY
    assert "'unsafe-inline'" not in policy and "'unsafe-eval'" not in policy
    assert "frame-ancestors 'none'" in policy
    assert "script-src 'self'" in policy and "style-src 'self'" in policy
    assert "form-action 'self'" in policy and "base-uri 'none'" in policy


@pytest.fixture
def maintenance_flag(settings, tmp_path):
    """Raise the maintenance barrier."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")


@pytest.fixture
def responses(signed_in, fixture_urls, maintenance_flag):
    """One response of every kind Sync sends, keyed by its name.

    Rendering happens under the maintenance barrier so the notice is part
    of every page checked.
    """
    signed_in.raise_request_exception = False
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = signed_in.cookies
    found = {
        "page": signed_in.get("/runs/"),
        "fixture": signed_in.get("/fixture/"),
        "sign-in": Client().get("/sign-in/"),
        "health": Client().get("/health"),
        "redirect": Client().get("/runs/"),
        "404": signed_in.get("/no-such-page/"),
        "404-signed-out": Client().get("/no-such-page/"),
        "500": signed_in.get("/boom/"),
        "csrf-403": strict.post("/settings/", {}),
        "503-page": signed_in.post("/settings/", {}),
        "503-in-place": signed_in.post(
            "/settings/", {}, headers={"X-ParishKit-Region": "r"}
        ),
        "401-in-place": Client().get("/runs/", headers={"X-ParishKit-Read": "passive"}),
    }
    return found


EXPECTED_STATUS = {
    "page": 200,
    "fixture": 200,
    "sign-in": 200,
    "health": 200,
    "redirect": 302,
    "404": 404,
    "404-signed-out": 404,
    "500": 500,
    "csrf-403": 403,
    "503-page": 503,
    "503-in-place": 503,
    "401-in-place": 401,
}


@pytest.mark.django_db
def test_every_response_carries_the_policy(responses):
    """UI-S-001: pages, JSON, redirects, 404, 500, the CSRF 403 and both 503s."""
    assert {name: r.status_code for name, r in responses.items()} == EXPECTED_STATUS
    for response in responses.values():
        assert_policy(response)


@pytest.mark.django_db
def test_every_response_keeps_its_own_browsing_context_group(responses):
    """Cross-Origin-Opener-Policy: same-origin on every kind of response, so
    a page another site opens cannot reach Sync's window. Browsers give a page
    no way to read its own opener policy, and no browser test opens Sync from
    another site's window, so the header is checked here."""
    assert {name: r.status_code for name, r in responses.items()} == EXPECTED_STATUS
    for name, response in responses.items():
        assert response.get("Cross-Origin-Opener-Policy") == "same-origin", name


@pytest.mark.django_db
def test_no_page_has_inline_script_or_style(responses):
    """UI-S-001: every HTML answer is free of inline script, style and on*."""
    checked = 0
    for response in responses.values():
        if not response["Content-Type"].startswith("text/html"):
            continue
        checked += 1
        assert inline_parts(response.content.decode()) == []
    assert checked >= 7


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        *(entry.url for group in shell.NAV for entry in group.entries),
        *(section.url for section in SECTIONS[1:]),
    ],
)
def test_every_navigation_page_is_inline_free(signed_in, url):
    """Each page of the shell, rendered, has nothing a strict CSP blocks;
    Settings' other sections are reached from its first."""
    response = signed_in.get(url)
    assert response.status_code == 200
    assert inline_parts(response.content.decode()) == []


def test_template_sources_have_no_inline_script_or_style():
    """The templates themselves, including blocks a page may not render."""
    found = templates()
    assert len(found) >= 7, found
    for template in found:
        text = template.read_text()
        assert "<style" not in text, template
        assert " style=" not in text, template
        assert "<script>" not in text, template
        assert not re.search(r"\son[a-z]+=", text), template


def test_static_files_load_nothing_from_another_site():
    """UI-S-002: no script, font or style from another origin, no CDN."""
    assets = [
        p
        for directory in (STATIC, FAMILY)
        for p in sorted(directory.rglob("*"))
        if p.suffix in (".css", ".js", ".svg")
    ]
    assert len(assets) >= 7, STATIC
    assert FAMILY / "parishkit.css" in assets
    for path in assets:
        text = path.read_text()
        assert "url(http" not in text and 'import url("http' not in text, path
        assert 'fetch("http' not in text and "fetch('http" not in text, path
    found = templates()
    assert len(found) >= 7
    for template in found:
        text = template.read_text()
        assert 'src="http' not in text and 'href="http' not in text, template


# ---- form-action and the identity provider --------------------------------
#
# The sign-in button POSTs to Sync's own start view, which redirects to the
# provider; Chromium checks form-action on the whole chain, so the sign-in
# page, and only it, allows the configured provider's authorization origin
# beside 'self' (csp module docstring; accounts.outcomes).

PROVIDER_ORIGINS = [
    ("google", "https://accounts.google.com"),
    ("entra", "https://login.microsoftonline.com"),
]


def directives(policy: str) -> dict:
    """The policy as a directive-to-value mapping."""
    return dict(part.split(" ", 1) for part in policy.split("; "))


def assert_self_plus(policy: str, origin: str):
    """``form-action`` is exactly ``'self'`` plus ``origin``; nothing else moved."""
    found = directives(policy)
    base = directives(csp.POLICY)
    assert found.pop("form-action") == f"'self' {origin}"
    base.pop("form-action")
    assert found == base
    assert "*" not in policy


def test_policy_builder_changes_only_form_action():
    """``csp.policy`` with no origin is the one policy; with one, only
    form-action differs."""
    assert csp.policy() == csp.POLICY
    assert_self_plus(csp.policy(("https://idp.example",)), "https://idp.example")


@pytest.mark.django_db
@pytest.mark.parametrize("kind, origin", PROVIDER_ORIGINS)
def test_the_sign_in_page_allows_only_the_providers_origin(client, kind, origin):
    """UI-S-001: with a provider configured, the sign-in page's form-action
    is 'self' plus that provider's authorization origin, and no other
    directive changes."""
    from .test_signin import configure

    configure(kind)
    response = client.get("/sign-in/")
    assert response.status_code == 200
    assert_self_plus(response["Content-Security-Policy"], origin)


@pytest.mark.django_db
@pytest.mark.parametrize("kind, origin", PROVIDER_ORIGINS)
def test_a_refusal_page_allows_it_too(client, monkeypatch, kind, origin):
    """The retry button on a refusal is the same form, so its page carries
    the same form-action."""
    from .test_signin import broken_discovery, configure

    configure(kind)
    broken_discovery(monkeypatch)
    response = client.post("/sign-in/start/", {"next": "/"})
    assert response.status_code == 403
    assert_self_plus(response["Content-Security-Policy"], origin)


@pytest.mark.django_db
def test_every_other_response_keeps_form_action_self(signed_in, client, network):
    """Pages, the start redirect itself, and a 404 stay at 'self' alone."""
    from .test_signin import configure

    configure()
    assert signed_in.get("/runs/")["Content-Security-Policy"] == csp.POLICY
    assert signed_in.get("/no-such-page/")["Content-Security-Policy"] == csp.POLICY
    redirect = client.post("/sign-in/start/", {"next": "/"})
    assert redirect.status_code == 302
    assert redirect["Content-Security-Policy"] == csp.POLICY


@pytest.mark.django_db
def test_the_sign_in_page_before_setup_keeps_form_action_self(client):
    """No provider, no origin: there is no button to submit."""
    assert client.get("/sign-in/")["Content-Security-Policy"] == csp.POLICY
