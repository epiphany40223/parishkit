"""ID-token verification and the provider rules, one test per refusal branch.

The decision table in docs/specs/sync/core/tasks.md names these tests.
"""

import time

import pytest

from parishkit.sync.accounts.identity import (
    REASONS,
    Refused,
    identity_from_claims,
    normalize_address,
    verify_id_token,
)
from parishkit.sync.accounts.providers import ENTRA, GOOGLE, preset, valid_tenant_id

from .oidc import (
    CLIENT_ID,
    ENTRA_ISSUER,
    GOOGLE_ISSUER,
    OTHER_TENANT,
    TENANT,
    FakeProvider,
    entra_claims,
    google_claims,
    rsa_key,
)


@pytest.fixture(scope="module")
def idp():
    """One fake provider (key generation is slow) for the whole module."""
    return FakeProvider()


def verify(idp, token):
    """Verify ``token`` against the fake provider's keys."""
    return verify_id_token(token, keys=idp.jwks(), client_id=CLIENT_ID)


def refused(reason):
    """Expect a refusal with ``reason``."""
    return pytest.raises(Refused, match=f"^{reason}$")


GOOGLE = preset(GOOGLE)
ENTRA = preset(ENTRA, TENANT)


def google(claims, nonce="the-nonce"):
    """Apply the Google rules."""
    return identity_from_claims(GOOGLE, claims, nonce=nonce)


def entra(claims, nonce="the-nonce"):
    """Apply the Entra rules for the parish tenant."""
    return identity_from_claims(ENTRA, claims, tenant_id=TENANT, nonce=nonce)


# --- verify_id_token ---------------------------------------------------------


def test_valid_token_verifies(idp):
    """A correctly signed, current token for this client verifies."""
    claims = verify(idp, idp.token(google_claims()))
    assert claims["sub"] == "google-subject-1"


@pytest.mark.parametrize("token", [None, "", 5, "x" * 16385])
def test_token_missing(token):
    """No usable ID token in the token response is refused."""
    with refused("token_missing"):
        verify_id_token(token, keys={"keys": []}, client_id=CLIENT_ID)


def test_token_not_a_jwt(idp):
    """A string that is not a JWT is refused."""
    with refused("token_invalid"):
        verify(idp, "not.a.jwt")


def test_token_symmetric_algorithm(idp):
    """An HS256 token (key confusion) is refused before any key is used."""
    token = idp.token(
        google_claims(), key="a-shared-secret-long-enough-for-hs256!", algorithm="HS256"
    )
    with refused("token_algorithm"):
        verify(idp, token)


def test_token_unsigned(idp):
    """An unsigned (alg none) token is refused."""
    token = idp.token(google_claims(), key=None, algorithm="none")
    with refused("token_algorithm"):
        verify(idp, token)


def test_token_unknown_key(idp):
    """A token signed with a key the provider does not publish is refused."""
    with refused("token_key"):
        verify(idp, idp.token(google_claims(), headers={"kid": "other"}))


def test_token_bad_signature(idp):
    """A token signed by another key under the published key ID is refused."""
    with refused("token_invalid"):
        verify(idp, idp.token(google_claims(), key=rsa_key()))


def test_token_expired(idp):
    """An expired token is refused (beyond the clock leeway)."""
    now = int(time.time())
    token = idp.token(google_claims(iat=now - 900, exp=now - 120))
    with refused("token_invalid"):
        verify(idp, token)


@pytest.mark.parametrize("claim", ["iss", "sub", "iat", "exp"])
def test_token_missing_required_claim(idp, claim):
    """A token missing a required claim is refused."""
    with refused("token_invalid"):
        verify(idp, idp.token(google_claims(**{claim: None})))


def test_token_for_another_client(idp):
    """A token issued to another OAuth client is refused."""
    with refused("token_invalid"):
        verify(idp, idp.token(google_claims(aud="someone-else")))


@pytest.mark.parametrize(
    "extra", [{"aud": [CLIENT_ID, "someone-else"]}, {"azp": "someone-else"}]
)
def test_token_shared_audience(idp, extra):
    """A token also meant for another client, or authorized by one, is refused."""
    with refused("audience"):
        verify(idp, idp.token(google_claims(**extra)))


# --- identity_from_claims: common -----------------------------------------


@pytest.mark.parametrize("subject", ["", 5, "x" * 256])
def test_subject_unusable(subject):
    """An empty, non-string or oversized subject is refused."""
    with refused("subject"):
        google(google_claims(sub=subject))


@pytest.mark.parametrize("nonce", [None, "", "another-nonce", 5])
def test_nonce_mismatch(nonce):
    """A token without this sign-in's nonce (a replayed token) is refused."""
    with refused("nonce"):
        google(google_claims(nonce=nonce))


def test_no_expected_nonce():
    """A callback whose state carried no nonce is refused."""
    with refused("nonce"):
        google(google_claims(nonce=""), nonce="")


def test_refusals_carry_only_issuer_and_subject():
    """A refusal of a token records its issuer and subject, nothing else. Only
    ``signin.admit`` adds the address, for the page."""
    with pytest.raises(Refused) as caught:
        google(google_claims(email_verified=False))
    assert (caught.value.issuer, caught.value.subject) == (
        GOOGLE_ISSUER,
        "google-subject-1",
    )
    assert caught.value.address == ""
    assert "x@y.example" not in repr(Refused("not_allowlisted", address="x@y.example"))


def test_unknown_reason_is_a_bug():
    """Only the enumerated reasons exist."""
    with pytest.raises(ValueError):
        Refused("made_up")
    assert len(set(REASONS)) == len(REASONS)


# --- Google ---------------------------------------------------------------


def test_google_admits_verified_email():
    """A verified Google address is the identity, lower-cased."""
    identity = google(google_claims())
    assert identity.address == "admin@example.org"
    assert (identity.issuer, identity.subject) == (GOOGLE_ISSUER, "google-subject-1")


def test_google_bare_issuer_form():
    """Google's bare issuer form is accepted and recorded canonically."""
    identity = google(google_claims(iss="accounts.google.com"))
    assert identity.issuer == GOOGLE_ISSUER


@pytest.mark.parametrize("verified", [False, "true", None, 1])
def test_google_email_unverified(verified):
    """Only email_verified exactly true is accepted."""
    with refused("email_unverified"):
        google(google_claims(email_verified=verified))


@pytest.mark.parametrize("email", [None, "", "not-an-address", 5])
def test_google_address_missing(email):
    """A verified token without a usable address is refused."""
    with refused("address_missing"):
        google(google_claims(email=email))


def test_google_rejects_other_issuers():
    """A Google sign-in refuses a token from any other issuer."""
    with refused("issuer"):
        google(google_claims(iss=ENTRA_ISSUER))


# --- Microsoft Entra ------------------------------------------------------


def test_entra_admits_the_upn():
    """The UPN (preferred_username) is the identity."""
    identity = entra(entra_claims())
    assert identity.address == "admin@example.org"
    assert identity.issuer == ENTRA_ISSUER


def test_entra_ignores_the_email_claim():
    """The unverified email claim never chooses the address."""
    claims = entra_claims(email="someone-else@example.org")
    assert entra(claims).address == "admin@example.org"


def test_entra_without_upn_is_refused_even_with_email():
    """No UPN means no address, whatever the email claim says."""
    with refused("address_missing"):
        entra(entra_claims(preferred_username=None, email="admin@example.org"))


def test_entra_noauth_token_from_another_tenant():
    """nOAuth: another tenant's token naming our admin's address is refused."""
    attacker = entra_claims(
        iss=f"https://login.microsoftonline.com/{OTHER_TENANT}/v2.0",
        tid=OTHER_TENANT,
        preferred_username="admin@example.org",
        email="admin@example.org",
    )
    with refused("issuer"):
        entra(attacker)


@pytest.mark.parametrize(
    "issuer",
    [
        "https://login.microsoftonline.com/common/v2.0",
        "https://login.microsoftonline.com/{tenantid}/v2.0",
        f"https://sts.windows.net/{TENANT}/",
    ],
)
def test_entra_multi_tenant_and_v1_issuers(issuer):
    """Multi-tenant placeholders and the v1 issuer are refused."""
    with refused("issuer"):
        entra(entra_claims(iss=issuer))


@pytest.mark.parametrize("tid", [OTHER_TENANT, None, ""])
def test_entra_tenant_mismatch(tid):
    """The tenant claim must be the parish's own tenant."""
    with refused("tenant"):
        entra(entra_claims(tid=tid))


# --- presets and addresses ------------------------------------------------


@pytest.mark.parametrize(
    "value,ok",
    [
        (TENANT, True),
        (TENANT.upper(), True),
        ("common", False),
        ("organizations", False),
        ("consumers", False),
        ("example.onmicrosoft.com", False),
        ("", False),
        (None, False),
    ],
)
def test_tenant_ids(value, ok):
    """Only a GUID pins a tenant."""
    assert valid_tenant_id(value) is ok


def test_entra_preset_needs_a_tenant():
    """An Entra preset without a GUID tenant cannot be built."""
    with pytest.raises(ValueError):
        preset("entra", "common")
    with pytest.raises(ValueError):
        preset("other")


def test_presets_pin_issuers():
    """Each preset's issuer is fixed, not read from discovery."""
    assert preset("google").issuers == {GOOGLE_ISSUER, "accounts.google.com"}
    assert preset("entra", TENANT).issuers == {ENTRA_ISSUER}
    assert "profile" in preset("entra", TENANT).scopes


@pytest.mark.parametrize(
    "value,expected",
    [
        (" Admin@Example.ORG ", "admin@example.org"),
        ("a@b", "a@b"),
        ("no-at", None),
        ("@example.org", None),
        ("a b@example.org", None),
        (None, None),
    ],
)
def test_normalize_address(value, expected):
    """Addresses compare lower-cased and trimmed; junk is not an address."""
    assert normalize_address(value) == expected
