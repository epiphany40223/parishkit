"""The schema fingerprint read from real PostgreSQL (HT-R-044, #3467).

Most cases change the schema inside the test's own transaction, which its
rollback undoes. An upgraded database is compared with a fresh install in
``test_upgrade_parity_postgresql.py``; a dumped and restored one in
``test_database_provisioning_container.py``, because the test runner has no
PostgreSQL 18 ``pg_dump``.
"""

from contextlib import contextmanager

import psycopg
import pytest
from django.db import connection, transaction
from psycopg import sql

from parishkit import schema_fingerprint
from parishkit.stewardship import observability, schema_inventory, schema_read
from parishkit.stewardship.version import VERSION

# One object of every kind, on tables of its own.
OBJECTS = """
    CREATE ROLE fp_one; CREATE ROLE fp_two;
    CREATE TABLE public.stewardship_fp (
        id integer, kind varchar(20), body text DEFAULT 'a');
    CREATE VIEW public.stewardship_fp_view AS SELECT id FROM public.stewardship_fp;
    CREATE SEQUENCE public.stewardship_fp_seq;
    ALTER TABLE public.stewardship_fp ADD CONSTRAINT fp_check CHECK (id > 0);
    CREATE TABLE public.stewardship_fp_parent (id integer PRIMARY KEY);
    ALTER TABLE public.stewardship_fp ADD CONSTRAINT fp_parent
        FOREIGN KEY (id) REFERENCES public.stewardship_fp_parent (id);
    CREATE INDEX fp_index ON public.stewardship_fp (id);
    CREATE FUNCTION public.stewardship_fp_touch() RETURNS trigger
        LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
    CREATE TRIGGER fp_trigger BEFORE INSERT ON public.stewardship_fp
        FOR EACH ROW EXECUTE FUNCTION public.stewardship_fp_touch();
    ALTER TABLE public.stewardship_fp ENABLE ROW LEVEL SECURITY;
    CREATE POLICY fp_policy ON public.stewardship_fp USING (id > 0);
    CREATE RULE fp_rule AS ON DELETE TO public.stewardship_fp DO INSTEAD NOTHING;
"""
TOUCH = "public.stewardship_fp_touch()"


def run(statements):
    """Run SQL on the test's connection."""
    with connection.cursor() as cursor:
        cursor.execute(statements)


def scalar(query):
    """The one value a query returns."""
    with connection.cursor() as cursor:
        cursor.execute(query)
        return cursor.fetchone()[0]


def document(objects=None):
    """A fingerprint of the schema as the test's transaction sees it."""
    return schema_fingerprint.build(
        product="stewardship",
        release="1",
        engine="postgresql",
        engine_version="18.7",
        objects=objects or schema_read.read_objects(connection),
    )


def differences(expected, live):
    """Each difference as ``(state, kind, name)``."""
    return [
        (item.state, item.kind, item.name)
        for item in schema_fingerprint.compare(expected, live)
    ]


@contextmanager
def undone():
    """Run the body in a savepoint and roll it back."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


@pytest.fixture
def base(db):
    """The fingerprint of the schema with ``OBJECTS`` added."""
    run(OBJECTS)
    return document()


# kind, the new object's name, and the SQL that adds only that object.
ADDED = [
    ("relations", "stewardship_fp_2", "CREATE TABLE public.stewardship_fp_2 ()"),
    (
        "columns",
        "stewardship_fp.more",
        "ALTER TABLE public.stewardship_fp ADD more date",
    ),
    (
        "constraints",
        "stewardship_fp.fp_2",
        "ALTER TABLE public.stewardship_fp ADD CONSTRAINT fp_2 CHECK (id < 9)",
    ),
    ("indexes", "fp_2", "CREATE INDEX fp_2 ON public.stewardship_fp (body)"),
    (
        "functions",
        "stewardship_fp_2()",
        "CREATE FUNCTION public.stewardship_fp_2() RETURNS integer "
        "LANGUAGE sql AS 'SELECT 1'",
    ),
    (
        "triggers",
        "stewardship_fp.fp_2",
        "CREATE TRIGGER fp_2 AFTER INSERT ON public.stewardship_fp "
        f"FOR EACH ROW EXECUTE FUNCTION {TOUCH}",
    ),
    (
        # Every insert would vanish without an error.
        "rules",
        "stewardship_fp.fp_2",
        "CREATE RULE fp_2 AS ON INSERT TO public.stewardship_fp DO INSTEAD NOTHING",
    ),
    (
        "policies",
        "stewardship_fp.fp_2",
        "CREATE POLICY fp_2 ON public.stewardship_fp USING (true)",
    ),
    (
        "migrations",
        "stewardship_fp.0001_more",
        "INSERT INTO django_migrations (app, name, applied) "
        "VALUES ('stewardship_fp', '0001_more', now())",
    ),
]


@pytest.mark.parametrize("kind,name,statement", ADDED, ids=[c[0] for c in ADDED])
def test_an_extra_and_a_missing_object_of_each_kind_are_named(
    base, kind, name, statement
):
    """Added here it is extra; seen from the other side it is missing."""
    run(statement)
    live = document()
    assert differences(base, live) == [("extra", kind, name)]
    assert differences(live, base) == [("missing", kind, name)]


TABLE, VIEW = "stewardship_fp", "stewardship_fp_view"
CHANGED = [
    ("relations", TABLE, "ALTER TABLE public.stewardship_fp FORCE ROW LEVEL SECURITY"),
    (
        "relations",
        TABLE,
        "ALTER TABLE public.stewardship_fp DISABLE ROW LEVEL SECURITY",
    ),
    ("relations", TABLE, "ALTER TABLE public.stewardship_fp SET (fillfactor=50)"),
    ("relations", TABLE, "GRANT SELECT ON public.stewardship_fp TO fp_one"),
    ("relations", TABLE, "GRANT SELECT ON public.stewardship_fp TO PUBLIC"),
    (
        "relations",
        VIEW,
        "CREATE OR REPLACE VIEW public.stewardship_fp_view AS "
        "SELECT id FROM public.stewardship_fp WHERE id > 1",
    ),
    ("relations", VIEW, "ALTER VIEW public.stewardship_fp_view OWNER TO fp_one"),
    (
        "relations",
        "stewardship_fp_seq",
        "ALTER SEQUENCE public.stewardship_fp_seq INCREMENT BY 2",
    ),
    (
        "relations",
        "stewardship_fp_seq",
        "GRANT USAGE ON SEQUENCE public.stewardship_fp_seq TO fp_one",
    ),
    (
        "columns",
        "stewardship_fp.body",
        "ALTER TABLE public.stewardship_fp ALTER body SET DEFAULT 'b'",
    ),
    (
        "columns",
        "stewardship_fp.body",
        'ALTER TABLE public.stewardship_fp ALTER body TYPE text COLLATE "C"',
    ),
    (
        "columns",
        "stewardship_fp.body",
        "GRANT UPDATE (body) ON public.stewardship_fp TO fp_one",
    ),
    (
        "constraints",
        "stewardship_fp.fp_check",
        "ALTER TABLE public.stewardship_fp DROP CONSTRAINT fp_check; "
        "ALTER TABLE public.stewardship_fp ADD CONSTRAINT fp_check CHECK (id > 1)",
    ),
    (
        "constraints",
        "stewardship_fp.fp_check",
        "ALTER TABLE public.stewardship_fp DROP CONSTRAINT fp_check; "
        "ALTER TABLE public.stewardship_fp ADD CONSTRAINT fp_check "
        "CHECK (id > 0) NOT VALID",
    ),
    (
        # What an interrupted pg_restore --disable-triggers leaves behind: the
        # table has no trigger of its own, only those that enforce the key.
        "constraints",
        "stewardship_fp.fp_parent",
        "ALTER TABLE public.stewardship_fp_parent DISABLE TRIGGER ALL",
    ),
    (
        "indexes",
        "fp_index",
        "DROP INDEX public.fp_index; "
        "CREATE INDEX fp_index ON public.stewardship_fp (id DESC)",
    ),
    (
        "indexes",
        "fp_index",
        # What a failed CREATE INDEX CONCURRENTLY leaves behind.
        "UPDATE pg_index SET indisvalid=false "
        "WHERE indexrelid='public.fp_index'::regclass",
    ),
    (
        "functions",
        "stewardship_fp_touch()",
        "CREATE OR REPLACE FUNCTION public.stewardship_fp_touch() RETURNS trigger "
        "LANGUAGE plpgsql AS 'BEGIN RETURN OLD; END'",
    ),
    (
        "functions",
        "stewardship_fp_touch()",
        f"ALTER FUNCTION {TOUCH} SECURITY DEFINER",
    ),
    (
        "functions",
        "stewardship_fp_touch()",
        f"ALTER FUNCTION {TOUCH} SET search_path=pg_catalog",
    ),
    (
        "functions",
        "stewardship_fp_touch()",
        f"REVOKE EXECUTE ON FUNCTION {TOUCH} FROM PUBLIC",
    ),
    (
        "triggers",
        "stewardship_fp.fp_trigger",
        "ALTER TABLE public.stewardship_fp DISABLE TRIGGER fp_trigger",
    ),
    (
        "policies",
        "stewardship_fp.fp_policy",
        "ALTER POLICY fp_policy ON public.stewardship_fp TO fp_one",
    ),
    (
        "policies",
        "stewardship_fp.fp_policy",
        "ALTER POLICY fp_policy ON public.stewardship_fp USING (id > 1)",
    ),
    (
        "policies",
        "stewardship_fp.fp_policy",
        "ALTER POLICY fp_policy ON public.stewardship_fp WITH CHECK (id > 1)",
    ),
    (
        "rules",
        "stewardship_fp.fp_rule",
        "ALTER TABLE public.stewardship_fp DISABLE RULE fp_rule",
    ),
]


@pytest.mark.parametrize("kind,name,statement", CHANGED)
def test_a_changed_object_is_named_and_no_other(base, kind, name, statement):
    """Each of these changes counts, and only against its own object."""
    run(statement)
    assert differences(base, document()) == [("changed", kind, name)]


# One right on each kind of object that has rights, and where it is stored.
RIGHTS = {
    "SELECT ON public.stewardship_fp": (
        "SELECT relacl::text FROM pg_class WHERE oid='public.stewardship_fp'::regclass"
    ),
    "USAGE ON SEQUENCE public.stewardship_fp_seq": (
        "SELECT relacl::text FROM pg_class "
        "WHERE oid='public.stewardship_fp_seq'::regclass"
    ),
    "SELECT (body) ON public.stewardship_fp": (
        "SELECT attacl::text FROM pg_attribute WHERE attname='body' "
        "AND attrelid='public.stewardship_fp'::regclass"
    ),
    f"EXECUTE ON FUNCTION {TOUCH}": (
        f"SELECT proacl::text FROM pg_proc WHERE oid='{TOUCH}'::regprocedure"
    ),
}


@pytest.mark.parametrize("right,stored", RIGHTS.items(), ids=range(len(RIGHTS)))
def test_the_order_of_grants_does_not_count(base, right, stored):
    """PostgreSQL stores the two orders differently; the file is the same."""
    seen = []
    for first, second in (("fp_one", "fp_two"), ("fp_two", "fp_one")):
        with undone():
            run(f"GRANT {right} TO {first}; GRANT {right} TO {second}")
            seen.append((scalar(stored), schema_fingerprint.render(document())))
    (one, granted), (other, reordered) = seen
    assert one != other
    assert granted == reordered
    assert len(differences(base, schema_fingerprint.parse(granted))) == 1


def test_who_granted_a_right_and_whether_it_may_be_passed_on_count(base):
    """The same grantee and privilege, yet each time another right."""
    right = "SELECT ON public.stewardship_fp"
    seen = {schema_fingerprint.render(base)}
    for grant in (
        f"GRANT {right} TO fp_two",
        f"GRANT {right} TO fp_two WITH GRANT OPTION",
        f"GRANT {right} TO fp_one WITH GRANT OPTION; SET LOCAL ROLE fp_one; "
        f"GRANT {right} TO fp_two; RESET ROLE",
        f"GRANT {right} TO fp_one WITH GRANT OPTION; GRANT {right} TO fp_two",
    ):
        with undone():
            run(grant)
            live = document()
            assert differences(base, live) == [("changed", "relations", TABLE)]
            seen.add(schema_fingerprint.render(live))
    assert len(seen) == 5


ORDERED = {
    "ALTER TABLE public.stewardship_fp SET ({})": (
        ("fillfactor=50", "autovacuum_enabled=off"),
        "SELECT reloptions::text FROM pg_class "
        "WHERE oid='public.stewardship_fp'::regclass",
    ),
    f"ALTER FUNCTION {TOUCH} SET {{}}": (
        ("search_path=pg_catalog", "lock_timeout='1s'"),
        f"SELECT proconfig::text FROM pg_proc WHERE oid='{TOUCH}'::regprocedure",
    ),
}


@pytest.mark.parametrize("statement", ORDERED, ids=["table", "function"])
def test_the_order_of_options_and_settings_does_not_count(base, statement):
    """PostgreSQL stores and prints them in the order they were set."""
    options, stored = ORDERED[statement]
    seen = []
    for order in (options, options[::-1]):
        with undone():
            run("; ".join(statement.format(option) for option in order))
            seen.append((scalar(stored), schema_fingerprint.render(document())))
    (one, first), (other, reordered) = seen
    assert one != other
    assert first == reordered
    assert len(differences(base, schema_fingerprint.parse(first))) == 1


@pytest.mark.parametrize("right", RIGHTS)
def test_a_grant_undone_equals_one_never_made(base, right):
    """PostgreSQL then keeps the default rights written out, not as NULL."""
    run(f"GRANT {right} TO fp_one; REVOKE {right} FROM fp_one")
    assert differences(base, document()) == []


def test_definitions_reloaded_from_their_own_text_compare_equal(base):
    """What a dump and reload does to a definition is no difference (HT-R-045).

    PostgreSQL prints each of these differently once its own text has been
    run again, which the test proves first.
    """
    table = "public.stewardship_fp"
    run(
        f"ALTER TABLE {table} ADD CONSTRAINT fp_kind CHECK (kind IN ('a','b,''c'));"
        f"CREATE INDEX fp_partial ON {table} (id) WHERE kind IN ('a','b');"
        f"CREATE POLICY fp_kinds ON {table} USING (kind IN ('a','b'));"
        f"CREATE TRIGGER fp_when BEFORE UPDATE ON {table} FOR EACH ROW "
        f"WHEN (NEW.kind IN ('a','b')) EXECUTE FUNCTION {TOUCH};"
        "CREATE VIEW public.stewardship_fp_union AS SELECT q.a, q.b, q.c FROM ("
        f"SELECT kind::text AS a, kind AS b, 1::bigint AS c FROM {table} "
        f"WHERE kind IN ('a','b') UNION ALL SELECT 'x', 'y', NULL) q"
    )

    def text(query):
        """The definition PostgreSQL prints for one object."""
        return scalar(f"SELECT {query}")

    constraint = (
        "(SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='fp_kind')"
    )
    policy = (
        "(SELECT pg_get_expr(polqual,polrelid) FROM pg_policy WHERE polname='fp_kinds')"
    )
    trigger = "(SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname='fp_when')"
    index = "pg_get_indexdef('public.fp_partial'::regclass)"
    view = "pg_get_viewdef('public.stewardship_fp_union'::regclass)"
    queries = (constraint, policy, trigger, index, view)
    before, first = document(), [text(query) for query in queries]
    run(
        f"ALTER TABLE {table} DROP CONSTRAINT fp_kind;"
        f"ALTER TABLE {table} ADD CONSTRAINT fp_kind {first[0]};"
        f"ALTER POLICY fp_kinds ON {table} USING ({first[1]});"
        f"DROP TRIGGER fp_when ON {table}; {first[2]};"
        f"DROP INDEX public.fp_partial; {first[3]};"
        "DROP VIEW public.stewardship_fp_union;"
        f"CREATE VIEW public.stewardship_fp_union AS {first[4]}"
    )
    reloaded = [text(query) for query in queries]
    assert all(old != new for old, new in zip(first, reloaded, strict=True))
    assert differences(before, document()) == []


def test_a_session_of_other_settings_reads_the_same(base):
    """A database or a login may set how PostgreSQL prints a definition."""
    run(
        "ALTER TABLE public.stewardship_fp "
        "ADD at timestamptz DEFAULT '2026-01-01 00:00:00+00', "
        "ADD span interval DEFAULT '1 day 2 hours', "
        "ADD ratio double precision DEFAULT 0.1::real"
    )
    expected = document()
    run(
        "SET LOCAL TimeZone='America/New_York'; SET LOCAL DateStyle='German';"
        "SET LOCAL IntervalStyle='iso_8601'; SET LOCAL search_path=pg_catalog;"
        "SET LOCAL quote_all_identifiers=on; SET LOCAL extra_float_digits=-5"
    )
    unpinned = schema_inventory.inventory(connection)
    assert unpinned["columns"] != expected["objects"]["columns"]
    assert differences(expected, document()) == []


def settings(**changes):
    """The test database as ``database_settings`` names a live one."""
    live = connection.settings_dict
    return {key: live[key] for key in ("HOST", "PORT", "NAME", "USER", "PASSWORD")} | {
        "OPTIONS": {"connect_timeout": 5, "sslmode": "disable"},
        **changes,
    }


@pytest.fixture
def reader():
    """A login with no rights but to read the applied migrations.

    Committed, since the command connects on its own, and dropped afterwards.
    """
    password = "disposable-test-only"
    with connection.cursor() as cursor:
        cursor.execute("DROP ROLE IF EXISTS fp_reader")
        cursor.execute(
            sql.SQL("CREATE ROLE fp_reader LOGIN NOINHERIT PASSWORD {}").format(
                sql.Literal(password)
            )
        )
        cursor.execute("GRANT SELECT ON public.django_migrations TO fp_reader")
    try:
        yield settings(USER="fp_reader", PASSWORD=password)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP OWNED BY fp_reader")
            cursor.execute("DROP ROLE fp_reader")


@pytest.mark.django_db(transaction=True)
def test_a_login_that_reads_only_the_migrations_sees_the_whole_schema(reader):
    """The catalogs hide nothing from it: its file is the superuser's."""
    by_superuser = schema_read.live_fingerprint(settings())
    by_reader = schema_read.live_fingerprint(reader)
    assert schema_fingerprint.render(by_reader) == schema_fingerprint.render(
        by_superuser
    )
    assert set(by_reader["objects"]) == set(schema_fingerprint.KIND_ORDER)
    # The real schema has no rule; every other kind has objects.
    assert {kind for kind, named in by_reader["objects"].items() if not named} == {
        "rules"
    }
    release = scalar("SHOW server_version").split()[0]
    assert {key: by_reader[key] for key in schema_fingerprint.HEADER} == {
        "format": "parishkit-schema-fingerprint",
        "format_version": schema_fingerprint.FORMAT_VERSION,
        "product": "stewardship",
        "release": VERSION,
        "engine": "postgresql",
        "engine_version": release,
    }
    with connection.cursor() as cursor:
        cursor.execute("REVOKE SELECT ON public.django_migrations FROM fp_reader")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        schema_read.live_fingerprint(reader)


@pytest.mark.django_db(transaction=True)
def test_a_stored_setting_that_switches_triggers_off_is_refused(reader):
    """It changes no definition, so a comparison alone would say "equal"."""
    setting = "ALTER ROLE fp_reader SET session_replication_role"
    run(f"{setting}=origin")
    schema_read.live_fingerprint(settings())
    run(f"{setting}=replica")
    with pytest.raises(schema_read.SchemaReadRefused, match="replication_role"):
        schema_read.live_fingerprint(settings())


@pytest.mark.django_db(transaction=True)
def test_the_read_cannot_write_and_is_one_transaction(monkeypatch):
    """PostgreSQL itself refuses a write, even a superuser's."""

    def isolation(live):
        """Report the transaction's kind where the objects would be."""
        row = live.execute(
            "SELECT current_setting('transaction_read_only'),"
            "current_setting('transaction_isolation'),"
            "current_setting('transaction_timeout')"
        ).fetchone()
        return list(row)

    monkeypatch.setattr(schema_read, "read_objects", isolation)
    read = schema_read.live_fingerprint(settings())
    assert read["objects"] == ["on", "repeatable read", "2min"]
    monkeypatch.setattr(
        schema_read,
        "read_objects",
        lambda live: live.execute("CREATE TABLE public.stewardship_fp ()"),
    )
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        schema_read.live_fingerprint(settings())


@pytest.mark.django_db(transaction=True)
def test_a_read_past_its_limit_is_ended_and_logged(monkeypatch, capsys):
    """The line names the limit and the time it ran (the timeout rule)."""
    logged = []
    monkeypatch.setattr(
        schema_read, "emit", lambda event, **facts: logged.append((event, facts))
    )
    monkeypatch.setattr(
        schema_read, "read_objects", lambda live: live.execute("SELECT pg_sleep(30)")
    )
    with pytest.raises(schema_read.SchemaReadRefused, match="too long"):
        schema_read.live_fingerprint(settings(), seconds=1)
    ((event, facts),) = logged
    assert event is observability.Event.TASK_TIMED_OUT
    assert facts["timeout"] in observability.TIMEOUT_LIMITS
    assert facts["limit_seconds"] == 1 and 1 <= facts["elapsed_seconds"] < 30


def test_the_file_holds_names_and_digests_only(base):
    """No definition, default, right or login is in it, only their digests."""
    run("GRANT SELECT ON public.stewardship_fp TO fp_one")
    text = schema_fingerprint.render(document())
    assert '"stewardship_fp.body":' in text
    owner = connection.settings_dict["USER"]
    for private in ("BEGIN RETURN NEW", "id > 0", "fp_one", owner):
        assert private not in text
