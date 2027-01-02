# ParishKit Sync — Job runner tasks

Implementation tasks for the [jobs spec](spec.md), tracked in
[#2723](https://github.com/epiphany40223/parishkit/issues/2723) (the runner's
API) and [#2214](https://github.com/epiphany40223/parishkit/issues/2214) (the
rest), under epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205).

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Pull requests

Sizes are estimates of changed lines, tests included; a pull request heading
past about 1,500 is split before it is written. "4.1" to "4.4" are the
[modules tasks'](../modules/tasks.md) phase 4, the typed hooks.

| PR | Branch | Holds | Needs | Modules seams it uses | Linux tests | Lines |
|---|---|---|---|---|---|---|
| 1 | `pr/runner-cancel` | `run_job` for a caller that cancels (Closes #2723) | — | none | yes | 1,300 |
| 2 | `pr/sync-jobs-storage` | Tables, schedules, the dataset graph, the queue | 4.3 | `Job.run`, the producer check and timeout bounds (4.3) | no | 1,300 |
| 3 | `pr/sync-jobs-worker` | The child process, progress protocol, `ctx` | 1, 2 | `storage.current()` and `Damaged` (4.3); `Manifest.credentials` and `core_credentials` (4.2) | yes | 1,400 |
| 4 | `pr/sync-jobs-datasets` | Datasets | 3 | `consumes` and `produces` (4.3) | no | 600 |
| 5.0 | `pr/cli-options` | `run_job`'s module without the other command-line tools; Stewardship reviews it | 3 | none | yes | 500, nearly all moved |
| 5 | `pr/sync-jobs-supervise` | One step's thread: both timeouts, every stop, stuck groups | 4, 5.0 | none | yes | 1,100 |
| 6.0 | `pr/sync-jobs-missed` | Missed times and settling, in the queue | 5 | none | no | 1,100 |
| 6a | `pr/sync-jobs-scheduler` | The scheduler's thread, which nothing starts yet: restart, ticks, starting, recording, shutdown | 6.0 | none | no | 1,400 |
| 6 | `pr/sync-jobs-start` | One worker per container, the lock, Cancel, and the scheduler starts | 6a | none | yes | 1,300 |
| 7 | `pr/sync-jobs-drain` | The update drain and its setting | 6 | none | no | 900 |
| 7a | `pr/sync-jobs-pause` | A job that crashes three times in a row is paused until a person turns it back on | 7 | none | no | 700 |
| 8a | `pr/sync-jobs-live` | The Runs page: Run now, Cancel, the live run | 7a, [#2460](https://github.com/epiphany40223/parishkit/issues/2460) | Run now placeholder (4.3) | no | 1,100 |
| 8b | `pr/sync-jobs-log` | The live log below it | 8a | none | no | 700 |
| 10 | `pr/sync-jobs-history` | Run history, the Dashboard | 8b | `references.broken(uses)` (4.1) | no | 1,300 |
| 9a | `pr/sync-jobs-preview` | Preview without its page: asking, results, credentials | 10 | none | no | 900 |
| 9b | `pr/sync-jobs-preview-page` | Preview on the module's pages | 9a | the Preview include (4.3) | no | 900 |
| 11 | `pr/sync-jobs-schedule` | The Schedule tab, the concurrency setting, close out (Closes #2214) | 9, 10 | Schedule tab placeholder (4.3), placeholder tests (4.4) | no | 1,100 |

Pull request 1 needs nothing from the modules work and can start now. No job
runs until 6 starts the scheduler, and by then every timeout and stop exists.

They are built in the order of the table: 10 before 9.

**No module is installed in production before 8a**, which is a dependency of
[#2219](https://github.com/epiphany40223/parishkit/issues/2219) and of every
later module: before it nobody can see a run, cancel it or start one. The test
that held `SYNC_MODULES` empty there went with 8a.

## Layout

New code is the Django app `src/parishkit/sync/jobs/`, labelled `sync_jobs`,
and `src/parishkit/sync/worker.py`. Tests are in `tests/sync/`, against the
fake module.

| Path | Holds |
|---|---|
| `jobs/models.py` | `JobSetting`, `JobClock`, `JobCrashes`, `Run`, `Step`, `PreviewDocument`, `PreviewResult` |
| `jobs/previews.py` | Asking for a Preview, its result and how long that is kept |
| `jobs/catalog.py` | Each job's values in force: the manifest's or the administrator's |
| `jobs/schedule.py` | Schedule text, due times |
| `jobs/graph.py` | Which producers a run needs, and their order |
| `jobs/queue.py` | Queueing, the next step, place and reason, skips, crashes and the pause |
| `jobs/protocol.py` | Progress events: encoding, and a bounded reader |
| `jobs/context.py` | `ctx` |
| `jobs/datasets.py` | Dataset readers, writers and directories |
| `jobs/errors.py` | `StepFailed`, which `context` and `datasets` share, and `Stopped`, which `worker` raises at TERM |
| `jobs/missing.py` | `MissingReference`, and how a step fails for it ([modules 5.4](../modules/tasks.md)) |
| `jobs/supervise.py` | One step's thread: start, watch, stop, report |
| `jobs/loop.py` | The scheduler's thread, which also records |
| `scheduler.py` | Its start, with the checks and the lock, and its end. It is imported before Django is ready, and so holds no more |
| `worker.py` | The child: `python -m parishkit.sync.worker` |
| `jobs/views.py`, `jobs/urls.py`, templates | Pages (from pull request 8) |

## Testing

- **Most tests start no process.** They drive `supervise` and `scheduler`
  with a fake runner, a fake clock and the database, and run anywhere.
- **Tests that start or signal a process** are in files marked
  `container_only` and listed in `tests/conftest.py`'s
  `ContainerOnlyGate.FILES` (PS-R-017, PS-R-018). They run in `sync-tests`.
- **Tests that need Sync as process 1 of a container** are in
  `tests/sync/image/`, which the `sync-image` job runs with the built image
  and Ubuntu 24.04's Podman, without root.
- A test that enforces a PS rule cites its ID in its docstring.

## Checked, and to verify

Checked while the design was written:

- gunicorn 26.2.0 (the locked version) calls `pre_fork` in the master before
  every fork. `HaltServer` raised there stops the master with a failure
  status, after it stops any worker left. Its master reaps orphans as
  process 1, and its worker reaps nothing and has `SIGCHLD` at its default.
- USR2 forks in `reexec()` without `pre_fork`, and calls `pre_exec` in the
  copy. Raising `HaltServer` there would make the copy stop the real worker.
- `Popen.__del__` puts an unfinished child on a list that the next `Popen`
  in the process polls, and so reaps.
- On TERM the worker sets `worker.alive` false, finishes requests for up to
  `graceful_timeout`, then calls `worker_exit`. The master kills it once its
  own `graceful_timeout` has passed.
- Podman 4.9.3's quadlet generator stops a unit with `podman rm -f`, adds
  `Delegate=yes`, and has `PodmanArgs=` but no `StopTimeout=`.
- systemd's `OOMPolicy=` defaults to `continue` for a unit with `Delegate=`,
  so a step killed for memory should not stop the unit.
- The 30 s grace is the one the [Runs prototype](../ui/prototypes/runs.html)
  tells the person who cancels.

Only a Linux test can show these:

| To verify | Task |
|---|---|
| **V1** Killing the web worker ends the container, a step's grandchild in its own session included | 6.6 |
| **V2** SIGKILL reaches a step when the thread that started it ends, also when it was started through `start_child`'s wrapper | 3.4 |
| **V3** `podman rm -f` honours `--stop-timeout=30`, and a step is recorded `interrupted` within it | 6.6 |
| **V4** The child may raise its own `oom_score_adj` in the hardened container, and a step killed for memory leaves the portal running | 6.6 |
| **V5** The `flock` on the data volume refuses a second container and is free after the first is killed | 6.6 |
| **V6** A step blocked on a full pipe can be stopped, and its last words are read | 1.5 |
| **V7** Memory on a 512 MB server with the real scheduler and one step | 11.4 |
| **V8** USR2 leaves the real gunicorn, its worker and a running step untouched | 6.6 |
| **V9** With the database locked, a container stop still ends steps within their limits, and the next start settles them | 6.6 |
| **V10** A step writing output in a tight loop is stopped at the limit, and the supervisor's memory stays flat | 1.5 |

## Tasks

- [x] **1** `run_job` for a caller that cancels (`pr/runner-cancel`, Closes #2723)
  - [x] **1.1** `pk_cron_runner.run_job` gains keyword arguments, each defaulting to today's behaviour:
    - `on_start(pid)`, called once the job runs;
    - `watch()`, called in `run_job`'s own wait loop about every 0.25 s, and during a stop's grace. It returns `None`, or `Stop(reason, grace)`. Returned again during a grace, it can only shorten it;
    - `stop_grace` and `reap_limit`, in seconds. `JobConfig.timeout` stays the only total timeout; `stop_grace` is its grace;
    - `pass_fds`;
    - `output_limit`, bytes of standard output and error together. With it, output goes to pipes that the wait loop reads as data arrives, a grace included, instead of temporary files. Once the group is empty or not finished (1.3), what is there is read without waiting and the pipes are closed, whoever still holds the other end;
    - `stop_leftovers`, which stops members still running after the leader has ended, before it is reaped. A group that looks empty gets KILL too, since a member can hide from `/proc` by forking;
    - `on_stop(record)`, called before the first signal of every stop, the time limit's included (then instead of `on_timeout`), with the reason, the limit, the elapsed time and the group. One that raises never changes the outcome, as with `on_timeout`.

    Every stop uses `stop_grace`, unless `watch` returned its own. `JobResult` gains `stopped`: `"timeout"`, `"output"`, `watch`'s reason, or `None`. Stopping leftovers leaves it `None`, since the job ended by itself: its exit status stands and `problems` names them. Only the calling thread signals, so a cancel cannot race the reap (PS-R-009, PS-R-013). An exception from `watch` or `on_start` stops the group first, as any other does now, and carries `job_finished`. A job that wrote more than `output_limit` is never `ok`, also when it ended by itself first.
    _Files: `src/parishkit/pk_cron_runner.py`. Spec: spec.md#who-signals_
  - [x] **1.2** With `watch`, `output_limit` or `stop_leftovers`, the wait does not reap: it polls `waitid(…, WNOWAIT)`. Where that is missing, such a call is refused (`started=False`); with `stop_leftovers`, also where there is no `/proc` to show what is left.
  - [x] **1.3** A group is finished only when it is empty. Today `_terminate_process` waits for the leader alone after KILL, so a dead leader with a stuck member counts as finished. Where `/proc` can tell, it waits up to `reap_limit` for the group to empty, and only then reaps. Otherwise `finished` is false, the leader is left unreaped, and the module keeps the `Popen` for the life of the process, so Python never reaps it by itself. This applies to `pk-cron-runner` too, whose result changes only in that case (PS-R-009, PS-R-015).
  - [x] **1.4** `parishkit.child_start.default_sigchld()` becomes public, and Sync's `post_worker_init` calls it on the main thread (PS-R-003).
  - [x] **1.5** Tests.
    - With a recording `killpg`, in `tests/test_runner.py` and `tests/test_runner_process_safety.py`: each argument; a cancel as the leader ends (nothing is sent after the reap); a shortened grace; a timeout at the 86,400 s maximum with its own grace; the defaults unchanged; a dead leader with a member that stays, which is not finished and not reaped.
    - Real processes, in a new container-only file: a member that ignores TERM; one left behind by a clean exit; a full pipe during a stop (V6); output in a tight loop (V10); and a process in a session of its own that holds the output pipe open after the group has gone, which delays nothing; and the kept handle, still unreaped after a garbage collection and another `Popen`.
  - [x] **1.6** Spec: the [pk-cron-runner spec](../../pk-cron-runner/spec.md), whose two notes on #2672 this ends.

- [x] **2** Tables, schedules, graph and queue (`pr/sync-jobs-storage`, Refs #2214)
  - [x] **2.1** `jobs/models.py` and its migration:
    - `JobSetting` (module, job, enabled, schedule, timeout, stall timeout; each empty until an administrator changes it from the manifest's);
    - `JobClock` (module, job, the schedule it was counted under, up to when it is settled, skips in a row, when those last raised an alert and the skips since), the scheduler's own record of each job that is on. It is apart from the runs because those are deleted with the logs, and a weekly job could then not tell a missed time from none;
    - `Run` (kind: schedule, manual or preview; who; queued, started and ended times; who asked to cancel, and when; outcome);
    - `Step` (run, order, module, job, whether it was due or asked for itself, Preview or not, state, reason, the job's own summary, config revision, times, counts, peak memory, last progress, and whether its group is stuck);
    - `PreviewDocument` (run, module, the previewed record's id or none, document).

    A unique index allows one running non-Preview step per job. No process ID is stored. Preview results get a table of their own in 9.2, since they outlive the document.
    _Spec: spec.md#model, spec.md#never-twice-at-once_
  - [x] **2.2** Registration also checks a job's default schedule (2.3), and that the job of a module that produces a dataset has none, while every other job has one. `Job.run`, one producer per dataset, no cycles and the timeout bounds (PS-R-012) come from modules 4.3; `JobSetting` holds an administrator's values to the same bounds.
    _Files: `modules/manifest.py`, the fake module_
  - [x] **2.3** `jobs/schedule.py`: `every 30m`, `every 4h`, `daily 07:00` and `weekly mon 06:00`, in the parish's time zone (see [Q1](#decided-questions)). Gives the words the pages show and the next due time. A time the clocks skip runs at the next minute that exists; one they repeat runs once.
    _Spec: spec.md#scheduling_
  - [x] **2.4** `jobs/graph.py` and `jobs/queue.py`: a tick's due jobs and the producers they need, in order; the overlap skip with its reason, decided by the queue before the unique index could refuse; a producer that waits for its own running step in another run, rather than skip its consumers; the alert after three skips in a row, at most one a day for each job; first in, first out under the concurrency limit; a queued run's place and the reason it waits. Plain functions over the database and a given time. Starting a step, recording its end or that it is stuck, and saving a cancel are here too, since they decide which later steps are skipped or end; 6.3 and 6.4 call them. What becomes of a missed time came with 6.0, after the Administrator's answer.
    _Spec: spec.md#scheduling, spec.md#datasets, spec.md#concurrency_
  - [x] **2.5** Tests (any machine): `tests/sync/test_jobs_schedule.py`, with both clock changes; `test_jobs_tables.py`, where the unique index refuses a second running step; `test_jobs_queue.py`, where a Preview neither holds a job nor checks it; `test_modules_registry.py`, for the new refusals. `test_jobs_queue.py` also shows that nothing starts: no file of the app imports what could start a process, thread or timer, and nothing calls the queue until 6.

- [x] **3** The child, its protocol and `ctx` (`pr/sync-jobs-worker`, Refs #2214)
  - [x] **3.1** `jobs/protocol.py`: the events as JSON lines, with a reader that never blocks (it is fed the bytes that 5.1 reads from the pipe without waiting), bounds a line at 64 KiB, and logs and skips a malformed or unknown event. It adds a `change` event (what, to whom, why), for Preview's list. Names of people go only there: the `reason` and `summary` of a `result`, and a `progress` message, hold no personal data (no name or address of a person), since a reason is copied to other steps, the log and alerts, and all three stay with the history. Say so where a module's author reads it.
    _Spec: spec.md#progress-protocol_
  - [x] **3.2** `worker.py`, whose `command` and `environment` 5.1 starts it with, in this order: `PR_SET_PDEATHSIG` with SIGKILL, then exit unless its parent's number is the one in its arguments; raise `oom_score_adj` by 500; start Django; read the step; run the job's function; send `result`. An exception of the job's, whatever its kind, gives a reason with its type only, as its text could hold anything, and the place in Sync's code; Python's own reports of one, and asyncio's and Django's log messages, say no more. TERM raises in the main thread, so `finally` blocks run. Its arguments are the step, the bootstrap paths, its parent's number and its pipe's, never a secret.
    _Spec: spec.md#child-processes, spec.md#how-a-step-dies-with-its-supervisor_
  - [x] **3.3** `jobs/context.py`: everything in [Module API](spec.md#module-api) but datasets.
    - `ctx.config` comes from `storage.current()`, or in a Preview of the step's module from its `PreviewDocument`. `storage.current()` gains the number of the revision to read, and the child passes the step's `config_revision`, which `queue.start` has set. So a save between the step's start and the child's read changes nothing: the run uses, and its history names, the revision that was newest as the step started. Revisions are never changed or deleted, so that one is still there. The checks stay those of `storage.current()`, and its `Damaged` refusal is a failed step with that reason.
    - `ctx.preview_record` comes from the run's `PreviewDocument`, in a step of its module; otherwise `None`.
    - `ctx.credentials` comes from `Manifest.credentials` and `Manifest.core_credentials`, through `secrets.slots` (the latter as the owner `core`'s slots).
    - `ctx.mail` records in a Preview. A real send fails with a plain reason until [#2468](https://github.com/epiphany40223/parishkit/issues/2468) adds the mail settings.
    - `ctx.state` uses the modules' `StateEntry` table, through `storage.state`. Its limit of 1 MiB a module is a sum made at each write, so the table needs no new column.
    - **Not there yet, for the tasks that need them:** the ParishSoft organization that is expected, a core setting that [#2219](https://github.com/epiphany40223/parishkit/issues/2219) needs, adds and gives to jobs; and attachments and inline images in `ctx.mail.send`, which [#2468](https://github.com/epiphany40223/parishkit/issues/2468) adds with the real send.
    - **The download in a Preview (#2219):** it runs inside other modules' Previews, so its update of the current names, a write to Sync's own table, stands behind `ctx.preview` (see [What a Preview may not do](spec.md#what-a-preview-may-not-do)). Its tests show that a Preview leaves the names alone.
    - `ctx.heartbeat()` is called by working code, never by a timer. ParishSoft's loader has a callback (`progress`), called after each collection. [#2219](https://github.com/epiphany40223/parishkit/issues/2219) passes one that reports to `ctx`, and adds a call for each page if a collection can take as long as the stall timeout.
  - [x] **3.4** Tests, any machine: the protocol with cut, huge and hostile lines; a config saved after the step started, where the child still reads the step's own revision; `ctx` in-process against the fake module; a structural test that no module starts a process of its own or a new session. Container only, `test_jobs_worker_process.py`: a real step; TERM runs its clean-up, and ends a wait for the database's lock within the shortest grace; a crash prints nothing of its text; the environment holds nothing unexpected (PS-R-002), nor do the arguments (Sync's own rule); the parent-death signal (V2).

- [x] **4** Datasets (`pr/sync-jobs-datasets`, Refs #2214)
  - [x] **4.1** `jobs/datasets.py`: JSON Lines, one record at a time both ways, in `/tmp/parishkit-sync/runs/<run>/` (0700). A dataset is written under a temporary name and renamed when its step succeeds, so a consumer never sees half of one. A step may open only what its module declares.
    _Spec: spec.md#datasets, ../spec.md#no-cached-upstream-data_
  - [x] **4.2** The run's directory is removed when the run ends, however it ends, and all of them when the scheduler starts: `datasets.sweep()` deletes that of every run that isn't under way. Nothing calls it until 6.2 and 6.3 do.
  - [x] **4.3** Tests (any machine), `test_jobs_datasets.py`: a cut write, an undeclared dataset, each way a run can end, and a large dataset read without holding it in memory.
  - **For the download ([#2219](https://github.com/epiphany40223/parishkit/issues/2219)):** it also adds one shared function that rebuilds `ParishSoftData` from `parishsoft.core`, for every module that reads it. A dataset can't hold the loader's links between records (`py family`, `py members`), its `date` values or its numbers as names, so the download stores ids and ISO text, and that function turns them back. Beside each other in one file, the two can't drift apart, and a test takes a loaded parish through both and compares. The function also fails the step if there are no families or no members. Without it each consumer would write its own.

- [x] **5** One step's thread (`pr/sync-jobs-supervise`, Refs #2214)
  - [x] **5.0** First, and in a pull request of its own that Stewardship reviews, as the code is shared: move the options that every tool shares out of `cli.py` into `cli_options.py`, and have `pk_cron_runner` import them from there. Then `run_job` can be imported from `pk_cron_runner` without `parishkit.cli`.
    - `run_job` itself stays where it is. Its tests replace names in `pk_cron_runner`, so moving it would have meant changing about 90 of them in the change that they should prove.
    - **Stewardship's condition:** the command-line tools run in production, so their behaviour stays exactly the same. The change gets two independent reviews, and Stewardship sees the plan for it before anybody starts.
    - Otherwise the import in 5.1, which is real, brings every command-line tool into Sync's CI scope. `tools/ci/affected.py` follows imports, and `parishkit.cli`, which the runner took its options from, imports each tool inside the function that starts it. A change to any tool would then run all of Sync's jobs, and `tests/test_ci_affected.py` and `tests/sync/test_ci_scope.py` fail.
    - The rule itself stays: it can't tell that such an import never runs here, and a guess would hide real ones. Nor does Sync hide its import from it, as a change to `run_job` must run Sync's tests. From 5.1 on, so does any other change to the runner.
    - `test_jobs_worker_process.py`, which is older, starts its steps without `run_job`.
  - [x] **5.1** `jobs/supervise.py`: a thread that starts one step with `run_job` and stays until it has ended. Its `watch` reads the progress pipe, samples memory and CPU from `/proc`, and returns a stop for a cancel, a stall, a drain or a shutdown (it reads `worker.alive` itself). After the group has gone it reads the progress pipe once more without waiting and closes it. It shares progress and the result in memory and never uses the database; a test fails any query it makes. The child takes the job's credentials out of what it prints (`worker.printing_to`), as only it knows them, and the thread logs the end of that.
    _Spec: spec.md#who-signals, spec.md#how-a-step-ends, spec.md#stopping-never-waits-for-the-database_
  - [x] **5.2** The total timeout is `JobConfig.timeout` with a 30 s `stop_grace`; the stall timeout is `watch`'s. Each gives its own state and a record of what, the limit and the elapsed time, from `on_stop`, as every stop does: queued for the log and written to standard error before the first signal (PS-R-012, PS-R-014). An output-limit stop is `failed`, with that reason.
  - [x] **5.3** A group that is not finished (1.3) is reported as stuck, with the state that says why the step was being stopped. So is one whose leader something else reaped, with a reason of its own. If the step had reported `succeeded` and exited 0, that state is `succeeded`, and `queue.stick` counts the step as failed (6.4). A start that fails is reported with its reason.
  - [x] **5.4** Ending the worker: one function writes the error to standard error, flushes the log for at most 2 s, then calls `os._exit(1)`. It is the last resort of a step's thread and of the scheduler's.
    _Spec: spec.md#what-happens-when_
  - [x] **5.5** Tests, any machine, `test_jobs_supervise.py`, with a fake runner and clock: every reason for a stop, two at once, a shutdown during a cancel's grace, a cancel as the step succeeds, a stuck group, a failed start, a thread that fails; and `scheduler.start()` still starts nothing. Container only, `test_jobs_supervise_process.py`: a cancel, a stall and a timeout against real children that ignore TERM.
    - There too, the real worker started by `run_job`, which 3.4 could not do: its arguments, its environment, its pipe, what it prints, the output limit, a cancel and the death signal.
    - A shutdown's times are added up and compared with gunicorn's, Podman's and systemd's limits, from the files that set them. So `graceful_timeout` and `--stop-timeout` came with this task and not with 6.1.

- [x] **6** The scheduler and its life. Its thread is `jobs/loop.py`, which `scheduler.py` starts (`pr/sync-jobs-missed`, then `pr/sync-jobs-scheduler` and `pr/sync-jobs-start`, Refs #2214)
  - [x] **6.0** Missed times in the queue, with no thread and no caller yet (`pr/sync-jobs-missed`; [the rule](spec.md#missed-times)). In a `queue.tick`, a time seen more than 5 minutes late is missed, and then the job runs only if its next time is more than 2 hours away (`queue.take_turn`). Two new columns carry the rule over a restart. The migration gives every row that is there "no" for both:
    - `Step.catch_up`, set as the step is made, when the job missed a time or was interrupted. A job that is due on time in the same run doesn't get it, nor does a producer's own step;
    - `JobClock.interrupted`: no, yes, or "its catch-up is used up". It is set in the transaction that records the end of a scheduled run's step as `interrupted`, the settling included. It is the third for a step with `catch_up` if that step or one of a producer it needs was `running` as the run was cut off, or if none was, so `queue.note_interruption` looks at the whole run before any step of it ends. It is not set for a stuck step or in a run with a cancel saved. "Yes" counts as a missed time; the third waits, unless the job has missed another time since. The decision, a start of the job and another schedule clear it.

    A tick is one transaction: the run, `catch_up`, each job's clock. It commits with `PRAGMA synchronous=FULL`, as `host_event` does, set before the transaction begins, since SQLite refuses it inside one; and so does `queue.start_next`. A job with a queued step is settled without a run. The jobs that are let go are `skipped` steps of the tick's run, or of a run of their own if nothing runs, and `count_skip` leaves them out.

    `queue.settle` ends what the last container left, in one transaction, for 6.2 to call:
    - each step still `running` ends through `queue.finish` as `interrupted`, which ends the later steps of its run too. A stuck step is settled like any other, which gives its run its end at last;
    - a run that has started but has no step running, which `finish` doesn't reach, ends too. A queued Preview did as well until task 9, which lets it wait through a restart.

    Tests (any machine), `test_jobs_queue.py`:
    - several jobs with different schedules that each missed several times: one run, each job once, and one step of the producer they share;
    - next times of 2 hours and of 2 hours and a second away, and the same over each clock change;
    - a time seen 5 minutes late and one seen later, for `every 30m`, `every 4h`, `every 5h` late in the day, daily and weekly;
    - a job that was interrupted and then missed times too, one that was cancelled, one that was stuck, and one asked for by Run now;
    - **no loop:** a daily job whose step is still `running` at each of ten starts in a row, a minute apart, has two steps in all, the second a catch-up, and none until its next regular time. The same when its producer's step is the one still `running`, and for a catch-up cut off by a drain and by a shutdown. At its next regular time it runs, and can be caught up once again;
    - **no starving:** jobs A and B need the same download and are due together, and A's step is still `running` at every start. A has two steps in all and B is caught up without A, in a third run, and succeeds. When it is the download that is still `running`, both wait after the second run; and when no step is, both wait too;
    - a catch-up run that also holds a job due on time: cut off in the step of the job that missed a time, only the other is caught up, and cut off in the other's, both are. And a catch-up still queued at a restart runs then, with its mark;
    - the tick that makes a catch-up and the start of a step commit with `synchronous=FULL`, and a tick that fails midway leaves neither the run nor the mark nor a settled clock;
    - a run queued before the update, whose job missed a time meanwhile: it runs once;
    - what the history shows for a time let go, and that three in a row raise no alert;
    - what `queue.settle` ends and what it leaves, and that it changes nothing when it fails.
    _Spec: spec.md#missed-times, spec.md#after-a-restart_
  - [x] **6.1** `gunicorn_conf.py`: `pre_fork` raises `HaltServer` after the first fork, saying why; `pre_exec` ends the forked copy with `os._exit`; `worker_exit` waits for the scheduler (`Loop.join`) until 17 s after the worker was told to stop: the scheduler's 14 s count from when it has seen that, up to 2.25 s later. `graceful_timeout = 20` and the unit's `PodmanArgs=--stop-timeout=30` are there since 5.5.
    _Spec: spec.md#how-a-step-dies-with-its-supervisor, spec.md#what-happens-when_
  - [x] **6.2** The scheduler, in this order (`scheduler.py` has the first two, `jobs/loop.py` the rest):
    - checks for Linux with gunicorn as process 1, and otherwise starts nothing and says so in the log. The Dashboard says it from 10.2 on;
    - takes the `flock` in the data volume (`scheduler.lock`), or refuses to start the worker. No child inherits the lock;
    - settles what the last container left **before its first `queue.tick` or `queue.start_next`**, with `queue.settle` (6.0), and has the first tick before the first start, as a step that still waits stands for the times its job missed. Until then a step left `running` holds a slot, but with a limit above 1 `start_next` would start other steps, even later ones of the same run, whose datasets are gone; and where Sync ended between two steps, no step holds the slot, so it would with a limit of 1 too. It tries again for as long as the database is locked or failing, which is never a failure of its own;
    - once that has committed, and before the first step starts, calls `datasets.sweep()`, which then deletes every dataset there is. If it raises, as the database is locked or failing, the scheduler waits and tries again, as for the settling, and this is no failure of its own either. If it returns false, a directory can't be deleted: the scheduler goes on, as no job might ever run otherwise, and tries again in each pass (6.3);
    - ticks. While the maintenance barrier is up it makes no run and starts none, but a run that has started goes on to its last step. `queue.start_next` needs an argument for that. The limit on it comes with 7.1;
    - **a new run starts only in a pass whose `tick` has succeeded**, and each pass looks at the barrier once. If it went down between the tick and the start, or if the tick failed on a locked database, a queued run would start before the tick has seen that it stands for the times its jobs missed, and they would then be caught up as well. A test has each of the two.

    The notification about interrupted steps goes out after the first pass, as its tick decides which jobs run again now, and when the others do. With the barrier up, it says that this is decided once the update has ended.

    If it fails, it ends the worker (5.4). `scheduler.steps`, which `/health` reports, counts the steps that run and those that are stuck in this same task, as the updater stops Sync by it. A step counts as running before the last look at the barrier that lets it start: otherwise the updater, which raises the barrier and then asks, could be told 0 just before the step starts. So it can be 1 for a moment when nothing starts. `Loop.steps` counts so, and `scheduler.steps` gives its numbers.
    _Spec: spec.md#after-a-restart, spec.md#never-twice-at-once_
  - [x] **6.3** Recording, all on the scheduler's thread and a connection with a 2 s lock wait: a step's row before its thread starts, progress at most every 2 s, and results, kept and tried again until written. A damaged database file is tried again too, as a restart doesn't repair it. Left as it is: `serve` refuses to start if the modules' config upgrades meet a database error, so Sync that is restarted with a damaged file can still restart again and again. Trouble that lasts 10 minutes is told once, and its end too (`Loop.failing`, which the pages pass to `queue.line`). Logs carry the run, step and source `job`. A crash's `where`, which comes with the `result`, is logged with its reason. A failed, timed out or interrupted step notifies through `notify.send`, which must stay quick when #2468 makes it a network call.
    - **A shutdown doesn't wait for `worker_exit`.** gunicorn calls that only after the requests that still run, and ones that hang can use up all its 20 s. So the scheduler sees `worker.alive` by itself, and has recorded the ends by 14 s on its own thread, whether `worker_exit` was called or not. A test has a request hang through a stop.
    - **Deleting datasets.** Each pass calls `datasets.sweep()`, on the scheduler's own thread and outside any transaction, after the ends are recorded. With nothing to delete that is one look at a directory and one query. So one that raises (the database) or returns false (a directory that can't be deleted, which it logs once) is tried again at the next pass, even if nothing ends in it, and every way a run can end is covered. So one failed query doesn't leave personal data lying until another run ends. Neither undoes or delays a recording, or ends the worker. A step's thread (5.1) never calls it, as it reads the database. Tests: a sweep that raises once and one that returns false once, each followed by a pass in which nothing ends.
    _Spec: spec.md#stopping-never-waits-for-the-database, ../logging/spec.md_
  - [x] **6.4** `Loop.cancel(run, actor)` calls `queue.cancel`, which saves the request and ends what no later result would, and adds the audit record in the same transaction. That transaction is `queue.flushed`: undone by a power cut, the job would be caught up against the person's wish. Then it wakes the scheduler's thread, as only that one may touch the steps it holds. Each pass reads the request from the database and tells the running step's thread, so no moment is too early for it, also before that thread exists. The request is read in the transaction that writes each step's `running` row too. The pages reach it from 8 on. A stuck step is recorded through `queue.stick`, with the state that says why it was being stopped: it stays `running` and marked, its job locked, its concurrency slot freed, its consumers skipped, and in a cancelled run every queued step ended. A step that reported success but left a group that KILL did not empty is passed as `succeeded`, and is recorded as failed because something it started could not be stopped. An alert says that a restart may need a reboot.
    _Spec: spec.md#job-control, spec.md#never-twice-at-once_
  - [x] **6.5** Tests, any machine, `test_jobs_scheduler.py`, and `test_scheduler.py` for the forks, the start checks and `/health`: every row of [After a restart](spec.md#after-a-restart), with a `killpg` that fails the test if called; with a limit of 2 and a database that refuses the settling at first, no step starts before it has succeeded; each limit smaller than the one around it; a second fork and a re-exec refused; the two start checks in order; a cancel after the `running` row is written but before the thread is registered; a cancel after a step has ended but before its result is recorded, where the next step never starts; the database locked by another connection at start-up, and while a step starts, runs, ends and is stopped by a shutdown; `/health` asked while a real step runs (`steps_running` 1, `steps_stuck` 0), after it has ended (both 0), and while one is stuck (0 and 1), since the guard of today (6.2) only reads the code; a barrier raised as a step is about to start, where `/health` counts the step or it never starts; and, until 7 lands, that the production settings install no module.
  - [x] **6.6** Tests in `tests/sync/image/test_job_lifetime.py`, with `serve` as process 1 and a fake module. They are in the `sync-image` job, as `sync-podman` has no image of Sync's and would have to build one:
    - a step starts a grandchild in a session of its own; killing the worker ends them all, and the next start marks the step `interrupted` (V1);
    - Podman's stop timeout (V3), also with the database locked throughout (V9);
    - `oom_score_adj`, and a step that gets the same SIGKILL as from the kernel for its memory (V4). The job's Podman has no root, and may not be able to limit a container's memory;
    - the lock between two containers (V5);
    - USR2 (V8).

- [x] **7** The update drain (`pr/sync-jobs-drain`, Refs #2214; before the first module is installed)
  - [x] **7.1** The drain, as [the spec](spec.md#during-an-update) has it, in `Loop._drain`. From when the scheduler first sees the barrier:
    - it reads the limit, a core setting (`drain_limit_minutes`) with a page of its own, Jobs, which the concurrency joins with 11.2: 1 hour by default, from 10 minutes to 2 hours. A change during a drain counts from the next one;
    - runs that have started go on to their last step (6.2). Runs that wait stay queued;
    - at the limit it asks the thread of each step that still runs to stop (`StepThread.drain`), also while the database is locked. The steps left of those runs end as `interrupted` with it, through `queue.finish`, and only then are the jobs marked as interrupted (6.0). A step that turns out to be stuck isn't marked. A run of which nothing runs just then, as a step has ended well, is ended by `queue.cut_off`;
    - a barrier that goes down ends the drain. The next one starts a new limit;
    - `queue.line(..., updating=True)` has the reason of a run that waits for the update. The pages that show it, and Cancel during an update, come with 8a.
    _Spec: spec.md#during-an-update, ../deployment/spec.md#updater_
  - [x] **7.2** What the updater does by each answer is one table, [in the deployment spec](../deployment/spec.md#what-the-updater-does-by-health), for [#2226](https://github.com/epiphany40223/parishkit/issues/2226) (13.2). `/health`'s `steps_running`, without stuck steps, and `steps_stuck` are right through a whole drain. Both are in `/health` from the first release on, and 6.2 fills them (`scheduler.steps`). Their names and values are a contract with every later updater ([The image's commands for the host](../deployment/spec.md#the-images-commands-for-the-host)).
    - `steps_running` goes down only after the transaction that records a step's end has committed: while the database is locked, the step still counts. The pass that records an end also starts the next step of that run, and the number is at least 1 until a pass has succeeded (`Loop.steps`, 6.2). So behind the barrier it is at least 1 until every run that had started has ended, and 0 is final.
    - **A database that fails must not look like a job that runs.** `steps_running` is at least 1 then, so an update would wait for nothing. *Proposed:* `steps_unsure`, the whole seconds since the scheduler's passes began to fail, 0 while they succeed (`Loop.unsure`). `healthcheck --idle` gives 1 from 600 on, and its `database` check stays: that one is about reading, and a full disk or a lock doesn't fail it.
    - **The updater must learn the limit from the portal**, as it can now differ from one installation to another, and a number of its own could be shorter: `drain_limit`, in seconds. It is the limit of the drain under way, or else the setting. The updater takes the newest answer, as the scheduler may see the barrier a moment later.
  - [x] **7.3** Tests (any machine), in `test_jobs_scheduler.py`: a step that ends within the limit, and one that does not; a run of three steps with the barrier raised in the first, where all three run and `/health` is asked at every change and never says 0 in between; the same with the database locked as the first one ends; two runs at once; a run that waits, which starts only after the barrier is down; a step that gets stuck at the limit; a cancel during the drain; the setting changed during a drain; a barrier lifted during the drain and raised again; `drain_limit` before and during it; a step that ends well right at the limit; a barrier, or a setting, that can't be read. The test that no module is installed (6.5) stays until 8a.
  - [ ] **7.4** In a small pull request of its own, at any time ([#4596](https://github.com/epiphany40223/parishkit/issues/4596)). From [#2672](https://github.com/epiphany40223/parishkit/issues/2672), item 4: Sync's existing tests that enforce a PS rule cite its ID in their docstrings, beside the R-PROC ID they cite now. They are in `tests/sync/host/` and the shared `tests/hosttools/`.

- [x] **7a** A job that crashes three times in a row is paused (`pr/sync-jobs-pause`, Refs #2214)
  - [x] **7a.1** What counts: the child's `result` says whether an exception that the job didn't foresee ended it (`crashed`), `supervise.Outcome` has the verdict on every end, and `scheduler.start` tells the loop whether the last Sync crashed, for `queue.settle`.
  - [x] **7a.2** The count and the pause, in a table of their own (`JobCrashes`), as a job that is off or makes a dataset has no `JobClock`: `queue.count_crash`, in the transaction that records the end, with the alert and the audit record (`job.pause`). What waits of the job is skipped with it. `due_jobs`, `weigh` and `count_skip` know a paused job (`catalog.Entry.paused`).
  - [x] **7a.3** `queue.turn_on(job, actor)`, with its audit record (`job.turn_on`). Its button comes with 8.2, and the Dashboard's notice with 10.2.
  - [x] **7a.4** Tests (any machine), in `test_jobs_pause.py`, and beside each file's own.
    _Spec: spec.md#paused-after-three-crashes_

- [x] **8** Run now, Cancel and the live view (`pr/sync-jobs-live`, then the log on `pr/sync-jobs-log`, Refs #2214; after #2460)
  - [x] **8.1** The progress read: each step's state, phase, counts, memory and CPU; a queued run's place and reason. Passive (UI-S-003).
    _Spec: spec.md#visibility, ../ui/spec.md#runs_
  - [x] **8.2** The Runs page's jobs table (a job that makes a dataset has no next run: it says "Runs when its data is needed", where the prototype shows the download every hour) with Run now, unavailable with its reason (off, running, an update), and the live run with its log tail, Cancel run and "Cancel requested", using #2460's polling.
    - The live run has two [self-updating regions](../ui/spec.md#self-updating-regions). The first, in the section's header, holds Cancel run and the links to each step's logs, so that nobody loses focus on a link at each read, and nothing that grows moves a button under the pointer. The second, below it, holds what changes every 2 s: every step's state, phase, progress, memory, CPU and changes, and the time each step started, from which the browser counts its elapsed time. The prototype has Cancel run in the header, but each link inside its step; move the links there too.
    - The jobs table is one region, Run now included: it changes only as a job starts or ends, and a button and its reason must change together.
    - A job that is [paused](spec.md#paused-after-three-crashes) says "Paused", "after three crashes", in place of its next run, with a Turn back on button (`queue.turn_on`) after Run now.
    - During an update the pages go on, with the barrier's notice and the reason that nothing new starts: in the queue (`queue.line`), at Run now and at Preview. The barrier's refusal of changes leaves out Cancel for a run that has started, and the page says that it lets the update go on sooner.
    - After Cancel, the page says "Cancel requested", where the prototype has "Cancelling…", and never that the run was cancelled before its state says so: a step that ends well just then still counts as `succeeded`, and so may the run.
    - First, before the log tail: a way for a page script to make passive reads of its own, in `sync.js` (`ParishKitSync`), because the tail is appended to and is no region. Take it out of the regions' engine, which then uses it too, rather than write a second one. A reader has an address, asked for afresh before each read, and a function that is given each answer. It reads only while the session lasts, the tab is shown and no request of the page is out; drops a read when any of those changes, so that nothing is appended from it; has one timer or one request, never two; slows down, fails and recovers as the regions do; and goes through `send`, so that another account's lines are never shown and the page ends. The tail's next address starts after the last line it appended, so a dropped read loses none and shows none twice.
    _Spec: ../ui/spec.md#runs_
  - [x] **8.3** Run now and Cancel are audited with the administrator. What the scheduler does by itself is audited as `schedule`, and the Audit page's actor filter gains "Sync (on a schedule or the host)", matching that and the host's actors; the test that pins its absence goes. Scheduled runs are in the run history, not the audit trail.
  - [x] **8.4** Tests: views and refusals; browser and axe tests for every state in the prototype.

- [x] **9** Preview (`pr/sync-jobs-preview`, then `pr/sync-jobs-preview-page`, Refs #2214)

  The first pull request (9a) has all but the pages: merging and checking the edits (`storage.draft`), asking (`previews.ask`), the results and their deletion, the credentials, the audit record, and the tests of these. The second (9b) has the URLs, the views, the form's reading and the panel, with its browser and axe tests.
  - [x] **9.1** Starting a Preview. The modules work leaves only the unavailable button (`modules/preview.html`), so this task adds all of it:
    - the URLs and views to start one from a module's settings, a record's page and the Add page, and to read its state;
    - reading the form, with `forms.parse` against the revision the page showed, as Save does;
    - merging the edits into the newest document and checking the result, without saving. Today only `storage`'s save functions do that, inside a write, so the merge has to come out of them;
    - a function that takes the module, the job (always the first declared), the record's id or none, the whole edited document and the actor, stores the record's id and the document as a `PreviewDocument`, and queues a run by that actor with its own producers. The child gives the id to the job as `ctx.preview_record` (3.3);
    - the credentials of a module that is off, and of a producer in the Preview's run that is off. A Preview runs them all the same, but `slots.value_for` refuses a module that is off, so today its job fails with "The credential … is not available". It needs an argument by which `ctx.credentials` asks for a Preview, in the [credential store](../credential-store/spec.md#slots-and-binding) and its spec. The pickers' lookups get a function of their own for the like need (modules [task 5.2](../modules/tasks.md)), which serves nothing else, a Preview included;
    - on an Add page, one id for the unsaved record: made when the page is opened, sent with every Preview of it, and refused if a stored record has it. A Preview replaces the last one of the same id;
    - a limit on the size of the document that the form may send;
    - refusals in the form's own words (invalid, out of date, damaged, an update), and an audit record.

    The document is deleted when the run ends and at start-up.
    _Spec: spec.md#preview-runs_
  - [x] **9.2** The Preview panel replaces `modules/preview.html`: queued (with its place), running, finished, out of date and failed, with the list of people and why each changes. A list that was cut says so: "N more changes not shown". `protocol.Reader` drops a step's changes past 5,000 and tells only the log how many, so the number has to be kept with the Preview's results too. Results are kept as [Q3](#decided-questions) decides. When they go, the `progress`, `reason` and `summary` of that Preview's steps are cleared in the same transaction, in case a module put a person's name there after all.
    _Spec: ../ui/spec.md#configuration-form_
  - [x] **9.3** Tests: a Preview never writes, sends mail, saves a revision, or blocks or skips a scheduled run; browser and axe tests for each state.

- [x] **10** History and the Dashboard (`pr/sync-jobs-history`, then `pr/sync-jobs-dashboard`, Refs #2214)
  - [x] **10.1** Run history with its filters and links to the run's logs; the Logs page's Step filter lists a run's steps. Runs are deleted with the logs' age limit.
    _Spec: spec.md#visibility, ../ui/spec.md#runs_
  - [x] **10.2** The Dashboard: modules with last and next run, Running now, Recent runs, and the alerts for failed runs, three skips in a row, a [paused](spec.md#paused-after-three-crashes) job for as long as it is, a stuck group, jobs that cannot run here, and a saved time zone that Sync doesn't know (`queue.parish_zone`), so that no job is due. There are also alerts for a job that was interrupted after it started, a job whose time the scheduler hasn't seen, and a scheduler that hangs or can't use its database. Log retention keeps each job's last run with each result, which the alerts read. The missing-references alert (`modules.missing.standing`) uses modules 4.1's `references.broken(uses)`.
    _Spec: ../ui/spec.md#dashboard_
  - [x] **10.3** Tests: queries stay bounded with a year of runs; browser and axe tests.

- [x] **11** The Schedule tab and close out (`pr/sync-jobs-schedule`, then `pr/sync-jobs-close`, Closes #2214)
  - [x] **11.1** Each module's Schedule tab: On or Off, schedule (but for a job that makes a dataset) and both timeouts per job, saved in place, refused during an update, audited, with a way back to the manifest's values. An update can leave a stored value that `JobSetting.clean` refuses: a schedule of a job that now makes a dataset, or in a form no longer read. The save clears such a schedule before it checks, so turning the job On or Off is never refused for a value the page doesn't even show.
    _Spec: spec.md#scheduling, ../modules/spec.md#manifest_
  - [x] **11.2** The Settings section for the maximum concurrent module runs (1 to 3, default 1), with what each needs in memory.
    _Spec: spec.md#concurrency, ../core/spec.md#settings_
  - [x] **11.3** Every placeholder of modules 4.3 and 4.4 for this issue is gone, with its pinning test.
  - [x] **11.4** Measure memory with one step running (V7), and update the [footprint](../spec.md#footprint): with `tools/sync-memory`, in a container limited to 340 MB. A real server with the real download comes with [#2219](https://github.com/epiphany40223/parishkit/issues/2219).
- [x] **12** A crash of Sync while several jobs ran (`pr/sync-jobs-suspect`, *Proposed*)
  - [x] **12.1** Each of them runs alone until it succeeds (`JobCrashes.alone`), and the crash counts for none: `queue.count_sync_crash`, `no_company` and `waits_alone`. After the third within a week Sync runs one at a time (`SharedCrash`, `count_shared_crash`).
    _Spec: spec.md#crashed-beside-others_
  - [x] **12.2** Tests (any machine), in `test_jobs_beside.py`, and the notice in `test_jobs_scheduler.py`.
  - [x] **12.3** A restart of the server isn't counted among the three (`scheduler.boot_id`), and Settings says when Sync went back to one at a time (`limits.lowered_at`).
    _Spec: spec.md#crashed-beside-others, ../ui/spec.md_

## Decided questions

By the Administrator, on 2027-01-01.

- **Q1: How are schedules written?** (2.3) Four plain forms: every so many minutes or hours, daily, weekly.
- **Q2: What happens to a time missed while Sync was down, or during an update?** (6.0) A job that missed any number of times runs once if its next regular time is a long way off, and otherwise waits for it. *Proposed:* "a long way off" is more than 2 hours, and "missed" is more than 5 minutes late; an interrupted run is treated the same way, whatever interrupted it, but a catch-up that is cut off is not caught up again; Run now and Previews don't count; and the history shows each time that is let go. See [Missed times](spec.md#missed-times).
- **Q3: How long are Preview results kept?** They name people. (9.2) 24 hours, or until the next Preview of the same record.
- **Q4: What does an update do about a running job?** (7.1) It lets nothing new start, waits for the runs under way, and goes on at once when they have ended. It waits for 1 hour at most, which is a setting. Its bounds, 10 minutes and 2 hours, are *Proposed*. See [During an update](spec.md#during-an-update).
- **Q5: What becomes of a job that crashes again and again?** (7a) After three crashes in a row it is paused, with an alert, until a person turns it back on. *Proposed:* what counts as a crash, above all that a failure which the job itself reports doesn't, and what a pause stops. See [Paused after three crashes](spec.md#paused-after-three-crashes).

## Open questions

For the Administrator. None now. What the spec marks "Proposed" is open to
change.
