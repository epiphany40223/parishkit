"""Credential kinds: what each kind's value looks like, and its provider check.

A kind says which fields an administrator fills in (the Credentials page
draws them), turns those fields into the one string the store encrypts, and
reads back the facts that are safe to show (such as a service account's
address, never its private key). A module's credential slot names the kinds
it accepts (``slots.Slot``).

Each kind may have a **provider check**, registered by the module that talks
to that provider (#2219–#2224 supply them): a new or replaced value must pass
it before it is saved, and a failed check keeps the old value. A kind with no
check yet saves without one, and its credentials read "Not checked" until a
check passes (credential-store spec, "Display and reveal").
"""

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

# A plain address check: the subject is an account in the parish's domain,
# and Google itself refuses a wrong one, so this only catches typing slips.
ADDRESS = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+\Z")
# A single token: printable, no spaces (API keys, Slack tokens).
TOKEN = re.compile(r"[\x21-\x7e]+\Z")
MAX_TOKEN = 4096
# A PEM private key as Google writes it: the markers around base64 lines.
PEM_KEY = re.compile(
    r"-----BEGIN PRIVATE KEY-----\n(?:[A-Za-z0-9+/=]+\n)+-----END PRIVATE KEY-----\n?\Z"
)
LOGGER = logging.getLogger(__name__)


class InvalidValue(ValueError):
    """A field's value has the wrong shape; ``field`` says which one.

    The message is for the page, beside that field, and never repeats the
    value.
    """

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


class CheckFailed(Exception):
    """The provider refused the value; the message says why, without it."""


@dataclass(frozen=True)
class Field:
    """One input on the Credentials page for a kind.

    ``secret`` fields are password inputs that are never filled back in.
    """

    name: str
    label: str
    secret: bool = True
    multiline: bool = False


@dataclass(frozen=True)
class Kind:
    """One kind of credential (see the module docstring)."""

    name: str
    label: str
    fields: tuple[Field, ...]
    build: Callable[[Mapping[str, str]], str]
    facts: Callable[[str], dict[str, str]] = lambda value: {}
    # When the credential stops working unless an administrator acts (not
    # an access token the core refreshes by itself); None if never.
    expires_at: Callable[[str], datetime | None] = lambda value: None
    # Whether the value can be used yet (an OAuth client needs the
    # provider's authorization first).
    ready: Callable[[str], bool] = lambda value: True
    # Merge a replacement into the stored value (an OAuth client keeps its
    # tokens when only its secret changes).
    carry: Callable[[str, str], str] = lambda old, new: new
    # The part of the value the Credentials page fingerprints: the part an
    # administrator entered, so the fingerprint changes only when they
    # replace it (an OAuth client's tokens change on every refresh).
    identity: Callable[[str], str] = lambda value: value
    # The address that starts the provider's authorization (OAuth's
    # Connect or Reconnect) for the credential with this internal name, or
    # None when it cannot start now. None here means the kind has no
    # connect flow; #2221 supplies the first. See ``credentials.connect_url``.
    connect_url: Callable[[str], str | None] | None = None
    # The stored values of the non-secret fields (``Field.secret`` false),
    # by field name, so the Replace form starts from them; never a secret.
    shown: Callable[[str], dict[str, str]] = lambda value: {}
    # Whether an administrator may reveal the stored value on the
    # credential's own page (``credentials.reveal``). Not for an OAuth
    # client, whose value holds the provider's tokens.
    revealable: bool = True


def _token(fields: Mapping[str, str], name: str, label: str) -> str:
    """Return one required single-token field, stripped, or refuse it."""
    value = (fields.get(name) or "").strip()
    if not value:
        raise InvalidValue(name, f"Enter the {label}.")
    if len(value) > MAX_TOKEN or not TOKEN.match(value):
        raise InvalidValue(
            name, f"The {label} is one word with no spaces; copy it again."
        )
    return value


def _api_key(fields: Mapping[str, str]) -> str:
    """An API key is the key itself."""
    return _token(fields, "key", "API key")


def _slack_token(fields: Mapping[str, str]) -> str:
    """A Slack bot or user token (``xoxb-…`` or ``xoxp-…``)."""
    value = _token(fields, "token", "Slack token")
    if not value.startswith(("xoxb-", "xoxp-")):
        raise InvalidValue(
            "token", "A Slack token starts with “xoxb-” (bot) or “xoxp-” (user)."
        )
    return value


def _service_account(fields: Mapping[str, str]) -> str:
    """A Google service account's JSON key plus the account it acts as.

    The stored value is JSON: ``{"key": <the key file>, "subject": ...}``.
    """
    text = (fields.get("key_json") or "").strip()
    if not text:
        raise InvalidValue("key_json", "Paste the service account's JSON key.")
    try:
        key = json.loads(text)
    except ValueError:
        key = None
    if not (
        isinstance(key, dict)
        and key.get("type") == "service_account"
        and isinstance(key.get("client_email"), str)
        and ADDRESS.match(key["client_email"])
        and isinstance(key.get("private_key_id"), str)
        and key["private_key_id"]
        and isinstance(key.get("private_key"), str)
        and PEM_KEY.match(key["private_key"])
    ):
        raise InvalidValue(
            "key_json",
            "This is not a service account's JSON key. Download a new key "
            "for the service account and paste the whole file.",
        )
    subject = (fields.get("subject") or "").strip().lower()
    if not ADDRESS.match(subject):
        raise InvalidValue(
            "subject",
            "Enter the address of the account the service account acts as, "
            "such as admin@parish.org.",
        )
    return json.dumps({"key": key, "subject": subject}, sort_keys=True)


def _service_account_facts(value: str) -> dict[str, str]:
    """The service account's address and subject (never the key)."""
    data = json.loads(value)
    return {
        "Service account": data["key"]["client_email"],
        "Acts as": data["subject"],
    }


def _service_account_shown(value: str) -> dict[str, str]:
    """The Replace form's non-secret field: the address it acts as."""
    return {"subject": json.loads(value)["subject"]}


def _oauth(fields: Mapping[str, str]) -> str:
    """An OAuth client; its tokens arrive later from the provider.

    The stored value is JSON with ``client_id``, ``client_secret`` and, once
    the provider has authorized Sync, ``access_token``, ``refresh_token`` and
    ``expires_at`` (ISO 8601). See ``with_tokens``.
    """
    return json.dumps(
        {
            "client_id": _token(fields, "client_id", "client ID"),
            "client_secret": _token(fields, "client_secret", "client secret"),
        },
        sort_keys=True,
    )


TOKEN_FIELDS = ("access_token", "refresh_token", "expires_at", "refresh_expires_at")


def with_tokens(
    value: str,
    *,
    access: str,
    refresh: str,
    expires: datetime,
    refresh_expires: datetime | None = None,
) -> str:
    """Return an OAuth value with new tokens (the refresh job stores it).

    ``expires`` is the access token's expiry, which the core refreshes
    before it comes; ``refresh_expires`` is the refresh token's, if the
    provider gives one: after it, an administrator must authorize again.
    """
    data = json.loads(value)
    data.update(
        access_token=access,
        refresh_token=refresh,
        expires_at=expires.isoformat(),
        refresh_expires_at=refresh_expires.isoformat() if refresh_expires else None,
    )
    return json.dumps(data, sort_keys=True)


def _oauth_facts(value: str) -> dict[str, str]:
    """The client ID, and whether the provider has authorized Sync yet."""
    data = json.loads(value)
    return {
        "Client ID": data["client_id"],
        "Authorized": "Yes" if data.get("refresh_token") else "Not yet",
    }


def _oauth_shown(value: str) -> dict[str, str]:
    """The Replace form's non-secret field: the client ID."""
    return {"client_id": json.loads(value)["client_id"]}


def _oauth_expiry(value: str) -> datetime | None:
    """When the refresh token expires, if the provider gave it an expiry.

    Not the access token's: that lasts hours and the core refreshes it.
    """
    expires = json.loads(value).get("refresh_expires_at")
    return datetime.fromisoformat(expires) if expires else None


def _oauth_ready(value: str) -> bool:
    """Whether the provider has authorized Sync (there is a refresh token)."""
    return bool(json.loads(value).get("refresh_token"))


def _oauth_identity(value: str) -> str:
    """The client ID and secret, without the tokens a refresh replaces."""
    data = json.loads(value)
    return json.dumps(
        {"client_id": data["client_id"], "client_secret": data["client_secret"]},
        sort_keys=True,
    )


def _oauth_carry(old: str, new: str) -> str:
    """Keep the tokens when the client ID is unchanged (a new secret only).

    A different client must be authorized again, so its tokens go.
    """
    before, after = json.loads(old), json.loads(new)
    if before.get("client_id") == after["client_id"]:
        after.update({k: before[k] for k in TOKEN_FIELDS if before.get(k)})
    return json.dumps(after, sort_keys=True)


KINDS: dict[str, Kind] = {
    kind.name: kind
    for kind in (
        Kind("api_key", "API key", (Field("key", "API key"),), _api_key),
        Kind(
            "google_service_account",
            "Google service account",
            (
                Field("key_json", "JSON key", multiline=True),
                Field("subject", "Acts as (an administrator's address)", secret=False),
            ),
            _service_account,
            facts=_service_account_facts,
            shown=_service_account_shown,
        ),
        Kind(
            "oauth",
            "OAuth client",
            (
                Field("client_id", "Client ID", secret=False),
                Field("client_secret", "Client secret"),
            ),
            _oauth,
            facts=_oauth_facts,
            expires_at=_oauth_expiry,
            ready=_oauth_ready,
            carry=_oauth_carry,
            identity=_oauth_identity,
            shown=_oauth_shown,
            revealable=False,
        ),
        Kind(
            "slack_token",
            "Slack token",
            (Field("token", "Slack token"),),
            _slack_token,
        ),
    )
}

# Provider checks by kind name; see ``register_check``.
CHECKS: dict[str, Callable[[str], None]] = {}


def register_check(kind: str, check: Callable[[str], None]) -> None:
    """Register the provider check for ``kind`` (one per kind).

    ``check(value)`` returns if the provider accepts the value and raises
    ``CheckFailed`` with a message for the page if not. A module registers
    its check when its app is ready.
    """
    if kind not in KINDS:
        raise ValueError(f"Unknown credential kind {kind!r}.")
    if CHECKS.get(kind, check) is not check:
        raise ValueError(f"The {kind!r} kind already has a provider check.")
    CHECKS[kind] = check


def run_check(kind: str, value: str) -> bool:
    """Check ``value`` with its provider; say whether a check ran.

    Returns ``True`` when a check passed and ``False`` when the kind has no
    check yet (the credential then reads "Not checked"). Raises
    ``CheckFailed`` when the provider refuses it, and also when the check
    itself fails (a network error, a bug): such errors can carry the value
    (an HTTP client's URL or headers), so only the kind and the error's type
    are logged, and nothing is chained.
    """
    check = CHECKS.get(kind)
    if check is None:
        return False
    try:
        check(value)
    except CheckFailed:
        raise
    except Exception as exc:
        LOGGER.warning(
            "The %s provider check failed with %s.", kind, type(exc).__name__
        )
        raise CheckFailed(
            "Sync could not check this with the provider just now. Try again "
            "in a few minutes."
        ) from None
    return True
