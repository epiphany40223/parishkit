"""The retired report-email and digest commands are unknown.

Pure tests. #2780 retired every ``report-email`` command: ``list``,
``show``, ``sends``, ``copy`` and ``render`` first, then, once #2779 slice
2g let ``pk-admin post`` submit the Report emails list's row actions and
the editor as drawn, ``send-test``, ``send-now``, ``preview`` and
``confirm``. database/test_admin_generic_report_emails_postgresql.py
drives their pages through ``pk-admin get`` and ``post``.
"""

import io
import json
from uuid import UUID

import pytest

from parishkit.stewardship import admin_cli

SNAPSHOT = UUID("00000000-0000-4000-8000-000000000051")


def test_no_report_email_or_digest_command_is_left():
    """No catalog entry is a report-email or digest command, and no alias."""
    assert not any(
        spec.name.split()[0] in {"report-email", "digest"}
        for spec in admin_cli.COMMANDS
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["digest", "list"],
        ["report-email", "list"],
        ["report-email", "copy", str(SNAPSHOT)],
        ["report-email", "send-now", str(SNAPSHOT), "--yes"],
        ["report-email", "send-test", str(SNAPSHOT)],
        ["report-email", "preview", "--expected-version", "0" * 64],
        ["report-email", "confirm", "--token", "-"],
    ],
)
def test_retired_report_email_commands_are_usage_errors(argv):
    """Each retired command is unknown: a usage error, nothing admitted."""
    out = io.StringIO()
    code = admin_cli.main(
        [*argv, "--config", "web.yaml", "--session-stdin"],
        stdin=io.BytesIO(b""),
        stdout=out,
        stderr=out,
    )
    assert code == 2 and json.loads(out.getvalue())["error"]["code"] == "usage"
