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
  Defaults: 90 days and 1 GB; administrators can change both.
- The size cap applies to the **whole database file**, not just the log
  table: logs, their full-text index, audit records, config revisions,
  credentials and module state together. Retention trims the oldest logs
  (and their index entries) until the file is under the cap, so the
  database, and the pre-update snapshot of it (see
  [deployment](../deployment/spec.md#disk-budget)), stay within it.
- Everything else is small (config documents and credentials are
  kilobytes). If non-log content alone grows past a quarter of the cap, an
  alert says so instead of letting log retention shrink to nothing.
- Deletion runs in small batches with incremental vacuum, so the database
  file actually shrinks.
- **WAL counts too.** The cap covers the main file **plus** its write-ahead
  log. The portal sets SQLite's `journal_size_limit` and runs a
  `wal_checkpoint(TRUNCATE)` after each retention pass and whenever the WAL
  passes a threshold. Long reads cannot pin the WAL: log search pages and
  exports read in short transactions (one page or chunk at a time), so a
  checkpoint can always complete. If the combined size still nears the cap,
  retention runs early and an alert fires.
- Audit records are kept longer than logs (they are small).
- Logs can contain parishioner names and email addresses. Modules log counts
  and identifiers in routine records and names only where a person needs
  them (for example, the members added to a group).

## Console output

Only run summaries and errors go to the console (stderr, beside gunicorn's
own log): WARNING and above, plus records logged with
`extra={"console": True}`. The full detail lives in SQLite. Podman sends the
console to journald, which bounds it (see
[deployment](../deployment/spec.md#disk-budget)).

## Low disk

The portal checks free space regularly. Below a threshold it raises a
dashboard alert and a notification.

## Shared code

Reuse the shared `parishkit.logging` structured-logging helpers where they
fit.
