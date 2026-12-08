# Stewardship operator helper scripts

The scripts in [`tools/stewardship-ops/`](../../tools/stewardship-ops/) are
the operator's helpers for releases, upgrades and large sends (#459). They
were first written during the launch in a temporary directory on the
operator's laptop, which was wiped on launch morning; they live in git so
that cannot happen again and so other operators can review and use them.

Each script's header comment is its full description, including its
options, settings and exit statuses: run it with `-h`. This guide says when
to reach for each one and links to the procedures it supports.

## Settings and safety

The scripts read the host, deployment and repository from environment
variables and never name them: this repository is public. Keep your own
values in a file outside the checkout and source it before running a
script, for example:

```sh
# ~/.config/parishkit/stewardship-ops.env (not in git)
export STEWARDSHIP_HOST=HOST          # ssh destination
export STEWARDSHIP_UUID=UUID          # deployment UUID (the upgrade script)
export STEWARDSHIP_TIMEZONE=ZONE      # optional: times in the parish's zone
```

`predeploy-check.sh`, `send-monitor.sh` and `send-report.sh` run psql in
the deployment's database container over ssh, as the backup runbook's
queries do:
`ssh "$STEWARDSHIP_HOST" docker exec -i PROJECT-postgres-1 psql -U pk_stewardship_operator -d DATABASE`.
`pk_stewardship_operator` is the operator (superuser) login. The scripts
stay read-only only because each of their queries runs in a
`BEGIN READ ONLY` transaction, or, for the send report, in a transaction
that is rolled back and read-only after its temporary view. Every query
also runs under a `statement_timeout`. The shared settings, such as the
Compose project and database names, are listed in
[`lib.sh`](../../tools/stewardship-ops/lib.sh). Their ssh, like every
Stewardship operator tool's, requires a post-quantum key exchange and fails
rather than fall back
([operator ssh key exchange](../specs/stewardship/operations/spec.md#operator-ssh-key-exchange)).

The scripts follow the ParishKit
[process-safety rules](../specs/process-safety/spec.md); `lib.sh`'s
`ops_limited`, `ops_timeout` and `is_pid` are how they meet them. Every
wait, and every ssh, gh and networked git call, has a limit
([PS-R-012](../specs/process-safety/spec.md#limits-stopping-and-reaping)).
A timeout's record
([PS-R-014](../specs/process-safety/spec.md#limits-stopping-and-reaping))
is printed on standard error and appended to `STEWARDSHIP_OPS_LOG` (default
`~/.local/state/parishkit/stewardship-ops.log`), and the script exits with
status 3. A refusal or failure exits with 1, a usage error with 2. HUP,
Ctrl-C (INT) and TERM, sent to the script alone or to its process group,
stop the current call at once and exit with 129, 130 or 143.

Each call runs as a job of the script's own shell, in a process group of
its own, and that shell stops it: TERM to the group at its limit or on a
signal, then KILL after 5 seconds if it is still running (the
[process-safety rules](../specs/process-safety/spec.md#shell-scripts)).
A call that stops calls of its own, such as `release_evidence.py` or
`ci-watch.sh` run by `release.sh`, gets 15 seconds, so its own stop ends
first.
Such a call never gets the terminal, so it cannot prompt there: load the
ssh key into an agent and accept the host's key, and give git and gh their
credentials, before running a script. gh and git run with no pager and
are told not to prompt, so one that needs credentials fails at once; any
other call that tries to prompt waits until its limit and is recorded as a
timeout. A script refuses to run when
it starts with HUP, INT, TERM or CHLD ignored, since it could not then be
stopped cleanly: not under `nohup`, and not as the `&` background job of
another script unless that script turns job control on first (`set -m`).

Every process ID that does not come straight from `$!` is checked before
it is signalled
([PS-R-006, PS-R-007](../specs/process-safety/spec.md#signalling)), and a
refused value is reported as the rule says. The scripts' known departures
from the rules are listed in the
[process-safety spec](../specs/process-safety/spec.md#how-the-products-meet-these-rules).
The scripts
that use `lib.sh` print that line on standard error and append it to
`STEWARDSHIP_OPS_LOG`; the log is skipped when it exists and is not a
regular file. Where a script captures a call's standard error (`release.sh`
asking `gh` for its help), a refusal during that call reaches only the log;
showing it there too is tracked in #2564. `pk-restore` prints it on standard
error, which its run log keeps. `pk-admin` prints it on standard error and
appends it to its own log (`SESSION_DIR/pk-admin.log`, see the
[Admin automation guide](stewardship-admin-automation.md#before-the-first-session)).

## Releases

- [`tools/stewardship-ops/merge-train.sh`](../../tools/stewardship-ops/merge-train.sh)
  merges a release train's pull requests into main in train order, once the
  train's full CI run has passed, and prints `RELEASE-COMMIT` with the last
  pull request's merge commit when that run covers its tree under the
  [release evidence](stewardship-test-efficiency.md#release-evidence) rule.
  main need not stand still meanwhile: other merges may land on it, and only
  one that changes Stewardship or shared paths stops the train. The
  [release-train procedure](stewardship-test-efficiency.md#release-trains)
  says when to run it.
- The `Nightly evidence` workflow
  ([`.github/workflows/nightly-evidence.yml`](../../.github/workflows/nightly-evidence.yml))
  checks main's head at 06:23 UTC (01:23 EST, 02:23 EDT), before the
  nightly release cutoff, and dispatches one full run on main of the
  products no passing or pending full run covers (`CI (stewardship: all)`,
  `CI (sync: all)`, or `CI (jobs: all)` for both). A release of main's head
  then finds its evidence, or watches that run if it is still going. Never
  cancel that run. Check on demand with
  `gh workflow run nightly-evidence.yml`; the
  [nightly evidence](stewardship-test-efficiency.md#nightly-evidence) rules
  say when it refuses.
- [`tools/stewardship-ops/ci-watch.sh`](../../tools/stewardship-ops/ci-watch.sh)
  watches one GitHub Actions run and returns at the first failed job,
  rather than when the slowest shard finishes, or at a merge conflict on
  the pull request named with it. Jobs whose ids
  `STEWARDSHIP_WATCH_IGNORE_JOBS` lists (another product's own, which
  `release.sh` passes for the CI evidence run) neither end the watch nor fail
  a run that plainly failed only in them; a cancelled or timed-out run still
  fails (see
  [release evidence](stewardship-test-efficiency.md#release-evidence)).
- [`tools/stewardship-ops/release.sh`](../../tools/stewardship-ops/release.sh)
  publishes a release once its version bump has merged. It releases one
  commit, chosen once: the SHA given with `--commit` (such as
  `merge-train.sh`'s `RELEASE-COMMIT`), or else main's head as it reads it
  first. Every check runs against that commit and the tag names exactly it,
  so main may move on meanwhile. It checks that main's history holds the
  commit and that the commit's version is the one given, finds the full CI
  run that `release.yml` will accept as its
  [release evidence](stewardship-test-efficiency.md#release-evidence) (a
  `CI (jobs: all)` or `CI (stewardship: all)` run on the same tree, or one
  differing only in documentation or Sync's own paths, whose Stewardship
  and shared jobs passed: the run you name, an existing one such as the
  release train's run or the `Nightly evidence` run on main's head, or, when none passed or is running, one it
  dispatches on main with all jobs, but only while main is still the
  release commit; otherwise it refuses and prints the commands below), runs
  the checks `release.yml` will run on the
  tagged tree when that run's tree differs (documentation, and the
  re-check of Sync's changed paths, where only Sync's own failed tests
  print a `WARNING:` and let the release go ahead), pushes the annotated
  tag `stewardship-vVERSION` after you type its name (it refuses when that
  tag, or the old-form `vVERSION`, already exists; see
  [Versioning and releases](../specs/intro/spec.md#versioning-and-releases);
  run it from a worktree at the release commit, or for main's head from a
  checkout of current main: `release.yml` applies the tagged tree's own
  copy of the evidence rule, and a copy from before 1.24.0 would push an
  old-form tag that no longer starts `release.yml`),
  waits for the
  release run, verifies the image's
  [build provenance](stewardship-release-image.md#the-pushed-digest-is-smoke-tested-and-attested)
  with `gh attestation verify` (refusing, with nothing on stdout, if it
  fails), and prints the published image digest for the
  [scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade).
  Its arguments and output are unchanged by the verification, but it needs
  a `gh` whose `attestation verify` has `--signer-workflow`, `--source-ref`
  and `--deny-self-hosted-runners`; it checks that first and refuses an
  older `gh` before it tags anything. It also refuses a tree that carries a
  frozen schema file needing an earlier release to have shipped another one
  (the digest retirement, 0171, needs a previous release with the report
  email conversion, 0161; the table is in `release_evidence.py`), since such
  a release could never be deployed. Pushing a release tag needs a human's
  explicit authorization; running the script is that act.

A release of a chosen commit, such as a train's `RELEASE-COMMIT`, runs from
a worktree at that commit:

```sh
git fetch origin main
git worktree add --detach ../parishkit.release <RELEASE-COMMIT>
cd ../parishkit.release
tools/stewardship-ops/release.sh --commit <RELEASE-COMMIT> <VERSION>
```

Add a run id as a last argument (`... <VERSION> <RUN_ID>`) to name the
evidence run. When no passing or pending full run covers the commit and
main is no longer that commit, `release.sh` refuses, since a dispatch on
main would test another commit, and prints the commands for either way to
start a run that covers it:

- On a branch at the commit, which always works: push the commit to a
  branch, dispatch a full run there, and once it appears run `release.sh`
  again with its id. Keep the branch until the release run has passed.

  ```sh
  git push origin <RELEASE-COMMIT>:refs/heads/release-evidence/<VERSION>
  gh workflow run ci.yml --ref release-evidence/<VERSION> -f jobs=all
  tools/stewardship-ops/release.sh --commit <RELEASE-COMMIT> <VERSION> <RUN_ID>
  ```

- On main, when main has moved past the commit only in docs-safe paths or
  Sync's own, so that
  `tools/stewardship-ops/release_evidence.py covers --evidence <main's head> --commit <RELEASE-COMMIT>`
  exits 0: a full Stewardship run on main. The `Nightly evidence` run
  dispatches one by itself; to have it now, run
  `gh workflow run ci.yml --ref main -f jobs=all -f product=stewardship`
  (Stewardship only, so a run covering Sync on main stays Sync's evidence),
  then pass that run's id the same way. Its tree covers the commit, so
  `release.sh` accepts it.

Whenever the evidence run's tree differs from the release commit (a train
that ended `TREE-COVERED`, or the run on main above), `release.sh` runs the
documentation checks and the re-check on the commit before it tags. They
need `STEWARDSHIP_PYTHON` to be a development environment
(`requirements.txt` installed) and take longer (the re-check's limit is 75
minutes), so allow for them in the maintenance window.

## Upgrades

- [`tools/stewardship-ops/predeploy-check.sh`](../../tools/stewardship-ops/predeploy-check.sh)
  is the read-only look before
  [upgrade](stewardship-deployment-runbook.md#upgrade) step 1. It fails
  while a task run is running or a message is being submitted, which
  stopping the background services would interrupt, and lists the Families
  active in the last 15 minutes, for choosing the moment: `web` is briefly
  down during an upgrade.
- Bulk Family send: the
  [scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade)
  carries the deployment's bulk send batch over when it is not the default
  20, so no option is needed to keep it. The bulk send is the only path and
  has no switch since #2520, so a deployment that ran with it off moves to
  it on upgrade. `tools/stewardship-dev-deploy.sh` renders the default
  batch; to choose another, re-render as the
  [Family mail dispatch](stewardship-family-mail-dispatch.md#the-bulk-family-send-and-its-batch-size)
  guide says.

## Large sends

- [`tools/stewardship-ops/send-monitor.sh`](../../tools/stewardship-ops/send-monitor.sh)
  prints one line per minute while a send runs: the messages of one
  purpose and mode by state, how many were accepted in about the last
  minute, the first and last acceptance, and the deadlock and error lines
  the deployment's containers logged. Start it before or during the send;
  it stops once a poll that saw unfinished work is followed by one with
  none. The Administrator's view of the same send is **Family email
  progress**; see the launch runbooks'
  [measuring the launch send](stewardship-launch-runbooks.md#measuring-the-launch-send).
- [`tools/stewardship-ops/send-report.sh`](../../tools/stewardship-ops/send-report.sh)
  runs the [mail send report](stewardship-mail-send-report.md#running-it).
  It reads the SQL from that guide each time it runs, so the guide stays
  the only copy, and refuses if the guide's report section no longer holds
  one block from `BEGIN;` to `ROLLBACK;`.

## Admin automation

- [`tools/stewardship-ops/pk-admin`](../../tools/stewardship-ops/pk-admin)
  runs on the deployment host itself, not over ssh: the Admin automation
  command line's wrapper, which keeps each session secret in an owner-only
  file and runs `pk-stewardship admin` in the web container: the session
  commands (`login start`, `login wait`, `logout`, `whoami`) and the
  generic `pages`, `get`, `post` and `help`, which read any Admin page
  automation does not exclude or submit a form it offers. It sends every
  host file a command names (`--from`, uploads, `--secret`) itself and
  writes `--out` files owner-only. The per-page commands it still runs
  are deprecated and go with
  [#2780](https://github.com/epiphany40223/parishkit/issues/2780).
  Unlike the scripts above it is POSIX `sh` and needs nothing on the host
  beyond Docker, `openssl` and the standard tools. See the
  [Admin automation guide](stewardship-admin-automation.md).

## Database inspection

- [`tools/stewardship-ops/pk-inspect`](../../tools/stewardship-ops/pk-inspect)
  also runs on the deployment host: it opens `psql` in the PostgreSQL
  container as the SELECT-only inspection login, which can write no table and
  cannot read credential material. Use it for ad hoc inspection instead of
  the operator login. It is POSIX `sh` and needs only Docker. See the
  [deployment runbook](stewardship-deployment-runbook.md#database-inspection-login-2148)
  and the
  [operations spec](../specs/stewardship/operations/spec.md#database-inspection-login).
  The scripts above keep the operator login until the release with the
  inspection login is deployed.

## Deferred

The py-spy profiling aggregation helpers used for #447 are not kept here
yet; #459 lists them as optional.
