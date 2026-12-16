# ParishKit host tooling: installer and updater

One installer and one updater for every ParishKit product that runs on
its own Linux VM, built once as shared host tooling
([#3216](https://github.com/epiphany40223/parishkit/issues/3216)). One
shared engine runs every step; each product supplies hooks for what
differs at each standard step ([The engine and its hooks](#the-engine-and-its-hooks)).
This spec says what the shared tools do and what each hook must do;
each product's own specs say how its hooks do it, and link here rather
than restating it. The pieces are tracked on
[#3215](https://github.com/epiphany40223/parishkit/issues/3215)
(Stewardship install),
[#3214](https://github.com/epiphany40223/parishkit/issues/3214)
(Stewardship updates),
[#2225](https://github.com/epiphany40223/parishkit/issues/2225) (Sync
installer) and
[#2226](https://github.com/epiphany40223/parishkit/issues/2226) (Sync
updater).

**Status: draft under review; every proposed item is decided.** Items
marked *Decided* record the Administrator's decisions of 2026-12-14 on
issues #3214, #3215 and #3216, and of 2026-12-15 on #3216 and this
spec's pull request
([#3230](https://github.com/epiphany40223/parishkit/pull/3230)) (each
gives its date and source), including the direction that the engine is
common and the manual-prerequisites design (P-16b), or an existing
Stewardship policy those decisions reaffirmed. The P-items were the
choices this draft asked the Administrator to make;
[Decisions](#decisions) lists them all, and
[Rejected approaches](#rejected-approaches) the alternatives not taken.
Everything else is the draft's design, reviewed with the spec as a
whole.

## Scope and precedence

- **Governs** the installer, the updater and their bootstrap for Sync,
  Stewardship and every later ParishKit product installed on a VM: the
  shared engine and its hook contracts, the platform checks, delivery, questions and re-runs, release resolution
  and verification, host state and locks, disk, the maintenance barrier,
  snapshots and rollback, the update policy, logging and status, and the
  periodic installer tests.
- **Not in scope:** what a product does inside its containers, its
  portal's pages (each product's UI specs), its admin automation (the
  [automation spec](../automation/spec.md) leaves host tools out), and
  the operator tools run from a laptop.
- **How the code is written.** The shared tools are written as
  [Sync's host-tooling spec](../sync/host-tooling/spec.md) says: standard
  library Python run by the host's own interpreter, zipapps, the process,
  durability and lock layers, and its requirements (`R-DUR`, `R-LCK`,
  `R-PROC`, `R-REF`, `R-OTH`), read with the product's names in place of
  Sync's. Those sections move here, product-neutral, when the package
  moves (see [Order of work](#order-of-work)); until then that spec is
  their one copy, and this one does not repeat them.
- **Other ParishKit-wide rules apply:**
  [process safety](../process-safety/spec.md) (`PS-R-…`) for everything
  the tools start, limit or signal, and
  [security](../security/spec.md) (`SEC-R-…`).
- **Precedence.** On the shared behaviour this spec outranks the
  products' deployment specs, which keep only their own hooks' parts
  and their recorded exceptions.
- **Rule IDs.** Each rule here has a stable ID such as `HT-R-001`. IDs are
  never reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Code comments, tests and reviews cite rules by ID.

## Platforms

### Supported set

*Decided (2026-12-14, #3216):* enterprise-quality LTS releases of the
Ubuntu/Debian family and the RHEL family (RHEL, Rocky Linux,
AlmaLinux), recent and not end of life; a host OpenSSH that offers a
post-quantum key exchange; SELinux not enforcing (permissive: P-2b);
systemd; x86_64 (arm64 later,
[#2958](https://github.com/epiphany40223/parishkit/issues/2958)).

The table is the supported set. Dates are the vendors' published dates
(checked 2026-12-15), except Debian 13's, which is an estimate: Debian
publishes no end date for a release until the next one is out, and its
security support ends about a year after Debian 14, which has no
release date yet; the date used is three years after its 2025-08-09
release, as endoflife.date estimates it. Each release of the tools carries the table, so a
later release replaces the estimate once Debian announces the date.
Versions marked "to confirm" are checked on a real image in the
platform-layer PR, which updates this table.

| Release | End of support used | Host Python | OpenSSH | Notes |
|---|---|---|---|---|
| Ubuntu 24.04 LTS | 2029-05-31 (standard support) | 3.12 | 9.6 | Sync's only platform today |
| Ubuntu 26.04 LTS | 2031-05-29 (standard support) | 3.13 or newer, to confirm | 10.x, to confirm | Stewardship's first target (#3215) |
| Debian 13 | 2028-08-09 (security support), an estimate | 3.13 | 10.0 | |
| RHEL 10 | 2030-05-31 (full support) | 3.12 | 9.9 | post-quantum key exchange under the system crypto policy to confirm |
| Rocky Linux 10 | 2030-05-31 (active support) | 3.12 | 9.9 | as RHEL 10 |
| AlmaLinux 10 | 2030-05-31 (active support) | 3.12 | 9.9 | as RHEL 10 |

- **P-2a, the version table.** *Decided (2026-12-15, #3216):* the six
  releases above: Ubuntu 24.04 and 26.04, Debian 13, and RHEL, Rocky
  Linux and AlmaLinux 10. Ubuntu 22.04 (Python 3.10) and Debian 12
  (Python 3.11, and a Podman without quadlets; its regular security
  support ended 2026-07-12, by Debian's announcement of that day, leaving
  only Debian LTS) are excluded, since the tools need the host's
  Python 3.12.
- **P-18, which end date counts.** *Decided (2026-12-15, #3230):* the
  vendor's free standard, security or full support end, as in the
  table, never paid extended support (Ubuntu ESM, Debian LTS and ELTS,
  RHEL maintenance and ELS).
- **P-2f, AppArmor.** *Decided (2026-12-15, #3230):* Ubuntu's and
  Debian's AppArmor stay on as shipped, and a host where it was turned
  off is accepted too; the SELinux rule is not a rule against mandatory
  access control.
- **P-1, container runtime.** *Decided (2026-12-15, #3216):* each
  product keeps its runtime for now (Podman with quadlets for Sync,
  Docker Engine with Compose for Stewardship) behind one narrow runtime
  interface in the shared core. Stewardship moves to Podman after the
  second parish's campaign
  ([#3231](https://github.com/epiphany40223/parishkit/issues/3231)),
  since the RHEL family ships Podman itself, while Docker Engine there
  comes from Docker's own repository (its RHEL 10 packages to confirm).
- **P-14, more than one product on a server.** *Decided (2026-12-15,
  #3216, amended the same day):* one product per server is the advised
  layout, and the tools are built so that two products can share one.
  - **Another product warns.** The installer's check for another
    ParishKit product on the server warns, naming it and that sharing a
    server is not advised; it does not refuse.
  - **Podman only.** Two products share a server only when both run on
    Podman. A server with Docker Stewardship and Sync, in either order
    of install, is refused with [HT-R-002](#checks-and-refusals)'s
    message, naming #3231 as the way forward, since Docker's firewall
    chains can break Podman's networking.
  - **One front door.** When both run on Podman, the installer warns,
    then sets up one shared front door on TCP 80 and 443 that tells the
    two sites apart by their unique DNS names
    ([#3232](https://github.com/epiphany40223/parishkit/issues/3232),
    after #3231, which holds its design and rejected approaches). Until
    it lands, a product's own Caddy holds 80 and 443, as today, so a
    second product's install is refused by the port check.
  - **Built in from the start:** product-scoped names for accounts,
    directories, systemd units, state and locks
    ([HT-R-018](#host-state-and-locks)); a server-wide update lock, so
    two products' tools never change the server at once; and a combined
    memory and disk check (HT-R-021).

### Checks and refusals

- **HT-R-001 Check before any change.** *Decided (2026-12-14, #3216):*
  on an unsupported host the installer stops before changing anything.
  The installer checks the host
  completely before it changes anything, in this order: Linux, the
  host's Python, root (as
  [Sync's Runtime](../sync/host-tooling/spec.md#runtime) does; a Python
  too old also names the host's release and the supported set, since an
  unsupported release is its usual cause); x86_64;
  systemd as PID 1 (`/run/systemd/system` is a directory); the release,
  from `/etc/os-release`'s `ID` and `VERSION_ID` matched exactly against
  the table (never `ID_LIKE`); the release not past its end date by the
  host's clock; SELinux; the post-quantum key exchange; another
  ParishKit product on the server (P-14: a warning, or a refusal for
  Docker beside Podman); then the product's own checks (its
  `host_checks` hook: memory and disk, counting any other product's
  too, ports 80 and 443 free, see the product modules). A failed check
  stops the run with nothing changed.
  - *Why:* an install that fails halfway on an unsupported host leaves a
    VM that is neither clean nor working.
  - *Test:* for each check, a fake host that fails it gets its refusal
    (and the other-product check its warning) and no host operation is
    recorded.
- **HT-R-002 A friendly refusal.** *Decided (2026-12-14).* Each refusal
  names the check that failed, what it found, why it matters, how to fix
  it where a fix exists, and the supported set (the table above, in
  words). It is one plain message at the terminal and in the install
  log, never a traceback.
  - *Test:* each refusal's text names its check, its finding and the
    supported releases.
- **HT-R-003 SELinux.** *Decided (2026-12-14), as amended by P-2b:*
  SELinux counts as enabled when its filesystem is mounted
  (`/sys/fs/selinux/enforce` exists). Enforcing mode (that file reads
  `1`) is refused; permissive mode is allowed with a warning, or
  refused, as P-2b's test settles. The refusal gives the steps for the
  host's family (on the RHEL family,
  `grubby --update-kernel ALL --args selinux=0` and a reboot, since the
  configuration file alone no longer disables it).
  - **P-2b, permissive mode.** *Decided (2026-12-15, #3216,
    conditionally; changed from the proposal):* permissive mode only
    logs and blocks nothing, so it is allowed with a warning (at the
    terminal and in the install log) if it causes no problems; if it
    does, it is refused like enforcing mode. The platform-checks PR
    decides which: on a real RHEL-family VM in permissive mode it runs a
    first install and a re-run, and compares them with the same VM with
    SELinux disabled; the updater's PR repeats this for an update. Any
    step that fails or behaves differently, or any AVC denial logged for
    a ParishKit process, counts as a problem. Each PR records its
    outcome on this rule, as allowed with a warning or refused. If the
    updater's PR finds a problem after the platform PR allowed
    permissive mode, new installs are refused from then on, while the
    updater warns and goes on for installed hosts, as P-2d does for a
    host past its end date.
- **HT-R-004 Post-quantum SSH.** *Decided (2026-12-14):* the host's
  OpenSSH offers a hybrid post-quantum key exchange, checked as a
  capability, not by version, as the operator tools already require: any
  name of the list in Stewardship's
  [Operator ssh key exchange](../stewardship/operations/spec.md#operator-ssh-key-exchange)
  counts (three names today, including OpenSSH 9.9's
  `sntrup761x25519-sha512`), and a test holds the tools' list to that
  one.
  - **P-2c, where the check looks.** *Decided (2026-12-15, #3230):*
    both `ssh -Q kex` and the server's effective `kexalgorithms`
    (`sshd -T`) must list one of them, since a crypto policy or a
    `KexAlgorithms` line can remove what the binary supports.
- **HT-R-005 End of life over time.** *Decided (2026-12-14, #3216):* a
  first install on a release past its end date is refused.
  - **P-2d, an EOL host already installed.** *Decided (2026-12-15,
    #3230):* the updater, from the timer or by hand, keeps updating a
    host whose release has passed its end date, and warns in the portal
    (Home and the logs) from 90 days before the date; an installer
    re-run (a repair) on such an installed host warns the same way and
    goes on, rather than refusing.
  - Each release carries the table, so extending a date needs a new
    release.
- **HT-R-036 Check only.** `parishkit-PRODUCT-install --check` runs the
  platform checks (HT-R-001 to HT-R-005, the end date as P-2d says for
  an installed host, and the other-product check), prints each result
  with HT-R-002's wording, and stops: it asks nothing, pulls no image
  and changes nothing (through the bootstrap: `| sudo bash -s --
  --check`), and exits non-zero when a check refuses. It skips
  the product's own checks, which an installed product's own ports would
  fail. It runs on an installed host too.
  - *Why:* the one-off migration (P-12) and an operator weighing a host
    need the platform verdict without an install.
  - *Test:* on fake hosts that pass and fail each check, `--check`
    reports the same verdicts as an install would and records no host
    operation.

### Distribution layer

The shared core has one small layer per family:

- **Packages:** `apt-get` on the Ubuntu/Debian family, `dnf` on the RHEL
  family, each in a fixed locale with bounded lock waits, with failures
  reported in the package manager's own words (as Sync's
  [R-OTH-9](../sync/host-tooling/spec.md#other-safety-requirements)
  says for apt). The packages each product needs are its module's.
- **Firewall.** **P-20.** *Decided (2026-12-15, #3216):* when
  the distribution's firewall (ufw, nftables through its service, or
  firewalld) is active, the installer opens TCP 80 and 443 and leaves the
  rest; it never turns on an inactive firewall, and it reports which it
  found. Cloud firewalls are the operator's. Docker's published ports
  bypass ufw's rules, since Docker adds its own chains ahead of them
  (firewalld's case to confirm against Docker's packet-filtering
  documentation), so for Stewardship, whose Caddy publishes 80 and 443,
  the host firewall neither opens nor closes the site; what keeps its
  other services off the network is that only Caddy publishes a port.

### Periodic installer tests

*Decided (2026-12-14):* the installer is tested by periodic runs on fresh
machines of the supported releases, not end to end on every distribution
for every change.

- **HT-R-006 Where installer runs happen.** Every test that runs the
  installer, the bootstrap or the updater against a real host runs in a
  disposable VM or container, in CI, and never on a developer's machine
  (as Sync's [tiers](../sync/host-tooling/spec.md#tiers) and
  [PS-R-017](../process-safety/spec.md#tests) require).
- **P-2e, the periodic job.** *Decided (2026-12-15, #3230, changed
  from the proposal):* a weekly scheduled CI job that runs only when
  something it tests has changed since its last successful run: the
  installer, the bootstrap, the updater, the distribution layer, the
  supported-set table, a release workflow, or a product's host-side
  code. Otherwise that week's run is skipped, and the skip is logged
  with its reason. When it runs, it covers each supported release: a
  first install from the bootstrap, a re-run, one refusal per platform
  check, and (once the updater exists) an update from the previous
  release, a refused release and a failed update. Containers cannot
  exercise systemd and the firewall fully, so at least one real VM per
  family runs too. Per-change CI keeps the logic and structural tests.

## Delivery

### Release assets

*Decided (2026-12-14, #3216's Approach section):* each product's
release workflow publishes signed images and a machine-readable
statement of what its upgrade needs.

- **HT-R-007 What a release carries.** Each product release
  (`sync-vX.Y.Z`, `stewardship-vX.Y.Z`) publishes, uploaded to a draft
  that is published only once every asset is there, none ever replaced
  (a rule of the release process, enforced once P-23's immutable
  releases are on):
  - its images on GHCR by digest, with a keyless Sigstore signature and
    provenance and SBOM attestations pushed to the registry (as
    [Sync's release](../sync/deployment/spec.md#release-and-image) does);
  - `release.json` (see [The release record](#the-release-record));
  - the installer zipapp, `parishkit-PRODUCT-install-X.Y.Z.pyz`, its
    sha256 in `SHA256SUMS`, and its build-provenance attestation as a
    Sigstore bundle asset;
  - the one-command script (below, "the bootstrap script"),
    `parishkit-PRODUCT-install-X.Y.Z.sh`, with its own sha256 in
    `SHA256SUMS` and its own build-provenance attestation, as the
    installer has.
- **Stewardship's release workflow** (`.github/workflows/release.yml`)
  gains what Sync's has and it lacks today: the cosign signature, the
  SBOM, attestations pushed to the registry and `release.json`.
  Stewardship's releases stay marked Latest; Sync's never are.
- **Who makes the release:** Release Please tags it and creates the draft,
  with the changelog as its notes; the product's release workflow adds the
  assets and publishes the draft, without `--clobber`
  ([Versioning and releases](../intro/spec.md#versioning-and-releases)).

### The one command

*Decided (2026-12-14, #3216):* a new VM is installed with one command of
the form `curl -fsSL <version-pinned URL> | sudo bash`, which asks what
it needs.

- **What the one command trusts.** Its root of trust is TLS to GitHub
  and the integrity of the release's assets, the same as a download in a
  browser. Nothing on the host can check the script that arrives on the
  pipe before bash runs it, so whoever can write the release's assets
  (repository write access, or a compromised release-workflow token) can
  replace the script, and a replaced script can stamp any checksum and
  identity it likes. The script's own checks (HT-R-008) are defence in
  depth: they stop a corrupt download, or an installer or cosign
  swapped on its own, but not a swapped script. "Version-pinned" means
  the URL names one release tag and the script installs only that
  release; until immutable releases (P-23) are on, a release deleted and
  made again under the same tag would serve new assets at the same URL,
  and "none ever replaced" (HT-R-007) is a process rule, not an enforced
  one.
- **The cautious path** checks the script itself before root runs it.
  On any machine with `gh`, download the script and check its own
  attestation against the release's workflow, then copy it to the VM
  and run it from the file:

  ```sh
  gh attestation verify parishkit-stewardship-install-X.Y.Z.sh --repo epiphany40223/parishkit --signer-workflow epiphany40223/parishkit/.github/workflows/release.yml --source-ref refs/tags/stewardship-vX.Y.Z
  sudo bash ./parishkit-stewardship-install-X.Y.Z.sh
  ```

  Sync's checked manual procedure for the installer itself
  ([Sync's Delivery](../sync/host-tooling/spec.md#delivery)) stays
  documented too. The install guides give both, the one command first.
- **P-3, the bootstrap.** *Decided (2026-12-15, #3216):* the
  one command fetches a small bootstrap script, pinned to one release,
  that checks the host, then checks and verifies the real installer
  before running it (HT-R-008):

  ```sh
  curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fsSL https://github.com/epiphany40223/parishkit/releases/download/stewardship-vX.Y.Z/parishkit-stewardship-install-X.Y.Z.sh | sudo bash
  ```

  `--proto-redir` matters because a release download redirects to
  another host; with it, no hop of the download can fall back to plain
  HTTP (as Sync's
  [R-OTH-8](../sync/host-tooling/spec.md#other-safety-requirements)
  says, redirects included). This supersedes the ban on a
  `curl | sudo bash` form in Sync's Delivery (which cites R-OTH-20).
- **P-23, immutable releases.** *Decided (2026-12-15, #3216, jointly
  for Sync and Stewardship):* GitHub's immutable releases are turned on
  for the repository once both release workflows publish from drafts,
  so that a published release's tag and assets cannot be changed or
  deleted and the pinned URL pins content, not just a tag name. It is a
  repository-wide setting, hence the joint decision
  [Sync's Delivery](../sync/host-tooling/spec.md#delivery) asked for.
- **HT-R-008 The bootstrap.** The script:
  - holds its whole body in one function called on its last line, so a
    download cut short runs nothing;
  - is stamped with its product, its release, the supported set (each
    release's `ID`, `VERSION_ID` and architecture), the installer's file
    name and sha256, the pinned cosign version and its x86_64 sha256, the
    exact release workflow identity and its OIDC issuer
    (`https://token.actions.githubusercontent.com`); it installs only that
    release, never `main` or "latest";
  - before it downloads anything, checks that it runs as root under bash
    on a supported architecture (`uname -m`) and release (`ID` and
    `VERSION_ID` read, never sourced, from `/etc/os-release` and matched
    exactly against the stamped set), with `curl`, `sha256sum` and
    `/usr/bin/python3` present, and otherwise refuses with
    [HT-R-002](#checks-and-refusals)'s message, naming what it found,
    what is missing and the package that provides it (the installer then
    makes the full checks of HT-R-001);
  - downloads into a new directory under `/root` (`mktemp -d`, 0700),
    never `/tmp`, with `curl` over HTTPS only, redirects included
    (`--proto '=https' --proto-redir '=https' --tlsv1.2`), under a total
    time limit;
  - checks the installer and cosign against the stamped sha256 values,
    then verifies the installer's provenance bundle with that cosign
    against the exact release identity and OIDC issuer (no identity
    regular expression; cosign's own `--timeout`), and stops at the
    first failure with nothing run;
  - ends with `exec /usr/bin/python3 -IS` on the checked installer, its
    arguments passed on (`| sudo bash -s -- --yes`), and its standard
    input taken from `/dev/tty`, since the script itself arrived on
    standard input; with no terminal, only `--yes` with saved or given
    answers (see [Questions and answers](#questions-and-answers)) can go
    on.
  - It starts only `uname`, `curl`, `sha256sum`, `mktemp` and cosign,
    and signals nothing: it has no kill path (the shell clauses of
    [process safety](../process-safety/spec.md#shell-scripts) apply).
  - *Why:* with the script intact, the stamped checksums and the
    identity-pinned attestation make the installer that runs exactly
    the one the release workflow built; checking the host first means an
    unsupported host is refused before anything is downloaded.
  - *Test:* a structural test checks the function-on-last-line form,
    the stamps and the curl options; a container test feeds it a changed
    installer, a changed cosign, a cut-short script, an unsupported
    `/etc/os-release` and an arm64 `uname -m`, and each runs nothing.
- **HT-R-009 Version-pinned documentation.** Install guides give the
  newest release's pinned URL, never one that follows `main` or the
  latest release.

## Questions and answers

- **HT-R-010 Questions at the terminal.** The installer asks what it
  needs at the terminal (`/dev/tty`), each question with its current or
  default answer, and checks each answer as it is given (for example a
  DNS name that resolves to this host). The product's `questions` hook
  lists them. It changes nothing until the Administrator confirms the
  whole set, or passes `--yes` (as Sync's
  [R-REF-15](../sync/host-tooling/spec.md#refusals-and-state-checks)
  says).
- **HT-R-011 Secrets.** A secret answer (a credential file's content) is
  read from a path or pasted, never echoed, never logged and never saved
  among the answers; the answers record only where it was placed and its
  fingerprint.
- **HT-R-012 Saved answers.** The non-secret answers are saved in the
  product's `state.json` (see [Host state](#host-state-and-locks)). An
  unattended run (the periodic tests, a scripted rebuild) gives
  `--answers FILE`, a JSON file of the same form, with `--yes`.

## Re-runs

- **HT-R-013 Running again.** Running the installer on an installed host
  shows the saved answers and changes only what the Administrator
  changes, and only answers the product module lists as changeable on a
  re-run; any other changed answer is refused with the reason and the
  documented procedure, if there is one (for Stewardship's public name,
  see [Stewardship](#stewardship)). With the same release it repairs: it
  re-checks the host and rewrites the release's host files from its
  verified image. A newer release is refused with the one upgrade path
  to use instead, `parishkit-PRODUCT-update --now --to X.Y.Z`
  ([HT-R-033](#host-state-and-locks)); the installer and the updater
  ship together (see [Order of work](#order-of-work)). An older release is refused (no
  downgrade); each product's own way back is in its module.
- **HT-R-014 Nothing is reset.** No run of the installer or the updater
  deletes or regenerates a product's data, keys, keyrings or identity
  (Stewardship's deployment UUID, emailed Family codes and links; Sync's
  keyring). There is no flag that does; removing an installation is a
  documented manual procedure in each product's guide.
  - *Test:* a re-run and a repair on a fake installed host leave every
    data, key and identity path untouched.
- **P-12, existing installs.** *Decided (2026-12-15, #3216):* the tools
  have no mode for taking over an installation made by hand. The one
  Stewardship installation made by hand moves to the updater by a
  one-off migration run by hand, and nothing for it is committed: no
  mode, no tests and no runbook text. It first runs the installer's
  generic, committed `--check` (HT-R-036) on the host, and goes on only
  if every platform check passes; the release the host runs must be in
  the [supported set](#supported-set). Its result is a host the updater
  accepts: one that passes HT-R-001's platform checks (the end date as
  P-2d says) and has a `state.json` naming the release that runs
  ([HT-R-033](#host-state-and-locks)).

## Releases

### The release record

`release.json` is a release asset, read as untrusted until verified (as
Sync's [R-OTH-6](../sync/host-tooling/spec.md#other-safety-requirements)
says). Each product keeps its own image fields (Sync's are in its
[deployment spec](../sync/deployment/spec.md#release-and-image);
Stewardship's name its application image and the PostgreSQL, Valkey and
Caddy images it pins, each by digest) and every product adds:

- `product` and `version`;
- `upgrade`, what the release needs to be installed:
  - `min_from_version`: the oldest running version it upgrades from
    unattended;
  - `schema_change`: whether its upgrade may change the database (the
    product's live check still decides);
  - `manual_prerequisites`: a list, empty for a release that installs
    unattended; each entry has an ID, its guide section, a kind (`input`,
    a value to supply, or `action`, an external action to confirm, such
    as a DNS change), a validation (a type and bounds, and optionally the
    product's `validate_prerequisite` hook), `secret` (true or false),
    and a phase: `before` (needed before the site goes down: the
    default, and strongly preferred) or `during` (possible only while
    the site is down: a last resort, which the release notes justify),
    with, for `during`, the step it waits at and its time limit
    ([Manual prerequisites](#manual-prerequisites)).

### Resolution

- **HT-R-015 The eligible release.** The updater reads the repository's
  GitHub Releases through the public API, with no token, and takes the
  newest release that has the product's tag prefix, is published (not a
  draft or prerelease), is not withdrawn, is not marked failed on this
  host (HT-R-032), is newer than the running one,
  is at least the deferral's age (from its publication time), and whose
  `min_from_version` the running version meets. When the newest release
  needs a newer running version, it installs the newest release that
  accepts the running one, and the next run goes on from there.
  - *Test:* a fixed release list with drafts, prereleases, withdrawn,
    failed, too-young and stepping releases resolves to the expected
    one.
- **HT-R-016 No downgrades.** Neither tool installs a release older than
  the running one, except the product's own rollback to the release it
  replaced.
- **HT-R-032 A failed release is not retried by itself.** When an
  update to a release fails after its barrier (rolled back, or left for
  a person), the updater records that release as failed on this host, in
  `state.json` and the status file (the release, the time, the step that
  failed and the outcome). No later run, in any window, tries that
  release again automatically; the updater resolves only releases newer
  than it, and none is eligible until one is published. A person's
  explicit retry (the host's `update --now`, see P-21) clears the mark. Meanwhile the portal's Home says "The update to X
  failed on DATE at STEP; automatic updates wait for a newer release or
  for an operator", the update log says the same at each check, and the
  failure's own notice (HT-R-026) is not repeated each window. A refusal
  before the barrier (busy, disk, a manual prerequisite) is not a
  failure, nor is a run abandoned with the release unchanged
  ([HT-R-035](#the-engine-and-its-hooks)); either is tried again as
  usual.
  - *Why:* without it a release that fails is still the newest eligible
    one, and every window would take the site down, take a pre-upgrade
    backup and fail again.
  - *Test:* after a failed update a resolution with no newer release
    finds nothing, a newer release is eligible, and `--now` clears the
    mark.
- **P-4, deferral.** *Decided (2026-12-14):* releases are installed only
  once at least N days old. *Decided (2026-12-15, #3216):* N is 2 days
  by default and the Administrator can set it from 0 to 30. With N = 0
  there is no age wait: a release installs at the first check inside
  the window after the updater sees it. An Administrator who wants
  releases as soon as possible sets N = 0, an hourly cadence and a wide
  window ([HT-R-029](#timer-and-policy)).
- **P-5, withdrawing a release.** *Decided (2026-12-15, #3216):* a bad
  release is withdrawn by marking its GitHub
  Release a prerelease, with the reason in its notes; updaters skip it,
  and its installer refuses to install it. A host running it moves to
  the next newer release once one is published, skipping the deferral;
  until then it stays on the withdrawn release (no downgrade,
  HT-R-016), and Home warns that the running release was withdrawn,
  with the reason. Whether immutable releases (P-23) still let a
  published release be marked a prerelease is to confirm in GitHub's
  immutable-releases documentation before they are turned on; if they
  do not, P-5 returns to the Administrator before immutable releases
  are turned on ([Order of work](#order-of-work) step 1). A host
  whose checks are off (P-21) learns of a withdrawal only from a
  hand-run `update --now`.
- **P-16, manual prerequisites.** *Decided (2026-12-14):* a major
  release or a long migration needs no manual go-ahead.
  *Decided (2026-12-15, #3216):* a release whose
  `manual_prerequisites` is not empty (operator input the updater cannot
  supply, such as Stewardship's users upgrade or a PostgreSQL major
  version) is not installed until they are supplied, with a notice
  naming the guide section to follow, which stays until then; later
  releases wait behind it.
  - **P-16b, supplying them.** *Decided (2026-12-15, #3230):* the
    engine collects them ([Manual prerequisites](#manual-prerequisites)):
    those needed before the site goes down through the portal ahead of
    the window, or at the terminal; those possible only while it is
    down by a pause in an interactive `update --now`. Each product only
    declares its prerequisites.

### Verification

*Decided (2026-12-15, #3216):* every download is verified, with
cryptographic and attestation checks that prove it is a genuine
ParishKit artifact, before anything installs or runs it. The rules
that do it, in the order a host meets them:

1. **The bootstrap script** arrives over HTTPS only; its own
   attestation can be checked before root runs it on
   [the cautious path](#the-one-command), which says what the one
   command trusts.
2. **The installer and cosign** are checked against the bootstrap's
   stamped sha256 values, and the installer's provenance against the
   exact release identity ([HT-R-008](#the-one-command)).
3. **`release.json`** is read as untrusted until the image it names is
   verified ([The release record](#the-release-record)).
4. **The images** are verified with cosign, then pulled and run by
   digest only (HT-R-017, below).
5. **The updater and Stewardship's host half** come out of that
   verified image ([HT-R-028](#timer-and-policy), P-11).

A failed check stops the run with nothing installed or run. The same
chain applies to the timer's runs and to a hand-run `update --now`.

- **HT-R-017 Verify, then run by digest.** Before anything is pulled to
  run, the image is verified with the pinned cosign (signature,
  provenance and SBOM) against the exact identity of the release's
  workflow on its exact tag and the OIDC issuer
  `https://token.actions.githubusercontent.com`, both stamped into the
  tool and never matched by a regular expression, then pulled and run
  by digest only, as
  [Sync's verification](../sync/deployment/spec.md#verification) says,
  with each product's workflow (`release.yml` for Stewardship,
  `sync-release.yml` for Sync). Paired service images are trusted only
  as the verified image or `release.json` names them, by digest.

## Host state and locks

- **HT-R-018 Fixed paths per product.** The tools' own files have fixed
  paths, named by the product (`PRODUCT` is `sync` or `stewardship`):

  | What | Path |
  |---|---|
  | State, records, hold, status | `/var/lib/parishkit-PRODUCT/` |
  | Host configuration and the update policy | `/etc/parishkit-PRODUCT/` |
  | Locks | `/run/parishkit-PRODUCT-install.lock`, `.intent`, `/run/parishkit-PRODUCT-command.lock` |
  | Server-wide update lock (every product) | `/run/parishkit-server.lock` |
  | Logs | `/var/log/parishkit/PRODUCT-install.log`, `/var/log/parishkit/PRODUCT-update.log` |

  Sync's existing paths already have this form. Every run that changes
  a product takes the server-wide lock first, before the product's own
  locks, so two products' tools never change one server at once (P-14).
- **HT-R-019 One protocol.** The installer and the updater change a
  host under one protocol, the one Sync's
  [Updater](../sync/deployment/spec.md#updater) gives as "the
  installer's protocol", over Sync's
  [state files](../sync/host-tooling/spec.md#state-files) and
  [locks](../sync/host-tooling/spec.md#locks), with the product's image
  fields in place of Sync's.
- **The start hold** is the product's: Sync's unit condition
  ([installer](../sync/deployment/spec.md#installer)); for Stewardship,
  services stopped by the change stay stopped across a reboot (its
  `unless-stopped` policy does not restart a stopped container) and the
  `changing` record refuses any other run.
- **HT-R-033 One upgrade path; recovery tools under the same locks.**
  *Decided (2026-12-15, #3216, P-24).* On a host with the tools'
  `state.json`, no tool may change the product while the installer or
  updater does, or leave `state.json` naming a release that does not
  run. A host without `state.json` (the local environment) is
  unchanged.
  - **P-24, one upgrade path.** *Decided (2026-12-15, #3216):* there is
    a single upgrade path, the updater's engine. It runs from the timer,
    or by hand as `parishkit-PRODUCT-update --now`, which installs the
    eligible release, or with `--to X.Y.Z`, which names the target (P-21
    says what a hand-run skips). Stewardship's separate scripted upgrade
    (`tools/stewardship-upgrade.sh`, run over ssh) retires once the
    updater ships; its host half stays, as the engine's first coarse
    `change` hook (P-11), and the local environment's `deploy` keeps
    running it in its local mode. The deployment runbook's manual
    upgrade procedure stays the current procedure until the updater
    ships; then it is removed and replaced by a pointer to
    `update --now`, with no copy kept as a reference: the engine's own
    documentation and the [hook contracts](#the-engine-and-its-hooks)
    are the reference. Its sections for manual prerequisites (such as
    the users upgrade) stay, as P-16's guide sections.
  - **Recovery tools.** Stewardship's scripted rollback and
    `pk-restore` are recovery tools, not upgrades. Each takes the
    server-wide lock and the intent and deployment locks of
    [HT-R-018](#host-state-and-locks) exclusively for its whole run
    (waiting bounded, then refusing with what holds them), refuses while
    a `changing` record exists, and on finishing writes `state.json`
    naming the release that now runs (which clears HT-R-032's mark when
    that release is not the failed one). The deployment runbook's
    rollback and restore sections gain these steps.
  - **Backstop.** Every updater run first compares the release
    `state.json` names with the image the product's running containers
    were created from; a difference with no `changing` record is a
    refusal, with a notice naming both and the installer re-run that
    records the running release.
  - *Test:* each recovery tool, on a fake managed host, waits for and
    then refuses held locks, refuses a `changing` record, and leaves
    `state.json` naming what runs; the updater refuses a `state.json`
    that names another release than the running one; an installer
    re-run with a newer release is refused, naming `update --now`.
- **P-13, paths and `PARISHKIT_ROOT`.** *Decided (2026-12-15,
  #3230):* the tools' own files keep the fixed paths above, as
  [Sync's departures](../sync/host-tooling/spec.md#departures-from-the-repositorys-conventions)
  require, while the Stewardship module records its runtime root
  (`/opt/parishkit` or `PARISHKIT_ROOT`) and YAML path in
  `state.json` and uses them from there.

## Disk budget

- **HT-R-020 Prune first.** Before it pulls, the updater prunes to the
  product's steady state (the running release's images, and whatever an
  unfinished change still needs), then checks free space for the new
  images and the product's pre-change copy; too little space is a
  refusal with a notice, before anything stops. So the disk peak during
  an update equals the steady state. It never prunes what an unfinished
  change or a held start needs. Sync's sizes and rules are in its
  [disk budget](../sync/deployment/spec.md#disk-budget).
- **HT-R-021 The installer's check.** The installer refuses a host with
  less free space, or less memory, than the product module's minimum;
  with another ParishKit product on the server (P-14), the minimums of
  both count.
- **P-15, Stewardship's images.** *Decided (2026-12-15, #3230):* after
  an update the host keeps the running release and the replaced one,
  plus one more (today four more), with the disk check before the
  pull.

## Maintenance barrier

- **HT-R-022 Not while busy.** *Decided (2026-12-14):* no update starts
  while the product is doing work an update would interrupt (for
  Stewardship a send, a task run or a message submission). The product's
  `busy` hook answers "busy" or "idle", with the reasons, from a one-off of
  the running image; busy defers the run.
- **HT-R-023 Block, check again, then stop writers.** Once idle, the
  product's barrier (`barrier_on`) first stops new work from starting. Then the busy
  check runs again: work can start between the first check and that
  point, and nothing else would see it. If the second check finds work
  in flight, or work that started after the first check, the barrier
  undoes what it did (`barrier_off`: restarts what it stopped, or
  leaves maintenance mode) and the run is deferred like a busy one, with nothing changed.
  Only when it is still idle does `quiesce` let any work in flight
  end (Sync's drain limit; Stewardship's stop grace) and stop whatever
  writes the product's data, so nothing writes it across the change.
  The product's `barrier_on` is the point where new work can no longer
  start: Sync's maintenance mode; for Stewardship, which has no in-app
  maintenance mode, once the scheduler has stopped and before the worker
  and mail-dispatch stop (see [Stewardship](#stewardship)).
  - *Test:* work that starts between the first check and the barrier
    is found by the second check, and the run is deferred with the
    product running as before.
- **HT-R-024 Down as briefly as today.** The public site is down only
  between that stop and the new release's health check, and shows the
  product's maintenance page meanwhile.

## Snapshots and rollback

- **HT-R-025 A copy before the change.** A change takes the product's
  pre-change copy of its data before anything changes it: Sync's
  database snapshot, Stewardship's required pre-upgrade backup with its
  off-host copy. Without it the change does not start, and the site goes
  back to running unchanged.
- **HT-R-026 Rollback is the product's.** After a failed health check the
  product's `rollback` hook decides: Sync restores its snapshot and the previous
  release automatically
  ([updater](../sync/deployment/spec.md#updater)); Stewardship follows
  [its rules](#stewardship), which never restore a database
  automatically. Every rollback, and every failure left for a person, is
  logged and notified.
- **HT-R-027 Health through HTTPS.** A change succeeds only when the new
  release answers through the host's own Caddy under the public HTTPS
  name, with the real certificate validated against the system's
  certificate authorities (never `-k`), plus the product's own checks.
  The check connects to this host, not to wherever the public name
  routes, so it works on a host behind NAT without hairpin routing:
  `curl --resolve NAME:443:127.0.0.1 https://NAME/PATH`, under Sync's
  [R-OTH-8](../sync/host-tooling/spec.md#other-safety-requirements)
  download rules. Each product's `health` hook names `PATH` and what
  counts as an answer: Sync its health endpoint through Caddy; Stewardship its origin
  page `/`, since its Caddy denies `/health/` publicly (as the
  deployment runbook's
  [first installation](../../guides/stewardship-deployment-runbook.md#first-installation)
  says), with `pk-stewardship health` run inside `web` as its own check.

## The engine and its hooks

*Decided (2026-12-15, #3230, the Administrator's direction):* the
products' installers and updaters share as much code as possible. The
engine is common; each product supplies hooks that customise what it
needs at each standard step.

- **HT-R-034 One engine.** The shared core owns the whole install and
  the whole update run: policy and timing, release resolution, the
  verification chain, locks, `state.json` and the `changing` record,
  the disk check, image pulls by digest, time limits, retries and
  failure marking, manual prerequisites, logging and status, and the
  order of the steps. A product's module is only its hook
  implementations and some static data (its packages, its host files,
  its release-record image fields); it never re-implements a stage.
  - *Test:* a fake product whose hooks record their calls sees them in
    the order below for an install, a re-run, an update, a deferred
    update, an abandoned one and a failed one, and no hook runs after
    one that ends the run.
- **HT-R-035 The hook contract.** Each hook has the contract its row in
  [Hooks](#hooks) gives, specified here once for every product:
  - **Inputs and outputs:** a hook gets the run's context (the answers
    or `state.json`, the running and target releases, the run ID, the
    product's paths) and returns ok with its outputs, or a refusal or
    failure with a plain reason, which the core logs and shows
    (HT-R-002, HT-R-030).
  - **Time limit:** *short* is 5 minutes, for a hook that changes
    nothing; *declared* is a limit the module sets beside the hook,
    above the step's worst case on a slow host. The core enforces it
    under [process safety](../process-safety/spec.md) and logs any kill
    with what, the limit and the time taken.
  - **Host changes:** a hook marked "no" only reads (it may run a
    one-off of the running image); one marked "yes" changes the host
    only under the core's locks and is safe to repeat after an
    interruption. No hook takes the core's locks, writes `state.json`
    or the `changing` record, prompts anyone (the core asks,
    HT-R-010) or logs except through the core.
  - **What a failure means,** one of four outcomes:
    - *refused:* nothing changed; not a failed release (HT-R-032);
      tried again at the next check;
    - *deferred:* as refused, retried every 15 minutes inside the
      window (P-6);
    - *abandoned:* the core undoes the barrier (`barrier_off`) and the
      product runs its release unchanged (HT-R-025); not a failed
      release; tried again in the next window;
    - *failed:* past the point of no return: the core calls `rollback`,
      marks the release failed (HT-R-032) and notifies (HT-R-026),
      CRITICAL when the site is left down.
  - **May be empty:** a hook marked "yes" may be left out, and the core
    goes on as if it returned ok with nothing; every other hook is
    required.
  - *Test:* for each hook, a fake that refuses, fails, overruns its
    limit or is left out gives the outcome its row names.

### The install sequence

1. **Check:** HT-R-001 to HT-R-005 and the other-product check (where
   `--check` stops, HT-R-036), then `host_checks`.
2. **Ask:** the core asks the `questions`, checks and saves the answers
   (HT-R-010 to HT-R-012). A re-run reads `running_release` and applies
   HT-R-013 first.
3. **Fetch:** verify and pull the `images` (HT-R-017).
4. **Set up:** the core installs the module's packages, opens the
   firewall (P-20), installs `tzdata` (P-6) and makes the accounts and
   directories (HT-R-018); then `setup`.
5. **Host files:** the core copies the module's host files, the updater
   and its timer out of the verified image (HT-R-028).
6. **Start:** `first_start`.
7. **Verify:** the HTTPS check (HT-R-027) at `health`'s path, and its
   own checks.
8. **Finish:** the core writes `state.json` and prints `handoff`'s
   lines.

### A run

Each update run is one pass through these stages, each logged (see
[Logging and status](#logging-and-status)):

1. **Check:** the core reads the policy, decides whether it is time,
   and resolves the eligible release ([Resolution](#resolution)).
2. **Decide:** nothing to do, refused (a manual prerequisite not yet
   supplied, P-16, or `preflight`), deferred (outside the window,
   held) or go.
3. **Prepare, with the site up:** the core takes the locks, checks
   there is no unfinished change, compares `state.json` with
   `running_release` (HT-R-033), runs `prune` and checks the disk
   against `disk_needs` (HT-R-020), verifies and pulls the `images`,
   and checks each prerequisite's answer again
   ([Manual prerequisites](#manual-prerequisites)).
4. **Gate and barrier** ([HT-R-022, HT-R-023](#maintenance-barrier)):
   `busy`, `barrier_on`, `busy` again (busy: `barrier_off`, deferred),
   then `quiesce`.
5. **Pre-change copy** (HT-R-025): `backup`.
6. **Change:** the core writes the `changing` record, then `change`; a
   `during` prerequisite pauses the run at the stage it declares.
7. **Start and verify:** `start`, the HTTPS check (HT-R-027) at
   `health`'s path with its own checks, then `resume`.
8. **Finish or fail:** the core records the new release under
   [HT-R-019's protocol](#host-state-and-locks); or `rollback`, and the
   release is marked failed (HT-R-032).
9. **Report:** the outcome to the log and the status file, and
   `notify`.

*Decided (2026-12-14):* the fail-forward policy, the pre-upgrade backup
and the busy check apply to every release, a major one included.

### Hooks

| Hook | Inputs → outputs | Changes the host | Limit | A failure | May be empty |
|---|---|---|---|---|---|
| `host_checks` | → pass, or refusals in HT-R-002's form | no | short | refused | yes |
| `questions` | saved answers → each question with its default, check, whether secret and whether a re-run may change it | no | short | refused | no |
| `setup` | answers → the product's host pieces in place, data kept (HT-R-014) | yes | declared | the install stops with nothing started; a re-run goes on | no |
| `first_start` | answers, release → the release running (on a repair, again) | yes | declared | the install stops; a re-run finishes it | no |
| `handoff` | → lines to print: where to sign in, what to keep off the host | no | short | logged only | yes |
| `running_release` | → the release the running containers were created from | no | short | refused | no |
| `images` | the verified release record → the digests to verify and pull | no | short | refused | no |
| `health` | → the path and answer HT-R-027 checks, and the product's own checks' results | no | short | install: stops; update: failed | no |
| `preflight` | target release → go, or refused with reasons | no | short | refused | yes |
| `validate_prerequisite` | prerequisite ID, answer → valid, or why not | no | short | refused | yes (type and bounds only) |
| `prune` | running and target releases → the images to keep; removes only the product's disposable data | yes | declared | refused | yes (keeps the running release's images) |
| `disk_needs` | target release → space for its images and the pre-change copy | no | short | refused | no |
| `busy` | → idle, or busy with reasons; no answer counts as busy | no | short | deferred | no |
| `barrier_on` | → new work blocked, undoably | yes | declared | `barrier_off`, deferred | no |
| `barrier_off` | → work allowed again, as before the barrier | yes | declared | failed, left for a person | no |
| `quiesce` | → work in flight ended, writers stopped | yes | declared (the drain or stop grace) | abandoned | yes |
| `backup` | → the pre-change copy and where it is | yes | declared | abandoned | no |
| `change` | target release, the copy → the new release in place; how far it got | yes | declared | failed | no |
| `start` | → the new release serving its health check, with no background work | yes | declared | failed | yes |
| `resume` | → the barrier lifted on the new release | yes | declared | failed | yes |
| `rollback` | the failure, `change`'s report → rolled back, or left for a person | yes | declared | left for a person | yes (left for a person) |
| `notify` | outcome → the product's own notices, beyond the status file | no | short | logged only | yes |

### Manual prerequisites

*Decided (2026-12-15, #3230, P-16b).* A release declares its manual
prerequisites in its record ([The release record](#the-release-record));
the engine collects them, and each product only declares its own.

- **HT-R-037 Asked before the site goes down.** For a release's
  `before` prerequisites, the portal shows the waiting release on Home
  with a form, to the Administrator only. It checks each answer (type
  and bounds, then `validate_prerequisite`) and stores it: a secret
  only through the product's existing credential sealing, never in the
  policy file, the answers file, the update log or the status file;
  other answers and confirmations in a bounded answers file beside the
  policy file, read as P-9 says. Once every `before` prerequisite is
  answered and checked, the release is eligible at the next window like
  any other, and P-16's notice goes. The engine checks each answer again
  on the host before the barrier (stage 3), so the downtime never starts
  with a bad answer; a bad one is a refusal, with nothing changed.
  - **When the portal cannot ask** (it or its database is down, or a
    prerequisite cannot be collected in a browser): `update --now` at a
    terminal asks for each one as the installer asks (HT-R-010,
    HT-R-011); without a terminal it reads `--answers FILE`, the
    installer's saved-answers form (HT-R-012), a secret naming a file to
    read. A missing or bad answer stops it before the barrier, with
    nothing changed.
- **HT-R-038 Confirmed during the downtime.** A `during` prerequisite
  is possible only while the site is down. The timer never starts a
  release that has one; only an interactive `update --now` does. At
  the stage it declares, the engine's pause holds the run with the
  maintenance page up and shows at the terminal what it waits for,
  until the operator confirms it there or with
  `parishkit-PRODUCT-update --confirm ID` from another shell, within the
  prerequisite's time limit. A timeout fails the step, and the usual
  failure rules apply (HT-R-026; for Stewardship, P-7's fail forward).
  The portal is down by then, so it cannot ask.
- **Logged.** Each pause, answer (never a secret's value),
  confirmation and timeout is logged (HT-R-030) and shown in the status
  file (HT-R-031).
- *Test:* a release with an unanswered `before` prerequisite is not
  eligible, and once answered installs at the next window; a bad answer
  on the host refuses before the barrier; `--now` without a terminal
  and with an answer missing stops with nothing changed; the timer
  never starts a `during` release; a pause ends on `--confirm` and
  fails at its limit; no secret's value is in any file the engine
  writes.

## The updater

### Timer and policy

- **HT-R-028 A host timer, not the portal.** The updater runs from a
  systemd timer as root, from a zipapp each release installs out of its
  verified image (as Sync's host command is). The web application never
  gets the container socket or any way to start a change.
- **HT-R-029 The policy.** *Decided (2026-12-14):* updates are on by
  default and daily for a new install; the Administrator chooses the
  cadence or turns automatic updates off (two settings since
  2026-12-15, P-21); during a live campaign the Administrator chooses
  whether to hold updates, and the default is to keep updating. The
  policy holds:
  - `check`, "Check for new releases" (on by default);
  - `install`, "Install updates automatically" (on by default), and
    its cadence (`hourly`, `daily` by default, or `weekly`);
  - the window's start and end times, and the weekday for weekly;
  - `deferral_days` (see P-4);
  - for Stewardship, `campaign_hold`.
  The window applies to every cadence: an hourly cadence checks each
  hour inside the window, and a window may span the whole day. A change
  starts only inside the window and, once started, finishes past its
  end. `campaign_hold`
  applies whenever it is on, whether or not a campaign is live: neither
  the updater nor the portal judges "live" for it. The Administrator
  turns it on for a campaign and off afterwards in the portal's
  settings, and Home shows it while it is on.
- **The timer** fires every 15 minutes; the updater decides from the
  policy whether it is time, so a policy change needs no new unit. A
  host that is off through a window waits for the next one.
- **Jitter.** Each host checks at an offset derived from its install
  ID, within the first half of the window (for an hourly cadence, of
  each hour), so installations do not all pull at once and a deferred
  run has time to retry.
- **P-6, window and retries.** *Decided (2026-12-15, #3216):* the
  default window is 02:00 to 05:00 daily, stored
  as local times with the IANA time zone of the Administrator who set it
  (and shown in each viewer's browser time, per
  [UI-R-018](../ui-conventions/spec.md#controls-and-saving)); a busy product is
  retried every 15 minutes inside the window, then the next window; the
  run also waits for a scheduled backup to finish. A named zone needs
  the system's time-zone database, which the standard library's
  `zoneinfo` reads (no Python package may supply it), so the installer
  installs the distribution's `tzdata` package; a zone that cannot be
  loaded is a damaged policy (the last good copy, or the default window
  in UTC, is used) and Home names the zone. So the window does not move
  at daylight-saving changes.
- **P-9, where the policy lives.** *Decided (2026-12-15, #3230):* each
  portal's settings (Stewardship: an
  Administrator-only System settings section; Sync: its Settings) write a
  small, non-secret policy file through a directory mounted into the
  container; the updater reads it as untrusted and bounded, and uses its
  last good copy, or the default, when it cannot. Since the container's
  user can write there and root reads it, root reads it as Sync's
  [R-OTH-11](../sync/host-tooling/spec.md#other-safety-requirements)
  and
  [R-DUR-3](../sync/host-tooling/spec.md#durability-and-power-cuts)
  require: only a regular file of its one fixed name, opened without
  following a link, from a directory whose owner (the product's
  account) and mode (not writable by group or others) it checks first,
  read up to a small size limit, with an empty or cut-short file
  counted as damaged, never as "no policy". The file chooses when,
  never what: verification does not depend on it.
- **P-17, campaign hold.** *Decided (2026-12-15, #3216):* when the
  Administrator turns the hold on, it holds every release, security
  fixes included, for as long as it is on, and Home says so.
- **P-21, checking, installing and the hand-run update.** *Decided
  (2026-12-15, #3216):* two separate settings.
  - **Check for new releases** (on or off). Off, the updater makes no
    scheduled contact with GitHub, so it learns of neither a new nor a
    withdrawn release (P-5), and Home says checks are off.
  - **Install updates automatically** (on or off, with the cadence),
    which applies only while checking is on. With checking on and
    installing off, the updater checks once a day, at the first check
    inside the window, and reports an available release on Home and in
    the log, installing nothing.
  - **`parishkit-PRODUCT-update --now`,** run by hand on the host, is an
    explicit operator action and the one hand-run upgrade path
    ([HT-R-033](#host-state-and-locks)). It contacts GitHub even when
    checking is off; installs the eligible release, or the release
    `--to X.Y.Z` names (which must still be published, not withdrawn,
    newer than the running one and accept it as `min_from_version`
    says); and is the explicit retry of a release marked failed
    (HT-R-032). It skips the window, the deferral, the cadence and the
    campaign hold, and logs each skip. It skips no safety check: the
    verification chain ([Verification](#verification)), the disk check,
    the busy check and the barrier, the pre-upgrade backup and
    Stewardship's off-site precondition (P-8) all apply. It supplies a
    release's manual prerequisites, never skips them: it asks for any
    not yet answered, and it alone, run interactively, installs a
    release with a `during` prerequisite
    ([Manual prerequisites](#manual-prerequisites), P-16b).

### Logging and status

*Decided (2026-12-14, #3216):* every check and its result (a new update,
or none), the start, each step, the finish, and any refusal, failure or
rollback is logged; failures also reach the Administrator's usual
notices.

- **HT-R-030 The update log.** Each event is one JSON line in the
  product's update log and in the journal: the UTC time, product, run
  ID, event, step, outcome, releases from and to, and a plain message.
  Every time limit that ends a step logs what, the limit and the time
  taken. No secret is ever logged. The tool rotates its own log (a size
  cap, a few kept files).
- **HT-R-031 The status file.** The updater keeps
  `/var/lib/parishkit-PRODUCT/update-status.json`, readable by the
  product's account: the running release, the last check and its
  result, the last update and its outcome, the release waiting (and
  why), the next window, and whether the site is held for a person.
- **P-10, how the portals show it.** *Decided (2026-12-15, #3230):* the
  portal reads the status file and the update
  log's new lines into its logs (Stewardship: a new "Updates" category
  in System logs; Sync: its logs), a Home line (last check, last update,
  installed version) and its alerts, CRITICAL when a failure leaves the
  site down. The updater needs no database login, so it logs even with
  the database down; entries reach the portal when its worker runs.
- **The install log** keeps the same JSON-line form, at the path above.

## Product modules

Each module lists only its hook implementations
([Hooks](#hooks)); the steps themselves are the product's, in its own
specs.

### Stewardship

Stewardship's steps are in its
[operations spec](../stewardship/operations/spec.md#startup-and-upgrades)
and its [deployment runbook](../../guides/stewardship-deployment-runbook.md);
its hooks run them.

Install hooks:

- **`host_checks`:** its memory and disk minimums, measured in its
  installer PR, and TCP 80 and 443 free.
- **`questions`:** the public DNS name (an A record to this host and no
  AAAA record, as
  [production ingress](../stewardship/operations/spec.md#production-ingress-and-tls)
  requires), the initial Administrator's Google address, the
  operational alert recipients, the Google OAuth client JSON and the
  backup public key (P-19).
- **`setup`:** Docker Engine and Compose at the required version floor
  (P-1's Docker adapter); the one-shot networks' `INPUT` drop unit
  ([the host's INPUT drop](../../guides/stewardship-backup-runbook.md#the-hosts-input-drop),
  which Production requires from the contract release on; on the RHEL
  family, where `iptables` is deprecated in favour of nftables, the
  rule's form is to confirm on a real RHEL 10 image in the
  platform-layer PR); the deployment UUID and the Compose project name;
  the deployment YAML; the credential files with their owner and mode;
  the backup and uploader cron lines (P-8).
- **`first_start`:** the first deployment's order
  ([startup and upgrades](../stewardship/operations/spec.md#startup-and-upgrades)).
- **`health`:** the origin page `/`, with `pk-stewardship health` run
  inside `web` as its own check (HT-R-027 says why).
- **`handoff`:** the Admin sign-in URL, and what to keep off the host
  (the YAML, the UUID, beside the backup private key). The rest stays
  in the setup wizard.
- **What a re-run may change.** The alert recipients, the OAuth client
  JSON (whose redirect URIs must name the same public origin), and the
  initial Administrator's address only until the setup wizard has run.
  The backup public key changes only by the backup runbook's
  [Replacing the key](../../guides/stewardship-backup-runbook.md#replacing-the-key),
  which the refusal names. The deployment UUID and the Compose project
  never change (HT-R-014).
- **The public name.** Emailed Family links carry the public origin,
  and the Google OAuth client's redirect URIs name it, so changing it
  breaks links already sent and every sign-in. A re-run refuses a
  changed public name once any Family mail has been sent (asked of the
  running release, read-only; an answer that cannot be had counts as
  sent), saying why; before the first Family mail it may change, and the
  refusal or confirmation names the OAuth redirect URIs to update.
  Moving an installation that has sent Family mail to another name is a
  documented manual procedure in the deployment runbook, never an
  installer answer.
  - *Test:* a re-run with a new name is refused on a fake host whose
    running release reports Family mail sent, and when the question
    fails; it goes on when none was sent.
- **P-19, the backup key.** *Decided (2026-12-15, #3216):* the
  installer accepts an existing public key only; without one, it
  prints the steps for making the pair on a separate computer
  ([making the pair](../../guides/stewardship-backup-runbook.md#making-the-pair))
  and stops at that question, to be run again.

Update hooks, which together run the
[production upgrade](../stewardship/operations/spec.md#production-upgrades),
from the timer or by hand with `update --now`
([HT-R-033](#host-state-and-locks)):

- **`preflight`:** on Production, P-8's off-site precondition.
- **`running_release`:** the image `web`'s container was created from.
- **`images`:** the application image and the PostgreSQL, Valkey and
  Caddy images it pins, each by digest.
- **`prune`:** P-15's keep list. **`disk_needs`:** the new images and
  the pre-upgrade backup.
- **`busy`:** *Decided (2026-12-14):* busy while a Family send, a task
  run or a message submission is in flight (what `predeploy-check.sh`
  checks today).
  - **P-22, active Families.** *Decided (2026-12-15, #3216):* Families
    active in the last 15 minutes are logged but do not make it busy.
- **`barrier_on` and `barrier_off`:** stop and start the scheduler, the
  point where no scheduled send or task can start
  ([HT-R-023](#maintenance-barrier)). `web` keeps serving until
  `change`, so a task an Administrator queues between the second busy
  check and the worker's stop can still start; `quiesce`'s stop grace
  (up to 30 minutes) lets it finish, and the hook logs any task or send
  the stop ended before it finished (how the worker reports such a task
  is to confirm in the module PR).
- **`quiesce`:** stops the worker, mail-dispatch and the other
  background services, with their stop grace.
- **`backup`:** the required pre-upgrade backup and its off-host copy,
  then the off-site copy lock (#235), held to the end of the change.
- **`change`:** stops `web` (Caddy serves the maintenance page),
  retargets the images, runs the migrations and refreshes the static
  files.
- **`start`:** `web` and Caddy. **`resume`:** the background services,
  only after the HTTPS check (P-7).
- **`rollback`:** P-7's rules, below. **`notify`:** empty; the portal
  reads the status file and the log (P-10).
- **P-8, off-site copies.** *Decided (2026-12-15, #3216):* `setup`
  adds the backup and uploader cron lines
  ([nightly backup](../../guides/stewardship-backup-runbook.md#the-nightly-backup),
  [off-site copies](../../guides/stewardship-backup-runbook.md#off-site-copies-to-google-drive)),
  and automatic updates on Production need the off-site uploader
  configured, since the production upgrade already abandons without an
  off-host copy; until then the updater reports available releases
  only. So a new install, though its policy is on and daily as decided,
  installs no update by itself until its off-site copies to Google
  Drive are configured (backup runbook), and Home says "Automatic
  updates wait for off-site backup copies" until they are.
- **Fail forward.** *Decided (Stewardship's existing fail-forward
  policy, in its operations spec and the deployment runbook's
  [Rollback](../../guides/stewardship-deployment-runbook.md#rollback),
  reaffirmed by the Administrator for every release on 2026-12-14,
  #3214):* a problem is fixed in a new release; only a catastrophic
  failure restores the pre-upgrade backup and the previous release, and
  that is done by a person.
- **P-7, failures.** *Decided (2026-12-15, #3216):* the
  updater never restores the database: the backup is sealed to a
  private key kept off the host. A refusal before anything stops leaves
  the site untouched. After `web` stops, `rollback` moves the
  application back to the replaced release automatically only when all
  of these hold: no migration of the new release started (not only
  "none finished": one that started and failed counts); none of the new
  release's background services that send mail or run tasks (worker,
  scheduler, mail-dispatch) ever started, so no Family code or link was
  emailed by it and none of its tasks wrote data the older code could
  misread; and the previous image's upgrade check allows it. Otherwise
  it fails forward: the site stays behind (or goes back behind) Caddy's
  maintenance page, and a CRITICAL notice goes out for a person. To
  keep that first case as wide as it safely can, `start` brings up only
  `web` and Caddy, and `resume` starts the background services after
  the HTTPS check. Today's host half starts them all before its final
  checks, so while it runs as P-11's coarse hook, every failure in
  those checks fails forward.
- **Codes and links unchanged.** No install re-run, repair or update
  regenerates a keyring, the Family-code key or a handoff key, or
  changes a Family code or link already emailed (Stewardship's
  `bootstrap --phase prepare` command never overwrites an existing
  keyring); forward migrations only, under the
  [post-launch schema policy](../stewardship/operations/spec.md#post-launch-schema-policy).

**P-11, the upgrade engine.** *Decided (2026-12-15, #3230; it follows
from P-24's single upgrade path, and is applied under the common
engine):* the shared engine runs every Stewardship update, and the
existing host half (`tools/stewardship-upgrade-host.sh`), shipped inside
the signed image, is the first implementation of its change, not a
second path. In the first phase it fills one coarse hook, `change`, run
as one supervised child with its own limit, from the timer and for
`update --now` alike. It covers the stages `quiesce`, `backup`,
`change`, `start`, `health` and `resume`, which Stewardship leaves
empty meanwhile; the core runs every stage around it with the hooks
written in Python from the start (`preflight`, `running_release`,
`images`, `prune`, `disk_needs`, `busy`, `barrier_on`, `barrier_off`,
`rollback`). Its last line reports how far it got (its phase, whether a
migration started, whether a background service started): an
abandonment that its own failure handling undid before `web` stopped is
*abandoned*, anything later *failed*. Before it runs unattended, its
public-origin probe gains HT-R-027's `--resolve` to the local Caddy,
since today it reaches the public name through DNS. Each duty the core
owns is done once, by one side:

| Duty | Today (host half, or the scripted upgrade) | First phase |
|---|---|---|
| Locks and host state | the off-site copy lock (#235) only | the core takes the server-wide, intent and deployment locks and writes `changing` (before the child starts, removed again when it reports an abandonment) and `state.json` around the child; the host half keeps the copy lock, Stewardship's interlock with its uploader |
| Image pulls | pulls the application image by digest and fetches the service images, with no signature check | the core verifies and pulls all of them (HT-R-017) first; the host half skips its pulls, as its local mode skips the application's, and only checks each digest is present |
| Busy check | the operator runs `predeploy-check.sh` by hand | the core, twice, through `busy` |
| Barrier | step 1 stops every background service at once | the core's `barrier_on` stops the scheduler before the second busy check (`barrier_off` starts it again); the host half stops the rest, and its abandon path restarts only what it stopped |
| Maintenance page | Caddy serves it once step 2 stops `web` | unchanged, in the host half |
| Pre-upgrade backup and off-site copy | step 1, abandoning without them | unchanged, in the host half; the core's `preflight` checks only that the uploader is configured (P-8) |
| Health and origin probe | step 6's checks, the origin through DNS | the host half, the origin through `--resolve`; the core does not repeat the HTTPS check and takes the child's result as `health` |
| Rollback | a separate run of the scripted rollback | `rollback` runs the host half in its rollback mode, only when the child's report shows P-7's conditions hold; otherwise it fails forward |
| Prune | the laptop half runs `stewardship-prune-images.sh` after the upgrade | the core prunes before the pull with `prune`'s keep list (HT-R-020, P-15); the updater does not run that script |
| Logging | its own transcript, `/var/log/stewardship-upgrade-TIME.log` | kept; the core logs the run's events (HT-R-030), the child's start, end, outcome and limit among them, and names the transcript without copying it |

Porting splits the coarse hook into the fine ones, in Python, one stage
at a time, each moving its row out of the host half; it is not a second
engine. The host half retires once the coarse hook is empty and parity
is shown.

### Sync

Sync's steps are in its [deployment spec](../sync/deployment/spec.md):
Podman and its quadlets, the credential keyring, Caddy, the SQLite
snapshot with automatic restore, the in-app maintenance mode, `migrate`
and config upgrades, and the host command. Under the shared engine its
hooks are: `setup`, the data volume, the keyring (`create-key`), the
swapfile and `multipathd`; `first_start`, `migrate`, `collectstatic`
and the quadlets; `health`, its health endpoint through Caddy, failing
on a failed config upgrade; `handoff`, the one-time setup URL and token;
`barrier_on`, maintenance mode; `quiesce`, the drain limit, the start
hold and stopping the old pair; `backup`, the SQLite snapshot;
`change`, `migrate` and the release's host files; `start`, the new pair
in maintenance mode; `resume`, leaving maintenance mode; `rollback`,
the snapshot and the previous release, automatically; `prune`, the
previous snapshot. Sync's work is paused; when it resumes, its
remaining installer slices and its updater
([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) are
built as these hooks, its other hooks (`busy` among them) are settled
then, and its platform check (Ubuntu 24.04 only today) becomes the
[supported set](#supported-set).

## Order of work

*Decided (2026-12-14, #3216):* this spec, reviewed; then the shared
installer with Stewardship as its first user; then the shared updater;
Sync adopts both when its work resumes. The Administrator decides timing
on the board. The slices this draft proposes:

1. Stewardship's release workflow: signatures, attestations in the
   registry and `release.json`. (Draft-then-publish is done for both
   products, #3241, so P-23's immutable releases can then be turned on.)
2. Move `src/parishkit/sync/host/` to a product-neutral package (for
   example `parishkit.hosttools`) with a product descriptor and the
   engine's hook interface ([Hooks](#hooks)), after Sync's open slice
   ([#2992](https://github.com/epiphany40223/parishkit/pull/2992))
   lands; the product-neutral sections of Sync's host-tooling spec move
   here with it.
3. The distribution layer and the platform checks, with `--check`
   (HT-R-036), P-14's other-product check, server-wide lock and
   combined memory and disk check, and P-2b's permissive-mode test on a
   real RHEL-family VM.
4. Questions and saved answers.
5. The runtime interface and its Docker adapter.
6. Stewardship's installer hooks, then the bootstrap and its release
   assets (with the bootstrap's own checksum and attestation). The
   deployment runbook gains a procedure for moving an installation to
   another public name.
7. The periodic installer job.
8. The update run with `update --now` and manual prerequisites,
   Stewardship's update hooks (the scheduler stop and second busy
   check, and the host half as the coarse `change` hook with its origin
   probe through the local Caddy, P-11), and its portal pages. With it,
   the scripted rollback and `pk-restore` gain HT-R-033's locks and
   `state.json` update, the deployment runbook's manual upgrade
   procedure is replaced by a pointer to `update --now` (P-24), and the
   scripted upgrade retires. The one existing installation then moves
   to the updater by P-12's one-off migration, outside the repository.
9. The Python port of Stewardship's host half, splitting the coarse
   hook into the fine ones (P-11).
10. Sync on the shared core.

Steps 6 to 8 are built in that order, but the installer and the updater
ship in the same release: no release has an installer that refuses
upgrades (HT-R-013) without an updater to name. Until that release, the
existing scripted upgrade (and the release kits) remain the upgrade
path, and no host has a `state.json`.

## Decisions

Every P-item, each decided by the Administrator on 2026-12-15 (on #3216
and this spec's pull request, #3230). The numbers follow the #3216
inventory; P-18 to P-24 were new in this draft. "Changed" marks a
decision that differs from the draft's proposal; the section holds the
decision as made.

| Item | Status | Decision | Section |
|---|---|---|---|
| P-1 | Decided | Each product keeps its container runtime, behind one interface; Stewardship moves to Podman later (#3231) | [Supported set](#supported-set) |
| P-2a | Decided | Ubuntu 24.04 and 26.04, Debian 13, RHEL, Rocky and Alma 10; not Ubuntu 22.04 or Debian 12 | [Supported set](#supported-set) |
| P-2b | Decided, conditionally, changed | SELinux permissive allowed with a warning unless testing shows it causes problems, then refused | [Checks and refusals](#checks-and-refusals) |
| P-2c | Decided | Post-quantum check reads `ssh -Q kex` and `sshd -T` | [Checks and refusals](#checks-and-refusals) |
| P-2d | Decided | Updater and installer re-runs keep serving an installed EOL host, and warn | [Checks and refusals](#checks-and-refusals) |
| P-2e | Decided, changed | Weekly periodic installer job, run only when something it tests changed since its last success (a skip is logged); a VM per family | [Periodic installer tests](#periodic-installer-tests) |
| P-2f | Decided | AppArmor stays on as shipped; a host with it off is accepted | [Supported set](#supported-set) |
| P-3 | Decided | Pinned bootstrap that checks the host, then the installer's sha256 and attestation; supersedes the ban in Sync's Delivery | [The one command](#the-one-command) |
| P-4 | Decided | Deferral 2 days by default, 0 to 30; 0 means no age wait | [Resolution](#resolution) |
| P-5 | Decided | Withdraw a release by marking it a prerelease; hosts on it move to the next newer release | [Resolution](#resolution) |
| P-6 | Decided | Window 02:00 to 05:00 in a named time zone (`tzdata` installed); retry every 15 minutes | [Timer and policy](#timer-and-policy) |
| P-7 | Decided | Stewardship: no database restore; application rollback only if no migration started and no background service of the new release started | [Stewardship](#stewardship) |
| P-8 | Decided | Off-site uploader required for automatic updates on Production (a new install waits for it) | [Stewardship](#stewardship) |
| P-9 | Decided | Policy in portal settings, as a non-secret file | [Timer and policy](#timer-and-policy) |
| P-10 | Decided | JSON-line log and status file, read by the portal | [Logging and status](#logging-and-status) |
| P-11 | Decided | The existing bash host half is the common engine's first coarse `change` hook for Stewardship, split into fine hooks in Python later (follows from P-24) | [Stewardship](#stewardship) |
| P-12 | Decided, changed | No mode for installs made by hand; the one existing install gets a one-off, uncommitted migration | [Re-runs](#re-runs) |
| P-13 | Decided | Fixed paths for the tools; Stewardship's root in `state.json` | [Host state and locks](#host-state-and-locks) |
| P-14 | Decided, changed | One product per server advised; another product warns; sharing only with both on Podman, behind one front door (#3232); groundwork built in | [Supported set](#supported-set) |
| P-15 | Decided | Keep one extra Stewardship image (today four) | [Disk budget](#disk-budget) |
| P-16 | Decided | A release with manual prerequisites waits, with a notice, until they are supplied; later releases wait behind it | [Resolution](#resolution) |
| P-16b | Decided | Prerequisites declared in the release record (kind, validation, secret, phase); `before` ones asked in the portal or at the terminal, checked again before the barrier; `during` ones only by an interactive `update --now`, with a pause | [Manual prerequisites](#manual-prerequisites) |
| P-17 | Decided | Campaign hold holds security fixes too | [Timer and policy](#timer-and-policy) |
| P-18 | Decided | End of life is the vendor's free support end | [Supported set](#supported-set) |
| P-19 | Decided | Backup key: existing public key, with printed steps to make one | [Stewardship](#stewardship) |
| P-20 | Decided | Open 80 and 443 in an active firewall; never turn one on | [Distribution layer](#distribution-layer) |
| P-21 | Decided, changed | Two settings, "Check for new releases" and "Install updates automatically"; `update --now` checks even when checks are off and skips the window, deferral, cadence and hold, never a safety check | [Timer and policy](#timer-and-policy) |
| P-22 | Decided | Recently active Families do not defer an update | [Stewardship](#stewardship) |
| P-23 | Decided | Turn on GitHub's immutable releases once both workflows publish from drafts (joint with Sync) | [The one command](#the-one-command) |
| P-24 | Decided, changed | One upgrade path, the updater's engine (`update --now` by hand); the scripted upgrade retires; rollback and `pk-restore` take the same locks and update `state.json` | [Host state and locks](#host-state-and-locks) |

## Rejected approaches

- **Two installers or two updaters,** one per product: rejected by the
  Administrator (2026-12-14, #3216).
- **A shared core of helpers under each product's own run,** each
  product ordering and re-implementing the stages: replaced by one
  engine with product hooks (the Administrator's direction,
  2026-12-15, #3230).
- **An unattended database restore for Stewardship:** it would need the
  backup private key on the host, which the backup design keeps off it,
  and could lose Family submissions or repeat mail.
- **A bootstrap that follows `main` or "latest":** what runs would not be
  a release anyone verified.
- **Watchtower-style updaters, the container socket in the web app,
  deploying by tag:** as
  [Sync's deployment spec](../sync/deployment/spec.md#rejected-approaches)
  says.

By P-item, the alternatives the Administrator did not take on
2026-12-15 (on #3216 and #3230):

- **P-1:** converging now, on Podman (a large change to Stewardship's
  production topology before the second parish's campaign; #3231 does
  it afterwards) or on Docker (reversing Sync's
  [recorded rejection](../sync/deployment/spec.md#rejected-approaches)).
- **P-2a:** lowering the tools to Python 3.10 to add Ubuntu 22.04 and
  Debian 12.
- **P-2b:** refusing permissive mode outright (the draft's proposal),
  kept only as the outcome if testing shows a problem.
- **P-2c:** `ssh -Q kex` alone, which misses a crypto policy or
  `KexAlgorithms` line that removes what the binary supports.
- **P-2d:** refusing an installed host past its end date, freezing it
  without fixes.
- **P-2e:** a nightly job, at more runner cost; and a weekly job that
  runs even when nothing it tests has changed.
- **P-2f:** requiring AppArmor, refusing a host where it was turned off.
- **P-3:** a bootstrap that checks the installer only against its
  stamped sha256, with no cosign step.
- **P-4:** a fixed deferral that the Administrator cannot change.
- **P-5:** a `withdrawn.json` asset, which immutable releases would stop
  working.
- **P-6:** a window stored in UTC, which moves by an hour at each
  daylight-saving change.
- **P-7:** never rolling back automatically, leaving the site for a
  person after any failure past the stop.
- **P-8:** leaving the backup and uploader cron lines to the backup
  runbook.
- **P-9:** a localhost endpoint the updater asks, which needs its own
  authentication.
- **P-10:** the updater writing into the product's database, which
  needs a database login on the host side.
- **P-11:** porting the host half to Python before the first automatic
  update.
- **P-12:** an installer mode that takes over installations made by
  hand, and keeping the scripted upgrade for existing installs: only one
  such installation exists, so a committed mode with its tests and
  runbook text would cost more than a one-off migration.
- **P-13:** rooting the tools' own files under `PARISHKIT_ROOT`, giving
  up the fixed layout.
- **P-14:** refusing a second product on a server (the draft's
  proposal); Docker Stewardship beside Podman Sync, since Docker's
  firewall chains can break Podman's networking; and, for the shared
  front door, path prefixes and other ports
  ([#3232](https://github.com/epiphany40223/parishkit/issues/3232) gives
  why).
- **P-15:** keeping four previous Stewardship images, at a larger and
  less predictable disk peak.
- **P-16:** skipping such a release silently and installing the next
  one.
- **P-16b:** asking during the downtime through the maintenance page,
  which is static and must stay so; and storing secret answers in the
  policy file or the answers file.
- **P-17:** letting releases marked as security fixes through the hold.
- **P-18:** counting the vendors' paid or extended support phases.
- **P-19:** generating the backup key pair on the host, which puts the
  private key where the backup design keeps it off.
- **P-20:** turning on the distribution's firewall allowing only 22, 80
  and 443, at the risk of locking out an ssh port that is not 22.
- **P-21:** one cadence setting whose `never` still checks daily (the
  draft's proposal); and a `never` that leaves only the installer to
  upgrade.
- **P-22:** deferring while any Family was active in the last 15
  minutes.
- **P-23:** leaving immutable releases off, keeping "never replaced" a
  process rule.
- **P-24:** keeping Stewardship's scripted upgrade as a second upgrade
  path beside the updater, under the same locks (the draft's proposal):
  two paths would be maintained, tested and kept in step separately.

## Changing this spec

- **Approval.** A rule is added, changed or retired only with the
  Administrator's approval, recorded on the rule with its date and
  issue. When the Administrator decides a proposed item, its
  **Proposed** marker becomes *Decided* with the date, and the rejected
  alternative moves to [Rejected approaches](#rejected-approaches).
- **Tests move with rules.** A changed rule updates the tests that
  enforce it in the same pull request; a test that enforces a rule cites
  its ID in its docstring.
- **Product exceptions** are recorded in the product's spec, with the
  reason, the decision and a link to the rule here.
