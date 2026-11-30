# ParishKit Sync — Logging and Audit

What Sync records, how administrators search and export it, and how long it
is kept. Overview: [Sync spec](../spec.md).

## Log

- What happened: structured records with time, level, module, job, run, step,
  message and JSON fields.
- Sources: the web process, the scheduler, host commands and child `log`
  events (see [jobs](../jobs/spec.md#progress-protocol)).
- Stored in SQLite with an FTS5 index for full-text search. SQLite 3.46.1 in
  the base image supports FTS5, JSON, JSONB and WAL (verified 2026-10-25).

### Log table

`LogRecord` (app `parishkit.sync.logbook`, table `sync_logs_logrecord`) holds an
integer `id` (the tail cursor, never reused), `at` (UTC), `level` (the
number), `logger`, `module`, `job`, `run` and `step` (empty when unknown),
`source` (`web`, `scheduler`, `host` or `job`), `message` (with any
traceback) and `fields` (JSON). It is indexed on `at` and on (`module`,
`at`). An FTS5 external-content index over `message` and `fields` is kept in
step by insert, update and delete triggers, so retention's deletes remove
index entries with their rows.

### Writing log records

Code logs with `logging.getLogger("parishkit.sync.<area>")`. Sync's records
at INFO and above go to the log table; DEBUG records are not stored. Of
Django's own records only errors (`django.request`, `django.security`) are
stored.

- **Queued, never in the caller's transaction.** A Django connection holds
  SQLite's write lock for its whole `atomic()` block, so the handler only
  puts the record on a bounded in-process queue and returns. One writer
  thread per process drains it in batches, each in a short `IMMEDIATE`
  transaction on its own connection to the same file, with the same pragmas
  and busy timeout. A record logged inside a transaction is written after
  it ends, and the logging call never waits.
- **Only a buffer.** What is not yet written when the process stops is lost.
  The queue is flushed at exit, and `parishkit-sync` host commands flush it
  before they return, so they lose nothing on a normal exit. A full queue
  drops records and counts them; the count is written as a warning record
  once the queue drains. A failed write is reported on stderr and never
  raises into the caller, and the writer never logs into itself.
- **One bad record loses only itself.** Values SQLite would refuse are
  stored as text: `NaN` and the infinities as `"NaN"`, `"Infinity"` and
  `"-Infinity"`, and a lone surrogate as its `\udcxx` escape. A batch that
  still fails on its rows is written again row by row, so only the bad row
  is lost (and reported).
- **No writer thread in the gunicorn master.** `parishkit-sync serve` forks
  the worker from its master, and a fork with a live thread can leave the
  child holding that thread's locks. So the master's startup records are
  written through Django's connection before the connections are closed
  and gunicorn starts; only the worker (and host commands) run the thread.
- **Context.** `parishkit.sync.logbook.context(module=, job=, run=, step=,
  source=)` tags every record logged inside it (it follows the current
  thread), so a run sets its context once. `extra={"fields": {...}}` gives
  a record its JSON fields and `extra={"source": "job"}` its source. The
  source is `web` by default, and `host` in host commands.
- **No secrets.** Records hold what callers pass, so callers never log
  secrets. As a safety net, before a record is queued any field whose name
  holds a secret word anywhere (`password`, `passwd`, `passphrase`,
  `secret`, `token`, `key`, `apikey`, `authorization`, `cookie`,
  `credential`, and their plurals; `keys` only after another word, as in
  `api_keys`), or the pair `auth`/`oauth` then `code`, has its value
  replaced with `[redacted]`, at any depth. Names split into words at
  separators, camelCase, acronyms and digits, so `APIKey`, `PGPassword`,
  `password2`, `oauth2_code`, `password_hash` and `private_key_pem` are
  secret. A secret word followed by a word that says the field is about
  the secret (`id`, `count`, `type`, `name`, `url`, `fingerprint`, …) is
  kept: `key_id`, `token_count`, `cookie_name`. The list is in
  `parishkit.sync.logbook.handler`.

## Audit

- Who did what: sign-ins, setting changes, config saves and reverts,
  credential set, reveal and delete, Run now, Preview, Cancel, enable,
  disable, schedule changes, update actions.
- Written by `parishkit.sync.audit.record(action, *, actor, target, outcome,
  details, module)`. `module` names the module the action was about (empty
  when none), for the Audit page's module filter.
- **Synchronous, unlike the log.** An audit record is written in the
  caller's transaction, never queued, so it commits or rolls back with the
  change it records. A crash can lose a log record, never an audit record.
- **No secrets, with a narrow safety net.** Callers never pass secrets in
  details. Because nobody can edit an audit record afterwards, a detail
  under an exact secret name (`password`, `secret`, `client_secret`,
  `token`, `access_token`, `refresh_token`, `api_key`, `apikey`,
  `private_key`, `key_material`, `value`; any case, any depth) is stored as
  `[redacted]`, and a warning names the action and the key, never the
  value, so the caller gets fixed. Only exact names, unlike the log's
  word matching, so details such as `credential`, `key_id` and
  `fingerprint` keep their values. A test checks every `audit.record` call
  site's literal detail keys against the list.
- An FTS5 external-content index covers action, target and details, kept in
  step by triggers like the log's.
- Append-only: the application never updates or deletes audit records except
  through retention. SQLite enforces it: `BEFORE UPDATE` and `BEFORE DELETE`
  triggers on the table abort the statement unless a one-row gate table is
  open, and so does a `BEFORE INSERT` trigger on an insert that names an
  existing record (`INSERT OR REPLACE`, whose delete fires no trigger). Only retention opens the gate (`audit.retention_gate()`), inside the
  transaction that deletes, and shuts it before that transaction commits,
  so no other connection ever sees it open. The model's own refusals stay
  as a first line of defence.

## Search and export

- Filters: time range, level, module, job, run, step, actor (audit), plus
  full-text search.
- Export of the filtered result as JSONL or CSV; exports are audited.

## Retention

- Logs are deleted at an **age limit or a size cap, whichever comes first**.
  Defaults: 90 days and 1 GB (the cap cannot be set below 100 MB, and
  no age limit above 36,500 days, so "keep forever" never overflows a
  date).
  **Audit records are kept two years** (730 days) by default, longer than
  logs (they are small), and only their age removes them. Administrators
  change all three on the Settings page; they are stored in
  `CoreSettings` (`log_max_age_days`, `log_size_cap_bytes`,
  `audit_max_age_days`).
- The size cap applies to the **whole database file**, not just the log
  table: logs, their full-text index, audit records, config revisions,
  credentials and module state together. Retention trims the oldest logs
  (and their index entries) until the file is under the cap, so the
  database, and the pre-update snapshot of it (see
  [deployment](../deployment/spec.md#disk-budget)), stay within it.
- **WAL counts too.** The size is `page_count × page_size` plus the
  write-ahead log file's size on disk. Every connection sets SQLite's
  `journal_size_limit` (64 MB), so a reset WAL is truncated to that, and a
  pass ends with a checkpoint. Long reads cannot pin the WAL: log search
  pages and exports read in short transactions (one page or chunk at a
  time), so a checkpoint can always complete.
- **Checkpoints never hold writers up.** A `wal_checkpoint(PASSIVE)` copies
  the WAL into the database without waiting. Only once it has copied all
  of it does a `wal_checkpoint(TRUNCATE)` empty the file, and that one
  (which holds the write lock while it waits for readers) waits at most
  100 ms for a reader, its lock wait lowered for that statement alone. A
  reader still busy then just leaves the WAL to be reused from its start.
- **A pass** (`parishkit.sync.logbook.retention.run_pass`):
  1. converts a database that is not yet `auto_vacuum=INCREMENTAL` with a
     one-time `VACUUM`, and logs it (the modes before and after, and the
     time it took). `parishkit-sync migrate` creates new databases
     INCREMENTAL already. It then returns any free pages left over (from
     a pass that stopped part-way, say);
  2. deletes logs past their age, then audit records past theirs (through
     the audit gate, see [Audit](#audit)). These batches take the oldest
     rows in (`at`, `id`) order, which SQLite reads from the `at` index
     alone, so a batch never scans the table under the write lock;
  3. when the database is at 90% of the cap or more, deletes the oldest
     logs until it is under 80% of the cap. Starting at 90% and stopping
     at 80% is the hysteresis: the next trim waits until about a tenth of
     the cap has filled again. Only the main file counts here, after a
     checkpoint: deleting logs cannot shrink the WAL. While a reader's
     snapshot keeps the WAL from being copied in, the trim waits for the
     next pass, since its deletes would only grow the WAL. When everything
     but the logs already takes 80% of the cap, deleting logs could not
     get there, so none are deleted for size (only their age removes
     them), and the `non_log` alert says why;
  4. checkpoints the WAL and records its findings (see
     [Alerts](#alerts)).
- **Small steps.** Deletion runs in batches of 500 rows, each in its own
  short `IMMEDIATE` transaction that also does a bounded FTS5 merge (an
  FTS5 delete only adds a marker, so without merging the index would grow
  as rows go). `PRAGMA incremental_vacuum` returns each batch's freed pages,
  so the file actually shrinks, at most 2,000 pages per statement. After
  every batch and every vacuum statement the pass checks its limit, renews
  its lease and pauses briefly, which lets the log writer and the web
  process in. A pass stops after 5 minutes and logs what it was doing, the
  limit and the time elapsed; the next pass carries on.
- **When.** `retention.start()`, from gunicorn's `post_worker_init` (never
  in the gunicorn master), runs passes on a daemon thread: one at start,
  then hourly. The log writer thread checks the database plus WAL at most
  once a minute and, at 90% of the cap or with a WAL past 64 MB, wakes the
  retention thread for an early pass; the writer never runs a pass itself.
  A pass that finished but left the database at 90% of the cap or the WAL
  past 64 MB (other data fills the cap, or a reader kept the WAL from
  emptying) quiets the early trigger for 15 minutes, since a pass a minute
  later could do no better; hourly passes go on.
  [#2214](https://github.com/epiphany40223/parishkit/issues/2214) may move
  passes onto the scheduler; `run_pass` stays the entry point.
- **One pass at a time.** `post_worker_init` runs in every worker, so a pass
  first takes a database lease (`parishkit.sync.logbook.lease`): one row per
  job, holding the holder (host, process and a random part) and an expiry,
  taken in a short `IMMEDIATE` transaction. The lease lasts 10 minutes
  (twice the pass limit), is renewed after every batch and is released at
  the end, so a crashed holder blocks passes for at most 10 minutes. The
  early trigger's pass takes the same lease. Credential re-encryption
  (`reencrypt.start()`, see the
  [credential store](../credential-store/spec.md)) takes a lease of its own
  the same way. Its run takes seconds, so its lease is not renewed. A
  worker killed mid-run never releases it, and re-encryption only runs at
  a start, so a start that finds the lease held does not give up: it logs
  that the holder may be a run that died, waits until the lease expires
  (plus 5 seconds), and tries again, while records are left on older
  keys, up to 3 tries; then it logs that it gave up, and the next start
  carries on.
- Everything else is small (config documents and credentials are
  kilobytes). If non-log content alone grows past a quarter of the cap, an
  alert says so instead of letting log retention shrink to nothing. If
  non-log content cannot be measured (SQLite's `dbstat` is missing), no
  logs are deleted for size, and a warning says why; their age still
  removes them.
- Logs can contain parishioner names and email addresses. Modules log counts
  and identifiers in routine records and names only where a person needs
  them (for example, the members added to a group).

### Alerts

Each pass records what it found in the one `LogHealth` row:

- non-log content (everything but the log table, its indexes and its
  full-text index) above a quarter of the cap;
- the database still over the cap after a pass that finished (a pass that
  stopped at its limit leaves this finding as it was);
- low disk (see [Low disk](#low-disk)).

`parishkit.sync.logbook.alerts()` returns the standing findings, each with a
stable code (`non_log`, `over_cap`, `low_disk`) and a plain-language
sentence, for the Dashboard. A finding is sent through
`parishkit.sync.notify.send` once, when it starts; it clears when a pass no
longer finds it, and is sent again if it comes back. `/health` answers
`"storage": "warning"` while any finding stands (and `"ok"` otherwise),
never says which, and still answers 200.

## Console output

Only run summaries and errors go to the console (stderr, beside gunicorn's
own log): WARNING and above, plus records logged with
`extra={"console": True}`. The full detail lives in SQLite. Podman sends the
console to journald, which bounds it (see
[deployment](../deployment/spec.md#disk-budget)).

## Low disk

Every retention pass (hourly, and early ones) checks the free space on the
disk that holds the data directory. Below the threshold it raises the
`low_disk` [alert](#alerts): a dashboard alert and one notification.

The threshold is 10% of the disk, but never less than 1 GB nor more than
5 GB: `max(1 GB, min(10% of the disk, 5 GB))`.

- On the smallest supported VM (8.7 GB) that is 1 GB, the margin in the
  [disk budget](../deployment/spec.md#disk-budget).
- On a 50 GB disk it is 5 GB, and it stays 5 GB on any bigger disk.
  Without the ceiling, a large disk would alarm while it still had tens of
  gigabytes free, and an alert people learn to ignore is worse than none.

## Shared code

Reuse the shared `parishkit.logging` structured-logging helpers where they
fit.
