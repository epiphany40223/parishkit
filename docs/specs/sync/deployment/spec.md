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
  `caddy_image`, each by digest. Before the first release it becomes the
  shared [release record](../../host-tooling/spec.md#the-release-record),
  which also says what the release upgrades from and which updater its image
  carries, and the other
  [release assets](../../host-tooling/spec.md#release-assets) join it.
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

## On the shared tools

*Decided (2026-12-14, #3216):* Sync and Stewardship share one installer and
one updater, and each product gives them only its hooks. No Sync release
exists yet, so nothing on any host has to be moved. What this changes in the
sections below:

- **The order of an install** is the shared
  [install sequence](../../host-tooling/spec.md#the-install-sequence). It
  installs the updater and its timer too. The administrator answers
  questions, or gives them in a file (`--answers FILE`): there is no
  `--host` option. Running the installer of the installed release again
  repairs the host.
- **The setup code.** The installer ends with the setup address and the
  command that shows the code, `sudo parishkit-sync setup`. It no
  longer prints the code itself, because the shared run sends every line to
  its log too, and scrubs a code from all of them.
- **One upgrade path** (HT-R-013, P-24): the installer refuses an older and
  a newer release; the updater upgrades.
- **Going back by hand** keeps its rules
  ([No downgrade](#installer)), but is no option of the shared installer.
  It is a mode of the updater, `sudo parishkit-sync-update --go-back`, which
  comes before the second release, under the shared rules for recovery tools
  ([HT-R-033](../../host-tooling/spec.md#host-state-and-locks)). It never
  writes `state.json`; it ends by naming `parishkit-sync-update
  --record-running`. *Decided (2027-01-02):* no tool of its own. Going back
  puts the older release's host files in place, so a separate one would replace
  or remove itself; the updater stays at its newest release. `--go-back` alone
  undoes an update that failed. With `--to X.Y.Z --backup FILE` it goes back to
  an older release, or to an older database of the same one.
- **When `state.json` changes.** The shared core writes it last, once the new
  release is healthy. Until then the `changing` record names the release the
  database is for. So the start hold is lifted once `migrate` has run, before
  `state.json` names the new release, and the host command refuses while a
  `changing` record exists.
- **A first install** has no `changing` record: a mark in `answers.json`
  says that it is unfinished, and the same installer, or a newer one, goes
  on with it.
- **One record for a change and its way back.** A rollback needs no record
  of its own, since `state.json` names the previous release throughout.
- **Cut short** (a power cut, a killed run): before `migrate` began, the
  updater's next run puts the old release's host files back and starts it
  again. Two exceptions wait for a person even then: a kill in the moment
  between two writes of the record as the change begins, and a signal while
  the host files are copied, which an ordinary reboot sends too. After
  `migrate` began, the start hold, if it is still there, keeps Sync
  stopped; else the new release runs in maintenance mode. The next run
  restores nothing by itself. It marks the change failed, and a person runs
  `parishkit-sync-update --resume` or `--go-back`. While Sync
  is held, nothing outside the update log and the journal tells anybody: Sync
  sends no notifications yet, and its pages are down. How people are to be told
  is [open](tasks.md#questions-for-the-administrator), and until then automatic
  installing stays off by default.
- **A repair** stops Sync only if something differs, a restart is pending,
  or Sync is held or down. Cut short or failed once it has placed the start
  hold, it leaves Sync stopped, and running the installer again finishes it.
- **The first release cannot update Sync.** Its updater only hands over to
  the next release's, and refuses everything else.
- **Logs** are `/var/log/parishkit/sync-install.log`, `sync-update.log` and,
  for the host command, `sync-command.log`.
- **Supported systems:** Ubuntu 24.04 first. 26.04 follows after a test
  install of its own on a real server.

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
[#3216](https://github.com/epiphany40223/parishkit/issues/3216)).
Sync's installer is that one with Sync's hooks.
[On the shared tools](#on-the-shared-tools) says what that changes here; where
the two differ, that section holds. The installer:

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
4. Adds a 1 GB swapfile if the server uses no swap, and disables `multipathd`
   unless a disk needs it (see
   [The server itself](../host-tooling/spec.md#the-server-itself)).
5. Verifies the image (see [Verification](#verification)), installs the
   systemd units (Podman quadlets for Sync and for Caddy, see
   [HTTPS](#https)) and starts them by digest. The units, the Caddyfile
   and the host command are **host files the Sync image ships** in
   `/usr/local/share/parishkit-sync/host/` (from `deploy/sync/host/` and
   `deploy/sync/Caddyfile`, and the host command built from the host
   package). They are copied out only after verification, so they are
   signed with the release, and the updater installs each release's own
   the same way. The image ships the updater too, in the directory above
   (see [The updater](../host-tooling/spec.md#the-updater)).
   The installer fills in the verified Sync digest, the Caddy digest from
   its label and the DNS name, and runs the release's `migrate` and
   `collectstatic` in one-off containers of its own. When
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
6. Runs a health check through HTTPS, then prints the setup address and the
   command that shows the one-time setup code, `sudo parishkit-sync setup` (see
   [core](../core/spec.md#first-run-setup)).

**One upgrade path.** Under the shared
[HT-R-013](../../host-tooling/spec.md#re-runs) and P-24
([HT-R-033](../../host-tooling/spec.md#host-state-and-locks)), once Sync
is on the shared core its installer refuses a newer release: upgrades
are the [updater's](#updater) (`parishkit-sync-update --now` by hand),
and going back by hand stays, as the updater's `--go-back`.

**The start hold.** Every container unit of Sync's, Caddy's included, carries
`ConditionPathExists=!/var/lib/parishkit-sync/hold`. While the file exists
systemd does not start the unit, at boot, by hand or for a unit that wants it,
so a Sync that is down stays down while its database is between releases. The
hold does not end a crash loop: systemd checks no condition when it restarts a
unit that failed. So the tools stop the units too, and change nothing before
they are down. Caddy is held
too: one that a boot started under the hold would keep its old unit and image,
since starting a unit that is active does nothing. So a held host serves no
page at all; maintenance mode's comes from the portal, before it is stopped.
The installer creates it before it stops Sync for a change of release (on
a first install, before it installs the units) and removes it once the
change has finished, right before it starts Sync (R-DUR-16); the
[updater](#updater) places and lifts the same hold exactly so. A run that
fails meanwhile leaves the hold: Sync stays stopped until a run finishes
the change or rolls it back, every message from then on names the command
that does, and the host command refuses to run ([what a held host is
told](../host-tooling/spec.md#holding-stopping-and-starting-sync), R-REF-11,
R-REF-13).

**No downgrade.** Before changing anything, the installer refuses a
release older than the installed one: the older code cannot run on a
database the newer release has changed (R-REF-5). The one way back by hand
is the updater's `--go-back` (14.5), given a backup of the database taken while the
older release ran (`parishkit-sync backup DIR`). The updater copies the
backup into `/var/lib/parishkit-sync/rollback/` before Sync is stopped, has the
older release's own image say that it is no newer release's, and
restores that copy (so the backup may be the snapshot itself), keeps
the current database as the snapshot, then runs the older release's
`migrate`. The copy outlives a failed or interrupted run, so a retry
restores the same copy even if the backup is gone (R-DUR-12,
R-REF-6). A copy that may be the last of its database is never deleted: it
is kept as `kept-TIME-RELEASE-NAME`, and the updater says where and the
release to restore it with (R-DUR-13). Rolling back a failed update
automatically is the [updater's](#updater).

**An unfinished change.** From the moment a change of release (or a
rollback, or a first install) first touches the database until
`state.json` names the new release and the start hold is lifted, the
installer records it in `/var/lib/parishkit-sync/changing` (R-DUR-14;
[on the shared tools](#on-the-shared-tools), a first install has its mark in
`answers.json` instead).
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
after it), root's and 0600, never written over anything. **No backup says who is
signed in:** whoever reads one could otherwise go on as that administrator. So
after such a backup is put back, everybody signs in again. The command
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
and while an install, a repair or an update has not finished, naming the
command that ends it (R-REF-11).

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
- **Sync stays usable when Caddy is busy:** Caddy's service has half the usual CPU
  weight (`CPUWeight=50`; Sync's has systemd's default, 100). It counts only while
  the two want more CPU than there is.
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

A host-side updater, `parishkit-sync-update`, runs from a systemd timer. The
web app never gets the container socket. It is the shared
[updater](../../host-tooling/spec.md#the-updater) with Sync's hooks. Each
release's verified image carries it. The installer puts the first one in
place; from then on it replaces itself.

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
  commands, then refusing, as the installer does), with the server-wide
  lock, and refuses while any one-off container of the host command exists.
  The shared core writes the `changing` record before the maintenance
  barrier, and removes it only once `state.json` names the release that
  runs: the new one, or after a rollback the previous one, which
  `state.json` never stopped naming. The updater writes `snapshot.for` only
  once the new snapshot is whole, and removes it before the old one, so it
  always names the release whose database the snapshot holds.
- **Steps:**
  1. Resolve the newest eligible `sync-v*` release to its **image pair**: the
     Sync digest and the Caddy digest it names (see [HTTPS](#https)). The
     running pair is the rollback target.
  2. Prune first, only under the deployment lock and once the checks of the
     installer's protocol above have passed (no one-off container, no
     `changing` record, no start hold: an unfinished change's snapshot is
     never pruned, as it is the only way back once a migration may have
     begun): delete the snapshot kept from
     the previous update, its `snapshot.for` first, and every image except the
     running Sync and Caddy images. Then check free disk
     space for the new pair and one snapshot; refuse if too low. Pruning
     before pulling keeps the disk peak equal to the steady state in the
     [disk budget](#disk-budget): two image pairs and one snapshot. The
     updater may prune first because, when it does, the
     running release is healthy on its own database, so going back needs
     no snapshot until step 5 takes the new one, and nothing changes the
     database before then. An administrator who meant to keep a
     snapshot as a way back loses it to the next update, even one that then
     refuses or fails before step 5, and has to copy it elsewhere to keep
     it.
  3. Verify the Sync image (exact release identity, see above) and pull both
     images by digest. A release that keeps the same Caddy digest skips the
     Caddy pull and swap.
  4. **Maintenance barrier:** first ask the portal whether a step is stuck,
     which puts the update off, since it would keep the container from ending.
     The next firing of the timer, 15 minutes later, tries again. Then tell the
     running portal to enter maintenance mode, **also while a job runs**. It
     stops starting new runs, refuses config, credential and settings changes
     (the UI says that Sync is being updated or repaired), and lets the runs under way finish
     up to the [drain limit](../jobs/spec.md#during-an-update); steps still
     running at the limit are stopped and marked `interrupted`. The updater
     waits for `steps_running` to reach 0, goes on at once, and signals no step
     itself. [One table](#what-the-updater-does-by-health) has what it does by
     each answer. The Administrator decided so for Sync on 2027-01-01, and the
     shared rule has it as the exception "Work that ends behind the barrier"
     ([HT-R-022](../../host-tooling/spec.md#maintenance-barrier)).
     Then place the installer's [start hold](#installer) and stop the old Sync
     container (and the old Caddy container, if its digest changes), so nothing
     writes the database and nothing starts Sync meanwhile. The hold is lifted
     only once the database belongs to the new release (its `migrate` has run),
     right before the new pair starts (step 5).
  5. Take a consistent [snapshot](../host-tooling/spec.md#the-snapshot) of the
     SQLite database (SQLite's online backup API). Then put the new release's host
     files in place, run its `migrate` in a one-off, and only then lift the hold and
     start the new pair, with Sync **in maintenance mode**: it runs config upgrades
     and serves its health check, but schedules nothing and accepts no changes.
  6. Health-check the pair **through HTTPS** (Caddy serving a valid certificate
     and proxying to Sync's health endpoint). The health check also fails if
     any module's config upgrade failed (see [config
     upgrades](../modules/spec.md#config-upgrades)). On success, the updater
     lifts maintenance mode and scheduling resumes; then the core writes
     `state.json` and removes the record. On failure, roll back: place the
     start hold again and stop the new pair; if `migrate` may have begun,
     restore the snapshot (kept as it is, no new one is taken), only if
     `snapshot.for` names the previous release and its size and sha256 fit; put the
     previous release's own host files back (units, Caddyfile, host command, from
     its image, removing a unit only the new release ships) with a reload; if the
     snapshot was restored, run the previous release's `migrate`; only then lift the
     hold and start the previous Sync and Caddy digests; lift maintenance mode, then
     record the rollback in the audit trail and remove the record. The updater
     itself stays the new release's. An updater stopped part-way once `migrate` may
     have begun leaves the record, and the change waits for a person, who runs
     `parishkit-sync-update --resume` ([On the shared tools](#on-the-shared-tools)).
     Because the barrier prevented every run and change between the snapshot and the
     decision, the restore loses only the new version's own startup logs and upgrade
     work; no upstream writes or administrator edits happened in that window. The
     restore is what makes rollback safe: the new version may already have upgraded
     stored config (see [config upgrades](../modules/spec.md#config-upgrades)) or
     changed tables.
  7. Keep the previous image pair and the snapshot until the next update, which
     prunes them in step 2.
  8. Report the outcome in the update log, the status file that the portal
     reads, and the audit trail. Notifying people is
     [an open question](tasks.md#questions-for-the-administrator).
- **About page:** the UI shows the current version, available versions and
  release notes, fetched live from GitHub Releases.

### What every later release keeps

The first release's updater stays on a server until it has handed a run over once.
It can't be changed there, so every later release must be one that it can take. The
release workflow refuses a release that breaks a rule of this list
([15.2](tasks.md#for-the-first-release-and-the-test-install)):

- **A published release stays.** It is never deleted, and never published again with
  another image. An updater reads the record of the release that runs, each time.
- **Its tag** is `sync-vX.Y.Z`. Its assets are `release.json` and the bundle beside
  it, signed by `sync-release.yml` at that tag, and so are the image's signature and
  its two attestations ([Verification](#verification)).
- **Its record** is of the product `sync`. It names `sync_image`, from
  `ghcr.io/epiphany40223/parishkit-sync`, and `caddy_image`, from
  `docker.io/library/caddy`, each by digest, and `updater`. Its `upgrade` has the
  floor, the oldest release that it installs over: `0.0.0` until a release raises it.
- **Its updater** takes hand-off number 1. In the image it is one file below
  `/usr/local/share/parishkit-sync/`, but not in `host/`. It is root's, writable by
  nobody else, with a single name and at most 16 MiB, and has the record's sha256.
- **The image** names its version in the label `org.opencontainers.image.version`,
  without the tag's `sync-v`, its Caddy image in `io.parishkit.sync.caddy-image`, and
  its architecture as `amd64`.

Tracking: [#2226](https://github.com/epiphany40223/parishkit/issues/2226).

## The image's commands for the host

The host's updater asks the release that runs, in its container or in a
one-off of its image. That updater may be years newer, and after a rollback
it talks to the older release. So this section is a contract: what it says of
a release stays true of that release for good, and no later release takes a
command, an argument, a status or a field away or changes its meaning. A
later release may add any of them.

| Command | What it does | On success it prints |
| --- | --- | --- |
| `parishkit-sync maintenance on [REASON]` | Raises the update flag, with the reason the portal shows | `{"format": 1, "maintenance": true, "changed": BOOL}` |
| `parishkit-sync maintenance on --keep REASON` | The same, but a flag that is up already stays as it is, with its reason. `--keep` alone is a reason like any other word | The same, with `"changed": false` if it was up |
| `parishkit-sync maintenance off` | Lowers it | `{"format": 1, "maintenance": false, "changed": BOOL}` |
| `parishkit-sync maintenance reason` | Reads why the flag is up, from its file | The reason on a line, which is empty if it has none |
| `python3 -m parishkit.sync.healthcheck --json` | Asks the portal's `/health` | `/health`'s answer |
| `python3 -m parishkit.sync.healthcheck --idle` | Asks whether a step runs | Nothing; the status is the answer |
| `parishkit-sync host-event` | Records the event on its standard input in the audit trail | `{"format": 1, "event": NAME, "id": ID, "recorded": BOOL, "ignored": [NAME, …]}` |
| `parishkit-sync bootstrap` | Reads the bootstrap file as this release does | `{"format": 1, "bootstrap": {KEY: VALUE, …}}` |
| `parishkit-sync backup --keep-sessions /parishkit/backup/sync.sqlite3` | Writes a consistent copy of the database, one file, in a directory mounted there. The file must not be there yet. Without `--keep-sessions`, as `backup DIR` asks it, nobody is signed in in the copy | Words for a person |
| `parishkit-sync restore /parishkit/restore/sync.sqlite3` | Writes such a copy, mounted there read-only, over the database, with Sync stopped | Words for a person |
| `parishkit-sync restore --check /parishkit/restore/sync.sqlite3` | Only looks whether this release can use such a copy: a whole database of Sync's with no migration, and no module's settings in a form, that this release does not know. One that lacks migrations is good, as `migrate` brings it up | Words for a person |
| `parishkit-sync check-database` | Only says whether this release can use the database as it is, and so whether Sync would start on it | Words for a person |
| `parishkit-sync migrate` | Brings the database to this release's tables, and makes it if there is none | Words for a person |
| `parishkit-sync schema-fingerprint` | Reads the database's schema in one transaction, and changes nothing in it | [The fingerprint](../../host-tooling/spec.md#the-schema-fingerprint): `{"engine": "sqlite", …, "objects": {KIND: {NAME: SHA-256}}}` |
| `parishkit-sync collectstatic --noinput` | Collects this release's static files into their volume, beside what is there | Words for a person |

An answer is one line of ASCII JSON on standard output; its reader ignores
a field that it does not know. Words for a person go to standard error
(`migrate`'s and `collectstatic`'s also to standard output), and no tool reads
them. The exit status is:

| Status | Meaning | The updater |
| --- | --- | --- |
| 0 | Done, or idle | Goes on |
| 1 | It failed, or there is no answer. Also a configuration or settings that cannot be read | May ask again, within its limit |
| 2 | The call itself is wrong: its arguments, or a malformed event | Never repeats it |
| 3 | `--idle`: not yet, steps run | Waits and asks again |
| 4 | `parishkit-sync` alone: this release does not know the command, `maintenance`'s action, the event or its format | Never repeats it; goes on without, if it can |
| 5 | The database, or for `restore` the backup, is of a newer release than this one, or of one with other parts. Nothing was changed | Never repeats it with that database or backup |
| 6 | The database lacks migrations of this release. Nothing was changed | Has `migrate` run first: waiting does not help |
| Any other | It is not known whether anything was done: the command was killed (137), or Podman or a shell could not start it (125 to 127). No command of Sync's gives one of these itself | As for 1 |

So each command may be given again after any end: none does its work twice,
and none needs a terminal, an input (but `host-event`'s event), a network or
an empty directory (but `backup`, which never writes over a file). `collectstatic`
has `--noinput` for that: without it Django asks before it writes into a directory
that is not empty, as it is at every update. `healthcheck` gives 2 for an argument
that it does not know. gunicorn, which `parishkit-sync serve` becomes, has a 4 of
its own; `serve` is no command of this contract. What a release can do beyond this
section, a newer updater knows from the version in `state.json`, and holds to 4 (or
2) if it asks all the same. The host command offers none of these commands to a
person but `migrate`.

**Where each runs, and for how long.** A limit counts from Podman's start, and
the host stops what passes it:

| Command | Where | Allow |
| --- | --- | --- |
| `maintenance on`, `maintenance reason`, `--json`, `--idle` | `podman exec` in the running container | 60 s |
| `maintenance on --keep` | A one-off while Sync is held stopped | 60 s |
| `maintenance off` | In the running container, or a one-off while Sync is stopped | 60 s |
| `bootstrap` | A one-off with the file alone, whether Sync runs or not | 60 s |
| `host-event` | A one-off, whether Sync runs or not | 60 s: it waits up to 20 s for the database's lock, and its log records may wait again |
| `schema-fingerprint`, `check-database` | A one-off with the data volume and the file, whether Sync runs or not | 60 s |
| `backup` | A one-off, whether Sync runs or not | 1,800 s |
| `restore` | A one-off, while Sync is stopped. It first looks as `--check` does, and then changes nothing if the answer is no | 1,800 s |
| `restore --check` | A one-off, whether Sync runs or not | 1,800 s |
| `migrate`, `collectstatic` | A one-off, while Sync is stopped | 1,800 s |

**Only the older release can tell a newer database.** Django passes over a migration
that it does not know, and the older release's code would then run on tables of a
newer one. So every release asks itself, from the first one on, whether it knows all
that is in a database (`dbcopy.unknown`): `restore` of the copy, and a start of the
live one. Each module's newest saved settings count too, by the version of their
form: a newer release may change that with no migration, and the older one could not
read them. A module that this release does not have is not judged by its settings.

**Sync does not start on a database that it does not know.** *Decided (2027-01-02,
the Administrator).* `serve` asks before anything writes to the database, and then
ends with 2, as with everything that stops it from starting. Each other command that
writes (`migrate`, `recover`, `setup`, `rotate-key`, `delete-key` and `host-event`)
asks right before it begins, and ends with 5. One that lacks migrations of this
release is refused too, with 6, but for `migrate`, which brings them. `backup` saves
any database, and `restore` looks at the copy, not at what it replaces. A refusal is
one line for a person, on standard error, and leaves the database as it is: no audit
record, no log record, no crash of a job. Only SQLite itself takes back what a power
cut left unfinished, as at every opening.

**A migration never just disappears.** A database keeps the row of each one it ever
had. So when a module leaves Sync, or a package does, or later migrations replace
older ones, the older files stay, or their names go on a list of those that left
(`dbcopy.LEFT`). Without that, a release would refuse its own database, and its own
snapshot when an update goes back. A test holds the list against every migration that
was ever in Sync, Django's and allauth's too, each with its file's sha256: one that
was edited after it ran somewhere would leave two forms of the same database.

A one-off is `podman run --rm` of the release's image by digest, whose entry
point is `parishkit-sync`: the words after it are the command's. It has these
mounts and no other (`bootstrap` needs the last alone, and `schema-fingerprint` and
`check-database` not the second; in place of the second, `backup` has a directory of the image's user at
`/parishkit/backup`, and `restore` has root's, which the image's user can read, at
`/parishkit/restore`, read-only):

- the data volume, `parishkit-sync-data`, at `/parishkit/sync` (for
  `restore --check` read-only);
- the static files' volume, `parishkit-sync-static`, at
  `/parishkit/sync/static`;
- the host's `sync.yaml` at `/parishkit/config/sync.yaml`, read-only.

It needs no network (`--network none`) and never gets the keyring. It runs as
the image's user with a read-only root, a `/tmp` of its own (`--tmpfs /tmp`),
no capabilities and no new privileges. `host-event` also needs its standard
input open (`--interactive`), with the event on it and then its end: without
the option Podman gives it an empty input, which is a malformed event (2).

**The configuration.** An update may be what spoiled the bootstrap file, or
wrote a key that only the newer release knows. So `maintenance` and
`host-event`, which undo and record an update, read its paths alone
(`data_dir`, `database`, `secret_key_file`, `maintenance_file`, `static_root`
and `keyring_dir`) and look at no other key or value. No later release renames
one of these keys, or changes what it means. A file that is no YAML, one that
has any key twice, or a path that is not text, is a failure (1) for these two
as well. Every other command takes the whole file or fails, and the file is
read before the command is looked up: so a command that the release does not
know gives 1, not 4, while the file cannot be read.

- **`bootstrap`** needs neither Django nor the database, and changes nothing.
  Each value is text, or a list of texts for `allowed_hosts` and
  `trusted_proxies`, with this release's default for a key that the file does not
  have; a network is written in its shortest form. The host's tools compare two
  files by it ([Host files](../host-tooling/spec.md#host-files)).
- **`schema-fingerprint`** prints names and digests, never data or a definition. It
  opens the database for reading only. While Sync is stopped, SQLite may still leave an
  empty write-ahead log (`-wal`) and its index (`-shm`) beside it, which the next to
  open the database uses or removes. It fails (1), and names the object, if it cannot
  take a definition apart: that is never an answer without the object.
- **`check-database`** is for a Sync that gives no answer: one that refuses its
  database has no job that could run. It gives 0, 5 or 6, or 1 if the database can't
  be read or is not there. Like `schema-fingerprint` it may leave an empty `-wal`
  and its `-shm`.
- **`migrate`** only goes forward. The database of a newer release it refuses (5). To
  go back, restore the snapshot taken before the update first, and then run the older
  release's `migrate`.
- **`maintenance`** needs neither Django nor the database. The flag is the
  file `maintenance_file` names, on the data volume; the image's user writes
  it, so root never writes where that user can (R-OTH-11). `changed` is false
  if the flag was up, or down, already: either command may be repeated, and
  `on` then sets the reason again. The reason is one argument, kept as one
  printable line of at most 200 characters. The file is written under
  `.maintenance.new`, flushed and renamed, so a crash leaves it whole or not
  there, and it is on the disk before the command answers. No link at either
  name is followed. A missing data directory is a failure: that volume is not
  mounted. `off` also runs in a one-off while Sync is stopped. `reason` changes
  nothing. It fails (1) if the flag is down, or is no plain file that can be read: then
  nobody knows whose the flag is, which an empty reason would hide.
- **`--json` and `--idle`** make one request of at most 5 seconds and 64 KiB.
  `--json` exits 0 also when `/health` says that Sync is not well, since that
  is an answer. `--idle` is never 0 on an error: no answer, a bad one, a
  database that cannot be used, a stuck step, and `steps_unsure` from 600 on are
  all 1. The last two are not 3 because waiting does not end them; `--json`
  tells them apart. A count that is missing, or no whole number, is 1 too.
- **Idle stays true only behind the flag.** While the flag is down the
  scheduler may start a step right after `--idle` gave 0. So the flag goes up
  first, and `--idle` is asked after: 0 then holds until the flag is lowered,
  since the scheduler starts nothing while it is up. A 0 from before the flag
  says only that an update need not be put off now.
- **`/health`'s answer** has these fields, all of them in every answer:

  | Field | Value |
  | --- | --- |
  | `status` | `ok`, or `unavailable` when `database` is false or `config_upgrades` is `failed` (HTTP 503 then, else 200) |
  | `database` | true, or false when it cannot be used or has no tables |
  | `maintenance` | Whether the update flag is up, true or false |
  | `config_upgrades` | `ok`, or `failed` when a module's config upgrade failed in this update, or `database` is false |
  | `storage` | `ok`, or `warning` while log retention has an alert; never a reason for 503 |
  | `steps_running` | How many steps run, a whole number, without the stuck ones |
  | `steps_stuck` | How many are stuck |
  | `steps_unsure` | For how many whole seconds the scheduler has not been able to use its database, so that `steps_running` is at least 1 though nothing may run; 0 while it can |
  | `drain_limit` | How long an update waits for running jobs, in seconds, from 600 to 7,200: the limit of the drain under way, or else the setting |

  A later release may add fields, and a further reason for `unavailable`,
  which it gives a field of its own. It removes no field, and gives none a new
  kind of value.
- **Where the steps come from.** `scheduler.steps` counts them for
  `/health`. `steps_running` is also 1 for a few milliseconds of each of the
  scheduler's passes, every 5 seconds, though no step runs, and for as long as
  its database fails. So whoever asks whether Sync is idle asks two or three
  times, a second apart, before it takes a "no" for an answer. One 0 is
  enough. The updater needs no such care, as it asks again until it has a 0.
- **`host-event`** takes one JSON object in UTF-8, at most 16 KiB. It has at
  most 32 fields, `format` and `event` and those that this release does not
  know included. No name comes twice, in it or in an object inside it. Names
  and text are case-sensitive:

  | Field | Form |
  | --- | --- |
  | `format` | 1. A larger whole number gives 4, whatever the other fields and however many, if the whole is a JSON object of at most 16 KiB with no name twice; anything else, 2 |
  | `event` | `update.done`, `update.failed` or `update.rolled_back`. Any other text gives 4 |
  | `id` | The run's own, 1 to 64 of `A-Za-z0-9._-` |
  | `time` | When it happened, `YYYY-MM-DDTHH:MM:SSZ` |
  | `to` | The release the update went to: a letter or digit, then up to 63 of `A-Za-z0-9._+-` |
  | `from`, `updater` | Optional: the release before, and the updater's own, in the same form |
  | `step` | Optional: where it ended: a letter or digit, then up to 63 of `A-Za-z0-9._-` and the space |
  | `message` | Optional: any text, for a person; kept as one printable line cut to 2,000 characters |
  | `held` | Optional: whether Sync was left held, true or false |
  | Any other | Left out, whatever its name and value; `ignored` has the first 40 characters of its name |

  A field of these that is missing but needed, or not in its form, gives 2. So
  does null: an updater leaves an optional field out.

  The record's actor is `host`, its action the event, its target `to`, and
  its outcome `ok`, `failed` or `rolled_back`; the fields are its details. The
  record has its own time too, since an event may arrive late. A record
  without a detail is better than none, so a field that this release does not
  know never stops one. A later updater that adds a field keeps `format` 1,
  and takes 2 only if an older release would record something false. An event
  is recorded once by its `event` and `id`, in one write transaction, and
  `recorded` is false when it was there already: an updater that never saw the
  answer sends it again. The record is on the disk before the command answers.
  A refusal never quotes the event.

The image's smoke test (`deploy/sync/smoke.sh`) runs each of them in a real
container, and `migrate` and `collectstatic` twice. On the host, `calls.CALLS`
is the one table of these calls and of every other call the hooks hold
([host tooling](../host-tooling/spec.md#the-hooks-calls)); the smoke test
takes its words from it.

### What the updater does by /health

The updater asks with `--json` alone. In each part the first row that fits
counts, and only these fields decide: a `database` that is false is a matter for
the snapshot. *Proposed*, but for the wait and the going on at once, which the
Administrator decided.

It does the same at night and for a person's `--now`, as a hook isn't told who
started the run and can't ask.

**`busy`**, asked before the barrier and once more right behind it:

| `/health` says | `busy` | The update |
| --- | --- | --- |
| No answer, and systemd says that the unit is stopped | idle | Goes on: nothing runs |
| No answer otherwise, or a bad one, also when asked again for up to a minute | fails | Is put off |
| `steps_stuck` above 0 | busy: "A job could not be stopped. Restart Sync" | Is put off |
| `steps_unsure` 600 or more | fails: "Sync can't say what runs, as its database can't be used" | Is put off |
| Anything else, **whatever `steps_running` is** | idle | Goes on |

An update that is put off is tried again at the next firing, 15 minutes later, and
behind the barrier that is lowered first. A `busy` that **fails** is never "busy":
the portal alerts once that has lasted for a day, and it counts as no night on
which the site was busy
([HT-R-022](../../host-tooling/spec.md#maintenance-barrier)).

**`quiesce`**, the wait behind the barrier, asks at once and then every 5 seconds:

| `/health` says | `quiesce` |
| --- | --- |
| No answer, and systemd says that the unit is stopped | Goes on at once: nothing runs |
| No answer otherwise, or a bad one | Asks again, and gives up at the end of the wait |
| `maintenance` false | Gives up: someone has lowered the barrier |
| `steps_stuck` above 0 | Gives up, with `busy`'s words |
| `steps_running` 0 | **Goes on at once**: the start hold, then the stop. 0 is final while the barrier is up |
| `steps_unsure` 600 or more | Gives up, with `busy`'s words |
| Anything else | Asks again, and gives up at the end of the wait |

- **A repair**, which also waits before it stops Sync, goes by both tables too, but
  goes on where a Sync gives no answer for a minute
  ([host tooling](../host-tooling/spec.md#how-a-repair-waits-for-a-job)).
- **To give up** is to fail: the run ends as abandoned, the barrier is lowered,
  and the jobs go on. The next try is in the next window, not 15 minutes later
  ([HT-R-023](../../host-tooling/spec.md#maintenance-barrier)), and the portal
  tells the administrators.
- **What a person can do** when Sync can't say what runs: restart Sync, or repair
  the database (free the disk, restore a backup). Then start the update again.
- **The wait** ends `drain_limit` and 105 seconds after the barrier went up, by
  the newest answer. By then Sync has stopped at the limit what still ran, so
  only a fault gets there.
- **A bad answer** is one without the counts or `maintenance`, or with a value of
  the wrong kind in a field named here.
  The counts and `steps_unsure` are whole numbers from 0, `drain_limit` is one
  from 600 to 7,200. An older portal may lack those two: `steps_unsure` is 0
  then, and `drain_limit` 600, as it has no jobs to wait for.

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
it pulls (see [Updater](#updater) step 2). Only while the snapshot is made is a
second copy of the database there, which takes up to 1 GB of the margin.

A rollback by hand (task 14.5) may need more than this, as much again as the database for
each of these files (a copy of it, counted at its actual size: about 1 GB
at the retention cap, and never over the 2 GiB a backup is bounded to; see
[Backup and restore](../host-tooling/spec.md#backup-and-restore)): it adds a
copy of its backup in `/var/lib/parishkit-sync/rollback/`; and a `kept-` copy there
counts until an administrator removes it (nothing else does, the updater's prune
included). Two of them at the retention cap exceed the margin of the smallest VM,
and the next upgrade or update is then refused for lack of space.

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
