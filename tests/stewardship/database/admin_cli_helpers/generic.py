"""Helpers for proving a page's flow through ``pk-admin get``/``post`` (#2780).

The tests that replace a retired per-page command run the generic verbs
over the authentication service the pages run on, on the web's restricted
login (``runner`` below), and read or post a page
the way a script does: a personal-data page only with ``--out``, a saved
document posted back with ``--from``.
"""

import contextlib
import io
import json
from functools import partial

from django.test import override_settings

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.cryptography import (
    CodeMacKeyring,
    GeneralKeyring,
    Key,
    TokenPrivateKeyring,
)
from parishkit.stewardship.deployment import ServiceRole

from ..credential_builders import TestKeys
from ..task_logins import task_login
from .status import without_web_runtimes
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


ORIGIN = "https://campaign.example.org"


def runner(service, monkeypatch, tmp_path, ring):
    """Run generic commands in this process; ``run`` returns (code, doc, stderr).

    ``ring`` holds the test's Family keyrings, which stand in for the web's
    (``admin_cli.load_keyrings``); ``run.loaded`` lists the names each
    invocation loaded. ``run.save(document)`` writes a document to a file
    for ``--from``. Commands inside ``run.one_login()`` share one login.
    """
    rings = {
        "general_encryption": ring.general,
        "family_code_mac": ring.mac,
        "token_public": ring.public,
    }
    loaded = []

    def keyrings(names):
        """The test's rings by name, as ``load_keyrings`` returns the web's."""
        loaded.append(tuple(names))
        return tuple(rings[name] for name in names)

    monkeypatch.setattr(
        "parishkit.stewardship.observability.configure_logging", lambda: None
    )
    monkeypatch.setattr(
        "parishkit.stewardship.deployment.load_deployment", lambda path: object()
    )

    @contextlib.contextmanager
    def admitted(configuration):
        """The test's Django and Valkey stand in for the web's own assembly."""
        yield admin_cli.AdminRuntime(
            store=service.store,
            pairing=automation.PairingStore(
                service.limiter.client, service.limiter.namespace
            ),
            public_origin=ORIGIN,
            setup_complete=service.setup_complete,
            keyrings=keyrings,
        )

    monkeypatch.setattr(admin_cli, "ADMISSION", admitted)
    media, reports = tmp_path / "media", tmp_path / "reports"
    media.mkdir(exist_ok=True)
    reports.mkdir(exist_ok=True)
    outputs = []
    web_login = partial(task_login, ServiceRole.WEB, exact=True, reconnect=True)
    # Whether a login is there already, for the commands inside one_login().
    shared = False

    @contextlib.contextmanager
    def one_login():
        """Run the commands inside on one restricted web login.

        Each command otherwise creates the login, grants it the web's
        privileges and drops it, which costs about as much as reading a
        page: too much for a test that runs hundreds (#3367). The grants are
        the same, and the test's own queries inside run on the login too.
        """
        nonlocal shared
        with web_login():
            shared = True
            try:
                yield
            finally:
                shared = False

    @contextlib.contextmanager
    def command_process():
        """The command's process as the wrapper runs it, for every invocation.

        The restricted web login, no web runtimes, the deployment's own
        host (which its settings allow) and the web's private media and
        reports roots, which the command's own assembly sets
        (``admin_cli.configure_admin_process``).
        """
        with (
            contextlib.nullcontext() if shared else web_login(),
            without_web_runtimes(),
            override_settings(
                ALLOWED_HOSTS=["campaign.example.org"],
                STEWARDSHIP_MEDIA_ROOT=media,
                STEWARDSHIP_REPORTS_ROOT=reports,
            ),
        ):
            yield

    def run(*argv, secret, answer=b""):
        """One command as the wrapper runs it, on the restricted web login."""
        out, err = io.StringIO(), io.StringIO()
        with command_process():
            code = admin_cli.main(
                [*argv, "--config", "web.yaml", "--session-stdin"],
                stdin=io.BytesIO(
                    f"pk-admin-session/1 {secret} {'a' * 64}\n".encode() + answer
                ),
                stdout=out,
                stderr=err,
            )
        outputs.append(out.getvalue() + err.getvalue())
        [document] = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, document, err.getvalue()

    def save(document, name):
        """Write a page document for a later ``--from``."""
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return str(path)

    def raw(*argv, secret, extra=b""):
        """One command whose standard output is bytes (``--out``, ``--html``).

        Returns (code, stdout bytes, stderr text).
        """
        data = io.BytesIO()
        out, err = io.TextIOWrapper(data, encoding="utf-8"), io.StringIO()
        with command_process():
            code = admin_cli.main(
                [*argv, "--config", "web.yaml", "--session-stdin"],
                stdin=io.BytesIO(
                    f"pk-admin-session/1 {secret} {'a' * 64}\n".encode() + extra
                ),
                stdout=out,
                stderr=err,
            )
        out.flush()
        outputs.append(data.getvalue().decode("utf-8", "replace") + err.getvalue())
        return code, data.getvalue(), err.getvalue()

    run.save = save
    run.raw = raw
    run.one_login = one_login
    run.outputs = outputs
    run.loaded = loaded
    return run


def form(document, identifier):
    """The page's one form with this id."""
    [found] = [item for item in document["forms"] if item["id"] == identifier]
    return found
