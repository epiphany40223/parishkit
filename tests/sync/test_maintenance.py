"""The updater's maintenance barrier: changes refused, health still served."""

import json
from pathlib import Path

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from parishkit.sync import maintenance


@pytest.fixture
def flag(settings, tmp_path):
    """Point the barrier at a flag file under tmp_path (absent at first)."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    return settings.SYNC_MAINTENANCE_FILE


def process(method, view):
    """Run the middleware's view check for one request; return its answer."""
    request = getattr(RequestFactory(), method)("/x")
    middleware = maintenance.MaintenanceMiddleware(lambda r: HttpResponse())
    return middleware.process_view(request, view, (), {})


def view(request):
    """A stand-in for any ordinary view."""
    return HttpResponse()


def test_inactive_without_a_file_setting(settings):
    """No configured file means no barrier."""
    settings.SYNC_MAINTENANCE_FILE = None
    assert not maintenance.active()


def test_active_follows_the_file(flag):
    """The barrier is up exactly while the updater's file exists."""
    assert not maintenance.active()
    flag.touch()
    assert maintenance.active()
    flag.unlink()
    assert not maintenance.active()


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_changes_are_refused_during_maintenance(flag, method):
    """Every state-changing method gets 503 and an in-frame page (UI-R-003)."""
    flag.touch()
    response = process(method, view)
    assert response.status_code == 503
    assert response["Retry-After"] == "60"
    assert response["Content-Type"].startswith("text/html")
    body = response.content.decode()
    title = "Sync is being updated or repaired"
    assert f'<h1 class="state-title">{title}</h1>' in body
    assert f"<title>{title}" in body
    assert maintenance.REFUSAL in body
    # No Referer: the way back is the Dashboard (shell.previous_page).
    assert "Return to the previous page" in body and 'href="/"' in body


@pytest.mark.parametrize("method", ["get", "head", "options"])
def test_reads_continue_during_maintenance(flag, method):
    """Safe methods are never refused."""
    flag.touch()
    assert process(method, view) is None


def test_changes_pass_when_lifted(flag):
    """Without the file, changes go through."""
    assert process("post", view) is None


def test_exempt_views_accept_changes(flag):
    """Signing in and out stay possible during maintenance."""
    flag.touch()
    assert process("post", maintenance.maintenance_exempt(lambda r: None)) is None


@pytest.mark.django_db
def test_health_reports_the_barrier(client, flag):
    """Health is served, without a session, and says maintenance is on."""
    flag.touch()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": True,
        "maintenance": True,
        "config_upgrades": "ok",
        "storage": "ok",
        "steps_running": 0,
        "steps_stuck": 0,
        "steps_unsure": 0,
        "drain_limit": 3600,
    }


@pytest.mark.django_db
def test_signed_in_post_is_refused_end_to_end(signed_in, flag):
    """Through the full middleware stack, a signed-in POST meets the barrier."""
    flag.touch()
    response = signed_in.post("/settings/")
    assert response.status_code == 503


@pytest.mark.parametrize(
    "content, expected",
    [
        ("", None),
        ("\n  \n", None),
        ("Updating to 1.4.0\nsecond line", "Updating to 1.4.0"),
        ("  padded \x1b[31m  ", "padded [31m"),
        ("x" * 500, "x" * maintenance.REASON_LENGTH),
    ],
)
def test_reason_is_the_files_first_line(flag, content, expected):
    """The reason is the first non-blank line, cleaned and cut short."""
    flag.write_text(content)
    assert maintenance.reason() == expected


def test_no_reason_without_the_file(flag):
    """No barrier, no reason."""
    assert maintenance.reason() is None


def test_refusal_includes_the_reason(flag):
    """A refused change says why, with the reason escaped."""
    flag.write_text("Updating to <1.4.0>\n")
    response = process("post", view)
    assert maintenance.refusal_text() == (
        "Changes are paused while Sync is being updated or repaired "
        "(Updating to <1.4.0>)."
    )
    body = response.content.decode()
    assert "updated or repaired (Updating to &lt;1.4.0&gt;)." in body


def test_the_page_script_has_the_same_refusal():
    """What sync.js says if the server sends no words is ``REFUSAL`` too."""
    script = Path(maintenance.__file__).parent / "core/static/sync/sync.js"
    assert f'    maintenance: "{maintenance.REFUSAL}"\n' in script.read_text("utf-8")


def test_refusal_returns_to_the_sending_page(flag):
    """The way back is the same-origin Referer; a foreign one is ignored."""
    flag.touch()
    middleware = maintenance.MaintenanceMiddleware(lambda r: HttpResponse())
    own = RequestFactory().post(
        "/x", headers={"Referer": "http://testserver/settings/"}
    )
    assert 'href="http://testserver/settings/"' in (
        middleware.process_view(own, view, (), {}).content.decode()
    )
    foreign = RequestFactory().post("/x", headers={"Referer": "https://evil.example/"})
    assert 'href="/"' in middleware.process_view(foreign, view, (), {}).content.decode()


@pytest.mark.django_db
def test_pages_carry_the_refusal_for_the_script_during_maintenance(flag, signed_in):
    """UI-R-013: <body data-maintenance> holds the reason sync.js shows beside
    every change control it makes unavailable; absent when the barrier is down."""
    assert 'data-maintenance="' not in signed_in.get("/runs/").content.decode()
    flag.write_text("Updating to <1.4.0>\n")
    page = signed_in.get("/runs/").content.decode()
    assert (
        'data-maintenance="Changes are paused while Sync is being updated or repaired '
        '(Updating to &lt;1.4.0&gt;)."' in page
    )


def test_in_place_refusal_is_json_for_the_helper(flag):
    """The in-place helper gets a JSON refusal to show beside the control."""
    flag.write_text("Updating to 1.4.0\n")
    request = RequestFactory().post("/x", headers={"X-ParishKit-Region": "r"})
    middleware = maintenance.MaintenanceMiddleware(lambda r: HttpResponse())
    response = middleware.process_view(request, view, (), {})
    assert response.status_code == 503
    assert response["Retry-After"] == "60"
    assert json.loads(response.content) == {
        "error": "maintenance",
        "message": (
            "Changes are paused while Sync is being updated or repaired "
            "(Updating to 1.4.0)."
        ),
    }


@pytest.mark.django_db
def test_pages_show_the_barrier_and_reason(flag, signed_in):
    """Every page says that Sync is updated or repaired, with the reason, escaped.

    The barrier is a status notice (UI-R-022): the work-in-progress spinner
    beside the words, announced politely, never colour alone.
    """
    assert maintenance.MESSAGE not in signed_in.get("/runs/").content.decode()
    flag.write_text("Updating <b>now</b>")
    page = signed_in.get("/runs/").content.decode()
    assert maintenance.MESSAGE in page
    assert "Updating &lt;b&gt;now&lt;/b&gt;" in page
    assert '<div class="notice notice-info maintenance-notice" role="status">' in page
    assert '<span class="spinner" aria-hidden="true"></span>' in page
