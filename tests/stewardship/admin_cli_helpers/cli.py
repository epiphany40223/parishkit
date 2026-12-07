"""Helpers shared from ``test_admin_cli.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import io
import json

import pytest

from parishkit.stewardship import admin_cli

SECRET = "A" * 43


HOST = "f" * 64


PREAMBLE = f"pk-admin-session/1 {SECRET} {HOST}\n".encode()


def run(argv, stdin=PREAMBLE):
    """Run the admin command line; returns (exit code, document)."""
    out = io.StringIO()
    code = admin_cli.main(argv, stdin=io.BytesIO(stdin), stdout=out, stderr=out)
    return code, json.loads(out.getvalue().splitlines()[-1])


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    """The real logging setup leaves a global stderr handler behind."""
    monkeypatch.setattr(
        "parishkit.stewardship.observability.configure_logging", lambda: None
    )
