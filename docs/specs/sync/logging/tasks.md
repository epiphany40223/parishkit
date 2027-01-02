# ParishKit Sync — Logging and audit tasks

Implementation tasks for the [logging spec](spec.md), tracked in
[#2215](https://github.com/epiphany40223/parishkit/issues/2215) (epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205)). The work
lands as four pull requests, one per phase. Every pull request but the last
says `Refs #2215`; the last says `Closes #2215`.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Design decisions

- **The audit seam stays source-compatible.**
  `parishkit.sync.audit.record(action, *, actor, target, outcome, details)`
  keeps its signature and meaning, so no caller changes. It gains one
  optional keyword, `module` (default empty), for the Audit page's module
  filter. The table keeps its name (`sync_audit_auditrecord`), because
  tests and pages already read it.
- **Audit is never queued.** `audit.record` writes synchronously, inside
  the caller's transaction, so an audit record commits or rolls back with
  the change it records. A crash can lose a log line, never an audit
  record. Only log records go through the queue below.
- **Log table:** `LogRecord` in a new app, `parishkit.sync.logbook` (app label `sync_logs`; not `sync/logs/`, which the repository's `.gitignore` hides), holds:
  - an integer `id` (the tail cursor);
  - `at` (UTC), `level` (the number) and `logger`;
  - `module`, `job`, `run` and `step` (empty when unknown);
  - `source`: `web`, `scheduler`, `host` or `job`;
  - `message`;
  - `fields` (JSON).
  Indexed on `at` and on (`module`, `at`).
- **Full-text search:** an FTS5 external-content table over each of the
  log and audit tables, kept in step by SQLite triggers. The log index
  covers message and fields; the audit index covers action, target and
  details. Retention deletes index entries with their rows.
- **Append-only audit, enforced in SQLite:** `BEFORE UPDATE` and
  `BEFORE DELETE` triggers on the audit table `RAISE(ABORT, …)` unless a
  one-row gate table is open; so does a `BEFORE INSERT` trigger on an
  insert naming an existing `id` (`INSERT OR REPLACE`). Only retention opens the gate, inside the same
  `IMMEDIATE` transaction that deletes, and closes it before committing, so
  no other connection ever sees it open. The model's own refusals stay as a
  first line of defence.
- **The log handler never writes inside the caller's transaction.** A
  Django connection holds SQLite's write lock for its whole `atomic()`
  block, so a second connection in the same thread would wait on itself.
  `SyncLogHandler` puts each record on a bounded in-process queue. One
  writer thread drains the queue in batches, on its own connection, in short
  transactions. The queue is only a buffer: what is not yet written when
  the process stops is lost. The handler flushes at exit, so host commands
  lose nothing on a normal exit. A full queue drops records and counts
  them, and the count is logged once it drains. A failed write goes to
  stderr and never raises into the caller. The handler skips its own
  logger, to avoid recursion. The tests' in-memory database is invisible
  to a second connection, so there the writer has no thread: rows wait in
  the queue until `logbook.flush()` writes them through Django's connection.
  The thread itself is tested against a temporary database file.
- **Context:** `logbook.context(module=, job=, run=, step=)` is a context
  manager built on `contextvars`. It fills those columns for every record
  logged inside it, so #2214 sets the run context once.
  `extra={"fields": {...}}` supplies a record's JSON fields. Child `log`
  events from #2214 arrive through the same handler with `source="job"`.
- **No secrets.** Records hold what callers pass. Before a record is
  queued, its JSON field names are checked for secret words anywhere in
  them (`password`, `secret`, `token`, `key`, `authorization`, `cookie`,
  `credential` and a few more; see the
  [spec](spec.md#writing-log-records)), and any such value is replaced
  with `[redacted]`. The leak tests from #2213 extend to log rows,
  the full-text index and exports, in every encoding.
- **Console:** the console (stderr, as before) gets WARNING and above,
  plus records marked `extra={"console": True}` (run summaries).
  Everything at INFO and above goes to SQLite. DEBUG records are not
  stored.
- **Retention runs in the web worker, one pass at a time.**
  `logbook.retention.start()` is called from gunicorn's `post_worker_init`,
  beside `reencrypt.start()`. A daemon thread runs one pass at start and
  then every hour.
  - `post_worker_init` runs in every worker, so a pass first takes a
    database lease. The lease is one row holding the holder and an expiry.
    It is taken in a short `IMMEDIATE` transaction and renewed while the
    pass runs, so only one process runs a pass at a time. A crashed
    holder's lease expires. The early trigger takes the same lease.
  - `reencrypt.start()` gets the same lease if it lacks one.
  - Retention also runs a pass early when the writer thread sees the
    database plus WAL pass 90% of the cap (checked at most once a minute).
  - A pass never holds a transaction for long: it deletes in batches of
    500 rows, one transaction per batch, with a short pause between
    batches. Age batches go in (`at`, `id`) order, so they read the `at`
    index, never the whole table. `incremental_vacuum` returns at most
    2,000 pages per statement, with the limit check, lease renewal and
    pause between statements too.
  - Deleting logs for size stops short when the other data alone takes
    the trim's target (80% of the cap): the `non_log` alert says so
    instead of the log shrinking to nothing.
  - Checkpoints are `PASSIVE`; a `TRUNCATE` follows only once the WAL is
    all copied in, with a 100 ms lock wait for that statement alone, so a
    checkpoint never holds writers up while it waits for a reader.
  - A pass that finished but left the early trigger's condition standing
    quiets early passes for 15 minutes; hourly passes go on.
  - A re-encryption start that finds the lease held waits for it to
    expire and tries again (3 tries), since a run killed mid-way never
    releases it.
  - Each pass has a 5-minute wall-clock limit. A pass that stops at the
    limit logs what it was doing, the limit and the time elapsed.
  - Moving this onto the scheduler is
    [#2214](https://github.com/epiphany40223/parishkit/issues/2214)'s
    choice; the entry point stays the same.
- **Sizes:** the database size is `page_count × page_size`, plus the WAL
  file's size on disk. New databases are created with
  `auto_vacuum=INCREMENTAL`, so `PRAGMA incremental_vacuum` returns the
  pages freed by each batch. A database that predates this is converted
  once at start by a `VACUUM` (Sync is not deployed yet, so every database
  is small). The connection sets `journal_size_limit` (64 MB).
  A checkpoint (see above) runs after each pass, and whenever the WAL
  passes 64 MB.
- **Retention limits** are stored in `CoreSettings` and changed on
  Settings' Logs page:
  - logs: 90 days;
  - the size cap: 1 GB, with a floor of 100 MB;
  - audit records: 730 days (two years, as the prototype says).
- **Alerts:** retention keeps its findings in one `LogHealth` row: non-log
  content above a quarter of the cap; the cap still exceeded after a full
  pass; free disk below 10% of the disk, but at least 1 GB and at most 5 GB. `logbook.alerts()`
  returns them for the Dashboard to show. Each finding is sent once, when
  it starts, through `parishkit.sync.notify.send`. `/health` reports a
  warning while any finding stands, and never says what it is.
- **Reads are short.**
  - Search pages read with keyset pagination by `id`, one page per read
    transaction. "Showing 1–50 of N" comes from a count in the same short
    read.
  - The tail read returns the records after a given `id`, at most 200 at a
    time.
  - Exports stream in chunks of 1,000 rows, one read transaction per chunk,
    so a WAL checkpoint can always complete between chunks.
- **Search syntax:** the person's text is split into words and "quoted
  phrases". Each one is quoted for FTS5, with embedded quotes doubled. The
  terms are joined with AND, and a trailing `*` on a word means a prefix.
  The query always goes in as a bound parameter, so no input can raise a
  syntax error. An unbalanced quote, or text with no searchable words,
  gets a plain-language message. If SQLite still refuses the query, the
  person gets "Sync couldn't search for that. Try fewer or simpler words."
  and the error is logged, never a 500.
- **Exports:**
  - JSON Lines, and CSV with a header row.
  - The filename has the kind and date, such as `sync-logs-2026-11-30.csv`.
  - CSV cells that start with `=`, `+`, `-`, `@`, a tab or a carriage return
    get a leading `'`, so a spreadsheet does not run them as formulas.
  - Each export is audited as `logs.exported` or `audit.exported`, with the
    filters and the row count, never content.
  - The answer is `no-store`.

## Tasks

- [x] **1** Tables, the real audit record and the log handler (`pr/sync-logging-tables`, Refs #2215)
  - [x] **1.1** The `parishkit.sync.logbook` app and `LogRecord`. Its migration creates the FTS5 table and its sync triggers. The audit migration adds `module` (indexed with `at`), the audit FTS5 table and triggers, the gate table, and the append-only triggers. Tests: a raw-SQL `UPDATE` or `DELETE` on the audit table outside the gate is refused; inside the gate it works; the gate is closed again afterwards. The FTS indexes follow inserts and deletes.
  - [x] **1.2** `audit.record(..., module="")`, still source-compatible.
    - Every existing caller passes unchanged. Worker 2 has been told about the new keyword.
    - It stays synchronous inside the caller's transaction and is never queued.
    - `last_at` is unchanged.
    - Tests: a change whose transaction rolls back leaves no audit record; a committed change always has its audit record, with no flush needed.
  - [x] **1.3** `SyncLogHandler`, the writer thread, `logbook.context()`, the field redaction, the flush at exit and the dropped-record count. LOGGING routes `parishkit.sync` to SQLite at INFO and above. The console filter passes WARNING and above plus `console=True`. Host commands flush before exit. Tests:
    - records land with their context and source;
    - a record logged inside `transaction.atomic()` is written after the block ends, and the logging call doesn't wait;
    - a failing write never raises;
    - a full queue counts what it drops;
    - redaction covers each secret field name;
    - the console filter;
    - no secret in a row or the FTS index, in any encoding.
  - [x] **1.4** Docs: the logging spec (tables, gate, the queued handler for logs against the synchronous audit, context, console, redaction), the core tasks' seams table (`audit.record`'s `module`; the logging seam), and this file.
- [x] **2** Retention, sizes and alerts (`pr/sync-logging-retention`, Refs #2215)
  - [x] **2.1** Settings fields and pragmas.
    - `CoreSettings` fields for the three limits, with the defaults and the floor.
    - The connection pragmas: `journal_size_limit`, and `auto_vacuum=INCREMENTAL` for new databases.
    - The one-time `VACUUM` conversion at start. It runs only when `auto_vacuum` isn't already INCREMENTAL, and it logs.
    - Tests: a new database is incremental; an old one is converted once, with a log record.
  - [x] **2.2** `logbook.retention`: a pass in batches.
    - Logs past their age, then audit records past theirs (through the gate).
    - Then the oldest logs until the database plus WAL is under the cap, with `incremental_vacuum` after each batch and `wal_checkpoint(TRUNCATE)` at the end.
    - The 5-minute limit, with the abort logged (what, the limit, the time elapsed).
    - Tests, using a small cap and real files in a temp directory:
      - the file shrinks;
      - the WAL is counted;
      - audit records outlive logs;
      - a pass that hits its limit logs the abort and resumes next time;
      - no batch holds the write lock longer than a set bound, so a concurrent writer is not starved.
  - [x] **2.3** Starting and triggering passes, under the lease.
    - `retention.start()` from `post_worker_init`: a pass at start, then hourly.
    - An early pass when the writer sees 90% of the cap.
    - Each pass takes the lease and renews it while running.
    - `reencrypt.start()` gets the same lease if it lacks one.
    - Tests:
      - two concurrent runners make only one pass;
      - an expired lease is taken over;
      - the early trigger.
  - [x] **2.4** Alerts.
    - `LogHealth`, filled by a pass: non-log content above a quarter of the cap; still over the cap after a pass; low disk.
    - `logbook.alerts()`, and the notify call made once per finding.
    - The `/health` warning, which never says which finding.
    - Tests for each finding, its start and its clearing, and the notify call made once.
  - [x] **2.5** Docs: the logging spec's Retention and Low disk with the numbers above, including the audit default of two years, and the deployment spec's disk budget link.
- [x] **3** Search, tail and export (`pr/sync-logging-search`, Refs #2215)
  - [x] **3.1** `logbook.query`: one filter object for logs and audit. Its parts are the time range, level and above, module, job, run, step, actor (audit only) and search text, read from and written to a query string, so filters live in the page address. Search pages use keyset pagination by `id` with a count; the tail returns records after an `id`. Tests: each filter, pages that stay stable while rows are added, the tail, and a short read transaction per page.
  - [x] **3.2** The search syntax above. Tests: words, phrases, prefixes and embedded quotes; an unbalanced quote; nothing searchable; FTS operators typed as text (`AND`, `NEAR(`, `col:`, `^`) found literally. Fuzzing: arbitrary text never raises, and the page answers 200 with results or a message, never a 500.
  - [x] **3.3** Streamed exports.
    - JSON Lines and CSV, chunked, with the formula protection.
    - Audited without content; `no-store`; the filename.
    - Tests:
      - memory stays flat on a large export (a generator, with no list built);
      - a checkpoint completes while an export is streaming;
      - each formula prefix is protected;
      - the audit record holds no content;
      - exports carry no secret in any encoding.
  - [x] **3.4** Docs: the logging spec's Search and export (syntax, tail, exports), and the UI spec's back-end list items for #2215 marked as specified.
- [x] **4** The Logs and Audit pages (`pr/sync-logging-pages`, Closes #2215)
  - [x] **4.1** The Logs page, per the [prototype](../ui/prototypes/logs.html):
    - the retention line;
    - the filters (presets, a custom range in the browser's zone, as UI-R-018 requires), held in the page address;
    - Apply filters and Clear filters;
    - results with level icons and words, and each row's fields expanded in place;
    - the pager, with rows per page;
    - Export CSV and Export JSON Lines, with their preparing, ready and failed states;
    - a "Newer records" control that reads the tail in place (live refresh waits for [#2460](https://github.com/epiphany40223/parishkit/issues/2460)).
  - [x] **4.2** The Audit page, using the same viewer: actor, what happened and module, its own filters and export.
  - [x] **4.3** Settings: a Logs section with the three retention limits, validated in place (UI-R-010), and audited.
  - [x] **4.4** Browser tests: axe at 320 and 1440 px in both schemes; filters surviving a reload; the expand control; the pager; export downloads; a search syntax message. Plus the DejaVu Linux run.
  - [x] **4.5** Docs: the UI spec's Logs and Audit section (any changes the build settles), and the spec cross-links.
  - [x] **4.6** Results first ([#2517](https://github.com/epiphany40223/parishkit/issues/2517)), per the prototype as it is now: one filter bar with More filters, the exports and how long records are kept in the heading, and one line about the results. The first row shows without scrolling at 1280×800 and 360×740 (`tests/sync/browser/test_logs_layout_browser.py`).
