"""Report emails read, changed and sent through ``pk-admin get``/``post``.

#2780 retires the ``report-email`` commands. Each page's flow works through
the generic interface (#2779), proved here end to end on the restricted
web login: the Report emails list with its sends, one report's Edit page,
a send's saved copy, a Daily and a Weekly report saved before report
emails, and the row's Preview; and, since slice 2g made the list's row
actions real submitters of its forms and drew the editor's recipients,
blocks and time zone on the server, the row's Send a test to me, Send now
(``--yes``), Pause, Resume and Delete, Edit's Skip and Send selected sends,
and New (from a starting point) and Edit's Review, Apply and Send a test to
me. Nothing is delivered: no worker runs, so no email leaves a test.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json

import pytest

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.reports.report_email_models import ReportEmailTest

from .admin_cli_helpers.generic import form, runner
from .admin_cli_helpers.task_retry import approved_by_browser
from .auth_builders import signed_in
from .campaign_builders import campaign_clock
from .digest_snapshot_builders import DAILY_AT, WEEKLY_AT, seed_daily, seed_weekly
from .report_builders import WEEKLY_INSTANT, settle_messages
from .report_builders import weekly_allocated as allocated
from .test_admin_generic_postgresql import page_out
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


def _post(run, document, name, form_id, *argv, secret):
    """``post --from`` the saved ``document``'s form ``form_id``, with
    ``argv`` (fields, ``--submit``, ``--yes``): (exit code, document)."""
    code, answer, _ = run(
        "post",
        "--from",
        run.save(document, name),
        "--form",
        form_id,
        *argv,
        secret=secret,
    )
    return code, answer


def _weekly(harness):
    """A Weekly report on the users form, its sends unblocked: its id."""
    from .test_report_email_editor_postgresql import started
    from .test_report_emails_page_postgresql import weekly

    started(harness)
    return str(weekly(harness))


def test_send_a_test_to_me_and_send_now_are_posted_from_the_list(
    live_response_service, google, settings, monkeypatch, tmp_path
):
    """The row's Send a test to me and Send now, real submitters of the
    list's forms (#2779 slice 2g), are posted as drawn: the test is queued
    for the caller alone and reads as saved; Send now needs --yes, makes
    one request (a replay of the same page's form returns it), and a page
    read while it is open offers no Send now. Nothing is delivered: no
    worker runs, so no email leaves the test."""
    from parishkit.stewardship.reports.report_email_models import (
        ReportEmailManualRequest,
    )

    harness = live_response_service
    with campaign_clock(WEEKLY_INSTANT):
        report = _weekly(harness)
        run, secret = session(settings, monkeypatch, tmp_path)
        code, listed, _ = run("get", "report_emails", secret=secret)
        assert code == 0, listed
        code, answer = _post(
            run,
            listed,
            "list",
            "report-test",
            "--submit",
            f"report={report}",
            secret=secret,
        )
        assert code == 0 and answer["outcome"]["result"] == "saved", answer
        assert answer["page"]["name"] == "report_emails"
        [test] = ReportEmailTest.objects.all()
        assert str(test.definition_id) == report
        assert viewed("report_email_test_sent") == 1
        own = f"report-send-now-{report}"
        assert form(listed, own)["confirm"] == "destructive"
        code, answer = _post(run, listed, "list", own, secret=secret)
        assert code == 4 and not ReportEmailManualRequest.objects.exists(), answer
        code, sent = _post(run, listed, "list", own, "--yes", secret=secret)
        assert code == 0 and sent["outcome"]["result"] == "saved", sent
        [manual] = ReportEmailManualRequest.objects.all()
        assert str(manual.definition_id) == report
        assert sent["page"]["query"] == {"requested": str(manual.pk)}
        assert viewed("report_email_manual_requested") == 1
        # The same drawn form again is the same request (its command id).
        code, again = _post(run, listed, "list", own, "--yes", secret=secret)
        assert code == 0, again
        assert ReportEmailManualRequest.objects.count() == 1
        assert viewed("report_email_manual_requested") == 1
        # While that send is open, a newly read page offers no Send now: its
        # form is unavailable, with the row's reason, and nothing is sent.
        code, fresh, _ = run("get", "report_emails", secret=secret)
        assert code == 0, fresh
        held = form(fresh, own)
        assert not held["available"] and held["reason"], held
        code, refused = _post(run, fresh, "fresh", own, "--yes", secret=secret)
        assert code == 1 and refused["error"]["code"] == "not_available", refused
        assert ReportEmailManualRequest.objects.count() == 1


def test_pause_resume_skip_and_delete_are_posted_and_applied(
    live_response_service, google, settings, monkeypatch, tmp_path
):
    """The list's Pause, Resume and Delete post the row's report as drawn
    and record the change, which the installer applies; Edit's Skip and Send
    selected sends review several sends and apply through the review's own
    Apply form; a row that cannot be paused offers no Pause to post."""
    from .admin_cli_helpers.report_email import next_sends, report_values
    from .test_report_emails_page_postgresql import apply_requests

    harness = live_response_service
    store = harness.service.store
    with campaign_clock(WEEKLY_INSTANT):
        report = _weekly(harness)
        run, secret = session(settings, monkeypatch, tmp_path)

        def row_action(form_id, *extra):
            """Post the list's ``form_id`` for the report, then apply it."""
            code, listed, _ = run("get", "report_emails", secret=secret)
            assert code == 0, listed
            code, answer = _post(
                run,
                listed,
                "list",
                form_id,
                "--submit",
                f"report={report}",
                *extra,
                secret=secret,
            )
            assert code == 0 and answer["outcome"]["result"] == "saved", answer
            assert apply_requests(store)
            return listed

        row_action("report-pause")
        assert report_values(report)["paused_ranges"][-1]["end"] is None
        # Paused, the row offers Resume, not Pause.
        code, listed, _ = run("get", "report_emails", secret=secret)
        code, answer = _post(
            run,
            listed,
            "list",
            "report-pause",
            "--submit",
            f"report={report}",
            secret=secret,
        )
        assert code == 2, answer
        row_action("report-resume")
        assert report_values(report)["paused_ranges"][-1]["end"] is not None

        def skip(action, sends):
            """Review ``action`` of ``sends`` on Edit, then Apply it."""
            code, edit, _ = run(
                "get", "report_email_edit", f"report_id={report}", secret=secret
            )
            assert code == 0, edit
            picked = [f"send={send}" for send in sends]
            code, review = _post(
                run,
                edit,
                "edit",
                "report-skip-form",
                *picked,
                "--submit",
                f"action={action}",
                secret=secret,
            )
            assert code == 0 and review["outcome"]["result"] == "none", review
            code, applied = _post(
                run, review, "review", "report-skip-review-apply", secret=secret
            )
            assert code == 0 and applied["outcome"]["result"] == "saved", applied
            assert apply_requests(store)

        first, second = next_sends(report)
        skip("skip_preview", [second, first])
        assert {first, second} <= set(report_values(report)["skip_dates"])
        skip("unskip_preview", [first])
        skips = report_values(report)["skip_dates"]
        assert second in skips and first not in skips
        # Delete is a destructive dialog's form: nothing without --yes.
        code, listed, _ = run("get", "report_emails", secret=secret)
        assert form(listed, "report-delete")["confirm"] == "destructive"
        code, answer = _post(
            run,
            listed,
            "list",
            "report-delete",
            "--submit",
            f"report={report}",
            secret=secret,
        )
        assert code == 4 and not apply_requests(store), answer
        row_action("report-delete", "--yes")
        assert report_values(report) is None


def test_new_and_edit_are_reviewed_applied_and_tested_as_drawn(
    live_response_service, google, settings, monkeypatch, tmp_path
):
    """New drawn from a starting point (``start=weekly``) and Edit post their
    recipients, blocks and time zone as the server drew them: Review's
    answer is applied through its Apply form, a report that sends after the
    campaign ends only with the tick and --yes; the editor's Send a test to
    me queues a test of the form as it is and reads as saved, and a refused
    field is named at its field."""
    from .test_report_email_editor_postgresql import reports
    from .test_report_emails_page_postgresql import apply_requests

    harness = live_response_service
    store = harness.service.store
    with campaign_clock(WEEKLY_INSTANT):
        _weekly(harness)
        run, secret = session(settings, monkeypatch, tmp_path)
        code, new, _ = run("get", "report_email_new", "start=weekly", secret=secret)
        assert code == 0, new
        drawn = form(new, "report-email-form")
        assert drawn["hidden"]["recipient"] == "group:administrators"
        assert drawn["hidden"]["block"] == [
            "additional_information",
            "response_funnel",
        ]
        # The time zone the server drew the times in: the campaign's.
        harness.campaign.refresh_from_db()
        values = harness.campaign.active_configuration.values
        assert drawn["hidden"]["zone"] == values["timezone"]
        fields = ("name=Council report", "time=09:00")
        # A test of a form the page refuses names the field, as Review
        # would, and queues nothing.
        code, refused = _post(
            run,
            new,
            "new",
            "report-email-form",
            "time=",
            "--submit",
            "test=yes",
            secret=secret,
        )
        assert code == 1 and refused["outcome"]["result"] == "invalid", refused
        errors = {
            field["name"]: field["errors"]
            for field in form(refused, "report-email-form")["fields"]
        }
        assert errors["time"], errors
        assert not ReportEmailTest.objects.exists()
        code, tested = _post(
            run,
            new,
            "new",
            "report-email-form",
            *fields,
            "--submit",
            "test=yes",
            secret=secret,
        )
        assert code == 0 and tested["outcome"]["result"] == "saved", tested
        [test] = ReportEmailTest.objects.all()
        assert test.definition_id is None
        code, review = _post(
            run,
            new,
            "new",
            "report-email-form",
            *fields,
            "--submit",
            "review=yes",
            secret=secret,
        )
        assert code == 0 and review["outcome"]["result"] == "none", review
        apply = form(review, "report-review-apply")
        # It sends until the first send after the campaign ends: Apply needs
        # the tick and --yes.
        assert apply["confirm"] == "acknowledgement"
        code, answer = _post(
            run, review, "review", "report-review-apply", secret=secret
        )
        assert code == 4, answer
        code, answer = _post(
            run,
            review,
            "review",
            "report-review-apply",
            "after_campaign=yes",
            "--yes",
            secret=secret,
        )
        assert code == 0 and answer["outcome"]["result"] == "saved", answer
        assert apply_requests(store)
        added = reports()["Council report"]
        assert added["values"]["recipients"] == [{"group": "administrators"}]
        assert [entry["block"] for entry in added["values"]["blocks"]] == [
            "additional_information",
            "response_funnel",
        ]
        assert added["values"]["schedule"]["time"] == "09:00:00"
        code, edit, _ = run(
            "get", "report_email_edit", f"report_id={added['id']}", secret=secret
        )
        assert code == 0, edit
        code, review = _post(
            run,
            edit,
            "edit",
            "report-email-form",
            "name=Renamed report",
            "--submit",
            "review=yes",
            secret=secret,
        )
        assert code == 0 and review["outcome"]["result"] == "none", review
        code, answer = _post(
            run,
            review,
            "review",
            "report-review-apply",
            "after_campaign=yes",
            "--yes",
            secret=secret,
        )
        assert code == 0 and answer["outcome"]["result"] == "saved", answer
        assert apply_requests(store)
        renamed = reports()["Renamed report"]["values"]
        # Everything left as drawn is kept: the time read in the campaign's
        # zone, the recipients and the blocks.
        assert renamed["schedule"] == added["values"]["schedule"]
        assert renamed["recipients"] == added["values"]["recipients"]
        assert renamed["blocks"] == added["values"]["blocks"]
        code, edit, _ = run(
            "get", "report_email_edit", f"report_id={added['id']}", secret=secret
        )
        code, tested = _post(
            run,
            edit,
            "edit",
            "report-email-form",
            "--submit",
            "test=yes",
            secret=secret,
        )
        assert code == 0 and tested["outcome"]["result"] == "saved", tested
        assert ReportEmailTest.objects.filter(definition_id=added["id"]).exists()
