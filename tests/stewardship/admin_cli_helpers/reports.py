"""Helpers shared from the retired ``test_admin_reports.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import contextlib
import io
from pathlib import Path
from types import SimpleNamespace

from parishkit.stewardship import admin_cli

PREAMBLE = f"pk-admin-session/1 {'s' * 43} {'a' * 64}\n".encode()


def streaming(monkeypatch, handler):
    """Run a stand-in streaming command; return (code, stdout, stderr)."""
    spec = admin_cli.CommandSpec(
        name="stream probe",
        help="probe",
        handler=handler,
        scope="none",
        changes_state=False,
        result_fields=(),
        pr=0,
        streams=True,
    )
    monkeypatch.setitem(admin_cli.BY_NAME, "stream probe", spec)
    monkeypatch.setattr(
        "parishkit.stewardship.deployment.load_deployment", lambda path: object()
    )
    monkeypatch.setattr(
        admin_cli, "ADMISSION", lambda configuration: contextlib.nullcontext(None)
    )
    raw, err = io.BytesIO(), io.StringIO()
    # Kept until the bytes are read: a collected wrapper closes its buffer.
    stdout = io.TextIOWrapper(raw, encoding="utf-8")
    code = admin_cli.run(
        SimpleNamespace(command_name="stream probe", config=Path("x")),
        stdin=io.BytesIO(PREAMBLE),
        stdout=stdout,
        stderr=err,
    )
    return code, raw.getvalue(), err.getvalue().splitlines()
