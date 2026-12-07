"""The remaining report-email commands' plumbing.

Pure tests: the catalog entries and Send now's confirmation. #2780 retired
``report-email list``, ``show``, ``sends``, ``copy`` and ``render`` (and
with ``copy`` the saved digests' documents), whose pages
database/test_admin_generic_report_emails_postgresql.py reads through
``pk-admin get``.
"""

import io
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship import admin_cli

SNAPSHOT = UUID("00000000-0000-4000-8000-000000000051")


def test_every_report_email_command_has_its_models_fields():
    """Each report-email command's catalog fields are its model's (#1786)."""
    from parishkit.stewardship import admin_report_emails as models

    entries = {entry["name"]: entry for entry in admin_cli.catalog()}
    expected = {
        "report-email send-now": models.ReportEmailSendNow,
        "report-email send-test": models.ReportEmailSendTest,
        "report-email preview": models.ReportEmailPreview,
        "report-email confirm": models.ReportEmailConfirm,
    }
    names = {
        spec.name for spec in admin_cli.COMMANDS if spec.name[:13] == "report-email "
    }
    assert names == set(expected)
    # The digest commands are gone, with no aliases.
    assert not any(spec.name.startswith("digest ") for spec in admin_cli.COMMANDS)
    for name, model in expected.items():
        assert entries[name]["result_fields"] == list(model.field_names()), name
        assert entries[name]["pr"] == 8


def test_send_now_needs_the_confirmation(monkeypatch):
    """Without --yes or a typed yes nothing is sent: exit 4 (#1786)."""
    monkeypatch.setattr(
        "parishkit.stewardship.observability.configure_logging", lambda: None
    )

    monkeypatch.setattr(
        "parishkit.stewardship.deployment.load_deployment", lambda path: object()
    )
    from parishkit.stewardship import admin_report_emails

    called = []
    monkeypatch.setattr(
        admin_report_emails, "send_now", lambda *args, **kwargs: called.append(1)
    )
    lines = ("Send Weekly report now.", "It is sent now to its 2 recipients.")
    monkeypatch.setattr(
        admin_report_emails, "send_now_lines", lambda *a, **k: (lines, None)
    )

    class Runtime:
        """A stand-in admission that yields no runtime."""

        def __enter__(self):
            return None

        def __exit__(self, *error):
            return False

    monkeypatch.setattr(admin_cli, "ADMISSION", lambda configuration: Runtime())
    # The role check that comes before the prompt (#1341) admits.
    monkeypatch.setattr(
        "parishkit.stewardship.admin_changes._admit_change", lambda *a, **k: None
    )
    monkeypatch.setattr(
        admin_cli,
        "admit_session",
        lambda *args: SimpleNamespace(
            automation_session=None, portal_session=None, read_only=False
        ),
    )
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.automation_sessions.close_command_session",
        lambda session: None,
    )
    out, err = io.StringIO(), io.StringIO()
    code = admin_cli.main(
        [
            "report-email",
            "send-now",
            str(SNAPSHOT),
            "--config",
            "web.yaml",
            "--session-stdin",
        ],
        stdin=io.BytesIO(f"pk-admin-session/1 {'A' * 43} {'f' * 64}\n".encode()),
        stdout=out,
        stderr=err,
    )
    assert code == 4 and not called
    assert json.loads(out.getvalue())["error"]["code"] == "confirmation_required"
    assert lines[1] in err.getvalue()
    assert "Type yes to continue" in err.getvalue()
    # No request key was made: nothing was about to be done.
    assert "request key" not in err.getvalue()


@pytest.mark.parametrize(
    "argv",
    [
        ["report-email", "send-now", "not-a-uuid"],
        ["report-email", "send-test"],
        ["digest", "list"],
        # Retired by #2780: unknown now.
        ["report-email", "list"],
        ["report-email", "copy", str(SNAPSHOT)],
    ],
)
def test_malformed_report_email_commands_are_usage_errors(argv):
    """Ids are canonical UUIDs; the retired commands are unknown."""
    out = io.StringIO()
    code = admin_cli.main(
        [*argv, "--config", "web.yaml", "--session-stdin"],
        stdin=io.BytesIO(b""),
        stdout=out,
        stderr=out,
    )
    assert code == 2 and json.loads(out.getvalue())["error"]["code"] == "usage"
