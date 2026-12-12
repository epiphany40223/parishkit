"""Give a test its own copy of a prepared PostgreSQL test database (#2742).

Some fixtures spend 12 to 22 s in CI building the same state (a fully
confirmed campaign) for every test that uses them. Sharing those rows
between tests is ruled out: every such test commits and changes them. This
helper instead copies the database. The first test to need a state builds
it as today, then ``freeze`` snapshots the test database with
``CREATE DATABASE ... TEMPLATE``. A later test's ``restore`` replaces the
test database with a fresh copy of that snapshot under the same name, so
Django's settings never change and each test still owns every row it sees.
A copy takes about 0.05 s against a 38 MB database.

The rules, from the design study on #2742:

* **Nothing ever connects to a snapshot.** PostgreSQL refuses to copy a
  database while another session uses it, and to drop one with sessions
  unless forced. Before each copy this closes Django's connections and
  requires zero other backends on the test database. When any remain, the
  caller builds normally and one ``Test database:`` line says why. No drop
  here is ever forced: a lingering connection is a bug to report, not a
  session to kill.
* **A snapshot carries no test-role grants.** Roles are cluster-wide, so a
  grant inside a snapshot would tie it to one test's role. Fixtures that
  create a live role record its grants in ``LIVE_ROLES``; ``freeze``
  revokes them before the copy and grants them back after it, and
  ``restore`` grants them to the current test's own fresh role. A dry run
  in a rolled-back transaction first proves the re-grant gives back exactly
  what each role held. Any other non-superuser role the database refers to
  (``pg_shdepend``: grants, ownership, policies, default privileges, large
  objects, the database's own access list) means no snapshot.
* **Database-level state is not copied.** ``CREATE DATABASE ... TEMPLATE``
  does not copy the database's access list, comment or ``ALTER DATABASE
  ... SET`` settings, and a restore's swap loses them. A database with any
  of those, or with default privileges, builds normally.
* **Session state is not copied either.** Closing Django's connections
  silently drops a SET ROLE or SET SESSION AUTHORIZATION, a setting changed
  for the session (``set_config(..., false)``), session advisory locks,
  temporary tables and LISTEN registrations. A session holding any of them
  builds normally.
* **A snapshot replaces only what its build started from.** A restore
  throws away every row the test committed before it, and a snapshot keeps
  every row its builder committed before building. So each snapshot records
  the row count of every table as the building test's first snapshot call
  found them (its baseline), and a restore needs the same counts now. A
  level built on top of another snapshot also restores where a test holds
  that same snapshot, unchanged since it was restored. The keyed build must
  therefore cover everything the test committed so far: fixtures that write
  rows belong inside the build.
* **A snapshot has an age limit** (``TTL_ENV``, default ten minutes), well
  under the 30 min stale-refresh and 60 min Admin idle limits, so copied
  timestamps never look stale. An older snapshot is dropped and rebuilt.
* **Keys are explicit.** A key names one build with fixed inputs. A build
  input that a wrapper fixture patched (a ``Pin`` that no longer holds its
  module original) means a normal build, never a snapshot.
* **One switch turns it off.** ``PARISHKIT_DB_SNAPSHOTS=0`` always builds,
  as an escape hatch and for comparing results with and without copies.
* **Every use is recorded for the test map.** A restoring test never runs
  the setup code its snapshot holds, so coverage credits that code only to
  the test that built it. In a CI partition (``--ci-evidence``) each freeze
  and restore that succeeds appends its key and test phase to
  ``quality_select``'s ``SNAPSHOT_USE`` file, which the CI runner creates
  beside the evidence, and the map credits the builder's files to every
  test that restored the snapshot. A fallback build records nothing, and a
  baseline run never uses snapshots.

Every failure before the test database is replaced falls back to a normal
build. A failure after it (granting roles back, copying files) fails the
test instead, because the database then holds the snapshot's rows and a
normal build on top of them would not be a normal build.
"""

import copy
import hashlib
import json
import os
import secrets
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from parishkit.stewardship.quality_select import SNAPSHOT_USE

from .role_grants import grant_runtime

SWITCH_ENV = "PARISHKIT_DB_SNAPSHOTS"
TTL_ENV = "PARISHKIT_DB_SNAPSHOT_TTL"
DEFAULT_TTL = 600.0
# Copied timestamps must never look stale: the stale-refresh limit is 30 min.
MAX_TTL = 1200.0
PREFIX = "pkt_snap_"
# Django connects to this database for CREATE/DROP DATABASE too
# (DatabaseCreation._nodb_cursor); it exists in every initdb cluster.
MAINTENANCE = "postgres"
# Every maintenance call has a limit (PS-R-012). A copy of the 38 MB test
# database takes about 0.05 s; nothing it does should wait on a lock.
CONNECT_TIMEOUT = 5
MAINTENANCE_OPTIONS = "-c statement_timeout=120s -c lock_timeout=30s"
# A closed client connection's server backend exits a moment later, so a
# check right after closing can still see it. Wait this long for it to go.
SETTLE_SECONDS = 2.0
SETTLE_POLL = 0.02
# pytest's phase names (PYTEST_CURRENT_TEST) and pytest-cov's coverage
# context suffix for each, which the test map matches recorded uses against.
PHASES = {"setup": "setup", "call": "run", "teardown": "teardown"}
# The session's one Snapshots, shared by every module's ``db_snapshots``.
SESSION_SNAPSHOTS = pytest.StashKey()

# Other sessions on a database. PostgreSQL itself waits out and signals
# autovacuum workers when copying a database, so they are not counted.
OTHER_BACKENDS = """
SELECT coalesce(nullif(application_name, ''), backend_type)
  FROM pg_stat_activity
 WHERE datname = %s AND pid <> pg_backend_pid()
   AND backend_type <> 'autovacuum worker'
"""

# Every non-superuser role the current (test) database refers to, from
# pg_shdepend: grants, ownership, policies, default privileges and large
# objects inside it (its dbid), plus grants on and ownership of the database
# itself (dbid 0). ``shared`` marks the latter, which live on the database's
# own row and so are lost when a copy replaces it. Superusers are left out:
# the settings user owns the schema and creates every copy.
ROLE_REFERENCES = """
SELECT DISTINCT r.rolname, d.dbid = 0
  FROM pg_shdepend d JOIN pg_roles r ON r.oid = d.refobjid
 WHERE d.refclassid = 'pg_authid'::regclass AND NOT r.rolsuper
   AND (d.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
        OR (d.dbid = 0 AND d.classid = 'pg_database'::regclass
            AND d.objid = (SELECT oid FROM pg_database
                            WHERE datname = current_database())))
"""

# Database-level state that CREATE DATABASE ... TEMPLATE does not copy (it
# belongs to the database's own row, or to shared catalogs keyed by its
# OID), plus default privileges, which no fixture should snapshot. Each
# column is a reason to build normally. An access list equal to the default
# (as a fixture leaves it after REVOKE ALL ... FROM PUBLIC and granting the
# defaults back) is not a difference.
DATABASE_STATE = """
SELECT
  (SELECT array_agg(a::text ORDER BY a::text)
     FROM unnest(coalesce(d.datacl, acldefault('d', d.datdba))) a)
  IS DISTINCT FROM
  (SELECT array_agg(a::text ORDER BY a::text)
     FROM unnest(acldefault('d', d.datdba)) a),
  d.datdba <> (SELECT oid FROM pg_roles WHERE rolname = current_user),
  EXISTS (SELECT 1 FROM pg_db_role_setting s WHERE s.setdatabase = d.oid),
  EXISTS (SELECT 1 FROM pg_shdescription c
           WHERE c.classoid = 'pg_database'::regclass AND c.objoid = d.oid),
  EXISTS (SELECT 1 FROM pg_default_acl),
  d.datconnlimit <> -1,
  NOT d.datallowconn
  FROM pg_database d WHERE d.datname = current_database()
"""
DATABASE_STATE_REASONS = (
    "the database's access list is not the default",
    "the database is owned by another role",
    "the database has ALTER DATABASE/ROLE ... SET settings",
    "the database has a comment",
    "the database has default privileges",
    "the database has a connection limit",
    "the database does not allow connections",
)

# Session state that closing Django's connections drops: settings changed
# for the session (compared by value with a fresh connection's, see
# ``_fresh_settings``), advisory locks, temporary relations and LISTEN
# registrations. A setting set back to its reset value is no difference.
SESSION_SETTINGS = """
SELECT name, setting FROM pg_settings
 WHERE source = 'session' AND setting IS DISTINCT FROM reset_val
"""
SESSION_STATE = """
SELECT
  EXISTS (SELECT 1 FROM pg_locks
           WHERE locktype = 'advisory' AND pid = pg_backend_pid()),
  EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = pg_my_temp_schema()),
  EXISTS (SELECT 1 FROM pg_listening_channels())
"""
SESSION_STATE_REASONS = (
    "the session holds advisory locks",
    "the session has temporary tables",
    "the session is listening on a channel",
)

# The row count of every table outside the system schemas, in one statement
# (query_to_xml counts a table by name without creating a function, which
# would change the catalog). The count query's text is a parameter, so no
# percent sign in this text needs escaping. On the near-empty database a
# test starts with this takes a few milliseconds.
ROW_COUNTS = """
SELECT n.nspname || '.' || c.relname,
       (xpath('/row/n/text()',
              query_to_xml(format(%s, n.nspname, c.relname), false, true, '')
       ))[1]::text::bigint
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind = 'r' AND c.relpersistence = 'p'
   AND n.nspname <> 'information_schema'
   AND NOT starts_with(n.nspname, 'pg_')
"""
COUNT_ROWS = "SELECT count(*) AS n FROM %I.%I"

# Every privilege one role holds in the current database, by object name
# (not OID), so the same grants compare equal across copies and re-creates.
PRIVILEGES = """
WITH acl (kind, object, acl) AS (
  SELECT 'relation', c.oid::regclass::text, c.relacl FROM pg_class c
   WHERE c.relacl IS NOT NULL
  UNION ALL SELECT 'column', a.attrelid::regclass::text || '.' || a.attname,
                   a.attacl
    FROM pg_attribute a WHERE a.attacl IS NOT NULL
  UNION ALL SELECT 'routine', p.oid::regprocedure::text, p.proacl FROM pg_proc p
   WHERE p.proacl IS NOT NULL
  UNION ALL SELECT 'type', t.oid::regtype::text, t.typacl FROM pg_type t
   WHERE t.typacl IS NOT NULL
  UNION ALL SELECT 'schema', n.nspname::text, n.nspacl FROM pg_namespace n
   WHERE n.nspacl IS NOT NULL
  UNION ALL SELECT 'database', d.datname::text, d.datacl FROM pg_database d
   WHERE d.datname = current_database() AND d.datacl IS NOT NULL
)
SELECT kind, object, e.privilege_type, e.is_grantable
  FROM acl CROSS JOIN LATERAL aclexplode(acl.acl) e
 WHERE e.grantee = (SELECT oid FROM pg_roles WHERE rolname = %s)
 ORDER BY 1, 2, 3, 4
"""

# A query that generates the statements revoking everything
# role_grants.grant_runtime can grant (tables, sequences, columns and
# routines in public, and the schema itself) from one role, one per object
# the role holds a privilege on. Only those
# objects: REVOKE on an object whose access list is NULL (the built-in
# default) stores that default explicitly, even when there was nothing to
# revoke. A bulk "REVOKE ALL ON ALL ROUTINES IN SCHEMA public" did that to
# every function, and a frozen migration file run again later (as
# test_users_swap_postgresql does) then failed its check that a new
# function's NULL access list matches its twin's (#2831). Columns are
# revoked one by one, so a column-only grant leaves its table's list alone.
# The object names come from regclass/regprocedure output and %I, both
# already quoted for SQL.
REVOKE = """
WITH r AS (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
SELECT format('REVOKE ALL ON %%s %%s FROM %%I',
              CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END,
              c.oid::regclass, %(role)s)
  FROM pg_class c
 WHERE c.relnamespace = 'public'::regnamespace
   AND EXISTS (SELECT 1 FROM aclexplode(c.relacl) e, r WHERE e.grantee = r.oid)
UNION ALL
SELECT format('REVOKE ALL (%%I) ON TABLE %%s FROM %%I',
              a.attname, a.attrelid::regclass, %(role)s)
  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
 WHERE c.relnamespace = 'public'::regnamespace
   AND EXISTS (SELECT 1 FROM aclexplode(a.attacl) e, r WHERE e.grantee = r.oid)
UNION ALL
SELECT format('REVOKE ALL ON ROUTINE %%s FROM %%I', p.oid::regprocedure, %(role)s)
  FROM pg_proc p
 WHERE p.pronamespace = 'public'::regnamespace
   AND EXISTS (SELECT 1 FROM aclexplode(p.proacl) e, r WHERE e.grantee = r.oid)
UNION ALL
SELECT format('REVOKE ALL ON SCHEMA public FROM %%I', %(role)s)
  FROM pg_namespace n
 WHERE n.nspname = 'public'
   AND EXISTS (SELECT 1 FROM aclexplode(n.nspacl) e, r WHERE e.grantee = r.oid)
"""


# The process-wide caches and log throttles in src keyed by database IDs,
# as (module, attribute). Every copy of a snapshot repeats the same IDs, so
# a value one test left could answer the next test's lookup; ``restore``
# empties them. A module not yet imported has nothing to clear.
ID_CACHES = (
    ("parishkit.stewardship.reports.source_form", "_cache"),
    ("parishkit.stewardship.accounts.families_choice", "_CACHE"),
    ("parishkit.stewardship.credential_runtime", "_overdue_alerted"),
    ("parishkit.stewardship.accounts.integration_selection", "_alerted"),
)


def clear_id_caches():
    """Empty every ``ID_CACHES`` entry that is already imported."""
    for module, attribute in ID_CACHES:
        if module in sys.modules:
            getattr(sys.modules[module], attribute).clear()


class Fallback(Exception):
    """A reason to build normally instead of using a snapshot."""


@dataclass(frozen=True)
class Pin:
    """A build input a key assumes is the module original.

    ``expected`` is captured at import time, before any test patches
    ``owner.name``. A wrapper fixture that patches the input changes what
    the build produces, so the key no longer describes it.
    """

    owner: object
    name: str
    expected: object

    def patched(self):
        """Whether ``owner.name`` is no longer the expected object."""
        return getattr(self.owner, self.name) is not self.expected


# The patches the Stewardship conftest's autouse fixtures make in every test
# (``_close_family_mail_sessions``, ``_connection_reuse_off``), which are
# no build input.
AUTOUSE_PATCHES = frozenset(
    {
        "parishkit.stewardship.family_delivery_process.FamilyMailSession.__init__",
        "parishkit.stewardship.jobs.connection_reuse._enabled",
    }
)


def _owner(target):
    """A patched object's dotted name: a module's, or a class's qualified one."""
    if hasattr(target, "__qualname__"):
        return f"{target.__module__}.{target.__qualname__}"
    return getattr(target, "__name__", type(target).__name__)


def applied_patches(monkeypatch, settings, since=(0, 0, 0)):
    """What ``monkeypatch`` and pytest-django's ``settings`` have changed.

    Returns ``(marks, changes)``. ``marks`` counts every change so far; pass
    it back as ``since`` to see only later ones. ``changes`` are the changes
    after ``since`` as sorted unique text: ``owner.attribute`` for a
    setattr, ``[key]`` for a setitem or setenv, and ``settings.NAME=value``
    for a setting. Values are compared only for settings: patched-in
    callables are new objects in every test. This reads the two fixtures'
    private undo lists, which is all they offer.
    """
    setattrs, setitems = monkeypatch._setattr, monkeypatch._setitem
    overrides = settings._to_restore
    changes = {f"{_owner(target)}.{name}" for target, name, _ in setattrs[since[0] :]}
    changes |= {f"[{name}]" for _, name, _ in setitems[since[1] :]}
    changes |= {
        f"settings.{name}={value!r}"
        for override in overrides[since[2] :]
        for name, value in override.options.items()
    }
    return (len(setattrs), len(setitems), len(overrides)), sorted(changes)


def earlier_patches(monkeypatch, settings):
    """The patches made before a fixture started, other than the autouse ones.

    A wrapper fixture that patches anything before requesting a converted
    fixture may have changed what it builds, and a key cannot name an
    input nobody listed. The converted fixture then builds normally, like
    a patched ``Pin``, which catches only the inputs a key lists.
    """
    _, changes = applied_patches(monkeypatch, settings)
    return [change for change in changes if change not in AUTOUSE_PATCHES]


def definition_key(base, request, names):
    """``base`` plus a digest of the definitions ``names`` resolve to here.

    Fixture names resolve per test module, so a module that defines its own
    version of a fixture the build uses would otherwise restore a snapshot
    built with another module's version. Keyed by definition, each version
    gets its own snapshot. Reads pytest's private fixture manager, which is
    the only way to ask which definition a name resolves to.
    """
    found = []
    for name in names:
        definitions = request._fixturemanager.getfixturedefs(name, request.node)
        func = definitions[-1].func if definitions else None
        where = "missing" if func is None else f"{func.__module__}.{func.__qualname__}"
        found.append(f"{name}={where}")
    digest = hashlib.sha256("\n".join(found).encode()).hexdigest()[:12]
    return f"{base}@{digest}"


# One test's ``Chain``, in its item's stash.
CHAIN = pytest.StashKey()


@dataclass
class Chain:
    """One test's progress through fixtures that snapshot on top of each other.

    A chained fixture builds on the one below it (``ready_links`` on
    ``ready_cleanup``, a confirmed campaign on ``ready_links``) and requests
    it first, so the bottom one runs first. Each level above names itself
    in ``wanted`` (outermost first) before requesting the one below, so the
    bottom level can restore the highest snapshot that already exists; it
    sets ``restored`` to that level, and the levels up to it replay their
    Python state from its recipe instead of building.

    ``ran`` says the bottom level has run for this test: a level that finds
    it already true did not start the chain and must build without a
    snapshot. ``usable`` says the bottom level ran with exactly the inputs
    its key names, so the levels above may snapshot too; ``keys`` maps each
    level to its snapshot key, which the bottom level works out for all of
    them. ``recipe`` is the latest level's recipe, which the next level
    extends; ``live`` holds objects whose state at a later freeze the next
    recipe must record.
    """

    wanted: list = field(default_factory=list)
    ran: bool = False
    usable: bool = False
    keys: dict = field(default_factory=dict)
    restored: str | None = None
    recipe: dict | None = None
    live: dict = field(default_factory=dict)

    def replays(self, level):
        """Whether ``level`` replays from the restored recipe rather than building."""
        return self.restored is not None and self.wanted.index(
            self.restored
        ) <= self.wanted.index(level)


def chain(node):
    """The ``Chain`` of the test ``node``, created on first use."""
    return node.stash.setdefault(CHAIN, Chain())


class LiveRoles:
    """The live test roles and the grants each fixture gave them.

    A fixture that creates a role and grants it runtime privileges records
    the same arguments it passed to ``grant_runtime`` and forgets the role
    when it drops it, so a snapshot can be taken without them and a restore
    can grant them to the test's own role again.
    """

    def __init__(self):
        """Start with no live roles."""
        self.grants = {}

    def record(self, role, tables, columns, functions=()):
        """Remember ``role``'s ``grant_runtime`` arguments."""
        self.grants[role] = (tables, columns, tuple(functions))

    def forget(self, role):
        """Drop ``role`` from the registry, if it is there."""
        self.grants.pop(role, None)


LIVE_ROLES = LiveRoles()


@dataclass
class Snapshot:
    """One frozen state: its database, when it was taken and what it holds.

    ``recipe`` is whatever the builder needs to rebuild its Python objects
    (IDs, session keys, tokens); ``files`` is a copy of the files the build
    wrote, or None. ``baseline`` is the row counts the building test started
    from (see ``Snapshots._rows``); ``parent`` is ``(key, created)`` of the
    snapshot that test's database held when this build began, or None.
    """

    key: str
    database: str
    created: float
    recipe: object = None
    files: Path | None = None
    baseline: dict | None = None
    parent: tuple | None = None


def _identifier(name):
    """Quote one database name for DDL."""
    return sql.Identifier(name)


def _ttl(text):
    """``TTL_ENV``'s value in seconds: a finite number in (0, ``MAX_TTL``]."""
    try:
        ttl = float(text)
    except ValueError:
        ttl = float("nan")
    # NaN fails both comparisons, and infinity the upper bound.
    if not 0 < ttl <= MAX_TTL:
        raise ValueError(
            f"{TTL_ENV} must be a number of seconds above 0 and at most "
            f"{MAX_TTL:.0f}, not {text!r}"
        )
    return ttl


def _differences(baseline, now):
    """The tables whose row counts differ, as ``name: before -> now`` text."""
    names = sorted(
        name
        for name in baseline.keys() | now.keys()
        if baseline.get(name, 0) != now.get(name, 0)
    )
    shown = [
        f"{name}: {baseline.get(name, 0)} -> {now.get(name, 0)}" for name in names[:3]
    ]
    if len(names) > 3:
        shown.append(f"{len(names) - 3} more")
    return ", ".join(shown)


def current_context(environ):
    """The coverage context of the running test phase: ``<nodeid>|<phase>``.

    Read from ``PYTEST_CURRENT_TEST`` (``<nodeid> (<phase>)``). When it is
    missing or unexpected the result names no known test, which makes the
    test map refuse the record and run the whole group: never fewer tests.
    """
    node, _, phase = environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")
    phase = phase.removesuffix(")")
    return f"{node}|{PHASES.get(phase, phase)}"


class Snapshots:
    """The snapshots of one pytest session, by key.

    ``say`` reports one line per build, restore or fallback. ``directory``
    holds copies of built files. ``usage``, when given, is the file each
    freeze and restore appends a ``SNAPSHOT_USE`` record to. ``environ``,
    ``clock`` and ``pause`` are injectable so the switch, the age limit, the
    settle wait and the recorded test are testable.
    """

    # The tags of every instance in this process that has not swept, which
    # a leftover sweep must not drop.
    tags = set()

    def __init__(
        self,
        say,
        directory=None,
        *,
        usage=None,
        environ=None,
        clock=time.monotonic,
        pause=time.sleep,
        roles=LIVE_ROLES,
    ):
        """Read the switch and the age limit; name this session's snapshots."""
        environ = os.environ if environ is None else environ
        self.enabled = environ.get(SWITCH_ENV, "1") != "0"
        self.ttl = _ttl(environ.get(TTL_ENV, DEFAULT_TTL))
        self.say = say
        self.directory = None if directory is None else Path(directory)
        self.usage = None if usage is None else Path(usage)
        self.environ = environ
        self.clock = clock
        self.pause = pause
        self.roles = roles
        # Session-unique, so a session never drops another's snapshots.
        self.tag = secrets.token_hex(4)
        self.tags.add(self.tag)
        self.snapshots = {}
        # (test, row counts) at the running test's first snapshot call.
        self.started = None
        # (test, key, created, row counts) of the snapshot the running
        # test's database last became, by a restore or a freeze.
        self.holding = None
        # The session settings a fresh Django connection has; read once.
        self.fresh = None

    # -- names and connections ------------------------------------------------

    def name(self, key):
        """The snapshot database for ``key``: short, unique, always quoted."""
        if not isinstance(key, str) or not key:
            raise TypeError("A snapshot key is a non-empty string")
        digest = hashlib.sha256(key.encode()).hexdigest()[:16]
        return f"{PREFIX}{self.tag}_{digest}"

    def _settings(self):
        """Django's settings for the database the tests use now."""
        from django.db import connections

        return connections["default"].settings_dict

    def _database(self):
        """The test database's name, refusing anything not Django's test copy.

        ``restore`` drops this database, so it must be the disposable one
        pytest-django created, never the configured database itself.
        """
        settings = self._settings()
        name = settings["NAME"]
        if name != settings["TEST"]["NAME"] or not name.startswith("test_"):
            raise Fallback(f"{name!r} is not the disposable test database")
        return name

    def _maintenance(self):
        """An autocommit connection to the maintenance database.

        Its statement and lock timeouts bound every copy, drop and rename.
        """
        settings = self._settings()
        return psycopg.connect(
            host=settings["HOST"],
            port=int(settings["PORT"]),
            dbname=MAINTENANCE,
            user=settings["USER"],
            password=settings["PASSWORD"],
            connect_timeout=CONNECT_TIMEOUT,
            options=MAINTENANCE_OPTIONS,
            autocommit=True,
        )

    def _quiet(self, maintenance, database):
        """Close Django's connections and wait for no other backend on ``database``.

        Gives up after ``SETTLE_SECONDS`` with the remaining sessions'
        names. Never terminates a session.
        """
        from django.db import connections

        if any(connection.in_atomic_block for connection in connections.all()):
            raise Fallback("a transaction is open on the test database")
        connections.close_all()
        deadline = self.clock() + SETTLE_SECONDS
        while True:
            rows = maintenance.execute(OTHER_BACKENDS, [database]).fetchall()
            if not rows:
                return
            if self.clock() >= deadline:
                names = ", ".join(sorted({row[0] for row in rows}))
                raise Fallback(
                    f"{len(rows)} other connection(s) to {database} after "
                    f"{SETTLE_SECONDS:.0f}s ({names})"
                )
            self.pause(SETTLE_POLL)

    # -- checks ---------------------------------------------------------------

    def _fresh_settings(self):
        """The session settings a fresh Django connection makes, read once.

        Django sets some on connecting (the time zone), and those are no
        state a test made. Opened and closed here, before any ``_quiet``,
        which waits for its backend to go.
        """
        if self.fresh is None:
            from django.db import connections

            current = connections["default"]
            fresh = type(current)(dict(current.settings_dict))
            try:
                with fresh.cursor() as cursor:
                    cursor.execute(SESSION_SETTINGS)
                    self.fresh = set(cursor.fetchall())
            finally:
                fresh.close()
        return self.fresh

    def _check_session(self):
        """Refuse unless the session is plainly the settings user, holding nothing.

        Every copy closes Django's connections, which would silently drop a
        SET ROLE or SET SESSION AUTHORIZATION, session settings, advisory
        locks, temporary tables or LISTEN registrations the test relies on.
        """
        from django.db import connection

        fresh = self._fresh_settings()
        with connection.cursor() as cursor:
            cursor.execute("SELECT session_user, current_user")
            session, current = cursor.fetchone()
            cursor.execute(SESSION_SETTINGS)
            changed = sorted(name for name, value in set(cursor.fetchall()) - fresh)
            cursor.execute(SESSION_STATE)
            found = cursor.fetchone()
        expected = self._settings()["USER"]
        if session != expected or current != expected:
            raise Fallback(
                f"the session runs as {session!r}/{current!r}, not {expected!r}"
            )
        reasons = [
            text for text, hit in zip(SESSION_STATE_REASONS, found, strict=True) if hit
        ]
        if changed:
            reasons.insert(0, f"the session changed settings: {', '.join(changed)}")
        if reasons:
            raise Fallback("; ".join(reasons))

    # -- the baseline ---------------------------------------------------------

    def _rows(self):
        """The test database's non-zero row counts, by schema-qualified table."""
        from django.db import connection, transaction

        # A savepoint, so a failed count (under SET ROLE) cannot abort a
        # transaction the caller has open.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(ROW_COUNTS, [COUNT_ROWS])
            return {name: count for name, count in cursor.fetchall() if count}

    def _test(self):
        """The running test's node ID, or '' outside a test."""
        return self.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0]

    def _baseline(self, now=None):
        """The row counts at the running test's first snapshot call.

        ``now``, the counts just read, becomes the baseline when this is the
        test's first call; otherwise the counts are read here. A freeze
        records this baseline, so a snapshot above a restored one (a chain
        of levels in one test) keeps the baseline both builds started from.
        """
        test = self._test()
        if self.started is None or self.started[0] != test:
            self.started = (test, self._rows() if now is None else now)
        return self.started[1]

    def _hold(self, snapshot):
        """Record that the running test's database now holds ``snapshot``.

        With the row counts it holds right now, so a later restore in the
        same test can tell whether anything was committed on top of it.
        """
        self.holding = (self._test(), snapshot.key, snapshot.created, self._rows())

    def _parent(self):
        """The snapshot the running test holds, as ``(key, created)``, or None."""
        if self.holding is None or self.holding[0] != self._test():
            return None
        return self.holding[1:3]

    def _check_baseline(self, snapshot, now):
        """Refuse a restore over rows the snapshot's build did not start from.

        ``now`` is the test database's row counts. A restore would silently
        drop rows the test committed before it, or bring in rows the builder
        committed before building. Counts cannot tell rows apart that differ
        only in content; the guides' rule (fixtures that write rows belong
        inside the build) covers that.

        A level frozen on top of another snapshot (its ``parent``) also
        restores over that same snapshot, unchanged since this test
        restored or froze it: the build started from exactly those rows.
        """
        if now is None:
            raise Fallback("the test database's rows could not be counted")
        if (
            snapshot.parent is not None
            and snapshot.parent == self._parent()
            and now == self.holding[3]
        ):
            return
        if now != snapshot.baseline:
            raise Fallback(
                "the test database's rows differ from the snapshot's start "
                f"({_differences(snapshot.baseline, now)})"
            )

    def _check_database(self, allowed):
        """Refuse database state a copy would lose or must not carry.

        ``allowed`` are the roles whose references inside the database the
        caller handles itself (the registered live roles). A reference to
        any other non-superuser role, or any role reference on the database
        itself, is refused: a snapshot would tie it to a role that a later
        test drops, or a replacing copy would silently lose it.
        """
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(DATABASE_STATE)
            found = cursor.fetchone()
            cursor.execute(ROLE_REFERENCES)
            others = sorted(
                {
                    name
                    for name, shared in cursor.fetchall()
                    if shared or name not in allowed
                }
            )
        reasons = [
            text for text, hit in zip(DATABASE_STATE_REASONS, found, strict=True) if hit
        ]
        if others:
            reasons.append(f"other role(s) in the database: {', '.join(others)}")
        if reasons:
            raise Fallback("; ".join(reasons))

    # -- roles ----------------------------------------------------------------

    def _privileges(self, roles):
        """Every privilege each role in ``roles`` holds, by object name."""
        from django.db import connection

        with connection.cursor() as cursor:
            held = {}
            for role in roles:
                cursor.execute(PRIVILEGES, [role])
                held[role] = cursor.fetchall()
        return held

    def _revoke(self, roles):
        """Revoke everything ``grant_runtime`` can grant from each of ``roles``.

        Only on the objects each role holds a privilege on (see ``REVOKE``),
        so every other access list stays exactly as it was.
        """
        from django.db import connection

        with connection.cursor() as cursor:
            for role in roles:
                cursor.execute(REVOKE, {"role": role})
                for (statement,) in cursor.fetchall():
                    cursor.execute(statement)

    def _try_roles(self):
        """Prove, then roll back, that revoking and re-granting is exact.

        In one rolled-back transaction this revokes every live role's
        grants, requires that the database then refers to no non-superuser
        role at all, grants the recorded privileges back and requires each
        role to hold exactly what it held before. A fixture that granted
        more than it recorded, or a live role that owns an object, therefore
        means a normal build before anything is committed. Returns the privileges
        each role holds now, for the check after the real re-grant.
        """
        from django.db import transaction

        before = self._privileges(self.roles.grants)
        if not before:
            return before
        with transaction.atomic():
            self._revoke(self.roles.grants)
            self._check_database(allowed=set())
            self._grant(self.roles.grants)
            after = self._privileges(self.roles.grants)
            transaction.set_rollback(True)
        changed = sorted(role for role in before if before[role] != after[role])
        if changed:
            raise Fallback(f"re-granting changes the grants of {', '.join(changed)}")
        return before

    def _granted_back(self, before):
        """Fail the test unless every live role holds what it held ``before``.

        Runs after the real re-grant, when falling back is no longer
        possible; ``_try_roles`` makes this a should-never-happen check.
        """
        after = self._privileges(before)
        changed = sorted(role for role in before if before[role] != after[role])
        if changed:
            raise AssertionError(
                f"Test database: snapshot re-grant changed {', '.join(changed)}"
            )

    def _grant(self, roles):
        """Grant each role in ``roles`` its recorded privileges."""
        from django.db import connection

        with connection.cursor() as cursor:
            for role, (tables, columns, functions) in roles.items():
                grant_runtime(cursor, role, tables, columns, functions)

    # -- files ----------------------------------------------------------------

    @staticmethod
    def _check_files(snapshot, files):
        """Refuse a restore whose files cannot replace the target exactly.

        The snapshot and the test must agree on whether there are files,
        and the target must be absent or empty, so restoring copies exactly
        the build's files and nothing a test left there before.
        """
        if (snapshot.files is None) != (files is None):
            raise Fallback(
                "the snapshot has files and this test has none"
                if files is None
                else "this test has files and the snapshot has none"
            )
        if files is not None and Path(files).exists() and any(Path(files).iterdir()):
            raise Fallback(f"{files} is not empty")

    def _keep(self, key, files):
        """Copy the build's files beside the snapshot; None when there are none."""
        if files is None:
            return None
        if self.directory is None:
            raise Fallback("files to keep, but no snapshot directory")
        target = self.directory / self.name(key)
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(files, target, symlinks=True)
        return target

    # -- the operations -------------------------------------------------------

    def freeze(self, key, *, recipe=None, files=None):
        """Snapshot the test database as ``key``; None (and a line) if not.

        Run right after a build, on the test database the build left. The
        live roles' grants are revoked for the copy and always granted back,
        so the building test continues exactly as it would have. ``recipe``
        is stored as a deep copy, so the building test may change its own.
        """
        if not self.enabled:
            return None
        started = self.clock()
        revoked = {}
        before = {}
        snapshot = None
        # The snapshot this build started on, if the test restored or froze
        # one, so a later test holding that snapshot can restore this one.
        parent = self._parent()
        try:
            self.discard(key)
            database = self._database()
            self._check_session()
            self._check_database(set(self.roles.grants))
            # The counts the build started from: this test's first snapshot
            # call, or (with none before the build) now, after it, which a
            # later restore matches only over the same rows.
            baseline = self._baseline()
            before = self._try_roles()
            # Recorded before revoking, so a partial revoke is granted back.
            revoked = dict(self.roles.grants)
            self._revoke(revoked)
            name = self.name(key)
            with self._maintenance() as maintenance:
                self._quiet(maintenance, database)
                # A failed _keep below may have left a copy under this name.
                maintenance.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {}").format(_identifier(name))
                )
                maintenance.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                        _identifier(name), _identifier(database)
                    )
                )
            snapshot = Snapshot(
                key,
                name,
                self.clock(),
                copy.deepcopy(recipe),
                self._keep(key, files),
                dict(baseline),
                parent,
            )
        except Exception as error:  # noqa: BLE001 - every failure builds instead
            self._fell_back(key, error)
        # Outside the handler: the building test needs its grants back, and
        # if they cannot be restored it must fail, not continue without them.
        self._grant(revoked)
        if revoked:
            self._granted_back(before)
        if snapshot is not None:
            self.snapshots[key] = snapshot
            self._hold(snapshot)
            self._record(key, built=True)
            self.say(f"snapshot {key}: built in {self.clock() - started:.2f}s")
        return snapshot

    def restore(self, key, *, files=None):
        """Replace the test database with a copy of ``key``; None if not.

        None without a line when there is no snapshot yet. An expired
        snapshot is dropped. The copy is made under a spare name first and
        swapped in, so a failed copy leaves the test database untouched.
        ``files``, the directory the build's files belong in, must be
        absent or empty: a restore replaces its contents, never merges.
        The test database's row counts must equal the snapshot's baseline.
        """
        if not self.enabled:
            return None
        # Read first, even with no snapshot to restore: a build after this
        # call (or after any fallback below) freezes with this baseline. A
        # session that cannot count (under SET ROLE) records none, and the
        # checks below say why it builds.
        try:
            now = self._rows()
        except Exception:  # noqa: BLE001 - the checks below report the reason
            now = None
        else:
            self._baseline(now)
        if key not in self.snapshots:
            return None
        snapshot = self.snapshots[key]
        started = self.clock()
        spare = f"{PREFIX}{self.tag}_spare"
        try:
            age = self.clock() - snapshot.created
            if age > self.ttl:
                self.discard(key)
                raise Fallback(f"older than {self.ttl:.0f}s ({age:.0f}s); rebuilding")
            database = self._database()
            self._check_session()
            self._check_files(snapshot, files)
            self._check_database(set(self.roles.grants))
            self._check_baseline(snapshot, now)
            before = self._try_roles()
            with self._maintenance() as maintenance:
                self._quiet(maintenance, database)
                # A spare left by an interrupted swap is never in use.
                maintenance.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {}").format(_identifier(spare))
                )
                maintenance.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                        _identifier(spare), _identifier(snapshot.database)
                    )
                )
                try:
                    maintenance.execute(
                        sql.SQL("DROP DATABASE {}").format(_identifier(database))
                    )
                except Exception:
                    maintenance.execute(
                        sql.SQL("DROP DATABASE {}").format(_identifier(spare))
                    )
                    raise
                maintenance.execute(
                    sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                        _identifier(spare), _identifier(database)
                    )
                )
        except Exception as error:  # noqa: BLE001 - every failure builds instead
            self._fell_back(key, error)
            return None
        # The test database now holds the snapshot: failing here fails the
        # test rather than letting a normal build run on top of its rows.
        self._grant(self.roles.grants)
        self._granted_back(before)
        # Content type IDs are cached per process. A copy keeps the IDs the
        # snapshot was built with, but a cache filled since may not match.
        from django.contrib.contenttypes.models import ContentType

        ContentType.objects.clear_cache()
        clear_id_caches()
        if files is not None:
            # Empty or absent (checked above), so this replaces, not merges.
            shutil.copytree(snapshot.files, files, symlinks=True, dirs_exist_ok=True)
        self._hold(snapshot)
        self._record(key, built=False)
        self.say(f"snapshot {key}: restored in {self.clock() - started:.2f}s")
        return snapshot

    def in_setup(self):
        """Whether the running test is in its setup phase.

        Chained fixtures freeze only there. A snapshot frozen in a test body
        would credit that whole body's coverage to every test that restores
        it (see ``SNAPSHOT_USE``), so a fixture a body requests only restores.
        """
        return current_context(self.environ).endswith("|setup")

    def prepare(self, key, build, *, pins=(), files=None):
        """Restore ``key``, or run ``build()`` and freeze its result.

        Returns ``(recipe, how)``: ``build()``'s return value, from this
        build or the snapshot's, and ``"restored"`` or ``"built"``. A
        restored recipe is a deep copy, so no test changes another's. A
        patched pin builds without touching any snapshot. The restore
        attempt records the rows the build starts from, so call this before
        anything else in the test commits rows the key does not name.
        """
        patched = [pin.name for pin in pins if pin.patched()]
        if patched and self.enabled:
            self.say(f"snapshot {key}: building, {', '.join(patched)} patched")
            return build(), "built"
        snapshot = self.restore(key, files=files)
        if snapshot is not None:
            return copy.deepcopy(snapshot.recipe), "restored"
        recipe = build()
        self.freeze(key, recipe=recipe, files=files)
        return recipe, "built"

    def discard(self, key):
        """Drop ``key``'s snapshot and its files, if it has one."""
        snapshot = self.snapshots.pop(key, None)
        if snapshot is None:
            return
        with self._maintenance() as maintenance:
            maintenance.execute(
                sql.SQL("DROP DATABASE IF EXISTS {}").format(
                    _identifier(snapshot.database)
                )
            )
        if snapshot.files is not None:
            shutil.rmtree(snapshot.files, ignore_errors=True)

    def sweep(self, *, leftovers=False):
        """Drop this session's snapshot databases.

        Run at session end. With ``leftovers`` (at session start) it also
        drops the snapshots an interrupted session left on a reused
        cluster, sparing those of other live instances in this process. A
        database still in use is reported and left alone.
        """
        if not leftovers:
            self.tags.discard(self.tag)
        self.snapshots.clear()
        spared = self.tags - {self.tag}
        try:
            with self._maintenance() as maintenance:
                names = maintenance.execute(
                    "SELECT datname FROM pg_database WHERE starts_with(datname, %s)",
                    [PREFIX if leftovers else f"{PREFIX}{self.tag}_"],
                ).fetchall()
                for (name,) in names:
                    if name.removeprefix(PREFIX).split("_")[0] in spared:
                        continue
                    try:
                        maintenance.execute(
                            sql.SQL("DROP DATABASE {}").format(_identifier(name))
                        )
                    except Exception as error:  # noqa: BLE001 - report, keep going
                        self.say(f"cannot drop snapshot {name}: {error}")
        except Exception as error:  # noqa: BLE001 - cleanup never fails a session
            self.say(f"cannot sweep snapshots: {type(error).__name__}: {error}")

    def _record(self, key, *, built):
        """Append one snapshot-use record for the test map, when recording.

        A write that fails raises, failing the test: a restore the map never
        hears of would let an affected run skip that test.
        """
        if self.usage is None:
            return
        record = {"key": key, "context": current_context(self.environ), "built": built}
        with self.usage.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")

    def _fell_back(self, key, error):
        """Report why ``key`` builds normally this time."""
        reason = str(error) if isinstance(error, Fallback) else repr(error)
        self.say(f"snapshot {key}: building normally: {reason}")


def reporter(config):
    """A ``say`` that writes ``Test database:`` lines to the session's terminal.

    Like the database conftest's ``_say``: fixture setup runs with output
    captured, so this writes past the capture into the job log.
    """

    def say(text):
        """Write one line, when a terminal reporter is present."""
        plugins = config.pluginmanager
        terminal = plugins.get_plugin("terminalreporter")
        if terminal is not None:
            with plugins.get_plugin("capturemanager").global_and_fixture_disabled():
                terminal.write_line(f"Test database: {text}")

    return say


def usage_file(config):
    """The ``SNAPSHOT_USE`` file this session records into, or None.

    Only a CI partition (``--ci-evidence``) records, into the file the CI
    runner created beside that receipt. A missing file, or a baseline part
    (whose receipts share that directory), raises: recording elsewhere would
    leave the map crediting nothing, and a baseline record would name tests
    outside the database collection and so drop every full run's map.
    """
    evidence = config.getoption("--ci-evidence", None)
    if evidence is None:
        return None
    if config.getoption("--ci-baseline", None):
        raise RuntimeError("A CI baseline run never uses database snapshots")
    usage = Path(evidence).with_name(SNAPSHOT_USE)
    if not usage.is_file():
        raise RuntimeError(f"{usage} is missing; the CI runner creates it")
    return usage


@pytest.fixture(scope="session")
def db_snapshots(request, tmp_path_factory, django_db_setup):
    """This session's snapshots; drops leftovers first and its own at the end.

    Converted fixtures import and request this. It depends on
    ``django_db_setup`` so the test database exists before any snapshot
    and the snapshots are dropped before pytest-django drops it. In a CI
    partition, uses are recorded where ``usage_file`` says.
    """
    # Each test module that imports this fixture gets its own definition,
    # and so its own session-scoped instance. The first one creates the
    # session's snapshots and the others share them, so a snapshot built by
    # one module's test is restored in the next module's. Session fixtures
    # finish in reverse order, so the first one sweeps last.
    stash = request.config.stash
    if SESSION_SNAPSHOTS in stash:
        yield stash[SESSION_SNAPSHOTS]
        return
    snapshots = Snapshots(
        reporter(request.config),
        tmp_path_factory.mktemp("db-snapshots"),
        usage=usage_file(request.config),
    )
    snapshots.sweep(leftovers=True)
    stash[SESSION_SNAPSHOTS] = snapshots
    try:
        yield snapshots
    finally:
        del stash[SESSION_SNAPSHOTS]
        snapshots.sweep()


def limiter_keys(limiter):
    """The Valkey keys under ``limiter``'s namespace.

    A database snapshot holds no Valkey state, so a chained level freezes
    only while the test's limiter namespace is empty (#2742).
    """
    return list(limiter.client.scan_iter(limiter.namespace + ":*"))


def freeze_level(request, level, recipe):
    """Snapshot a chained ``level`` above ``ready_cleanup``, when allowed.

    Only in a test's setup phase, and only while the test's limiter holds
    no Valkey state; otherwise the test simply continues with its build.
    """
    snapshots = request.getfixturevalue("db_snapshots")
    if not snapshots.enabled or not snapshots.in_setup():
        return
    key = chain(request.node).keys[level]
    held = limiter_keys(request.getfixturevalue("real_limiter"))
    if held:
        snapshots.say(f"snapshot {key}: not frozen: Valkey holds {held}")
        return
    snapshots.freeze(key, recipe=recipe, files=request.getfixturevalue("tmp_path"))


def current_recipe(state):
    """The chain's recipe with the login and provider calls as they stand now.

    A level above ``ready_cleanup`` extends this with its own part before
    it freezes: the login object it shares has moved on (a fresh sign-in
    replaces its session), and the provider may have served more calls.
    The campaign stays the object ``ready_cleanup`` returned.
    """
    login = state.live["login"]
    return dict(
        state.recipe,
        session=(login.session.session_key, login.session.modified),
        portal_session=login.portal_session,
        principal=login.principal,
        calls=list(state.live["calls"]),
    )


def patch_names(monkeypatch, settings, since):
    """The names of the patches and settings made after ``since``, no values.

    A chained level's settings hold objects (an ``AuthRuntime``) whose text
    differs in every test, so only the names can be compared.
    """
    _, changes = applied_patches(monkeypatch, settings, since)
    return [change.partition("=")[0] for change in changes]
