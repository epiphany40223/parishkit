"""Helpers shared from ``test_admin_integration_keys_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from contextlib import contextmanager

import pytest
from django.core import signing
from django.db import connection
from django.db.backends.signals import connection_created

from parishkit.stewardship.accounts import integration_selection_views as selection
from parishkit.stewardship.accounts.key_files import file_fingerprint

from ..role_grants import grant_runtime
from ..test_integration_inline_keys_postgresql import (
    CANDIDATE,
    PRIOR,
    working,  # noqa: F401
)
from . import sample as sample_cli
from .sample import runner


@contextmanager
def existing_web_login(service, **_options):
    """The web login the key fixture's ``isolated_roles`` already created.

    ``runner`` creates its own exact ``pk_stewardship_web`` role, which the
    page's key fixture already owns (and drops, with everything granted to
    it, when the test ends), so the commands run as that role instead, with
    the web's full runtime grants, as ``task_login`` gives its own.

    These grants are a superset of production's web login: ``isolated_roles``
    also grants the role what the credential tests need (for example the
    setup install table and the fresh-principal function). The commands'
    own queries read only what the web login holds, so this is not an
    exact-grant check; the page's code runs on the same role either way.
    """
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.runtime_grants import (
        admit_columns,
        runtime_functions,
        runtime_grants,
    )

    assert service == ServiceRole.WEB
    tables, columns = runtime_grants(service)

    def restrict(sender, connection, **kwargs):
        """Keep every new connection on the web login."""
        with connection.cursor() as cursor:
            cursor.execute('SET SESSION AUTHORIZATION "pk_stewardship_web"')

    with connection.cursor() as cursor:
        grant_runtime(
            cursor, "pk_stewardship_web", tables, columns, runtime_functions(service)
        )
        cursor.execute('SET SESSION AUTHORIZATION "pk_stewardship_web"')
    connection_created.connect(restrict, weak=False)
    try:
        admit_columns(connection, tables, columns)
        yield
    finally:
        connection_created.disconnect(restrict)
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")


@pytest.fixture
def keys(working, monkeypatch):  # noqa: F811
    """The command line over the same service as the signed-in page."""
    monkeypatch.setattr(sample_cli, "task_login", existing_web_login)
    run = runner(working["service"], monkeypatch)
    outputs, tokens = [], []

    def admin(*argv, secret, answer=b""):
        """Run one command, keeping its output for the no-secret check.

        A review's ``preview.token`` is decoded (it is signed, not
        encrypted) and kept apart: it embeds the page's patch, fingerprint
        included, by design; everything else printed is checked as is.
        """
        code, document, errors = run(*argv, secret=secret, answer=answer)
        result = document.get("result") or {}
        printed = repr(document)
        if "preview" in result:
            token = result["preview"]["token"]
            tokens.append(
                signing.loads(token, salt=selection.SALT + result["request_id"])
            )
            printed = printed.replace(token, "<token>")
        outputs.append(printed + errors)
        return code, document, errors

    admin.service = working["service"]
    admin.working = working
    admin.tokens = tokens
    yield admin
    # Nothing printed, on standard output or error, names a key or one of
    # its fingerprints, outside the page's own signed token.
    secrets = [
        CANDIDATE.decode(),
        PRIOR.decode(),
        file_fingerprint(CANDIDATE),
        file_fingerprint(PRIOR),
    ]
    for output in outputs:
        for secret in secrets:
            assert secret not in output
