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
export STEWARDSHIP_PROJECT=PROJECT    # the Compose project
export STEWARDSHIP_TIMEZONE=ZONE      # optional: times in the parish's zone
export STEWARDSHIP_DOCKER='sudo -n docker'  # only where Docker needs sudo
```

The deployment runbook says
[how to find `PROJECT`](stewardship-deployment-runbook.md#commands-and-generated-paths):
without the setting the scripts take `stewardship`, which a site that the
installer made does not have.

`predeploy-check.sh`, `send-monitor.sh` and `send-report.sh` run psql in
the deployment's database container over ssh, as the backup runbook's
queries do:
`ssh "$STEWARDSHIP_HOST" docker exec -i PROJECT-postgres-1 psql -U LOGIN -d DATABASE`.
For `predeploy-check.sh` and `send-monitor.sh`, `LOGIN` is
`pk_stewardship_inspect`, the SELECT-only
[inspection login](#database-inspection), so PostgreSQL itself refuses a
write. Their queries fail with `role "pk_stewardship_inspect" does not exist`
on a deployment older than that login, and with `permission denied` after a
restore of a set from before it, until `database-grants` runs.
`predeploy-check.sh` then says `The checks did not run`; `send-monitor.sh`
prints `query failed` at every poll until its time limit, so stop it and mend
the cause.
`send-report.sh` uses `pk_stewardship_operator`, the operator (superuser)
login, because its report needs a temporary view, which the inspection login
may not create. It changes nothing only because it runs in a transaction
that is rolled back, and read-only after that view. A failed query or
connection makes `predeploy-check.sh` and `send-report.sh` exit 1; their
exit 3 is only the time limit. Every query also runs under a
`statement_timeout`. The shared settings, such as the Compose project and
database names, are listed in
[`lib.sh`](../../tools/stewardship-ops/lib.sh). Their ssh, like every
Stewardship operator tool's, requires a post-quantum key exchange and fails
rather than fall back
([operator ssh key exchange](../specs/stewardship/operations/spec.md#operator-ssh-key-exchange)).

`STEWARDSHIP_DOCKER` says how those three scripts call Docker on the server:
`docker`, the default, or `sudo -n docker`, for a server where the ssh login
may use Docker only through `sudo`. Any other value is refused before
anything connects. Without the setting such a server answers `permission
denied while trying to connect`, and the scripts then name the setting,
once per run; they never try `sudo` by themselves. `-n` makes `sudo` fail rather than
ask for a password, so the server must let the login run `docker` without
one. Check it with
`ssh "$STEWARDSHIP_HOST" 'sudo -n docker ps -q >/dev/null && echo ok'`,
which must print `ok`.

No other script reads that setting. `pk-admin`, `pk-inspect` and
`pk-restore` run on the server itself and call `docker` as whoever runs
them. Start all three as root, `pk-inspect` and `pk-admin` in a root shell
(`sudo -i`), since `sudo` drops their settings. Without a checkout,
[get `pk-restore`](stewardship-backup-runbook.md#getting-pk-restore) as the
backup runbook says. The same commands fetch `pk-inspect` and `pk-admin`, with
that name in place of `pk-restore`: each is one file that needs no other. Run
them in the root shell, so that the file lies in root's home, and leave out the
last command, which is `pk-restore`'s own.

The upgrade script has its own setting,
[`STEWARDSHIP_HOST_SUDO`](stewardship-deployment-runbook.md#scripted-upgrade),
since it runs its whole host half through `sudo`, and
`tools/stewardship-dev-deploy.sh` has none: its login must be able to use
Docker.

The scripts follow the ParishKit
[process-safety rules](../specs/process-safety/spec.md); `lib.sh`'s
`ops_limited`, `ops_timeout` and `is_pid` are how they meet them. Every
wait, and every ssh, gh and networked git call, has a limit
([PS-R-012](../specs/process-safety/spec.md#limits-stopping-and-reaping)).
A timeout's record
([PS-R-014](../specs/process-safety/spec.md#limits-stopping-and-reaping))
is printed on standard error and appended to `STEWARDSHIP_OPS_LOG` (default
`~/.local/state/parishkit/stewardship-ops.log`), and the script exits with
status 3. `release_evidence.py` can stop a hung call, such as a `git fetch`,
and still find its answer another way. When it ends, `release.sh` and
`merge-train.sh` record every call it stopped, and whether it went on, gave
up or was itself stopped by a signal. Going on does not end the script. A
refusal or failure exits with 1, a usage error with 2. HUP, Ctrl-C (INT) and
TERM, sent to the script alone or to its process group, stop the current
call at once and exit with 129, 130 or 143.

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

### Making a release

A Stewardship release is one action: **merge its release pull request**,
`chore(release): release stewardship X.Y.Z`, once a human has authorized that
release
([Versioning and releases](../specs/intro/spec.md#versioning-and-releases)).
Its changelog is the release notes, so read it first;
[What Release Please reads](../specs/intro/spec.md#what-release-please-reads)
says how to correct it. Merge it on GitHub, with a merge commit and all its
required checks green, or with `release.sh`. Everything else happens by
itself:

1. Release Please tags the merge commit and drafts the GitHub Release. From
   here `main` may move on.
2. `release.yml` checks the tag and the release order, and starts a full CI
   run on the tag unless a full run already covers the release (the `Nightly
   evidence` run or a train's, if `main` has gained nothing since but
   documentation or Sync's own paths).
3. When that run has passed, it builds the image, pushes it, smoke-tests what
   it pushed, attests its provenance, and publishes the GitHub Release, whose
   notes name the digest to deploy.
4. `stewardship-install.yml` then installs a site with the published
   installer and its one-command script, usually within an hour. **Nobody is
   told if it fails**, so look:
   `gh run list --workflow stewardship-install.yml --event workflow_run`. The
   release stands; fix forward under the next version number.

The first three take a few minutes when a run already covers the release, and
otherwise 45 to 75 minutes for the full run, or longer while other CI runs
hold the runners.

If one of those three fails, normally nothing is published and no installation is offered
anything. The release run's summary says whether that is so and what to do:
re-run what failed when the cause was not the code, and otherwise leave the
draft and the tag and fix forward under the next version number. A release that
was published stands: never delete it or its tag
([A release that fails after its tag](../specs/intro/spec.md#versioning-and-releases)).

The pull request is rebuilt within about an hour of `main` moving. To have
main's newest changes in its changelog sooner, run
`gh workflow run release-please.yml -f product=stewardship` and wait for its
checks. Without that, `release.yml` lists them in the release notes itself.

### From a terminal: `release.sh`

[`tools/stewardship-ops/release.sh`](../../tools/stewardship-ops/release.sh)
is optional. It makes the same merge, after checking what would otherwise be
found only once the version number was spent, then waits for the release and
prints the digest:

```sh
tools/stewardship-ops/release.sh X.Y.Z
```

It asks you to type the tag's name before it merges, and refuses a pull
request that:

- was not built on main's current head by a Release Please run that succeeded
  there (rebuild it, as above);
- has not passed every check main's branch rules require, or that GitHub says
  cannot be merged. It reads both itself, twice, because GitHub lets some
  logins merge past its own rules;
- carries another version, or one already tagged;
- carries a frozen schema file needing an earlier release to have shipped
  another one (the digest retirement, 0171, needs a previous release with the
  report email conversion, 0161; the table is in `release_evidence.py`), since
  such a release could never be deployed. The check names the previous release
  it took, skipping the never published ones this checkout's
  `tools/release_tags.py` lists, so run it from a current checkout;
- would break the rules of the release record's floor or manual
  prerequisites, which `release.yml` would refuse only once the tag exists
  (see [The floor and manual prerequisites](#the-floor-and-manual-prerequisites));
- is covered by a full CI run that failed.

It ends by verifying the image's
[build provenance](stewardship-release-image.md#the-pushed-digest-is-smoke-tested-and-attested)
with `gh attestation verify` (refusing, with nothing on stdout, if it fails),
and prints the published image digest for the
[scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade). (After
a merge on GitHub, whoever deploys runs that command, as the runbook says.) It
needs a `gh` whose `attestation verify` has
`--signer-workflow`, `--source-ref` and `--deny-self-hosted-runners`, and
checks that first. Once it has merged it cannot be run again for that release:
follow the release run with `ci-watch.sh`, and take the digest from the GitHub
Release.

### A major version, or one with manual prerequisites

Test it before the merge, because its failure would cost more than a number.
First give its major version a table in
`tools/stewardship-release-prerequisites.toml`, naming its manual
prerequisites or saying it has none
([The floor and manual prerequisites](#the-floor-and-manual-prerequisites)).
Rebuild the pull request, merge nothing else to main until it is released,
start a full run on main, and give its id to `release.sh`, which waits for it
and merges only once it has passed. `release.sh` refuses a major version
without `--test-first`:

```sh
gh workflow run ci.yml --ref main -f jobs=all -f product=stewardship
tools/stewardship-ops/release.sh --test-first X.Y.Z RUN_ID
```

### The floor and manual prerequisites

Each release record names the floor, `UPGRADE_FLOOR` in
`tools/release_tags.py`, as the oldest release a host may upgrade from, and
a release that starts a major version carries that major version's manual
prerequisites from `tools/stewardship-release-prerequisites.toml`
([HT-R-015 and P-16](../specs/host-tooling/spec.md#resolution)). Records can
never be corrected, so `release.sh` refuses to merge, and `release.yml`'s
`check-tag` refuses before anything is built (spending the number), a
release:

- whose floor is newer than the release before it (`check-tag` also
  refuses a floor that is a draft or no release; a withdrawn one counts);
- of a major version above the floor's whose table is missing: add it, with
  `manual_prerequisites = []` when there are none;
- that a host on the floor's release could install while passing over a
  major version with manual prerequisites: an earlier major version's, or,
  for a later release of a major version, its own.

So once a major version with manual prerequisites is published, raise the
floor to that release in a pull request of its own, saying why, before the
next release pull request merges: publish it, raise the floor, then release
the next version. Raise the floor too when the parity test from the floor
fails because the floor's tree no longer runs its migrations under the
current dependencies. A host below the floor then reaches no later release
by itself.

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
  the deployment's containers logged. `deadlock=? errors=?` means the logs
  could not all be read (standard error says why), so it is not a zero:
  look at the logs yourself. Start it before or during the send;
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
  writes `--out` files owner-only.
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
  It admits three connections at once, and `predeploy-check.sh` and
  `send-monitor.sh` each take one while they query.

## Deferred

The py-spy profiling aggregation helpers used for #447 are not kept here
yet; #459 lists them as optional.
