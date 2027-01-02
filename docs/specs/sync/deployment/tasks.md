# ParishKit Sync — Release, image and installer tasks

Implementation tasks for the [deployment spec](spec.md), in three parts
under epic [#2205](https://github.com/epiphany40223/parishkit/issues/2205):

- **Release and image** (phases 1–3), for the spec's
  [Release and image](spec.md#release-and-image) and
  [Verification](spec.md#verification), tracked in
  [#2209](https://github.com/epiphany40223/parishkit/issues/2209). It
  landed as three pull requests, one per phase; the last said
  `Closes #2209`.
- **[Installer and host runtime](#installer-and-host-runtime-2225)**
  (phases 4–7), tracked in
  [#2225](https://github.com/epiphany40223/parishkit/issues/2225), which
  consumes what the first part publishes: what is built so far.
- **[The rest, on the shared host tools](#the-rest-on-the-shared-host-tools)**
  (phases 10–15): the installer's remaining work and the updater
  ([#2226](https://github.com/epiphany40223/parishkit/issues/2226)).

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Design decisions

- **A release workflow of Sync's own.** `.github/workflows/sync-release.yml`
  runs on `sync-vX.Y.Z` tags (and a dispatch that never
  publishes, below). Stewardship's `release.yml` and `release.sh` are not
  changed: the two products' jobs and permissions differ, and a Sync
  failure never touches Stewardship's release. The shared rules are not
  forked: evidence comes from `release_evidence.py --product sync`
  ([#2208](https://github.com/epiphany40223/parishkit/issues/2208)).
- **Sync's version is its own.** `src/parishkit/sync/version.py` holds
  `VERSION`; Stewardship has its own and so does the distribution
  (`pyproject.toml`). `parishkit-sync --version` prints Sync's. A release tag
  must be an ancestor of `main` and exactly `sync-v` + `VERSION`
  ([#3241](https://github.com/epiphany40223/parishkit/issues/3241)).
- **The image** is built from `deploy/sync/Dockerfile` with its own
  default-deny ignore file (`deploy/sync/Dockerfile.dockerignore`), never
  the root `.dockerignore`, which is Stewardship's image policy. It leaves
  out every Stewardship file. A builder stage builds the wheel; the final
  stage is a pinned slim Python base, with the hash-locked
  `requirements/sync.txt` and the wheel installed, and no compiler, build
  tools or pip. The lock is compiled from `pyproject.toml`'s base
  dependencies and the `sync` extra alone (never `--all-extras`),
  constrained to `requirements/dev.txt`: Sync's CI installs
  `requirements.txt`, which that lock constrains, so the image ships
  exactly the versions Sync was tested with. The builder's
  `requirements/sync-build.txt` is constrained to
  `requirements/stewardship-build.txt` the same way.
  [#2494](https://github.com/epiphany40223/parishkit/issues/2494) separated
  that development lock from Stewardship's image lock. It runs as
  a non-root user, by default `parishkit-sync serve`. CI and the release
  build it with Docker (BuildKit): Podman 4.9's builder drops `src/` under
  the ignore file's default-deny. The image paths and Sync's locks are
  Sync-owned in `tools/ci/affected.py`, so they never run Stewardship's
  groups.
- **The Caddy pairing is signed.** `deploy/sync/caddy-image` pins the
  Caddy image by digest. The build writes it into the Sync image as the
  label `io.parishkit.sync.caddy-image`, so verifying the Sync digest's
  signature also authenticates the Caddy digest it names. The release also
  publishes it in a `release.json` asset and its notes.
- **One smoke test** (`deploy/sync/smoke.sh`) for CI and the release: the
  image in isolation (no network, read-only, no capabilities), then Sync
  behind the paired Caddy digest on a private network, checked through
  HTTPS. CI loads the built image into Podman (`docker save` piped to
  `podman load` keeps its ID) and runs it there, the runtime the VMs use;
  locally it can run under Docker. Every wait logs what it waited for, its
  limit and the time elapsed. Every Sync container runs with no
  capabilities, no privilege gain, a read-only root filesystem and a
  private `/tmp` (SQLite and gunicorn write there), which the installer's
  units ([#2225](https://github.com/epiphany40223/parishkit/issues/2225))
  match.
- **Registry-pushed signature and attestations.** A keyless `cosign`
  signature, a build-provenance attestation and an SPDX SBOM attestation,
  all pushed to the registry. The release verifies them with the exact
  commands the installer and updater use, pinned to the exact tag's
  workflow identity, before any GitHub Release exists.
- **Proved without a real tag:** the `sync-image` CI job builds and
  smoke-tests on every Sync change; a dispatch of the release workflow
  does everything but publish and sign; a rehearsal dispatch (publishing to
  a separate package) runs only with the Administrator's explicit
  approval.

## Phase 1: version, image and smoke test (PR 1, `Refs #2209`)

- [x] 1.1 Add `src/parishkit/sync/version.py` and make
  `parishkit-sync --version` print `parishkit-sync <VERSION>`. Test it.
- [x] 1.2 Lock Sync's runtime dependencies in `requirements/sync.txt`
  (with hashes, from the `sync` extra) and the build backend in
  `requirements/sync-build.txt`, each constrained to Stewardship's
  matching lock; test that the locks cover them, hold no other extra's
  dependencies and are compiled against Stewardship's locks (the release
  refuses differing pins, 3.1); make them and `deploy/sync/` Sync-owned
  in `tools/ci/affected.py`.
- [x] 1.3 Add `deploy/sync/Dockerfile` and
  `deploy/sync/Dockerfile.dockerignore` (multi-stage, slim base pinned by
  digest, no build tools, non-root, OCI labels and the Caddy label), and
  `deploy/sync/caddy-image`.
- [x] 1.4 Add `deploy/sync/Caddyfile`: TLS for the portal's name, HTTP to
  HTTPS, security headers with HSTS, static files from the collected
  directory, everything else proxied to Sync on the private network.
- [x] 1.5 Add `deploy/sync/smoke.sh`: the isolated checks and the
  Sync-behind-Caddy checks through HTTPS, with logged, bounded waits.
- [x] 1.6 Tests: static checks of the Dockerfile, ignore file, pin and
  Caddyfile (`tests/sync/test_image.py`, always run), and built-image
  checks (`tests/sync/image/`, collected only with
  `PARISHKIT_RUN_SYNC_IMAGE_TESTS=1` and the image in `SYNC_IMAGE`): no
  Stewardship file or import, every Sync and shared file, no build tools,
  non-root user, version, labels.

## Phase 2: the image in CI (PR 2, `Refs #2209`)

- [x] 2.1 Add the Sync-owned `sync-image` job to `ci.yml` (Docker build,
  then `tests/sync/image` and `smoke.sh` under Podman on `ubuntu-24.04`,
  the VMs' Podman 4.9), list it in `release_evidence.py`'s `CI_JOBS` and
  `REQUIRED_JOBS["sync"]`, and pin it in the CI tests (Stewardship's
  conditions: sync-tests' `if`, a time limit, `contents: read`, nothing
  needs it, a full run under 100 jobs). It follows its own classifier
  output, `sync_image`: `sync`'s decision plus any path the image ships,
  read from the image's ignore file, which the static and built-image
  tests read the same way. (Narrowed by
  [#2665](https://github.com/epiphany40223/parishkit/issues/2665): it now
  follows `sync_browser`, the image's own inputs and what the image ships
  but Sync's host Python.)
- [x] 2.2 Add `release_evidence.py wait`, release.yml's evidence polling
  loop as a subcommand for Sync's release workflow, purely additive: each
  poll is one `select`, the total wait is bounded, and a timeout logs what,
  the limit and the time spent (tested with the existing fake `gh`).
- [x] 2.3 Scan Sync's image and its Caddy pin in `security-scan.yml`, in
  their own matrix entries (`sync`, `sync-caddy`), the Caddy reference read
  from `deploy/sync/caddy-image`, and with no ignore entries: an ignore is
  a risk acceptance the Administrator decides per finding. Both pass
  `--config deploy/sync/grype.yaml` (which ignores nothing), since grype
  otherwise reads any `.grype.yaml` in the checkout root.

## Phase 3: the release workflow (PR 3, `Closes #2209`)

- [x] 3.1 Add `.github/workflows/sync-release.yml`: tag and version
  checks, a refusal when Sync's locks pin a version Stewardship's locks
  (what Sync's CI installed) do not, with the regenerate command, Sync's
  full-CI evidence, build, push, a smoke test of the image
  pulled back from the registry by digest under Podman (what the VMs run,
  never a local copy), keyless signature, provenance and SBOM attestations pushed to the registry,
  self-verification, and a GitHub Release (not marked Latest) with
  `release.json`. Its dispatch builds and smoke-tests without publishing;
  its rehearsal mode needs the Administrator's approval and runs on `main`
  only. Publishing waits for a reviewer in its environment (`sync-release`
  or `sync-rehearsal`) and refuses to start when that environment is
  missing or has no required reviewer.
- [x] 3.2 Name Sync's tag prefix in `tools/release_tags.py`, with a test
  that Stewardship's release tools ignore `sync-v*` tags.
- [x] 3.3 Document the verification commands and the Caddy pairing in the
  deployment spec, and add a Sync release guide.
- [x] 3.4 Before publishing, scan the built Sync image and the paired
  Caddy digest with the security scan's grype gate (fixed High or
  Critical), and refuse the release on any such finding that
  `deploy/sync/scan-accepted.json` does not list for its installed version
  with a date, a review-by date and a justification (each entry is the
  Administrator's risk acceptance; Sync's grype configuration ignores
  nothing), naming every finding in the log; test the refusal. A Sync release then never ships a known fixable
  finding silently: a re-pin clears it, or the Administrator accepts it.
- [x] 3.5 Make `security-scan.yml`'s `sync` and `sync-caddy` entries run
  the release gate's grype call and `release_check.py scan` (#2516), on a
  pinned Python, so the weekly run fails only on a new finding or an expired
  or stale acceptance, never on the Administrator's standing ones; test both
  directions, and that it fails closed on a failed or unreadable scan, by
  running the step itself against a fake grype, and that Stewardship's
  entries are unchanged.

## Installer and host runtime (#2225)

The [Installer](spec.md#installer) and [HTTPS](spec.md#https), tracked in
[#2225](https://github.com/epiphany40223/parishkit/issues/2225), written
in Python as [host tooling](../host-tooling/spec.md) describes. The work
lands as the small pull requests below, in order, each under about 1,500
changed lines including its tests and each reviewed on its own diff. Each
says `Refs #2225`, until the last of
[the rest](#the-rest-on-the-shared-host-tools) closes it.
Each one names the requirements (`R-…`, listed in
[host tooling](../host-tooling/spec.md#requirements)) whose tests it adds;
a requirement is done when its test passes in the tier the pull request
names.

### Installer design decisions

- **Python, standard library only, two packages.** Sync's
  `src/parishkit/sync/host/` and the shared `src/parishkit/hosttools/`
  ([#3521](https://github.com/epiphany40223/parishkit/issues/3521)) are
  built into zipapps for the installer (a release asset), the host
  command (a host file in the image) and the end-to-end test (CI only).
  See
  [host tooling](../host-tooling/spec.md#delivery).
- **The host files ship in the signed image.** The quadlets
  (`deploy/sync/host/`), the Caddyfile and the host command's zipapp are
  copied into the image at `/usr/local/share/parishkit-sync/host/`. The
  installer and updater copy them out only after verifying the image, so
  what runs a release is signed with it, and the installer only bootstraps.
- **The units match the smoke test.** The Sync and Caddy containers run
  with exactly smoke.sh's `HARDENED` and `CADDY_HARDENED` flags, with the
  same mounts, and only Caddy publishes ports (TCP 80 and 443; HTTP/3 is
  off). A test keeps the units and smoke.sh the same.
- **Health checks that cannot loop or widen what Caddy runs.** Sync's is a
  liveness check that never imports Django, so a 503 from `/health` (which
  a restart cannot fix) does not restart it. Caddy's is a plain HTTP
  request to port 80 with busybox `nc`, which a hung Caddy fails (smoke.sh
  checks that against a stopped Caddy); the check runs no curl, wget or
  TLS client (the image has them; nothing Sync configures runs them),
  which the Administrator's acceptance of Caddy findings may rely on.
  Failures
  restart the container with a delay that grows from 10 seconds to 2
  minutes with each automatic restart since the unit was last started by
  hand.
- **`release.json` is untrusted input.** The Sync digest is used only
  after `cosign` verifies it against the exact tag's identity, and the
  Caddy digest comes only from the verified image's label, which must
  equal `release.json`'s.
- **State for the updater** is `/var/lib/parishkit-sync/state.json`: the
  release, both digests, the DNS name and an install ID for the update
  jitter. The configuration and the keyring live in `/etc/parishkit-sync/`.
  On the shared tools the shared core writes it, with these fields kept.
- **Proved without a release:** logic tests drive the flows against a fake
  host with a power-cut model; process tests run in their CI job or a
  container; an end-to-end run in its own CI job (and on a throwaway
  Ubuntu 24.04 VM) installs a locally built image from a local registry,
  signed with a key generated for the run, using a test-stamped installer
  that is never published. Key verification exists only in that build.
  (15.3 and 15.4 are its form on the shared tools, which have no
  `--rehearsal` mode: the release workflow's rehearsal checks `main`'s
  identity.)
- **The bash installer is the reference, not the base.** The branch
  `pr/sync-install-script` (never merged) and its fourteen review rounds
  are where the requirements came from; no code is ported line by line.

### Phase 4: host files in the image (PR 1, `Refs #2225`)

- [x] 4.1 Add the quadlets in `deploy/sync/host/` (the network, the data,
  static and two Caddy volumes, and the Sync and Caddy containers), and
  ship them with the Caddyfile in the image.
- [x] 4.2 Turn HTTP/3 off in the Caddyfile, harden Caddy in smoke.sh as
  its quadlet does, and check in the smoke test that no `Alt-Svc` is
  sent.
- [x] 4.3 Add `parishkit.sync.healthcheck`, the container's liveness
  check.
- [x] 4.4 Tests: the units against smoke.sh (hardening, mounts, ports),
  the placeholders, the health checks and restart limits, and the built
  image's copies of the host files.

### How these pull requests land

Each names its prerequisites. Tiers: L = logic tests against the fake
host; P = process tests (their CI job or a container only); S =
structural tests; E = end-to-end (a disposable machine only). Sizes are
estimates of changed lines including tests. A requirement listed in two
pull requests says which part each proves. **Shared paths** marks a pull
request that touches a path outside Sync's own trees (`ci.yml`,
`sync-release.yml`, `deploy/sync/`, a shared test): it merges outside
Stewardship's nightly release cutoff, and the coordinator dispatches a
fresh full run (`jobs=all`) for it. A new CI job follows 2.1's checklist:
listed in `release_evidence.py`'s `CI_JOBS` (and, if it gates Sync's
releases, `REQUIRED_JOBS["sync"]`), an `if:` on Sync's classifier output
(or a narrower host-tooling output), a time limit, `contents: read`,
nothing of Stewardship's `needs:` it, a full run under 100 jobs, and the
CI pin tests updated.

### Phase 5: the host package (`Refs #2225`)

- 5.1 **Skeleton**, in three pull requests, in this order:
  - [x] 5.1a **The guard and the tier gate** (about 850; needs nothing):
    the audit-hook guard for tiers L and S with its own failing examples,
    the explicit list of tier L and S files, and the collection gate that
    leaves tiers P and E out off their jobs with a summary line, each
    proved by nested pytest runs. R-PROC-17. Tiers L, S. The
    maintainer's decision on running tiers L and S on a developer's Mac
    waits for this one to merge with its failing examples shown to fail.
  - [x] 5.1b **Runtime, paths, output and the build** (about 900; needs
    5.1a): `runtime` and the zipapp's `__main__.py`, `paths`, `output`,
    the build tool and its reproducibility test, and the import rules (a
    test under `tests/sync/`). R-REF-9, R-OTH-3 (the scrubbing itself).
    Tiers L, S (the import rules).
  - [x] 5.1c **The structural tests** (about 650; needs 5.1b): the
    structural-test harness with its allowlists and failing examples, and
    the old-syntax check of `runtime` and `__main__.py`. Tier S.
- [x] 5.2 **Process decisions** (about 1,200; needs 5.1): `supervise` with
  a recording `Syscalls`: the group-target rules, the TERM, grace, KILL
  and reap schedule, the bounded reap and its report, counting handlers,
  the launch order, cleanup. R-PROC-3 to 6, 8, 9, 19 (decisions). Tier L.
- [x] 5.3a **Process syscalls** (about 1,400; needs 5.2; shared paths:
  `ci.yml`): `syscalls` (`posix_spawn` with its mask, defaults and output
  file, pidfds, `waitid`, `killpg`, the wakeup descriptor, the
  environment), the signals at start, and the process-test job (in a PID
  namespace of its own, its harness refusing unrecorded targets; every
  module of the process tests' directory, `__init__.py` and `conftest.py`
  included, calls `tiers.require` first), and a structural rule, with a
  failing example, saying which modules may import `syscalls` and the real
  host (the entry points; `supervise` takes an injected `Syscalls`). It
  merges once two of the facts the design rests on are proved by test:
  `posix_spawn`'s mask and defaults as the child sees them on Python
  3.12.3 (a tool started with `SIGCHLD` ignored included), and the audit
  events the tier L guard relies on (the guard's tests, run in the
  process-test job on that Python). R-PROC-1 to 6, 8, 13, 14, 16, 18,
  21 (in real processes), R-PROC-19 (in real processes, with the group
  made to look stuck: no container can hold a process stuck in the
  kernel). Tiers P, S. What 5.2's review
  left for it:
  - `running()` reads `/proc`: the structural rules let `syscalls` read it
    (and open files, only to read them);
  - `Call` gains the environment and the output file (a descriptor its
    caller opened and reads, so `Ended` needn't carry it); terminal calls
    are 5.3b's;
  - `reap` never blocks (it raises if the leader has not ended), and the
    real `wait` drains the wakeup descriptor;
  - `spawn` when `posix_spawn` succeeds but opening the pidfd fails: the
    child is recorded without a pidfd and stopped by its group, still its
    own and unreaped (R-PROC-4), and the run says so.
- [x] 5.3b **Terminal calls and Podman's helpers** (about 700; needs 5.3a;
  shared paths: `ci.yml`): terminal calls (`os.tcsetpgrp` with `SIGTTOU`
  masked, the refusal of a tool not in the foreground, and the step that
  hands the terminal back after every call's end, stops and abandons
  included), tested in a pty; and the last fact the design rests on,
  Podman's helpers (conmon, aardvark-dns) leaving the client's group on
  Podman 4.9.3, proved as root in a small job of its own on the runner,
  `sync-podman` (the one named departure from R-PROC-16, which the spec
  records with its reason), with a gate of its own in `tiers.GATED`: the
  directory `tests/sync/host/podman` and the variable
  `PARISHKIT_RUN_SYNC_PODMAN_TESTS`, in GitHub Actions only, so tier P's
  job never runs Podman and the Podman job never collects tier P.
  R-PROC-2, 7. Tier P. Nothing that relies on the lock holder (5.5)
  merges before it.
- [x] 5.4 **Durability** (about 1,400; needs 5.3a, whose job runs its
  process tests): `durable` and the fake
  filesystem's power-cut model, with tests of the model itself, and the
  real filesystem adapter. R-DUR-1, 2, 20. Tiers L, P, S.
- [x] 5.5 **Locks and the holder** (about 1,300; needs 5.3b, 5.4): `locks`
  (the three locks, lock-file rules, answers, bounded waits) and the lock
  holder, proved by killing a caller mid-call, with a decision test that
  every KILL, on the timeout path too, goes to the holder's group. Every
  descriptor is non-inheritable since 5.3a (inherited ones too), so the
  holder gets its lock descriptors only through spawn actions (`Call`
  naming them, `syscalls` adding a `POSIX_SPAWN_DUP2` for each; a host
  command's holder keeps its host-command lock too), with the tool's
  standard error at descriptor 5 for the holder's messages. R-LCK-1 to
  9, 11, 16 (the lock itself, and naming the first host command). Tiers
  L, P. The holder mode of each zipapp (its entry point running
  `locks.Holder` for `hold` arguments) is wired by the entry point's own
  task (6.1, 7.1).
- [x] 5.6 **The host and state** (about 1,400; needs 5.4): the `Host`
  boundary, real and fake (without fake programs yet), and `state`
  (`state.json`, `changing`, the hold, the pending list, added to `paths`'
  table of files written atomically), and R-DUR-26's sweep as a function:
  it takes no lock and is tested on the fake; its use, under the
  exclusive lock, is 7.1's. For each name in `paths`' table, it removes
  the `.NAME.TOKEN.tmp` files a power cut mid-write leaves beside it
  (5.4), found by those exact names, through `durable`, regular files
  only, no link followed; nothing else is swept. For that, 5.6 adds the
  primitives the sweep needs to `durable.Filesystem` (listing a directory
  and `lstat`) and to the spec's primitive list, and a public, checked
  removal in `durable` (a regular file of a leftover's exact form, no link
  followed), so no flow needs `durable`'s private helpers. `Host`
  subclasses `Disk` rather than holding one, since the structural rule
  would record a delegation (`self._disk.fs_write`) in the host module.
  R-DUR-3, 14
  (the record's form), 19 (the list's form), R-REF-1 to 3; the files'
  forms are the host-tooling spec's
  [State files](../host-tooling/spec.md#state-files). The fake
  host's harness joins the structural tests' `modules()`. Tiers L, S.

### Phase 6: the host command (`Refs #2225`)

- [x] 6.1 **One-offs and commands** (about 1,500; needs 5.5, 5.6; shared
  paths: `deploy/sync/Dockerfile`): `oneoff` (naming, hardening, the
  run-time flag checks, removal by exact name), the fake Podman, the
  host command's flow (one at a time, its state checks), built into the
  image as a host file. R-OTH-1, 2, 4, 7, R-PROC-10, R-LCK-12 (listing the
  one-offs), 16 (the leftover refusal), R-REF-10 (Podman's absent statuses), R-REF-11,
  R-PROC-22 (bounded output).
  As the first entry point that runs `supervise`, it says again on
  standard error, after cleanup, the messages the install log failed to
  take (`report_failures`), saying the log is incomplete, with its exit
  status unchanged, and tests that; and a call that raised `Unwatched`
  ends the run with a failing status. The host command's holder mode
  (5.5): `hold` arguments run `locks.Holder` with the environment the
  entry point reads and its messages written to `syscalls.REPORT` (the
  tool's standard error, never the call's output), its launcher starts
  Python isolated (`-I`), and tier P proves a held call through the built
  zipapp, its messages kept out of the call's output. Before anything
  else, the entry point makes sure descriptors 0 to 2 are open
  (`/dev/null` onto any closed one): a held call needs the tool's
  descriptor 2, and a closed one would take the first file it opens.
  Tiers L, S, P. What it decided (the host-tooling spec's
  [The host command](../host-tooling/spec.md#the-host-command)):
  - `oneoff.check` runs in `Host.run` and `FakeHost.run` alike, and wants
    the required flags as Podman's first options, in order, so no other
    option's value can pass for one; it reads the options after them by
    arity, from a table of those the flows write (`oneoff.OPTIONS`),
    refusing any other option or form, so an option's value is never
    taken for the image; and it refuses any later `--rm`, `--pull` or
    `--log-driver`, in any spelling, before the image (the first
    argument that is not an option, or the one after a `--` that is not
    a value), since Podman takes a repeated flag's last value;
  - holder mode is reachable by anyone who may run the host command, so
    before it starts anything it proves it holds, at descriptors 3 and
    4, the deployment lock shared and the host-command lock exclusively,
    through those descriptors' own open file descriptions (read from
    `/proc/self/fdinfo`), which `sudo`'s `closefrom` never lets a caller
    pass; and it runs only `/usr/bin/podman`, exactly as the flow holds
    it (`command.flow_holds`): a one-off's `run` as the flow's builder
    (`command.command_call`) writes it for one of the commands and the
    installed image (`state.json`'s `sync_image`), or an `rm --force` of
    a one-off. The holder's parent is not checked (the host's Python,
    shared by every Python program);
  - a one-off whose start Podman refuses because a container took its
    name after the run looked for it is not removed: that container is
    another's (R-OTH-1);
  - a call's output is watched through a stop's grace too, looked at once
    more when its leader ends, and watched by a held call's lock holder,
    which stops its program past 4 MiB, so a call whose tool was killed
    outright is bounded as well;
  - a prompting command refused for want of a terminal (`NoTerminal`,
    before anything starts) leaves no one-off, so cleanup removes none;
  - the fake host keeps Podman's images and containers (none running)
    across a reboot, as `/var/lib/containers` does;
  - the host command runs only the commands the deployment spec lists
    (`setup`, `recover`, `create-key`, `rotate-key`, `delete-key`,
    `migrate`); any other name is a usage mistake, refused before any
    lock, log line or Podman call, as a defence in depth for a command
    run as root;
  - `parishkit-sync` runs Django's commands with Sync's settings fixed
    (`cli.run_command`, not `execute_from_command_line`) and refuses
    `--settings` and `--pythonpath` in any spelling with status 2 before
    the command runs, so no caller's arguments import code beside a
    writable keyring (the host-tooling spec's
    [The host command](../host-tooling/spec.md#the-host-command));
  - only the one-off and its removal are held; the listing and the name
    check are plain lookups;
  - a non-terminal call's output goes to an unlinked `O_TMPFILE` file in
    `/run` and is read back once the call ends, bounded (R-PROC-22):
    `supervise` stops a call whose file passes 4 MiB, with no grace
    before KILL, and `read_all` reads back at most that, saying how much
    was cut; `RLIMIT_FSIZE` would reach Podman's and the container's own
    writes, so it is not used;
  - an install log that cannot be opened makes every message one the log
    failed to take, so each is said again on standard error; one that
    cannot be closed is said there, the status unchanged;
  - anything unexpected in the flow (a program that cannot be started,
    its output file that cannot be made or read back) is said through the
    log, naming the step, and ends the run with status 1 after cleanup;
  - the launcher names the zipapp by its own path (`sys.argv[0]`),
    resolved once at start-up to an absolute path with no link in it, not
    `paths.HOST_COMMAND`, so tier P runs the built zipapp from a scratch
    directory, and neither a later directory change nor a link pointed
    elsewhere changes which file the holder runs;
  - the image builds the zipapp in its build stage with the fixed
    `SOURCE_DATE_EPOCH` 315532800 and copies it beside the other host
    files (mode 0644; the installer installs it, 7.3).
  - `tools/ci/affected.py` runs `sync_image` for any change to the host
    package (`SYNC_HOST_IMAGE`): the image runs `build.py`, which packs
    `runtime.py` and every other module into the zipapp it ships;
    `tests/sync/test_ci_scope.py` ties the files `build` packs to that
    rule. The host tooling's tests still skip the image job.
- [x] 6.2 **Backup and restore** (about 1,200; needs 6.1): online backup,
  re-checks where the image's user can write, publishing by link, the
  restore one-off the installer uses, and the walk that reaches a path
  under a directory the image's user can write: from a trusted directory,
  one component at a time, with `dir_fd` and `O_NOFOLLOW | O_DIRECTORY` at
  each, as `durable.Filesystem`'s precondition requires (the primitives
  follow a link at an earlier component). R-DUR-21, 22, R-OTH-10, 11,
  12. Tiers L, P. `backup DIR` joins the host command's flow here, and
  `backup` joins `command.COMMANDS`. What it decided (the PM's decision
  of 2026-12-08; the host-tooling spec's
  [Backup and restore](../host-tooling/spec.md#backup-and-restore)):
  - DIR and every directory above it from `/` must be root's and not
    writable by group or others, a sticky `/tmp` included, since Podman
    resolves a `--volume` source by path after the tool's checks. DIR
    must also be a dedicated backup directory (the PM's decision of
    2026-12-08, B1 of the independent review: root publishes a file
    whose bytes others can shape, so never into a drop-in directory such
    as `/etc/logrotate.d`): `root:root` 0700 (`mode & 0o077 == 0`),
    holding only names the command makes (backups, kept copies, working
    directories and root's temporary), checked through its descriptor
    after the walk and before anything is made, and not under
    `/var/lib/parishkit-sync` or `/etc`, `/usr`, `/boot`, `/proc`,
    `/sys`, `/dev`, `/run` or `/var/spool`, compared by the names walked
    (`Durable.walk_trusted`). The refusal names the directory and suggests
    `sudo install -d -m 0700 /var/backups/parishkit-sync`.
    `Durable.open_trusted` walks there with new descriptor-relative
    primitives (`fs_open_dir`, `fs_fstat`, `fs_mkdir_at`,
    `fs_open_read_at`, `fs_tmpfile_at`, `fs_create_at`, `fs_pread`,
    `fs_link_open`, `fs_stat_at`, `fs_unlink_at`, `fs_rmdir_at`,
    `fs_list_dir`), on `host.Disk` and the fake alike;
  - the working directory `.parishkit-sync-backup.PID-TOKEN` is made
    10001:10001 0700 at creation, DIR flushed at once, and re-checked
    through a descriptor of its name (device, inode, owner, mode) before
    the one-off and before root reads the copy;
  - the copy must be a regular file with one name, the image's user's;
    its name is opened once and only that descriptor is read. Root
    publishes a copy of its own, never the image's user's file (the
    PM's decision of 2026-12-08, local review round 2: an owner change
    revokes no descriptor or shared mapping that user opened earlier,
    so `fs_take` and R-OTH-10's exception for it were dropped). Root's
    copy is made in DIR, 0600, with `O_TMPFILE`, or exclusively at
    `WORK.tmp` where that fails with `EOPNOTSUPP` or `EISDIR` (removed on
    every path); exactly the size `fstat` gave at the open is copied, a
    size that changed refuses the backup, and SQLite's header is read
    back from root's copy before it is flushed. It is linked from its
    descriptor (`fs_link_open`, `/proc/self/fd/N` with
    `AT_SYMLINK_FOLLOW`) to the first free `sync-STAMP.sqlite3`, `-2` to
    `-100`; the new name must be that file by device and inode, or it is
    removed and the backup refused (local review, round 1), and the file
    must then have one name (two if its temporary name could not be
    removed, which is then named: N1 of the independent review), and is
    flushed again after the link, then DIR (N5). A copy over 2 GiB (the
    disk budget's 1 GB for the database with as much again as margin) is
    refused before root copies it (N2), saying the database's size and
    the limit: a known bound (the reviewer's re-check, Note 2). A sparse
    copy is not refused (the re-check, S3: `st_blocks` lags on ZFS and
    shrinks under compression, so LARGEST alone bounds what root
    writes). The copy proves only that the published
    file is out of the image's user's reach, not that its content is
    untampered (that user can write the live database anyway). DIR's
    filesystem needs about twice the backup's size while it runs;
    `ENOSPC` or `EDQUOT` publishes nothing and says so. A failure after
    root's copy is flushed keeps it as `sync-STAMP.recovery.sqlite3`
    (`-2` to `-100`), linked from its descriptor; before that, or if
    that fails, the image's user's copy is left and said to be
    unverified, never named as the backup, and on a full filesystem to
    be removed promptly (N7). HUP, INT or TERM ends root's copy, and
    6.1's `copy_bounded`, between chunks (the supervisor's `check`,
    N6);
  - Sync's `restore` refuses a live database another connection holds
    (SQLite stays in WAL mode, locked or quietly; or, already in DELETE
    mode, an exclusive lock with no wait fails: N4), before writing, and
    refuses a result SQLite did not put back in WAL mode (N3);
  - Sync gains `backup PATH` and `restore PATH` management commands
    (`parishkit.sync.dbcopy`), run through `cli.run_command`, so
    `--settings` and `--pythonpath` are refused there too; the host fixes
    PATH and passes none of the caller's arguments, and neither one-off
    mounts the keyring;
  - hold mode accepts a backup's call only as `backup.backup_call` writes
    it for the named one-off's own working directory, and never a
    restore's (`backup.restore_call`, which 7.1's holder mode accepts).
    `backup_call` checks that directory on the host (S1 of the
    independent review): its parent walked to and dedicated by DIR's
    rules, and it, opened there with no link followed, 10001:10001
    0700; an `fstat` that fails there is a refusal like any other, hold
    mode's usage refusal with status 2, never a traceback (the
    re-check, Note 1);
  - after a backup, the key IDs are listed from the keyring's file names
    only; an empty or unreadable keyring warns and exits 1;
  - `command.COMMANDS` stays a plain literal, since Sync's CLI tests read
    it with `ast.literal_eval`;
  - tier P (`tests/sync/host/process/test_backup.py`) proves the walk,
    the primitives and publishing on a real disk, and that the image's
    user cannot rename the working directory out of a root DIR but can
    out of a sticky one; and, after the independent review, a DIR that
    is not dedicated and hold mode's working-directory check, with real
    modes and names; that a host process of the image's user cannot
    reach the copy through DIR's 0700 at all, while the held writer
    opens its copy before it drops to 10001, as a container's process
    reaches it through its bind mount. It runs as root (owners and a
    child that drops to the image's user).

### Phase 7: the installer (`Refs #2225`)

- 7.1 **Before any change** (about 1,500 planned; about 4,500 by the
  calibration of 6.1 and 6.2, so split, the PM's decision of 2026-12-09):
  options, preflight, the confirmation, state and evidence checks, release
  order, unfinished-change rules, the refusals and their words; fake
  systemctl and getent. R-REF-4, 5, 6 (the backup checks), 10
  (systemctl's and getent's absent statuses), 12 to 15, R-DUR-26 (its
  use, under the exclusive lock; when the sweep's listing of a directory
  of the table fails, with any `OSError` (`ELOOP` for a linked directory,
  `ENOTDIR` for one replaced by a file, or any other), the installer
  refuses with a clear message naming the path, never skipping it
  silently). Its check of a missing `state.json`
  (`state.installed_state`, R-REF-2) passes as `marks` the units the
  installer installs and Sync's data volume, the strongest mark: a host
  installed once and never upgraded has no snapshot, rollback copy,
  record or pending list, so with no marks a lost `state.json` there
  reads as a first install over a live database. Nine pull requests
  (7.1a to 7.1e, 7.1d and 7.1e in three each), landing in this order:
  7.1a and 7.1b each branched from `main`, and 7.1c to 7.1e2b are
  stacked, each on the one before.
  The questions they settle are B-1 to B-30 of the 2026-12-09 reading,
  each recorded in the spec by the pull request that implements it:
  - [x] 7.1a **Entry point, options, locks and holder mode** (needs 6.2):
    first, three commits of their own to merged code: the install log
    opened through a directory of root's alone (B-18; the
    host-tooling spec's [Durability](../host-tooling/spec.md#durability)),
    the run's skeleton shared with the host command (`flow`, B-25) and
    the installer's lock wait naming a killed installer's call (B-10).
    Then `installer`: its entry point (descriptors 0 to 2 first,
    `host.standard_descriptors`, `host.report_stream`, as in 6.1); the
    trust check of its own file before any lock (B-1); the options
    (B-11; `--host`'s form only, B-12); the locks; holder mode; and
    its tool in `tools.TOOLS` (then `build.TOOLS`) with `needs=("ssl",)`
    (B-27). R-LCK-1 to 4 (the
    installer's take), R-LCK-8, 9, 11 (holder mode, through the built
    zipapp), R-PROC-13, 14, 18 (the entry point), R-OTH-17 (the
    environment read only for holder mode), R-REF-14 (limits bounded,
    B-30). Tiers L, S, P (B-28). What it decided (the host-tooling
    spec's [The installer](../host-tooling/spec.md#the-installer)):
    - the installer runs only from a file only root can change, as root
      starts it again for every held call and Python re-reads a zipapp
      by its path: before any lock, its own file must be root's, have
      one name and be writable by neither group nor others, and its
      directory be reached by `Durable.walk_trusted` (any such
      directory; `/root` is the guide's); the refusal, and the install
      guide (10.1), say `sudo install -m 0600 -o root -g root /dev/stdin
      /root/….new < FILE` (the administrator's shell opens the file,
      never root, and only root reads the copy), then check that fresh
      copy with a check of exactly the release's file that fails unless
      it matches (`installer.checksum`; a stale `SHA256SUMS` fails it),
      and only then rename it to the release's name and run it from
      there, each step joined with `&&` (`installer.checked_run`); a
      copy that fails its check is never at the release's name, and
      with `/root` itself refused the refusal gives no commands (B-1,
      the PM's decision, which the Administrator may overrule);
    - the options are `--host NAME`, `--rollback BACKUP`, `--yes` and
      `-h`/`--help` (alone), parsed by hand, each at most once, by its
      whole name, `--opt VALUE` or `--opt=VALUE`, never empty, a value
      that starts with `-` only as `--opt=VALUE`; anything else exits 2
      before any lock, log line or program; no `--release` and no test
      option (B-11). `--host` must be ASCII, is lowercased and must be a
      public DNS name: two labels or more, the last starting with a
      letter, at most 253 characters (B-12; its resolution and the
      prompt are 7.1e1's);
    - holder mode proves the deployment lock exclusive at descriptor 3
      (`check_inherited`), with the launcher `/usr/bin/python3 -IS` and
      the proved path, as 6.1's; it runs only `/usr/bin/podman`, in
      exact shapes built by the flow's own builders (B-3): a one-off's
      removal, or a restore's one-off exactly as `backup.restore_call`
      writes it, accepted only with a valid record that has
      `rollback_backup`, and pinned to the record's `to_image` (B-2).
      7.4's held `migrate` and `collectstatic` one-offs use the same
      pin. Each later task adds its own calls (apt-get, systemctl, the
      extraction container, `create-key`) to `installer.flow_holds`,
      to the equivalence test (every held call the flow makes is
      accepted) and to the widening test; the host command's holder
      mode is never widened. Each tool's holder mode refuses the other's
      locks and calls (B-4);
    - a held call's holder keeps the deployment lock alone, never the
      intent lock;
    - after the locks, the run ends for now, saying nothing was changed,
      until 7.1b, 7.1c and 7.2 on add the rest.
  - [x] 7.1b **State, release order and the unfinished change** (about
    1,600; needs 7.1a): the marks (B-5: the data volume's directory, and
    `podman volume exists` when Podman is there, either counting, a
    failed lookup refusing; B-7: every unit in the quadlet directory
    matching the units' pattern, defined once, an unlistable directory
    counting), R-REF-1 to 6 in the installer, B-6 (a docstring, 7.3's and
    7.4's text, a test), B-8, the `--rollback` file's checks in a trusted
    directory (B-22), B-23, the ways out while held (B-29), the
    one-offs' first look (R-LCK-12), and the "nothing was changed"
    harness every later refusal test uses. R-REF-2 (marks), R-REF-4, 5,
    6 (backup checks), R-REF-12, 13. Tier L. As built
    ([The installer](../host-tooling/spec.md#the-installer)): the marks
    count only with `state.json` missing, and neither they nor
    Podman's answer count beside a valid first install's record while
    held (not held, they do: that install finished); a different backup
    with `--rollback` finishes an unrestored rollback (7.6 tightens
    it); a refusal of `state.json` or the record names its own ways;
    7.2c2's `to_image` refusal says "nothing of the portal's was changed".
  - 7.1c to 7.1e **Preflight, the confirmation and the sweep** (planned
    as one 7.1c of about 1,500; about 4,000 as read on 2026-12-09, so
    split in three, the PM's decision of that day, each stacked on the
    one before):
    - [x] 7.1c **The host's own checks** (planned as about 1,325;
      2,349 changed lines as built, review fixes included; needs 7.1b): a
      `preflight` module (in place of B-26); the system, Ubuntu 24.04
      on x86_64 or aarch64 (B-17; x86_64 alone since 7.2b, until an
      arm64 image ships,
      [#2958](https://github.com/epiphany40223/parishkit/issues/2958)),
      after the trust check and before the log; under the locks, the trusted-path preflight of
      `/var/lib/parishkit-sync`, `/etc/parishkit-sync`,
      `/etc/containers/systemd` and `/usr/local/sbin`, each as far as
      it exists, before `state.json` is read (B-18); R-PROC-20's
      bounded wait-and-refuse on systemd's jobs (`list-jobs`, moved
      here from 7.5, B-15 b), on a host that has systemd; the account
      and its primary gid, both databases listed whole, and the
      subordinate ID ranges; fake getent and systemctl;
      the order's reason and the facts 8.1 proves in the spec (B-16).
      R-REF-10, R-REF-14 (the account), R-PROC-20 (the wait before any
      change). Tiers L, S, P.
    - [x] 7.1d **Ports and the terminal answer** (planned with disk as
      about 1,455; read on 2026-12-09 as about 2,720 with review's
      share, so split in two, the PM's decision of that day; about
      1,770 changed lines as built; needs 7.1c): the reading of a
      program's answer moved to `supervise` (a commit of its own);
      ports 80 and 443 through `/proc/net/tcp` and `tcp6`, bounded and
      strictly read, with Caddy's unit's `is-active --quiet` (B-15 a,
      B-19); the bounded, interruptible answer on standard input (B-13,
      B-14), through its terminal opened again without blocking,
      type-ahead discarded, an answer of 256 bytes or more or not UTF-8
      refused, which no flow calls yet. R-REF-10, R-REF-14 (bounded
      limits), R-REF-15 (the bounded wait). Tiers L, S, P.
    - 7.1d2a and 7.1d2b **Disk** (planned as one 7.1d2 of about 1,170;
      read on 2026-12-09 as about 1,690, so split in two, the PM's
      decision of that day):
      - [x] 7.1d2a **What the disk check reads** (planned as about
        610; about 782 changed lines as built, review fixes included;
        needs 7.1d): free space through the walk's descriptor
        (`fstatvfs`: `f_bavail` blocks of `f_frsize` bytes, with the
        device), a name looked at
        relative to a descriptor, and `/proc/swaps`, bounded and
        strictly read, a missing table told apart from no swap; the
        fake's filesystems and table of swap. No flow calls any of it
        yet. R-OTH-11, R-REF-12. Tiers L, S, P.
      - [x] 7.1d2b **The disk check** (planned as about 1,150; about
        1,270 changed lines as built, the fixes of its reviews, the
        independent one's too, included; needs 7.1d2a):
        the check itself (B-21), per filesystem: images, swap, the
        snapshot and a margin; a rollback counts the backup twice,
        the database once and the restore's write into the live
        database; the database's size, or "not found
        (counted 0)", is logged; a filesystem that reports no size
        refuses; `podman image exists`, and the paths
        of Podman's storage, the swapfile and the database. It never
        shows or compares a swap name (they stay raw bytes). It
        renames nothing across filesystems, so the fake filesystem
        still does not refuse a rename or link across mounts
        (`EXDEV`): a limitation for the first task that could (7.4's
        snapshot, 7.6's copies). R-REF-10
        (`podman image exists`), R-REF-12, R-OTH-11. Tier L.
    - 7.1e1, 7.1e2a and 7.1e2b **The DNS name, the confirmation and
      the sweep** (planned as one 7.1e of about 1,225; read on
      2026-12-09 as about 2,740 with review's share, so split in three,
      the PM's decisions of that day: 7.1e1 and 7.1e2 first, then 7.1e2
      into 7.1e2a and 7.1e2b):
      - [x] 7.1e1 **The question's write and the DNS name** (planned
        as about 1,355; about 1,400 changed lines as built, review
        fixes included; needs 7.1d2b), in three commits. A read
        failure's reason is given in one way (`output.reason`, for
        ports, swap, os-release and the subordinate IDs). The
        question is written by the host to the terminal the answer
        comes from, opened again `O_RDWR`, with one write that never
        waits (7.1d's prompt was its caller's, unbounded); the
        installer's `ask` logs that it was asked, never the answer,
        and turns no terminal, `Unanswered` and `BadAnswer` into its
        own refusals ending "nothing was changed". The name (B-12,
        B-20): `--host`, the installed one or asked once, a typed one
        held to `--host`'s rule and never echoed; `getent ahosts`,
        strictly read, 2 refusing for an unknown name and a failed
        resolver alike; fake `getent ahosts`. R-REF-10, R-REF-12,
        R-REF-15. Tiers L, S, P.
      - [x] 7.1e2a **The question's write and the name's rule**
        (planned as about 545, the PM's split of 2026-12-09; about
        930 changed lines as built; needs 7.1e1): 7.1e1's reviews'
        carried items. On `EAGAIN` the question is tried again every
        0.25 s within its own 600 s limit, which now covers showing it
        and the answer, by a wait a signal ends, typed input discarded
        before each try (S-1, #2927); one newline after a part shown
        (N-2), none after a line read whole; queued input discarded on
        an interrupt (N-5); special-use names refuse by their last
        label, one rule text for every refusal of a name (N-1); the
        "does not resolve" refusal says `/etc/hosts` passes too (N-6).
        Tiers L, S, P.
      - [x] 7.1e2b **The confirmation and the sweep** (planned as
        about 1,065 raw; about 1,870 changed lines as built, three
        rounds' fixes and a first, drive-by commit capping a release's
        digits included; needs 7.1e2a; its tier P node of the sweep's first
        pass needs a container cycle): the banner and summary, and the
        confirmation, which names both names, the installed one and
        `--host`'s, when `--host` moves the portal, through
        `Installer.ask` (only `y` or `yes` confirms; `--yes` skips
        it), one more look at systemd's jobs after it with no wait,
        R-DUR-26's two-pass sweep (B-24), and an interim end that
        names what the sweep removed; "Nothing was changed" stops
        just before the first removal made, and the first removal
        tried clears `Installer.looking` (7.1c's N-5). The name is
        still asked without a trailing dot: in 7.1e1's container
        `getent ahosts localhost.` gave 2, since glibc's `files`
        source does not answer a dotted name from `/etc/hosts`; 8.1
        checks a search domain instead. R-REF-12, R-REF-15, R-PROC-20, R-DUR-26.
        Tiers L, S. Its harness `changed`, `refused`'s converse, holds
        every ending after the sweep's first removal.
- 7.2 **Acquisition** (planned as about 1,400; about 5,200 as read on
  2026-12-10, so split, the PM's decision of that day): apt, the pinned
  cosign, `release.json`, the downloads, verification, pulls, host-file
  extraction and the quadlet dry run; fake apt-get and cosign. R-OTH-5, 6,
  8, 9, R-DUR-23 (cosign), 26 (cosign's name in `paths`' table). Tiers
  L, S. A file written atomically must live in a directory the
  installer trust-checks first (`paths.OWN_DIRS`): the sweep lists and
  removes by path, and refuses any other directory (7.1e2b, S-1).
  - [x] 7.2b **apt, and the run past the sweep** (planned as about
    1,000; needs 7.1e2b): a `packages` module; `dpkg-query` read
    strictly; podman, netavark, aardvark-dns, ca-certificates and curl
    installed with `--no-install-recommends` and `--no-remove` (apt
    never removes a package), apt-get held (each tool's holder mode now
    names its programs), with the bounded wait for apt's locks;
    `apt-get clean` a warning only, with no wait; a stop mid-call
    says `sudo dpkg --configure -a`; `Installer.looking` cleared as
    acquisition starts, and every ending from then on says nothing of
    the portal's was changed and what the run did; the `acquired`
    harness in place of `changed`; fake apt. Its drive-by refuses
    aarch64 until an arm64 image ships
    ([#2958](https://github.com/epiphany40223/parishkit/issues/2958)).
    R-OTH-9 (C.UTF-8). Tiers L, S.
  - [x] 7.2c **The curl call** (planned as about 700 raw, the PM's trim of
    2026-12-10; about 1,360 changed lines as built, three review rounds
    included; needs `main` and the `ci.yml` pull request that installs curl
    in the tier P job; no flow calls it yet): a first, drive-by commit
    dropping the installer's `needs=("ssl",)` (B-27), as curl downloads;
    then `download`: `call` (curl's pinned argument list, in the base
    environment, and its guards), `fetch` and `refusal` (curl's answer read
    by one rule, words then the HTTP code; one table of its statuses'
    classes in words), `received` (the file read through descriptors, in 64
    KiB reads; at most 16 MiB into `/run`); `paths.CURL`, `CA_BUNDLE`,
    `NO_CA_DIR`, `WORK_DIR`; the fake curl (scripted ends only); no module
    reaches the network, and only `download` names curl. 7.5's HTTPS check
    reuses `download.call`, adding `--resolve`. R-OTH-8, R-REF-10,
    R-REF-14. Tiers L, S, P (six nodes against a local TLS server).
  - [x] 7.2c2 **`release.json`** (planned as about 775 raw, a cap of
    about 1,046; about 1,520 changed lines as built, review rounds 1
    and 2 and the independent review included; needs 7.2b and 7.2c): a
    drive-by making `state.parsed` public; then `Durable.remove_tree_at`
    (descriptors only, no link
    followed, each directory bound to its device and inode, never onto
    another filesystem, 10,000 names, 16 levels); then `release`: the
    working directory made fresh and removed at cleanup only as the
    walk proves it the one made, `release.json` downloaded, read
    strictly and its shape checked, its Sync image compared by release
    with the record's `to_image` and `state.json`'s (7.2-Q16, #2959).
    R-OTH-6, R-PROC-11. Tiers L, S.
  - [x] 7.2d **Writing what curl downloads** (planned as about 935, a
    cap of about 1,262; about 1,185 changed lines as built, review
    rounds 1 and 2 and the independent review included; needs 7.2c2;
    no flow calls it yet):
    `Durable.write_by` (another program fills
    the temporary file `durable` made, which is then checked as made and
    read in bounded chunks, `chunks_of`, for the caller's check before
    the rename; `durable.NotAsMade`), which the trip-wire counts as an
    atomic write; `paths.LIB_DIR` and `COSIGN`; `download.get` (`fetch`
    without the removal), its output guard widened to exactly cosign's
    temporary file in `LIB_DIR`, at most 256 MiB; `LIB_DIR` in
    `paths.OWN_DIRS` and `COSIGN` in the table, so the trust check walks
    it and the sweep removes its leftovers (7.2-Q5); the disk check
    counts cosign's download, 256 MiB, on that directory's filesystem,
    always. R-DUR-1, 23, 26, B-21.
    Tiers L, S, P (one node, P7: curl's `-o` writes in place).
  - [x] 7.2d2 **The pinned cosign** (planned as about 950, a cap of
    about 1,283; about 1,360 changed lines as built, review rounds 1
    and 2 and the independent review included; needs 7.2d): in
    `release`, cosign v3.1.6 kept where it
    is if it hashes to its sha256 pin (amd64's alone,
    [#2958](https://github.com/epiphany40223/parishkit/issues/2958)),
    else downloaded into `write_by`'s temporary file and checked before
    the rename; the installer's step after `release.json`. cosign's
    `--max-time` is 900 s, `download.TOTAL_LIMIT`: the real asset of
    147,143,814 bytes then needs about 0.16 MB/s (1.3 Mbit/s), where
    300 s would need about 0.49 MB/s (3.9 Mbit/s), which a slow parish
    link could miss with no override (7.2d's independent review, N-2).
    R-OTH-5, R-DUR-23. Tiers L, S.
    - [x] Every failure of `write_by` in words, with tests, not only
      `durable.NotAsMade` and `download.Failed`: an `OSError` (a link
      or other file at the temporary's name, ELOOP or NOT_REGULAR, and
      a failed create, flush or rename), `durable.TooLarge` and
      `durable.TimedOut` (N-3).
    - [x] The spec's text for two residuals (N-6): an unheld curl left
      running after the installer is killed outright writes on into
      the temporary file's inode once the next run's sweep unlinks it
      (at most 256 MiB, which the disk check counts); and a missing
      `/usr/local/lib` passes the trust walk, but `make_dir(LIB_DIR)`
      then fails (`FileNotFoundError`), in words of its own.
  - [x] 7.2e **cosign's calls** (planned as about 996, a cap of about
    1,345; about 1,155 changed lines as built; needs 7.2d2; no flow
    calls them yet): `Call.quiet`, standard output to `/dev/null` as the
    release workflow's `> /dev/null` (an SBOM attestation's output can
    pass R-PROC-22's bound), and `Call.program_fd`, a program run
    through a descriptor the tool holds (`/proc/self/fd/3`), so cosign
    runs as the file the run checked (N-1), cosign alone
    (`supervise.HELD_PROGRAMS`); in `release`, the workflow's signer and
    issuer, `identity` and `verify_calls`, the three checks held to the
    workflow's own text; `paths.COSIGN_HOME`; the fake cosign. R-OTH-5,
    R-PROC-22, R-LCK-11. Tiers L, S, P (three nodes: P1, a quiet call's
    file holds its standard error alone; P2, a held descriptor's file
    runs though its name was replaced; P3, one held at 3 already runs
    through it, left open).

What 7.1 to 7.2e built of an installer of Sync's own was removed by task
14.4, but for what [the table below](#what-becomes-of-syncs-host-package)
keeps. So the modules and tests they name may be gone. Tasks 7.2e2 to 9.1
were written for the same installer and are
replaced by [the plan below](#the-rest-on-the-shared-host-tools). Its
tables say where each of them, and each finding they carried, went.

## The rest, on the shared host tools

Sync and Stewardship share one installer and one updater
([#3216](https://github.com/epiphany40223/parishkit/issues/3216), slice 11 of
the shared spec's [Order of work](../../host-tooling/spec.md#order-of-work)).
The engine is in `src/parishkit/hosttools/` and runs in production for
Stewardship. Each product gives it **hooks**: functions the engine calls at
fixed points ([Hooks](../../host-tooling/spec.md#hooks)). This section plans
Sync's hooks for the installer
([#2225](https://github.com/epiphany40223/parishkit/issues/2225)) and the
updater ([#2226](https://github.com/epiphany40223/parishkit/issues/2226)).

"Shared" below means a module of `parishkit.hosttools`. Every claim about it
was read in the code on 2027-01-01, not only in its spec. Tiers are as
[above](#how-these-pull-requests-land).

Four facts set the order of the work:

1. **An updater that hands over comes first.** The shared installer refuses a
   release whose record names no updater (`install_steps.Steps.fetch`), then
   installs that updater and turns on its timer. But an updater first
   replaces itself with the newer release's, and only then decides anything
   (`engine.Update.attempt`). So the first one only has to hand over safely;
   the second release brings the one that updates Sync.
2. **The running release answers the updater's questions.** A later updater
   asks the image that runs to raise the maintenance barrier and for its
   health. So the first release must already have those commands (11.1).
3. **No Sync release exists.** No host has Sync's state, log or units, so
   nothing is migrated and today's forms may change freely.
4. **A production site runs the shared updater every night.** So this plan
   needs no change to `parishkit.hosttools`; [waiting](#how-the-hooks-wait)
   came nearest to needing one. A task that
   finds it does need one stops and says so; such a change is a pull request
   of its own, with Stewardship's tests.

### What becomes of Sync's host package

Task 14.4 removed what is "Replaced" or "Dropped" below in `installer`,
`packages`, `preflight` and `release`. What is kept there is used by no tool
yet; each row names the task that uses it.

| Part of `src/parishkit/sync/host/` | Becomes | By what, and why |
|---|---|---|
| `installer`: `main`, `parse`, `usage`, `run` | Replaced | `install.main`, `install.options`, `install.run`. `--host NAME` becomes a question, which `--answers FILE` can answer. `--rollback` has no shared home (14.5). |
| `installer`: `trusted_zipapp`, `launcher` | Replaced | `install.trusted`; `selfupdate.still_there` also notices a file replaced while a question waited. |
| `installer`: `untrusted`, `checked_run`, `checksum` | Dropped | The shared refusal points to the install guide, which keeps the command (10.1). |
| `installer`: locks, `hold`, `held_call`, `holder_keeps` | Replaced | `Installer.take_locks` adds the server-wide lock; `entry.holding` checks both inherited locks. |
| `installer`: `read_state`, `unfinished`, `rollback_during`, `release_order`, `kind`, `ways_out` | Replaced | `Installer.look`, `Installer.unrecorded`, `Steps.note`. Sync's own marks of an installation move to `host_checks` (14.1). |
| `installer`: `name`, `typed_name`, `ask`, `confirm`, `banner` | Replaced | `questions.collect`, `questions.confirm`; the name's rule is `names.public`. The `getent` lookup stays, as the question's check (14.1). |
| `installer`: `leftovers`, `sweep` | Kept, moved | The shared tools sweep only the updater's own copies (`selfupdate.sweep`). Sync's hooks call `state.leftovers` (11.1). |
| `installer`: `acquire`, `apt_run`; all of `packages` | Replaced | `distro.Apt.missing` and `distro.Layer.install`, with the same apt options. `apt-get clean` is dropped: the shared layer has none, and it only saved space. |
| `installer`: `fetch_release`, `cosign`, `work`, `remove_work` | Replaced | `resolve.Downloads` (`make`, `close`), `Resolver.verified`, `Resolver.check_image`. |
| `installer`: `check_one_offs`, `done`, `changed` | Kept, or replaced | The one-off check is `host_checks`, `preflight` and `quiesce`. The words about what was changed are `Steps.note`. |
| `preflight`: `assignments`, `os_release`, `supported`, `systemd` | Replaced | `platforms.os_release`, `platforms.distribution`, `platforms.systemd`, through `platforms.findings`. Closes [#3559](https://github.com/epiphany40223/parishkit/issues/3559). |
| `preflight`: `trusted_paths` | Kept: `host_checks` (14.1) | The shared run proves its own file and the state directory (`questions.load`), not Sync's four other directories. |
| `preflight`: `account`, `listing`, `subordinate`, `ports` | Kept: `host_checks` (14.1) | Nothing shared looks at these. `ports` now asks `ss` and Podman, not the kernel's tables. |
| `preflight`: `jobs`, `wait_for_jobs`, `jobs_again` | Dropped (14.1) | `units` (12.3) waits for systemd's jobs itself, for `host_checks` too. |
| `preflight`: `resolves` | Kept: `questions` (14.1) | It is the check of the DNS name's question. |
| `preflight`: `swaps`, `swapfile`, `swap_needed` | Kept: `host_checks` (14.1), `setup` (14.2) | The swapfile is Sync's. |
| `preflight`: `disk`, `filesystem`, `images_needed` | Kept for the installer (14.1); replaced in the updater | The shared installer checks no disk space itself. The updater does (`engine.Update.disk`), from the sizes that `disk_needs` gives. |
| `preflight`: `database_size` | Kept: `disk_needs` and `backup` (13.2) | |
| `state`: `state.json` and the `changing` record | Replaced for the installer and updater | `statefiles.write_state`, `changing_record`, `write_changing`. The host command keeps its reader, trimmed to those forms (11.1). |
| `state`: `installed_state`, `installed_units`, `NEVER_FIRST` | Kept, trimmed (11.1; the units' use 14.1) | The marks that only Sync has: its units, volume, snapshot and rollback copies. |
| `state`: the hold, the pending list, `leftovers` | Kept (written by 12.2 and 12.3; `leftovers` 11.1) | Sync's own; the shared spec leaves the start hold to the product. |
| `release`: `SIGNER`, `SIGNED_BY`, `PINNED`, `COSIGN_PINS` | Kept, as data (11.1) | They fill a `releases.Product` and a `resolve.Source`. |
| `release`: `FIELDS`, `fetched`, `problem`, `verify_calls`, `install_cosign` | Replaced | `releases.record`, `Resolver.verified`, `cosign.verify_calls`, `cosign.install`. |
| `release`: `compare` (a release published again) | Kept: `fetch` (14.2) | `Steps.fetch` does not compare the record's image with `state.json`'s on a repair (14.2). In an update the running release's record must already name the running image. |
| `paths` | Kept | It gains the shared files and a second `Layout` (11.1). |
| `tools` | Kept | It gains the updater, and the new module lists. |
| `command`, `oneoff`, `backup` | Kept | The host command is Sync's alone. 11.1 and 12.3 change it a little. It never uses `backup`'s restore, which waits for 13.4b and 14.5, nor `oneoff`'s `volume_exists` and `image_exists`, which are the installer's (14.1). |

### What the shared code assumes that does not fit Sync

- **Docker:** nothing in the engine or the installer calls it. The only
  mentions are comments and `platforms.PRODUCTS`, which already names Sync's
  runtime as Podman and refuses it beside Docker Stewardship (P-14). Podman
  has no service to be asleep, so Sync gives no `updater.Parts.runtime`.
- **Its log.** The shared form is `/var/log/parishkit/sync-install.log` and
  `sync-update.log`, as JSON events. The host command writes lines of text, so
  it has `sync-command.log` beside them (11.1).
- **Its working directories.** One each: the installer's fits; the updater
  has `/run/parishkit-sync-update` (11.1).
- **Its state fields.** `state.json` keeps fields it does not know, so `setup`
  may add Sync's own, but Sync's reader needs none (11.1). And `state.json` is
  written last, after the health check. The `changing` record needs a release
  it goes from, so it cannot describe a first install, and it has no
  `restored`, `rollback_from` or `rollback_backup`.
- **Its rollback.** One record covers a change and going back. After a power
  cut past the point of no return the next run restores nothing by itself: it
  marks the record failed and waits for a person, unless the product's
  `undo` shows that the database was not touched (13.4a).
- **Its messages.** Every line is scrubbed of secrets on the terminal too
  (`output.Output`), so `handoff` cannot print a setup code (14.3).
- **Its options.** No `--host`, no `--rollback`.
- **Its supported systems.** The table has six; Sync names those it supports
  (`platforms.Needs.releases`), Ubuntu 24.04 at first.
- **Its release record.** It needs `product`, `upgrade` and `updater`, which
  Sync's `release.json` lacks, and a signed bundle beside it (15.1, 15.2).
  `upgrade.min_from_version` must be older than the release, and a first
  release has no older one.
- **A schema reader.** `schema_read` is required, and Sync has no reader and
  no published fingerprint (11.2a and 11.2b).
- **Its waits.** An updater's hook gets no `pause`; see
  [How the hooks wait](#how-the-hooks-wait).
- **Its host checks.** `platforms.findings` refuses a host whose clock is not
  synchronized, whose OpenSSH offers no post-quantum key exchange, or whose
  SELinux is enforcing. Sync's installer checks none of these today, and its
  deployment spec does not ask for them. Ubuntu 24.04 should meet
  them as installed, which 15.6 shows; 10.1 names them as prerequisites.
- **The firewall.** The shared installer opens TCP 80 and 443 in an active
  firewall (`distro.Layer.open_web`). Sync's old plan never touched it. 14.1's
  summary says so, and 15.6 checks the site from outside.
- **Its rule for work behind the barrier** (HT-R-023); see
  [the drain](#the-drain-and-the-shared-time-limits).
- **Its time limits.** A hook that changes nothing has 300 s
  (`hooks.SHORT`); see [the drain](#the-drain-and-the-shared-time-limits).

### Where each open task went

| Old task | Now |
|---|---|
| 7.2e2 Verification | Shared: `resolve.Downloads` and `Resolver.check_image`. |
| 7.2e3 Pulls | 11.1 (the calls), 12.2 |
| 7.2f Host files and the dry run | 12.2 |
| 7.3 Host changes | 12.2 (host files, units, `sync.yaml`, pending list), 14.2 (account, keyring, swapfile, `multipathd`); the confirmation's list is 14.1's summary |
| 7.4 A change, part 1 | 12.3 (hold), 13.2 (snapshot), 13.3 (`migrate`, `collectstatic`); the record and `state.json` are shared |
| 7.5 A change, part 2 | 12.3 (start and stop), 13.3 and 14.3 (health), 13.4a and 13.4b (power-cut sweep); the HTTPS check is `https.check` |
| 7.6 Going back | 13.4a and 13.4b (by itself), 14.5 (by a person) |
| 8.1, 8.2 End to end | 15.3, 15.4 (CI), 15.6 (a real server) |
| 9.1 Release assets | 13.1, 15.1, 15.2 |
| 10.1 Install guide | 10.1, kept under its number, which a test looks for |

**Findings carried by the old tasks:**

| Finding | Now |
|---|---|
| 7.2e2: `home` root's and 0700 before the first check | Shared: `Downloads.make` |
| 7.2e2: the checks unheld, in order, before any pull | Shared: `Resolver.check_image` runs before `fetch` |
| 7.2e2: the identity is that of the installer's own version | Shared: `signer.identity(version)` in `check_image` |
| 7.2e2: only the descriptor that was checked is passed; it is closed on every path | Shared: `cosign.kept`, `Downloads.cosign_fd`, `Downloads.close` in cleanup |
| 7.2e2: a test that swaps cosign's name after the open | Done, as a test only, in `tests/hosttools/test_cosign.py` (11.1) |
| 7.2e2: a descriptor below 3 | Dropped: each entry point first fills descriptors 0 to 2 (`host.standard_descriptors`) |
| 7.2e2: `quiet`, `HOME`, `program_fd` pinned in `acquired()` | Dropped with `acquired()`; `tests/hosttools/test_cosign.py` pins the calls |
| 7.2e2: the words when cosign cannot be started | Shared: `cosign.cannot_run` |
| 7.2e2: `/dev/null` is a character device | 14.1 |
| 7.2e2, 7.2f: every directory under the working directory is root's alone | 12.2, tested for what it extracts |
| 7.2e3: architecture, version and Caddy labels; Caddy compared whole, its tag too | 12.2 |
| 7.3: a swapfile only when no swap is in use; one that `swapon` refuses made again | 14.2a |
| 7.3: the keyring's temporary directory removed by its exact name | 14.2b |
| 7.3: atomic files only in `paths.OWN_DIRS`, and in `/` and `/etc` (14.2a) | Done: the structural test (11.1) holds each later task too |
| 7.3, 7.4 (B-6): on a first install, the record and hold before any unit or volume | Changed: the shared mark in `answers.json` is the record, written at the first change (`Steps.save`); `setup` places the hold first (14.2) |
| 7.4: space counted after the stop, twice the database | 13.2 |
| 7.4 (N-2): the snapshot swapped in before the record, or its `.for` checked | 13.2: the shared record comes first, so whoever restores checks `.for` |
| 7.4: `.new`, `.for` and the marker join `NEVER_FIRST` | Done (13.2c), without the marker, which is gone (R-DUR-9) |
| 7.4: `state.json`'s `cosign` field | Dropped: the shared tools check cosign against their own pin, and nothing reads it |
| 7.5: no setup code unless HTTPS works | Shared order: `page` is step 11 and `handoff` step 15 |
| 7.6: copies counted at their real size; a limit in `stage_restore` | 14.5 |
| 8.1, 8.2: facts only a real machine shows | 15.6's list; those below are named one by one |
| 8.1: `podman healthcheck run` on both units; Caddy's `tag@digest` inspected as amd64 | 15.3 |
| 8.1: `podman pull --quiet` ending 0 and 125 | 12.2, in the Podman test |
| 8.1: text pasted after the answer; the modes cosign gives its files | 15.6 |
| 8.1: an IPv6-only host and a name with only an IPv4 address | 15.6, if such a server can be had. GitHub's runners cannot show it, and the worst outcome is a refusal |
| 8.2: a killed host command, end to end | 15.3 |
| 8.2: a rollback from a real `backup DIR` | 15.4, once 14.5 exists |
| 9.1: which zipapp is canonical | 13.1 (the updater, in the image) and 15.2 (the installer, an asset) |
| [#2959](https://github.com/epiphany40223/parishkit/issues/2959) | Done in `sync-release.yml`, which uploads to a draft without `--clobber` and refuses a published release. The host's side is 14.2. |
| [#2579](https://github.com/epiphany40223/parishkit/issues/2579) | Still separate. The shared refusal also asks for a copy of `state.json`, and 10.1 says to keep one. |
| [#2590](https://github.com/epiphany40223/parishkit/issues/2590) | 11.3 |

### Where each requirement went

The requirements are in
[host tooling](../host-tooling/spec.md#requirements). "Done" is built and
tested, in Sync's package or the shared one, and stays. Retired ones are left
out.

| Requirement | Home |
|---|---|
| R-DUR-1 | Done (`durable`, `statefiles`, `snapshot`); the rollback copy 14.5 |
| R-DUR-2, 3, 20, 21, 22 | Done; the structural tests cover each new module |
| R-DUR-4, 6, 16, 17 | 12.3, used by 13.2, 13.3 and 14.3 |
| R-DUR-5 | `engine.Update.gate` writes the record; the barrier before `migrate` is 13.3, before a restore 13.4b |
| R-DUR-7, 12, 13 | 14.5 |
| R-DUR-8, 11 | Done (`snapshot`) |
| R-DUR-9 | The making done (`snapshot`); the check before a restore 13.4b |
| R-DUR-10 | Done (`snapshot`); its `--rollback` half 14.5 |
| R-DUR-14 | Shared: `engine.Update.gate` and `finish`; a first install's mark, `Steps.save` and `record` |
| R-DUR-15 | Changed: shared, after the health check (`finish`, `Steps.record`) |
| R-DUR-18, 19 | 12.2 |
| R-DUR-23 | cosign done (`cosign.install`); the keyring 14.2b |
| R-DUR-25 | Done (`back`), as restated in the requirement |
| R-DUR-26 | 11.1, called by `setup` (14.2a) and `prune` (13.1) |
| R-LCK-1 to 4, 6, 7, 8, 11 | Done (`locks`, `Installer.take_locks`, `engine.Update.take_locks`, `entry.holding`); 14.5 for `--go-back` |
| R-LCK-5, 9, 16 | Done (the host command) |
| R-LCK-12 | 13.2 (`preflight`, and again in `quiesce`), 14.1 (`host_checks`) |
| R-LCK-15 | 15.3 |
| R-PROC-1 to 9, 13, 14, 16 to 19, 21, 22 | Done (`supervise`, `syscalls`, `locks`, and the tier gate) |
| R-PROC-10 | Done (the host command; `calls.OneOffs` for the hooks) |
| R-PROC-11 | Working directories done (`workdir`); extraction containers 12.2; the snapshot's and rollback's 13.2, 14.5 |
| R-PROC-20 | 12.3; the wait before any change 14.1 |
| R-REF-1, 3 | `Installer.load`, `engine.Update.load`; the host command's reader 11.1 |
| R-REF-2 | `Installer.unrecorded`; Sync's own marks 14.1 |
| R-REF-4 | `Installer.look`, `engine.Update.records`; `--go-back` 14.5 |
| R-REF-5 | `Installer.look`, which refuses an older and a newer release; the walk in `resolve` finds only newer ones |
| R-REF-6 | 14.5 |
| R-REF-7 | Done (structural tests; the published bytes 15.2) |
| R-REF-8 | 15.3 |
| R-REF-9, 10 | Done (`runtime`); each task's own lookups |
| R-REF-11 | 12.3, which adds a gap found here |
| R-REF-12 | `install.unchanged`, `Steps.note` |
| R-REF-13 | 12.3: one function gives every hook that fails under the hold its words, by what is there |
| R-REF-14 | Root, done; the account 14.1, 14.2 |
| R-REF-15 | `questions.confirm` |
| R-OTH-1, 2, 11, 16, 17 | Done; for the hooks' own calls 11.1, 13.2 |
| R-OTH-3 | 14.3, 15.3 |
| R-OTH-4, 13, 18 | 12.2 |
| R-OTH-5, 8, 9 | Done (`cosign`, `download`, `distro`; `tests/test_host_cosign_pins.py`) |
| R-OTH-6, 7 | `releases.record`, `Resolver.check_image`; the label 12.2; the calls 11.1; a release published again 14.2 |
| R-OTH-10, 14 | 14.2b, 14.2a |
| R-OTH-12 | 13.4b, 14.5 |
| R-OTH-15 | 15.3 |
| R-OTH-19 | 13.3, 14.3, as restated |
| R-OTH-20 | Done (15.2) |
| R-OTH-21 | Done for the release (15.2); 15.3 |

### How the hooks wait

The host tools must wait for three things: a unit to start or stop, a
container to be healthy, and running steps to end. The engine gives an
updater's hook no way to pause: only the installer's `Context` has `pause`
(`install.Installer.hook`; `engine.Update.hook` passes none). A plain sleep in
a hook could not be ended by a signal.

**Each wait is therefore one held call**, a short `bash` loop that asks and
sleeps, as Stewardship's `docker.WAIT` is. No shared change is needed:

- A signal ends it. The supervisor sends TERM to the call's whole group, the
  loop's `sleep` included, then KILL after the grace
  (`supervise`, "Stopping").
- It cannot outlast its hook: `engine.Update.hook_call` cuts each call's limit
  to what is left of the hook's.
- It stays non-blocking for systemd (R-PROC-20): `systemctl --no-block` is a
  call of its own, and the loop only asks.

The installer uses the same calls, so there is one way to wait. A loop that
gets no answer fails; only the answer "not yet" goes round again. `/health` is
the exception: `busy` and the drain ask it again, as [the
table](spec.md#what-the-updater-does-by-health) says.

### The drain and the shared time limits

The [jobs spec](../jobs/spec.md#during-an-update) lets runs in flight finish for a
drain limit. That is a setting, from 600 to 7,200 s and 3,600 by default, which
`/health` gives as `drain_limit`. The jobs plan's [tasks 6.2 and
7.2](../jobs/tasks.md#tasks) fill it and the other fields. **What 13.2 does by
each answer is [one table](spec.md#what-the-updater-does-by-health)**, and a test
goes through its rows. In the engine:

- **The wait is `quiesce`'s**, not `busy`'s. `busy` changes nothing, so it
  has 300 s in all, less than the drain; `quiesce` declares its own limit.
- **`quiesce` takes at most the drain limit and 615 s more**, each call counted with
  its 10 s grace as in [the limits below](#the-time-limits-of-the-hooks-that-wait):

  | Part | Seconds |
  |---|---|
  | The wait for `steps_running` to be 0, beyond the drain limit: 60 for the scheduler to see the barrier, 35 to stop a step that overran the limit, 10 to end the wait itself. The flag's reason, which is read first, counts in it | 105 |
  | A last turn of the wait, which begins just before that | 130 |
  | One-offs looked for again | 70 |
  | `units.hold_and_stop`: systemd's jobs, containers that outlived their service, the stop (70 each), and the wait until the pair is down (90 and 10) | 310 |

  That makes 4,215 s with the default, and 7,815 with the longest setting. A
  `--resume` may also make [the snapshot](../host-tooling/spec.md#the-snapshot) here,
  4,580 more, and start the old Sync again if that fails, 1,705. A hook's limit is a
  constant, which can follow neither a setting nor the record. So **it is 14,300 s**,
  for the longest of all, with a margin of 200;
  what ends the wait for a shorter setting is the wait's own limit. Podman's 30 s in
  the pair's stop, `PodmanArgs=--stop-timeout=30` in the quadlet, come with the pull request of the
  job runner that also gives gunicorn its `graceful_timeout = 20`. Tests compute the
  limit from the jobs' constants.
- **The wait leaves enough for the stop.** It ends at the limit and 105 s, so at
  the longest setting 6,995 of the 14,300 s remain for the rest, which takes at most
  6,795 with the snapshot and a start.
- **The asking every 5 s is one held call**, as [above](#how-the-hooks-wait): an
  update's hook is given no `pause`.
- **Nothing shared cuts it short.** The updater's unit has no start limit
  (`TimeoutStartSec=infinity`), and the update window is asked for the last
  time before the barrier. The portal stays up, in maintenance mode, while
  it waits.
- **`busy` never counts a running step**, before the barrier or behind it:
  `quiesce` waits for it. So an update goes on as soon as the last job ends,
  where asking again at the next firing could miss every gap between jobs.
  `busy` is "busy" for `steps_stuck` alone, and fails for `steps_unsure` and for
  no answer. That is the shared rule's exception for Sync, "Work that ends behind
  the barrier" ([HT-R-022](../../host-tooling/spec.md#maintenance-barrier)).
- **A failure differs from a deferral.** A deferral leaves the night's turn
  unused, and after three nights the portal alerts. A `quiesce` that fails (a
  container that does not stop) ends the run abandoned and uses the turn.

### The time limits of the hooks that wait

A hook that changes the host declares its limit, and the engine ends it there.
Each limit is added up from its parts, by a test that reads them: the
quadlets' own values, the code's (`oneoff.CALL_LIMIT` and `GRACE`,
`command.LIMIT`, `backup.LIMIT`), and the number of calls in each hook. Then a
longer start period, or one more call, cannot pass a limit unseen. With
today's values, in seconds:

| Part | Made of | Limit |
|---|---|---|
| A short call | 60, and 10 to stop it | 70 |
| The pair stopped | 45 each (`TimeoutStopSec`), one after the other. Podman kills a container before that: Caddy's after 10, its default; Sync's after 30 (`--stop-timeout`, with the job runner; 10 until then), which leaves its unit 15 | 90 |
| The pair started and healthy | Sync's start job, 300 (`TimeoutStartSec`), then Caddy's, 300, since its unit starts after Sync's. Then the slower health verdict: Sync's start period, 120, and three checks, each a 60 interval and its 10 | 930 |
| Host files | about 10 short calls: the image's files copied out, the dry run, the reload. And 170 to stop the units that go | 870 |
| A one-off for the database or `collectstatic` | 1,800, and 10 to stop it | 1,810 |

| Hook | Made of | Sum | Declared |
|---|---|---|---|
| `fetch` | the release's two images (each looked for, pulled in at most 3,600, and inspected), and six short calls that take out the host files and the updater, and try the units | 7,920 | 8,000 |
| `prune` | an old extraction container removed, the list of images, and for each of the eight old releases that it tries its label read and two images removed, in at most 120 each | 2,780 | 2,900 |
| `setup` | its looks (the data volume, `sync.yaml` as it is and as it will be, read by two one-offs, the network and its subnet), the server itself (the account, the swapfile and `multipathd`), [the wait for a running job](#a-repair-of-a-running-sync), Sync held and stopped, the first key in a one-off, host files with a unit that goes, and the portal's name (two one-offs); each one-off with its removal. Of the sum 8,395 are the longest wait: the longest limit, 7,200, and 105 beyond it; a last turn, 130; and a Sync that is silent for a minute three times: 205 before its first answer, 275 while the flag is raised, and 480 after the last turn, with one more try to raise it | 10,967 | 11,100 |
| `preflight` | the look for one-offs, the network's subnet, and for each of the two releases whether its image is there and a one-off that reads `sync.yaml` | 420 | 300, the shared one: it changes nothing. If Podman is so slow that this cuts it, the update is only refused |
| `barrier_on` | the one-off that read the schema removed, if it is there, `/health` asked, whether Sync is stopped, `/health` asked again for up to a minute, the flag's reason read, and the flag raised | 485 | 600 |
| `quiesce` | [the wait](#the-drain-and-the-shared-time-limits): the longest limit, 7,200, 105 beyond it, and a last turn, 130; then the look for one-offs, and Sync held and stopped; and in some runs with `--resume` the snapshot, as in `backup`, and if that fails the start, as in `barrier_off` | 14,100 | 14,300 |
| `backup` | the one-off that copies the database, and its removal; then root's copy, in at most 1,800, and its second reading, in at most 900 | 4,580 | 4,700 |
| `barrier_off` | the start: a reload, the restart counts reset, the units started, the wait, a look at any unit that is not Sync's; then the flag: `/health` asked, whether Sync is stopped, `/health` asked again for up to a minute, its reason read, and lowered; and if that fails, whether Sync is stopped | 1,705 | 1,800 |
| `start` | the network (the wait until Sync is down, a reload, its restart, the wait until it is up), its subnet trusted (the subnet read, and two one-offs with their removals), then the start as in `barrier_off` | 1,880 | 2,100 |
| `first_start` | `migrate` and `collectstatic`, each with its removal, then as `start`, with one reload; the flag looked at and lowered (`/health` asked twice, 10 apart, the reason read) | 5,860 | 6,000 |
| `change` | the portal's name read by a one-off, host files with a unit that goes, the flag raised by a one-off, `migrate` and `collectstatic`, and one removal | 4,420 | 4,600 |
| `resume` | the flag's reason read, the flag lowered, and `/health` asked for up to a minute, all of it twice | 550 | 700 |
| `undo` | the look for one-offs, the old image's label, the portal's name read by a one-off, the pair stopped, host files with a unit that goes, the network and its subnet as in `start` | 1,630 | 1,750 |
| `rollback` | as `undo`; a one-off removed; the snapshot read, in at most 900, and copied, in at most 1,800; `restore`, `migrate` and `collectstatic`, each with its removal; then the start as in `barrier_off` | 11,190 | 11,700 |

Each call counts at its limit and its 10 s grace. All sums are tests', which make the
calls and add them up (`test_install_setup.py`, `test_install_start.py`,
`test_units.py`, `test_update_before.py`, `test_barrier.py`, `test_snapshot.py`,
`test_change.py` and `test_back.py`).

**Around the hooks** nothing is shorter. The updater's service has no limit on a
run (`TimeoutStartSec=infinity`), and neither the engine nor the installer has
one of its own; the engine cuts each call to what is left of its hook's. When the
service is stopped, its stop limit (`timer.units`, task 13.1) must exceed the
longest grace, 10 s: a stop ends the wait, and does not wait for it. A second run
never waits for the first one's work: it refuses or puts itself off after a few
seconds, a minute at most.

These are limits for a broken or very slow server, not what an update takes.
A wait ends early on a clear answer: healthy, or a unit that failed or
restarted, or a health state of `unhealthy`. Only `starting` goes round again.

### A repair of a running Sync

Running the installed release's installer again is a repair. Its `setup`
compares before it writes:

- **Nothing differs and Sync is healthy:** nothing is stopped, and running
  steps go on.
- **Something differs that Sync reads, a restart is pending, or Sync is held or
  down** ([every reason](../host-tooling/spec.md#fetching-and-setting-sync-up)): the
  maintenance flag is raised and [a running job waited
  for](../host-tooling/spec.md#how-a-repair-waits-for-a-job), the hold is placed,
  the pair stopped, the files put in place, `migrate` (which
  has nothing to do in the same release) and `collectstatic` run, the hold
  lifted, the pair started and the flag lowered. The summary before the
  confirmation says that Sync may stop, and that it waits for a running job. With a
  stuck step the repair refuses before it stops anything.
- **It fails or is cut short before the hold:** Sync runs as it did. Only a kill or a
  power cut during the wait leaves the flag up, which the next run lowers.
- **After the hold:** Sync stays stopped, also over a reboot, and the message
  says to run the installer again, which finishes. Nothing is rolled back:
  the release and its database are the same. Only the hold protects
  against a start on half-written files, so it goes last.
- **An update's `changing` record is there:** the shared installer refuses
  (`Installer.look`) and names the updater.

### The tasks

They are grouped by the release that needs them, so that a first real test
install comes soon. Numbers that are missing were merged into others.
**Shared paths** marks a task whose files Stewardship's checks or release
also use; it merges outside the nightly release cutoff.

#### For the first release and the test install

- [x] 14.4 **The old installer removed** (deletions, about 10,500 lines, most
  of them tests; needs nothing; `Closes #3559`). First of all, since 11.1
  changes the readers that it uses, no Sync host exists, and no tool that
  stays imports it. Removed: `installer`, `packages`, the replaced parts of
  `preflight` and `release`, the installer's entry in `tools.TOOLS`, and their
  tests. Kept: `state`, which the host command uses; the data in `release` and
  its `compare`; and the parts of `preflight` that become hooks, which no tool
  carries until 14.1, with their tests, which now call them directly. Kept
  too, without the old code: the test that holds the guide's command (10.1)
  and the host-tooling spec's to one text, the tier P test that runs it, and
  the Podman facts. The host-tooling spec's "The installer" is cut to the
  rules of what is kept.
  **Rules that no Sync test holds until a later task brings one:**
  - 12.3: a job of systemd's that comes after the first wait (R-PROC-20), and
    the ways out while Sync is held (R-REF-13);
  - 14.1 (done): the units and the volume given as marks of a lost installation
    (R-REF-2), the installer's look for one-offs (R-LCK-12), and its words
    when Podman gives no answer (R-REF-10, 12);
  - 14.2a (done): the removal of the leftovers found (R-DUR-26);
  - 14.5: a backup's own checks and an unfinished rollback's record (R-REF-4,
    6), and the one restore that holder mode takes (R-LCK-8).

  The shared installer has tests of its own, in `tests/hosttools`. This task
  first moved to them what only the old installer's tests held of shared code:
  the failures of cosign's install and of the working directory, and the trust
  check of a tool's own file on a real filesystem.
- [x] 11.1 **Image commands, paths and one table of calls** (about 1,500; needs
  14.4; shared paths: `deploy/sync/`; `Refs #2225`, `Refs #2226`). In the
  image: `parishkit-sync maintenance on [REASON]` and `off` make and remove the
  flag file as the image's user, so root never writes where that user can
  (R-OTH-11); `python3 -m parishkit.sync.healthcheck` gains `--json` (prints
  `/health`'s answer) and `--idle`, whose exit status is 0 for idle, 3 for "not
  yet" (steps run), and 1 or 2 for no answer, as for any failure. 3 is its own,
  since Podman uses 125 and up, so a loop never takes an error for "not yet".
  `parishkit-sync host-event` reads one bounded JSON event (an update done,
  failed or rolled back) and writes the audit record; the host command offers
  it to no person. Later updaters ask all of these of the release that runs, so
  the first must have them: after a rollback to the first release, it is that one
  that writes the record. On the host: `paths` gains the shared `StateFiles`, a `Layout`
  for each tool with the shared logs, and the host command's own
  `sync-command.log`, since a file of JSON events has one form. `needs` (new):
  Ubuntu 24.04, Podman with its floor, and the endpoints an update reaches.
  `release` gives the shared `Product` and `Source`. `calls` (new) is the one
  table of every held call, read by the hooks and by the holder's check.
  `state`'s reader and `leftovers` follow the shared forms, and the sweep
  covers the shared files too (`StateFiles.written`). R-DUR-26, R-PROC-10,
  R-REF-1, R-OTH-1, 2, 7. Tiers L, S; the image's smoke test.

  Done. The commands are fixed in the spec's [The image's commands for the
  host](spec.md#the-images-commands-for-the-host). What later tasks need to
  know:
  - Status 4 is `parishkit-sync`'s for what a release does not know. An unknown
    command had Django's 1, which an updater could not tell from a failure. 2
    is a wrong call alone: a configuration that cannot be read had it too, and
    now gives 1.
  - `--idle` gives 1, not 3, for a stuck step. 13.2 puts the update off for it
    by `--json`'s `steps_stuck`.
  - `/health` has both counts from this release on, at first as the constant 0.
    Jobs task 6.2 filled them (`scheduler.steps`), and 7.2 is about a drain.
  - A held call has no input, so none may ask: `collectstatic` has
    `--noinput`, without which every update after the first install would have
    failed. Of the other calls none asks, and none needs a terminal, an empty
    directory or, but for `pull`, a network.
  - The hooks of a run share one `calls.OneOffs`, made by the first that needs
    it, so that no two one-offs have one name.
  - `state` needs only the fields of `state.json` that the shared tools write
    themselves. The old form also required `host` and `verified_by`, which
    `setup` would have had to return (the shared installer merges its fields):
    nothing reads them, so a `state.json` without them was refused for
    nothing. `state` writes neither file any more.
  - The event goes to its one-off in `/var/lib/parishkit-sync/event.json`,
    which bash opens as Podman's standard input, since a held call has none.
    `notice` (13.5) writes the file, and removes it once the image answers 0, 2 or
    4.
- [x] 12.2 **Pulls and host files** (about 1,450; needs 11.1; shared paths:
  `deploy/sync/`, and `ci.yml` if the Podman job changes; `Refs #2225`).
  `hostfiles` (new): each image pulled by digest if absent and inspected
  once, its architecture, version and Caddy label checked against the
  verified record; the host files and the updater copied out of a container
  that never starts; the placeholders filled in; the quadlet generator's dry
  run; then installing them, with the pending list, units no longer shipped
  removed, and `sync.yaml`'s trusted proxies. R-DUR-18, 19, R-PROC-11,
  R-OTH-4, 6, 7, 13, 18. Tiers L, S. The Podman test (CI only) proves the
  facts the fakes encode: `podman pull --quiet` ends 0, and 125 for an
  unknown digest; `podman image exists` ends 0 and 1. What is worth knowing
  (the host-tooling spec's [Host files](../host-tooling/spec.md#host-files) has the
  order of the writes, the record and the rules for what was changed by hand):
  - **The calls, in order:** `pull`, `take`, `differences`, `install` and, once
    the network is up, `trusted_proxies`. `take` gives the files as they will be
    installed, so a repair asks `differences` before it stops anything: call
    `install` whenever it is true, which may be for the record alone or for a
    `daemon-reload` that is still pending, and hold and stop Sync for it only if
    its `needs` has anything. 13.4 gives `install` the old release's.
  - **Before anything stops**, 13.2 and 14.2 ask what `trusted_proxies` will
    decide: `edited`, given the text from `read_yaml`, the `subnets` from
    `read_record` and the subnet from `subnet`. It only looks, and raises what
    `trusted_proxies` would refuse.
  - **13.1:** `pull` with Sync's own image alone does not look at the Caddy label,
    and `take` with the record's `updater` and no host name takes that alone.
    Ship the updater beside `host/` in the image, not in it: `take` refuses a
    file there that it does not know. 13.1 and 14.2 give `pull` the
    architecture, `release.pin`'s first word.
  - **12.3:** it starts the network before `trusted_proxies`, and gives
    `install` its `stop`, called with the services of the units that go. Once
    they are stopped, a run that fails goes back to a release that has them, so
    what starts Sync again starts every container unit that is installed, not
    the pair by name.
  - **13.3:** the portal's name, for `take`, is the first of `allowed_hosts`,
    which `read_bootstrap` gives; for the installer it is the run's answer.
    `setup` writes the first `sync.yaml` with `trusted_proxies: []`;
    `trusted_proxies` then fills it in and records it. `install` must have run
    before it in the same run: it refuses without a good record.
  - **A new unit's name** goes into `paths.UNITS` and never leaves it, for the
    sweep (R-DUR-26).
- [x] 12.3 **The hold, starting and stopping, and the waits** (about 1,200;
  needs 11.1; `Refs #2225`). `units` (new): the hold placed and lifted behind
  its barriers; the calls of [How the hooks wait](#how-the-hooks-wait); started
  means the hold is gone and every container unit active and healthy. **What a
  held host is told** is one function's, `state.unfinished`, which the hooks and
  the host command use. R-DUR-4, 6, 16, 17, R-PROC-20, R-REF-3, 11, 13. Tiers
  L, P, and the Podman test (CI only), for what the real systemd and Podman
  answer. What is worth knowing (the host-tooling spec's [Holding, stopping and
  starting Sync](../host-tooling/spec.md#holding-stopping-and-starting-sync) has
  the order, what each cut leaves, and the words by what is there):
  - **Two faults found here.** No shipped unit had the hold's condition, so the
    hold held nothing. And the words for a damaged `changing` record said to
    move it aside, after which a repair could start the old release on a
    migrated database (R-REF-3).
  - **A gap closed here:** the host command did not look at the `changing`
    record, so after an update was killed between the new release's start and
    `state.json`, it would have run the old image on the new database.
  - **Who calls what.** `hold_and_stop` belongs to what begins a change (13.2's
    `quiesce`, 14.2's stop for a repair). What starts Sync (13.3's `start`, 13.4's
    `rollback`, 14.2's `first_start`) calls `network`, then
    `hostfiles.trusted_proxies`, then `start`. 13.4's `rollback` first calls
    `hold_and_stop` with `going_back`, which waits for no job: the start that
    failed may have left one that runs for longer than that wait. `barrier_off`,
    which changed no file, calls `start` alone. Each takes the hook's `Context`.
    Give `hostfiles.install` `units.stop`, with the context.
  - **A hook's failure** under the hold is made by `units.failure`, which adds
    the words; a hook of a later task that fails there uses it too.
  - **`units.LIMITS`** has the limits that the hooks declare. A test makes each
    hook's calls and adds them up, each at its longest, and holds [the
    table](#the-time-limits-of-the-hooks-that-wait) to the sums. 13.4 adds `undo`
    and `rollback` to both.
  - **Left to the shared tools:** the refusal of a run that finds a killed run's
    call still holding a lock does not say how long that can last. Only the host
    command's does, since the words are in `parishkit.hosttools`. That waits for
    a shared change of its own, after 2027-01-12.
- [x] 13.1a **The updater's hooks and releases** (about 700; needs 12.2; `Refs
  #2226`). `before` and `published` (new). For a release whose updater differs,
  which is every one, the engine prunes, pulls the image, and hands the run to that
  release's updater before it asks `preflight`, `schema_read` or the barrier
  (`engine.Update.attempt`). So **this updater's `preflight` always refuses, in
  words, and it can change nothing of Sync's**. The host-tooling spec's [The
  updater](../host-tooling/spec.md#the-updater) has what each hook does. R-DUR-26.
  Tier L, and a Podman test for what it says of its images. Decided:
  - **Nobody is told** of a refused or failed run. This updater cannot
    stop Sync, so that is accepted for the first release; 10.1 says it.
  - **`--record-running` refuses** until a later task has the check that Sync serves.
    The first to need it are 13.4 and 14.5.
  - **What every later release keeps** for this updater is [one
    list](spec.md#what-every-later-release-keeps), which 15.2 tests.
  - **Left to the shared tools,** after 2027-01-12: a server that is some 80 releases
    behind cannot hand over by itself, as the resolution reads every record between
    within its limit. Accepted for now; `--install-self` is the way out (10.1).
- [x] 13.1b **An updater that hands over** (about 700; needs 13.1a; shared paths:
  `deploy/sync/`; `Refs #2226`). `update` (new): the tool, `--check` and
  `--check-host`. `tools.TOOLS` gains `parishkit-sync-update`, and the Dockerfile
  builds it with its fixed epoch. The image's copy is the only one. Its systemd
  units come from `timer.units`, whose stop limit a test holds above the longest
  grace of any held call. Tests: every path of this updater that does not hand over
  ends refused, with nothing changed beyond the prune and the updater's own units;
  it hands over to a newer updater, also beside a crash-looping Sync; a cut at each
  step of that leaves one that the next run puts right. And four cases more:
  - the newer updater refuses by itself after the hand-over;
  - the disk is full while the updater is swapped;
  - two runs of the timer at once, and a run beside the installer;
  - the server's clock is wrong.

  Once a host has this code, only a person can replace it if it fails (the newer
  updater's `--install-self`), so 15.3 proves it again for real. Tiers L, S, P, and
  the built-image tests. What later tasks need to know:
  - **The image has it beside `host/`**, as
    `/usr/local/share/parishkit-sync/parishkit-sync-update`: the record of 15.2 names
    that path. The installer (14.3b) installs it, with `needs.UNITS`.
  - **Its units give a stopped run 900 s** (`needs.STOP_LIMIT`; a test holds it above
    the longest grace alone). Going back needs no more (13.4a).
  - **The policy's file** may be the portal's account's too, as Sync's Settings will
    write it.
  - **`--check` is a small one of Sync's own**, since Stewardship's is not shared. One
    for both could come after 2027-01-12.
- [x] 14.1 **Checks and questions** (about 1,300; needs 11.1; `Refs #2225`).
  `install_host` (new): `running_release` and `host_checks` (Sync's marks of a
  lost installation, one-offs, systemd's jobs, its own directories, the
  account and subordinate IDs, ports, disk and memory, `/dev/null`), over
  `preflight`'s checks. `install_questions` (new): the DNS name with its lookup,
  which a repair may change; and the summary that
  lists what will change on the host, and that a repair may stop Sync. R-REF-2,
  10, 14, R-LCK-12, R-PROC-20. Tiers L, P, and a Podman test. The host-tooling
  spec's [The installer](../host-tooling/spec.md#the-installer) has the rules and
  which kind of run makes which check. What is worth knowing:
  - **The ports are judged socket by socket**, by the process that holds each.
    The old check took any listener for Caddy's while Caddy's unit was active, so
    it missed another program on the other port.
  - **The snapshot's and a rollback's disk sums are no longer code**, since an
    installation makes neither. The spec keeps them, for 13.2 and 14.5.
    `preflight.database_size` stays, for 13.2c.
  - **The memory figures are proposed**, until 15.6 measures them.
  - **A one-off that migrates or restores is never to be removed unasked.** The
    host command said to remove any at once; both tools now say the same, from
    `oneoff.left`. A command added later that changes the whole database in one go
    belongs in `oneoff.WHOLE`.
- [x] 14.2a **The server itself** (about 1,100; needs 12.2, 12.3, 14.1;
  `Refs #2225`). `install_server` (new): what `setup` changes beside Sync's own
  files, each part safe to repeat. The sweep; **Podman asked for the data volume
  again** on a new server (B-5); the account and its group; the directories; the
  swapfile and its line in `/etc/fstab`; `multipathd`. The host-tooling spec's
  [The server itself](../host-tooling/spec.md#the-server-itself) has the rules,
  what a boot does with each state that a cut leaves, and the filesystems that can
  hold the swapfile. R-DUR-26, R-REF-14, R-OTH-14. Tiers L, P. Decided:
  - Swap that the filesystem refuses is a warning, and adds no line.
  - A repair makes the swapfile again if no swap is in use, and its summary says
    so. It does not touch `multipathd`, which also stays on where a disk uses it.
  - 14.2c puts these parts into `setup`.
- [x] 14.2b **The keyring and the settings** (about 900; needs 14.2a;
  `Refs #2225`). `install_config` (new): the keyring with its first key, and the
  portal's name in `sync.yaml`. The host-tooling spec's [The keyring and the
  settings](../host-tooling/spec.md#the-keyring-and-the-settings) has the rules.
  R-DUR-23, R-OTH-10. Tier L. What 14.2c needs to know:
  - **Ask first:** `key_needed` and `name_differs` only look. Call them before
    anything stops. `name_differs` also says whether Sync must be stopped for the
    name. Neither has the image read `sync.yaml`.
  - **`missing`** gives the warning for a repair without `sync.yaml`. It belongs
    into the summary, before the confirmation.
  - **The order behind the hold:** `keyring`, `hostfiles.install`, `portal_name`.
    The last refuses without a good record of the host files. `first_start` then
    has `hostfiles.trusted_proxies` fill in the subnet.
  - **The data volume must not exist before the keyring does:** on a first install
    a volume without a key is refused as a loss.
  - **`holds`** of the installer's module joins `calls`, `install_server` and
    `install_config`.
  - A new name that Google does not have yet is the summary's to say. `setup` does
    no more about it.
- [x] 14.2c **Fetching, and `setup` whole** (about 1,100; needs 14.2b;
  `Refs #2225`). `install_setup` (new): the installer's `fetch` and `setup`. The
  host-tooling spec's [Fetching, and setting Sync
  up](../host-tooling/spec.md#fetching-and-setting-sync-up) has the order, the
  reasons for which a repair stops Sync, and what a cut leaves. R-OTH-6, 18. Tier L,
  and the wait's loop in tier P and the Podman tests. Decided:
  - **`hold_and_stop` looks for a container that outlived its service**, before the
    hold, so that it refuses with nothing changed. 14.1's checks let such a
    container pass, since it is Sync's own. **Going back to the old release is the
    other way round:** the hold first, since Sync must not start there. The wait for
    `down` after the stop is then the look and the failure. So a rollback needs no
    call more, and its limit stays.
  - `setup` has no fields for `state.json`, so neither `host` nor `verified_by`: the
    name is in `sync.yaml`, the shared tools verify a release in one way only, and
    nothing reads either field (11.1).

  What the next tasks need to know:
  - **14.3b:** `INSTALL` takes `install_setup.fetch`, `setup`, `holds`, `PROGRAMS` and
    `LIMITS`.
  - **13.2, 13.3:** `hold_and_stop` has one short call more, 70 s, in the sum of every
    hook that calls it without `going_back`. [`quiesce`'s](#the-drain-and-the-shared-time-limits)
    has it.
- [x] 14.3a **First start, health and the end** (about 700; needs 14.2; `Refs #2225`).
  `install_start` (new): `first_start`, `health`, `page` with its advice, and
  `handoff`. The host-tooling spec's [The first start, and the
  end](../host-tooling/spec.md#the-first-start-and-the-end) has what each does.
  R-DUR-6, 17, 25, R-OTH-3. Tier L. Decided:
  - **The installer shows no setup code.** It names `sudo parishkit-sync setup`,
    which does, and the setup page names the same command.
  - **The page that is tried is `/health`.** `/setup/` answers 200 all the time too,
    but not that the database works.
  - **Maintenance mode that is still on is only said**, unless a repair turned it on:
    13.2a turns that off.
  - The end of a repair says what to do "if Sync was never set up", since `/health`
    does not say whether setup is finished.
- [x] 14.3b **The installer itself** (about 900; needs 13.1, 14.3a; `Refs #2225`).
  `installer` (new): `INSTALL`, the check of every call, and the entry point of the
  zipapp `parishkit-sync-install` in `tools.TOOLS`. A whole first install, and each
  case of [a repair](#a-repair-of-a-running-sync), swept with failures, interrupts,
  kills and power cuts: after each, Sync runs as before or is held, and the next run
  finishes. The host-tooling spec's [The
  installer](../host-tooling/spec.md#the-installer) has the check's rules and the
  packages. R-OTH-19. Tiers L, S, P. Decided:
  - **`iptables` is one of the packages.** Ubuntu's `netavark` needs it for the
    published ports, and no dependency brings it to a minimal server.
  - **The timer's units moved to `needs`**, so that the installer carries nothing of
    the updater's engine.
  - **A repair waits for a running job** since 13.2a. Before that it cut the step off,
    so 13.2a comes before the first module is installed in production.
  - **A repair's summary names what it changes on the server:** the packages it
    installs, the firewall it opens, and the update timer if it turns that on.
  - **A server with a Stewardship site is refused**, also while that is stopped. One
    with only the older command-line tools in `/opt/parishkit` is not.
  - **Left to the shared tools,** after 2027-01-12, all in `parishkit.hosttools`:
    - the words after a download that failed;
    - the words after Ctrl-C, "The site may not work until a repair finishes", which are
      wrong while a repair only waits for a job;
    - a directory or file of a run that was killed before it flushed the parent. The
      next run finds it there and does not flush it, so a later power cut can lose it
      (the answers' directory in `questions`, `cosign`, `selfupdate.install_units`).

  What later tasks need to know:
  - **15.2** builds the installer as a release asset: the image does not have it.
  - **15.6** tries on a real server what the fakes only say: the packages by apt, the
    ports, the real times, and a whole first install.
- [x] 15.1 **The release record for two products** (about 700; needs 13.1;
  shared paths: Stewardship's nightly release, though not
  `parishkit.hosttools`; `Refs #2225`). `tools/ci/release_record.py` takes
  the product's values as data (`PRODUCTS`). Without a product it is
  Stewardship's, as `release.yml` and `release.sh` call it, and writes its
  published records again byte for byte; a test holds it to them. Sync's own
  tools read its record (`tests/sync/host/test_release_record.py`). Decided:
  - **The product is named, never guessed from the tag:** `--product sync`,
    before the command.
  - **The first release says that none came before it:** `--previous none`. Only
    Sync may, and only while its floor is `0.0.0`: later, `none` would turn off
    the check that the floor isn't newer than the release before.

  What later tasks need to know:
  - **15.2** writes the image's answer for `--services` from its label
    `io.parishkit.sync.caddy-image`, as `{"caddy": IMAGE}`.
  - **11.2b** sets `fingerprint` in Sync's entry. From then on `--fingerprint` is
    required.
  - **A new major version of Sync** is refused until there is a file of manual
    prerequisites like Stewardship's.
- [x] 15.2 **The release assets** (about 1,200; needs 14.3b, 15.1; shared
  paths: `.github/workflows/`; `Refs #2225`, `Refs #3302`).
  `sync-release.yml` builds and attests the installer, the one-command script
  (`parishkit.sync.host.bootstrap`, which gives the shared `bootstrap.Script`
  Sync's values), `release.json` and `SHA256SUMS`, each with its bundle; the
  dry run builds and checks them all. The job that signs is the job that
  builds them, as in `release.yml`. No asset holds a test module. The environment
  approval stays. The workflow also rebuilds the updater, and refuses a release
  whose image has other bytes. A test holds the record and the image to [what every
  later release keeps](spec.md#what-every-later-release-keeps). R-REF-7, R-OTH-20, 21.
  Decided:
  - **Signing is a job of its own,** after the one push and its approval. Nothing
    of the image runs in it, and a re-run of it pushes nothing.
  - **What the jobs hand on is kept for 35 days,** as long as a run can live,
    since an approval may take 30.
  - **A rehearsal signs the files too,** so that the first release isn't the
    first time.
  - **The release before is asked for, never written down.** The workflow takes
    it from GitHub's published `sync-v` releases (`release_check.py previous`),
    and `none` only if there is none. A draft doesn't count, and no answer is a
    refusal.
  - **No later job believes the first one** about the commit, the version or the
    release before: it runs the whole development lock.
  - **The `release` job asks once more whether a newer release is out,** since it
    may be re-run alone. It has the right to write to the repository, so it gets no
    checkout, and asks GitHub in a few lines of its own.
  - **Nothing asks whether Sync's floor is published,** as `release.yml` does of
    Stewardship's: it is `0.0.0`, which is never a release. Whoever raises it
    adds that question.

  What later tasks need to know:
  - **10.1** adds the one-line command and the guide's link to the release's
    notes, which the last step of `sync-release.yml` writes. Until then they name
    the images and the command that checks one.
  - **11.2b** adds `schema-fingerprint.json` and its bundle to the files: in
    `release_assets.py`, in the sign job's attestations and in the last step's list.
  - **15.3** can make a release's files with `release_assets.py` and any image's
    digest.
- [ ] 10.1 **The install guide** (about 250; needs 15.2; `Refs #2225`)
  `docs/guides/sync-install.md`: prerequisites; the one-command script; and
  the manual way, from a private download directory after checking the
  attestation, with exactly
  `sudo install -m 0600 -o root -g root /dev/stdin /root/parishkit-sync-install-X.Y.Z.pyz.new < parishkit-sync-install-X.Y.Z.pyz && awk 'NF == 2 && ($2 == "parishkit-sync-install-X.Y.Z.pyz" || $2 == "*parishkit-sync-install-X.Y.Z.pyz") {print $1 " *parishkit-sync-install-X.Y.Z.pyz.new"}' SHA256SUMS | sudo sh -c 'cd /root && sha256sum -c --strict' && sudo mv -f /root/parishkit-sync-install-X.Y.Z.pyz.new /root/parishkit-sync-install-X.Y.Z.pyz && sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz`
  (a test holds this text and the host-tooling spec's to each other). Then,
  short: what the installer changes; running it again; that an update replaces
  the units, the Caddyfile and the host command, and names each that was changed
  on the server, so that a unit's service is changed with a systemd drop-in
  (12.2), which cannot change its container; what to back up (the
  data volume, every key in escrow and `state.json`), and when `backup DIR` is
  refused (a directory that others can write to, a restart pending, Sync held,
  or an update unfinished), so that a copy is made before trouble; the key
  commands; what to do when the check fails (`sudo rm -f` the fresh copy); and
  the two ways out when Sync or its updater is broken: a repair (the installed
  release's installer again), and, for an updater that cannot hand over, a
  newer release's updater run by hand with `--install-self`. That is also the way
  for a server that is some 80 releases behind, and `--record-running` is none: the
  first updater refuses it. If an updater crashes at once after a hand-over, the
  one before it is still there as `parishkit-sync-update.previous`. Its
  `--install-self` is refused, since it is older; but once a fixed release is
  published, `sudo /usr/local/sbin/parishkit-sync-update.previous --now` hands over
  to that one. It also says that nobody is told yet when an update is refused or
  fails, and how to look for oneself: the updater's log and its status
  file. 13.5 and 14.5 add updates and going back.
- [ ] 15.3 **A first install and a repair in CI** (about 1,300; needs 15.2;
  shared paths: `.github/workflows/`; `Refs #2225`, `Refs #2226`).
  `sync-install.yml` and `tools/ci/sync_install_e2e.py`, on GitHub's own
  Ubuntu 24.04 runner, which is thrown away; the script refuses without its
  sentinel and cleans up nothing. Until a release exists it installs a
  locally built image from a local registry, with a tool built for the test
  alone that has a stand-in cosign's sha256 as its pin (as Stewardship's
  whole-update test does), and its downloads come from the machine itself,
  under a certificate authority made on the spot. Cases: `--check-host`; a
  run killed in each step from 9 on, then finished; the units, hold and
  timer; `podman healthcheck run` on both units; Caddy's `tag@digest`
  inspected as amd64; no setup code in any log; a repair that changes
  nothing, one that does, and one killed while Sync is held; a refusal beside
  a package that conflicts; a host command killed mid-run, whose one-off the
  next installer finds; and **the hand-over**: a second image with a newer
  updater is offered, the installed one hands over to it, and it runs. Not a
  required check. R-LCK-15, R-REF-8, R-OTH-3, 15, 21. Tier E.
- [ ] 15.5 **The first release** (`Refs #2225`). **Waits for the
  Administrator's go-ahead**, and only the Administrator gives it, for every
  step: the rehearsal, which publishes an image; the pull request that sets
  its version; and merging the release pull request. Before it: all
  of this group, and a dry run.
- [ ] 15.6 **The real test install** (`Refs #2225`, `Refs #2226`). **Waits
  for the Administrator's go-ahead and for a server to throw away.** On a
  fresh Ubuntu 24.04 virtual machine with a public name, a person follows
  10.1 as written, with real `sudo`, and records each of these:
  - the one-command script, then the guide's checked command;
  - the question at the terminal under `sudo`'s own pty, with output sent to
    `tee` and to a file, with Ctrl-S before it, and with more text pasted
    after the answer, none of which may reach the shell;
  - a real certificate, and the setup address opened from another network;
  - a DNS name with only an IPv4 address, and one that does not exist; and,
    if the hosting company has one, a server with IPv6 alone and a name with
    only an IPv4 address, which must be refused;
  - what `getent`, `dpkg-query`, `apt-get`, `ss -Hltnp`,
    `systemd-detect-virt --container`, `/proc/swaps` and `/proc/meminfo` print,
    against the fakes;
  - that the process which Podman says minds Caddy's container (`ConmonPid`) holds
    ports 80 and 443, and that a repair on that server does not call it a stranger;
  - how much memory Sync and the system use, idle, at a start, in an update's
    `migrate` and during a sync, with and without the swapfile; so that the limits
    of 400 and 900 MiB (14.1) are measured, or changed;
  - Podman's storage directories and modes, and free space on a second
    filesystem;
  - cosign's download, its checks on the real release, its refusal
    (status 1) of an identity changed by one character, the SBOM's size, and the
    modes of what it makes under its `HOME`;
  - the real `groupadd`, `useradd` and `swapon`; a boot with the swapfile on, and
    one with the line in `/etc/fstab` while the file is missing and while it is no
    swap; an `/etc/fstab` that `chattr +i` locked, and what `lsattr -d` prints; and
    `multipathd` off, with what `/dev/disk/by-id` and `/etc/multipath/wwids`
    show (14.2a);
  - that no running service was restarted, and no package removed;
  - `backup DIR`, a repair, a reboot after the install, and a power cut
    during one.

  A fault found here means a new release and a fresh server, since nothing
  updates a host yet. Ubuntu 26.04 gets the same run before Sync names it as
  supported. Its `netavark` recommends `nftables`, where 24.04's runs `iptables`. The
  installer installs no recommended package, so see there which of the two
  `installer.BESIDE` must name.

#### Before any host is updated (the second release)

Until all of this has merged, a later release serves fresh installs only: its
updater still refuses, so a host that took it over stays as it was.

- [x] 11.2a **The database's schema is read and compared** (about 1,650, half of it
  tests; needs 13.5a; `Refs #2226`). `schema_read` (new): SQLite's schema in
  `parishkit.schema_fingerprint`'s form, in one read-only transaction. Columns, indexes
  and foreign keys come from the pragmas, and from `sqlite_master`'s text only the
  facts that [HT-R-044](../../host-tooling/spec.md#the-schema-fingerprint) names. The
  command `parishkit-sync schema-fingerprint` prints it. The host's `schema` (new) has
  the updater's hook of that name (moved here from 13.2c), and
  `published.check_schema` the comparison that the engine calls. Tests: two fresh
  databases give the same bytes; a fresh database and one migrated step by step are
  equal; each kind of change alters one digest. Tier L. Decided:
  - **A release without the command is not compared**, which is logged. It isn't read
    with the new release's image, as was planned: there is no fingerprint of it to
    compare with either.
  - **The words of a difference and the comparison around it are Sync's own for now**,
    with the same functions and arguments as Stewardship's `host.schema` and
    `host.published`. They are to be shared after 2027-01-12, when `parishkit.hosttools`
    can change again.
- [ ] 11.2b **The schema's fingerprint in each release** (about 300; needs 11.2a and
  15.2; shared paths: `.github/workflows/`; `Refs #2226`). The release workflow makes
  it with the release's image, compares an upgrade from the release before, and
  publishes it signed (HT-R-045). It is required for Sync from here on. Until then
  every update logs "not compared". In `tools/ci/release_record.py`,
  `check_fingerprint` still has Stewardship's name in it: it has to take the
  product, and its refusal of a fingerprint without migrations or tables needs
  a look for SQLite.
- [x] 13.2a **A repair waits for the running job** (about 1,100; needs 14.3b;
  `Refs #2225`, `Refs #2226`). **It comes before the first module is installed in
  production**, since without it [a repair](#a-repair-of-a-running-sync) that stops
  Sync cuts off a step that runs. `drain` (new): the
  [tables](spec.md#what-the-updater-does-by-health) in one function, which 13.2b uses
  too, the wait and its words; `setup` waits, and `first_start` lowers the flag. The
  host-tooling spec's [How a repair waits for a
  job](../host-tooling/spec.md#how-a-repair-waits-for-a-job) has the rules. Tiers L, P.
  Decided:
  - **A repair goes on if Sync gives no answer for a minute**, and says that it cannot
    tell whether a job runs: a repair is the cure for such a Sync.
  - **After a kill or a power cut during the wait the page says what to do**, and the
    next run lowers the flag. No timer does.
  - **Somebody else's flag stays up**, and the repair says so with its reason.
- [x] 13.2b **The updater's barrier and drain** (about 1,000; needs 13.1, 13.2a;
  `Refs #2226`). `barrier` (new): `preflight`, `busy`, `barrier_on`, `quiesce` and
  `barrier_off`. The host-tooling spec's [How an update waits for a
  job](../host-tooling/spec.md#how-an-update-waits-for-a-job) has what each does. The
  other hooks still refuse, and above them all stays **the one refusal**: the constant
  `before.INSTALLS`, which `preflight` asks first. A test holds it, and only 15.7 lifts
  it. R-LCK-12, R-OTH-11. Tiers L, P. Decided:
  - **An update goes on behind a person's maintenance mode**, as a repair does, and
    leaves it on. Else one that somebody forgot would stop all updates.
  - **Ctrl-C on an update by hand lowers the flag at once.** What else there is to undo
    waits for the timer's next run.
  - **A Sync in a crash loop before the barrier** never gets to it: `busy` has no answer.
    One that begins to crash behind it makes `barrier_off` fail, and the next run tries
    again. So "as before the barrier" is always a Sync that answers.
  - **`busy` stays "never" until 15.7**, so that a stuck job cannot keep a server from a
    newer updater.

  What the next tasks need to know:
  - **13.2c, 13.3:** `preflight` counts its one-offs from 1. Each is gone before the
    next hook begins, so a hook after it may make its own `calls.OneOffs`.
  - **13.3:** `preflight` does not ask an image that is not here. `start` must not count
    on both releases having read `sync.yaml`.
  - **15.7:** from then on a job that cannot be stopped also puts a hand-over off, by
    the engine's early `busy`. Decide there whether that is wanted.
- [x] 13.2c **The snapshot** (about 900; needs 13.2b; `Refs #2226`). `snapshot`
  (new): `backup`, the last one's removal in `prune`, and its room in `preflight`
  and `disk_needs`. The host-tooling spec's [The
  snapshot](../host-tooling/spec.md#the-snapshot) has each step. R-DUR-4, 8 to 11.
  Tier L, with the power cut at each operation, and at each call of a whole run.
  Decided:
  - **No swap marker.** It would protect the old snapshot until the new one is
    complete, but the updater removes the old one before the download. R-DUR-8, 9 and
    11 say so now.
  - **A database over 2 GiB stops updates,** in words that say what to do about it.
  - **`schema_read` moved to 11.2a,** which adds the command that it runs.

  What the next tasks need to know:
  - **13.4b:** `snapshot.problem` checks the fields of `snapshot.for`. Compare the
    release, and the file's size and sha256, before anything is changed.
  - **14.5:** `backup` removes the last snapshot before it makes its own. The run's
    backup must be in `rollback/`, whole and flushed, before that (R-DUR-7).
  - **15.4:** measure how long the copy takes on the smallest server, and hold the
    limits of `snapshot` to it.
- [x] 13.3a **What the change needs** (about 600; needs 13.2c; shared paths:
  `deploy/sync/smoke.sh`; `Refs #2226`). Four things that were missing, none of which
  changes anything for a server yet. Tier L. Decided:
  - **A `--resume` always makes a new snapshot while `migrations` is `none`**, also over
    a whole one, and never otherwise. `quiesce` does it. The host-tooling spec has [the
    reasons](../host-tooling/spec.md#the-snapshot), and R-DUR-11 says so too.
  - **The flag of a Sync that is down** is raised by a one-off, `barrier.flag_up`, with
    the image's new `maintenance on --keep REASON`. Only an updater's own release gets
    that call, so no older image has to know it.
  - **An updater that installs fetches both images**, Sync's and Caddy's, and checks
    each against the verified record.
  - **One check of Sync's health**, `health.problem`, for the installer and the updater.

  What the next task needs to know:
  - **13.3b:** `change` calls `flag_up` after the host files and before `migrate`, in
    every run. It shares the run's one-offs with `migrate` and `collectstatic`. `start`
    lifts the hold, so it must not come before that has returned.
  - **13.3b:** by the time `change` is called the record says `partial`, and in a
    `--resume` the engine ignores a report of `none`. Nothing in `change` can tell how
    the failed change ended.
- [x] 13.3b **The change** (about 1,000; needs 13.3a; `Refs #2226`). `change` (new):
  the updater's `change`, `start`, `page`, `health`, `resume` and `serving`, and
  `published.named` for `--record-running`. [The host-tooling
  spec](../host-tooling/spec.md#the-change) has what each does. Still no updater gets
  there by itself (15.7). R-DUR-5, 6, 16, 17, R-OTH-16, 19. Tier L. Decided:
  - **The update goes back in `resume` only if Sync says that its maintenance mode is
    still on.** If Sync gives no answer for a minute, its jobs may run already, so the
    update is done, and the log has the command.
  - **There is no `recheck`:** a `--resume` does the whole change again.
  - **`serving` refuses while an update's flag is up**, or Sync would be recorded as
    healthy but start no job.
  - **A schema that differs after the change is only reported**
    (`schema_only_reported`).
  - **`migrate` and `collectstatic` are `units.prepare`**, for the installer too.
  - **A copy that fails in a `--resume` no longer leaves a Sync stopped that ran:**
    `quiesce` starts it again, unless the new release's files may be in place. The
    host-tooling spec has [the conditions](../host-tooling/spec.md#the-snapshot).

  What the next task needs to know:
  - **13.4:** until `rollback` exists, a change that fails stays held for a person, and
    one that fails after its start stays up in maintenance mode.
  - **13.4:** `change` writes `none` before its first call and `partial` after the
    snapshot and the files are flushed. So with `none` only host files can differ, and
    a one-off of the run may be there: `bootstrap`'s or the flag's.
  - **13.4:** `rollback` can use `units.prepare` with the old image, `portal_name` for
    `take`, and `change.start`'s two steps before `units.start`, with its own image.
  - **13.4:** `tests/sync/host/test_change.py` has the whole runs, `together` (what must
    hold after any cut) and `finished` (what the next runs make of it). Its cuts are at
    every call, and at each write of the record and the hold. Every other operation is
    still to be swept.
- [x] 13.4a **Going back while the database is untouched** (about 700; needs 13.3b;
  `Refs #2226`). `back` (new): `undo`, and `rollback` while `migrations` is `none`. [The
  host-tooling spec](../host-tooling/spec.md#going-back) has the steps, and what a cut in
  each leaves. From `migrate` on both change nothing, and the change is left for a person.
  R-DUR-25. Tier L. Decided:
  - **The unit's 900 s stay.** A rollback may take longer, but the engine does not finish
    one that systemd stops: it ends the call and holds Sync for a person. A test holds
    that end well within the 900 s.
  - **The old Caddy image comes from the old image's label**, since the record of a change
    names only Sync's.
  - **A Sync that already runs as the old release is not stopped again** by an `undo`.
  - **The words say first that the old Sync runs again**, and its version, then what
    failed.

  What the next task needs to know:
  - **13.4b:** `back._files` is all that goes back besides the database. The snapshot
    goes between its `hold_and_stop` and its `install`, `migrate` and `collectstatic`
    after the `install`. The snapshot is to be read before anything stops.
  - **13.4b:** `tests/sync/host/test_back.py` has the sweep of an update that fails before
    `migrate`: every call in four ways, and every operation of `rollback` with a power cut.
- [x] 13.4b **Going back with the database** (about 900; needs 13.4a; shared paths:
  `deploy/sync/smoke.sh`; `Refs #2226`). `rollback` from `migrate` on. It reads the
  snapshot before anything stops: `snapshot.for` must name the old release and fit the
  file (R-DUR-9). Under the hold it gives the restore a copy of it, flushes that and the
  record (R-DUR-5), and has the old image's `restore` put it in place (R-OTH-12). Once the
  old files are in, it runs the old `migrate` and `collectstatic` (`units.prepare`).
  `disk_needs` asks for the database's size once more, where the database is. Decided:
  - **If somebody lowered the update's flag, nothing goes back:** jobs may have run
    since. The new release stays up, and the log says why and what a person can do.
  - **The flag must surely have been up all the time**
    ([the rule](../host-tooling/spec.md#going-back)). `snapshot.for` has the inode number
    and the change time of the flag that was up before the new release first started. If
    that can't be compared, a person decides, also where Podman keeps its volumes
    elsewhere.
  - **The engine's rule stays:** a cut from `migrate` on, also while going back, is left
    for a person. The record never says `none` again.

  `smoke.sh` has the `restore` command. Tests: an update that fails at each step from
  `migrate` on. For one that fails once the new release runs, going back is cut at every
  call, and at every operation that changes something. After each cut Sync runs on the
  release of its database, or is held and the log says so; and what the log says then
  ends it well. Tier L.

  What later tasks need to know:
  - `tests/sync/host/test_back_database.py` has its tests.
  - **14.5:** `snapshot.checked` and `snapshot.restore` are what a rollback with the
    snapshot needs.
  - **15.4:** the rehearsal has to go back with a real database once, also to a release
    that has no `--go-back`. It has to show, with the real Podman:
    - `restore`, as the image's user 10001, reads root's read-only copy;
    - the flag's inode number and change time stay as they are over a start, a restart
      and a reboot;
    - the old release's `migrate` takes its own database once that is put back.
- [x] 13.5 **How an update ended, in Sync's audit trail** (about 650; needs 13.4b; `Refs
  #2226`). `notice` (new) has `notify` and `renotify`. Once an update has ended well,
  has failed or went back, a one-off of the release that runs by then records it
  (`host-event`, 11.1). [The host-tooling
  spec](../host-tooling/spec.md#telling-people) has the rules. Tier L. Decided:
  - **While Sync is held, nothing outside the log and the journal tells anybody.** Sync's
    pages are down then, and it has no other way yet. That limit is accepted for now. So
    15.7 stays blocked until people can be told outside Sync
    ([Q1](#questions-for-the-administrator)), and until then automatic installing is off
    by default.
  - **No record is written before the change has come to its end,** as Sync's database may
    be half migrated until then. What is not recorded yet waits in `notice.json`. It is
    tried three times, then once a day, and given up after 7 days and ten tries.
  - **A record that can't be written never makes an update fail**: the engine only logs what
    goes wrong here. The updater keeps its locks meanwhile, for 140 s at most for one event
    and 300 s in all.
  - **A stop of the server while an update goes back** leaves Sync held for a person. The
    log of the next run names that case, and then what to do. Its event is kept before
    anything else, also by `--resume` and `--record-running`.
- [x] 13.5b **The Dashboard tells of an update that failed** (about 350; needs 13.5;
  shared paths: `deploy/sync/`; `Refs #2226`). Sync's quadlet mounts the status file's
  directory read-only. What starts Sync makes it first, if it is missing, as the container
  would not start without it. Two alerts go by what the file says
  now, so nobody dismisses them:
  - red, while a person is needed: an update of Sync did not finish;
  - yellow, while the release that failed is newer than the one that runs: it could not be
    installed. The text has the date, and says whether Sync works meanwhile. It stays until
    that release or a newer one is installed. A release that a person went back from though
    it ran has none.

  A file that is missing, damaged or of a newer form gives no alert. Tier L;
  `tests/sync/test_host_files.py`.
- [x] 13.5a **The flag's path in the older hooks** (about 120; needs 13.5; `Refs #2226`).
  `barrier_off`, `resume`, `serving` and the installer read why the flag is up at
  `/parishkit/sync/maintenance`. With another `maintenance_file` in `sync.yaml` they
  couldn't, so an update's own flag stayed up. Now they ask Sync: `maintenance reason`
  reads it where `sync.yaml` says. Tier L. **The first release must have that command.** In
  an update the old release is asked. One without it can never be updated by hand: the
  update would raise its own flag, could not read it, and would leave maintenance mode on.
  `deploy/sync/smoke.sh` runs the command in each image before it is published, and
  `tests/sync/host/test_calls.py` holds that it does.
- 14.5 **Going back by hand**, in four pull requests: `sudo parishkit-sync-update
  --go-back`, a mode of the updater in place of the installer's `--rollback`.
  It follows HT-R-033: the server-wide, intent and deployment locks, in that
  order; refused while a `changing` record is not marked failed;
  `state.json` never written; its last line names `parishkit-sync-update
  --record-running`. It refuses until `INSTALLS` is switched on (15.7).
  - [x] 14.5a **What the release that a server goes back to must have** (about 500;
    needs 13.4b; shared paths: `deploy/sync/`; `Refs #2225`). **The first release
    needs it.** `restore` refuses a newer release's database, and `restore --check`
    only looks; `deploy/sync/smoke.sh` runs both in each image before it is
    published. The host command and the installer refuse until going back has ended
    and is recorded (`state.going_back`; the file's form is the spec's). R-OTH-12, R-REF-6, 11.
    Tier L, and the built image in CI.
  - [ ] 14.5d **A start on a database that does not fit** (about 400; needs 14.5a;
    shared paths: `deploy/sync/`; `Refs #2225`). **The first release needs it.**
    *Decided (2027-01-02, the Administrator):* Sync does not start on a newer
    release's database.
    Before Sync serves, migrates or runs another command that writes, it compares
    the applied migrations with its image's. One that it does not know, or that is
    missing, ends it with words for a person and nothing written. It has a list of
    the migrations that have left Sync, empty at first, and a test that holds the
    list against those that were ever released, each with its file's sha256 (three
    merged ones were once edited in place), Django's and allauth's too: without
    them a later release would refuse its own snapshot in a rollback. The list
    counts for `restore` as well (`dbcopy`), or a good backup would be refused once
    a module has gone. A command of the image only says whether its database fits.
    Both it and the start ask `dbcopy.unknown`, so a module's settings in a newer
    form count as well as the migrations. The updater asks the release that runs
    whether it can use its own snapshot (`restore --check`) before it changes
    anything.
    Tier L, and the built image.
    **`INSTALLS` may not be switched on (15.7) before the updater can take a Sync
    that refuses its database** as one without jobs, by that command (14.5b). Until
    then the first release is no dead end: its updater hands over without asking
    Sync for its jobs. One that installs asks first, and could not be helped later.
  - [ ] 14.5b **After an update that failed** (about 900; needs 14.5a; `Refs #2225`).
    `--go-back` alone undoes it, and goes on after a cut, from `ended` too if Sync is
    held. It needs no internet. It never writes `state.json`, which a test holds byte
    for byte, and leaves the failed `changing` record to `--record-running`. After a
    restore that was cut, nothing opens the database read-only before something has
    opened it to write: only that puts an unfinished copy right. It also has the
    updater take a Sync that refuses its database (14.5d) as one without jobs.
    Where jobs of the newer release may have run, a copy of the present database is
    kept, and maintenance mode stays on at the end; else the jobs go on. Tier L, with
    the power-cut sweep.
  - [ ] 14.5c **To a backup** (about 1,100; needs 14.5b; `Refs #2225`).
    `--to X.Y.Z --backup FILE`, also with the release that runs. It verifies the older
    release, keeps the backup's copy, has that release's image look at it, takes a
    snapshot (`--without-copy` if that cannot be made), then reuses 13.4b's steps.
    Every copy is counted at its real size, and none over `backup.LARGEST` is taken.
    The host refuses a file that has a `-wal` beside it: what is in there is missing.
    A live database that is damaged beyond reading has to have a way on too, as that
    is when a backup is wanted. A backup that is missing or cannot be read is named
    by the path that the person gave, not by the one in the container.
    **Maintenance mode stays on at the end** (*decided 2027-01-02, the
    Administrator*), with `--yes` too: older settings could
    take people out of groups and lists before anybody has looked. The question says so
    beforehand, and the last lines say what to look at and the command that turns it
    off. R-DUR-7, 10, 12, 13, R-LCK-1, R-REF-4, 6, R-OTH-12. Tier L, with the
    power-cut sweep.
- [ ] 15.4 **A whole update in CI** (about 1,200; needs 15.3, 13.5, 14.5;
  shared paths: `.github/workflows/`; `Refs #2226`). On the same machine: an
  update **from the first release**, by the hand-over of its own updater, built from its
  tag with the test's stand-in pin, since a published one accepts only signed
  releases; a release that never turns healthy, rolled back; an update killed
  while files are copied, undone by the next run; one killed during `migrate`,
  held, then `--resume`; `--go-back` from a real `backup
  DIR`; a host command refused during the update. Tier E. Until 15.7 the test's
  own build lifts the refusal, as it swaps cosign's pin; the published tool has
  no such switch (R-REF-7).
- [ ] 15.7 **The refusal lifted** (about 50; needs 13.5b, 14.5, 15.4 and Q1's way, and is
  merged last of this group; shared paths: `deploy/sync/`; `Refs #2226`). The
  one constant of 13.2, and its test turned round. 15.4 then runs the updater
  as published. Nothing else is in it, so that one review decides whether the
  updater may change a site. **It stays blocked until a failure is
  told to somebody outside Sync** ([Q1](#questions-for-the-administrator)): while Sync is
  held, its pages can't tell anybody (13.5). Until then automatic installing is off by
  default. Then, **with the
  Administrator's go-ahead**, the second release, and 15.6's server updated by its
  nightly timer, with a power cut during one.

#### Before the first module

The jobs spec's task 7 (the drain). The stop timeout in the quadlet comes before,
with the job runner.
15.4 then gains a step that outlasts the drain and a stuck one, and the repair
drains too.

#### Later

- [ ] 11.3 **Backup copies without sessions** (about 200; needs nothing;
  `Closes #2590`). `backup DIR`'s copy has its `django_session` rows
  removed before it is published. The updater's snapshot keeps them: it
  never leaves the state directory, and going back should not sign every
  administrator out.
- [ ] 13.7 **The portal's side** (its own design first; needs 13.5b;
  `Closes #2226`). The update settings (the policy file, P-9, P-21), whose
  directory the quadlet mounts so that the portal can write in it; the
  state of updates on the Dashboard and About; and the alerts for updates
  turned off and a lasting trouble. It needs a
  prototype and the UI conventions' review, so it is planned apart. Until
  then the default policy applies, and `update --now` works.

- [ ] 15.9 **A page while Sync is down** (about 100; needs nothing; shared paths:
  `deploy/sync/`; `Refs #2225`). Whenever Sync does not answer, Caddy gives visitors an
  empty page with the status 502. The Caddyfile gives them a plain page instead: Sync is
  down at the moment, and whom to ask. Its words follow the UI conventions.

### Order

14.4 first, then 11.1; then 12.2 and 12.3, with 14.1 beside them; 13.1 and
14.2; 14.3; 15.1, which may start once 13.1 has merged; 15.2; 10.1 and 15.3;
15.5; 15.6. In the second group 13.2a is first, before the first module is installed
in production, and 15.7 is last.

| Needed for | Tasks | Pull requests |
|---|---|---|
| The first release and the test install | 14.4, 11.1, 12.2, 12.3, 13.1, 14.1, 14.2, 14.3, 15.1, 15.2, 10.1, 15.3, 14.5 (a, d), and the version change of 15.5 | 19 |
| The second release, which updates hosts | 11.2 (a, b), 13.2 (a, b, c), 13.3 (a, b), 13.4 (a, b), 13.5 (with a and b), 14.5 (b, c), 15.4, 15.7 | 16 |
| Later | 11.3, 13.7 (counted as one), 15.9 | 3 |

That is 38 pull requests, 14.5 being four of them, 13.2, 13.5 and 14.2 three each,
and 11.2, 13.1, 13.3, 13.4 and 14.3 two each. 15.6 is a person's run, not code.
[#2225](https://github.com/epiphany40223/parishkit/issues/2225) closes by hand
once 15.6 has passed and 14.5 has merged. The jobs spec's own tasks are not
counted.

### Questions for the Administrator

- **Q1: How are people told that an update stopped?** Needed before the second
  release. Today nothing could tell them: Sync's `notify.send` only writes a
  log record until
  [#2468](https://github.com/epiphany40223/parishkit/issues/2468), the
  updater's own record is in the journal and its log, and the portal is down in
  exactly that case.
  - (a) *Recommended:* email or chat through the shared providers
    (`parishkit.notify`), sent by a one-off of Sync's image that opens no
    database, with its settings in a file on the host that #2468 writes. So
    that part of #2468 comes before the second release.
  - (b) An address that the installer asks for, with a sending path of the
    host tools' own. It is independent of #2468, but a second set of
    settings to keep.
  - (c) Journal and log only, with automatic updates off until (a) exists. A
    person then runs every update and sees how it ends.

  Until this is decided, (c) holds. 13.5 and 13.5b tell only on Sync's own pages, which
  are down while Sync is held.

Settled on 2027-01-01, as they follow from earlier decisions: Podman stays in
Sync's hooks, with no shared runtime interface yet; Ubuntu 24.04 first, 26.04
after its own test install; going back by hand is a mode of the updater, before the
second release; the first release's `min_from_version` is `0.0.0`; a running
step puts no update off, but is drained behind the barrier; `sudo parishkit-sync
setup` shows the setup code; a schema that differs after an update is only reported at first, as
Stewardship does, and one that differs before an update refuses it; only the
Administrator gives the word for a Sync release, and the
environment approval stays.

### Follow-ups this plan changes

- **CI shards for the installer's tests**
  ([#2531](https://github.com/epiphany40223/parishkit/issues/2531), its
  second pull request): the bash tests needed about 30 minutes; the logic
  tests are expected to take a small fraction of that. The shard split is
  decided after 14.3, once the new tests are in, from measured times, and may not be needed.
- **General process-safety rules**
  ([#2638](https://github.com/epiphany40223/parishkit/issues/2638)): the
  rules of [host tooling](../host-tooling/spec.md#processes-and-signals)
  may move to a top-level spec for every product.
- **`smoke.sh`** stays bash until a later, separate change.
