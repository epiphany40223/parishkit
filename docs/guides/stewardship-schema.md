# Stewardship schema baseline

[Database tests](stewardship-database-tests.md) ·
[Migration policy](../plans/stewardship/data.md#migration-policy) ·
[Consolidation evidence](stewardship-phase-2-simplification.md)

Migrations are Django's versioned instructions for building or updating a
database schema. They are still required to create tables, indexes, constraints,
functions and permissions reliably; they are not a requirement to retain every
intermediate development schema forever.

## Unreleased baseline

The September 2026 stewardship baseline replaces 183 unreleased migrations with
eight migrations: one atomic SQL installation and seven model-state migrations
across six Django apps. The extra accounts state step resolves cross-app foreign
keys. Django's own migrations are unchanged.

Phase 3A adds the responses app's initial model-state migration and five tables
directly to the fresh-install SQL. This is still a baseline, not an upgrade of
retained development databases. The audited delta and new object counts are in
the [Phase 3A evidence](stewardship-phase-3a.md#schema-audit).

The [Ministry response increment](stewardship-ministry-responses.md#fresh-install-schema-audit)
adds the workflows app's initial state-only migration and the Ministry request
table to that same baseline. It retains the pre-production fresh-install policy.

The [financial response increment](stewardship-financial-responses.md#fresh-install-schema-audit)
adds two functions and changes two existing submission guards, without changing
tables, columns, constraints, indexes, triggers or policies.

The [Gate 2 completeness correction](stewardship-gate-2-reviews.md#fresh-install-schema-audit)
changes only the existing submission-effects function body, independently
audited against the preceding immutable baseline. Object counts and permissions
are unchanged.

The [delivery-journal increment](stewardship-delivery-journal.md#fresh-install-schema-audit)
adds eight tables and their guarded state/history contracts. Its outbox foreign
keys require one additional jobs initial state-only step; Production request
state is included in the existing campaigns initial step. The additive audit
preserves every preexisting schema object. It does not modify or delete retained
developer databases; they are not upgraded and require a new fresh installation.

The SQL files under `src/parishkit/stewardship/schema/` install the final function
definitions, tables, seed sentinels and guards directly. Only function-body
validation is temporarily deferred within the installation transaction because
functions reference tables created later in that transaction. Normal execution
still enforces all constraints, triggers and row policies. The three seed rows
are empty-system sentinels; UUIDs and timestamps are generated on installation.
There are no captured parish records, credentials or deployment identifiers.

The state-only migrations describe the same models to Django's migration
autodetector. Keep SQL and model state in agreement; `makemigrations --check`
and the fresh PostgreSQL tests are both required. The SQL baseline deliberately
has no reverse operation. It is not a downgrade mechanism.

## Existing development databases

This baseline **does not upgrade the discarded development migration history**.
Do not use `--fake`, edit `django_migrations`, or apply it on top of an existing
development schema. No command in this change deletes or resets a database.
Keep the old database and its matching backed-up source if its data matters.
For this baseline, select a new empty development database or a separately
named new Compose volume through the deployment configuration; preserve the
old volume. Data transfer, if desired, is a separate explicitly authorized job.

This pre-production exception is not a promise that future production databases
can be discarded. Once production compatibility is declared, use reviewed
forward migrations and the upgrade/backup procedures in the operations spec.
During the remaining pre-production phases, update this baseline and model
state together under the
[standing policy](../specs/stewardship/operations/spec.md#pre-production-development-policy)
instead of adding obsolete development upgrade paths. Do not rewrite it after
production compatibility is explicitly declared.

Production went live on October 3, 2026, and the
[post-launch schema policy](../specs/stewardship/operations/spec.md#post-launch-schema-policy)
now applies: a fresh install runs these baseline files and then every forward
migration. Objects a migration creates live only in its frozen SQL file;
objects it alters get their final definition here and are re-created by the
migration; the upgrade-parity test compares the two paths.

## Equivalence and regression evidence

The reference schema was installed from backed-up commit `5f686e3` into a newly
created empty PostgreSQL 18.6 database. A second fresh installation used the new
baseline. Comparison covered 123 relations, 1,387 columns, 1,974 constraints,
624 indexes, 286 functions, 298 triggers and 28 row policies. All matched after
accounting for 79 PostgreSQL dump/reparse renderings of the same literal
varchar-to-text arrays (69 constraints, eight partial indexes, two policies).
Only those pure literal array casts were normalized; predicates, literal values,
ordering, surrounding SQL and all other definitions had to match exactly.

`test_schema_baseline_postgresql.py` now compares strict catalog fingerprints
against a checked-in, value-free fixture, and never regenerates expectations
during tests. Existing current-state SQL, authorization, concurrency and
deletion-protection tests remain in the database suite. Tests whose sole purpose
was an obsolete intermediate upgrade/downgrade were retired.

The inventory includes relation/function owners and full ACLs, column-level ACLs,
live column order and sequence parameters. ACLs are sorted, so the order in which
rights were granted does not count, and a definition that PostgreSQL prints
otherwise after a dump and reload is brought to one form
([HT-R-044](../specs/host-tooling/spec.md#the-schema-fingerprint)). Separate current-model checks compile
complete empty tables from Django declarations in a scratch schema that is always
rolled back.
They compare column types, nullability, collations, defaults, generated
expressions, and complete constraint/index multisets in both directions. Index
signatures include operator classes, collations and ordering flags. Negative
probes verify changed definitions and removed defaults, keys, foreign keys,
field indexes and named constraints/indexes. Four explicitly named SQL-only
logging checks and constraint triggers are owned by the independent strict
catalog fingerprint, not inferred from model declarations. No installed table
is altered, and no historical schema is upgraded or downgraded. The test database
setup also verifies all three seed sentinels before fixtures can recreate them.

When intentionally changing schema or the pinned PostgreSQL major version,
inspect the per-object inventory with `schema_inventory.inventory(connection)`
and review the precise differences before updating the fingerprint. An unexplained
fingerprint failure must not be resolved by blindly recapturing the fixture.

## The fingerprint of a live database

`pk-stewardship schema-fingerprint` reads the schema of the database that its
configuration names, with the same code as the tests above, and prints the
[fingerprint file](../specs/host-tooling/spec.md#the-schema-fingerprint): a
format number and, for each table, column, constraint, index, function,
trigger, rule, policy and applied migration, its name and a digest of its
definition. The digests cover owners and rights. The file holds no data and no
secrets.

It changes nothing: it reads in one read-only transaction that PostgreSQL ends
after 120 seconds. Nothing may be changing the schema while it reads. By hand,
run it in the running web container: PostgreSQL accepts web's login from that
container's address only
([logins and their sources](../specs/stewardship/operations/spec.md#logins-and-their-sources)):

```sh
docker compose ... exec -T web pk-stewardship schema-fingerprint --config WEB_CONFIG > schema-fingerprint.json
```

With `--expected FILE`, a fingerprint taken earlier or elsewhere, it compares
instead, and prints one line for each object that is `missing` from the live
database, `extra` in it, or `changed`, with both digests, and then
`schema=equal` or `schema=different count=N`. `FILE` must be readable inside the
container.

| Exit status | Meaning |
|---|---|
| 0 | The fingerprint was printed, or the two are equal |
| 2 | Nothing was read or compared, or the file is another product's or has another format version; the reason is on standard error |
| 3 | The two differ |

Any other status is a failure. A script that needs an equal schema must check
for both status 0 and `schema=equal` as the last line.

It also refuses (status 2) when `session_replication_role` is set to anything
but `origin` for the server, a database or a login: that switches triggers and
foreign keys off without changing any definition.

Each release publishes its own fingerprint as `schema-fingerprint.json`, from
the first one after #3496 on: what the command prints for a fresh install of
the published image. Before it is signed, the release workflow installs the
previous release, upgrades it as a server is upgraded and compares it with
that file, and a difference stops the release
([release image guide](stewardship-release-image.md#the-pushed-digest-is-smoke-tested-and-attested)).

Compare like with like: a database under one release differs from another
release's fingerprint wherever the schema changed between them. The
[specification](../specs/host-tooling/spec.md#stewardship) lists what the
fingerprint leaves out.
