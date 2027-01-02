"""Verified identity from an OpenID Connect ID token: the sign-in decision.

Everything here works on values, with no request or database, so each
refusal branch can be pinned by a unit test. ``verify_id_token`` checks the
token's signature and standard claims; ``identity_from_claims`` applies the
provider rules from the core spec's Sign-in ("Verified identity"):

* Google: ``email_verified`` must be true, and the address is ``email``.
* Microsoft Entra: the issuer and ``tid`` must be the parish's own tenant,
  and the address is ``preferred_username`` (the UPN), never the
  unverified ``email`` claim. This closes the multi-tenant "nOAuth" hole.

The allowlist and subject-binding checks need the database and live in
``signin.admit``. Every refusal is a ``Refused`` carrying a short reason
code (see ``REASONS``); the code, the issuer and the subject are all that
is ever logged or audited about a token.
"""

import secrets
from dataclasses import dataclass

import jwt

from .providers import ENTRA, GOOGLE, Preset

# Refusal reason codes, in the order the checks run. The decision table in
# docs/specs/sync/core/tasks.md maps each one to the test that pins it.
REASONS = (
    "provider_error",  # cancelled, error callback, bad state, failed exchange
    "token_missing",
    "token_algorithm",
    "token_key",
    "token_invalid",
    "audience",
    "issuer",
    "tenant",
    "nonce",
    "subject",
    "email_unverified",
    "address_missing",
    "not_allowlisted",
    "subject_mismatch",
)

MAX_TOKEN_LENGTH = 16384
# Tolerated clock difference, in seconds, for exp and iat.
LEEWAY = 60


class Refused(Exception):
    """A sign-in refusal, with its reason code and, if known, iss and sub.

    ``address`` is set only when the address isn't on the allowlist. It is for
    the page that the person sees, and never for a log or an audit record.
    """

    def __init__(
        self, reason: str, *, issuer: str = "", subject: str = "", address: str = ""
    ):
        if reason not in REASONS:
            raise ValueError(f"unknown refusal reason {reason!r}")
        super().__init__(reason)
        self.reason = reason
        self.issuer = issuer
        self.subject = subject
        self.address = address


@dataclass(frozen=True)
class Identity:
    """A verified identity: the address to match and its (issuer, subject)."""

    address: str
    issuer: str
    subject: str


def normalize_address(value: object) -> str | None:
    """Return a lower-cased address, or ``None`` if ``value`` is not one."""
    if not isinstance(value, str):
        return None
    address = value.strip().lower()
    local, at, domain = address.partition("@")
    if not (at and local and domain) or len(address) > 254 or " " in address:
        return None
    return address


def verify_id_token(token: object, *, keys: dict, client_id: str) -> dict:
    """Check an ID token's signature, expiry and audience; return its claims.

    Only RS256 is accepted (both providers sign with it), so a token cannot
    choose a weaker or symmetric algorithm. The key must be in the
    provider's published key set (``keys``, a JWKS document). The signature
    is always checked, even after a direct TLS token exchange, so the
    claims never rest on the exchange alone.
    """
    if not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN_LENGTH:
        raise Refused("token_missing")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise Refused("token_invalid") from None
    if header.get("alg") != "RS256":
        raise Refused("token_algorithm")
    jwk = next(
        (key for key in keys.get("keys", ()) if key.get("kid") == header.get("kid")),
        None,
    )
    if jwk is None:
        raise Refused("token_key")
    try:
        key = jwt.PyJWK(jwk, algorithm="RS256").key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=client_id,
            leeway=LEEWAY,
            options={"require": ["iss", "sub", "aud", "exp", "iat"]},
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        raise Refused("token_invalid") from None
    # PyJWT accepts an audience list that merely contains ours; OpenID
    # Connect allows extra audiences only with azp naming us. Accept only
    # this client as the audience.
    if (
        claims["aud"] not in (client_id, [client_id])
        or claims.get("azp", client_id) != client_id
    ):
        raise Refused("audience")
    return claims


def identity_from_claims(
    preset: Preset, claims: dict, *, tenant_id: str = "", nonce: str
) -> Identity:
    """Apply the provider's rules to verified claims and return the identity."""
    issuer = claims.get("iss") if isinstance(claims.get("iss"), str) else ""
    subject = claims.get("sub")
    if not isinstance(subject, str) or not 0 < len(subject) <= 255:
        raise Refused("subject", issuer=issuer)

    def refuse(reason: str):
        return Refused(reason, issuer=issuer, subject=subject)

    if issuer not in preset.issuers:
        raise refuse("issuer")
    if preset.kind == ENTRA and claims.get("tid") != tenant_id.lower():
        raise refuse("tenant")
    token_nonce = claims.get("nonce")
    if not (
        isinstance(token_nonce, str)
        and nonce
        and secrets.compare_digest(token_nonce.encode(), nonce.encode())
    ):
        raise refuse("nonce")
    if preset.kind == GOOGLE:
        if claims.get("email_verified") is not True:
            raise refuse("email_unverified")
        address = normalize_address(claims.get("email"))
    else:
        # The UPN; Entra's "email" claim is not verified and is ignored.
        address = normalize_address(claims.get("preferred_username"))
    if address is None:
        raise refuse("address_missing")
    # Bindings record the canonical issuer, so Google's two accepted forms
    # of its issuer bind the same identity.
    return Identity(address=address, issuer=preset.issuer, subject=subject)
