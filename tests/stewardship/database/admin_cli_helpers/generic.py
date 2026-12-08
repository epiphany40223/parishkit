"""Helpers for proving a page's flow through ``pk-admin get``/``post`` (#2780).

The tests that replace a retired per-page command run the generic verbs
over the authentication service the pages run on, on the web's restricted
login (``test_admin_generic_postgresql.runner``), and read or post a page
the way a script does: a personal-data page only with ``--out``, a saved
document posted back with ``--from``.
"""

import json

from parishkit.stewardship.accounts.cryptography import (
    CodeMacKeyring,
    GeneralKeyring,
    Key,
    TokenPrivateKeyring,
)

from ..credential_builders import TestKeys
from ..test_admin_generic_postgresql import form, runner
from .task_retry import approved_by_browser


def rings():
    """Family keyrings of the right types, for pages that use none of them."""
    return TestKeys(
        GeneralKeyring([Key("g1", "active", b"g" * 32)]),
        CodeMacKeyring([Key("m1", "active", b"m" * 32)]),
        TokenPrivateKeyring([Key("t1", "active", b"t" * 32)]),
    )


def generic(service, monkeypatch, tmp_path, ring=None):
    """A generic-verb runner over ``service`` with ``ring`` (default ``rings()``)."""
    return runner(service, monkeypatch, tmp_path, ring or rings())


def from_browser(monkeypatch, tmp_path, ring=None):
    """A generic runner over the test's authentication runtime, and a
    full-scope session approved from its one signed-in browser.

    Returns ``(run, secret)``; ``run.service`` is the runtime. For the
    report scenarios, whose browser signed in before the test, so the
    session acts as that page's own Administrator.
    """
    from django.conf import settings

    service = settings.STEWARDSHIP_AUTH_RUNTIME
    run = generic(service, monkeypatch, tmp_path, ring)
    run.service = service
    return run, approved_by_browser(service)


def out(run, *argv, secret, extra=b""):
    """One command under ``--out -``: (exit, document or None, summary).

    The payload is the page document (None when nothing was written); the
    summary is the last line of standard error.
    """
    code, payload, err = run.raw(*argv, "--out", "-", secret=secret, extra=extra)
    document = json.loads(payload) if payload else None
    return code, document, json.loads(err.splitlines()[-1])


def with_action(document, action):
    """The document's one form whose hidden ``action`` is ``action``."""
    [found] = [
        item
        for item in document["forms"]
        if (item.get("hidden") or {}).get("action") == action
    ]
    return found


__all__ = ["form", "from_browser", "generic", "out", "rings", "with_action"]
