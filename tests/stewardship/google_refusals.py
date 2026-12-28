"""Google's answers to a service account's token request, for tests (#4066)."""

import io
import json
from types import SimpleNamespace

import pytest
import requests
from google.auth.exceptions import RefreshError
from google.oauth2 import _client as google_client

# Google's words, from general knowledge: a request whose times are off, and a
# deleted key, both with the code invalid_grant.
CLOCK_REFUSED = (
    "Invalid JWT: Token must be a short-lived token (60 minutes) and in a "
    "reasonable timeframe. Check your iat and exp values in the JWT claim."
)
KEY_REFUSED = "Invalid JWT Signature."


def refusal(description, code="invalid_grant", status=400):
    """The error google-auth itself raises for Google's answer."""
    body = {"error": code}
    if description is not None:
        body["error_description"] = description
    answer = SimpleNamespace(status=status, data=json.dumps(body).encode())
    with pytest.raises(RefreshError) as caught:
        google_client.jwt_grant(lambda **kwargs: answer, "https://token", b"jwt")
    return caught.value


def error_body(code, description=""):
    """The JSON of an OAuth error answer."""
    return json.dumps({"error": code, "error_description": description})


# A 403 in the shape of Google's other services, which names no OAuth error.
RATE_LIMITED = json.dumps(
    {"error": {"code": 403, "errors": [{"reason": "rateLimitExceeded"}]}}
)
GOOD_TOKEN = json.dumps({"access_token": "synthetic-token", "expires_in": 3600})

# Every documented code of Google's token address for service accounts, which
# names a fault of the key or its permissions (#4105).
CREDENTIAL_FAULTS = {
    "a deleted key": (400, error_body("invalid_grant", KEY_REFUSED)),
    "no such mailbox": (400, error_body("invalid_grant", "Invalid email or User ID")),
    "no delegation": (401, error_body("unauthorized_client")),
    "an unauthorized scope": (403, error_body("access_denied")),
    "an administrator's policy": (400, error_body("admin_policy_enforced")),
    "an invalid client": (401, error_body("invalid_client")),
    "a deleted client": (401, error_body("deleted_client")),
    "a disabled client": (401, error_body("disabled_client")),
    "an unknown scope": (400, error_body("invalid_scope")),
    "another organization": (403, error_body("org_internal")),
}
# Answers that say nothing about the key: Google is away for a moment.
ODD_ANSWERS = {
    "a wrong clock": (400, error_body("invalid_grant", CLOCK_REFUSED)),
    "an unknown code": (400, error_body("something_new")),
    "a malformed request": (400, error_body("invalid_request")),
    "a code that is no text": (400, json.dumps({"error": ["invalid_grant"]})),
    "a 403 for the rate": (403, RATE_LIMITED),
    "a 403 page": (403, "<html>unusual traffic</html>"),
    "a 404 page": (404, "<html>not found</html>"),
    "a 400 list": (400, "[]"),
    "a redirect": (302, ""),
    "a 429": (429, error_body("rate_limit_exceeded")),
    "a refusal in a 503": (503, error_body("invalid_grant", KEY_REFUSED)),
    "a refusal in a 502": (502, error_body("invalid_grant", KEY_REFUSED)),
    "a 500": (500, "x"),
    "an empty 200": (200, ""),
    "a 200 page": (200, "<html>Sign in to the network</html>"),
    "a 200 in no charset": (200, b"\xff\xfe\xfa"),
    "a 200 without a token": (200, "{}"),
    "a 200 with an empty token": (200, json.dumps({"access_token": None})),
    "a 200 with a broken lifetime": (
        200,
        json.dumps({"access_token": "x", "expires_in": "soon"}),
    ),
    "a 200 past the size limit": (200, " " * 70000 + GOOD_TOKEN),
}


def answer_tokens(monkeypatch, *answers):
    """Let Google's token address give ``answers`` in turn, the last for good.

    One is a status and a body, or the exception of a request that got none.
    The product's own HTTP session, google-auth and the classification all
    run; only the network and the key's signature are left out. Returns the
    addresses asked.
    """
    asked, waiting = [], list(answers)

    def send(adapter, request, **kwargs):
        """One finished HTTP answer."""
        asked.append(request.url)
        answer = waiting.pop(0) if len(waiting) > 1 else waiting[0]
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        response = requests.Response()
        response.headers["Content-Type"] = "application/json; charset=utf-8"
        response.status_code, response.request = status, request
        response.url = request.url
        response.raw = io.BytesIO(body if isinstance(body, bytes) else body.encode())
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return asked


class KeyWithoutSignature:
    """A service account's credentials that ask with google-auth's own client."""

    token = expiry = None

    def refresh(self, request):
        """What google-auth's ``Credentials.refresh`` does after signing."""
        self.token, self.expiry, _ = google_client.jwt_grant(
            request, "https://oauth2.googleapis.com/token", b"synthetic-jwt"
        )
