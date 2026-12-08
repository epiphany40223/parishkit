"""The latest-data export's request, ``export exact create`` (ADM-11 PR 8h).

Process admission is replaced by the test's own Django assembly; everything
after it is the real command line on the restricted web login, through the
latest-data export's services, with the real workers calculating and
rendering. Since #1537 no page offers the request, so the command is the
only way to make one (command only until the Administrator decides,
#2780). Its retry, cancel, handoff and file are the shared export page's,
read and posted here through ``pk-admin get``/``post``: #2780 retired
``export exact status``, ``cancel`` and ``retry``.
"""

import json
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.read_guards import DownloadPool, ReadLimits
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.reports.exact_models import (
    ExactExportRequest,
    ExactExportResolution,
)
from parishkit.stewardship.reports.exact_tasks import exact_handler
from parishkit.stewardship.reports.export_tasks import export_handler

from .admin_cli_helpers.export import read_only_session
from .admin_cli_helpers.generic import form, generic
from .admin_cli_helpers.report import cli  # noqa: F401
from .test_background_grants_postgresql import task_login
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_report_workspace_postgresql import http_scenario  # noqa: F401
from .test_taskrun_postgresql import act

pytestmark = pytest.mark.django_db(transaction=True)


def count(event_type):
    """How many ``event_type`` events have been recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()


@pytest.fixture
def pages(settings, monkeypatch, tmp_path):
    """The generic verbs over the export page, with the session ``cli()`` made.

    ``get(request_id, secret)`` reads an export's page through ``pk-admin
    get`` and ``post(page, form_id, secret)`` posts one of its forms from
    that document, each returning (exit code, document); ``download(export_id,
    secret)`` saves a ready file with ``post --out -``: (exit, bytes). Each
    call installs the generic runner's admission again, since ``cli()``
    installs the command runner's.
    """

    files = tmp_path / "generic"
    files.mkdir()

    def runner():
        """The generic runner, admitted with the test's Family keyrings."""
        return generic(settings.STEWARDSHIP_AUTH_RUNTIME, monkeypatch, files)

    class Pages:
        """``get``, ``post`` and ``download`` on ``report_export``."""

        # The command process's reports root, where a file must be rendered
        # for its Download.
        reports = files / "reports"

        @staticmethod
        def get(request_id, secret, *extra):
            """``get report_export request_id=ID``."""
            code, page, _ = runner()(
                "get",
                "report_export",
                f"request_id={request_id}",
                *extra,
                secret=secret,
            )
            return code, page

        @staticmethod
        def post(page, form_id, secret):
            """``post --from`` the saved page's form ``form_id``."""
            run = runner()
            code, landed, _ = run(
                "post",
                "--from",
                run.save(page, "export"),
                "--form",
                form_id,
                secret=secret,
            )
            return code, landed

        @staticmethod
        def download(export_id, secret):
            """The ready export's Download, saved with ``--out -``."""
            code, payload, _ = runner().raw(
                "post",
                "report_export",
                "--arg",
                f"request_id={export_id}",
                "--form",
                "export-download",
                "--out",
                "-",
                secret=secret,
            )
            return code, payload

    return Pages()


def form_ids(page):
    """The ids of a page document's forms."""
    return {item["id"] for item in page["forms"]}


def test_an_exact_export_from_request_to_file(
    http_scenario,  # noqa: F811
    cli,  # noqa: F811
    pages,
    settings,
    tmp_path,
):
    """Create, repeat, retry, hand off, render and fetch, as the page does."""
    setup, browser = http_scenario
    store, _, facts, _ = setup
    run = cli()
    page = pages
    key = uuid4()
    create = (
        "export",
        "exact",
        "create",
        "--scope",
        "current",
        "--format",
        "csv",
        "--timezone",
        "UTC",
        "--request-key",
        str(key),
    )
    code, document = run(*create)
    assert code == 0, document
    result = document["result"]
    assert result["created"] and result["exact"]["state"] == "queued"
    job = ExactExportRequest.objects.get(request_key=key)
    assert result["exact"]["id"] == str(job.pk)
    assert job.campaign_id == facts.campaign_id
    assert count("export_requested") == 1
    assert count("admin_cmd_export_exact_create") == 1
    # A latest-data export is a participation export (#1398).
    context = AuditContext.objects.get(
        event__event_type="admin_cmd_export_exact_create"
    ).context
    assert (context["report"], context["format"]) == ("participation", job.format)
    # The same key again is the same request (the page's form is gone,
    # #1537: the command is the only way to request one).
    code, document = run(*create)
    assert code == 0 and document["result"]["created"] is False
    assert ExactExportRequest.objects.count() == 1
    assert (
        count("export_requested") == 1 and count("admin_cmd_export_exact_create") == 1
    )
    # Another selection with that key is the page's 409: invalid.
    code, document = run(
        *create[:-5], "pdf", "--timezone", "UTC", "--request-key", str(key)
    )
    assert code == 1 and document["error"]["code"] == "invalid"

    # The calculation fails; the page's Retry export, posted twice from one
    # page (its one request key), makes one retry.
    act(act(_status(job.task), "claim"), "permanent_failure")
    code, failed = page.get(job.pk, run.secret)
    assert code == 0 and "export-retry" in form_ids(failed), failed
    retry_key = form(failed, "export-retry")["hidden"]["request_key"]
    for _ in range(2):
        code, landed = page.post(failed, "export-retry", run.secret)
        assert code == 0 and landed["outcome"]["result"] == "saved", landed
    retry = job.task.chain_runs.get(retry_command_id=retry_key)
    assert job.task.chain_runs.count() == 2

    # The worker calculates and hands off; the page links the export.
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            retry.pk,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={"report_exact_export": exact_handler(store=store)},
        )
    resolution = ExactExportResolution.objects.select_related("export").get(request=job)
    code, handed = page.get(job.pk, run.secret)
    assert code == 0, handed
    assert {"page": "report_export", "request_id": str(resolution.export_id)} in [
        {"page": link["page"], **link["args"]} for link in handed["links"]
    ]
    root = page.reports
    root.mkdir(exist_ok=True)
    root.chmod(0o700)
    settings.STEWARDSHIP_REPORTS_ROOT = root
    settings.STEWARDSHIP_DOWNLOAD_POOL = DownloadPool(ReadLimits(process_pool_size=1))
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            resolution.export.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={"report_export": export_handler(store=store, root=root)},
        )
    # A read-only session follows the export to the end and finds it ready.
    reader = read_only_session(run.service)
    export_id = UUID(str(resolution.export_id))
    code, document = page.get(export_id, reader, "--watch", "2")
    assert code == 0 and document["final"] and not document["live"], document
    assert form(document, "export-download")["available"]
    code, body = page.download(export_id, run.secret)
    assert code == 0 and body
    # A published export offers no Cancel.
    code, document = page.get(job.pk, run.secret)
    assert code == 0 and "export-cancel" not in form_ids(document)
    # A read-only session cannot request one.
    code, document = run(*create[:-1], str(uuid4()), secret=reader)
    assert code == 1 and document["error"]["code"] == "denied"


def test_cancelling_an_exact_export_before_handoff(
    http_scenario,  # noqa: F811
    cli,  # noqa: F811
    pages,
):
    """The page's Cancel once; posted again it is refused, changing nothing."""
    run = cli()
    code, document = run(
        "export", "exact", "create", "--format", "png", "--timezone", "UTC"
    )
    assert code == 0, document
    exact_id = document["result"]["exact"]["id"]
    assert document["result"]["exact"]["population_scope"] == "historical"
    code, queued = pages.get(exact_id, run.secret)
    assert code == 0 and queued["live"] and "export-cancel" in form_ids(queued)
    code, landed = pages.post(queued, "export-cancel", run.secret)
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    code, refused = pages.post(queued, "export-cancel", run.secret)
    assert code == 1, refused
    assert count("export_cancelled") == 1
    # A cancelled request offers neither Retry nor Cancel.
    assert not form_ids(landed) & {"export-retry", "export-cancel"}
    # An unknown request is the page's refusal, which names nothing.
    code, document = pages.get(uuid4(), run.secret)
    assert code == 1 and document["error"]["code"] == "denied"


def test_retry_and_cancel_after_the_handoff(
    http_scenario,  # noqa: F811
    cli,  # noqa: F811
    pages,
):
    """After the handoff a retry and a cancel are the downstream export's."""
    setup, _browser = http_scenario
    store = setup[0]
    run = cli()
    code, document = run(
        "export", "exact", "create", "--format", "csv", "--timezone", "UTC"
    )
    assert code == 0, document
    exact_id = document["result"]["exact"]["id"]
    job = ExactExportRequest.objects.get(pk=exact_id)
    # The calculation fails once and is retried from its page, whose Retry
    # carries key K, then hands off.
    act(act(_status(job.task), "claim"), "permanent_failure")
    code, failed = pages.get(exact_id, run.secret)
    assert code == 0, failed
    before = form(failed, "export-retry")["hidden"]["request_key"]
    code, landed = pages.post(failed, "export-retry", run.secret)
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            job.task.chain_runs.get(retry_command_id=before).pk,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={"report_exact_export": exact_handler(store=store)},
        )
    resolution = ExactExportResolution.objects.select_related("export__task").get(
        request=job
    )
    downstream = resolution.export.task
    # The page drawn before the handoff, posted again, replays K across it:
    # a new downstream retry, which the queued export refuses (the page's
    # 409); nothing changes.
    code, refused = pages.post(failed, "export-retry", run.secret)
    assert code == 1, refused
    assert not downstream.chain_runs.filter(retry_command_id=before).exists()
    # The render fails. K is a new retry of the export now, not a repeat of
    # the calculation's: it retries the export once.
    act(act(_status(downstream), "claim"), "permanent_failure")
    for _ in range(2):
        code, landed = pages.post(failed, "export-retry", run.secret)
        assert code == 0 and landed["outcome"]["result"] == "saved", landed
    assert downstream.chain_runs.filter(retry_command_id=before).count() == 1
    # Cancelled after the handoff, before publication: the export's Cancel.
    code, queued = pages.get(exact_id, run.secret)
    assert code == 0 and "export-cancel" in form_ids(queued), queued
    code, landed = pages.post(queued, "export-cancel", run.secret)
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    assert count("export_cancelled") == 1


def test_missing_inputs_are_not_available(
    http_scenario,  # noqa: F811
    cli,  # noqa: F811
    monkeypatch,
):
    """No current inputs to freeze is not_available, and nothing is made."""
    run = cli()
    monkeypatch.setattr(
        "parishkit.stewardship.reports.exact_services.current_inputs",
        lambda campaign_id, scope: (None, None),
    )
    code, document = run(
        "export", "exact", "create", "--format", "csv", "--timezone", "UTC"
    )
    assert code == 1 and document["error"]["code"] == "not_available", document
    assert not ExactExportRequest.objects.exists()
    assert count("admin_cmd_export_exact_create") == 0


def test_the_page_needs_a_live_administrator_session(
    http_scenario,  # noqa: F811
    cli,  # noqa: F811
    pages,
):
    """A session whose user is now Staff, or a revoked one, is exit 5.

    Automation sessions are Administrator-only: a user who becomes Staff has
    the session ended (``role_lost``), as Staff may not act on another's
    export on the page; a revoked session reads and posts nothing. Nothing
    is cancelled, retried or recorded.
    """
    from django.db import connection

    from parishkit.stewardship.accounts import automation_sessions as automation
    from parishkit.stewardship.accounts.automation_models import AutomationSession
    from parishkit.stewardship.accounts.policy import current_principal
    from parishkit.stewardship.accounts.policy_models import PortalUser

    from .auth_builders import unguarded

    run = cli()
    code, document = run(
        "export", "exact", "create", "--format", "csv", "--timezone", "UTC"
    )
    assert code == 0, document
    exact_id = document["result"]["exact"]["id"]
    code, queued = pages.get(exact_id, run.secret)
    assert code == 0, queued
    administrator = AutomationSession.objects.get(
        secret_digest=automation.secret_digest(run.secret)
    )
    email = PortalUser.objects.get(pk=administrator.principal_id).email

    def set_roles(role):
        """Change the signed-in user's role as a policy change would.

        Report emails put the fixture's configuration in the users form
        (#1786), whose rules carry one role and its cumulative set; the
        earlier versions' address rules carry the set alone.
        """
        cumulative = {
            "staff": ["ministry_leader", "staff"],
            "administrator": ["administrator", "ministry_leader", "staff"],
        }[role]
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_address_rule SET roles=%s::jsonb "
                "WHERE email=%s AND role IS NULL",
                [f'["{role}"]', email],
            )
            cursor.execute(
                "UPDATE stewardship_address_rule SET role=%s, roles=%s::jsonb "
                "WHERE email=%s AND role IS NOT NULL",
                [role, json.dumps(cumulative), email],
            )

    set_roles("staff")
    code, document = pages.get(exact_id, run.secret)
    assert code == 5 and document["error"]["code"] == "session_ended", document
    administrator.refresh_from_db()
    assert administrator.end_reason == "role_lost"
    set_roles("administrator")
    second = cli()
    session = AutomationSession.objects.get(
        secret_digest=automation.secret_digest(second.secret)
    )
    owner = current_principal(second.service.store, session.principal_id)
    automation.revoke(session.pk, owner, reason="revoked_by_owner")
    code, document = pages.get(exact_id, second.secret)
    assert code == 5 and document["error"]["code"] == "session_ended", document
    code, document = pages.post(queued, "export-cancel", second.secret)
    assert code == 5 and document["error"]["code"] == "session_ended", document
    assert count("export_cancelled") == 0
