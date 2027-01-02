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
- **A schedule is one of four plain forms**
  ([decided](tasks.md#decided-questions), Q1): every so many minutes, every so
  many hours, daily at a time, or weekly on a day at a time, in the parish's
  time zone. They are written `every 30m` (1 to 59), `every 4h` (1 to 23),
  `daily 07:00` and `weekly mon 06:00`.
  - An interval is counted from the start of the parish's day, in real
    minutes. So jobs with different intervals fall due together and share
    their producers, and a clock change neither repeats nor drops a turn.
    The day's last turn is shorter when the interval doesn't divide the day.
  - A time the clocks skip is due at the next minute that exists. One they
    repeat is due once, the first time.
- What becomes of a time that passed while Sync was down, or during an update,
  is under [Missed times](#missed-times).
- On each tick the scheduler collects the jobs that are due, then adds the
  producer jobs whose datasets they consume, in one run.
- A job never overlaps itself; a due job whose previous run is still active
  is skipped and logged. A previous run that still waits to start is active
  too, or a busy server's queue would grow without end. This rule covers
  scheduled and Run now runs only. A producer is not skipped by it: its step
  waits (see [Datasets](#datasets)).
  [Preview runs](#preview-runs) neither count as such a run nor are refused
  for one: they write nothing upstream and use their own datasets. A Preview
  never causes a scheduled run to be skipped. It can only make one wait, for a
  concurrency slot or for [its module's turn](#concurrency).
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

### Missed times

Decided by the Administrator on 2027-01-01 ([Q2](tasks.md#decided-questions)): a
job that missed a time catches up only if its next regular time is a long way
off, and once at most, however many times it missed. *Proposed* are the 2 hours
and the 5 minutes, that an interrupted run counts as missed while Run now and
Previews don't, all about a catch-up that is cut off, and what the history
shows.

**When Sync is back, a job that missed a time runs once if its next regular
time is more than 2 hours away. Otherwise it waits for that time.** At exactly
2 hours it waits.

- **Missed** is a time that the scheduler sees more than 5 minutes late, for
  whatever reason: Sync was down, an update was under way, the server slept, or
  its saved time zone was unknown. A time seen within 5 minutes is on time and
  simply runs, as every tick comes a little late, whatever the job missed
  before it. That run is no catch-up.
- **Back** is the first tick on which the scheduler may start new runs, so
  after an update when the maintenance barrier is down. The 2 hours count from
  that moment to the next time of the job's schedule, in real time, also over
  a clock change.
- **Each job at most once**, however many of its times passed. The set of
  missed jobs matters, not the number of times.
- **Missed jobs run together:** those that run now, and any that are due just
  then, are one run. They share their producers as jobs on any tick do.
- **Producers follow.** A producer has no schedule, so it misses nothing. It
  runs because a job that runs now needs its data.
- **An interrupted job counts as missed, whatever interrupted it:** an update's
  drain, a shutdown, a power cut or a crash of Sync. It is treated by the same
  rule. In the run that was cut off these are the jobs that were due and whose
  own step ended as `interrupted`, whether it had started or not. It counts only
  once it is recorded as ended, after a crash by the
  [next start](#after-a-restart). These don't count:
  - a step that was [stuck](#never-twice-at-once), also once a restart has
    ended it: an alert has told a person to look at it;
  - a run that a person cancelled, also if Sync ended before the run did;
  - Run now and Previews: the person sees what became of them, and can ask
    again.
- **A catch-up that was cut off is not caught up again.** A job that runs
  because it missed a time has its step marked as a catch-up. If the run is cut
  off, by whatever, while that step or one of a producer it needs is running, the
  catch-up is used up: the job waits for its next regular time, however far
  away. So a job that crashes Sync does it at most once more for each of its
  regular times, and never in a loop.
  - This assumes a server whose clock is right when Sync starts. If it is more
    than an hour slow at each boot and corrected only then, the times that the
    job has already run for look new, and it can be caught up at every boot.
  - **A job whose turn had not come keeps its catch-up.** Otherwise one that
    always comes after a job that crashes would never run. This holds also when
    a producer that it needs had already succeeded, as nearly every job needs
    the same download.
  - If no step was running just then, the catch-ups of all the run's jobs are
    used up. So no cut leaves everything as it was, and there can't be a loop.
    A [stuck](#never-twice-at-once) step counts as running here.
  - The mark is on the job's step and not on the whole run, as a run can also
    hold a job that was simply due then. That one still has its catch-up.
  - The mark is in the database, written in the transaction that makes the run
    and settles the times that the job missed. After a restart both are there,
    or neither. That transaction is flushed to the disk before the run starts
    (`synchronous=FULL`). A power cut can undo Sync's usual commits, and a job
    that brought the whole server down could then be caught up again and again.
    For the same reason the record that a step is running is flushed before it
    starts, in every run: undone, the step would be found still in the queue,
    and would start again at each boot.
  - A catch-up that waits in the queue when Sync ends stays there with its mark.
    It hasn't begun, so nothing cut it off.
  - A regular time that the job misses afterwards counts by itself.
- **A job with a step that still waits in the queue missed nothing.** A run
  that had not started when the update or the shutdown came stays queued, and
  runs when Sync is back. It stands for the times that passed meanwhile, so the
  job isn't queued a second time.
- **A time that is let go** shows in the run history: one run for each return,
  with one `skipped` step for each job that waits. Its reason names the last
  time it missed and the next one: "It was due at 7:00 AM, but Sync couldn't
  start it then. It runs next at 8:00 AM." A time of another day has its date.
  It doesn't say why, as Sync can't tell: it may have been down, or updating. Of
  an interrupted one it says "It was interrupted." in place of the first
  sentence, and of a used-up catch-up "Its catch-up run was interrupted." These
  skips raise no alert and don't count toward the three in a row
  ([Datasets](#datasets)).
- **What follows from it:** an interval of up to 2 hours never catches up. A
  longer one can, also when the day ends before the interval does, as the next
  day's first time is then its next. A daily or weekly job waits only if its
  time is at most 2 hours away, or if its catch-up is used up.
- A job that is new, was turned on, or was given another schedule missed
  nothing, also if it was interrupted: it counts from that moment.
- When the parish's time zone changes, the next time is counted from the
  job's last turn, and a time that is in the past by then counts as missed. The
  day of the change can have two runs.
- When the server's clock is put back by up to an hour, no time runs twice: a
  job waits until the clock passes its last turn again. When it is put back
  further, it was wrong before: the job counts from now, so a time that it has
  already run for can run again.
- When the server doesn't know the saved time zone (an update's zone data can
  drop a name), no job is due, rather than run at the wrong time. One alert
  says to choose the zone again. Run now works throughout.

**A job can thus run again after it was interrupted, and it may have sent its
mail the first time.** So a job that sends mail or makes another change that
can't be repeated notes it in `ctx.state` as it does it, and looks there
first ([Module API](#module-api)).

### Paused after three crashes

Decided by the Administrator on 2027-01-01
([Q5](tasks.md#decided-questions)): **a job that crashes three times in a row is
paused, with an alert to the administrators, until a person turns it back on.**
All the rest of this section is *Proposed*.

**Paused works like off, but a person can still run the job by hand**, to see
whether what made it crash is gone.

| How the job's step ended | Counts as a crash |
|---|---|
| An exception that the job didn't catch, also one of the system's (`OSError`) | yes |
| Killed, too much output, or no proper result | yes |
| The total or the stall timeout passed | yes |
| It [could not be stopped](#never-twice-at-once) | yes, once, when that is found |
| Sync crashed, or the server went down, while it ran | yes, but the first time not if [others ran beside it](#crashed-beside-others) |
| A failure that the job reported itself (`StepFailed`, [something missing](#something-that-is-missing), or a group of nothing else) | no |
| Sync's normal stop, an update or a person stopped it | no |
| It was skipped or never started, or Sync's own code failed, as on a full disk or a locked database before the job's function began or after it ended | no |
| A Preview, however it ended | no |

- **A failure that the job reports is no crash:** the job works, and is right
  again once the other side is. If it counted, an outage of 90 minutes at night
  would pause a job that runs every 30 minutes.
- **A crash of Sync counts for the step that was running**, as it may have
  brought Sync down, for its memory for example. The file with the
  scheduler's lock tells a crash from a normal stop, and goes on doing so until
  the crash is counted. It holds the kernel's boot ID, which also tells whether
  the server itself restarted, and after a crash the one from before it until
  that crash is counted. A stop that took too long, so that the container was
  killed, looks like a crash.
- **Only a success ends the row**, or a person who turns the job back on. A
  reported failure, a stop or a skip between two crashes changes nothing. Runs
  by hand count both ways, as scheduled ones do.
- **The count changes in the transaction that records the step's end.** After a
  crash of Sync that comes before the first tick, so a job that is paused by it
  isn't [caught up](#missed-times).

While the job is paused:

- Nothing is due. What waits of it in the queue is skipped as the pause begins,
  so that Run now works at once and nothing old starts once it is turned back on.
  Only what a person asked for, with Run now or a Preview, stays.
- **Run now works, and its end changes nothing:** a success doesn't turn the job
  on, and another crash sends no second alert of a pause.
- **Jobs that need its data are skipped** and say that it "is paused, as it
  crashed three times in a row". Run now is refused for them with the same
  words. These skips don't count toward the three in a row
  ([Datasets](#datasets)), as the pause has raised its own alert. That holds
  only while the paused job is on: once it or its module is turned off, its
  alert is gone from the Dashboard, and the skips count.
- A Preview runs, also with its data.
- A restart or an update leaves it paused, and so does turning its module off
  and on.

**The alert** takes the place of the third crash's own. It says why the last run
ended, which jobs wait for the data, and that a person turns the job back on, on
the Runs page. A step that can't be stopped sends its own alert as well. After a
crash of Sync that pauses a job both notices come: this one, and the one about
what was running, which says that the job is paused and not when it runs next. The
pause is in the audit trail, as the scheduler's (`schedule`), and so is the
turning on, as the person's.

**Turned back on, it starts afresh**, as a job that was off: with no crashes
counted, and it missed nothing. It runs at its next time.

### Crashed beside others

*Proposed.* With two or three jobs at once, nobody can tell which of them
brought Sync down. If it counted for each, a healthy job could be paused for its
neighbour's fault. So **a job that ran beside others when Sync crashed runs alone
the next time:**

- That crash counts for none of them. Crashes counted before stay.
- **Alone** means that it waits until nothing else runs, and that nothing starts
  beside it. While it waits, no step behind it in line goes ahead, or its turn
  might never come. Steps before it, and those of other runs while it still
  waits for its own data, go on. The Runs page gives this as the reason, for it
  and for those that wait for it.
- **If it succeeds**, it runs beside others again. A failure that it reports
  doesn't end this, as it may have failed before the part that brings Sync down.
- **If Sync crashes while it runs alone**, that counts, and three in a row pause
  it. So a healthy job is never paused for another, and the guilty one is, after
  one crash more than before.
- A Preview counts as one of the others, since it may have been the cause, but
  need not run alone itself: a person sees what becomes of it. It starts beside
  no job that does.
- What is left of a step that [could not be stopped](#never-twice-at-once) may
  be the cause as well, so the first crash beside it doesn't count either. But
  nobody waits for it, as it may never end, and so the second does.
- The notice about what was running names the jobs that now run alone.
- A paused job that a person runs by hand runs alone as well, if it has crashed
  beside others. Turning it back on ends that.

**Jobs that are too much for the server only together** would bring Sync down
again and again, each of them succeeding alone in between. So after the third
crash within 7 days in which several steps ran, Sync goes back to one job at a
time, with an alert that says why and where to change it, and a record in the
audit trail as the scheduler's. Settings says so beside the choice, with the time,
until the number is changed: to save the one that is there stores nothing.
Whoever then chooses two or three again has three more.

**A restart of the server isn't one of these three**, as a power cut says nothing
of the jobs. But each of them still runs alone the next time, since a job can take
the whole server down; the notice says that the server restarted. Where Sync can't
read the boot ID it counts the crash, and the alert also names a power cut or a
restart as a possible cause.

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
    - So one run can't hold two full datasets, as of two producers in a chain:
      the second would reach the limit in all. Every other step would wait for
      room while a stuck run holds more than 15 MiB.
  - **Ending a step for want of memory doesn't free its datasets' memory.** A
    step that the kernel kills cleans nothing up, and a dataset that is
    complete stays in any case. That memory comes back with the first sweep
    after the run has ended.
  - **Deleting** is the scheduler's alone (`datasets.sweep`): after it has
    settled what the last container left, and then every few seconds, once it
    has recorded the ends there are. It deletes the directory of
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
- *Proposed:* **a server with less than 900 MB by its kernel's count runs one
  step at a time,** whatever was chosen before it was made smaller. Two and
  three can't be chosen there. 900 MB is also what the installer advises.
  The choice made before stays stored, and counts again on a larger server.
- **A change holds from the scheduler's next pass,** which saving it starts.
  Lowered, it stops nothing that runs.
- **First in, first out:** the earliest run's first step that can start takes
  a free slot. Steps behind one that has to wait may go ahead.
- **One module runs one step at a time,** whatever the setting, a Preview's
  steps included: its jobs may share a sign-in or write to the same place. The
  second waits in line, and the Runs page says for which. It holds up no other
  module's job behind it.
  - This goes for a module that makes data too. So there is one ParishSoft
    download at a time, and a Preview waits for a scheduled one.
  - Beside a job that is [stuck](#never-twice-at-once), no step of its module
    starts until Sync is restarted, a Preview's neither: it is skipped with that
    reason, and so is each job that needs its data. The notification and the
    alert say so. A stuck Preview holds nobody up, as it writes nothing.
  - A job that is due again while it waits for another job of its module is
    skipped, as for its own earlier run. It isn't when a Preview is in the way.
- **A step that makes data waits until there is room for it:** for the most it
  may write, beside all data there is and the most that the producers now
  running may write ([the limits](#datasets)). So no job fails because others'
  data takes the room.
  - A larger room for more steps at a time would not do. A run keeps its data
    until it ends, also while its next step waits for its module's turn. So
    there can be more runs with data than steps at a time.
  - While nothing else runs, such a step starts in any case, as no end would
    make room for it.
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
  like any other run; the UI shows its place in the queue. So it may hold up
  a scheduled job for its own length, but never makes it skipped: while a
  Preview is in a job's way, the job stands in line once, and its next times
  are neither skipped nor counted nor in the history, also if other jobs wait
  before it. Nor is a time that comes just as the Preview ends and the job
  starts.
- **One at a time for each module**, whoever asks and whichever record it is
  of. Another is refused, and says whose is under way. Any administrator can
  cancel it. It waits while a job of the module runs, and a job while it runs
  ([Concurrency](#concurrency)). One that could not be stopped holds up no
  other, and no run of
  the job. It has a notification and an alert of its own, as it may still be
  running.
- **It is refused before it is queued** when its edits could not be saved,
  when its settings or another part of the module's had a problem before that
  a save would leave, when the
  module or one of its producers has no credential that it can use, when a job
  of such a module is [stuck](#never-twice-at-once), and during an update. So it is when the module's whole settings are larger than 2 MiB
  (*Proposed*).
- **One that waits goes on after an update or a restart.** If the update
  changed the module's `config_version`, its document is of the old one, so it
  is skipped and asks to be previewed again.
- **Its results, which name people, are kept for 24 hours** after its end, or
  until the next Preview of the same record (or of the same module's own
  settings) is asked for. Every administrator can see them.
  - An older one is never shown, whether or not it has been deleted yet. The
    scheduler deletes them in each pass, with the progress, reasons and
    summaries of the run's steps. The run itself stays in the history, whose
    pages show those words no longer than that either.
  - If a step could not be stopped, its run may have no end until Sync is
    restarted. The 24 hours count from when that was found, and the edits
    that it tried go with the results.
  - A backup of the database can hold them for longer, as long as the backup
    is kept. After a restore, those too old are not shown and the first pass
    deletes them.
  - A step that failed keeps no list, as it would be only the start of one.
  - The list, and what a Preview's job says in its reason and summary, go to
    no log, notification or audit record. The audit record holds who asked,
    the run, the module and the record's id. A test finds every place that
    logs or sends the words of a step.
- **After a restart** a Preview that was running is not among the jobs that the
  administrators are told of: it has changed nothing that they should check.
- **It saves no revision of its edits.** As any run, it stores the defaults of
  a module that has no config yet as that module's revision 1, its own or a
  producer's: that is what the module runs with, and not an edit.
- **A result is out of date** once what would be saved is no longer what was
  previewed: the record, or a module-level setting, which the job goes by too.
  A change of another record doesn't count, nor does another spelling of the
  same values, or a field that an update has added with its default.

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
- `ctx.wanted` — for a job that makes data for others: what those that read it
  want. It holds every reference in their settings, and the number of the
  settings that were looked at, for each module.
  - The readers are the modules with a job in the same run. After Run now on the
    producer itself, which has none, they are all readers that are on. In a
    Preview the edits count in place of the saved settings.
  - It is worked out when the job first asks for it. A job that doesn't ask, or
    whose data nobody reads, costs nothing.
  - A record that is turned off counts too, as a Preview may be of it.
  - A reader takes its own settings when it starts, which may be newer. Only
    such a one may meet an entity that wasn't loaded.
- `ctx.module`, `ctx.config_revision` — the module's name, and the number of
  the settings in `ctx.config`, which is `None` for a Preview's edits.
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
  - It raises `MailNotSent` for a message that Google didn't take after up to a
    minute of trying, and `MailUnsure` for one that was perhaps sent. The job
    catches both, counts an error and goes on: what it changed stays changed.
    It never sends the second kind again. Uncaught, each is a crash.
  - A job that was stopped while it sent can run again. Before it sends, it
    notes in `ctx.state` what the email reports, so that no second one does.
  - If no message at all can be sent, as nothing is set up or Google refuses
    the account, the step fails.
  - Limits: see [providers](../providers/spec.md#mail).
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
- `ctx.change(what, whom, why, loses=…)` — one line of a Preview's list. It
  does nothing outside a Preview, so a job can call it either way. `loses`
  must be given: whether it removes or overwrites something. Those lines come
  first in the list, in whatever order the job names them.
- `ctx.looking_up(kind, id, gone=…)` — a `with` block that asks a service about
  one entity. `gone` says of an exception whether it is the service's own word
  that there is no such entity. Then the entity is stored as missing and
  `MissingReference` is raised ([below](#something-that-is-missing)). If it
  can't be stored, the error is raised all the same, and the step doesn't try
  again for the next. What may rightly be absent at a service is asked about
  without it.
- `ctx.saw(kind, found, asked=…, complete=…, gone=…, check=…)` — stores what a
  service calls things, in the
  [current-names table](../modules/spec.md#current-names-table). Nothing else
  in a job may write there. `check` is called in the same transaction, and
  raises if the answer may not be used any more. In a Preview it does nothing. A job that reads its
  entities anyway passes their names on, which also ends their being missing.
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

**A service that can't be reached, or answers with an error, must end in
`StepFailed` too.** Left as an exception it is a crash, and an outage would
[pause the job](#paused-after-three-crashes). Each module's tests show that it
doesn't. Each request has a time limit shorter than the job's stall timeout,
retries included, or a service that hangs would count as a job that does.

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

#### Something that is missing

An entity that the config [refers to](../modules/spec.md#missing-references)
and that isn't there must never pass for an empty source.

- **Whoever looks one up by its ID raises `MissingReference(kind, id)`** when
  there is none, never an empty list or `None`. It is an ordinary exception,
  so a job can catch it for each rule, leave that rule alone and go on with
  the next. It catches it around the whole rule, and writes only after it has
  read all that the rule needs.
- **Making one is enough for the step to fail.** A job that caught it ends as
  `failed` all the same, with a reason that names the entity and the rules
  that use it. A reason of the job's own follows that, as a long one is cut at
  its end.
- **Only the job's own process is heard, until the job's function returns.** So
  a job that starts processes raises the error again in its own, and it waits
  for its threads.
- **It is a failure that the job reports, never a crash.** If the job also
  ends with an unexpected exception, `sys.exit` or a cancelled task, that is
  one, and the log says what was missing.
- **The ParishSoft data must do this too**
  ([#2219](https://github.com/epiphany40223/parishkit/issues/2219)). One shared
  function rebuilds it from its dataset, and every module reads ministries and
  workgroups from that alone. For an ID that isn't in the data, `[]` and
  `.get()` alike raise `MissingReference`, also when `.get()` was given a
  default. A ministry or workgroup that exists and has nobody in it gives an
  empty list. `in` says whether there is one, without raising. One that the
  download [wasn't asked for](../parishsoft-download/spec.md#the-data) raises
  `NotLoaded` in all three. One that names hardly anybody whom ParishSoft's own
  lists have is there, but `[]` and `.get()` raise `Unusable`, a kind of
  `MissingReference`.
- **The ParishSoft download must not make things missing by mistake** (#2219).
  It checks that the answer is about the right organization before it calls
  `ctx.saw`, as another's whole list has none of this parish's ministries. If
  an answer is empty or cut short, it fails and publishes nothing.
- **The reason names a rule and an entity as the pages do,** and as the log
  does for a rename (decided by the Administrator, 2027-01-01). Entities are
  ministries, workgroups, groups, calendars, lists and files, never a member or
  a family. An entity's name may still be a person's, as a personal calendar's
  is, but [a rule's label isn't](../modules/spec.md#config-schema). Without them
  nobody would know which rule to fix. Everything else in a reason
  [holds no personal data](#progress-protocol).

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
| `change` | `what`, `whom`, `why`, `loses`, for a Preview's list |
| `result` | `status`, `summary`, `reason`, `where` (the place in Sync's code of an unexpected exception), `crashed` (whether there was one; without it, no) |

A heartbeat is sent by working code (a page fetched, a request answered),
never by a timer, which would hide a hung call from the stall timeout. The one
exception is a wait that the job itself has chosen and that has its own end,
such as the pause that a service asks for before the next request: the job may
send heartbeats while it waits, as it really is waiting. A step succeeds only
when it sent a successful `result` and exited with status 0.

The summary of a `result`, its reason when it failed, and a `progress` message
hold no personal data, such as a person's name or address, with
[one exception](#something-that-is-missing). They stay with the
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
  5,000 are dropped, and their number is logged. Of the changes, those that
  lose nothing are dropped first. The place of a crash can't be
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
| A person cancels; a timeout, a stall or the [drain limit](#during-an-update) passes | TERM to the group, a grace, then KILL to what is left, then reaped. Nothing else is affected. | 30 s grace, 5 s to end after KILL |
| The container is stopped (an update, `systemctl stop`, a reboot) | gunicorn passes the stop to its worker. The scheduler starts nothing more and stops all steps at the same time, as above, and records each as `interrupted`. A grace already running is cut to the shorter one. | 5 s grace, 5 s after KILL; the last records by 14 s; gunicorn's `graceful_timeout` 20 s; Podman's stop timeout 30 s |
| The web worker crashes or is killed | The kernel kills each step's process at once, and the rest with the container. | gunicorn notices within 1 s |
| The web worker hangs | gunicorn aborts it, kills it a second later, and the container ends as above. | gunicorn's `timeout`, 30 s |
| Requests hang while the worker's main loop runs | Podman's health check kills the container. | three failed checks, a minute apart |
| The scheduler thread fails | It writes the error to standard error, gives the log 2 s to be written, and ends the worker with `os._exit`: a portal that silently runs nothing is worse than a restart. Step threads need not notice, because they end with the process, and the kernel kills their steps. | 2 s |
| A step's thread fails | Leaving the wait for any reason stops the step first, and the step is `failed`. If the thread cannot even report that, it ends the worker in the same way. | as for a cancel |

- After the container ends, systemd starts it again 10 s later, and later each
  time. After six automatic restarts it waits 2 minutes before each further
  one. They add up over months, until Sync is stopped and started or updated
  ([deployment](../deployment/spec.md#https)). The portal is away meanwhile.
  That is the price of this design: gunicorn alone would replace a worker
  within a second or two. Workers end only by a fault, since nothing
  recycles them.
- The first start after an end that wasn't normal says so in Sync's log: after
  a crash, a kill, a stop that took too long, or a server that went down.
- **Open files.** A worker that can open no more files ends. Podman 4.9.3 lets a
  container of root's open 1,048,576, or as many as it may itself if that is
  less (systemd's default is 524,288), far more than gunicorn's 1,000
  connections need. So the unit sets no `Ulimit=`.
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
  - *Proposed:* trouble of the database itself is tried again every second for
    as long as it takes: a lock, a failing disk, a full one, or a damaged file.
    Damage won't pass by itself, but a restart doesn't repair it either, and
    would come again and again. So the portal stays up, as far as it can
    without the damaged part, and a person can see what is wrong. A statement
    that the database refuses is a fault in Sync. That counts as a failure of
    the scheduler, which ends the worker ([above](#what-happens-when)).
  - *Proposed:* such trouble is logged at first and then every 10 minutes. At
    10 minutes the administrators get one notification, and another once the
    scheduler can work again. Progress that can't be saved is only logged.
  - *Proposed:* meanwhile every queued step waits "until Sync can use its
    database again". The database may still call a step running that has ended,
    so no reason names it.
  - An end that can't be written doesn't keep the other jobs from their times,
    though it keeps its own slot.
- **A step's row is written before it starts.** If that write fails, the step
  does not start. If the start itself fails, the thread reports it and the
  step is recorded `failed` with the reason.
- **The result decides when the job is free.** While it cannot be written,
  the row stays `running` and the job stays locked.
- **At a shutdown** the scheduler tries until 14 s after it has seen the stop,
  which a wait for the lock can delay by 2 s.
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
- A run that had not started any step stays queued, a
  [Preview](#preview-runs) as well. The document of a Preview that had started
  is deleted.
- All leftover dataset directories are deleted.
- Whether an interrupted job runs again now or at its next time is under
  [Missed times](#missed-times), and the notification says it for each. It is
  sent once that has been decided; during an update, it says that this comes
  once the update has ended.

### Never twice at once

A job's scheduled and Run now runs never overlap, by four checks:

1. **One scheduler per container**, since gunicorn forks one worker.
2. **One scheduler per database.** It holds an exclusive lock (`flock`) on a
   file in the data volume while it lives, which the kernel drops when it
   ends. A second container on the same volume fails to start and says so,
   rather than run without a scheduler.
3. **One running step per module.** The queue never starts a step while one
   of the same module runs: it waits, or is skipped if that one is stuck.
   Behind it,
   the database refuses a second row (a unique index over the running,
   non-Preview steps of a job), so a mistake there cannot start one.
4. **A job is released only when its whole group is gone.** The step's
   process is reaped only after nothing else runs in its group. Members it
   left behind are stopped first. A process that had left the group would not
   be seen until the container ends, which is why module code may not start
   one.

**A group that KILL does not empty** (a process stuck in the kernel) keeps its
step `running` and its module's jobs locked, and an alert says so, naming the
job, the limit and the elapsed time. Other modules' jobs go on, and so does the
rest of its run:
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
| A web worker fault | ends running steps; portal away for 10 s or more, and after six automatic restarts for 2 minutes each time | steps go on; gunicorn replaces the worker in seconds |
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
  - The request is saved on the run first, with its audit record, and then the
    scheduler is woken. It reads the request from the database in each pass,
    and passes it to the running step's thread; and it reads it in the
    transaction that starts each step. So a cancel that falls between two
    steps, or before a thread exists, is not lost.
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
- **An update** lets what has begun finish first: see
  [During an update](#during-an-update).
- The stop comes from `pk_cron_runner.run_job`, through its arguments for
  [a caller that supervises its job](../../pk-cron-runner/spec.md#a-caller-that-supervises-its-job).

### During an update

Decided by the Administrator on 2027-01-01 ([Q4](tasks.md#decided-questions)).
Everything in Sync pauses during an [update](../deployment/spec.md#updater),
but what has begun is finished first. This **drain** is the normal way for an
update to meet a running job: the updater raises the maintenance barrier at
once, and goes on when nothing runs, before anything else can start.

- **No new run starts** while the barrier is up, and no time is counted as due.
  Once it is down, a run that waited starts only after the scheduler has looked
  at what each job missed, as a waiting run stands for the times that passed.
- **A run that has started finishes all its steps**, also those that have not
  begun. Half a sync is worse than a longer wait, and the run's datasets would
  be gone after the restart.
- **Runs that wait in the queue stay queued** and don't hold up the update.
  They start afterwards, in their order. None runs twice for it: a job whose
  step waits [missed nothing](#missed-times).
- **The drain limit** is how long an update waits for the runs under way: a
  setting, 1 hour by default. *Proposed:* from 10 minutes to 2 hours, as the
  updater holds the server's lock all that time, and the update can come after
  its window by as much. It counts from when the scheduler first sees the
  barrier. The setting is read then, and holds for that drain; for as long as
  the database can't be read, the default does. A flag file that can't be read
  lets no new run start, but neither begins nor ends a drain, as no update may
  be there; one under way keeps its limit. So does one whose barrier is lowered
  and raised again within 5 seconds, which the scheduler may not see.
- **At the limit** each step that still runs is stopped as `interrupted`, and
  the later steps of its run end so too. Nothing starts any more, also after a
  step that ended well just then. Whether they run again is under
  [Missed times](#missed-times). Each is recorded so only once it has really
  ended.
- **A step that is [stuck](#never-twice-at-once)** would keep the container
  from ending. One that is stuck before the update puts the update off. One
  that gets stuck during the drain ends the update as abandoned.
- **The portal keeps serving**, and its pages say why nothing new starts.
  Every other change is refused, but **Cancel works for a run that has started**,
  and the page says that it lets the update go on sooner.
- **When the barrier goes down** without a restart, as when an update is
  abandoned, the drain is over: a step that wasn't being stopped goes on, and
  the scheduler takes up its work as after any update.

**The update goes on at once when the last job ends.** The updater doesn't look
for a moment without jobs, as on a busy server there may be none at its firings.
It raises the barrier although a job runs, and then asks `/health` every 5
seconds. The end of a step wakes the scheduler, which records it within about a
quarter of a second. So the updater knows within about 5 seconds, and until it
stops Sync the barrier lets nothing start. What it does by each answer is one
table in the [deployment spec](../deployment/spec.md#what-the-updater-does-by-health).
It goes by these fields:

- **`steps_running`** is the number of steps that run, without stuck ones. It
  counts a step from before the last look at the barrier that lets it start,
  until its end is **recorded**. Behind the barrier it is at least 1 while a
  run that has started may still start a step, so it is never 0 for a moment
  between two steps of a run. At 0 nothing runs, and nothing will start.
  While the scheduler can't use the database it is at least 1 too, as nobody
  can say that nothing will start.
- **`steps_stuck`** is the number of stuck steps, which no wait ends.
- **`steps_unsure`** (*Proposed*) tells those two cases apart: for how many
  seconds the scheduler has not been able to use its database, and 0 while it
  can. From 600 on, the updater doesn't say that a job runs, but that Sync can't
  say what runs, and doesn't update, at night or by hand. A person then restarts
  Sync or repairs the database, and starts the update again.
- **`drain_limit`** is the limit in seconds: that of this drain once
  the scheduler has seen the barrier, and the setting until then. The updater
  waits for so long, and a margin for the last stop (35 s) and its record.

The updater itself signals no step.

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
