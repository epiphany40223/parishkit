"""An export's own page through ``pk-admin get``/``post`` (#2780).

#2780 retires ``export status``, ``export cancel``, ``export retry``,
``export download`` and ``export exact status``/``cancel``/``retry``
(with the host wrapper's ``export fetch``). Every export has one page
(``report_export``), and its whole flow works
through the generic interface (#2779), proved here end to end on the
restricted web login: an export's state read and followed with ``--watch``
until its file is ready, the file saved with ``post --out`` (the page's
bytes and events, refused from a read-only session and once its window has
passed), a queued export cancelled and a failed one retried with the page's
own forms. Process
admission is replaced by the test's own Django assembly; everything after
it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.
import hashlib
import socket
from codecs import BOM_UTF8

import pytest
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.reports.export_models import ExportRequest

from .admin_cli_helpers.export import read_only_session
from .admin_cli_helpers.generic import form, generic
from .admin_cli_helpers.task_retry import approved_by_browser
from .taskrun_builders import act
from .test_export_cleanup_postgresql import expire_publication
from .test_export_jobs_postgresql import run_export, scenario  # noqa: F401
from .test_export_views_postgresql import (  # noqa: F401
    create,
    http_scenario,
    post,
    restricted_download_pool,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def exports(http_scenario, settings, monkeypatch, tmp_path):
    """The generic runner over the export scenario, and a full-scope session
    approved from its signed-in browser: ``(run, secret)``."""
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    run = generic(service, monkeypatch, tmp_path)
    run.service = service
    return run, approved_by_browser(service)


def outcomes(event_type):
    """The ``outcome`` of each event of this type, oldest first."""
    return [
        context["outcome"]
        for context in AuditContext.objects.filter(event__event_type=event_type)
        .order_by("event__created_at", "event__id")
        .values_list("context", flat=True)
    ]


def page_download(http_scenario, settings, request):
    """The export page's download of ``request`` by the browser: its bytes."""
    _, browser = http_scenario
    route = reverse("admin:report_export_download", args=[request.pk])
    server, peer = socket.socketpair()
    try:
        with restricted_download_pool(settings):
            response = post(browser, route, **{"gunicorn.socket": server})
            assert response.status_code == 200
            body = b"".join(response.streaming_content)
            response.close()
        return body
    finally:
        server.close()
        peer.close()


def status(run, secret, request):
    """``get report_export``: the export's page document."""
    code, page, _ = run(
        "get", "report_export", f"request_id={request.pk}", secret=secret
    )
    assert code == 0, page
    return page


def download(run, secret, request):
    """The page's Download form posted with ``--out -``: (exit, bytes, summary)."""
    code, payload, err = run.raw(
        "post",
        "report_export",
        "--arg",
        f"request_id={request.pk}",
        "--form",
        "export-download",
        "--out",
        "-",
        secret=secret,
    )
    return code, payload, err


def test_an_export_is_followed_and_its_file_saved_through_get_and_post(
    exports, http_scenario, settings
):
    """The page shows a queued export, live, with its Cancel; ``--watch``
    follows it until the file is ready; its Download, posted with ``--out``,
    writes the page's own bytes with the page's opening and closing events.
    A read-only session reads the page but never downloads, and past its
    window the file is no longer available (#1398)."""
    run, secret = exports
    setup, _ = http_scenario
    request = create(http_scenario)
    page = status(run, secret, request)
    assert page["live"] is True
    assert {item["id"] for item in page["forms"]} >= {"export-cancel"}
    assert "export-download" not in {item["id"] for item in page["forms"]}
    run_export(setup, request)
    code, document, _ = run(
        "get",
        "report_export",
        f"request_id={request.pk}",
        "--watch",
        "2",
        secret=secret,
    )
    assert code == 0 and document["final"] and document["live"] is False, document
    assert form(document, "export-download")["available"]
    body = page_download(http_scenario, settings, request)
    code, payload, err = download(run, secret, request)
    assert code == 0, err
    assert payload == body
    assert payload.startswith(BOM_UTF8 + b"Report,Family participation\r\n")
    assert f'"sha256": "{hashlib.sha256(body).hexdigest()}"' in err
    # The page's opening and closing events, twice: the browser's, then the
    # session's.
    assert outcomes("export_downloaded") == ["started", "succeeded"] * 2

    reader = read_only_session(run.service)
    code, page, _ = run(
        "get", "report_export", f"request_id={request.pk}", secret=reader
    )
    assert code == 0 and form(page, "export-download")
    code, payload, err = download(run, reader, request)
    assert code == 1 and payload == b"" and '"denied"' in err
    assert outcomes("export_downloaded") == ["started", "succeeded"] * 2

    expire_publication(request)
    code, payload, err = download(run, secret, request)
    assert code == 1 and payload == b"" and '"not_available"' in err


def test_a_queued_export_is_cancelled_and_a_failed_one_retried_through_post(
    exports, http_scenario
):
    """Cancel export cancels a queued export once, with the page's event; a
    published export offers no Cancel. Retry export reruns the latest failed
    run under the page's own request key, once."""
    run, secret = exports
    setup, _ = http_scenario
    request = create(http_scenario)
    page = status(run, secret, request)
    code, landed, _ = run(
        "post",
        "--from",
        run.save(page, "export"),
        "--form",
        "export-cancel",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    request.refresh_from_db()
    assert "export-cancel" not in {item["id"] for item in landed["forms"]}
    assert [
        context
        for context in AuditContext.objects.filter(
            event__event_type="export_cancelled"
        ).values_list("context", flat=True)
    ] == [{"outcome": "cancelled", "report": "participation", "format": "csv"}]
    published = create(http_scenario)
    run_export(setup, published)
    assert "export-cancel" not in {
        item["id"] for item in status(run, secret, published)["forms"]
    }

    failed = create(http_scenario)
    with work_transaction():
        act(act(_status(failed.task), "claim"), "permanent_failure")
    page = status(run, secret, failed)
    retry = form(page, "export-retry")
    key = retry["hidden"]["request_key"]
    code, landed, _ = run(
        "post",
        "--from",
        run.save(page, "failed"),
        "--form",
        "export-retry",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    assert failed.task.chain_runs.filter(retry_command_id=key).count() == 1
    assert landed["live"] is True
    assert "export-retry" not in {item["id"] for item in landed["forms"]}
    # The same page posted again sends the same request key: the retry is
    # replayed, never run twice.
    code, again, _ = run(
        "post",
        "--from",
        run.save(page, "failed"),
        "--form",
        "export-retry",
        secret=secret,
    )
    assert code == 0, again
    assert failed.task.chain_runs.count() == 2
    assert ExportRequest.objects.count() == 3
