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
  of the config revision to read (or preview document, below), credential bindings, input dataset
  paths, Preview flag and the record a Preview is of. Its environment is
  built for it and holds no secret (PS-R-002). Sync adds a rule of its own: neither do its arguments, which
  are only the step, the bootstrap paths, its parent's number and its pipe's.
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

Modules receive a context object:

- `ctx.config` — the typed config (see [modules](../modules/spec.md)).
- `ctx.credentials` — resolved credential slots, by name: the module's own,
  and those of Sync's own that its manifest names in `core_credentials`
  (see [modules](../modules/spec.md#manifest)).
- `ctx.datasets` — readers for consumed datasets and writers for produced
  ones.
- `ctx.state` — the module's key-value state store.
- `ctx.mail` — the core send-email service, routed to the configured Mail
  back-end (see [providers](../providers/spec.md#mail)); in a Preview it
  records what would be sent instead of sending.
- `ctx.preview` — true for a dry run; modules must not write upstream.
- `ctx.preview_record` — the id of the record a Preview is of, which
  `ctx.config` holds with its edits. It is `None` for a Preview of the
  module's own settings, in a producer's step, and outside a Preview.
- `ctx.log` — the structured logger.
- `ctx.phase(name, total=..., unit=...)` — a progress phase with
  `advance(n)`.

Shared libraries report progress automatically where they can (for example,
ParishSoft pagination knows its page counts).

## Progress protocol

The child writes newline-delimited JSON to a dedicated pipe (not stdout):

| Event | Fields |
|---|---|
| `progress` | `phase`, `done`, `total`, `unit`, `message` |
| `log` | `level`, `msg`, `fields` |
| `counts` | `added`, `removed`, `updated`, `unchanged`, `errors` |
| `heartbeat` | — |
| `result` | `status`, summary |

A heartbeat is sent by working code (a page fetched, a request answered),
never by a timer, which would hide a hung call from the stall timeout. A step
succeeds only when it sent a successful `result` and exited with status 0.

The summary of a `result`, its reason when it failed, and a `progress` message
hold no personal data, such as a person's name or address. They stay with the
run history, and a reason is copied to other steps, the log and alerts.

The parent:

- writes `log` events to the log table, tagged with run and step (see
  [logging](../logging/spec.md));
- keeps the latest progress in memory and saves it at most every couple of
  seconds;
- samples each child's RSS and CPU from `/proc`, shows them live and records
  peak memory per step;
- captures child stdout and stderr as log records.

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
handle its start returned (PS-R-006, PS-R-008, PS-R-009). A Cancel, an update
or a shutdown only asks that thread to stop the step. Nothing looks for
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
- **Timeouts:** a total timeout and a separate **stall timeout** (no heartbeat
  or progress) per job, with manifest defaults the administrator can change.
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
