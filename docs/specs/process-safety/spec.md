# ParishKit process safety

The rules every ParishKit product follows when it starts a program, waits
for it, stops it or signals it, and when its tests reach any of that
([#2638](https://github.com/epiphany40223/parishkit/issues/2638)). They
are product-neutral: each product's specs say how it meets them and link
here rather than restating them.

**Status: approved.** The Administrator approved this first rule set,
including every exception and risk it names as allowed, on 2026-12-05
(recorded on #2638).

## Scope and precedence

- **Governs** every ParishKit product and everything around it that runs
  programs: services, host tools, operator scripts, CI helpers and tests,
  in any language.
- **Products may be stricter, never looser.** A product spec may add to a
  rule, as [Sync's host tools](../sync/host-tooling/spec.md#processes-and-signals)
  do with process handles and constructed environments. A product that
  departs from a rule records an exception, as
  [changing this spec](#changing-this-spec) says; known ones are listed
  under [how the products meet these rules](#how-the-products-meet-these-rules)
  until then.
- **Rule IDs.** Each rule has a stable ID such as `PS-R-001`. IDs are never
  reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Code comments, tests and reviews cite rules by ID.
- **Each rule** gives what is required, why, and what a test checks.
- **Words.** To *signal* is any `kill`, `killpg` or equivalent call. A
  *kill path* is any code that can make one. *Isolated* means a PID
  namespace of its own, such as a container, so a wrong target can only be
  a process in the sandbox.

## Shell scripts

A POSIX shell cannot do everything the rules below ask of a Python tool.
These clauses say what a shell script does instead; a tool that needs a
rule exactly, where a clause here relaxes it, is written in Python.

- **A signal ignored at start.** A shell cannot trap or reset a signal
  that was ignored when it started (HUP, INT, TERM or CHLD, for example
  under `nohup` or as another script's background job). A shell tool
  detects this and refuses, saying to start it without that signal
  ignored. In bash, a trap it sets for the signal does not show in
  `trap -p`. Another POSIX shell, such as dash, has no `trap -p` (using it
  ends the script) and lists such a trap as set; there, on Linux, the tool
  reads the signal's bit in `SigIgn` of `/proc/$$/status`. Where neither
  works, the script runs under bash. This stands in for PS-R-003's reset
  of `SIGCHLD` and PS-R-016's handling of an ignored signal.
- **Its own group.** A script that starts a call it may have to stop
  should start it with job control on (`set -m`, which works in a
  non-interactive bash; dash refuses it without a terminal, saying "can't
  access tty; job control turned off", so a script that needs it runs
  under bash): a simple command, or a `( … )` or `{ …; }`
  group, then gets a process group of its own whose number is `$!`
  (PS-R-004), and default INT and QUIT (PS-R-003). A bare pipeline's `$!`
  is its last process, not its group, so a pipeline is started inside a
  `( … )` group. The script traps HUP, INT and TERM around the wait and
  stops the call itself, since a signal sent to the script alone does not
  reach the call's group.
- **Reaping.** A shell reaps its background jobs as they end, before any
  `wait`. For a shell, "unreaped" (PS-R-008, PS-R-009) means the call's
  `$!` is one whole line of the output of `jobs -rp` in the shell that
  started it, checked just before the signal. The comparison is exact,
  never a substring match, for example
  `case "$NL$(jobs -rp)$NL" in *"$NL$pid$NL"*)` with `NL` set to a
  newline. That output is only compared with the recorded `$!`, never used
  as a PID (PS-R-006). The shell that started the call does the
  signalling, not a separate watcher process; in a shell without
  `wait -n`, such as bash 3.2, its timeout is a loop that polls
  `jobs -rp` against `$SECONDS`. The window between that check and the
  signal is the *shell reaping window*, an allowed risk (approved
  2026-12-05, #2638).
- **Members that outlive the leader.** A shell cannot hold its call's
  leader unreaped (PS-R-013's last case). Once the leader is gone from
  `jobs -rp`, the group is dropped, and a member that ignored TERM is left
  running. This is allowed (approved 2026-12-05, #2638) only for calls
  that start no lasting children of their own; a
  tool whose calls do is written in Python.

## Starting programs

- **PS-R-001 No shell.** A program runs from an argument vector: the
  program and each argument are separate values, never one command line
  that a shell parses. Code never uses `shell=True`, `os.system`,
  `os.popen`, `eval` or `sh -c` on a built string. A value that could start
  with `-` goes after `--` or is refused. Where a remote shell cannot be
  avoided (`ssh` joins its arguments into one string for the remote shell),
  each argument is quoted for that shell (`printf %q`), so it arrives as one
  argument, unchanged. A shell script quotes every expansion and never
  re-parses a string, except a deliberate split of a checked list, which a
  comment says is deliberate.
  - *Why:* a value with a space, quote, `;` or `$(…)` re-parsed by a shell
    becomes another command, and a value read as an option changes what the
    program does.
  - *Test:* a structural test finds none of those calls; a value with
    spaces, quotes, `;`, `$(…)` and a leading `-` reaches a recording fake
    program as one argument, unchanged.
- **PS-R-002 A known environment.** A child's environment is chosen by the
  tool, not inherited by accident. Variables that change what a program
  does (`PATH`, `LD_*`, `PYTHON*`, proxy and certificate variables, the
  locale) are set or removed on purpose; output that is parsed is produced
  in a fixed locale; a secret reaches only the child that needs it. A
  script that relies on its caller's environment names, in its header, the
  variables it reads. A product may build every child's environment from
  nothing.
  - *Why:* an inherited variable can run a different program, change the
    output being parsed, route traffic through a proxy or hand a secret to
    a program that should not have it.
  - *Test:* with extra and hostile variables in the caller's environment, a
    recording fake program or a child that prints its environment sees
    exactly the expected values: those the tool builds, or, for a tool that
    inherits, the caller's environment less what the tool removes plus what
    it sets.
- **PS-R-003 A known signal mask.** Children start with an empty signal
  mask and every catchable signal at its default, except the C library's
  internal signals: glibc's `posix_spawn` leaves 32 and 33 (SIGCANCEL and
  SIGSETXID on Linux) ignored, and Python cannot name them
  (`signal.valid_signals()` omits them). A tool sets `SIGCHLD` to
  its default before it starts any child, whatever it inherited. A handler
  never sets a signal to "ignore". A shell script follows
  [shell scripts](#shell-scripts) (job control on, and a refusal when a
  signal was ignored at its start).
  - *Why:* a blocked or ignored signal is inherited across `exec`, so the
    child cannot then be stopped by it; an ignored `SIGCHLD` makes the
    kernel reap children by itself, so a recorded PID can be reused.
  - *Test:* the tool, started (isolated, [PS-R-017](#tests)) with signals
    blocked and ignored, `SIGCHLD` among them, starts a child that reports
    an empty mask and default dispositions (on Linux, `SigBlk` and
    `SigIgn` in `/proc/self/status`), allowing only glibc's 32 and 33
    in `SigIgn`; a shell tool refuses instead.
- **PS-R-004 A group of its own.** A child the tool may have to stop runs
  in a process group (or session) of its own, which it leads, so its whole
  tree can be stopped together. The tool records the group when it starts
  the child.
  - *Why:* stopping only the direct child leaves its children running,
    holding locks, files and pipes.
  - *Test:* a fake program that starts a child of its own is stopped at
    the limit with that child.
- **PS-R-005 Standard streams.** Standard input is `/dev/null` unless the
  call needs it. Output goes to a file, or to a pipe the tool reads to its
  end. A helper left running in the background (a watcher, a timer) never
  holds the tool's own output open, so a caller reading that output, such
  as a shell's `$(…)`, is not kept waiting. A reader that has gone (a
  closed standard output or error, a broken pipe) neither ends the tool nor
  stops its cleanup, and messages still reach its persistent log.
  - *Why:* a child that reads the terminal hangs an unattended run; a
    background helper holding a pipe makes its reader wait for the helper;
    a tool killed by a closed pipe mid-cleanup leaves work half done.
  - *Test:* the tool inside `$(…)` returns within 2 seconds of its call's
    end while a background helper is still asleep; with its standard output
    and error closed, its cleanup still runs and its log line is written.

## Signalling

- **PS-R-006 Only what the tool started.** A tool signals only a process or
  group it started itself. A PID passed to `kill` either comes directly
  from the spawn that created it (`$!` read straight into a variable in a
  shell; the spawn's return value or the child's handle in Python) or
  passes the PID check (PS-R-007) first. It never comes from command
  output, such as `$(jobs -p)`, `ps` or `pgrep`, nor from a file or the
  environment, without that check. A script's own `$$` does not count as
  checked: the check refuses it. A product may require a handle that
  cannot point at a reused PID (an unreaped `Popen`, a Linux pidfd).
  - *Why:* a value read from output is whatever a bug, a garbled file or a
    stray error message put there; `1` or `-1` passed to `kill` signals
    every process the user owns.
  - *Test:* a structural test lists every `kill` in the code before
    anything runs and fails on one not on the list; each variable passed to
    `kill` is set straight from the spawn or checked. With `kill` stubbed,
    a bad value at each place a PID is read is refused and never reaches
    `kill`.
- **PS-R-007 The PID check.** A value is a PID only if it is all decimal
  digits, with no sign and no leading zero, greater than 1, at most nine
  digits (so no conversion wraps it to `-1` or another number), taken whole
  (a NUL or newline cannot split it), and not the caller's own PID. A
  refused value is never signalled. The tool reports it in one line that
  names where the value came from, shows only its digits (other bytes
  masked, at most 32 bytes: a garbled file may hold a secret) and says a
  process may have been left running, on standard error and in its
  persistent log (a tool without a persistent log records that as an
  exception); then it goes on with its cleanup and its usual exit status.
  Where a tool must carry its own copy of the check (a self-contained
  script), the copies are identical. A product may also check that the
  PID is still the expected child (its parent, start time or a mark).
  - *Why:* every number the check lets through is a single, real process
    other than the caller; anything else must not reach `kill`.
  - *Test:* a table of refused values (`1`, `0`, `-1`, `$$`, `007`, `+5`,
    `12x`, `4294967295`, empty, digits joined by a NUL, ten digits) and of
    accepted ones above every system's PID limit, so none exists; the
    report line's form; a test that the copies are identical.
- **PS-R-008 Never everything.** Nothing ever signals PID 1, 0 or -1, or
  a process group of 1 or less (`kill -- -N` with N of 1 or less). A
  process group is signalled only when all of these hold, checked just
  before the call: it was recorded when the tool started the child in a
  group of its own ([PS-R-004](#starting-programs)); it is greater than 1;
  it is neither the caller's own group nor the caller's own PID; and the
  child is still unreaped (PS-R-009; for a shell, as
  [shell scripts](#shell-scripts) says). Otherwise the call is refused
  without signalling.
  - *Exception, recorded per product:* a product may signal a group that
    was recorded durably by another process (a scheduler after a restart,
    a canceller that is not the parent) only under an exception recorded
    in its own spec, with tests. The exception replaces only "recorded
    when the tool started the child" and "still unreaped"; everything else
    still holds:
    - the group is greater than 1 and is neither the caller's own group
      nor its PID;
    - the record names its PID namespace (a boot or container instance
      ID), and a record from another namespace is never signalled;
    - the fence (the leader's start time, or a mark given at spawn), and
      that the leader still leads that group, are re-proved just before
      the call;
    - a group that cannot be re-proved is reported, not signalled.
  - *Why:* `kill(-1)` signals every process the caller may signal,
    `killpg(1)` is the same call, and `kill(0)` or the caller's own group
    stops the tool and the shell that started it.
  - *Test:* with a recording `kill`, each forbidden target, and a group
    that fails any one condition, is refused before any call.
- **PS-R-009 Never after reaping.** A child or its group is signalled only
  while the child is unreaped. Once it may have been reaped (a wait
  returned, a library reaped it, `SIGCHLD` was ignored), its PID and group
  are dropped. A product whose group members can outlive the leader may
  also reap the leader only once nothing in its group runs. A caller that
  is not the parent cannot know this, and needs PS-R-008's exception.
  - *Why:* a reaped PID, and its group number, can be reused at once by an
    unrelated process.
  - *Test:* with a recording `kill`, once the child's wait has returned a
    stop or cleanup sends nothing to its PID or group.
- **PS-R-010 No pattern kills.** Nothing stops processes by name or
  pattern: no `pkill`, `killall`, `kill $(pgrep …)` or `… | xargs kill`.
  Containers are removed only by their exact name, by the ID their start
  returned, or through the orchestrator that owns them, named exactly (a
  Compose project by `-p NAME`, a systemd unit). Never by a filter, a label
  pattern, or a prune of containers, volumes or networks. A build-cache
  prune of a builder named exactly (or the runtime's default builder) and
  image removal by exact reference are allowed, as the product's spec says.
  - *Why:* a pattern matches other people's processes and programs; a short
    one can match every application on a workstation. A filter or prune
    removes containers and volumes that other work depends on.
  - *Test:* a structural scan of the scripts and code finds none of the
    forbidden commands; a cleanup run against a recording fake names each
    container or project exactly.
- **PS-R-011 A process the tool did not spawn.** When a tool must stop a
  process it did not start directly (a program inside a container, a
  grandchild), it finds it only by a mark it gave it at start (a random
  token in its environment, an exact container name), or as a descendant
  of a process the tool itself started, by walking parent links down from
  that process. It checks every PID it finds (PS-R-007) before signalling
  it. A fence by start time alone is not a mark; it needs PS-R-008's
  exception.
  - *Why:* the mark or the parent link is the only proof the process is
    the tool's; a name or command line is shared with unrelated processes.
  - *Test:* against a fake process table, only the marked process, or the
    tool's own descendants, are signalled; an unmarked process with the
    same command line is not, and a bad PID in the table is refused and
    reported.

## Limits, stopping and reaping

- **PS-R-012 Every call has a limit.** Every call that can block on
  something outside the tool (a network, another process or host, a lock,
  a container runtime, a person) has a time limit, and a limit read from a
  setting is checked to be a whole number within bounds, an upper bound
  included, before it is used. A wait for a person (a prompt) has one too,
  or its spec says why not.
  - *Why:* a hung call holds locks, blocks the next run, and nobody
    notices.
  - *Test:* a structural test scans for a named list of blocking commands
    and calls (for example `ssh`, `gh`, `git fetch`, `docker`, `psql`,
    `curl`, `subprocess.run`) and finds each under the product's limited
    runner; a fake program that never ends is stopped at its limit; a
    limit setting that is not a number, is 0, or is above its bound is
    refused.
- **PS-R-013 Stopping escalates.** A call past its limit is sent TERM, to
  its group (PS-R-004), then given a grace. If anything is still running
  (anything in its group, where the tool can tell without reaping the
  leader, PS-R-009; otherwise the leader), it gets KILL; then it is waited
  for and reaped (PS-R-015). A product whose children may start children
  of their own waits without reaping the leader (PS-R-009's last
  sentence), so a member that ignores TERM still gets KILL: with `os.waitid(…,
  WNOWAIT)` (Linux, and macOS from Python 3.13) or a pidfd; where neither
  exists, by not reaping until the grace has ended and KILL has been
  sent to the group. A shell cannot do this
  ([shell scripts](#shell-scripts)). A product may
  send another first signal (INT to a program that cleans up on it) when
  its spec says so. The grace ends before anything that would kill the
  tool itself (a container's stop grace), so the tool's own stop, and its
  record (PS-R-014), come first.
  - *Why:* TERM lets a program clean up; KILL makes sure it ends; a tool
    killed first by its supervisor leaves no record of what it stopped.
  - *Test:* a fake program that ignores TERM gets KILL after the grace and
    not before; one that ends on TERM, leaving nothing behind, has no
    running process killed (where the tool cannot tell, as on macOS, its
    KILL to the emptied group reaches nothing); a leader that ends on TERM
    with a member that ignores it still has KILL sent to its group.
- **PS-R-014 Every timeout is recorded.** Every time limit that stops or
  abandons work (a kill, an abandoned wait, an exit at a deadline, a
  statement or lock timeout) writes a record of what was stopped, the limit
  and the elapsed time. The record is persistent: it outlives a restart and
  a redeploy (a log file or a database log, never only a container's
  output). It is written before the tool exits, and before anything that
  would kill the tool itself ends its grace (PS-R-013); it may come just
  before or just after the kill it records. A failure to write it never
  replaces the original outcome, and the timeout is still reported on
  standard error.
  - *Why:* a deadline that stops work without a trace leaves only its
    effects (a lost lease, a failed task), and a container's output is gone
    with the next deploy.
  - *Test:* a fake call driven past its limit leaves one persistent record
    with what, the limit and the elapsed time, by the time the tool exits;
    with the log unwritable, the timeout is still on standard error and the
    exit status is unchanged.
- **PS-R-015 Wait for and reap every child.** Every child is waited for and
  reaped before the tool exits, the helpers of a timeout wrapper (a
  watcher, a timer) included: a call that ends in time stops its helpers,
  by their recorded PIDs. The one exception is the leader of a group that
  KILL and a grace cannot empty (a member stuck in the kernel). That group
  is reported (what, the limit, the elapsed time); its leader may be left
  unreaped so its number cannot be reused; the tool never falls back to
  signalling a bare PID; and it fails saying the run did not finish. A
  product that uses this exception names it in its own spec (Sync's host
  tools do, as R-PROC-19; citing this rule is tracked by
  [#2672](https://github.com/epiphany40223/parishkit/issues/2672)).
  - *Why:* an unreaped child holds its PID; a stray helper may fire its
    stop later, at a PID that now belongs to something else.
  - *Test:* after a call that ends in time and after one that times out,
    no child or helper of the tool remains (a fake process table, or an
    isolated run); a fake group that will not empty is reported, its
    leader left unreaped, and no bare-PID signal is sent.
- **PS-R-016 Interrupts act at once.** HUP, INT and TERM stop the current
  call at once, also mid-call: the tool stops its children (PS-R-013) and
  runs its cleanup to the end, trying every step. Then it either exits
  with 128 plus the signal's number, or resets the signal to its default
  and raises it at itself (`signal.raise_signal` in Python; never
  `kill $$` in a shell, which PS-R-007 refuses), so a caller sees it end
  by that signal; a shell caller shows 128 plus the number either way. A
  product's spec may fix one of these, or another status (Sync's host
  tools exit with 128 plus the signal, R-PROC-2). Later signals are
  caught (counted, or a no-op handler), never set to "ignore". A signal
  that was ignored or blocked when the tool started is still handled; a
  shell tool refuses to start instead ([shell scripts](#shell-scripts)).
  - *Why:* an interrupt that waits for a slow call gets repeated more
    forcefully, and the forced stop skips the cleanup.
  - *Test:* in an isolated run (PS-R-017), HUP, INT and TERM delivered
    mid-call each stop the call, every cleanup step runs, and the tool ends
    with status 129, 130 or 143 (or by that signal); a second signal during
    cleanup does not cut it short; a Python tool started with the signal
    ignored still handles it.

## Tests

- **PS-R-017 Kill paths are stubbed or isolated.** A test that can reach a
  kill path either stubs it or runs isolated.
  - *Stubbed:* `kill` is replaced by a stub that records its arguments. A
    test that drives a tool's code in-process, with its signalling layer
    replaced by a recording fake and a guard that fails on any real
    process start or signal, counts as stubbed. For a shell under test,
    the stub also means a `PATH` where any program that starts or signals
    another (such as `kill`, `pkill`, `killall`, `xargs`, `timeout`,
    `setsid`, `env` or `nohup`) is a stub that refuses.
  - *Isolated-only:* a test that runs a tool or script as a program (a
    child process) and leaves it a real `kill`.
  - Its harness refuses, before the call, any signal to a target it did
    not start. PIDs that must pass the check are above every system's PID
    limit, so none exists. Whether a test is stubbed is decided by reading
    the test, not its description. The test's own cleanup follows these
    rules too: a process that outlives its deadline is named in the
    failure, and stopped only by a PID the test started, or left alone.
  - *Why:* real code with a real `kill`, run on a developer's machine, can
    signal every process the developer owns.
  - *Test:* the guard has failing examples of its own (a test that sends a
    signal, one that starts a process, one that catches the error), which
    must fail; a structural test checks every `kill` is on the list before
    anything runs.
- **PS-R-018 Container-only code stays there.** No code from a test file
  that may run only isolated runs on a developer's machine: not by import,
  `exec`, extraction of a function from its text, or collection. When it
  is collected there as part of a directory, it is skipped with a reason,
  never an error: left out before it is imported, with one line in the
  run's header or summary saying so (not a pytest skip where a run refuses
  skips). Named explicitly, it is refused before it is imported. A guard
  at the top of the file refuses its import there as a second line of
  defence. Collect-only runs, a traceability check's included, honour the
  same gate. Which files may run on a developer's machine is an explicit
  list that fails closed, and the CI job that runs the others checks they
  were collected.
  - *Why:* a helper that looks pure may share code that reaches a real
    `kill`; and a skip that silently drops tests in CI hides them.
  - *Test:* collection of the directory on a developer's machine imports
    none of those files and says so; naming one is refused before import;
    a file missing from the list is not eligible; the CI job fails when
    they were not collected.
- **PS-R-019 Test containers reap and are bounded.** A container that runs
  tests which start processes has an init process that reaps orphans (for
  example `--init`), a limit on its number of processes, no network unless
  the tests need it, a non-root user with `HOME` set (or root inside a
  user namespace when the code under test refuses non-root, which the
  recipe records), and a unique name. It is removed by that exact name
  when done (PS-R-010).
  - *Why:* without an init, orphans pile up as zombies until nothing new
    can start; without a limit, a runaway test can exhaust the host.
  - *Test:* a structural test reads the recipe that starts the container
    (a script or CI job) and fails unless it states the init, the process
    limit, the user and `HOME`, the network and the exact name.

## How the products meet these rules

The code below predates these rules. Its known gaps are exceptions until
they are fixed, not compliance, and are tracked in
[#2671](https://github.com/epiphany40223/parishkit/issues/2671), which
audits the rest.

- **Stewardship:** the operator scripts' helpers in
  [`tools/stewardship-ops/lib.sh`](../../../tools/stewardship-ops/lib.sh)
  (`ops_limited`, `ops_timeout`, `is_pid` and the refused-value report;
  see the [operator script guide](../../guides/stewardship-operator-scripts.md#settings-and-safety))
  and their tests, `tests/stewardship/test_ops_pid_checks.py`
  ([#2562](https://github.com/epiphany40223/parishkit/issues/2562)); the
  services' timeout records in
  [observability and health](../stewardship/operations/spec.md#observability-and-health).
  Known gaps:
  - `ops_limited` starts its call without job control, so the call stays
    in the script's group with INT ignored (PS-R-003, PS-R-004). A separate
    watcher process stops it by PID with TERM only, with no grace or KILL,
    so a call that ignores TERM leaves the wait hanging (PS-R-013,
    [shell scripts](#shell-scripts)). Its INT and TERM trap exits without
    waiting for the call or the watcher (PS-R-015).
  - On a call that reaches its limit, `ops_limited` signals its watcher
    after the watcher has exited, and `ops_stop_sleep` signals the
    watcher's sleep after the watcher has waited for it, so both may
    already have been reaped (PS-R-009, [shell scripts](#shell-scripts)).
    The sleep's PID is read from a file, which is neither a mark nor a
    walk of the tool's own tree (PS-R-011).
  - `lib.sh` and the `#!/bin/sh` scripts do not detect a signal ignored
    at their start ([shell scripts](#shell-scripts)).
  - Interrupts: TERM during a limited call exits 130, not 143; HUP is not
    trapped; TERM outside a limited call leaves the foreground child
    running; the script-wide INT trap acts only once the current command
    returns (PS-R-016).
  - `ops_log` and `ops_timeout` write to standard error outside a
    subshell, so a closed standard error ends the script (PS-R-005).
  - `pk-admin`'s interrupt handler sets PIPE to "ignore" before it starts
    the stopper, which inherits it (PS-R-003). It keeps no persistent log,
    so its abandoned 10- and 5-second waits and its refused values are
    only on standard error (PS-R-007, PS-R-014).
  - `STEWARDSHIP_REMOTE_SECONDS` and `STEWARDSHIP_GH_SECONDS` have no
    upper bound (PS-R-012).
  - The isolated-only tests carry the `container_only` marker
    (`ContainerOnlyGate` in [`tests/conftest.py`](../../../tests/conftest.py),
    [#2743](https://github.com/epiphany40223/parishkit/issues/2743)), which
    skips them before anything starts unless the run is on Linux with
    `PARISHKIT_CONTAINER_TESTS=1`; a run that refuses skips leaves them out
    instead, and a GitHub Actions run that would is refused. That is not
    all of PS-R-018's gate: on a developer's machine their files are still
    imported and collected (the traceability test's collect-only run
    imports them), no fail-closed list names the files that may run there,
    and a file named on the command line is not refused before import
    (PS-R-018).
- **pk-cron-runner** ([spec](../pk-cron-runner/spec.md)). Known gaps: its
  default timeout waits indefinitely, and its final wait has no limit
  (PS-R-012); after a failed `killpg` it falls back to signalling the bare
  PID (PS-R-015); after TERM to the group, its timed wait reaps the
  leader, so a member that ignores TERM never gets KILL (PS-R-013). Sync's
  job runner takes its process-tree timeout handling from this code.
- **Sync:** the host tools' process and signal requirements (`R-PROC-…`)
  in the [host-tooling spec](../sync/host-tooling/spec.md#process-and-signal-safety),
  which are stricter (pidfds, `posix_spawn`, constructed environments), and
  the job runner's [job control](../sync/jobs/spec.md#job-control). Sync's
  citing of these IDs and its naming of R-PROC-19 as PS-R-015's exception
  are tracked by [#2672](https://github.com/epiphany40223/parishkit/issues/2672).
  That issue's outcome is that the job runner records no exception: jobs
  die with their supervisor, so a restart never signals a process it did
  not start, and only the process that started a job signals it
  (PS-R-006, PS-R-008, PS-R-009, PS-R-011).

## Changing this spec

- **Approval.** A rule is added, changed or retired only with the
  Administrator's approval, recorded on the rule with its date and issue.
  The Administrator approved the first rule set on 2026-12-05, recorded
  on #2638 and in the status at the top.
- **Tests move with rules.** A changed rule updates the tests that enforce
  it in the same pull request. A test that enforces a rule cites its ID in
  its docstring.
- **Product exceptions.** A product that departs from a rule records the
  exception in its own spec, with the reason, the decision and a link to
  the rule here. This spec does not list them, except the known gaps above
  until their audit records or fixes them.
- **New general process rules go here,** never in a product or feature
  spec.
