"""Google's answers to a service account's token request, for tests (#4066)."""

import json
from types import SimpleNamespace

import pytest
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
