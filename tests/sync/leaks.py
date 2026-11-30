"""Every form a secret could take on its way into a page, log or error.

Shared by the tests that pin "never rendered, logged or raised" for the
master key (#2444's escrow step) and stored credentials (#2213).
"""

import base64


def encodings(key: bytes) -> list[bytes]:
    """Every form of ``key`` a page could plausibly carry."""
    forms = [
        key,
        base64.b64encode(key),
        base64.urlsafe_b64encode(key),
        base64.b64encode(key).rstrip(b"="),
        base64.urlsafe_b64encode(key).rstrip(b"="),
        key.hex().encode(),
        key.hex().upper().encode(),
    ]
    return forms + [form.decode("latin-1").encode() for form in forms]


def leaked(secret: bytes, *texts: str | bytes) -> list[bytes]:
    """Return the encodings of ``secret`` that appear in any of ``texts``."""
    blobs = [text.encode() if isinstance(text, str) else text for text in texts]
    return [form for form in encodings(secret) if any(form in blob for blob in blobs)]
