"""The audit table: append-only triggers, the retention gate, its full-text
index and the synchronous ``audit.record`` (#2215, tasks 1.1 and 1.2)."""

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction

from parishkit.sync import audit
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.logbook import writer
from parishkit.sync.logbook.models import LogRecord

TABLE = "sync_audit_auditrecord"


def sql(statement: str, *params) -> list[tuple]:
    """Run ``statement`` on Django's connection and return its rows."""
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall()


def gate_open() -> int:
    """The gate's flag, as stored."""
    return sql("SELECT open FROM sync_audit_gate")[0][0]


def matches(fts: str, query: str) -> list[int]:
    """The row ids that the full-text index ``fts`` finds for ``query``."""
    return [
        row[0] for row in sql(f"SELECT rowid FROM {fts} WHERE {fts} MATCH %s", query)
    ]


def refused(change) -> str:
    """Run ``change`` in its own savepoint; return SQLite's refusal."""
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        change()
    return str(caught.value)


@pytest.mark.django_db
def test_changes_outside_the_gate_are_refused():
    """Raw SQL and the QuerySet methods that bypass the model's own
    refusals are refused by the triggers alike."""
    audit.record("sign_in", actor="a@example.org")
    record = AuditRecord.objects.get()
    changes = [
        lambda: sql(f"UPDATE {TABLE} SET actor = 'b@example.org'"),
        lambda: sql(f"DELETE FROM {TABLE}"),
        lambda: AuditRecord.objects.filter(pk=record.pk).update(outcome="refused"),
        lambda: AuditRecord.objects.all().delete(),
    ]
    for change in changes:
        assert "audit records are append-only" in refused(change)
    assert AuditRecord.objects.get() == record
    assert record.actor == "a@example.org" and record.outcome == "ok"


FORGED = (
    f"INTO {TABLE} (id, at, action, actor, target, outcome, details, module) "
    "VALUES (%s, '2026-11-30 00:00:00', 'forged', '', 'Forged', 'ok', '{}', '')"
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "statement",
    [
        f"INSERT OR REPLACE {FORGED}",
        f"REPLACE {FORGED}",
        f"INSERT {FORGED} ON CONFLICT(id) DO UPDATE SET "
        "action = excluded.action, target = excluded.target",
    ],
    ids=["insert-or-replace", "replace-into", "upsert"],
)
def test_an_insert_never_replaces_a_record(statement):
    """SQLite's REPLACE deletes the old row without firing delete triggers,
    so it would overwrite a record behind the gate's back and leave the old
    terms in the index; an UPSERT would update it. All are refused, and the
    record and its index entry are as they were."""
    fts = f"{TABLE}_fts"
    audit.record("sign_in", target="Wombat")
    before = list(AuditRecord.objects.values())
    pk = before[0]["id"]
    assert "append-only" in refused(lambda: sql(statement, pk))
    assert list(AuditRecord.objects.values()) == before
    assert matches(fts, "wombat") == [pk]
    assert matches(fts, "forged") == []


@pytest.mark.django_db
def test_inside_the_gate_changes_work_and_it_shuts_after():
    """Retention's way: open inside a transaction, change, shut on leaving."""
    audit.record("sign_in", actor="a@example.org")
    audit.record("sign_in", actor="b@example.org")
    assert gate_open() == 0
    with transaction.atomic(), audit.retention_gate():
        assert gate_open() == 1
        sql(f"UPDATE {TABLE} SET outcome = 'x' WHERE actor = 'a@example.org'")
        AuditRecord.objects.filter(actor="b@example.org").delete()
    assert gate_open() == 0
    assert list(AuditRecord.objects.values_list("actor", "outcome")) == [
        ("a@example.org", "x")
    ]
    assert "append-only" in refused(lambda: sql(f"DELETE FROM {TABLE}"))


@pytest.mark.django_db
def test_the_gate_shuts_when_its_body_fails():
    """A caller that catches the failure and commits never commits it open."""
    with transaction.atomic():
        with pytest.raises(RuntimeError), audit.retention_gate():
            raise RuntimeError("retention stopped")
        assert gate_open() == 0
    assert gate_open() == 0


@pytest.mark.django_db(transaction=True)
def test_the_gate_opens_only_inside_a_transaction():
    """Outside ``atomic()`` the open gate would be committed at once."""
    with pytest.raises(RuntimeError, match="only inside"), audit.retention_gate():
        pass
    assert gate_open() == 0


@pytest.mark.django_db
def test_the_audit_index_follows_inserts_and_deletes():
    """Action, target and details are searchable; deleted records leave it."""
    fts = f"{TABLE}_fts"
    audit.record("credential.created", target="zebra.key", details={"label": "Okapi"})
    audit.record("sign_in", actor="a@example.org")
    created = AuditRecord.objects.get(action="credential.created").pk
    assert matches(fts, "zebra") == [created]
    assert matches(fts, "okapi") == [created]
    assert matches(fts, "created") == [created]
    with transaction.atomic(), audit.retention_gate():
        AuditRecord.objects.filter(pk=created).delete()
    assert matches(fts, "zebra") == [] and matches(fts, "okapi") == []
    assert len(matches(fts, "sign_in")) == 1


@pytest.mark.django_db
def test_the_log_index_follows_inserts_updates_and_deletes():
    """Message and fields are searchable, and stay in step with the rows."""
    fts = "sync_logs_logrecord_fts"
    row = LogRecord.objects.create(
        at="2026-11-30T00:00:00Z",
        level=20,
        logger="parishkit.sync.test",
        source="web",
        message="Added Tapir",
        fields={"group": "Narwhal"},
    )
    assert matches(fts, "tapir") == [row.pk] and matches(fts, "narwhal") == [row.pk]
    LogRecord.objects.filter(pk=row.pk).update(message="Added Quokka")
    assert matches(fts, "tapir") == [] and matches(fts, "quokka") == [row.pk]
    LogRecord.objects.filter(pk=row.pk).delete()
    assert matches(fts, "quokka") == [] and matches(fts, "narwhal") == []


@pytest.mark.django_db
def test_record_takes_a_module():
    """``module`` is optional and empty by default; callers are unchanged."""
    audit.record("sign_in")
    audit.record("module.enabled", actor="a@example.org", module="ministries")
    assert list(
        AuditRecord.objects.order_by("pk").values_list("module", flat=True)
    ) == [
        "",
        "ministries",
    ]


@pytest.mark.django_db
def test_a_rolled_back_change_leaves_no_audit_record():
    """The record is written in the caller's transaction and goes with it."""
    with pytest.raises(RuntimeError), transaction.atomic():
        audit.record("settings.set", actor="a@example.org")
        raise RuntimeError("the change failed")
    assert not AuditRecord.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_a_committed_change_has_its_audit_record_with_no_flush():
    """Audit is never queued: the record is in the table on commit."""
    with transaction.atomic():
        audit.record("settings.set", actor="a@example.org")
    assert writer._writer is None  # nothing went through the log queue
    assert AuditRecord.objects.get().action == "settings.set"
    # And it is in the table for every connection, not only this one.
    assert sql(f"SELECT action FROM {TABLE}") == [("settings.set",)]


@pytest.mark.django_db(transaction=True)
def test_the_migrations_reverse_and_index_older_records():
    """Each migration's SQL undoes cleanly, and re-applying the audit one
    indexes the records written before it."""
    call_command("migrate", "sync_logs", "zero", verbosity=0)
    call_command("migrate", "sync_audit", "0001", verbosity=0)
    names = {row[0] for row in sql("SELECT name FROM sqlite_master")}
    assert not {n for n in names if "_fts" in n or n == "sync_audit_gate"}
    assert not {n for n in names if n.startswith(f"{TABLE}_no_")}
    assert not {n for n in names if n.startswith("sync_logs")}
    sql(
        f"INSERT INTO {TABLE} (at, action, actor, target, outcome, details) "
        "VALUES ('2026-11-30 00:00:00', 'sign_in', '', 'Wombat', 'ok', '{}')"
    )
    call_command("migrate", verbosity=0)
    assert len(matches(f"{TABLE}_fts", "wombat")) == 1
    assert "append-only" in refused(lambda: sql(f"DELETE FROM {TABLE}"))


# Exact-name redaction of audit details: the safety net under the callers'
# promise, since nobody can edit an audit record afterwards.


def last_details() -> dict:
    """The newest audit record's details."""
    return AuditRecord.objects.order_by("-id").values_list("details", flat=True)[0]


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(audit.SECRET_DETAIL_KEYS))
def test_a_secret_detail_is_redacted_with_a_warning(name, caplog):
    """Each exact secret name is stored redacted, in any case and at any
    depth, and a warning names the action and key but never the value."""
    canary = f"canary-{name}-value"
    details = {
        name: canary,
        name.upper(): canary,
        "nested": {name: canary, "list": [{name: canary}]},
    }
    with caplog.at_level("WARNING", logger="parishkit.sync.audit"):
        audit.record("test.secret", actor="me", details=details)
    stored = last_details()
    assert stored == {
        name: audit.REDACTED,
        name.upper(): audit.REDACTED,
        "nested": {name: audit.REDACTED, "list": [{name: audit.REDACTED}]},
    }
    assert canary not in str(sql(f"SELECT * FROM {TABLE}"))
    messages = [
        r.getMessage() for r in caplog.records if r.name == "parishkit.sync.audit"
    ]
    assert len(messages) == 1
    assert "test.secret" in messages[0] and name in messages[0]
    assert canary not in messages[0]


@pytest.mark.django_db
def test_other_details_keep_their_values(caplog):
    """Names that only resemble secrets are not redacted: exact names only."""
    details = {
        "credential": "parishsoft-main",
        "key_id": "sync-20261130T120000Z",
        "fingerprint": "SHA256:abcd…wxyz",
        "module": "google_groups",
        "label": "ParishSoft",
        "keys": ["sync-20261130T120000Z"],
        "tokens_used": 3,
    }
    with caplog.at_level("WARNING", logger="parishkit.sync.audit"):
        audit.record("test.plain", details=details)
    assert last_details() == details
    assert not [r for r in caplog.records if r.name == "parishkit.sync.audit"]


def literal_detail_keys(tree) -> list[tuple[int, str]]:
    """Every string key of a dict literal passed as ``details=`` to
    ``audit.record(...)``, or assigned to a name called ``details``, at any
    depth, with its line number."""
    import ast

    def keys(node) -> list[tuple[int, str]]:
        found = []
        for child in ast.walk(node):
            if isinstance(child, ast.Dict):
                found += [
                    (key.lineno, key.value)
                    for key in child.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                ]
        return found

    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "record"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "audit"
        ):
            for keyword in node.keywords:
                if keyword.arg == "details":
                    found += keys(keyword.value)
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "details"
            for target in node.targets
        ):
            found += keys(node.value)
    return found


def test_no_call_site_passes_a_secret_detail_name():
    """A new ``audit.record`` call with a literal secret detail key fails
    here, before the redaction ever has to catch it."""
    import ast
    from pathlib import Path

    import parishkit.sync

    root = Path(parishkit.sync.__file__).parent
    offenders, seen = [], 0
    for path in sorted(root.rglob("*.py")):
        found = literal_detail_keys(ast.parse(path.read_text(), str(path)))
        seen += len(found)
        offenders += [
            f"{path.relative_to(root)}:{line}: {key}"
            for line, key in found
            if key.lower() in audit.SECRET_DETAIL_KEYS
        ]
    assert seen > 20, "the scan found too few detail keys to be looking right"
    assert offenders == []


def test_the_call_site_scan_catches_a_secret_name():
    """The scan behind the call-site test sees nested and assigned keys."""
    import ast

    tree = ast.parse(
        "audit.record('x', details={'ok': 1, 'nested': {'Token': 2}})\n"
        "details = {'client_secret': 3}\n"
    )
    assert sorted(key for _, key in literal_detail_keys(tree)) == [
        "Token",
        "client_secret",
        "nested",
        "ok",
    ]
