# ParishKit host tooling: installer and updater

One installer and one updater for every ParishKit product that runs on
its own Linux VM, built once as shared host tooling
([#3216](https://github.com/epiphany40223/parishkit/issues/3216)). Each
product adds a module for what differs. This spec says what the shared
tools do; each product's own specs say what its module does, and link
here rather than restating it. The pieces are tracked on
[#3215](https://github.com/epiphany40223/parishkit/issues/3215)
(Stewardship install),
[#3214](https://github.com/epiphany40223/parishkit/issues/3214)
(Stewardship updates),
[#2225](https://github.com/epiphany40223/parishkit/issues/2225) (Sync
installer) and
[#2226](https://github.com/epiphany40223/parishkit/issues/2226) (Sync
updater).

**Status: draft, awaiting the Administrator's review.** Items marked
*Decided* record the Administrator's decisions of 2026-12-14 on
issues #3214, #3215 and #3216 (each gives its date and source), or an
existing Stewardship policy those decisions reaffirmed. Items marked
**Proposed (awaiting the Administrator)** are choices this draft asks the Administrator to make; each gives the
recommendation and, in one line, the alternative. Everything else is the
draft's design, reviewed with the spec as a whole.
[Open decisions](#open-decisions) lists every proposed item.

## Scope and precedence

- **Governs** the installer, the updater and their bootstrap for Sync,
  Stewardship and every later ParishKit product installed on a VM: the
  platform checks, delivery, questions and re-runs, release resolution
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
  products' deployment specs, which keep only their own module's parts
  and their recorded exceptions.
- **Rule IDs.** Each rule here has a stable ID such as `HT-R-001`. IDs are
  never reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Code comments, tests and reviews cite rules by ID.

## Platforms

### Supported set

*Decided (2026-12-14, #3216):* enterprise-quality LTS releases of the
Ubuntu/Debian family and the RHEL family (RHEL, Rocky Linux,
AlmaLinux), recent and not end of life; a host OpenSSH that offers a
post-quantum key exchange; SELinux not enabled; systemd; x86_64 (arm64
later, [#2958](https://github.com/epiphany40223/parishkit/issues/2958)).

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

- **P-2a, the version table.** **Proposed (awaiting the Administrator):**
  the six releases above. Ubuntu 22.04 (Python 3.10) and Debian 12
  (Python 3.11, and a Podman without quadlets; its regular security
  support ended 2026-07-12, by Debian's announcement of that day, leaving
  only Debian LTS) are left out because the
  tools need the host's Python 3.12. *Alternative:* lower the tools to
  Python 3.10 and add both.
- **P-18, which end date counts.** **Proposed (awaiting the
  Administrator):** the vendor's free standard, security or full support
  end, as in the table, never paid extended support (Ubuntu ESM, Debian
  LTS and ELTS, RHEL maintenance and ELS). *Alternative:* count the
  vendor's maintenance or LTS phase, which keeps a host supported years
  longer with fewer fixes.
- **P-2f, AppArmor.** **Proposed (awaiting the Administrator):** Ubuntu's
  and Debian's AppArmor stay on as shipped, and a host where it was
  turned off is accepted too; the SELinux rule is not a rule against
  mandatory access control. *Alternative:* require AppArmor on those
  families, refusing a host where it was turned off, so the container
  runtimes' default profiles always apply.
- **P-1, container runtime.** #3216's Approach section prefers "one
  container runtime for both if possible" and leaves the choice to this
  spec. **Proposed (awaiting the Administrator):**
  each product keeps its runtime for now (Podman with quadlets for Sync,
  Docker Engine with Compose for Stewardship) behind one narrow runtime
  interface in the shared core; converging is a separate issue. The RHEL
  family ships Podman itself, while Docker Engine there comes from
  Docker's own repository (its RHEL 10 packages to confirm).
  *Alternative:* converge now, on Podman (a large change to Stewardship's
  production topology) or on Docker (reversing Sync's recorded rejection,
  [Sync deployment](../sync/deployment/spec.md#rejected-approaches)).
- **P-14, one product per VM.** **Proposed (awaiting the
  Administrator):** the first version installs one product per VM and
  refuses a second product, or the other product's runtime, on the same
  host. *Alternative:* allow both on one VM, with Podman and Docker side
  by side.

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
  host's clock; SELinux; the post-quantum key exchange; then the
  product's own checks (memory, disk, ports 80 and 443 free, the DNS
  name, see the product modules). A failed check stops the run with
  nothing changed.
  - *Why:* an install that fails halfway on an unsupported host leaves a
    VM that is neither clean nor working.
  - *Test:* for each check, a fake host that fails it gets its refusal
    and no host operation is recorded.
- **HT-R-002 A friendly refusal.** *Decided (2026-12-14).* Each refusal
  names the check that failed, what it found, why it matters, how to fix
  it where a fix exists, and the supported set (the table above, in
  words). It is one plain message at the terminal and in the install
  log, never a traceback.
  - *Test:* each refusal's text names its check, its finding and the
    supported releases.
- **HT-R-003 SELinux.** *Decided (2026-12-14):* a host with SELinux
  enabled is unsupported. SELinux counts as enabled when its filesystem
  is mounted (`/sys/fs/selinux/enforce` exists). The refusal gives the
  steps for the host's family (on the RHEL family,
  `grubby --update-kernel ALL --args selinux=0` and a reboot, since the
  configuration file alone no longer disables it).
  - **P-2b, permissive mode.** **Proposed (awaiting the
    Administrator):** permissive counts as enabled and is refused.
    *Alternative:* accept permissive, which stock RHEL-family hosts reach
    without a reboot but which is untested and can be switched to
    enforcing.
- **HT-R-004 Post-quantum SSH.** *Decided (2026-12-14):* the host's
  OpenSSH offers a hybrid post-quantum key exchange, checked as a
  capability, not by version, as the operator tools already require: any
  name of the list in Stewardship's
  [Operator ssh key exchange](../stewardship/operations/spec.md#operator-ssh-key-exchange)
  counts (three names today, including OpenSSH 9.9's
  `sntrup761x25519-sha512`), and a test holds the tools' list to that
  one.
  - **P-2c, where the check looks.** **Proposed (awaiting the
    Administrator):** both `ssh -Q kex` and the server's effective
    `kexalgorithms` (`sshd -T`) must list one of them, since a crypto
    policy or a `KexAlgorithms` line can remove what the binary supports.
    *Alternative:* `ssh -Q kex` alone, as the decision's wording says.
- **HT-R-005 End of life over time.** *Decided (2026-12-14, #3216):* a
  first install on a release past its end date is refused.
  - **P-2d, an EOL host already installed.** **Proposed (awaiting the
    Administrator):** the updater keeps updating a host whose release
    has passed its end date, and warns in the portal (Home and the logs)
    from 90 days before the date; an installer re-run (repair or
    upgrade) on such an installed host warns the same way and goes on,
    rather than refusing. *Alternative:* the updater and a re-run both
    refuse such a host, freezing it without fixes.
  - Each release carries the table, so extending a date needs a new
    release.

### Distribution layer

The shared core has one small layer per family:

- **Packages:** `apt-get` on the Ubuntu/Debian family, `dnf` on the RHEL
  family, each in a fixed locale with bounded lock waits, with failures
  reported in the package manager's own words (as Sync's
  [R-OTH-9](../sync/host-tooling/spec.md#other-safety-requirements)
  says for apt). The packages each product needs are its module's.
- **Firewall.** **P-20.** **Proposed (awaiting the Administrator):** when
  the distribution's firewall (ufw, nftables through its service, or
  firewalld) is active, the installer opens TCP 80 and 443 and leaves the
  rest; it never turns on an inactive firewall, and it reports which it
  found. Cloud firewalls are the operator's. Docker's published ports
  bypass ufw's rules, since Docker adds its own chains ahead of them
  (firewalld's case to confirm against Docker's packet-filtering
  documentation), so for Stewardship, whose Caddy publishes 80 and 443,
  the host firewall neither opens nor closes the site; what keeps its
  other services off the network is that only Caddy publishes a port.
  *Alternative:* turn on the
  distribution's firewall allowing only 22, 80 and 443, at the risk of
  locking out an ssh port that is not 22.

### Periodic installer tests

*Decided (2026-12-14):* the installer is tested by periodic runs on fresh
machines of the supported releases, not end to end on every distribution
for every change.

- **HT-R-006 Where installer runs happen.** Every test that runs the
  installer, the bootstrap or the updater against a real host runs in a
  disposable VM or container, in CI, and never on a developer's machine
  (as Sync's [tiers](../sync/host-tooling/spec.md#tiers) and
  [PS-R-017](../process-safety/spec.md#tests) require).
- **P-2e, the periodic job.** **Proposed (awaiting the Administrator):**
  a weekly scheduled CI job, per supported release: a first install from
  the bootstrap, a re-run, one refusal per platform check, and (once the
  updater exists) an update from the previous release, a refused release
  and a failed update. Containers cannot exercise systemd and the
  firewall fully, so at least one real VM per family runs too. Per-change
  CI keeps the logic and structural tests. *Alternative:* run it nightly,
  at more runner cost, so a distribution's break shows within a day
  rather than a week.

## Delivery

### Release assets

*Decided (2026-12-14, #3216's Approach section):* each product's
release workflow publishes signed images and a machine-readable
statement of what its upgrade needs.

- **HT-R-007 What a release carries.** Each product release
  (`sync-vX.Y.Z`, `stewardship-vX.Y.Z`) publishes, uploaded to a draft
  that is published only once every asset is there, none ever replaced
  (a rule of the release process; only P-23's immutable releases would
  enforce it):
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
  SBOM, attestations pushed to the registry, `release.json`, and
  draft-then-publish without `--clobber`. Stewardship's releases stay
  marked Latest; Sync's never are.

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
  release; without immutable releases (P-23) a release deleted and made
  again under the same tag would serve new assets at the same URL, and
  "none ever replaced" (HT-R-007) is a process rule, not an enforced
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
- **P-3, the bootstrap.** **Proposed (awaiting the Administrator):** the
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
  *Alternative:* a simpler bootstrap that checks the installer only
  against its stamped sha256, with no cosign step: while the script is
  intact the stamp names exactly the built installer, so it protects
  nearly as much with one download and one moving part fewer; the cosign
  step adds a second, independent check that the installer came from
  the release workflow.
- **P-23, immutable releases.** **Proposed (awaiting the
  Administrator):** turn on GitHub's immutable releases for the
  repository once both release workflows publish from drafts, so that a
  published release's tag and assets cannot be changed or deleted and
  the pinned URL pins content, not just a tag name. It is a
  repository-wide setting, a joint decision for Sync and Stewardship as
  [Sync's Delivery](../sync/host-tooling/spec.md#delivery) records.
  *Alternative:* leave it off, keeping "never replaced" a process rule
  and the trust as stated above.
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
  DNS name that resolves to this host). The product module lists its
  questions. It changes nothing until the Administrator confirms the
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
  see [Stewardship](#stewardship)). With the same release it repairs: it re-checks the host and
  rewrites the release's host files from its verified image. With a newer
  release it upgrades, under the [updater's](#the-updater) rules but
  interactively. An older release is refused (no downgrade); each
  product's own way back is in its module.
- **HT-R-014 Nothing is reset.** No run of the installer or the updater
  deletes or regenerates a product's data, keys, keyrings or identity
  (Stewardship's deployment UUID, emailed Family codes and links; Sync's
  keyring). There is no flag that does; removing an installation is a
  documented manual procedure in each product's guide.
  - *Test:* a re-run and a repair on a fake installed host leave every
    data, key and identity path untouched.
- **P-12, existing installs.** **Proposed (awaiting the Administrator):**
  an `--adopt` mode takes over an installation made by hand (today's
  Stewardship deployments, including an on-premises host whose
  `/opt/parishkit` is shared with another tool): it reads the existing
  deployment's YAML, UUID, Compose project and runtime root, writes
  `state.json`, and installs only the update timer, changing nothing
  else. Adoption first runs the same platform checks as an install
  (HT-R-001 to HT-R-005, adoption counting as a first install, and
  P-14's one-product check), with the
  product's own checks read for a running installation (its own Caddy
  already holds 80 and 443). A host that fails any of them is not
  adopted and stays on the scripted upgrade, and the refusal says so and
  why. *Alternative:* existing installs keep the scripted upgrade, and
  only new installs get the updater.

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
  - `manual_prerequisites`: a list, each with an ID and the guide section
    that explains it; empty for a release that installs unattended.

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
  explicit retry (the host's `update --now`, see P-21, or the installer)
  clears the mark. Meanwhile the portal's Home says "The update to X
  failed on DATE at STEP; automatic updates wait for a newer release or
  for an operator", the update log says the same at each check, and the
  failure's own notice (HT-R-026) is not repeated each window. A refusal
  before the barrier (busy, disk, a manual prerequisite) is not a
  failure and is tried again as usual.
  - *Why:* without it a release that fails is still the newest eligible
    one, and every window would take the site down, take a pre-upgrade
    backup and fail again.
  - *Test:* after a failed update a resolution with no newer release
    finds nothing, a newer release is eligible, and `--now` clears the
    mark.
- **P-4, deferral.** *Decided (2026-12-14):* releases are installed only
  once at least N days old. **Proposed (awaiting the Administrator):** N
  is 2 days by default and the Administrator can set it from 0 to 30.
  *Alternative:* a fixed N (for example 1), not adjustable.
- **P-5, withdrawing a release.** **Proposed (awaiting the
  Administrator):** a bad release is withdrawn by marking its GitHub
  Release a prerelease, with the reason in its notes; updaters skip it,
  and its installer refuses to install it. A host running it moves to
  the next newer release once one is published, skipping the deferral;
  until then it stays on the withdrawn release (no downgrade,
  HT-R-016), and Home warns that the running release was withdrawn,
  with the reason. Whether immutable releases (P-23) still let a
  published release be marked a prerelease is to confirm in GitHub's
  immutable-releases documentation. *Alternative:* a `withdrawn.json`
  asset added to the release, which would stop working if immutable
  releases are turned on.
- **P-16, manual prerequisites.** *Decided (2026-12-14):* a major
  release or a long migration needs no manual go-ahead.
  **Proposed (awaiting the Administrator):** a release whose
  `manual_prerequisites` is not empty (operator input the updater cannot
  supply, such as Stewardship's users upgrade or a PostgreSQL major
  version) is refused unattended with a notice naming the guide section;
  later releases wait behind it. *Alternative:* the updater skips such a
  release silently and installs the next one that does not need it.

### Verification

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
  | Logs | `/var/log/parishkit/PRODUCT-install.log`, `/var/log/parishkit/PRODUCT-update.log` |

  Sync's existing paths already have this form.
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
- **HT-R-033 Manual tools on a managed host.** On a host with the
  tools' `state.json` (installed or adopted), no other tool may change
  the product while the installer or updater does, or leave `state.json`
  naming a release that does not run. For Stewardship the other tools
  are the scripted upgrade (its host half), the scripted rollback and
  `pk-restore`, none of which takes a host-wide lock today. A host
  without `state.json` (the local environment, an install not adopted)
  is unchanged.
  - **P-24, how.** **Proposed (awaiting the Administrator):** on such a
    host, each of them takes the intent and deployment locks of
    [HT-R-018](#host-state-and-locks) exclusively for its whole run
    (waiting bounded, then refusing with what holds them), refuses while
    a `changing` record exists, and on finishing writes `state.json`
    naming the release that now runs (a rollback or a person's restore
    with the previous release included, which also clears HT-R-032's
    mark when that release is not the failed one). As a backstop, every
    updater run first compares the release `state.json` names with the
    image the product's running containers were created from; a
    difference with no `changing` record is a refusal, with a notice
    naming both and the installer re-run that records the running
    release. The deployment runbook's upgrade, rollback and restore
    sections gain these steps ([Order of work](#order-of-work)).
    *Alternative:* the updater replaces them on a managed host: each
    refuses there, naming the host tool's command that does the same
    job under the protocol.
  - *Test:* each manual tool, on a fake managed host, waits for and
    then refuses held locks, refuses a `changing` record, and leaves
    `state.json` naming what runs; the updater refuses a `state.json`
    that names another release than the running one.
- **P-13, paths and `PARISHKIT_ROOT`.** **Proposed (awaiting the
  Administrator):** the tools' own files keep the fixed paths above, as
  [Sync's departures](../sync/host-tooling/spec.md#departures-from-the-repositorys-conventions)
  require, while the Stewardship module records its runtime root
  (`/opt/parishkit`, `PARISHKIT_ROOT` or an adopted root) and YAML path in
  `state.json` and uses them from there. *Alternative:* root the tools'
  own files under `PARISHKIT_ROOT` too, giving up the fixed layout.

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
  less free space than the product module's minimum.
- **P-15, Stewardship's images.** **Proposed (awaiting the
  Administrator):** after an update the host keeps the running release
  and the replaced one, plus one more (today four more), with the disk
  check before the pull. *Alternative:* keep four, as now, at a larger
  and less predictable peak.

## Maintenance barrier

- **HT-R-022 Not while busy.** *Decided (2026-12-14):* no update starts
  while the product is doing work an update would interrupt (for
  Stewardship a send, a task run or a message submission). The product
  module answers "busy" or "idle", with the reasons, from a one-off of
  the running image; busy defers the run.
- **HT-R-023 Block, check again, then stop writers.** Once idle, the
  product's barrier first stops new work from starting. Then the busy
  check runs again: work can start between the first check and that
  point, and nothing else would see it. If the second check finds work
  in flight, or work that started after the first check, the barrier
  undoes what it did (restarts what it stopped, or leaves maintenance
  mode) and the run is deferred like a busy one, with nothing changed.
  Only when it is still idle does the barrier let any work in flight
  end (Sync's drain limit; Stewardship's stop grace) and stop whatever
  writes the product's data, so nothing writes it across the change.
  The product module names the point where new work can no longer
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
  product module decides: Sync restores its snapshot and the previous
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
  download rules. Each module names `PATH` and what counts as an
  answer: Sync its health endpoint through Caddy; Stewardship its origin
  page `/`, since its Caddy denies `/health/` publicly (as the
  deployment runbook's
  [first installation](../../guides/stewardship-deployment-runbook.md#first-installation)
  says), with `pk-stewardship health` run inside `web` as its own check.

## The updater

### Timer and policy

- **HT-R-028 A host timer, not the portal.** The updater runs from a
  systemd timer as root, from a zipapp each release installs out of its
  verified image (as Sync's host command is). The web application never
  gets the container socket or any way to start a change.
- **HT-R-029 The policy.** *Decided (2026-12-14):* updates are on by
  default and daily for a new install; the Administrator chooses
  hourly, daily, weekly or never; during a live campaign the
  Administrator chooses whether to hold updates, and the default is to
  keep updating. The policy holds:
  - `enabled`, and the cadence (`hourly`, `daily`, `weekly`, `never`);
  - the window's start and end times, and the weekday for weekly;
  - `deferral_days` (see P-4);
  - for Stewardship, `campaign_hold`.
  An hourly cadence has no window. A change starts only inside the
  window and, once started, finishes past its end. `campaign_hold`
  applies whenever it is on, whether or not a campaign is live: neither
  the updater nor the portal judges "live" for it. The Administrator
  turns it on for a campaign and off afterwards in the portal's
  settings, and Home shows it while it is on.
- **The timer** fires every 15 minutes; the updater decides from the
  policy whether it is time, so a policy change needs no new unit. A
  host that is off through a window waits for the next one.
- **Jitter.** Each host checks at an offset into its window derived from
  its install ID, within the window's first half, so installations do
  not all pull at once and a deferred run has time to retry.
- **P-6, window and retries.** **Proposed (awaiting the
  Administrator):** the default window is 02:00 to 05:00 daily, stored
  as local times with the IANA time zone of the Administrator who set it
  (and shown in each viewer's browser time, per
  [UI-R-018](../ui-conventions/spec.md#controls-and-saving)); a busy product is
  retried every 15 minutes inside the window, then the next window; the
  run also waits for a scheduled backup to finish. A named zone needs
  the system's time-zone database, which the standard library's
  `zoneinfo` reads (no Python package may supply it), so the installer
  installs the distribution's `tzdata` package; a zone that cannot be
  loaded is a damaged policy (the last good copy, or the default window
  in UTC, is used) and Home names the zone. *Alternative:* store
  the window in UTC, which moves by an hour at each daylight-saving
  change.
- **P-9, where the policy lives.** **Proposed (awaiting the
  Administrator):** each portal's settings (Stewardship: an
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
  never what: verification does not depend on it. *Alternative:* a
  localhost endpoint the updater asks, which then needs its own
  authentication.
- **P-17, campaign hold.** **Proposed (awaiting the Administrator):**
  when the Administrator turns the hold on, it holds every release,
  security fixes included, for as long as it is on, and Home says so.
  *Alternative:* the hold
  lets releases marked as security fixes through.
- **P-21, manual mode.** **Proposed (awaiting the Administrator):** with
  the cadence `never`, the updater still checks once a day and reports
  an available release, installing nothing; on the host,
  `parishkit-PRODUCT-update --now` runs one update at once, skipping the
  window, the deferral, the cadence and the campaign hold (each skip is
  logged and shown on Home), and is the explicit retry of a release
  marked failed (HT-R-032); it skips no safety check, including the busy
  check, the pre-upgrade backup and Stewardship's off-site precondition
  (P-8). *Alternative:* `never`
  makes no contact with GitHub, and only the installer upgrades.

### A run

Each run is one pass through these stages, each logged (see
[Logging and status](#logging-and-status)):

1. **Check:** read the policy and decide whether it is time; resolve the
   eligible release ([Resolution](#resolution)); log the result, a new
   release or none.
2. **Decide:** nothing to do, refused (with the reason, such as a manual
   prerequisite or too little disk), deferred (outside the window,
   held, busy) or go.
3. **Prepare, with the site up:** take the locks, check there is no
   unfinished change and that `state.json` names the release that runs
   (HT-R-033), prune, check the disk, verify and pull.
4. **Gate and barrier:** the busy check, then the
   [barrier](#maintenance-barrier), which blocks new work and checks
   busy again.
5. **Change:** the product module's steps, under the `changing` record.
6. **Verify:** the health check through HTTPS and the product's checks.
7. **Finish or fail:** lift the barrier, or the product's
   [rollback](#snapshots-and-rollback), and mark the release failed
   (HT-R-032).
8. **Report:** the outcome to the log, the status file and the
   product's notifications.

*Decided (2026-12-14):* the fail-forward policy, the pre-upgrade backup
and the busy check apply to every release, a major one included.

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
- **P-10, how the portals show it.** **Proposed (awaiting the
  Administrator):** the portal reads the status file and the update
  log's new lines into its logs (Stewardship: a new "Updates" category
  in System logs; Sync: its logs), a Home line (last check, last update,
  installed version) and its alerts, CRITICAL when a failure leaves the
  site down. The updater needs no database login, so it logs even with
  the database down; entries reach the portal when its worker runs.
  *Alternative:* the updater writes into the product's database
  directly, which needs a database login on the host side.
- **The install log** keeps the same JSON-line form, at the path above.

## Product modules

### Stewardship

What Stewardship's module adds. The steps themselves are Stewardship's,
in its [operations spec](../stewardship/operations/spec.md#startup-and-upgrades)
and its [deployment runbook](../../guides/stewardship-deployment-runbook.md);
the module runs them.

- **Install.** It asks for the public DNS name (an A record to this host
  and no AAAA record, as
  [production ingress](../stewardship/operations/spec.md#production-ingress-and-tls)
  requires), the initial Administrator's Google address, the
  operational alert recipients, the Google OAuth client JSON and the
  backup public key. It installs Docker Engine and Compose at the
  required version floor and the one-shot networks' `INPUT` drop unit
  ([the host's INPUT drop](../../guides/stewardship-backup-runbook.md#the-hosts-input-drop),
  which Production requires from the contract release on; on the RHEL
  family, where `iptables` is deprecated in favour of nftables, the
  rule's form is to confirm on a real RHEL 10 image in the
  platform-layer PR), generates the deployment UUID and the Compose
  project name, renders the deployment YAML, places the credential files
  with their owner and mode, and runs the first deployment's order
  ([startup and upgrades](../stewardship/operations/spec.md#startup-and-upgrades)),
  the HTTPS health check, and prints the Admin sign-in URL and what to
  keep off the host (the YAML, the UUID, beside the backup private key).
  The rest stays in the setup wizard. Its memory and disk minimums are
  measured in its installer PR.
- **What a re-run may change.** The alert recipients, the OAuth client
  JSON (whose redirect URIs must name the same public origin), and the
  initial
  Administrator's address only until the setup wizard has run. The
  backup public key changes only by the backup runbook's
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
- **P-19, the backup key.** **Proposed (awaiting the Administrator):**
  the installer accepts an existing public key only; without one, it
  prints the steps for making the pair on a separate computer
  ([making the pair](../../guides/stewardship-backup-runbook.md#making-the-pair))
  and stops at that question, to be run again. *Alternative:* the
  installer generates the pair on the host and shows the private key
  once for the Administrator to copy off, which puts the private key on
  the host, against the backup design that keeps it off.
- **P-8, off-site copies.** **Proposed (awaiting the Administrator):**
  the installer sets up the backup and uploader cron lines
  ([nightly backup](../../guides/stewardship-backup-runbook.md#the-nightly-backup),
  [off-site copies](../../guides/stewardship-backup-runbook.md#off-site-copies-to-google-drive)),
  and automatic updates on Production need the off-site uploader
  configured, since the upgrade already abandons without an off-host
  copy; until then the updater reports available releases only. So a
  new install, though its policy is on and daily as decided, installs
  no update by itself until its off-site copies to Google Drive are
  configured (backup runbook), and Home says "Automatic updates wait for
  off-site backup copies" until they are. *Alternative:* leave the cron
  lines to the backup runbook.
- **Update.** The module runs the
  [production upgrade](../stewardship/operations/spec.md#production-upgrades)
  unattended, through P-11's engine.
- **Never during a send.** *Decided (2026-12-14):* the busy check refuses
  while a Family send, a task run or a message submission is in flight
  (what `predeploy-check.sh` checks today).
  - **The second check** ([HT-R-023](#maintenance-barrier)): the module
    stops the scheduler first, so no scheduled send or task starts, then
    runs the busy check again; busy restarts the scheduler and defers the
    run with nothing else changed. Only when it is idle does the
    production upgrade go on to stop the worker and mail-dispatch (with
    their stop grace) and take the backup. `web` keeps serving until
    then, so a task an Administrator queues in the moment between the
    second check and the worker's stop can still start; the stop grace
    (up to 30 minutes) lets it finish, and the module logs any task or
    send the stop ended before it finished (how the worker reports such
    a task is to confirm in the module PR).
  - **P-22, active Families.** **Proposed (awaiting the
    Administrator):** Families active in the last 15 minutes are logged
    but do not defer the run. *Alternative:* defer while any Family was
    active in the last 15 minutes.
- **Fail forward.** *Decided (Stewardship's existing fail-forward
  policy, in its operations spec and the deployment runbook's
  [Rollback](../../guides/stewardship-deployment-runbook.md#rollback),
  reaffirmed by the Administrator for every release on 2026-12-14,
  #3214):* a problem is fixed in a new release; only a catastrophic
  failure restores the pre-upgrade backup and the previous release, and
  that is done by a person.
- **P-7, failures.** **Proposed (awaiting the Administrator):** the
  updater never restores the database: the backup is sealed to a
  private key kept off the host. A refusal before anything stops leaves
  the site untouched. After `web` stops, the updater rolls the
  application back to the replaced release automatically only when all
  of these hold: no migration of the new release started (not only
  "none finished": one that started and failed counts); none of the new
  release's background services that send mail or run tasks (worker,
  scheduler, mail-dispatch) ever started, so no Family code or link was
  emailed by it and none of its tasks wrote data the older code could
  misread; and the previous image's upgrade check allows it. Otherwise
  it fails forward: the site stays behind (or goes back behind) Caddy's
  maintenance page, and a CRITICAL notice goes out for a person. To
  keep that first case as wide as it safely can, the module starts the
  new release's `web` and Caddy and passes the HTTPS check before it
  starts the background services. Today's host half starts them all
  before its final checks, so while P-11's first step runs it as is,
  every failure in those checks fails forward. *Alternative:* never
  roll back automatically at all, always leaving the site for a person
  after any failure past the stop.
- **Codes and links unchanged.** No install re-run, repair or update
  regenerates a keyring, the Family-code key or a handoff key, or
  changes a Family code or link already emailed (Stewardship's
  `bootstrap --phase prepare` command never overwrites an existing
  keyring); forward migrations only, under the
  [post-launch schema policy](../stewardship/operations/spec.md#post-launch-schema-policy).
- **P-11, the upgrade engine.** **Proposed (awaiting the
  Administrator):** first, the existing host half
  (`tools/stewardship-upgrade-host.sh`) ships inside the signed image and
  the updater runs it as one supervised child with its own limit; it is
  then ported to the Python module step by step and retired once parity
  is shown. Before it runs unattended, its public-origin probe gains
  HT-R-027's `--resolve` to the local Caddy, since today it reaches the
  public name through DNS. *Alternative:* port it to Python before the
  first automatic update.

### Sync

Sync's module is specified in its
[deployment spec](../sync/deployment/spec.md): Podman and its quadlets,
the credential keyring, Caddy, the SQLite snapshot with automatic
restore, the in-app maintenance mode, `migrate` and config upgrades, and
the host command. Sync's work is paused; when it resumes, its remaining
installer slices and its updater
([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) are
built on the shared core, and its platform check (Ubuntu 24.04 only
today) becomes the [supported set](#supported-set).

## Order of work

*Decided (2026-12-14, #3216):* this spec, reviewed; then the shared
installer with Stewardship as its first user; then the shared updater;
Sync adopts both when its work resumes. The Administrator decides timing
on the board. The slices this draft proposes:

1. Stewardship's release workflow: signatures, attestations in the
   registry, `release.json`, draft-then-publish (then P-23's immutable
   releases, if approved, jointly with Sync).
2. Move `src/parishkit/sync/host/` to a product-neutral package (for
   example `parishkit.hosttools`) with a product descriptor, after Sync's
   open slice ([#2992](https://github.com/epiphany40223/parishkit/pull/2992))
   lands; the product-neutral sections of Sync's host-tooling spec move
   here with it.
3. The distribution layer and the platform checks.
4. Questions and saved answers.
5. The runtime interface and its Docker adapter.
6. Stewardship's installer, then the bootstrap and its release assets
   (with the bootstrap's own checksum and attestation), then adoption.
   With adoption, the deployment runbook's upgrade, rollback and
   restore sections and their tools gain HT-R-033's locks and
   `state.json` update (P-24), and the runbook a procedure for moving an
   installation to another public name.
7. The periodic installer job.
8. The updater core, Stewardship's update module (with the scheduler
   stop and second busy check, and the host half's origin probe through
   the local Caddy), and its portal pages.
9. The Python port of Stewardship's host half.
10. Sync on the shared core.

## Open decisions

Every **Proposed** item above, for the Administrator. The numbers follow
the #3216 inventory; P-18 to P-24 are new in this draft.

| Item | Recommendation | Section |
|---|---|---|
| P-1 | Each product keeps its container runtime, behind one interface | [Supported set](#supported-set) |
| P-2a | Ubuntu 24.04 and 26.04, Debian 13, RHEL, Rocky and Alma 10 | [Supported set](#supported-set) |
| P-2b | SELinux permissive counts as enabled | [Checks and refusals](#checks-and-refusals) |
| P-2c | Post-quantum check reads `ssh -Q kex` and `sshd -T` | [Checks and refusals](#checks-and-refusals) |
| P-2d | Updater and installer re-runs keep serving an installed EOL host, and warn | [Checks and refusals](#checks-and-refusals) |
| P-2e | Weekly periodic installer job, a VM per family | [Periodic installer tests](#periodic-installer-tests) |
| P-2f | AppArmor stays on as shipped; a host with it off is accepted | [Supported set](#supported-set) |
| P-3 | Pinned bootstrap that checks the host, then the installer's sha256 and attestation; supersedes the ban in Sync's Delivery | [The one command](#the-one-command) |
| P-4 | Deferral 2 days by default, 0 to 30 | [Resolution](#resolution) |
| P-5 | Withdraw a release by marking it a prerelease; hosts on it move to the next newer release | [Resolution](#resolution) |
| P-6 | Window 02:00 to 05:00 in a named time zone (`tzdata` installed); retry every 15 minutes | [Timer and policy](#timer-and-policy) |
| P-7 | Stewardship: no database restore; application rollback only if no migration started and no background service of the new release started | [Stewardship](#stewardship) |
| P-8 | Off-site uploader required for automatic updates on Production (a new install waits for it) | [Stewardship](#stewardship) |
| P-9 | Policy in portal settings, as a non-secret file | [Timer and policy](#timer-and-policy) |
| P-10 | JSON-line log and status file, read by the portal | [Logging and status](#logging-and-status) |
| P-11 | Run the existing bash host half first, port later | [Stewardship](#stewardship) |
| P-12 | `--adopt` for installs made by hand | [Re-runs](#re-runs) |
| P-13 | Fixed paths for the tools; Stewardship's root in `state.json` | [Host state and locks](#host-state-and-locks) |
| P-14 | One product per VM | [Supported set](#supported-set) |
| P-15 | Keep one extra Stewardship image (today four) | [Disk budget](#disk-budget) |
| P-16 | Refuse releases with manual prerequisites, with a notice | [Resolution](#resolution) |
| P-17 | Campaign hold holds security fixes too | [Timer and policy](#timer-and-policy) |
| P-18 | End of life is the vendor's free support end | [Supported set](#supported-set) |
| P-19 | Backup key: existing public key, with printed steps to make one | [Stewardship](#stewardship) |
| P-20 | Open 80 and 443 in an active firewall; never turn one on | [Distribution layer](#distribution-layer) |
| P-21 | `never` still checks; `update --now` on the host skips the window, deferral and hold, and retries a failed release | [Timer and policy](#timer-and-policy) |
| P-22 | Recently active Families do not defer an update | [Stewardship](#stewardship) |
| P-23 | Turn on GitHub's immutable releases (joint with Sync) | [The one command](#the-one-command) |
| P-24 | Stewardship's scripted upgrade, rollback and `pk-restore` take the same locks and update `state.json` | [Host state and locks](#host-state-and-locks) |

## Rejected approaches

- **Two installers or two updaters,** one per product: rejected by the
  Administrator (2026-12-14, #3216).
- **An unattended database restore for Stewardship:** it would need the
  backup private key on the host, which the backup design keeps off it,
  and could lose Family submissions or repeat mail.
- **A bootstrap that follows `main` or "latest":** what runs would not be
  a release anyone verified.
- **Watchtower-style updaters, the container socket in the web app,
  deploying by tag:** as
  [Sync's deployment spec](../sync/deployment/spec.md#rejected-approaches)
  says.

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
