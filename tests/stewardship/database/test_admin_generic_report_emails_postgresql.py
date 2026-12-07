"""Report emails read and previewed through ``pk-admin get``/``post``.

#2780 retired ``report-email list``, ``show``, ``sends``, ``copy`` and
``render``. Each page's flow works through the generic interface (#2779),
proved here end to end on the restricted web login: the Report emails
list with its sends, one report's Edit page, a send's saved copy, a Daily
and a Weekly report saved before report emails, and the row's Preview.

``report-email send-test``, ``send-now``, ``preview`` and ``confirm``
stay for now: the list's Send a test to me, Send now, Pause and Resume
name their report through a script (a dialog or the row's button), not
through a form ``post`` can submit, and the editor's Review and Send a
test to me need the time zone and blocks its script fills in.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json

import pytest

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.reports.report_email_models import ReportEmailTest

from .admin_cli_helpers.task_retry import approved_by_browser
from .auth_builders import signed_in
from .campaign_builders import campaign_clock
from .digest_snapshot_builders import DAILY_AT, WEEKLY_AT, seed_daily, seed_weekly
from .report_builders import WEEKLY_INSTANT, settle_messages
from .report_builders import weekly_allocated as allocated
from .test_admin_generic_postgresql import form, page_out, runner
from .test_admin_generic_test_sends_postgresql import rings
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_report_email_editor_postgresql import started

pytestmark = pytest.mark.django_db(transaction=True)


def viewed(event_type):
    """How many view events of ``event_type`` have been recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()


def session(settings, monkeypatch, tmp_path):
    """The generic runner and a full-scope session of the signed-in browser's
    Administrator, as the page's own."""
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    return runner(service, monkeypatch, tmp_path, rings()), approved_by_browser(service)


def test_report_emails_their_sends_and_a_saved_copy_are_read(
    live_response_service, google, settings, monkeypatch, tmp_path
):
    """The list shows the report and its send; its Edit page reads it; the
    send's saved copy is read to ``--out`` (it may show Family data)."""
    harness = live_response_service
    with campaign_clock(WEEKLY_INSTANT):
        started(harness)
        preparation = allocated(harness)
        settle_messages()
        run, secret = session(settings, monkeypatch, tmp_path)
        report = str(preparation.definition_id)
        code, listed, _ = run("get", "report_emails", secret=secret)
        assert code == 0, listed
        text = json.dumps(listed["tables"])
        assert report in json.dumps(listed["forms"]) and "Every Wednesday" in text
        assert any(
            link["page"] == "report_email_send"
            and link["args"] == {"send_id": str(preparation.pk)}
            for link in listed["links"]
            + [
                link
                for table in listed["tables"]
                for row in table["rows"]
                for link in row.get("links") or []
            ]
        ), listed
        code, shown, _ = run(
            "get", "report_email_edit", f"report_id={report}", secret=secret
        )
        assert code == 0, shown
        fields = {
            field["name"]: field for field in form(shown, "report-email-form")["fields"]
        }
        assert fields["name"]["value"] == "Weekly report"
        code, copy, summary = page_out(
            run, "get", "report_email_send", f"send_id={preparation.pk}", secret=secret
        )
        assert code == 0, summary
        assert copy["page"]["name"] == "report_email_send"
        # The saved copy's own view event, once, as the page records it.
        assert viewed("report_email_viewed") == 1


def test_a_daily_report_saved_before_report_emails_is_read(
    family_mail, google, settings, monkeypatch, tmp_path
):
    """A retained Daily report's page, to ``--out``."""
    with campaign_clock(DAILY_AT):
        seeded = seed_daily(family_mail, monkeypatch)
        signed_in()
        run, secret = session(settings, monkeypatch, tmp_path)
        before = viewed("daily_digest_viewed")
        code, copy, summary = page_out(
            run,
            "get",
            "daily_digest_snapshot",
            f"snapshot_id={seeded.snapshot_id}",
            secret=secret,
        )
        assert code == 0, summary
        assert copy["page"]["name"] == "daily_digest_snapshot"
        # The page journals its read of this snapshot, as in a browser.
        assert viewed("daily_digest_viewed") > before
        assert AuditEvent.objects.filter(
            event_type="daily_digest_viewed", subject_id=seeded.snapshot_id
        ).exists()


def test_a_weekly_report_saved_before_report_emails_is_read(
    live_response_service, google, settings, monkeypatch, tmp_path
):
    """A retained Weekly report's page, to ``--out``."""
    with campaign_clock(WEEKLY_AT):
        retained = seed_weekly(live_response_service, monkeypatch)
        signed_in()
        run, secret = session(settings, monkeypatch, tmp_path)
        before = viewed("weekly_digest_viewed")
        code, copy, summary = page_out(
            run,
            "get",
            "weekly_digest_snapshot",
            f"snapshot_id={retained.pk}",
            secret=secret,
        )
        assert code == 0, summary
        assert copy["page"]["name"] == "weekly_digest_snapshot"
        # The page journals its read of this snapshot, as in a browser.
        assert viewed("weekly_digest_viewed") > before
        assert AuditEvent.objects.filter(
            event_type="weekly_digest_viewed", subject_id=retained.pk
        ).exists()


def test_a_report_email_is_previewed_through_post(
    live_response_service, google, settings, monkeypatch, tmp_path
):
    """The list row's Preview (its own form's submitter) draws the report,
    sending nothing."""
    harness = live_response_service
    with campaign_clock(WEEKLY_INSTANT):
        started(harness)
        preparation = allocated(harness)
        settle_messages()
        run, secret = session(settings, monkeypatch, tmp_path)
        report = str(preparation.definition_id)
        code, listed, _ = run("get", "report_emails", secret=secret)
        assert code == 0, listed
        code, preview, summary = page_out(
            run,
            "post",
            "--from",
            run.save(listed, "list"),
            "--form",
            "report-preview",
            "--submit",
            f"report={report}",
            secret=secret,
        )
        assert code == 0, summary
        assert preview["page"]["name"] == "report_email_render"
        # The drawn email's own live link, never a send that is not.
        assert "Open protected report" in json.dumps(preview)
        assert not ReportEmailTest.objects.exists()
        # The row's Preview records its own event once, as in a browser.
        previewed = AuditEvent.objects.filter(event_type="report_email_previewed")
        assert previewed.count() == 1
