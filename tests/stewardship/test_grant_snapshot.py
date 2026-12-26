"""No runtime login silently loses a privilege an installed site already holds.

An upgrade never revokes: ``database-grants`` refuses a login that holds a
table or column privilege the new release no longer declares, and a service
refuses to start while its login holds EXECUTE on a definer routine it no
longer declares. Both stop the upgrade with the site down, and no database
test sees it, because every CI database is provisioned fresh (#2573). So
``fixtures/runtime-grants.txt`` records every login's declared privileges,
one per line, and a line may leave it only through ``NARROWINGS``.

Not recorded: sequences and CREATE (no login is granted any), the fixed
memberships, and the inspection login, whose own reads ``grant_inspect``
revokes itself.

Regenerate from the repository root (it also resolves a merge conflict in
the file, and never drops a line the tests would refuse to lose)::

    PARISHKIT_UPDATE_GRANT_SNAPSHOT=1 python -m pytest \
        tests/stewardship/test_grant_snapshot.py
"""

import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import parishkit.stewardship
from parishkit.config import ConfigError
from parishkit.stewardship import runtime_grants as registry
from parishkit.stewardship.database_provisioning import (
    _admit_existing_grants,
    _admit_reader,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_identities import database_identities

SNAPSHOT = Path(__file__).parent / "fixtures" / "runtime-grants.txt"
MIGRATIONS = Path(parishkit.stewardship.__file__).parent / "schema" / "migrations"
REGENERATE = (
    "PARISHKIT_UPDATE_GRANT_SNAPSHOT=1 python -m pytest "
    "tests/stewardship/test_grant_snapshot.py"
)

# Privileges a release takes away on purpose: the exact snapshot line ->
# what removes it from an installed site before ``database-grants`` runs.
# That is the frozen migration, by file name, that REVOKEs it from the login
# by name or DROPs its object (``removes``), such as
#     "pk_stewardship_web table stewardship_example INSERT": "0300_example.sql",
#
# The rehearsal credentials retire (#205): 0215 drops their tables, and every
# privilege on them with them.
RETIRED_REHEARSAL = {
    "pk_stewardship_mail_dispatch": (
        "column stewardship_rehearsal_credential.epoch_id SELECT",
        "column stewardship_rehearsal_credential.family_id SELECT",
        "column stewardship_rehearsal_credential.id SELECT",
        "column stewardship_rehearsal_credential.token_digest SELECT",
    ),
    "pk_stewardship_web": (
        "column stewardship_rehearsal_credential.id UPDATE",
        "table stewardship_rehearsal_code_mac SELECT",
        "table stewardship_rehearsal_credential SELECT",
        "table stewardship_rehearsal_reservation SELECT",
    ),
    "pk_stewardship_worker": (
        "column stewardship_rehearsal_credential.actor_id SELECT",
        "column stewardship_rehearsal_credential.code_ciphertext SELECT",
        "column stewardship_rehearsal_credential.correlation_id SELECT",
        "column stewardship_rehearsal_credential.created_at SELECT",
        "column stewardship_rehearsal_credential.epoch_id SELECT",
        "column stewardship_rehearsal_credential.family_id SELECT",
        "column stewardship_rehearsal_credential.id SELECT",
        "column stewardship_rehearsal_credential.updated_at SELECT",
        "table stewardship_rehearsal_code_mac INSERT",
        "table stewardship_rehearsal_code_mac SELECT",
        "table stewardship_rehearsal_credential INSERT",
        "table stewardship_rehearsal_reservation INSERT",
        "table stewardship_rehearsal_reservation SELECT",
    ),
}
# The latest-data export retires (#3902): 0271 drops its tables, and revokes
# the worker's right to create an export.
RETIRED_EXACT_EXPORT = {
    "pk_stewardship_scheduler": (
        "table stewardship_exact_export_cancel SELECT",
        "table stewardship_exact_export_request SELECT",
        "table stewardship_exact_export_resolution SELECT",
    ),
    "pk_stewardship_web": (
        "table stewardship_exact_export_cancel INSERT",
        "table stewardship_exact_export_cancel SELECT",
        "table stewardship_exact_export_request INSERT",
        "table stewardship_exact_export_request SELECT",
        "table stewardship_exact_export_resolution SELECT",
    ),
    "pk_stewardship_worker": (
        "table stewardship_exact_export_cancel SELECT",
        "table stewardship_exact_export_request SELECT",
        "table stewardship_exact_export_resolution INSERT",
        "table stewardship_exact_export_resolution SELECT",
        "table stewardship_export_request INSERT",
    ),
}
NARROWINGS = {
    f"{login} {line}": migration
    for migration, logins in (
        ("0215_testing_credentials.sql", RETIRED_REHEARSAL),
        ("0271_drop_exact_exports.sql", RETIRED_EXACT_EXPORT),
    )
    for login, retired in logins.items()
    for line in retired
}

LINE = re.compile(
    r"(?P<login>pk_stewardship_\w+) (?:"
    r"table (?P<table>\w+) (?P<privilege>[A-Z]+)|"
    r"column (?P<parent>\w+)\.(?P<column>\w+) (?P<kind>[A-Z]+)|"
    r"function (?P<function>\w+\(.*\)) EXECUTE)"
)
# What else the file may hold: its comments and a conflict's markers.
OTHER = re.compile(r"#.*|(<{7}|\|{7}|={7}|>{7})( .*)?")


class CatalogCursor:
    """The admission functions' catalog queries over one held privilege.

    Each query lists the privileges it compares, so a privilege it does not
    name (the backup login's SELECT, which its membership gives) is not
    returned, as in PostgreSQL.
    """

    def __init__(self, row):
        """The held ``(schema, table, [column,] privilege)``."""
        self.row = row

    def execute(self, query, _):
        """Keep the query, which says what it compares."""
        self.query = query

    def fetchone(self):
        """The backup login has its read-all membership."""
        return (True,)

    def fetchall(self):
        """The held privilege, if this query reads its kind."""
        column_query = "a.attname" in self.query
        kind = f"'{self.row[-1]}'" in self.query
        return [self.row] if kind and column_query == (len(self.row) == 4) else []


def declared():
    """Every login's declared authority, freshly resolved, by login name."""
    result = {}
    for _, login, role, target in database_identities():
        if role is ServiceRole.MIGRATION:  # It owns the schema.
            continue
        tables, columns = registry.runtime_grants(role, target=target)
        result[login] = SimpleNamespace(
            role=role,
            tables=tables,
            columns=columns,
            functions=registry.runtime_functions(role, target=target),
        )
    return result


def lines(logins):
    """The declared authority as snapshot lines."""
    result = set()
    for login, grants in logins.items():
        for table, privileges in grants.tables.items():
            result |= {f"{login} table {table} {value}" for value in privileges}
        for table, privileges in grants.columns.items():
            result |= {
                f"{login} column {table}.{name} {value}"
                for value, names in privileges.items()
                for name in names
            }
        result |= {f"{login} function {name} EXECUTE" for name in grants.functions}
    return result


def recorded():
    """The snapshot's lines; a file with none, or with any other text, fails."""
    text = [x for x in SNAPSHOT.read_text().splitlines() if not OTHER.fullmatch(x)]
    unknown = [line for line in text if not LINE.fullmatch(line)]
    assert text and not unknown, (
        f"{SNAPSHOT.name} is damaged; restore it from main, then regenerate it. "
        f"Lines that are no privilege: {unknown or 'the file records none'}"
    )
    return text


def removes(line, text):
    """Whether one statement of a migration's SQL takes ``line`` away.

    Only a REVOKE of this privilege (or ALL) on this object from this login,
    written out, or a DROP of the object or column counts; a migration that
    merely names the object, such as the one creating it, does not.
    """

    def squash(value):
        """One spelling for spaces, with comments gone."""
        return re.sub(r"\s*,\s*", ",", re.sub(r"\s+|--.*", " ", value))

    held = LINE.fullmatch(line)
    words = r"(?:\w+,)*"
    if held["function"]:
        name = re.escape(squash(held["function"]))
        revoked, dropped = r"(?:ALL|EXECUTE) ON FUNCTION", r"FUNCTION"
    else:
        name = f"{held['table'] or held['parent']}\\b"
        kind = held["privilege"] or held["kind"]
        listed = rf" ?\([^()]*\b{held['column']}\b[^()]*\)" if held["column"] else ""
        revoked = rf"{words}(?:ALL|{kind})\b{listed}[\w,]* ON(?: TABLE)?"
        dropped = r"(?:TABLE|VIEW)"
    target = rf"(?:[\w.]+,)*(?:public\.)?{name}"
    wanted = [
        rf"\bREVOKE {revoked} {target}[\w.,]* FROM {words}{held['login']}\b",
        rf"\bDROP {dropped} (?:IF EXISTS )?(?:public\.)?{name}",
    ]
    if held["column"]:
        wanted.append(
            rf"\bALTER TABLE (?:ONLY )?(?:public\.)?{name}[^;]*"
            rf"\bDROP COLUMN (?:IF EXISTS )?{held['column']}\b"
        )
    return any(re.search(pattern, squash(text)) for pattern in wanted)


def refused(line, logins):
    """Whether an installed login holding ``line`` would stop the upgrade.

    Tables and columns go through the real ``database-grants`` admission; a
    definer routine is compared as every login's own admission does.
    """
    held = LINE.fullmatch(line)
    grants = logins.get(held["login"])
    if grants is None:
        return True
    if held["function"]:
        return held["function"] not in grants.functions
    cursor = CatalogCursor(
        ("public", held["table"], held["privilege"])
        if held["table"]
        else ("public", held["parent"], held["column"], held["kind"])
    )
    admit = (
        _admit_reader
        if grants.role is ServiceRole.BACKUP_WORKER
        else _admit_existing_grants
    )
    try:
        admit(cursor, held["login"], grants.tables, grants.columns)
    except ConfigError:
        return True
    return False


def lost(logins):
    """The snapshot lines an installed site would be refused for."""
    candidates = set(recorded()) - set(NARROWINGS)
    return sorted(line for line in candidates if refused(line, logins))


def write(content):
    """Replace the snapshot with these lines."""
    body = "\n".join(sorted(content))
    SNAPSHOT.write_text(
        f"# Every runtime login's declared privileges. Regenerate with:\n"
        f"# {REGENERATE}\n{body}\n"
    )


def update(logins):
    """Rewrite the snapshot, keeping every line that is lost, not narrowed."""
    write(lines(logins) | set(lost(logins)))


def test_no_privilege_is_lost_and_the_snapshot_is_current():
    """A lost privilege needs a NARROWINGS entry; a new one, a regenerated file."""
    logins = declared()
    if os.environ.get("PARISHKIT_UPDATE_GRANT_SNAPSHOT") == "1":
        update(logins)
    missing = lost(logins)
    assert not missing, (
        "These logins no longer declare a privilege that installed sites hold, so "
        "their upgrade would stop with services down:\n  "
        + "\n  ".join(missing)
        + "\nIf that is a mistake (often an assignment that overwrites an earlier "
        "grant of the table), declare the privilege again. If it is intended, "
        "REVOKE it from that login, by name, in a new forward migration and add "
        "each line, with that migration, to NARROWINGS in "
        "tests/stewardship/test_grant_snapshot.py. If "
        "only your branch ever declared it, restore the snapshot from main and "
        f"regenerate it:\n  {REGENERATE}"
    )
    assert SNAPSHOT.read_text().splitlines()[2:] == sorted(lines(logins)), (
        "Declared grants changed, or the snapshot was merged by hand. Regenerate "
        f"it and review its diff:\n  {REGENERATE}"
    )


def test_every_narrowing_is_real():
    """Each entry names a migration that removes it, and is no longer declared."""
    current = lines(declared())
    for line, migration in NARROWINGS.items():
        assert LINE.fullmatch(line), f"Not a snapshot line: {line}"
        assert line not in current, f"Declared again, so remove its entry: {line}"
        assert removes(line, (MIGRATIONS / migration).read_text()), (
            f"{migration} has no REVOKE from that login, or DROP, that removes: {line}"
        )


BACKUP_RUN = "pk_stewardship_backup_worker table stewardship_backup_run INSERT"
TABLE = "pk_stewardship_web table t_one INSERT"
COLUMN = "pk_stewardship_web column t_two.x UPDATE"
FUNCTION = "pk_stewardship_web function f_v1(uuid, text) EXECUTE"


@pytest.mark.parametrize(
    "line,migration,expected",
    [
        (BACKUP_RUN, "0195_backup_uploader_contract.sql", True),
        (
            "pk_stewardship_mail_dispatch column "
            "stewardship_family_token.ciphertext SELECT",
            "0073_dispatch_token_access.sql",
            True,
        ),
        # It creates the table, and revokes only its functions from PUBLIC.
        (
            "pk_stewardship_mail_dispatch table stewardship_mail_halt INSERT",
            "0115_mail_halt_clear.sql",
            False,
        ),
    ],
)
def test_a_shipped_migration_removes_only_what_it_revokes(line, migration, expected):
    """Real frozen files: two that revoke, and one that creates the object."""
    assert removes(line, (MIGRATIONS / migration).read_text()) is expected


@pytest.mark.parametrize(
    "line,text,expected",
    [
        (
            TABLE,
            "REVOKE SELECT, INSERT ON public.t_one\n FROM pk_stewardship_web",
            True,
        ),
        (TABLE, "REVOKE ALL ON public.t_one, t_two FROM pk_stewardship_web;", True),
        (TABLE, "DROP TABLE public.t_one;", True),
        (TABLE, "REVOKE INSERT ON public.t_one FROM PUBLIC;", False),
        (TABLE, "REVOKE INSERT ON public.t_one FROM pk_stewardship_worker;", False),
        (TABLE, "REVOKE INSERT ON public.t_one_more FROM pk_stewardship_web;", False),
        (TABLE, "REVOKE UPDATE ON public.t_one FROM pk_stewardship_web;", False),
        (TABLE, "REVOKE INSERT (x) ON public.t_one FROM pk_stewardship_web;", False),
        (TABLE, "-- REVOKE INSERT ON public.t_one FROM pk_stewardship_web", False),
        (COLUMN, "REVOKE UPDATE (w, x) ON t_two FROM pk_stewardship_web;", True),
        (COLUMN, "ALTER TABLE public.t_two DROP COLUMN x;", True),
        (COLUMN, "REVOKE UPDATE (y) ON public.t_two FROM pk_stewardship_web;", False),
        (COLUMN, "ALTER TABLE public.t_two DROP COLUMN xy;", False),
        (FUNCTION, "DROP FUNCTION public.f_v1(uuid,text);", True),
        (
            FUNCTION,
            "REVOKE ALL ON FUNCTION public.f_v1(uuid,text) FROM pk_stewardship_web;",
            True,
        ),
        (FUNCTION, "REVOKE ALL ON FUNCTION f_v1(uuid, text) FROM PUBLIC;", False),
        (FUNCTION, "DROP FUNCTION public.f_v1(uuid);", False),
    ],
)
def test_a_statement_must_remove_exactly_that_privilege(line, text, expected):
    """The login, privilege, object and column all have to match."""
    assert removes(line, text) is expected


@pytest.fixture
def logins(monkeypatch, tmp_path):
    """Two invented logins' grants, recorded in a snapshot of their own."""
    result = {
        "pk_stewardship_web": SimpleNamespace(
            role=ServiceRole.WEB,
            tables={"t_one": {"SELECT", "INSERT"}},
            columns={"t_two": {"UPDATE": {"x", "y"}}},
            functions={"f_v1(uuid, text)", "g_v1()"},
        ),
        "pk_stewardship_backup_worker": SimpleNamespace(
            role=ServiceRole.BACKUP_WORKER,
            tables={"t_one": {"SELECT", "INSERT"}},
            columns={},
            functions=set(),
        ),
    }
    monkeypatch.setitem(globals(), "SNAPSHOT", tmp_path / "runtime-grants.txt")
    write(lines(result))
    return result


def test_each_kind_of_narrowing_is_caught_until_it_is_registered(monkeypatch, logins):
    """The mistake #2573 describes, and that regenerating does not hide it."""
    web, backup = logins.values()
    web.tables["t_one"] = {"SELECT"}
    web.columns["t_two"]["UPDATE"].discard("x")
    web.functions.discard("f_v1(uuid, text)")
    backup.tables["t_one"].discard("INSERT")
    gone = sorted([TABLE, COLUMN, FUNCTION, TABLE.replace("web", "backup_worker")])
    assert lost(logins) == gone
    update(logins)
    assert lost(logins) == gone
    for line in gone:
        monkeypatch.setitem(NARROWINGS, line, "0300_example.sql")
    assert lost(logins) == []
    update(logins)
    assert set(recorded()) == lines(logins)


def test_only_a_narrowing_is_refused(logins):
    """A whole-table grant covers its columns; the backup login reads everything."""
    web, backup = logins.values()
    web.tables["t_two"] = {"UPDATE"}
    web.columns.clear()
    backup.tables["t_one"].discard("SELECT")
    assert lost(logins) == []


def test_a_removed_login_is_refused(logins):
    """A login no longer in the inventory keeps its installed privileges."""
    del logins["pk_stewardship_backup_worker"]
    assert len(lost(logins)) == 2


def test_regeneration_keeps_both_sides_of_a_conflict(logins):
    """A merge's markers are skipped, so neither side's line can be dropped."""
    gone = "pk_stewardship_web table t_gone SELECT"
    SNAPSHOT.write_text(
        "\n".join(["<<<<<<< HEAD", TABLE, "=======", gone, ">>>>>>> other"])
    )
    update(logins)
    assert set(recorded()) == {*lines(logins), gone}
    assert lost(logins) == [gone]


@pytest.mark.parametrize("text", ["", "# Only a comment\n", TABLE + " \n"])
def test_a_damaged_snapshot_is_never_regenerated(logins, text):
    """No recorded privilege would mean nothing could be lost."""
    SNAPSHOT.write_text(text)
    with pytest.raises(AssertionError, match="is damaged"):
        update(logins)
    assert SNAPSHOT.read_text() == text
