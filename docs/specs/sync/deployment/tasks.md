# ParishKit Sync — Release, image and installer tasks

Implementation tasks for the [deployment spec](spec.md), in two parts
under epic [#2205](https://github.com/epiphany40223/parishkit/issues/2205):

- **Release and image** (phases 1–3), for the spec's
  [Release and image](spec.md#release-and-image) and
  [Verification](spec.md#verification), tracked in
  [#2209](https://github.com/epiphany40223/parishkit/issues/2209). It
  landed as three pull requests, one per phase; the last said
  `Closes #2209`.
- **[Installer and host runtime](#installer-and-host-runtime-2225)**
  (phases 4–10), tracked in
  [#2225](https://github.com/epiphany40223/parishkit/issues/2225), which
  consumes what the first part publishes; its own section says how it
  lands. The updater
  ([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) comes
  after it.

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
changed lines including its tests and each reviewed on its own diff. Every
pull request but the last says `Refs #2225`; the last says `Closes #2225`.
Each one names the requirements (`R-…`, listed in
[host tooling](../host-tooling/spec.md#requirements)) whose tests it adds;
a requirement is done when its test passes in the tier the pull request
names. The updater
([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) reads
what these lay down and reuses the package.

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
- **Proved without a release:** logic tests drive the flows against a fake
  host with a power-cut model; process tests run in their CI job or a
  container; an end-to-end run in its own CI job (and on a throwaway
  Ubuntu 24.04 VM) installs a locally built image from a local registry,
  signed with a key generated for the run, using a test-stamped installer
  that is never published. Key verification and the `--rehearsal` mode
  (`main`'s identity, for a human run before the first release) exist only
  in that build.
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
  - [ ] 7.2e2 **Verification** (planned as about 920, a cap of about
    1,242; needs 7.2e): cosign's `HOME` made under the working
    directory, cosign opened as the file this run checked (R-OTH-5)
    and held open while the three checks run through it, unheld,
    before any pull, each failure in words. Every directory under the
    working directory is root's and writable by root alone, and the
    working directory itself is 0700: 7.2c2's accepted `rmdir` residual
    in `Durable.remove_tree_at` rests on that. cosign's `HOME` (0700)
    and the directories cosign makes in it with `MkdirAll` (0755)
    satisfy it, as will 7.2f's extraction's. Tiers L, S. From 7.2e's
    independent review (N-1 to N-3, N-5):
    - [ ] `home` is root's and 0700 before the first check.
    - [ ] The checks run through `Host.run` (so `oneoff.check`),
      unheld, in order, before any pull.
    - [ ] The identity is `identity()` of the installer's own version.
    - [ ] Exactly the descriptor `opened_cosign` checked is passed (one
      place holds it, `Installer.cosign_fd`, set by `opened_cosign`
      alone), with the test that swaps cosign's name after that open.
    - [ ] The descriptor is closed on every cleanup path.
    - [ ] A descriptor below 3 (a tool started with 0, 1 or 2 closed),
      which `Call` refuses, is copied above 2 (`F_DUPFD_CLOEXEC`) or
      refused in words.
    - [ ] `quiet`, `HOME` and `program_fd` are pinned in `acquired()`:
      the fake cosign's scripted ends skip its own checks of them.
    - [ ] The words for a failed exec name cosign's path, not
      `/proc/self/fd/3`, which the system's error names.
    - [ ] Before quiet calls rely on `/dev/null`, preflight checks it
      is a character device: a regular file there would grow by the
      SBOM's size on every run. That is older than 7.2e and needs root,
      or a broken host, to arise.
  - [ ] 7.2e3 **Pulls** (planned as about 1,160, a cap of about 1,350
    with its trims; needs 7.2e2): the fake Podman's `pull` and `image
    inspect`; Sync's image and its Caddy pulled by digest if absent,
    each inspected once and read strictly as JSON, the architecture
    and the version and Caddy labels checked, the Caddy reference
    compared exactly, its tag included. R-OTH-6, R-OTH-7. Tiers L, S,
    and two assertions in the Podman fact (CI only).
  - [ ] 7.2f **Host files and the dry run** (needs 7.2e3). Every
    directory under the working directory stays root's and writable by
    root alone, as in 7.2e2.
- [ ] 7.3 **Host changes** (about 1,400; needs 7.2): swapfile and `fstab`,
  `multipathd`, the account, the keyring and `create-key`, host files,
  the pending list's use, `sync.yaml`, units no longer shipped.
  R-DUR-18, 19 (its use), 23 (the keyring), 26 (the names of the host
  files it writes atomically in `paths`' table; the keyring's temporary
  is a directory, outside the file sweep, so 7.3 says how its leftover is
  removed, by exact name, no link followed), R-OTH-10, 13, 14, 18. Tier L.
  As in 7.2, every file it writes atomically must live in one of
  `paths.OWN_DIRS` (7.1e2b, S-1).
  The confirmation's list of the host's changes
  (`installer.HOST_CHANGES`, 7.1e2b), which the administrator consents
  to, is kept in step with what 7.3 changes.
  7.3 makes the 1 GiB swapfile only when no swap is in use (as the
  bash's `setup_swap` did); 7.1d2b's swap term relies on this. A
  swapfile `swapon` refuses (one with holes, say) is made again. Its
  name and size are `paths.SWAPFILE` and `preflight.SWAPFILE_SIZE`.
  On a first install, 7.4's record and hold come before any of 7.3's
  units or the volume (B-6): they are marks of an installation
  (R-REF-2), and only the record, while held, keeps an interrupted first
  install one its installer may run again.
- [ ] 7.4 **A change, part 1** (about 1,400; needs 7.3): the start hold,
  the record, the snapshot and its swap, the barriers, `migrate`,
  `state.json`, `collectstatic`. R-DUR-4 to 6, 8 to 11, 14 (its use), 15,
  16, R-OTH-16, 19, R-LCK-12 (the second look). Its own space check
  for the snapshot stays, at its point (7.1d2b's is a reading made
  earlier, R-DUR-11): it reads the database's size only after the
  portal is stopped, and counts the snapshot's working copy too (the
  one-off's copy and root's own, twice the database's size). A first install writes its
  record before it places the hold ([State files](../host-tooling/spec.md#state-files)).
  On a first install they come before 7.3's units and the volume (see
  7.3, B-6).
  Before the record is written, the snapshot is swapped in, or the
  advice to "restore the snapshot taken before it began" (`unfinished`,
  `ways_out`) checks the snapshot's `.for` file: a run stopped between
  a record written first and the swap would leave an earlier change's
  snapshot, and the advice would restore older data (7.1b review N-2).
  The snapshot's `.new` copy, its `.for` file and the swap marker, which
  only an upgrade or rollback makes, join `state.NEVER_FIRST` (R-REF-2).
  It writes `state.json`'s `cosign` field (`version`, `path`, `sha256`)
  from `release`'s constants (7.2d2), as the bash did, its `sha256` the
  hash of the descriptor 7.2e2 checked.
  Tier L.
- [ ] 7.5 **A change, part 2** (about 1,300; needs 7.4): the start through
  systemd's jobs (`--no-block` start and stop, and the polling against
  the call's deadline, which also covers a job that arrives after the
  installer's looks; the wait and refusal before any change is 7.1c's,
  and the one look after the confirmation 7.1e2b's, B-15), the HTTPS
  check (a failed HTTPS health check refuses, and no setup code is
  printed), the setup code; first install and upgrade end to end, with the
  power-cut sweep and the reboot invariant over both, a later run
  removing a mid-write temporary included. R-DUR-17, 25, 26, R-PROC-11,
  20 (the start and stop), R-REF-7, R-OTH-17. Tier L.
- [ ] 7.6 **Going back** (about 1,500; needs 7.5): `--rollback`, the
  copy's whole life (staging, kept copies, retiring, restore), the sweep
  over every rollback scenario. R-DUR-7, 12, 13, R-REF-6 (the retry).
  Tier L. The restore runs through 6.2's pieces: `backup.stage_restore`
  puts the copy where the one-off reads it, `backup.restore_call` is the
  one-off, and `backup.clear_restoring` removes the staging afterwards
  and from an earlier interrupted run (R-PROC-11). The staged copy is
  one more copy of the database, so the space check (7.6's own, at its
  point, beside 7.1d2b's earlier reading) counts it, and the restore's
  write into the live database in the volume, at its
  actual size, never a fixed 1 GB: the disk budget's 1 GB is the
  retention cap's, not a bound the database is held to (6.2 backs up a
  database of up to 2 GiB, `backup.LARGEST`), and every copy the
  installer makes is as large as the database. 7.6 also decides whether
  `stage_restore` refuses a file over `backup.LARGEST`, as the backup
  does.

### Phase 8: the end-to-end test (`Refs #2225`)

- [ ] 8.1 **Its machine and first phases** (about 1,400; needs 7.6;
  shared paths: `ci.yml`): the sentinel check, the test-stamped build
  with key verification, a local registry and the run's key, the first
  install, a rerun and the refusals, a whole run to the confirmation
  and through the sweep with a leftover planted (7.1e2b), the quadlet
  generator over the filled-in units and `podman healthcheck run` on
  both, no setup code in any log; its own CI job, gated on
  host-tooling paths and full runs.
  It also proves, on the real machine, what the fakes encode of getent's,
  systemctl's, `dpkg-query`'s and apt's answers (7.2b), that an install
  with `NEEDRESTART_SUSPEND=1` restarts no unit and that a host with a
  package that conflicts (Docker CE's containerd.io, say) refuses with
  nothing removed (7.2b), `/proc/swaps`
  and free space on a second real filesystem, `podman image exists`'s 0 and 1, and that stock
  Ubuntu's Podman storage, its `volumes` and a volume's directory are
  root's alone with `_data` the image's user's (B-16; listed in
  [The installer](../host-tooling/spec.md#the-installer)), and it
  checks the setup URL from outside the host. Ubuntu's sudo runs
  commands in its own pty (`use_pty`), so it answers the prompt under
  real sudo, the paste-after-answer case included, and with standard
  output piped or sent to a file, and Ctrl-S typed before it: the
  question shows after Ctrl-Q within 7.1e2a's bounded wait (its 600 s
  limit), and past it the refusal shows after Ctrl-Q (7.1e1's review,
  S-1; #2927); and `getent ahosts`'s `AI_ADDRCONFIG`, which on an
  IPv6-only host fails a name with only an A record (N-6). And cosign's
  (7.2d2): its release's URL redirects to GitHub's asset host, within
  `--max-redirs 5`; the asset is 147,143,814 bytes, under the 256 MiB
  bound; it hashes to the amd64 pin; and it runs from
  `/usr/local/lib/parishkit-sync`. And the checks and pulls (7.2e to
  7.2e3): the three cosign calls pass on a real release with `HOME`
  under the working directory, standard output dropped, through
  `/proc/self/fd/3`; cosign ends with status 1 for another identity,
  in its standard-error form; the size of the SBOM attestation's
  output is recorded from the first Sync release (none is published
  yet), against R-PROC-22's bound; `podman pull --quiet` ends with 0,
  and with 125 for an unknown digest; and Caddy's `tag@digest` pull is
  inspected as amd64. It records the modes cosign gives what it makes
  under `HOME`: 7.2-Q6 claims them writable by root alone, though
  7.2c2's `rmdir` residual rests only on the working directory's 0700.
  `verify_calls` takes no rehearsal's identity or image: `IDENTITY`
  refuses one not of a `sync-v` tag and `SYNC_IMAGE` the rehearsal's
  repository, and the test-stamped build's key verification must not
  widen either (R-OTH-21). So 8.1 proves verification by running the
  installer against the first published `sync-v` release, its real
  identity and image through the real cosign on the real host, and the
  refusal by running the same argument list by hand with one character
  of the identity's tag changed, which must end with status 1.
  R-REF-8, R-LCK-15, R-OTH-15, R-OTH-3 (the test's own scrubbing), R-OTH-21
  (the split of the builds). Tiers L, E.
- [ ] 8.2 **Remaining phases** (about 1,300; needs 8.1): an upgrade and a
  rollback, an interrupted change, a killed host command, a reboot
  mid-change. Tier E. It includes `backup DIR` through real Podman (6.2
  proves its flow against the fake host and its filesystem work on a
  real disk in tier P, but no real one-off writes a copy before this),
  and a rollback from that backup. Before it is ticked, a human runs
  the install guide's full command line (`installer.checked_run`: the
  copy from `/dev/stdin`, the check, the rename and the run) once, with
  real `sudo`, on Ubuntu 24.04, and records that it did: tier P runs
  the same line as root with `sudo` stripped, so nothing automated
  proves `sudo` passes the shell's open file on to `install`.

### Phase 9: the release assets (`Refs #2225`)

- [ ] 9.1 (about 600; needs 8.2; shared paths: `sync-release.yml`) Build
  the installer zipapp, stamped with the release, and `SHA256SUMS` in the
  release workflow's read-only build job; attest both in its publish job;
  the release created as a draft, every asset uploaded to it (no
  `--clobber` anywhere, `release.json`'s included), then published; the
  dry run builds them, checks the build is reproducible and verifies the
  checksums. Immutable releases are not turned on: that repository-wide
  setting needs a joint decision with Stewardship.
  R-OTH-20, R-OTH-21 (the published asset has no test module).
  Phase 9 must choose which zipapp is canonical (the image's copy, built
  with the fixed `SOURCE_DATE_EPOCH` 315532800, or a release asset), or
  build both with the same epoch, so they cannot differ byte for byte.

### Phase 10: documentation (`Closes #2225`)

- [ ] 10.1 (about 400; needs 9.1) The Sync install guide: prerequisites
  (Ubuntu 24.04, its Python), the download into a private directory, the
  attestation, then the copy into root's own directory, the checksum
  check of that copy, its rename and the run (7.1a's trust check), from
  the download directory, with exactly
  `sudo install -m 0600 -o root -g root /dev/stdin /root/parishkit-sync-install-X.Y.Z.pyz.new < parishkit-sync-install-X.Y.Z.pyz && awk 'NF == 2 && ($2 == "parishkit-sync-install-X.Y.Z.pyz" || $2 == "*parishkit-sync-install-X.Y.Z.pyz") {print $1 " *parishkit-sync-install-X.Y.Z.pyz.new"}' SHA256SUMS | sudo sh -c 'cd /root && sha256sum -c --strict' && sudo mv -f /root/parishkit-sync-install-X.Y.Z.pyz.new /root/parishkit-sync-install-X.Y.Z.pyz && sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz`
  (`installer.checked_run` for the release's file name, which a test
  holds this text to: the administrator's shell opens the download, the
  copy is root's 0600, the check is of that copy alone, so a stale
  `SHA256SUMS` fails, and it comes before the rename, so a copy that
  fails is never at the release's name), what the installer changes,
  running it again, backup (the data volume, every key in escrow and
  `state.json`), recovery (`--rollback`) and the key commands. Its
  rehearsal: a human runs that full command line once, as written, with
  real `sudo`, on Ubuntu 24.04 (8.2 records the same run), and the
  guide says what to do when the check fails (`sudo rm -f` the fresh
  copy, as the refusal says).

That is thirty-seven pull requests after the design: 5.1a to 5.1c, 5.2
to 5.6, 6.1 and 6.2, 7.1a to 7.1e (7.1d and 7.1e in three each), 7.2 in
nine (7.2b, 7.2c, 7.2c2, 7.2d, 7.2d2, 7.2e, 7.2e2, 7.2e3, 7.2f) and its
`ci.yml` pull request
([#2961](https://github.com/epiphany40223/parishkit/pull/2961)), 7.3 to
7.6, 8.1 and 8.2, 9.1 and 10.1.

### Follow-ups this plan changes

- **CI shards for the installer's tests**
  ([#2531](https://github.com/epiphany40223/parishkit/issues/2531), its
  second pull request): the bash tests needed about 30 minutes; the logic
  tests are expected to take a small fraction of that. The shard split is
  decided after 7.6 from measured times, and may not be needed.
- **General process-safety rules**
  ([#2638](https://github.com/epiphany40223/parishkit/issues/2638)): the
  rules of [host tooling](../host-tooling/spec.md#processes-and-signals)
  may move to a top-level spec for every product.
- **`smoke.sh`** stays bash until a later, separate change.
