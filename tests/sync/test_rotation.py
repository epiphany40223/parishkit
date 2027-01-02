"""Master key rotation (#2213 slice 3): host commands and re-encryption."""

import base64
import json
import stat
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from parishkit.sync import notify
from parishkit.sync import secrets as store
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.secrets import keyring, reencrypt
from parishkit.sync.secrets.models import Credential

# Transactional, like the real commands: the checkpoint that delete-key
# runs cannot run inside a transaction.
pytestmark = pytest.mark.django_db(transaction=True)

NEW_ID = "sync-20990101T000000Z"
LATER_ID = "sync-21000101T000000Z"


@pytest.fixture
def sent(monkeypatch):
    """Capture notifications as ``subject body`` strings."""
    messages = []
    monkeypatch.setattr(
        notify,
        "send",
        lambda level, subject, body="": messages.append(f"{subject} {body}"),
    )
    return messages


@pytest.fixture
def later(monkeypatch):
    """Make the next new key's ID later than the fixture's key."""
    monkeypatch.setattr(keyring, "new_key_id", lambda now=None: NEW_ID)
    return NEW_ID


def run(command, *args, typed=""):
    """Run a host key command with ``typed`` as its input; return its output."""
    out = StringIO()
    # skip_checks=False runs Django's system checks first, as the
    # parishkit-sync command line does.
    call_command(
        command, *args, stdin=StringIO(typed + "\n"), stdout=out, skip_checks=False
    )
    return out.getvalue()


def files(directory):
    """The keyring's file names."""
    return sorted(path.name for path in directory.iterdir())


def records(action):
    """Audit records for ``action``, oldest first."""
    return list(AuditRecord.objects.filter(action=action).order_by("pk"))


def leaks(text, directory):
    """Whether ``text`` holds any key material from ``directory``."""
    for path in directory.iterdir():
        encoded = path.read_bytes().strip()
        if encoded.decode() in text or base64.b64decode(encoded).hex() in text:
            return True
    return False


# rotate-key


def test_rotate_adds_a_key_once_its_id_is_typed(sync_keyring, later, sent):
    """Confirmed: the key is in place, newest, and new writes use it; the old
    key stays; the facts are printed and audited, the key never."""
    old = store.current_keyring().newest.id
    output = run("rotate_key", typed=NEW_ID)
    assert files(sync_keyring) == sorted([f"{old}.key", f"{NEW_ID}.key"])
    path = sync_keyring / f"{NEW_ID}.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o400
    assert store.current_keyring().newest.id == NEW_ID
    store.put("after.rotation", "value")
    assert Credential.objects.get(name="after.rotation").key_id == NEW_ID
    fingerprint = store.current_keyring().newest.fingerprint
    assert fingerprint in output and "password manager" in output
    assert f"sudo cat {sync_keyring}/.pending-{NEW_ID}.key" in output
    assert "Restart Sync" in output and old in output
    (record,) = records("keyring.rotated")
    assert (record.actor, record.target, record.outcome) == ("host", NEW_ID, "ok")
    assert record.details == {
        "fingerprint": fingerprint,
        "previous": old,
    }
    assert len(sent) == 1 and sent[0].startswith(
        f"Sync master key: rotated to {NEW_ID}"
    )
    everything = output + json.dumps(record.details) + " ".join(sent)
    assert not leaks(everything, sync_keyring)


def test_the_typed_id_records_the_new_key_as_escrowed(sync_keyring, later):
    """#2213 slice 4: typing the key ID is the escrow confirmation, so the
    new key is recorded (actor ``host``, IDs and fingerprints only) and no
    page asks about it; the older key keeps the confirmation it had at
    setup."""
    run("rotate_key", typed=NEW_ID)
    new = next(key for key in store.escrow_keys() if key.key_id == NEW_ID)
    assert store.unescrowed() == []
    (record,) = records("keyring.escrow_confirmed")
    assert (record.actor, record.outcome) == ("host", "ok")
    assert record.details == {
        "keys": [{"key_id": NEW_ID, "fingerprint": new.fingerprint}]
    }
    assert not leaks(json.dumps(record.details), sync_keyring)


def test_a_refused_publish_records_no_escrow(sync_keyring, monkeypatch):
    """The escrow record shares the publish's transaction: a key refused at
    publish time (not the newest) leaves no confirmation behind."""
    monkeypatch.setattr(keyring, "new_key_id", lambda now=None: "sync-20000101T000000Z")
    before = store.unescrowed()
    with pytest.raises(CommandError, match="clock"):
        run("rotate_key", typed="sync-20000101T000000Z")
    assert store.unescrowed() == before
    assert records("keyring.escrow_confirmed") == []


def test_a_publish_that_fails_rolls_the_escrow_back(sync_keyring, later, monkeypatch):
    """A publish that fails outright (the keyring cannot be written) rolls
    back the escrow record with the audit record: nothing was put in place."""

    def broken(directory, key_id):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(keyring, "publish", broken)
    with pytest.raises(CommandError):
        run("rotate_key", typed=NEW_ID)
    assert records("keyring.escrow_confirmed") == []
    assert [r.outcome for r in records("keyring.rotated")] == ["refused"]


@pytest.mark.parametrize("typed", ["", "yes", "sync-20990101T000001Z"])
def test_rotate_without_the_typed_id_changes_nothing(sync_keyring, later, sent, typed):
    """Enter, or anything but the ID, removes the pending key; refusal is
    audited and notified."""
    before = files(sync_keyring)
    with pytest.raises(CommandError, match="Not confirmed"):
        run("rotate_key", typed=typed)
    assert files(sync_keyring) == before
    assert records("keyring.escrow_confirmed") == []
    (record,) = records("keyring.rotated")
    assert record.outcome == "refused" and record.actor == "host"
    assert "Not confirmed" in record.details["error"]
    assert sent[0].startswith("Sync master key command refused: rotated")


def test_an_interrupted_rotation_leaves_no_pending_key(
    sync_keyring, later, monkeypatch
):
    """Ctrl-C at the prompt removes the pending key too."""
    before = files(sync_keyring)

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        "parishkit.sync.secrets.management.commands._host.HostKeyCommand.confirm",
        interrupt,
    )
    with pytest.raises(KeyboardInterrupt):
        run("rotate_key")
    assert files(sync_keyring) == before


def test_a_pending_key_is_never_used(sync_keyring, later):
    """Until it is confirmed, the pending key neither encrypts nor loads."""
    old = store.current_keyring().newest.id
    pending = keyring.create(sync_keyring, pending=True)
    assert f".pending-{pending.id}.key" in files(sync_keyring)
    assert list(store.current_keyring().keys) == [old]
    keyring.publish(sync_keyring, pending.id)
    assert files(sync_keyring) == sorted([f"{old}.key", f"{pending.id}.key"])


def test_rotate_needs_a_first_key(settings, tmp_path, sent):
    """With no key yet, it names create-key; refused and audited."""
    settings.SYNC_KEYRING_DIR = tmp_path / "keys"
    with pytest.raises(CommandError, match="create-key"):
        run("rotate_key")
    assert records("keyring.rotated")[0].outcome == "refused"
    assert not (tmp_path / "keys").exists() or files(tmp_path / "keys") == []


def test_rotate_needs_a_configured_keyring(settings):
    """No keyring directory configured: a plain refusal."""
    settings.SYNC_KEYRING_DIR = None
    with pytest.raises(CommandError, match="No keyring is configured"):
        run("rotate_key")


def test_rotate_in_the_same_second_as_the_newest_key_is_refused(
    sync_keyring, monkeypatch, sent
):
    """A new key may never share the newest key's ID."""
    old = store.current_keyring().newest.id
    monkeypatch.setattr(keyring, "new_key_id", lambda now=None: old)
    with pytest.raises(CommandError, match="already exists"):
        run("rotate_key", typed=old)
    assert files(sync_keyring) == [f"{old}.key"]
    assert records("keyring.rotated")[0].outcome == "refused"


def test_rotate_shows_the_host_path(settings, sync_keyring, later):
    """In a container, the printed command uses the host's keyring path."""
    settings.SYNC_KEYRING_HOST_DIR = "/srv/sync-keys/"
    output = run("rotate_key", typed=NEW_ID)
    assert f"sudo cat /srv/sync-keys/.pending-{NEW_ID}.key" in output


# delete-key


@pytest.fixture
def rotated(sync_keyring, later):
    """A keyring after a rotation; returns the retired key's ID."""
    old = store.current_keyring().newest.id
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    return old


def test_delete_removes_a_retired_unused_key(sync_keyring, rotated, sent):
    """It warns about backups, wants the ID typed, deletes, audits, and
    forgets the key's escrow confirmation."""
    from parishkit.sync.secrets.models import EscrowConfirmation

    assert EscrowConfirmation.objects.filter(key_id=rotated).exists()
    output = run("delete_key", rotated, typed=rotated)
    assert not EscrowConfirmation.objects.filter(key_id=rotated).exists()
    assert "backup" in output and "rollback snapshot" in output
    assert files(sync_keyring) == [f"{NEW_ID}.key"]
    (record,) = records("keyring.key_deleted")
    assert (record.target, record.outcome) == (rotated, "ok")
    assert record.details == {"newest": NEW_ID}
    assert sent[0].startswith(f"Sync master key: deleted retired key {rotated}")


@pytest.mark.parametrize("typed", ["", "yes"])
def test_delete_without_the_typed_id_keeps_the_key(sync_keyring, rotated, typed):
    """Anything but the key ID keeps it; refusal audited."""
    with pytest.raises(CommandError, match="was kept"):
        run("delete_key", rotated, typed=typed)
    assert f"{rotated}.key" in files(sync_keyring)
    assert records("keyring.key_deleted")[0].outcome == "refused"


def test_delete_refuses_the_newest_key(sync_keyring, rotated):
    """The newest key encrypts new writes, so it stays."""
    with pytest.raises(CommandError, match="newest key"):
        run("delete_key", NEW_ID, typed=NEW_ID)
    assert f"{NEW_ID}.key" in files(sync_keyring)
    assert records("keyring.key_deleted")[0].outcome == "refused"


def test_delete_refuses_a_key_records_still_use(sync_keyring, later):
    """Until re-encryption moves them, the old key's records need it."""
    store.put("old.secret", "value")
    old = store.current_keyring().newest.id
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    with pytest.raises(CommandError, match="1 stored credential"):
        run("delete_key", old, typed=old)
    assert f"{old}.key" in files(sync_keyring)


def test_delete_refuses_an_unknown_key(rotated):
    """A key ID that is not in the keyring."""
    with pytest.raises(CommandError, match="no key sync-20000101T000000Z"):
        run("delete_key", "sync-20000101T000000Z", typed="sync-20000101T000000Z")


def test_delete_refuses_a_pending_key(sync_keyring, later):
    """A pending key is not in the keyring, so delete-key cannot reach it."""
    keyring.create(sync_keyring, pending=True)
    with pytest.raises(CommandError, match=f"no key {NEW_ID}"):
        run("delete_key", NEW_ID, typed=NEW_ID)


# Re-encryption


def put_on_old_key(names):
    """Store ``names`` with the current key, as records from before a rotation."""
    for name in names:
        store.put(name, f"value of {name}")


def test_reencryption_moves_every_record_to_the_newest_key(sync_keyring, later):
    """Each record ends on the newest key, reads the same, and both the start
    and the finish are audited with counts, never a value."""
    put_on_old_key(["a.one", "b.two", "c.three"])
    old = store.current_keyring().newest.id
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    assert reencrypt.key_counts() == {old: 3}
    tally = reencrypt.run()
    assert tally == {"moved": 3, "unreadable": 0, "left": 0}
    assert reencrypt.key_counts() == {NEW_ID: 3}
    for name in ["a.one", "b.two", "c.three"]:
        assert store.get(name) == f"value of {name}"
    (started,) = records("keyring.reencryption_started")
    assert started.target == NEW_ID and started.details == {"records_by_key": {old: 3}}
    (finished,) = records("keyring.reencryption_finished")
    assert finished.outcome == "ok" and finished.details == tally
    assert "value of" not in json.dumps([started.details, finished.details])
    # Then the old key can go.
    run("delete_key", old, typed=old)


def test_reencryption_with_nothing_to_do_is_silent(sync_keyring):
    """Every record on the newest key: no audit records."""
    put_on_old_key(["a.one"])
    assert reencrypt.run() is None
    assert not records("keyring.reencryption_started")


def test_reencryption_without_a_key_does_nothing(settings):
    """No keyring yet: nothing to do."""
    settings.SYNC_KEYRING_DIR = None
    assert reencrypt.run() is None


def test_an_unusable_keyring_skips_reencryption(sync_keyring, caplog):
    """A keyring problem is logged and nothing is changed."""
    put_on_old_key(["a.one"])
    sync_keyring.chmod(0o777)
    try:
        assert reencrypt.run() is None
    finally:
        sync_keyring.chmod(0o700)
    assert "Re-encryption skipped" in caplog.text


def test_an_unreadable_record_is_left_and_counted(sync_keyring, later):
    """A record that cannot be read stays as it is, and the finish says so."""
    put_on_old_key(["a.one", "b.two"])
    row = Credential.objects.get(name="b.two")
    # Flip a bit, so the ciphertext always changes (a fixed byte is a
    # no-op when the last byte already has that value).
    spoiled = bytearray(row.ciphertext)
    spoiled[-1] ^= 0x01
    row.ciphertext = bytes(spoiled)
    row.save()
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    tally = reencrypt.run()
    assert tally == {"moved": 1, "unreadable": 1, "left": 1}
    assert records("keyring.reencryption_finished")[0].outcome == "incomplete"
    assert store.get("a.one") == "value of a.one"


def test_a_run_an_error_stops_still_audits_its_finish(sync_keyring, later, monkeypatch):
    """An unexpected error part-way (the database went away, say) is raised
    again, but the finish is audited first, as failed, with counts only:
    the Credentials page must not show a run going on for ever."""
    put_on_old_key(["a.one", "b.two", "c.three"])
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    one = reencrypt._reencrypt_one
    calls = []

    def second_breaks(pk):
        """Move the first record, then fail."""
        calls.append(pk)
        if len(calls) == 2:
            raise RuntimeError("database gone")
        return one(pk)

    monkeypatch.setattr(reencrypt, "_reencrypt_one", second_breaks)
    with pytest.raises(RuntimeError, match="database gone"):
        reencrypt.run()
    (finished,) = records("keyring.reencryption_finished")
    assert (finished.outcome, finished.target) == ("failed", NEW_ID)
    assert finished.details == {"moved": 1, "unreadable": 0, "left": 2}
    assert not reencrypt.progress().running


def test_a_value_saved_during_reencryption_is_kept(sync_keyring, later, monkeypatch):
    """A record replaced between the read and the write is not overwritten
    with the value read before."""
    put_on_old_key(["a.one"])
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    ring = store.current_keyring()
    decrypt = ring.decrypt

    def decrypt_then_replace(name, sealed):
        """Read the old value, then let an administrator save a new one."""
        value = decrypt(name, sealed)
        store.put(name, "saved meanwhile")
        return value

    monkeypatch.setattr(ring, "decrypt", decrypt_then_replace)
    monkeypatch.setattr(reencrypt, "current_keyring", lambda: ring)
    reencrypt.run()
    assert store.get("a.one") == "saved meanwhile"


@pytest.fixture
def leased(monkeypatch):
    """The background tests' lease is always free and never touches the
    database (the thread's connection would share the tests' in-memory
    database with the next test). ``test_logs_retention`` tests the lease."""
    monkeypatch.setattr(reencrypt.lease, "acquire", lambda *args, **kwargs: True)
    monkeypatch.setattr(reencrypt.lease, "release", lambda *args, **kwargs: None)


def test_reencryption_starts_in_the_background(monkeypatch, leased):
    """``start`` runs ``run`` on a daemon thread and logs a failure."""
    calls = []
    monkeypatch.setattr(reencrypt, "run", lambda: calls.append("ran"))
    monkeypatch.setattr(reencrypt.connections, "close_all", lambda: None)
    thread = reencrypt.start()
    thread.join(5)
    assert calls == ["ran"] and thread.daemon


def test_a_failing_background_run_is_logged(monkeypatch, caplog, leased):
    """An unexpected error is logged, not raised, and says it retries later."""

    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(reencrypt, "run", broken)
    monkeypatch.setattr(reencrypt.connections, "close_all", lambda: None)
    reencrypt.start().join(5)
    assert "next start" in caplog.text


def test_the_worker_starts_reencryption(monkeypatch):
    """gunicorn's worker start runs the scheduler, the re-encryption and
    log retention."""
    from parishkit.sync import gunicorn_conf, scheduler
    from parishkit.sync.logbook import retention

    calls = []
    monkeypatch.setattr(scheduler, "start", lambda worker: calls.append("scheduler"))
    monkeypatch.setattr(reencrypt, "start", lambda: calls.append("reencrypt"))
    monkeypatch.setattr(retention, "start", lambda: calls.append("retention"))
    gunicorn_conf.post_worker_init(None)
    assert calls == ["scheduler", "reencrypt", "retention"]


def test_the_cli_spells_the_commands_with_hyphens():
    """``parishkit-sync rotate-key``, ``delete-key``, ``host-event``,
    ``schema-fingerprint`` and ``check-database`` reach the commands."""
    from parishkit.sync import cli

    assert cli.HYPHENATED == {
        "rotate-key": "rotate_key",
        "delete-key": "delete_key",
        "host-event": "host_event",
        "schema-fingerprint": "schema_fingerprint",
        "check-database": "check_database",
    }


def test_a_read_only_keyring_says_to_run_on_the_host(sync_keyring, later, sent):
    """In the container the keyring is read-only: a plain refusal, audited."""
    sync_keyring.chmod(0o500)
    try:
        with pytest.raises(CommandError, match="one-off Sync container"):
            run("rotate_key", typed=NEW_ID)
    finally:
        sync_keyring.chmod(0o700)
    assert records("keyring.rotated")[0].outcome == "refused"
    assert NEW_ID not in " ".join(files(sync_keyring))


def test_an_unusable_keyring_is_a_refusal(sync_keyring, rotated):
    """A keyring others can write is named, not a traceback."""
    sync_keyring.chmod(0o777)
    try:
        with pytest.raises(CommandError, match="group or others"):
            run("delete_key", rotated, typed=rotated)
    finally:
        sync_keyring.chmod(0o700)
    assert records("keyring.key_deleted")[0].outcome == "refused"


# Review round 1: ordering, locking, durability, malformed records.


def test_a_clock_behind_the_newest_key_is_refused(sync_keyring, monkeypatch, sent):
    """A new key that would not be the newest is never published."""
    old = store.current_keyring().newest.id
    monkeypatch.setattr(keyring, "new_key_id", lambda now=None: "sync-20000101T000000Z")
    with pytest.raises(CommandError, match="clock"):
        run("rotate_key", typed="sync-20000101T000000Z")
    assert files(sync_keyring) == [f"{old}.key"]
    assert records("keyring.rotated")[0].outcome == "refused"


def test_a_rotation_finished_meanwhile_wins(sync_keyring, later, monkeypatch):
    """Another rotation published a newer key while this one waited: this
    one is refused under the lock and leaves nothing behind."""
    from parishkit.sync.secrets.management.commands import _host

    confirm = _host.HostKeyCommand.confirm

    def someone_else_rotates(self, prompt, expected, stdin):
        """Publish a still newer key while the prompt waits."""
        monkeypatch.setattr(keyring, "new_key_id", lambda now=None: LATER_ID)
        keyring.create(sync_keyring)
        return confirm(self, prompt, expected, stdin)

    monkeypatch.setattr(_host.HostKeyCommand, "confirm", someone_else_rotates)
    with pytest.raises(CommandError, match="someone else"):
        run("rotate_key", typed=NEW_ID)
    assert NEW_ID not in " ".join(files(sync_keyring))
    assert store.current_keyring().newest.id == LATER_ID
    assert [r.outcome for r in records("keyring.rotated")] == ["refused"]


def test_an_unwritable_database_leaves_the_keyring_alone(
    sync_keyring, later, monkeypatch, sent
):
    """The audit record is written before the key is published: if it
    cannot be, nothing changes and the operator is told."""
    from django.db import OperationalError

    from parishkit.sync import audit

    before = files(sync_keyring)

    def unwritable(*args, **kwargs):
        raise OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(audit, "record", unwritable)
    with pytest.raises(CommandError, match="nothing changed"):
        run("rotate_key", typed=NEW_ID)
    assert files(sync_keyring) == before
    assert sent[0].startswith("Sync master key command failed: rotated")


def test_a_failed_publish_flush_takes_the_key_back(sync_keyring, later, monkeypatch):
    """If the new name cannot be flushed to disk, the key is not left live."""
    old = store.current_keyring().newest.id
    pending = keyring.create(sync_keyring, pending=True)

    def broken(fd):
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch, pytest.raises(OSError):
        patch.setattr(keyring.os, "fsync", broken)
        keyring.publish(sync_keyring, pending.id)
    assert f"{pending.id}.key" not in files(sync_keyring)
    assert store.current_keyring().newest.id == old


def test_delete_rechecks_under_the_lock(sync_keyring, rotated, monkeypatch):
    """A record written on the old key while the prompt waited stops the
    delete."""
    from parishkit.sync.secrets.management.commands import _host

    confirm = _host.HostKeyCommand.confirm

    def written_meanwhile(self, prompt, expected, stdin):
        """A record lands on the old key while the prompt waits."""
        Credential.objects.create(
            name="late.write", key_id=rotated, nonce=b"\0" * 12, ciphertext=b"x"
        )
        return confirm(self, prompt, expected, stdin)

    monkeypatch.setattr(_host.HostKeyCommand, "confirm", written_meanwhile)
    with pytest.raises(CommandError, match="1 stored credential"):
        run("delete_key", rotated, typed=rotated)
    assert f"{rotated}.key" in files(sync_keyring)
    assert [r.outcome for r in records("keyring.key_deleted")] == ["refused"]


@pytest.mark.django_db(transaction=True)
def test_writes_choose_their_key_inside_the_transaction(monkeypatch):
    """``put`` and re-encryption read the keyring with the write lock held,
    so delete-key can never remove the key they chose."""
    from django.db import connection

    seen = []
    real = store.current_keyring

    def watched():
        seen.append(connection.in_atomic_block)
        return real()

    monkeypatch.setattr(store, "current_keyring", watched)
    monkeypatch.setattr(reencrypt, "current_keyring", watched)
    store.put("a.one", "value")
    reencrypt._reencrypt_one(Credential.objects.get().pk)
    assert seen and all(seen)


def test_a_record_of_the_wrong_type_is_counted_not_fatal(sync_keyring, later):
    """SQLite lets an altered record hold text where bytes belong: that
    record is counted as unreadable, and the rest still move."""
    from django.db import connection

    put_on_old_key(["a.one", "b.two", "c.three"])
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE sync_secrets_credential SET nonce = 'text' WHERE name = 'b.two'"
        )
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    assert reencrypt.run() == {"moved": 2, "unreadable": 1, "left": 1}
    assert store.get("c.three") == "value of c.three"


def test_the_printed_command_quotes_the_path(settings, sync_keyring, later):
    """A keyring path with a space still gives a command that works."""
    settings.SYNC_KEYRING_HOST_DIR = "/srv/sync keys"
    output = run("rotate_key", typed=NEW_ID)
    assert f"sudo cat '/srv/sync keys/.pending-{NEW_ID}.key'" in output


# Review round 2: durability barrier, commit failure, read-only refusals,
# malformed key IDs.


def test_delete_flushes_the_database_before_removing_the_key(
    sync_keyring, rotated, monkeypatch
):
    """Re-encrypted records must be on disk before their old key goes."""
    from parishkit.sync.secrets.management.commands import _host, delete_key

    seen = []

    def flush():
        seen.append(f"{rotated}.key" in files(sync_keyring))
        _host.flush_database()

    monkeypatch.setattr(delete_key, "flush_database", flush)
    run("delete_key", rotated, typed=rotated)
    assert seen == [True]
    assert f"{rotated}.key" not in files(sync_keyring)


def test_a_busy_database_stops_the_delete(sync_keyring, rotated, monkeypatch):
    """A checkpoint that could not finish is a refusal: the key stays."""
    from types import SimpleNamespace

    from parishkit.sync.secrets.management.commands import _host, delete_key

    class Busy:
        """A cursor whose checkpoint reports another reader."""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql):
            assert sql == "PRAGMA wal_checkpoint(FULL)"

        def fetchone(self):
            return (1, 5, 3)

    def busy_flush():
        """The real flush, seeing a busy checkpoint."""
        with monkeypatch.context() as patch:
            patch.setattr(_host, "connection", SimpleNamespace(cursor=Busy))
            _host.flush_database()

    monkeypatch.setattr(delete_key, "flush_database", busy_flush)
    with pytest.raises(CommandError, match="busy"):
        run("delete_key", rotated, typed=rotated)
    assert f"{rotated}.key" in files(sync_keyring)
    assert records("keyring.key_deleted")[0].outcome == "refused"


def test_a_failed_commit_after_the_change_says_it_changed(
    sync_keyring, rotated, monkeypatch, sent
):
    """If the commit fails once the key is gone, the operator is told the
    truth: the keyring changed, unaudited."""
    import contextlib
    from types import SimpleNamespace

    from django.db import OperationalError, transaction

    from parishkit.sync.secrets.management.commands import _host

    @contextlib.contextmanager
    def failing_commit():
        with transaction.atomic():
            yield
        raise OperationalError("disk I/O error")

    monkeypatch.setattr(_host, "transaction", SimpleNamespace(atomic=failing_commit))
    with pytest.raises(CommandError, match="WAS changed"):
        run("delete_key", rotated, typed=rotated)
    assert f"{rotated}.key" not in files(sync_keyring)
    assert sent[0].startswith("Sync master key changed, with a problem: key_deleted")


def test_a_refusal_on_a_read_only_database_still_says_why(
    sync_keyring, later, monkeypatch, sent
):
    """The refusal's own audit record failing must not hide the reason."""
    from django.db import OperationalError

    from parishkit.sync import audit

    def unwritable(*args, **kwargs):
        raise OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(audit, "record", unwritable)
    with pytest.raises(CommandError, match="Not confirmed.*could not be audited"):
        run("rotate_key", typed="")
    assert "could not be audited" in sent[0]


def test_a_binary_key_id_does_not_stop_reencryption(sync_keyring, later):
    """A record whose key ID is bytes is counted as malformed; the audit
    still saves and the other records move."""
    from django.db import connection

    put_on_old_key(["a.one", "b.two"])
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE sync_secrets_credential SET key_id = X'00ff' WHERE name = 'b.two'"
        )
    keyring.publish(sync_keyring, keyring.create(sync_keyring, pending=True).id)
    assert reencrypt.run() == {"moved": 1, "unreadable": 1, "left": 1}
    assert reencrypt.key_counts() == {reencrypt.MALFORMED: 1, NEW_ID: 1}
    (started,) = records("keyring.reencryption_started")
    assert reencrypt.MALFORMED in started.details["records_by_key"]


# Review round 3: failures after the keyring changed.


def test_a_failed_flush_after_a_delete_is_a_change(
    sync_keyring, rotated, monkeypatch, sent
):
    """The key is gone even if the keyring cannot be flushed: audited as
    done, and reported as a change with a problem, never a refusal."""

    def broken(fd):
        raise OSError(5, "Input/output error")

    with (
        monkeypatch.context() as patch,
        pytest.raises(CommandError, match="was deleted.*could not be flushed"),
    ):
        patch.setattr(keyring.os, "fsync", broken)
        run("delete_key", rotated, typed=rotated)
    assert f"{rotated}.key" not in files(sync_keyring)
    assert [r.outcome for r in records("keyring.key_deleted")] == ["ok"]
    assert sent[0].startswith("Sync master key changed, with a problem: key_deleted")


def test_a_failed_cleanup_never_hides_a_published_key(
    sync_keyring, later, monkeypatch, sent
):
    """Commit fails after publishing and the pending cleanup fails too: the
    operator still hears that the keyring changed."""
    import contextlib
    from types import SimpleNamespace

    from django.db import OperationalError, transaction

    from parishkit.sync.secrets.management.commands import _host

    @contextlib.contextmanager
    def failing_commit():
        with transaction.atomic():
            yield
        raise OperationalError("disk I/O error")

    def broken_discard(directory, key_id):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(_host, "transaction", SimpleNamespace(atomic=failing_commit))
    monkeypatch.setattr(keyring, "discard", broken_discard)
    err = StringIO()
    with pytest.raises(CommandError, match="WAS changed"):
        call_command(
            "rotate_key", stdin=StringIO(NEW_ID + "\n"), stdout=StringIO(), stderr=err
        )
    assert "could not be removed" in err.getvalue()
    assert f"{NEW_ID}.key" in files(sync_keyring)
    assert sent[0].startswith("Sync master key changed, with a problem: rotated")
