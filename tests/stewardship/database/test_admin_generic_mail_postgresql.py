"""Mail controls, the mail queue and Background work through ``pk-admin get``/``post``.

#2780 retired ``task list``, ``task show``, ``task retry``, ``mail queue``,
``send history``, ``send controls`` and the ``send`` pause, resume and
resolve previews and confirmation. Each page's whole flow works through
the generic interface (#2779), proved here end to end on the restricted
web login: reading Background work and one task (and following it with
``--watch``), the mail queue and the Family email sends, each Background
work retry, and Pause and resume mail's resume and closed-campaign
resolution (its pause is proved in test_admin_generic_postgresql.py).
Stopping a send and sending to the rest are proved beside their pages'
own tests, and clearing a mail halt beside the halt's.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
    HeldMessageResolution,
)
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status

from .admin_cli_helpers.generic import form, runner
from .admin_cli_helpers.go_live import approved
from .admin_cli_helpers.task_retry import approved_by_browser
from .automation_builders import paired
from .campaign_builders import campaign_clock, close_campaign
from .report_builders import DAILY_INSTANT, fail_preparation, weekly_allocated
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import web_login
from .taskrun_builders import act, new
from .test_admin_generic_postgresql import page_out
from .test_admin_generic_test_sends_postgresql import rings
from .test_delivery_closed_postgresql import submit_while_paused
from .test_export_jobs_postgresql import scenario  # noqa: F401
from .test_export_retry_views_postgresql import failed_cleanup
from .test_export_views_postgresql import http_scenario  # noqa: F401
from .test_family_mail_preparation_postgresql import allocate, family_mail  # noqa: F401
from .test_send_progress_postgresql import prepared
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)
from .test_withdrawal_work_postgresql import future_message

pytestmark = pytest.mark.django_db(transaction=True)


def documents(payload):
    """Every document a ``--watch`` printed, in order."""
    return [json.loads(line) for line in payload.decode().splitlines()]


def retry_form(document):
    """The task page's one retry form (it carries the request key)."""
    [found] = [
        item
        for item in document["forms"]
        if {"command_id", "request_key"} & set(item.get("hidden") or {})
    ]
    return found


def test_background_work_and_a_task_are_read_through_get(
    auth_service, google, monkeypatch, tmp_path
):
    """``get background`` takes the page's filters; ``get background_task_page``
    reads one task; both carry no personal data, so a read-only session
    reads them."""
    task = new()
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service, scope="read-only")
    code, listed, _ = run("get", "background", "size=20", secret=secret)
    assert code == 0, listed
    assert str(task.run_id) in json.dumps(listed["tables"])
    code, done, _ = run("get", "background", "state=succeeded", secret=secret)
    assert code == 0, done
    assert str(task.run_id) not in json.dumps(done["tables"])
    code, refused, _ = run("get", "background", "sort=nonsense", secret=secret)
    assert code == 1 and refused["status"] == 400, refused
    code, shown, _ = run(
        "get", "background_task_page", f"task_id={task.run_id}", secret=secret
    )
    assert code == 0, shown
    assert shown["page"]["args"] == {"task_id": str(task.run_id)}
    # The task page polls its status while the task runs.
    assert shown["live"] is True
    code, missing, _ = run(
        "get", "background_task_page", f"task_id={uuid4()}", secret=secret
    )
    assert code == 1 and missing["status"] == 404, missing


def test_a_mistyped_parameter_is_refused_by_the_page_or_the_command(
    auth_service, google, monkeypatch, tmp_path
):
    """#3805, through the web's whole middleware: Background work refuses a
    name it does not know itself; a task's status region and the help centre
    would ignore one, so the command refuses it and names what they sought."""
    task = f"task_id={new().run_id}"
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service, scope="read-only")
    code, refused, _ = run("get", "background", "sate=succeeded", secret=secret)
    assert code == 1 and refused["error"]["code"] == "invalid", refused
    code, region, _ = run(
        "get", "background_task_status", task, "view=refresh", secret=secret
    )
    assert code == 0, region
    code, centre, _ = run("get", "help", secret=secret)
    assert code == 0, centre
    for argv, sought in (
        (("background_task_status", task, "veiw=refresh"), "task_id, view"),
        (("help", "topic=glossary"), "none"),
    ):
        code, refused, _ = run("get", *argv, secret=secret)
        assert code == 2 and refused["error"]["code"] == "usage", refused
        assert refused["error"]["detail"].endswith(f"It looked for: {sought}.")
        assert "tables" not in refused


def test_a_watch_of_a_task_follows_it_only_while_it_runs(
    auth_service, google, monkeypatch, tmp_path
):
    """The task page marks its task running only while it is queued,
    running or waiting to retry (#2830), so ``--watch`` follows a queued
    task until ``--timeout`` (exit 7, the last state kept) and ends after
    one read of a finished one (exit 0), as ``task show --watch`` did."""
    queued = new()
    finished = act(new(), "safe_cancel", actor_id=uuid4())
    assert finished.state == "cancelled"
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service, scope="read-only")

    def watch(task):
        """Watch the task's page for at most three seconds."""
        return run.raw(
            "get",
            "background_task_page",
            f"task_id={task.run_id}",
            "--watch",
            "2",
            "--timeout",
            "3",
            secret=secret,
        )

    code, payload, err = watch(queued)
    assert code == 7, err
    *polls, last = documents(payload)
    assert polls and all(not item["final"] and item["ok"] for item in polls)
    assert last["final"] and last["error"]["code"] == "watch_timeout"
    assert last["page"]["name"] == "background_task_page"
    code, payload, err = watch(finished)
    assert code == 0, err
    [only] = documents(payload)
    assert only["final"] and only["ok"] and not only["live"]


def test_a_send_in_progress_is_read_on_the_queue_and_its_history(
    family_mail, google, monkeypatch, tmp_path
):
    """A prepared invitation: the mail queue and the Family email sends,
    read to ``--out`` from a full-scope session, show it with no Family's
    code or email content; their read-only status fragment is readable
    by a read-only session."""
    message = prepared(family_mail)
    service = runtime()
    run = runner(service, monkeypatch, tmp_path, family_mail.rings)
    _, secret, _ = paired(service)
    _, reader, _ = paired(service, scope="read-only")
    due = ScheduleDefinition.objects.get().current_revision.due_at
    with campaign_clock(due):
        code, queue, summary = page_out(run, "get", "mail_queue", secret=secret)
        assert code == 0, summary
        assert queue["page"]["name"] == "mail_queue" and queue["live"] is True
        code, sends, summary = page_out(run, "get", "family_email_sends", secret=secret)
        assert code == 0, summary
        assert sends["tables"] and sends["tables"][0]["rows"]
        code, refused, summary = page_out(run, "get", "mail_queue", secret=reader)
        assert code == 1 and summary["error"]["code"] == "denied"
        code, status, _ = run("get", "mail_queue_status", secret=reader)
        assert code == 0, status
    text = json.dumps([queue, sends, status])
    assert family_mail.code not in text and message.sealed_substitutions not in text


def test_failed_preparation_is_retried_from_its_task_page(
    family_mail, google, monkeypatch, tmp_path
):
    """The task page offers Retry preparation once the run failed; posting
    it retries once, and the same form again is the same retry."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        ticket = allocate()
        act(
            act(_status(TaskRun.objects.get(pk=ticket.task_id)), "claim"),
            "permanent_failure",
        )
        service = runtime()
        run = runner(service, monkeypatch, tmp_path, family_mail.rings)
        _, secret, _ = paired(service)
        code, page, _ = run(
            "get", "background_task_page", f"task_id={ticket.task_id}", secret=secret
        )
        assert code == 0, page
        offered = retry_form(page)
        assert offered["target"]["page"] == "retry_family_preparation"
        saved = run.save(page, "task")
        for _ in range(2):
            code, landed, _ = run(
                "post", "--from", saved, "--form", offered["id"], secret=secret
            )
            assert code == 0, landed
            assert landed["page"]["name"] == "background_task_page"
        [created] = TaskRun.objects.filter(parent_id=ticket.task_id)
        assert str(created.retry_command_id) == offered["hidden"]["command_id"]
        assert landed["page"]["args"] == {"task_id": str(created.pk)}


def test_failed_report_email_work_is_retried_from_its_task_page(
    family_mail, google, monkeypatch, tmp_path
):
    """A report email's preparation task offers the page's report retry."""
    with campaign_clock(DAILY_INSTANT):
        status = fail_preparation(family_mail)
        service = runtime()
        run = runner(service, monkeypatch, tmp_path, family_mail.rings)
        _, secret, _ = paired(service)
        code, page, _ = run(
            "get", "background_task_page", f"task_id={status.run_id}", secret=secret
        )
        assert code == 0, page
        offered = retry_form(page)
        assert offered["target"]["page"] == "retry_report_email"
        code, landed, _ = run(
            "post",
            "--from",
            run.save(page, "task"),
            "--form",
            offered["id"],
            secret=secret,
        )
        assert code == 0, landed
        [created] = TaskRun.objects.filter(parent_id=status.run_id)
        assert created.task_type == "report_email_prepare"
        assert str(created.retry_command_id) == offered["hidden"]["command_id"]


def test_a_failed_export_cleanup_is_retried_from_its_task_page(
    http_scenario, settings, monkeypatch, tmp_path
):
    """An export cleanup task offers the page's cleanup retry, once."""
    task, _ = failed_cleanup(http_scenario)
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    run = runner(service, monkeypatch, tmp_path, rings())
    secret = approved_by_browser(service)
    code, page, _ = run(
        "get", "background_task_page", f"task_id={task.run_id}", secret=secret
    )
    assert code == 0, page
    offered = retry_form(page)
    assert offered["target"]["page"] == "retry_export_cleanup"
    saved = run.save(page, "task")
    for _ in range(2):
        code, landed, _ = run(
            "post", "--from", saved, "--form", offered["id"], secret=secret
        )
        assert code == 0, landed
    [created] = TaskRun.objects.filter(parent_id=task.run_id)
    assert created.task_type == "report_export_cleanup"


def test_a_pause_is_resumed_through_get_and_post(scheduled, monkeypatch, tmp_path):
    """Paused before the campaign starts: Resume's preview releases the held
    email, and its privileged confirm (``--yes``) resumes delivery."""
    item = scheduled
    login, service, _ = item.arguments
    future_message(item)
    with web_login():
        _, token = commands.preview_pause(*item.arguments, reason="Review mail")
        commands.confirm(*item.arguments, token=token)
    run = runner(service, monkeypatch, tmp_path, item.ring)
    secret = approved(service, login)
    code, page, _ = run("get", "delivery_control", secret=secret)
    assert code == 0, page
    assert form(page, "preview_resume")["available"]
    code, preview, _ = run(
        "post",
        "--from",
        run.save(page, "controls"),
        "--form",
        "preview_resume",
        "reason=Fixed the reminder",
        secret=secret,
    )
    assert code == 0, preview
    confirm = form(preview, "confirm")
    assert confirm["confirm"] == "privileged"
    saved = run.save(preview, "preview")
    code, refused, _ = run("post", "--from", saved, "--form", "confirm", secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    item.campaign.refresh_from_db()
    assert item.campaign.delivery_paused
    code, landed, _ = run(
        "post", "--from", saved, "--form", "confirm", "--yes", secret=secret
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused
    assert DeliveryControlCommand.objects.filter(action="resume").count() == 1


def test_a_closed_campaigns_held_mail_is_resolved_through_post(
    scheduled, settings, monkeypatch, tmp_path
):
    """Paused, then closed with a receipt and weekly reports held: the
    page's resolution preview and its confirm cancel exactly those."""
    item = scheduled
    login, service, _ = item.arguments
    starts = item.campaign.active_configuration.starts_at
    with campaign_clock(starts + timedelta(hours=1)):
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Review mail")
            commands.confirm(*item.arguments, token=token)
        submit_while_paused(item, settings)
    with campaign_clock(starts + timedelta(days=9)):
        weekly_allocated(SimpleNamespace(campaign=item.campaign, service=service))
        close_campaign(item.campaign, uuid4())
    run = runner(service, monkeypatch, tmp_path, item.ring)
    secret = approved(service, login)
    with campaign_clock(
        item.campaign.active_configuration.ends_at + timedelta(hours=1)
    ):
        code, page, _ = run("get", "delivery_control", secret=secret)
        assert code == 0, page
        resolve = form(page, "preview_resolve")
        assert {field["name"] for field in resolve["fields"]} >= {
            "decision",
            "reason",
            "receipt",
            "admin_report",
        }
        code, preview, _ = run(
            "post",
            "--from",
            run.save(page, "controls"),
            "--form",
            "preview_resolve",
            "decision=cancel",
            "receipt=yes",
            "admin_report=yes",
            "reason=Closed",
            secret=secret,
        )
        assert code == 0, preview
        saved = run.save(preview, "preview")
        code, landed, _ = run(
            "post", "--from", saved, "--form", "confirm", "--yes", secret=secret
        )
        assert code == 0 and landed["outcome"]["result"] == "saved", landed
    assert HeldMessageResolution.objects.filter(decision="cancel").count() == 3
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused
