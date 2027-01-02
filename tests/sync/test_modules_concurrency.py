"""Two administrators turning on the same failed module at once (#2216), and
two answers of a service stored at once (#2217).

Runs on a real SQLite database file, with one connection per thread, so
the write transactions (``transaction_mode=IMMEDIATE``) really serialize
the two. Not marked ``django_db``: the in-memory test
database is not used at all.
"""

import contextlib
import threading
import time

import pytest
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from parishkit.sync import runtime
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import lookups, names, references, storage, upgrades
from parishkit.sync.modules.models import ConfigRevision, ModuleState
from parishkit.sync.modules.names import Found
from parishkit.sync.settings.base import sqlite_database

from .revisions import plant_revision, rewrite_revisions

NAME = "fake-module"

# How long the first retry, inside its upgrade, waits for the second to
# reach the same point. With the read inside the write transaction the
# second never can (it waits for the lock), so this always runs out.
MEETING_TIMEOUT = 1.0


@pytest.fixture
def file_database(tmp_path, django_db_blocker):
    """Point every thread's default connection at a migrated database file
    under ``tmp_path``; restore the test database's afterwards."""
    path = tmp_path / "sync.sqlite3"
    runtime.initialize_database(path)
    original_settings = connections.settings["default"]
    original_connection = connections["default"]
    connections.settings["default"] = connections.configure_settings(
        sqlite_database(path)
    )["default"]
    with django_db_blocker.unblock():
        connections["default"] = connections.create_connection("default")
        try:
            call_command("migrate", verbosity=0)
            yield path
        finally:
            connections["default"].close()
            connections.settings["default"] = original_settings
            connections["default"] = original_connection


def failed_then_fixed(fake_module):
    """Record a failed upgrade, then fix the stored config so a retry works."""
    old = {
        "name": "Old Parish",
        "retries": "lots",
        "threshold": "0.5",
        "notify": True,
        "report_to": None,
        "keywords": [],
        "options": {"when_leaving": "remove", "tone": "plain"},
        "rules": [{"id": "r1", "group": "lectors", "enabled": True, "sources": []}],
    }
    plant_revision(
        module=NAME,
        number=1,
        actor="a@example.org",
        config_version=1,
        document=old,
        kind="save",
        touched={"module": True, "records": ["r1"]},
        collections=["rules"],
    )
    assert upgrades.upgrade_all() == [NAME]
    rewrite_revisions(NAME, document={**old, "retries": 3})


def at_once(*calls):
    """Make each call in a thread and on a connection of its own; none may
    fail or hang."""
    errors = []

    def run(call):
        """One of them."""
        try:
            call()
        except Exception as error:  # reported by the assertion below
            errors.append(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []


def test_two_answers_at_once_log_a_rename_once(file_database, monkeypatch, caplog):
    """A lookup and a job bring the same new name. The first holds the write
    lock from its read on, so the second finds the name already stored."""
    lectors = references.Use("ps_ministry", 4417)
    names.register({lectors})
    names.saw(
        "ps_ministry", {4417: Found("Lectors")}, asked=timezone.now(), complete=False
    )
    at = timezone.now()
    meeting = threading.Barrier(2, timeout=MEETING_TIMEOUT)
    real = names.notice_found

    def meet_then_notice(*args):
        """Wait for the other answer to have read the old name, if it can."""
        with contextlib.suppress(threading.BrokenBarrierError):
            meeting.wait()
        return real(*args)

    monkeypatch.setattr(names, "notice_found", meet_then_notice)

    def store():
        """One of the two answers."""
        names.saw("ps_ministry", {4417: Found("Readers")}, asked=at, complete=False)

    with caplog.at_level("INFO", logger=names.__name__):
        at_once(store, store)
    assert [record.getMessage() for record in caplog.records] == [
        "Ministry 4417 renamed 'Lectors' to 'Readers'."
    ]
    assert names.rows_of({lectors})[lectors].previous_name == "Lectors"


def test_two_people_checking_at_once_share_one_lookup(
    file_database, monkeypatch, settings
):
    """Its own thread stores the answer, which both pages then show."""
    settings.SYNC_MODULES = ["sync.fake_module.planned.CALENDARS"]
    hall = references.Use("calendar", "hall@example.org")
    names.register({hall})
    asked, answer = [], threading.Event()

    def read(credential, ids, ends):
        """Answer once both have asked."""
        asked.append(ids)
        assert answer.wait(10)
        return lookups.Answer({hall.id: Found("Hall")})

    monkeypatch.setattr(lookups, "import_string", lambda path: read)
    lookups.reset()
    found = []

    def check():
        """Press Check now."""
        found.append(lookups.start("calendars", "calendar", [hall.id], str))

    try:
        at_once(check, check)
        assert found[0] is found[1]
        answer.set()
        until = time.monotonic() + 10
        while not found[0].over and time.monotonic() < until:
            time.sleep(0.01)
        assert found[0].state == lookups.DONE and len(asked) == 1
        assert references.name(hall) == "Hall"
    finally:
        answer.set()
        lookups.reset()


def test_the_source_cant_change_before_the_names_are_stored(
    file_database, monkeypatch, settings
):
    """Somebody confirms another organization just after the lookup saw that its
    own is still the parish's. That waits until the names are stored: the look
    and the storing are one transaction."""
    settings.SYNC_MODULES = ["sync.fake_module.planned.TEAMS"]
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"parishsoft_organization_id": 7}
    )
    lectors = references.Use("ps_ministry", 4417)
    names.register({lectors})
    source = lookups.source_of("teams", "ps_ministry")
    lookup = lookups.Lookup("teams", "ps_ministry", source)
    order, real = [], lookups.source_of

    def confirm():
        """Confirm another organization, as Settings does."""
        CoreSettings.objects.update(parishsoft_organization_id=8)
        order.append("confirmed")
        connections.close_all()

    other = threading.Thread(target=confirm)

    def look(*args):
        """Look, and give the other one time to get in between, if it can."""
        found = real(*args)
        other.start()
        other.join(MEETING_TIMEOUT)
        order.append("looked")
        return found

    answer = lookups.Answer({4417: Found("Lectors")})
    monkeypatch.setattr(lookups, "import_string", lambda path: lambda *args: answer)
    monkeypatch.setattr(lookups, "source_of", look)
    lookups.attempt(lookup, frozenset([4417]), "made-up")
    other.join(30)
    assert order == ["looked", "confirmed"]
    assert lookup.state == lookups.DONE and references.name(lectors) == "Lectors"


def test_two_retries_at_once_write_one_upgrade(fake_module, file_database, monkeypatch):
    """Both threads find the failure recorded and retry the upgrade. The
    first holds the write lock from its read to its new revision, so the
    second reads the upgraded config and only turns the module on: one
    upgrade revision, no IntegrityError. (Reading before taking the lock
    let both upgrade revision 1 and both insert revision 2.)"""
    failed_then_fixed(fake_module)
    meeting = threading.Barrier(2, timeout=MEETING_TIMEOUT)
    real = storage.upgrade_document

    def meet_then_upgrade(*args):
        """Wait for the other retry to reach its upgrade too, if it can."""
        # Broken by the timeout: the other retry is waiting for the lock.
        with contextlib.suppress(threading.BrokenBarrierError):
            meeting.wait()
        return real(*args)

    monkeypatch.setattr(storage, "upgrade_document", meet_then_upgrade)
    at_once(
        lambda: storage.set_module_enabled(NAME, True, actor="a@example.org"),
        lambda: storage.set_module_enabled(NAME, True, actor="b@example.org"),
    )
    kinds = list(
        ConfigRevision.objects.filter(module=NAME).values_list("kind", flat=True)
    )
    assert kinds == ["upgrade", "save"]
    state = ModuleState.objects.get(module=NAME)
    assert state.enabled and state.upgrade_error == ""
