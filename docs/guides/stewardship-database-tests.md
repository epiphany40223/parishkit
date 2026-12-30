# Stewardship PostgreSQL tests

These tests implement the [data plan's migration policy](../plans/stewardship/data.md#migration-policy).
They run only against a disposable PostgreSQL server, not parish data or a
production deployment. They use the same pinned PostgreSQL image as Compose;
no provider credentials, existing volumes, or host data mounts are used.

The ordinary `python -m pytest` baseline still uses Django's dummy database
backend and reports the database tests as explicit skips. The separate
`stewardship-postgresql` CI job must pass; a skipped baseline is not PostgreSQL
verification. Do not substitute SQLite for constraint or concurrency evidence.
To run a few files on hosted runners instead of a local server, see
[Chosen test files](stewardship-test-efficiency.md#chosen-test-files).

The coverage gate runs the baseline and then the required PostgreSQL suite into
one fresh coverage database, measuring the same complete scope and separate 80%
line/branch floors. After starting both disposable services below, run:

```sh
python -m parishkit.stewardship.quality --postgresql \
  --report /tmp/stewardship-combined-coverage.json
```

Choose a new report path each time; existing files are never overwritten. Without
`--postgresql`, the runner measures only baseline coverage and may fail the floors
as database-backed functionality grows. CI's PostgreSQL job owns the combined
coverage gate and host baseline; Compose retains its independent image-parity
run. Follow the [test-efficiency policy](stewardship-test-efficiency.md) to avoid
duplicating full local and CI acceptance runs during ordinary development.

## Parallel CI and live progress

Pull-request CI runs thirty-three deterministic PostgreSQL partitions on
thirteen runners, and a full run forty-two on sixteen (#1529, #2065, #2707,
and since then #3365, #3856 and #4209), up to three at once per runner, each
with its own PostgreSQL/Valkey cluster. Packing leaves runner slots free for
other jobs and PRs (#158, #625); the
[test-efficiency guide](stewardship-test-efficiency.md#postgresql-partition-packing)
explains the choice and how to retune it. Only the three carrier partitions,
one to three, also run the credential-free baseline, beside their database
tests rather than before them (#1200), each alone on its runner with three
quarters of a database share (#2065, #2707, #3856). The baseline is split by
test file into `BASELINE_PARTS` parts that run at the same time, dealt out to
the carriers in turn (#1205, #2707); each carrier collects it once, in three
processes, to split it (#3334, #3856), and each part collects only its own
files (#2789). Each part writes a receipt that records the count and digest of
the whole suite, of its share and of the tests it completed. In a run that
measures coverage, every part's is merged into its carrier's raw coverage
database before the partition's receipt is written. The required
`stewardship-postgresql` check independently collects the full database test
universe, and takes the unsplit baseline from `validate`'s collection, made
apart from the carriers'
([why](stewardship-test-efficiency.md#what-the-coverage-gate-does)). It
requires successful receipts for all
of that run's exact partitions from the same source tree. It also requires each
baseline part's receipt to match its share of that baseline, and the shares to
be disjoint and to cover all of it. In a full run it then combines raw
line/branch data before enforcing both 80% floors; a pull request measures no
coverage (#4088). Missing, failed, skipped, cancelled or stale
partition or baseline evidence cannot pass. Coverage percentages are never
averaged across partitions.

Partitions are cost-balanced, not equal-count hash buckets. The scheduler assigns
known slow lease/drain and population tests first, then fills the least-loaded
partition. Rounded scheduling hints came from CI run `35309435892`, and for
a few large cases from the October 2026 trains measured in #1200; they have
been refitted since, most recently in #4209 (see
[Refitting the hints](stewardship-test-efficiency.md#refitting-the-hints)).
New tests always receive a default cost and are included. Hints change placement only, never deadlines, test assertions or
membership. The one coupling is that the hang stack dump described below must
stay at least twice the largest hint. Independent collection and exact
execution receipts remain authoritative.

That run passed all checks: PostgreSQL including aggregation completed in
11 minutes 32 seconds, whereas Compose took 18 minutes 52 seconds. The latter
was the overall bottleneck, including 15 minutes 28 seconds of serial operational
tests. CI subsequently isolated eight operational scenarios. The current
[setup-reuse increment](stewardship-ci-bootstrap-reuse.md) pairs development and
production on four runners, sharing image/dependency bootstrap while preserving
each scenario's separate UUID project, credentials, database and runtime volume.
The original `stewardship-compose` required check joins both the core container
checks and the entire operational matrix, failing on any failure or cancellation.
No shared database, container name, network or test volume crosses those scenarios.

Each database test emits UTC `CI_PROGRESS` START and END records, including
elapsed time after teardown. The last START without an END identifies the active
test, including a blocked fixture. A database test exceeding ten minutes prints
a Python stack trace without local variables; this is a diagnostic, not a passing
result. That threshold stays well above the longest legitimate case: the test
that read every Admin page took 179 to 414 seconds by runner (#3365) until it
was split (#3367), and the upgrade test now takes up to 215. The
5,000-Family reference-load test completes in 77 to 120.1 seconds depending on
the hosted runner. Twice the former 120-second dump fired during it while its
worker thread was live, and the interpreter died with every test passing; both
runs were killed at that mark, so its slowest duration is unmeasured. That dump
read running threads' frames without the GIL and could crash; the shards now
use a dump that holds the GIL and names the test (`--ci-stack-dump`, described
in [A safe dump](stewardship-shard-watchdog.md#a-safe-dump-2688)). A child that
still dies of a signal fails with status 1 after a line naming the signal, such
as `CI shard child was killed by SIGSEGV`, rather than an opaque exit 245. A
hang that begins in a shard's last ten minutes reaches the shard deadline
first; the runner then asks the child for the same safe dump before ending it.
Browser jobs keep their own 120-second diagnostic. Each test subprocess has a
30-minute deadline: a partition's database run, and each baseline part beside
its carrier's.
On timeout, the log names the run stopped, its limit and the elapsed time.
Each packed job has a 45-minute limit, and aggregation has
a 10-minute limit. Slowest-test summaries are retained in job logs. A deadline
fails the gate rather than silently skipping work.

The serial command above remains the equivalent developer/release coverage
gate. To see live progress on a focused local database run, add `--ci-progress`
and `--durations=20` to pytest. Do not run multiple shards against the same local
cluster: tests use cluster-wide roles and a shared disposable test database.
The CI matrix isolates those resources rather than relying on concurrent pytest
workers sharing them.

Fresh schema creation runs the
[schema baseline](stewardship-schema.md) and then every forward migration, not
historical development upgrade/downgrade cycles. In CI each packed job runs it
once and gives every partition an exact copy of the result; see the
[migrated template database](stewardship-test-efficiency.md#migrated-template-database). Current constraint,
authorization and concurrency tests remain mandatory.
`test_upgrade_parity_postgresql.py` additionally builds the previous release
tag's schema in a second database on the same cluster, migrates it with the
current tree and compares the result with a fresh install of the current tree
in a third database (both named after the test database and dropped by the
test), as the
[post-launch schema policy](../specs/stewardship/operations/spec.md#post-launch-schema-policy)
requires. It needs `git` with the release tags reachable from the checkout:
the nearest `stewardship-v*` tag before the tested commit, or an older `v*`
one, leaving out releases that were never published (`UNPUBLISHED_TAGS` in
`tools/release_tags.py`, whose every entry must be a tag in the checkout).
`test_schema_fingerprint_postgresql.py` holds what the schema reader sees:
changes to each kind of object, and that the order of grants does not count.

## Isolated parallel local coverage

For a faster complete local gate, use the same receipt-checked runner as CI
with four independent disposable PostgreSQL/Valkey pairs. Each pair must have
unique container names and unused loopback ports; use the pinned images and
tmpfs-only storage below. Never point two shards at the same PostgreSQL cluster,
even with different database names, because roles are cluster-wide.

For example, map PostgreSQL ports `55440` through `55443` and Valkey ports
`56381` through `56384`. Run the `shard` and `combine` commands below in a
Linux test container with `PARISHKIT_CONTAINER_TESTS=1`, not on a
developer's machine: the whole-suite collection must hold the
container-only test files, which the gate in `tests/conftest.py` leaves
out anywhere else, so the runner refuses that collection there
([PS-R-018](../specs/process-safety/spec.md#tests)). After every service is
ready, run one command per terminal, substituting the index and that
pair's two ports:

```sh
PARISHKIT_TEST_POSTGRES_PORT=55440 PARISHKIT_TEST_VALKEY_PORT=56381 \
  python -m parishkit.stewardship.quality_ci shard \
  --index 1 --count 4 --output /tmp/stewardship-local-run/shard-1
```

Use indexes 1–4, the same count, and distinct new `shard-N` output directories
under one new external parent. Shards one to three each run three of the
baseline's parts, after first collecting the baseline once to split it by
file (or pass `--baseline-split FILE` to all three, with a file that
`quality_ci baseline-split --output FILE` wrote beforehand); all four run
their exact PostgreSQL partitions. Do not edit source, tests,
configuration or documentation while collecting this same-tree evidence.
After all four commands exit successfully, combine their raw coverage:

```sh
python -m parishkit.stewardship.quality_ci combine --count 4 \
  --input /tmp/stewardship-local-run \
  --report /tmp/stewardship-local-coverage.json
```

As no `--baseline-split` is given, `combine` collects the baseline itself.
Independent collection, exact execution receipts, same-tree checks, no-skip
enforcement, the 30-minute shard deadline and both coverage floors are unchanged.
Never combine a failed shard or reuse an old artifact directory. The serial
command remains available when only one disposable service pair is available.

## Local disposable server

Use an unused container name and loopback port. If the chosen name or port is
already occupied, investigate it; do not delete or stop an unrelated container.
This command creates only temporary test data in container tmpfs:

```sh
docker run --detach --name parishkit-storage-tests \
  --publish 127.0.0.1:55432:5432 \
  --env POSTGRES_USER=stewardship_tests \
  --env POSTGRES_DB=stewardship_tests \
  --env POSTGRES_PASSWORD=disposable-test-only \
  --tmpfs /var/lib/postgresql \
  postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579
docker exec parishkit-storage-tests pg_isready -U stewardship_tests
```

Wait until `pg_isready` reports accepting connections before running tests.
The documented password is synthetic, intentionally public, and used only for
this disposable loopback server. Never reuse it in a deployment.

Authentication tests also require the pinned disposable Valkey service used by
CI. Its fixture defaults to `127.0.0.1:56379`; set
`PARISHKIT_TEST_VALKEY_PORT` to the mapped port of a separate disposable Valkey
cluster for each concurrent local shard. The host remains fixed to loopback.
Port `56380` is reserved for unavailable-service tests and must remain unused.
Do not substitute a real deployment or stop an unrelated service using a port.

```sh
docker run --detach --name parishkit-auth-tests \
  --publish 127.0.0.1:56379:6379 --tmpfs /data \
  valkey/valkey:9.2.2@sha256:4f4df4329a2987d49cc51196136f523cbba2f8bd331cca23a7d85ca058e2d28d
docker exec parishkit-auth-tests valkey-cli ping
```

Wait for `PONG`. Missing Valkey fails authentication verification rather than
skipping it. No real provider credentials are required.

```sh
python -m pytest tests/stewardship/database \
  --ds=parishkit.stewardship.settings.database_test --require-postgresql-tests -q
python -m django makemigrations --check --dry-run \
  --settings=parishkit.stewardship.settings.database_test
```

For a different host port, set `PARISHKIT_TEST_POSTGRES_PORT` consistently with
the Docker port mapping. The profile fixes the host to loopback and database/
role names to `stewardship_tests`. Pytest creates and drops
`test_stewardship_tests`; do not put retained data in either database. Do not
override database settings to target a real deployment.

On a Mac, now and then a test fails while it saves settings, with "Activation
requires YAML checkpoint", "Invalid configuration checkpoint attribution" or a
similar refusal, and passes when it is repeated
([#4275](https://github.com/epiphany40223/parishkit/issues/4275)). The guards
refuse a step stored earlier than the one before it, and Docker's virtual machine
sets its clock back: measured on December 29, 2026, 5 times in 7 minutes, by up to
7.8 ms. The failure then has a section "Database clock". Run the test again; if it
fails again, or failed in CI, look for a real cause. At a site a refused change
stays saved, and the installer applies it by itself once the clock has caught up.

After testing, stop and remove only the disposable container you created:

```sh
docker stop parishkit-storage-tests
docker rm parishkit-storage-tests
docker stop parishkit-auth-tests
docker rm parishkit-auth-tests
```

Stopping the container discards its synthetic tmpfs data. There is no retained
data to recover; the next run rebuilds the schema from migrations.

## Fixture calendar

The synthetic campaign fixtures run from 2054-10-01 through 2054-10-31 in
America/New_York, with the initial invitation at 09:00. Many fixtures populate
Families and promote source data on the real database clock, then pin the
campaign clock to those dates. That is only monotonic while the real date is
earlier, so the campaign timeline (campaign and schedule dates, the proposed
financial period, `year_label` and campaign-clock pins) lies far in the future.
Source history (comparison periods, giving and pledge dates, source `as_of`
dates and birth dates) stays in the real past, because source refreshes clamp
giving windows to the real snapshot date. Production is unaffected: there the
campaign clock and source promotion read the same `statement_timestamp()`.

The timeline was moved from 2026 by exactly 28 years, which keeps weekdays,
leap years and daylight-saving dates unchanged
([issue #421](https://github.com/epiphany40223/parishkit/issues/421)). The pure
test `tests/stewardship/test_fixture_calendar.py` fails once the real date is
within a year of the earliest shifted date; shift the timeline by another 28
years then, as described in `tests/stewardship/fixture_calendar.py`.

## Emptying the tables after a test

A transactional test's rows are removed after it. Django does that with one
`TRUNCATE` of all 260 or so tables, which gives each table and each of its
indexes a new file, whether or not it held a row. That was three quarters of a
test's teardown ([#4125](https://github.com/epiphany40223/parishkit/issues/4125)).
`tests/stewardship/database/quick_flush.py` deletes the rows of only the tables
that hold any instead. Deleted rows stay in the files, so a read without
`ORDER BY` can return rows in another order than before: if a test fails by chance
on their order, order the read. Otherwise the next test finds what `TRUNCATE`
would leave:

- It takes the same lock on every table, so a connection that a test leaked in
  the middle of a write still makes the flush wait. It sets no time limit, as
  there was none; a flush that can't end shows in the stack dump described above.
- Triggers and foreign keys are off for its deletes, sequences keep their
  numbers, and the sizes that `ANALYZE` recorded and this session's plans are
  forgotten. A test that asserts a plan runs `ANALYZE` after its fill
  (`plan_work.analyze_all`).
- It truncates every table, as before, once their files (with the rows deleted
  earlier) pass a limit, or a test ran `VACUUM` on one of them.
- Autovacuum is off on the test server: the deleted rows would give it work once a
  minute, in the middle of a test. The session sets this with `ALTER SYSTEM`, and
  only on a loopback server that holds no database but the tests' own; otherwise
  a `Test database:` line says that it is left as it is.

A test that asks for `reset_sequences` or `available_apps` gets Django's own
statement. Two environment variables help to check it:

- `PARISHKIT_DB_QUICK_FLUSH=0` always truncates and leaves autovacuum on. Use it
  to see whether a failure has to do with the flush.
- `PARISHKIT_DB_FLUSH_PROOF=1` checks after each flush that every table is empty
  and no sequence moved, and errors the teardown otherwise. Use it after a
  change to the flush.

In CI, add the variable to the `env:` of the step that runs the database
partitions.

## Prepared database snapshots

Some fixtures take 12 to 22 s per test in CI to build the same state, such as a
fully confirmed campaign. `tests/stewardship/database/snapshots.py` lets such a
fixture build once per session and give every later test its own copy
([#2742](https://github.com/epiphany40223/parishkit/issues/2742)). The first
test builds as before. `freeze` then snapshots the test database with
`CREATE DATABASE … TEMPLATE`. A later test's `restore` copies the snapshot to a
spare database, drops the test database and renames the copy in its place, so
Django's settings never change. `prepare(key, build)` combines both steps and
returns the build's recipe (the IDs and keys the fixture needs to rebuild its
Python objects). Converted fixtures request the session fixture `db_snapshots`,
so every module that uses one imports it too. Each import is its own
definition to pytest, but all of them share the session's first instance, so
a snapshot built in one module is restored in the next. The fixtures a build
uses still resolve in each test's module, so a key that depends on them ends
with a digest of the definitions it got (`definition_key`): a module that
defines its own version of one gets its own snapshot.

The helper fails safe. Each of the following leads to a normal build and one
`Test database:` line naming the reason:

- **A connection that remains.** Nothing ever connects to a snapshot. Before
  each copy the helper closes Django's connections and waits up to 2 s for the
  test database to have no other backend. It never forces a drop: a lingering
  worker connection is a bug to report, not a session to kill. Its own
  maintenance connection runs every copy, drop and rename under a 2 min
  statement timeout and a 30 s lock timeout.
- **An unregistered role.** Roles are cluster-wide, so a snapshot carries no
  grants to test roles. A fixture that creates a role records its
  `grant_runtime` arguments in `LIVE_ROLES`, as `config_role` does. `freeze`
  revokes those grants for the copy and grants them back, and `restore` grants
  them to the current test's own new role. A dry run in a rolled-back
  transaction first checks that re-granting gives each role back exactly what
  it held, so a fixture that granted more than it recorded builds normally.
  Any other non-superuser role that `pg_shdepend` ties to the test database
  (a grant, an owned object, a policy, default privileges, a large object or a
  grant on the database itself) stops the snapshot.
- **Database-level state.** `CREATE DATABASE … TEMPLATE` does not copy the
  database's access list, comment or `ALTER DATABASE … SET` settings, and a
  restore would lose them. A test database whose access list differs from the
  default, or that has settings, a comment, default privileges, a connection
  limit or connections turned off, builds normally. An access list that a
  fixture revoked and then granted back to the defaults counts as the default.
- **Session state.** Each copy closes Django's connections, which would
  silently drop a `SET ROLE` or `SET SESSION AUTHORIZATION`, a setting changed
  for the session (such as `set_config(…, false)` in `sql_plan_mode`), session
  advisory locks, temporary tables and `LISTEN` registrations. The session and
  current user must both be the settings user, and the session must hold none
  of the others. A setting set back to its default value, or one a fresh
  Django connection also sets, is no difference.
- **Rows the build did not start from.** A restore replaces every row in the
  test database, so it would drop what the test committed before it, and a
  snapshot keeps what its builder committed before building. Each snapshot
  records the row count of every table as the building test's first snapshot
  call found them, and a restore needs the same counts. A snapshot built on
  top of another one (a chained level) also restores in a test that holds that
  same snapshot, unchanged since it was restored. The keyed build must
  therefore cover everything the test has committed so far: a fixture that
  writes rows (such as `bootstrapped`) belongs inside the build, not before
  it. Counts cannot tell apart rows that differ only in content, so this rule
  is what keeps such rows out. The session's first transactional test still
  holds the migrations' seed rows, which later tests' flushes remove, so a
  snapshot built there is rebuilt once by the next test.
- **Files that would not replace exactly.** A restore copies the build's files
  into an absent or empty directory, so it replaces rather than merges, and
  the snapshot and the test must agree on whether there are files. Rows that
  hold an absolute `tmp_path` path make a fixture unsuitable for conversion:
  each test's path differs, and a copy would point at the building test's.
- **An expired snapshot.** `PARISHKIT_DB_SNAPSHOT_TTL` sets the age limit, 600 s
  by default; any other value than a number of seconds above 0 and at most
  1200 stops the session. That is well under the 30 min stale-refresh and
  60 min Admin idle limits, so copied timestamps never look stale. An older
  snapshot is dropped and rebuilt.
- **A patched input.** A key names one build with fixed inputs. A `Pin` holds a
  build input's module original; when a wrapper fixture has patched it, the
  test builds without a snapshot.
- **An earlier patch.** A key cannot list an input nobody named, so a converted
  fixture also builds normally when `monkeypatch` or `settings` changed
  anything before it started, other than the Stewardship conftest's autouse
  patches (`earlier_patches`).

`PARISHKIT_DB_SNAPSHOTS=0` turns snapshots off, so every test builds. Use it as
an escape hatch, and to show that a converted file passes the same tests with
and without copies. A failure after the test database has been replaced (while
granting roles back or copying files) fails the test instead, because the
database then holds the snapshot's rows. A restored recipe is a deep copy, so
no test changes another's. Process-wide caches keyed by database IDs must not
outlive a swap: `restore` clears Django's content-type cache and every cache
listed in `ID_CACHES` (the source form check's results, the Families choice's
source facts and two log throttles keyed by request). A new cache of that kind
in `src` belongs in that list. Each session drops its snapshot databases (`pkt_snap_*`) at the end, and any left by
an interrupted session at the start.

In a CI partition every successful `freeze` and `restore` is recorded for the
[database test selection](stewardship-test-efficiency.md#database-test-selection)
map, which credits the files of the building test phase, and of that test's
earlier phases, to every test that restored the snapshot. A fallback build
is not a use and records nothing. Build in a fixture: a build in a test body
would also credit that whole body to every restoring test.

The first converted fixture is `ready_cleanup` in
`test_go_live_cleanup_postgresql.py`, under the key `ready_cleanup@…` (a
digest of its `bootstrapped`, `config_role` and `setup_service`). A build
runs `build_ready_cleanup`, the fixture's former body, and snapshots the
database and `tmp_path`. A restoring test runs `replay_ready_cleanup` instead:
it applies the patches and settings the build leaves for the test, in their
final form, and fails if their names or the settings' values differ from the
build's. The patches and settings the build itself adds come from
`lasting_patches`, which build and replay share. It then rebuilds the login from the build's Admin session, the
service over the test's own `tmp_path`, and the build's campaign object.
Before converting it, an audit found no
absolute path in its rows or files and no Valkey key. Of the module-level
caches in `src`, the ID-keyed ones are in `ID_CACHES`; the others are keyed by
constants, file paths and bytes (reset for each test), source DUIDs, or hold
registries and connections.

A fixture that builds on a converted one can snapshot its own level on top
of it. The confirmed-campaign fixtures form one such chain: `ready_cleanup`,
then `ready_links`, then the confirmed campaign that `scheduled` and
`confirmed(days=2)` share (`confirmed_campaign`). Each level above names
itself in the test's `Chain` before it requests the level below, so the
bottom level, which runs first, restores the highest snapshot that exists.
The levels up to that one replay their Python objects from its recipe; the
levels above it build on top and freeze their own. A key names the level,
the start date that `dated_setup` staged (`dated_variant`; a new day gives
new keys) and a digest of the definitions of the fixtures that the level and
those below it use (`LEVEL_FIXTURES`). `ready_links` leaves one setting for
its tests, from `lasting_links_patches`, which its build and replay share;
the confirmed level leaves none. A level freezes only in a test's setup
phase, so a chained fixture that a test body requests restores but never
freezes, and only while the test's Valkey limiter namespace is empty,
because a snapshot holds no Valkey state. Any other start offset,
`delivery_scheduled`'s reminders and any other patched input build the
whole chain normally. The same audit for these levels found no absolute
path in their rows or files and no Valkey key.

A snapshot lives only in its partition's session, so CI keeps each half of
each chain's test modules in one partition
(`quality_sharding.SNAPSHOT_AFFINITY`). Spread over the partitions, each
chain was built in nearly every one of them, 61 builds of 15 to 17 s in one
full run; now each half builds about once, since a partition runs its tests
in name order and a half's modules sit close together, inside the ten-minute
age limit. A module that starts using one of these snapshots joins its
chain's group there; `test_quality_ci` fails until it does, or until it is
named as one that never restores. Those modules' scheduling hints assume
restoring tests, so switching snapshots off in CI for good
(`PARISHKIT_DB_SNAPSHOTS=0`) also means emptying `SNAPSHOT_AFFINITY` and
refitting the hints in the same change: otherwise the builds pile onto the
few partitions holding the groups.

## Foundation boundaries

The initial records establish storage contracts, not usable authentication.
The AuditEvent envelope belongs to the deployment's one parish independently
of any campaign. Soft actor/subject UUIDs preserve attribution after session
cleanup and future campaign purge; they are not authorization references.
Business-owned relationships use explicit protected foreign keys. The audit
table's UPDATE/DELETE trigger complements ORM immutability; runtime roles must
not have TRUNCATE or schema-owner privileges, which OPS-02/OPS-04 implement
before production is enabled. Migration/test owners intentionally can reset a
disposable schema.

`mutate_record` holds a row lock and checks an expected version. Its callback
must check the owning workflow's current authorization and admission inside
that transaction. It is an internal storage primitive, not an authorization
API. Do not make external calls inside callbacks. Session expiry/revocation,
event-specific payload validation, configuration activation, and task claims
retain their existing package owners and are not enabled by these primitives.

New concrete MutableRecord tables must install the frozen `mutable_guard_v1`
migration builder (with any additional immutable binding columns). A PostgreSQL
test checks that every concrete subclass has its enabled row-level guard.
It also compares model-declared immutable/write-once columns with the installed
SQL predicates, so changing only the Python declaration fails verification.
ImmutableRecord tables use `immutable_guard_v1`; a companion all-model test
requires their BEFORE UPDATE OR DELETE row guard. Both SQL guard families raise
an integrity violation, independent of the ORM's StorageInvariantError.
Each table owns its generated function/trigger lifetime, so reversing one model
does not remove another model's protection. Change future guard semantics via a
new version and an explicit migration. Existing-row creation/write timestamps
are not rewritten; new default timestamps come from PostgreSQL's statement clock.
Explicit historical timestamps remain possible for controlled import/migration
code. The optimistic counter, not wall-clock monotonicity, orders mutations.

Every mutable session UPDATE must advance `version` by exactly one; a database
trigger rejects writes that leave the optimistic token unchanged and stamps
`updated_at` from PostgreSQL. Prefer `mutate_record`, which also checks the
caller's expected version and returns the refreshed write time. Initial record
correlation defaults reuse the current request/task scope; unscoped creation
starts a new correlation. Datetime fields accept aware datetime objects and
explicit-offset ISO strings, but never infer missing timezones.

The mutation helper binds its supplied correlation while running the callback,
so dependent audit records use the same operation ID even without an outer
request scope. It restores any outer scope on success and failure. Forbidden
history/identity mutations raise StorageInvariantError, not user-field
ValidationError. PortalSession's principal, session key, and authentication
instant are immutable bindings; a new login creates a new attribution record.
Once revoked_at is recorded, neither the helper nor a version-advancing SQL
update may clear or change it. A later authorization grant needs a new login,
not restoration of an old session's validity.

Do not schedule Django's standalone `clearsessions` against protected
PortalSession rows: one protected expired session aborts that entire sweep.
ARC-04 must install an ordered metadata/session cleanup service before enabling
authentication. A database regression documents this prerequisite; it is not
an implementation of the identity cleanup policy.
