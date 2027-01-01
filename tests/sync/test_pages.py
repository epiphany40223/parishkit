"""Health is public; every page of the shell needs a signed-in administrator."""

import ast
from pathlib import Path

import pytest
from django.db import DatabaseError
from django.urls import reverse

from parishkit.sync.core import shell, views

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
    }


@pytest.mark.django_db
def test_health_reports_the_schedulers_steps(client, monkeypatch):
    """Running and stuck ones each under their own name; neither fails it."""
    monkeypatch.setattr(views.scheduler, "steps", lambda: (2, 1))
    response = client.get("/health")
    assert response.status_code == 200
    found = response.json()
    assert (found["steps_running"], found["steps_stuck"]) == (2, 1)


def only_a_constant(source, name):
    """Whether the function ``name`` in ``source`` does nothing but, maybe,
    return a constant (a docstring aside)."""
    (found,) = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    body = found.body[1:] if ast.get_docstring(found) else found.body
    plain = (ast.Pass, ast.Return, ast.Tuple, ast.Constant, ast.Load)
    nodes = [node for statement in body for node in ast.walk(statement)]
    return all(isinstance(node, plain) for node in nodes)


def test_the_steps_are_counted_from_the_day_one_can_run():
    """The updater stops Sync when /health counts no step. So once the
    scheduler starts anything (jobs task 6.2), a constant here would let it
    stop a running one: the real counts must come with it."""
    source = Path(views.scheduler.__file__).read_text()
    assert only_a_constant(source, "start") or not only_a_constant(source, "steps")
    # The check tells the two apart.
    assert only_a_constant("def start():\n    'Why.'\n", "start")
    assert not only_a_constant("def start():\n    Thread().start()\n", "start")
    assert only_a_constant("def steps():\n    return 0, 0\n", "steps")
    assert not only_a_constant("def steps():\n    return len(RUNNING), 0\n", "steps")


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
