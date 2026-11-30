"""Issuing, claiming and finishing with the one-time setup token.

The token has 256 bits from ``secrets`` (the spec asks for at least 128),
is stored only as its SHA-256 and is compared with
``hmac.compare_digest``, so neither a database copy nor response timing
reveals it. There is nothing to guess at, so sign-in has no rate limiter
(see the core spec's Rejected approaches).
"""

import hashlib
import hmac
import secrets

from django.db import transaction
from django.utils import timezone

from .models import SetupToken

TOKEN_BYTES = 32
CLAIM = "sync_setup_claim"
# Compared against when no token is outstanding, so that case takes the
# same path; no token's SHA-256 is all zeros.
_NO_TOKEN = "0" * 64


def digest(value: str) -> str:
    """Return the SHA-256 (hex) under which a token or claim is stored."""
    return hashlib.sha256(value.encode()).hexdigest()


def issue(scope: str) -> str:
    """Create a new token for ``scope``, replacing any earlier one; return it.

    A replaced token stops working, and so does a wizard session that had
    claimed it.
    """
    token = secrets.token_urlsafe(TOKEN_BYTES)
    SetupToken(digest=digest(token), scope=scope, issued_at=timezone.now()).save()
    return token


def claim(request, candidate: str) -> SetupToken | None:
    """Claim the outstanding token for this browser if ``candidate`` is it.

    Returns the claimed token, or ``None`` if ``candidate`` is wrong or the
    token was already claimed. The session key is rotated, and the session
    then holds a fresh random claim that only it can present.
    """
    with transaction.atomic():
        row = SetupToken.objects.filter(claimed_at__isnull=True).first()
        expected = row.digest if row else _NO_TOKEN
        if not hmac.compare_digest(digest(candidate), expected) or row is None:
            return None
        secret = secrets.token_urlsafe(TOKEN_BYTES)
        row.claim_digest = digest(secret)
        row.claimed_at = timezone.now()
        row.save()
    request.session.cycle_key()
    request.session[CLAIM] = secret
    return row


def used(candidate: str) -> bool:
    """Say whether ``candidate`` is the code another browser already claimed.

    Compared in constant time like ``claim``, so the page can say the code
    was used rather than that it is wrong. A replaced or finished code is
    not stored at all, so it reads as wrong.
    """
    row = SetupToken.objects.filter(claimed_at__isnull=False).first()
    expected = row.digest if row else _NO_TOKEN
    return hmac.compare_digest(digest(candidate), expected) and row is not None


def claimed(request) -> SetupToken | None:
    """Return the token this browser has claimed, if it still stands."""
    secret = request.session.get(CLAIM)
    row = SetupToken.objects.filter(claimed_at__isnull=False).first()
    if not isinstance(secret, str) or row is None:
        return None
    return row if hmac.compare_digest(digest(secret), row.claim_digest) else None


def finish(request, token: SetupToken) -> bool:
    """Invalidate ``token`` and end this browser's wizard session.

    Deletes the row only if it still holds this session's claim, so a
    token that host recovery issued meanwhile survives. Returns whether
    the claim still stood; call inside the transaction that finishes setup.
    """
    deleted, _ = SetupToken.objects.filter(
        pk=token.pk, claim_digest=token.claim_digest
    ).delete()
    request.session.pop(CLAIM, None)
    request.session.cycle_key()
    return bool(deleted)
