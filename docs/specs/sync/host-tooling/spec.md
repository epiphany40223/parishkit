# ParishKit Sync — Host tooling

How Sync's host-side programs are built: the installer, the host command
`parishkit-sync`, the installer's end-to-end test and, later, the updater.
What they do is in the [deployment spec](../deployment/spec.md)
([Installer](../deployment/spec.md#installer),
[Updater](../deployment/spec.md#updater)); this spec says how they are
written, delivered and tested, and holds the safety requirements (`R-…`)
every one of them meets, in one place. Tracking:
[#2225](https://github.com/epiphany40223/parishkit/issues/2225) (installer,
host command, end-to-end test) and
[#2226](https://github.com/epiphany40223/parishkit/issues/2226) (updater).
The process-safety and timeout rules here are written for Sync's host
tools. They meet ParishKit's
[process-safety rules](../../process-safety/spec.md) (`PS-R-…`) and are
stricter in places; each R-PROC requirement cites those it meets. Sync's job
runner follows the same shared rules in its own way (see
[jobs](../jobs/spec.md#supervision)). Every
timeout here is logged with what timed out, the limit and the elapsed time,
the rule each product's specs already apply to their own timeouts.

Sync and Stewardship share one installer and one updater
([#3216](https://github.com/epiphany40223/parishkit/issues/3216)); the
ParishKit [host-tooling spec](../../host-tooling/spec.md) (a draft under
review) says what they do for every product, and uses this spec's
sections and requirements, read with each product's names, for how they
are written until those move there with the package.

**What changes on the shared tools.** This spec describes what is built:
the host command, and the shared installer and updater with Sync's hooks. An
earlier installer of Sync's own was never finished, and was removed. What is
still to come is in the
[tasks](../deployment/tasks.md#the-rest-on-the-shared-host-tools), and the
deployment spec's
[On the shared tools](../deployment/spec.md#on-the-shared-tools) says what an
administrator sees. The task numbers 7.1 to 8.2 are the old plan's, and
the tasks say
[where each open one went](../deployment/tasks.md#where-each-open-task-went).
The safety [requirements](#requirements) stay. Those that the shared
tools meet in another way say so, marked *On the shared tools*.

## Why Python

The first installer, host command and end-to-end test were written in bash
(about 8,400 lines) and reviewed in fourteen rounds that did not converge.
Most findings were about process and signal safety (a PID taken from
command output, a group KILL after the leader was reaped, a signal in the
window between starting a child and recording it), power-cut durability
(a rename whose directory was never flushed) and the static checkers that
had to guard the bash against itself. One such defect, in a test run on a
developer's Mac, sent `kill -KILL -- -1`. Those requirements stay; the
bash does not. The tools are written in Python, using only its standard
library, so that:

- one small layer starts and signals processes, and its decisions are
  pure code tested without sending a signal;
- one layer writes durably, and the tests model a power cut exactly;
- most tests call the flows directly against a fake host, with no program
  run and no process signalled.

The bash branch (`pr/sync-install-script`, never merged) is the reference
for behaviour, not a template: the code is designed for Python, not ported
line by line.

## Departures from the repository's conventions

These are deliberate, for a root installer that must work before anything
else of ParishKit is on the host; a later change should not "fix" them:

- no console entry points: each tool is a zipapp (see [Delivery](#delivery));
- no `parishkit.cli`, `parishkit.config`, `parishkit.logging` or
  `parishkit.retry`: the packages import only the standard library;
- fixed host paths, and no `PARISHKIT_ROOT` or path option: the paths are
  the host's layout, kept in two tables (`layout` for the paths every
  product's tools share, `paths` for Sync's own), and no environment
  variable or option moves them (R-REF-7).

## Runtime

- **Interpreter:** the host's own `/usr/bin/python3`, Python 3.12 or newer.
  Ubuntu 24.04 ships 3.12.3 as its default `python3`. Only the standard
  library is used: nothing is installed with pip on the host.
- **Isolated mode:** every tool runs as `python3 -I -S` (its zipapp's
  first line is `#!/usr/bin/python3 -IS`): no `PYTHON*` variables, no user
  or system site-packages, no current directory on the import path.
- **Checks before anything else**, in this order, in the zipapp's
  `__main__.py`, which uses only syntax old Pythons parse (that of Python
  3.6, Ubuntu 18.04's, the oldest `python3` on a host that may look
  supported; a structural test checks it) and imports no module of the
  package until they pass: the platform is Linux
  (`sys.platform` and the kernel's `/proc/sys/kernel/ostype` both say so;
  an inherited environment can lie about neither), the Python version,
  the standard modules the tool needs (some distributions split `ssl` or
  `sqlite3` into separate packages), and root. Each refusal names what it
  found and how to fix it. Then every module the
  tool uses is imported at once: a zipapp is re-read by path, so a file
  replaced mid-run must not be read again.
- **Signals at start:** `SIGCHLD` is set to its default (an inherited
  "ignore" would make the kernel reap children on its own, R-PROC-18),
  and HUP, INT and TERM get the tool's handlers and are unblocked, also
  when they were ignored or blocked by the parent (R-PROC-14).
- **No shell:** no command line is ever built as a string; programs are
  run from argument lists.

## Delivery

- **Code:** two packages. The modules every product's host tools share,
  and the build tool, are in `src/parishkit/hosttools/`
  ([#3521](https://github.com/epiphany40223/parishkit/issues/3521)), which
  imports only the standard library and itself; Sync's own modules, and
  `tools`, which names Sync's zipapps and builds them with the shared
  build tool, are in `src/parishkit/sync/host/`, which imports only the
  standard library, itself and the shared package. Nothing outside them
  imports them but their tests. Tests under `tests/sync/` enforce every
  direction, including that the package files the zipapps carry
  (`parishkit/__init__.py`, `parishkit/sync/__init__.py` and each
  package's own) stay standard-library only. The shared modules' tests,
  the fake host and the guard are in `tests/hosttools/`, which both
  Sync's and Stewardship's test runs collect.
- **Zipapps:** the build tool composes one zipapp per tool from a named
  list of modules, with its entry point and the release stamped in (the
  installer refuses to install any release but its own). The packages stay
  nested (`parishkit/sync/host/…` and `parishkit/hosttools/…`), so no
  module of them can shadow a standard one. The build is reproducible:
  stored entries (no compression), sorted, with fixed timestamps
  (`SOURCE_DATE_EPOCH`) and fixed modes, so the same commit gives the same bytes on any machine and
  CI checks a release asset against a rebuild.
- **The installer** `parishkit-sync-install-X.Y.Z.pyz` is a release asset,
  listed with its sha256 in the release's `SHA256SUMS`. Both are built in
  the release workflow's read-only build job and carry a build-provenance
  attestation made in its publish job, as the image does. Sync's release
  workflow creates the release as a draft, uploads every asset to it (none
  with `--clobber`, `release.json` included), and only then publishes it;
  the attestation and the checksum are what an administrator checks.
  GitHub's immutable releases are a repository-wide setting that would
  change Stewardship's release flow too, so turning them on needed a
  joint decision: it was made on 2026-12-15, as the ParishKit
  [host-tooling spec](../../host-tooling/spec.md#the-one-command)'s
  P-23 records.
  The install guide's procedure: download both into a private directory
  (not `/tmp`), verify the attestation
  (`gh attestation verify … --signer-workflow
  epiphany40223/parishkit/.github/workflows/sync-release.yml --source-ref
  refs/tags/sync-vX.Y.Z`, on any machine with `gh`), then, on the VM,
  from the download directory, in one line: copy the installer into
  root's own directory under a fresh name, check that copy against
  `SHA256SUMS` with a check of exactly that file, which fails unless it
  matches, give it the release's name and run it:
  `sudo install -m 0600 -o root -g root /dev/stdin /root/parishkit-sync-install-X.Y.Z.pyz.new < parishkit-sync-install-X.Y.Z.pyz && awk 'NF == 2 && ($2 == "parishkit-sync-install-X.Y.Z.pyz" || $2 == "*parishkit-sync-install-X.Y.Z.pyz") {print $1 " *parishkit-sync-install-X.Y.Z.pyz.new"}' SHA256SUMS | sudo sh -c 'cd /root && sha256sum -c --strict' && sudo mv -f /root/parishkit-sync-install-X.Y.Z.pyz.new /root/parishkit-sync-install-X.Y.Z.pyz && sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz`
  Joined with `&&`, each step runs only if the one before succeeded, so
  the run never starts from a copy that failed its check.
  The copy is `install`'s, reading its standard input: the
  administrator's own shell opens the download (`< …`), and root never
  opens it by its name. Were root to open it (given the file's name to
  copy), an account that can change the download's directory could put
  a link to a file only root may read there, and root would copy that
  file into `/root`. A download the administrator's account cannot
  read stops the line before anything runs. The copy is a new file,
  `root:root 0600`: only root needs to read it.
  `awk` takes only the lines of `SHA256SUMS` for the release's own file
  (two fields: a checksum, and its whole name as text mode lists it or
  with binary mode's `*` before it) and writes each with the fresh
  copy's name, `….pyz.new` (in binary mode's form, which checks the
  same on Linux), and `--strict` fails a line that is not a
  checksum's. So the check fails with no fresh copy in `/root`, a copy
  that differs, or a `SHA256SUMS` that does not list the file: a stale
  manifest, of another release, gives `sha256sum` no line at all, which
  is a failure. The filter is there because `sha256sum -c
  --ignore-missing` over the whole manifest passes when any file it
  lists is present and matches: with a stale manifest and an older
  installer still in `/root`, it would verify the old file and let the
  new copy run unchecked. A stale manifest must fail, not pass.
  The check comes before the rename, of the copy under its fresh name,
  so a copy that fails is never at the release's name in `/root`, where
  a later run by hand would pass the installer's own check of its file:
  it stays at `….pyz.new` (the next copy replaces it), and whatever was
  at the release's name is untouched. Always
  make a fresh copy; never move or re-own a file into place, since a
  process that kept it open can still change it. The shared installer
  refuses to run from anywhere another account could change
  (`install.trusted`), and points to the install guide. A test
  (`tests/sync/host/test_install_command.py`) holds this spec and the
  guide's task (10.1) to one text, with the file name written
  `parishkit-sync-install-X.Y.Z.pyz`, and a tier P test runs it.
  There is no `curl | sudo bash` form (R-OTH-20). *Decided
  (2026-12-15):* this ban is superseded by the shared,
  version-pinned bootstrap of the ParishKit
  [host-tooling spec](../../host-tooling/spec.md#the-one-command) (its
  P-3); this checked procedure stays as the manual alternative.
- **Test and rehearsal modes are not in the published installer.** Key
  verification (the end-to-end test's local registry) and `--rehearsal`
  (`main`'s identity) live in modules the published zipapp does not
  contain: they are built only into a test-stamped zipapp, which CI and
  the rehearsal use and which is never published (R-REF-8, R-OTH-21).
- **The host command** `/usr/local/sbin/parishkit-sync` is a zipapp built
  into the Sync image with the other host files
  (`/usr/local/share/parishkit-sync/host/`). The installer copies it out
  only after verifying the image, like the units, so it is signed with the
  release; each release's installer (and later its updater) installs that
  release's own.
- **The end-to-end test** is a test-stamped zipapp, built in CI only and
  never published, run as root on a disposable Ubuntu 24.04 machine (see
  [End-to-end](#end-to-end)).
- `deploy/sync/smoke.sh` (the image smoke test, run in CI only) stays bash
  for now, with its existing guards; moving it to Python is a later,
  separate change.

## Layout

The package is split by concern; each concern has one home, which the
structural tests enforce.

| Module | Owns |
|---|---|
| `runtime` | the checks of [Runtime](#runtime), whose refusals name the systems the tool's product supports, stamped in by the build |
| `platforms` | the supported-platform table, from which each product's runtime words come, and the shared platform checks and their `--check-host` run, which prints the update policy too ([host tooling](../../host-tooling/spec.md#checks-and-refusals)) |
| `layout` | the paths every product's tools share (the CA bundle's is Debian's and Ubuntu's, until the shared updater's distribution layer), and the `Layout` value that carries one tool's product's own names and paths (its log and what messages call it, lock files, working and library directories, cosign, and its secrets' patterns) to the shared modules |
| `paths` | every host path of Sync's, in one table, and Sync's `Layout` (`paths.LAYOUT`), with its secrets (`paths.SECRETS`): a setup code's shape, one-off names spared (`paths.SETUP_CODE`), and "[setup code removed]" in its place |
| `output` | messages and the install log: UTC timestamps, bounded display of untrusted values, the scrubbing of every message with the product's secrets' patterns, in its words (its `Layout`'s); the shared updater's log as JSON events |
| `supervise` | what to start, signal, wait for and reap, and when; the one reading of a program's answer (its status, and what its end said); the bounded answer at the terminal: pure logic over an injected `Syscalls` (see [Processes](#processes-and-signals)) |
| `syscalls` | the real `Syscalls`: the only code that spawns, signals, waits or reaps |
| `durable` | atomic writes, barriers, publishing, and the space left on a filesystem: pure logic over the host's filesystem primitives (see [Durability](#durability)) |
| `locks` | the deployment, intent and host-command locks, and the lock holder |
| `host` | the boundary between the flows and the machine (see [Testing](#testing)); the real host is built only by each tool's entry point |
| `records` | the strict reading and writing of the tools' JSON files, which `state` and the shared updater's `statefiles` use |
| `questions` | the shared installer's questions, the checks of their answers, `--answers FILE` and the saved answers ([host tooling](../../host-tooling/spec.md#questions-and-answers)) |
| `install` | the shared install run, up to the confirmation, what a product's installer supplies, and the shared installer's entry point ([host tooling](../../host-tooling/spec.md#the-install-sequence)) |
| `install_steps` | the shared install run's steps that change the server |
| `state` | what Sync's own tools read of `state.json` and the `changing` record, the marks of an installation, the start hold, the pending list and the sweep of leftovers |
| `jsondata` | JSON the tools did not write, read strictly: UTF-8, each name once, no NaN or infinity, numbers bounded, and lists and objects nested at most 500 deep on every Python, whatever its own `json` allows ([#3537](https://github.com/epiphany40223/parishkit/issues/3537)) |
| `releases` | the updater's: which release to install from GitHub's list (HT-R-015, HT-R-016, P-5) and what its verified record says (P-16) |
| `resolve` | the release an update would install, found from GitHub's list and verified, with its image (HT-R-015), and the shared installer's own release, verified the same way |
| `policy` | the shared updater's policy file, its last good copy, and the timing decisions: the window, the deferral and the campaign hold (HT-R-029, P-4, P-6, P-9, P-17, P-21) |
| `timer` | the shared updater's timer: where an update run reads, keeps and decides by the policy, its questions of systemd, what `--now` skips, and the timer's units ([#3574](https://github.com/epiphany40223/parishkit/issues/3574)) |
| `statefiles` | the shared updater's own `state.json`, `changing` and `handoff` records and status file, in Sync's field names |
| `hooks` | the shared updater's hook contract: the hooks' table, a product's module and the check that refuses a defective one |
| `handoff` | a hand-off's receiving side: the locks it passed on, checked, and its record compared with the run |
| `engine` | the shared updater's run of the stages and its product's hooks (the [host-tooling spec](../../host-tooling/spec.md)'s "A run") |
| `entry` | what every tool's entry point shares: its first act, the real machine it builds and its holder mode's start, with the shared updater's and installer's check of the deployment and server-wide locks |
| `updater` | the shared updater's entry point: the update tool's one argument grammar (an update run's options, a product's own modes, its help), and its holder mode |
| `selfupdate` | the shared updater replacing itself with a new release's: the new zipapp proved and tried, put in place with the old one kept, the old one put back, and the self-test mode (HT-R-049, HT-R-050, HT-R-052) |
| `snapshot` | the updater's copy of the database right before a change, and `snapshot.for`, which says whose it is ([The snapshot](#the-snapshot)) |
| `release` | what the shared tools are given of Sync's releases: its `Product`, each tool's `Source`, the cosign pin and the release signer; and the comparison of a release published again (14.2) |
| `needs` | what an update needs of its host, as data for the shared checks: Ubuntu 24.04, Podman 4.9.3 or newer ([Host files](#host-files) has what a newer one could change), curl, and every host it reaches; and the units of its timer, which the installer places |
| `calls` | the one table of the calls that Sync's installer and updater hooks hold, what their holder accepts, and the hooks' one-offs ([The hooks' calls](#the-hooks-calls)) |
| `cosign` | cosign's pinned download and kept-check, a release's identity, and the calls that verify a release's image, given each product's cosign and signer |
| `hostfiles` | extracting host files from the verified image, placeholders, the quadlet dry run, installing units, `sync.yaml`, and the sweep of what cut writes left, for the installer's and the updater's hooks |
| `units` | Sync held, stopped and started ([Holding, stopping and starting Sync](#holding-stopping-and-starting-sync)) |
| `oneoff` | one-off containers, for the host command and the installer alike |
| `download` | downloads: curl's one call, its answer in words, and reading what it wrote, into the working directory or cosign's temporary file in `/usr/local/lib/parishkit-sync` (see [Processes](#processes-and-signals), Downloads) |
| `https` | the site asked for one page through its own proxy, until it answers or a limit ([HT-R-027](../../host-tooling/spec.md#snapshots-and-rollback)) |
| `workdir` | a tool's working directory in `/run` (R-PROC-11): made fresh after removing what a killed run left at its name, and removed at cleanup only if it is the one this run made |
| `backup` | `backup DIR`'s working directory, re-checks and publishing, its one-off's call, and the restore's one-off and staging for going back by hand (14.5; see [Backup and restore](#backup-and-restore)) |
| `flow` | what every tool's run shares: opening the install log, saying what ends a run and the lines the log lost, cleanup, and holder mode's check |
| `installer` | the installer's entry point: the parts that the shared one is given, and the check of every call ([The installer](#the-installer)) |
| `install_host`, `install_questions` | the installer's hooks that only look: `host_checks`, `running_release` and `questions` ([The installer](#the-installer)) |
| `health` | whether Sync is well, by its own `/health`: one check for the installer and the updater |
| `install_setup` | the installer's `fetch` and `setup`, whole, and every call that its hooks hold ([Fetching, and setting Sync up](#fetching-and-setting-sync-up)) |
| `failed` | what a command of Sync's image wrote when it failed: the line that matters, and all that the log may have ([The first start, and the end](#the-first-start-and-the-end)) |
| `install_start` | the installer's `first_start`, `health`, `page` and `handoff` ([The first start, and the end](#the-first-start-and-the-end)) |
| `install_server` | what `setup` changes on the server itself: the account, the directories, the swapfile and `multipathd`, with the volume's look before them ([The server itself](#the-server-itself)) |
| `install_config` | `setup`'s keyring with its first key, and the portal's name in `sync.yaml` ([The keyring and the settings](#the-keyring-and-the-settings)) |
| `preflight` | the checks of the host itself that those make: its own directories, `/dev/null`, the account, ports 80 and 443, Podman, the server, the disk with its strict reading of the swap in use, and the portal's name |
| `before` | the updater's hooks, up to the hand-over ([The updater](#the-updater)) |
| `barrier` | the updater's hooks from there up to Sync's stop ([How an update waits for a job](#how-an-update-waits-for-a-job)) |
| `change` | the updater's hooks from the change itself to its end ([The change](#the-change)) |
| `back` | the updater's hooks that go back: `rollback` and `undo` ([Going back](#going-back)) |
| `notice` | the updater's hooks that have Sync record how an update ended ([Telling people](#telling-people)) |
| `schema` | the updater's hook that reads the database's schema, and each difference in words ([The schema's check](#the-schemas-check)) |
| `published` | the updater's releases: which one runs, which to install, its updater fetched, and its schema compared ([The updater](#the-updater)) |
| `update` | the updater's entry point: the parts that the shared one is given, `--check` and `--check-host` ([The updater](#the-updater)) |
| `command` | the host command's flow, built only from the modules above |
| `testmode`, `e2e` | the test-stamped build only |
| `build` | the zipapp build tool, given each product's list of tools |
| `tools` | Sync's tools (`tools.TOOLS`): each zipapp's modules and entry point, and the command that builds them |

`runtime`, `build`, `layout`, `output`, `supervise`, `syscalls`,
`durable`, `records`, `statefiles`, `locks`, `host`, `flow`, `hooks`,
`handoff`, `engine`, `entry`, `updater`, `selfupdate`, `download`,
`https`, `cosign`, `jsondata`, `releases`, `resolve`, `workdir`,
`platforms`, `policy`, `timer`, `questions`, `install` and `install_steps`
are the modules every product's host tools will share
([#3216](https://github.com/epiphany40223/parishkit/issues/3216)), in
`parishkit.hosttools`; the others are Sync's, in `parishkit.sync.host`.
The shared ones import none of Sync's (`tests/hosttools/test_imports.py`).
What is Sync's reaches them as arguments: its `Layout`, which a run, the locks
and each download are given; the log's name ("install log" and its
path), which `output` is given with the log; its secrets' pattern and
the words that replace one (`paths.SECRETS`, its `Layout`'s), which
every `output` is given, since the shared modules know no product's;
the product's name and the
log's label, which `durable` says when the log or its directory is not
root's; the check of every call (`oneoff.check`), which the host is
given; the systems its tools support in words (Ubuntu 24.04's, from
`platforms`), which each tool is built with for `runtime`'s refusals;
the programs a call may run through a held descriptor, which the
supervisor is given; its cosign (version, `HOME`, what a person runs
again) and release signer (workflow, tag and image), which `release`
gives `cosign` (`release.PINNED`, `release.SIGNED_BY`); and its own
refusals, which each tool adds to the run's. Each but the last has no
default: a shared module built or called without it is refused
(`TypeError` or `ValueError`) before anything is touched, and a
supervisor given no held programs refuses every call through a held
descriptor, so no check is ever skipped. A tool that leaves out its own
refusals still ends with status 1, but says one as "Stopped: STEP
failed (...)" rather than in its own words.

## Processes and signals

Two layers. `supervise` decides; `syscalls` acts. Every process the tools
start goes through them, and nothing else in the package may import
`subprocess`, `signal` (beyond its constants), `pty`, `multiprocessing`,
`asyncio` or `ctypes`, or name `os`'s process functions (the
[structural tests](#structural-tests) list what each module may name).

- **Starting:** `os.posix_spawn` with an argument list, an absolute program
  path, a constructed environment (a fixed `PATH`, `LC_ALL=C.UTF-8`, and
  only what the call needs; nothing inherited, R-PROC-21), standard input
  `/dev/null` unless the call needs the terminal, standard output and error
  to an unlinked temporary file in `/run` (a killed tool leaves no child
  writing to a pipe nobody reads), a process group of its own (`setpgroup=0`), an
  empty signal mask (`setsigmask=()`) and every catchable signal at its
  default (`setsigdef`), so no child inherits a blocked or ignored signal.
  The one exception, found by the process tests: glibc's two internal
  signals (32 and 33), which Python cannot name and glibc's `posix_spawn`
  leaves ignored in the child; no program the tools start uses them.
  Every descriptor the tool opens is non-inheritable, and those it
  inherited are made so when it starts, so a child gets only the ones the
  spawn names. `subprocess.Popen` is never used: it reaps a
  child whenever it is signalled or waited for.
- **Quiet calls:** a call may send its standard output to `/dev/null`
  and only its standard error to its file (`Call.quiet`), as a shell's
  `> /dev/null` does. cosign's checks are quiet, as the release
  workflow's are: `verify-attestation` prints each attestation it
  verifies, and the SBOM's, all of it base64-encoded, can pass
  R-PROC-22's bound.
- **Calls run through a held descriptor:** a call may name a descriptor
  the tool holds open on its program (`Call.program_fd`). The spawn
  places it at descriptor 3 and runs `/proc/self/fd/3`, `argv[0]` still
  naming the program, so what runs is the file the tool checked through
  that descriptor, whatever its name holds by then (cosign, R-OTH-5).
  The child gets that one read-only descriptor of its own program more
  (R-LCK-11); one the tool holds at 3 already is copied onto itself,
  which glibc (2.29 and later; Ubuntu 24.04 ships 2.39) makes
  inheritable, as the process tests prove. A held descriptor is allowed
  only for a call naming cosign (`argv[0]` one of the programs the
  supervisor is given, `Supervisor.held`, which each tool sets to its
  `Layout.held_programs`; a supervisor given none refuses every such
  call): every check of a call's program, such as
  Podman's flags (R-OTH-2), reads `argv[0]`, which is then not what
  runs. That guard is on the name; that the descriptor is the one the
  run checked is its caller's to keep (task 7.2e2). The kernel names
  such a child by what it ran, `/proc/self/fd/3`: its command name
  (`comm`, which `ps -e`, `top` and a journal entry's `_COMM` show) is
  `3`, while its argument list (`ps -f`, `/proc/PID/cmdline`) starts
  with cosign's path, and `/proc/PID/exe` links to the file run.
  Neither kind of call is a terminal's or a lock holder's.
- **Downloads (R-OTH-8):** no module opens a socket. A download is
  `/usr/bin/curl`, a call like any other (`download.call`), in the base
  environment alone, with a fixed argument list: `-q` first (no curlrc),
  `--noproxy '*'`, `--proto =https --proto-redir =https`, `--globoff
  --disallow-username-in-url` (the URL never a pattern, never with a user
  name), `--location --max-redirs 5`, `--max-time` (one deadline over every
  hop), `--connect-timeout 10`, `--max-filesize`, `--cacert` the system's
  bundle with `--capath /dev/null/nonexistent` (no default directory: no
  name can ever be made under a device), `--fail --silent --show-error`,
  `-w '%{http_code}'`, and `-o` into the installer's working directory,
  `/run/parishkit-sync-install`. `/run` is a small RAM tmpfs that systemd,
  Podman and the locks share (R-PROC-22), so a download there is at most 16
  MiB (release.json is 64 KiB). The one other place `-o` may name is
  cosign's temporary file, `.cosign.TOKEN.tmp` in
  `/usr/local/lib/parishkit-sync` on disk, at most 256 MiB (cosign v3.1.6
  for amd64 is about 147 MB), which `durable` made and curl writes in place
  (`write_by`, [Durability](#durability)); a status 23 names whichever
  directory it was. cosign's `--max-time` is 900 s, so a link of about
  0.16 MB/s (1.3 Mbit/s) still brings it.
  The URL is at most 2,048 characters. The call's limit is `--max-time` and
  10 s, so curl's own timeout comes first, said with both limits and the
  time curl took (R-PROC-1). Its answer is read by one rule: the output
  ends with the HTTP code, three digits, which `-w` writes last, after
  curl's words. Only status 0 with the output exactly `200` succeeds
  (R-REF-10); any other end refuses in the words of its status's class (the
  name, the connection, the time, TLS and certificates, an HTTP error with
  its code, redirects, the size, writing or memory, a transfer cut short,
  or "curl failed with status N"), then curl's own first line, bounded.
  Before each call into the working directory the output's name is
  removed, so a partial file an earlier try left is never read as this
  one's; that removal, or a run of curl, that fails refuses with the
  system's reason. cosign's temporary file is fresh and must be there for
  curl to write into, so nothing is removed before its call (`download.get`,
  which takes no other output). What curl wrote is
  read through descriptors, in 64 KiB reads: no link followed, a regular
  file, root's with one name, at most its limit; none at all refuses, as
  curl makes a file even for an empty body. A host that reaches GitHub only
  through a proxy cannot install; curl's resolver honours `/etc/hosts`,
  which TLS's check of the name makes harmless, and its OpenSSL the
  system's `openssl.cnf`, which is not harmless in that way (a
  `system_default` section can add trust or lower `MinProtocol` and
  `SECLEVEL`) but is the host's own root-owned TLS policy, trusted as the
  host's certificate bundle is.
- **The pidfd:** opened at once after the spawn (`os.pidfd_open`). The
  child cannot have been reaped meanwhile, because nothing reaps but
  `syscalls`, and `SIGCHLD` is at its default. If it cannot be opened, the
  child is still recorded, stopped at once by its group (its own, and
  unreaped: R-PROC-4) and waited for by its PID, and the run says so.
- **Signalling a child:** only through its pidfd
  (`signal.pidfd_send_signal`), and only while it is unreaped.
- **Signalling a group (R-PROC-4):** `os.killpg(pgid, …)` is called only
  when every one of these holds, checked in `supervise` and again in
  `syscalls` before the call, or it raises without signalling: `pgid` is
  the PID of a child this process spawned with `setpgroup=0` and has not
  reaped; `pgid > 1` (`killpg(1)` is `kill(-1)`, every process the caller
  may signal); `pgid` is neither `os.getpid()` nor `os.getpgrp()`; and
  `os.getpgid(child) == pgid` still holds.
- **Waiting without reaping:** a call's end is seen as its pidfd becoming
  readable; its status is read with `os.waitid` on the pidfd with
  `WNOWAIT`. The child is reaped only once no running process is left in
  its group (read from `/proc`; a zombie is not running), so the group's
  number cannot be reused while anything in it might be signalled. If
  KILL and a grace do not empty the group (a member stuck in the kernel),
  the tool reports what, the limit and the elapsed time, leaves the child
  unreaped and stops; it never falls back to a signal by number
  (R-PROC-19). A leader that ends in time but leaves members running in
  its group has the group stopped at once (TERM, grace, KILL), not left
  to the call's limit (R-PROC-6). A group the rules above refuse to
  signal mid-stop (its leader left it) is left unreaped, never signalled
  again, and reported, and the run exits with status 1, as for R-PROC-19.
- **Limits:** every call has a limit and a grace: TERM to the group at
  the limit, then CONT (a stopped member acts on TERM only once resumed,
  see Terminal calls), KILL to the group a grace later, then reap as
  above. A timeout is
  reported with what, the limit and the elapsed time, in the install log
  too. A message the install log failed to take (a timeout's record among
  them) never stops the run: once cleanup has ended it is said again on
  standard error (messages otherwise go to standard output), with a line
  saying the install log is incomplete, and the exit status is unchanged
  (PS-R-014).
- **Bounded output (R-PROC-22):** a call's output file is in `/run`, a
  RAM tmpfs (often 10 to 20 percent of memory) that systemd, Podman's
  runtime state and the tools' lock files share, so a runaway call must
  not fill it, nor the tool's memory when it is read back (a quiet
  call's file holds its standard error alone). While
  anything in a call's group runs, its output file's size is looked at a
  poll (0.1 s) apart, a stop's grace included (a timeout's or an
  interrupt's, whose TERM a writer may ignore), and once more when its
  leader has ended, so a burst between the last poll and the end still
  counts. Past 4 MiB (`supervise.OUTPUT_LIMIT`, far past what Sync's
  commands and Podman's lookups print) the call is said, stopped with no
  grace left before KILL (TERM, CONT and KILL at once, or KILL at once
  mid-grace: each moment of grace is more written to RAM), and fails,
  however it ended. A held call's lock holder watches the same file, its
  own standard output, which its program shares, a poll apart, and stops
  its program the same way (TERM, CONT and KILL with no grace between,
  or KILL at once mid-grace), so a call whose tool was killed outright
  is bounded too (see The lock holder). What a call writes is so bounded
  by the limit and what it writes within one poll, except in these cases,
  known and accepted: a held call whose tool was killed outright and
  whose holder was killed alone too, or is stuck writing a message (both
  under The lock holder), is watched by nothing; so is what a held
  program left running in its group once the holder has reaped the
  program, after the tool was killed (the holder never signals its
  group, R-LCK-8); and so is an unheld call (a lookup, which prints a
  line a container) that outlives a tool killed outright. At most the
  limit is read back, followed by a line saying how many bytes were cut.
  A one-off whose client was killed so is removed by its exact name in
  cleanup (R-PROC-10). `RLIMIT_FSIZE` is not used: Podman, and the
  container's processes, would inherit it, failing their own writes
  (Sync's database among them) past the limit.
- **Handlers only count:** HUP, INT and TERM handlers record the signal
  and write a byte to a wakeup descriptor (`signal.set_wakeup_fd`); they
  never raise and never set a disposition to "ignore" (which `exec` would
  pass on to cleanup's children). Every wait is a selector over the
  children's pidfds, the wakeup descriptor and a deadline, so a signal is
  acted on at once, also mid-call. Because the handler only counts, there
  is no window between starting a child and recording it: the start
  returns, the child is recorded, and the loop then sees the signal and
  stops it (R-PROC-8). The first signal starts the stop; later ones are
  counted, and cleanup runs to its end (R-PROC-9). The exit is
  128+signal. A first signal that arrives during cleanup stops no cleanup
  call but still sets that exit; cleanup's calls keep their limits.
- **Terminal calls** (a key command reading its prompt) run in a group of
  their own made the terminal's foreground group for the call
  (`os.tcsetpgrp`) and given back after, so the prompt can be read and a
  Ctrl-C reaches the call; the tool sees the call end and stops too
  (R-PROC-7, R-PROC-2). The terminal is the tool's standard input, never
  `/dev/tty`; the call keeps the tool's standard input, output and error,
  so a terminal call's output is not captured, and a tool whose three are
  not all terminals (its output piped to `tee`, say) refuses one. The
  call's group gets `SIGCONT` after the hand-over, since a read before it
  stops the call. The terminal is taken back after every end of the
  call, stops and abandons included, and its modes, saved before the
  hand-over, are put back, so a call that dies at a password prompt does
  not leave echo off; a failure there is reported, never raised over the
  call's own outcome. A Ctrl-Z there stops the call, not the tool, which
  does not see it; a stop sends `CONT` right after `TERM`, so a stopped
  call is resumed by its stop and can act on `TERM` within the grace.
  Taking the terminal back from the background would stop the tool with
  `SIGTTOU`, so `SIGTTOU` is blocked (masked, never ignored) around both
  hand-overs and the restore of the modes. Decided: a terminal call that
  ends by `SIGINT` (Ctrl-C) stops the run as its INT (130), and one that
  ends by `SIGHUP` (the terminal hung up) as its HUP (129); one that ends
  by `SIGQUIT` (Ctrl-\\), or that catches `SIGINT` and exits (130 or
  otherwise), is an ordinary failed call, so cleanup runs and the failure
  is reported, and R-PROC-2 gains no signal. If the tool dies while the
  call holds the terminal, the shell takes the terminal back when the
  tool ends, and the call, left in the background, is stopped at its next
  read and, as an orphaned group, ended by the kernel's hang-up. A tool
  not in its terminal's foreground group (started in the background)
  refuses a terminal call, saying to run it in the foreground. Known and
  accepted: with `stty tostop`, a message the tool writes while the call
  holds the terminal stops the tool until `fg`; a Ctrl-Z and `bg` of the
  tool in the instant between its foreground check and the hand-over
  would let the call take the terminal from the shell; and a program that
  stops itself again after the one `SIGCONT` waits until its limit.
- **An answer at the terminal** (the installer's questions, the DNS
  name of task 7.1e1 and the confirmation of 7.1e2b; B-13, B-14) is read
  by the tool itself, bounded (`Host.answer`,
  `Supervisor.read_answer`). Standard input must be a terminal whose
  foreground group is the tool's and which gives its input a line at a
  time (`ICANON`). Unlike a terminal call, standard output and error
  need not be terminals, so `sudo … | tee` can still be answered.
  *(Proposed, [#4080](https://github.com/epiphany40223/parishkit/issues/4080))*
  For that the tool comes to the foreground first. sudo runs a command in a
  terminal of its own, and starts one with a pipe among its standard
  descriptors in the background of it. It brings the command forward once
  the system has stopped it for touching the terminal (`SIGTTOU`). So a
  tool in the background flushes the terminal's input once, which is due
  before a question anyway, and looks again whether it is in the
  foreground. It sets no modes for this: those read before the stop could be
  a shell's own, and stale after it. Once in front it waits half a second,
  and only then discards what was typed and asks: sudo passes on what was
  typed earlier only from the moment it brings the tool forward, and a
  stray Enter must not answer. It is the tool's own process and no
  child: Ubuntu 26.04's sudo-rs (0.2.13) wakes only the command itself. So
  the tool is started directly with sudo; from a script that sudo runs, with
  a pipe, it could stay stopped for good, its locks held. This
  was read in the source of both sudos;
  [Stewardship's whole install in CI](../../host-tooling/spec.md#periodic-installer-tests)
  runs the real ones. Started with `&` at a shell, the tool therefore stops
  there until `fg`, its locks held and its limit not begun. HUP, INT and TERM
  end that wait as they end any once the tool is resumed. In an orphaned
  group, which nobody could wake, the system gives `EIO` instead, and where
  `SIGTTOU` is ignored nothing stops the tool: in both it
  refuses, saying to run it in the foreground. The
  terminal is standard input's, never `/dev/tty`, but it is opened
  again through `/proc/self/fd/0`, with
  `O_RDWR | O_NONBLOCK | O_NOCTTY | O_CLOEXEC`: a read of standard
  input itself could block without limit, deaf to signals, when another
  reader takes the line the wait saw, and `O_NONBLOCK` set on it would
  be set for the shell that shares it. What is opened must be a terminal
  with standard input's device number; if it cannot be opened, or is
  not that, the tool refuses, and never falls back to a read that could
  block. The question is written to that same descriptor (`host.show`),
  which is why it is opened to write too (task 7.1d opened it
  `O_RDONLY`, and left the question to its caller; changed by task
  7.1e1, the PM's decision of 2026-12-09): standard output may be a
  pipe to `tee` or a file, where the one who answers never sees the
  question, and a write to a pipe nobody reads would wait without end,
  deaf to signals, before the limit had started. The terminal the
  answer comes from is where its reader surely sees it. The question
  is one printable line of at most 1,024 bytes, written once the
  terminal is ready with a write that never waits. A terminal that
  takes none of it (output stopped with Ctrl-S, or full because
  nothing reads it; `EAGAIN`) is tried again every 0.25 s, by a wait
  that HUP, INT or TERM ends at once, with what was typed meanwhile
  discarded before each try, so a line typed blind never answers it;
  nothing is shown twice, since a write that took nothing showed
  nothing (task 7.1e2a: the PM reversed 7.1e1's "never waited for" on
  2026-12-09, after its review's S-1). That wait is within the
  question's own limit, 600 s from the terminal's being ready, which
  covers the answer too, so the locks are held at most that long for
  a question; at the limit the run refuses, naming it, and the install
  log notes once how many tries the write took, when it took more
  than one. A part taken, or a
  failed write, refuses at once, saying which. The refusal goes to
  standard output as every message does, so on a terminal still
  stopped it waits there for Ctrl-Q, the locks held
  ([#2927](https://github.com/epiphany40223/parishkit/issues/2927)). A
  question shown, whole or in part, that ends with no line read whole
  gets one newline written the same way, its failure passed over, so
  the refusal starts a line of its own; a line read whole was ended by
  the terminal's echo. The installer notes in the
  install log that each question was asked, with its text, before it
  is; the answer is never logged or said as it was typed. What was
  typed and not read is discarded (`tcflush`,
  `TCIFLUSH`) before each prompt, after each answer and on an
  interrupt (HUP and TERM flush nothing themselves): before, so a
  key pressed during an earlier wait never answers a question not yet
  shown; after, good answer or bad, so a second line pasted with one
  is not left for root's shell to run when the tool ends. A flush that
  fails (a hang-up) never replaces the question's own outcome. The wait is a supervisor wait on that
  descriptor, 600 s at most, which HUP, INT or TERM ends at once
  (R-PROC-2); its timeout says what was asked, the limit and the time
  spent, also for a line that comes only after the limit, and discards
  what was typed by then, as every refusal here does. The whole
  line is read (up to 4,096 bytes, the terminal's own bound) and only
  then judged: a line of 256 bytes or more, its newline not counted, or
  one that is not UTF-8, refuses the run, which never asks again; what
  else was typed is discarded first, so no tail of a refused answer is
  left for the shell, and nothing of the answer is said. The end of
  input (Ctrl-D, also after part of a line) is no answer, and what was
  typed after it is discarded too: Ctrl-D ends one read, not the
  queue. A terminal that hung up cannot be flushed, and is still the
  end of input. Known and accepted: bytes still on their way (a paste
  over ssh, or through sudo's own pty) can arrive after a flush, which
  discards only what the terminal held then; flushing after each
  answer and on every other ending is what limits that; a tool put in
  the background while it waits (Ctrl-Z, then `bg`) is stopped at its
  read or flush until `fg`, as any program is, and its limit is judged
  when it resumes; only the question's write is bounded so: every
  other message is written to standard output as before, and one into
  a pipe nobody reads, or a terminal stopped with Ctrl-S, waits until
  it is read, deaf to signals
  ([#2927](https://github.com/epiphany40223/parishkit/issues/2927));
  a question a full
  terminal took a part of is shown cut short, and the refusal says
  how much; `O_NOCTTY` and `O_CLOEXEC` show in no
  process test (the tool already has a controlling terminal, and
  Python opens every descriptor non-inheritable), so a logic test
  pins the flags; and a hang-up is proved in a process test at the
  read alone, on a pty whose master closed, which reads 0 bytes on
  Linux: `EIO`, the other way a terminal that is gone reads, is proved
  by a logic test only, and no test hangs up a tool's whole run, whose
  results come through its pty.
- **systemd's jobs:** killing a `systemctl` client does not cancel the job
  it queued in systemd. Units are started and stopped with `--no-block`
  and their state is then polled against the call's deadline; before it
  changes anything, a run waits, bounded, while systemd has a job queued
  or running for Sync's units, then refuses naming it (R-PROC-20). The
  installer's wait is one of its checks before the confirmation
  ([The installer](#the-installer)). A job that arrives
  later is handled by the start and stop themselves (task 12.3),
  which queue behind it and poll against their deadline.
- **The lock holder:** a call that may still act after its tool is killed
  outright (a `systemctl` call, a `podman rm`, a one-off's Podman client)
  runs under a holder: the same zipapp in holder mode (its arguments
  start with `hold`, then the call's name, limit, grace and program; each
  entry point starts the holder for them, with Python isolated, `-I`, so
  the program's environment, which is the holder's, never changes how the
  holder starts). The tool spawns the
  holder like any call, in a group of its own that the holder leads, with
  the deployment lock's descriptor as its only inherited descriptor
  (descriptor 3), and a host command's holder with the host-command
  lock's too (descriptors 3 and 4), so no second host command starts
  while a killed one's call may still act (R-LCK-16). The holder also gets
  the tool's own standard error, at descriptor 5, for its messages. The
  spawn's file actions set them, copying each first to a descriptor above
  all those named (before the call's output replaces standard error) and
  then into place, so none is overwritten before it moves; every other
  descriptor is non-inheritable. The holder spawns the program into that
  same group (no `setpgroup`), with its own environment, which the tool
  built for the program and the holder's entry point reads (`syscalls`
  never reads the environment), and without those descriptors, so the
  program is a member of the holder's group and never of a group of its
  own.
  Podman's own helpers (conmon, aardvark-dns), which leave the client's
  group and outlive it, never inherit a lock (R-LCK-11).
  - The tool signals only the holder's group, as for any call: TERM at the
    call's limit reaches the holder and the program together; the tool
    enforces the grace, and its KILL to the same group then reaches both in
    one call. The lock goes only when the holder dies, and by then the
    program has KILL pending too and runs no further code (a system call it
    is already in may still finish), so no path leaves the program running
    without the lock (R-LCK-8). A decision test checks that on every path,
    timeouts included, `supervise` sends KILL to the holder's group and
    never to the holder alone.
  - The holder only counts signals, as the tool does; it waits for the
    program on the program's pidfd and exits with the program's status
    (its exit code, or 128 plus the signal that ended it) once the
    program is reaped and no other member of its group runs. A program
    ended by `SIGINT` or `SIGHUP` ends the holder by the same signal, so
    the tool reads a held terminal call's Ctrl-C or hang-up as an unheld
    one's (R-PROC-2). An error of its own sends KILL to the program, and
    the holder still ends only once nothing else in its group runs: a
    program it cannot signal, or anything the program started, keeps the
    lock until it ends. A failure to look at its group counts as something
    still running, and what keeps the lock held is reported once. A look
    at the group (from `/proc`) ends the wait only if it can tell: one
    during which a process ended, or a member became a zombie, may have
    missed a process that member had just started, so it is taken again
    a poll later. A member whose main thread has ended shows as a zombie
    while its other threads still run, so a zombie's threads are read
    too: one still running makes the member a running one (here and for
    R-PROC-6).
  - The holder's own messages (what keeps the lock held, a limit it
    enforces, an error) go to descriptor 5, the tool's standard error,
    never to its own standard output or error: for a call that is not a
    terminal's, those are the call's output file, which the tool reads as
    the program's output. Each entry point's holder mode (tasks 6.1 and
    7.1) writes them there; once the tool is gone they still reach where
    its errors went (a terminal, the journal), and one that can't be
    written is dropped, never ending the holder.
  - Unlike an unheld call (R-PROC-6), a held call whose program ends
    leaving members of its group running does not have the group stopped
    at once: the holder never signals its group, and the tool sees the
    holder still running, so it stops the group at the call's limit.
  - Killed outright, the tool leaves the holder to enforce the call's limit
    and grace itself (TERM to the program's pidfd, then KILL), so the lock
    is held until the program has ended and no later run acts while it may
    still act (R-LCK-9). It enforces R-PROC-22 the same way: while its
    program runs it looks at its own standard output a poll apart (for a
    call that is not a terminal's, the call's output file, the same open
    file description as the program's; a terminal's or `/dev/null`'s size
    is 0), and once that holds more than 4 MiB it says so and sends every
    signal still to come at once: TERM, CONT and KILL with no grace, or
    KILL at once if the limit's TERM was sent already.
  - Known and accepted: a KILL to the holder alone (the kernel's
    out-of-memory killer, or an operator killing it by its PID) releases
    the locks while its program may still run. Nothing a process does can
    survive its own KILL; the tool never sends one to the holder alone.
  - Known and accepted: a holder's message write can block, for example
    when the tool's standard error is a terminal paused with Ctrl-S or a
    stalled journal socket. The holder then stops enforcing the call's
    limit and its output bound (R-PROC-22) until the write completes,
    though the locks stay held (the safe direction). While the tool lives, its own limit still bounds the
    call; the descriptor isn't made non-blocking, since that flag would
    change the tool's own standard error too.
- **A reader that has gone:** a closed standard output or error is not
  fatal; messages still reach the install log, and cleanup still runs
  (R-PROC-13).

Facts the design rests on that were not confirmed while writing this,
each proved by a test: `posix_spawn`'s mask and default dispositions as
seen by the child on Python 3.12.3 (including a tool started with
`SIGCHLD` ignored) and the audit-event names the tier L guard relies on,
both in the process-test job, before 5.3a merges; and that conmon and
aardvark-dns leave the Podman client's process group (Podman 4.9.3),
before 5.3b merges. Nothing that relies on the lock holder lands before
5.3b.

## Durability

`durable` is pure logic over a small set of filesystem primitives of the
host (`durable.Filesystem`): open for writing (a new file), write,
`fsync`, close, flush by name, `rename`, `link`,
`unlink`, `mkdir`, open for reading, read, open a lock file, lock one
with a single try that never waits (`flock` with `LOCK_NB`, for
[Locks](#locks)), list a directory (no link followed) and `lstat` (for
R-DUR-26's sweep and the state files' checks). For the walk below, and
for work under a directory the image's user can write, it has
descriptor-relative ones too: open a directory in another (`/` to
start), `fstat`, make a directory in another (returning its
descriptor), make a directory in another as `mkdirat` alone makes it,
nothing opened, re-owned or re-moded (`fs_mkdir_plain_at`, the install
log's directory's), open a file in a directory for reading or for
appending (`fs_append_at`, the install log's: an existing file is never
re-owned or re-moded), make a file with
no name in a directory (`O_TMPFILE`, read-write, `fs_tmpfile_at`),
create a file exclusively in a directory, read-write (`fs_create_at`,
where `O_TMPFILE` cannot be used), read an open file at an offset
(`pread`, `fs_pread`), `link` an open file itself to a new name in a
directory (`fs_link_open`), `lstat` a name in a directory
(`fs_stat_at`), `unlink` and `rmdir` a name in a directory, list a
directory through its descriptor, and read the figures of the
filesystem a descriptor is on (`fstatvfs`, `fs_statvfs`). Owner and mode are set inside the
primitives that create a file or directory, before anything else can
use it, so there is no separate `chown` or `chmod`, and no file is ever
given to another owner after it is made: the backup copy the image's
user wrote is copied into a file root makes, never taken (R-OTH-10, see
[Backup and restore](#backup-and-restore)). Only the real host's
adapter calls the operating system, and nothing else in the package
names those calls.

No primitive follows a link at a path's last component (`O_NOFOLLOW`),
but a link at an earlier component is followed, so every primitive rests
on a precondition: every ancestor of a path is root's and not writable by
others. A path under a directory the image's user can write (the data
volume, backups; R-OTH-11) is reached by walking from a trusted directory
one component at a time, never through the path primitives.
`Durable.open_trusted` is that walk (`Durable.walk_trusted` also returns
the names it walked below `/`, which a caller compares with the
directories it refuses, never as a string): it starts at `/` and opens
each component relative to the one before with `O_NOFOLLOW | O_DIRECTORY`,
so a link at any component is refused (`ELOOP`), never followed; each
directory it opens must be root's and not writable by its group or
others, a sticky bit notwithstanding (`durable.OTHERS_WRITE`), or it
raises `durable.Untrusted` naming that component. Only root can then
rename or replace anything on the way, so the descriptor it returns, and
every name under it that only root can change, stays what was checked;
work below it uses the descriptor-relative primitives. A name in a
directory someone else can write (a backup's working directory) may
change at any moment, so it is resolved once, by opening it with no
link followed, and everything after is bound to that descriptor, the
link that publishes the file included: `fs_link_open` links the open
file itself (on the real host, `linkat` of `/proc/self/fd/N` with
`AT_SYMLINK_FOLLOW`, which follows the kernel's link to the open file;
`AT_EMPTY_PATH` would link the descriptor directly, but Python's
`os.link` cannot pass that flag), never a name. The new name is then
looked at with no link followed and must be that file by device and
inode; if not, it is removed, its directory flushed, and
`durable.Mislinked` raised. Either binding alone would do; both are
kept, so a primitive that resolved a name after all is caught.

It provides:

- **Atomic write:** a temporary file in the same directory (created
  exclusively, no link followed, the final mode and owner set before any
  content), the content written and flushed, renamed over the name, and
  the directory flushed. A new directory is made the same way and its
  parent flushed. An inherited setgid bit is cleared. A power cut
  mid-write can leave the hidden temporary (`.NAME.TOKEN.tmp`) beside the
  name. TOKEN is exactly 16 lowercase hexadecimal characters (as
  `secrets.token_hex(8)` makes it), and `durable` refuses a token of any
  other form, so a leftover's name is exact. Nothing reads it, and the
  installer removes it (R-DUR-26). `write_by` is the same write with the
  content another program puts in the temporary file `durable` made
  (curl's `-o`, which writes a file already there in place, keeping its
  inode, owner and mode): the file is then opened with no link followed
  and must still be the one made (device and inode), with one name and
  its owner and mode (`durable.NotAsMade` otherwise), and the caller's
  check reads it, in bounded chunks against a deadline (`chunks_of`, at
  most one byte past its size, `durable.TooLarge` then), before it is
  flushed and renamed.
  Whatever fails or interrupts it before the rename removes the
  temporary file.
- **Barriers:** a named set of files and directories flushed together at a
  point the flow names (the hold, the change, the release; R-DUR-4 to 6).
  Only named paths are flushed, never `syncfs` or a global `sync`. A flush
  that fails stops the run there, saying what was not flushed, except a
  rollback copy's, which is kept instead (R-DUR-13). A flush of a local
  file is not given a time limit, as one cannot be enforced inside the
  process; copies and comparisons of database files are done in chunks
  against a deadline (R-DUR-20). Between chunks they also call the
  supervisor's check, which a host command's `durable` is given, so HUP,
  INT or TERM ends a copy after the chunk in hand and its cleanup runs as
  after any failure (R-PROC-2).
- **The log.** Each tool has its own in `/var/log/parishkit`, the directory
  that every product's tools share: `sync-install.log` and `sync-update.log`
  hold JSON events, as the shared tools write them, and `sync-command.log`
  the host command's lines of text, since a file has one form. "The install
  log", here and elsewhere in this spec, is the one of the tool that runs:
  the rules are the same for each. It is opened for appending only through
  `durable` (root's 0600, no link followed, one name); `output` writes
  through it. `/var/log` breaks the
  precondition above: stock Ubuntu 24.04 makes it `root:syslog` 0775,
  so the syslog group may rename or replace its entries (task 15.6's run
  on a real VM confirms the mode). So the log does not rest on
  `/var/log`'s mode (`Durable.open_log`): `/var` is walked to from `/`
  as above, `/var/log` is opened in it and `parishkit` in that,
  each with no link followed (`O_NOFOLLOW | O_DIRECTORY`). If absent,
  `parishkit` is made with a plain `mkdirat` at 0700 and then opened
  by its name like one that was there; nothing re-owns or re-modes it,
  since root's `mkdir` in a `/var/log` that is not setgid already makes it
  `root:root` (one another run made first, `EEXIST`, is opened the same
  way). Through its descriptor it must then be `root:root` with no
  permission for its group or others (`mode & 0o077 == 0`), so a
  directory the syslog group swaps in between the make and the open is
  refused, never adopted, and so is one a setgid `/var/log` gave its
  group. The log is then opened in it (`O_NOFOLLOW | O_APPEND`): a
  new one is made root's 0600, and an existing one is never re-owned or
  re-moded but must be root's alone too (`root:root`, one name,
  `mode & 0o077 == 0`; the log Sync made earlier is root's 0600). If the
  directory or the log fails its check, the log is not opened: every
  message is then said again on standard error, as for any log that
  cannot be opened, with the refusal naming the directory or file, the
  owner, group and mode found, what they must be, and the commands that
  make them so if it is Sync's own (`sudo chown root:root PATH` and
  `sudo chmod 0700 PATH` for the directory, `0600` for the log). Inside
  that directory only root makes, removes or links a name, so the log's
  link-count check is not raced. The residual, accepted: the syslog
  group can still rename another entry of `/var/log` into
  `parishkit`'s place, but the owner and mode check passes only a
  directory of root's alone, and no other account can move one of those
  into `/var/log` from elsewhere (moving a directory to another parent
  needs write permission on it), so a log line can land only inside
  `/var/log` (in systemd's `private`, say), never in a configuration
  directory, and only in a file of the log's name already root's alone:
  another service's file there is refused, never re-owned.
- **Publishing without replacing:** `link` of an open file to a name
  that must not exist (a backup's), refusing whatever is there, in a
  directory open at a descriptor (`Durable.link_new`, which takes the
  first of a list of names that is free and checks the name it made is
  the file held).
- **A root copy of an open file:** a new file of root's, 0600, in a
  directory open at a descriptor, with no name or, where `O_TMPFILE`
  cannot be used, at a name the caller chose (`Durable.make_private_at`);
  at most a given number of bytes copied into it from another descriptor
  within a limit (`Durable.copy_open`); and its bytes read back
  (`Durable.pread`). The backup publishes such a copy, never the image's
  user's file ([Backup and restore](#backup-and-restore)).
- **A tree removed** (R-PROC-11): `Durable.remove_tree_at` removes
  whatever is at a name in a directory open at a descriptor, a
  directory emptied first, through descriptors alone: each name looked
  at as itself (`fs_stat_at`), a directory opened with no link followed
  and listed through its descriptor, so a link is removed, never what
  it reaches. Each directory is bound to its device and inode as first
  looked at: the descriptor opened, and the name just before its
  `rmdir`, must still be it (and the top the one a caller expects), or
  it stops (`durable.Replaced`) with nothing more touched, so nothing
  swapped or mounted in meanwhile is entered or removed. It stops
  (`durable.NotRemoved`) before removing more at a directory on another
  filesystem (as `rm --one-file-system`), or past 10,000 names, counted
  as each directory is listed, or 16 levels; the bounds cap the work
  done, so a tree past them is left partly removed. Two residuals are
  accepted. One directory's listing is read whole before the bound on
  names applies. And the identity check before an `rmdir` and the
  `rmdir` are two operations, so a directory swapped in between them is
  removed; that needs write access to root's own 0700 working directory
  in `/run`, so only root can do it, and root can do anything already;
  and `rmdir` removes only an empty directory, so the worst is root
  losing an empty directory root put there. A
  signal stops it between names (in cleanup, never). The installer's
  working directory, in `/run`, is its one tree so far.
- **Transactions:** the snapshot's making and the rollback copy's staging are
  written as explicit sequences of the steps above (R-DUR-7, R-DUR-8), so
  the order is in one place and its tests read like the requirement.

### The power-cut model

The fake host's filesystem keeps what is on the disk apart from what is
only in memory, by these rules, which the tests of the model itself check:

- Each directory has its own ordered list of namespace operations
  (create, rename, link, unlink) not yet flushed. At a power cut, each
  directory independently keeps some in-order prefix of its list (none,
  some or all), whatever the other directories keep.
- Flushing a directory makes every namespace operation in it so far
  durable.
- A file's content is durable once the file is flushed. A file whose
  content was not flushed comes back as its old content, its new content,
  cut short (empty included), or at its new size with any prefix written
  and the rest zeros (all zeros included: the size was committed but no
  data). Content flushed before an append is never lost: an append comes
  back cut short or zero-filled only past it.
- A region not yet written reads as zeros, never as another file's old
  blocks, as on ext4 with `data=ordered` (its default) or XFS; the model
  assumes one of those.
- A file's or directory's owner and mode are durable once it is flushed.
  Until then they come back as they were, as they were set, or in the
  state between (the new owner with the old mode, since the owner is set
  first).

A test can cut the power at any operation and see what a reboot would
find, in every combination the rules allow. This is how the
directory-flush requirements (R-DUR-7, R-DUR-8) are tested, which the bash
tests could not do.

### State files

Sync's state on the host is in `/var/lib/parishkit-sync/`, each file written
by the atomic write above. `state.json`, `changing` and the files beside them
(`answers.json`, `policy.json` and the rest of `layout.StateFiles`) are the
[shared tools'](../../host-tooling/spec.md#host-state-and-locks), and only
they write them; `hold`, `pending`, `host-files.json` and `event.json` (the
event that a one-off gives to
[`host-event`](../deployment/spec.md#the-images-commands-for-the-host)) are
Sync's own. Each is read only as a regular file with one name, root's, not
writable by others, at most 64 KiB and ending in a newline; an empty or
cut-short one is damaged, never "none" (R-DUR-3). The hold is never read.
What Sync's own tools check of them is defined here, and `state.py` follows
this text.
[Why Python](#why-python) says "The bash branch
(`pr/sync-install-script`, never merged) is the reference for
behaviour"; it is not a reference for these forms. As it never merged,
no release shipped its files, and none of its forms is read. A host
installed from that branch is not upgradeable in place and needs a fresh
install.

- **`state.json`** (R-REF-1) is a JSON object in UTF-8, each field at most
  once, with no NaN or infinity. It must have `release` (`sync-vX.Y.Z`),
  `version` (`X.Y.Z`, each part at most nine digits, so a damaged
  file's longer one is refused here, never compared as a number;
  `release` is `sync-v` and it) and `sync_image` (an image by digest,
  `REGISTRY/NAME[:TAG]@sha256:HEX`: the registry in lowercase DNS labels
  with a dot or a port, or `localhost`; the name one or more lowercase
  components, none empty; an optional tag,
  `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`; and 64 lowercase hexadecimal
  digits). It may have `caddy_image` (by
  digest, in the same form: `deploy/sync/caddy-image` names Caddy by a
  tag and a digest, and the image's label and `release.json` carry it as
  it is). Any other field is accepted unchecked: the shared tools' own
  (`updater`), and a newer release's, whose file so stays
  readable by the release a rollback goes back to.
- **`changing`**, the record of an unfinished update (R-DUR-14), is in the
  shared tools' form (`statefiles.read_changing` checks it).
  Only an update writes one: it always names the release it goes from, and
  it covers the update's own rollback too.
- **A first install** has no such record. What marks it unfinished is
  `install` in `answers.json`, which the shared installer writes at its first
  change, before the hold, and takes out once `state.json` is written
  (`state.began`). With `state.json` missing, answers that cannot be read
  are refused, since nothing then says whether the installation finished.
- **The hold** (`hold`, R-DUR-16) holds a line saying why, but only its
  presence counts: anything at its name, a link or a directory included,
  keeps Sync from starting.
- **`pending`** (R-DUR-19) is ASCII text, one item a line, each line
  ending in a newline, written in the order they are done:
  `daemon-reload`, then `restart`, each at most once (read in either
  order, as the two together are everything pending either way). A list
  with no items is never written (the file is removed instead), so an
  empty file, like one with an unknown or repeated item or one that
  cannot be read, means everything is pending.

- **`rollback/going-back.json`** says that a person had Sync go back. The
  updater's `--go-back`, a mode of it and no tool of its own (*decided
  2027-01-02, the Administrator*), writes it (14.5b), and until the release that runs
  then is recorded, `state.json` still names the newer one. The host command is the
  older release's by then, and would start the newer release's image on the older
  database. So every release's host command reads three fields of it, from the
  first release on; any other field is accepted:
  - `format`: 1;
  - `to_release`: the release that Sync goes back to, as in `state.json`;
  - `step`: `copied` while only the backup's copy is made and Sync runs on, `begun`
    from before the database is changed, and `ended` once that release runs.

  The updater removes the file once what runs is recorded. **What every later
  updater has to keep,** since the release that reads the file may be the first:
  - `format` stays 1, and `step` is never another than these three. Anything new
    goes into a field of its own, which an older release passes over;
  - at `begun`, and at `ended` while what runs is not recorded, an update and
    `--resume` refuse, and name `--go-back` or `--record-running`. They may remove
    the file only at `copied`, or once what runs is recorded, and do that before
    they change anything;
  - from `copied`, `--go-back` asks again before it goes on. With "no" it removes
    the file and names the installer: a repair that was cut beside such a file
    leaves Sync held, and nobody may have to go back to an older release to end that;
  - `--go-back` also goes on from `ended` while Sync is held, down or not healthy, as
    a cut may leave it. It then starts again what Sync went back to, and does not
    touch the database.

  While it is not finished or not recorded, the host command and the installer
  refuse, in the same words (`state.going_back`). Only beside a failed update's
  record does the shared installer speak first, and name `--resume` or
  `--record-running`. A repair would lift the hold, and Sync would run on a backup
  whose going back was cut; `--go-back` would later put that backup over all that came
  since. And `state.json` names the newer release, whose files the repair would put
  over the older one's database.
- **`host-files.json`**, the record of what Sync installed from a release
  ([Host files](#host-files)), is a JSON object, each field at most once:
  - `files`, an object: each installed file's absolute path, and a list of one
    or more sha256s (64 lowercase hexadecimal digits) of what Sync put there.
    There are two only while a change is being made, or after one was cut
    short: the content from before it, and the new;
  - `subnets`, a list of networks: the subnet that Sync wrote into `sync.yaml`'s
    `trusted_proxies`, with the one before it in the same way;
  - `hosts`, a list of names: the one that Sync wrote as the portal's into
    `sync.yaml`'s `allowed_hosts`, with the one before it in the same way ([The
    keyring and the settings](#the-keyring-and-the-settings)). Missing means none:
    the files are recorded first.

  After a rollback an older release's updater reads what a newer one wrote. So
  the first two fields are always there, and all three keep their meaning. A
  reader ignores a field that it does not know, and writes it back as it found
  it. A path that it does not know as a host file's (`hostfiles` knows the
  units' pattern in `/etc/containers/systemd/`, the Caddyfile and the host
  command) it leaves on the host and in the record. A missing record is an
  empty one: a first install. A damaged one, which is read but is not in this
  form, never fails a run: it counts as empty, the run says so, and it is
  written again for what is then installed. One that the system cannot read
  (`EIO`, `EACCES`) is not damaged: the run refuses before it changes
  anything, and the next tries again, since a passing fault would otherwise
  leave a dropped unit for good.

A writer reads back what it would write as the readers do, so nothing is
written that a later run would refuse.

### Host files

A release's host files are its units, the Caddyfile and the host command.
`hostfiles` takes them out of the verified image and installs them (task 12.2).

**Before the host changes.** Each image is pulled by digest if it is not there,
and looked at once: its architecture, Sync's version, and the Caddy image that
Sync's names, tag and digest, are the verified record's. The files are copied out
of a container with a fixed name of its own, `parishkit-sync-extract`, that is
created and never started. What came out is untrusted: each name is a unit's, the
Caddyfile's or the host command's; each is a regular file with one name, root's,
writable by nobody else; each unit and the Caddyfile hold at most 64 KiB, the
host command 4 MiB, and there are at most 32 files of 6 MiB in all. Then the
placeholders are filled in, every container's image is one of the release's two
by digest, and Podman's quadlet generator tries the units (`--dryrun`).

*Settled by the project manager, 2027-01-01:* the dry run is judged by its exit
status and by the services that it printed, one for each unit. Its status is 1 for
a unit that it cannot turn into a service (an unknown key, no image), but a file
that it passes over costs none. Its other words are not read, since a later
Podman may say more. One dependence on its words stays: a service is known by its
line `---NAME.service---`, as Podman 4.9.3, the oldest that Sync takes
(`needs`), prints it. A later Podman that words that line in another way would
have every release refused, good ones too. That happens before any change, so Sync
runs on, and the refusal names it as a possible cause. The Podman job finds it
on the version that Ubuntu ships.

**The order of the writes.** If a unit or the Caddyfile changes, the caller has
placed the hold and stopped Sync. Each write is flushed before the next:

| Step | After a cut here |
| --- | --- |
| 1. `pending`, with what it already held | The old files; a reload and a restart that do no harm |
| 2. The services of dropped units are stopped | The same |
| 3. `host-files.json`, the old and the new files together | The same |
| 4. Each file that differs, one by one | Each file is whole, old or new; `pending` says what is owed |
| 5. The dropped units are removed | The same |
| 6. `daemon-reload`, and its item cleared | Reloaded again |
| 7. `host-files.json`, the new files alone | The next run writes it |

Whatever the cut, the next run compares again and ends the work, for the same
release or for the one before. A stop that fails, or that hangs until its limit,
ends the run at step 2, with every file as it was: so going back has only the
reload to do. Nothing that differs means no stop and no write of a file. Two
things are then done all the same, without a stop: a record that is damaged, lost
or behind is written, or a unit that the next release drops would stay for good;
and a `daemon-reload` that is still pending is made and cleared, as after an
update that failed at step 2 and went back, or the host command would refuse for
good. `restart` is cleared by whoever starts Sync.

**What is removed and what is replaced** (*settled by the project manager,
2027-01-01*):

- Only a unit that `host-files.json` names is removed, never one found by the
  units' pattern. One of that pattern that the record does not name is left, and
  named by each run that has anything to install, as every update has; it never
  fails one, which would fail every later update. So is every unit while the
  record is damaged.
- A file of the release's replaces what is at its name. If that is not what the
  record says Sync put there, somebody changed it on the server, and the run
  says which file, before it replaces it. No copy is kept.
- **To change a unit, use a systemd drop-in** for its service, such as
  `/etc/systemd/system/parishkit-sync.service.d/10-local.conf`. The tools never
  write or remove one. It changes the service, not the container: Podman reads
  drop-ins of a unit's own from version 5 only, and Ubuntu 24.04 has 4.9. A
  directory such as `parishkit-sync.container.d` is left alone too.

**`sync.yaml`** is no host file: `setup` makes it, and from then on its content
is the administrator's, but for the portal's name, which only the installer changes
([The keyring and the settings](#the-keyring-and-the-settings)). Each run changes one
value in it, before Sync starts: the subnet of Podman's network in `trusted_proxies`
(R-OTH-18).

- **The network** must have one IPv4 subnet and no other, and since Sync believes
  whoever is in it about a visitor's address, a private one (in `10.0.0.0/8`,
  `172.16.0.0/12` or `192.168.0.0/16`) of at most a `/16`. Podman hands out `/24`s
  from `10.89.0.0` up, and its own first network is a `/16`; a server whose
  `containers.conf` names other private pools works too.
- **Which entry is Sync's** is what `subnets` says, and that one is replaced. An
  empty list, as `setup` writes it, is filled. Every other entry is the
  administrator's and stays. A run that changes the list, or finds the current
  subnet there though the record does not name it, also names every other entry
  that it leaves trusted.
- **Without Sync's entry** the list may still have a wider one that holds the
  whole current subnet, as when an administrator wrote `10.89.0.0/16` for
  `10.89.0.0/24`. Sync trusts whatever address is in any entry, so that works:
  each run names it and changes nothing, nor the record. If no entry holds the
  subnet, the run refuses, also for an only entry, and the advice is to add the
  subnet and to take out any earlier one. That happens when the network was made
  again after the record was lost or after somebody edited Sync's entry, or when
  somebody took the entry out.
- **Asked first.** A run that is to stop Sync makes the same decision (`edited`,
  which only looks) before it stops anything, so such a file refuses the run with
  Sync still running.
- **The form.** The value must be there once, as a list on one line; every other
  byte stays.
- **The check.** Before the new file is put in place, Sync's own image reads the
  old and the new one
  ([`bootstrap`](../deployment/spec.md#the-images-commands-for-the-host)), and
  every other value must be the same in both. The host's Python has no YAML reader
  of its own. Only the image's own status 1 means that it refuses the file; any
  other failure is said to be Podman's, and to say nothing of the file.
- **The writes.** `subnets`, `pending` and the file, in that order. The file is
  read once more just before its own write, and the run refuses if somebody saved
  it in the meantime. A record that is damaged or missing by now is refused too:
  `install` has just written it, and to write it here would make it a good one
  that names no file.
- **Mode and owner.** It is root's, 0644: Sync's container, which is not root, must
  read it, and only root may change what Sync trusts (R-OTH-10). It holds no
  secret. A repair puts a mode or group that only keeps Sync from reading it right,
  before it has the image read the file, and says so (`readable_yaml`). A file of
  another account's, or one that others may change, is refused with the exact
  commands, since somebody must look at what is in it first.
- **Changed by hand.** No tool can tell whether a Sync that runs has read the file
  since. So each advice to change it ends with the command that restarts Sync
  (`RESTART`).

## Locks

`locks` takes the deployment lock (`/run/parishkit-sync-install.lock`),
the intent lock (`/run/parishkit-sync-install.intent`) and the
host-command lock (`/run/parishkit-sync-command.lock`) with `fcntl.flock`,
through `durable`. A lock file is opened without following links,
created root's 0600, checked after opening (a regular file with one name,
root's, mode 0600, or refused) and never deleted, not even one whose
creation failed halfway, since another run may already hold it. One
that is root's, with one name and no permissions at all is another run's,
half made (killed, or still busy, between its create and its `chmod`):
only root makes files in `/run`, so the run that meets it gives it its
mode rather than refusing, and no half-made file blocks later runs. Lock
files live on `/run`, a tmpfs a reboot empties: nothing in them is
flushed, none is written atomically (only the host-command lock's file
holds anything, a note written in place), so none is in `paths`' table
of files written atomically. A take's only answers are "taken" and "held by
another"; anything else, a failed open included, means the lock's state
is unknown, which is never taken for either (R-LCK-7).

The installer (and the updater) takes the intent lock first, then the
deployment lock, both exclusively. It keeps trying the intent lock for a
few seconds, since a host command's probe holds it for a moment; still
held, another installer runs and it refuses, saying how to find it
(`fuser -v` on the lock, R-LCK-2). While the deployment lock is held, a
host command still runs (or a holder a killed run left is still ending:
a killed host command's, installer's or update's): it waits a bounded
time, saying it waits for any of them, then refuses with nothing
changed, naming them all (R-LCK-3).
Waits are polled, bounded and interruptible: a signal ends one at once,
as it stops a call. A host command never waits
(R-LCK-5): it takes the host-command lock exclusively, probes the intent
lock (shared, let go at once) and takes the deployment lock shared, and
refuses at once if any is held. One host command runs at a time
(R-LCK-16): each writes a short note (its name and process) into the
host-command lock's file once it holds it, and a second names the first
from it. A killed host command's held call keeps the host-command lock
through its holder, as it keeps the deployment lock; so any one-off
container found while none runs is a leftover of a killed one. `flock`
converts a lock (shared to exclusive) by dropping it first, so a
conversion that fails leaves none; `locks` never converts one, since
each take opens the file anew.

## The host command

The host command (`command`, the zipapp's entry point) runs one Sync
command in a one-off container of the installed image. Before anything
else its entry point puts `/dev/null` on any of descriptors 0 to 2 that
is closed, since a held call needs the tool's descriptor 2 and a closed
one would take the first file the tool opens. Arguments starting with
`hold` make it a lock holder (`locks.Holder`), with the environment it was
started with and its messages written to `syscalls.REPORT`. Its launcher
is the host's `/usr/bin/python3 -IS` and the zipapp's own path, so a
holder's environment (its program's) cannot change how it starts. That
path is `sys.argv[0]`, the file the kernel ran, resolved once at start-up
to an absolute path with no link in it, so neither a later change of
directory nor a link pointed elsewhere changes which file the holder
runs.

Holder mode is reachable by anyone who may run the host command, as
root: a sudoers rule that allows only `parishkit-sync` (a natural way to
delegate Sync's commands) would otherwise let `sudo parishkit-sync hold
x 60 1 /bin/sh` run anything. So before it starts anything (no handler,
no stream, no program) it checks, and refuses on standard error with
the usage status (2), nothing run:

- **Its locks**, the defence (`locks.check_inherited`): descriptor 3
  must hold the deployment lock, shared, and descriptor 4 the
  host-command lock, exclusively, as a host command's spawn passes them
  (`command.INHERITED`). Each must be the very file at its path in
  `paths` (the same device and inode as the path's `lstat`, no link
  followed), a lock file as the tools make one (regular, one name,
  root's, 0600), and locked by `flock` through that descriptor's own
  open file description, in that mode and no other. That last is read
  from `/proc/self/fdinfo/N`, whose `lock:` lines are the locks that one
  open file description owns: a probe with `flock` itself would be
  unsound (on a free lock it takes it, on one another process holds
  shared it joins it), and reading changes nothing.
- **Its program** must be one its tool names (`command.PROGRAMS`:
  `/usr/bin/podman` alone, never widened by another tool's), and its call exactly one the flow holds (`command.flow_holds`): `oneoff.removal`'s
  `rm --force` of one one-off by its name, a one-off's `run` that
  starts with what the flow's own builder (`command.command_call`) writes
  for the one-off it names, the installed image and one of the commands
  below but `backup`, followed only by Sync's own arguments, which go to
  Sync inside the one-off, never to Podman, or a backup's one-off,
  exactly as `backup.backup_call` writes it for the one-off it names, the
  installed image and that one-off's own working directory, with no
  other argument (see [Backup and restore](#backup-and-restore)). So its name is a one-off's; it has
  `oneoff.run_call`'s required and hardening flags, in that order;
  Sync's network (`none` for `create-key`); Sync's mounts, the keyring
  read-write only for a key command; `--interactive --tty`, together, only
  for a command that prompts; no other option; and the image is
  `state.json`'s `sync_image`, by digest. Holder mode reads that file as
  the host command does (`state.read_state`), which changes nothing; the
  deployment lock it has proved it holds keeps the installer from
  changing it meanwhile, and a file that cannot be read refuses any
  `run`. Its arguments must be a holder's (`locks.holder_call`). These
  bound what a holder mode runs even past the first check (defence in
  depth): at worst, one of Sync's commands in a hardened one-off of the
  installed image, which the host command runs for any caller anyway, or
  the removal of a one-off.

The check rests on one assumption: `sudo` closes every descriptor from 3
up before it runs a command (its `closefrom`, 3 by default), so a caller
who may only run the host command through `sudo` cannot pass it a
descriptor at all, still less one holding these locks, which only root
can open. That is the boundary: a caller who can pass descriptors to it
(a sudoers rule with `closefrom_override`, or a root shell) is root
already, and gains nothing. Decided: the holder's parent is not checked
as well. It is the host's Python (`/proc/PPID/exe` is `/usr/bin/python3`,
shared by every Python program), its command line is its own to write,
and when the tool is killed the holder's parent changes; the locks are
the positive proof.

It runs only the Sync commands the deployment spec lists (`setup`,
`recover`, `create-key`, `rotate-key`, `delete-key`, `migrate`, and
`backup`, which has its own flow): any other name is a usage mistake,
refused before any lock, log line or Podman call, as a defence in depth
for a command run as root.

Sync's own arguments never choose Sync's code. Django reads `--settings`
and `--pythonpath` (a settings module, and a directory put first on
`sys.path`) from any command's arguments, so a caller allowed only to
run the host command could otherwise import its own code beside a
read-write keyring. So `parishkit-sync` itself, in the image
(`cli.run_command`), runs each Django command with its settings module
fixed and parses no global option: the command's own parser reads the
arguments, and either option, in any spelling that parser accepts (the
`=` and space forms, abbreviations, an empty value), refuses the command
with status 2 before it runs. That one chokepoint covers every caller
(the host command, the installer's one-offs, the smoke test), and the
host command does not parse Sync's arguments. Django's other common
options (`--verbosity`, `--traceback`, `--no-color`, `--force-color`,
`--skip-checks`) choose no code and still pass.

A run takes its locks (R-LCK-5, R-LCK-16; a refusal because a killed run's
call still holds one says how long that can last), then checks, in order: an
install, a repair or an update that has not finished (`state.unfinished`,
R-REF-11), `state.json` as the installer
reads it (R-REF-1, R-REF-2; with no installation it refuses), any one-off
(`podman ps --all` filtered on the one-offs' prefix, R-LCK-12, R-LCK-16:
any found is a leftover, told of as the installer tells it, and never removed), and
then its own name, `parishkit-sync-run-PID-TOKEN` with a 16-hexadecimal
token (`podman container exists`, R-OTH-1). The lookups are not held;
the one-off and its removal are (R-LCK-8). Podman's "absent" answers are
1 for `container exists` and for `rm --force`; anything else but 0
refuses (R-REF-10).

The one-off runs the installed digest (R-OTH-7) with the smoke test's
hardening (R-OTH-4), on Sync's network (`create-key`: none), with the
data and static volumes, `sync.yaml` read-only, and the keyring
(`/etc/parishkit-sync/keys`) mounted at its own path and passed as
`--keyring-dir`, read-write for the key commands only. A backup's and a
restore's one-offs are the exceptions: they mount no keyring and no
static volume (see [Backup and restore](#backup-and-restore)). `rotate-key` and
`delete-key`, which ask the administrator to confirm, are terminal calls
(R-PROC-7); every other command's output is read back once it ends and
passed to the terminal as it is, never to the install log (R-OTH-3). The
command's status is the run's. After any end but a clean one the one-off
is removed by its exact name, and a removal that fails is said, naming it
(R-PROC-10). One exception: when Podman refuses the start because a
container took the one-off's name after the run looked for it (status
125, in Podman's words for a name in use), the run made no container and
that one is another's, so it is left as it is, and said so (R-OTH-1). A
terminal call's output is the terminal's, so for one the run cannot tell,
and removes by name as after any other end. The run writes its messages to the install log too; when it
cannot open the log, every message counts as one the log failed to take.
After cleanup those are said again on standard error, saying the log is
incomplete, with the exit status unchanged; a log that cannot be closed
is said there too, the status unchanged. An interrupt exits with 128
plus the signal; a call that could not be watched, or a group that would
not empty, with 1 (R-PROC-19); a call stopped for its output (R-PROC-22)
with 1. Anything else that fails (a program that cannot be started, its
output file that cannot be made or read back) is said, naming the step
it stopped, so it reaches the install log, and the run exits with 1 once
cleanup has run.

## The hooks' calls

Every call that Sync's installer and updater hooks hold is in one table,
`calls.CALLS`, each with its whole argument list. (The installer's `setup` has three
small tables more, `install_server.CALLS`, `install_config.CALLS` and
`install_setup.CALLS`, which the updater's holder does not take. The installer's
takes all four: `install_setup.holds`.) A value that varies has a form of its own
(`calls.FIELDS`): a one-off's name, Sync's image by digest,
either image of a release by digest (Sync's or Caddy's, each from its one
repository), and the reason for maintenance, in printable ASCII and not
starting with a hyphen. A call is given exactly the values it has. The
hooks write a call with `calls.argv`, and the lock holder accepts
one with `calls.holds`, both from the table, so neither can know a call that
the other does not: no other Podman command, option or image gets through.
Each later task adds the calls of its hooks there. A held call has no terminal
and no input, so none may ask a question, also not the second time: the image's
smoke test takes what it asks the image from the table (`calls.inside`), and
runs what fills a volume twice. The host command's holder keeps its own,
narrower check (`command.flow_holds`).

- **In the container,** `podman exec parishkit-sync` runs the
  [image's commands](../deployment/spec.md#the-images-commands-for-the-host)
  as the image's user.
- **One-offs** (`calls.OneOffs`) are hardened and mounted as the smoke test
  runs them, with no network and no keyring. Each is named by its number in
  the run and the run's ID (R-OTH-1): a run's hooks share one count, which
  starts again in the updater that a run is handed over to. One that
  did not end with 0 is removed by its exact name (R-PROC-10), and a removal
  that fails is said, with the command that does it. A name that is taken is
  a container that this call did not make: it is left, and the hook fails.
  After a signal nothing more is started; the next run looks for one-offs
  before it changes anything.
- **A one-off that reads a file** (`host-event`): a held call has no input, so
  `bash` opens the file and becomes Podman (`oneoff.READ`). The run-time check
  reads the Podman call inside, and refuses any other use of bash but the
  quadlet generator's dry run and the calls below.
- **Several services at once.** `systemctl --no-block start`, `stop` or
  `reset-failed`, and which of them are not active, run through `bash` with the
  services in one argument, which the shell splits. So the table and the
  run-time check both take only names of the form of Sync's own units there, at
  most 32 (`oneoff.SERVICES`).
- **The waits** (`oneoff.WAITS`) are `bash` loops that ask, and sleep for 2 s
  while the answer is "not yet" ([How the hooks
  wait](../deployment/tasks.md#how-the-hooks-wait)). Each looks at all its
  services each time round and ends with 0 only if one look found every one
  right. A job of systemd's for a service, queued or running, is always "not
  yet": what systemd says of the service until then, its count of restarts
  included, is from before. No answer fails the wait. What it waited for is
  its output, so a wait that passes its limit names it:
  - `idle`: no job;
  - `clear`: no service that is inactive or failed has a container with a process.
    One that is up, or that systemd is about to start again, is right as it is;
  - `down`: inactive or failed, and no container of its name has a process
    (running, paused or stopping), since one may outlive its service. Podman is
    asked with `--sync`, so that it looks again at a state that it saved. A
    container that is still there at the limit, its service down, is named with
    the command that removes it;
  - `up`: active; a service that systemd restarted since the start has failed;
  - `healthy`: as `up`, with the hold gone and Podman calling the container
    `healthy`. `starting` is "not yet", and anything else has failed.

## Holding, stopping and starting Sync

`units` is the one way that the hooks do it (R-DUR-4, 6, 16, 17, R-PROC-20).
Each line is done, and flushed where it writes, before the next:

1. **`hold_and_stop`:** systemd has no job for Sync's container units, at most
   60 s; none of them that is down has a container that runs on, at most 60 s
   more; the hold is written and flushed, also over an earlier run's; they are
   stopped, and the wait for `down` ends. A container that outlived its service
   would fail that last wait, with Sync held. So it is refused before, with
   nothing changed and the command that removes it. **Going back**
   (`going_back`) it looks for neither, but holds and stops at once: the start
   that failed may have left Caddy's start job running, for up to 300 s, and a
   stop cancels it. Sync must not start there, so the hold comes first, and it is
   the wait for `down` that finds such a container and fails.
2. The caller changes files and the database.
3. **`network`:** refused without the hold, and until Sync is down. A
   `daemon-reload` that is owed is made. The network's service is then
   restarted, never started: systemd calls it active once it has made the network,
   also if somebody removed the network since, and a start would do nothing. A
   restart would restart the containers that need it, so they must be down. The
   caller then has `hostfiles.trusted_proxies` read the subnet.
4. **`start`:** a reload still owed is made; `restart` joins `pending`; the
   R-DUR-6 set is flushed (with the `changing` record, `state.json` or the
   saved answers, whichever there is: they say which release this is); the hold
   is lifted; `systemctl reset-failed` clears the units' counts of restarts,
   its own status ignored; they are started; the wait for `healthy` ends; and
   `restart` is cleared. systemd clears such a count by itself only at the first
   start after a stop that found the unit running. Without the reset, a good
   release after one in a crash loop, or a Sync that crashed once last week and
   runs well, would be called failed.

**A cut**, be it a kill, a power cut or a failure, leaves:

| Cut | The host | After a boot |
|---|---|---|
| before the hold is on the disk | Sync runs as it did | the same |
| from the hold until it is lifted | held; the stop may still be going on, and until it a crash loop goes on | nothing of Sync's runs |
| from there until the units are started | down, with no hold; `restart` is pending | Sync starts, with files and a database that belong together |
| until `restart` is cleared | starting or running; `restart` is pending | the same |

The third is right for a first install too, where no older release exists: its
files and its database are the only ones there, and the mark in `answers.json`
still says that it has not finished. In each, the next run does the whole
sequence again.

**Every installed container unit** is stopped and started, not the pair by name,
so that one which a later release adds cannot be forgotten. That takes in a unit
with a name of this form that Sync did not install (neither `paths.UNITS` nor
`host-files.json` names it), since it may use Sync's data. If it does not stop,
the stop fails before any file or the database is changed, and Sync stays held;
the words name it. If it does not start, a line says so and nothing fails. Sync
cannot give it the hold's condition, so a boot during a change may start it.

**What a held host is told** is `state.unfinished`'s to say, for the hooks and
the host command alike, by what is there, the first that applies:

| There | What ends it |
|---|---|
| `state.json` lost or damaged, or a damaged `changing` record | Help: R-REF-2, R-REF-3 |
| a first install's mark, and no `state.json` | Run the installer again |
| `going-back.json` damaged | Help, and that file stays where it is |
| a `changing` record that is not marked failed | The updater's next run, or now `sudo parishkit-sync-update --now --to` the release that `state.json` names |
| `going-back.json` that says `begun`, or `copied` with Sync held | `sudo parishkit-sync-update --go-back` |
| the same that says `ended`, while `state.json` names another release, or beside the record of the failed update that was undone | `sudo parishkit-sync-update --record-running`; with Sync held, which that refuses, `--go-back` |
| a `changing` record marked failed, whose new release `state.json` does not name | `sudo parishkit-sync-update --resume` |
| one whose new release `state.json` names already | As for one that is not marked failed |
| the hold, or a pending list | The installer of the release that `state.json` names |
| the same, with an `answers.json` that is lost, or that the installer would refuse (`questions.load`) | A copy of that file put back, and then that installer, which refuses without it; with no copy, help |

The `changing` record comes before the hold and the pending list because an
update starts its new release before `state.json` names it: killed there, it
may leave neither. During an update, a hook that fails says only what failed,
because the updater goes on to undo the change, and then says what to do.

**A tool that is killed** leaves its call, which holds the locks until it ends:
for at most 16 minutes if it waits for Sync to start, and 61 if it pulls an
image (`oneoff.minutes`: the limit and the grace). The host command's refusal
says so, and `start` says it before it waits. The shared tools' own refusals do
not yet say how long (the deployment plan's task 12.3).

## The installer

Sync's installer, `parishkit-sync-install`, is the
[shared one](../../host-tooling/spec.md#the-install-sequence) with Sync's hooks.
`installer` declares it (`INSTALL`) and is its entry point. Its zipapp carries
nothing of the updater's engine: the updater that it installs is the release's own
file, and the timer's units are in `needs`. No release publishes it yet (task 15.2).

**The check of every call** (`installer.check`) refuses what the tables do not have:

- A call that is not held is the shared installer's own, or a lookup in the row of
  one of the hooks (`installer.LOOKS`). A name that is looked up must be one. Nearly
  all of the shared ones are lookups. Three change something: a download, only into
  the installer's own work directory; systemd's `daemon-reload`; and the update
  timer, which is turned on.
- Every other call that changes something is held, and is what the lock holder takes
  too: apt's update of its lists; an installation of packages, any of those below and
  `tzdata`, and no other; the firewall rule for ports 80 and 443; or a call of
  `setup`'s four tables.
- Only a change of packages has variables of its own, and only cosign runs through a
  descriptor.

**The packages** are Podman, those of every program that the tools run, and four that
Podman needs for Sync's network and its downloads: `netavark`, `aardvark-dns`,
`iptables` and `ca-certificates`. They are named since recommended packages are not
installed. Ubuntu's `netavark` runs `iptables` for published ports but does not
depend on it.

The first three hooks only look: `host_checks` and
`running_release` (`install_host`), and `questions` (`install_questions`). Their
checks are `preflight`'s. This section holds their rules, and those of the data and
one comparison in `release`; the sections below it hold the others'.

Each check only looks, and refuses with why and, where "put that right" is not
enough, with what to do; the installer adds that nothing
was changed (R-REF-12). What it runs is a lookup, unheld and bounded. The
tests hold every run of the hooks to this (`looked`, in
`tests/sync/host/test_preflight.py`): no program run but the lookups
below, no file written, no descriptor left open. If `ss`, `getent` or
`systemd-detect-virt` is not there, the refusal names its package. A refusal
names at most a few accounts, members or programs, and counts the others, since
the installer cuts each at 1,000 characters, the advice last.

**`host_checks`** makes them in this order. *New* is a server that an installer
never began on, *unfinished* one where a first install was cut short, and
*repair* one with Sync installed.

| Check | New | Unfinished | Repair |
|---|---|---|---|
| 1. Its own directories | yes | yes | yes |
| 2. A lost installation | yes | what a first install never makes | `state.json` by Sync's own rules |
| 3. Going back that is not finished or not recorded | yes | yes | yes |
| 4. A Stewardship site | yes | yes | no |
| 5. One-off containers left | yes | yes | yes |
| 6. systemd's jobs | no | yes | yes |
| `/dev/null`; the account and subordinate IDs; the ports | yes | yes | yes |
| Podman, if it is there already, is new enough | yes | yes | no |
| Not a container; memory | yes | no | no |
| `/etc/fstab` can take a line, if the swapfile needs one | yes | yes | yes |
| Free disk space | yes | yes | yes |

The first six end the checks at the first that refuses, and it is said alone. On
a server whose `state.json` is lost, or that has Stewardship, what the later ones
advise (free port 80, remove that account) would take that down; and while a one-off or
a job runs, what the later ones see may change. All the others are said at once.

**Time.** The hook has the shared installer's 300 s. Each lookup has 15 s, then
2 s to end after TERM and 2 s after KILL, and the wait for systemd's jobs 60 s,
then 10 s each. The most that the calls of a repair, the longest, can take is
289 s, which a test adds up from the calls as they are made.

**`running_release`** is the image of the container `parishkit-sync`, from
`podman ps --sync --format {{.Image}}`, which gives it as the unit names it; the
installer compares it with `state.json`'s. (Podman leaves out a tag beside a
digest. Sync's image never has a tag. Caddy's may, so nothing compares what `ps`
prints for Caddy with a release's name for it.) None runs if Sync is down or held,
which a repair puts right. One that is no released image by its digest is a
failure.

**The summary**, before the confirmation, lists what changes on the server: on an
install the packages, the firewall's ports, the account, the files, the swapfile,
`multipathd`, the units, the command and the updater's timer; on a repair, that
what differs from the release is put back, the account, the directories and the
swapfile too, and that Sync may stop for some minutes, for which it [waits until a
running job has ended](#how-a-repair-waits-for-a-job). An unfinished install always
stops a Sync that runs already, and says the same.
For another name than the saved one, both warn
that the old address stops working, and that the new one must be added at the
sign-in provider first.

A repair's summary also names what the shared steps will change on the server
(`install_questions.server_changes`), each only if they will: the packages that are
missing, by name; the firewall in which ports 80 and 443 are opened; and that the
update timer is turned on, if it is off or systemd does not say. The shared steps
decide this after the confirmation, so their own code is asked before it, with each
change only counted. Two answers are less sure. For `ufw`, its list is read for the
very rule that would be added. `firewalld` has no such lookup, so the line says "if
they are not open there yet". A firewall that cannot be asked refuses here, before
any change, as it would later.

- **Its own directories** (B-18; `preflight.trusted_paths`).
  Before any file of Sync's is read, each directory Sync's files are
  kept in must be one only root can change:
  `/var/lib/parishkit-sync`, `/etc/parishkit-sync`,
  `/etc/containers/systemd`, `/usr/local/sbin`,
  `/usr/local/lib/parishkit-sync` (cosign's) and
  `/var/lib/parishkit-sync/status` (the status file's), each walked from `/`
  (`Durable.walk_trusted`) as far as it exists. A name not there yet
  passes, since every directory above it passed and a first install makes
  the rest itself; anything that exists and fails (another owner, group
  or other write, a link, not a directory) refuses, naming it and what
  was found. The shared installer proves the state directory itself
  before it reads `state.json`.
- **A lost installation** (R-REF-2; `state.lost`): see Sync's own marks, below.
  The advice is only to put `state.json` back from a backup, or to ask for help:
  never to stop or remove anything. On a repair, `state.json` is held to the rules
  of Sync's own tools (`state.installed_state`, R-REF-1), which the shared installer
  does not know: with an image missing or not by its digest, it is refused here.
- **Going back** (R-REF-11; `state.going_back`): `rollback/going-back.json`, as
  under State files. A damaged one is refused too.
- **A Stewardship site** (`preflight.stewardship`), also one that is stopped, when
  its ports are free. The shared platform check knows a site only by its newer tools,
  which one set up by hand does not have. The signs are paths that only Stewardship
  makes (`paths.STEWARDSHIP`): in `/opt/parishkit`, what its provisioning leaves
  (`.stewardship-provisioning.json`, `.stewardship-provisioned.json`), its
  `config/services/compose.json` and its database, `run/persistent/postgresql`; and
  `/etc/parishkit/stewardship-deployment.yaml`. `/opt/parishkit` itself is none, since
  the older command-line tools live there, and Sync may be installed beside them.
  Only whether each is there is looked at; nothing is read. The refusal names what was
  found, says to remove nothing and to use another server, and for a site that was
  taken down for good names the part of Stewardship's take-down guide that deletes its
  data. This check does not stop a repair, since a Sync that is there already must not
  be kept from it. But the shared platform check refuses a repair too, beside the
  newer tools' `/etc/parishkit-stewardship` or `/var/lib/parishkit-stewardship`.
  **What is left:** a stopped site that was set up by hand in another directory than
  `/opt/parishkit` (its `RUNTIME_ROOT`) is found only by its deployment file, if that
  is at the path above. Otherwise Sync is installed beside it. One that runs still
  holds the ports, and is refused for them.
- **One-off containers left** (R-LCK-12; `oneoff.listing`). One whose client was
  killed may still do its work, and write the database. So the advice is to wait
  some minutes and look again. Only one that stays is removed, and not if its
  command says `migrate` or `restore`: to cut that off may leave the database half
  changed, so the administrator is sent for help. The host command says the same,
  from the same function (`oneoff.left`).
- **systemd's jobs** (R-PROC-20): the hooks' own wait
  ([Holding, stopping and starting Sync](#holding-stopping-and-starting-sync)),
  for the service of every unit of Sync's that is installed, at most 60 s. A run
  that was killed can leave a job, which would start or stop Sync in the middle
  of this one.
- **`/dev/null`** (`preflight.null`) must be a device. Every program reads it as its
  input and cosign's output goes there, so a plain file in its place would keep it.
- **The account** (R-REF-14; `preflight.account`). `getent passwd` and
  `getent group`, each for `10001` and for `parishkit-sync`: the uid
  and the gid must be free or `parishkit-sync`'s, and the account, if
  it exists, must have uid 10001 and primary gid 10001, and the group
  gid 10001. A refusal names the name and the numbers found. Status 2
  alone is "no such entry". A timeout or any other status refuses, and
  so does an answer that is not exactly one entry: seven fields for
  `passwd`, four for `group`, decimal IDs, the key asked for at its
  place, nothing after it (R-REF-10). A restore's staged copy is
  readable by gid 10001, so the group a keyed lookup gives must list
  no members: a directory service that does not enumerate (sssd with
  `enumerate = false`, LDAP) answers a keyed lookup alone. And a keyed
  lookup gives only the first entry that matches, so both are checked:
  the keyed entries, and both databases listed whole
  (`preflight.listing`): `getent passwd` and `getent group` with no
  key, each bounded to 15 s and 4 MiB. The accounts must hold no other
  with uid or primary gid 10001, nor `parishkit-sync` twice; the
  groups, of those with gid 10001 or that name, only one,
  `parishkit-sync` with no members. Past either bound the run refuses,
  saying which: the database is too large to check whole, and Sync
  wants a dedicated host, without a large directory service enumerated
  into it. That is accepted for v1. A listed line that is not an entry
  of its database's form (the count of fields, decimal IDs) refuses,
  naming the line's number and what is wrong, never its text, which
  names the host's accounts; nor is getent's output said when a
  listing fails. NIS's compat entries (`+::::::`, `+@group`) are the
  known case: a listed name that starts with `+` or `-` refuses, as
  the entry stands for accounts that cannot be checked (task 15.6
  confirms how a real getent writes them). What is left: a directory
  service that does not enumerate (sssd with `enumerate = false`, LDAP)
  can hide an account or a group from the listings; task 15.6 checks a
  stock host.
- **The subordinate IDs** (R-REF-14; `preflight.subordinate`), with the
  account. A range in `/etc/subuid` or `/etc/subgid` lets its owner
  map those IDs into a user namespace (`newuidmap`), so none may
  contain 10001. Each file is read through `durable`: `/etc` walked
  from `/`, the file opened there with no link followed, a regular
  file, root's and writable by no one else, of at most 1 MiB; a missing
  file passes. Every line must be `NAME:START:COUNT` with decimal
  numbers, a count of at least 1 and an end no larger than 4294967295;
  a blank line is passed over, and the last line may end with a
  newline or not. Any other line refuses, a `#` comment too (it could
  be a range this cannot read), naming the file, the line's number and
  what is wrong, never its text. A range that contains 10001 refuses,
  naming the file, the line and the range, and its owner when that is
  a plain login name.
- **Ports 80 and 443** (B-19, B-15; `preflight.ports`). What listens is asked of
  `ss -Hltnp`, which also names the programs that hold each socket: one on
  port 80 or 443, on any address, takes the port. TCP only: Caddy serves
  HTTP/1.1 and HTTP/2. Any line that is not a listening socket's could be a
  listener that cannot be seen, and refuses, naming the line's number, never
  its text. On an unfinished install and a repair, Sync's own Caddy may hold
  both. So only when a port is taken is Podman asked which process minds the
  container `parishkit-sync-caddy` (`podman container inspect`, its `ConmonPid`).
  That is a `conmon`, and it holds the ports that the container publishes. systemd
  is not asked: once it has given the service up, it names no process, though the
  container may still be there and hold both ports. Where Podman does not surely
  say, and a `conmon` holds a port, the refusal says to run the installer again
  first, since Podman may only have been slow. Then it tells how to see whether it
  is Caddy's (`sudo podman ps`) and how to remove that container. Each
  socket is judged by itself: one that this process does not hold is another
  program's, also while Caddy holds the other port, or the same one on another
  address. (Podman 4.9 holds a port on IPv4 alone, so a web server on IPv6 can run
  beside Caddy.) The refusal names each port and its programs. For a `sshd` or
  `systemd` it says not to just stop it, since it may be the way in.
  What is left: a port redirected by the firewall (DNAT: nftables, or a
  container runtime that publishes ports without a userland proxy) has
  no listener, so it reads as free. That leaves no
  portal silently wrong after an install: before it names the command that
  shows the setup code, the installer checks the portal's health through
  HTTPS, by its name (the deployment spec's
  [Installer](../deployment/spec.md#installer), step 6): a failed check
  refuses, and the command is not named. That check is made from the host itself: a redirect
  that applies only to connections from outside (the firewall's
  prerouting) it cannot see, so task 15.6 checks the setup URL from
  outside the host; on a real install the
  administrator then meets another service, or none, at the setup URL
  in a browser.
- **Podman** (`preflight.podman`): one that is installed already must be
  one that the tools accept (`needs.PROGRAMS`). The installer upgrades none, and
  would otherwise find it only after its first changes.
- **The server** (`preflight.container`, `preflight.memory`). A server that is
  itself a container (`systemd-detect-virt --container`) is refused. So is one
  with less than 400 MiB of memory (`MemTotal` in `/proc/meminfo`), and one with less than
  900 MiB gets a warning. **Proposed, not measured:** the test install of task 15.6
  measures what Sync needs. The figures are under the 512 MB and 1 GB that servers
  are sold with, since the kernel keeps some for itself.
- **What the disk check reads** (B-21). Free space is
  read through the descriptor the trusted walk gave, never a path that
  could be changed after the walk (`Durable.room`, over `fstatvfs`):
  the bytes a writer without root's reserve may use (`f_bavail` blocks
  of `f_frsize` bytes, what `df` shows as available), with the
  descriptor's device (`st_dev`), so that what is to be written can be
  added up for each filesystem. It is a reading, not a reservation. A
  name in a walked-to directory is looked at with no link followed
  (`Durable.stat_at`). The swap in
  use is read from the kernel's table of it, `/proc/swaps`
  (bounded to 64 KiB; `preflight.swaps`), strictly: its
  first line must be exactly the kernel's heading (`Filename`, `Type`,
  `Size`, `Used`, `Priority`, parted by spaces or tabs alone), it must
  end with a line's end, and every other line must be a name,
  `partition` or `file`, a size and what is used as decimals, and a
  priority, a decimal that may be negative (the kernel writes a space,
  a tab, a line's end or a backslash in a name escaped, a space as
  `\040`, so a line has exactly five fields; a name is otherwise any
  bytes, kept as they are and never shown). Any other line, a blank
  one too, refuses, naming the line's number and never its text, as
  does a table past the bound or one that cannot be read. A host with
  `/proc` and swap support (every Ubuntu kernel) always has the table,
  so a missing one is not "no swap" but "cannot tell", which the reader
  reports apart; the check then counts its swapfile, the careful side.
  What is left errs the unsafe way: directories that share space
  under different device numbers (btrfs subvolumes, ZFS datasets or
  LVM thin volumes of one pool, each of which can report the pool's
  free space) are each counted with the whole pool's free space, so
  the check may pass when space is short. Ubuntu's default install is ext4, which has no
  such case.
- **The disk check** (`preflight.disk`, B-21). In the updater the
  shared engine makes this check instead, from [`disk_needs`](#the-updater). Each filesystem
  the run writes to must have, free, the sum of what the run writes
  there and a margin of 512 MiB:
  `need(F) = sum of the terms counted on F + 512 MiB`, and the run
  refuses when `free(F) < need(F)`. The terms, each on the filesystem
  of the directory it is written in:
  - **The images**, 1 GiB, in `/var/lib/containers/storage`: counted
    unless this is a repair, Podman is installed, and
    `podman image exists` answers 0 for every image that `state.json` names (Sync's,
    and Caddy's if named; the first one absent ends the asking). With
    no `state.json` they count with no
    lookup, also where a first install was cut short after it fetched them:
    which they are is known only once the release is, which comes later. The
    refusal then says so. Podman is asked last, once every filesystem has been
    walked to and read, so a host that cannot be read refuses before
    any program is started; and only when the storage's filesystem
    would be short with the images counted.
  - **The swapfile**, 1 GiB, in `/`: counted unless swap of any kind is
    in use, or `/swapfile.parishkit-sync` is already a regular file of
    exactly 1 GiB with every block on the disk. One of another size, or
    with holes (which `swapon` refuses), is made again (R-OTH-14), so it
    counts in full; a link or anything else that is no regular file at
    that name refuses, whether swap is in use or not. A missing table
    of swap cannot tell, so the swapfile counts whatever is at its
    name. This check compares and shows no name in the table: any swap in use
    settles it, so the kernel's escaped form of a name never matters. (`setup`
    looks there for its own file's name alone, which has nothing to escape.)
  - **cosign's download**, 256 MiB (`download.COSIGN_LIMIT`), in
    `/usr/local/lib/parishkit-sync`: counted always. A
    replacement is written beside the cosign there before the rename,
    and only its sha256, checked later, could show that
    the one there is kept, which this check does not read. Where
    `/usr` or `/usr/local` is a filesystem of its own, this term is
    what checks it.

  An installation and a repair replace no release, so they make no snapshot and
  restore nothing. What those need is for the tasks that make them:
  - **The snapshot** ([below](#the-snapshot)), twice the database's size, in
    `/var/lib/parishkit-sync`. Twice, because
    while the snapshot is made two copies are there: a
    one-off writes one as the image's user, and root makes its own
    copy of that beside it, as a backup does
    ([Backup and restore](#backup-and-restore)). The size is the database's and its `-wal`
    file's in the data volume (`preflight.database_size`): the volume's directory is reached by
    the trusted walk, then `_data` is opened and both files looked at
    with no link followed. Only "not there" is not found, and counts
    0; anything there but not as expected (an untrusted directory on
    the way, a link at `_data`, a file that is not regular, any other
    error) refuses.
  - **Going back from an update that fails**, the database's size once more, where the
    database is: the restore may write that much beside it. Its staged copy has the room
    of the snapshot's second copy, which is gone by then.
  - **A rollback's copies** (14.5), the backup's size twice, in
    `/var/lib/parishkit-sync/rollback` and `…/restoring`: the kept copy
    and the copy staged for the restore. The database's own size is
    the snapshot term, which a rollback always counts; it is not added
    again.
  - **A rollback's restore** (14.5), the larger of the backup's size and the
    database's, in the data volume. The restore (`dbcopy.restore`)
    writes the staged copy's pages into the live database itself
    through SQLite's backup API. A backup into a rollback-journal
    database grows the live file to the backup's size and journals
    at most the original pages it overwrites (at most the database's
    size), so the extra room is at most the larger of the two. That
    is neither of the two copies above, so it is a term of its own.

  A term's filesystem is the device (`st_dev`) of the deepest
  directory that exists on the way to its own, reached by the trusted
  walk and read through that descriptor; an untrusted directory on the
  way, or a walk that fails, refuses, naming it. The margin is added once to each filesystem
  with a term, one of 0 bytes included, and always to
  `/var/lib/parishkit-sync`'s, where every run writes `state.json`. A
  filesystem that reports no size (`f_blocks` 0: a tmpfs mounted with
  none, whose free space reads 0 whatever it could hold) cannot be
  checked, so the run refuses, naming it, rather than take 0 for
  "full" or pass it unchecked. The refusal of a short host names every
  short filesystem by the directory its first term's figures were read
  at (one that is there), with what is
  free (rounded down to MiB), each term (rounded up) and the margin,
  and what is needed as the sum of those as shown, so the parts add
  up. On a stock host all
  is on `/`: a first install needs 2.75 GiB.

  What is left, each inside the margin or checked again later.
  A `state.json` without `caddy_image` lets Sync's image alone settle
  "present", so Caddy's (about 50 MB) may be pulled uncounted. Podman's
  storage moved by `storage.conf` is still counted at the stock paths,
  and a database kept elsewhere reads as not found. Free space is a reading,
  not a reservation, and the database may grow before its snapshot is made: the
  snapshot and task 14.5 check again at their point. The image's user owns `_data`,
  and the portal still runs as it until it is stopped, so that account can make the
  database look larger, or absent: the snapshot's check, made after the portal is
  stopped, is the one that holds. `_data` is taken to be on the volume directory's
  filesystem. Podman's pull first writes an image's blobs to `/var/tmp`: where that
  is a filesystem of its own it is not counted, and a pull failing there refuses.
  What `migrate` and apt write is not counted beyond the margin.
- **The portal's DNS name** (B-12, B-20; `preflight.resolves`), the one question
  (`install_questions`), which a repair may answer anew. Its form is
  held to the shared rule, `parishkit.hosttools.names`. It must then
  resolve from this host: `getent ahosts NAME`, bounded as every lookup. Status 0 needs one
  line or more, each exactly an address (one Python's `ipaddress`
  reads, with its scope if it has one), `STREAM`, `DGRAM` or `RAW`,
  and at most a name, the last line ended. Status 2 refuses: for
  `ahosts`, getent gives 2 for a name that does not exist and for a
  resolver that failed alike, so one refusal says both, and nothing
  passes on 2 (R-REF-10). A timeout, any other status or any other
  output refuses as not told. Of what getent wrote, only the addresses are ever
  said, as `ipaddress` writes them and without a scope: the rest is the
  resolver's words. The summary shows them, and asks the administrator to check
  that this is the server's public address. Behind a router or a provider's NAT it
  may differ from the address that the server itself has, which is no fault, and
  the summary says that too. Two kinds pass with a warning (`preflight.reach`). For
  a loopback address, which cloud images give the server's own name: the answer
  came from the server itself, and shows nothing about the public DNS. For a
  private one: visitors from outside cannot use it unless something forwards to
  this server. An IPv4 address mapped into IPv6 is judged as the IPv4 one.

  A name with a dot at its end, or with letters that are not ASCII's, is refused
  with the form to give: without the dot, or its `xn--` form. That form is left out
  for the few letters that Python's older rule (IDNA 2003) may write otherwise (a
  sharp s, a sigma that may end a word, in capitals too, and the joiners).

  On a repair with the name that Sync has already, a lookup that refuses is only a
  warning in the summary: a fault of the DNS must not keep anybody from repairing
  Sync. A new name, or a changed one, must resolve.

  This check catches a typo and a name that does not resolve. It does
  not prove that the name reaches this host: any well-formed address
  passes and none is compared with the host's own (B-20), since a
  host behind NAT has no public address of its own, and cloud images
  map the host's own name to `127.0.1.1`. The HTTPS check (14.3)
  and the check from outside (task 15.6) prove that. What is left: a
  name that resolves only through `/etc/hosts` passes, and the
  refusal says so; `getent ahosts` uses `AI_ADDRCONFIG`, so on an
  IPv6-only host a name with only an A record (or a split-horizon one
  this resolver lacks) gives 2 and refuses (15.6 records it); a name asked
  without a trailing dot is also tried under `resolv.conf`'s search
  domains, so a typo can pass on a host whose search domain answers
  every name. The dot would stop that, but glibc's `files` source then
  no longer answers the name from `/etc/hosts` (`getent ahosts
  localhost.` gave 2 in a container), so the name is asked
  as given and 15.6 checks a search domain.
- **Sync's own marks and leftovers** stay in `state`, for `host_checks`
  (`lost`, R-REF-2) and `setup` (`leftovers`,
  R-DUR-26). A mark is, beside those `state` knows, every entry of
  `/etc/containers/systemd` whose name matches the units' pattern
  (`state.UNIT`, its one definition, which R-OTH-13 uses too), and Sync's
  data volume: its directory, and on a new server with no other mark also
  Podman's own answer, which knows a storage kept elsewhere (B-5). A first install that began (its mark in `answers.json`) makes
  all of these itself, so none then counts; what it never makes (the
  snapshot, anything in `rollback/`, a `changing` or `handoff` record) still
  does.
  The sweep lists and removes by path, so every directory of `paths`'
  table of files written atomically must be one of `paths.OWN_DIRS`,
  which the check above proved root's alone, or one of the two that every
  server has, `/` and `/etc` (`paths.SERVER_DIRS`), which the walks to those go
  through; any other refuses before any listing.
- **Sync's release data** (`release`): cosign's version and its
  sha256 (R-OTH-5), the workflow that signs Sync's releases, and the one
  repository its image may be from (R-OTH-6). Tests hold each to
  `sync-release.yml`. cosign is pinned for amd64 alone until an arm64
  image ships
  ([#2958](https://github.com/epiphany40223/parishkit/issues/2958)).
  It lives at `/usr/local/lib/parishkit-sync/cosign` (7.2-Q5), written
  atomically. Its `HOME` is the working directory's `home`
  (`paths.COSIGN_HOME`, 7.2-Q6), root's and 0700, so every directory
  under the working directory is root's alone and no file of the host's
  is read for cosign's settings.
- **A release published again** (`release.compare`, in `fetch`). On a repair
  each of the release's two images is compared with the one that `state.json`
  has for that very release (7.2-Q16; an older one may lack Caddy's). A
  difference means the release was published again with another image, and
  refuses before anything is pulled, naming both, with no override, pointing
  at the issues page (the release's side is issue
  [#2959](https://github.com/epiphany40223/parishkit/issues/2959)). Beside an
  update that has not finished the shared installer refuses anyway.

The fakes encode what these programs answer, and task 15.6 proves each
on a real Ubuntu 24.04, as it does Podman's: `getent`'s status 2 for a
key not found (`passwd`, `group`), its
listings of every account and group by `getent passwd` and
`getent group` with no key, and how it writes a compat entry;
`getent ahosts` for a name with A and AAAA records
(status 0, the line form, IPv6 lines), for one that does not exist
(status 2, no output), with the resolver down or unreachable (status
2 too, and how long it takes against the 15 s limit, through
systemd-resolved's stub and the stock `hosts:` line), and for the
host's own name through `/etc/hosts` (`127.0.1.1`, status 0);
the lines of `ss -Hltnp`, also for a port that `systemd` or the kernel holds;
`systemd-detect-virt --container`'s status 1 and "none";
the form of `/proc/meminfo`, and of `/proc/swaps` with a swapfile
on, and that ext4 keeps blocks for root (`f_bavail` under `f_bfree`),
read on a second real filesystem too;
`podman image exists`'s 0 and 1, and that stock Ubuntu's
`/var/lib/containers/storage`, its `volumes` and a volume's directory
are root's and writable by no one else, with `_data` the image's
user's; and that Podman's first lookup may make its own storage, which is no
mark of Sync's. The Podman tests prove on their runner that the process which
Podman says minds a container holds its published port, with its service and
without, and that `{{.Image}}` gives `NAME:TAG@sha256:…` as `NAME@sha256:…`.

Tier P proves, in its Ubuntu 24.04 container, `getent`'s two statuses and
both listings, the stock `/etc/subuid` and `/etc/subgid`, and that the real
`/dev/null`, `/proc/meminfo` and `/proc/swaps` are read as `host_checks` reads
them. Its tests of the shared `Host.sockets`, which no check of Sync's uses now,
stay. It proves `fstatvfs`
through a descriptor on `/` and on `/dev/shm`, the tmpfs a container
has, where 8 MiB written is 8 MiB less free (the node requires
`/dev/shm` to be a filesystem of its own with a size, Docker's
default, and fails otherwise, so the proof cannot be lost unseen), and
the real `/proc/swaps` read whole, strictly and bounded, whatever swap
the container shows. It proves the [answer at a
terminal](#processes-and-signals) in a pty: that the reopen writes, that
the question reaches the terminal
and not a standard output that is a pipe, and that a terminal whose
output is stopped (`TCOOFF`, what Ctrl-S does) or that is full refuses
it (`EAGAIN`) at its limit, never shown and nothing left queued (the
full one filled until it takes nothing at all: a part taken is tier
L's); that Ctrl-S before the question and Ctrl-Q
after it show it, a line typed blind meanwhile discarded; and that a
real Ctrl-C with `NOFLSH` set wakes the wait to show it, the tool's
own discard then leaving nothing typed queued. And it proves the real
`getent ahosts`: `localhost`,
answered from `/etc/hosts` with status 0 in the form the check reads, a
loopback address among its lines, and a name under `.invalid`: status
2 and no output, from a resolver that fails (a container with no
network) and from one that says there is no such name (CI's job,
which has one) alike (a public name that resolves is 15.6's). systemctl
needs a running systemd.

### Fetching, and setting Sync up

`install_setup` has the two hooks between the questions and the first start.

**`fetch`** changes nothing that a running Sync uses. It refuses a release that was
published again with another image (above), pulls the release's two images, each only
if it is not there, and holds what each says it is to the verified record (R-OTH-6).
The host files, for the portal's name, and the updater then come out of Sync's image
into the working directory. The shared installer checks the updater once more and
installs it later.

**`setup`** has three parts, in this order:

1. **What only looks.** After [the sweep](#the-server-itself): Podman's data volume,
   the host files, read and checked again from the working directory (two hooks share
   nothing else), the keyring, and `sync.yaml`. Sync's own image reads that file
   whenever it is there, since with a right name and a right subnet nothing else
   would before Sync starts; and if the name changes or the file is missing, it also
   reads the new one. Then comes Sync's network, if Podman has it: that Sync can use
   it, also if `sync.yaml` is missing, and that the file trusts its subnet. Whatever
   can be refused is refused here, and Sync runs on as it did. One thing is written
   here: a mode of `sync.yaml` that keeps Sync from reading it is put right first.
2. **[The server itself](#the-server-itself)**, which a running Sync does not notice.
3. **Behind the hold** (`drain.hold_and_stop`, which first [waits for a running
   job](#how-a-repair-waits-for-a-job)): the keyring, the host files, the
   portal's name. The last needs the record that the second writes.

A first install is always held. **A repair stops Sync only for a reason**, and says
it:

| The reason | |
|---|---|
| An earlier run did not finish | the hold is there, or something is pending |
| The files differ | a unit or the `Caddyfile`. The host command and the record are put right beside a running Sync |
| `sync.yaml` is missing, or the portal's name in it changes | |
| Sync's network has another subnet than `sync.yaml` trusts | the first start writes it (`hostfiles.trusted_proxies`) |
| Sync is down or not healthy | both services active, and Podman calls both containers `healthy`. One that is still starting counts as not healthy |

A systemd or a Podman that does not answer is no reason but a refusal, so that a
passing fault stops no healthy Sync. A network that somebody removed is no reason
either: the containers that run keep theirs, and the next start makes it again.
Without a reason nothing is stopped, and every step that runs goes on.

`setup` ends with Sync held, or never stopped, and has no fields for `state.json`.
It undoes nothing: each part looks at what is there, so the next run finishes what a
cut left. **A cut before the hold** leaves Sync as it was, with its own files; one
after it leaves it held. A test does this at every operation and every call, by a
failure, a signal, a kill and a power cut, for a first install and a repair, and then
lets the next run finish.

### How a repair waits for a job

Before `setup` stops Sync, it waits until no job runs (`drain`), by [the
tables of the deployment
spec](../deployment/spec.md#what-the-updater-does-by-health). While Sync's
maintenance flag is up, its scheduler starts nothing, and a job that has started goes
on to its end. At the limit in Sync's own settings Sync stops it itself, and records it
as interrupted. So:

1. `/health` is asked, and the flag is raised. The reason, which every page shows, says
   how long this waits, by that answer.
2. Held calls follow each other, each of at most 55 s. Each asks every 5 s whether a
   step runs, and ends once none does. If Sync can't say, as while its database fails,
   the call ends after 5 s, and the next one asks again. After each the run judges the
   whole answer. About once a minute it says how long the wait may still take.
3. At 0 Sync is held and stopped at once, a few seconds after the job's end. The flag is
   still up, so no run in line has started in between.
4. Once Sync runs again, `first_start` lowers the flag. The runs in line start then, and
   a job that missed its time is caught up, once at most, [as after any
   stop](../jobs/spec.md#missed-times).

The calls are short because a run that is killed leaves its call, which holds the
server's locks until it ends.

**A known limit:** if the flag has to be raised again late in a very long job, that job
has its whole time again, and `setup` can run out of its own. The repair then fails with
nothing stopped, and the flag may stay up until the next run.

| What happens | The repair |
|---|---|
| Sync is stopped, as systemd says | goes on at once |
| Sync gives no answer for a minute | says that it cannot tell whether a job runs, and goes on: a repair is what such a Sync needs. So also if the flag cannot be raised, as on a full disk |
| A job that could not be stopped; a Sync that has not known for 10 minutes what runs; somebody who lowers the flag; a job that even Sync does not stop at its limit | lowers the flag and refuses, with what to do. Nothing was stopped, and the jobs go on |

**Whose the flag is** decides who lowers it. The reason of a repair has one form
(`drain.MINE`), which the run asks of Sync (`maintenance reason`), wherever
`maintenance_file` in `sync.yaml` has the flag:

| The flag was up before, raised by | This repair |
|---|---|
| A repair that was cut off | takes it over, and lowers it at the end, also if nothing has to stop now. It says so |
| A person, or anything else | waits behind it, and leaves it up, with its reason. It says so before the wait and at the end, with the command that lowers it |
| A person, in the second between `/health` and this repair's own flag | takes that for its own: its reason replaces the person's, and it lowers the flag at the end |
| A person, during the wait, in place of this repair's | leaves it up if it refuses: it reads the reason again before it lowers a flag |
| An update that was cut short | does not begin: its `changing` record refuses the run. Without that record, as anything else; the updater's next firing lowers its own |

**If the run ends while it waits**, Sync goes on with its jobs:

- **Ctrl-C, a lost connection or a stop.** After a signal a hook may start nothing. So
  the waiting call itself lowers the flag, for which it has its grace of 10 s. If the
  flag was just being raised, that may still happen afterwards: the signal ends Podman's
  client, but not the command in the container. So the call then lowers the flag again
  every second, for 7 s. The process tests show it with the real lock holder.
- **A kill, a power cut, or a signal between two calls** leaves the flag up, so Sync
  starts no job. Such a moment is mostly short, as between the job's end and the hold.
  But while Sync gives no answer, it is asked again for up to a minute, by a call that
  lowers nothing. So the terminal promises nothing for Ctrl-C. It says what Sync's pages say
  too: if changes are still paused, run the installer again.
  No timer does it, as one does for an update.

### The server itself

Parts of `setup` change the server beside Sync's own files (`install_server`).
None of them touches anything that runs, so they come before Sync is held or
stopped. Each looks at what is there, never at how far an earlier run got, so each
is safe to repeat, and none is undone when a run fails. In this order:

1. **The sweep** (`hostfiles.sweep`, which the updater's `prune` calls too) removes
   what a power cut left of an atomic write (R-DUR-26), and only notes a name like
   that which is no plain file.
2. **The data volume**, on a first install: Podman is asked again, since the checks
   could not ask while it was not installed. By now a new and an unfinished install
   look the same (`answers.json` has the mark of both). But `setup` places the hold
   and writes `host-files.json` before anything makes the volume, so with neither
   there and the volume there, its data is an earlier installation's, and the run
   refuses (R-REF-2, B-5).
3. **The account and its group**, `parishkit-sync`, 10001 both: looked at again,
   added if missing (`groupadd`, then `useradd`, with no home and no login), and
   looked at once more. One that is there is never changed. A cut between the two
   leaves the group alone, which the check lets pass.
4. **The directories** that are missing, root's and 0755; one that is there is left
   as it is. They are flushed each time, as a killed run may not have done it.
5. **Swap** (below).
6. **`multipathd`**, on a first install only: its socket and then its service are
   turned off, since a server with one disk has no use for it. It stays on, and the
   run says so, if a link in `/dev/disk/by-id` shows a disk with more than one path,
   or if `/etc/multipath/wwids` names one: its storage may be out of reach just now,
   and a later boot would need `multipathd`. It also stays on if either cannot be
   read. Turning it off prints the command that turns it on again. Its failures stop
   nothing. A repair leaves it as somebody set it.

The module's calls are a table of their own, each call whole. The installer joins it
to [the hooks' calls](#the-hooks-calls); the updater, which needs none of them, does
not, so it can never add an account or turn swap on.

**The swapfile** is `/swapfile.parishkit-sync`, 1 GiB, root's and 0600. It is made if
no swap is in use, on a repair too. Another swap in use is enough, and then
nothing is looked at further; a kernel without swap gets a note. Everything that may
refuse is read before the first change: the kernel's table, what is at the file's
name, and `/etc/fstab`. Then the file is made empty with its mode, filled by
`fallocate`, prepared by `mkswap`, flushed, and turned on by `swapon`. A file that is
there but not in use is made again from the start, whatever is in it. The line in
`/etc/fstab` comes last. If a run was cut just before it, the next one finds the file
in use and adds the line alone. If the line is there, `/etc` is flushed again: a run
killed just after the rename may not have done it.

**Which filesystems.** `fallocate` reserves real blocks on ext4, which Ubuntu Server
uses unless told otherwise, and on XFS, and the kernel takes such a file as swap.
These two are covered. It does not work on btrfs (a file there is copied on write
unless it was made otherwise, and `swapon` refuses it), ZFS, overlayfs or NFS. There
one of the three programs fails: the run warns, in that program's words, removes the
file, adds no line, and goes on. Sync runs without swap, with less room for its
memory. A full disk gets the same warning, which says that the disk is full and what
to free. A program that does not end within its limit, or that a signal ends, says
nothing of the filesystem, so that fails the run, and the next one starts the file
again.

**`/etc/fstab`** is the one file here that can keep a server from starting, so:

- One line is added, on a line of its own:
  `/swapfile.parishkit-sync none swap nofail 0 0`. Every other byte stays, also
  where the last line has no newline, and so do the file's mode and group. A missing
  file is made with that line.
- Any line there whose first field is the swapfile counts as its line, whatever else
  it says, and stays.
- It is refused, before any change, if it is a link or no plain file, has another
  name, is not root's, is writable by anybody else, or is over 256 KiB. `/etc`
  itself is every server's own: it is refused only for what lets another account
  change it, not for a mode that Sync would not have chosen. `host_checks` says it
  already, before the first change (`preflight.swap_line`), and `setup` looks again.
- It is refused also if `lsattr` shows that `chattr` marked it or `/etc` as not to be
  changed (`i` or `a`), before the swapfile is made, with the command that ends
  that. Where `lsattr` gives no answer, a write or a rename that the server does not
  allow fails with the same advice.
- **An ACL or another extended attribute is lost**, since the new file is another
  file and the shared store does not see those. Ubuntu gives `/etc/fstab` none. An
  ACL that lets a group read it must be set again.
- The new file is written beside the old one and flushed, then read back: its bytes,
  owner, mode and group. The old one is read again too, and must be as it was. Only
  then does the one take the other's place, atomically.

**What a boot does** with each state that a cut can leave. `nofail` means that the
boot neither waits for the swap nor fails with it:

| What the cut left | The boot | The next run |
|---|---|---|
| No swapfile, or a part of one, and no line | without swap, as before | makes the file again, then adds the line |
| The whole swapfile, and no line | without swap: nothing names the file | the same |
| `.fstab.TOKEN.tmp` or `.swapfile.parishkit-sync.TOKEN.tmp` | ignores it | the sweep removes it |
| The file and its line | with swap | nothing to do |
| The line, with the file missing (somebody removed it, and a repair was cut) | goes on without swap; the swap's unit fails | makes the file again, and leaves the line |
| The line, with a file that is no swap yet (the same, cut later) | the same | the same |

A first install never leaves either of the last two, since its line comes last.

A test cuts this at every step, by a power cut, a kill and a failure, and lets a
simulated boot and a next run follow. Its boot is a model: that systemd does this on
Ubuntu 24.04 is for 15.6. Tier P makes a small swapfile with the real `fallocate`
and `mkswap`, in its container, and never turns one on.

### The keyring and the settings

The two parts of `setup` in Sync's own directory, `/etc/parishkit-sync`
(`install_config`). Each has a look that changes nothing, which a run that is to
stop Sync makes first, so that what it refuses stops nothing. The work comes behind
the hold, and looks again.

**No key is ever read**, so none can be shown or logged. A key file is looked at by
its name, kind, owner, mode and size. `create-key`'s own output, which has the key's
fingerprint, is not passed on.

**No key is ever replaced or removed.** Without them the credentials in a database
or a backup cannot be read. So:

| What is at `/etc/parishkit-sync/keys` | A first install | A repair |
|---|---|---|
| A key, as it must be | left | left |
| A keyring or a key with another owner or mode, or a key that is cut short | refused, once, with every command that puts an owner or mode right | the same |
| Nothing, or an empty directory | the first key is made, unless Podman has Sync's data volume: then refused | refused |
| A directory with other files and no key | refused, naming them | refused |
| A link, or no directory | refused | refused |

A new key would hide that the old ones are lost. The data volume is made only after
the keyring, so on a first install a volume without a key means the same loss. That
is also what a server has whose Sync was removed while its volume was kept: its old
keys must be put back before Sync is installed there again. The refusal says to put
the keys back from the parish password manager.

**The first key** comes from the image's own `create-key`, in a one-off with no
network, as the image's user. It has one mount: a new directory of that user's,
`/etc/parishkit-sync/.keys.new`, at the keyring's name. What is in it must then be
one key and nothing else, as it must be. It is flushed, and the whole directory takes
the keyring's name, over nothing or an empty directory only (R-DUR-23). Until then
nothing can have used that key. So a failure removes the directory. What a power cut,
a kill or a signal left of it is removed by its exact name by the next run, also if
that one finds older keys put back. A keyring that appears while the key is made is
left, and the run refuses. The image's smoke test runs this very command over such a
directory. The call is in a table of the installer's own (`install_config.CALLS`): the
updater cannot make a key.

**The portal's name** is the first of `sync.yaml`'s `allowed_hosts`. The installer
makes that file with the name, an empty `trusted_proxies`, and `keyring_host_dir`, so
that the portal's setup shows the command for the key's path on the host. From then
on:

- **Which name is Sync's** is what `hosts` in `host-files.json` says, as `subnets`
  does of the proxies. That one is replaced by the run's answer, and an empty list is
  filled. Every other name and every other value stays. (Where the list changes, its
  line is written again, so its spaces may differ.)
- **The answer in capitals** is written in lowercase, and the run says so: the updater
  takes the portal's name from this file, in lowercase only.
- **Any other first name** is refused, naming both, with how either becomes the right
  one. A name that the installer itself would not take (`*`, `.example.org`) is not
  offered. Without a good record the refusal does not say who wrote the name.
- **The form, the check and the last look** are as for `trusted_proxies`: one line,
  Sync's own image reads the old and the new file before the change, and a save made
  meanwhile refuses.
- **The writes:** `hosts` with the old name and the new, `pending`, the file, `hosts`
  with the new alone. After a cut between any two, the name in the file is one that
  the record has, so the next run puts its own answer there, whichever name it is
  given. Where the file is right already, its directory is flushed before the record
  forgets the old name, as a killed run may not have done it.
- **A file that is missing on a repair** is made again. The summary warns of it before
  the confirmation (`missing`), and names first what can do the most harm: without
  the old file's `database` or `data_dir`, `migrate` makes a new, empty database, and
  the portal looks new while the old data is still there. Then come `bind`, other
  names and other proxies. It says to put a copy back instead, if there is one.
- **Asked first.** `setup` has the image read the file before it stops anything, also
  where the name is right already, and the new one too where it is not
  (`prove_name`). The work behind the hold reads both again.

The record must be good by then, as for `trusted_proxies`, so `hostfiles.install`
comes first. Whether the sign-in provider knows a new name is not checked: the
summary says to add it there first.

### The first start, and the end

`install_start` has the last four hooks.

**`first_start`** runs on every run. What it does goes by what `setup` left:

| Sync is | |
|---|---|
| held | behind the hold `migrate`, `collectstatic`, the network, and its subnet trusted in `sync.yaml`; then `units.start`, which lifts the hold last |
| not held, and nothing is pending | left alone. Only the subnet of its network is recorded, if Podman has the network. A record that was lost is made anew by `setup` without one, and with another network later nobody could tell which entry of `sync.yaml` is Sync's |
| not held, but something is pending | refused. `setup` never leaves this, and `migrate` must not run beside a Sync that may run |

At the end, if the maintenance flag is up and a repair's own, it is lowered
([above](#how-a-repair-waits-for-a-job)).

If Sync was left alone and its network got another subnet since `setup` looked, the run
is refused, and the next one stops Sync for it. `sync.yaml` is never written under a
Sync that runs.

**A `migrate` or `collectstatic` that fails** ends with a traceback, whose last line
alone says why. `failed` finds that line for the refusal. All of it, up to 150 lines, is
a note: a hook has no way to the log alone, so the terminal shows it too. The log may
be sent to somebody, so a line is kept only if the program itself writes lines of its
form:

- a traceback's files, line numbers and lines of code;
- the words of SQLite's, the system's and Django's own set-up errors, which name
  tables, columns, files and migrations. The key and value of a row, which Django's
  check of references names, are taken out;
- of any other error only its kind, since its words may quote what is stored;
- Django's lines on its progress, and the errors of Django, Podman and `parishkit-sync`
  in a line of their own.

Any other line is counted and left out. No one-off of these has Sync's keys. The advice
is to run the installer again, and if the same happens, to ask for help with the end of
the log and to delete nothing. It names the line of the log that has the portal's name
and the server's address, to be taken out first. The other one-offs, `bootstrap` and `create-key`, show the
same one line. An error that `bootstrap` did not foresee says nothing of `sync.yaml`, so
nobody is told to change it.

A cut leaves Sync held, or let go with its database and pages ready and `restart`
pending. A test does this at every operation and every call, as for `setup`, and lets
the next run finish.

**`health`** only looks, but for a repair's maintenance mode (below). Sync is not healthy
if it does not run, if it runs another image than this release's, or if `/health`, asked
inside the container, says that the database cannot be used, that an upgrade of its
settings failed, or a reason that only a later release knows. If Sync gives no answer,
it is asked once more after 10 s. One reason is given, with the command that shows
Sync's log. That is systemd's journal: Podman may give a unit's container a log driver
that `podman logs` cannot read. Little room for the logs is only said.

Maintenance mode that is still on is told apart by its reason:

- **A repair's**, which `first_start` leaves if Sync gives it no answer, or if the
  reason cannot be read then: `health` turns it off. If that fails, it says that a
  repair turned it on, and what to do.
- **Anybody else's** stays on. `health` says its reason and how to turn it off.
- **One whose reason cannot be read** stays on too. `health` says that it may be a
  repair's, and how to turn it off.

**`page`** is the portal's own `/health`, which answers 200 whenever Sync is well: also
before its setup is finished, and in maintenance mode. If no certificate comes, the
advice is about the DNS and the firewall. It says that the name must have no AAAA
record, since Sync's network has no IPv6.

**`handoff`** says what to do next, and runs nothing. After an install that is to run
`sudo parishkit-sync setup`, to enter its code at the setup page, and to save Sync's
key. So no setup code is in the installer's output or its log. After a repair it gives
the portal's address. Whether setup is finished, and whether the name has changed, it
cannot tell, so it says what to do if so.

## The updater

The first updater cannot install a release. It hands a run over to the updater of a
newer release, which is another one every time, and refuses everything else in words.
Once a server has it, only a person can replace it if it fails. So nothing in it may
refuse a release that the server could take, and Sync goes on all the while.

The shared engine runs it ([a run](../../host-tooling/spec.md)). `before` has the hooks:

| Hook | What it does |
|---|---|
| `running_release` | answers with the image of Sync's container, if that has a process, however Sync is: healthy or not, or still starting. Without a process, as between two restarts of a Sync that keeps crashing, it still answers while systemd has the service `active`, `activating`, `deactivating` or `reloading`. (`deactivating` is also a service that somebody stops just now: the newer updater asks again.) If there is no container then, the `Image=` of the installed unit is the answer. A Sync that is held, that somebody stopped, or that runs an image of another name is refused, and after an unfinished install or repair told to run that installer again |
| `busy` | never, as long as it only hands over: that interrupts nothing, and the next updater asks for itself. Otherwise [as below](#how-an-update-waits-for-a-job) |
| `prune` | removes what earlier runs left (below) |
| `disk_needs` | asks for room for the release's images, unless both are here, and the margin, where Podman keeps its images; and for what a pull downloads first, 512 MiB, where Podman puts that (below) |
| `images` | Sync's image and the Caddy image that the release's record names |
| `preflight` | **the one refusal:** it always refuses, by one constant (`before.INSTALLS`) that it asks before anything else, and that only task 15.7 of the deployment changes. This updater only hands over, nothing was changed, and where to ask for help. The engine asks it only when no newer updater takes the run. What it asks after that is [below](#how-an-update-waits-for-a-job) |
| `barrier_on`, `quiesce`, `barrier_off` | [as below](#how-an-update-waits-for-a-job). No run gets there yet |
| `backup` | copies the database, once Sync is stopped ([The snapshot](#the-snapshot)) |
| `change`, `start`, `page`, `health`, `resume`, `serving` | the change, and what follows it ([The change](#the-change)). No run gets there yet |
| `schema_read` | reads what tables the database has, before and after the change ([The schema's check](#the-schemas-check)) |
| `rollback`, `undo` | bring the old release back; only `rollback` also once the database was touched ([Going back](#going-back)) |
| `notify`, `renotify` | have Sync record how an update ended ([Telling people](#telling-people)) |

### How an update waits for a job

`barrier` has the hooks up to Sync's stop, and the one that undoes them. They go by
[the tables of the deployment
spec](../deployment/spec.md#what-the-updater-does-by-health), and wait with the same
calls as [a repair](#how-a-repair-waits-for-a-job).

| Hook | What it does | If it can't |
|---|---|---|
| `preflight` | looks for what would fail the update, while Sync still runs: a one-off container that is there, a Sync that is held, a `trusted_proxies` in `sync.yaml` that could not get the network's subnet, and a `sync.yaml` that the running or the new release cannot read | refused |
| `busy` | asks `/health`, again for up to a minute if there is no answer. A job that runs is no reason; one that cannot be stopped is | put off |
| `barrier_on` | removes this run's own one-off that read the schema, if it is still there, and raises the flag. The reason on Sync's pages says to which release it updates and how long it waits at most | put off |
| `quiesce` | waits until no job runs, looks for one-offs again, then holds and stops Sync. In some runs with `--resume` it then makes [the snapshot](#the-snapshot), and starts Sync again if it can't | given up: nothing was stopped, and the next try is in the next window |
| `barrier_off` | starts Sync if it is held or its start was cut off, asks `/health` as `busy` does, then lowers the flag | the log says how Sync is and what to do: for one that is held, to leave it alone; for one that is stopped, how to start it; for one that runs, the command that turns maintenance mode off. In the timer's run its next run tries again; after one by hand every later run refuses |

- **A Sync that gives no answer is never stopped**, unlike by a repair. The wait goes on
  to its end, the limit in Sync's settings and 105 s, and the update is given up. Before
  the barrier such a Sync puts the update off: a repair is the way out.
- **Time is what the calls took**, added up. An update's hook has no pause and no other
  clock that a change of the server's time leaves alone. So the waiting call itself asks
  again when Sync gives no answer.
- **A waiting call that Podman holds to its limit** lowers the flag as it is ended. The
  update raises it again once Sync answers, as a repair does, and the job has its whole
  time from then. So here too `quiesce` can run out of its own time, late in a very long
  job. The update is then given up with nothing stopped, and `barrier_off` lowers the
  flag. (In a `--resume` that then makes a snapshot, that may have too little time left.
  The run ends there, as after any failure of the copy.) **A known limit:** during such a
  call, or while Sync gives no answer after it, the update cannot tell a person who lowers its flag from the call that does, so it
  raises the flag again; and a flag that a person puts up in its place then can be
  lost.
- **A Sync that is down** gets no flag from `barrier_on`. But the new release must not
  start without one: its jobs would begin before it is proved healthy, and going back
  would lose what they did. So before the start `flag_up` has a one-off of the new image
  raise it. The two cannot pass each other: it refuses unless Sync is held, nothing
  starts Sync behind the hold, and the hold is lifted only after the one-off said that
  the flag is up. A one-off that may still run, as after a signal, stops the next run
  before it starts anything. A flag that is up already keeps its reason.
- **Whose the flag is:** an update's own has one of two forms of reason
  (`barrier.MINE`), which the next run knows. One that a killed repair left is taken
  over, and lowered at the end: no repair can be at work while an update has the locks. Anybody else's stays up
  with its reason, the update goes on behind it, and the log says so.
- **A flag whose reason cannot be read,** as one that somebody made by hand without the
  right to read it, or a link or a directory at its name, puts the update off while Sync
  still runs. `busy` asks it, before there is anything to undo (unless Sync was so slow to
  answer that its time is short), and `barrier_on` again.
  Else the whole update would be made, and fail at its end, where nothing tells whether
  the flag is its own. If it can no longer be read later, `barrier_off` fails rather than
  leave a flag that nobody lowers. The reason is the answer's last line, as Podman may
  warn of something before it. **A known limit:** if `busy` had no time to ask, or if such
  a flag comes up between it and `barrier_on`, an update by hand ends with status 2 and a
  record that waits for a person, though nothing was stopped.
- **Ctrl-C** during the wait lowers the flag at once, by the waiting call, as in a
  repair. What else there is to undo, the next run does.
- **After a kill or a power cut** the `changing` record is there, so the timer's next
  run calls `barrier_off`.
- **In a `--resume`** only the new release is asked to read `sync.yaml`, since such a run
  never goes back; and one that fails leaves the flag up, as the shared engine undoes
  nothing then.
- **An image that is not on the server** is not asked, and the log says so. After a
  hand-over the new one is always there, as the updater was taken out of it.

### The schema's check

An update from a database that somebody changed by hand may fail halfway, or pass and
leave Sync with a fault. So the engine compares what tables there are with what the
release published ([HT-R-042 to
HT-R-044](../../host-tooling/spec.md#checks-before-and-after-a-change)), twice:

- **Before anything stops,** with the running release's fingerprint. A difference refuses
  the update, and the log names up to 50, each with both digests. It also has the command
  that updates all the same (`--despite-schema`). The new release's record may accept
  some, exactly by name and digests, with an issue.
- **After the update,** with the new release's. So far that is only reported.

**Who reads:** the release's own image, by `parishkit-sync schema-fingerprint`, in a
one-off with the data volume and `sync.yaml`, and with no network and no key. So the
code that made the published one reads the live one too.

**What is read** is in `parishkit.sync.schema_read`. It takes a definition apart into
what it means: quotes, case, comments and spaces do not count, and neither does how a
table came to be. A test holds a fresh database equal to one that went through each
migration on its own. The reader knows only the clauses that Sync's tables have. Another
one, as of a later migration, is an error that names the object. It fails the tests until
the reader knows it.

**What cannot be compared refuses nothing,** as no server may be kept from a fix by this
check: a release without the command (status 4) or without a fingerprint, one that is not
verified, or a reading that failed. The log says "not compared", with the reason.
A reading that Podman left behind is removed again at the barrier. If that fails too, the
update is given up with nothing stopped, and the log has the command that removes it.

**The one exception** is a reading that cannot be stopped, since it may still act: it
ends the run with status 2, and the update waits for a person.

**What a word in double quotes means** SQLite decides by what names there are: a text, if
there is no such name. So the reader keeps the case of such a word, unless it is surely a
name. **A known limit:** in a view or trigger a word counts as a name if any table or
alias of the same statement has it, even where SQLite can't see it, so a change of only
such a text's case isn't seen.

### The snapshot

Right before an update changes anything, `snapshot` copies the database, so that a
release that fails can be undone (13.4b). Sync is stopped and held then, and nothing of
the new release is in place. In `/var/lib/parishkit-sync`, one after the other:

1. What is left of an earlier snapshot goes, `snapshot.for` first. `prune` removed it
   before the download, but what `prune` cannot do is only said.
2. The database's size is read again, now that nothing can change it. Twice that and the
   margin must be free.
3. A one-off of the release that ran, with no network and no key, runs Sync's own
   `backup --keep-sessions` into `snapshotting/`, a directory of Sync's user made
   for it.
4. **The same release is asked whether it can use that copy** (`restore --check`),
   in a second one-off that can write neither the copy nor the database. In going back
   it would be too late to learn that it refuses its own database. Root's copy gets the
   same bytes, so this needs no third one. If the answer is no, nothing has changed
   yet: the update ends, and the old Sync starts. Status 5 is told in words of the
   update's own, as the image speaks of a backup that somebody chose.
5. Root copies that file, flushes its copy, and only then gives it the name
   `snapshot.sqlite3`. As for [`backup DIR`](#backup-and-restore), Sync's user could
   still write to the first copy, so root never uses that one. It must be a plain file
   of that user's with one name.
6. Root reads its copy again: it must be an SQLite database of the size that its own
   header gives, and its sha256 is taken. Sync's copy must still have that size too.
7. **`snapshot.for` is written last**, with the release, its image, and the copy's size
   and sha256. Only this makes the snapshot count.
8. `snapshotting/` is removed.

`change` later adds to `snapshot.for` which maintenance flag is up, for
[going back](#going-back).

- **Without `snapshot.for` there is no snapshot**, whatever else is there. So a cut at
  any moment leaves a whole one or none, and there is no half-made one to settle. Who
  restores it checks the release, the size and the sha256.
- **After a cut** in this hook the next run starts the old Sync again, as for every cut
  before the change. Sync's own copy may still be running then. That is no harm: it only
  reads, as `backup DIR` does beside a running Sync. The next update removes what the cut
  left. That is so after a signal too: until then the parts of the copies take room.
- **A failure** ends the update, and the old Sync starts. What was copied is removed at
  once, since Sync needs the room.
- **There is never more than one.** The last update's goes before anything is downloaded:
  nobody needs it then, as the release that runs has its own database.
- **A failed change's** goes by the record's `migrations`, in every `--resume` of it:
  - **Anything but `none`:** it is never removed or replaced. The database may be half
    migrated, so this copy is the only way back.
  - **`none`:** a new one is made, whether there is one or not. No migration has touched
    the database, so it still is the old release's own, and an older copy is no better.
    It may be worse: the old Sync may have run for days since, and going back would lose
    them. There may also be none, if the copy failed and then the old Sync did not start
    either. The engine asks for no `backup` in a `--resume`, and writes `partial` before
    it calls `change`. So `quiesce` makes this one, as soon as Sync is down. If it can't,
    the run ends there, with the record as it was, and the next `--resume` tries again.
    `preflight` and `disk_needs` ask for its size and room beforehand, while
    Sync may still run.
- **If that copy fails, `quiesce` starts the old Sync again itself**, with its
  maintenance mode off: the engine undoes nothing of a `--resume`, and no other command
  would. It does so only if Sync ran when the hook began and its installed unit still
  names the old release's image. (One that somebody stops while the hook waits counts as
  one that ran: nothing tells that from a Sync that stopped by itself.) Else new files may be in place, and Sync stays held.
  It stays held after a signal, and after a call that could not be stopped, too. The
  log says which, and the run ends with the copy's own reason.
- **Nobody is to lift the hold by hand**: what it holds may not belong together. A
  `--resume` that failed at `partial` has made its snapshot, and the next one keeps
  that older copy, so what Sync did after it would be lost in going back.
- **So once `migrations` is not `none`, there is a whole snapshot** of the old release's
  database, whatever way the change came there.
- **A database over 2 GiB is not updated**, as `backup DIR` copies no more either
  (`backup.LARGEST`). That stops security fixes too. So `preflight` refuses it while
  Sync still runs, `--check` shows it, and both say what to do: set the size cap in
  Settings, under Logs, to 1,024 MB or less. The cap is for the whole database, and Sync
  then deletes its oldest logs. An updater that only hands over doesn't ask: the new one
  may allow more.
- **Sync is down meanwhile.** The limits grow with the database, from 5 minutes for each
  of the two copies and for the second reading to 30, 30 and 15 for one of 2 GiB, as long
  as they are not measured (15.4). The old Sync's start comes on top. So for 2 GiB Sync
  is down for about 1 hour 50 minutes at the most after a failure, and for 2 hours after a
  kill.

### The change

`change` has these hooks. When the first begins, Sync is held and down, and its snapshot
is whole.

| Hook | What it does | If it can't |
|---|---|---|
| `change` | has the new image read the portal's name in `sync.yaml`; takes the host files out of the image, tries the units and installs them; raises the flag, and writes down which one is up; then `migrate` and `collectstatic`, each in a one-off of the new image | failed, with Sync held |
| `start` | the network, its subnet trusted in `sync.yaml`, then the hold lifted and the pair started, until it is healthy | failed |
| `page` | the portal's own `/health`, by the name that the running release reads | failed |
| `health` | whether Sync is well as the new release. Its maintenance mode is to be on; if it is not, the log says so | failed |
| `resume` | lowers an update's own flag, so Sync's jobs go on. Anybody else's stays, and the log says so | as below |
| `serving` | for `--record-running`: the same check of what runs | not recorded |

- **The hold stays until the files, the database and the pages are all the new
  release's.** So whatever cuts a run, Sync is held, or runs on what belongs together.
- **What goes back is what the record says** (`migrations`). The engine writes `partial`
  before it calls `change`. The hook says at once that it is still `none`: only the host
  files change then. It says `partial` once all that going back needs is on the disk (the
  record, the snapshot and its name), and only then does `migrate` begin. In a
  `--resume` the engine does not take it back to `none`.
- **Until `resume` nothing runs in Sync**, as the flag is up. So a new release that does
  not start, or is not well, can go back and loses nothing.
- **`resume` ends that.** It fails, so that the update goes back, only if Sync says that
  the flag is still up. If Sync gives no answer for a minute, its jobs may run already,
  and going back would lose what they did. Then the update is done, and the log has the
  command that turns maintenance mode off. If Sync says that the flag is up, `resume`
  reads its reason and lowers it once more first: one call that failed is no reason to go
  back.
- **`serving` refuses while an update's flag is up**, and the log has that command. Else
  Sync would be recorded as healthy and start no job. Somebody else's flag is only said.
- **`serving` ends a start that was cut.** Such a start still owes its restart, and every
  other tool would refuse for it. Sync's containers began after the hold was lifted, so
  on the files that are installed, and `serving` has just found Sync well. So it clears
  what is owed, and a person needs no second command. It doesn't if the installed unit
  names another image, or if Caddy is not up: then the release is recorded all the same,
  but the restart stays owed, so that the installer's repair starts Caddy.
- **A `--resume` does all of it again.** Each step looks at what is there, so what is done
  already takes no harm.

### Going back

If the change or the new release fails, `back` has the old Sync running again. The
record's `migrations` says what goes back:

- **`none`:** the database was not touched, so only the host files go back.
- **Anything else:** `rollback` also puts [the snapshot](#the-snapshot) back. `undo` does
  not: a cut from `migrate` on is left for a person, whom the log tells what to do.

| Hook | When | What it does |
|---|---|---|
| `rollback` | in the run whose change failed | the steps below, then the start, until Sync is healthy |
| `undo` | in the next run, after a kill or a power cut | the steps below. The engine's `barrier_off` then starts Sync |

Then the engine lowers the update's flag. After a `rollback` it also marks the release as
failed, so the timer does not try it again.

1. **One-offs.** `rollback` removes one of its own run that outlived its command, by its
   exact name. Any other stops it. For `undo` every one does: the run that made it is
   gone, and nothing tells whether it still works.
2. **The old image reads the portal's name in `sync.yaml`**, and gives its host files,
   which Podman's generator has to take. A record names only Sync's image, so the old
   Caddy image is the one that Sync's image names in its label.
3. *With the database:* the snapshot is read. `snapshot.for` must name the old release
   and its image, and fit the file's size and sha256. Then the flag is looked at.
4. Sync is held and stopped, without a wait for a job. *With the database:* the flag is
   looked at once more.
5. *With the database:* the record and the snapshot are flushed. Root copies the snapshot
   into `restoring/`, and the old image's `restore` puts that copy in the database's
   place. Then `restoring/` is removed.
6. **The old release's host files are installed.** That removes the units that only the
   new release has, and writes those again that it dropped.
7. *With the database:* the old image's `migrate` and `collectstatic` run.
8. The network is up, and its subnet trusted in `sync.yaml`, by the old image.

- **Until step 4 nothing is changed.** From there Sync is held until its files, its
  database and its pages are all the old release's.
- **The database goes back only if no job of the new release can have run.** Going back
  would lose what it did. No job starts while the maintenance flag is up, so the flag
  must have been up since the new release first started.
  - `change` raises the flag while Sync is held. Before `migrate` it writes the flag's
    path, its inode number and the time that this last changed in `snapshot.for`.
  - Going back looks for the very same flag. One that was lowered and raised again is
    another file, even with the same words. So is one that only got another reason: that
    counts as lowered too.
  - Root looks where Podman keeps the data volume. So it can also tell of a Sync that is
    stopped or keeps crashing. Anything at the flag's name is a flag, as for Sync: a
    directory or a broken link too.
  - The path is `maintenance_file` in `sync.yaml`. It has to name a file right in
    `/parishkit/sync`, and may not have changed meanwhile.
  - **If the flag is gone, is another one, or can't be looked at, nothing goes back.**
    The new release stays up. One that was stopped by then is started again, and the log
    says that a job that had begun may have been cut off. One that had not started yet is
    never started: its database may be half migrated. The log says why, and names
    `--resume`, and `--record-running` for one that runs.
- **What going back loses** is what Sync wrote after the snapshot without a job: its log
  and its audit records, who signed in, and a light or dark look that somebody chose. The
  log says so. Also lost are a person's wish to cancel a run, and the note that the new
  release's start made on a run that had been interrupted: the old release makes that note
  again.
- **`sync.yaml` is never put back**, as somebody may have written in it since. If the old
  release does not know a key in it, going back stops at step 2 and names the key.
- **A failure from step 5 on** leaves Sync held. Its database may be half put back, and
  `--resume` is the way out: the new release's `migrate` works on the old release's
  database, or on its own. If the file of the database is damaged or missing, `restore`
  fails, and `--resume` may too. So the log then names the snapshot, which is whole, for
  whoever helps.
- **The updater stays the newer one**, and so does every other tool: it may be the one
  that can install the next release.
- **A Sync that has all of the old release's files and is not held** is left alone by
  `undo`. Then only the end of going back was cut. Its restart may still be owed, which `barrier_off`
  ends without a stop. Somebody may have turned maintenance mode off since, so a stop
  here could cut off a job.
- **Whatever makes either hook fail**, a disk that can't be written too, the log says what
  to do. Only for a Sync that is held it says not to start it. One that is not held has
  its files, its database and its pages of one release, so a person may start it.
- **If `rollback` fails,** the change and the release are marked failed and Sync stays as
  it is. The way out is `--resume`, which goes on to the new release, or with `--to` to
  a newer one. If the old Sync runs and only its flag is left, the log has the command
  that lowers it, and then `--record-running` ends the matter.
- **If `undo` fails,** the timer's next run tries again. In a run by hand the engine marks
  the change failed, and `--resume` is the way out.
- **What the log says:** first that the old Sync runs again and its version, then what
  failed. [Telling people](#telling-people) has what else becomes known.
- **A signal is not a kill.** systemd sends one when the server shuts down. If it comes
  while files are copied or while it goes back, the engine finishes nothing. It marks the
  change failed, and Sync is left for a person. That takes two calls' ends at most, far
  within the 900 s that the unit gives.
- **One kill stays with a person** though nothing was lost: between the engine's own
  record, which says `partial`, and the hook's `none`.
- **A kill in a `rollback`** is for the next run's `undo`. The release is not marked as
  failed then, so the next update tries it once more.

### Telling people

**While Sync is held, nothing outside the update log and the journal tells anybody.**
Sync's pages are down then, and it has no other way yet
([Q1](../deployment/tasks.md#questions-for-the-administrator)). So no released updater may
install by itself before there is one.

`notice` puts each update on Sync's Audit page: one that ended well, one that failed, and
one that went back. A run that changed nothing is not there.

- **The release that runs by then writes the record,** the old one or the new, in a one-off
  (`host-event`). It is the one that the installed unit names, and it takes the database
  as it is.
- **Nothing is written before the change has come to its end**: while `changing` is there,
  Sync is held or something is still owed, the database may be half migrated or half put
  back. Once a person has ended the change, the next `--resume` or the timer's next run
  writes what is due, oldest first. (`--record-running` itself tells nobody.)
- **What is not recorded yet is in `notice.json`**, the newest four at most. It is written
  before the one-off is asked, so a run that is cut there loses nothing. An event may be
  sent twice, and Sync records it once.
- **A change that was cut** (the server shut down, or the run was killed) had no run to
  tell of it. The next run that finds it marked failed keeps its event, with the ID and the
  releases of the run that made it. That comes first also in `--resume` and
  `--record-running`, which the log tells a person to run, as they may end the change. A
  change whose release `state.json` names ended well, and is no failure.
- **A release that does not take an event** (status 2 or 4) is not asked again, and the log
  says so once. After any other end, each of the next two runs tries again, then one a day.
  After 7 days and ten tries the event is given up, with one line in the log; so a clock
  that jumps ends none early. An event that fails holds no other back: the least tried goes
  first, then the oldest.
- **Nothing here changes how an update ended.** Every failure is only logged, at the
  journal's `crit`. One event takes 140 s at most, with its container's removal. At most
  two may fail in one run, and the hook has 300 s in all. The updater keeps its locks
  meanwhile.
- **A signal while an event is recorded** ends the run with the signal's exit status, though
  the update is done. The next run sends the event.
- **A `notice.json` that is damaged** is said once and removed. Of one that the disk cannot
  give, the events may be lost.
- **Two ends are in the log alone:** an update that the next run undid, as that run goes on
  with its own, and one whose run was cut after its end but before `notice.json` was there.

**The log names the case** that a cut left for a person: the last update ended before it
could record why, as the server or the update was stopped, or nothing could be written to
the disk. An update that failed by itself on a full disk leaves the same as one that was
cut. Then it says what had begun to change (Sync's database, or only Sync), whether Sync
stays stopped, and what to do. The first run that finds the change says it, once. After
a shutdown that is the first hook of that run (`back.cut`): the engine marks such a change
failed itself, and never asks `undo`. If only the end of going back was cut, the log says
that the old Sync is back. Each later run that finds the change still there says how Sync
is, as a `--resume` that was cut since leaves no trace of its own. A run never takes its
own failure for a cut.

**The Dashboard tells of an update that failed**, once Sync's pages are up. The engine
writes `update-status.json` whole at the end of each run, and Sync's unit mounts its
directory read-only, at `/parishkit/updates`. The portal (`parishkit.sync.updates`) reads
three things: whether a change waits for a person, and the release that failed, with when.
A file that is missing, damaged or of another `format` says nothing. One that is there and
cannot be used is logged, once for as long as that stays so. A release that ran, and that a
person went back from (the outcome `rolled back from`), did not fail, so it has no alert.
Any other outcome is a failure, one that the portal does not know too. The alert of a change
that waits for a person has no link: until it ends, no page of Sync says more of it.

The container does not start without that directory. So `units.start`, by which every tool
starts Sync, makes it before it lifts the hold, root's with the image's group and 0750. One
that is there with another owner, group or mode, where Sync might not read, is made anew,
and so is a link or a file at its name. The log says so: a power cut may have left it
half made. The next run of the updater writes its file again, and the alerts come back with
it. Only the file's `last_update`, how the last update ended, is then lost. If the
directory cannot be looked at, removed or made, Sync stays held. That is also so for a
filesystem that somebody mounted at this directory itself, if its owner, group or mode is
wrong: nothing unmounts it. No one-off mounts it.

### Cleaning up, room and releases

**`prune`** has four parts: the sweep, [the last update's snapshot](#the-snapshot), the
container that files are copied out of, and old images. A part that fails is only
said, and the others are done all the same: if it matters, the check of the disk
that follows refuses. Of the images:

- An image of Sync's is known by its name. Those of the running release, of the one
  that comes, of `state.json` and of the installed units stay: Podman never pulls a
  unit's again (`Pull=never`). If one of these cannot be told, no image is removed.
  Podman itself refuses to remove one that a container uses, running or not.
- Caddy's name alone says nothing, since the server may use Caddy for something else.
  So only a Caddy image that an old image of Sync's names in its label goes, and before
  that one. Then a run that is cut still finds it the next time.
- One run removes the images of four releases at most, and tries eight, which bounds
  its time. One that cannot be read or removed does not keep the next from it.
- Of an image that somebody gave another name too, Podman only takes off the name by
  digest. The log says so, and not that the image was removed.

**Where Podman keeps things** it says itself (`podman info`): its images
(`graphRoot`), and where a pull puts what it downloads, compressed, before it unpacks
it (`imageCopyTmpDir`, `/var/tmp` unless configured). Somebody may have moved either to
a larger disk, by its configuration or with a link. Podman names the path with the link
in it, and the engine opens none. So the hook gives the engine the path that `realpath`
finds, or the deepest directory of it that there is.

**`published`** finds and verifies releases as the shared `resolve` does. What runs is
the release of `state.json`, if its verified record names the running image; any other
image is refused, naming it. To hand over, it verifies and pulls Sync's image alone,
and takes only the updater out of it, by the sha256 of the record. An updater that
installs the release itself pulls both of its images, Sync's and Caddy's, and takes no
updater out. For
`--record-running` the running image names its version in its label, and that release's
own verified record must name this very image. An updater that only hands over refuses
that mode.

A run that is refused is in the updater's log and its status file alone.

**`update`** is the tool, `parishkit-sync-update`. The shared entry point reads its
arguments, and two modes are Sync's own. Each is under a check of every call of its
own, so neither can make a call that only an update may:

- `--check` says which release's updater an update would hand over to, with the
  record and the image verified, or why to none. It goes by the release that
  `state.json` names, and says so when the updater is another release's, as after a
  hand-over whose update was then refused. Without a usable `state.json` it refuses,
  as an update does, and also for [a database that is too large](#the-snapshot). It
  runs only curl and cosign, and changes only the updater's copy
  of cosign and its log. It says what it does not look at: whether Sync runs or is
  held, an unfinished change, the update policy, and a release that failed here
  before. A run of the timer that meets a `--check` ends as refused, as with
  Stewardship's, and the next one goes on.
- `--check-host` is the shared check of the server, with what Sync needs (`needs`),
  and prints the update policy. It changes nothing. It also says that this updater
  can only hand over so far; the help says so of `--record-running`, `--resume` and
  `--despite-schema`.

The policy's file is `/etc/parishkit-sync/policy/update-policy.json`, root's or the
portal's account's, and the shared default applies while it is missing. The image
carries the tool as `/usr/local/share/parishkit-sync/parishkit-sync-update`, beside
the host files' directory and not in it, because what installs those refuses a file
that it does not know.

**Its units** give a run that systemd stops 900 s: a call ends within 10 s, and a
hand-over that is not finished is then undone. [Going back](#going-back) needs no
longer: the engine does not finish it then. If a later updater does need longer, it
brings a unit that says so. The first firing of the timer after that hand-over only puts the
unit in, and the next one goes on.

**A hand-over that is cut** leaves a whole updater at its path, always the old one or
the new one. The next run tells by its sha256 which it is, and settles the record. This
holds for a kill, a power cut, a signal, a failed call or a full disk at any step. A
newer updater that took over and then refuses stays, and itself hands over to the
next release.

**A clock that is wrong** puts the timer's run off: nothing is decided while systemd
does not call it synchronized. `--now` does not need it, but a download fails if the
server's certificate is not valid at the time that the clock shows.

What a later release must be for this updater to take it is [one
list](../deployment/spec.md#what-every-later-release-keeps). A server that is some 80
releases behind cannot hand over by itself, since the shared resolution reads the
record of each within its limit. A person then runs the newer updater's
`--install-self`.

## Backup and restore

`backup DIR` (the host command's own flow, module `backup`) writes an
online copy of Sync's database to a new file in DIR; the restore is the
updater's (13.4b, 14.5, R-OTH-12), and only its one-off and staging live here.
The rules below are the PM's decision of 2026-12-08. That day the PM
also changed how the copy becomes root's (after the second local
review): root publishes a copy of its own, made in DIR, never the image's
user's file given to root, since an owner change revokes no descriptor
or shared mapping that user opened earlier (see Publishing below).

**DIR.** An absolute path to an existing directory, with no `.`, `..` or
empty part, and no `:` or `,` (which Podman's `--volume` reads as
separators). DIR and every directory above it, from `/`, must be root's
and not writable by its group or others; a sticky world-writable
directory such as `/tmp` is refused too. The reason: Podman resolves the
one-off's `--volume` source by its path, after the tool's checks, so
anyone who could rename the working directory in DIR (a sticky bit lets
its owner, the image's user, do that) could put a link in its place and
get a read-write mount of whatever the link names. The tool walks to DIR
from `/` (`Durable.walk_trusted`, see [Durability](#durability)), a link
at any component refused, and works through DIR's descriptor from then
on.

DIR must also be a dedicated backup directory (the PM's decision of
2026-12-08, after the independent review). Root publishes there a file
whose bytes others can shape (the portal's forms, synced data, log
lines), so DIR must never be a directory another program reads as root:
`backup /etc/logrotate.d` would otherwise have logrotate read a stanza
stored in the database, and a backup's names in
`/var/lib/parishkit-sync/restoring` would block the installer's
rollback. So, checked through DIR's descriptor once after the walk and
before the working directory is made (`backup.open_directory`):

- DIR itself is `root:root` with no permission bits for its group or
  others (mode 0700, a sticky or setgid bit aside); the directories above
  it keep the rule above;
- DIR holds nothing but names this command makes: `sync-STAMP.sqlite3`
  and `sync-STAMP-N.sqlite3`, the same with `.recovery` before
  `.sqlite3`, working directories `.parishkit-sync-backup.PID-TOKEN`
  and root's temporary copy beside one (`.tmp` after it). Empty is fine;
  anything else is refused, naming the first such entry (sorted);
- DIR is not Sync's state directory `/var/lib/parishkit-sync` or under
  it, and, as belt and braces, not `/etc`, `/usr`, `/boot`, `/proc`,
  `/sys`, `/dev`, `/run` or `/var/spool` or under one of them. The names
  the walk opened are compared with these, never a string, so
  `/etcetera` is not `/etc`.

A refusal names the offending directory and why, and suggests making a
dedicated directory: `sudo install -d -m 0700 /var/backups/parishkit-sync`
(`paths.BACKUP_EXAMPLE`). DIR must be on a
local Linux filesystem that keeps owners and hard links; a filesystem
that refuses the working directory's owner says so. While a backup runs,
DIR's filesystem holds two copies of the database, the image's user's
and root's, so it needs about twice the backup's size free; a backup
that runs out of space (`ENOSPC`, `EDQUOT`) publishes nothing and says
so, naming that need, and says to remove the image's user's copy it
leaves promptly, naming it: until then DIR's filesystem stays full, and
if Sync's data is on that filesystem too, the portal cannot write.

**The working directory.** `.parishkit-sync-backup.PID-TOKEN` in DIR,
named for the one-off (the dot keeps it out of plain listings, and the
name clear of the setup-code scrubber's 43-character match). It is made
10001:10001 0700 as it is created, through DIR's descriptor, and its own
descriptor is kept, with its device and inode, and DIR is flushed at
once, so a copy later left in it survives a power cut with its
directory. Before the one-off runs, and again before root reads what
the one-off wrote, the tool checks through a descriptor that it is still
the directory made: its name, opened again from DIR's descriptor with
no link followed, must have the device and inode it was made with (so it
is the kept descriptor's directory too), be owned 10001:10001 and have
mode exactly 0700 (R-OTH-11). Other backups' working directories and
temporary copies found in DIR (from a backup killed outright, or one
running now) are named and left alone. Once the working directory is
removed, DIR is flushed, so a power cut does not bring it back.

**The one-off.** `backup.backup_call` is the only builder of its call:
the hardened `run` of `oneoff.run_call` (R-OTH-4) for the one-off's name
and the installed image, with no network, Sync's data volume,
`sync.yaml` read-only and the working directory at `/parishkit/backup`
read-write, running `parishkit-sync backup /parishkit/backup/sync.sqlite3`.
It mounts no keyring and no static volume, and the caller's arguments
never reach it: `backup` takes exactly one argument, DIR, and anything
else is a usage mistake. Hold mode (`command.flow_holds`) accepts a
backup's call only when it equals what `backup_call` writes for the
one-off it names, the installed image and that one-off's own working
directory (`backup.mounted_work` reads the directory from the call).
`backup_call` refuses any whose name is not the one-off's, and checks
the directory on the host (`backup.work_problem`, S1 of the independent
review): its parent is walked to from `/` and must be a dedicated
backup directory by the rules for DIR above, and the working directory,
opened from the parent's descriptor with no link followed, must be
10001:10001 with mode exactly 0700, looked at through its own
descriptor. A look that fails (`fstat` with an `OSError`) is a refusal
like any other: hold mode's usage refusal, status 2, never a traceback.
So a held call cannot carry another path, mount or
argument, nor a directory of the right name anywhere else. The flow
builds its call the same way, after its own checks. Its limit is 30
minutes.

Sync's `backup PATH` (`parishkit.sync.dbcopy`) uses SQLite's online
backup API in one step, so the copy is one consistent moment of the
live database with the write-ahead log's committed pages, made one file
(`journal_mode` DELETE) and checked with `quick_check`. PATH must not
exist (`O_EXCL | O_NOFOLLOW`); a copy that fails is removed.

**No sessions in a backup**
([#2590](https://github.com/epiphany40223/parishkit/issues/2590)). Django keeps
the key of each session in its table `django_session` as it is in the cookie, so
whoever reads a fresh backup could go on as an administrator who is signed in.
`backup PATH` therefore leaves those rows out:

- **Deleting them in the copy is not enough.** SQLite marks the room as free and
  leaves what was there, and rows that moved between pages leave their old bytes
  even with `secure_delete`. A test looks for a session's key and data in the
  file's bytes.
- So a first copy, `sync.sqlite3.whole` beside PATH, is made and checked as above;
  its sessions are deleted; `VACUUM INTO` writes PATH from it, a new file of only
  what is still there, which is checked too; and the first copy is removed. There
  are never more than two copies at a time, as root makes its own after that. If
  the disk is full, the command says how much room it needs.
- **A working directory that is left may still hold the first copy.** Only root can
  reach it. It is left if the tool is killed outright, if the one-off may still use
  it, or if something in it can't be removed; and a power cut may bring it back if
  its removal could not be flushed. Whatever names it, this backup or the next, says
  that it may hold who is signed in: delete it once no backup runs, and copy it
  nowhere.
- `backup DIR`'s last words say that everybody signs in again.
- **After such a backup is put back, everybody signs in again.** Nothing else is
  lost: a session holds nothing that is not made anew at sign-in.
- **An update's [snapshot](#the-snapshot) keeps them** (`--keep-sessions`). It
  never leaves root's own state directory, and a release that fails at night
  should sign nobody out.

**Publishing** (R-DUR-21, R-DUR-22, R-OTH-10, R-OTH-11). Any process of
the image's user can change any name in the working directory, or write
the copy, at any moment, so the copy's name is resolved once: it is
opened from the working directory's descriptor with no link followed,
and only that descriptor is read after. It must be a regular file with one name, owned
by 10001 (so root never reads, through a link that user left, a file the
user could not read itself). Root copies it into DIR's filesystem, whose
reserved blocks root may use, so its size is bounded too: no more than 2
GiB (`backup.LARGEST`, the [disk budget](../deployment/spec.md#disk-budget)'s
1 GB for the portal's database with as much again as margin). That cap
alone bounds what root writes. A sparse copy is not refused: a file's
blocks (`st_blocks`) are no sure sign of a hole, as ZFS counts a write's
blocks only when its transaction group commits, seconds later (`fsync`
does not hasten that), and btrfs or ZFS compression can shrink a real
copy as far, so such a check could refuse a real backup.

**A known bound.** A database over 2 GiB cannot be backed up with this
command: the refusal says so, with the database's size and the limit
("The database is N bytes …; backups are limited to 2 GiB (2147483648
bytes) …"), and nothing is backed up. Sync's own command looks first, before it
writes two copies: at the live database without its free pages, which no backup
has. A database over the disk budget's
1 GB but within 2 GiB is backed up, though its copies are larger than the
budget counts (DIR needs twice its size free while the backup runs, and
the copies of it for going back by hand, 14.5, are as large).

The copy is never made root's: giving the image's user's file to root
would leave any descriptor or shared writable mapping that user opened
earlier able to write the published backup, and a hard link it made
before the change would give the backup a second name. Instead root
makes a new file of its own in DIR, through DIR's descriptor, root's
0600: with no name (`O_TMPFILE`), or, only where the filesystem or
kernel cannot make one (`EOPNOTSUPP`, `EISDIR`), exclusively at
`.parishkit-sync-backup.PID-TOKEN.tmp`, the working directory's name
with `.tmp` after it, which is removed on every path (one a power cut
leaves is named by the next backup, as a working directory is). Root
`fstat`s the image's user's copy through its descriptor, copies into its
own file exactly that many bytes and no more (`Durable.copy_open`, so a
writer that never stops cannot fill DIR's filesystem), within 30
minutes (R-DUR-20), and `fstat`s it again: a size that
changed either way (fewer bytes read, or another size after) refuses
the backup, nothing published. SQLite's header is then checked in
root's own copy, by reading its first bytes back (`pread`); no file is
ever opened with SQLite as root on the host (`quick_check` runs in the
one-off). Root's copy is flushed, then linked from its descriptor into
DIR under the first free name of `sync-STAMP.sqlite3`,
`sync-STAMP-2.sqlite3` up to `-100` (STAMP the backup's start,
`%Y%m%dT%H%M%SZ`), never over anything; the new name must then be that
file by device and inode, or it is removed and the backup refused (see
[Durability](#durability)). Its temporary name, if it has one, is
removed (it was flushed into DIR before the link); if that removal
fails, the published name stays and the message names the temporary as
a second name of the backup, to remove. The file must
then have exactly one name (two when its temporary could not be
removed): root made it with none, in a directory
only root can change, so another name is refused, the new name removed
and the image's user's copy left as below. Root's copy is flushed again
after the link, so its new link count is on the disk on any filesystem
(ext4 and XFS carry it with the directory's flush), then DIR is flushed,
before "Backed up" is said; either flush failing names the published
file and says not to rely on it.

**What root's copy proves.** Only that the published file cannot be
reached through anything the image's user held: no descriptor, mapping
or link of that user's names it. It does not prove the content
untampered: the image's user may write its copy while root reads it, and
a write that keeps the size is not seen. That is acceptable, and the
copy must never be read as more, because the image's user is the
portal's own user and can write the live database directly; a backup
whose bytes it shaped gives it nothing it lacks. The size check stops an
unbounded copy, not tampering, and the header check refuses a file that
is not SQLite's, nothing more.

**Kept copies.** Once root's copy is flushed, any failure to publish it
(all names taken, a link that failed or reached another file, DIR not
flushed before the link) keeps it: it is linked from its descriptor
under the first free `sync-STAMP.recovery.sqlite3` (or `-2` to `-100`
before `.recovery`), it and DIR are flushed, and the message names that
file, root's 0600, and its temporary name too if that could not be
removed. DIR not flushed after the publishing link names the
published file, saying not to rely on it. Before root's copy is flushed
(DIR's filesystem full, root's copy not made, not filled or not
flushed), or when it cannot be kept so, the image's user's copy is left
in the working directory, and the message says plainly that this path is
unverified and may not be the backup: no name the image's user can
change is ever said to hold the checked copy. A copy refused (not a
plain file, a size that changed, not SQLite's) is not kept. The working
directory is removed, its files by name, once the one-off is gone and
nothing is left in it; one the one-off may still use is left and named.
Removing by name there is safe: `unlink` and `rmdir` act on the name
alone, in a directory only the image's user and root can change, and
follow no link. The rest of what the image's user can write is touched
only through descriptors as above; the keyring (10001's) is listed by
its path, whose components are all root's, and never read.

**The keys.** A backup holds no master key. After publishing, the
command lists the key IDs from the keyring's file names (`ID.key`) on
the host side, never a key's contents; an empty or unreadable keyring is
a warning and status 1, since the backup's credentials could not be read.

**The restore's one-off** (an update that [goes back](#going-back) runs it, by
`calls`; `backup.restore_call` is for `--go-back`, 14.5). The tool stages its copy at
`/var/lib/parishkit-sync/restoring/sync.sqlite3` (`backup.stage_restore`:
SQLite's header checked first; the directory `root:10001` 0750, the copy
`root:10001` 0440, made so and flushed with its directory, the copy
bounded by the deadline), then runs a one-off with no network, the data volume,
`sync.yaml` read-only and the staging directory at `/parishkit/restore`
read-only, running `parishkit-sync restore
/parishkit/restore/sync.sqlite3`, with no keyring. Sync's `restore`
opens the copy read-only and immutable and refuses it unless it passes
`quick_check` and holds Sync's tables and core migrations (an empty or
foreign SQLite file would pass SQLite's own checks and empty the live
database). A newer release's database is whole, and is refused with a status of its
own, 5: one with a migration that the image does not know, or with a module's newest
settings in a newer form than the image's own (`config_version`). Its words say what
to do first, and name what is unknown last. One that lacks migrations is taken, and
`migrate`, which follows, brings it up.
`restore --check` is this look alone. A file that lost its end is refused by its
size, as SQLite's check may pass it: it has to have all the pages that the database
counts. Then `restore` puts the live database in DELETE mode, copies with the
backup API, puts it back in WAL mode (refusing, after the copy, if SQLite
does not answer `wal`) and checks it, so a copy with another page size
restores. SQLite cannot leave WAL mode while another connection has the
database open: it says the database is locked, or keeps WAL mode and
returns that without raising. A database already in DELETE mode leaves
it whoever has it open, so the restore then takes an exclusive lock and
lets it go at once, never waiting (busy timeout 0): a connection reading
or writing holds a lock and is found; one open but idle in DELETE mode
holds none and cannot be seen, and the copy's writes then take SQLite's
locks as any writer's would. Any of these refuses ("Sync's database is in
use. Stop Sync first.") before writing anything, so a portal left
running never has a copy written under it. A database that can only be read is
refused in SQLite's own words. SQLite writes the copy in one transaction, so a
full disk leaves the old database as it was, and the message says so. If anything
fails after that, the message says that the backup is in place.
The staging is root's and not writable by the image's user, so the host
works there by path. `backup.clear_restoring` removes the staging
by those names only. The host command's hold mode refuses a restore's
call; the updater's accepts it.

## Testing

### The host boundary

The flows never touch the machine directly. Every effect goes through one
`Host` object: running a program (to `supervise`), the filesystem
primitives (for `durable`) and plain reads, `/proc` reads, the clock,
randomness, the process's IDs, user ID and environment, and the terminal.
The real `Host` is built only by each tool's entry point, rooted at
`/`, and has no test hook: no environment variable redirects a path or
skips a check. Tests build a `FakeHost`, the shared one
(`tests/hosttools/fakehost.py`) given the product's check of every call
and its fake programs (Sync's is `SyncHost`, in `tests/sync/host`):

- **Fake programs** for Podman, systemctl, getent, cosign,
  curl and the rest, as Python objects with state (containers, images,
  units, jobs, packages), answering exactly as the real programs do,
  including their "absent" statuses and their failures. Each fake
  arrives in the pull request whose flow first uses it. The fake curl
  models none of curl's flags: each call ends as its test scripts it
  (status, output, the file written, in place over a file already
  there, as curl's `-o` writes, or as a new file of its own), and tier P
  proves what the flags do, and that `-o` writes in place.
- **The power-cut model** above.
- **Determinism:** the fake clock, randomness and IDs make every run of a
  scenario the same, so the sweep's failures reproduce.
- **A fault sweep:** each scenario (first install, upgrade, rollback with
  a backup, rollback with the snapshot, another backup named while one is
  unfinished) runs once cleanly to list every host operation; then, for
  each operation, it is run again with a failure there, an interrupt there
  and a power cut there (in each combination the model allows), followed
  by the retries, checking after each: the hold, the record, the snapshot
  and `snapshot.for`, the rollback copy, the one-offs, a message that names
  the way out, and the reboot invariant (R-DUR-25). It runs on every change
  in the `sync-tests` job, which has a 15-minute limit, within a budget of
  5 minutes for the whole sweep; a pull request that would exceed it runs a
  sample there and the whole sweep in a job of its own.

### Tiers

1. **Logic tests** (tier L; most of the suite): the flows against
   `FakeHost`, the power-cut sweep, `supervise` against a recording
   `Syscalls`, parsers, messages. They start no program and send no signal.
   A guard armed for every such test, and every structural test, proves it:
   an audit hook (`sys.addaudithook`, which aliasing cannot dodge) records
   any process start or signal, and the few calls without an audit event
   (`signal.pidfd_send_signal` among them) are replaced to record too, in
   each module that exports them (`signal` and `_signal`,
   `_posixsubprocess` and `subprocess`, `os` and `posix`, and cffi's
   `_cffi_backend`); the test fails if anything was recorded, even if the
   code caught the error. It is armed for the module's import and
   collection and for the test's whole run, its fixtures of every scope
   included (no fixture there may outlive a module, which a test checks;
   session fixtures of other conftests run under it when a guarded test is
   the session's first or last), and for the teardown an interrupted run
   (Ctrl-C, `pytest.exit`) defers to the session's end; only for the tests
   of its own directory; and each arming is undone exactly, so it never
   outlives its test. The guard has failing examples of its own (a test
   that starts a process, one that sends a signal, one that catches the
   error), which must fail. It is the second line of defence after the list
   of files allowed off Linux and the structural rules. What it cannot see:
   a call through a ctypes function pointer opened before it was armed
   (CPython raises `ctypes.call_function` only from private helpers), or
   through a cffi library a compiled or out-of-line cffi module opened,
   armed or not (no file of the tests' directory but the guard's own
   imports either, which a test checks; the structural tests keep both out
   of the package), a C extension calling kill(2) or fork(2) itself, a
   signal the process sends itself through `faulthandler`, the SIGWINCH a
   terminal sends its foreground group when a test resizes it, a reference
   to a replaced call bound before the guard was installed by code other
   than the package and its tests (which the structural tests keep from
   naming those calls), code that deliberately empties its stack, the
   tests' own `__init__.py` and conftest and what the conftest imports
   (only the guard and the gate, which a test checks), a run with
   `--noconftest` (or a `--confcutdir` below the tests' directory), which
   loads neither guard nor gate, and work a test leaves to run after it (a
   thread, an atexit handler, a finaliser).
2. **Process tests** (tier P): `syscalls`, `locks` and the holder against
   real child processes, real signals and real lock files, and the real
   filesystem adapter against real files, as root. They are
   collected only on Linux with `PARISHKIT_RUN_SYNC_PROCESS_TESTS=1`, which
   only their CI job and the container recipe set, and they run in a PID
   namespace of their own (a container), so even a mistaken broadcast
   reaches only the sandbox. Their harness also refuses, before the call,
   any signal to a target it did not start (R-PROC-16). Their CI job lands
   with the first of them. The download tests run Ubuntu's own curl (8.4.0
   or later; a node fails without it, never skips) against a local TLS
   server, a child the test starts, with certificates of two throwaway
   authorities the test makes with `cryptography`; `--max-filesize` is
   proved with a length, without one, and for a chunked body, and `-o`
   into the file `write_by` made writes it in place (its inode, owner and
   mode kept), a 404 or a file too large leaving the old one. What proves
   curl's environment closed is an `OPENSSL_CONF`, an `SSLKEYLOGFILE` and a
   curlrc that would each change the answer; the certificate and proxy
   variables they also set are ones the flags override anyway. The one
   named departure: the Podman fact (that
   conmon and aardvark-dns leave the Podman client's group, see
   [Processes](#processes-and-signals)) needs Podman, and Podman nested in
   the tier P container would need `--privileged`, so it runs on the CI
   runner itself, as root as on the hosts, in a job of its own,
   `sync-podman`. Its tests are in a directory of their own, collected
   only on Linux with `PARISHKIT_RUN_SYNC_PODMAN_TESTS=1` and in GitHub
   Actions; only that job sets the variable, it collects nothing else,
   and tier P's job never runs Podman. The test process sends no signal
   (its harness refuses every one, with a failing example for each
   refused call). It starts Podman, which pulls one pinned image through
   mirror.gcr.io, creates one network (and with it aardvark-dns) and runs
   one container, all named for the run, and a short `sleep` as a
   control; it removes the container and the network by exact name. The
   job's one signal is Podman's own: `podman rm --force` kills its
   container. The same job proves, with the same image, the Podman
   answers the installer reads (task 7.2), each call run as the installer
   runs it (absolute path, base environment, standard output and error
   apart): `podman image inspect` prints a JSON array of one object, with
   `Architecture` and the image's labels in both `Config.Labels` and
   `Labels`; `podman create --log-driver none --pull=never --name NAME
   --network none IMAGE` (never started) and then
   `podman cp NAME:/etc/. DIR` copy the directory's contents, root's
   files as root's and the `os-release` link as a link, and leave `DIR`
   itself root's and 0700 (`docker cp` gives a destination the source
   directory's metadata; task 7.2f relies on this fact to keep its work
   directory root-only, R-OTH-10, or re-checks the mode after the copy
   if the fact fails), and
   `podman rm --force NAME` removes it by exact name; and the quadlet
   generator (`/usr/lib/systemd/system-generators/podman-system-generator
   --dryrun`, with `QUADLET_UNIT_DIRS` naming a directory with one
   `.container` unit) ends with status 0, logs only the
   `quadlet-generator[PID]: Loading source unit file PATH` line on
   standard error, and prints the unit's `---NAME.service---` header on
   standard output, the only parts of its output the installer's dry run
   reads. A runner without the generator fails the job.
   It proves the [waits](#the-hooks-calls) too, with the runner's own systemd:
   what each loop reads of a real unit and container, from held to healthy to
   down, and that restarting a network's service makes again a network that
   somebody removed, where starting it does not. For these it installs one
   network or one container unit at a time in `/etc/containers/systemd`, which is
   where Podman 4.9.3's generator looks, named for the test. It fails if a file
   of that name is there already, and stops and removes each by exact name. It
   proves too that systemd keeps its count of restarts through a stop in a crash
   loop and the next start, and that `reset-failed` clears it.
   Sync's release evidence does not require the job, so a run
   in which it was skipped or is missing still counts; one in which it
   failed does not, as for any failed Sync job: a red fact means the
   design's assumption must be proved again (after a runner image changes
   Podman, say), with a pin update.
3. **Structural tests** (tier S): the rules below, over the source, with
   `ast`.
4. **End-to-end** (tier E): the real installer on a disposable machine (see
   below).

Elsewhere, files of tiers P and E are left out at collection, never
skipped or an error, with one line in pytest's summary saying so, so
`python -m pytest tests --ds parishkit.sync.settings.test` keeps working on
any developer's machine; their CI jobs (which set
`PARISHKIT_RUN_SYNC_PROCESS_TESTS=1` or `PARISHKIT_RUN_SYNC_E2E_TESTS=1`)
check that the files were collected. Such a file named on the command
line is refused with a collection error, before its module is imported.
pytest imports a named directory's conftest, and with `--pyargs` a
package's `__init__.py`, before that, so every module of tiers P and E
calls `tiers.require` first, which refuses to load it anywhere else (a
test checks).
Whether tiers L and S may run on a developer's Mac is the maintainer's
decision. They are built so they could: which files are eligible is an
explicit list that fails closed (a file not on it is not eligible), and
every eligible file is a tier L or S test or one of their helpers. Until
that decision, tests that start a tool run only in a container or Linux CI
(R-PROC-17).

### Structural tests

Each is a short `ast` test over both packages (`src/parishkit/sync/host/`
and `src/parishkit/hosttools/`) and the fake host's harness (in
`tests/hosttools/` and `tests/sync/host/`), with a failing example of its
own. They check names only: each module declares the sensitive names it
may use (an allowlist), and a name a module did not declare fails, so a
call nobody thought of fails closed.

- `syscalls` alone names spawning, signalling, waiting and reaping
  (`os.posix_spawn*`, `os.fork*`, `os.exec*`, `os.kill`, `os.killpg`,
  `os.waitid`, `os.waitpid`, `os.pidfd_open`, `signal.pidfd_send_signal`,
  `signal.pthread_kill`, `signal.raise_signal`, …) and nothing else
  imports `subprocess`, `pty`, `multiprocessing`, `asyncio`, `ctypes` or
  `cffi`;
- the real host's filesystem adapter alone names writing, renaming,
  linking, removing, changing modes or owners, and making directories
  (`open` for writing, `os.open`, `os.rename`, `os.replace`, `os.link`,
  `os.unlink`, `os.rmdir`, `os.mkdir`, `os.chmod`, `os.chown`,
  `os.truncate`, `os.symlink`, `shutil`, `tempfile`, the `pathlib`
  writers, `sqlite3.connect`, …);
- `durable` alone calls the filesystem primitives (`fs_…`) of the adapter
  it is given, so every write goes through it (R-DUR-2);
- `locks` alone calls the lock holder's primitives of the `Syscalls` it
  is given (starting a member of its own group, signalling one child,
  looking at its own group, ending itself by a signal, reading the locks
  its holder mode inherited), so the tool signals nothing but a child's
  group (R-LCK-8, R-PROC-4);
- the host alone reads the environment (and each entry point, for its
  holder mode's, from tasks 6.1 and 7.1); `syscalls` passes on the
  environment it is given;
- no module uses another object's private names (`._name` on anything but
  `self`, `cls` or a standard module), so none reaches into `durable`'s
  helpers (`disk._discard(path)`);
- every call that may be `durable`'s atomic write names its target as
  `paths.NAME`, a name in `paths`' table of files written atomically, so
  the sweep knows every leftover's name (R-DUR-26); any other target, or
  a write passed on uncalled, fails;
- `paths` and `layout` alone hold host paths; the host alone reads
  `/proc`;
- `output` alone writes messages;
- the one exception to these is `runtime`, which runs before any module of
  the package may be imported: it reads the kernel's name
  (`/proc/sys/kernel/ostype`) and writes its own refusal;
- imports: the standard library and the package only;
- no module reaches the network (`socket`, `ssl`, `http`, `urllib`,
  `ftplib`, `smtplib`, `xmlrpc`, `asyncio`, `imaplib`, `poplib`,
  `nntplib`, `telnetlib`, `multiprocessing.connection`), and only
  `download` names `CURL` (`layout`'s, which `paths` re-exports; and
  the fake host, which maps it to its fake), so every download is its
  call (R-OTH-8).

What a call must contain is checked at run time where it is made: the host
refuses a `podman run` or `podman create` without `--log-driver none`
(and `--rm` and `--pull=never` for `run`), and a `sqlite3` database is
opened read-only (`mode=ro`) unless the flow writes it. `oneoff.check`
makes the Podman check, in the real host and the fake alike, before
anything starts: for any program named `podman`, held or not (a held
call's program is the one after its holder's arguments), those flags must
be the first options, in that order (`run --rm --pull=never --log-driver
none`, `create --log-driver none`), so none can be hidden as another
option's value or in an image's arguments. The options after them are
read as Podman's flag parser (pflag) reads them, by arity, from a table
of the options the flows write (`oneoff.OPTIONS`): one that takes a value
takes its `=value` or the next argument, whatever that looks like (so
`--name --rm` names a container `--rm`, and `--name --` ends nothing),
and a flag takes nothing and is written bare. Any other option, or
another form of one of these (`--env`, a short `-v`, `--rm=false`), is
refused: its arity unknown, so would be where the image is. The image is
the first argument that is not an option, or the one after a `--` read
where an option would be; a call with none is refused. Podman's flag
parser takes a repeated flag's last value, so any later `--rm`, `--pull`
or `--log-driver` (`--log-driver` only, for `create`), in any spelling
(`--pull always`, `--log-driver=journald`), before the image is refused
too, so the required flags are the ones Podman acts on; `--log-opt` is
not in the table, so it is refused as any unknown option is. Podman reads
no options of its own after the image (`run` and `create` take none
there), so what follows it is the image's command. A command given as
`container run` is refused, as is one starting with an option.

No tier L or S file names a call that starts a program or sends a signal
(the structural tests' process names), but the guard, its failing
examples and two tests that quote such a name, each named with what it
may use; a test checks that each such exception is still needed. So no test of those tiers can reach Podman,
Docker or systemctl even before the guard would see it. The fake host
answers a program only through its fake (`FakeHost.programs`); a program
with no fake fails the test.

### End-to-end

The end-to-end test runs only on a disposable Ubuntu 24.04 machine (a CI
runner or a throwaway VM) that a provisioning step marked as disposable
with a sentinel file naming the run; without the sentinel for its run, it
refuses before looking at anything else. It never cleans up: the machine
is thrown away. So it needs no claim, takeover or removal of earlier runs
(R-LCK-15, R-OTH-15). It scrubs every setup code it saw from what it
prints, since CI logs are public (R-OTH-3). It runs in its own CI job,
only when host-tooling paths change and on full runs.

### What happens to the bash checkers

The bash branch carried about 4,700 lines of checkers (`helper_rule.py`
and its pins, most of `test_signal_guard.py`, the end-to-end test's text
scanners) that existed because bash could not be trusted with processes,
quoting or writes. They are not carried over: the two layers, the guards
and the structural tests above replace them. The collection gate for
tiers P and E is added in the first pull request, modelled on the bash
branch's. `smoke.sh`'s own guards in `test_image.py` stay while `smoke.sh`
stays bash.

## Requirements

These carry the durability and safety findings of the bash installer's
fourteen review rounds, revised for this design. Each is proved by tests
in the pull request
[tasks](../deployment/tasks.md#installer-and-host-runtime-2225) names.
*(New)* marks one the bash never met; *Retired* marks one this design
makes unnecessary, kept so its number is not reused.

### Durability and power cuts

- **R-DUR-1** Every file that says which release the database is, or is
  the one copy of a database (`state.json`, `changing`,
  `snapshot.for`, the snapshot, a rollback copy and its `.for`), is written
  by atomic write, or gets its name only once it is whole and flushed.
- **R-DUR-2** Every write under the host's state goes through `durable`
  (the structural tests), so none can bypass R-DUR-1.
- **R-DUR-3** An empty or cut-short file is damaged, never "none": an
  empty pending list means everything is pending, an empty `snapshot.for`
  names no release, an empty or damaged `state.json` or record is refused.
- **R-DUR-4** The hold barrier: once Sync is stopped and before the
  snapshot or any unit is written, the hold and its directory are flushed,
  also when the hold is an earlier run's.
- **R-DUR-5** The change barrier: before a restore or `migrate` first
  touches the database, `changing`, the snapshot, `snapshot.for` and their
  directory are flushed, also by a retry that finds the record already
  written.
- **R-DUR-6** The release barrier: before the hold is removed,
  `state.json`, every unit, the Caddyfile, `sync.yaml`, the host command
  and their directories are flushed. *On the shared tools* the `changing`
  record is flushed in `state.json`'s place, which is written later
  (R-DUR-15).
- **R-DUR-7** *(New)* A rollback copy and its `.for` are flushed before
  their renames, and `rollback/` (and its parent when just made) after
  them, before anything touches the database or replaces the snapshot.
- **R-DUR-8** *(New)* The snapshot is made in one order: `snapshot.for`
  removed and the directory flushed; the old snapshot removed; root's new
  copy flushed, then given its name, and the directory flushed; and only
  then `snapshot.for` written, which names the release, its image and the
  copy's size and sha256, and flushed.
- **R-DUR-9** A snapshot without `snapshot.for` counts as none, and the next
  one removes it. Whoever reads a snapshot first compares its size and
  sha256 with `snapshot.for`, and refuses before any change if they differ.
  (The bash's swap marker, which finished a cut swap later, is gone: no run
  has an old snapshot to protect while it makes a new one.)
- **R-DUR-10** `snapshot.for` always names the release whose database the
  snapshot holds; a `--rollback` given the snapshot restores it only if
  `snapshot.for` names the image being installed.
- **R-DUR-11** One snapshot is kept, and free space is checked first. An
  update removes the last one before it downloads anything, while the
  release that runs has its own database. An unfinished change's snapshot
  is never removed or replaced once its `migrations` is not `none`. While it is
  `none`, no migration has touched the database: a `--resume` then makes a new
  snapshot in the old one's place, so that going back loses nothing that the
  old release wrote since.
- **R-DUR-12** A `--rollback`'s backup is copied (in chunks, against a
  deadline, space checked) into `/var/lib/parishkit-sync/rollback/`,
  root's 0600, before Sync is stopped; only that copy is restored; it
  outlives failed runs; a replacement copy counts only once complete, and
  the earlier copy and its record stay until the record names the new
  one; cleanup removes only `.partial` files and R-DUR-26's leftovers.
- **R-DUR-13** A change records and flushes before retiring other copies;
  a copy goes only if its backup still holds the same and can be flushed,
  else it is kept as `kept-TIME-RELEASE-NAME` and the run says where and
  with which release to restore it.
- **R-DUR-14** Every change of release, rollback and first install is
  recorded in `changing` before the database is first touched, and the
  record is removed only once `state.json` names the release the change
  ends on and the hold is gone. The record's form is in
  [State files](#state-files). *On the shared tools* the core writes it, in
  its own form, and one record covers a change and its rollback; a first
  install has the mark in `answers.json` instead.
- **R-DUR-15** `state.json` naming the new release is written right after
  a successful `migrate`; `https_verified` becomes true only after the
  HTTPS check. *On the shared tools* `state.json` is written only after the
  health check, HTTPS included, so there is no `https_verified`; until then
  the `changing` record names the release.
- **R-DUR-16** The start hold is placed before Sync is stopped for a change
  (on a first install, before any unit is installed), removed only after
  R-DUR-6 right before Sync starts, or when a stop or snapshot fails while
  nothing of the new release is installed (the old release then starts
  again). A failed run leaves it. Every container unit that Sync ships has
  its condition, which a test holds over all of them.
- **R-DUR-17** After starting Sync, the tool checks that the hold is gone
  and every container unit of Sync's that is installed is active and healthy,
  never the start's status alone.
- **R-DUR-18** Host files are installed only when content, mode or owner
  differs; a failure leaves the installed file intact; a retry after a
  power cut writes emptied files whole again.
- **R-DUR-19** The restarts and reload a change needs are recorded in
  `pending` before the change is installed and cleared one by one as they
  succeed; a list that cannot be read is everything pending. The list's
  form is in [State files](#state-files).
- **R-DUR-20** A flush is named, and one that fails stops the run (except
  R-DUR-13's kept copy). Copies and comparisons of database files are
  bounded by a deadline.
- **R-DUR-21** A backup is flushed, and its directory, before it gets its
  name and before "Backed up" is said.
- **R-DUR-22** A backup is published by `link` to a new name, never over
  anything; an interrupted backup leaves no file of a backup's name; any
  failure, all names taken included, keeps the copy and names it.
- **R-DUR-23** The keyring and cosign are made atomically beside their
  final names; no temporary outlives a failure or an interrupt. cosign's
  temporary is a file, `.cosign.TOKEN.tmp` in
  `/usr/local/lib/parishkit-sync`, made by `durable` and filled by curl
  (R-DUR-26 sweeps it); the keyring's is a directory,
  which `create-key` fills in a container, so R-DUR-26's sweep of files
  does not reach it: a power cut's leftover one is removed by its exact name
  ([The keyring and the settings](#the-keyring-and-the-settings)).
- **R-DUR-24** *Retired:* the end-to-end test keeps no record of what it
  made; its machine is thrown away (see [End-to-end](#end-to-end)).
- **R-DUR-25** *(New)* The reboot invariant: at every point of every flow,
  whatever a power cut leaves, if no hold survives, the units that survive
  run the release whose database the data volume holds, and `state.json`
  names it. *On the shared tools*, `state.json`, the `changing` record or a
  first install's mark names it.
- **R-DUR-26** *(New)* The installer (and the updater), holding the
  deployment lock exclusively, removes an atomic write's power-cut
  leftovers before its first write; a host command, which holds the lock
  shared, does not. A leftover is `.NAME.TOKEN.tmp` beside NAME, where
  NAME is one of the files written atomically (the table in `paths`) and
  TOKEN is 16 lowercase hexadecimal characters, found by those exact
  names. Only regular files are removed, no link is followed, and the
  removal goes through `durable`; nothing else is swept. Every
  directory is listed, and each leftover looked at, before any is
  removed, so a listing or look that fails refuses with nothing
  removed; anything at a leftover's name that is no regular file is
  left and said ([The installer](#the-installer)). *On the shared tools*
  Sync's hooks make this sweep, before Sync's own first write: the core has
  none, and writes its log, saved answers and records before.

### Locking

- **R-LCK-1** The installer (and the updater) hold the deployment lock
  exclusively for their whole run; a host command holds it shared. *On the
  shared tools* they, and `--go-back`, take the server-wide lock
  first.
- **R-LCK-2** A second installer is refused, saying how to find the holder.
- **R-LCK-3** While a host command holds the lock, the installer waits a
  bounded time, interruptibly, then refuses with nothing changed.
- **R-LCK-4** The installer holds the intent lock for its whole run; a
  host command probes it and refuses while it is held; the installer
  tolerates a probe's momentary hold.
- **R-LCK-5** A host command never queues behind the installer.
- **R-LCK-6** Lock files are root's 0600, never links, never deleted.
- **R-LCK-7** A lock's only answers are taken and held; anything else is
  unknown, and refused.
- **R-LCK-8** A call that may still act after its tool is killed keeps the
  lock until it ends, through its holder; the program never holds it.
- **R-LCK-9** A one-off's Podman client keeps the lock, through its holder,
  until it exits.
- **R-LCK-10** *Retired:* the installer runs its own one-offs; it never
  calls the host command.
- **R-LCK-11** No child gets a descriptor it does not need; no Podman call
  gets a lock.
- **R-LCK-12** The installer refuses while any one-off exists, on every
  run, and looks again just before the database is first changed.
- **R-LCK-13** *Retired:* with one host command at a time (R-LCK-16), any
  one-off found while none runs is a leftover, so no note of them is kept.
- **R-LCK-14** *Retired:* no host-command child of the installer to wait
  for (R-LCK-10).
- **R-LCK-15** The end-to-end test refuses to run without its run's
  disposable-machine sentinel.
- **R-LCK-16** *(New)* One host command runs at a time: a second refuses at
  once, naming the first; a host command refuses while any one-off
  exists, saying to wait for it, and how to remove one that stays and neither
  migrates nor restores the database.

### Process and signal safety

The `PS-R-…` rules cited are ParishKit's
[process-safety rules](../../process-safety/spec.md).

- **R-PROC-1** Every program runs under a limit and a grace; a timeout is
  reported with what, the limit and the elapsed time (PS-R-012, PS-R-014).
- **R-PROC-2** HUP, INT and TERM are acted on at once, also mid-call: the
  call is stopped, cleanup runs, the exit is 128+signal; a Ctrl-C at a
  terminal call reaches the call (PS-R-016).
- **R-PROC-3** Stopping is TERM, then CONT (a stopped member acts on TERM
  only once resumed), the grace, KILL to the group, then reap (R-PROC-6)
  (PS-R-013).
- **R-PROC-4** Only children this process spawned are signalled, through
  their pidfds; a group only as [Processes](#processes-and-signals)
  states (its own spawned child's group, greater than 1, not ours, still
  that child's); no PID or group ever comes from output, a file or the
  environment (PS-R-006, PS-R-008).
- **R-PROC-5** Nothing is signalled once it may have been reaped (PS-R-009).
- **R-PROC-6** A group is signalled only while its leader is unreaped, and
  the leader is reaped only once the group has no running member
  (PS-R-009, PS-R-013).
- **R-PROC-7** A terminal call reads the terminal as the foreground group
  and keeps its limit (PS-R-012).
- **R-PROC-8** A signal that arrives while a child is being started stops
  that child once it is recorded, and only it (PS-R-016).
- **R-PROC-9** Once a signal arrives, later ones are counted, never set to
  "ignore", and cleanup runs to its end, every step tried (PS-R-016).
- **R-PROC-10** A one-off whose client ended any way but cleanly is removed
  by its exact name; until then it counts as running; a removal that fails
  is said, naming it (PS-R-010).
- **R-PROC-11** What a run killed outright left (extraction containers,
  working directories, `.partial` files) is found by exact name and
  removed by the next run; an atomic write's temporaries, by the next
  installer run, as R-DUR-26 says (PS-R-010).
- **R-PROC-12** *Retired:* no host-command child of the installer
  (R-LCK-10).
- **R-PROC-13** A reader that has gone neither kills a run nor stops its
  cleanup (PS-R-005).
- **R-PROC-14** A signal ignored or blocked at start is still handled;
  children start with an empty mask and default dispositions
  (PS-R-003, PS-R-016).
- **R-PROC-15** *Retired:* no host-command child of the installer
  (R-LCK-10).
- **R-PROC-16** The process tests run in a PID namespace of their own, and
  their harness refuses any signal to a target it did not start (PS-R-017).
- **R-PROC-17** No test that can start a tool or reach a signal runs
  anywhere but in its CI job or a container; elsewhere it is left out at
  collection, saying so, never skipped, and one named on the command line
  is refused before its module is imported (PS-R-018).
- **R-PROC-18** *(New)* `SIGCHLD` is at its default before any child
  starts, whatever the tool inherited (PS-R-003).
- **R-PROC-19** *(New)* A group that KILL and a grace do not empty is
  reported (what, limit, elapsed) and its leader left unreaped; nothing is
  then signalled by number. The tool exits with status 1, saying the run
  did not finish and naming the call. The group's number cannot be reused
  while any member is left. The next run is refused while a holder still
  holds the lock, while systemd has a job for Sync's units (R-PROC-20) or
  while a one-off exists (R-LCK-12); a stuck process that does none of
  these is not detected.
  This is the exception
  [PS-R-015](../../process-safety/spec.md#limits-stopping-and-reaping)
  allows, named here for Sync's host tools: every child is waited for and
  reaped but the leader of such a group.
- **R-PROC-20** *(New)* systemd's units are started and stopped without
  blocking and polled against a deadline; a run waits, bounded, while
  systemd has a job queued or running for Sync's units, then refuses
  (PS-R-012).
- **R-PROC-21** *(New)* Children get a constructed environment and write
  their output to files, never to a pipe (PS-R-002, PS-R-005).
- **R-PROC-22** *(New)* A call's output is bounded (a quiet call's is
  its standard error alone): its file is watched while the call runs, a
  stop's grace included, looked at once more when its leader ends, and
  by a held call's lock holder too; once it holds more than 4 MiB the
  call is said and stopped (TERM, CONT and KILL with no grace between,
  or KILL at once mid-grace) and fails; at most that much is read back,
  with a line saying how much was cut. The cases left unwatched are
  named in [Processes and signals](#processes-and-signals). PS-R-005
  sends output to a file; this adds the bound.

### Refusals and state checks

- **R-REF-1** A `state.json` that is not a plain, root-owned, whole file
  with its fields exactly once and valid ([State files](#state-files)) is
  refused, in the same words by the installer and the host command.
- **R-REF-2** A missing `state.json` on a host that holds an installation
  is refused, never taken for a first install; a held host with
  `state.json` lost says to stop and ask for help
  ([#2579](https://github.com/epiphany40223/parishkit/issues/2579)). A
  first install that never finished (its mark in `answers.json`, and nothing
  a first install never makes: the snapshot, a `changing` or `handoff`
  record, anything in `rollback/`, or `rollback/` itself if it is not a
  directory that can be listed) holds no installation: that installer is
  run again.
- **R-REF-3** A damaged `changing` record is refused: nothing is changed, and
  the words say to stop and ask for help
  ([#2579](https://github.com/epiphany40223/parishkit/issues/2579)), with what
  to have ready, none of it secret. **They never say to move the record aside,
  and no later text may:** without it, the hold and `state.json` look like a
  repair cut short. A repair would then start the release that `state.json`
  names, the older one, perhaps on a database that the newer one has migrated.
  With `state.json` missing too, R-REF-2 decides: only an update writes a
  record, so even a damaged one marks an installation.
- **R-REF-4** While a change is unfinished, only the run that finishes it
  or an allowed `--rollback` may go on.
- **R-REF-5** No downgrade but by `--rollback BACKUP`.
- **R-REF-6** The backup that a person gives must be Sync's database, and no
  newer release's than the one to go back to, which that release's own image
  says; a retry, which names none, restores the saved copy. *Changed
  (2027-01-02):* another backup given while going back is unfinished is a new
  decision, and is allowed; the earlier copy is kept (R-DUR-13).
- **R-REF-7** Test hooks exist only in test code and the test-stamped
  build: the published tools honour no environment variable or option that
  moves a path or skips a check.
- **R-REF-8** Key-based verification exists only in the test-stamped
  build, needs an environment variable and a flag there, prints a banner,
  refuses the real registry and refuses to touch an installation it did
  not make.
- **R-REF-9** Each tool refuses to run anywhere but Linux before doing
  anything else (see [Runtime](#runtime)).
- **R-REF-10** A lookup answers "absent" only by the program's documented
  absent status; anything else refuses.
- **R-REF-11** A host command refuses while a restart is pending, Sync is
  held, a `changing` record exists or going back is not ended and recorded
  (`going-back.json`), naming the command that ends it. The
  `changing` record alone is enough, since `state.json` may then name an older
  release than the database's. For going back, the installer refuses too.
- **R-REF-12** Every refusal comes before any change of the run's own and
  says "nothing was changed" only when true.
- **R-REF-13** While Sync is held, every failure under the locks names
  a command that exists and ends it ([Holding, stopping and starting
  Sync](#holding-stopping-and-starting-sync)), but for the installer's refusal of a state directory
  that is not trusted ([The installer](#the-installer)); before the
  locks nothing is known of the hold.
- **R-REF-14** Limits are bounded; only root runs the tools; an account or
  group that clashes with uid/gid 10001 is refused.
- **R-REF-15** The installer changes nothing until the administrator
  confirms at a terminal (a bounded wait) or passes `--yes`; with neither
  it refuses.

### Other safety requirements

- **R-OTH-1** Each one-off is named `parishkit-sync-run-PID-RANDOM`; an
  existing name is refused, never removed; removal is by exact name. A hook
  is given no process ID, so its one-offs' names have their number in the
  run there, and the run's ID as RANDOM.
- **R-OTH-2** Every one-off and extraction container runs with
  `--log-driver none`, enforced where the host runs it.
- **R-OTH-3** A setup code reaches the terminal only; the end-to-end test
  scrubs every code it saw from what it prints.
- **R-OTH-4** Units and one-offs are hardened as the smoke test runs them;
  only the key commands mount the keyring read-write.
- **R-OTH-5** cosign is pinned by version (the release workflow's
  `COSIGN_VERSION`) and per-architecture sha256 (x86_64's alone until
  arm64 is supported, #2958) and checked before use: one kept is hashed
  on every run; the verify commands equal the release workflow's.
- **R-OTH-6** `release.json` is untrusted: its shape checked first, the
  Sync digest trusted only after verification, the Caddy digest only from
  the verified label, values shown bounded and plain; a release published
  again with another Sync image is refused, never installed.
- **R-OTH-7** Images run by digest only; a reference cannot be read as an
  option.
- **R-OTH-8** Downloads are HTTPS only, redirects included, under one total
  deadline, with no proxy and the system's certificate authorities only,
  by `/usr/bin/curl` with a fixed argument list, `-q` first, in the base
  environment, so no curlrc and no `SSL_CERT_*`, `CURL_*` or proxy
  variable is honoured.
- **R-OTH-9** apt runs in the C.UTF-8 locale (every program's fixed
  base, `LC_ALL=C.UTF-8`) with bounded lock waits, and its failures are
  reported with its own words.
- **R-OTH-10** What the tools make is root's and not writable by others;
  the keyring is 10001:10001 0700 and its keys are never read. The
  exceptions are the image's user's own: a backup's working directory
  (10001:10001 0700, removed once the copy is published) and the
  restore's staging (`root:10001`, 0750, its copy 0440, read-only to the
  one-off). No file the tools did not make is ever given to root: a
  backup is root's own copy of what the image's user wrote, which proves
  only that the published file is out of that user's reach, not that its
  content is untampered ([Backup and restore](#backup-and-restore)).
- **R-OTH-11** Where the image's user can write, root re-checks before it
  acts and never follows a planted link.
- **R-OTH-12** Only the installer restores (*on the shared tools*, the
  updater's rollback and its `--go-back`); a non-Sync file, and a newer
  release's database, are refused before copying; a database in WAL mode with another page size restores.
- **R-OTH-13** *(New)* A unit name the image ships must match the units'
  pattern; a unit no longer shipped is stopped and removed, if Sync's own record
  says that Sync installed it ([Host files](#host-files)).
- **R-OTH-14** The swap line is added on a line of its own; a partial
  swapfile is made again. The line has `nofail` and comes last, and every other
  byte of `/etc/fstab` is kept ([The server itself](#the-server-itself)).
- **R-OTH-15** The end-to-end test runs only where its sentinel says the
  machine is disposable, and never cleans up.
- **R-OTH-16** What the installer's one-offs print reaches the install
  log, except a setup code or a key.
- **R-OTH-17** An inherited environment cannot change what the published
  tools do; the published installer installs only its own release.
- **R-OTH-18** Every run rewrites `sync.yaml`'s trusted proxies from the
  Podman network's current subnet, and keeps an administrator's own among them
  ([Host files](#host-files)).
- **R-OTH-19** `collectstatic` runs once `state.json` names the new
  release and before the hold is lifted. *On the shared tools:* once
  `migrate` has run, and before the hold is lifted.
- **R-OTH-20** *(New)* The published installer has a build-provenance
  attestation and a checksum, uploaded to a draft release before it is
  published, and is never replaced.
- **R-OTH-21** *(New)* The published installer contains no test or
  rehearsal mode.
