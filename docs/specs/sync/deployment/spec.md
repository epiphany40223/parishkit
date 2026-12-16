# ParishKit Sync — Deployment and Updates

How Sync images are built, signed and verified, how a VM is installed, and
how it keeps itself updated. Overview: [Sync spec](../spec.md).

## Release and image

- **Trigger:** `sync-vX.Y.Z` tags that are ancestors of `main`,
  where X.Y.Z is `src/parishkit/sync/version.py`'s `VERSION`. Merging Sync's
  Release Please pull request, which needs the Administrator's approval,
  makes the tag
  ([Versioning and releases](../../intro/spec.md#versioning-and-releases)).
  The workflow is `.github/workflows/sync-release.yml`,
  separate from Stewardship's `release.yml`; the procedure is in the
  [Sync release guide](../../../guides/sync-release.md).
- **Before anything is published** the release requires:
  - Sync's full-CI evidence for the commit (`release_evidence.py wait
    --product sync`, so the `sync-image` job passed on that tree);
  - Sync's locks to pin exactly what Sync's CI installed
    (`deploy/sync/release_check.py locks`; a drifted or missing package is
    refused with the command that regenerates the lock);
  - no fixable High or Critical vulnerability in the Sync image or the
    Caddy image it pairs with, unless `deploy/sync/scan-accepted.json`
    records the Administrator's dated, justified acceptance of that finding
    at that installed version, not past its review-by date; an acceptance
    that matches no such finding also refuses, so the accepted set is
    exactly what the scan gates (`release_check.py scan`).
- **Image:** built and published to `ghcr.io/epiphany40223/parishkit-sync`
  from a slim Python base with no build tools, then pulled back from the
  registry by digest and smoke-tested under Podman behind the paired Caddy
  (`deploy/sync/smoke.sh`), before it is signed.
- **Proof without a release:** a dispatch in `dry-run` mode runs every
  check, the build, the vulnerability gate, the SBOM and the smoke test, and
  holds no permission to publish or sign. A dispatch in `rehearsal` mode, on
  `main` only, publishes to `ghcr.io/epiphany40223/parishkit-sync-rehearsal`
  with `main`'s identity and runs the verification below.
- **Approval to publish:** a release waits for a reviewer in the
  `sync-release` environment, a rehearsal in `sync-rehearsal`; publishing
  refuses to start when that environment is missing or has no required
  reviewer, since GitHub would otherwise create it unprotected.
- **GitHub Release:** Release Please drafts one for each tag; the workflow
  completes and publishes it, never marked Latest (that stays
  Stewardship's), with `release.json` naming `version`, `sync_image` and
  `caddy_image`, each by digest.
- **Signature and attestations:** the release workflow adds a keyless
  Sigstore signature, a build-provenance attestation and an SBOM attestation,
  all **pushed to the registry**, so a VM can verify without a GitHub token.
- **Identity pinning:** verification pins the certificate identity to this
  repository's release workflow on the **exact** tag being installed
  (`refs/tags/sync-vX.Y.Z`, never a `sync-v*` wildcard) and the issuer
  `https://token.actions.githubusercontent.com`. A validly signed image from
  a different release therefore fails, so a swapped registry tag cannot
  substitute an older, vulnerable release.
- **No downgrades:** the updater never installs a version older than the
  running one, except when restoring the previous version during a
  rollback.
- **Shared tooling:** Sync's release builds on the product-aware release
  tooling from [#2203](https://github.com/epiphany40223/parishkit/issues/2203)
  rather than forking it. Tracking:
  [#2209](https://github.com/epiphany40223/parishkit/issues/2209).

## Verification

- The installer and the updater verify with **`cosign`**, installed at a
  pinned version and checked against its published sha256.
- After verification, they pull and run the image **by digest**, so what
  runs is exactly what was verified. Tags are never run directly.
- They verify the signature and both attestations against the exact
  identity of the release being installed. For `sync-vX.Y.Z` at
  `IMAGE@sha256:D` (from that release's `release.json`):

  ```sh
  ID=https://github.com/epiphany40223/parishkit/.github/workflows/sync-release.yml@refs/tags/sync-vX.Y.Z
  ISS=https://token.actions.githubusercontent.com
  cosign verify --certificate-identity "$ID" --certificate-oidc-issuer "$ISS" IMAGE@sha256:D
  cosign verify-attestation --type https://slsa.dev/provenance/v1 \
    --certificate-identity "$ID" --certificate-oidc-issuer "$ISS" IMAGE@sha256:D
  cosign verify-attestation --type https://spdx.dev/Document/v2.3 \
    --certificate-identity "$ID" --certificate-oidc-issuer "$ISS" IMAGE@sha256:D
  ```

  Each command must succeed. No identity regular expression is used.
- **Caddy pairing:** the Caddy reference is read from the **verified**
  image's `io.parishkit.sync.caddy-image` label (part of the signed image
  configuration), not from a tag, and Caddy is pulled and run by that
  digest. It must equal `release.json`'s `caddy_image`.
- The release workflow runs these same commands on the image it just
  pushed, and checks that a different release's identity is refused, before
  any GitHub Release names it.

Tested on 2026-10-25: `cosign` accepted a GitHub Actions keyless-signed
image with the correct workflow identity and rejected it with a wrong one.
Podman's own `policy.json` `sigstoreSigned` rule could **not** be used on
Ubuntu 24.04: its Podman 4.9.3 is built without Fulcio support ("fulcio
disabled at compile-time"). Runtime policy enforcement is a possible later
hardening step on distributions whose Podman includes it; it is not part of
the baseline.

## Installer

The installer is a Python zipapp, `parishkit-sync-install-X.Y.Z.pyz`, a
release asset with a checksum and a build-provenance attestation,
uploaded before its release is published and never replaced; the install
guide gives a version-pinned URL, never
`main`, and the checks to make before it is run. How the installer and
the host command are written, delivered and tested, and the safety
requirements (`R-…`) they meet, are in
[host tooling](../host-tooling/spec.md); this section says what an
administrator sees. The installer and updater shared with Stewardship,
and the platforms they support, are in the ParishKit
[host-tooling spec](../../host-tooling/spec.md) (a draft under review,
[#3216](https://github.com/epiphany40223/parishkit/issues/3216)). This
section still holds the shared parts until they move to that spec with
the package; then it keeps only Sync's module. It:

1. Checks, before anything else, that it runs on Linux under a supported
   Python as root (see [host tooling](../host-tooling/spec.md#runtime)),
   then the OS (Ubuntu 24.04) and free disk space, and asks for the
   portal's DNS name (which must already point at the VM; OAuth sign-in
   needs an HTTPS redirect URI on a real name). It changes nothing until
   the administrator confirms, or passes `--yes` (R-REF-15).
2. Installs Podman (the only supported runtime; an existing Docker
   installation is left alone) and a pinned `cosign`.
3. Creates the data volume and generates the credential master key with
   `create-key`, in a one-off container, into a keyring directory outside
   it, which the container mounts read-only. The directory and its key
   files belong to the account the container runs as, since nobody else
   may read them (see
   [credentials](../credential-store/spec.md#master-key)).
4. Adds a 1 GB swapfile and disables `multipathd`.
5. Verifies the image (see [Verification](#verification)), installs the
   systemd units (Podman quadlets for Sync and for Caddy, see
   [HTTPS](#https)) and starts them by digest. The units, the Caddyfile
   and the host command are **host files the Sync image ships** in
   `/usr/local/share/parishkit-sync/host/` (from `deploy/sync/host/` and
   `deploy/sync/Caddyfile`, and the host command built from the host
   package). They are copied out only after verification, so they are
   signed with the release, and the updater installs each release's own
   the same way. The installer fills in the verified Sync digest, the Caddy
   digest from its label and the DNS name, and runs the release's
   `migrate` and `collectstatic` in one-off containers of its own. When
   another Sync image replaces a running one (today an upgrade or a
   rollback; on the shared core only `--rollback`, see below), it first
   stops Sync, so nothing writes the database across the change,
   and keeps one consistent snapshot of the database (SQLite's online
   backup API) in `/var/lib/parishkit-sync/snapshot.sqlite3`, with
   `snapshot.for` beside it naming the release whose database it holds
   (R-DUR-8 to R-DUR-11). If the stop or the snapshot fails, the old
   release runs again and nothing is installed (unless an earlier run
   already installed the new units or left a change unfinished: then Sync
   stays stopped, held, with its restart pending). The installer runs
   alone: a second run, or a host command still running (one may wait at
   a prompt), is waited for a bounded time, then refused without any
   change, saying how to find it; and while it runs, no host command
   starts (R-LCK-1 to R-LCK-4). It also refuses while any one-off
   container of the host command exists, since one killed outright may
   still write (R-LCK-12).
6. Runs a health check through HTTPS, then prints the one-time setup URL and
   token (see [core](../core/spec.md#first-run-setup)).

**One upgrade path.** Under the shared
[HT-R-013](../../host-tooling/spec.md#re-runs) and P-24
([HT-R-033](../../host-tooling/spec.md#host-state-and-locks)), once Sync
is on the shared core its installer refuses a newer release: upgrades
are the [updater's](#updater) (`parishkit-sync-update --now` by hand),
and `--rollback` stays as a recovery tool.

**The start hold.** Sync's unit carries
`ConditionPathExists=!/var/lib/parishkit-sync/hold`. While the file exists
systemd skips the unit, at boot and when Caddy's unit (which wants Sync's)
restarts, so Sync never starts on a database that is between releases.
The installer creates it before it stops Sync for a change of release (on
a first install, before it installs the units) and removes it once the
change has finished, right before it starts Sync (R-DUR-16); the
[updater](#updater) places and lifts the same hold exactly so. A run that
fails meanwhile leaves the hold: Sync stays stopped until a run finishes
the change or rolls it back, every message from then on says so and names
the ways out (that release's installer again, or going back to the
release before it; a first install has only the first), and the host
command refuses to run (R-REF-11, R-REF-13).

**No downgrade.** Before changing anything, the installer refuses a
release older than the installed one: the older code cannot run on a
database the newer release has changed (R-REF-5). The one way back is
`--rollback BACKUP`, given a backup of the database taken while the older
release ran (`parishkit-sync backup DIR`). The installer copies the
backup into `/var/lib/parishkit-sync/rollback/` before Sync is stopped and
restores that copy (so `--rollback` may name the snapshot itself), keeps
the current database as the snapshot, then runs the older release's
`migrate`. The copy outlives a failed or interrupted run, so a retry
restores the same copy even if the backup is gone; a backup path that now
holds something else is refused, naming the two ways on (R-DUR-12,
R-REF-6). A copy that may be the last of its database is never deleted: it
is kept as `kept-TIME-RELEASE-NAME`, and the installer says where and the
release to restore it with (R-DUR-13). Rolling back a failed update
automatically is the [updater's](#updater).

**An unfinished change.** From the moment a change of release (or a
rollback, or a first install) first touches the database until
`state.json` names the new release and the start hold is lifted, the
installer records it in `/var/lib/parishkit-sync/changing` (R-DUR-14).
While that record is there, only a run that finishes the change, or an
allowed `--rollback`, may go on; any other is refused before it changes
anything, naming the ways out (R-REF-4). A record or `state.json` that
cannot be read is refused, never taken for none, as is a missing
`state.json` on a host that holds an installation (R-REF-1 to R-REF-3).
Against a power cut, the installer flushes what these decisions rest on to
the disk, in a fixed order, so a reboot at any moment finds a state a
later run can finish or undo (R-DUR-1 to R-DUR-26). A known limit: Sync
held stopped with `state.json` lost has no way out on the host, as no file
there says for certain which release the database is, so the refusal says
to stop and ask for help
([#2579](https://github.com/epiphany40223/parishkit/issues/2579)).

**What to back up.** The data volume (`backup DIR`, below), every key in
escrow, and `/var/lib/parishkit-sync/state.json`, which says which release
that database is: a volume moved to another host without it is refused.

**The host command** `/usr/local/sbin/parishkit-sync`, a host file of the
image like the units, runs every Sync command beside the portal (`setup`,
`recover`, the key commands, `migrate`) and `backup DIR`, an online
backup of the database (DIR must be on a local Linux filesystem that keeps
owners and hard links, as the one-off writes it as the image's user and
root publishes its own copy of it there by a link; a backup for a USB
drive or a share is taken there first, then copied). DIR is an absolute
path to an existing directory dedicated to backups: `root:root` with no
access for its group or others (0700), holding nothing but this
command's backups, kept copies and working files, not in
`/var/lib/parishkit-sync` or a system tree (`/etc`, `/usr`, `/boot`,
`/proc`, `/sys`, `/dev`, `/run`, `/var/spool`), and every directory
above it from `/` root's and not writable by its group or others, with
no link on the way (`/tmp`, sticky and world-writable, is refused
too); make one with
`sudo install -d -m 0700 /var/backups/parishkit-sync`. While a backup
runs, DIR's filesystem holds both copies, so it needs about twice the
backup's size free. Each backup is a new file, `sync-STAMP.sqlite3` (or `-2` to `-100`
after it), root's and 0600, never written over anything; the command
lists every key ID in the keyring, by name only, as keys are escrowed
separately (the host-tooling spec's
[Backup and restore](../host-tooling/spec.md#backup-and-restore)). Each
command runs in a hardened one-off container of the installed digest
with no log driver, so a setup code it prints reaches the terminal and
never the journal (R-OTH-1 to R-OTH-4).
One host command runs at a time: a second is refused at once, and so is
one started while any one-off container is left from a command killed
outright, saying how to remove it (R-LCK-16). It refuses at once, without
waiting, while the installer or an update runs or is about to (R-LCK-5),
and while an install or update has a restart pending or holds Sync
stopped, until the installer has run again (R-REF-11).

**Its tests.** The installer, the host command and the end-to-end test
refuse to run on anything but Linux, before they do anything else. Most of
their tests call the logic directly against a fake host whose filesystem
models a power cut, with no program started and no signal sent; a fault
sweep interrupts every installer scenario at each host operation with a
failure, an interrupt and a power cut, then retries. The tests of process
handling and locks start real processes and send real signals, and run
**only in their CI job or a container**; the end-to-end test runs only on
a disposable machine. See [host tooling](../host-tooling/spec.md#testing).

## HTTPS

- A **Caddy** container in front of Sync terminates TLS. It obtains and
  renews Let's Encrypt certificates automatically for the parish's DNS name,
  redirects HTTP to HTTPS, and adds security headers (HSTS among them).
- Only Caddy publishes ports: 80 and 443, over TCP. HTTP/3 is off in the
  Caddyfile, so Caddy advertises no `Alt-Svc` and nothing listens on UDP.
  Sync's gunicorn listens on a private Podman network that only Caddy can
  reach.
- Both containers run hardened exactly as the smoke test runs them: no
  capabilities (Caddy keeps only binding ports 80 and 443), no privilege
  gain, a read-only root filesystem and a private `/tmp`.
- **Health checks and restarts:** Sync's container checks that gunicorn
  answers HTTP inside the container (`parishkit.sync.healthcheck`, a
  liveness check: a restart cannot fix what `/health` reports). Caddy's
  sends a plain HTTP request to its port 80 with busybox `nc` and needs
  an HTTP answer, so a hung Caddy fails it. The check runs no curl, no
  wget and no TLS client; the Caddy image contains curl, busybox `wget`
  and `ssl_client`, but nothing Sync configures runs them. After a start
  period and three
  failed checks a minute apart, Podman kills the container. systemd
  restarts it after 10 seconds, waiting longer after each automatic
  restart, up to 2 minutes. systemd counts those restarts until the unit
  is next started by hand, which the installer and the updater do, so the
  ceiling is kept short.
- Certificates and Caddy's state (its ACME account and locks) live on
  their own small volume, `parishkit-sync-caddy-data`. Caddy's autosaved
  configuration is on `parishkit-sync-caddy-config`, which needs no
  backup.
- Each Sync release names the Caddy image **digest** it was tested with; the
  installer and updater run exactly that digest and update it together with
  Sync, so there is one version to track.
- Caddy's memory (estimated 20–30 MB) counts against the footprint and is
  part of the re-measurement on
  [#2212](https://github.com/epiphany40223/parishkit/issues/2212).

Documentation also covers backing up the data volume and the master key,
recovery (including `--rollback`), and running the key commands
(`rotate-key`, `delete-key`) through the
[host command](#installer) (see
[rotation](../credential-store/spec.md#master-key)). Tracking:
[#2225](https://github.com/epiphany40223/parishkit/issues/2225).

## Updater

A host-side updater runs from a systemd timer. The web app never gets the
container socket. It is written like the installer, from the same package
(see [host tooling](../host-tooling/spec.md)), and installed like the host
command, from each release's verified image.

- **Policy:** as the shared updater's
  [Timer and policy](../../host-tooling/spec.md#timer-and-policy) says
  (P-9, P-21), for Sync too: a policy file written from Sync's
  Settings, the two settings for checking and installing, the deferral
  and the window.
- **Jitter:** each install checks at an offset derived from its install ID,
  so installations do not all pull at once.
- **A failed release** is not tried again automatically: the shared
  updater's
  [HT-R-032](../../host-tooling/spec.md#resolution) (a draft under
  review) applies to Sync too.
- **The installer's protocol:** the updater changes an installation under
  the same rules as the [installer](#installer), so neither can undo
  the other's safety. It holds the deployment lock and the intent lock
  exclusively for its whole run (waiting, bounded, for running host
  commands, then refusing, as the installer does), and refuses while any
  one-off container of the host command exists. It writes the
  `changing` record (see [An unfinished change](#installer)) before
  `migrate` or a restore first touches the database, and removes it only
  once `state.json` names the release that change ends on and the start
  hold is lifted. An update that rolls back makes two changes, each with
  its own record: forward to the new release, then back to the previous
  one. It replaces the snapshot and `snapshot.for` together through the same
  swap marker, so `snapshot.for` always names the release whose database
  the snapshot holds.
- **Steps:**
  1. Resolve the newest eligible `sync-v*` release to its **image pair**: the
     Sync digest and the Caddy digest it names (see [HTTPS](#https)). The
     running pair is the rollback target.
  2. Prune first, only under the deployment lock and once the checks of the
     installer's protocol above have passed (no one-off container, no
     `changing` record, no start hold: an unfinished change's snapshot is
     its only way back, and is never pruned): delete the snapshot kept from
     the previous update together with `snapshot.for` (finishing a pending
     swap first, then removing its marker), and every image except the
     running Sync and Caddy images. Then check free disk
     space for the new pair and one snapshot; refuse if too low. Pruning
     before pulling keeps the disk peak equal to the steady state in the
     [disk budget](#disk-budget): two image pairs and one snapshot. The
     installer, by contrast, replaces its snapshot only once a newer one
     is complete; the updater may prune first because, when it does, the
     running release is healthy on its own database, so going back needs
     no snapshot until step 5 takes the new one, and nothing changes the
     database before then. An administrator who meant to keep the
     installer's snapshot as a way back (`--rollback` may name it) loses
     it to the next update, even one that then refuses or fails before
     step 5; the installer's message about the snapshot says so, and to
     copy it elsewhere to keep it.
  3. Verify the Sync image (exact release identity, see above) and pull both
     images by digest. A release that keeps the same Caddy digest skips the
     Caddy pull and swap.
  4. **Maintenance barrier:** tell the running portal to enter maintenance
     mode. It stops starting new runs, refuses config, credential and
     settings changes (the UI says an update is in progress), and lets
     in-flight steps finish up to a drain limit; steps still running at the
     limit are cancelled and marked `interrupted`. Then place the
     installer's [start hold](#installer) and stop the old Sync container
     (and the old Caddy container, if its digest changes), so nothing
     writes the database and nothing starts Sync meanwhile. The hold is
     lifted exactly as the installer lifts it: only once the database
     belongs to the new release (its `migrate` has run) and `state.json`
     names it, right before the new pair starts (step 5).
  5. Take a consistent snapshot of the SQLite database (SQLite's online
     backup API). Then write the record, run the new release's `migrate`
     in a one-off, write `state.json` naming the new release, and only then
     lift the hold, remove the record, and start the new pair, with Sync
     **in maintenance mode**: it runs config upgrades and serves its health
     check, but schedules nothing and accepts no changes.
  6. Health-check the pair **through HTTPS** (Caddy serving a valid
     certificate and proxying to Sync's health endpoint). The health check
     also fails if any module's config upgrade failed (see
     [config upgrades](../modules/spec.md#config-upgrades)). On success, the
     updater lifts maintenance mode and scheduling resumes. On failure, roll
     back: place the start hold again and stop the new pair; write a record
     of the change back (from the new release to the previous one, with
     `rollback_from` the new release and `rollback_backup` the snapshot)
     before anything touches the database; restore the snapshot (kept as it
     is, no new one is taken), note in the record that it is restored, and
     put the previous release's own host files back (units, Caddyfile, host
     command, from its image, removing a unit only the new release ships)
     with a reload; run the previous release's `migrate`; write
     `state.json` naming it; only then lift the hold, remove the record and
     start the previous Sync and Caddy digests; lift maintenance mode, then
     record the rollback in the audit trail. An updater stopped part-way
     leaves the hold and the record, so only the previous release's
     installer (with `--rollback` and the snapshot, until that is restored)
     may go on, and every message says so. One stopped after the forward
     record is gone and before the health check is decided leaves the new
     release running in maintenance mode: the next updater run repeats step
     6 first. Because the barrier
     prevented every run and change between the snapshot and the decision,
     the restore loses only the new version's own startup logs and upgrade
     work; no upstream writes or administrator edits happened in that window.
     The restore is what makes rollback safe: the new version may already
     have upgraded stored config (see
     [config upgrades](../modules/spec.md#config-upgrades)) or changed
     tables.
  7. Keep the previous image pair and the snapshot until the next update, which
     prunes them in step 2.
  8. Report the outcome to the portal's log, audit trail and notifications.
- **About page:** the UI shows the current version, available versions and
  release notes, fetched live from GitHub Releases.

Tracking: [#2226](https://github.com/epiphany40223/parishkit/issues/2226).

## Disk budget

On the smallest supported VM (8.7 GB usable root filesystem), measured on
2026-10-25:

| Item | Size |
|---|---|
| OS and packages | about 2.2 GB |
| Current Sync and Caddy images plus previous (rollback) | about 0.8 GB |
| journald (default: 10% of the filesystem, keeps 15% free) | up to about 0.9 GB |
| Portal SQLite (retention cap; see [logging](../logging/spec.md#retention)) | up to 1 GB |
| Pre-update database snapshot (kept for rollback) | up to 1 GB |
| Swapfile | 1 GB |
| Margin | about 1.8 GB |

These are also the peak during an update, because the updater prunes before
it pulls (see [Updater](#updater) step 2).

The installer may need more than this, as much again as the database for
each of these files (a copy of it, counted at its actual size: about 1 GB
at the retention cap, and never over the 2 GiB a backup is bounded to; see
[Backup and restore](../host-tooling/spec.md#backup-and-restore)): while it
changes the release, the previous snapshot is there until the new one is
complete; a `--rollback` adds a copy of its backup in
`/var/lib/parishkit-sync/rollback/`; and a `kept-` copy there counts until
an administrator removes it (nothing else does, the updater's prune
included). Two of them at the retention cap exceed the margin of the
smallest VM, and the next upgrade or update is then refused for lack of
space.

OS log files under `/var/log` already rotate weekly, keeping 4. Podman's log
driver is journald, so container stdout falls under journald's cap.

## Rejected approaches

- **gunicorn serving HTTPS with a certbot timer:** custom renewal, restart and
  challenge plumbing, a weaker public-facing TLS endpoint, and a Python
  certbot stack on the host, to save one small always-on process.
- **Watchtower-style updater containers:** they do not verify attestations and
  need the container socket, which is root-equivalent.
- **A self-updating web app with the container socket:** same root-equivalence
  problem.
- **GitHub-only attestation storage:** every VM would need a GitHub token to
  verify.
- **Deploying by tag:** tags are mutable.
- **Relying on Podman's signature policy:** not available on Ubuntu 24.04's
  Podman build.
- **Docker as a supported runtime:** it would double the installer, updater
  and rollback paths and their tests, and its daemon costs about 80–120 MB on
  a 512 MB VM, where Podman measured about 2 MB idle. Support can be added
  later as its own issue if a parish needs it.
