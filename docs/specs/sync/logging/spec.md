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

The Logs and Audit pages (see the [UI spec](../ui/spec.md#logs-and-audit),
`parishkit.sync.logbook.pages`) read through `parishkit.sync.logbook.query`;
the exports and the tail are in `parishkit.sync.logbook.views`.

### Filters

One filter object, `query.Filters`, serves both pages. It is read from the
page address and written back to it, so filters survive a reload and a
shared link. These query-string names are used:

| Name | Values | Default |
| --- | --- | --- |
| `range` | `1h`, `24h`, `7d`, `30d`, `all` (everything kept) or `custom` | logs `24h`, audit `7d` |
| `from`, `to` | the custom range's ends (below); either may be left out | none |
| `level` | logs only, and above: `debug`, `info`, `warning`, `error` | `info` |
| `module` | a module's name, or `core` for Sync itself (records about no module) | all modules |
| `job`, `step` | logs only; exact | all |
| `run` | logs only; a run number | all |
| `actor` | audit only; exact, such as an administrator's address or `host` | everyone |
| `q` | search text (below) | none |
| `size` | rows per page: `25`, `50` or `100` | `50` |

- **Custom ranges.** `from` and `to` are ISO 8601 date-times with the
  browser's UTC offset, or `Z`: the `datetime-local` input's value plus the
  offset the browser has for that date, such as `2026-11-28T13:05-05:00`.
  Sync stores and compares them in UTC, and writes them back in UTC. A
  value without an offset is refused, because only the browser knows its
  zone ([UI-R-018](../../ui-conventions/spec.md)). Both ends are inclusive.
- **Field errors, never exceptions.** A bad value becomes a field error in
  words the page shows ("Choose a time after From.", "Enter a run number,
  such as 42."), and that filter keeps its default. Audit ignores the
  log-only names, and logs ignore `actor`.

### Pages and the tail

- **Keyset pages.** A page lists records newest first, by `id`. Next asks
  for the records `before` the page's last `id`, Previous for those
  `after` its first; never an offset, so a page stays put while records
  are added. A cursor page that comes back empty, or Previous with less
  than a page above it, shows the first page instead.
- **One short read a page.** A page's count ("Showing 51–100 of N"), its
  position and its rows come from one read transaction (`BEGIN DEFERRED`,
  which takes no write lock and never waits for a writer), over as soon as
  the page is read, so it never pins the WAL (see [Retention](#retention)).
  Sync's transactions are otherwise `IMMEDIATE`, so reads do not use
  `transaction.atomic()`.
- **The tail.** `GET /logs/tail.json?after=ID&<filters>` answers the log
  records after `ID` that the filters match, oldest first, at most 200, in
  one short read: `{"records": [...], "last": ID, "more": true|false}`.
  `last` is the `id` to ask after next time (`ID` itself when nothing is
  new), and `more` says more than 200 were waiting. Each record is as the
  JSON Lines export writes it. The Logs page's "Newer records" reads the
  same records through the page itself (the region `logs-newer`, with
  `after=ID`), as table rows rendered like the page's own, so the rows are
  built and escaped in one place.
- **The Runs page's log** (`GET /runs/?after=ID` for `runs-log`) has the
  newest 200 records with a run after `ID`, at Info and above, oldest first
  (`query.of_runs`). It goes on from the log's newest `id`, whoever's record
  that is, so each read looks only at what was logged since the last. The
  page's first lines begin where its runs started. A run whose start is later
  than what it logged, as the server's clock was put back, is looked for
  among the newest 10,000 records. A message is cut at 500 characters.

### Search syntax

The search box takes words and "quoted phrases". Each is quoted for FTS5,
with any `"` inside doubled, so FTS5's own operators (`AND`, `OR`, `NOT`,
`NEAR(`, `col:`, `^`, `-`, `+`) are plain words. The terms are joined with
AND, and a word typed with a trailing `*` (or a phrase with `*` after its
closing quote) is a prefix. The query is always a bound parameter.

- Outside a phrase, spaces, control characters and lone surrogates separate
  words; a `"` that starts a word opens a phrase, and one inside a word is
  part of it (`O"Brien`). A term with no letter or digit (`-`, `^`, `*`)
  can match nothing the index holds, so it is dropped.
- An unclosed phrase gets "A quote is not closed. Add the closing " or
  remove the opening one."; text with nothing left to search gets "Type a
  word or number to search for."
- If SQLite still refuses the query, the error is logged and the person
  gets "Sync couldn't search for that. Try fewer or simpler words.", never
  a server error.
- There is no OR and no exclusion, so the page's search help offers only
  words, phrases and prefixes.

### Exports

- `GET /logs/export.csv`, `/logs/export.jsonl`, `/audit/export.csv` and
  `/audit/export.jsonl` export what the same filters match, newest first.
- **Streamed.** The answer is a stream read in chunks of 1,000 records by
  keyset, one short read per chunk, so nothing is built in memory and a
  WAL checkpoint can always complete between chunks. The export holds the
  records matching when it starts; newer ones are left out. With search
  text, each chunk asks the full-text index for its next 1,000 matches
  below the last one, so every read stays about a chunk's size however
  many records match; the tail likewise asks only for matches after its
  id.
- **Formats.** JSON Lines: one record's JSON per line. CSV: a header row,
  then one row per record, with fields or details as JSON. Times are
  ISO 8601 UTC with `Z`, and a log record's level is its name (`INFO`).
  A lone surrogate a stored record may hold is written as its `\udXXX`
  escape, so the stream always encodes and never stops part way.
- **Formula protection.** A CSV cell that starts with `=`, `+`, `-`, `@`,
  a tab or a carriage return gets a leading `'`, so a spreadsheet does not
  run it as a formula.
- **The pages' check.** With `check=1`, an export address answers JSON
  instead: `{"filename": ..., "records": N}`, or the refusal below as JSON
  (whoever asks). Nothing is streamed or audited. The pages ask this
  first, then let the browser download the same address without `check`,
  so a file is never held in the page's memory.
- **Name and caching.** The filename has the kind and the date in the
  parish time zone, such as `sync-logs-2026-11-30.csv` or
  `sync-audit-2026-11-30.jsonl`, and the answer is `no-store`. If the
  server doesn't know the saved time zone (an update's zone data can drop
  a name), the date is UTC's, and the check's answer has a `note` that says
  so and where to choose the zone again.
- **Audited.** Each export is audited as `logs.exported` or
  `audit.exported` by the administrator, with the format, the filters (as
  the query string above) and the number of records, never content. The
  count is read first, with the newest `id` to export, and the record is
  written before the first row is sent, so one record says everything and
  an export cut short is still on record. An audit export leaves out its
  own record.

### Refusals

The tail and the exports are GETs behind the usual sign-in: without a
session the in-place helper gets 401 `signed_out` and a browser is sent to
sign in. Like every read, they are served during maintenance. Filters in
error, or a search FTS5 refuses (its `fts5:` syntax errors and an
unterminated string), get 400 with the messages above: JSON
(`error`, `message`, `fields`) for the tail and for the in-place helper, a
page in Sync's frame for a download the browser asked for itself
([UI-R-003](../../ui-conventions/spec.md)). Nothing is audited then.
Any other database error during a search (a locked or damaged database)
is a real failure and is not blamed on the search text.

Every page, tail and export chunk reads in its own short transaction,
except inside one already open (an `atomic()` block, Django's manual
transaction, or an outer read), which it joins and leaves to its owner.

## Retention

- Logs are deleted at an **age limit or a size cap, whichever comes first**.
  Defaults: 90 days and 1 GB (the cap cannot be set below 100 MB, and
  no age limit above 36,500 days, so "keep forever" never overflows a
  date).
  **Audit records are kept two years** (730 days) by default, longer than
  logs (they are small), and only their age removes them. Administrators
  change all three on Settings' Logs page; they are stored in
  `CoreSettings` (`log_max_age_days`, `log_size_cap_bytes`,
  `audit_max_age_days`).
- **A run** of a module's jobs is deleted, with its steps, once it ended
  longer ago than the logs' age limit. The size cap deletes none: runs are
  small, and say how each job did after the logs are gone. For each job, the
  last run with each result stays, whatever its age: how a job is doing is read
  from them, and a failure doesn't end because it is old.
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
