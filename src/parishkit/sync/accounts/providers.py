"""Identity-provider presets: Google and single-tenant Microsoft Entra.

Each preset fixes the OpenID Connect discovery URL, the exact issuer an ID
token must carry, and the scopes to request. The issuer is pinned here,
never taken from the provider's discovery document, so a token from any
other issuer (another Entra tenant above all) is refused.
"""

import uuid
from dataclasses import dataclass

GOOGLE = "google"
ENTRA = "entra"
KINDS = (GOOGLE, ENTRA)
# What the pages call each provider ("Sign in with Google").
NAMES = {GOOGLE: "Google", ENTRA: "Microsoft"}
# Where each provider's authorization endpoint lives: the one origin, beyond
# Sync's own, that the sign-in page's form may submit to (``csp``). Entra's
# is the same for every tenant; the tenant is in the path.
AUTHORIZATION_ORIGINS = {
    GOOGLE: "https://accounts.google.com",
    ENTRA: "https://login.microsoftonline.com",
}


@dataclass(frozen=True)
class Preset:
    """Where to find a provider and what its tokens must say."""

    kind: str
    discovery_url: str
    issuers: frozenset[str]
    scopes: tuple[str, ...]

    @property
    def issuer(self) -> str:
        """The canonical issuer, recorded in bindings for every accepted form."""
        return self.discovery_url


def valid_tenant_id(value: str) -> bool:
    """Say whether ``value`` is an Entra tenant ID (a GUID).

    Only a GUID pins one tenant. The multi-tenant aliases ``common``,
    ``organizations`` and ``consumers``, and domain names, are refused.
    """
    try:
        return str(uuid.UUID(value)) == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False


def preset(kind: str, tenant_id: str = "") -> Preset:
    """Return the preset for ``kind``; Entra needs its tenant ID (a GUID)."""
    if kind == GOOGLE:
        # Google documents both forms of its issuer.
        return Preset(
            kind,
            "https://accounts.google.com",
            frozenset({"https://accounts.google.com", "accounts.google.com"}),
            ("openid", "email"),
        )
    if kind == ENTRA:
        if not valid_tenant_id(tenant_id):
            raise ValueError("Microsoft Entra needs the tenant ID, a GUID.")
        url = f"https://login.microsoftonline.com/{tenant_id.lower()}/v2.0"
        # "profile" brings preferred_username, the address that is matched.
        return Preset(kind, url, frozenset({url}), ("openid", "profile", "email"))
    raise ValueError(f"Unknown identity provider: {kind!r}")
