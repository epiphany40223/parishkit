# Stewardship v1 backup

This guide records the reduced backup of the
[v1 launch scope](../plans/stewardship/v1-launch.md#reduced-for-v1) (reduced
item 6, launch-critical item 4): a sealed nightly dump of the database and a
sealed copy of the runtime's configuration and credentials, a human-held
decryption key, an alert through the existing operational incidents when a
backup is overdue, and the upgrade admission a configured deployment needs
before its schema or grants change. It delivers the v1 portion of
[OPS-05](../tasks/stewardship/operations.md#ops-05-backup-service-and-purge-triggered-backup)
under the [operations specification](../specs/stewardship/operations/spec.md#backup),
whose consistent manifests, isolated backup-worker routing, purge-triggered
backup, revalidation, escrow workflow and retention beyond the host stay
deferred, and follows the
[pre-production development policy](../specs/stewardship/operations/spec.md#pre-production-development-policy).
The [backup runbook](stewardship-backup-runbook.md) is the operator's
procedure; this guide is the design.

## Scope

A new one-shot Compose profile, `backup-worker`, runs
`pk-stewardship backup --config BACKUP_CONFIG` beside the online services. It
dumps the database with `pg_dump` under its own SQL identity, owners and
privileges included, archives the configuration, credentials and media trees
and the provisioning record (the media tree, the record and kept privileges
come from the
[restore correction](stewardship-restore-correction.md)), seals both to the operator's public key,
writes a plaintext manifest of sizes and digests (plus the image the run
used and the database's applied migrations, which `restore-check` compares
with a target image before a restore), records one row in
`stewardship_backup_run`, and keeps the complete sets the runbook's
[retention](stewardship-backup-runbook.md#retention) rules name on the
host (a failed run's directory, without a manifest, does not count toward
retention; a later run removes it as it starts). Two
console commands handle the key: `backup-key-check` admits a public key
and prints its fingerprint before it is installed, and `backup-open`
decrypts one sealed file wherever the parish keeps the private key. A
trusted person the parish chooses (its IT administrator, or a technical
volunteer who helps run the system) makes the ML-KEM-1024 key pair
(post-quantum), and answers the portal's key-replacement challenge, with the
standard `openssl` command, version 3.5 or newer, on their own computer,
never with the image, and shares
the private key with at least one other trusted holder, so it is never
held by one person only
([operations specification](../specs/stewardship/operations/spec.md#backup-encryption-key);
the [runbook](stewardship-backup-runbook.md#the-key) has the commands).
A deployment that still has the X25519 key of earlier releases moves to
this key once, in an attended upgrade, after which its older sets are
deleted and the old private key is destroyed
([Switching to the openssl key](stewardship-backup-runbook.md#switching-to-the-openssl-key)).
The scheduler's operational collection opens the existing
`backup_rpo_breach` incident when no backup completed in the last 24 hours
and resolves it when one has, and the `backup_key_changed` incident
(CRITICAL) for two days after a backup sealed to a different public key
than the one before it, as the
[runbook](stewardship-backup-runbook.md#the-key) explains. Source snapshot
retention, which runs with each ParishSoft refresh, has its own
`source_retention_failing` incident (WARNING, escalating) when three
refreshes in a row skipped it, or when the last 12 all stopped it at its
time or lock limits, removed nothing and left old work waiting, as the
[launch runbooks](stewardship-launch-runbooks.md#parishsoft-outage)
describe. The migration profile and `database-grants`
admit a configured deployment when a backup completed within that window.
`retarget-image` re-renders every generated document, so a release whose
renderer changed reaches a deployment through the same command.

Off-host copying is either the operator's own cron job over the sealed
files or the optional
[copy to Google Drive](stewardship-backup-runbook.md#off-site-copies-to-google-drive)
that the same `backup-worker` run makes after a successful backup, as the
Google Workspace delegated user. That copy uploads only the sealed files and
the manifest, records each outcome in `stewardship_backup_upload`, and raises
`backup_offsite_failed` while the newest attempt has failed. The profile
reaches Google through the application egress network, even when off-site
copies are off (the Compose file does not change with configuration). That
widens the trust boundary: the profile reads every database row and the
whole credentials tree, and before this it had no network route out. The
v1 scope accepts this; restricting its egress to Google's API hosts is
later hardening. The Google
Workspace credential installer answers the Administrator's "Test access"
checks, because the web application has neither the key nor egress.

## Design

### Sealed to a key the host never holds

Each output is an AES-256-GCM stream in 8 MiB chunks whose nonces are their
positions, so a chunk cannot be dropped, moved or repeated undetected and a
truncated or appended file is refused. Its key is never written: each file
carries a fresh ML-KEM-1024 encapsulation to the parish's public key, and
the file key is derived (HKDF-SHA-384) from the shared secret, which only
the parish's private key recovers, and the file's header (the
[sealed file format](../specs/stewardship/operations/spec.md#sealed-backup-files)).
There is no backward compatibility: a set an earlier release sealed is
refused. The header
names the recipient key's fingerprint, so a wrong key is a clear refusal
before any chunk is read, and its digest is the first authenticated chunk,
so a header rewritten around the same chunks is refused. The encryption is
anonymous: anyone holding the public key, which is a plain
credential file, can produce a file that opens. A set's origin is therefore
proved by its manifest digest, which the backup records in its row and
prints for the operator to keep off the host, and which the restore drill
compares; this is a known v1 limitation in place of a host-held signing key.
The first public key is installed as the `backup_data`
credential file by hand, since it is not secret and no installer flow exists
for it. An Administrator may replace it from the portal's **Backup
encryption key** page after proving they hold the new private key: the page
shows a fresh encapsulation to the new key, and `openssl`, on the key's own
computer, prints a short code of its shared secret to paste back. The key is
then stored in the applied configuration, and each backup run reads it there before it starts, falling back to the file
only while none is set (the
[Admin portal specification](../specs/stewardship/admin-portal/spec.md#parish-and-integration-configuration)
has the design and the
[runbook](stewardship-backup-runbook.md#replacing-the-key) the steps). The
private key is made owner-only by `openssl` on the parish's own computer,
kept off the host, and never read by the application.

### The whole trees, read-only, by one identity

The backup profile is neither an online role nor an offline profile. It
mounts the configuration, credentials and media trees read-only, its output
directory read-write, and nothing else beyond its own inputs, admitted from
kernel mount evidence like every other profile; it holds the startup
interlock shared, so it cannot overlap offline work and offline work cannot
start under it. Its SQL identity, `pk_stewardship_backup_worker`, reads every
table through `pg_read_all_data` (granted with inheritance, since the login is
`NOINHERIT`), bypasses row-level security, because `pg_dump` runs with row
security off and PostgreSQL refuses that for a login bound by a forced
policy, and may insert and read back its own record and nothing else, which
provisioning verifies, table and column privileges alike, instead of the
ordinary grant comparison; the command proves that identity before it dumps
or records, as every other database client does. Before each run it also
refuses any write grant beyond its own records, `EXECUTE` on a definer
routine, use or update of a sequence, `CREATE` on a schema or the database,
another role's membership in the login, any object the login owns,
foreign-data `USAGE` (#389), and a parameter privilege reaching the login
(#845). The v1
launch scope accepts this reduced escrow, a read-only view sealed to a
human-held key, in place of the deferred operator escrow workflow.

### The record is the evidence

Only a completed run inserts a row, after every output is durable, so a row
never names a set that does not exist and a failed run leaves absence plus a
failed set directory without a manifest. The row holds sizes, digests, the
recipient fingerprint and the application version, never a path or a
credential, and is append-only. Two readers use it: the scheduler's
collection, which wakes itself when the newest row is older than 24 hours
(nothing else produces this incident, so an idle deployment must notice the
first overdue night on its own), opens the incident, and, before any row
exists, does so only in Production, so a Testing install is not paged before
its nightly backup is set up; and the offline upgrade commands, which admit a
configured deployment only when a row completed within the same window and
otherwise refuse with the generic line plus a process-log line whose
failure kind is `upgrade_backup_required`. The day-long window is the operations
specification's; the reduced form of the deferred upgrade admission is that
this evidence stands in for verified restore evidence, which the runbook's
tested restore supplies by hand.

### Retargeting re-renders

The retarget command now re-derives every generated document from the
recorded inputs by the code that is running and rewrites those that differ,
so a release that changes a per-service document or the ingress document is
applied the same way as one that changes only the image; passwords and the
broker ACL are generated once and kept, and only the deployment inputs may
not differ, compared after the recorded document is re-read in memory by the
running loader so that a newly defaulted field is not an operator change.
Retargeting does not create what a release newly needs: this release adds a
SQL login and its password, the backups directory and a baseline table, so a
deployment provisioned before it is reinstalled under the pre-production
policy, as the deployment runbook says.

## Schema

One added table, `stewardship_backup_run`, with its append-only guard and its
primary key as the only index (the table holds one row per night and both
readers take the newest); the fresh-install baseline and fingerprint are
updated under the pre-production policy. No other object changes.

## Focused validation

- Database-free: every chunk boundary of the sealed format roundtrips and a
  wrong key, truncation, appended data, a flipped byte, a swapped chunk and a
  broken header are refused; the backup profile's mount inventory is exactly
  the two trees, the output and its inputs, and a missing tree, a writable
  tree, an extra mount, a writable root, another role, another secret or an
  output inside a tree is refused; a set is written sealed, both outputs open
  with the private key, the archive holds the configuration and credentials
  files and no backups, the manifest names sizes and digests and the record
  matches; retention keeps the newest thirty dated sets and leaves other
  directories alone; a symlink in a tree, a missing key and a failed dump
  record nothing; the dump step needs `pg_dump`, passes the password only
  through the environment and runs as the backup identity; the console makes
  a key, opens a set with it and refuses generically; provisioning's operator
  admission and the migration command accept a configured database only with
  a recent recorded backup; the rendered topology carries the backup profile
  and every other profile keeps its mounts; retargeting rewrites differing
  generated documents and still refuses changed inputs and missing passwords.
- PostgreSQL: the backup identity inserts one row and cannot update, delete or
  insert an invalid one; the overdue incident opens for a Production install
  without a backup and for any install whose newest backup is stale, resolves
  when a fresh one is recorded, and does not open for a Testing install with
  none; the admission accepts a run inside the window and not one outside;
  the worker and scheduler read the record and cannot write it; the
  operational collection and due-work suites still pass.
- The schema audit shows one added table, one function, one trigger and one
  index (the primary key); ruff, formatting, Markdown lint and migration drift
  pass.
- The real `pg_dump` runs only in the application image. Since #305 the
  operational CI job's Production scenario with a completed setup wizard
  also restores a real set end to end with that image's own tools (see the
  runbook's [restore drill](stewardship-backup-runbook.md#restore-drill));
  the runbook's human drill still covers what CI cannot: a real host, the
  kept copies of the key, Google Drive and the mail-provider review.

## Checkpoint

Implementation, focused validation and the
[review rounds](stewardship-backup-reviews.md) are complete; full exact-head
CI, DCO and protected delivery remain open. No deployment,
release, live-provider write or database deletion is authorized by this
increment.

## Protected delivery

PR #94 delivered candidate `730ef871`, three logical commits plus the PR #93
receipt, the CI smoke-set rotation and one standalone CI correction, whose
tree `1a678ef9` is identical to the retained commit-by-commit review history
on `pr/stewardship-backup-reviewed` and to the landed tree. The first
exact-head candidate, `6e9019c0`, failed its run `35716462944`: the backup
console test left a logging handler bound to a finished capture stream, so
later CLI tests in the same process saw a logging error carrying their
private input, and the outbox boundary suite still expected the backup
identity to hold no grants. The correction stubs the logging setup in that
test and asserts the backup identity's one-table bundle; the fifth,
correction-only review check covered it and validated nothing. The five
[review/fix rounds](stewardship-backup-reviews.md), three full rounds and two
correction checks, were single-source under the exemption, with every
accepted finding fixed. Exact-head ready-candidate CI `35720223782` and DCO
passed all 25 checks, from 11:13:12 to 11:31:55 UTC on September 22, 2026
(18 minutes 43 seconds). `origin/main` had no intervening commits since the
candidate's base `e2c97abd`. Protected auto-merge landed as `ad43c0d9` at
11:32:12 UTC and was verified on freshly fetched `origin/main`, whose second
parent's tree is the candidate's, before the next increment started. This
used the standing delivery authority, without deployment or release; no
backup ran against a live deployment. The failed and cancelled runs are not
counted as acceptance.

The v1 backup increment is delivered. The launch scope continues with the
[human-run smoke tools](stewardship-smoke-tools.md).
