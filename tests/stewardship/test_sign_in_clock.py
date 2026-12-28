"""Google's identity token on a server whose clock is a little off (#4066)."""

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.internal import jwtkit
from allauth.socialaccount.providers.base import AuthError
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.http import HttpResponse

from parishkit.stewardship.accounts import authentication
from parishkit.stewardship.accounts.authentication import (
    GoogleBoundary,
    SignedGoogleAdapter,
    TokenTimeRefused,
)
from parishkit.stewardship.observability import SafeJsonFormatter

GOOGLE, STRANGER = (
    rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)
)
CLIENT = "synthetic-client"
HOUR = 3600


@pytest.fixture
def sign_in(rf, monkeypatch):
    """Complete a Google sign-in with a token of the given times and claims."""
    monkeypatch.setattr(jwtkit, "fetch_key", lambda *a: ("RS256", GOOGLE.public_key()))
    monkeypatch.setattr(
        authentication,
        "complete_identity",
        lambda request, subject, email, hosted, *, authenticated_at: HttpResponse(
            authenticated_at.isoformat()
        ),
    )
    now = time.time()
    monkeypatch.setattr(
        authentication,
        "database_now",
        lambda: authentication.datetime.fromtimestamp(now, authentication.UTC),
    )

    def complete(issued, expires, *, key=GOOGLE, algorithm="RS256", **claims):
        """The identity step's answer; ``issued`` and ``expires`` are from now."""
        request = rf.get("/admin/oauth/callback")
        request.stewardship_oauth_state = {
            "data": {"nonce": "synthetic-nonce", "initiated_at": int(now) - 5}
        }
        data = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT,
            "sub": "synthetic-subject",
            "email": "admin@example.org",
            "email_verified": True,
            "nonce": "synthetic-nonce",
            "iat": int(now) + issued,
            "exp": int(now) + expires,
            **claims,
        }
        data = {name: value for name, value in data.items() if value is not None}
        token = jwt.encode(data, key, algorithm=algorithm)
        with pytest.raises(ImmediateHttpResponse) as done:
            SignedGoogleAdapter(request).complete_login(
                request,
                SimpleNamespace(client_id=CLIENT),
                None,
                response={"id_token": token},
            )
        return done.value.response

    return complete


@pytest.mark.parametrize(
    "issued,expires", [(0, HOUR), (20, HOUR + 20), (50, HOUR + 50), (30 - HOUR, -30)]
)
def test_a_minutes_difference_signs_in(sign_in, issued, expires):
    """The clock may be behind Google's or ahead of it by up to a minute, and
    the sign-in is never recorded as later than now."""
    response = sign_in(issued, expires)
    assert response.status_code == 200
    recorded = authentication.datetime.fromisoformat(response.content.decode())
    assert recorded <= authentication.database_now()


@pytest.mark.parametrize(
    "issued,expires,reason",
    [
        (75, HOUR + 75, jwt.ImmatureSignatureError),
        (-75 - HOUR, -75, jwt.ExpiredSignatureError),
        (300, HOUR + 300, jwt.ImmatureSignatureError),
        (-300 - HOUR, -300, jwt.ExpiredSignatureError),
    ],
)
def test_more_than_a_minute_is_refused_for_its_time(sign_in, issued, expires, reason):
    """More than a minute off either way: refused, with the way it is off kept."""
    with pytest.raises(TokenTimeRefused) as refused:
        sign_in(issued, expires)
    assert type(refused.value.__cause__) is reason


def test_a_google_sign_in_from_the_future_is_refused(sign_in):
    """``auth_time`` fits the token's own time but is over a minute ahead."""
    assert sign_in(50, HOUR, auth_time=int(time.time()) + 50).status_code == 200
    with pytest.raises(OAuth2Error):
        sign_in(50, HOUR, auth_time=int(time.time()) + 75)


def test_the_key_comes_from_googles_certificates(monkeypatch):
    """allauth's own ``fetch_key`` runs here: an update that changes this
    private function must fail a test, not every Admin's sign-in."""
    name, now = x509.Name([]), datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(GOOGLE.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .sign(GOOGLE, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )
    asked = []

    class Session:
        """Google's certificate address, answering with one certificate."""

        def __enter__(self):
            return self

        def __exit__(self, *error):
            return False

        def get(self, url, **options):
            """The one certificate, under the key ID ``current``."""
            asked.append(url)
            return SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: {"current": certificate}
            )

    monkeypatch.setattr(
        jwtkit, "get_adapter", lambda: SimpleNamespace(get_requests_session=Session)
    )
    issued = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT,
        "sub": "synthetic-subject",
        "iat": issued,
        "exp": issued + HOUR,
    }

    def token(kid):
        """The same claims, signed by Google's key and naming ``kid``."""
        return jwt.encode(claims, GOOGLE, algorithm="RS256", headers={"kid": kid})

    assert authentication.signed_claims(CLIENT, token("current")) == claims
    assert asked == [authentication.CERTS_URL]
    with pytest.raises(OAuth2Error):
        authentication.signed_claims(CLIENT, token("retired"))


def test_a_token_not_valid_yet_has_the_same_tolerance(sign_in):
    """``nbf`` is checked too when Google sends one."""
    assert sign_in(0, HOUR, nbf=int(time.time()) + 20).status_code == 200
    with pytest.raises(TokenTimeRefused):
        sign_in(0, HOUR, nbf=int(time.time()) + 300)


@pytest.mark.parametrize("times", [(0, HOUR), (20, HOUR), (300, HOUR + 300)])
@pytest.mark.parametrize(
    "wrong",
    [
        {"key": STRANGER},
        {"key": "a-shared-secret-of-more-than-32-bytes", "algorithm": "HS256"},
        {"algorithm": "RS384"},
    ],
)
def test_the_tolerance_never_admits_another_signature(sign_in, times, wrong):
    """Not Google's key or not RS256: refused whatever its times, and never as
    a clock problem, which counts against nobody."""
    with pytest.raises(OAuth2Error) as refused:
        sign_in(*times, **wrong)
    assert not isinstance(refused.value, TokenTimeRefused)


@pytest.mark.parametrize("issued", [0, 20])
@pytest.mark.parametrize(
    "claim",
    [
        {"aud": "another-client"},
        {"iss": "https://attacker.example"},
        {"nonce": "another"},
        {"email_verified": False},
        {"aud": None},
        {"iss": None},
        {"exp": None},
        {"iat": None},
        {"sub": None},
    ],
)
def test_every_other_claim_is_checked_as_before(sign_in, issued, claim):
    """A tolerated time excuses no wrong or missing claim."""
    with pytest.raises(OAuth2Error) as refused:
        sign_in(issued, HOUR, **claim)
    assert not isinstance(refused.value, TokenTimeRefused)


class _Limiter:
    """A limiter that counts failures and is never over its limit."""

    limits = SimpleNamespace(admin_callbacks=10)

    def __init__(self):
        self.counted = 0

    def fingerprint(self, kind, value):
        """Any key of the right shape."""
        return "0" * 64

    def counters(self, counters, *, failure=False):
        """One more failure of an address."""
        self.counted += failure
        return 0

    def failed(self, kind, source, *, identity=""):
        """One more for the deployment-wide detector."""
        self.counted += 1

    def elevated(self, kind):
        """No burst elsewhere."""
        return False


@pytest.mark.parametrize(
    "cause,way",
    [
        (jwt.ImmatureSignatureError, "ImmatureSignatureError"),
        (jwt.ExpiredSignatureError, "ExpiredSignatureError"),
        (None, None),
    ],
)
def test_a_clock_refusal_is_logged_counts_nobody_and_says_so(
    rf, monkeypatch, caplog, cause, way
):
    """Its line reaches the production log with the way the clock is off, and
    nothing of the token; its page gives no other reason. Any other refusal
    still counts and reads as before."""
    limiter, sampled = _Limiter(), []
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    monkeypatch.setattr(authentication, "record_login_rejection", sampled.append)
    request = rf.get("/admin/oauth/callback")
    request.client_address = "192.0.2.1"
    error = OAuth2Error("private")
    if cause is not None:
        error = TokenTimeRefused("private")
        error.__cause__ = cause("private")
    with pytest.raises(ImmediateHttpResponse) as done:
        GoogleBoundary(request).on_authentication_error(
            request, None, error=AuthError.UNKNOWN, exception=error
        )
    response = done.value.response
    assert response.status_code == 403 and sampled == ["admin_login_denied"]
    lines = [
        json.loads(SafeJsonFormatter().format(record))
        for record in caplog.records
        if record.levelname == "WARNING"
    ]
    if cause is None:
        assert limiter.counted == 2 and not lines
        assert b"This can happen if it was cancelled" in response.content
        return
    assert limiter.counted == 0
    assert [line["extra"] for line in lines] == [
        {
            "failure_kind": "sign_in_refused_for_clock",
            "error_class": f"jwt.exceptions.{way}",
        }
    ]
    assert "private" not in json.dumps(lines)
    assert b"date and time on this site's server" in response.content
    assert b"This can happen if" not in response.content
