"""Fake OpenID Connect provider for sign-in tests: keys, tokens, discovery."""

import json
import time
from dataclasses import dataclass, field

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

CLIENT_ID = "client-123.apps.example"
TENANT = "11111111-2222-3333-4444-555555555555"
OTHER_TENANT = "99999999-8888-7777-6666-555555555555"
GOOGLE_ISSUER = "https://accounts.google.com"
ENTRA_ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"


def rsa_key():
    """A fresh 2048-bit RSA private key."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class FakeProvider:
    """Signs ID tokens with a key published in its JWKS."""

    key: object = field(default_factory=rsa_key)
    kid: str = "test-key"

    def jwks(self) -> dict:
        """The provider's published key set."""
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [{**jwk, "kid": self.kid, "alg": "RS256", "use": "sig"}]}

    def token(self, claims: dict, *, key=..., headers=None, algorithm="RS256"):
        """Sign ``claims`` (defaults filled in) into an ID token.

        ``key`` defaults to the provider's own key; pass ``None`` with
        ``algorithm="none"`` for an unsigned token.
        """
        now = int(time.time())
        body = {"aud": CLIENT_ID, "iat": now, "exp": now + 300, **claims}
        body = {name: value for name, value in body.items() if value is not None}
        return jwt.encode(
            body,
            self.key if key is ... else key,
            algorithm=algorithm,
            headers={"kid": self.kid, **(headers or {})},
        )


def google_claims(**overrides) -> dict:
    """A valid Google ID token's identity claims."""
    return {
        "iss": GOOGLE_ISSUER,
        "sub": "google-subject-1",
        "email": "Admin@Example.org",
        "email_verified": True,
        "nonce": "the-nonce",
        **overrides,
    }


def entra_claims(**overrides) -> dict:
    """A valid single-tenant Entra ID token's identity claims."""
    return {
        "iss": ENTRA_ISSUER,
        "tid": TENANT,
        "sub": "entra-subject-1",
        "preferred_username": "admin@example.org",
        "nonce": "the-nonce",
        **overrides,
    }
