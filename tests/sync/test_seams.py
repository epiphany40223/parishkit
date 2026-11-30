"""The audit, notify and secrets seams."""

import ast
import logging
from pathlib import Path

import pytest

from parishkit.sync import audit, notify
from parishkit.sync import secrets as secret_store
from parishkit.sync.audit.models import AuditRecord

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.django_db
def test_audit_records_are_append_only():
    """Records can be added, never changed or deleted."""
    audit.record("sign_in", actor="a@example.org", details={"k": 1})
    record = AuditRecord.objects.get()
    assert (record.action, record.outcome, record.details) == (
        "sign_in",
        "ok",
        {"k": 1},
    )
    with pytest.raises(ValueError):
        record.save()
    with pytest.raises(ValueError):
        record.delete()


def test_notify_logs_until_2468(caplog):
    """Notifications are log records until #2468 configures a provider."""
    with caplog.at_level(logging.WARNING, logger=notify.__name__):
        notify.send(logging.WARNING, "Subject", "Body")
    assert "Subject: Body" in caplog.text


@pytest.mark.django_db
def test_secrets_round_trip_encrypted():
    """put/get/is_set work, and the stored row holds only ciphertext.

    Deeper checks (tampering, keys, leaks, the migration) are in
    test_credentials.py.
    """
    assert secret_store.get("x") is None and not secret_store.is_set("x")
    secret_store.put("x", "value-1")
    secret_store.put("x", "value-2")
    assert secret_store.get("x") == "value-2" and secret_store.is_set("x")
    from parishkit.sync.secrets.models import Credential

    row = Credential.objects.get()
    assert b"value-2" not in bytes(row.ciphertext)
    assert "value" not in str(row) and "value" not in repr(row)


def test_escrow_lists_the_keyring(sync_keyring):
    """The escrow step sees the test keyring's one key, never the key."""
    (key,) = secret_store.escrow_keys()
    assert key.path == f"{sync_keyring}/{key.key_id}.key"
    assert key.command == f"sudo cat {key.path}"


# The tests that may read the model directly: this file, and the store's own.
MODEL_READERS = {
    "test_seams.py",
    "test_credentials.py",
    "test_rotation.py",
    "test_credentials_page.py",
    "test_credential_actions.py",
    "conftest.py",
}


def test_only_the_store_imports_its_model():
    """Trip-wire: no module but parishkit.sync.secrets touches its model.

    A second call site could store or read a value around the encryption.
    The plaintext stub is gone: its name survives only in the store's own
    migrations and the migration test.
    """
    seam = ROOT / "src" / "parishkit" / "sync" / "secrets"
    offenders = []
    for path in [*(ROOT / "src").rglob("*.py"), *(ROOT / "tests").rglob("*.py")]:
        if seam in path.parents or path.name in MODEL_READERS:
            continue
        if "PlaintextSecretStub" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(ROOT)))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "parishkit.sync.secrets.models"
            ):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []
