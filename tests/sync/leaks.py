"""Every form a secret could take on its way into a page, log or error.

Shared by the tests that pin "never rendered, logged or raised" for the
master key (#2444's escrow step) and stored credentials (#2213).
"""

import base64
import html
import json


def _text(form: bytes) -> str:
    """``form`` as text: UTF-8 when it is (a credential's value), else each
    byte as one character (raw key material)."""
    try:
        return form.decode("utf-8")
    except UnicodeDecodeError:
        return form.decode("latin-1")


def encodings(key: bytes) -> list[bytes]:
    """Every form of ``key`` a page could plausibly carry.

    The raw bytes, base64 (standard and URL-safe, padded or not) and hex,
    each also as UTF-8 text of its bytes; and every one of those as a
    template would write it into HTML (``html.escape`` with quotes, as
    Django's autoescape does) or into JSON (``json.dumps``, ASCII-escaped
    or not, without its quotes). A stored service account's key, for
    example, holds quotes and newlines that only appear escaped on a page.
    """
    forms = [
        key,
        base64.b64encode(key),
        base64.urlsafe_b64encode(key),
        base64.b64encode(key).rstrip(b"="),
        base64.urlsafe_b64encode(key).rstrip(b"="),
        key.hex().encode(),
        key.hex().upper().encode(),
    ]
    forms += [form.decode("latin-1").encode() for form in forms]
    escaped = []
    for form in forms:
        text = _text(form)
        escaped += [
            html.escape(text, quote=True).encode(),
            json.dumps(text)[1:-1].encode(),
            json.dumps(text, ensure_ascii=False)[1:-1].encode(),
        ]
    # Without repeats, in a stable order (most forms escape to themselves).
    return list(dict.fromkeys(forms + escaped))


def leaked(secret: bytes, *texts: str | bytes) -> list[bytes]:
    """Return the encodings of ``secret`` that appear in any of ``texts``."""
    blobs = [text.encode() if isinstance(text, str) else text for text in texts]
    return [form for form in encodings(secret) if any(form in blob for blob in blobs)]
