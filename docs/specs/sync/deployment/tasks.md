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
  (phases 4–7), tracked in
  [#2225](https://github.com/epiphany40223/parishkit/issues/2225), which
  consumes what the first part publishes; its own section says how it
  lands. The updater
  ([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) comes
  after it.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Design decisions

- **A release workflow of Sync's own.** `.github/workflows/sync-release.yml`
  runs on annotated `sync-vX.Y.Z` tags (and a dispatch that never
  publishes, below). Stewardship's `release.yml` and `release.sh` are not
  changed: the two products' jobs and permissions differ, and a Sync
  failure never touches Stewardship's release. The shared rules are not
  forked: evidence comes from `release_evidence.py --product sync`
  ([#2208](https://github.com/epiphany40223/parishkit/issues/2208)).
- **Sync's version is its own.** `src/parishkit/sync/version.py` holds
  `VERSION`; the distribution's version in `pyproject.toml` stays
  Stewardship's. `parishkit-sync --version` prints Sync's. A release tag
  must be annotated, an ancestor of `main`, and exactly
  `sync-v` + `VERSION`.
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
  tests read the same way.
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
[#2225](https://github.com/epiphany40223/parishkit/issues/2225). The work
lands as four pull requests, one per phase below. Every pull request but
the last says `Refs #2225`; the last says `Closes #2225`. The updater
([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) reads
what these lay down.

### Installer design decisions

- **The host files ship in the signed image.** The quadlets
  (`deploy/sync/host/`) and the Caddyfile are copied into the image at
  `/usr/local/share/parishkit-sync/host/`. The installer and updater copy
  them out only after verifying the image, so the units that run a
  release are signed with it, and `install.sh` is only a bootstrapper.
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
- **Proved without a release:** unit tests drive `install.sh` with
  stubbed host commands. An end-to-end run in CI's `sync-image` job (and
  locally in an Ubuntu 24.04 VM) installs a locally built image from a
  local registry, signed with a key generated for the run. That test mode
  needs both an environment variable and a flag, prints a banner, and
  refuses the real registry. A `--rehearsal` mode verifies the rehearsal
  package against `main`'s identity, for a human run before the first
  release.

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

### Phase 5: the installer (PR 2, `Refs #2225`)

- [ ] 5.1 `deploy/sync/install.sh`: preflight, Podman and the pinned
  `cosign`, verification, the swapfile and `multipathd`, the host files,
  the keyring and `create-key`, `migrate` and `collectstatic`, the units,
  the HTTPS check and the setup code. Every step is safe to run again;
  every run re-reads the network's subnet into `trusted_proxies`.
- [ ] 5.2 The host command `parishkit-sync` (one-off containers for the
  key, recovery and backup commands), shipped as a host file.
- [ ] 5.3 Unit tests with stubbed host commands, including a tampered
  `release.json`, a different tag's identity, the test mode's refusals
  and the setup code never reaching the log.
- [ ] 5.4 `deploy/sync/install-e2e.sh`: a local registry, a run-time key,
  the real installer under systemd, a second run and a refused wrong key.
  It first runs Podman's quadlet generator (`--dryrun`) over the filled-in
  units and fails on any warning, so a key or value Podman 4.9.3 rejects
  fails CI rather than a VM, and runs `podman healthcheck run` on both
  units, so the health checks pass through quadlet, systemd and Podman as
  on a VM.

### Phase 6: CI and the release asset (PR 3, `Refs #2225`)

- [ ] 6.1 Run `install-e2e.sh` in the `sync-image` job (its own time
  limit; the job's goes to 30 minutes).
- [ ] 6.2 Publish `install.sh`, stamped with the release's version, and
  `SHA256SUMS` with each Sync release; the dry run builds and checks
  them.

### Phase 7: documentation (PR 4, `Closes #2225`)

- [ ] 7.1 The Sync install guide: prerequisites, the download and its
  checksum, what the installer changes, running it again, backup (the
  data volume and every key in escrow), recovery and the key commands.
