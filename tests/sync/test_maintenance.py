"""The updater's maintenance barrier: changes refused, health still served."""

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
    """Every state-changing method gets 503 and the update message."""
    flag.touch()
    response = process(method, view)
    assert response.status_code == 503
    assert response["Retry-After"] == "60"
    assert "update is in progress" in response.content.decode()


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
    assert response.json() == {"status": "ok", "database": True, "maintenance": True}


@pytest.mark.django_db
def test_signed_in_post_is_refused_end_to_end(signed_in, flag):
    """Through the full middleware stack, a signed-in POST meets the barrier."""
    flag.touch()
    response = signed_in.post("/settings/")
    assert response.status_code == 503
