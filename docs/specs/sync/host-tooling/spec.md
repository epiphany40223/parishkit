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
the host command, and an installer of Sync's own that ends before it changes
Sync. That installer is never finished. The shared installer and updater
take its place, with Sync's hooks, as the
[tasks](../deployment/tasks.md#the-rest-on-the-shared-host-tools) plan and
the deployment spec's
[On the shared tools](../deployment/spec.md#on-the-shared-tools) says for an
administrator. [The installer](#the-installer) then shrinks to what the hooks
do. The task numbers 7.2e2 to 8.2 that it names are the old plan's, and the
tasks say [where each went](../deployment/tasks.md#where-each-open-task-went).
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
  found and how to fix it. The installer needs no `ssl` (B-27 asked it
  for an HTTPS client of its own): it downloads with curl, which its apt
  step installs with ca-certificates before any download, so a host
  without them gets them rather than a refusal. Then every module the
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
  at the release's name is untouched. The
  installer refuses to run from anywhere another account could change
  (see [The installer](#the-installer)), giving these same commands for
  the refused file and its own release's file name
  (`installer.checked_run` is their one copy, with `installer.checksum`
  the check's, and a test holds this spec and the install guide's task
  to it, with the file name written `parishkit-sync-install-X.Y.Z.pyz`).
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
| `questions` | the shared installer's questions, the checks of their answers, `--answers FILE` and the saved answers ([host tooling](../../host-tooling/spec.md#questions-and-answers)); Sync's installer does not use it |
| `install` | the shared install run, up to the confirmation, what a product's installer supplies, and the shared installer's entry point ([host tooling](../../host-tooling/spec.md#the-install-sequence)); Sync's installer does not use it |
| `install_steps` | the shared install run's steps that change the server; Sync's installer does not use it |
| `state` | `state.json`, the `changing` record, the start hold, the pending list |
| `jsondata` | JSON the tools did not write, read strictly: UTF-8, each name once, no NaN or infinity, numbers bounded, and lists and objects nested at most 500 deep on every Python, whatever its own `json` allows ([#3537](https://github.com/epiphany40223/parishkit/issues/3537)) |
| `releases` | the updater's: which release to install from GitHub's list (HT-R-015, HT-R-016, P-5) and what its verified record says (P-16); Sync's installer does not use it |
| `resolve` | the release an update would install, found from GitHub's list and verified, with its image (HT-R-015), and the shared installer's own release, verified the same way; Sync's installer does not use it |
| `policy` | the shared updater's policy file, its last good copy, and the timing decisions: the window, the deferral and the campaign hold (HT-R-029, P-4, P-6, P-9, P-17, P-21) |
| `timer` | the shared updater's timer: where an update run reads, keeps and decides by the policy, its questions of systemd, what `--now` skips, and the timer's units ([#3574](https://github.com/epiphany40223/parishkit/issues/3574)) |
| `statefiles` | the shared updater's own `state.json`, `changing` and `handoff` records and status file, in Sync's field names |
| `hooks` | the shared updater's hook contract: the hooks' table, a product's module and the check that refuses a defective one |
| `handoff` | a hand-off's receiving side: the locks it passed on, checked, and its record compared with the run |
| `engine` | the shared updater's run of the stages and its product's hooks (the [host-tooling spec](../../host-tooling/spec.md)'s "A run") |
| `entry` | what every tool's entry point shares: its first act, the real machine it builds and its holder mode's start, with the shared updater's and installer's check of the deployment and server-wide locks |
| `updater` | the shared updater's entry point: the update tool's one argument grammar (an update run's options, a product's own modes, its help), and its holder mode |
| `selfupdate` | the shared updater replacing itself with a new release's: the new zipapp proved and tried, put in place with the old one kept, the old one put back, and the self-test mode (HT-R-049, HT-R-050, HT-R-052) |
| `snapshot` | the snapshot, `snapshot.for`, the swap marker and the rollback copies |
| `release` | `release.json`, Sync's cosign pin and release signer, verification, pulls |
| `cosign` | cosign's pinned download and kept-check, a release's identity, and the calls that verify a release's image, given each product's cosign and signer |
| `hostfiles` | extracting host files from the verified image, placeholders, the quadlet dry run, installing units, `sync.yaml` |
| `oneoff` | one-off containers, for the host command and the installer alike |
| `download` | downloads: curl's one call, its answer in words, and reading what it wrote, into the working directory or cosign's temporary file in `/usr/local/lib/parishkit-sync` (see [Processes](#processes-and-signals), Downloads) |
| `https` | the site asked for one page through its own proxy, until it answers or a limit ([HT-R-027](../../host-tooling/spec.md#snapshots-and-rollback)); Sync's tools do not use it |
| `workdir` | a tool's working directory in `/run` (R-PROC-11): made fresh after removing what a killed run left at its name, and removed at cleanup only if it is the one this run made |
| `backup` | `backup DIR`'s working directory, re-checks and publishing, its one-off's call, and the restore's one-off and staging for the installer (see [Backup and restore](#backup-and-restore)) |
| `flow` | what every tool's run shares: opening the install log, saying what ends a run and the lines the log lost, cleanup, and holder mode's check |
| `packages` | the packages Sync needs (Podman, netavark, aardvark-dns, the CA certificates, curl): dpkg's answer read strictly, and apt-get's held calls with their bounded wait for apt's locks (see [The installer](#the-installer)) |
| `preflight` | the installer's checks of the host itself before any change: the system, its own directories, systemd's jobs, the account, ports 80 and 443, and the disk check with its strict reading of the swap in use (see [The installer](#the-installer)) |
| `installer`, `command` | each tool's flow, built only from the modules above |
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
  ([The installer](#the-installer)). The confirmation may then wait at
  a terminal, so the installer looks once more after it, with no wait,
  and refuses, nothing changed, if a job is there. A job that arrives
  later still is handled by the start and stop themselves (task 7.5),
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
- **The install log** (`/var/log/parishkit-sync/install.log`;
  *(Proposed)* it moves when the shared tools take Sync over, slice 11
  of the shared [Order of work](../../host-tooling/spec.md#order-of-work)):
  opened for appending only through `durable` (root's 0600, no link
  followed, one name); `output` writes through it. `/var/log` breaks the
  precondition above: stock Ubuntu 24.04 makes it `root:syslog` 0775,
  so the syslog group may rename or replace its entries (task 15.6's run
  on a real VM confirms the mode). So the log does not rest on
  `/var/log`'s mode (`Durable.open_log`): `/var` is walked to from `/`
  as above, `/var/log` is opened in it and `parishkit-sync` in that,
  each with no link followed (`O_NOFOLLOW | O_DIRECTORY`). If absent,
  `parishkit-sync` is made with a plain `mkdirat` at 0700 and then opened
  by its name like one that was there; nothing re-owns or re-modes it,
  since root's `mkdir` in a `/var/log` that is not setgid already makes it
  `root:root` (one another run made first, `EEXIST`, is opened the same
  way). Through its descriptor it must then be `root:root` with no
  permission for its group or others (`mode & 0o077 == 0`), so a
  directory the syslog group swaps in between the make and the open is
  refused, never adopted, and so is one a setgid `/var/log` gave its
  group. `install.log` is then opened in it (`O_NOFOLLOW | O_APPEND`): a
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
  `parishkit-sync`'s place, but the owner and mode check passes only a
  directory of root's alone, and no other account can move one of those
  into `/var/log` from elsewhere (moving a directory to another parent
  needs write permission on it), so a log line can land only inside
  `/var/log` (in systemd's `private`, say), never in a configuration
  directory, and only in an `install.log` already root's alone: another
  service's file there is refused, never re-owned.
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
- **Transactions:** the snapshot swap and the rollback copy's staging are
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

Sync's state on the host is four files in `/var/lib/parishkit-sync/`,
each written by the atomic write above. The three that are read
(`state.json`, `changing` and `pending`) are read only as a regular file
with one name, root's, not writable by others, at most 64 KiB and ending
in a newline; an empty or cut-short one is damaged, never "none"
(R-DUR-3). The hold is never read. Their forms are defined here, and `state.py` follows this text.
[Why Python](#why-python) says "The bash branch
(`pr/sync-install-script`, never merged) is the reference for
behaviour"; it is not a reference for these forms. As it never merged,
no release shipped its files, and none of its forms is read. A host
installed from that branch is not upgradeable in place and needs a fresh
install.

- **`state.json`** (R-REF-1) is a JSON object in UTF-8, each field at most
  once, with no NaN or infinity. It must have `release` (`sync-vX.Y.Z`,
  or `rehearsal` for a rehearsal, which has no version of its own),
  `version` (`X.Y.Z`, each part at most nine digits, so a damaged
  file's longer one is refused here, never compared as a number;
  `release` is `sync-v` and it, unless `release` is
  `rehearsal`), `sync_image` (an image by digest,
  `REGISTRY/NAME[:TAG]@sha256:HEX`: the registry in lowercase DNS labels
  with a dot or a port, or `localhost`; the name one or more lowercase
  components, none empty; an optional tag,
  `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`; and 64 lowercase hexadecimal
  digits), `host` (the lowercase DNS name Sync is served at) and
  `verified_by` (`keyless` or `test-key`). It may have `caddy_image` (by
  digest, in the same form: `deploy/sync/caddy-image` names Caddy by a
  tag and a digest, and the image's label and `release.json` carry it as
  it is), `install_id`, `installed_at` and
  `rollback_backup` (text, not empty), `cosign` (an object), `units` (a
  list of text, none empty), `https_verified` and `rehearsal` (true or false) and
  `rollback_from` (a release). Any other field is accepted unchecked, so a
  newer release's file stays readable by the release a rollback goes back
  to.
- **`changing`**, the record of an unfinished change (R-DUR-14), is a JSON
  object in the same form. It must have `from_release`, `from_version`
  and `from_image`, the release the change goes from (all three null on a
  first install, otherwise all given), and `to_release`, `to_version` and
  `to_image`, the release it goes to; each release matches its version as
  in `state.json`. It may have `rollback_from` (a release),
  `rollback_backup` (text, not empty) and `restored` (true or false), and
  any other field unchecked. A first install's record with
  `rollback_from` or `rollback_backup` is refused: a first install is no
  rollback, and no run could finish or go back from such a change. As a release reads a record a newer one wrote
  (a rollback finishing an upgrade), one that adds a field the run
  finishing the change must honour also makes the record one an older
  release refuses. A first install writes its record before it places
  the hold, so every interrupted first install that is held has its
  record, and the hold without one is never a first install's.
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

A writer reads back what it would write as the readers do, so nothing is
written that a later run would refuse.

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
  `/usr/bin/podman` alone, never widened by the installer's
  apt-get), and its call exactly one the flow holds (`command.flow_holds`): `oneoff.removal`'s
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

A run takes its locks (R-LCK-5, R-LCK-16), then checks, in order: a
restart pending or Sync held (R-REF-11), `state.json` as the installer
reads it (R-REF-1, R-REF-2; with no installation it refuses), any one-off
(`podman ps --all` filtered on the one-offs' prefix, R-LCK-12, R-LCK-16:
any found is a leftover, named with its removal, and never removed), and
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

## The installer

The installer (`installer`, the zipapp's entry point) installs Sync at
the release stamped in it, upgrades Sync to it or, with `--rollback`,
goes back to it (the deployment spec's
[Installer](../deployment/spec.md#installer)). Its entry point is the
host command's in shape: `/dev/null` on any closed descriptor of 0 to 2
first, `hold` arguments making it a lock holder with the environment it
was started with (the only place it reads the environment, R-OTH-17),
and the same run skeleton (`flow.Run`: the handlers, the install log,
what ends the run said, cleanup).

Its options are `--host NAME`, `--rollback BACKUP`, `--yes`, and
`-h` or `--help` given alone; each at most once, by its whole name, as
`--opt VALUE` or `--opt=VALUE`, never empty. A value that starts with
`-` is given only as `--opt=VALUE`: in `--opt VALUE` the next argument
is never taken as a value when it starts with `-`, so `--rollback
--yes` is refused as `--rollback` needing a value, never read as a
backup named `--yes`. Any other argument, a repeated option, an
abbreviation, `--release` or a test option is a usage mistake, refused
with status 2 before any lock, log line or program. `--host` must be
ASCII (checked first, as given, since lowercasing folds some other
characters to ASCII letters, the Kelvin sign to `k`), is then
lowercased, and must be a public DNS name: two labels or more, the last
starting with a letter, at most 253 characters (stricter than
`state.json`'s `host`).

It runs only from a file only root can change. Root starts the same file
again for every held call (the lock holder's launcher,
`/usr/bin/python3 -IS` and the file's path), and Python reads a zipapp
again by its path, so a file the administrator's own account could
replace mid-run would give that account root. So, before any lock or log
line, the path it was started by must hold no `..`; its directory is
walked to from `/` (`Durable.walk_trusted`: no link anywhere, each
directory root's and writable by no one else); and the file, opened
there with no link followed, must be root's, with one name, writable by
neither its group nor others. Any directory that passes will do;
`/root` is only the install guide's. A relative path whose working
directory is gone is refused too, as one whose file cannot be found.
Otherwise it refuses, naming what failed, and gives the commands, joined
with `&&`, that copy it into `/root` (from the refused file's own path,
which the administrator's shell opens, never root), check that copy
against `SHA256SUMS`, give it the release's file name and run it, as
the install guide does (see [Delivery](#delivery)). The copy
is always made fresh beside that name (`….pyz.new`), checked there, and
only then renamed over it; the refusal says a copy that fails its check
stays at the fresh name, not run, and how to remove it (`sudo rm -f`),
in its words and not as a step of the commands, whose exit status still
says which step failed. So the commands are the same when the
refused file is that copy
already (its owner, mode, another name or a link), however its path is
spelled (through a link, `//root`, a `..`): a copy of a file onto
itself would fail, and no comparison of the two paths' text could rule
one out. (The administrator's account must be able to read the refused
file, as it can a download; `/root`'s own copy, with `/root` 0700, it
cannot, and then the first command fails and nothing runs: the same
commands work from root's own shell, or from a fresh download.) When
the directory that fails is `/root` itself, or `/`, a
copy in `/root` would be refused the same way, so the refusal gives no
commands: it names that directory and what was found, and says to put
it right first. The check is the PM's decision of 2026-12-09, which the
Administrator may overrule.

The check rests on the owner, mode and link count the filesystem
reports, and that is its limit. A filesystem whose backing store an
account other than root controls (FUSE mounted with `allow_other`, NFS
exported without root squash, a loop image a user owns) can report
`root:root 0600` for bytes that account can still change. The
installer does not require its file to be on `/`'s device, which would
close this, because legitimate layouts put `/usr` or `/root` on
filesystems of their own. Such a mount on the way to the installer is
unlikely on a stock Ubuntu 24.04 server, and making one takes root.
Nor can owner, mode and link count see a descriptor open for writing
(or a shared writable mapping) that another account got before the file
became root's: it still writes to the file after. So a file moved or
re-owned into place (`sudo mv`, then `chown root:root`) is not safe even
when it passes the check, since a process that kept it open can change
it after the checksum and the trust check, before a held call starts it
again. The guide's copy is not affected: `install` makes a new file
from the administrator's standard input, which no one else ever had
open. Always make a fresh copy; never move or re-own a file into place.
The copy reads whatever the administrator's shell opened, to its end.
Whoever controls the file given can make that endless (a link to
`/dev/zero`, say) and fill `/root`'s filesystem before the check ever
runs. That is a denial of service only, as it was when root opened the
file by its name: nothing is run, and the copy is at the fresh name,
which the refusal says how to remove.

Next, still before the install log, comes the system (task 7.1c,
`preflight.supported`): Ubuntu 24.04 on x86_64, or the run refuses,
saying what is required and what it found. aarch64 is refused too,
before any change, until an arm64 image ships
([#2958](https://github.com/epiphany40223/parishkit/issues/2958)): the
release workflow builds Sync's image for amd64 alone, so on arm64 a run
would change the host (apt, the sweep) and only then find no image it
can run. The system is read
from `/etc/os-release` when that is a regular file, else from
`/usr/lib/os-release`: on Ubuntu the first is a link to the second, and
no read follows a link. Each name is looked at first, no link
followed, and only a regular file is opened: anything else there
(nothing, a link, a socket, a device) passes on to the second. A
regular `/etc/os-release` that cannot be read whole (over 64 KiB, an
error) refuses, never passed over for a file that might say otherwise.
The machine is the kernel's name for it
(`Host.machine`). Nothing comes between usage and the trust check, so
nothing runs from a file not yet proved (the PM's decision of
2026-12-09); a trust check that passes on another system does no harm.
The system comes before the log so that an unsupported host is given no
log directory.

It takes the intent lock, then the deployment lock, both exclusively
(see [Locks](#locks)); a held call's holder keeps the deployment lock
alone.

Under the locks, and before any change, it checks what the host holds
(tasks 7.1b and 7.1c), in the order below. First, before any file of
Sync's is read, each directory the installer keeps Sync's files in must
be one only root can change (`preflight.trusted_paths`):
`/var/lib/parishkit-sync`, `/etc/parishkit-sync`,
`/etc/containers/systemd`, `/usr/local/sbin` and
`/usr/local/lib/parishkit-sync` (cosign's, 7.2-Q5), each walked from `/`
(`Durable.walk_trusted`) as far as it exists. A name not there yet
passes, since every directory above it passed and a first install makes
the rest itself; anything that exists and fails (another owner, group
or other write, a link, not a directory) refuses, naming it and what
was found. `state.json` and the record decide the whole run, so this
comes before they are read, the state directory first. A refusal of
the state directory itself adds no ways out, also while Sync is held:
the note would be read from the very directory that is not trusted.
R-REF-13 is of failures under the locks: before them (usage, the trust
check, the system, a lock that is busy) nothing is known of the hold,
and no ways out are named. Under the locks this refusal is its one
exception, and it says what to put right instead; a refusal of any of
the other three directories gets the note.

Every refusal here says "nothing was changed" (R-REF-12), and so does
every one after, up to the first removal the sweep makes (task
7.1e2b); whatever ends the run from then on, or from acquisition's
start if the sweep removed nothing (task 7.2b), never does: it says
"Nothing of the portal's was changed (its units, files, state and data
are as they were)." and then what the run did ("Before this, the
installer removed …; and installed with apt: …", 7.2-Q11). The
install log, its directory and the lock files are not changes, for R-REF-12 or for R-REF-15: they are made
before the confirmation, and a refused run leaves them. The tests'
harness (`refused`, in `tests/sync/host/test_installer_state.py`)
holds every refusal before a
change to this, in this task and later ones: no program run but the
lookups below, unheld; no file written but those (nothing else in the
log's directory, and the log only appended to); the words said. It
passes over two things said before a refusal, each only in its form,
each part of the characters it can hold, and at its place (after any
wait for systemd's jobs): the disk check's line of the database's
size, and the confirmation's summary (task 7.1e2b). Its converse
(`acquired`, beside it; task 7.1e2b's `changed`, widened by 7.2b)
holds every ending after the sweep's first removal or acquisition's
start: status 1 and never "nothing was changed", always the portal's
words above; no program but those lookups and `dpkg-query`'s, unheld,
and apt-get's calls, each held, of exactly their builder's shapes;
dpkg's packages as before, plus exactly those it is given; no
filesystem change but the log's, the locks' and the removal, after its
own look, of exactly the leftovers it is given, each named in the log (and the
first 20 said); every other file as it was; the locks let go and no
descriptor left; the ways out named exactly when Sync is held. Its own
tests give it endings that are not that.

- **State.** `state.json` and the record are read as the host command
  reads them (R-REF-1, R-REF-3). With `state.json` missing, the marks of
  an installation (R-REF-2) are also:
  - every entry of `/etc/containers/systemd` whose name matches the
    units' pattern, `parishkit-sync[a-z0-9-]*\.(container|volume|network)`
    (`state.UNIT`, its one definition, which R-OTH-13 uses too), so a
    unit another release shipped counts; a directory there that cannot
    be listed counts as a mark itself;
  - Sync's data volume, by its directory
    (`/var/lib/containers/storage/volumes/parishkit-sync-data`, which is
    there without Podman) or, when `/usr/bin/podman` is present, by
    `podman volume exists` (0 or 1, R-REF-10, which covers storage kept
    elsewhere). Either one counts. Any other answer from Podman refuses.
    Podman is asked only when nothing else has settled it: not when a
    mark that is a path, or the record, already refuses the run. So
    with a damaged record and a volume only Podman knows, the refusal
    is the damaged record's, and the volume is caught on the next run,
    once the record is moved aside. Podman may create its own storage
    (`/var/lib/containers/storage` and its database) on its first call,
    so on a host where it never ran the lookup itself can make that
    directory. That is Podman's own side effect, not a change of the
    run's and not a mark (the volume's directory is not made by it);
    the tests' fake does not model it, and task 15.6 checks it on real
    Ubuntu.
- **A first install's record beside units and the volume is still a
  first install while held.** On a first install the record and the
  hold (task 7.4) come before any unit or the volume (task 7.3), and
  the hold is lifted only once `state.json` names the release
  (R-DUR-16). So an interrupted one that has a unit or the volume
  always has its record and its hold, and that installer is run again.
  While held, Podman is not asked about the volume: its answer could
  change nothing. A first install's record that is not held beside a
  unit or the volume is a first install that finished, cut between the
  hold's lifting and the record's removal: Sync has run since, and
  `state.json` was lost later. The marks then count and Podman is
  asked, as with no record, and the refusal is R-REF-2's (put
  `state.json` back), never a first install over a live database. The
  record alone, not held, is a first install cut before its hold: it
  goes on.
- **One-offs.** While any one-off exists the run refuses, naming each
  one's removal (R-LCK-12's first look; `podman ps`, only when Podman is
  present). A one-off's name is said whole, on the terminal and in the
  log: with a seven-digit process ID it is as long as a setup code, and
  the scrubbing of messages leaves a name of the one-offs' exact pattern
  alone.
- **An unfinished change** (R-REF-4). Without `--rollback`, only the
  installer of the record's `to_release` goes on. If the record has
  `rollback_backup` and no `restored`, that installer too needs
  `--rollback` again, and the refusal names the recorded backup. A
  recorded path that a message cannot give exactly (longer than 200
  characters, or with a part the output's scrubbing would escape or
  take for a setup code) is never given cut or scrubbed: the command
  says `--rollback RECORDED_BACKUP` and that the record holds the path
  as `rollback_backup`, in every message that names this run (the ways
  out while held too), so the way out works for every path `--rollback`
  takes. A
  different backup given with `--rollback` is accepted: `restored` unset
  means the restore may be partial, and a whole restore over a partial
  one is safe. Task 7.6 tightens this with the kept copy's same-content
  check and the retry (R-REF-6). Whether the image is the record's
  `to_image` is checked in task 7.2c2, after `release.json` is read; that
  is after the confirmation, so its refusal says "nothing of the
  portal's was changed", not "nothing was changed".
- **`--rollback` while a change is unfinished** is allowed to finish an
  unfinished rollback (this release is the one it goes to), to go back
  to the release the change came from, or to one older than the release
  it goes to. It is refused after a first install's change, which has
  nothing to go back to, and for any other release. A rehearsal is
  never compared with a release, so nothing is older than a change to
  one. The bash compared such a change's version; this is stricter, and
  the refusal never names a rehearsal as a release to go back to. Every
  message names a rehearsal in words ("a rehearsal", "the rehearsal's
  own installer"), never its literal where a release's name goes.
- **Release order** (R-REF-5), with no change unfinished. Versions
  compare as numbers. A release older than the installed one needs
  `--rollback`; an equal or newer one refuses it, as does a host with no
  release installed or with a rehearsal, which is never compared.
- **`--rollback`'s backup** (R-REF-6, its checks). The path must be
  absolute and plain (no `.`, `..` or empty part), printable, and at
  most 4096 characters; a relative path is refused, never read against
  the working directory. Root reads the file, so its directory must be
  reached by `Durable.walk_trusted`, as `backup DIR`'s own directory is;
  otherwise the refusal says to copy the backup into a directory of
  root's alone (`sudo install -d -m 0700 /var/backups/parishkit-sync`).
  The file is opened there with no link followed and must be a regular
  file that starts with SQLite's header, root's and writable by neither
  its group nor others: the restore reads it by its path later, and
  another account must not be able to rewrite it meanwhile. That refusal
  too says to make root's own copy (`sudo install -m 0600 -o root -g
  root`). Its size is kept for the disk check. The snapshot itself
  passes.
- **Ways out while held** (R-REF-13). One function (`installer.ways_out`)
  builds the note from the record, or from `state.json` and this
  installer's release when there is no record, and it is added to
  whatever ends the run failing under the locks: a refusal, an
  interrupt, or anything unexpected. It names each installer as its
  file, `parishkit-sync-install-X.Y.Z.pyz`, and its release's page
  (`…/releases/tag/sync-vX.Y.Z`, the tag prefix being
  `tools/release_tags.py`'s, which a test holds `state.TAG` to), never a
  download command, and says to check the file against `SHA256SUMS`
  first. With no record and a newer release installed, it names this
  installer with `--rollback BACKUP`, as the release order requires.
  Every refusal of `state.json` or the record itself (`state.OwnWays`,
  a `state.Refused`: lost, or damaged) names its own ways and gets no
  note, since the note would be built from the file refused; any other
  `state.Refused` gets it.
- **systemd and its jobs** (R-PROC-20; task 7.1c). A host with nothing
  at `/usr/bin/systemctl` is refused first: systemd is required.
  Then (`preflight.wait_for_jobs`)
  `systemctl list-jobs --no-legend --no-pager` is asked every 2 s for at
  most 60 s while it lists a job of one of Sync's units: a name that
  is the units' prefix (`state.UNIT_PREFIX`, `parishkit-sync`) followed
  by `.` or `-`. The wait is said once, and at the limit the run
  refuses, naming each job, the limit and the time spent. A signal ends
  the wait at once. The whole wait is at most 60 s, stopping a lookup
  included: a lookup that passes its limit is stopped with a grace of
  1 s after TERM and 1 s more after KILL, so each lookup's limit is the
  time left less 2 s, and with none left no lookup is started and the
  jobs last listed are refused (after 58 s, when systemctl answers at
  once). An answer that still comes after the deadline is refused as
  not told in time, whatever it says. Only status
  0 answers, with no job as no output or exactly "No jobs running.",
  and otherwise lines of a job's four fields: anything else refuses
  (R-REF-10).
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
  key, each bounded to 60 s and 4 MiB. The accounts must hold no other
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
- **Ports 80 and 443** (B-19, B-15; `preflight.ports`, task 7.1d),
  after the account. What listens is read from the kernel's tables of
  TCP sockets, `/proc/net/tcp` and `/proc/net/tcp6` (`Host.sockets`),
  rather than by running `ss`, as the old bash installer did, which
  would need a fake of its own; each is bounded to 4 MiB, about 27,000
  sockets: a socket in state `0A` (listening) on port 80 or 443, on any
  address, takes the port. TCP only: Caddy serves HTTP/1.1 and HTTP/2.
  A table is read strictly. Its first line must be the kernel's heading
  (`sl`, `local_address` and, fourth, `st`); every other line must have
  a local address and port of exactly its family's form (8 or 32
  hexadecimal digits, `:`, 4 more, in capitals) and a state of two. Any
  other line, a blank one too, could be a listener that cannot be seen,
  and refuses, naming the table and the line's number, never its text.
  A missing `tcp6` means no IPv6 listeners; a missing `tcp`, a table
  past the bound, or one that cannot be read, refuses. Only when a port
  is taken is systemd asked
  `systemctl is-active --quiet parishkit-sync-caddy.service`: status 0
  with no output is active, and the port is taken to be Caddy's (an
  upgrade); 3 with no output is not, and the run refuses, naming the
  ports; a timeout, any other status, or any output refuses as not told
  (R-REF-10). "Activating" is 3: the jobs check has passed, so no start
  is under way. What is left, in two cases. While Caddy is active, a
  port another program holds on an address of its own is taken for
  Caddy's. And a port redirected by the firewall (DNAT: nftables, or a
  container runtime that publishes ports without a userland proxy) has
  no listener in either table, so it reads as free. Neither leaves a
  portal silently wrong after an install: before it prints the setup
  code, the installer checks the portal's health through HTTPS, by its
  name (the deployment spec's
  [Installer](../deployment/spec.md#installer), step 6), and task 7.5
  holds it to this: a failed HTTPS health check refuses, and no setup
  code is printed. That check is made from the host itself: a redirect
  that applies only to connections from outside (the firewall's
  prerouting) it cannot see, so task 15.6 checks the setup URL from
  outside the host; on a real install the
  administrator then meets another service, or none, at the setup URL
  in a browser.
- **What the disk check reads** (B-21; task 7.1d2a). Free space is
  read through the descriptor the trusted walk gave, never a path that
  could be changed after the walk (`Durable.room`, over `fstatvfs`):
  the bytes a writer without root's reserve may use (`f_bavail` blocks
  of `f_frsize` bytes, what `df` shows as available), with the
  descriptor's device (`st_dev`), so that what is to be written can be
  added up for each filesystem. It is a reading, not a reservation. A
  name in a walked-to directory is looked at with no link followed
  (`Durable.stat_at`). The swap in
  use is read from the kernel's table of it, `/proc/swaps`
  (`Host.swaps`, bounded to 64 KiB; `preflight.swaps`), strictly: its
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
- **The disk check** (`preflight.disk`, B-21 as the PM's decisions of
  2026-12-09 amend it; task 7.1d2b), after the ports. Each filesystem
  the run writes to must have, free, the sum of what the run writes
  there and a margin of 512 MiB:
  `need(F) = sum of the terms counted on F + 512 MiB`, and the run
  refuses when `free(F) < need(F)`. The terms, each on the filesystem
  of the directory it is written in:
  - **The images**, 1 GiB, in `/var/lib/containers/storage`: counted
    unless Podman is installed, `state.json` names this release, and
    `podman image exists` answers 0 for every image it names (Sync's,
    and Caddy's if named; the first one absent ends the asking). With
    no `state.json`, a rehearsal or another release they count with no
    lookup. Podman is asked last, once every filesystem has been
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
    name. No name in the table is compared or shown: any swap in use
    settles it, so the kernel's escaped form of a name never matters.
  - **The snapshot**, twice the database's size, in
    `/var/lib/parishkit-sync`: counted whenever a record exists or
    `state.json` names another release than this one. Twice, because
    while the snapshot is made (task 7.4) two copies are there: a
    one-off writes one as the image's user, and root makes its own
    copy of that beside it, as a backup does
    ([Backup and restore](#backup-and-restore)). The size is the database's and its `-wal`
    file's in the data volume: the volume's directory is reached by
    the trusted walk, then `_data` is opened and both files looked at
    with no link followed. Only "not there" is not found, and counts
    0; anything there but not as expected (an untrusted directory on
    the way, a link at `_data`, a file that is not regular, any other
    error) refuses. The run says "The database is N bytes" or "The
    database was not found … (counted 0)" before it decides, so the
    install log has it; a run that counts no snapshot (a first
    install, the installed release run again) says neither.
  - **A rollback's copies**, the backup's size twice, in
    `/var/lib/parishkit-sync/rollback` and `…/restoring`: the kept copy
    and the copy staged for the restore. The database's own size is
    the snapshot term, which a rollback always counts; it is not added
    again.
  - **A rollback's restore**, the larger of the backup's size and the
    database's, in the data volume. The restore (`dbcopy.restore`)
    writes the staged copy's pages into the live database itself
    through SQLite's backup API. A backup into a rollback-journal
    database grows the live file to the backup's size and journals
    at most the original pages it overwrites (at most the database's
    size), so the extra room is at most the larger of the two. That
    is neither of the two copies above, so it is a term of its own.
  - **cosign's download**, 256 MiB (`download.COSIGN_LIMIT`), in
    `/usr/local/lib/parishkit-sync` (task 7.2d): counted always. A
    replacement is written beside the cosign there before the rename,
    and only its sha256, checked later (task 7.2d2), could show that
    the one there is kept, which this check does not read. Where
    `/usr` or `/usr/local` is a filesystem of its own, this term is
    what checks it.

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
  up; it ends "Nothing was changed". On a stock host all
  is on `/`: a first install needs 2.75 GiB.

  What is left, each inside the margin or checked again later.
  A `state.json` without `caddy_image` lets Sync's image alone settle
  "present", so Caddy's (about 50 MB) may be pulled uncounted. Podman's
  storage moved by `storage.conf` is still counted at the stock paths,
  and a database kept elsewhere reads as not found, which the log
  says. The database may grow between this check and the snapshot, and
  free space is a reading, not a reservation: tasks 7.4 and 7.6 check
  again at their point. A snapshot or kept copy an earlier run left is
  counted again, so a retry on a nearly full host may be refused for
  space it does not need. The image's user owns `_data`, and the
  portal still runs as it during this check, so that account can make
  the database look larger (refusing the install) or absent (renamed
  away for the moment, so counted 0): the figure here is advisory
  against that account, and task 7.4's check, made after the portal
  is stopped, is the one that holds. `_data` is taken to be on the
  volume directory's filesystem. Podman's pull first writes an image's
  blobs to `/var/tmp`: where that is a filesystem of its own it is not
  counted, and task 7.2e's pull failing there refuses. What `migrate`
  and apt write is not counted beyond the margin.
- **The portal's DNS name** (B-12, B-20; `Installer.name`,
  `preflight.resolves`, task 7.1e1), last. It is `--host`'s; else the
  installed one (`state.json`'s `host`), so a run again keeps it
  unasked; else, on a first install, it is asked for at the terminal,
  once ([Processes](#processes-and-signals)). An installed name that
  `--host` would not take (`state.json` allows `localhost` or an
  address) refuses, saying to give `--host NAME`. `--yes` asks
  nothing, so on a first install without `--host` it refuses before
  any question. A `--host` other than the installed name is taken,
  and the confirmation names both names (task 7.1e2b). A typed name may hold
  anything, so it is held to `--host`'s rule (ASCII first, the spaces
  around it dropped, lowercased, a public DNS name) and is never
  shown or logged as typed. A public DNS name has two labels or more,
  the last starting with a letter, and is not special-use: its last
  label is not `localhost`, `test`, `example` or `invalid` (RFC 6761),
  `local` (RFC 6762), `onion` (RFC 7686), `alt` (RFC 9476), `internal`
  (ICANN's), or `arpa`, the infrastructure domain (RFC 3172), under
  which reverse-mapping names are special-use (RFC 6761) and
  `home.arpa` is (RFC 8375). No public certificate names those: Caddy
  either uses its own CA (localhost, `.local`, `.internal`,
  `home.arpa`) or its public request fails. Only the last label
  counts, so `test.example.org` passes; RFC 6761's second-level `example.com`,
  `example.net` and `example.org` are left to the resolution check
  below. `--host`'s, a typed name's and an installed name's refusals
  all state the rule (task 7.1e2a, N-1). One that fails, an empty
  line or the end of input refuses, and is not asked again. No terminal, no answer
  within 600 s, and an answer too long or not UTF-8 refuse the same
  way (`Installer.ask`), each saying "nothing was changed" and to
  give `--host NAME`.

  The name must then resolve from this host:
  `getent ahosts NAME`, bounded as every lookup. Status 0 needs one
  line or more, each exactly an address (one Python's `ipaddress`
  reads, with its scope if it has one), `STREAM`, `DGRAM` or `RAW`,
  and at most a name, the last line ended. Status 2 refuses: for
  `ahosts`, getent gives 2 for a name that does not exist and for a
  resolver that failed alike, so one refusal says both, and nothing
  passes on 2 (R-REF-10). A timeout, any other status or any other
  output refuses as not told. Nothing getent wrote is ever said: the
  addresses and the canonical name are the resolver's words.

  This check catches a typo and a name that does not resolve. It does
  not prove that the name reaches this host: any well-formed address
  passes and none is compared with the host's own (B-20), since a
  host behind NAT has no public address of its own, and cloud images
  map the host's own name to `127.0.1.1`. The HTTPS check (task 7.5)
  and the check from outside (task 15.6) prove that. What is left: a
  name that resolves only through `/etc/hosts` passes, and the
  refusal says so; `getent ahosts` uses `AI_ADDRCONFIG`, so on an
  IPv6-only host a name with only an A record (or a split-horizon one
  this resolver lacks) gives 2 and refuses (15.6 records it); a name asked
  without a trailing dot is also tried under `resolv.conf`'s search
  domains, so a typo can pass on a host whose search domain answers
  every name. The dot would stop that, but glibc's `files` source then
  no longer answers the name from `/etc/hosts` (`getent ahosts
  localhost.` gave 2 in task 7.1e1's container), so the name is asked
  as given and 15.6 checks a search domain;
  the question may wait 600 s under both locks, and nothing is looked at again
  after it but systemd's jobs (ports, disk and the account
  are as read before it, and later steps fail on their own); and
  messages other than the question are still written unbounded
  ([Processes](#processes-and-signals)).
- **The confirmation** (R-REF-15, B-14; `Installer.confirm`, task
  7.1e2b). Said first, to the terminal and the log: for `--rollback`
  the bash's banner (going back from which release to which, the
  backup that replaces the database, and that the database as it is
  now is kept as the snapshot, or, with a change unfinished, that the
  snapshot taken before it began is kept; or, when an earlier run
  already restored the backup of the rollback it finishes, that this
  run restores none and only finishes); there is no test-mode or
  rehearsal banner (R-OTH-21). Then the summary: the run's kind (the
  first install, an upgrade from which release, the same release
  again, a rehearsal replaced, an unfinished change finished, or going
  back, or finishing going back with the backup restored), the
  portal's name, or that it moves from the installed name
  to `--host`'s, and the host's changes the administrator consents to
  (with apt, whichever of podman, netavark, aardvark-dns,
  ca-certificates and curl are missing; cosign v3.1.6, installed by the
  installer itself from GitHub, if the one there is missing or not
  exactly that release, root's and unwritable by others; a 1 GiB
  swapfile if no swap is in use, multipathd off, the account if missing, the portal run; task
  7.3 keeps the list in step), then, only when the sweep's first pass
  (below) found a leftover to remove, that the run removes those too.
  Then, unless `--yes`, one question
  through `Installer.ask`: one short printable line, since it may be
  all the terminal shows (standard output may be a file): the kind,
  the release and the name, both names when the portal moves, and
  that it makes the changes listed above, which the install log
  holds too (by its path), ending `[y/N]`; never the backup's path. It
  stays under 1,024 bytes, two names of 253 characters and releases of
  nine digits a part included. It
  confirms only if ASCII (checked first, as typed) and, the spaces
  (U+0020) around it dropped and lowercased, `y` or `yes`; anything else,
  the end of input included, refuses ("Not confirmed (only y or yes
  confirms). Nothing was changed."), never echoed. No terminal, no
  answer in time or a bad answer refuses as the name's do, saying to
  give `--yes`. `--yes` asks nothing, and the log notes that it was
  not asked.
- **systemd's jobs once more** (R-PROC-20, B-15;
  `preflight.jobs_again`, task 7.1e2b), after the confirmation, with
  `--yes` too: one lookup, with no wait, since the administrator has
  answered. A job for Sync's units refuses at once, naming each, and
  an answer that cannot be read refuses as the first look's does.
- **The sweep** (R-DUR-26, B-24; `Installer.leftovers` and
  `Installer.sweep`, over `state.leftovers`, task 7.1e2b), the run's
  first change, in two passes. The first, which only looks, comes
  after the name and before the summary, so that the summary says
  whether the run removes anything; the second, the removals, after
  systemd's jobs once more, and only of what the first found. Every
  directory of `paths`' table must be one of `paths.OWN_DIRS`, which
  the trust check proved root's alone, since the sweep lists and
  removes by path (S-1): any other refuses as the installer's own
  fault, before any listing. The first pass
  lists every directory of `paths`' table once, in sorted order, and
  looks at each name of a leftover's exact form, with no link
  followed; a missing directory has none, nor has a leftover gone by
  its look, and any other failure, the listing's or a look's, refuses,
  naming the path and the reason, with nothing removed, so it says
  nothing was changed. Anything at a leftover's name that is no
  regular file is left as it is and said (Q10), the first 20 named, as
  removals are, and each in the install log. Only then each regular
  one is removed through `durable`'s checked removal, noted in the
  install log as it goes; one no longer a regular file by then is left,
  said and logged, and one gone already is said and passed over.
  Before each removal, and after the last, a signal that came
  meanwhile ends the run (R-PROC-2); `Installer.looking` is
  cleared after the first such check, just before the first removal
  tried. A removal that fails refuses, naming the file and the reason,
  and never says nothing was changed, even for the first (Q11: an
  `EIO` proves nothing either way); should every removal find its
  leftover no longer a regular file, none was made and the end says,
  truly, that nothing was changed. After any
  removal, every ending (a refusal, an interrupt, a lookup that would
  not end) says "Before this, the installer removed N leftover(s) of
  interrupted writes", naming the first 20 paths and how many more;
  the install log has each.
- **Acquisition: apt** (`Installer.acquire`, `packages`, task 7.2b),
  first after the sweep, and where `Installer.looking` is cleared.
  `dpkg-query --show --showformat='${Package} ${db:Status-Status}\n'`
  of podman, netavark, aardvark-dns, ca-certificates and curl, unheld,
  read strictly: one `NAME STATUS` line for each package dpkg knows, its
  status one of dpkg's words, and dpkg-query's own "no packages found
  matching NAME" for each it does not, which only status 1 may come
  with; each package once (in any order: the second form is its
  standard error); anything else, a timeout included, refuses. A
  package listed twice (installed for two architectures) refuses,
  naming it. Only `installed` counts. If any is missing,
  `apt-get -o DPkg::Lock::Timeout=N` `update -q`, then `install -y -q
  --no-install-recommends --no-remove -o Dpkg::Options::=--force-confdef
  -o Dpkg::Options::=--force-confold` of the missing ones (in that
  order), then `clean`, each held. The administrator consents only to
  installing what is missing: apt never removes anything. A package that
  conflicts with an installed one (Docker CE's containerd.io, say) makes
  apt refuse with status 100 before it changes anything, and the
  failure gives apt's lines naming the conflict. On the fixed base each
  call has `DEBIAN_FRONTEND=noninteractive`, `NEEDRESTART_SUSPEND=1`
  (Ubuntu's needrestart hook restarts no service, the portal's
  included), `UCF_FORCE_CONFFOLD=1` (ucf keeps a file the administrator
  changed, as dpkg's confold does) and `APT_LISTCHANGES_FRONTEND=none`.
  After the install, dpkg is asked again, and a package still not
  installed (a trigger pending, one half configured) refuses, naming
  each, with "run sudo dpkg --configure -a, then run the installer
  again". apt waits for dpkg's lock itself, but not for its lists' or
  cache's, so an update or install that ends with status 100 and apt's
  line "E: Could not get lock LOCK. It is held by process N (NAME)",
  the same without " (NAME)" (the holder ended between apt's reads, or
  is out of its sight: `/proc`'s hidepid, another PID namespace), or
  "… - open (…)" is tried again every 5 s through the supervisor's
  pause, the wait said once: update and install each wait at most 600 s
  of their own, all their tries together, each try's `N` the whole
  seconds left of it and its limit 900 s on top. Past it the refusal
  names the lock, its holder, the limit and the time spent; any other
  failure gives how apt ended and its last five lines, each shown
  bounded (R-OTH-9). `clean` waits for no lock (`N` is 0, one try), and
  a failed `clean`, a lock included, is a warning, and the run goes on
  (7.2-Q8). A signal stops an apt-get call at once (R-PROC-2). Whatever
  ends an update or install once its child has started (a signal, a
  call that would not end or could not be watched, the supervisor's
  stop for anything unexpected), or stops one at its limit, adds "run
  sudo dpkg --configure -a, then run the installer again" (7.2-Q9), and
  so does every other failure of an install but a lock, which is sure
  to come before dpkg (a maintainer script that failed, status 100; a
  kill for memory, 137); each in place of the refusal's own advice to
  run it again. A signal pending before the child starts, or one in a
  pause between tries, adds none, and neither does anything that ends
  `clean`, which runs no dpkg. Once update has run, every ending names
  "updated apt's package lists"; from the install's start, "tried to
  install with apt: …", which becomes "installed with apt: …" once dpkg
  says each package is installed.

  Task 7.2's decisions (the PM's, 2026-12-10), as the code cites them:
  - **7.2-Q5** cosign lives at `/usr/local/lib/parishkit-sync/cosign`,
    the bash installer's place, written atomically (`write_by`, its
    temporary file downloaded there by curl, at most 256 MiB), so that
    directory is one of the installer's own (`paths.OWN_DIRS`) and its
    leftovers are swept. Its pin is amd64's alone until arm64 is
    supported ([#2958](https://github.com/epiphany40223/parishkit/issues/2958)).
  - **7.2-Q6** cosign's `HOME` is the working directory's `home`
    (`paths.COSIGN_HOME`), which the installer makes root's, 0700; what
    cosign makes in it is root's and writable by root alone. That keeps
    every directory under the working directory root's alone, on which
    7.2c2's accepted `rmdir` residual in `Durable.remove_tree_at`
    rests, and no file of the host's is read for cosign's settings.
  - **7.2-Q7** The packages: podman, netavark, aardvark-dns,
    ca-certificates and curl (the downloader from 7.2c on), with
    `--no-install-recommends`.
  - **7.2-Q8** `apt-get clean` right after an install; its failure is
    a warning only.
  - **7.2-Q9** An interrupt or a timeout stops apt-get at once
    (R-PROC-2), and the message adds `sudo dpkg --configure -a` and to
    run the installer again afterwards.
  - **7.2-Q10** apt's calls are held (and, from 7.2f, the extraction
    container's); pulls and cosign are not.
  - **7.2-Q11** From the first change on, every ending says "Nothing
    of the portal's was changed" and what the run did, and
    `Installer.looking` is cleared as acquisition starts.
  - **7.2-Q12** apt comes first after the sweep, then `release.json`,
    cosign, verification, the pulls, extraction and the dry run.
  - **7.2-Q16** `release.json`'s Sync image is compared with
    `state.json`'s whenever `state.json` names this release, with or
    without options: a release published again with another image is
    refused, never installed
    ([#2959](https://github.com/epiphany40223/parishkit/issues/2959)).
  - **7.2-Q18** cosign is kept only if it is a regular file, root's,
    with one name, writable by neither its group nor others, executable
    by its owner, within its bound, and hashes to its pin; its mode need
    not be 0755. Anything else but a directory is replaced, a link never
    followed; a directory refuses (task 7.2d2).
- **`release.json`** (task 7.2c2, `release`): the working directory,
  `/run/parishkit-sync-install`, is walked to and made fresh, root's
  0700, after whatever an earlier run left at its name is removed by
  that name (`Durable.remove_tree_at`; one it cannot remove refuses
  with `sudo rm -rf --one-file-system --preserve-root=all`, the walk's
  names shown bounded; a mount at the name itself is told to unmount it,
  with no `rm`, which would empty it; a directory there that is not
  root's own 0700 is left for the administrator to look at and remove),
  a removal the install log records in one line, as the trace of the
  run killed outright that left it. `release.json` is downloaded
  into it from its release's own address (at most 64 KiB within 60 s),
  read, removed, and read as strictly as `state.json`: exactly
  `version`, `sync_image` and `caddy_image`, strings, the version this
  installer's, Sync's image `ghcr.io/epiphany40223/parishkit-sync` by
  its digest (the release workflow's `SYNC_IMAGE`), Caddy's by its
  digest; a 404 asks whether the release is published, 403 and 429 say
  to try again later. Its Sync image is then compared by release,
  whatever the options: with the record's `to_image` when the record
  goes to this release, and with `state.json`'s `sync_image` when
  `state.json` names it. Either difference means the release was
  published again with another image, and refuses, naming both, with
  no override, pointing at the issues page (the release's side is issue
  [#2959](https://github.com/epiphany40223/parishkit/issues/2959)). The
  download is no change, and adds nothing to what the run
  did. Cleanup removes the working directory, its own descriptor held
  open until then, only as the walk proves on the descriptors it opens
  that it is the one this run made (device and inode); anything else at
  its name is left and said, and so is a directory already gone.
- **cosign** (task 7.2d2, `release.install_cosign`; R-OTH-5, R-DUR-23):
  `/usr/local/lib/parishkit-sync/cosign` is looked at with no link
  followed, and a regular file there is opened, its descriptor deciding:
  it is kept only if it is the file looked at, root's, with one name, no
  setuid, setgid or sticky bit, writable by neither its group nor
  others, executable by its owner, at most 256 MiB, and its sha256 the
  pin for this machine (7.2-Q18; its mode need not be 0755): the install
  log says so, and nothing is written. A directory at the name refuses,
  for the administrator to look at and remove, and so does one the open
  finds (it is looked at again); anything else, a link or other file the
  look or the open finds included, is replaced, the reason said ("in
  place of what is there: it is a link"). An fstat of the open file that
  fails refuses. A hash is
  read in bounded chunks within 60 s, an interrupt ending it between
  them; a file that grows past 256 MiB as it is read refuses. Its
  directory is made if missing, 0755 root's, it and its parent flushed,
  before the download is said; a missing `/usr/local/lib`, which the
  trust walk passes, refuses here in words of its own
  (`FileNotFoundError`), with the `mkdir` that makes it, and a look at
  the directory that fails otherwise refuses with the system's reason.
  cosign is then downloaded, unheld
  (7.2-Q10), from sigstore's release of v3.1.6 into the temporary file
  `write_by` makes there, 0755 root's, within 900 s and 256 MiB, and
  hashed against the pin before it is flushed and renamed into place.
  Every failure says what failed and that the cosign there is as it
  was: curl's own words (a 404 asks whether v3.1.6 is still published),
  another hash (both named, the report page given), a temporary file not
  as it was made for curl, a link or other file at its name, a create,
  fstat, open, read, flush, close or rename that failed, each by the
  stage it came at, the download past its bound or its hash past its
  time (N-3). What the run did gains "made
  /usr/local/lib/parishkit-sync" once it is made and "installed cosign
  v3.1.6 at …" once the rename is done, so a directory flush that then
  fails names both. Two residuals: a curl that would not die after KILL
  (`Unfinished`) has its temporary file's name removed and may write on
  into the unlinked inode until it dies; and an installer killed
  outright leaves its unheld curl running, for at most 900 s in its own
  process group, which writes on into the temporary file's inode once
  the next run's sweep unlinks its name (at most 256 MiB, which the
  disk check counts), while the new run uses a fresh name (N-6).
- **The interim end** (task 7.1e2b, until the rest of task 7.2 on add
  the change): status 1, "This installer ends here: the change itself
  is not written yet (#2225).", then the portal's words and what the
  run did, as above.

A lookup that will not end after KILL, or cannot be watched, ends the
run in the supervisor's words (R-PROC-19). While the run has only
looked (`Installer.looking`, every step up to the first removal the
sweep tries), the installer adds that nothing was changed, since that
lookup only looks too (R-REF-12).

The checks after the state's go from what only the host can put right
to what the administrator answers: jobs, the account, ports (task
7.1d), disk (task 7.1d2b), and the DNS name last (task 7.1e1). The name
is the only check that may wait at a terminal, so nothing is asked of
an administrator whose host would be refused anyway, and only the
name's own resolution can refuse after it is typed; the confirmation
follows it. Each waits through the bounded answer
([Processes](#processes-and-signals)). So the order (B-9): usage; the
trust check; the system; the handlers, the log and the locks; the
installer's own directories; `state.json`, the record and the marks;
the one-offs; the unfinished change and the release order;
`--rollback`'s backup; systemd and its jobs; the account and the
subordinate IDs; ports; disk; the name and its resolution; the sweep's
first pass; the confirmation; systemd's jobs once more; the sweep's
removals; apt (task 7.2b); `release.json` (task 7.2c2); cosign (task
7.2d2). Until the
rest of task 7.2 on add the
change, the run ends there (the interim end).

The fakes encode what these programs answer, and task 15.6 proves each
on a real Ubuntu 24.04, as it does Podman's: `getent`'s status 2 for a
key not found (`passwd`, `group`), its
listings of every account and group by `getent passwd` and
`getent group` with no key, and how it writes a compat entry;
`getent ahosts` (task 7.1e1) for a name with A and AAAA records
(status 0, the line form, IPv6 lines), for one that does not exist
(status 2, no output), with the resolver down or unreachable (status
2 too, and how long it takes against the 60 s limit, through
systemd-resolved's stub and the stock `hosts:` line), and for the
host's own name through `/etc/hosts` (`127.0.1.1`, status 0);
`systemctl is-active --quiet`'s 0 for an active unit and 3 for one
inactive or unknown, with no output either way (task 7.1d); the form
of `/proc/net/tcp` and `/proc/net/tcp6` (the heading, capitals, `0A`
for a listener), and that a real host's `lo` has `::1`, so that a
listener there is in `tcp6`; the form of `/proc/swaps` with a swapfile
on, and that ext4 keeps blocks for root (`f_bavail` under `f_bfree`),
read on a second real filesystem too (task 7.1d2a);
`podman image exists`'s 0 and 1, and that stock Ubuntu's
`/var/lib/containers/storage`, its `volumes` and a volume's directory
are root's and writable by no one else, with `_data` the image's
user's (task 7.1d2b); and
`systemctl list-jobs --no-legend --no-pager`'s output, one line a job
as `JOB UNIT TYPE STATE` with status 0, and with no job either
nothing at all (what systemd 255's source does with `--no-legend`,
and what the fake answers) or the line "No jobs running.": the
installer takes both, and 15.6 records which a real host gives. For
task 7.2b, 15.6 also proves `dpkg-query`'s two line forms and status 1
for a package it does not know, apt's "Could not get lock" lines with
status 100, and that the five packages give a named network its DNS.
Tier P
proves `getent`'s two statuses and both listings, the os-release link
and the stock `/etc/subuid` and `/etc/subgid` in its Ubuntu 24.04
container, and, for task 7.1d, both tables' form with listeners of its
own, the reopen of a pty through `/proc/self/fd/0` without blocking,
the answer in a pty, and a hung-up pty's read; its container may have
no `::1` on `lo` (started without a network), so that node asserts
whichever it finds,
`::1` listed or the bind refused. For task 7.1d2a it proves `fstatvfs`
through a descriptor on `/` and on `/dev/shm`, the tmpfs a container
has, where 8 MiB written is 8 MiB less free (the node requires
`/dev/shm` to be a filesystem of its own with a size, Docker's
default, and fails otherwise, so the proof cannot be lost unseen), and
the real `/proc/swaps` read whole, strictly and bounded, whatever swap
the container shows. For task 7.1e1 it proves the question's write in
a pty: that the reopen writes, that the question reaches the terminal
and not a standard output that is a pipe, and that a terminal whose
output is stopped (`TCOOFF`, what Ctrl-S does) or that is full refuses
it (`EAGAIN`) at its limit, never shown and nothing left queued (the
full one filled until it takes nothing at all: a part taken is tier
L's); for task 7.1e2a, that Ctrl-S before the question and Ctrl-Q
after it show it, a line typed blind meanwhile discarded, and that a
real Ctrl-C with `NOFLSH` set wakes the wait to show it, the tool's
own discard then leaving nothing typed queued; and
the real `getent ahosts`: `localhost`, answered
from `/etc/hosts` with status 0 in the form the check reads, a
loopback address among its lines, and a name under `.invalid`: status
2 and no output, from a resolver that fails (a container with no
network) and from one that says there is no such name (CI's job,
which has one) alike (a public name that resolves is 15.6's). 15.6
answers the question under real `sudo` with standard output piped
to `tee` and sent to a file, and with Ctrl-S typed before it and
Ctrl-Q within its limit. systemctl needs a running systemd.

Holder mode is reachable by anyone who may run the installer, as root,
and checks what the host command's does, before it starts anything,
refusing with status 2 and nothing run: descriptor 3 must hold the
deployment lock exclusively, through its own open file description
(`installer.INHERITED`), which only an installer's spawn passes; the
program must be one the installer names (`installer.PROGRAMS`, which
each later task widens by the program its held calls run); and the
call must be exactly one the flow holds (`installer.flow_holds`), each
shape built by the flow's own builder: `oneoff.removal`'s `rm --force` of a one-off by its name, or a
restore's one-off exactly as `backup.restore_call` writes it for the
one-off it names; or, from task 7.2b, apt-get's `update`, `install`
and `clean` exactly as `packages.apt_call` writes them (`N` a whole
number from 0 to 600, as written; `install`'s packages one or more of
the five, in their order, none twice). A call that is not one of those
shapes is refused as not held before any record is read. A restore is held only while the
record of an unfinished change (`changing`) is valid and has
`rollback_backup`, and only for the record's `to_image`: a rollback
restores before the older release's `migrate`, while `state.json` still
names the newer release, so `state.json`'s image is never the pin. The
held `migrate` and `collectstatic` one-offs a change runs later (task
7.4) are pinned the same way. Each later task adds its own held calls
(systemctl, the extraction container, `create-key`) as exact
shapes, and the host command's holder mode is never widened by them.
Each tool's holder mode refuses the other's locks and calls: the
installer's a host command's (the deployment lock shared at 3, the
host-command lock at 4) and a host command's one-offs; the host
command's the installer's.

## Backup and restore

`backup DIR` (the host command's own flow, module `backup`) writes an
online copy of Sync's database to a new file in DIR; the restore is the
installer's (7.6, R-OTH-12), and only its one-off and staging live here.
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
bytes) …"), and nothing is backed up. A database over the disk budget's
1 GB but within 2 GiB is backed up, though its copies are larger than the
budget counts (DIR needs twice its size free while the backup runs, and
the installer's copies of it, 7.6, are as large).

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

**The restore's one-off** (`backup.restore_call`, for the installer,
7.6). The installer stages its copy at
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
database); it puts the live database in DELETE mode, copies with the
backup API, puts it back in WAL mode (refusing, after the copy, if SQLite
does not answer `wal`) and checks it, so a copy with another page size
restores. SQLite cannot leave WAL mode while another connection has the
database open: it says the database is locked, or keeps WAL mode and
returns that without raising. A database already in DELETE mode leaves
it whoever has it open, so the restore then takes an exclusive lock and
lets it go at once, never waiting (busy timeout 0): a connection reading
or writing holds a lock and is found; one open but idle in DELETE mode
holds none and cannot be seen, and the copy's writes then take SQLite's
locks as any writer's would. Any of these refuses ("the live database
is in use; stop the portal") before writing anything, so a portal left
running never has a copy written under it.
The staging is root's and not writable by the image's user, so the host
works there by path. `backup.clear_restoring` removes the staging
by those names only. The host command's hold mode refuses a restore's
call; the installer's (7.1) accepts it.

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

- **Fake programs** for Podman, systemctl, apt-get, getent, cosign,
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
  the one copy of a database (`state.json`, `changing`, `verified_by`, the
  swap marker, `snapshot.for`, the new snapshot, a rollback copy and its
  `.for`), is written by atomic write.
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
- **R-DUR-8** *(New)* The snapshot swap is one transaction: the new copy is
  flushed, renamed to `.new`, and the directory flushed; then the marker,
  naming the change and the new copy's size and sha256, is written and the
  directory flushed; then the copy is renamed over the snapshot,
  `snapshot.for` written and the directory flushed; only then is the
  marker removed and the directory flushed.
- **R-DUR-9** Every run that reads the snapshot first settles a swap: with
  a whole marker, a `.new` or snapshot matching the marker's size and
  sha256 is finished; a missing marker means any `.new` is removed; a
  damaged marker with `.new` is undone; anything else is refused before
  any change.
- **R-DUR-10** `snapshot.for` always names the release whose database the
  snapshot holds; a `--rollback` given the snapshot restores it only if
  `snapshot.for` names the image being installed.
- **R-DUR-11** One snapshot is kept, free space checked first, replaced
  only once the new one is complete; an unfinished change's snapshot is
  never replaced.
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
  again). A failed run leaves it.
- **R-DUR-17** After starting Sync, the tool checks that the hold is gone
  and Sync is active and healthy, never the start's status alone.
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
  does not reach it and task 7.3 says how a power cut's leftover one is
  removed.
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
  shared tools* they, and the recovery tool, take the server-wide lock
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
  exists, saying it is a leftover and how to remove it.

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
  first install that never finished (its record, the release it goes
  from null, and nothing a first install never makes: the snapshot,
  anything in `rollback/`, or `rollback/` itself if it is not a directory
  that can be listed) holds no installation: that installer is run
  again. A first install's record beside something a first install never
  makes is no first install's.
- **R-REF-3** A damaged `changing` record is refused, naming the way out;
  with a snapshot there, the way out keeps a copy of it first, since the
  run that goes on no longer knows the change was unfinished (R-DUR-11).
  With `state.json` missing too, the way out puts `state.json` back first
  when anything else marks an installation (the hold included), and,
  when the record is the only mark, is a first install's: the record
  moved aside and that installer run again.
- **R-REF-4** While a change is unfinished, only the run that finishes it
  or an allowed `--rollback` may go on.
- **R-REF-5** No downgrade but by `--rollback BACKUP`.
- **R-REF-6** `--rollback`'s backup must be Sync's database; a retry
  restores the saved copy; a path that now holds something else is refused
  before any change, naming the two ways on.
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
- **R-REF-11** A host command refuses while a restart is pending or Sync
  is held, telling the administrator to run the installer again. *On the
  shared tools* it also refuses while a `changing` record exists, since
  `state.json` may then name an older release than the database's.
- **R-REF-12** Every refusal comes before any change of the run's own and
  says "nothing was changed" only when true.
- **R-REF-13** While Sync is held, every failure under the locks names
  the ways out, but for the installer's refusal of a state directory
  that is not trusted ([The installer](#the-installer)); before the
  locks nothing is known of the hold.
- **R-REF-14** Limits are bounded; only root runs the tools; an account or
  group that clashes with uid/gid 10001 is refused.
- **R-REF-15** The installer changes nothing until the administrator
  confirms at a terminal (a bounded wait) or passes `--yes`; with neither
  it refuses.

### Other safety requirements

- **R-OTH-1** Each one-off is named `parishkit-sync-run-PID-RANDOM`; an
  existing name is refused, never removed; removal is by exact name.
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
  updater's rollback and the recovery tool); a non-Sync file is refused
  before copying; a database in WAL mode with another page size restores.
- **R-OTH-13** *(New)* A unit name the image ships must match the units'
  pattern; a unit no longer shipped is stopped and removed.
- **R-OTH-14** The swap line is added on a line of its own; a partial
  swapfile is made again.
- **R-OTH-15** The end-to-end test runs only where its sentinel says the
  machine is disposable, and never cleans up.
- **R-OTH-16** What the installer's one-offs print reaches the install
  log, except a setup code or a key.
- **R-OTH-17** An inherited environment cannot change what the published
  tools do; the published installer installs only its own release.
- **R-OTH-18** Every run rewrites `sync.yaml`'s trusted proxies from the
  Podman network's current subnet.
- **R-OTH-19** `collectstatic` runs once `state.json` names the new
  release and before the hold is lifted. *On the shared tools:* once
  `migrate` has run, and before the hold is lifted.
- **R-OTH-20** *(New)* The published installer has a build-provenance
  attestation and a checksum, uploaded to a draft release before it is
  published, and is never replaced.
- **R-OTH-21** *(New)* The published installer contains no test or
  rehearsal mode.
