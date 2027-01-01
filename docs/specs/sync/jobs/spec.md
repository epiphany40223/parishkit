# ParishKit Sync — Jobs, Runs and Progress

How Sync schedules module work, runs it in child processes, shares data
between modules and reports progress. Overview: [Sync spec](../spec.md).
Module manifests: [modules](../modules/spec.md#manifest). Process rules:
[process safety](../../process-safety/spec.md) (`PS-R-…`). The work is
planned in [tasks.md](tasks.md).

## Model

- A **run** is one scheduler tick or one manual trigger.
- A run contains **steps**, one per module job, ordered by the dataset graph.
- Each step runs as **one child process**.

Step states: `queued`, `running`, `succeeded`, `failed`, `cancelled`,
`timed_out`, `stalled`, `skipped` (a dependency failed) and `interrupted`
(Sync itself ended it: the portal stopped or restarted mid-run, or an update's
drain limit passed).

## Scheduling

- Each job can be disabled, and each but those that make a dataset has a
  schedule (a default from the manifest, adjustable by the administrator).
- **A job that makes a dataset has no schedule**, and can't be given one. It
  runs only when a job that needs its data is due or asked for, or when a
  person presses Run now. On a schedule of its own it would make data that is
  thrown away.
  - This goes by what its module declares, not by who is installed: any
    `produces` means no schedule.
  - Work that needs a schedule belongs in a job of another module, which
    consumes the dataset, because a module that produces has exactly one job.
  - Small work that goes with making the data stays in the producer, and is
    done whenever it runs. Of the planned modules only the
    [ParishSoft download](../parishsoft-download/spec.md) produces anything,
    and its updates to the current names are such work.
- *Proposed ([Q1](tasks.md#open-questions)):* a schedule is one of four plain
  forms: every so many minutes, every so many hours, daily at a time, or
  weekly on a day at a time, in the parish's time zone. They are written
  `every 30m` (1 to 59), `every 4h` (1 to 23), `daily 07:00` and
  `weekly mon 06:00`.
  - An interval is counted from the start of the parish's day, in real
    minutes. So jobs with different intervals fall due together and share
    their producers, and a clock change neither repeats nor drops a turn.
    The day's last turn is shorter when the interval doesn't divide the day.
  - A time the clocks skip is due at the next minute that exists. One they
    repeat is due once, the first time.
- *Proposed ([Q2](tasks.md#open-questions)):* a job whose time passed while
  Sync was down runs once when it is back, however many times it missed.
  - A job that is new, was turned on, or was given another schedule missed
    nothing: it counts from that moment.
  - When the parish's time zone changes, the next time is counted from the
    job's last turn. No day is lost, but the day of the change can have two
    runs.
  - When the server's clock is put back by up to an hour, no time runs
    twice: a job waits until the clock passes its last turn again. When it is
    put back further, it was wrong before: the job counts from now, so a time
    that it has already run for can run again.
  - When the server doesn't know the saved time zone (an update's zone data
    can drop a name), no job is due, rather than run at the wrong time. One
    alert says to choose the zone again. Then each job that missed a time
    runs once. Run now works throughout.
- On each tick the scheduler collects the jobs that are due, then adds the
  producer jobs whose datasets they consume.
- A job never overlaps itself; a due job whose previous run is still active
  is skipped and logged. A previous run that still waits to start is active
  too, or a busy server's queue would grow without end. This rule covers
  scheduled and Run now runs only. A producer is not skipped by it: its step
  waits (see [Datasets](#datasets)).
  [Preview runs](#preview-runs) neither hold nor check it: they write
  nothing upstream and use their own datasets, so a Preview never causes a
  scheduled run to be skipped (it can only make one wait for a concurrency
  slot).
- **Run now** is refused with the same reason instead of being recorded as
  skipped, since the person is there to be told.
- **Jobs due together** run in one fixed order: a producer before its
  consumers, and otherwise as `SYNC_MODULES` and each manifest list them.
- **A job or module that is off** doesn't run, not as another's producer
  either: its consumers are skipped, and say so. A queued step whose job was
  turned off, or is no longer installed, is skipped when its turn comes. A
  Preview runs whether or not its module and producers are on.
- **A module that is no longer installed** keeps its jobs' settings, in case
  it comes back, and its runs stay in the history. It missed nothing
  meanwhile.
- **A run's outcome** is the worst end among its steps: failed, timed out,
  stalled, interrupted, cancelled, then succeeded. It is skipped only when
  every step was.

## Datasets

- Manifests declare datasets they **produce** and **consume** (for example
  `parishsoft.core`).
- A producer runs **once per run** for all its consumers in that run. One
  that waits or runs in another run is no reason to skip anything: its step
  is queued, waits for the other to end, and then makes this run's own data.
  So a job due at 2:05 is not lost because the 2:00 download still runs.
- A consumer is `skipped`, and the log names the reason, when a producer it
  needs is off, ended in this run without succeeding, or is
  [stuck](#never-twice-at-once), so that waiting could have no end. The
  consumer runs again when it is next due.
- **The queue stays bounded.** A job that is due or asked for has at most one
  scheduled or Run now step active, as it is skipped while it has one. Each
  such job adds at most one step of each producer it needs.
- A job skipped three times in a row when it was due raises an alert, but at
  most one in 24 hours for each job. The next one says how often the job was
  skipped since. Any reason counts, and the job's next start ends the row; a
  start or a changed schedule does not bring the next alert forward. A slow
  producer only
  delays its consumers, so what the alert catches is:
  - a job whose runs, the wait in the queue included, take longer than three
    of its turns: its schedule asks for more than the server can do;
  - a producer that is off, or that fails run after run;
  - a stuck step, its own or a producer's.
- Datasets are written to a per-run temporary directory (tmpfs) in a
  streaming format and deleted when the run ends. Nothing persists between
  runs (see [No cached upstream data](../spec.md#no-cached-upstream-data)).
  - The directory is `/tmp/parishkit-sync/runs/<run>/` (0700, its files 0600).
    Sync uses it only if it and those above it, up to `parishkit-sync`, are
    real directories that no other user can enter.
  - A dataset has one or more named **collections** of records, such as
    families and members. A record is plain JSON data and comes back exactly as
    it was added. Reading goes through one collection, a record at a time.
  - **Whole or not at all.** A producer's datasets get their names once its
    job has returned, and only a run whose producer step `succeeded` can read
    them. A job that ends without each dataset its manifest declares fails.
  - **A record that can't be stored** spoils its dataset: left out without a
    word, it would look like a person who has left. A job that catches the error
    while it writes gets it again at the end of the dataset. It can only write
    the dataset anew or fail. The reason names the kind of problem, such as "a
    number as a name" or "a date", and never quotes the record.
  - **A cut or changed file** fails the step that reads it. A file ends with
    the number of its records, so this shows only at the end of a read: a job
    reads all it needs before it changes anything.
  - **An empty collection** may be a fault upstream, which Sync can't tell. A
    job that removes people who are not in the data checks for it.
  - *Proposed:* a record takes at most 1 MiB, a dataset 16 MiB, and the
    datasets of all runs together 32 MiB (give or take 1 MiB for each step
    that writes). `/tmp` is memory, and on the smallest server about 46–76 MB
    of it should be free while a job runs (see
    [below](#why-a-thread-and-not-a-separate-supervisor)); the download of a
    parish of 1,300 families takes 7.4 MB. At a limit, or when `/tmp` is full,
    the step fails and its reason names the dataset and the limit: "The dataset
    parishsoft.core is over 16 MiB."
  - **Ending a step for want of memory doesn't free its datasets' memory.** A
    step that the kernel kills cleans nothing up, and a dataset that is
    complete stays in any case. That memory comes back with the first sweep
    after the run has ended.
  - **Deleting** is the scheduler's alone (`datasets.sweep`): after it has
    settled what the last container left, and after it has recorded an end, as
    often as it takes until a sweep has worked. It deletes the directory of
    every run that is not under way, which covers every way a run can end. A
    run with a [stuck](#never-twice-at-once) step has not ended: what is left of
    the step may still write, so its data stays until Sync starts again. A
    directory that can't be deleted is logged once and tried again.
- Two consumers with different schedules share a producer only on ticks where
  both are due.

## Concurrency

- Setting: **maximum concurrent module runs**, default **1**.
- With 1, steps queue and run one after another, as `pk-cron-runner` does
  today. This is required on a 512 MB VM (see
  [Footprint](../spec.md#footprint)).
- On a 1 GB VM it can be raised to 2–3, so independent consumers run in
  parallel once their producer finishes.
- **First in, first out:** the earliest run's first step that can start takes
  a free slot. Steps behind one that has to wait may go ahead.
- The setting never means one module per VM; every module runs on the same
  VM.

## Child processes

- The scheduler starts each step as
  `python -m parishkit.sync.worker <step-id>`, a new program rather than a
  fork.
- Why a process: memory returns to the OS when the child exits, a hung call
  can be killed, and a crashing module cannot take down the web UI.
- The child reads its step context from the database: module, job, the number
  of the config revision to read (or preview document, below), credential
  bindings, its run (whose number names the datasets' directory), Preview flag
  and the record a Preview is of. Its environment is built for it and holds no
  secret (PS-R-002). Sync adds a rule of its own: neither do its arguments,
  which are only the step, the bootstrap paths, its parent's number and its
  pipe's.
- The child leads a process group of its own, so its whole tree can be
  stopped (PS-R-004). It starts with default signals (PS-R-003) and no
  standard input.
- Its standard output and error go to a pipe the supervisor reads while the
  step runs, a stop included (PS-R-005). The kernel bounds what waits there
  (64 KiB by default): a step that writes faster than it is read waits, so a
  runaway one cannot fill the server's memory. Only the last 200,000 bytes are
  kept, and a step that writes more than 4 MiB in all is stopped as `failed`,
  logged and given its grace like any other stop.
- **Reading ends with the group, not with the pipe.** A stuck process, or one
  that left the group, can hold a pipe open for ever. So once the group is
  empty or declared stuck, the supervisor reads what is there without
  waiting and closes its end. The progress pipe is treated the same way.
- Module code starts no process outside that group (no new session or
  group). A structural test enforces it.
- Process IDs are never stored in the database. Who supervises a step, and
  how it ends, is under [Supervision](#supervision).

### Preview runs

- **Preview this change** stores the unsaved edits as a transient **preview
  document** (never a revision) and starts a run whose step reads it instead
  of a saved revision. The document is deleted when the run ends.
- **It is asked with five things:**
  - the module;
  - the job, which is always the first one the module declares;
  - the record being edited, by its id, or none for the module's own
    settings. It is stored with the preview document, and the job gets it as
    `ctx.preview_record`, so the module can limit the dry run to it. The
    results are kept as that record's. An Add page has one id for its
    unsaved record, made when the page is opened and sent with each Preview,
    so the next Preview of it replaces the last;
  - the whole document with the edits in it: the newest revision's, with the
    edited part replaced, checked as a save checks it;
  - the administrator who asked, for the audit trail.
- A Preview run includes the producers its job consumes (for example the
  ParishSoft download, about 77 s), like any run, and always produces its
  own datasets. It never borrows another run's datasets, which are deleted
  when that run ends.
- A Preview run counts toward the maximum concurrent module runs and queues
  like any other run; the UI shows its place in the queue.
- *Proposed ([Q3](tasks.md#open-questions)):* its results, which name people,
  are kept for 24 hours or until the next Preview of the same record (or of
  the same module's own settings).

### Module API

A job is a function that takes one context object, `ctx`, and returns its
summary as text, or nothing. The docstrings of `jobs/context.py` are the
reference for a module's author; this is what it holds:

- `ctx.config` — the typed config (see [modules](../modules/spec.md)).
- `ctx.credentials` — credential slots, by name: the module's own, and those
  of Sync's own that its manifest names in `core_credentials`
  (see [modules](../modules/spec.md#manifest)). Each is read from the store
  when the job asks for it. `ctx.credentials[name]` fails the step with a
  plain reason when there is none to use; `.get(name)` gives `None`, for a
  slot that isn't required, and `name in ctx.credentials` says whether there
  is one.
- `ctx.datasets` — `.write(name, *collections)`, for a `with` block whose
  `.add(collection, record)` adds one record, and `.read(name, collection)`,
  which gives one record at a time. Only datasets that the manifest declares
  (see [Datasets](#datasets)).
- `ctx.state` — the module's
  [key-value state store](../modules/spec.md#storage), with `get`, `set`,
  `delete` and `keys`. A change is stored at once and stays if the job fails
  later. In a Preview it is forgotten when the job ends.
  - A key is printable text of 1 to 200 characters, and a value is JSON of at
    most 64 KiB. All of a module's keys and values take at most 1 MiB, so that
    they can't become a copy of upstream data. The number of keys has no
    limit.
  - Neither a key nor a value holds personal data beyond an ID.
  - *Proposed:* the state of a module that is no longer installed is kept in
    case it comes back, as its config is.
- `ctx.mail` — the core send-email service, routed to the configured Mail
  back-end (see [providers](../providers/spec.md#mail)); in a Preview it
  records what would be sent instead of sending. Of a long list of
  recipients it names those that fit, and gives the number of the others.
- `ctx.zone` — the parish's time zone. If this server doesn't know the one
  that is saved, a job that asks for it fails with that reason. Another zone
  is never used in its place, as in [Scheduling](#scheduling).
- `ctx.preview` — true for a dry run (see
  [below](#what-a-preview-may-not-do)).
- `ctx.preview_record` — the id of the record a Preview is of, which
  `ctx.config` holds with its edits. It is `None` for a Preview of the
  module's own settings, in a producer's step, and outside a Preview.
- `ctx.log` — the structured logger, a standard Python one.
- `ctx.phase(name, total=..., unit=...)` — a progress phase with
  `advance(n)`.
- `ctx.count(added=..., removed=..., …)` — adds to the step's counts.
- `ctx.change(what, whom, why)` — one line of a Preview's list. It does
  nothing outside a Preview, so a job can call it either way.
- `ctx.heartbeat()` — something was done, and there is nothing else to say. A
  job calls it after each long quiet call, or the
  [stall timeout](#job-control) takes the step for hung. A log message doesn't
  count.

Progress, counts and heartbeats can be reported for every record: each is
sent at most four times a second, and the last one always.

**To fail, a job raises `StepFailed`** with the reason the administrator
reads. It is no `Exception`, so an `except Exception` around one record can't
swallow it. A missing credential, or mail that isn't set up, ends the step
this way, as every record would fail.

**What concerns one record only** is an ordinary exception, such as one
message that can't be sent. A job may catch it, count it as an error and go
on.

**Any other exception fails the step**, whatever its kind, with only its type
as the reason, as its text could hold anything. The result also says where in
Sync's own code it came from, for the log.

- Sync adds no more of it anywhere. Python's own reports of an exception that
  nothing caught, in a thread or a callback too, are replaced by the same two
  facts. So are the log messages of asyncio and Django, which quote exceptions
  unasked.
- It can't see to other libraries: one may put an exception's text in a
  message of its own, as urllib3 does when it tries a request again. Nor can
  it see to what a job logs or prints itself. Those are the module's part.

**Threads.** A job may use them only within a `with` block that ends them, so
none outlives it. Only the main thread uses `ctx`, which refuses any other;
`ctx.log` alone works in each.

**A stop** (TERM) raises an exception in the job, which is no `Exception`
either, so its clean-up in `finally` and `with` runs and can still use `ctx`.

- Python discards an exception raised in some callbacks, and a job may catch
  it and go on. The next use of `ctx` then raises it again.
- The last counts and progress are still sent.
- SQLite's wait for its lock can't be interrupted. So the child waits at most
  3 seconds for it, not the portal's 20, which fits in the
  [shortest grace](#stopping-never-waits-for-the-database), 5 seconds. A
  change of `ctx.state` tries again for 20 seconds, and sees a stop between
  two tries, so that a job that has sent its mail can still record it.

Shared libraries report progress automatically where they can (for example,
ParishSoft pagination knows its page counts).

#### What a Preview may not do

**A Preview makes no write of any kind:** not upstream, not to Sync's own
tables, and not to a file that outlasts its run. It sends nothing and changes
no state.

- `ctx` sees to what it can: `ctx.mail` sends nothing, and `ctx.state` stores
  nothing. No revision is saved.
- The rest is the module's: Sync can't tell a read from a write, and the
  Preview needs the same credentials to read. So every write of a module
  stands behind `if not ctx.preview`, and each module's tests show that a
  Preview makes none.
- This holds for a producer too, which runs inside its consumers' Previews.
  The ParishSoft download's update of the
  [current names](../modules/spec.md#current-names-table) is such a write, to
  Sync's own table: a Preview leaves the names as they are. The dataset
  itself is no exception, as it goes with the run.
- The one trace it leaves is the time each credential was last used.

## Progress protocol

The child writes newline-delimited JSON to a dedicated pipe (not stdout):

| Event | Fields |
|---|---|
| `progress` | `phase`, `done`, `total`, `unit`, `message` |
| `log` | `level`, `msg`, `fields` |
| `counts` | `added`, `removed`, `updated`, `unchanged`, `errors` |
| `heartbeat` | — |
| `change` | `what`, `whom`, `why`, for a Preview's list |
| `result` | `status`, `summary`, `reason`, `where` (the place in Sync's code of an unexpected exception) |

A heartbeat is sent by working code (a page fetched, a request answered),
never by a timer, which would hide a hung call from the stall timeout. A step
succeeds only when it sent a successful `result` and exited with status 0.

The summary of a `result`, its reason when it failed, and a `progress` message
hold no personal data, such as a person's name or address. They stay with the
run history, and a reason is copied to other steps, the log and alerts. People
are named only in a `change`.

**No secret is in an event.** The child replaces each credential it gave the
job, and the secret parts at any depth of one that is JSON, wherever they
stand in an event: as they are, as JSON spells them, and line by line, as for
a private key. It does the same to what the job prints through Python's
`sys.stdout` and `sys.stderr`, a whole line at a time; one over 64 KiB is cut
only where no credential can be. Not writing what gets past is the module's
part:

- another form of a secret, such as an encoded one or a part of a line;
- a secret, or a line of one, under 6 characters: replacing so short a text
  would garble every message;
- what a library in C or another program prints;
- what is printed to the streams as they were before the job began, such as
  `sys.__stdout__` or one that a library kept.

**The parent takes the child for hostile.** A broken or hostile step can write
anything, and must cost no more than its own run:

- Each event is checked field by field, and text is cut to its field's limit.
  A line that isn't an event, or is over 64 KiB, is skipped. So is one with a
  number that isn't finite, or nested more than 20 levels deep. Each is
  logged without its contents, the first 20 one by one and the rest as a
  number.
- A step's log events past 10,000, or past 4 MiB in all, and its changes past
  5,000 are dropped, and their number is logged. The place of a crash can't be
  among them, as it comes with the `result`.
- The first `result` stands. Whatever follows it is skipped, another `result`
  too.

The parent:

- writes `log` events to the log table, tagged with run and step (see
  [logging](../logging/spec.md));
- keeps the latest progress in memory and saves it at most every couple of
  seconds;
- samples each child's RSS and CPU from `/proc`, shows them live and records
  peak memory per step;
- logs what the child printed once it has ended. *Proposed:* one record for
  each of standard output and standard error that isn't empty, with its last
  8,000 characters. Of a chatty job that runs every few minutes, more would
  fill the log table.

## Supervision

**One container, one web worker, one scheduler, and they end together.** The
scheduler is a thread in the single gunicorn worker, and it is the
supervisor: it starts every step and is the only thing that ever stops one.
gunicorn never replaces its worker. When the worker ends, for any reason,
gunicorn ends too. gunicorn is the container's first process, so the kernel
then kills everything left in the container, grandchildren included, and
systemd starts a new container.

So no step outlives its supervisor, and a new scheduler never meets an
old step. This is the Administrator's decision of 2026-12-05
([#2672](https://github.com/epiphany40223/parishkit/issues/2672)): jobs die
with their supervisor, and no exception to the process-safety rules is
recorded for signalling after a restart.

### How a step dies with its supervisor

1. **The container is the guarantee.** When the first process of a PID
   namespace ends, the kernel sends SIGKILL to every other process in it
   ([pid_namespaces(7)](https://man7.org/linux/man-pages/man7/pid_namespaces.7.html)).
   A process cannot leave by changing its group or session.
2. **gunicorn forks one worker, ever.** Its `pre_fork` hook raises
   `HaltServer` on any fork after the first. That covers a worker that
   crashed, was killed for lack of memory or hung, and a reload or an
   added worker (HUP, TTIN), before a second scheduler can exist. USR2, which
   starts a second gunicorn, forks without that hook: the `pre_exec` hook
   ends the forked copy with `os._exit`, and the real one goes on.
3. **The step's own process goes at once.** The child's first act is to ask
   the kernel for SIGKILL when its parent ends (`PR_SET_PDEATHSIG`), then to
   check that the parent is still the one that started it, and exit if not.
   In that order, a parent that ends at any moment is noticed by one or the
   other. It is Linux only, so elsewhere the child refuses to run.
   This only closes the moment before the container ends: it does not cover
   grandchildren, which do not inherit it
   ([the manual page](https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html)).
   The "parent" is the **thread** that started the child, so each step has a
   thread that starts it, watches it and stays until it has ended.
4. **The scheduler runs only where this holds:** on Linux, with gunicorn as
   process 1. This is checked first. Anywhere else (a checkout on a
   developer's machine, a second gunicorn in the container) the portal runs
   without a scheduler, and the log and the Dashboard say that jobs run only
   in the container. Only a scheduler that passes takes the volume's lock
   ([below](#never-twice-at-once)).

### Who signals

Only the thread that started a step signals its group, through the unreaped
handle its start returned (PS-R-006, PS-R-008, PS-R-009). It does so through
`run_job` alone: `jobs/supervise.py` has no signal call of its own. A Cancel, an
update or a shutdown only asks that thread to stop the step. Nothing looks for
processes to stop (PS-R-010, PS-R-011). The kernel's own SIGKILLs, above, are
not sent by number, so they cannot reach a wrong process.

### What happens when

| Event | Running steps | Limit |
|---|---|---|
| A person cancels; a timeout, a stall or the drain limit passes | TERM to the group, a grace, then KILL to what is left, then reaped. Nothing else is affected. | 30 s grace, 5 s to end after KILL |
| The container is stopped (an update, `systemctl stop`, a reboot) | gunicorn passes the stop to its worker. The scheduler starts nothing more and stops all steps at the same time, as above, and records each as `interrupted`. A grace already running is cut to the shorter one. | 5 s grace, 5 s after KILL; the last records by 14 s; gunicorn's `graceful_timeout` 20 s; Podman's stop timeout 30 s |
| The web worker crashes or is killed | The kernel kills each step's process at once, and the rest with the container. | gunicorn notices within 1 s |
| The web worker hangs | gunicorn aborts it, kills it a second later, and the container ends as above. | gunicorn's `timeout`, 30 s |
| Requests hang while the worker's main loop runs | Podman's health check kills the container. | three failed checks, a minute apart |
| The scheduler thread fails | It writes the error to standard error, gives the log 2 s to be written, and ends the worker with `os._exit`: a portal that silently runs nothing is worse than a restart. Step threads need not notice, because they end with the process, and the kernel kills their steps. | 2 s |
| A step's thread fails | Leaving the wait for any reason stops the step first, and the step is `failed`. If the thread cannot even report that, it ends the worker in the same way. | as for a cancel |

- After the container ends, systemd starts it again 10 s later, or up to
  2 minutes later once several restarts have added up
  ([deployment](../deployment/spec.md#https)). The portal is away meanwhile.
  That is the price of this design: gunicorn alone would replace a worker
  within a second or two. Workers end only by a fault, since nothing
  recycles them.
- Each limit ends before the one around it, so the scheduler has its time to
  record a step's end before anything kills it (PS-R-013, PS-R-014).
  Podman's default stop timeout, 10 s, is too short, so Sync's unit sets it.
  Podman 4.9's quadlets have no key for it: the unit uses
  `PodmanArgs=--stop-timeout=30`.
- **A step that runs out of memory** should be the one that dies, not the
  portal, which would take every step along. The child raises its own
  `oom_score_adj`, so the kernel picks it first.

### How a step ends

| What happened | State |
|---|---|
| It reported `succeeded` and exited with status 0 | `succeeded` |
| It reported `failed` and exited with status 1 | `failed`, with its own reason |
| The two don't agree, it reported nothing, or a signal from elsewhere ended it | `failed` |
| It printed more than 4 MiB | `failed` |
| The total timeout passed | `timed_out` |
| The stall timeout passed | `stalled` |
| A person cancelled | `cancelled` |
| The drain limit passed, or Sync stops | `interrupted` |
| It could not be started, or Sync's own code failed | `failed` |
| Nobody can say that its whole group has ended | [stuck](#never-twice-at-once), with the state that says why it was being stopped |

- **The state comes from how the process was ended**, which `run_job` says,
  not from what was asked last. A cancel that comes while only the leftovers of
  a finished step are being stopped changes nothing.
- *Proposed:* **a step that had ended by itself keeps its end** when a stop had
  just begun: its report and its exit status agree, as in the first two rows.
  In a cancelled run the later steps end all the same. One case is hidden:
  `run_job` doesn't tell the exit status of a step at its total timeout, so one
  that succeeds in that very instant is `timed_out`.
- *Proposed:* **of several reasons at the same look,** the first in this order
  gives the state, and the shortest grace counts: a cancel, a stall, the drain,
  Sync's own stop. So a cancel together with a shutdown is `cancelled`, with a
  grace of 5 s. After that the first reason stands.
- **A step that reported its end and then hangs** has not ended by itself. If
  not even KILL ends it, it is stuck as `cancelled` or whatever it was being
  stopped for, and not as what it had reported.
- **A stop that is asked before the start** starts nothing.
- *Proposed:* **a step whose exit status something else took** counts as stuck,
  and says so: nobody can tell whether its group has ended. It can't happen as
  long as nothing in the portal waits for children that aren't its own.

### Stopping never waits for the database

SQLite lets one process write at a time, and Sync's usual wait for that lock
is 20 s, as long as gunicorn's whole stop. So:

- **A step's thread never uses the database.** It watches, stops and reaps
  its step, and puts progress and the result in shared memory. It looks at
  `worker.alive` itself, so it acts on a shutdown even when the scheduler
  thread is waiting.
- **The scheduler thread does all the recording**, on a connection that waits
  at most 2 s. A write that fails is kept and tried again on the next pass.
  A locked or failing database never counts as a failure of the scheduler, at
  start-up either, when log retention may be rebuilding the whole file: it
  waits, says so in the log, and starts no step until it has settled what the
  last container left.
- **A step's row is written before it starts.** If that write fails, the step
  does not start. If the start itself fails, the thread reports it and the
  step is recorded `failed` with the reason.
- **The result decides when the job is free.** While it cannot be written,
  the row stays `running` and the job stays locked.
- **At a shutdown** the scheduler tries until 14 s after it was told to stop.
  If the lock is still held, the row stays `running`, and the next start marks
  it `interrupted`, even if the step had succeeded. What happened is still on
  standard error, which journald keeps.

### After a restart

Before it schedules anything, the scheduler settles what the last container
left. It sends **no signal**: those processes are gone.

- A step still marked `running` becomes `interrupted`, with one log record
  each (what, since when) and one notification for them all. Later steps of
  the same run become `interrupted` too, as their datasets are gone.
- The notification and the run's page say that such a step **may have
  finished**, and to check before running it again: it may already have sent
  its mail or made its changes.
- A run that had started but had no step running, as Sync ended between two
  of them, is settled in the same way: its steps left are `interrupted`.
- A run that had not started any step stays queued. A queued Preview does
  not: it is `interrupted` and its document deleted.
- All leftover dataset directories are deleted.
- An interrupted job is not rerun at once. It runs when it is next due.

### Never twice at once

A job's scheduled and Run now runs never overlap, by four checks:

1. **One scheduler per container**, since gunicorn forks one worker.
2. **One scheduler per database.** It holds an exclusive lock (`flock`) on a
   file in the data volume while it lives, which the kernel drops when it
   ends. A second container on the same volume fails to start and says so,
   rather than run without a scheduler.
3. **One running step per job.** The queue never starts a step whose job is
   already running: it waits, or is skipped if that one is stuck. Behind it,
   the database refuses a second row (a unique index over the running,
   non-Preview steps of a job), so a mistake there cannot start one.
4. **A job is released only when its whole group is gone.** The step's
   process is reaped only after nothing else runs in its group. Members it
   left behind are stopped first. A process that had left the group would not
   be seen until the container ends, which is why module code may not start
   one.

**A group that KILL does not empty** (a process stuck in the kernel) keeps its
step `running` and its job locked, and an alert says so, naming the job, the
limit and the elapsed time. Other jobs go on, and so does the rest of its run:
the jobs that need its data are skipped, and in a cancelled run every step left
is cancelled. A step that reported success counts as failed then, with the
reason that something it started could not be stopped, as that may still be
changing the data the next steps would read. The run has no end and no outcome
until the next start of Sync marks the step `interrupted`. The whole group is
checked after KILL, not only its leader, which may be gone while a member is
stuck. The leader is left unreaped, its handle is kept so that Python does not
reap it later, and nothing signals the group again. This is the exception
PS-R-015 allows, named here for the job runner, as R-PROC-19 names it for the
[host tools](../host-tooling/spec.md#process-and-signal-safety).

Such a process also keeps the container from ending. Restarting Sync may then
not bring it back until the process is gone, and the server may need a reboot;
the alert says so. Nothing overlaps meanwhile: the process has been sent KILL,
so it runs no more of Sync's code, and no new container starts beside the old
one.

### Why a thread and not a separate supervisor

Free memory on a 512 MB server, from the
[footprint](../spec.md#footprint) measurements: 116 MB with one step at its
peak, less 20–40 MB for the real portal and 20–30 MB for Caddy, so about
46–76 MB.

| | Thread in the web worker (chosen) | Separate supervisor process (rejected) |
|---|---|---|
| Extra memory | none | 12 MB for bare Python; far more if it loads Django to read the schedule and write logs |
| A web worker fault | ends running steps; portal away for 10 s or more | steps go on; gunicorn replaces the worker in seconds |
| Cancel, progress, live view | shared memory in one process | a protocol between two processes, and its failures |
| Run records and logs | one process keeps them | two processes keep them, or the supervisor sends everything through the web worker, and buffers it while there is none |
| What must be supervised | nothing new | the supervisor itself: if it ends, the container must end too |

The separate supervisor buys one thing, steps that survive a fault in the web
worker. Such faults should be rare, every job can run again when next due,
and the supervisor's own end still needs the same rule (the container ends),
so it adds a process and a protocol without removing anything. Look again if
worker faults prove common in production.

## Job control

- **Run now** for any enabled job. **Preview** runs the module's first
  declared job only (see [Preview runs](#preview-runs)).
- **Cancel** for a running step or a queued run. A queued run is removed from
  the queue, with nothing to signal.
  - The request is saved on the run first, and then passed to the running
    step's thread. The scheduler reads it again right after it registers a
    step's thread, and in the transaction that starts each step. So a cancel
    that falls between two steps, or before a thread exists, is not lost.
  - Steps that finished keep their result; no later step starts.
- **Timeouts:** a total timeout and a separate **stall timeout** per job, with
  manifest defaults the administrator can change. *Proposed:* what shows that a
  step isn't stalled is progress, a heartbeat, counts and a Preview's changes.
  Its log messages don't: a library can log that it tries again for as long as
  a call hangs.
  Each is a whole number of seconds from 1 to 86,400, and the stall timeout is
  not above the total (PS-R-012). There is one total timeout, the job's: it
  is the limit `run_job` enforces (whose own upper bound is the same 86,400 s),
  with the 30 s grace, not `pk-cron-runner`'s 5 s.
- **Stopping** is always TERM to the group, the grace, KILL, then reap
  (PS-R-013), with the limits [above](#what-happens-when). The step's state
  says why: `cancelled`, `timed_out`, `stalled` or `interrupted`.
- Every stop is logged with what was stopped, the limit and the elapsed time
  (PS-R-014), before the first signal: queued for the log table, which never
  waits, and written to standard error.
- **During an update** (see [Updater](../deployment/spec.md#updater)) the
  scheduler starts nothing while the maintenance barrier is up. Steps in
  flight may finish for up to the **drain limit**, counted from when the
  scheduler first sees the barrier; it then stops the rest as `interrupted`.
  *Proposed ([Q4](tasks.md#open-questions)):* the limit is 10 minutes.
  `/health` reports how many steps are running (`steps_running`), so the
  updater can wait for none. A stuck step is not counted there, since no wait
  ends it, but on its own (`steps_stuck`). The updater itself signals no step.
- The stop comes from `pk_cron_runner.run_job`, through its arguments for
  [a caller that supervises its job](../../pk-cron-runner/spec.md#a-caller-that-supervises-its-job).

## Visibility

- A live view per run shows each step's state, phase, progress bar, counts,
  RSS and CPU, refreshed in place about every 2 seconds.
- Run history shows duration, outcome, counts and peak memory; each run links
  to its logs filtered by run and step.
- Failures and timeouts send a notification (see
  [providers](../providers/spec.md#notify)).

## Rejected approaches

- **Threads or async tasks in the web process** (see the
  [overview](../spec.md#rejected-approaches)).
- **Celery or another broker:** too heavy for the footprint.
- **Server-sent events or websockets for the live view:** they hold
  connections open on a single worker; in-place polling is enough.
- **Signalling a step found in the database after a restart**, fenced by its
  process group and start time. This was the first design. The signal would
  come from a process that did not start the step, which PS-R-008, PS-R-009
  and PS-R-011 allow only as a recorded exception; the Administrator chose a
  redesign instead (2026-12-05,
  [#2672](https://github.com/epiphany40223/parishkit/issues/2672)).
- **A separate supervisor process:** see
  [why a thread](#why-a-thread-and-not-a-separate-supervisor).
- **Letting gunicorn replace its worker**, with only the parent-death signal
  to end steps: a grandchild would survive, and the new scheduler could
  neither see nor signal it.
- **The scheduler in gunicorn's master process:** the master reaps every
  child it finds (`waitpid(-1)`), so a step could be reaped behind its
  supervisor's back (PS-R-009), and it must stay free of threads because it
  forks.
- **A container or cgroup per step:** the portal would need the container
  runtime's socket, which is root-equivalent, or a writable cgroup tree,
  which its hardening denies.
