# pk-cron-runner — scheduled job runner for the other pk-* tools

**Category:** Scheduler / operations. Writes to: local lock files, the JSONL log
file, and Slack (no external service data is changed).

## 1. Purpose & role in ParishKit

`pk-cron-runner` is the operations wrapper the parish IT administrator points
`cron` at instead of invoking the sync/lookup tools directly. It runs an ordered
list of configured commands (typically the other ParishKit tools such as
[`pk-sync-ps-to-ggroup`](../pk-sync-ps-to-ggroup/spec.md),
[`pk-sync-ps-to-cc`](../pk-sync-ps-to-cc/spec.md), and
[`pk-create-ps-ministry-rosters`](../pk-create-ps-ministry-rosters/spec.md))
while adding the safety features bare `cron` lacks: a single-instance lock so two
runs cannot overlap, stale-lock recovery so a crashed run does not block future
runs forever, per-job timeouts that tear down a hung child and its descendants,
captured child output, and an optional Slack summary on failure (or success). It
embodies the "unattended operation with loud failure" intent in
[the system spec](../intro/spec.md#design-intent-and-goals); see also the
[architecture skeleton](../intro/spec.md#architecture-and-data-flow) and the
[tool catalog](../intro/spec.md#tool-catalog).

Unlike the sync tools, this runner does **not** read ParishSoft or write to any
external service, so it never performs reconciliation and never gates on the
dry-run write contract; it orchestrates *other processes*.

## 2. Invocation

- **Console command:** `pk-cron-runner` (declared in `pyproject.toml`
  `[project.scripts]` as `pk-cron-runner = "parishkit.cli:run_main"`).
- **Entry point:** `parishkit.cli.run_main(argv)` lazily imports
  `parishkit.pk_cron_runner.main` and returns its exit code. Note: `run_main`
  does **not** wrap the call in the shared `run_user_facing` error funnel —
  `pk_cron_runner.main` performs its own error handling and exit-code mapping
  (see [Failure modes](#7-failure-modes--exit-codes)).
- **Wrapper script:** `scripts/pk-cron-runner/pk-cron-runner.py` is a
  `#!/usr/bin/env python3` shim that calls `run_main()` and exits with its
  return value, so the tool runs from a checkout without installation.
- **`--version`:** prints `pk-cron-runner <package-version>` (the installed
  `parishkit` version, e.g. `pk-cron-runner 0.1.0`) and exits `0`. This is the
  tool's own short-circuit flag, evaluated before any config/logging work — its
  documented purpose is to "show that the console entry point is installed."

Typical scheduling (operator docs: `scripts/pk-cron-runner/README.md`):

```cron
*/15 * * * * /opt/parishkit/bin/pk-cron-runner --config /opt/parishkit/config/runner.yaml
```

## 3. Command-line options

The tool registers the shared flags via `add_common_arguments`, then adds its
own. For the shared flags' semantics and precedence see
[Shared CLI layer](../intro/spec.md#shared-cli-layer).

**Shared flags that take effect here:** `--config`; `--verbose/--no-verbose`,
`--debug/--no-debug`; `--log-file`, `--log-dir`; `--slack-token-file`,
`--slack-channel`, `--slack-log-level`. These drive `resolve_common_options`
and `setup_logging`.

**Shared flags accepted but unused:** `--dry-run/--no-dry-run` and the
ParishSoft flags `--ps-api-key-file`, `--ps-cache-dir`, `--ps-cache-limit`. They
are parsed and resolved into `CommonOptions` (and their config sections are
validated) but the runner never reads them, because it makes no ParishSoft calls
and is not a mutating tool. The runner therefore never calls
`require_explicit_write_mode`.

**Tool-specific options** (all defined in `build_parser`):

| Option | Type / form | Effect |
| --- | --- | --- |
| `--version` | flag | Print version line and exit 0 (short-circuits everything else). |
| `jobs` (positional) | `nargs="*"` | Names of configured jobs to run; empty = all enabled jobs. |
| `--include-disabled` | flag | Run jobs whose `enabled: false`, including when named explicitly. |
| `--continue-on-failure` | flag | Force `stop_on_first_failure=False` for this run (overrides config). |
| `--lock-file` | path | Override the lock file path (config and default ignored). |
| `--stale-after` | duration string | Override the stale-lock age threshold (e.g. `16m`). |
| `--stale-action` | choice | One of `exit-and-alert`, `remove-and-continue`, `fail-closed`. |
| `--timeout` | duration string | Blanket per-job timeout applied to **every** job this run (`parse_job_timeout`: whole seconds, 1 s to 24 h). |
| `--command` | `argparse.REMAINDER` | Run a single ad-hoc command instead of a config file. |

Notes on the tool-specific flags:

- `--command` consumes the rest of the argv as the child's argv list (argv-style,
  no shell). It is **mutually exclusive with `--config`**: combining them raises
  a `ConfigError` → exit 2. An empty `--command` (no following words) is a usage
  error → exit 2, even if a default config exists (the default job must not be
  used as a fallback).
- Duration strings (`--stale-after`, `--timeout`) are parsed by `parse_duration`
  (see [§4](#4-configuration-schema)); `--timeout` is further bounded by
  `parse_job_timeout`. A CLI `--timeout` overrides the timeout on *all* jobs; an
  absent `--timeout` leaves configured per-job timeouts untouched.
- `--lock-file`, `--stale-after`, `--stale-action` each fall back to the
  config-file lock value when not given (`_apply_cli_overrides`).

## 4. Configuration schema

The runner config is one YAML file (template:
`scripts/pk-cron-runner/example-config.yaml`). `load_runner_config(path)` reads
it with `load_yaml_config(path, required=True)` and hands the mapping to
`parse_runner_config(data, base_dir=path.parent)`, which normalizes every scalar
at the boundary into typed dataclasses (`RunnerConfig`, `LockConfig`,
`JobConfig`). Relative `lock.path` and per-job `cwd` are resolved against the
**config file's directory** (`base_dir`), matching the shared
[path-resolution contract](../intro/spec.md#runtime-model-and-installation).

The runner reads these sections. The shared `common`, `logging`, `parishsoft`,
and the Slack credential keys (`token_file`, `channel`, `level`) are consumed by
`resolve_common_options` / `setup_logging` — see
[Configuration system](../intro/spec.md#configuration-system). The runner's
own `parse_runner_config` reads `lock`, `runner`, `slack`, and `jobs`. It does
**not** reject unknown *top-level* keys; only the per-section allowed-key sets
below are enforced (`reject_unknown_keys`).

### `lock` (mapping) — allowed keys: `path`, `stale_after`, `stale_action`

| Key | Type | Default | Rules |
| --- | --- | --- | --- |
| `path` | string path | `default_run_dir()/runner.lock` | Via `_path`; `~` expanded; relative resolved against config dir. |
| `stale_after` | duration | `None` (staleness off) | Via `parse_duration`. `None` → locks never go stale. A YAML value of numeric `0` also disables staleness because `parse_runner_config` stores `None` for falsy parsed values. |
| `stale_action` | choice | `exit-and-alert` | One of `exit-and-alert`, `remove-and-continue`, `fail-closed`. |

### `runner` (mapping) — allowed keys: `stop_on_first_failure`, `notify_success`, `context`

| Key | Type | Default | Rules |
| --- | --- | --- | --- |
| `stop_on_first_failure` | bool | `true` | Strict bool (`_bool_value`); a string like `"false"` is rejected. |
| `notify_success` | bool | `false` | Legacy fallback for `slack.notify_success` (see precedence below). |
| `context` | string | `None` | Optional label prefixed to summary messages. |

### `slack` (mapping) — allowed keys: `token_file`, `channel`, `level`, `notify_success`, `context`, `include_output`

`token_file`, `channel`, `level` are validated here for typo-proofing but
consumed by the shared Slack/logging setup. The runner additionally reads:

| Key | Type | Default | Rules |
| --- | --- | --- | --- |
| `notify_success` | bool | `false` | Preferred source for "notify on success"; falls back to `runner.notify_success`. |
| `context` | string | `None` | Used only if `runner.context` is unset (`runner.context` wins). |
| `include_output` | bool | `false` | When true, failed jobs' captured stdout/stderr are embedded in the Slack failure summary (redacted). Maps to `RunnerConfig.include_output_in_slack`. |

Cross-section resolution in `parse_runner_config`:

- `notify_success = slack.notify_success` if present, else `runner.notify_success`,
  else `False`.
- `context = runner.context or slack.context` (runner section wins).

### `jobs` (list) — each item is a mapping; allowed keys: `name`, `command`, `enabled`, `cwd`, `env`, `timeout`

| Key | Type | Default | Rules (`_parse_job`) |
| --- | --- | --- | --- |
| `name` | string | required | Non-empty string; must be **unique** across jobs (`_validate_unique_job_names`) or `ConfigError`. |
| `command` | list[str] | required | Non-empty list of strings (`_string_list`); an argv list, never a shell string. |
| `enabled` | bool | `true` | Strict bool; disabled jobs are skipped unless explicitly included. |
| `cwd` | string path | `None` | `~` expanded; relative resolved against config dir; passed to the child as its working directory. |
| `env` | map[str,str] | `{}` | Must be a mapping of string→string; layered over the runner's environment ([child environment](#child-environment)). |
| `timeout` | duration | `1h` | `parse_job_timeout` (see below); every job has a limit. |

### `parse_duration` (used by `lock.stale_after`, `job.timeout`, `--stale-after`, `--timeout`)

- `None` or `""` → `None`.
- `bool` → `ConfigError` (bool is a subclass of int and must not be accepted).
- `int`/`float` → seconds; must be `>= 0`, else `ConfigError`. For YAML
  `lock.stale_after`, numeric `0` is parsed successfully but then treated as
  unset (`None`) by `parse_runner_config`, so locks never go stale. In direct
  `LockConfig` construction, `timedelta(seconds=0)` means immediately stale.
- `str` → last char is the unit (`s`=1, `m`=60, `h`=3600, `d`=86400); the rest
  must be all digits with integer value `>= 1`. So `"30m"`, `"16m"`, `"7d"` are
  valid; `"0s"`, `"1.5m"`, `"abc"`, `"m"` raise `ConfigError`.
- Other types → `ConfigError`.

### `parse_job_timeout` (used by `job.timeout` and `--timeout`)

Every job has a time limit
([PS-R-012](../process-safety/spec.md#limits-stopping-and-reaping)).
`parse_job_timeout(value, key)` returns `DEFAULT_JOB_TIMEOUT` (3600 s) for
`None` or `""`; otherwise it parses the value with `parse_duration` and requires
a whole number of seconds from 1 to `MAX_JOB_TIMEOUT` (86400 s, one day), so
`0`, `1.5`, `"2d"` and `"90000s"` raise a `ConfigError` naming the key (exit 2).
`JobConfig` itself refuses a timeout that is missing, not a number, not above 0
or above `MAX_JOB_TIMEOUT`; library callers may pass fractional seconds.

### `--command` (single-command) mode config

When `--command` is used, `_single_command_config` builds a `RunnerConfig`
without a YAML file: one `JobConfig(name="command", command=args.command,
timeout=parse_job_timeout(args.timeout))`, lock path from `--lock-file` (else the
default `run/runner.lock`), `stale_after`/`stale_action` from CLI (default action
`exit-and-alert`), and `stop_on_first_failure=True`.

## 5. Behavior & algorithm

`main(argv)` orchestrates a single invocation:

1. **Parse args.** If `--version`, print and return `EXIT_SUCCESS`.
2. **Mode guard.** `--command` together with `--config` → `ConfigError`
   ("`--command` cannot be combined with `--config`").
3. **Resolve the effective config path** (`_effective_config_path`):
   `--config` → its absolute resolved path; else `--command` present → `None`;
   else the default `config/runner.yaml` **if it exists**, otherwise `None`.
   `args.config` is then set to this path so `resolve_common_options` reads the
   same YAML the runner does (so the config's `logging`/`slack` sections drive
   logging even with no `--config` flag). The default path is read through
   `_default_runner_config_path`, which honors a monkeypatched
   `DEFAULT_RUNNER_CONFIG` (a test seam).
4. **Resolve common options** (`resolve_common_options`) and **set up logging**
   (`setup_logging` for logger `parishkit.pk_cron_runner`). A logging-setup
   failure (`OSError`/`RuntimeError`/`ValueError`, e.g. a Slack channel given
   with no token) is wrapped as `ConfigError` → exit 2.
5. **Load or build the runner config** (`_load_or_build_config`): a config path
   → `load_runner_config`; else `--command` → `_single_command_config`; else
   `RunnerConfigError("no runner config found at <default>; provide --config or
   --command")` → exit 2.
6. **Apply CLI overrides** (`_apply_cli_overrides`): lock path / stale-after /
   stale-action from CLI flags (else config values); a CLI `--timeout` rebuilds
   every job with that timeout (`replace(job, timeout=...)`).
7. **Continue-on-failure:** if `--continue-on-failure`, rebuild the frozen
   `RunnerConfig` with `stop_on_first_failure=False` (other fields preserved).
8. **Log a startup summary** (info: job count, selection, include-disabled) and
   a debug line carrying the **redacted** config (`redacted_runner_config` via
   `log_extra`).
9. **Run under guards.** Enter `_signal_handlers()` and a `LockFile`, then call
   `run_jobs(...)`. The lock metadata records the *redacted* invocation argv
   (`sys.argv`, or the passed `argv` in tests).
10. **Summarize** (`_log_summary`) **after** the lock is released, and return the
    aggregate exit code.

### Job selection (`select_jobs`)

- No names given: all jobs in config order, dropping disabled unless
  `--include-disabled`.
- Names given: unknown names → `RunnerConfigError("unknown job(s): ...")`;
  results follow the **requested order** (not config order); requested-but-
  disabled jobs are still dropped unless `--include-disabled`.
- An empty resulting selection → `RunnerConfigError("no jobs selected")` (raised
  in `run_jobs`).

### Running jobs (`run_jobs` → `run_job`)

For each selected job, `run_jobs` logs `running job <name>: <redacted argv>`
(info), runs it, appends the `JobResult`, and on failure logs why (error,
`_log_job_failure`): `job <name> did not start: <reason>`, `job <name> timed
out: limit <n>s, elapsed <n>s` (adding that the job did not finish when
`finished` is false), `job <name> was ended by signal <n>`, or `job <name>
failed with exit code <rc>`; if
`stop_on_first_failure` it breaks. The captured
child stdout/stderr is kept in the result. It is not logged by `run_jobs`, but if
`slack.include_output` / `RunnerConfig.include_output_in_slack` is true, the
bounded redacted output is embedded in the CRITICAL failure summary, which goes
to both Slack (when configured) and the runner's normal log handlers.

`run_job(job, *, base_env, on_timeout=None, ...)` is the library entry point.
Every outcome of the job is a `JobResult`; the call blocks until that result is
known. Its other arguments are for
[a caller that supervises its job](#a-caller-that-supervises-its-job); this
section describes the call without them, as `pk-cron-runner` makes it:

- **`SIGCHLD` check:** unless `signal.getsignal(SIGCHLD)` is `SIG_DFL`, the job
  is not started and the result has `started=False`, `returncode=EXIT_JOB_FAILED`
  and the reason in `stderr` and `problems`. With `SIGCHLD` ignored the kernel
  reaps the job itself and `Popen` reports exit 0 for a job that failed. The
  check cannot see the rest of the condition: nothing else in the process may
  reap the runner's children (`waitpid(-1)`, `os.wait()`, a `SIGCHLD` handler
  that reaps), or `Popen` reports exit 0 for them too and the stop cannot reach
  their groups ([PS-R-009](../process-safety/spec.md#signalling)).
- `env = {**base_env, **job.env}`: exactly the caller's `base_env` with the
  job's `env` on top; the library inherits nothing itself
  ([child environment](#child-environment)).
- stdin is `/dev/null`
  ([PS-R-005](../process-safety/spec.md#starting-programs)); stdout/stderr are
  spooled to `tempfile.TemporaryFile()`s.
- `subprocess.Popen(command, cwd=job.cwd, env=env, stdin=DEVNULL, stdout,
  stderr, start_new_session=True)` — the child gets its own session/process
  group so a timeout can signal the whole group, not orphan grandchildren.
- **Elapsed time** is measured with a monotonic clock from just before the
  spawn and stored in `JobResult.elapsed` for every outcome.
- **Spawn failure** (`OSError`, e.g. missing executable or missing `cwd`, or no
  temporary output file): `JobResult(returncode=EXIT_JOB_FAILED, stdout="",
  stderr=str(exc), started=False)`, with the reason also in `problems`.
- The live process is tracked in `_ACTIVE_PROCESSES` (for signal cleanup).
- `process.wait(timeout=job.timeout)`. On `TimeoutExpired`: `_terminate_process`
  stops the group ([process teardown](#process-teardown-_terminate_process-_signal_handlers)),
  and `run_job` returns `JobResult(returncode=EXIT_TIMEOUT, ..., timed_out=True,
  finished=..., problems=...)` with captured output. Otherwise it returns a
  `JobResult` with the real `returncode`. `finally` removes the process from
  `_ACTIVE_PROCESSES`.
- **Any other exception** leaving the wait or the stop (`KeyboardInterrupt`, a
  caller's handler raising `SystemExit`, `MemoryError`, an unexpected `OSError`)
  first runs `_terminate_process` on the job, so its group is stopped and its
  leader reaped, and then propagates: a job does not outlive its supervisor
  ([PS-R-013](../process-safety/spec.md#limits-stopping-and-reaping)). Under the
  CLI the signal handler has already stopped the job, so this does nothing more.
- A job's `Popen` must be stopped only by the thread running `run_job`: a stop
  from another thread races that thread's reap. To cancel, another thread
  leaves a request that [`watch`](#a-caller-that-supervises-its-job) finds.
- A captured-output read that fails yields a short note in place of the output.
- `JobResult.ok` ⇔ `returncode == 0`, `finished`, and none of `timed_out`,
  `stopped` and `output_exceeded`. A result tells apart an
  exit status (`returncode` ≥ 0), the signal that ended the leader
  (`end_signal`, from a negative `returncode`; `None` otherwise) and a timeout
  (`timed_out`, with `returncode == EXIT_TIMEOUT` and `end_signal` `None`).
- `JobResult.stopped` says why the runner stopped the job: `"timeout"` here,
  and `None` for a job that ended by itself.
- `JobResult.finished` is false when the group may still be running (any of it
  survived `SIGKILL`, or its leader was reaped outside the runner);
  `JobResult.started` is false when the job never ran; and `JobResult.problems`
  lists, in order, every start and stop report (a refused or failed group
  signal, a leader reaped elsewhere, a group that survived `SIGKILL`, why the
  job did not start). They are also logged to `parishkit.pk_cron_runner`, but a
  library caller keeps them from the result. The failure summary prints each
  under its job.

**Timeout record**
([PS-R-014](../process-safety/spec.md#limits-stopping-and-reaping)). When a
job's limit passes, `run_job` builds a `TimeoutRecord(job, limit, elapsed,
pgid)` and hands it to `on_timeout` **before** it stops the group, so the record
exists even if the runner is stopped meanwhile. The default recorder,
`log_timeout`, logs one ERROR line, `job <name> timed out: limit <n>s, elapsed
<n>s; stopping its process group <pgid>`; `run_jobs` passes one bound to its
logger, so under the CLI it reaches the persistent JSONL log file and standard
error (and Slack when configured at ERROR). A recorder that raises does not
change the job's outcome: `_record_timeout` prints the timeout and the
recorder's error to standard error instead. A library caller (such as Sync's job
runner) passes its own recorder. The recorder runs synchronously before the
group is stopped, so it must bound its own work (a database write with a lock
or statement timeout, for example), or it delays the stop.

**Output capture bound** (`_read_captured_output`): only the last
`MAX_CAPTURED_OUTPUT_BYTES` (200,000) bytes are read back; if truncated, the text
is prefixed with `"... output truncated ...\n"`. Decoded as UTF-8 with
`errors="replace"`.

**Aggregate exit code** (`_results_exit_code`): any timed-out job → `EXIT_TIMEOUT`
(4); else any non-ok job → `EXIT_JOB_FAILED` (1); else `EXIT_SUCCESS` (0). A
timeout therefore *wins* over an ordinary non-zero exit in the aggregate.

### Child environment

The CLI deliberately passes its own environment on to every job
(`run_jobs(..., base_env=os.environ)`), so a job sees what cron (or the
operator's shell) gave the runner, plus the job's `env`, as
[PS-R-002](../process-safety/spec.md#starting-programs) allows for a tool that
inherits. The runner removes nothing; the crontab is where the parish IT
administrator sets the variables jobs depend on:

- `PATH`, which finds a job's command when `command[0]` is not an absolute path
  (cron's default `PATH` is minimal; absolute paths are recommended);
- `PARISHKIT_ROOT`, which roots the jobs' default config, credential, cache, log
  and report paths;
- `HOME`, `TZ` and the locale (`LANG`, `LC_*`), which the jobs' libraries read;
- proxy and certificate variables (`HTTPS_PROXY`, `SSL_CERT_FILE`,
  `REQUESTS_CA_BUNDLE`) and `PYTHON*`, which change how a Python job connects
  or starts, so they should be unset in the crontab unless intended.

Secrets do not belong in the crontab's environment: every job would see them. A
value one job needs goes in that job's `env` (redacted in logs when its name
looks sensitive) or, better, in a credential file the job reads. Library callers
pass `base_env` explicitly to `run_job` and `run_jobs`; Sync's
[job runner](../sync/jobs/spec.md#child-processes) builds its own.

### A caller that supervises its job

Sync's [job runner](../sync/jobs/spec.md#supervision) watches and cancels its
jobs ([#2723](https://github.com/epiphany40223/parishkit/issues/2723)).
`run_job` takes these keyword arguments for it. Left out, each keeps the
behavior above, and `run_jobs` and the CLI pass none of them.

| Argument | Effect |
|---|---|
| `on_start(pid)` | Called once the job runs. |
| `watch()` | Called at once, then about every `WATCH_SECONDS` (0.25 s), also during a stop's grace. Returns `None`, or `Stop(reason, grace)`. |
| `stop_grace`, `reap_limit` | Replace `STOP_GRACE_SECONDS` and `REAP_LIMIT_SECONDS` in every stop, except that a `Stop` brings its own grace. 0 to 86,400 s. |
| `pass_fds` | Descriptors open in the job under the same numbers. |
| `output_limit` | Stops the job once it has written more bytes than this to standard output and error together. |
| `stop_leftovers` | Stops members of the group still running after the leader has ended, seen or not. |
| `on_stop(record)` | Given a `StopRecord(job, reason, limit, elapsed, pgid)` before the first signal of every stop, a timeout's too (then instead of `on_timeout`). |

- **One thread.** All are called on the thread running `run_job`, the only one
  that signals, so a cancel cannot race the reap
  ([PS-R-009](../process-safety/spec.md#signalling)). They must bound their own
  work, since they delay a stop. `JobConfig.timeout` stays the only total
  timeout.
- **Waiting without reaping.** With `watch`, `output_limit` or `stop_leftovers`
  the wait polls `_leader_exited` every 0.05 s, and reaps only when nothing more
  will be signalled. Such a job is refused (`started=False`) where Python has
  no `os.waitid`, and with `stop_leftovers` also where there is no `/proc`. A
  leader found ended is never stopped for a limit or asked about again: its own
  result stands.
- **A `Stop` during a grace** can only shorten what is left of it, counted from
  when it is returned. The first reason stands. A reason may not be empty or
  one of the runner's own (`timeout`, `output`, `leftovers`, `error`).
- **The result** of a stopped job has `stopped` set to `"timeout"`, `"output"`
  or the `Stop`'s reason. Its `returncode` is the leader's own, or
  `EXIT_JOB_FAILED` when that cannot be known, and `EXIT_TIMEOUT` for a timeout.
  It is never `ok`, and its `end_signal` is `None`.
- **Leftovers** do not change `stopped` or `returncode`, since the job ended by
  itself: `problems` names them. If they survive `SIGKILL`, `finished` is false
  and the leader's status is read without reaping it. A member that forks and
  exits while `/proc` is read can hide its child, so a group that looks empty
  gets its `SIGTERM` and `SIGKILL` too, with no grace, before the leader is
  reaped. That is not recorded as a stop, since it normally reaches nothing;
  `problems` names such a member when the runner sees it after all.
- **Output through pipes.** With `output_limit`, output goes to pipes instead of
  temporary files. Each pass of the wait, a grace included, reads at most 1 MiB
  from each without waiting, so a job blocked on a full pipe can still end, and
  one that writes in a tight loop cannot hold up its stop. The result keeps as
  much of each stream as without the limit (`MAX_CAPTURED_OUTPUT_BYTES`),
  marked in the same way when its start is missing. Once the
  group is empty or not finished, what is there is read once more without
  waiting and the pipes are closed, whoever still holds the other ends.
- **Too much output** sets `output_exceeded`. A job that wrote more than the
  limit but ended by itself before it could be stopped has `stopped` `None` and
  its own `returncode`, and is not `ok` either.
- **Records** ([PS-R-014](../process-safety/spec.md#limits-stopping-and-reaping)).
  A `StopRecord`'s `reason` is `stopped`'s, `"leftovers"`, or `"error"` when an
  exception ends the supervision. Its `limit` is in seconds for a timeout, in
  bytes for `"output"`, and otherwise `None`: the caller knows its own. An
  `on_stop` that raises changes nothing, and the stop is reported on standard
  error. Without `on_stop`, a timeout is recorded as above, an exception is not,
  and any other stop is a WARNING line.
- **An error from `on_start` or `watch`** stops the group first, with
  `stop_grace` and without asking `watch` again, and then propagates. One from
  `watch`, or from reading output, during a grace is raised once that stop is
  complete, its `SIGKILL` included.
- **Whether the job finished, when `run_job` raises.** There is no result then,
  so the exception carries `job_finished`, with the meaning of
  `JobResult.finished`: false when the group may still be running. An exception
  without it came before the job started, or broke off the stop itself; once
  `on_start` has been called, take its absence for false
  (`getattr(exc, "job_finished", False)`).

### Process teardown (`_terminate_process`, `_signal_handlers`)

`_terminate_process(process) -> bool` stops a job's whole process group, as
[PS-R-013](../process-safety/spec.md#limits-stopping-and-reaping) and
[PS-R-015](../process-safety/spec.md#limits-stopping-and-reaping) require:

1. If the leader was already reaped (`returncode` set), return `True`; nothing
   is sent ([PS-R-009](../process-safety/spec.md#signalling)).
2. Send `SIGTERM` to the group.
3. Give the group up to `STOP_GRACE_SECONDS` (5 s) to end, watching the
   leader **without reaping it** (`_leader_exited`: `os.waitid(P_PID, pid,
   WEXITED | WNOHANG | WNOWAIT)`, which Python has on Linux and, from 3.13, on
   macOS; without it the whole grace is waited out). The unreaped leader keeps
   the group number reserved for this job. The grace ends early only when the
   leader has exited **and** `_group_has_members` finds no other live process
   in the group: it reads the process group of each entry in `/proc` (Linux)
   and signals nothing; without `/proc` it cannot tell, so the grace runs out.
   (`killpg(pgid, 0)` cannot tell either: the zombie leader still belongs to
   the group.) A zombie has ended, unless other threads of it still run. So a
   member still cleaning up after `SIGTERM` (`rsync` or
   `pg_dump`, say) gets the whole grace even when the leader exited at once. If
   the leader turns out to have been reaped elsewhere (`ChildProcessError`),
   nothing more is sent (its group number may be reused); that is reported and
   it returns `False`, because a member may still be running.
4. Send `SIGKILL` to the group, even when the leader has already exited: a
   member that ignored `SIGTERM` still gets it, and a `SIGKILL` to an emptied
   group reaches nothing.
5. Wait up to `REAP_LIMIT_SECONDS` (5 s) for the whole group to be empty, and
   only then reap the leader and return `True`. If anything in the group is
   still running (stuck in the kernel, for example), even when the leader is
   dead, log an error that the group survived `SIGKILL` and the job did not
   finish, leave the leader unreaped so its PID and group cannot be reused, and
   return `False`; `run_job` then sets `JobResult.finished=False` and the
   failure summary says the job did not finish. Without `/proc` (macOS) only
   the leader can be checked.

**A group that did not finish** is the exception
[PS-R-015](../process-safety/spec.md#limits-stopping-and-reaping) allows, named
here for `pk-cron-runner` and every caller of `run_job`. The leader's `Popen` is
kept in `_UNFINISHED` for the life of the process, because Python reaps a
dropped one when it starts the next. Nothing signals the group again: a later
`_terminate_process` returns `False` at once.

The runner only reports such a group; it holds nothing back. With
`stop_on_first_failure: false` the next job of the run still starts beside it,
and so does the next run, since the lock is released when the runner exits.

**What `/proc` cannot show.** Only a process that is gone counts as ended. A
member that cannot be read, or a `/proc` that cannot be listed (no file
descriptor left, for example), counts as still running: the grace runs out,
`SIGKILL` is sent all the same, and the job is reported as not finished. But
where `/proc` is mounted with `hidepid=2` (`invisible`) and the runner is not
root, it does not list other users' processes at all. A member that runs as
another user (through `sudo`, say) is then not seen, and the job can count as
finished while it runs.

Each report from the stop is logged and, through `_terminate_process(process,
problems)`, appended to the list `run_job` returns as `JobResult.problems`.

Every group signal goes through `_signal_group`, which sends it only when
[PS-R-008](../process-safety/spec.md#signalling) allows (`_may_signal_group`):
the group is the job's own (`start_new_session`, so its number is the PID the
spawn returned), the leader is unreaped, and the number is an `int` above 1
that is neither the runner's PID nor its own group. A refused group is logged
as an error saying a process may have been left running. A `killpg` that fails
(`ProcessLookupError` or another `OSError`) is never followed by a signal to the
leader's bare PID; the bounded reap decides the outcome.

`_signal_handlers` is a context manager that installs handlers for
`STOP_SIGNALS` (`SIGHUP`, `SIGINT`, `SIGTERM`) for the runner's lifetime
([PS-R-016](../process-safety/spec.md#limits-stopping-and-reaping)), including a
signal that was ignored when the runner started. On the first such signal it
stops every tracked job's group with `_terminate_process`, releases every held
lock (`_ACTIVE_LOCKS`), trying each step even when an earlier one raises, then
raises `SystemExit(128 + signum)` (129, 130 or 143). A later signal during that
cleanup reaches the same handler, which returns at once, so it cannot cut the
cleanup short; no signal is ever set to "ignore". For the same span it sets
`SIGCHLD` to its default whatever the runner inherited, so the kernel never
reaps a job on its own and a recorded group number cannot be reused
([PS-R-003](../process-safety/spec.md#starting-programs)). Nothing is installed
at import; previous handlers (and `SIGCHLD`) are restored on exit.

A library caller that uses `run_job` without `_signal_handlers` (Sync's job
runner, for example) must keep `SIGCHLD` at its default itself
(`child_start.default_sigchld()`, on the main thread), and nothing else
in its process may reap the runner's children: no `waitpid(-1)`, no `os.wait()`,
no `SIGCHLD` handler that reaps. `run_job` refuses to start a job unless
`SIGCHLD` is at its default, but it cannot detect a foreign reaper. A child
reaped elsewhere is reported by `Popen` as exit 0 whatever its real status; if
it is found reaped during a stop, `_leader_exited` raises `ChildProcessError`
and no `SIGKILL` follows (its group number may already be reused), so a member
that ignores `SIGTERM` is left running and the job is reported not finished.

### Lock acquisition & stale-lock recovery (`LockFile`)

A single-instance lock guarantees only one runner runs at a time. Each `LockFile`
gets a unique ownership token (`uuid4().hex`).

- **Acquire** (`acquire`): `os.open(path, O_CREAT|O_EXCL|O_WRONLY, 0o600)` creates
  the lock atomically. The whole attempt runs inside `_stale_recovery_guard`, an
  advisory `fcntl.flock(LOCK_EX)` on a sibling `<lockname>.recovery` file, so two
  runners cannot both decide the same stale lock is removable and race. On
  `FileExistsError`, `_handle_existing_lock` decides; then it retries the
  `os.open` once. A second `FileExistsError` → `LockUnavailable("runner lock
  changed while recovering stale lock")`. Any other `OSError` (e.g. unwritable
  parent) → `LockUnavailable("runner lock failed: ...")`.
- **Metadata** (`_metadata`, written by `_write_metadata` with `json.dump`,
  `flush`, `fsync`): `host` (`socket.gethostname`), `pid`, `command` (redacted
  argv), `start_time` (UTC ISO-8601), `timeout`, `token`. A write failure unlinks
  the partial file and re-raises. On success the lock is appended to
  `_ACTIVE_LOCKS`.
- **Existing-lock decision** (`_handle_existing_lock`): read metadata; empty/
  unreadable → `LockUnavailable("runner lock metadata is unavailable")`. If not
  stale (`is_lock_stale`) → `LockUnavailable("runner lock is active")`. If stale,
  the configured `stale_action`:
  - `remove-and-continue`: re-read metadata; if it changed since the staleness
    check → `LockUnavailable("runner lock changed while checking stale lock")`
    (covers both a different token and an unreadable re-read); else unlink and
    let acquisition retry.
  - `fail-closed`: `LockUnavailable("runner lock is stale; failing closed")`.
  - `exit-and-alert` (default / any other): `LockUnavailable("runner lock is
    stale")`.
- **Staleness** (`is_lock_stale`): `stale_after is None` → never stale; a missing
  or unparseable `start_time` → treated as **stale**; naive timestamps assumed
  UTC; stale iff `now(UTC) - start > stale_after`.
- **Release** (`release`, idempotent): re-reads the on-disk metadata and only
  unlinks if the stored `token` still equals ours — so a runner never deletes a
  lock that another (e.g. post-recovery) runner has taken over. `FileNotFoundError`
  on unlink is ignored; other `OSError` is logged as a warning and the lock is
  still marked released. The lock is removed from `_ACTIVE_LOCKS`.

### Summary & Slack notification (`_log_summary`)

After the run, with a `context` prefix (`"<context>: "` when set):

- **Success** (`EXIT_SUCCESS`): message `"<ctx>runner completed successfully (<n>
  job(s))"`. Logged at **CRITICAL** if `notify_success` (so it reaches Slack at
  the default Slack threshold), otherwise at **INFO** (stays quiet).
- **Failure** (any non-zero): logged at **CRITICAL** with `_failure_summary`.
  That summary is `"runner failed (<n> job(s), exit <code>)"` followed by one
  `"- <name>: <status>"` line per failed job, where `<status>` is `timeout` (if
  timed out) or `exit <rc>`. When `include_output_in_slack` is set, each failed
  job's `_bounded_output` (stderr then stdout, redacted, trimmed to 1,500 chars
  with a truncation marker) is appended.

Slack delivery itself is the shared `SlackLogHandler` posting CRITICAL-level
records; see [Logging and notifications](../intro/spec.md#logging-and-notifications).
Whether Slack actually fires depends on `slack.level`/`--slack-log-level`
(default `CRITICAL`) and a configured token+channel.

### Output redaction

Likely secrets are scrubbed in three places:

- **Command/env** (`_redacted_command`, `_redacted_env`, `_looks_sensitive`):
  used for lock metadata, the start-of-job log line, and the debug config dump.
  A token following a sensitive flag (`--token secret` → `--token [redacted]`),
  a sensitive `key=value` (`--client-secret=x` → `--client-secret=[redacted]`),
  and env values whose key looks sensitive are redacted. Sensitivity = the
  upper-cased, `-`→`_` name contains any of `SENSITIVE_WORDS` (`TOKEN`, `SECRET`,
  `PASSWORD`, `PASS`, `KEY`, `CREDENTIAL`, `AUTH`).
- **Slack failure output** (`_redacted_output`): `SECRET_ASSIGNMENT_RE` turns
  `KEY=value`/`token: value` into `KEY=[redacted]`; `EMAIL_RE` → `[redacted-email]`;
  `LONG_TOKEN_RE` (any run of 32+ token-like chars) → `[redacted-token]`.

## 6. Outputs & side effects

- **Lock file** at `lock.path` (default `<root>/run/runner.lock`), JSON metadata,
  mode `0600`, created on acquire and removed on clean release.
- **Recovery guard file** `<lockname>.recovery` (sibling of the lock), used for
  the `flock` serialization of stale recovery. It is created/opened during every
  acquire and is **not** deleted afterward; it lingers as a zero-or-small file.
- **JSONL log file** (shared logging): the runner's own records — startup summary,
  per-job start lines (redacted), failure lines, final summary. Child stdout/
  stderr is not written by per-job logging, but it is included in the final
  CRITICAL failure summary when `include_output` is enabled.
- **Slack notifications**: failure summary at CRITICAL; success summary at
  CRITICAL only if `notify_success`.
- **Child processes**: each job runs in its own session/process group, with the
  runner's environment plus `job.env` and stdin from `/dev/null`, in `job.cwd`
  if set. It starts through `parishkit.child_start.start_child`, so it gets an
  empty signal mask and every signal at its default whatever the runner
  inherited ([PS-R-003](../process-safety/spec.md#starting-programs)). In the
  rare case that the runner inherited a blocked signal, or an ignored one
  that `Popen` does not reset, `start_child` runs the command through a small
  wrapper, so a command that cannot be run is then a failed job (status 127)
  rather than a spawn failure. Their effects (Google Group changes, etc.) are
  the responsibility of the invoked tools.
- **No external-service writes** by the runner itself.

## 7. Failure modes & exit codes

`pk-cron-runner` defines its own exit codes and maps errors **inside `main`**
(it does not use the shared `run_user_facing` funnel described in
[Shared CLI layer](../intro/spec.md#shared-cli-layer)):

| Constant | Value | Meaning |
| --- | --- | --- |
| `EXIT_SUCCESS` | 0 | All selected jobs succeeded. |
| `EXIT_JOB_FAILED` | 1 | At least one job exited non-zero (and none timed out). |
| `EXIT_CONFIG_ERROR` | 2 | Config / usage error (also a spawn failure's per-job code). |
| `EXIT_LOCKED` | 3 | Lock held / active / stale-and-refused / recovery race lost. |
| `EXIT_TIMEOUT` | 4 | At least one job exceeded its timeout. |

Exception hierarchy (each carries an `exit_code`): `RunnerError`
(`EXIT_JOB_FAILED`) → `LockUnavailable` (`EXIT_LOCKED`), `RunnerConfigError`
(`EXIT_CONFIG_ERROR`). `main` catches `RunnerError` (logs CRITICAL, returns
`exc.exit_code`) and `ConfigError` (logs CRITICAL `"configuration error: ..."`,
returns `EXIT_CONFIG_ERROR`). Unexpected exceptions propagate as real tracebacks.

Specific tool failures: `--command` with `--config` (2); empty `--command` (2);
logging setup failure (2); no config and no command (2); unknown/duplicate/empty
job selection (2); active or stale-refused lock (3); recovery race lost (3);
job non-zero exit (1); job timeout (4); job spawn failure (contributes
`EXIT_JOB_FAILED` for that job → run code 1 unless another job timed out).

## 8. Edge cases & nuances

- **Overlapping runs:** a second runner finding a fresh lock exits 3 without
  touching it; the first run's `release` only unlinks if its token still matches.
- **Crashed run / stale lock:** with `stale_after` set and
  `remove-and-continue`, a lock older than the threshold is removed and the run
  proceeds; with `fail-closed` or the default `exit-and-alert`, it exits 3 so a
  human investigates. The example config pairs a conservative `stale_after` (16m)
  with `remove-and-continue` for unattended cron.
- **Concurrent stale recovery:** two runners racing over the same stale lock are
  serialized by the `.recovery` flock; exactly one acquires, the other exits 3
  cleanly (locked under test).
- **Unreadable/empty lock metadata:** never treated as stale-removable — an empty
  or corrupt lock yields `LockUnavailable("metadata is unavailable")` (3), so a
  garbled lock is not silently deleted. (Note: a *missing* `start_time` inside
  otherwise-valid JSON *is* treated as stale by `is_lock_stale`.)
- **Replaced lock during recovery:** if the metadata changes between the
  staleness check and removal (different token, or now unreadable), takeover
  aborts with `LockUnavailable("...changed...")` and the on-disk lock is left in
  place.
- **Hung job:** stopped via `SIGTERM` → (up to 5 s, leader unreaped) →
  `SIGKILL` to the process group → a reap bounded at 5 s, so grandchildren that
  ignore `SIGTERM` are not left running; the run's aggregate code becomes 4. A
  group that survives `SIGKILL` leaves its leader unreaped and is reported as
  not finished.
- **Signal during a run:** `SIGHUP`, `SIGINT` or `SIGTERM` stops the running
  job's group and releases locks, then exits `128+signum`; a second signal
  during that cleanup is ignored by the handler.
- **Disabled jobs:** skipped even when named explicitly; only `--include-disabled`
  runs them.
- **`--command` ignores the default config:** in command mode the default
  `runner.yaml` is never loaded; the ad-hoc command runs instead.
- **Timeout precedence in aggregate:** an earlier timeout's code 4 wins over a
  later ordinary failure when `stop_on_first_failure=False`.
- **`dry_run` is inert:** resolved but unused — a dry-run flag does not stop the
  runner from launching real child jobs (the children enforce their own dry-run).
- **Unknown top-level config keys are not rejected** (only per-section keys are);
  a typo'd section name is silently ignored by `parse_runner_config`.

## 9. Testing notes (`tests/test_runner.py`)

Locked-down behavior and the injection seams used:

- **Lock lifecycle:** metadata + `0600` mode on acquire, removal on context exit;
  active lock → `LockUnavailable`; filesystem error (lock parent is a file) →
  `LockUnavailable("runner lock failed")`.
- **Stale recovery:** `remove-and-continue` takes over a 2h-old lock and removes
  it on release; takeover aborts when the re-read token differs
  (`monkeypatch read_lock_metadata` to return stale-then-replacement), when the
  re-read is empty, or when the original metadata is empty/unparseable
  (`"metadata"`); two real `multiprocessing` (`spawn`) processes racing a stale
  lock yield exactly `["acquired", "locked"]` with clean exit codes.
- **Release safety:** releasing a stale lock that was already replaced leaves the
  replacement intact; an `OSError` during unlink (monkeypatched `Path.unlink`)
  logs a warning and still clears `_acquired`.
- **`is_lock_stale`:** `{}` (no start time) is stale.
- **`run_job`:** success captures stdout; output bounded when
  `MAX_CAPTURED_OUTPUT_BYTES` is monkeypatched to 12 (truncation marker +
  expected tail); missing `cwd` reports `EXIT_JOB_FAILED` with the OS error in
  stderr.
- **Process safety (`tests/test_runner_process_safety.py`):** every test runs
  against fake processes with a recording `os.killpg`, a fake clock and a fake
  leader probe; an autouse guard (also in `tests/test_runner.py`) fails any
  real `os.kill`/`os.killpg`, and fake PIDs are above every system's PID limit
  ([PS-R-017](../process-safety/spec.md#tests)). Covered: `SIGKILL` only after
  the grace; a member that ignores `SIGTERM` gets `SIGKILL` (after the grace)
  before the leader is reaped; a member that cleans up slowly after `SIGTERM`
  is not killed while the grace lasts, and a group that empties on `SIGTERM`
  gets its `SIGKILL` at once; with a real child that exits by itself (no kill
  path), `_leader_exited` sees the exit without reaping it, `wait()` still
  returns its status, and on Linux `_group_has_members` sees the group live
  and then empty; a group that survives `SIGKILL` is reported, left unreaped and
  never signalled by bare PID; a failed `killpg` has no bare-PID fallback; a
  reaped leader gets nothing; forbidden groups are refused; a timeout through
  `run_job`, `run_jobs` and `main` (CLI `--timeout` override) reports code 4;
  a stop report (refused signal, leader reaped elsewhere, group surviving
  `SIGKILL`) is in `JobResult.problems` and the failure summary, and a leader
  reaped elsewhere is not finished; any other exception out of the wait sends
  `SIGTERM`, then `SIGKILL` after the grace, reaps, then propagates; a job is
  refused, unspawned, when `SIGCHLD` is ignored or has a handler (only
  `signal.getsignal` is patched);
  the timeout record comes before any signal and carries the job, limit and
  elapsed time; a failing recorder leaves the outcome unchanged and the timeout
  on standard error. Signals: HUP, INT and TERM are handled even when ignored at
  start, `SIGCHLD` is at its default during the run and everything is restored
  afterwards; each stop signal stops the job's group, releases the lock and exits
  129, 130 or 143 (the handler is called directly, so no real signal is sent); a
  second signal and a failing step do not cut the cleanup short. The child gets
  exactly `base_env` plus `job.env` (a hostile variable in the test's own
  environment does not reach it) and stdin from `/dev/null`; the CLI passes
  `os.environ`. `tests/test_runner.py` also checks a real child reading stdin
  sees end of file. A dead leader with a member that stays is not finished, not
  reaped, and not signalled again. Each argument of
  [a caller that supervises its job](#a-caller-that-supervises-its-job) is
  covered the same way, as are the unchanged defaults.
- **Real processes (`tests/test_runner_processes.py`, container only,
  [PS-R-018](../process-safety/spec.md#tests)):** a member that ignores
  `SIGTERM`; one left behind by a clean exit; a full pipe during a stop; output
  in a tight loop, with flat memory; a pipe held open outside the group;
  members that hide from `/proc` by forking; a
  process whose first thread has ended; and an unfinished leader that stays
  unreaped after a garbage collection and another `Popen`.
- **Redaction:** `redacted_runner_config` hides env + CLI secret args; lock
  metadata redacts secret command args; the start-of-job log line shows
  `--token '[redacted]'` and never the secret.
- **`run_jobs`:** child stdout/stderr stay in results and are not logged by the
  per-job loop; `_log_summary` can still log bounded redacted output when
  `include_output` is enabled. `stop_on_first_failure=False` runs all jobs and
  surfaces the failure code; an earlier timeout's code 4 beats a later exit-7 in
  the aggregate.
- **`select_jobs`:** disabled skipped unless `include_disabled`; unknown name →
  `RunnerConfigError`.
- **`parse_runner_config`:** resolves relative paths against `base_dir`, parses
  durations to seconds, carries `stop_on_first_failure`; rejects string booleans
  for `enabled`, non-scalar `stale_action`/`runner.context`/`slack.context`,
  shell-string commands, unknown job keys (`"job has unsupported key"`), and
  duplicate job names. `parse_duration(True)` rejected.
- **`main` end-to-end:** single `--command` run succeeds; command mode ignores the
  monkeypatched `DEFAULT_RUNNER_CONFIG`; `--command` + `--config` → 2; empty
  `--command` → 2 (default job not run); logging-setup failure (Slack channel,
  no token) → 2; CLI lock/stale/timeout overrides applied (override lock used,
  configured lock untouched, short timeout fires → 4); named YAML job runs only
  that job; default config drives logging (log file created); no config and no
  command → 2.
- **Summaries:** `_log_summary` with a `FakeLogger` logs success at `critical`
  when `notify_success` (else `info`) and failure at `critical`; `_failure_summary`
  embeds and redacts failed-job output when `include_output_in_slack`.

Primary seams: `parse_runner_config(dict, base_dir=)`, `run_job(JobConfig)`,
`run_jobs(config, logger=)`, `main(argv)`, monkeypatched `DEFAULT_RUNNER_CONFIG`
(honored via `_default_runner_config_path`), monkeypatched `read_lock_metadata`
and `MAX_CAPTURED_OUTPUT_BYTES`, and `_log_summary` with a fake logger.

## 10. Re-creation task outline

1. Define exit-code constants (`EXIT_SUCCESS=0`, `EXIT_JOB_FAILED=1`,
   `EXIT_CONFIG_ERROR=2`, `EXIT_LOCKED=3`, `EXIT_TIMEOUT=4`) and the exception
   hierarchy (`RunnerError`/`LockUnavailable`/`RunnerConfigError` with
   `exit_code`).
2. Define the frozen dataclasses: `LockConfig`, `JobConfig`, `RunnerConfig`,
   `JobResult` (with `.ok`).
3. Implement `parse_duration`, `_path`, `_string_list`, `_bool_value`,
   `_optional_string`, `_choice` scalar readers (strict typing, `ConfigError`).
4. Implement `parse_runner_config` / `_parse_job` / `_validate_unique_job_names`
   with `reject_unknown_keys` per section, cross-section `notify_success` and
   `context` precedence, and `base_dir`-relative path resolution; plus
   `load_runner_config`.
5. Implement the redaction helpers (`_looks_sensitive`, `_redacted_command`,
   `_redacted_env`, `redacted_runner_config`, `_redacted_output`) and the regex
   constants / `SENSITIVE_WORDS`.
6. Implement `LockFile` (token, `O_CREAT|O_EXCL` acquire, `_stale_recovery_guard`
   flock, `_write_metadata` with fsync, token-checked `release`,
   `_handle_existing_lock`), plus `read_lock_metadata` and `is_lock_stale`.
7. Implement `run_job` (temp-file capture, `start_new_session`, timeout →
   `_terminate_process`, spawn-failure handling), `_read_captured_output` with
   `MAX_CAPTURED_OUTPUT_BYTES`, and `_ACTIVE_PROCESSES`/`_ACTIVE_LOCKS` tracking.
8. Implement `select_jobs`, `run_jobs`, `_results_exit_code`.
9. Implement `_terminate_process` (group SIGTERM → grace without reaping →
   group SIGKILL → bounded wait for an empty group → reap, `_signal_group`
   checks, no bare-PID fallback) and
   `_signal_handlers` (SIGHUP/SIGINT/SIGTERM cleanup → `SystemExit(128+signum)`,
   later signals caught, `SIGCHLD` default).
10. Implement `build_parser` (shared + tool-specific flags, `--version`),
    `_single_command_config`, `_effective_config_path`,
    `_default_runner_config_path`, `_load_or_build_config`,
    `_apply_cli_overrides`, `_log_summary`, `_failure_summary`, `_bounded_output`.
11. Implement `main(argv)` wiring all of the above with internal error mapping;
    wire `run_main` in `cli.py` and the `pyproject` entry point; add the wrapper
    script and `example-config.yaml`.
12. Port the tests in `tests/test_runner.py`.

## 11. Cross-references

- System spec: [`../intro/spec.md`](../intro/spec.md) — especially
  [Shared CLI layer](../intro/spec.md#shared-cli-layer),
  [Configuration system](../intro/spec.md#configuration-system),
  [Logging and notifications](../intro/spec.md#logging-and-notifications),
  [Runtime model and installation](../intro/spec.md#runtime-model-and-installation),
  [Dry-run and write safety](../intro/spec.md#dry-run-and-write-safety),
  [Tool catalog](../intro/spec.md#tool-catalog).
- Operator docs: `scripts/pk-cron-runner/README.md`; config template
  `scripts/pk-cron-runner/example-config.yaml`.
- Tools this runner schedules:
  [`pk-sync-ps-to-ggroup`](../pk-sync-ps-to-ggroup/spec.md),
  [`pk-sync-ps-to-cc`](../pk-sync-ps-to-cc/spec.md),
  [`pk-create-ps-ministry-rosters`](../pk-create-ps-ministry-rosters/spec.md),
  [`pk-validate-gcalendar-reservations`](../pk-validate-gcalendar-reservations/spec.md),
  [`pk-query-ps-memfam`](../pk-query-ps-memfam/spec.md),
  [`pk-print-ps-ministries`](../pk-print-ps-ministries/spec.md).
