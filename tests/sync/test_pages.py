"""Health is public; every page of the shell needs a signed-in administrator."""

import pytest
from django.db import DatabaseError
from django.urls import reverse

from parishkit.sync.core import shell, views
from parishkit.sync.core.models import CoreSettings

PAGE_URLS = ["/", *(f"/{name}/" for name, _ in views.PAGES if name != "dashboard")]


def test_every_spec_page_has_a_route():
    """The navigation lists exactly the core spec's pages, in order."""
    assert [title for _, title in views.PAGES] == [
        "Dashboard",
        "Modules",
        "Runs",
        "Logs",
        "Audit",
        "Credentials",
        "Settings",
        "About",
    ]
    assert [reverse(f"sync:{name}") for name, _ in views.PAGES] == PAGE_URLS


@pytest.mark.django_db
def test_health_is_public_and_uncached(client):
    """Health needs no session, writes nothing and is never cached."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": True,
        "maintenance": False,
        "config_upgrades": "ok",
        "storage": "ok",
        "steps_running": 0,
        "steps_stuck": 0,
        "steps_unsure": 0,
        "drain_limit": 3600,
    }
    assert "no-cache" in response["Cache-Control"]
    assert not response.cookies


@pytest.mark.django_db
def test_health_fails_on_an_unmigrated_database(client):
    """A database without the migrations table (a fresh file) fails health."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE django_migrations RENAME TO hidden")
    try:
        response = client.get("/health")
    finally:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE hidden RENAME TO django_migrations")
    assert response.status_code == 503
    assert response.json()["database"] is False


@pytest.mark.django_db
def test_health_reports_an_unreadable_database(client, monkeypatch):
    """A broken database fails the health check with 503."""

    def broken(*args, **kwargs):
        raise DatabaseError("disk gone")

    monkeypatch.setattr(views.connection, "cursor", broken)
    response = client.get("/health")
    assert response.status_code == 503
    # Every field of the contract is there, whatever is wrong.
    assert response.json() == {
        "status": "unavailable",
        "database": False,
        "maintenance": False,
        "config_upgrades": "failed",
        "storage": "ok",
        "steps_running": 0,
        "steps_stuck": 0,
        "steps_unsure": 0,
        "drain_limit": 3600,
    }


@pytest.mark.django_db
def test_health_reports_the_schedulers_steps(client, monkeypatch):
    """Running and stuck ones each under their own name; neither fails it."""
    monkeypatch.setattr(views.scheduler, "steps", lambda: (2, 1))
    monkeypatch.setattr(views.scheduler, "unsure", lambda: 7)
    response = client.get("/health")
    assert response.status_code == 200
    found = response.json()
    assert (found["steps_running"], found["steps_stuck"]) == (2, 1)
    assert found["steps_unsure"] == 7


@pytest.mark.django_db
def test_health_says_how_long_an_update_waits(client, monkeypatch):
    """The setting, or else the limit of the drain that is under way. Asking
    writes nothing: no row of settings is made."""
    CoreSettings.objects.all().delete()
    assert client.get("/health").json()["drain_limit"] == 3600
    assert not CoreSettings.objects.exists()
    CoreSettings.objects.create(drain_limit_minutes=20)
    assert client.get("/health").json()["drain_limit"] == 1200
    # The updater would refuse anything out of bounds, and so never update.
    for minutes, limit in ((1, 600), (999, 7200)):
        CoreSettings.objects.update(drain_limit_minutes=minutes)
        assert client.get("/health").json()["drain_limit"] == limit
    monkeypatch.setattr(views.scheduler, "drain_limit", lambda: 900)
    assert client.get("/health").json()["drain_limit"] == 900


@pytest.mark.django_db
@pytest.mark.parametrize("url", PAGE_URLS)
def test_pages_send_signed_out_readers_to_sign_in(client, url):
    """No page of the shell is public."""
    response = client.get(url)
    assert response.status_code == 302
    assert response["Location"].startswith("/sign-in/?next=")


@pytest.mark.django_db
def test_sign_in_page_is_public(client):
    """The sign-in page itself needs no session."""
    assert client.get("/sign-in/").status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("url", PAGE_URLS)
def test_pages_render_for_a_signed_in_reader(signed_in, url):
    """A signed-in reader sees the placeholder with the navigation."""
    # /settings/ itself goes to its first section.
    response = signed_in.get(url, follow=url == "/settings/")
    assert response.status_code == 200
    body = response.content.decode()
    assert 'aria-current="page"' in body
    for group in shell.NAV:
        for entry in group.entries:
            assert f'href="{entry.url}"' in body
