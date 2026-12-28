"""A sign-in that fails at Google counts against nobody's network (#4105)."""

import json
import time
from types import SimpleNamespace

import jwt
import pytest
import requests
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.providers.google.views import ACCESS_TOKEN_URL
from allauth.socialaccount.providers.oauth2.client import OAuth2Client, OAuth2Error

from parishkit.stewardship.accounts import authentication
from parishkit.stewardship.accounts.authentication import GoogleBoundary
from parishkit.stewardship.observability import SafeJsonFormatter

from .google_refusals import answer_tokens, error_body
from .test_sign_in_clock import CLIENT, GOOGLE, _Limiter

FAILURES = {
    "429": (429, error_body("rate_limit_exceeded")),
    "500": (500, "x"),
    "a refusal in a 503": (503, error_body("invalid_grant")),
    "an empty 200": (200, ""),
    "a 200 page": (200, "<html>Sign in to the network</html>"),
    "a 200 list": (200, "[]"),
    "no answer in time": requests.ReadTimeout("private"),
    "no connection": requests.ConnectionError("private"),
}
# What a visitor can bring about with a made-up or changed request.
VISITORS = {
    "a made-up code": (400, error_body("invalid_grant", "Malformed auth code.")),
    "a 400 page": (400, "<html>bad request</html>"),
    "a 413 page": (413, "<html>too large</html>"),
    "a 403": (403, "{}"),
    "no token": (200, "{}"),
}


def exchange(rf):
    """Ask for a token with allauth's own client; return what it raises."""
    client = OAuth2Client(
        rf.get("/"), CLIENT, "s", "POST", ACCESS_TOKEN_URL, "https://example.org/"
    )
    with pytest.raises(Exception) as failed:
        client.get_access_token("synthetic-code")
    return failed.value


def certificates(rf):
    """Finish with a token Google signed; return what fetching the key raises."""
    request = rf.get("/admin/oauth/callback")
    request.stewardship_oauth_state = {"data": {"nonce": "synthetic-nonce"}}
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT, "sub": "x"}
    token = jwt.encode(
        claims | {"iat": now, "exp": now + 60},
        GOOGLE,
        algorithm="RS256",
        headers={"kid": "current"},
    )
    with pytest.raises(Exception) as failed:
        authentication.SignedGoogleAdapter(request).complete_login(
            request,
            SimpleNamespace(client_id=CLIENT),
            None,
            response={"id_token": token},
        )
    return failed.value


@pytest.fixture
def finish(rf, monkeypatch):
    """End a sign-in with an error; return the answer and what counted it."""
    limiter, sampled = _Limiter(), []
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    monkeypatch.setattr(authentication, "record_login_rejection", sampled.append)

    def end(error):
        """What the browser gets, and how often a limit counted it."""
        request = rf.get("/admin/oauth/callback")
        request.client_address = "192.0.2.1"
        with pytest.raises(ImmediateHttpResponse) as done:
            GoogleBoundary(request).on_authentication_error(
                request, None, exception=error
            )
        assert sampled == ["admin_login_denied"]
        return done.value.response, limiter.counted

    return end


@pytest.mark.parametrize("ask", [exchange, certificates])
@pytest.mark.parametrize("answer", FAILURES.values(), ids=FAILURES)
def test_googles_failure_counts_against_nobody(
    rf, monkeypatch, caplog, finish, ask, answer
):
    """At either address; the log names the error's type and nothing else."""
    answer_tokens(monkeypatch, answer)
    error = ask(rf)
    assert isinstance(error, requests.RequestException)
    response, counted = finish(error)
    assert response.status_code == 403 and counted == 0
    assert b"didn't finish" in response.content.replace(b"&#x27;", b"'").replace(
        "\u2019".encode(), b"'"
    )
    (line,) = [
        json.loads(SafeJsonFormatter().format(record))
        for record in caplog.records
        if record.levelname == "WARNING"
    ]
    assert line["extra"] == {
        "failure_kind": "sign_in_failed_at_google",
        "error_class": f"{type(error).__module__}.{type(error).__qualname__}",
    }
    assert "private" not in json.dumps(line)


@pytest.mark.parametrize("answer", VISITORS.values(), ids=VISITORS)
def test_what_a_visitor_can_bring_about_counts(rf, monkeypatch, finish, answer):
    """A refused code is Google's judgement, in whatever form it comes."""
    answer_tokens(monkeypatch, answer)
    error = exchange(rf)
    assert isinstance(error, OAuth2Error)
    response, counted = finish(error)
    # Once for the network and once for the deployment-wide detector.
    assert response.status_code == 403 and counted == 2


def test_an_error_claimed_in_the_address_counts(finish):
    """Anybody can write ``error=server_error`` there, so nothing is believed."""
    assert finish(None)[1] == 2


def test_the_certificates_address_failing_is_never_the_visitors(
    rf, monkeypatch, finish
):
    """Nothing of the visitor's is sent there, so even a 404 is Google's."""
    answer_tokens(monkeypatch, (404, "<html>not found</html>"))
    assert finish(certificates(rf))[1] == 0
