"""Real signed-login, CSRF, export page actions and guarded streaming integration.

The JSON export API these tests once drove was retired unused (#758); they now
drive the export pages' own create, cancel and download actions.
"""

import socket
from codecs import BOM_UTF8
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models.functions import Now
from django.test import Client
from django.urls import reverse
from psycopg import sql

from parishkit.stewardship.accounts.auth_incidents import record_incident
from parishkit.stewardship.accounts.authentication import AuthRuntime
from parishkit.stewardship.accounts.limiting import Limiter
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.campaigns.read_guards import DownloadPool, ReadLimits
from parishkit.stewardship.campaigns.runtime_models import CampaignWorkGate
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import recover_hint
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.export_services import TASK_TYPE as EXPORT
from parishkit.stewardship.reports.export_tasks import export_handler

from ..export_urls import export_action
from .auth_builders import signed_in, unguarded, valkey_client
from .role_grants import web_login
from .task_logins import task_login
from .taskrun_builders import act
from .test_export_jobs_postgresql import (  # noqa: F401
    retained_png_request,
    run_export,
    scenario,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def http_scenario(scenario, google, settings):  # noqa: F811
    """Keep the real local limiter and signed OAuth, replacing only provider I/O."""
    client = valkey_client()
    namespace = "parishkit-test:" + uuid4().hex
    limiter = Limiter(
        client,
        b"synthetic-report-limiter-key-material",
        namespace=namespace,
        incident=record_incident,
    )
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(scenario[0], limiter, lambda: True)
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {
            "OAUTH_PKCE_ENABLED": True,
            "APPS": [
                {
                    "client_id": "synthetic-client",
                    "secret": "synthetic-secret",
                    "key": "",
                }
            ],
        }
    }
    settings.STEWARDSHIP_REPORTS_ROOT = scenario[3]
    settings.STEWARDSHIP_DOWNLOAD_POOL = DownloadPool(ReadLimits(process_pool_size=1))
    try:
        browser, response = signed_in()
        assert response.status_code == 302
        yield scenario, browser
    finally:
        keys = list(client.scan_iter(namespace + ":*"))
        if keys:
            client.delete(*keys)
        client.close()


def post(browser, url, data=None, **extra):
    """Requests carry CSRF in its standard header, never a query string."""
    return browser.post(
        url,
        data or {},
        HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
        **extra,
    )


def create(http_scenario, *, format="csv"):
    """Select the scenario's complete generation through the export page's form.

    It is the generation in the Response dashboard's default scope that
    ``http_scenario``'s report email send built: its pinned one or its
    comparison's, whichever that scope is.
    """
    setup, browser = http_scenario
    facts = setup[2]
    key = str(uuid4())
    response = post(
        browser,
        reverse("admin:report_export_create"),
        {
            "fact_set_id": str(facts.pk),
            "format": format,
            "browser_timezone": "UTC",
            "request_key": key,
        },
    )
    assert response.status_code == 302
    assert response["Cache-Control"] == "no-store"
    return ExportRequest.objects.get(request_key=key)


def page(request):
    """The shared export page of one export request."""
    return reverse("admin:report_export", args=[request.pk])


def read(browser, path):
    """Read a page that streams inside its response-owned read transaction."""
    server, peer = socket.socketpair()
    try:
        response = browser.get(path, **{"gunicorn.socket": server})
        body = (
            b"".join(response.streaming_content)
            if response.streaming
            else (response.content)
        )
        response.close()
        return response, body
    finally:
        server.close()
        peer.close()


def test_export_creation_requires_csrf_and_rejects_arbitrary_inputs(http_scenario):
    """Export creation is never a GET or an arbitrary report/query execution port."""
    setup, browser = http_scenario
    path = reverse("admin:report_export_create")
    assert browser.get(path).status_code == 405
    assert browser.post(path, {}).status_code == 403
    assert post(browser, path, {"report": "system_logs"}).status_code == 400
    request = create(http_scenario)
    # The page streams under the web role's own login, as in production, and
    # reading it, as it does by itself, never extends the sign-in.
    activity = list(PortalSession.objects.values_list("id", "last_activity_at"))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, page(request))
    assert list(PortalSession.objects.values_list("id", "last_activity_at")) == activity
    assert response.status_code == 200 and b"task_id" not in body
    assert response["Cache-Control"] == "no-store"
    # "Return to" keeps the population and time zone the export used, which
    # the parent crumb's plain link does not (#1345).
    assert f'href="{reverse("admin:response_dashboard")}?scope='.encode() in body
    assert b"Return to " in body
    cancel = export_action(page(request), "cancel")
    assert post(browser, cancel).status_code == 302


@contextmanager
def restricted_download_pool(settings):
    """Use distinct real SQL logins for the HTTP web and dedicated read paths."""
    with task_login("download"):
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            role = cursor.fetchone()[0]
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal("disposable-download-test-only")
                )
            )
        database = deepcopy(connection.settings_dict)
        database.update(USER=role, PASSWORD="disposable-download-test-only")
        original_pool = settings.STEWARDSHIP_DOWNLOAD_POOL
        settings.STEWARDSHIP_DOWNLOAD_POOL = DownloadPool(
            ReadLimits(process_pool_size=1), database=database
        )
        try:
            with web_login():
                yield
        finally:
            settings.STEWARDSHIP_DOWNLOAD_POOL = original_pool


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.mark.parametrize("format", ["csv", "xlsx", "pdf", "png"])
def test_complete_download_holds_guard_and_streams_with_private_headers(
    http_scenario, settings, format
):
    """The requester streams the file in-app; files never use proxy redirects.

    The PNG chart is a retained request's (#2780): the page no longer offers
    it, but one requested before still downloads.
    """
    setup, browser = http_scenario
    if format == "png":
        request = retained_png_request(setup)
    else:
        request = create(http_scenario, format=format)
    run_export(setup, request)
    download = export_action(page(request), "download")
    server, peer = socket.socketpair()
    try:
        with restricted_download_pool(settings):
            response = post(browser, download, **{"gunicorn.socket": server})
            assert response.status_code == 200
            assert response.streaming
            assert response["Cache-Control"] == "no-store"
            assert (
                response["Content-Type"]
                == {
                    "csv": "text/csv",
                    "xlsx": XLSX,
                    "pdf": "application/pdf",
                    "png": "image/png",
                }[format]
            )
            assert "X-Accel-Redirect" not in response
            assert b"".join(response.streaming_content).startswith(
                {
                    "csv": BOM_UTF8
                    + b"Report,Family participation\r\nFamilies counted,",
                    "xlsx": b"PK\x03\x04",
                    "pdf": b"%PDF",
                    "png": b"\x89PNG",
                }[format]
            )
            response.close()
        # Another browser never downloads it, even knowing its address.
        assert Client().post(download).status_code in {302, 403}
    finally:
        server.close()
        peer.close()


def test_an_export_whose_worker_died_waits_out_a_hold_and_says_so(http_scenario):
    """Its Task is abandoned during the hold and tried again after it (#4121)."""
    setup, browser = http_scenario
    request = create(http_scenario)
    with work_transaction():
        act(_status(TaskRun.objects.get(pk=request.task_id)), "claim", lease_seconds=60)
    with unguarded():
        TaskRun.objects.filter(pk=request.task_id).update(
            lease_expires_at=Now() - timedelta(seconds=1)
        )
        gate = CampaignWorkGate.objects.create(
            campaign_id=request.campaign_id,
            request_id=uuid4(),
            initiated_by_id=uuid4(),
            state="preparing",
        )
    handlers = {EXPORT: export_handler(store=setup[0], root=setup[3])}

    def recover():
        """The general worker's recovery, and how the Task stands after it."""
        with task_login(ServiceRole.WORKER, exact=True):
            done = recover_hint(
                request.task_id,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers=handlers,
            )
        row = TaskRun.objects.get(pk=request.task_id)
        return done, row.state, row.attempt

    def shown():
        """The page follows an export that will be tried again."""
        response, body = read(browser, page(request))
        assert response.status_code == 200
        assert b"data-live-pending" in body and b"Trying again in a moment" in body
        assert b'id="export-cancel"' in body and b'id="export-retry"' not in body
        assert b"The file could not be created" not in body
        return b"Other campaign work" in body

    assert recover() == (False, "abandoned", 1)
    assert shown()
    # Nothing changes while the hold lasts, however often it is tried.
    assert recover() == (False, "abandoned", 1)
    with unguarded():
        CampaignWorkGate.objects.filter(pk=gate.pk).delete()
    assert not shown()
    assert recover() == (True, "retry_wait", 1)
    assert not shown()


def test_download_busy_is_retryable_and_does_not_discard_artifact(
    http_scenario, settings
):
    """A capacity failure leaves the file ready for a fresh authorized retry."""
    setup, browser = http_scenario
    request = create(http_scenario)
    run_export(setup, request)
    download = export_action(page(request), "download")
    pool = settings.STEWARDSHIP_DOWNLOAD_POOL
    server, peer = socket.socketpair()
    pool.acquire()
    try:
        response = post(browser, download, **{"gunicorn.socket": server})
        assert response.status_code == 503
        assert response["Retry-After"] == "5"
    finally:
        pool.release()
    try:
        response = post(browser, download, **{"gunicorn.socket": server})
        assert response.status_code == 200
        response.close()
    finally:
        server.close()
        peer.close()


def test_anonymous_requests_never_get_export_metadata(http_scenario):
    """No authenticated requester means no campaign/file existence disclosure."""
    request = create(http_scenario)
    assert Client().get(page(request)).status_code in {302, 403}


def test_form_csrf_and_invalid_cancel_are_distinct_from_completed_conflict(
    http_scenario,
):
    """Conventional form CSRF works; malformed commands do not return conflicts."""
    setup, browser = http_scenario
    request = create(http_scenario)
    path = export_action(page(request), "cancel")
    assert post(browser, path, {"unknown": "value"}).status_code == 400
    run_export(setup, request)
    assert post(browser, path).status_code == 409
    queued = create(http_scenario)
    response = browser.post(
        export_action(page(queued), "cancel"),
        {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value},
    )
    assert response.status_code == 302
