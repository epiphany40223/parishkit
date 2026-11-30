"""The encrypted credential store (#2213): sealing, keyring, store, migration.

Each security rule from the credentials spec is pinned here: a fresh nonce
per encryption, associated data that binds a ciphertext to its key and
credential, refusal of any tampering, key files refused when the group or
others can reach them, and no key or value in any ``repr``, error, log or
audit record, in any encoding. Every key here is random and made in the
test: never a real one.
"""

import base64
import errno
import logging
import os
import stat
from datetime import UTC, datetime, timedelta

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from parishkit.sync import cli, logbook, runtime
from parishkit.sync import secrets as store
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.secrets import crypto, keyring
from parishkit.sync.secrets.crypto import CredentialUnavailable, Key, Keyring

from .leaks import index_terms, leaked, stored_texts

NAME = "identity_provider.client_secret"
VALUE = "an-oauth-client-secret-value-0123456789"


def make_key(minute=0) -> Key:
    """A random key whose ID is a fixed time plus ``minute`` minutes."""
    when = datetime(2026, 11, 30, 7, 0, tzinfo=UTC) + timedelta(minutes=minute)
    return Key(keyring.new_key_id(when), os.urandom(32))


# --- sealing --------------------------------------------------------------


def test_a_sealed_value_decrypts_for_its_own_name():
    """The newest key seals, and the same name opens it again."""
    ring = Keyring([make_key(0), make_key(1)])
    sealed = ring.encrypt(NAME, VALUE.encode())
    assert sealed.key_id == ring.newest.id == make_key(1).id
    assert ring.decrypt(NAME, sealed) == VALUE.encode()


def test_every_encryption_uses_a_fresh_nonce():
    """No nonce repeats, so equal values never give equal ciphertexts."""
    ring = Keyring([make_key()])
    sealed = [ring.encrypt(NAME, b"same value") for _ in range(2000)]
    assert len({item.nonce for item in sealed}) == len(sealed)
    assert len({item.ciphertext for item in sealed}) == len(sealed)
    assert all(len(item.nonce) == crypto.NONCE_BYTES for item in sealed)


def test_a_ciphertext_copied_to_another_credential_is_refused():
    """The associated data binds the credential's name."""
    ring = Keyring([make_key()])
    sealed = ring.encrypt(NAME, VALUE.encode())
    with pytest.raises(CredentialUnavailable):
        ring.decrypt("parishsoft.api_key", sealed)


def test_a_relabelled_key_id_is_refused():
    """The associated data binds the key ID, so relabelling cannot work.

    Even with the right key's material behind both IDs, a record that
    claims another key ID fails.
    """
    old, new = make_key(0), make_key(1)
    sealed = Keyring([old, new]).encrypt(NAME, VALUE.encode())
    same_material = Key(old.id, new.material)
    moved = crypto.Sealed(old.id, sealed.nonce, sealed.ciphertext)
    with pytest.raises(CredentialUnavailable):
        Keyring([same_material]).decrypt(NAME, moved)


def test_every_altered_byte_is_refused():
    """Flipping any bit of the nonce or ciphertext (tag included) fails."""
    ring = Keyring([make_key()])
    sealed = ring.encrypt(NAME, b"short")
    for field in ("nonce", "ciphertext"):
        original = getattr(sealed, field)
        for index in range(len(original)):
            altered = bytearray(original)
            altered[index] ^= 0x01
            changed = crypto.Sealed(
                sealed.key_id,
                bytes(altered) if field == "nonce" else sealed.nonce,
                bytes(altered) if field == "ciphertext" else sealed.ciphertext,
            )
            with pytest.raises(CredentialUnavailable):
                ring.decrypt(NAME, changed)
    truncated = crypto.Sealed(sealed.key_id, sealed.nonce, sealed.ciphertext[:-1])
    with pytest.raises(CredentialUnavailable):
        ring.decrypt(NAME, truncated)


def test_a_missing_key_fails_like_tampering():
    """A record sealed with a key that is gone gives the same generic error."""
    sealed = Keyring([make_key(0)]).encrypt(NAME, VALUE.encode())
    with pytest.raises(CredentialUnavailable) as raised:
        Keyring([make_key(1)]).decrypt(NAME, sealed)
    assert str(raised.value) == "A stored credential could not be decrypted."
    assert NAME not in str(raised.value)


def test_keys_and_values_never_appear_in_reprs_or_errors():
    """repr and str show key IDs only, in every encoding of the secrets."""
    key = make_key()
    ring = Keyring([key])
    sealed = ring.encrypt(NAME, VALUE.encode())
    texts = [repr(key), str(key), repr(ring), repr(sealed), str(sealed)]
    assert leaked(key.material, *texts) == []
    assert leaked(VALUE.encode(), *texts) == []
    assert leaked(sealed.ciphertext, *texts) == []
    assert key.id in repr(ring)


@pytest.mark.parametrize(
    ("key_id", "material"),
    [
        ("k1", os.urandom(32)),
        ("sync-20261130T0700Z", os.urandom(32)),
        ("sync-20261130T070000Z", os.urandom(16)),
        ("sync-20261130T070000Z", "x" * 32),
    ],
)
def test_malformed_keys_are_refused(key_id, material):
    """Only sync-<UTC time> IDs and exactly 256-bit keys are keys."""
    with pytest.raises(ValueError):
        Key(key_id, material)


def test_a_keyring_refuses_duplicates():
    """Two keys with one ID, or one key under two IDs, is not a keyring."""
    key = make_key()
    with pytest.raises(ValueError):
        Keyring([key, Key(key.id, os.urandom(32))])
    with pytest.raises(ValueError):
        Keyring([key, Key(make_key(1).id, key.material)])
    with pytest.raises(ValueError):
        Keyring([])


@pytest.mark.parametrize("name", ["", "Has Caps", "a" * 101, "slash/name", "é"])
def test_only_slugs_name_credentials(name):
    """Internal names are lowercase slugs, so the AAD stays unambiguous."""
    with pytest.raises(ValueError):
        Keyring([make_key()]).encrypt(name, b"value")


# --- the keyring directory --------------------------------------------------


def test_a_missing_or_empty_keyring_holds_no_key(tmp_path):
    """No directory, an empty one, or one with only other files: no key."""
    assert keyring.load(None) is None
    assert keyring.load(tmp_path / "absent") is None
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    (directory / "README").write_text("not a key")
    (directory / "notes.key").write_text("not a key ID")
    assert keyring.load(directory) is None


def test_create_writes_a_private_key_file_once(tmp_path):
    """The new key file is mode 0400, holds one base64 line, and never
    replaces another."""
    directory = tmp_path / "keys"
    when = datetime(2026, 11, 30, 7, 15, tzinfo=UTC)
    key = keyring.create(directory, now=when)
    path = directory / "sync-20261130T071500Z.key"
    assert key.id == "sync-20261130T071500Z"
    assert stat.S_IMODE(path.stat().st_mode) == 0o400
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert base64.b64decode(path.read_bytes().strip(), validate=True) == key.material
    with pytest.raises(keyring.KeyringError, match="already exists"):
        keyring.create(directory, now=when)
    assert base64.b64decode(path.read_bytes().strip()) == key.material
    assert [p.name for p in directory.iterdir()] == [path.name]


def test_the_newest_key_id_encrypts_and_every_key_decrypts(tmp_path):
    """Order comes from the key IDs, never from file times."""
    directory = tmp_path / "keys"
    newer = keyring.create(directory, now=datetime(2026, 12, 1, tzinfo=UTC))
    older = keyring.create(directory, now=datetime(2026, 11, 1, tzinfo=UTC))
    ring = keyring.load(directory)
    assert ring.newest.id == newer.id and set(ring.keys) == {newer.id, older.id}


@pytest.mark.parametrize("mode", [0o400, 0o600])
def test_private_key_files_load(tmp_path, mode):
    """Modes 0400 and 0600 are private to the account that runs Sync."""
    directory = tmp_path / "keys"
    key = keyring.create(directory)
    (directory / f"{key.id}.key").chmod(mode)
    assert keyring.load(directory).newest == key


@pytest.mark.parametrize("mode", [0o440, 0o404, 0o640, 0o604, 0o644, 0o410])
def test_key_files_others_can_reach_are_refused(tmp_path, mode):
    """A key the group or others can access is refused, naming the file and
    the mode it must have."""
    directory = tmp_path / "keys"
    key = keyring.create(directory)
    path = directory / f"{key.id}.key"
    path.chmod(mode)
    with pytest.raises(keyring.KeyringError) as raised:
        keyring.load(directory)
    message = str(raised.value)
    assert str(path) in message and "0400" in message and f"{mode:04o}" in message
    assert leaked(key.material, message) == []


@pytest.mark.parametrize("mode", [0o770, 0o702, 0o777])
def test_a_keyring_others_can_write_is_refused(tmp_path, mode):
    """Anyone who could add a key file could choose the key."""
    directory = tmp_path / "keys"
    keyring.create(directory)
    directory.chmod(mode)
    with pytest.raises(keyring.KeyringError) as raised:
        keyring.load(directory)
    assert str(directory) in str(raised.value) and "0700" in str(raised.value)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        base64.b64encode(os.urandom(16)),
        b"not base64 at all, a secret-looking line\n",
        base64.b64encode(os.urandom(32)) + b"\n" + b"A" * 300,
    ],
)
def test_a_damaged_key_file_is_refused_without_echoing_it(tmp_path, content):
    """A key file that is not one base64 line of 32 bytes is refused, and
    the error never repeats what the file holds."""
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    path = directory / "sync-20261130T070000Z.key"
    path.write_bytes(content)
    path.chmod(0o400)
    with pytest.raises(keyring.KeyringError) as raised:
        keyring.load(directory)
    message = str(raised.value)
    assert str(path) in message and "base64" in message
    for line in content.splitlines():
        if line:
            assert line.decode("latin-1") not in message


def test_a_key_file_must_be_a_regular_file(tmp_path):
    """A directory named like a key is refused, not skipped."""
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    (directory / "sync-20261130T070000Z.key").mkdir(mode=0o700)
    with pytest.raises(keyring.KeyringError, match="not a regular file"):
        keyring.load(directory)


def test_a_symbolic_link_is_never_read_as_a_key(tmp_path):
    """A key file must be a file in the keyring, not a link to one elsewhere
    (whose directory someone else might be able to write)."""
    elsewhere = tmp_path / "elsewhere"
    target = keyring.create(elsewhere)
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    link = directory / f"{target.id}.key"
    link.symlink_to(elsewhere / f"{target.id}.key")
    with pytest.raises(keyring.KeyringError, match="symbolic link") as raised:
        keyring.load(directory)
    assert str(link) in str(raised.value)


def test_a_key_sync_cannot_open_is_named(tmp_path, monkeypatch):
    """A key file owned by another account (EACCES) is a named problem, not
    a crash: the path and the reason, never the contents."""
    directory = tmp_path / "keys"
    key = keyring.create(directory)
    real_open = os.open

    def refuse(path, flags, *args, **kwargs):
        if str(path).endswith(".key"):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(keyring.os, "open", refuse)
    with pytest.raises(keyring.KeyringError) as raised:
        keyring.load(directory)
    message = str(raised.value)
    assert f"{key.id}.key" in message and "Permission denied" in message


def test_a_keyring_sync_cannot_list_is_named(tmp_path, monkeypatch):
    """A directory Sync's account cannot list is a named problem too."""
    directory = tmp_path / "keys"
    keyring.create(directory)

    def refuse(*args):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(keyring.os, "listdir", refuse)
    with pytest.raises(keyring.KeyringError, match="Permission denied") as raised:
        keyring.load(directory)
    assert str(directory) in str(raised.value)


def test_a_keyring_that_is_a_file_is_refused(tmp_path):
    """The configured keyring must be a directory."""
    path = tmp_path / "keys"
    path.write_text("not a directory")
    with pytest.raises(keyring.KeyringError, match="not a directory"):
        keyring.load(path)


def test_a_keyring_another_account_owns_is_refused(tmp_path, monkeypatch):
    """Its owner could swap the keys whatever the modes say."""
    directory = tmp_path / "keys"
    keyring.create(directory)
    monkeypatch.setattr(keyring.os, "geteuid", lambda: os.getuid() + 4242)
    with pytest.raises(keyring.KeyringError, match="belongs to another account"):
        keyring.load(directory)


def test_create_as_root_gives_the_key_to_the_keyring_owner(tmp_path, monkeypatch):
    """sudo create-key on Sync's keyring leaves a key Sync can read."""
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    owner = directory.stat()
    calls = []
    monkeypatch.setattr(keyring.os, "geteuid", lambda: 0)
    monkeypatch.setattr(keyring.os, "fchown", lambda *args: calls.append(args[1:]))
    keyring.create(directory)
    assert calls == [(owner.st_uid, owner.st_gid)]


def test_create_refuses_a_keyring_that_is_a_link(tmp_path):
    """create-key never follows a link in place of the keyring."""
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "keys"
    link.symlink_to(real)
    with pytest.raises(keyring.KeyringError):
        keyring.create(link)
    assert list(real.iterdir()) == []


# --- the store --------------------------------------------------------------


@pytest.mark.django_db
def test_without_a_key_nothing_is_stored(settings):
    """No key: put refuses, naming the host command, and stores nothing."""
    settings.SYNC_KEYRING_DIR = None
    with pytest.raises(store.NoMasterKey, match="parishkit-sync create-key"):
        store.put(NAME, VALUE)
    assert not store.is_set(NAME)
    assert "parishkit-sync create-key" in store.store_problem()


@pytest.mark.django_db
def test_an_unusable_keyring_is_named_before_saving(sync_keyring):
    """store_problem says which file is wrong, so a form can show it."""
    (path,) = sync_keyring.iterdir()
    path.chmod(0o644)
    assert str(path) in store.store_problem()


@pytest.mark.django_db
def test_tampered_or_moved_rows_are_refused():
    """A changed byte, a ciphertext moved between credentials, or a missing
    key all raise the same generic error."""
    from parishkit.sync.secrets.models import Credential

    store.put(NAME, VALUE)
    store.put("other.secret", "other-value")
    row = Credential.objects.get(name=NAME)
    other = Credential.objects.get(name="other.secret")
    Credential.objects.filter(pk=other.pk).update(
        key_id=row.key_id, nonce=row.nonce, ciphertext=row.ciphertext
    )
    with pytest.raises(CredentialUnavailable):
        store.get("other.secret")
    altered = bytearray(row.ciphertext)
    altered[0] ^= 0x80
    Credential.objects.filter(pk=row.pk).update(ciphertext=bytes(altered))
    with pytest.raises(CredentialUnavailable):
        store.get(NAME)


@pytest.mark.django_db
def test_a_lost_keyring_makes_values_unavailable(settings):
    """Without its key a stored value cannot be read: the database alone is
    not enough."""
    store.put(NAME, VALUE)
    settings.SYNC_KEYRING_DIR = None
    with pytest.raises(CredentialUnavailable):
        store.get(NAME)
    assert store.is_set(NAME)


@pytest.mark.django_db
def test_a_credential_cannot_be_renamed():
    """The name is in the associated data, so the model refuses to change it."""
    from parishkit.sync.secrets.models import Credential

    store.put(NAME, VALUE)
    row = Credential.objects.get()
    row.name = "renamed.secret"
    with pytest.raises(ValueError):
        row.save()
    assert store.get(NAME) == VALUE


@pytest.mark.django_db
def test_an_older_key_still_decrypts_after_a_newer_one_arrives(sync_keyring):
    """A new key encrypts new writes; values sealed earlier stay readable."""
    from parishkit.sync.secrets.models import Credential

    store.put(NAME, VALUE)
    first = Credential.objects.get().key_id
    newer = keyring.create(sync_keyring, now=datetime(2099, 1, 1, tzinfo=UTC))
    assert store.get(NAME) == VALUE
    store.put("later.secret", "later-value")
    assert Credential.objects.get(name="later.secret").key_id == newer.id != first
    assert store.get("later.secret") == "later-value"


@pytest.mark.django_db
def test_values_never_reach_logs_audit_or_reprs(caplog, sync_keyring):
    """Saving the provider's secret (the store's one caller today) writes no
    form of it to the log, the audit trail, the row's repr or the stored
    bytes, and no form of the master key to the log or audit trail. The log
    and audit tables and their full-text indexes hold neither."""
    from parishkit.sync.accounts.changes import set_provider
    from parishkit.sync.secrets.models import Credential

    secret = "provider-client-secret-0123456789"
    data = {"kind": "google", "client_id": "client-id", "client_secret": secret}
    with caplog.at_level(logging.DEBUG):
        assert set_provider(data, actor="admin@example.org") == {}
    row = Credential.objects.get()
    assert row.set_by == "admin@example.org"
    details = [str(record.details) for record in AuditRecord.objects.all()]
    assert details, "the save is audited"
    (path,) = sync_keyring.iterdir()
    material = base64.b64decode(path.read_bytes().strip())
    assert logbook.flush()
    assert index_terms("sync_audit_auditrecord"), "the audit index is read"
    tables = [
        *stored_texts("sync_audit_auditrecord"),
        *stored_texts("sync_logs_logrecord"),
    ]
    texts = [caplog.text, *details, repr(row), str(row), bytes(row.ciphertext)]
    assert leaked(secret.encode(), *texts, *tables) == []
    assert leaked(material, caplog.text, *details, *tables) == []


@pytest.mark.django_db
def test_an_unusable_keyring_reads_as_unavailable(sync_keyring):
    """get never leaks a keyring's details: those are for store_problem."""
    store.put(NAME, VALUE)
    (path,) = sync_keyring.iterdir()
    path.chmod(0o644)
    with pytest.raises(CredentialUnavailable) as raised:
        store.get(NAME)
    assert str(path) not in str(raised.value)
    # Raised "from None": no traceback shows the keyring's error either.
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


@pytest.mark.django_db
def test_a_row_of_the_wrong_type_reads_as_unavailable():
    """A tampered row with text where bytes belong is refused like any
    other tampering, not with a type error."""
    store.put(NAME, VALUE)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE sync_secrets_credential SET nonce = 'not bytes'")
    with pytest.raises(CredentialUnavailable):
        store.get(NAME)


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["x" * 65537, "é" * 32769])
def test_an_oversized_secret_is_a_field_error(value):
    """A secret beyond the store's limit (counted in UTF-8 bytes) is refused
    beside its field, and nothing is stored."""
    from parishkit.sync.accounts.changes import set_provider

    data = {"kind": "google", "client_id": "client-id", "client_secret": value}
    errors = set_provider(data, actor="admin@example.org")
    assert "too long" in errors["client_secret"]
    assert not store.is_set(NAME)


@pytest.mark.django_db
def test_a_secret_at_the_limit_is_stored():
    """Exactly the limit fits."""
    from parishkit.sync.accounts.changes import set_provider

    value = "x" * store.MAX_VALUE_BYTES
    data = {"kind": "google", "client_id": "client-id", "client_secret": value}
    assert set_provider(data, actor="admin@example.org") == {}
    assert store.get(NAME) == value


@pytest.mark.django_db
def test_a_keyring_that_breaks_during_a_save_is_a_field_error(monkeypatch, settings):
    """If the keyring goes away between the check and the write, the save is
    refused beside the field and the provider is left as it was."""
    from parishkit.sync.accounts.changes import set_provider
    from parishkit.sync.accounts.models import IdentityProvider

    monkeypatch.setattr(store, "store_problem", lambda: None)
    settings.SYNC_KEYRING_DIR = None
    data = {"kind": "google", "client_id": "client-id", "client_secret": VALUE}
    errors = set_provider(data, actor="admin@example.org")
    assert "parishkit-sync create-key" in errors["client_secret"]
    assert IdentityProvider.current() is None and not store.is_set(NAME)


@pytest.mark.django_db
def test_a_blank_secret_cannot_keep_one_that_is_unreadable(sync_keyring):
    """Saving the same client with a blank secret keeps the saved one only
    while it can be read; after its key was replaced it must be entered
    again, so recovery cannot finish into a closed sign-in."""
    from parishkit.sync.accounts.changes import set_provider

    data = {"kind": "google", "client_id": "client-id", "client_secret": VALUE}
    assert set_provider(data, actor="admin@example.org") == {}
    blank = {**data, "client_secret": ""}
    assert set_provider(blank, actor="admin@example.org") == {}
    assert store.readable(NAME)
    (old,) = sync_keyring.iterdir()
    old.unlink()
    keyring.create(sync_keyring)
    assert store.is_set(NAME) and not store.readable(NAME)
    errors = set_provider(blank, actor="admin@example.org")
    assert "can no longer read the saved client secret" in errors["client_secret"]


# --- escrow facts -----------------------------------------------------------


def test_escrow_shows_every_key_on_the_host_path(settings, sync_keyring):
    """Each key's ID, host path, fingerprint and command; never the key."""
    newer = keyring.create(sync_keyring, now=datetime(2099, 1, 1, tzinfo=UTC))
    settings.SYNC_KEYRING_HOST_DIR = "/etc/parishkit-sync/keys/"
    keys = store.escrow_keys()
    assert [key.key_id for key in keys][-1] == newer.id and len(keys) == 2
    last = keys[-1]
    assert last.path == f"/etc/parishkit-sync/keys/{newer.id}.key"
    assert last.command == f"sudo cat {last.path}"
    assert last.fingerprint == crypto.fingerprint_of(newer.material)
    assert leaked(newer.material, repr(keys), str(keys)) == []


def test_escrow_without_a_key_is_empty(settings):
    """No keyring: nothing to escrow yet."""
    settings.SYNC_KEYRING_DIR = None
    assert store.escrow_keys() == []


def test_escrow_names_an_unusable_keyring(sync_keyring):
    """escrow_problem says which file is wrong; escrow_keys refuses."""
    (path,) = sync_keyring.iterdir()
    assert store.escrow_problem() is None
    path.chmod(0o640)
    assert str(path) in store.escrow_problem()
    with pytest.raises(store.KeyringError):
        store.escrow_keys()


# --- the host command and the bootstrap --------------------------------------


def test_create_key_prints_facts_never_the_key(tmp_path, capsys, monkeypatch):
    """create-key reports the ID, file, fingerprint and the command to show
    the key, and never the key in any form."""
    monkeypatch.setenv("PARISHKIT_ROOT", str(tmp_path / "root"))
    directory = tmp_path / "keys"
    assert cli.main(["--keyring-dir", str(directory), "create-key"]) == 0
    out = capsys.readouterr().out
    (path,) = directory.iterdir()
    material = base64.b64decode(path.read_bytes().strip())
    assert path.stem in out and str(path) in out
    assert crypto.fingerprint_of(material) in out and f"sudo cat {path}" in out
    assert leaked(material, out) == []
    assert cli.main(["--keyring-dir", str(directory), "create-key", "x"]) == 2


def test_create_key_shows_the_file_it_wrote(tmp_path, capsys, monkeypatch):
    """Given a configuration that names another host path (the container's
    bootstrap file), create-key still shows the file it wrote, and warns."""
    monkeypatch.setenv("PARISHKIT_ROOT", str(tmp_path / "root"))
    config = tmp_path / "sync.yaml"
    config.write_text("keyring_host_dir: /etc/parishkit-sync/keys\n")
    directory = tmp_path / "keys"
    argv = ["--config", str(config), "--keyring-dir", str(directory), "create-key"]
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    (path,) = directory.iterdir()
    assert (
        f"sudo cat {path}" in captured.out and "/etc/parishkit-sync" not in captured.out
    )
    assert "/etc/parishkit-sync/keys" in captured.err


def test_the_keyring_defaults_outside_the_data_volume(tmp_path):
    """Default: $PARISHKIT_ROOT/credentials/sync-keys; the file and the
    command line can move it; the host path is shown as configured."""
    environ = {"PARISHKIT_ROOT": str(tmp_path)}
    loaded = runtime.load(environ=environ)
    assert loaded.keyring_dir == tmp_path / "credentials" / "sync-keys"
    assert loaded.keyring_host_dir == str(loaded.keyring_dir)
    assert not loaded.keyring_dir.is_relative_to(loaded.data_dir)
    config = tmp_path / "sync.yaml"
    config.write_text("keyring_dir: keys\nkeyring_host_dir: /etc/parishkit-sync/keys\n")
    loaded = runtime.load(config, environ=environ)
    assert loaded.keyring_dir == tmp_path / "keys"
    assert loaded.keyring_host_dir == "/etc/parishkit-sync/keys"
    moved = runtime.load(config, overrides={"keyring_dir": "/k"}, environ=environ)
    assert moved.keyring_dir == runtime.Path("/k")
    relative = runtime.load(overrides={"keyring_dir": "keys"}, environ=environ)
    assert relative.keyring_dir.is_absolute()
    assert relative.keyring_host_dir == str(relative.keyring_dir)
    config.write_text("keyring_host_dir: relative/keys\n")
    with pytest.raises(runtime.ConfigError, match="keyring_host_dir"):
        runtime.load(config, environ=environ)


# --- the stub's migration ------------------------------------------------------


LATEST = "0006_credential_last_used"


def migrate_to(target):
    """Migrate the sync_secrets app to ``target`` and return the apps state."""
    executor = MigrationExecutor(connection)
    executor.migrate([("sync_secrets", target)])
    executor.loader.build_graph()
    return executor.loader.project_state(("sync_secrets", target)).apps


@pytest.mark.django_db(transaction=True)
def test_the_migration_encrypts_stub_values_and_drops_the_stub():
    """Plaintext rows become encrypted credentials; the stub table goes."""
    old = migrate_to("0001_initial")
    old.get_model("sync_secrets", "PlaintextSecretStub").objects.create(
        name=NAME, value=VALUE
    )
    try:
        migrate_to(LATEST)
        assert store.get(NAME) == VALUE
        from parishkit.sync.secrets.models import Credential

        row = Credential.objects.get()
        assert row.set_by == "migration"
        assert leaked(VALUE.encode(), bytes(row.ciphertext)) == []
        tables = connection.introspection.table_names()
        assert "sync_secrets_plaintextsecretstub" not in tables
    finally:
        migrate_to(LATEST)


@pytest.mark.django_db(transaction=True)
def test_the_migration_leaves_no_plaintext_in_the_database_file():
    """No form of a stub value stays in the raw database image afterwards:
    neither the current value nor an earlier, longer one whose pages SQLite
    freed long before (migration 0003 vacuums once the stub is dropped)."""
    earlier = "earlier-plaintext-" + os.urandom(16).hex() * 3000
    value = "stub-plaintext-" + os.urandom(16).hex()
    call_command("migrate", "sync_secrets", "0001_initial", verbosity=0)
    stub = migrate_to("0001_initial").get_model("sync_secrets", "PlaintextSecretStub")
    # As on an install from before: setting up the test database ran the
    # migration on this connection, which left secure_delete on.
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA secure_delete = OFF")
    row = stub.objects.create(name=NAME, value=earlier)
    stub.objects.filter(pk=row.pk).update(value=value)
    assert earlier[50000:50064].encode() in connection.connection.serialize()
    try:
        call_command("migrate", "sync_secrets", verbosity=0)
        assert store.get(NAME) == value
        connection.ensure_connection()
        image = connection.connection.serialize()
        assert leaked(value.encode(), image) == []
        assert earlier[50000:50064].encode() not in image
    finally:
        migrate_to(LATEST)


@pytest.mark.django_db(transaction=True)
def test_going_back_never_writes_credentials_out():
    """Reversing the migration refuses while any credential is stored."""
    store.put(NAME, VALUE)
    with pytest.raises(RuntimeError, match="plaintext"):
        migrate_to("0001_initial")
    # Later migrations were undone on the way; their columns come back.
    migrate_to(LATEST)
    assert store.get(NAME) == VALUE


@pytest.mark.django_db(transaction=True)
def test_the_migration_refuses_without_a_key_and_loses_nothing(settings):
    """Stub values and no key: the migration stops and the stub stays."""
    old = migrate_to("0001_initial")
    stub = old.get_model("sync_secrets", "PlaintextSecretStub")
    stub.objects.create(name=NAME, value=VALUE)
    settings.SYNC_KEYRING_DIR = None
    try:
        with pytest.raises(RuntimeError, match="parishkit-sync create-key"):
            migrate_to("0002_encrypted_credentials")
        assert stub.objects.get().value == VALUE
        assert "sync_secrets_credential" not in connection.introspection.table_names()
    finally:
        stub.objects.all().delete()
        migrate_to(LATEST)


def test_a_busy_checkpoint_is_refused_and_a_retry_erases(tmp_path):
    """On a real WAL file: while another connection reads, the purge says
    so (SQLite reports it as a result row, not an error); once it is gone,
    the purge succeeds and neither the database nor its log holds the old
    plaintext."""
    import sqlite3

    from parishkit.sync.secrets.purge import BUSY, purge_freed_pages

    path = tmp_path / "sync.sqlite3"
    earlier = "earlier-plaintext-" + os.urandom(16).hex() * 3000
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE stub (id INTEGER PRIMARY KEY, value TEXT)")
    writer.execute("INSERT INTO stub VALUES (1, ?)", (earlier,))
    writer.execute("UPDATE stub SET value = 'short' WHERE id = 1")
    writer.execute("DROP TABLE stub")
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM sqlite_master").fetchone()
    with pytest.raises(RuntimeError) as raised:
        purge_freed_pages(writer.cursor())
    assert str(raised.value) == BUSY
    reader.execute("COMMIT")
    reader.close()
    purge_freed_pages(writer.cursor())
    chunk = earlier[50000:50064].encode()
    for file in tmp_path.iterdir():
        assert chunk not in file.read_bytes(), file.name
    writer.close()
