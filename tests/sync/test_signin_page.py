"""The sign-in page and its outcomes (Sync UI spec, "Sign-in"; UI-R-022).

One page, re-rendered with one notice (icon, title, body) per outcome, and a
page title that names the outcome. The sign-in flow itself is pinned in
``test_signin``; these pin what the person sees.
"""

import html
import logging
import re

import pytest
from django.db import connection

from parishkit.sync.accounts import outcomes, sessions

from .test_signin import (
    AuditRecord,
    allow,
    configure,
    entra_claims,
    finish,
    google_claims,
    start,
)

pytestmark = pytest.mark.django_db


def text(response) -> str:
    """The page as a person reads it (entities decoded)."""
    return html.unescape(response.content.decode())


def notices(page: str) -> list[str]:
    """The notice colour classes on the page, in order."""
    return re.findall(r'<div class="notice notice-(\w+)"', page)


def test_the_plain_page_is_the_card(client, network):
    """The card: the mark and product name, the heading, one introduction
    line, one full-width primary button and the help line, in the bare
    shell (no sidebar) on the sign-in surface."""
    configure()
    response = client.get("/sign-in/?next=/logs/")
    page = text(response)
    assert response.status_code == 200
    assert "<title>Sign in · ParishKit Sync</title>" in page
    assert '<body class="signin-body"' in page
    assert 'class="shell shell-bare"' in page and "<aside" not in page
    assert '<span class="signin-mark" aria-hidden="true">PK</span>' in page
    assert '<p class="signin-parish">ParishKit Sync</p>' in page
    assert "<h1>Sign in to ParishKit Sync</h1>" in page
    assert "Use the Google account a Sync administrator added for you." in page
    assert page.count('class="btn btn-primary signin-btn"') == 1
    assert ">Sign in with Google</button>" in page
    assert "Need access? Ask a Sync administrator to add your address." in page
    assert 'name="next" value="/logs/"' in page
    assert notices(page) == []
    assert "sync/components/signin.css" in page


def test_the_microsoft_wording(client, network):
    """An Entra parish signs in with a Microsoft work account."""
    configure("entra")
    page = text(client.get("/sign-in/"))
    assert "Use the Microsoft work account a Sync administrator" in page
    assert ">Sign in with Microsoft</button>" in page


def test_the_button_has_its_working_words_and_stays_available_in_maintenance(
    client, network
):
    """UI-R-023: the script shows "Signing in…" once pressed; the form is
    exempt from the maintenance lock, as the start view is."""
    configure()
    page = text(client.get("/sign-in/"))
    assert re.search(r"<form [^>]*data-signin[^>]*data-maintenance-exempt", page)
    assert 'data-working="Signing in…"' in page


def test_before_setup_there_is_no_button(client):
    """Without a provider the card says so and offers nothing to press."""
    page = text(client.get("/sign-in/"))
    assert "Sign-in is not set up yet. Finish the setup wizard first." in page
    assert "<form" not in page and "<button" not in page
    assert "signin-help" not in page


def assert_one_notice(page: str, kind: str, icon: str, title: str, body: str):
    """One notice of ``kind`` with its icon (UI-R-022), title and body."""
    assert notices(page) == [kind]
    assert f'#i-{icon}"' in page
    assert f'<p class="notice-title">{title}</p><p>{body}</p>' in page
    # The introduction and help lines make way for the notice.
    assert "signin-lede" not in page and "signin-help" not in page


@pytest.mark.parametrize(
    "provider, claims, used",
    [
        ("google", google_claims(), "You used the email address"),
        ("entra", entra_claims(), "You used the Microsoft 365 sign-in name"),
    ],
)
def test_not_on_the_allowlist(client, network, idp, caplog, provider, claims, used):
    """Refused: the person sees which address they used, and the retry button.
    Nothing else keeps the address: no log, audit record or browser."""
    configure(provider)
    allow("someone-else@example.org")
    with caplog.at_level(logging.DEBUG):
        response = finish(client, network, idp, claims, provider)
    page = text(response)
    shown = f'<p>{used} <bdi class="signin-address">admin@example.org</bdi>.</p>'
    assert page.count("admin@example.org") == page.count(shown) == 1
    page = page.replace(shown, "")
    sync = [one for one in caplog.records if one.name.startswith("parishkit")]
    assert "admin@example.org" not in "".join(one.getMessage() for one in sync)
    assert "admin@example.org" not in str(list(AuditRecord.objects.values()))
    assert "no-store" in response.headers["Cache-Control"]
    assert response.status_code == 403
    assert "<title>Can't sign in · ParishKit Sync</title>" in page
    assert_one_notice(
        page,
        "danger",
        "error",
        "This account can't sign in to Sync",
        "Only people a Sync administrator has added can sign in. Ask one of "
        "them to add it just as it is here, or sign in with a different account.",
    )
    assert ">Sign in with a different account</button>" in page
    assert claims["sub"] not in page


def test_the_address_is_shown_as_text(client, network, idp):
    """It comes from outside, as all of a token does."""
    configure()
    claims = google_claims(email='"<b>x</b>"@example.org')
    page = finish(client, network, idp, claims).content.decode()
    assert "&quot;&lt;b&gt;x&lt;/b&gt;&quot;@example.org" in page
    assert "<b>x" not in page


def test_the_address_belongs_to_a_different_account(client, network, idp):
    """The bound address with another subject: its own words, same retry."""
    configure()
    allow(issuer="https://accounts.google.com", subject="original-subject")
    response = finish(client, network, idp, google_claims())
    page = text(response)
    assert response.status_code == 403
    assert "<title>Can't sign in: a different account · ParishKit Sync</title>" in page
    assert_one_notice(
        page,
        "danger",
        "error",
        "This address belongs to a different account now",
        "The account signing in isn't the one that first used this address, "
        "for example because it was deleted and created again. A Sync "
        "administrator must remove your address and add it back. If you're "
        "the only one, ask your IT administrator to reset it on the server.",
    )
    assert "admin@example.org" not in page and "google-subject" not in page
    assert ">Sign in with a different account</button>" in page


def test_sign_in_did_not_finish(client, network):
    """Cancelled at the provider: a warning, and the usual button."""
    configure()
    query = start(client, next_url="/logs/")
    response = client.get(
        "/sign-in/google/callback/", {"error": "access_denied", "state": query["state"]}
    )
    page = text(response)
    assert response.status_code == 403
    assert "<title>Sign-in didn't finish · ParishKit Sync</title>" in page
    assert_one_notice(
        page,
        "warning",
        "warning",
        "Sign-in didn't finish",
        "Google didn't confirm who you are, so you aren't signed in. Try again.",
    )
    assert ">Sign in with Google</button>" in page
    assert 'name="next" value="/logs/"' in page


def test_every_other_refusal_reads_as_not_finished():
    """Token and provider failures all share the one generic outcome."""
    for reason in ("token_invalid", "nonce", "issuer", "provider_error", "nope"):
        assert outcomes.outcome(reason) is outcomes.OUTCOMES["provider_error"]


def test_signed_out(signed_in, network):
    """Sign out lands on the sign-in page saying so, once; it reminds the
    person they are still signed in to the provider."""
    configure()
    response = signed_in.post("/sign-out/")
    assert response.status_code == 302 and response["Location"] == "/sign-in/"
    page = text(signed_in.get("/sign-in/"))
    assert "<title>Signed out · ParishKit Sync</title>" in page
    assert_one_notice(
        page,
        "success",
        "ok",
        "You're signed out of Sync",
        "You're still signed in to Google in this browser. On a shared "
        "computer, sign out of Google too.",
    )
    assert ">Sign in with Google</button>" in page
    # The flag is spent: a reload is the plain page.
    assert notices(text(signed_in.get("/sign-in/"))) == []


def test_session_expired(signed_in, network, monkeypatch):
    """An idle or absolute expiry sends the person to sign in with the
    session-ended notice, keeping the page they asked for."""
    configure()
    at = signed_in.session[sessions.SIGNED_IN_AT]
    monkeypatch.setattr(sessions, "now", lambda: at + 61 * 60)
    response = signed_in.get("/runs/")
    assert response.status_code == 302
    assert response["Location"] == "/sign-in/?next=/runs/"
    page = text(signed_in.get(response["Location"]))
    assert "<title>Session ended · ParishKit Sync</title>" in page
    assert_one_notice(
        page,
        "info",
        "clock",
        "Your session ended",
        "Sync signs you out after 60 minutes without activity, or 12 hours in "
        "all. Sign in to go back to the page you were on.",
    )
    assert 'name="next" value="/runs/"' in page
    assert notices(text(signed_in.get("/sign-in/"))) == []


def test_an_expired_passive_read_also_sets_the_flag(signed_in, network, monkeypatch):
    """A page's re-check that finds the session ended gets its 401; the
    sign-in page it then links to says the session ended."""
    configure()
    at = signed_in.session[sessions.SIGNED_IN_AT]
    monkeypatch.setattr(sessions, "now", lambda: at + 13 * 3600)
    response = signed_in.get("/session/state", headers={"X-ParishKit-Read": "passive"})
    assert response.status_code == 401
    assert "Your session ended" in text(signed_in.get("/sign-in/"))


def test_unknown_flags_are_ignored(client, network):
    """Only the two known flags render a notice."""
    configure()
    session = client.session
    session[outcomes.SESSION_KEY] = "not_allowlisted"
    session.save()
    page = text(client.get("/sign-in/"))
    assert notices(page) == []
    assert outcomes.SESSION_KEY not in client.session


def test_outcomes_without_a_provider_name_a_generic_one(client):
    """Before setup, a refusal still reads sensibly."""
    page = text(client.post("/sign-in/start/"))
    assert "The identity provider didn't confirm who you are" in page
    assert "<form" not in page


def test_every_outcome_has_distinct_words_and_an_icon_in_the_sprite():
    """UI-R-022: one fixed vocabulary, each outcome with its own words."""
    from pathlib import Path

    import parishkit.ui as ui

    sprite = (Path(ui.__file__).parent / "static/parishkit/icons.svg").read_text()
    seen = set()
    for found in outcomes.OUTCOMES.values():
        assert f'id="i-{found.icon}"' in sprite, found.icon
        assert found.title not in seen and found.body not in seen
        seen.update({found.title, found.body})


@pytest.mark.parametrize("break_it", ["mode", "no_keyring", "tampered"])
def test_an_unreadable_client_secret_closes_sign_in_without_an_error(
    client, caplog, settings, sync_keyring, break_it
):
    """A key file with the wrong mode, a keyring that did not mount, or an
    altered record: the page says sign-in is unavailable (never a 500), the
    button is gone, starting sign-in is refused, and the log says why
    without the secret."""
    configure()
    if break_it == "mode":
        (path,) = sync_keyring.iterdir()
        path.chmod(0o644)
    elif break_it == "no_keyring":
        settings.SYNC_KEYRING_DIR = None
    else:
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE sync_secrets_credential SET ciphertext = zeroblob(40)"
            )
    response = client.get("/sign-in/")
    page = text(response)
    assert response.status_code == 200
    assert "Sign-in is unavailable" in page and notices(page) == ["warning"]
    assert "signin-btn" not in page and "not set up yet" not in page
    caplog.clear()
    started = client.post("/sign-in/start/", {"next": "/"})
    assert started.status_code == 403
    page = text(started)
    assert "Sign-in is unavailable" in page and notices(page) == ["warning"]
    assert "not set up yet" not in page and "didn't finish" not in page
    assert caplog.text.count("Sign-in is unavailable") == 1
    assert "client-secret-value" not in caplog.text
    if break_it == "mode":
        assert str(path) in caplog.text
