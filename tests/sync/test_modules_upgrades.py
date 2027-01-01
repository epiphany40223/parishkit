"""Startup config upgrades, the health check and ``serve`` (#2216, 1.6)."""

import logging

import pytest

from parishkit.sync import cli, notify
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.modules import storage, upgrades
from parishkit.sync.modules.models import ConfigRevision, ModuleState

from .revisions import plant_revision, rewrite_revisions

NAME = "fake-module"
COLLECTIONS = ["rules"]  # what the fake module stores as collections

pytestmark = pytest.mark.django_db


@pytest.fixture
def sent(monkeypatch):
    """What ``notify.send`` was asked to send (it logs until #2468)."""
    calls = []
    monkeypatch.setattr(notify, "send", lambda *args: calls.append(args))
    return calls


def stored(version, document, number=1):
    """A revision stored by an older version of Sync."""
    return plant_revision(
        module=NAME,
        number=number,
        actor="a@example.org",
        config_version=version,
        document=document,
        kind="save",
        touched={"module": True, "records": []},
        collections=COLLECTIONS,
    )


def version_1(**changes):
    """A config_version 1 document (``name``; rules without priority)."""
    document = {
        "name": "Old Parish",
        "retries": 3,
        "threshold": "0.5",
        "notify": True,
        "report_to": None,
        "keywords": [],
        "options": {"when_leaving": "remove", "tone": "plain"},
        "rules": [
            {"id": "keep-me", "group": "lectors", "enabled": True, "sources": []},
            {"id": "and-me", "group": "ushers", "enabled": False, "sources": []},
        ],
    }
    document.update(changes)
    return document


def test_an_old_document_is_upgraded_as_one_system_revision(fake_module, sent):
    """Both upgrades run; one revision by the system; record ids kept."""
    stored(1, version_1())
    assert upgrades.upgrade_all() == []
    revisions = list(ConfigRevision.objects.filter(module=NAME))
    assert [r.number for r in revisions] == [2, 1]
    upgraded = revisions[0]
    assert (upgraded.kind, upgraded.actor, upgraded.config_version) == (
        "upgrade",
        "system",
        3,
    )
    assert upgraded.summary == "Upgraded from configuration version 1"
    assert upgraded.document["display_name"] == "Old Parish"
    assert [r["id"] for r in upgraded.document["rules"]] == ["keep-me", "and-me"]
    assert all(r["priority"] == 5 for r in upgraded.document["rules"])
    assert storage.current(NAME)[1].display_name == "Old Parish"
    assert (
        AuditRecord.objects.filter(action="module.config.upgrade", outcome="ok").count()
        == 1
    )
    assert sent == []


def test_current_config_and_new_modules_need_nothing(fake_module):
    """Nothing stored (it starts current) or already current: no revision."""
    assert upgrades.upgrade_all() == []
    assert not ConfigRevision.objects.exists()
    storage.newest(NAME)
    assert upgrades.upgrade_all() == []
    assert ConfigRevision.objects.count() == 1


def test_a_failure_during_an_update_fails_health_and_saves_nothing(
    fake_module, maintenance_flag, sent, client
):
    """With the barrier up the module stays as it was, health fails (503)
    so the updater rolls back, and the administrators are told."""
    maintenance_flag.touch()
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=True)
    assert upgrades.upgrade_all() == [NAME]
    assert ConfigRevision.objects.count() == 1
    state = ModuleState.objects.get(module=NAME)
    assert state.enabled and state.upgrade_failed_in_update
    assert state.upgrade_error == (
        "the upgraded settings don't pass the current checks (Retries)"
    )
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["config_upgrades"] == "failed"
    assert [(level, subject) for level, subject, _ in sent] == [
        (logging.ERROR, "Fake module: configuration upgrade failed")
    ]
    assert "rolls back" in sent[0][2]
    failed = AuditRecord.objects.get(action="module.config.upgrade", outcome="failed")
    assert failed.details == {
        "reason": state.upgrade_error,
        "during_update": True,
        "blocks_update": True,
        "turned_off": False,
    }


def test_a_failure_outside_an_update_turns_the_module_off(fake_module, sent, client):
    """A manual restart: the module goes off, health stays up, and the
    administrators are told why."""
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=True)
    assert upgrades.upgrade_all() == [NAME]
    state = ModuleState.objects.get(module=NAME)
    assert not state.enabled and not state.upgrade_failed_in_update
    assert client.get("/health").status_code == 200
    assert sent[0][2].endswith(
        "The module is turned off; it stays off. Turning it on retries the "
        "upgrade first, which may need a version of Sync whose upgrade works."
    )


def test_a_later_success_clears_the_failure(
    fake_module, maintenance_flag, sent, client
):
    """Once the config is current, health passes again."""
    maintenance_flag.touch()
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=True)
    upgrades.upgrade_all()
    assert client.get("/health").json()["config_upgrades"] == "failed"
    rewrite_revisions(NAME, document=version_1())
    assert upgrades.upgrade_all() == []
    assert client.get("/health").json()["config_upgrades"] == "ok"
    assert ModuleState.objects.get(module=NAME).upgrade_error == ""


def test_a_module_already_off_does_not_block_an_update(
    fake_module, maintenance_flag, sent, client
):
    """Nothing is silently disabled when the module was already off: the
    failure is recorded, audited and sent, the module stays off, and
    health passes so the update goes on."""
    maintenance_flag.touch()
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=False)
    assert upgrades.upgrade_all() == [NAME]
    state = ModuleState.objects.get(module=NAME)
    assert not state.enabled and not state.upgrade_failed_in_update
    assert state.upgrade_error.startswith("the upgraded settings don't pass")
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["config_upgrades"] == "ok"
    assert "already off, so the update goes on" in sent[0][2]
    failed = AuditRecord.objects.get(action="module.config.upgrade", outcome="failed")
    assert failed.details["blocks_update"] is False


def test_turning_on_a_failed_module_retries_its_upgrade_and_enables_it(
    fake_module, sent
):
    """The recorded failure is retried first: once the upgrade works it is
    saved as a system revision, the failure cleared, and the module on."""
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=True)
    upgrades.upgrade_all()
    assert not storage.is_enabled(NAME)
    rewrite_revisions(NAME, document=version_1())
    storage.set_module_enabled(NAME, True, actor="a@example.org")
    assert storage.is_enabled(NAME)
    latest = storage.newest(NAME)
    assert (latest.number, latest.kind, latest.actor) == (2, "upgrade", "system")
    assert ModuleState.objects.get(module=NAME).upgrade_error == ""


def test_turning_on_a_module_whose_upgrade_still_fails_is_refused(fake_module, sent):
    """The retry fails: refused naming the failure, the module stays off,
    nothing is saved, and the retry is audited."""
    stored(1, version_1(retries="lots"))
    upgrades.upgrade_all()
    with pytest.raises(storage.Refused) as raised:
        storage.set_module_enabled(NAME, True, actor="a@example.org")
    assert raised.value.code == "upgrade_failed"
    assert raised.value.message == (
        "This module can't be turned on: its configuration upgrade still fails "
        "(the upgraded settings don't pass the current checks (Retries))."
    )
    assert not storage.is_enabled(NAME) and ConfigRevision.objects.count() == 1
    retried = AuditRecord.objects.get(actor="a@example.org", outcome="failed")
    assert retried.details["retried"] is True


@pytest.mark.parametrize(
    ("step", "words"),
    [
        (
            lambda d: {**d, "rules": [{**r, "id": "new"} for r in d["rules"]]},
            "keep the records' ids",
        ),
        (
            lambda d: {
                **d,
                "rules": [
                    {k: v for k, v in r.items() if k != "id"} for r in d["rules"]
                ],
            },
            "malformed",
        ),
        (lambda d: None, "returned no document"),
        (lambda d: d["missing"], "upgrade from configuration version 2 failed"),
    ],
)
def test_an_upgrade_must_return_a_document_with_the_same_ids(
    fake_module, monkeypatch, sent, step, words
):
    """Ids survive upgrades; a step that loses, invents or crashes fails."""
    monkeypatch.setitem(fake_module.upgrades, 2, step)
    stored(1, version_1())
    assert upgrades.upgrade_all() == [NAME]
    assert words in ModuleState.objects.get(module=NAME).upgrade_error
    assert ConfigRevision.objects.count() == 1


def test_config_from_a_newer_version_is_a_failure(fake_module, sent):
    """A downgrade would run newer config on older code: refused."""
    stored(4, {"display_name": "From the future"})
    assert upgrades.upgrade_all() == [NAME]
    assert "newer version" in ModuleState.objects.get(module=NAME).upgrade_error


def test_a_crashing_validator_is_a_plain_failure(fake_module, monkeypatch, sent):
    """Not every exception is a ValidationError: any failure of one
    module's upgrade is recorded with a plain reason."""

    def crash(*args, **kwargs):
        """A validator that fails with something Pydantic does not wrap."""
        raise TypeError("synthetic-private-value")

    monkeypatch.setattr(fake_module.config_model, "model_validate", crash)
    stored(1, version_1())
    assert upgrades.upgrade_all() == [NAME]
    assert ModuleState.objects.get(module=NAME).upgrade_error == upgrades.INCOMPLETE
    assert "synthetic-private-value" not in str(sent)


def test_a_database_error_is_never_the_modules_failure(
    fake_module, monkeypatch, sent, gunicorn, capsys
):
    """A locked, full or read-only database (here: refusing as the revision
    is written) propagates: the module is not blamed, stays on, nothing is
    saved or sent, and serve stops with the database message."""
    from django.db import OperationalError

    def refuse(*args):
        """The database refusing mid-upgrade."""
        raise OperationalError("database is locked")

    monkeypatch.setattr(storage, "touched", refuse)
    stored(1, version_1())
    ModuleState.objects.create(module=NAME, enabled=True)
    with pytest.raises(OperationalError):
        upgrades.upgrade_all()
    state = ModuleState.objects.get(module=NAME)
    assert state.enabled and not state.upgrade_error
    assert not state.upgrade_failed_in_update
    assert ConfigRevision.objects.count() == 1 and sent == []
    assert not AuditRecord.objects.filter(outcome="failed").exists()
    assert cli.serve() == 2
    err = capsys.readouterr().err
    assert "could not use the database" in err and "locked" in err
    assert "gunicorn" not in gunicorn


def test_an_unexpected_key_is_never_repeated(
    fake_module, maintenance_flag, sent, caplog
):
    """A key the schema does not know could be anything the document held:
    the audit, the alert and the log describe it, never quote it."""
    maintenance_flag.touch()
    stored(1, version_1(**{"private-token-abc": "synthetic-private-value"}))
    assert upgrades.upgrade_all() == [NAME]
    reason = ModuleState.objects.get(module=NAME).upgrade_error
    assert reason == (
        "the upgraded settings don't pass the current checks (an unexpected field)"
    )
    audited = str(list(AuditRecord.objects.values_list("details", flat=True)))
    for text in (reason, audited, str(sent), caplog.text):
        assert "private-token-abc" not in text
        assert "synthetic-private-value" not in text


def test_a_failing_record_is_named_by_titles_never_by_its_contents(
    fake_module, maintenance_flag, sent, caplog
):
    """A record failing the current checks is named by the schema's titles
    and its position, never by its label (a group address, config content)
    or any other stored value: not in the recorded reason, the audit
    details, the log or the alert."""
    maintenance_flag.touch()
    private = "synthetic private@example.org"  # a space fails the group check
    rules = [
        {"id": "keep-me", "group": "lectors", "enabled": True, "sources": []},
        {"id": "bad-one", "group": private, "enabled": False, "sources": []},
    ]
    stored(1, version_1(rules=rules))
    with caplog.at_level(logging.INFO):
        assert upgrades.upgrade_all() == [NAME]
    reason = ModuleState.objects.get(module=NAME).upgrade_error
    assert reason == (
        "the upgraded settings don't pass the current checks "
        "(Rules \u203a Rule 2 \u203a Group address)"
    )
    audited = str(list(AuditRecord.objects.values_list("details", flat=True)))
    assert sent and "Rule 2" in str(sent) and "Rule 2" in caplog.text
    for text in (reason, audited, str(sent), caplog.text):
        for stored_value in (private, "private@example.org", "lectors", "Old Parish"):
            assert stored_value not in text


@pytest.fixture
def gunicorn(monkeypatch):
    """Stand-ins for the static files check and gunicorn, recording order."""
    from django.db import connections

    from parishkit.sync import server
    from parishkit.sync.core import checks

    order = []
    monkeypatch.setattr(checks, "manifest_problems", lambda: [])
    monkeypatch.setattr(connections, "close_all", lambda: order.append("close"))
    monkeypatch.setattr(
        server.SyncApplication, "run", lambda self: order.append("gunicorn")
    )
    return order


def test_serve_upgrades_then_closes_connections_before_gunicorn(monkeypatch, gunicorn):
    """``serve`` upgrades, closes the database connections so the worker
    never inherits one across gunicorn's fork, then serves."""
    monkeypatch.setattr(upgrades, "upgrade_all", lambda: gunicorn.append("upgrades"))
    assert cli.serve() == 0
    assert gunicorn == ["upgrades", "close", "gunicorn"]


def test_serve_refuses_a_bad_manifest_plainly(settings, gunicorn, capsys):
    """The E001 problem, as a message and exit 2, not a traceback."""
    settings.SYNC_MODULES = ["sync.fake_module.NOPE"]
    assert cli.serve() == 2
    err = capsys.readouterr().err
    assert "cannot be imported" in err and "remove it from SYNC_MODULES" in err
    assert "Traceback" not in err and "gunicorn" not in gunicorn


def test_serve_refuses_a_database_the_upgrades_cannot_use(
    monkeypatch, gunicorn, capsys
):
    """A database error from the upgrades (here a column a later migration
    adds): a plain message naming the likely causes, and exit 2."""
    from django.db import OperationalError

    def missing():
        """No such column."""
        raise OperationalError("no such column: sync_modules_configrevision.x")

    monkeypatch.setattr(upgrades, "upgrade_all", missing)
    assert cli.serve() == 2
    err = capsys.readouterr().err
    assert "could not use the database" in err and "parishkit-sync migrate" in err
    assert "no such column" not in err
    assert gunicorn == ["close"]


@pytest.fixture
def real_database(gunicorn, tmp_path):
    """Point the default connection at a real database file (not yet
    created) under ``tmp_path``, with no module installed; restore it after."""
    from django.db import connections

    from parishkit.sync.settings.base import sqlite_database

    path = tmp_path / "sync.sqlite3"
    original = connections["default"]
    settings_dict = connections.configure_settings(sqlite_database(path))["default"]
    wrapper = original.__class__(settings_dict, alias="default")
    connections["default"] = wrapper
    yield path
    wrapper.close()
    connections["default"] = original


def test_serve_refuses_an_unmigrated_database_with_no_modules(
    settings, real_database, gunicorn, capsys
):
    """With SYNC_MODULES empty the upgrades touch nothing, yet serve still
    refuses a database migrate never ran on."""
    from parishkit.sync import runtime

    settings.SYNC_MODULES = []
    runtime.initialize_database(real_database)
    assert cli.serve() == 2
    err = capsys.readouterr().err
    assert "Run sudo parishkit-sync migrate" in err and "could not be opened" not in err
    assert "gunicorn" not in gunicorn


def test_serve_refuses_a_missing_database_with_no_modules(
    settings, real_database, gunicorn, capsys
):
    """The file is opened mode=rw, so a missing one is refused, pointing at
    the data volume and the path: never at migrate, which would create a
    fresh database in place of a lost volume's."""
    settings.SYNC_MODULES = []
    assert not real_database.exists()
    assert cli.serve() == 2
    err = capsys.readouterr().err
    assert "could not be opened" in err and "data volume is mounted" in err
    assert "database path" in err and "Run sudo parishkit-sync migrate" not in err
    assert not real_database.exists() and "gunicorn" not in gunicorn


def test_serve_starts_on_a_migrated_database_with_no_modules(
    settings, real_database, gunicorn
):
    """The same real database, once migrated, serves."""
    from django.core.management import call_command

    from parishkit.sync import runtime

    settings.SYNC_MODULES = []
    runtime.initialize_database(real_database)
    call_command("migrate", verbosity=0)
    assert cli.serve() == 0
    assert gunicorn[-1] == "gunicorn"


def test_a_database_error_inside_an_upgrade_function_propagates(
    fake_module, monkeypatch, sent
):
    """An upgrade function whose database use fails is not the module's
    failure either: it propagates, and the module stays on."""
    from django.db import OperationalError

    def locked(document):
        """An upgrade step that hits a locked database."""
        raise OperationalError("database is locked")

    monkeypatch.setitem(fake_module.upgrades, 1, locked)
    stored(1, version_1())
    ModuleState.objects.create(module=NAME, enabled=True)
    with pytest.raises(OperationalError):
        upgrades.upgrade_all()
    state = ModuleState.objects.get(module=NAME)
    assert state.enabled and not state.upgrade_error and sent == []


def test_a_second_retry_finds_the_module_upgraded_and_just_enables_it(
    fake_module, sent
):
    """Two administrators turn the module on at once. The second request
    read the failure before the first one's upgrade committed; its retry
    then reads the newest revision inside its write transaction, finds it
    current, and turns the module on: no second upgrade, no IntegrityError."""
    stored(1, version_1(retries="lots"))
    upgrades.upgrade_all()
    reason = ModuleState.objects.get(module=NAME).upgrade_error
    rewrite_revisions(NAME, document=version_1())
    storage.set_module_enabled(NAME, True, actor="a@example.org")
    # As the second request saw it: the failure still recorded, module off.
    ModuleState.objects.filter(module=NAME).update(upgrade_error=reason, enabled=False)
    storage.set_module_enabled(NAME, True, actor="b@example.org")
    assert storage.is_enabled(NAME)
    assert ModuleState.objects.get(module=NAME).upgrade_error == ""
    assert [r.kind for r in ConfigRevision.objects.filter(module=NAME)] == [
        "upgrade",
        "save",
    ]


def test_a_removed_modules_failure_never_fails_health(fake_module, client):
    """A module that failed during an update and was then removed from
    SYNC_MODULES: health considers installed modules only, and the next
    startup forgets the old failure."""
    ModuleState.objects.create(
        module="removed-module",
        enabled=True,
        upgrade_error="the upgrade could not be completed",
        upgrade_failed_in_update=True,
    )
    assert not upgrades.failed_during_update()
    assert client.get("/health").json()["config_upgrades"] == "ok"
    assert upgrades.upgrade_all() == []
    assert not ModuleState.objects.get(module="removed-module").upgrade_failed_in_update


def test_a_failure_outside_an_update_for_a_module_already_off(fake_module, sent):
    """An administrator left the module off: the alert says it was already
    off (not that the system turned it off), and the audit records that
    nothing was turned off."""
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=False)
    assert upgrades.upgrade_all() == [NAME]
    assert sent[0][2].endswith(
        "The module was already off; it stays off. Turning it on retries the "
        "upgrade first, which may need a version of Sync whose upgrade works."
    )
    failed = AuditRecord.objects.get(action="module.config.upgrade", outcome="failed")
    assert failed.details["turned_off"] is False


def test_a_failure_outside_an_update_records_that_it_turned_the_module_off(
    fake_module, sent
):
    """The system stopped a running module: the audit trail says so."""
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=True)
    upgrades.upgrade_all()
    failed = AuditRecord.objects.get(action="module.config.upgrade", outcome="failed")
    assert failed.details["turned_off"] is True
    assert sent[0][2].startswith("The upgraded settings")
    assert "The module is turned off; it stays off." in sent[0][2]


def test_upgrade_audit_records_name_the_module(fake_module, sent):
    """A failed startup upgrade, a failed retry, and the retry that
    upgrades are each audited under the module (the Audit page's module
    filter), as are turning it on and off."""
    stored(1, version_1(retries="lots"))
    ModuleState.objects.create(module=NAME, enabled=True)
    assert upgrades.upgrade_all() == [NAME]
    with pytest.raises(storage.Refused):
        storage.set_module_enabled(NAME, True, actor="a@example.org")
    rewrite_revisions(NAME, document=version_1())
    storage.set_module_enabled(NAME, True, actor="a@example.org")
    storage.set_module_enabled(NAME, False, actor="a@example.org")
    audited = list(
        AuditRecord.objects.order_by("pk").values_list("action", "outcome", "module")
    )
    assert audited == [
        ("module.config.upgrade", "failed", NAME),
        ("module.config.upgrade", "failed", NAME),
        ("module.config.upgrade", "ok", NAME),
        ("module.enable", "ok", NAME),
        ("module.disable", "ok", NAME),
    ]
