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

**Status: draft under review.** *Decided* marks an Administrator's
decision (2026-12-14 to 2026-12-21, on #3214, #3215, #3216, #3523,
issues #3584, #3616, #3619 and #3622, and
[#3230](https://github.com/epiphany40223/parishkit/pull/3230); each gives
its date and source) or an existing Stewardship policy they reaffirmed,
and covers only what the decision says. *Proposed* marks a detail
awaiting the Administrator. Everything else is the draft's design. On
2026-12-19 the Administrator accepted the Proposed items then in this
draft, as the updater plan's corrections change them (#3216); each
marker becomes *Decided* in the pull request that writes its
correction in, and so far only HT-R-047 (with its exception in
Stewardship's operations spec), P-7's start order, HT-R-033's
recovery tools, and the policy file's owners and the checks after the
jitter ([Timer and policy](#timer-and-policy)) have.
[Updating itself first](#updating-itself-first), written after that,
was decided on its own issue's answers
([#3523](https://github.com/epiphany40223/parishkit/issues/3523)), as
the hand-off's pull request built it; the parts not yet built stay
*Proposed* there.
[Decisions](#decisions) lists every decision, and
[Rejected approaches](#rejected-approaches) the alternatives not taken.

## Scope and precedence

- **Governs** the installer, the updater and their bootstrap for Sync,
  Stewardship and every later ParishKit product installed on a VM: the
  shared engine and its hook contracts, the platform checks, delivery,
  questions and re-runs, release resolution and verification, host
  state and locks, disk, the maintenance barrier, snapshots and rollback,
  the checks before and after a change and the schema fingerprint, the
  update policy, logging and status, and the periodic installer tests.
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
(checked 2026-12-15), except Debian 13's: Debian publishes none until
the next release is out, so the date is three years after its 2025-08-09
release, as endoflife.date estimates it, replaced by a later release of
the tools once announced. *(Proposed, #3611)* What is marked "to
confirm", and Debian 13's estimate, stays so marked here and in the
code's table (`parishkit.hosttools.platforms`, each row's
`unconfirmed`), which a test holds to a copy of this table's releases,
end dates and to-confirm marks, kept in step with it by hand, until a
real image of the release confirms it in the periodic job (P-2e,
[#3215](https://github.com/epiphany40223/parishkit/issues/3215)), whose
pull request then updates all three. The code's table holds all six rows; each
product names the releases its own tools support from it, Ubuntu 24.04
alone for both today.

| Release | End of support used | Host Python | OpenSSH | Notes |
|---|---|---|---|---|
| Ubuntu 24.04 LTS | 2029-05-31 (standard support) | 3.12 | 9.6 | Sync's only platform today |
| Ubuntu 26.04 LTS | 2031-05-29 (standard support) | 3.13 or newer, to confirm | 10.x, to confirm | Stewardship's first target (#3215) |
| Debian 13 | 2028-08-09 (security support), an estimate | 3.13 | 10.0 | |
| RHEL 10 | 2030-05-31 (full support) | 3.12 | 9.9 | post-quantum key exchange under the system crypto policy to confirm |
| Rocky Linux 10 | 2030-05-31 (active support) | 3.12 | 9.9 | as RHEL 10 |
| AlmaLinux 10 | 2030-05-31 (active support) | 3.12 | 9.9 | as RHEL 10 |

Ubuntu 26.04's `timeout` is uutils', which may leave part of a call running
past its limit; Stewardship's host scripts run GNU's `gnutimeout` there, so
for their limits that release is settled
([#3563](https://github.com/epiphany40223/parishkit/issues/3563)). The check
of [Stewardship's needs](#stewardship) still wants `timeout` itself to be
GNU's, which must change before the tools support that release.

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
    server is not advised; it does not refuse. *(Proposed, changed by
    #3527)* Another product is one whose tools' own state or
    configuration directory exists
    ([HT-R-018](#host-state-and-locks)'s paths,
    `/var/lib/parishkit-sync/` or `/etc/parishkit-sync/`); its units
    are not looked for, since its tools keep their state beside them.
    The older
    ParishKit command-line tools, a ParishKit Python package and
    `/opt/parishkit` do not count, so the existing installation's host
    passes.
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
  It checks the host completely first, in this order: Linux, the host's
  Python, root (as [Sync's Runtime](../sync/host-tooling/spec.md#runtime)
  does; a Python too old also names the host's release and the
  supported set, its usual cause); x86_64;
  systemd as PID 1 (`/run/systemd/system` is a directory); the release,
  from `/etc/os-release`'s `ID` and `VERSION_ID` matched exactly against
  the table (never `ID_LIKE`; *(Proposed, #3611)* the RHEL family's
  `VERSION_ID` carries its minor release, so there the table's major
  release matches it alone or followed by a dot and digits, "10" or
  "10.1", and nothing else); the release not past its end date by the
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
  configuration file alone no longer disables it). *(Proposed, #3611)*
  The family is the one of the host's row of the supported set, even
  when the product's own releases leave that row out, and so is the
  family of the post-quantum check's steps; a host in no row gets every
  family's.
  - **P-2b, permissive mode.** *Decided (2026-12-15, #3216,
    conditionally; changed from the proposal):* permissive mode only
    logs and blocks nothing, so it is allowed with a warning (at the
    terminal and in the install log) if it causes no problems; if it
    does, it is refused like enforcing mode; the platform-checks PR was
    to test it on a real RHEL-family VM. *Proposed change:* the
    installer's PR tests it instead, since no host is installed in
    permissive mode before the installer exists: a first install, a
    re-run and an update on a permissive VM, compared with the same VM
    with SELinux disabled; a failed or different step, or an AVC denial
    for a ParishKit process, is a problem. The PR records the outcome
    here. Until then, and if a problem is found later, the updater
    warns on a permissive host and goes on, as P-2d does; in the second
    case new installs are refused from then on.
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
- **HT-R-036 Check only.** `parishkit-PRODUCT-install --check-host`,
  and *(Proposed)* `parishkit-PRODUCT-update --check-host` from the
  first release that carries the updater (which ships before the
  installer, see [Order of work](#order-of-work)), run the platform checks
  (HT-R-001 to HT-R-005, the end date as P-2d says for an installed
  host, and the other-product check), print each result with
  HT-R-002's wording, and stop: they ask nothing, pull no image, take
  no lock, write no log and change nothing (the installer's through
  the bootstrap too: `| sudo bash -s -- --check-host`), and exit
  non-zero when a check refuses. Every check runs, whatever the others
  found, so a person fixes them all at once. The installer's contacts
  no server. They skip the product's own checks, which an installed
  product's own ports would fail. Both run on an installed host.
  *(Proposed)* The updater's also prints the update policy it would
  use (P-9's file, or the defaults and why); not built yet, it comes
  with slice 6, which makes the file and its reader.
  - *(Proposed, #3527)* The updater's also checks what an update relies
    on beyond the platform, as its product's module names it (its
    needs, beside its [hooks](#hooks); Stewardship's are in
    [its module](#stewardship)): the product's programs, each at a
    version it accepts, the clock kept synchronized (systemd's
    `NTPSynchronized`, since signatures and certificates are checked
    against it), and each HTTPS endpoint an update reaches (its release
    list and downloads, its images and its signatures' services)
    answering. Those endpoints are the only servers it contacts: one
    request for headers each, by curl as a download is made, nothing
    kept. No redirect is followed, so a module names each host an
    update reaches, the hosts its downloads are redirected to as well.
    It is a hand-run action, like `--now`, so it contacts them even
    when checking for new releases is off (P-21 governs scheduled
    contact). A check that fails unexpectedly is that check's refusal,
    and the rest still run. The report says the supported set once, at
    its end, for every refusal it holds (HT-R-002). It runs no program
    but to ask these questions: every call it makes is checked, whole,
    against the list its module's needs give, a narrower check than the
    updater's other runs have. A question can itself start a service
    that is stopped, as any `docker` command can start Docker through
    its socket, and the site with it. So a program that answers through
    a service names it, and is asked only once systemd says the service
    runs; otherwise the check refuses, and says how to start it. It
    reads nothing of the product's own, so it works on a server where
    the updater was never set up, and where the site is stopped. It
    exits 0 when no check refuses (a warning does not), 1 when one does
    or an error stops it, 128 plus the signal when a signal ends it, and
    64 for a usage mistake ([A run](#a-run), Exit status).
  - *Why:* the one-off migration (P-12), which has only the updater,
    and an operator weighing a host need the platform verdict without
    an install.
  - *Test:* on fake hosts that pass and fail each check,
    `--check-host` reports the same platform verdicts as an install
    would (but for the end date, which on an installed host P-2d warns
    of rather than refuses), the updater's also its product's programs,
    clock and endpoints, and records no host operation.
- *(Proposed, #3526)* **What an update would install.**
  `parishkit-PRODUCT-update --check` finds the release an update would
  install ([Resolution](#resolution)), verifies its record and its image
  ([Verification](#verification), steps 3 and 4), and says what it would
  install, or why nothing. It never replaces the updater and takes no
  server-wide lock. Unlike `--check-host`, it needs the product's
  layout: it takes the product's intent and deployment locks, since it
  uses the updater's working directory (HT-R-018) and keeps the pinned
  cosign, which it may download, the one change it makes; and it writes
  the update log, rotating it when full (HT-R-030). It exits 0 when it
  would install a release or none newer is published, 1 when it would
  not or anything else stops it, and 64 for a usage mistake, as every
  run of the update tool does ([A run](#a-run), Exit status). Until
  Stewardship's update hooks exist (slice 6), it takes the running
  release to be the updater's own and applies neither the deferral nor
  the failed marks (HT-R-015, HT-R-032), and says so.
  - *Why:* an operator, and a release's own tests, can see what the
    timer would install, verified as it would be, without installing it.
  - *Test:* with fakes, the walk's choices and every refusal, a valid
    signature of another tag, another workflow and another repository
    among them; in CI, real cosign against a recorded release, offline.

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

It is `parishkit.hosttools.distro`
([#3611](https://github.com/epiphany40223/parishkit/issues/3611)), chosen
by the family of the release the platform check found, never by probing
the host for a package manager again. Each family's layer installs the
packages it is given, says which are missing, and applies P-20. Every
call is supervised and time-limited
([PS-R-012](../process-safety/spec.md#limits-stopping-and-reaping)) in
the tools' fixed `C.UTF-8` locale. No product calls it yet: the
installer (slice 8) is its first caller. *(Proposed, #3611)* Where this
section leaves a detail open, the layer takes the simplest reading:

- **apt** installs as Sync's installer does (`--no-install-recommends`,
  `--no-remove`, the configuration files an administrator changed
  kept). It tries again every 5 s, for at most 600 s in all, while it
  cannot get apt's lock, since apt waits for dpkg's lock but not for its
  lists'. **dnf** refreshes its metadata first and installs no weak
  dependencies; it waits for its own lock with no limit of its own, so
  the call's limit bounds that wait, and it runs without `-q`, which
  would hide its line saying so (dnf 4's behaviour). Neither removes a
  package, so a conflict refuses, and neither empties its package cache
  afterwards. A failure names the command, quotes its last five lines,
  and says what to do; a stopped `apt-get update`, which runs no dpkg,
  does not send the operator to `dpkg --configure -a`.
- **Every firewall** of the three is looked for, whatever the family, and
  each active one is opened. Whether firewalld or nftables is active is
  asked of systemd, since its own client can start its service; one
  still starting (`activating`) refuses, asking for the installer to be
  run again once it is up, and is never started.
- **firewalld:** TCP 80 and 443 in its default zone, at once and in its
  saved configuration, with no reload, which would drop rules others
  made at run time. The report says to open them in the zone of the
  public interface too, if that is another.
- **nftables:** an accept rule for TCP 80 and 443, with a comment by
  which a re-run finds it and adds none, is appended to each base chain
  of the `inet` family that filters on the input hook with a policy of
  drop, outside the tables of firewalld, fail2ban (`f2b-table`) and
  Podman's netavark. Only such a chain would stop the ports, and only
  there can the rule undo no other rule: in a chain whose policy
  accepts, an accept ahead of another tool's denials (fail2ban's bans)
  would let a banned address through. Appended, the chain's earlier
  rules (an operator's blocklist) still apply, and a rule there that
  drops the traffic still comes first, which the report says. Other
  families' tables are left alone: iptables-nft keeps its tables there,
  and a rule nft adds to one breaks iptables' reading of it. Every
  input chain left alone whose policy is drop is named in the report,
  since it may still stop the ports. The layer lists the chains
  (`nft --json list chains`), never the whole ruleset, whose sets can be
  large, then reads only each chosen chain for the comment, all before
  any change. The rule is added to the running rules only, since the
  service's file is the operator's, so the report names that file and
  asks for the same rule there, or it is gone at the next reboot. An
  active nftables with no such chain is reported and left as it is.
- **To confirm on a real image (P-2e):** dnf 4's line for a lock it
  waits for; apt 3's and dpkg's words for a lock and an unknown
  package, on Debian 13 and Ubuntu 26.04; and nft's JSON, which the
  host's run writes in one file with nft's standard error, so the layer
  reads the one line that is a JSON object, nft writing its answer on
  one line after any warning, including on a host with Docker's
  iptables-nft rules.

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
  check, and an update from the previous release, a refused release
  and a failed update. Containers cannot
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
  - `release.json` (see [The release record](#the-release-record)) and
    `schema-fingerprint.json`, the schema the release leaves behind
    ([HT-R-045](#the-schema-fingerprint)), each with its sha256 in
    `SHA256SUMS` and its build-provenance attestation as a Sigstore
    bundle asset;
  - from the installer's first release on (the updater ships first,
    see [Order of work](#order-of-work)), the installer zipapp,
    `parishkit-PRODUCT-install-X.Y.Z.pyz`, its sha256 in `SHA256SUMS`,
    and its build-provenance attestation as a Sigstore bundle asset;
  - and with it the one-command script (below, "the bootstrap script"),
    `parishkit-PRODUCT-install-X.Y.Z.sh`, with its own sha256 in
    `SHA256SUMS` and its own build-provenance attestation, as the
    installer has.
- **Stewardship's release workflow** (`.github/workflows/release.yml`)
  gains what Sync's has and it lacks today: the cosign signature, the
  SBOM, attestations pushed to the registry and `release.json`; and, as
  both products' workflows do, the attestations of `release.json` and
  the schema fingerprint.
  Stewardship's releases stay marked Latest; Sync's never are.
- **Who makes the release:** Release Please tags it and creates the draft,
  with the changelog as its notes; the product's release workflow adds the
  assets and publishes the draft, without `--clobber`
  ([Versioning and releases](../intro/spec.md#versioning-and-releases)).

### The one command

*Decided (2026-12-14, #3216):* a new VM is installed with one command of
the form `curl -fsSL <version-pinned URL> | sudo bash`, which asks what
it needs.

- **What the one command trusts.** TLS to GitHub and the integrity of
  the release's assets, as a browser download does. Nothing on the host
  can check the piped script before bash runs it, so whoever can write
  the release's assets (repository write access, or a compromised
  release-workflow token) can replace it, stamps included; its own
  checks (HT-R-008) stop a corrupt download or a swapped installer or
  cosign, not a swapped script. "Version-pinned" means one release tag;
  until immutable releases (P-23) are on, a release made again under
  the same tag would serve new assets at the same URL.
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
  ([HT-R-033](#host-state-and-locks)), which exists on every host the
  installer meets, since the updater ships first (see
  [Order of work](#order-of-work)). An older release is refused (no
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
  mode, no tests and no runbook text. *Proposed:* its steps, in this
  order, each stopping the migration when it fails; the scripted
  upgrade stays the host's upgrade path until step 3, and its last run
  delivers a release that carries the updater (slice 6's or later,
  [Order of work](#order-of-work)):
  1. Verify that release's image with cosign (HT-R-017), extract its
     updater zipapp to a temporary directory and run
     `update --check-host` (HT-R-036) from there, so nothing is
     installed on a host that fails. Every platform check must pass.
  2. Install the updater and its timer out of the verified image
     ([HT-R-028](#timer-and-policy)), the timer not enabled, and make
     HT-R-018's directories. The policy directory already exists (the
     host half makes it, [Stewardship](#stewardship)); check its owner
     and mode (P-9).
  3. End the nightly scripted deploy for this host. From here no
     scripted upgrade runs against it.
  4. Run `update --check-schema` (HT-R-042, read-only), given P-13's
     runtime root and YAML path. A difference stops the migration: the
     nightly deploy is restored, and the difference goes to the
     Administrator, whose remedy is a later release delivered by that
     deploy (HT-R-042), before the migration is run again.
  5. Run `update --record-running --root ROOT --yaml YAML`
     ([HT-R-033](#host-state-and-locks)), which writes `state.json`
     under the locks; its install ID is the deployment UUID.
  6. The Administrator saves the update settings in the portal: the
     window and its time zone, the deferral, and the campaign hold
     (chosen, not defaulted, since the installation's campaign runs in
     January). `update --check-host` must print that policy.
  7. Enable the timer.

## Releases

### The release record

`release.json` is a release asset, used only once its attestation is
verified ([Verification](#verification) step 3; Sync's
[R-OTH-6](../sync/host-tooling/spec.md#other-safety-requirements)
trusted only the image digests). Each product keeps its own image
fields (Sync's are in its
[deployment spec](../sync/deployment/spec.md#release-and-image);
Stewardship's name its application image and the PostgreSQL, Valkey and
Caddy images it pins, each by digest) and every product adds:

- `product` and `version`;
- `upgrade`, what the release needs to be installed:
  - `min_from_version`: the oldest running version it upgrades from
    unattended, the product's floor ([HT-R-015](#resolution)): the
    oldest release whose database the product's tests upgrade to this
    one. The updater adds its own requirements on the running release,
    such as host files in its image and a schema fingerprint to compare
    the database with
    ([HT-R-042](#checks-before-and-after-a-change)), which a release
    at the floor may lack: Stewardship's first floor, 1.52.0, has
    neither;
  - `schema_change`: whether its upgrade may change the database (the
    product's live check still decides);
  - `manual_prerequisites`: a list, empty for a release that installs
    unattended, and taken for a new major version from the repository's
    prerequisites file ([P-16](#resolution)); each entry has an ID, its
    guide section, a kind (`input`,
    a value to supply, or `action`, an external action to confirm, such
    as a DNS change), a validation (a type and bounds, and optionally the
    product's `validate_prerequisite` hook), `secret` (true or false),
    and a phase: `before` (needed before the site goes down: the
    default, and strongly preferred) or `during` (possible only while
    the site is down: a last resort, which the release notes justify),
    with, for `during`, the step it waits at and its time limit
    ([Manual prerequisites](#manual-prerequisites));
  - *(Proposed)* `accepted_schema_differences`: a list, empty for
    almost every release; each entry names the release whose
    fingerprint it is compared with (a running release, or a release
    that failed on a host, [HT-R-046](#host-state-and-locks)), an
    object (kind and name), the expected digest (`null` for an extra
    object), the live digest (`null` for a missing object), and the
    issue that explains it and records the Administrator's approval.
    Only HT-R-042's comparison reads it.
- `updater`: the updater zipapp the release's image carries, by its
  path in the image and its sha256, which the self-update checks
  ([HT-R-049](#updating-itself-first)). CI computes the sha256 from the
  zipapp copied out of the pushed image by its digest, as a host does.
  *Decided (2026-12-20, #3523), as built (#3582, #3584):* it also names
  the zipapp's `release`, which is always the record's own release (a
  host refuses a record that names another), and its `handoffs`, the
  hand-off numbers it accepts ([HT-R-050](#updating-itself-first)), a
  non-empty list of whole numbers from 1, so that an updater can tell,
  before it copies anything, whether the new one takes its hand-off. A
  host holds the list to that form when it reads the record, and a run
  that would update itself refuses, before it copies anything, a list
  without the hand-off number the running updater gives.
  Before it names the sha256, CI holds the copy out of the pushed image
  to a rebuild of the zipapp from the tagged commit, and names the
  sha256 of that copy, so the image never vouches for its own updater.
  A host notes and ignores a field of `updater` it does not know, as it
  does one at the top level or in `upgrade`.

*Decided (2026-12-20, #3523), as built (#3582, #3584):* a record
without `updater` of a release no newer than the running updater's own
names no newer updater: a run does not update itself for that release
([HT-R-048](#updating-itself-first)). Every record from before the
first release whose image carries the updater is one, and records are
never rewritten, so this reading stays. A record without `updater` of a
newer release is a defect, since every release from that first one on
names its updater: the run refuses it, before it copies anything,
rather than let the running updater run a release it does not know.

*(Proposed)* The fields an updater reads to choose a release and update
itself keep their names and meanings in every later release, since an
older updater, or a newer one, reads them
([HT-R-048](#updating-itself-first)): `product`, `version`,
`upgrade.min_from_version`, whether `upgrade.manual_prerequisites` is
empty (P-16's "later releases wait behind it"), the product's own image
digest and `updater`. An updater about to hand over reads no other
field, and pulls only the product's image; the new updater reads the
rest, the paired images among them. The signatures and attestations
likewise stay verifiable by the cosign pinned in every updater from the
floor ([#3517](https://github.com/epiphany40223/parishkit/issues/3517))
on, since an older updater verifies a newer release before it hands
over. The release workflow verifies each release with each of those
pinned cosign versions (a short list: the pin moves rarely), and a
format that needs a newer cosign waits until the floor has moved past
every updater that pins an older one.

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
    one; a `release.json` that fails verification stops it before any
    of its fields is read.
  - **The floor.** *Decided (2026-12-19, #3517; it starts at 1.52.0,
    the first signed release):* `min_from_version` is the product's
    floor: the oldest release the new one is tested to install over, a
    constant in the repository, never newer than the previous release.
    It is raised only in the pull request that needs it, with the
    reason. The full CI run a release requires proves the upgrade's
    database from the floor and from the previous release; the release
    workflow's own schema gate ([HT-R-045](#the-schema-fingerprint))
    starts from the previous release only. A withdrawn release
    ([P-5](#resolution)) may be the floor, since hosts run it, so no
    record strands a host on one.
    - *Built for Stewardship (#3517):* the floor is `UPGRADE_FLOOR` in
      `tools/release_tags.py`. `release.sh` refuses to merge a release
      pull request whose tree breaks the floor's or the prerequisites'
      rules (P-16, below), and `release.yml`'s `check-tag` job refuses the
      same before anything is built, as well as a floor that is a draft
      or no release at all; `tools/ci/release_record.py` writes the floor
      into the record. The full CI run a release requires runs the
      upgrade-parity test from both the previous release and the floor
      (once when they are the same).
    - *Test:* a record for a release above the floor names the floor; a
      floor at or above the release, or newer than the previous release,
      is refused, and a withdrawn one is not; the upgrade-parity test
      runs from each starting point.
- **HT-R-016 No downgrades.** Neither tool installs a release older than
  the running one, except the product's own rollback to the release it
  replaced.
- **HT-R-032 A failed release is not retried by itself.** When an update
  to a release fails after its barrier (rolled back, or left for a
  person), the updater records that release as failed on this host, in
  `state.json` and the status file (the release, the time, the step that
  failed and the outcome). No later run, in any window, tries that
  release again automatically; the updater resolves only releases newer
  than it, and none is eligible until one is published. The mark clears,
  logged, only when that release itself runs: a person's explicit retry
  of it succeeds (`update --now --to` it, P-21, or `--resume`, HT-R-046)
  or `--record-running` records it. Nothing else clears it; a restore to
  an older release keeps it (HT-R-033). Meanwhile the portal's Home tells
  which release failed, when and at which step, and that only a newer one
  is tried by itself (Stewardship's words:
  [Home](../stewardship/admin-portal/spec.md#home-page)), the update log
  says the same at each check, and the failure's own notice (HT-R-026) is
  not repeated each window. *(Proposed)* Home says nothing of it once that
  release or a newer one runs, though the mark stays, and says first what
  needs a person more: a site held for one (HT-R-031), checks that stopped,
  or a server that could not install updates when it last looked. So a
  check that finds no eligible release only because one is marked failed
  ends as one with nothing to install, never as a refusal. A refusal
  before the barrier (busy, disk, a manual prerequisite) is not a failure,
  nor is a run abandoned with the release unchanged
  ([HT-R-035](#the-engine-and-its-hooks)); either is tried again as usual.
  *(Proposed, #3577)* That holds when undoing it fails too: a
  `barrier_off` that fails after a deferral or an abandonment leaves
  the site held for a person but marks no release, since its change
  never began. *(Proposed, #3574)* A timer run leaves it to the next
  firing instead, held for nobody yet (HT-R-046).
  - *Why:* without it a release that fails is still the newest eligible
    one, and every window would take the site down, take a pre-upgrade
    backup and fail again.
  - *Test:* after a failed update a resolution with no newer release
    finds nothing, a newer release is eligible, a successful
    `--now --to` the failed release clears the mark, and a restore to
    the replaced release keeps it.
- **P-4, deferral.** *Decided (2026-12-14):* releases are installed only
  once at least N days old. *Decided (2026-12-15, #3216):* N is 2 days
  by default and the Administrator can set it from 0 to 30. With N = 0
  there is no age wait: a release installs at the first check inside
  the window after the updater sees it. An Administrator who wants
  releases as soon as possible sets N = 0, an hourly cadence and a wide
  window ([HT-R-029](#timer-and-policy)).
- **P-5, withdrawing a release.** *Decided (2026-12-15, #3216):* a bad
  release is withdrawn by marking its GitHub Release a prerelease, with
  the reason in its notes; updaters skip it, and its installer refuses
  to install it. A host running it moves to the next newer release once
  one is published, skipping the deferral; until then it stays on the
  withdrawn release (no downgrade, HT-R-016), and Home warns that the
  running release was withdrawn, with the reason. Whether immutable
  releases (P-23) still let a published release be marked a prerelease
  is to confirm in GitHub's documentation before they are turned on; if
  not, P-5 returns to the Administrator first. A host whose checks are
  off (P-21) learns of a withdrawal only from a hand-run `update --now`.
- **P-16, manual prerequisites.** *Decided (2026-12-14):* a major
  release or a long migration needs no manual go-ahead. *Decided
  (2026-12-15, #3216):* a release whose `manual_prerequisites` is not
  empty (operator input the updater cannot supply, such as Stewardship's
  users upgrade or a PostgreSQL major version) is not installed until
  they are supplied, with a notice naming the guide section to follow,
  which stays until then; later releases wait behind it.
  - **P-16b, supplying them.** *Decided (2026-12-15, #3230):* the
    engine collects them, and each product only declares them
    ([Manual prerequisites](#manual-prerequisites)).
  - **Declared for every major version.** *Decided (2026-12-19,
    #3517):* a release with a new major version names its manual
    prerequisites in the repository's prerequisites file, or states
    there that it has none; the release workflow refuses it otherwise.
    - *Built for Stewardship (#3517):* the file is
      `tools/stewardship-release-prerequisites.toml`, one table per
      major version above the floor's, each entry of the form
      [The release record](#the-release-record) gives (its `kind`,
      `secret` and `phase` checked, and its guide a file under `docs/`).
      `release.sh` refuses to merge a release whose table is missing, and
      `check-tag` refuses it before anything is built. The entry goes into
      the record of each release that starts the major version (one
      after a failed X.0.0 too). A host on the floor's release may install
      any later release directly, so a release is refused while the floor
      is below a major version with prerequisites that the host would
      pass over: an earlier major version's, or, for a later release of a
      major version, its own. The floor is raised to that major version's
      first release once it is published; later releases wait behind it.
    - *Test:* a new major version with no entry is refused, and with one
      (empty or not) carries it in its record; a later release of a major
      version with prerequisites, or of a later major version, is
      refused until the floor reaches that major version.

### Verification

*Decided (2026-12-15, #3216):* every download is verified, with
cryptographic and attestation checks that prove it is a genuine
ParishKit artifact, before anything installs or runs it. The rules
that do it, in the order a host meets them:

1. **The bootstrap script** arrives over HTTPS only; its own attestation
   can be checked before root runs it on [the cautious
   path](#the-one-command), which says what the one command trusts.
2. **The installer and cosign** are checked against the bootstrap's
   stamped sha256 values, and the installer's provenance against the
   exact release identity ([HT-R-008](#the-one-command)).
3. **`release.json`** is checked against `SHA256SUMS`, and its
   provenance bundle with the pinned cosign against the exact release
   identity, before any field of it is used; the images it names are
   still verified on their own (step 4).
   *(Proposed, #3526: in place of the first clause, `release.json` is
   checked by its provenance bundle alone, with the pinned cosign
   against the exact release identity. The bundle binds the file's own
   sha256 to that identity, and `SHA256SUMS` would add nothing unless
   its own bundle were verified too, so the host does not read it;
   `SHA256SUMS` stays a release asset for people and other tools. See
   [Rejected approaches](#rejected-approaches).)*
4. **The images** are verified with cosign, then pulled and run by
   digest only (HT-R-017, below).
5. **The updater and Stewardship's host half** come out of that
   verified image ([HT-R-028](#timer-and-policy), P-11); a new updater
   is also checked against `release.json`'s sha256 and tried before it
   replaces the running one ([HT-R-049](#updating-itself-first)).
6. **The schema fingerprint** is checked as `release.json` is (step 3)
   ([HT-R-045](#the-schema-fingerprint)). *(Proposed, #3526, with step
   3: by its provenance bundle alone, not against `SHA256SUMS`.)*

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
  | State, records, hold | `/var/lib/parishkit-PRODUCT/` |
  | *(Proposed)* Status, which the portal mounts (HT-R-031), and *(Proposed, #3622)* the update intent ([HT-R-053](#maintenance-barrier)) | `/var/lib/parishkit-PRODUCT/status/` |
  | *(Proposed, #3622)* Holds, one directory for each service that takes them ([HT-R-053](#maintenance-barrier)) | `/var/lib/parishkit-PRODUCT/holds/SERVICE/` |
  | Host configuration and the update policy | `/etc/parishkit-PRODUCT/` |
  | Locks | `/run/parishkit-PRODUCT-install.lock`, `.intent`, `/run/parishkit-PRODUCT-command.lock` |
  | Server-wide update lock (every product) | `/run/parishkit-server.lock` |
  | Logs | `/var/log/parishkit/PRODUCT-install.log`, `/var/log/parishkit/PRODUCT-update.log` |
  | *(Proposed)* Library: the pinned cosign | `/usr/local/lib/parishkit-PRODUCT/` |
  | *(Proposed)* The tools' working directories: downloads, cosign's `HOME` | `/run/parishkit-PRODUCT-install/` (installer), `/run/parishkit-PRODUCT-update/` (updater), each made fresh by each run and removed at its end |

  Sync's tools today have this form for their state, configuration,
  locks and library, but not for their log (Sync's
  [install log](../sync/host-tooling/spec.md#durability)), which moves
  only when the shared tools take over Sync
  ([Order of work](#order-of-work), slice 11), and they take no
  server-wide lock, which the shared updater does, until their first
  build once Sync's work resumes (slice 3). Every run
  that changes a product takes the server-wide lock first, before the
  product's own locks, so two products' tools never change one server
  at once (P-14). *(Proposed)* An updater never waits long for it: a
  timer run that finds it held ends deferred (HT-R-035), tried again at
  the next firing inside the window, and `--now` waits about five
  seconds, then refuses, naming `fuser`. A killed updater's lock holder
  keeps the server-wide lock with the deployment lock (Sync's
  [R-LCK-8](../sync/host-tooling/spec.md#locking)), so no other
  product's run starts while a held call may still act: the deployment
  lock at the holder's first descriptor and the server-wide lock at the
  next, where a host command's holder has its own lock, and never the
  intent lock. The updater's holder mode, as Sync's, proves it holds
  both, exclusively, before it starts anything.
- **HT-R-019 One protocol.** The installer and the updater change a
  host under one protocol, the one Sync's
  [Updater](../sync/deployment/spec.md#updater) gives as "the
  installer's protocol", over Sync's
  [state files](../sync/host-tooling/spec.md#state-files) and
  [locks](../sync/host-tooling/spec.md#locks), with the product's image
  fields in place of Sync's. *(Proposed)* The shared tools keep Sync's
  field names. On success the core writes `state.json`'s `release`,
  `version` and the product's image fields from the target's verified
  record (its own image under the field its module names, Sync's
  `sync_image`, and each image the record pins under the record's
  field), and keeps every other field. The `changing` record is Sync's
  change record (the release, version and image it goes from and to)
  with HT-R-046's fields beside them: the run ID, the time, the stage,
  `migrations`, `writers_stopped`, `background` and `failed`. Their
  names are an interface between releases (HT-R-031, HT-R-051).
  *(Proposed, #3574)* A timer run's record also names its `turn`
  ([Timer and policy](#timer-and-policy), A turn), and on success the
  core writes it to `state.json` as `turn_used`, so a run that
  installed and was killed, or could not write the status file, still
  used its turn. A run that undoes a timer run's change writes the turn
  there too, before it removes the record.
- **The start hold** is the product's: Sync's unit condition
  ([installer](../sync/deployment/spec.md#installer)); for Stewardship,
  services stopped by the change stay stopped across a reboot (its
  `unless-stopped` policy does not restart a stopped container) and the
  `changing` record refuses any other run.
- **HT-R-033 One upgrade path; recovery tools under the same locks.**
  *Decided (2026-12-15, #3216, P-24).* On a host with the tools'
  `state.json`, no tool may change the product while the installer or
  updater does, or leave `state.json` naming a release that does not
  run, except (since 2026-12-19) a recovery tool, which names
  `--record-running` instead (below). A host without `state.json` (the
  local environment) is unchanged.
  - **P-24, one upgrade path.** *Decided (2026-12-15, #3216):* there is
    a single upgrade path, the updater's engine. It runs from the timer,
    or by hand as `parishkit-PRODUCT-update --now`, which installs the
    eligible release, or with `--to X.Y.Z`, which names the target (P-21
    says what a hand-run skips). Stewardship's separate scripted upgrade
    (`tools/stewardship-upgrade.sh`, run over ssh) retires once the
    updater ships (*Proposed:* once the one existing installation has
    moved to it, [Order of work](#order-of-work) slice 7); its host half
    stays, as the engine's first coarse `change` hook (P-11) and in the
    local environment's `deploy`. The deployment runbook's manual
    upgrade procedure then becomes a pointer to `update --now`, with no
    copy kept (the [hook contracts](#the-engine-and-its-hooks) are the
    reference); its manual-prerequisite sections (such as the users
    upgrade) stay, as P-16's guide sections.
  - **Recovery tools.** Stewardship's scripted rollback and
    `pk-restore` are recovery tools, not upgrades. *Decided (2026-12-19,
    on #3216; written in
    [#3550](https://github.com/epiphany40223/parishkit/issues/3550),
    replacing P-24's update of `state.json`):* a recovery tool takes the
    locks and, when it ends, names `--record-running` (below) as the next
    command; it does not write `state.json`, nor any other file of the
    tools, so each keeps one writer. It takes the server-wide lock, then
    the intent and the deployment locks of
    [HT-R-018](#host-state-and-locks), exclusively and for its whole run,
    and refuses, before anything changes, when:
    - another run holds one of them, naming it, after a short wait
      (*Proposed:* five seconds for each);
    - the `changing` record is not marked failed (HT-R-046). It goes on
      from a failed one, the catastrophic path, and leaves it for
      `--record-running` to remove;
    - *(Proposed)* `state.json` is missing, or it or the `changing`
      record is damaged or open to change by a user other than root.

    *(Proposed)* A host counts as having the tools' state once its state
    directory holds `state.json`, a `changing` or a `handoff` record, or
    cannot be looked into; the directory alone, which
    [P-12](#re-runs)'s step 2 makes earlier, does not count. On any other
    host the tools behave, and print, as they always did. A `handoff`
    record is no reason to refuse: its run stopped nothing (HT-R-051).

    *(Proposed, [#3555](https://github.com/epiphany40223/parishkit/issues/3555))*
    A recovery tool killed outright keeps the locks until the call it was
    waiting for has ended (in a subshell of it that makes several, the last
    of them), as the updater does through its holder
    ([R-LCK-8](../sync/host-tooling/spec.md#locking)). Here the call's own
    `timeout` is the holder: it has the locks beside the tool, waits for
    the call, and ends it at its limit and grace. The command it starts,
    the Docker client, gets none (R-LCK-11). *Known and accepted:* a KILL
    to that `timeout` as well lets them go at once, as one to the updater's
    holder does; and once a client was ended at the limit, its one-off
    container, or a statement PostgreSQL was still running, may work on. No
    tool is left to remove that container, so a person looks with
    `docker ps` before a repeat.
  - **After a recovery run: two rules that no guard meets yet.**
    *(Proposed; for the slice that brings `--record-running`.)*
    - The updater refuses every update from the start of a recovery run
      until `--record-running` has run. The backstop (below) does so only
      while another release runs than the one recorded: it does not see a
      restore of the same release (its Restore review still open, say),
      nor a recovery run that failed or was killed part-way.
    - A release that a person rolled back from is not installed again by
      itself. HT-R-032 marks only an update that failed, so once
      `--record-running` has recorded the older release, the one just
      left is the newest eligible one again. *(Proposed, #3577, met
      there):* `--record-running` marks as failed (step
      `record-running`, outcome `rolled back from`) the newest of the
      release `state.json` named before it and the failed `changing`
      record's target, if any, when that is newer than the one it
      records, unless a mark already names it or a newer release. The
      record's target counts since a change that failed or was cut short
      past the point of no return leaves `state.json` naming the release
      it went from. The first rule stays open.
  - **The scripted upgrade** refuses a host with the tools' state, naming
    `update --now`, before anything stops. *(Proposed, #3550)*
    `STEWARDSHIP_BESIDE_UPDATER=1` overrides that, as the way back while
    the updater is new. It lifts this refusal alone: the upgrade then
    keeps the recovery tools' rules above. Only the host half can see the
    state, so the laptop half passes the variable on and ends with the
    host half's refusal. The updater's own run of the host half (its run
    ID, [HT-R-047](#the-host-half-under-the-updater)) is none of these:
    the core holds the locks and wrote the record, so the script asks for
    neither.
  - **The development deploy and the image clean-up.** *(Proposed,
    [#3556](https://github.com/epiphany40223/parishkit/issues/3556))* On
    a host with the tools' state, `tools/stewardship-dev-deploy.sh` and
    `tools/stewardship-prune-images.sh`, which a person or the scripted
    upgrade runs, take the same locks as a recovery tool for their whole
    run, and refuse when it refuses. Looking alone would not do: an update
    could start just afterwards, and the clean-up remove the image it has
    pulled. A dry run of the clean-up, which removes nothing, takes no
    lock and reads no state. They name no next command. Killed outright,
    both keep the locks as a recovery tool does, and the call gets none.
    What keeps them is the subshell that waits for the call: the `$(...)`
    around each call of the clean-up, and one of the deploy's own. The
    deploy's calls have no time limit, so one that hangs keeps the locks
    until a person ends it. That is enough for a tool for use before
    launch.
    *Open:* after a deploy of a checkout, what `state.json` should say,
    since no release runs that `--record-running` could record; and
    whether the deploy should refuse every host with the tools' state
    instead. The Administrator decides; until then the backstop refuses
    the next update. A released image that it deployed can be recorded.
  - **Backstop.** Every updater run first compares the release
    `state.json` names with the image the product's running containers
    were created from; a difference with no `changing` record is a
    refusal, with a notice naming both and the way to record the
    running release once a person has found why it changed.
    *Proposed:* that way is `parishkit-PRODUCT-update --record-running`,
    from the updater's first release, so the remedy exists before the
    installer does. Under the core's locks, with no `changing` record or
    one marked failed (HT-R-046), it reads `running_release`, verifies
    that release's image as HT-R-017 does (so only a genuine release is
    recorded), writes `state.json` naming it (on a host without one,
    with `--root` and `--yaml`, P-13, and the product's install ID),
    removes a failed record only once HT-R-027's HTTPS check passes,
    and logs each change; it changes nothing else. Once the installer
    ships, its repair re-run (HT-R-013) does the same.
    *(Proposed, #3577, as built):*
    - It is given alone, and refuses a host without `state.json`: the
      first one stays [P-12](#re-runs)'s step by hand until `--root` and
      `--yaml` come with the installer's slice.
    - It names the running image's release from the image itself (its
      version) and that release's verified record, which must name the
      image, then checks the image as HT-R-017 does. So a release the
      backstop could not name is recorded too.
    - In place of the HTTPS check, it records nothing until the
      product's `serving` hook says the site serves as that release, with
      a failed record or without one; then a failed record is removed.
      Stewardship's checks every service of its image (`web`, `worker`,
      `mail-dispatch`, the scheduler): their images and health, the
      scheduler's debug setting and sources, and, after a failed change
      whose migrations began, that release's upgrade check. Without the
      hook it records the release only where no failed record is; behind
      one it records nothing and keeps the record.
    - *(Proposed, [#3608](https://github.com/epiphany40223/parishkit/issues/3608),
      as built)* It adds no `updater` to `state.json` (one already there
      is kept): it puts no updater in place, and every tool tells the
      installed updater from its own file
      ([HT-R-051](#updating-itself-first)). It sends no notice.
    - The failed mark is cleared, as on success (HT-R-032).
  - *Test:* each recovery tool, on a fake managed host, waits for and
    then refuses held locks, refuses a `changing` record not marked
    failed and state it cannot read, goes on from a failed record, leaves
    every file of the tools as it was and names `--record-running`; killed
    outright during a call, it keeps the locks until that call ends, fails
    or reaches its limit, and no longer, and no call gets one; on a host
    without the tools' state it takes no lock and prints nothing new; the
    scripted upgrade refuses a host with that state unless the variable is
    set, and the updater's own run of the host half goes on; the
    development deploy and the clean-up hold the locks at every Docker
    call, and until it ends if they are killed, and refuse as a recovery
    tool does, and a dry run of the clean-up goes on; once its two
    rules are met, after a restore of the same release, and after a
    recovery run cut short, a timer run refuses until
    `--record-running` has run, and then does not pick the release rolled
    back from; the updater refuses a `state.json` that names another
    release than the running one, and `--record-running` records a
    verified running release, refuses an unverified one and keeps a failed
    record while the HTTPS check fails; an installer re-run with a newer
    release is refused, naming `update --now`.
- **HT-R-046 An unfinished change.** *(Proposed, applying P-7 and the
  fail-forward policy: a person decides.)*
  - **The record.** The core writes the `changing` record before
    `barrier_on`, naming the run, the running and target releases, and
    updates it as the run goes on: the stage (`barrier`, `backup`,
    `change`), whether the writers are stopped (from `quiesce`, or the
    coarse hook's report), and from `change`'s report `migrations`
    (`none`, `partial` or `finished`; a kill in `change` with no report
    is `partial`) and whether a background service started; *(Proposed,
    #3574)* and `barrier`, false once `barrier_on` found nothing to stop.
    Outside a resume, a deferral or an abandonment removes it after
    `barrier_off`, and success as the new release is recorded (HT-R-019);
    a failure left for a person marks it failed and keeps it.
  - **The next run** reads it in stage 1 and again under the locks. A
    record whose change never started (a run cut short in the barrier
    or the backup) is undone as an abandonment, logged and notified, and
    the run goes on. Undoing it starts every service the cut-short run
    had stopped, not the scheduler alone. Under P-11's coarse hook the
    progress file says whether the change had started, and HT-R-047 how
    to undo it. A record at `change` that is not marked failed (a run
    killed mid-change) is marked failed now. A failed record is a
    refusal that changes nothing and leaves the site as it is: it names
    the target, the stage, the time and the commands below, the log
    says so at each check, and the portal's alert is repeated at most
    once a day ([Stewardship's](../stewardship/background-processing/spec.md#the-servers-updates)).
    No timer run, and no newer release, goes past it.
    *(Proposed, #3577, as built):*
    - A record whose target `state.json` already names is removed: its
      run recorded the release and was cut short before it removed the
      record.
    - At `barrier` or `backup`, undoing is `barrier_off`, which starts
      the scheduler even if the run had not stopped it yet: the record
      does not say. *(Proposed, #3574)* But it starts nothing when the
      record's `barrier` is false: `barrier_on` found nothing running to
      stop, as when a person had stopped the scheduler. A record without
      the field (an older updater's, or a run cut short before it
      looked) cannot tell, and the scheduler is started.
    - At `change`, the product's `undo` hook decides. If it says the
      change had not begun, the record is undone, logged; otherwise it
      is marked failed. A module without `undo` has it marked failed.
      A timer run differs (below).
    - A run cut short before the change began says so, naming the next
      run and `--record-running`.
    - Under `--resume` an undone record leaves an ordinary update to the
      record's target. `--record-running` undoes one too, then records.
    - The refusal names `--resume`, `--resume --to TAG` and
      `--record-running`, and says when this run marked the record.
    - *(Proposed, #3590)* An undone record is logged, not notified: what
      was stopped runs again, so there is nothing for anybody to do, and a
      product whose updates keep failing tells of that itself
      ([Stewardship's](../stewardship/background-processing/spec.md#the-servers-updates)).
    - A record left by an interrupt while the next run settles it holds
      the site in the status file as any record does.
    - *(Proposed, #3574)* The timer's run is such a next run at every
      firing, also outside its window, with checking or installing off,
      held, or with a clock not synchronized: it settles the record
      first, and only then does its policy decide whether it goes on.
      Undoing installs nothing, and what the cut-short run had stopped
      must not wait for the next window. A record that was the timer's
      names its `turn`, which stays used
      ([Timer and policy](#timer-and-policy), A turn), so the change is
      tried again in the next window, not at once.
    - *(Proposed, #3574)* A timer run that cannot undo a change now
      leaves its record unmarked, and the next firing tries again. Only
      `undo`'s own word that the change had begun (or a module without
      `undo`) marks it failed. A `barrier_off` that fails, or an `undo`
      that gets no answer, says nothing of the change, and may pass: just
      after a reboot, the site's services may not be healthy yet. So may
      a timer run's own `barrier_off` that fails after a deferral or an
      abandonment: that run ends abandoned, its record unmarked.
      - It does not go on for ever unseen. Each try is logged with what
        failed, and ends refused. The status file says so (its last
        check, HT-R-031), with the site not held for a person, since the
        next firing needs none. A portal that runs shows that at once and
        alerts once it has lasted, as for any update the server cannot
        install
        ([Stewardship's](../stewardship/background-processing/spec.md#the-servers-updates):
        20 hours). But what shows it or sends that alert may be among what
        the cut-short run had stopped, which stays stopped until a try
        works. So the engine also calls `notify` (HT-R-026) at the first
        failed try, and not again while the next ones fail too, whatever
        fails in them; a timer run's own failed `barrier_off`, above, is
        such a first try. With the site down that notice is the only word
        of it.
      - A run by hand marks the record failed as before: its next run is
        a person's, who sees it.
      - A container runtime that does not run is such a failed try: a
        timer run never starts one
        ([Timer and policy](#timer-and-policy), The timer's run). No
        notice is asked for then, since sending it may start one; the
        first failed try once it runs asks for it.
      - A timer run that a signal ends before its change began leaves the
        site held for nobody in the status file: the next firing undoes
        it.
  - **Going forward.** `update --now --resume` continues the recorded
    change to its target; `--resume --to X.Y.Z` continues it to a newer
    release (the fix) whose `min_from_version` the record's running
    release meets. Either keeps the recorded pre-change copy and makes
    every check of stages 3 and 4, except the busy checks and the
    barrier when the record shows the writers stopped: then nothing can
    be in flight, so they would protect nothing (P-21). The comparison
    before the change follows `migrations`: `none`, with the record's
    running release's fingerprint; `partial`, none, logged, so the
    comparison after (HT-R-043) decides; `finished`, with the record's
    target's, accepting the new target's entries that name it
    (HT-R-042). A resume sets the record's target to the release it
    tried, and `migrations` from its own report, but never back to
    `none`: a resume that found nothing left to migrate, or did not get
    that far, keeps what the record says. Under P-11's coarse hook the
    host half is run again whole, which is safe to repeat. Success
    removes the record (HT-R-032 says when the mark clears); any other
    outcome (refused, busy, abandoned or failed) keeps it failed, never
    calls `barrier_off` and leaves the site as it was, logged as such.
    *(Proposed, #3577, as built):*
    - What runs is read from the site first (`running_release`): it must
      be the image the record went from or the one it went to. Another
      (one the scripted upgrade or a restore put there since) is refused
      before anything changes, naming `--record-running`, since going on
      would change it back, maybe to an older release (HT-R-016). A site
      that answers nothing (the change left it down) is taken as the
      record says, logged.
    - The running release is then the one the record went from (its
      image, named as HT-R-033's backstop names one), so the backstop
      does not run. A resume writes no new record, takes no pre-change
      copy and runs no `rollback`.
    - A departure from the rule above, for the Administrator to confirm:
      the busy checks and the barrier run in every resume, as in any
      run, since the record's `writers_stopped` may be stale (a recovery
      tool or a person may have started the writers again since). The
      product's `busy` answers at once while nothing that writes runs
      (Stewardship's does), so they still protect nothing only when
      nothing can be in flight, and no database partly migrated is
      asked.
    - Nothing a resume did is undone when it does not finish, its own
      barrier included; its last words say that what its barrier
      stopped may still be stopped.
    - A failure marks the release it tried as failed (HT-R-032).
    - `--resume --to` refuses a release older than the record's target.
    - Until the hand-off ([#3584](https://github.com/epiphany40223/parishkit/issues/3584)),
      a target that needs a newer updater is refused before anything
      stops. Stewardship's needs one when its host half speaks a
      contract this updater does not know.
    - Stewardship's preflight leaves out the running release's upgrade
      check once `migrations` began, since the database is no longer
      the running release's.
  - **Finishing by hand,** a person then runs `update --record-running`
    (above). **Going back** (the catastrophic path) is the scripted
    rollback or `pk-restore`, which go on from a failed record and leave
    it, so `--record-running` follows them too (HT-R-033).
  - *Why:* otherwise fail forward and the catastrophic restore start
    only by deleting the record by hand, and a run cut short after
    `barrier_on` leaves the scheduler stopped unseen.
  - *Test:* a record at `barrier` is undone and the run goes on; a timer
    run undoes it outside its window and with updates off too, and then
    installs nothing; one that cannot leaves it unmarked and the next
    firing undoes it, or alerts if none can for a day; one cut
    short in the backup has every service running again before that; a
    resume that migrates nothing keeps a recorded `partial`; one at
    `change` is marked failed; a failed one refuses every timer run, a
    newer release included; `--resume` runs the busy checks and the
    barrier unless the writers were recorded stopped, compares as each
    `migrations` state says and finishes it; `--resume --to` does the
    same to that release and records it as the target; a resume that is
    refused, busy, abandoned or fails keeps the record failed without
    `barrier_off`.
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
  [disk budget](../sync/deployment/spec.md#disk-budget). *(Proposed,
  #3549)* A directory `disk_needs` names may belong to the product's own
  account: the core only asks how much room its filesystem has. A link
  on the way to it is still refused.
- **HT-R-021 The installer's check.** The installer refuses a host with
  less free space, or less memory, than the product module's minimum;
  with another ParishKit product on the server (P-14), the minimums of
  both count.
- **P-15, Stewardship's images.** *Decided (2026-12-15, #3230):* after
  an update the host keeps the running release and the replaced one,
  plus one more (today four more), with the disk check before the pull.

## Maintenance barrier

- **HT-R-022 Not while busy.** *Decided (2026-12-14):* no update starts
  while the product is doing work an update would interrupt (for
  Stewardship a send, a task run or a message submission). The product's
  `busy` hook answers "busy" or "idle", with the reasons, by the running
  image's own check; busy defers the run. *(Proposed, #3549)* That it
  need not be a one-off of that image, as this said before: Stewardship
  asks its database's container, with the image's own query. *Decided
  (2026-12-21, #3622); not yet built:* work outside what `busy` sees (a
  backup, an off-site copy) will hold the run off through
  [HT-R-053](#maintenance-barrier)'s holds instead.
- **HT-R-023 Block, check again, then stop writers.** Once idle, the
  product's `barrier_on` stops new work from starting (Sync's
  maintenance mode; Stewardship's scheduler stop,
  [Stewardship](#stewardship)). Then the busy check runs again, since
  work can start between the first check and that point. If it finds
  work in flight, or work that started after the first check,
  `barrier_off` undoes the barrier and the run is deferred, with
  nothing changed. Only when it is still idle does `quiesce` let work
  in flight end (Sync's drain limit; Stewardship's stop grace) and
  stop whatever writes the product's data.
  - *Test:* work that starts between the first check and the barrier
    is found by the second check, and the run is deferred with the
    product running as before.
- **HT-R-053 The update intent and holds: the updater and critical work
  wait for each other.** *Decided (2026-12-21,
  [#3622](https://github.com/epiphany40223/parishkit/issues/3622), the
  Administrator's direction):* one general, two-way mechanism between the
  updater and the critical work an update would interrupt, not a lock for
  each kind of work. The updater tells the rest of the system that an
  update is about to start or is under way, so that new critical work
  holds off until it is done; critical work tells the updater it is busy,
  through the same mechanism for every kind. Neither
  need fully block the other, but either may delay the other: an update
  waits for critical work in flight, and new critical work may wait for an
  update that is starting or under way. *Decided (2026-12-21, #3622, the
  Administrator's answers to its design's four questions):*
  - **Running work finishes first.** An update never cuts a backup, an
    off-site copy, a send or a task short. It waits and tries again at
    every firing, 15 minutes apart, until the night's window ends (P-6).
    A backup or an off-site copy that falls due while an update is
    starting or under way waits, and runs as soon as the update ends.
  - **Put off night after night.** After three nights in a row put off
    by busy work, the server tells the Administrator, by an alert and on
    Home (HT-R-031's **Put off**); in the Administrator's words, it
    "does not hold back other work to force the update in".
  - **When it cannot tell.** Stage 2's cheap check logs a `busy` with no
    answer and goes on (as built in #3616). Before the barrier, no answer
    means no update at that firing: it is tried again 15 minutes later,
    and if it still cannot tell a day later the Administrator is alerted
    (HT-R-035's **Answers**). This settles #3616's open question.
  - **Long scheduled jobs hold back.** A product's long scheduled jobs
    that can wait (Stewardship's nightly ParishSoft refresh among them)
    hold back while an update is being prepared or is under way, and run
    after it, through the product's own "held, then caught up" handling,
    bounded by the update intent's end
    ([Stewardship's](../stewardship/background-processing/spec.md#refreshes-wait-for-an-update)).

  *(Proposed, #3622)* How, everywhere below. Both records are small files
  on the host, read and written by one standard-library module of the
  shared core, which runs in the updater and inside a product's
  containers alike, so the core needs no hook to read holds and Sync can
  use it unchanged. A product's module adds only static data
  ([HT-R-034](#the-engine-and-its-hooks)): its hold names and their
  words, each name's limit, the services that take holds and the account
  that owns their directories. In code that data is `hold_names`, since
  `hooks.Module.holds` already names the predicate that allows a held
  call. A *hold* here is this rule's record, not the campaign hold
  (P-17), the start hold or a site held for a person; the *update
  intent* is not HT-R-018's intent lock. A product whose module names no
  hold (Sync, while it is paused) reads and makes no holds directory:
  that is no hold, not no answer.
  - **The update intent** is `update-intent.json` in the status
    directory (HT-R-018), which the product's services that consult it
    mount read-only, as a directory (HT-R-031's **Who reads it**). Only
    the updater writes it, as root and atomically (a new file renamed
    into place), root's with mode 0640 and the status file's group (0644
    while a module names none), so every service that consults it can
    read it. Only a run that will install writes it: a timer run whose
    policy lets it install, `--now`, `--resume` and a handed-over run,
    never one that only checks, `--record-running` or `--install-self`.
    One at a time:

    ```json
    {"format": 1, "run": "RUN-ID", "phase": "preparing", "target": "stewardship-v1.54.0",
     "since": "2027-01-15T07:31:02Z", "until": "2027-01-15T08:31:02Z",
     "until_boot": 1234567, "boot": "BOOT-ID"}
    ```

    - `phase` is `preparing` (from stage 2 to the gate: nothing stopped,
      the site up) or `updating` (from just before the `changing` record
      on). Holders treat both alike; the phase is for the log and Home.
    - `until` is a hard end, which covers every step still to come in
      the part of the run the write is for, at each step's declared
      limit (HT-R-034), plus a fixed margin of 15 minutes. Written as
      `preparing` (at stage 2, and again at stage 3's start), it covers
      the rest of stages 2 and 3 and the gate's checks. Written as
      `updating`, it covers the whole rest of the run: `barrier_on`,
      `busy`, `quiesce`, `backup`, `change`, `start`, `health`,
      `resume`, `rollback` and `barrier_off`. A coarse hook's limit
      counts whole, and the stages it covers do not count again
      (Stewardship's `change`, with `quiesce`, `backup`, `start`,
      `health` and `resume` inside it, P-11), since the engine never
      reaches those stages' starts to rewrite it. No rewrite shortens
      `until` (or `until_boot`); a later one only extends it, but for
      a failed removal's fallback (**Removed**, below).
    - `until_boot` is the same end on the kernel's boot clock
      (`CLOCK_BOOTTIME`, in seconds, which every container shares, since
      Docker gives none a time namespace of its own). A reader that can
      read that clock judges by it, so a step of the wall clock neither
      ends the update intent early nor stretches it; one that cannot
      judges by `until`. `boot` is the kernel's boot ID
      (`/proc/sys/kernel/random/boot_id`, the same inside a container).
    - **Live** means that the file can be read, names this boot, and its
      end has not passed. A reader judges that by `boot`, `until` and
      `until_boot` alone, whatever the `format` says: no format number
      changes those fields' meaning, and a reader passes over fields it
      does not know, so an updater newer than the holders (HT-R-048) is
      still honoured. A holder that cannot read the boot ID judges by the
      end alone. Anything else is no update intent: a holder goes on as
      it would without one. A missing file is no update and is not
      logged; one from another boot or past its end is logged at INFO;
      one the holder cannot read or judge (no permission, not JSON, those
      fields missing or of the wrong type) is a WARNING at every run that
      meets it, never once alone, since the protection is then gone. A
      holder fails open, since the updater's own reading of the holds is
      what protects running work.
    - **Removed** by the run that wrote it on every way out but a kill:
      done, nothing to do, refused, deferred, abandoned, failed, held for
      a person, or a signal (after `barrier_off` on a deferral or an
      abandonment, after the record on success). A killed run's is
      removed by the next run that takes the locks (every timer firing,
      also outside the window, as for a `changing` record, HT-R-046), or
      lapses at its end or a reboot. A removal that fails is logged; the
      run then tries to rewrite it with its end set to now, and failing
      that too, the next run that takes the locks removes it, or it
      lapses at its end. One that no later run removes (the timer
      stopped, say) stays live to its end or a reboot, up to about 18
      hours once it is `updating` (Stewardship's `change`, 17 hours,
      plus the margin): meanwhile a product's work stays put off
      (Stewardship's backups owed, its copies waiting, its refreshes
      held, its requests unlapsed). Its backstops are the product's own
      alerts (Stewardship's 24-hour overdue backup, and
      `update_checks_stopped` after three days) and a WARNING that each
      holder logs at every run that meets a live update intent whose
      `since` is more than 3 hours old, naming it as a long update or one
      a killed run left.
    - **A hand-off** keeps the run ID and `since` (HT-R-050), so the new
      updater rewrites the update intent and `since` stays the run's
      first write. **`--resume`** writes no new `changing` record
      (HT-R-046), so it writes `updating` where the record would be.
    - **A write that fails.** At stage 2 it is logged and the run goes
      on. Just before the `changing` record, where it is rewritten as
      `updating`, it refuses the run with nothing changed and no turn
      used, since nothing would then keep new critical work from
      starting under the change. Any later rewrite that fails is logged,
      and the earlier, longer end stands, since the `updating` write
      already covers the rest of the run.
  - **A hold** is one file per name, `NAME.json` in the holding
    service's own holds directory (HT-R-018, `holds/SERVICE/`), the
    name `[a-z][a-z0-9-]{0,31}`:

    ```json
    {"format": 1, "name": "backup", "started": "2027-01-15T07:00:04Z",
     "expected_end": "2027-01-15T07:40:00Z", "limit": "2027-01-15T09:40:00Z"}
    ```

    - `expected_end` is the holder's estimate, used only in what is said
      ("expected to end about 07:40"). `limit` is the latest it can
      last: the end of the holder's own time limit, which its module
      names.
    - **Taken only with work to do.** Work that polls every few minutes
      takes its hold only once the poll has found work (Stewardship's
      request mode a waiting request or an owed backup, its uploader
      sets still to copy), so an idle poll never puts an update off. The
      order, hold and then update intent, still comes before any of the
      work itself.
    - **Live while locked.** The holder opens or creates its name's file
      (`O_CLOEXEC`), takes an exclusive `flock` with a short wait (a few
      seconds, so the updater's brief test never refuses it), rewrites
      the record in place on the locked descriptor (truncate and write,
      never a rename or a new file) and keeps the descriptor for the
      whole work, in the
      process that does the work, which never `exec`s away from it and
      passes it to no child. At its end it empties the file and closes
      it. A crash, a kill or a reboot releases the lock, so a file nobody
      has locked is a finished or a crashed hold, whatever it says, and
      needs no heartbeat. Files are never removed, only reused under
      their own name, so the updater's test can never make a holder lock
      an unlinked file.
    - **A hold that cannot be taken.** A holds directory that is missing
      or cannot be written (one Docker made, before the updater repairs
      it), a `flock` that fails, or a record that
      cannot be written: the holder logs a WARNING, releases what it
      has, still reads the update intent, and with none live goes on
      with its work; with one live it is put off as its product says,
      and a product's mark that cannot be written is an error its
      product names. So a backup is never lost to its own bookkeeping
      unseen, and `change`'s wait for one-off containers stays the
      backstop ([Stewardship](#stewardship)).
    - **Counted** as held while locked and before its bound: the earlier
      of its `limit` and its start plus the module's limit for its name,
      plus 10 minutes. Its start is `started`, or the file's
      modification time when `started` cannot be read or is ahead of the
      clock. A locked file whose content cannot be read is bounded the
      same way from its modification time, and named by its file's
      name. A name the module does not know counts too, so an older
      updater honours a newer release's holder, with the core's own
      maximum, `HOLD_MAX` (6 hours), in place of the module's limit. No
      module names a limit above `HOLD_MAX`; a module that does is
      refused when it is loaded. A bound from the modification time can
      miss only a holder caught between its lock and its record's write,
      and that holder then reads the update intent and yields.
    - **A hung holder.** A locked file past its bound is a hung holder:
      not counted, and logged as a WARNING naming it. The core still
      never cuts it short: no process of the updater's stops a holder,
      and `change`'s wait for one-off containers waits for it within its
      limit, so the worst case is an abandoned run, never interrupted
      work.
    - **What is said** comes from the module's words for each name
      ("a backup of the site", "the off-site copy of backups"), never
      from the file's own text. An unknown name is said as "other work",
      and its name goes to the log alone.
    - **The directories.** The holds directory,
      `/var/lib/parishkit-PRODUCT/holds/`, is root's, mode 0700, and
      holds one directory for each service that takes holds, named after
      the service. Each is owned by the account the product's containers
      run as, which the module names (Stewardship's is 10001:10001),
      mode 0700, and is mounted read-write into that service alone,
      never into another holder or into a service that serves the web.
      So no holder can touch another's hold or the product's marks
      beside it. Docker may make one that is missing
      (`create_host_path`), as it may the status directory, so a holding
      service always starts; a directory Docker made is root's (with
      `holds/` itself mode 0755), and no holder can write it until it is
      repaired. The installer and the product's host half make them as
      before. The updater, at every firing that takes the locks and
      before it writes the update intent, makes one that is missing,
      sets `holds/` to root's 0700, and repairs a service's directory
      that is empty and is not a link, whoever owns it, setting the
      account's owner and mode 0700 on the opened descriptor (`fchown`,
      `fchmod`); it never replaces one that holds anything. Until that
      repair, a holder cannot take its hold (**A hold that cannot be
      taken**, above): it still reads the update intent, so no new work
      starts under an update, but work it has already started is not
      seen by the updater, and only the backstops protect it (`change`'s
      wait for one-off containers and the host half's lock waits, as
      before these holds).
    - **Reading them.** The updater reads each directory as untrusted,
      as P-9 reads the policy. It opens the directory without following
      a link and checks its owner and mode first, after the repair
      above. It opens each entry
      with `openat(dirfd, name, O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC)`
      and checks it on that descriptor with `fstat`: a regular file,
      owned by the account, with one link, at most 4 KiB. So neither a
      link, a hard link nor a FIFO swapped in can mislead it or block its
      open while it holds the server-wide lock
      ([PS-R-012](../process-safety/spec.md#limits-stopping-and-reaping)).
      It tests each `NAME.json` with a shared `flock` on that same
      descriptor that does not wait, released at once, and passes over
      any other file there, which is the product's own (a mark such as
      Stewardship's owed backup). A directory may hold at most 32
      entries, every entry counted, hold or not. A directory that fails
      those checks is no answer.
  - **Write your own record first, then read the other's.** A holder (1)
    takes its hold, (2) reads the update intent, (3) with none live does
    its work and releases the hold at its end, and (4) otherwise releases
    the hold at once and does as its product says (put off, never lost).
    The updater (1) writes or rewrites the update intent, (2) reads the
    holds and asks `busy`, and (3) defers on a live hold. A holder that
    read before the updater wrote had already taken its hold, which the
    updater then sees; an updater that wrote first is seen by the holder.
    Both read through the same host directory, so a renamed-in file is
    seen. So no critical work can start between the updater's last
    reading and the change. Work a holder started unheld, before its
    directory was repaired (**The directories**, above), is the one
    exception: the updater cannot see it, and only the backstops named
    there protect it.
  - **The update's own work** (Stewardship's pre-upgrade backup and its
    off-site copy) is given the run's ID, `--for-update RUN-ID`: it takes
    its hold as usual and passes over that run's update intent, and that
    run's alone. The run's ID is the one the updater gives the product's
    host half (HT-R-047, `PARISHKIT_UPDATE_RUN_ID`). The host half
    passes it only to a holder that carries the option, so a running
    release older than the holders runs as today
    ([Stewardship](#stewardship)'s `backup`).
  - **A name already held.** A holder whose short wait ends with its
    name still locked meets another run of the same work (a scheduled
    backup while a requested one, or the update's own, makes its set).
    It reads the update intent first: with one live it acts at once as
    on any live update intent, since it has started nothing. With none,
    it does as that work does today when its own lock is held, within
    the same deadline: one deadline covers the wait for the name and the
    work's own lock wait, and holds nothing else meanwhile; an expired
    wait writes its timeout record
    ([PS-R-014](../process-safety/spec.md#limits-stopping-and-reaping)).
    Once it has the name it goes on at step 2 below. Each product's
    module says what each of its holders does
    ([Stewardship](#stewardship)'s **Holds**).
  - **Where the updater reads them** ([A run](#a-run)): at stage 2's
    cheap check, after writing the update intent (`preparing`); again in
    stage 3, before `prune`, also after a hand-off, since the new updater
    starts at stage 1; and at the gate with each of stage 4's two `busy`
    checks, the second one after the update intent is `updating` and
    `barrier_on` has run. A live hold defers the run, as `busy` does
    (HT-R-031): no turn used, a trouble kept as the last check, and,
    before the `changing` record, no notice; a deferral at stage 4's
    second check still calls `notify`, as any run that wrote that record
    does (HT-R-031's **Busy**). A `--now` stops with the reason
    (HT-R-040). After `barrier_on`, `barrier_off` comes first. No answer
    is as `busy`'s (HT-R-035's **Answers**). `change`'s wait for one-off
    containers stays, a backstop for one that is no holder (a person's
    command) and for a hung holder.
  - **Limits both ways.**
    - Within a night an update is tried at every firing until its turn
      ends, as now. A hung holder counts only until its bound (above),
      and is still never cut short. Across nights, `put_off` (HT-R-031)
      counts the windows in a row put off, and from the third the
      product tells the Administrator.
    - A backup cannot be skipped for ever: the updater never starts while
      one is held, one put off by an update runs right after it, and the
      update takes its own pre-change copy before anything changes
      (HT-R-025).
    - Neither side waits inside a run for the other: the updater defers
      and tries again at the next firing, and a holder exits, and its
      work runs after the update. So neither holds the other for longer
      than one piece of running work and one retry (15 minutes for the
      updater, the holder's own poll for the work).
  - **Security.** The update intent holds no secret (a run ID, a phase,
    times, a release tag), and only root writes it. Each holding service
    can write only its own holds directory, so none can lock, empty or
    forge another's hold or mark. Root reads them as untrusted (above)
    and shows none of their text. A holder that was taken over could put
    updates off at each firing only until its name's bound (the module's
    limit, at most `HOLD_MAX`), and then the three nights' alert tells;
    it could stop its own work, which the product's own alerts show (a
    backup overdue); and it could fill the filesystem through its
    directory, since the 4 KiB bound is the reader's, which the disk
    check refuses on before anything changes (HT-R-020). A backup service
    can already do each of those through its own writable paths.
    Stewardship's uploader, whose mounts are otherwise all read-only,
    gains this one writable directory: an exception to its boundary,
    recorded there ([Stewardship](#stewardship)'s holds directories). The
    mechanism touches no sign-in, session, secret or access rule, so
    neither of the [security spec](../security/spec.md)'s rules
    (SEC-R-001, SEC-R-002) applies.
  - *Not yet built* (#3622's pull requests): until it is, no update
    intent is written, no holds are read, no answer at stage 4's first
    check still defers (HT-R-035's **Answers**), and HT-R-048's status
    note says what a run does meanwhile.
  - *Why:* `busy` counts only the product's own durable work, so a
    backup or an off-site copy run from the host's cron was not seen, and
    nothing told such work that an update was starting. A copy catching
    up could make an update give up for the night, and a backup that
    began during the update's own backup could, by a reading of the host
    half not yet seen on a host, make its retarget refuse past the point
    of no return.
  - *Test:* with the fake product:
    - **The protocol.** Its two orders (a hold taken before the update
      intent is written, and after); `--for-update` passes over that
      run's update intent alone.
    - **The update intent.** It is root's, mode 0640 with the status
      group, and each holding service's account reads it. A write that
      fails at stage 2 is logged and the run goes on; one that fails at
      the `updating` write refuses with nothing changed and no turn used;
      one that fails later is logged and the longer end stands. With a
      fake coarse `change` that outlasts stage 4's own steps' limits,
      the update intent stays live until the run ends; no rewrite
      shortens it. A newer `format` is judged by `boot` and the end
      alone; one that cannot be read is a WARNING at every run; a step of
      the wall clock does not end it while `until_boot` stands. The
      hand-off keeps the run and `since`; `--resume` writes `updating`.
      Every way out removes it; a killed run's is removed by the next
      firing or lapses; a removal that fails is logged.
    - **The holds as counted.** A hold locked before its bound is
      counted and one past it is not, with a WARNING; a far-future
      `limit` is cut to the module's limit; an empty locked file is
      bounded from its modification time; an unknown name is counted
      until `HOLD_MAX` and said as "other work"; a module limit above
      `HOLD_MAX` is refused. A crashed hold, a damaged file, a FIFO, a
      link and a hard link in a hold's place (none blocks the reader or
      counts), more than 32 entries, and a directory with the wrong
      owner or mode. A product with no hold names reads and makes
      nothing. A missing directory is made; one Docker made (root's
      0755, `holds/` 0755) is repaired at the next firing, before the
      update intent is written, and so is an empty one with another
      owner; one that holds files is never replaced.
    - **The places it reads them.** A live hold defers at each place
      and uses no turn. Holds that cannot be read are logged at stage 2,
      refuse in stage 3 and at stage 4's first check, and defer after
      `barrier_on`, with `barrier_off` first. `waiting`'s why uses the
      module's words, never the file's text.
    - **The status file's counts** (HT-R-031). `put_off`: each ending
      of **Put off** (busy and hold deferrals in the same, the next and
      a later window; carried over, set to null, left as it was).
      `intents`: added by the run that removes an update intent, a
      killed run's included, with the status file written before the
      removal; merged, capped at 96, dropped after 24 hours, carried
      over otherwise; one from an earlier boot ends at that boot's end.
    - **The holder's side.** A hold that cannot be taken or written logs
      a WARNING, and the holder still reads the update intent and, with
      none live, goes on; in a directory it cannot write, a holder logs
      a WARNING and still yields to a live update intent; a child the
      holder starts does not inherit its descriptor; an update intent
      the holder cannot read is a WARNING at every run, and so is a live
      one whose `since` is more than 3 hours old. A hold's record is
      rewritten in place, so the file the updater tests is the one the
      holder locks.
- **HT-R-024 Down as briefly as today.** The public site is down only
  between that stop and the new release's health check, and shows the
  product's maintenance page meanwhile.

## Snapshots and rollback

- **HT-R-025 A copy before the change.** A change takes the product's
  pre-change copy of its data before anything changes it: Sync's
  database snapshot, Stewardship's required pre-upgrade backup with its
  off-host copy. Without it the change does not start, and the site goes
  back to running unchanged.
- **HT-R-026 Rollback is the product's.** After a failed health check
  the product's `rollback` hook decides: Sync restores its snapshot and
  the previous release automatically
  ([updater](../sync/deployment/spec.md#updater)); Stewardship follows
  [its rules](#stewardship), which never restore a database
  automatically. Every rollback, and every failure left for a person, is
  logged and notified. *(Proposed)* A notice never depends on a
  service the run stopped: the core calls `notify`, which sends it from
  the host ([Stewardship](#stewardship) says how). One that cannot be
  sent is logged at the journal's `crit` priority, and later runs try it
  again, at most hourly, until it is sent or cannot be (Stewardship's
  rules are its `notify`'s, in [Stewardship](#stewardship)). *(Proposed,
  #3590, as built):*
  - **Who tries again.** The engine calls `notify` once for a trouble. At
    the end of every other run that holds the locks it calls the product's
    `renotify`, while a `changing` record is there or the product keeps a
    notice in `notice.json`, root's alone in the state directory. So any
    run of the timer tries again, also one outside its window or that only
    refuses. `--record-running` calls neither (HT-R-033).
  - **Nothing owed costs nothing:** the product then asks its container
    runtime nothing. Nor does it ever start one that is stopped.
  - **`crit`** is the field `priority` of the update log's event. In a
    timer run the line to the journal has that priority too.
  - Not in the status file, as first proposed: the portal has the notice's
    own row to go by ([Stewardship](#stewardship)), and the failure itself
    is on Home.
- **HT-R-027 Health through HTTPS.** A change succeeds only when the new
  release answers through the host's own Caddy under the public HTTPS
  name, with the real certificate validated against the system's
  certificate authorities (never `-k`), plus the product's own checks.
  The check connects to this host, not to wherever the public name
  routes, so it works on a host behind NAT without hairpin routing:
  `curl --resolve NAME:443:127.0.0.1 https://NAME/PATH`, under Sync's
  [R-OTH-8](../sync/host-tooling/spec.md#other-safety-requirements)
  download rules. Each product's `health` hook names `PATH` and what
  counts as an answer ([Product modules](#product-modules)).

## The engine and its hooks

*Decided (2026-12-15, #3230, the Administrator's direction):* the
products' installers and updaters share as much code as possible. The
engine is common; each product supplies hooks that customise what it
needs at each standard step.

- **HT-R-034 One engine.** The shared core owns the whole install and
  the whole update run: policy and timing, release resolution, the
  verification chain, locks, `state.json` and the `changing` record,
  the updater's update of itself and its hand-off
  ([HT-R-048](#updating-itself-first)), the disk check, image pulls by
  digest, time limits, retries and failure marking, manual
  prerequisites, the checks before and after a
  change ([HT-R-040](#checks-before-and-after-a-change)), logging and
  status, and the order of the steps. A product's module is only its
  hook implementations and some static data (its packages, its host
  files, its release-record image fields, *(Proposed, #3622)* its hold
  names with their words and limits, the services that take them and
  their account, `hold_names` in code, [HT-R-053](#maintenance-barrier));
  it never re-implements a stage.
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
  - **A hook's own words.** *(Proposed, #3549)* A hook may give the core
    a message to log as it runs (`note`), since a step of an hour must say
    what it does, and a reason is cut to one short line.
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
    HT-R-010) or logs except through the core (a coarse hook's own
    transcript aside, which the core names, P-11).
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
    required (HT-R-039).
  - **A coarse hook.** *Proposed:* a module may declare that one hook
    covers the stages of others (Stewardship's `change`, P-11). A
    covered hook may then be left out, unless the installer needs it;
    in an update the core runs none of the covered stages and takes
    their outcomes from the coarse hook's report. *(Proposed)* One that
    covers a stage before the point of no return (`quiesce`, `backup`)
    may so end the run abandoned, when nothing past that stage changed
    (HT-R-047's `outcome=abandoned`).
  - **Answers.** *(Proposed)* A hook that answers with reasons (`busy`,
    `preflight`, `health`) returns a list of them, empty for idle, go or
    healthy; anything else counts as no answer, which is a reason.
    *Decided (2026-12-21,
    [#3622](https://github.com/epiphany40223/parishkit/issues/3622),
    question 3):* a `busy` with no answer at stage 2's cheap check is
    logged and the run goes on ([A run](#a-run), as built in #3616);
    before the barrier, no answer means no update at that firing, tried
    again 15 minutes later, and the Administrator is alerted if the
    server still cannot tell a day later. *(Proposed, #3622; not yet
    built, #3622's core pull request: until then no answer at stage 4's
    first check defers, as #3620 and #3624 built it)* Holds that
    cannot be read ([HT-R-053](#maintenance-barrier)) are no answer too.
    At stage 3 (the holds) and at stage 4's first check (`busy` and the
    holds), no answer refuses the run: nothing changed and no turn used,
    but a trouble, which the status file keeps as the last check
    (HT-R-031), so Home says the server could not tell whether the site
    was busy, and a portal that alerts on a lasting trouble alerts
    ([Stewardship's](../stewardship/background-processing/spec.md#the-servers-updates)
    after 20 hours). The trouble ends at the next check that answers,
    busy or not (HT-R-031's **The last check**). After `barrier_on` no
    answer counts as busy and defers, as before: the check just before
    it answered, and the next firing's first check answers or refuses
    where it shows. A deferral instead, as no answer at the gate gave
    before, could repeat every night with nobody told.
    `backup`'s copy is given to `change`, and `change`'s report to
    `rollback`, which returns once it rolled back and fails, with its
    reason, to leave the site for a person. A hook's view of
    `state.json` and the `changing` record is a copy.
  - *Test:* for each hook, a fake that refuses, fails, overruns its
    limit or is left out gives the outcome its row names.
- **HT-R-039 A missing hook fails the product's CI.** *Decided
  (2026-12-16, #3216):* a product module that leaves out a required
  hook fails that product's own CI, never an update. One shared
  contract test, run in each product's CI over its registered module,
  checks every required hook of [Hooks](#hooks) is there. *Proposed:*
  or covered by a declared coarse hook (HT-R-035), which must name each
  stage it covers exactly once and only stages that have hooks; the
  same test fails a declared hook without its limit; and, as a
  backstop, the engine makes the same check when it starts, before it
  takes a lock or reads anything else: a module that fails it is a
  refusal with nothing changed, logged as a defect of the release.
  *(Proposed)* A coarse hook covers only stages it can run in their
  place (P-11's `change`: `quiesce`, `backup`, `start`, `health` and
  `resume`), never itself, the barrier's, `notify` or a check of the
  core's; the same test fails a hook or a limit of a name that is no
  hook (a misspelt optional hook would pass as left out), a stage both
  given and covered, a limit on a hook that changes nothing (it has the
  short one) and a limit that is not a number of seconds.
  - *Why:* a new product gets every check by filling in its hooks
    (HT-R-040); a hook it forgot must show in its pull request, not on
    a site in the maintenance window.
  - *Test:* a fake module without a required hook, or without a
    declared hook's limit, fails the contract test, and the engine
    refuses it before any hook runs; Stewardship's module, its coarse
    `change` covering `backup` and `health`, passes it.

### The install sequence

1. **Check:** HT-R-001 to HT-R-005 and the other-product check (where
   `--check-host` stops, HT-R-036), then `host_checks`.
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
   own checks; *(Proposed)* on a first install, the database compared
   with the release's fingerprint as after an update
   ([HT-R-043](#checks-before-and-after-a-change)). A difference stops
   the install before `state.json`, naming the differences, with the
   release before its first-use setup (it has served no one and sent
   nothing); a re-run repeats the install and compares again.
8. **Finish:** the core writes `state.json`, with its `updater`
   ([HT-R-051](#updating-itself-first)), and prints `handoff`'s lines.

### A run

Each update run is one pass through these stages, each logged (see
[Logging and status](#logging-and-status)); a run handed over to a new
updater in stage 3 is that updater's pass, after the old one's first
steps:

1. **Check:** the core reads the policy and any failed `changing`
   record (which ends every run but `--resume` there, logged as held
   for a person, HT-R-046), decides
   whether it is time, and resolves the eligible release
   ([Resolution](#resolution)), verifying each `release.json`
   ([Verification](#verification) step 3) before any of its fields is
   used; later stages and `--check-schema` use only that verified copy.
   *(Proposed)* An update run resolves once it holds the locks and has
   read the records and the running release (stage 3's first reads,
   made first), within the short limit of a step that changes nothing,
   so a run put off at the server-wide lock, or refused for an
   unfinished change, has fetched nothing; a target that cannot be
   named refuses the run, logged.
2. **Decide:** nothing to do, refused (a manual prerequisite not yet
   supplied, P-16, or `preflight`), deferred (outside the window,
   held, or a first, cheap `busy` that spares a busy site stage 3's
   work) or go. An updater that will hand the run over (stage 3) makes
   only the timing decisions and the cheap `busy` here; the rest are the
   new updater's ([HT-R-048](#updating-itself-first)). *(Proposed,
   #3622)* Just before the cheap `busy`, the core writes the update
   intent (`preparing`), and the cheap check reads the holds with it
   ([HT-R-053](#maintenance-barrier)): a live hold defers the run as
   busy does, and holds that cannot be read are logged, as a `busy` with
   no answer is. *Decided
   (2026-12-20, #3523), as built (#3616):* the cheap `busy` comes once
   the timing decisions let the run install, before the updater's units
   ([HT-R-048](#updating-itself-first)'s **The units**), `preflight`
   and anything of stage 3, under the locks, since its calls are held
   (HT-R-035). It is asked in every run that will install: a timer run
   whose policy lets it install, `--now`, `--resume` (whose busy checks
   HT-R-046's *Proposed, #3577* departure makes in every resume,
   [host state](#host-state-and-locks)), and a handed-over run, whose
   new updater starts again at stage 1; never in `--record-running`,
   `--install-self` or a run that only checks. Busy ends the run
   deferred at step `busy`, as stage 4's first `busy` does, so its
   notice, turn and last check are as HT-R-031 says of that one, and a
   `--now` stops with the reason (HT-R-040). Stage 4's two checks stay
   (HT-R-023): stage 3 can take an hour. *Decided (2026-12-21, #3616
   and #3622 question 3), as built (#3620):* a cheap `busy` that fails
   or gives no answer does not defer: it is logged, naming why, and the
   run goes on, since stage 4's checks still stop the run on no answer
   before anything stops (HT-R-022, HT-R-035's **Answers**). A product's `busy`
   may fail where a later step refuses: Stewardship's, on a running
   release too old to carry its busy query, which `preflight` refuses,
   or `prune` first in a run that will hand over, since that run skips
   `preflight`. That refusal is a trouble: the status file keeps it as
   the last check, refused, and as `waiting` (HT-R-031), Home shows it,
   and a portal that alerts on a trouble that lasts sees it. Deferring
   at the cheap `busy` would hide it behind a busy deferral, which
   carries the last check over, at every firing. *Decided (2026-12-21,
   [#3619](https://github.com/epiphany40223/parishkit/issues/3619)):*
   that refusal is notified once while it repeats, as every failure of
   a hook of stages 2 and 3 is
   ([HT-R-031](#logging-and-status)'s **The refusal notified**).
   *(Proposed, #3619)* The cheap `busy`'s own failure is only logged,
   since it ends nothing; when stage 4's first `busy` fails too, that
   run's ending (a refusal, *Proposed, #3622*, HT-R-035's **Answers**)
   names a cause of `busy`'s (HT-R-031's **Busy**). A call
   that could not be stopped, or a signal, still ends the run
   ([R-PROC-19](../sync/host-tooling/spec.md#process-and-signal-safety)).
   *(Proposed, #3574)* A `preflight` refusal is notified once while it
   repeats, as HT-R-020's is: it is a condition a person must put right,
   and since it uses no turn the timer meets it at every firing in the
   window.
3. **Prepare, with the site up:** the core takes the locks (a run
   handed over already holds them), reads any
   unfinished change ([HT-R-046](#host-state-and-locks)), compares
   `state.json` with `running_release` (HT-R-033), *(Proposed, #3622)*
   rewrites the update intent (`preparing`, its end extended to cover
   this stage) and reads the holds again (a live
   hold defers; holds that cannot be read refuse,
   [HT-R-053](#maintenance-barrier)), runs `prune` and checks the disk
   against `disk_needs` (HT-R-020), verifies and pulls the `images`
   (only the product's image, in an updater that will hand over),
   and, when the target's updater is newer than the one running,
   updates itself and hands the run over to it, the locks still held
   ([HT-R-048](#updating-itself-first)): the new updater starts the run
   again at stage 1, and does the rest of it. Then the core
   verifies the running and target releases' schema fingerprints,
   compares the database with the running release's
   ([HT-R-042](#checks-before-and-after-a-change)), checks the internet
   link against `link_needs` (HT-R-041), and checks each prerequisite's
   answer again ([Manual prerequisites](#manual-prerequisites)).
   *Decided (2026-12-21, #3619):* a failure of any hook of this stage,
   as with stage 2's `preflight`, leaves the site as it was and meets the
   timer again at every firing, so it is notified once while the same
   failure repeats, and again when it changes
   ([HT-R-031](#logging-and-status)'s **The refusal notified**).
4. **Gate and barrier** ([HT-R-022, HT-R-023](#maintenance-barrier)):
   the window again (a timer run now past its end is deferred to the
   next window, since stage 3 can take an hour) and *(Proposed, #3622)*
   the holds ([HT-R-053](#maintenance-barrier)), `busy`, *(Proposed,
   #3622)* the update intent rewritten as `updating`, its end now
   covering the whole rest of the run, once the last look lets the run
   go on (in a `--resume`, which writes no new record, where the record
   would be), the `changing` record (HT-R-046), `barrier_on`,
   `busy` and the holds again (busy, or a live hold: `barrier_off`,
   deferred), then `quiesce`.
5. **Pre-change copy** (HT-R-025): `backup`.
6. **Change:** `change`; a `during` prerequisite pauses the run at the
   stage it declares. Then the comparison with the target release's
   fingerprint ([HT-R-043](#checks-before-and-after-a-change)).
7. **Start and verify:** `start`, the HTTPS check (HT-R-027) at
   `health`'s path with its own checks, then `resume`.
8. **Finish or fail:** the core records the new release under
   [HT-R-019's protocol](#host-state-and-locks); or `rollback`, and the
   release is marked failed (HT-R-032) and, if left for a person, the
   `changing` record too (HT-R-046). *(Proposed)* Past a healthy
   `resume` nothing rolls back: a `state.json` that cannot be written
   leaves the record, marked failed, and the site held for a person,
   and a record that cannot be removed is logged, the run done. Any
   failure while undoing (a record that cannot be written or removed, a
   call that could not be stopped) leaves the site for a person too,
   with no other hook that changes the host.
9. **Report:** the outcome to the log and the status file, and `notify`.
   *(Proposed)* Every way out but a kill reaches this stage, a failure
   in it included; a signal writes the end event and the status file,
   then ends the run. *(Proposed, #3622)* Each removes the update intent
   too ([HT-R-053](#maintenance-barrier)).

*(Proposed)* **Exit status.** 0 for done or nothing to do; 75
(`EX_TEMPFAIL`) for deferred, which the timer's unit counts as success
(`SuccessExitStatus=75`), so a deferral never marks it failed while a
caller of `--now` sees it; 1 for refused or abandoned; 2 for failed (the
site may be held or down). A usage mistake gives 64 (`EX_USAGE`), which
no outcome gives, so no caller takes a misspelt option for a failed
run: it is said on standard error with the usage, and nothing is
written to the update log or the status file. A lock holder (`hold`,
for the tool's own use) that refuses gives 64 too.

*(Proposed)* **Arguments.** Every product's update tool reads its
arguments through one shared grammar: `--timer` alone, the timer's run
([Timer and policy](#timer-and-policy); put off at once if another
install or update holds the server); `--now`, a hand-run; `--now --to
TAG`, a hand-run to that release (a tag is never an option, so `--to
--now` is a usage mistake). *(Proposed, #3574)* Nothing at all is a
usage mistake, not a timer run, so a person who types the bare command
is shown the usage rather than starting a run outside its unit's
limits; and `--to` is never the timer's, since the timer's run is to
the eligible release alone: it needs `--now` or `--resume` (HT-R-046).
Then each of the
product's own modes (`--check` and `--check-host`, and later
`--check-schema`), given alone; and `-h` or `--help` alone, the usage
on standard output, exit 0. *Decided (2026-12-20, #3523), as built
(#3551, #3584):* `self-test FORM` is for an updater's own use
([HT-R-049](#updating-itself-first)), so the usage does not show it;
any `FORM` but the one it answers in, or anything more, gives 64.
Anything else is a usage mistake. *(Proposed, #3577)* `--resume`, a
hand-run (with `--now` too, or not) that may take `--to TAG`, and
`--record-running`, given alone like a mode; neither goes with a mode
or with `--timer`. *Decided (2026-12-20, #3523), as built (#3584):*
`--install-self` is given alone too ([HT-R-052](#updating-itself-first)),
and `handoff RUN_ID --locks S,I,D` is the hand-off's own form
([HT-R-050](#updating-itself-first)), for an updater's own use, so the
usage does not show it; any other form of it gives 64 with nothing run,
and a hand-off record whose options are not the arguments of an update
or a resume (`--timer`, `--now` with its `--to`, `--resume` with its
`--now` and `--to`) refuses with nothing changed.

*Decided (2026-12-14):* the fail-forward policy, the pre-upgrade backup
and the busy check apply to every release, a major one included.

### Checks before and after a change

*Decided (2026-12-16, #3216, the Administrator's question and
direction):* the updater itself makes the checks that the scripted
upgrade makes today, before and after the change, and goes back where
it can; they are built once, in the shared core, for Stewardship, Sync
and every later product, and no product copies them. This applies the
common engine (HT-R-034) to the checks.

| Check | Rule | The core | The product | When it fails |
|---|---|---|---|---|
| The running version meets the target's `min_from_version` | [HT-R-015](#resolution) | all of it | `running_release` | refused |
| Free disk space | [HT-R-020](#disk-budget) | the prune, the measure and the refusal | `prune`, `disk_needs` | refused |
| No other update, install, restore or unfinished change | [HT-R-018](#host-state-and-locks), [HT-R-033](#host-state-and-locks), [HT-R-046](#host-state-and-locks) | the locks, the `changing` record and the refusal | none | refused |
| No critical work held (*Proposed, #3622; not yet built*) | [HT-R-053](#maintenance-barrier), [P-6](#timer-and-policy) | writes the update intent, then reads the holds at stage 2's cheap check, in stage 3 and with each of stage 4's two `busy` checks: each tested without waiting and released at once, never kept | names its hold names (`hold_names`), their words and limits, and the services that take them; its critical work takes them (Stewardship: the backups and the off-site copy, [its module](#stewardship)) | deferred; holds that cannot be read: logged at stage 2, refused in stage 3 and at stage 4's first check (HT-R-035's **Answers**) |
| Not busy, checked twice | [HT-R-022, HT-R-023](#maintenance-barrier) | the two checks, the barrier's undo and the deferral; before them, stage 2's cheap check ([A run](#a-run), #3616) | `busy`, `barrier_on`, `barrier_off` | deferred; no answer: logged at stage 2 (as built, #3620), deferred at stage 4's first check as built, and refused there once #3622 is built (*Proposed, #3622; not yet built*, HT-R-035's **Answers**) |
| The internet link, before anything stops | HT-R-041 | the loss and upload-time check and the deferral | `link_needs`: how much must be uploaded after the stop, if anything | deferred |
| The database as the running release left it | HT-R-042 | the fingerprints, the comparison, the named differences, the accepted differences, the refusal | `schema_read`: reads the live schema | refused |
| The database as the new release should leave it | HT-R-043 | the same comparison, before any background service starts | `schema_read` | failed |
| Health through HTTPS | [HT-R-027](#snapshots-and-rollback) | all of it | `health`: its path and own checks | failed |
| Going back | [HT-R-026](#snapshots-and-rollback) | decides when, records it, notifies | `rollback`: how, and the product's own conditions (Stewardship: P-7) | left for a person |

- **HT-R-040 The checks are the core's.** The core owns the list of
  checks above, their order (that of [A run](#a-run)), their time
  limits, their messages (in HT-R-002's form), their logging (HT-R-030)
  and what follows from each failure (HT-R-035's outcomes). A product
  supplies a hook only for what is truly its own, and a new product gets
  every check by filling in its hooks (HT-R-039). `preflight` stays for
  a product's extra conditions, such as Stewardship's off-site
  precondition on Production (P-8). Every check applies to a hand-run
  `update --now` too (P-21); *(Proposed)* a deferral there stops the
  run, saying why.
  - *Why:* a copy of a check drifts, a fix in one product stays
    missing in the other, and a later product would start without it.
  - *Test:* with the fake product of HT-R-034, each check that fails
    gives the outcome its row names, at its stage, and no later hook
    runs.
- **HT-R-041 The internet link before anything stops.** *Decided
  (2026-12-16, #3216):* in stage 3, with the site up, the core checks
  the link when `link_needs` says the run must upload data after the
  stop (Stewardship: the pre-upgrade backup's off-host copy,
  HT-R-025), and defers the run, never fails it, when the link would
  not carry it. *Proposed (the measures):* ten HTTPS handshakes to each
  endpoint the hook names (endpoints in parallel, under Sync's
  [R-OTH-8](../sync/host-tooling/spec.md#other-safety-requirements)),
  each limited to 10 seconds; more than two refusals, resets, failed
  handshakes or timeouts at one endpoint defer the run. An upload
  estimate (the hook's size over its recent rate) above half the
  uploading step's limit defers it too. The check uploads nothing and
  is capped at 120 seconds; reaching the cap defers. A hook with
  nothing to upload (Sync today) skips the check, logged. The log and
  Home name the measures.
  - *Why:* today a poor link is noticed only once the off-site copy is
    slow or fails, with the background services already stopped.
  - *Test:* fake endpoints that refuse or drop three connections defer
    the run; one that answers each handshake slowly but inside the limit
    does not (a satellite link's second-long round trip passes); a slow
    recent rate defers it, and no recent rate checks only the loss,
    logged; a resolver that never answers ends at the cap and defers; an
    empty `link_needs` skips the check; none uploads anything.
- **HT-R-042 The database as the running release left it.** *Decided
  (2026-12-16, #3216, gap 1):* in stage 3, with the site up and before
  anything stops, the core compares the live database, read-only, with
  the running release's [schema fingerprint](#the-schema-fingerprint),
  and refuses, naming the differences. *Proposed (the details):*
  - **Who reads.** `schema_read` runs from a one-off of the running
    release's image, so the code that made that fingerprint in CI
    reads the live database. The comparison runs in the same command,
    given the fingerprint file, so one version of the code makes and
    compares both.
  - **The refusal** names each object that differs: its kind and name,
    whether it is missing, extra or changed, and the expected and live
    digests (the first 50 in the message, with the total, and all of
    them in the log). It is not a failed release (HT-R-032); each later
    check refuses again, and Home says that updates cannot be installed
    until the comparison passes, with the notice sent once.
  - **Accepted differences.** No option skips the comparison,
    `update --now` included (P-21). The target release's verified
    `release.json` may list exact differences it accepts
    (`accepted_schema_differences`,
    [The release record](#the-release-record)): a difference is
    accepted only when an entry names the release compared with, the
    same object and both of the same digests (both always compared),
    and each accepted difference is logged and shown on Home with its
    issue. Any other difference still refuses. A release lists one when
    a difference is known to be harmless (a reader's fault) or when its
    own `change` repairs it; either way HT-R-043 then holds it to the
    target's fingerprint, which accepts nothing. So the remedy for a
    refusal is a newer release, published through the usual review,
    never an edit of the production database to match. Each entry is
    approved by the Administrator on its issue and proven by the
    release workflow before publishing (HT-R-045's gate, run from the
    named release with the difference applied, must reach the target's
    fingerprint), so an entry cannot turn a refusal with the site up
    into a failure with it down. An entry must be in every release
    that accepts the named release as `min_from_version`, since a host
    may step through any of them (HT-R-015).
  - **Read-only, by hand.** `parishkit-PRODUCT-update --check-schema`
    verifies the running and eligible releases' `release.json` (as stage
    1 does) and the running release's fingerprint, makes this comparison
    (with the accepted differences of the eligible release, if any) and
    prints its result, changing nothing. On a host without `state.json`
    (P-12) it takes the runtime root and YAML path as options (P-13).
  - **No fingerprint.** A running release older than the product's
    first fingerprinted release (a floor each release of the tools
    carries) skips this check, logged with the reason. A later release
    whose fingerprint is missing is a refusal, so a deleted asset
    cannot switch the check off.
  - *Why:* nothing compared the whole schema before a change (the
    [duty table](#stewardship) says what is read today), so a database
    changed by hand, or left by a migration that half-failed, would be
    migrated as if it were as expected.
  - *Test:* a live schema with an extra, a missing and a changed object
    is refused with all three named and nothing stopped; an equal one
    goes on; an entry matching one difference exactly accepts that one
    only, and one with another digest, another release or a `null` on
    the wrong side accepts nothing; a release below the floor skips,
    and one above it without a fingerprint refuses; `--check-schema`
    changes nothing.
- **HT-R-043 The database as the new release should leave it.**
  *Decided (2026-12-16, #3216, gap 2):* in stage 6, after `change` and
  before `start`, so before any background service of the new release
  starts, the core makes the same comparison with the target release's
  fingerprint, `schema_read` running from a one-off of the target's
  image. A difference is a failure (HT-R-035), under P-7 for
  Stewardship, and the notice names the differences. *(Proposed)* It
  runs for every release, whether or not its `schema_change` is set,
  and accepts nothing (HT-R-042's entries do not apply here).
  - **Under a coarse hook.** *Proposed:* while P-11's first phase
    lasts, Stewardship's coarse `change` makes this comparison itself,
    since the background services start inside it, and the core does
    not repeat it. This is the one statement of that contract:
    - **Run by the engine.** The core sets `PARISHKIT_UPDATE_RUN_ID`
      (its run ID) for the host half, its one signal for every
      first-phase difference, its fixed argument list unchanged: it
      skips its pulls, leaves the scheduler to the core, reports its
      progress ([HT-R-047](#the-host-half-under-the-updater)), and
      compares.
      Without it (the scripted upgrade, the local environment's
      `deploy`) it behaves as today and reports `schema=skipped`,
      logged as "not run by the engine".
    - **The fingerprint.** The core writes the verified target
      fingerprint into the run's directory under the state directory
      (HT-R-018) and names it in `PARISHKIT_SCHEMA_FINGERPRINT`; run by
      the engine without it, the host half abandons before it stops
      anything. An updater that does not set it could then never update,
      so asking for it takes a new contract number (HT-R-047).
    - **The comparison.** After the migrations and grants, before any
      background service starts, the host half runs the core's
      comparison as a one-off of the new image, the file mounted
      read-only. A difference is a failure, named in its transcript.
      Its progress file reports `schema=equal`, `schema=different` or
      `schema=skipped`, with how far it got (HT-R-047; the slice that
      adds the comparison adds that line).
    - **A missing result.** Run by the engine, a report that reached
      the migrations without `schema=equal` is a failure, a missing
      result included, so an older or misconfigured host half cannot
      skip the comparison unseen; one that stopped before them is
      judged by how far it got (an abandonment stays one).
  - *Why:* each frozen migration checks only what it installs itself;
    nothing compared the whole.
  - *Test:* a `change` that leaves an extra object fails the run before
    `start`, naming the object, with no background service started; a
    coarse hook that reached the migrations and reports
    `schema=skipped`, or no result, fails the run; one that abandoned
    before them, with no result, is abandoned.

### The schema fingerprint

*Decided (2026-12-16, #3216):* the fingerprint's format and the
comparison are common; CI makes each release's fingerprint with the
same code that reads the live database, and publishes it with the
release. HT-R-044 and HT-R-045 are this draft's design of that
decision, *Proposed* until the Administrator approves them.

- **HT-R-044 One format, a reader per engine.** *(Proposed)*
  - **The container** is one canonical JSON document (UTF-8, keys
    sorted, no insignificant whitespace) with `format`
    (`parishkit-schema-fingerprint`), `format_version` (an integer),
    `product`, `release`, `engine` (`postgresql` or `sqlite`) and its
    version, and `objects`: for each kind, each object's stable name
    mapped to the sha256 of its canonical definition. Per-object digests
    are what let the comparison name an object. It holds definitions
    only: never data, credentials, or identifiers that differ between
    installs of the same release (such as PostgreSQL OIDs).
  - **`format_version`** is raised whenever the container or a
    reader's rendering changes. Guard tests hold the container's exact
    bytes and, for the current version, a digest of the reader's queries
    and of what it renders from fixed rows, and fail when either changes
    without `format_version` being raised in the same change. Until a
    release has published a fingerprint, version 1 may still change.
  - **What it covers:** tables and views; columns (type, nullability,
    default, collation, order); checks, keys and foreign keys; indexes,
    and whether each is valid; function bodies and settings
    (`SECURITY DEFINER`, `SET search_path` and the other clauses);
    triggers, and whether each is enabled, with those the engine keeps
    to enforce a foreign key; rewrite rules; row policies; sequences;
    owners and rights, column rights included; and the applied
    migrations, by name only. A kind the engine lacks (SQLite has no
    owners, rights, functions or policies) is empty.
  - **The same definitions give the same digest, whatever the
    history.** A reader renders what a definition means, never the
    order a database's history stored it in: every access-control list
    (a table's, a column's, a sequence's, a function's) is the sorted
    set of its `aclexplode` entries `(grantee, grantor, privilege,
    grantable)`, never the stored list, whose order records which
    grantee came first; a policy's roles, a table's or view's options
    and a function's settings are sorted too.
    An upgraded database and a fresh install with the same rights give
    equal fingerprints (HT-R-045's gate). Likewise a definition the
    engine prints in two ways, before and after a dump and reload, is
    rendered one way, and the reader fixes the session settings that
    change how definitions are printed.
  - **The readers** are the products' `schema_read` hooks, the only
    code that renders a definition: PostgreSQL's catalog for Stewardship
    ([Stewardship](#stewardship)); for Sync, SQLite's column, index and
    foreign-key pragmas, with `sqlite_master`'s SQL text only for
    checks, triggers and views, which no pragma reports (that text
    keeps each object as the Django version that made it wrote it).
    Each reader renders and hashes each object; the container and the
    comparison are the core's (`parishkit.schema_fingerprint`).
  - **The comparison:** two fingerprints are equal when their `objects`
    are; the release and the engine's version are recorded for diagnosis
    only, as each release pins its database image. A file of another
    `format_version`, `product` or `engine` cannot be compared: the
    comparison refuses it, with the reason, and never reports "equal".
    The report gives each object that is missing, extra or changed a
    line of its own, with both digests: migrations first, then
    relations, columns and the rest, each kind by name.
  - *Test:* a reader gives byte-identical fingerprints for two fresh
    installs of one release; changing one column default, function
    setting, grant, trigger state or index changes that object's digest
    and no other; the same grants made in two different orders give
    equal digests; the guard test fails a changed query without a new
    `format_version`.
- **HT-R-045 Made in CI, published signed.** *(Proposed)* The product's
  release workflow makes the fingerprint with the release's own image: a fresh
  install by its own install path (its migrations, logins and grants,
  as a site's are made), on the database image the release pins, read
  by `schema_read`. It publishes it as `schema-fingerprint.json` with
  its sha256 and provenance attestation (HT-R-007); a workflow that
  cannot make it publishes no release.
  - **Upgrade parity on the real path, before publishing.** The same
    workflow installs the previous published release by its own install
    path, upgrades it to the new release as a site's `change` does (the
    migrations, then the runtime grants, Stewardship's
    `database-grants` included), and reads it with the new release's
    `schema_read`. Its fingerprint must equal the one about to be
    published, or no release is published and the step names the
    objects that differ. "Previous" is the published, not withdrawn
    release just before the new one; its image is the one its own
    verified `release.json` names. (The upgrade from the floor that
    `min_from_version` names is proven by the upgrade-parity test,
    [HT-R-015](#resolution).) It needs no fingerprint of its own, so
    the first release with one is held to this too.
    - *Built for Stewardship (#3496):* `release.yml`'s `schema-fingerprint`
      job, before anything is signed. Its one script also runs on every
      pull request that runs the container tests, on the image built
      there, so a difference shows before a release. Both installs lack a
      site's configuration and data, so it does not see a migration that
      acts on those. (The upgrade-parity test stays: it runs only the
      migrations, as the test superuser, and shows both definitions.)
      An accepted difference's run (HT-R-042) comes with the first slice
      that can accept one.
  - **A restored database is another history.** A CI test restores a
    backup of a fresh install by the product's own restore path
    (Stewardship: `pk-restore`'s reload, the dump's grants and then
    `database-grants --after-restore`) and requires the same
    fingerprint as the fresh install.
  - **On the host.** The updater verifies a fingerprint
    ([Verification](#verification)), a failure being a refusal before
    anything stops, and keeps the
    verified copy of each release it installs in its state directory
    (HT-R-018); the running release's fingerprint is that copy, or is
    fetched and verified like the target's.
  - *Test:* the release workflow's structural test finds the
    fingerprint step, the upgrade-parity gate on the real install path
    (and its run for each accepted difference, HT-R-042), the assets
    and their attestations; the gate fails a release whose upgraded
    database differs; a fingerprint or `release.json` that fails
    verification is refused before anything stops.

### Hooks

| Hook | Inputs → outputs | Changes the host | Limit | A failure | May be empty |
|---|---|---|---|---|---|
| `host_checks` | → pass, or refusals in HT-R-002's form | no | short | refused | yes |
| `questions` | saved answers → each question with its default, check, whether secret and whether a re-run may change it | no | short | refused | no |
| `setup` | answers → the product's host pieces in place, data kept (HT-R-014) | yes | declared | the install stops with nothing started; a re-run goes on | no |
| `first_start` | answers, release → the release running (on a repair, again) | yes | declared | the install stops; a re-run finishes it | no |
| `handoff` | → lines to print: where to sign in, what to keep off the host | no | short | logged only | yes |
| `running_release` | → the image digest the running containers were created from; the core maps it to a release by the image's version label and that release's verified `release.json`, which must name the digest | no | short | refused | no |
| `images` | the verified release record → the digests to verify and pull | no | short | refused | no |
| `health` | → the path and answer HT-R-027 checks, and the product's own checks' results | no | short | install: stops; update: failed | no (unless a coarse hook covers it, HT-R-035) |
| `preflight` | target release → go, or refused with reasons | no | short | refused | yes |
| `validate_prerequisite` | prerequisite ID, answer → valid, or why not | no | short | refused | yes (type and bounds only) |
| `prune` | running and target releases → the images to keep; removes only the product's disposable data | yes | declared | refused | yes (keeps the running release's images) |
| `disk_needs` | target release → space for its images and the pre-change copy | no | short | refused | no |
| `schema_read` | the release whose image reads → the live schema as HT-R-044's fingerprint, read in one read-only transaction | no | short | before the barrier: refused; after `change`: failed | no |
| `link_needs` | target release → the bytes to upload after the stop, the endpoints they go to (host names, port 443), the rate recent uploads achieved (bytes a second, or none when there were none lately) and the limit of the step that uploads them; or nothing | no | short | refused | yes (nothing to upload) |
| `busy` | → idle, or busy with reasons; no answer counts as busy after `barrier_on`; at stage 2's cheap check ([A run](#a-run)) it is logged, *Decided (2026-12-21, #3616 and #3622 question 3), as built (#3620)*; at stage 4's first check it defers as built and refuses once #3622 is built (*Proposed, #3622; not yet built*, HT-R-035's **Answers**) | no | short | deferred; no answer at stage 4's first check: deferred as built, refused once #3622 is built | no |
| `barrier_on` | → new work blocked, undoably | yes | declared | `barrier_off`, deferred | no |
| `barrier_off` | → work allowed again, as before the barrier | yes | declared | failed, left for a person; in a timer run, the next firing's to undo (HT-R-046) | no |
| `quiesce` | → work in flight ended, writers stopped | yes | declared (the drain or stop grace) | abandoned | yes |
| `backup` | → the pre-change copy and where it is | yes | declared | abandoned | no (unless a coarse hook covers it, HT-R-035) |
| `change` | target release, the copy → the new release in place; how far it got | yes | declared | failed | no |
| `start` | → the new release serving its health check, with no background work | yes | declared | failed | yes |
| `resume` | → the barrier lifted on the new release | yes | declared | failed | yes |
| `rollback` | the failure, `change`'s report → rolled back, or left for a person | yes | declared | left for a person | yes (left for a person) |
| `undo` | *(Proposed, #3577)* → a `changing` record at `change`, not marked failed, undone because its change had not begun; or why it had (`outcome=failed`), told apart from no answer | yes | declared | the record marked failed, refused; in a timer run with no answer, refused, the next firing's to undo (HT-R-046) | yes (marked failed) |
| `serving` | *(Proposed, #3577)* release, with any failed `changing` record → serves as that release, or why not | no | short | `--record-running` records nothing, a failed record kept | yes (then nothing removes a failed record but `--resume`) |
| `notify` | outcome → the notice sent from the host, without the services the run stopped (HT-R-026) | no | short | logged, retried (HT-R-026) | no |
| `renotify` | *(Proposed, #3590)* the same, of a run that `notify` is not called for → an earlier notice that nobody got, tried again (HT-R-026) | no | short | logged | yes (then none is tried again) |

*(Proposed, #3527)* Beside its hooks, a module declares its needs, as
static data: the releases its tools support, its container runtime, the
programs an update runs (each with the version it accepts, if any, and
the service it answers through, if any) and the HTTPS endpoints an
update reaches, each redirect target named too unless the module says
why not. The updater's `--check-host` checks them
([HT-R-036](#checks-and-refusals)).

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
  on the host refuses before the barrier; `--now` without a terminal and
  with an answer missing stops with nothing changed; the timer never
  starts a `during` release; a pause ends on `--confirm` and fails at
  its limit; no secret's value is in any file the engine writes.

## The updater

### Timer and policy

- **HT-R-028 A host timer, not the portal.** The updater runs from a
  systemd timer as root, from a zipapp each release installs out of its
  verified image (as Sync's host command is). The installer (or P-12's
  migration) installs it. From then on it is replaced only by a newer
  release's updater: by its own update of itself, early in a run that
  goes on to install that release
  ([HT-R-048](#updating-itself-first)), or by a person's
  `--install-self` from a verified image (HT-R-052); and, once the
  installer ships, rewritten by its repair of the same release
  (HT-R-013). The web application never
  gets the container socket or any way to start a change.
- **HT-R-029 The policy.** *Decided (2026-12-14):* updates are on by
  default and daily for a new install; the Administrator chooses the
  cadence or turns automatic updates off (two settings since 2026-12-15,
  P-21); during a live campaign the Administrator chooses whether to
  hold updates, and the default is to keep updating. The policy holds:
  - `check`, "Check for new releases" (on by default);
  - `install`, "Install updates automatically" (on by default), and
    its cadence (`hourly`, `daily` by default, or `weekly`);
  - the window's start and end times, and the weekday for weekly;
  - `deferral_days` (see P-4);
  - for Stewardship, `campaign_hold`.
  The window applies to every cadence: an hourly cadence checks each
  hour inside the window, and a window may span the whole day. A change
  starts (at `barrier_on`, [A run](#a-run) stage 4) only inside the
  window and, once started, finishes past its end. `campaign_hold`
  applies whenever it is on, whether or not a campaign is live: neither
  the updater nor the portal judges "live" for it. The Administrator
  turns it on for a campaign and off afterwards in the portal's
  settings, and Home shows it while it is on.
- **The timer** fires every 15 minutes; the updater decides from the
  policy whether it is time, so a policy change needs no new unit. A
  host that is off through a window waits for the next one.
  - **The timer's run.** *(Proposed, #3574)* The timer starts
    `parishkit-PRODUCT-update --timer`, the update run `--now` makes,
    with the policy obeyed. Once it holds the product's locks it reads
    the policy and keeps its last good copy (P-9). Once it has read the
    records that hold or refuse every run (a hand-off, a `changing`
    record, HT-R-046), and settled a change cut short as every next run
    does, and before it fetches anything or asks the product anything
    for an update, it decides (P-6's wrong clock and time-zone
    database, the jitter, the turn): a run that may not check ends with
    nothing to do (exit status 0), saying why and when its next turn
    begins, so a timer run outside its turn contacts neither GitHub nor
    Docker, except to settle a change cut short (Docker, and GitHub only
    if the updater's own copy of cosign is missing). It decides under the locks rather than before them, so that
    the turns it compares are ones no other run is writing, and its
    status file, which needs the locks, says why. A run that may only
    check (installing off or held) resolves, and ends deferred with the
    release found waiting, installing nothing; so does one that finds no
    newer release old enough yet (P-4), naming the first to be, and one
    the last look stops. A run with nothing newer ends with nothing to
    do. Before it asks the product anything, to settle a change or to
    update, a timer run asks systemd whether the product's container
    runtime runs, if it names one (Stewardship's: `docker.service`), and
    refuses if it does not, since a question would start one that a
    person stopped ([HT-R-036](#checks-and-refusals)). A run by hand does
    not ask.
  - **The server's zone.** *(Proposed, #3574)* For the default window
    (P-6), the updater asks systemd for the server's zone
    (`timedatectl show --property=Timezone --value`), since its file
    layer reads no link; it asks only when the default is the policy
    used, and only once the records are read. An answer that names no
    zone gives UTC.
  - **The units.** *(Proposed, #3574)* The service,
    `parishkit-PRODUCT-update.service`, runs
    `/usr/local/sbin/parishkit-PRODUCT-update --timer` once
    (`Type=oneshot`), after the network is up and after the units the
    product's hooks need running (Stewardship's: `docker.service` and
    `containerd.service`), with no start-up limit
    (`TimeoutStartSec=infinity`: a run that installs takes hours, and
    each of its steps has its own limit), a deferral counted as success
    (`SuccessExitStatus=75`), TERM to the run alone at a stop
    (`KillMode=mixed`, so it stops its own children, each within its
    grace, before systemd's KILL to all), SIGPIPE not ignored
    (`IgnoreSIGPIPE=no`, as the plan asks; defence in depth, since the
    supervisor already gives each child the default action, with
    `posix_spawn`'s `setsigdef`), and a stop timeout the product gives,
    longer than its hooks' longest clean-up (Stewardship's: the host
    half's hour, HT-R-047, and a quarter hour more). The product's units
    are ordered, never wanted or required: at a shutdown systemd stops
    the run before them, so the clean-up still has Docker, and a firing
    never starts one a person stopped. It sets no `TZ`: the run reads
    the window's zone from the policy itself, so a change of the policy
    needs no new unit, which a `TZ` in the unit would. The timer,
    `parishkit-PRODUCT-update.timer`, fires at each quarter hour by UTC
    (`OnCalendar=*-*-* *:00/15:00 UTC`), makes up no firing missed while
    the server was off (`Persistent=false`), and is wanted by
    `timers.target`; the service is not enabled. Each updater's zipapp
    carries them. P-12's migration installs them first; from then on
    every run that will install a release makes them the running
    updater's own before it installs, and so does `--install-self`
    ([The units](#updating-itself-first),
    [#3584](https://github.com/epiphany40223/parishkit/issues/3584)).
  - **Stops the units do not govern.** *(Proposed, #3574; each to be
    shown on a real server)* A reboot or power-off may cut the
    clean-up short whatever the stop timeout: systemd's `reboot.target`
    and `poweroff.target` give the whole shutdown 30 minutes
    (`JobTimeoutSec=30min`) before forcing it, less than the host
    half's hour. A run cut short past the point of no return leaves
    the site held for a person (HT-R-046), as any kill does; one cut
    short earlier is undone at the next firing. And
    Ubuntu's `needrestart`, after an unattended upgrade of a library or
    of Python, may restart the service in the middle of a run, which
    the run takes as any stop (TERM, then its clean-up); the installer's
    work may exclude the service from it.
  - **What `--now` says.** *(Proposed, #3574)* `--now` reads the policy
    and keeps its copy as the timer's run does, and logs what it skips
    (P-21: each skip): the window, the cadence or the hold, when by them
    no update would be installed now, the hold or installing off also
    when the policy names the window first, and the deferral of each
    release not yet old enough. It does not ask systemd whether the
    clock is synchronized: that is the person's to judge, and
    `--check-host` asks it. It asks systemd only for the server's zone,
    and only when the default policy is used, as the timer's run does.
    `--resume`, a person's run too, does the same, its log naming
    `--resume`. `--record-running`, which installs nothing, reads no
    policy and keeps no copy.
- **Jitter.** Each host checks at an offset derived from its install
  ID (in `state.json`; Stewardship's is its deployment UUID), within
  the first half of the window (for an hourly cadence, of
  each hour), so installations do not all pull at once and a deferred
  run has time to retry. *Decided (2026-12-19, #3216; written in
  #3574):* from its offset on, the updater checks at every firing inside
  the window, until it has installed one release.
- **A turn.** *(Proposed, #3574; with the hourly cadence it changes the
  Decided "until it has installed one release" above, pending the
  Administrator's answer on the pull request)* At most one release is
  installed in each window, or with the hourly cadence in each hour of
  it counted from its opening, so that P-4's "as soon as possible" needs
  no night's wait. A window's turn is named by the local date it opens
  on (`2026-12-20`), and an hour's by the local time it opens at, with
  the zone's offset then (`2026-12-20T03:00-05:00`), so the two readings
  of a repeated hour are two turns, and moving the start by whole hours
  keeps an hour's name. Any other change of the window or the cadence
  may allow one more install that night, or skip one. A change that
  started, however it ended, uses its turn up, and a deferral does not.
  *(Proposed, #3574)* A change started means a timer run that wrote the
  `changing` record and did not end deferred: the status file keeps that
  turn's name as `turn_used` ([HT-R-031](#logging-and-status)), and
  `state.json` keeps it too once the change succeeds or is undone
  ([HT-R-019](#host-state-and-locks)); the turn is used if either
  names it. So is the turn named by the `changing` record of a change
  that was cut short, whose run may have written neither: the run that
  finds the record writes its turn to the status file, and to
  `state.json` before it removes the record. *Decided (2026-12-20, #3574;
  it narrows the Decided "until it has installed one release" above):* an
  abandoned change (a backup that failed, or one of the host half's
  refusals behind the barrier) uses its turn as a failed one does; a night
  on which nothing could start uses none. That follows
  [P-11](#stewardship)'s first phase,
  where such an abandonment "is retried in the next window, not every
  15 minutes": otherwise each firing would stop the scheduler again,
  take a backup again and send the notice again. A deferral, which
  stops nothing for long, is retried at the next firing. A
  `--now` uses no turn, since it is in none of the timer's: after one,
  the timer may still install a newer release in that night's turn.
  Two names are compared only for equality, so one written while the
  clock was years ahead blocks nothing once it is right. With installing
  off or held, a turn is a day's window whatever the cadence, since the
  updater then checks once a day (P-21).
- **The last look.** *(Proposed, #3574)* After stage 4's first `busy`
  check, which may take minutes, and just before the `changing` record and
  `barrier_on` ([A run](#a-run) stage 4), a timer run reads the policy
  file again, asks systemd about the clock again and decides again, as
  at its start. It goes on only if it may still
  install, in the turn it began in; otherwise it ends as a deferral
  does, having changed nothing, and says why. So a hold turned on, or
  installing or checking turned off, while the run prepared (which can
  take an hour) holds it (P-17, P-21), which a look at the clock alone
  would miss.
- **P-6, window and retries.** *Decided (2026-12-15, #3216):* the
  default window is 02:00 to 05:00 daily, stored as local times with the
  IANA time zone of the Administrator who set it (and shown in each
  viewer's browser time, per
  [UI-R-018](../ui-conventions/spec.md#controls-and-saving)); a busy
  product is retried every 15 minutes inside the window, then the next
  window; the run also waits for a scheduled backup to finish
  (*Decided 2026-12-21, #3622; not yet built:* for any critical work
  that holds it off, the "No critical work held" row of
  [the checks](#checks-before-and-after-a-change),
  [HT-R-053](#maintenance-barrier); until it is built a run does not
  wait for a backup, HT-R-048's note). A
  named zone needs the system's time-zone database, which the standard
  library's `zoneinfo` reads (no Python package may supply it), so the
  installer installs the distribution's `tzdata` package. So the window
  does not move at daylight-saving changes. *(Proposed)* With no policy
  file, the default window is in the host's zone (the IANA name
  `/etc/localtime` links to, or UTC when it names none). A zone that
  cannot be loaded is a damaged policy: the last good copy, or else that
  default, is used, and Home names the zone.
  - **The window at a change of the clocks.** *(Proposed, #3574)* It
    opens the first time the zone's clocks reach the start, and closes
    the first time after that they reach the end, which is how a person
    reads a clock. So a start in the hour that spring skips opens as the
    clocks jump; a window across the hour that autumn repeats is an hour
    longer; one that lies wholly in a skipped hour does not open that
    night.
  - **No time-zone database.** *(Proposed, #3574)* On a host without one
    the updater neither checks nor installs, and says to install
    `tzdata`, since a window guessed in UTC could fall in the middle of
    the day. Nor does it check once a day by UTC alone: the installer
    installs `tzdata`, so only a person removes it, and a person must
    put it back. The stall is the signal: the last successful check
    stops moving and the alert for it tells the Administrator
    ([HT-R-031](#logging-and-status)), where checks that went on would
    keep that alert quiet while nothing could be installed.
  - **A wrong clock.** *(Proposed, #3574)* A timer run whose clock
    systemd does not call synchronized (as `--check-host` asks,
    [HT-R-036](#checks-and-refusals)) neither checks nor installs, since
    by a clock wrong by a minute or by years neither the window nor a
    release's age can be told; the next firing asks again, and a clock
    that stays so is noticed in the same way. A release
    published later than the clock says it is now is never old enough,
    even with a deferral of 0, since then the clock is slow.
- **P-9, where the policy lives.** *Decided (2026-12-15, #3230):* each
  portal's settings (Stewardship: an Administrator-only System settings
  section; Sync: its Settings) write a small, non-secret policy file
  through a directory mounted into the container; the updater reads it
  as untrusted and bounded, and uses its last good copy, or the
  default, when it cannot. Root reads it as Sync's
  [R-OTH-11](../sync/host-tooling/spec.md#other-safety-requirements) and
  [R-DUR-3](../sync/host-tooling/spec.md#durability-and-power-cuts)
  require: only a regular file of its one fixed name, opened without
  following a link, from a directory whose owner (the product's
  account) and mode (not writable by group or others) it checks first,
  read up to a small size limit, with an empty or cut-short file
  counted as damaged, never as "no policy". The file chooses when,
  never what: verification does not depend on it. *Decided (2026-12-19,
  #3216; written in #3574):* the directory and the file may be owned by
  root or by the product's account, since a person writes the file until
  the portal does.
  - **The file.** *(Proposed, #3574)*
    `/etc/parishkit-PRODUCT/policy/update-policy.json`, at most 4 KiB,
    JSON like the tools' other files:

    ```json
    {
      "format": 1,
      "check": true,
      "install": true,
      "cadence": "daily",
      "window": {
        "start": "02:00",
        "end": "05:00",
        "time_zone": "America/New_York"
      },
      "deferral_days": 2,
      "campaign_hold": false
    }
    ```

    `cadence` is `hourly`, `daily` or `weekly`. `weekday` is a day's
    English name in lower case, the day the window opens on: required
    with `weekly`, and with another cadence left out or null, or a
    day's name, which is then not used. `start` and `end` are `HH:MM`
    from `00:00` to `23:59`. An end at or before the start is the next
    day's, so equal ones span the whole day, and a window is at least an
    hour, so that the jitter leaves two firings. `deferral_days` is a
    whole number from 0 to 30. `campaign_hold` is only for a product
    with campaigns. Every field but `weekday` is required, so a misspelt
    name is never taken for a choice left out; it is passed over and
    named as a field not known ([HT-R-031](#logging-and-status)), as one
    inside `window` is (`window.NAME`).
  - **The last good copy.** *(Proposed, #3574)*
    `/var/lib/parishkit-PRODUCT/update-policy.json`, root's: the fields
    of the file this updater knows, and no others. Every timer run,
    whatever it then decides, and every `update --now` or `--resume`
    writes it, once
    it holds the product's locks, when it has read a good file that
    differs from it; `--check-host` never does. A copy that cannot be
    written is logged and the run goes on. It also stands in for a file
    that is missing, since a lost file must not turn updates back on.
  - **A damaged file with no good copy.** *(Proposed, #3574; this
    changes the Decided "or the default" of P-9 above and P-6's "or else
    that default", pending the Administrator's answer on the pull
    request)* The default then says when to check, but nothing is
    installed until the file is put right, since nobody can tell whether
    updates were on. So too when the file is missing and its copy is
    damaged: nothing is installed until the file is written again. A
    file that was never there, with no copy, gives the whole default.
  - **What is said.** *(Proposed, #3574)* Whenever the file is not what
    is used, the update log, the status file and `--check-host` say what
    is, and what is wrong with the file. The status file's `policy`
    field does so for every run that read the policy
    ([HT-R-031](#logging-and-status)); `--check-host` printing it is
    still to come.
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

### Updating itself first

*Decided (2026-12-19, #3216):* the updater updates itself first, then
upgrades. Seeing a newer contract, the running updater installs the
verified new release's own updater, and that updater, which knows the
contract, runs the whole upgrade. An updater never runs only the steps
it recognizes. The refusal stays only as a backstop: if the self-update
fails, nothing has stopped, the site stays on its release, and the
failure is reported.

HT-R-048 to HT-R-052 are this draft's design of it
([#3523](https://github.com/epiphany40223/parishkit/issues/3523)).
*Decided (2026-12-20, #3523):* the Administrator answered its five
questions as the draft recommended: a self-update for every newer
release, not only for one with a newer contract (HT-R-048's **When**); a
newer updater kept when its run then refuses (HT-R-048's **No
self-update**); a timer run under the old unit's shorter limits
deferred once the new units are in (HT-R-048's **The old unit's
limits**); `--install-self` shipped (HT-R-052); and each item marked
*Decided* as it is built.
[#3584](https://github.com/epiphany40223/parishkit/issues/3584) built
them, but for the parts each rule still marks *Proposed*. One rule it
built differs from the text the Administrator first saw, and the
Administrator chose it on 2026-12-21: the units are made the running
updater's own by every run that will install, before it installs, not
at the end of every run (HT-R-048's **The units**).

- **HT-R-048 Update itself first, once.** *Decided (2026-12-20,
  #3523), as built (#3584; stage 2's first, cheap `busy` by #3616),
  but for the update intent and the holds that replace the extra locks
  ([HT-R-053](#maintenance-barrier), #3622), which are not yet built
  (until they are, a run that a hold would put off goes on, updating
  itself first if it would, and Stewardship's host half takes the backup
  and copy locks itself, as today). **The units**' timing was decided on
  2026-12-21 (#3584).*
  - **When.** A run updates itself when it will install a release and
    the target's updater is newer than the running updater: the process
    that runs, whichever file it was started from, never the file at
    the installed path. A run will install when it is a timer run whose
    policy lets it install now, an `update --now`, or a `--resume`
    (P-21, HT-R-046).
  - **Every newer release.** Each release carries its own updater, so a
    self-update comes with nearly every update, not only with a newer
    contract. The hand-off then runs, and is tested, on every release,
    and the updater that runs a release's host half is that release's
    own (HT-R-047). The cost: every update goes through the copy, the
    swap and the exec, so a defect in an updater's sending side stops
    the updates of every host that runs it, until a person uses HT-R-052's
    way out. Updating only when a contract number changes is in
    [Rejected approaches](#rejected-approaches), as proposed.
  - **No self-update.** A run that only checks or reports (checking on
    and installing off, `--check-host`, `--check-schema`, *(Proposed)*
    `--check`), a run
    deferred by timing (the window, the cadence, the deferral, the
    hold) or by stage 2's first, cheap `busy` (*Proposed, #3622:* or a
    hold read with it), and a run with nothing to install never replace
    the updater. A run the new updater then refuses (a manual
    prerequisite not supplied, `preflight`, a target withdrawn
    meanwhile) or defers (busy at the barrier, a hold) has replaced it
    already. That is intended: the new updater is newer
    and genuine, and the next run needs it anyway.
  - **The first release that carries the updater** meets no older one:
    the scripted upgrade delivers it and a person installs its updater
    ([P-12](#re-runs)). Its first self-update is to the release after
    it.
  - **The order.** The running updater does only what choosing the
    target and taking its updater out of the image need. All of it reads
    the running release and only the target's fixed fields
    ([The release record](#the-release-record)):
    - stage 1 of [A run](#a-run): a failed `changing` record, which ends
      every run but `--resume`; the resolution; `release.json`
      verified;
    - stage 2's timing decisions and its first, cheap `busy`, which
      reads only the running release (*Proposed, #3622:* with the update
      intent written first and the holds read with it, HT-R-053);
    - its own units, as every installing run makes them (**The
      units**), which the new updater then makes its own in turn;
    - stage 3 up to the pull: the locks, the unfinished change, a
      hand-off record (HT-R-051), HT-R-033's backstop (these four made
      first, before stage 2's decisions, as stage 1 says), the holds
      (*Proposed, #3622*), `prune` and the disk check, then the target's
      product image verified and pulled by digest, the one image it
      needs.

    Then it installs the new updater (HT-R-049) and hands the run over
    to it in the same process, the locks still held (HT-R-050). The new
    updater starts the run again at stage 1 and runs all of it, each
    check included: stage 2's prerequisites and `preflight`, stage 3's
    other images, both busy checks, the barrier, the change and
    everything after. An image already on the host is not pulled again.
  - **In a resume.** `--resume` and `--resume --to X.Y.Z` hand over too,
    with the site as the failed change left it: perhaps behind the
    maintenance page, with the writers stopped, and the `changing`
    record marked failed (HT-R-046). This is where the decision matters
    most, since the fix release is the one the old updater does not
    know. The self-update changes none of it: this run has stopped
    nothing and writes no `changing` record of its own, the failed
    record stays as it was for the new updater's resume, and Home keeps
    HT-R-031's "held for a person" line. Wherever this section says
    that nothing was stopped, it means by this run.
  - **Pinned.** The new updater installs only the target it was handed,
    verified again with its own pinned cosign (HT-R-050). If that
    release is not eligible under the new updater's own rules (withdrawn
    meanwhile, or behind a release whose manual prerequisites wait,
    P-16), the run ends refused, with nothing stopped; a newer release
    waits for the next run.
  - **Once per run.** An updater that took over a run never updates
    itself again in it: a target that names an updater other than
    itself (by sha256) is refused as a defect, so hand-offs cannot
    loop. Every run, handed over or not, likewise refuses a target of
    the running updater's own release whose `updater.sha256` is not the
    running updater's (a release published twice, before P-23).
  - **Never older.** No tool replaces the updater with an older
    release's, except HT-R-052's putting back of the previous copy after
    a failed self-update. An updater newer than its target runs that
    target itself, with HT-R-047's number check as the guard. That
    happens with a person's `--now --to` a release older than the
    updater, after a newer one failed or was withdrawn. An installer
    repair (HT-R-013) keeps an installed updater newer than its
    release. When Sync adopts the core, its rollback, which puts the
    previous release's own host files back
    ([Sync's updater](../sync/deployment/spec.md#updater), step 6),
    leaves the updater's zipapp and units alone.
  - **The units.** The updater's systemd units (its service and its
    timer) are made by its zipapp, so a run always has its own. Nothing
    replaces the updater at the end of a run. The zipapp alone is
    swapped before the hand-off, since a unit changed under the running
    service could change its limits partway through. *(Decided
    2026-12-21, #3584, as built: it replaces "the end of every run,
    whatever its outcome".)* **Every installing run** makes the
    units the running updater's own: every run that will install (a
    timer run whose policy lets it install now, an `update --now`, a
    `--resume`), once its policy lets it and stage 2's cheap `busy` has
    not put it off (#3616), and before anything else of the
    install, the self-update included. Each unit file that differs is
    written, then a `daemon-reload`. A run that only checks, is put off
    by its policy or has nothing to install leaves them as they are.
    `--install-self` does the same (HT-R-052). So a handed-over run puts
    the new updater's units in as it goes on, and units that a run could
    not write, or a reload that failed (a refusal at the `units` step,
    with nothing stopped, notified once while it repeats), are tried
    again by the next run that installs, before it changes anything,
    rather than never.
  - **The old unit's limits.** A timer run still lives under the unit
    it was started in, which after a hand-off is the old updater's: its
    stop timeout, `KillMode`, sandbox and environment. So in every
    installing timer run (the rule above), before stage 4 and before
    anything stops, the updater compares the limits its own service
    unit declares with those of the unit it runs in (`systemctl show`).
    When the running unit gives less (a shorter stop timeout, or another
    `KillMode`; an answer it cannot read counts as less), it installs
    its own units with a `daemon-reload` and ends the run deferred
    (HT-R-035), with nothing stopped, and the next firing starts under
    the new units (#3523's third answer). One that gives less with this
    updater's units already in (a drop-in, or a reload owed by a run
    before) is read again and deferred the same way, and also notified
    once while it repeats, since a person may have to remove what
    shortens it. A hand-run `--now`, which no updater unit starts, skips
    this check. *(Proposed, not yet built:* the sandbox and environment
    compared too, and the release's CI running each new updater under
    the previous release's unit.*)*
  - *Why:* an updater replaced only after an upgrade would run every
    newer release's host half itself. Meeting a contract it does not
    know, it could only refuse, which strands the host behind that
    release, or run the steps it knows, which half-upgrades it.
  - *Test:* with a fake release whose updater is newer, the old updater
    makes only the steps above, pulls only the product's image, installs
    the new one and hands over, and the new one completes the update; a
    `--resume --to` hands over with the failed record unchanged and
    finishes it; a run that only checks, is held, is deferred or is busy
    at the cheap check replaces nothing; a handed-over run whose target
    names another updater is refused, and so is a target of the
    updater's own release with another sha256; an older target never
    replaces a newer updater; a run that does not update itself takes
    no updater out of the image; after a take-over the units are the
    running updater's; a timer run under a previous unit with a shorter
    stop timeout installs its units and defers with nothing stopped;
    units a take-over could not write or reload are refused and notified
    once, and the next installing run puts them in (a timer run under
    the shorter unit then defers); a run by hand puts in units that
    differ before it installs.
- **HT-R-049 The new updater proves itself.** *Decided (2026-12-20,
  #3523), as built (#3551, #3584).* Before it replaces anything, the
  running updater:
  1. copies the zipapp out of the target's image, verified and pulled by
     digest (HT-R-017), from the path `release.json`'s `updater` names,
     into a new file beside the installed one, flushed to disk. It is in
     the same directory, so the swap is one rename, and named as an
     atomic write's temporary of the installed name, so the sweep of
     such leftovers removes it after a power cut (Sync's
     [R-DUR-26](../sync/host-tooling/spec.md#durability-and-power-cuts)):
     every self-update and every `--install-self` first removes what an
     atomic write of the installed name or of its previous copy's left
     beside them.
     It must pass the checks the installed updater passes (Sync's
     `trusted_zipapp`): root's, one name, not writable by group or
     others, in its trusted directory. The product takes it out, alone
     (#3584: a run that hands over takes none of the target's other
     files, which are the new updater's to take, and a run that does not
     takes no updater), and holds the path to the directory its images
     may carry it in ([Stewardship's](#stewardship)); what a record
     without `updater` means is in
     [the release record](#the-release-record);
  2. checks its sha256 against `updater.sha256` in the verified
     `release.json` ([Verification](#verification) step 3), so the
     image's signature and the record's attestation vouch for the same
     bytes;
  3. tries it: runs it once as an ordinary supervised child, with no
     lock (Sync's
     [R-LCK-11](../sync/host-tooling/spec.md#locking)), a 60-second
     limit, and the interpreter, options and environment the exec will
     use (HT-R-050 step 6), in its self-test mode. The self-test writes
     nothing: no log line or rotation (HT-R-030), no status file,
     nothing under `/var/lib` or `/run`. It imports every module of the
     zipapp and reads its package data, reads `state.json`, the policy
     file, any hand-off record and any `changing` record (which it must
     read to finish a held run) without changing them, checks that its
     own cosign pin (version and sha256) is well formed, and runs the
     installed cosign once to show that it starts. It prints one line:
     its release, which must be the target; the hand-off numbers it
     accepts (HT-R-050), which must include the running updater's; and
     whether the installed cosign is its pin. A cosign that is not its
     pin is expected when a release moves the pin, and is no failure:
     the new updater installs its own as it takes over (HT-R-050). Any
     other answer, an overrun or a non-zero status fails it.

     It is run as `self-test FORM`, where `FORM`,
     now 1, numbers the line's form. The line is a JSON object on a line
     of its own, with nothing before or after it on standard output or
     standard error:

     ```json
     {"self_test": 1, "release": "TAG", "handoffs": [1], "cosign_pinned": true}
     ```

     `self_test` is the form; `handoffs` the hand-off numbers it
     accepts; `cosign_pinned` whether the installed cosign is its pin. A
     reader accepts a field it does not know. The one that asks names
     the form, so a release that changes the line keeps answering the
     form the installed updaters ask for, for as long as an update from
     them is supported. An updater asked for a form it does not have
     refuses with exit status 64, which fails the self-test. Its
     environment is the run's but for `PATH` and `LC_ALL`, which the
     tools fix for every program they start, and any variable whose name
     is not a plain identifier (a function bash exported), which the
     tools give no program they start as a child.

  A failed step is a failed self-update (HT-R-052).
  - *Why:* the swap is what can leave a host with a broken updater, so
    the bytes are proven genuine, and shown to start as a run starts,
    before it.
  - *Test:* a zipapp with one byte changed, one that fails an import,
    one of another release, one that does not accept the running
    hand-off number, and one that hangs each fail with nothing
    replaced; so does an image whose digest is not signed; a target
    whose updater pins another cosign passes the self-test, which writes
    nothing.
- **HT-R-050 The hand-off keeps the locks.** *Decided (2026-12-20,
  #3523), as built (#3584), but for the release's CI below.* The
  running updater hands
  over by replacing itself in its own process (`execve`), so the locks
  are never released between the two updaters:
  1. It has no child left (every call ended and reaped, a lock holder's
     included, Sync's
     [R-LCK-8](../sync/host-tooling/spec.md#locking)), and this run has
     stopped nothing of the product (in a resume, the failed change may
     have, HT-R-048).
  2. It imports every module, and reads every piece of package data,
     that the rest of the hand-off and HT-R-052's failure path can
     reach: in practice the whole package, eagerly, as the hand-off
     begins. From step 4 on, the installed path holds the new release's
     zipapp, and Python reads a zipapp's modules by its path, so a
     module loaded later would come from the new file, or fail to load.
     For the same reason, a traceback logged after step 4 is formatted
     without source lines.
  3. It writes the hand-off record (HT-R-051), flushed to disk.
  4. It keeps the running updater's own zipapp as the previous copy
     beside the installed one: a copy, made by an atomic write and
     flushed, never a hard link, since a zipapp with two names is
     refused at start (Sync's `trusted_zipapp`). Run by hand from the
     previous copy, it leaves that copy as it is. The copy is named as
     the installed one with `.previous` after it. Then it renames the
     new file over the installed one and flushes the directory. From
     then on, until the previous copy is back (HT-R-052), it starts
     nothing by the installed path, a held call included (a lock
     holder's launcher starts the zipapp by that path).
  5. It flushes standard output, standard error and every log handler,
     since an exec drops what is buffered, so its last lines ("handing
     over to X") are kept. It clears close-on-exec on the three lock
     descriptors, the server-wide, intent and deployment locks
     (HT-R-018), where they already are, on purpose. Every other
     descriptor stays close-on-exec; it ran Sync's
     `mark_inherited_non_inheritable` at start, so nothing its launcher
     left open is passed on either. So the new updater inherits nothing
     else but standard input, output and error (a `--now`'s terminal,
     or the unit's journal).
  6. It blocks HUP, INT and TERM, then reads its signal count. A signal
     counted by then ends the run as an interrupt instead of the exec
     (below). Otherwise it resets the handlers to their defaults, closes
     its signal wakeup descriptor and execs the installed path, the
     signals still blocked. It uses the interpreter and options it was
     started with (`sys.executable` and the options in
     `sys.orig_argv`, which include `-I`, as Sync's lock holder's
     launcher requires), the arguments `handoff RUN_ID --locks S,I,D`
     (the three lock descriptors' numbers, in that order), and its
     run's environment, unchanged. A blocked signal stays pending
     across the exec, and the new updater unblocks the three only once
     its own handlers are in, so none is lost and none kills it half
     started.

  - **No fixed numbers.** The lock descriptors are not moved to fixed
    numbers before the exec; their numbers travel in the arguments and
    the record instead. The old updater's lowest descriptors already
    hold its signal wakeup pipe and selector (Sync's `Syscalls.prepare`
    opens them first). A `dup2` onto a fixed number closes whatever is
    there, which would leave a failed exec's clean-up with neither, and
    releases a lock whose only descriptor sat on that number. The
    check below proves each descriptor's identity and mode, so a fixed
    number would add no safety.
  - **An interrupt in the hand-off.** One counted before the rename
    ends the run as HT-R-052's undo does (the new file and the record
    removed), logged as an interrupt, with nothing stopped. One counted
    after the rename leaves the swap and the record as they are and
    ends the run: the next run finds HT-R-051's second case and goes on
    with the new updater.
  - **An exec that fails** (it returns an error) undoes step 6 and the
    inheritable flags of step 5: the three descriptors close-on-exec
    again, the handlers and the wakeup descriptor back, the signals
    unblocked. Then it follows HT-R-052, every lock held until the
    process ends.
  - **Why the locks hold.** A `flock` lock belongs to its open file
    description, which an exec keeps open in the same process, so at no
    moment can another run take one. The process keeps its PID, so the
    systemd unit's main process, its stop timeout and its journal stream
    stay the run's, and a `--now` keeps its terminal for the questions
    still to come. The updater's units pass no descriptors of their own
    (no `Sockets=`, `OpenFile=` or descriptor store), so the new updater
    meets only those the old one passed.
  - **The new updater's first acts,** before it reads anything else:
    1. It proves that each descriptor `--locks` names is exactly its
       lock file and holds it exclusively through that descriptor, with
       the check the lock holder's mode makes (Sync's `check_inherited`,
       [Locks](../sync/host-tooling/spec.md#locks)), and makes them
       close-on-exec again, so no child inherits them (R-LCK-11).
    2. It reads the hand-off record and checks that it names this run
       (`RUN_ID`), this process (its PID and its start time, which an
       exec keeps and nothing else matches, so a stale record never
       matches), the same descriptor numbers, and its own zipapp's
       sha256 and release as the updater taking over.
    3. When the installed cosign is not its pin, it installs its own
       before it verifies anything again: downloaded, checked against
       its stamped sha256 and renamed into place, as Sync's
       `install_cosign` does. Every run that verifies does the same, so
       a run after a cut-short hand-off (HT-R-051) has its cosign too.
    4. It writes `state.json`'s `updater` naming itself, removes the
       record, logs that it took over the run and from which updater,
       and goes on at stage 1.

    A failure in these is logged and ends the run refused, with nothing
    stopped and the record left for the next run (HT-R-051); the locks
    go as the process ends.
  - **Nobody can fake a hand-off.** The lock files are root's, mode
    0600 ([R-LCK-6](../sync/host-tooling/spec.md#locking)), so only root
    can hold an open file description on one, and only the process that
    wrote the record matches its PID and start time. `sudo` also closes
    every descriptor from 3 up before it runs a command. A recovery tool
    that takes the locks with bash's `flock` leaves its descriptors open
    to its own subshells and to each call's `timeout` (HT-R-033), but each
    of those is another process, which the record does not name.
  - **A numbered form.** The arguments, the descriptors and the record's
    fields are the one interface between two releases' updaters, so it
    is numbered as HT-R-047's is: the hand-off number is 1, and a
    changed form takes a new one. An updater accepts the number of every
    older updater it may replace, from the first release that carries the
    updater on, until the floor
    ([#3517](https://github.com/epiphany40223/parishkit/issues/3517))
    leaves no host that could run it.
    *(Proposed, not yet built)* The release's CI hands over from the
    previous release's updater to the new one, with a fake product. For
    the first release that carries the updater, which has no previous
    one, it hands over between two builds of the same tree stamped with
    different versions.
  - *Test:* in a container or CI, with real locks: at every step of the
    hand-off a second updater, a recovery tool and a host command find
    the locks held; the new updater inherits exactly the three lock
    descriptors besides 0 to 2, at the numbers the old one held them;
    a hand-off started by hand without the locks, or whose `--locks`
    names a shared lock, another file's, a closed descriptor, or a
    record of another PID or start time, is refused with nothing run;
    an exec that fails (a fake that returns an error) still logs,
    restores, writes the status and notifies, with every lock held
    until the process ends; after the rename, HT-R-052's path runs
    with the installed path holding a zipapp of another layout,
    finishes, and loads no module from it; a signal at each step is
    acted on or stays pending across the exec, never lost; the last
    log line before the exec is written; a `--now` keeps its terminal.
- **HT-R-051 The hand-off record and a run cut short in it.**
  *Decided (2026-12-20, #3523): the record and `state.json`'s
  `updater`, as built (#3584), but for which tools write that field and
  how the installed updater is told, Proposed below (#3608), since
  `--record-running` writes no `updater`. A run cut short stays
  Proposed and not yet built: until it is, a record left behind is a
  refusal that changes nothing, notified once while it repeats, whose
  message names the two updaters and the target the record names and
  the way on: the installed updater's own `--install-self` (which is
  either updater the record names, whether or not the swap happened),
  or that of the updater taken over to, copied out of its verified
  image; either clears it (HT-R-052).*
  - **The record** is a file of its own, `handoff`, beside the
    `changing` record in `/var/lib/parishkit-PRODUCT/`, written and
    removed as Sync's
    [state files](../sync/host-tooling/spec.md#state-files) are. It
    holds the run ID; the run's options (the timer, or `--now` with its
    `--to`, `--resume` or answers file); the target (its release and the
    sha256 of its verified `release.json`); the updater handing over and
    the one taking over (each its release and sha256); the handing-over
    process's PID and start time (field 22 of `/proc/self/stat`); the
    three lock descriptors' numbers; the hand-off number; and the time.
    It is kept out of `state.json`, which names the release and which
    `--record-running` and the installer write too, so that no writer of
    `state.json` can drop it.
    No `changing` record is written: this run stops nothing.
  - **The installed updater is told from its own file.** *(Proposed,
    [#3608](https://github.com/epiphany40223/parishkit/issues/3608), as
    built.)* No tool takes the installed updater's identity from
    `state.json` alone. It is the release of whichever known identity
    has the installed file's sha256 (`--install-self`'s own, the
    hand-off record's two, `state.json`'s `updater`), else the release
    the build stamps into the zipapp's launcher, read as text and never
    run (HT-R-052). A run started from the installed path is that file,
    and names itself by the release its build stamped in (as its
    product's tag) and the file's sha256 (HT-R-050's `from`).
  - **`state.json`'s `updater`**, when it is there, names an installed
    updater by its release and sha256: the one the last tool that knew
    it wrote. *(Proposed, #3608.)* Its writers are the installer's step
    8, each new updater as it takes over, before it removes the record
    (HT-R-050), `--install-self` (HT-R-052) and, once it is built, a run
    that clears a record cut short (below). A server [P-12](#re-runs)
    moved has a `state.json` that names no `updater` (written by hand
    until `--record-running` takes `--root` and `--yaml`, P-12's step
    5), and neither `--record-running`
    ([HT-R-033](#host-state-and-locks)) nor an update run adds one; one
    already there is kept. So such a server has none until its first
    self-update or `--install-self`, and a hand-off cut short past the
    swap leaves it naming the updater before, or none. No tool therefore
    relies on it, and on every server the installed updater is told as
    above. As in Sync's `state.json`, a reader accepts a field it does
    not know, and a field keeps its name and meaning in later releases,
    so the previous copy reads what a newer updater wrote.
  - **Cut short.** A kill or a power cut between the record and the
    take-over leaves the record. The next run, from the timer or by
    hand, reports it as soon as it reads it, and acts on it only under
    the locks, before any other step; a run that only checks reports it
    and never removes it. It compares the installed zipapp's sha256 with
    the record:
    - the one handing over: the swap never happened, and a leftover new
      file is removed;
    - the one taking over: the swap happened, but the new updater never
      took over (it did not start, or its run was cut short as it
      started);
    - neither: something else put an updater there since (an installer
      repair, `--install-self`, a person). When the running updater is
      the installed one and its sha256 is `updater.sha256` in its own
      release's verified `release.json`, the record is stale. Otherwise
      it is a refusal that names all three and changes nothing, as
      HT-R-033's backstop does; its remedy is `--install-self`
      (HT-R-052), which removes the record once it has verified what it
      installs.

    In the first two cases, and for a stale record, the record is
    removed, `state.json`'s `updater` names the installed updater, the
    event is logged and notified once (HT-R-026), and the run goes on
    like any other, updating itself if its target is newer than the
    installed updater. This run stopped nothing, so it is not an
    unfinished change and needs no `--resume`. A failed `changing`
    record of an earlier run stays as it was (HT-R-046), and `--resume`
    stays the way on from it. An installer repair removes a stale record
    too.
  - **An updater that cannot start.** Should an installed updater fail to
    start at all after a swap (the self-test exists to prevent it), no
    run can say so: its unit's failures are in the journal, and the
    status file's last check stops moving, which the portal shows
    (P-10). The remedy is a release with a fixed updater, installed by
    `--install-self` from its verified image (HT-R-052), or the previous
    copy, run by hand with `--now`, which updates itself to it.
  - *Why:* a run cut short in the gap must leave the host on one updater
    or the other, never with a hand-off half made and nothing saying so.
  - *Test:* a kill after each step of HT-R-050, then a run: each finds
    the record, removes it, reports once and goes on; a check-only run
    reports it and leaves it; a stale record under a verified installed
    updater is removed; one under an unverified updater refuses until
    `--install-self` runs; a cut during the swap leaves one whole zipapp
    at the installed path; a newer updater's `state.json` is read by the
    previous copy; *(Proposed, #3608)* on a server whose `state.json`
    names no updater (P-12's, which `--record-running` leaves so), a run
    from the installed path and `--install-self` from a copy tell the
    installed updater alike, by its file: the same release (its
    version), and the run also its sha256.
- **HT-R-052 A failed self-update.** *Decided (2026-12-19, #3216):* it
  is the backstop, and the old updater does not run the change.
  *Decided (2026-12-20, #3523), as built (#3584), but for Home's words
  and the naming of `--install-self` after two failures, which stay
  Proposed and not yet built:* the rest. Until then the refusal's own
  message, in the update log, the status file and the notice, says the
  step, the target, the reason and the release the site runs (in a
  resume, that the site is as the failed change left it, held for a
  person).
  - **A refusal.** A failure before the exec (HT-R-049's steps, the
    record, the swap, or an exec that returns an error) is a refusal
    (HT-R-035), never a failed release. In this order, under the
    locks, the running updater:
    1. removes the new file, puts the previous copy back if it had
       swapped (the one time an older updater replaces a newer,
       HT-R-048), and removes the hand-off record, as a clean-up in
       which a signal is only counted: an exec that fails unblocks the
       signals, and one pending then must not stop the undo or lose the
       failure, which is still reported;
    2. reports it in the update log (the step that failed, both
       releases and the reason), the status file, Home, and the notice
       from the host (HT-R-026), sent once while the same failure
       repeats, as HT-R-042's refusal is;
    3. only then releases its locks and ends.
  - **What it leaves.** This run stopped nothing. Outside a resume, the
    site stays on its release, untouched, and Home says "The updater
    could not update itself to X on DATE at STEP; the site runs Y,
    unchanged". In a resume, the site stays as the failed change left
    it, the failed `changing` record is unchanged and no `barrier_off`
    is called, and Home keeps HT-R-031's "held for a person" line,
    adding that the updater could not update itself to X. It is not a
    failed release (HT-R-032): the next check tries again, and a newer
    release replaces the attempt.
  - **The way out by hand.** When the sending side itself is broken
    (the installed updater's own copy, check, record or exec), every
    self-update fails the same way, and the old updater may not run the
    change. A person then verifies the target's image (HT-R-017), copies
    its updater out, and runs that copy's
    `parishkit-PRODUCT-update --install-self`, as P-12's step 1 runs
    `--check-host`. It runs none of the installed updater's code. It
    installs its own pinned cosign first, as a take-over does, and
    refuses unless its own sha256 is `updater.sha256` in its release's
    verified `release.json`, and its release is no older than the
    installed updater's. That release is read from the installed file,
    never from `state.json` alone, which a hand-off cut short past the
    swap leaves naming the updater before it, and which *(Proposed,
    #3608)* names none until a take-over, `--install-self` or the
    installer writes it, as on a server P-12 moved
    ([HT-R-051](#updating-itself-first)): the release of whichever
    identity has the installed file's sha256 (this updater's own, the
    hand-off record's two, `state.json`'s), else the release the build
    stamped into the zipapp, read as text and never run. An installed
    updater whose release neither tells is refused, to be moved aside by
    hand. Then, under the locks, with no `changing`
    record or one marked failed, it:
    - keeps the installed zipapp as the previous copy and installs
      itself at the installed path, as HT-R-050 step 4 does, and its
      units;
    - writes `state.json`'s `updater` and removes any hand-off record;
    - logs each change, and changes nothing else.

    Run from the installed path itself, it installs no zipapp, only its
    units and the rest. It notifies nobody: the person who ran it reads
    its outcome. Its status file keeps what the site was: held for a
    person while a failed `changing` record is there, naming no release
    as running once one failed at `change` (HT-R-031), and the last
    check as it was, since it checked no release. The next run, or a
    `--now`, then runs the upgrade with it. Once the same self-update
    has failed twice, the status file, Home and the notice name this
    command.
  - *Why:* the old updater may not know the new release's contracts;
    going on without its updater is what the decision rules out.
  - *Test:* a failure at each step leaves the old updater installed and
    the product untouched, with the log line, the status and one notice,
    each written before the locks are released; the next check tries
    again; in a resume, the failed record stays, `barrier_off` is not
    called and the status says held for a person, with the self-update
    failure; `--install-self` from a verified image's copy installs
    itself and removes a stale record, and refuses a copy whose sha256
    its record does not name, an older release (one a stale or missing
    `state.json`'s `updater` would let by included), and a `changing`
    record not marked failed; after it the status file still holds the
    site for a person and keeps its last check.

### Logging and status

*Decided (2026-12-14, #3216):* every check and its result (a new update,
or none), the start, each step, the finish, and any refusal, failure or
rollback is logged; failures also reach the Administrator's usual
notices.

- **HT-R-030 The update log.** Each event is one JSON line in the
  product's update log and in the journal: the UTC time, product, run
  ID, event, step, outcome, releases from and to, and a plain message.
  Every time limit that ends a step logs what, the limit and the time
  taken. No secret is ever logged. *(Proposed, #3538)* Each product
  names what its secrets look like in its own layout, and the words a
  message says in place of one (Sync: a setup code's shape, its one-off
  containers' names spared, "[setup code removed]"; Stewardship: a
  token's, 43 URL-safe characters, "[secret removed]"); the shared tools
  know no product's.
  Every message is scrubbed of them wherever it goes: the terminal or
  journal, standard error, the log and the status file. Only a
  program's own output that a tool passes to the terminal is not
  (Sync's R-OTH-3). A value from outside is shown escaped and cut
  short, never through a word (letters, digits, `_` and `-`), which a
  secret's pattern must keep within, so its scrubbing still finds a
  secret there whole. The tool rotates its own log (a size
  cap, a few kept files). *(Proposed)* The journal, which is the
  updater's standard output, gets each event's plain message rather
  than its JSON line, so `journalctl` and a `--now` at a terminal read
  as prose. Every line of the log has each of those keys, in that
  order, null when unknown, then any of the event's own (a limit's
  what, limit and time taken), the message last; `product` is the
  machine name (`PRODUCT`, [HT-R-018](#host-state-and-locks)). Each
  hook and each check of the core is an event when it runs, so a run
  killed in a step shows which. *(Proposed)* Each run of the updater
  that writes its update log (an update run, and each of its modes
  that writes the log) rotates it at the start, once it holds the
  product's intent and deployment locks, so two runs never rotate it
  at once: a log of 4 MiB or more becomes `NAME.1`, each earlier file
  moves up one number and four are kept, the oldest replaced. Each
  step is a rename in the log's directory, so no line is lost: what the
  run wrote before, and what a run refused at the locks writes to the
  file it opened, lands in `NAME.1`. A run whose log was rotated by
  another run since it opened it does not rotate it again; it writes
  on to the new log at `NAME`. A rotation that fails is logged, and
  the run writes on to its file, saying which: `NAME.1` once the log
  was renamed but no new one could be opened. A timer run, every 15
  minutes, with nothing to do logs under 2 KiB, so each file holds
  about three weeks and the five some three to four months, in about
  20 MiB plus one run's events (the cap is checked only at a run's
  start).
- **HT-R-031 The status file.** The updater keeps
  `/var/lib/parishkit-PRODUCT/status/update-status.json`, readable by the
  product's account: the running release, the updater's own release
  and any failed self-update (HT-R-052), the last check and its
  result, the last update and its outcome, the release waiting (and
  why), the next window, and whether the site is held for a person.
  *(Proposed)* Since the updater updates itself first, the status file
  and the update log are often written by an updater newer than the
  portal that reads them, for days when the target is refused or
  failed, which are when Home must speak. So both keep their fields'
  names and meanings from release to release, and a reader passes over
  a field it does not know. A changed meaning takes a new `format`
  number in the status file; a portal that does not know it says on
  Home that the status comes from a newer updater, naming its release.
  The policy file (P-9), written by an older portal and read by a newer
  updater, follows the same rule.
  - **Written whole.** *(Proposed)* The status file is a snapshot, not
    a record: each run writes it whole, carrying over from a file of
    the same `format` only the last update (when the run made none),
    the last check (as the next point says, #3574),
    the last successful check, the time it was first written and the
    turn last used (likewise, #3574), the last refusal notified
    (sent once while its cause repeats, as **The refusal notified**
    says) and *(Proposed, #3622)* `put_off` and `intents` (as
    **Put off** and **The recent update intents** say), and reading nothing
    from one of a newer `format`, so no field outlives the updater that meant
    it. A run refused, deferred or abandoned
    ([HT-R-035](#the-engine-and-its-hooks)) is no update: the release
    stayed as it was, and the date of the last real one must not be lost.
  - **The last check.** *(Proposed, #3574)* `last_check` is the time and
    the outcome of the last run that did more than decide to do nothing.
    A timer run whose policy lets it check nothing (outside its window, or
    its turn done, say) carries the one before over unchanged, with its
    own time; it writes its own only when there is none, or one it cannot
    use. Otherwise the firing 15 minutes after a refused or abandoned
    update would read as a check that found nothing wrong, and a portal
    that alerts on a trouble that lasts never would. For the same reason
    a run deferred because the site is busy (by `busy`, stage 2's cheap
    check included, or `barrier_on`; *(Proposed, #3622)* or by a hold,
    [HT-R-053](#maintenance-barrier)) carries over one that was a trouble
    (refused, abandoned, failed or interrupted), which it does not show
    to be over; after any other it writes its own. *(Proposed, #3622)*
    The one exception is a trouble that was a no-answer refusal (the
    server could not tell whether the site was busy, HT-R-035's
    **Answers**): a busy or held deferral whose `busy` and holds both
    answered shows that one over, so it writes its own last check, and
    Home stops saying it could not tell once a later check could. So a trouble that has
    passed (a person put a damaged file right) shows until the next check
    that finds the site not busy, as a rule a day at most with the daily
    cadence, or until a `--now`. With checking turned off (P-21) each run
    writes its own, since no later check would end an old trouble.
  - **The last successful check.** *(Proposed, #3574)* The last check may
    be a refusal, a new one every 15 minutes, so its time alone does not
    say that checks work. A field of its own, `last_successful_check`,
    holds the time and the turn ([Timer and policy](#timer-and-policy))
    of the last run whose resolution succeeded (the release list fetched
    and verified, whatever it found), written only by such a run, and
    carried over by every other; it is null until a check has
    succeeded, never left out, so a reader tells "never" from a file an
    updater before #3574 wrote. `first_written` is the time the first
    file of this `format` was written, carried over by every run (a
    file that cannot be read starts it again). The alert for no
    successful check
    ([#3553](https://github.com/epiphany40223/parishkit/issues/3553))
    reads them, never the last check: after three days, or ten with the
    weekly cadence, which checks once a week, since the last successful
    check, or while it is null since `first_written`. So a server that
    stops checking for any reason (a timer that no longer fires, a
    clock never synchronized, no time-zone database), or never starts,
    is noticed. Its form is
    `{"time": "2027-01-15T07:30:00Z", "turn": "2027-01-15"}`; `turn` is
    null for `--now`, which is in no turn of the timer's, so the timer's
    once-a-day check with installing off still runs that night.
  - **The turn used.** *(Proposed, #3574)* `turn_used` is the name of
    the turn in which a timer run last started a change
    ([Timer and policy](#timer-and-policy), A turn), so the next firing
    in that turn installs nothing. It is written only by such a run, or
    by one that finds the `changing` record such a run left (HT-R-046),
    and carried over otherwise; `state.json` keeps it too once that change
    succeeds or is undone.
  - **What held it.** *(Proposed, #3622)* A run put off by a hold names
    it in `waiting`'s why, in the module's words with its times ("the
    off-site copy of backups, running since 02:05, expected to end about
    03:10"), never the hold file's own text, and an unknown name as
    "other work", its name in the log alone
    ([HT-R-053](#maintenance-barrier)).
  - **Put off.** *Decided (2026-12-21,
    [#3622](https://github.com/epiphany40223/parishkit/issues/3622),
    question 2):* after three nights in a row put off by busy work, the
    server tells the Administrator, by an alert and on Home; it "does not
    hold back other work to force the update in". *(Proposed, #3622)*
    `put_off` counts them: null, or
    `{"since": TIME, "windows": N, "window": NAME, "by": [NAME, ...]}`,
    where a window is named as a daily turn is (the local date it opens
    on, [Timer and policy](#timer-and-policy), A turn), whatever the
    cadence, so the count is of nights (of weeks with the weekly
    cadence). Each ending of a run does this to it:
    - **Put off by busy work:** a timer run deferred by `busy` or by a
      hold, at any of its checks, with nothing installed in that window.
      In a window already counted (`window` is its own) it only sets
      `by`. In the next window after `window` it sets `window` to its
      own and adds one to `windows`. In any other window (one or more
      windows passed with no such deferral, or none counted yet) it
      starts again: `since` its own time, `windows` 1. `by` is what put
      it off this time: hold names, checked against HT-R-053's form, or
      `busy`.
    - **Carried over:** a timer run that checks nothing; one deferred by
      timing (the window, the cadence, the deferral, the hold, the last
      look or the units, HT-R-048), also after a busy deferral the same
      night; a signal.
    - **Set to null:** a run that installs, `--now` included; a run that
      finds no release waiting (nothing to do); a run that ends in any
      other way while a release waits (refused, a no-answer refusal
      among them, abandoned, failed), since each is told its own way.
    - **Left as it was:** a `--now` that does not install, since it
      belongs to no window; `--record-running`, `--install-self` and the
      `--check-*` runs.

    From `windows` 3 a portal warns on Home and alerts
    ([Stewardship's](../stewardship/background-processing/spec.md#the-servers-updates)),
    naming what put the update off in its own words for each name it
    knows and "other work" for any other; the deferrals themselves still
    send nothing.
  - **The recent update intents.** *(Proposed, #3622)* `intents` lists
    the update intents of the last 24 hours, each as
    `{"since": TIME, "ended": TIME}`: when it was first written (a
    handed-over run's `since` is its first updater's) and when it ended,
    which is the earliest of its removal, its end (HT-R-053) and, for
    one from an earlier boot, that boot's end (the status file's own
    time, if the boot's end is unknown), so a reboot in the middle of
    an update does not excuse work until the intent's end. Overlapping
    or adjacent intervals are merged, and the list keeps at most 96 of
    them, the oldest dropped first (one firing in 15 minutes). The run
    that removes an update intent (its own, or a killed run's) adds it,
    and writes the status file with the interval added before it
    removes the update intent, so a reader never sees neither; every
    run drops those that ended more than 24 hours before, and carries
    the rest over. So a product can tell, after an update intent
    is gone, which of its work was held back for one, chaining through
    every interval as a go-live hold chains through its attempts, not
    only through the last
    ([Stewardship's refreshes](../stewardship/background-processing/spec.md#refreshes-wait-for-an-update)).
  - **The policy used.** *(Proposed, #3574)* `policy` says, for a run
    that read the update policy, which it used (`source`: `file`,
    `last good copy` or `default`, or null with no time-zone database)
    and what the log says of it (`said`, scrubbed: what is wrong with
    the file when it is not used, or fields of it this updater does not
    know; null when there is nothing to say), so Home can say so
    whether or not a release is waiting (P-9).
  - **The refusal notified.** `notified` names the cause of the last
    refusal notified and the release it was for, so that one that
    repeats firing after firing is notified once: HT-R-020's disk,
    HT-R-033's backstop, HT-R-042's schema, a site held for a person
    (HT-R-046), the updater's units and self-update and a hand-off
    record a run cut short left (HT-R-048, HT-R-052, HT-R-051), and
    *(Proposed, #3574)* `preflight`'s reasons and a change the timer
    could not undo. *Decided (2026-12-21,
    [#3619](https://github.com/epiphany40223/parishkit/issues/3619)):*
    so is every failure of a hook of stages 2 and 3
    ([A run](#a-run)): `running_release`, `preflight`, `prune`,
    `disk_needs`, `images`, `schema_read` before the change,
    `link_needs` and, once the engine asks it, `validate_prerequisite`
    (HT-R-037), whether it refuses, fails unexpectedly or overruns its
    limit, or, for `disk_needs` and `images`, gives no answer, once
    while the same failure repeats and again when it changes. A site
    found busy names no cause, nor does a signal. *Not yet built:* the
    engine's own checks of stage 3 name no cause, so they are not
    notified
    ([#3623](https://github.com/epiphany40223/parishkit/issues/3623)):
    naming the target, the running release's identity, the image fetch
    and verification (named `self-update` only in a run that will hand
    over), a directory of `disk_needs` that cannot be checked, and
    `releases.begin`. *(Proposed, #3619, the details)*:
    - **The same failure** is the same hook failing the same way
      (`prune: refused`, `images: overran`) for the same target, never
      the same words, which may differ at every firing (an overrun's
      time, an error's text). A hook's call that finds no time left in
      its limit has overrun, as one that returns late has. Another hook,
      another way of failing or another target is notified again;
      `preflight`'s reasons keep their own cause, so a refusal it raises
      after them is another. The target is the one named by then: a
      failure before it is named (`running_release`'s, in a timer run)
      is for none, so the same failure in a `--now --to` run, for its
      tag, is notified once more.
    - **Busy.** Stage 2's cheap `busy` that fails is only logged, since
      it ends nothing and the run goes on. When stage 4's first `busy`
      then fails too (refuses, fails unexpectedly, overruns or gives no
      answer), its ending names the cause `busy` and how that one
      failed (`busy: refused`), so a `busy` that always fails is
      notified once while it repeats, not deferred unseen at every
      firing. One that fails at stage 4 alone names none. *(Proposed,
      #3622; not yet built)* Both endings will be a refusal, not a
      deferral, once #3622 is built (HT-R-035's **Answers**); until then
      they defer, as built. A refusal is a trouble the status file keeps
      as the last check, so a portal tells of one that lasts a day, while
      one slow answer at night, alone, is notified to nobody. A deferral at stage 4's second
      `busy` names no cause either, but still calls `notify`, as any run
      that wrote a `changing` record does; a signal calls none.
    - **Kept while nothing shows it over.** A run that names no cause
      of its own carries the refusal notified over when it keeps the
      last check (a timer run that checks nothing, or one put off as
      busy, *(Proposed, #3622)* or by a hold, after a trouble, at stage 2
      or 4, as **The last check** says, and `--install-self`, which
      checks no release), *(Proposed, #3622)* when it is a no-answer
      refusal that names no cause (stage 4's first check failing alone),
      which shows no other trouble over, and when a signal
      ended it, which is taken to show nothing wherever it came. Else
      the first firing outside the window would drop it, and the same
      refusal would be notified again each night. A run that writes a
      last check of its own shows the trouble over and drops it (one
      that installs, one that only checks, one put off at the last look
      or at the units, or one with checking off), so the same trouble
      back after it is notified again. A busy deferral at stage 4 keeps
      it although the run went past the step that refused: nothing told
      anyone that trouble was over. `--record-running` sends no notice
      (HT-R-033), so it names no cause.
    - **What a notice sends** is the product's `notify`'s:
      Stewardship's sends nothing from the server for a run that left
      no `changing` record, which the portal tells of once it lasts
      ([Stewardship](#stewardship)'s `notify`).
  - **Who reads it.** *(Proposed)* It is root's, mode 0640, with the
    product's account's group, which the module names (0644 while a
    module names none); nothing secret is in it, its messages scrubbed
    as the log's are. The portal mounts its directory read-only, as a
    directory, never the file alone, since a file mount keeps the old
    file across the atomic rename that replaces it. That directory,
    `status`, holds only what the portal may read, so a mount shows
    neither the state, the records nor a lock. It is root's, mode 0750
    with the same group (0755 while a module names none). The updater
    makes it when it is absent and never replaces it, since a running
    container keeps the directory it started with.
  - **What runs.** *(Proposed, #3549)* `running` is null once a change
    has begun and the run did not end knowing what serves: past the
    point of no return, failed without a rollback or interrupted. The
    old release, the new one or the maintenance page may serve then.
    `state.json` keeps the release before it (HT-R-019) until a person
    records the one that runs; `held_for_person` and the last update
    say why. *(Proposed, #3574)* So it stays null in each later run that
    finds that change's record marked failed at `change`, or marks it.
  - **Held for a person.** *(Proposed, #3574)* `held_for_person` is true
    while a `changing` record is there, also for a run refused before it
    could read the record (a damaged `state.json`), with one exception: a
    record not marked failed that the next firing of the timer undoes
    (HT-R-046).
  - **What the portal trusts.** *(Proposed)* Nothing: a file that is
    missing, not a plain file, over 64 KiB, not JSON, or with a field of
    the wrong type is an answer in words, never an error, and no text of
    the file's own is shown, only a checked version number, step or time
    (*Proposed, #3622:* or a checked hold name, said in the portal's own
    words) (Stewardship's is `update_status`;
    [Home](../stewardship/admin-portal/spec.md#home-page) says what each
    looks like). A last check more than ten minutes ahead of the server's
    clock makes the file one that cannot be used, since it would hide that
    the checks have stopped. More than three days with no check is a
    warning, and an alert
    ([Stewardship's two](../stewardship/background-processing/spec.md#the-servers-updates));
    once the policy (P-9) can turn checks off or make them weekly, that
    must follow it.
- **P-10, how the portals show it.** *Decided (2026-12-15, #3230):* the
  portal reads the status file and the update
  log's new lines into its logs (Stewardship: a new "Updates" category
  in System logs; Sync: its logs), a Home line (last check, last update,
  installed version) and its alerts, CRITICAL when a failure leaves the
  site down. The updater holds no database login, so it logs even with
  the database down (*Proposed:* `schema_read`'s one-off uses one of the
  product's own logins for one read-only transaction,
  [Stewardship's](#stewardship) the migration login); entries reach the
  portal when its worker runs, and a notice for a site left down goes
  from the host (HT-R-026). Before P-12 (no status file), Home says
  automatic updates are not set up. *(Proposed)* The update log stays
  root's alone, as the install log is (0600, in a directory of root's
  alone), so the portal does not read it, and no container follows a
  rotating root log. Instead the updater also writes, atomically, a
  short, bounded copy of the latest run's events (its last 200, say)
  beside the status file, readable as that is, which the portal takes
  into its logs. Not built yet: it comes with the portal's slice.
- **The install log** keeps the same JSON-line form, at the path above.

## Product modules

Each module lists only its hook implementations ([Hooks](#hooks)); the
steps themselves are the product's, in its own specs.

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
- **`health`:** the origin page `/`, since Caddy denies `/health/`
  publicly (the deployment runbook's
  [first installation](../../guides/stewardship-deployment-runbook.md#first-installation)),
  with `pk-stewardship health` run inside `web` as its own check.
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

- **Its needs** *(Proposed, #3527)*, which `update --check-host` checks
  ([HT-R-036](#checks-and-refusals)), one list in
  `parishkit.stewardship.host.needs`, which tests hold to what uses
  each, where the repository names it (nothing else names the redirect
  targets or Docker Hub's hosts):
  - *(Proposed, #3611)* Its releases: Ubuntu 24.04 alone, the one its
    host half is tested on, until its installer (slice 8) is tested on
    the others: Ubuntu 26.04's `timeout` is not GNU's
    ([Supported set](#supported-set)), and
    Docker and the backup networks' `INPUT` drop on the RHEL family are
    still to confirm, as is the certificate authorities' bundle there:
    the tools give curl Debian's
    (`/etc/ssl/certs/ca-certificates.crt`), and the RHEL family's is
    `/etc/pki/tls/certs/ca-bundle.crt`, which the installer chooses by
    family.
  - Docker Engine, running, 26.0.0 or later or 25.0.5 or a later 25: the
    host half's floor
    ([Contract release](../../guides/stewardship-backup-runbook.md#upgrading-to-the-contract-release)),
    for the fix it names and because the services' health checks need 25
    ([#3560](https://github.com/epiphany40223/parishkit/issues/3560));
    and its Compose plugin, 2.24.0 or later, the first that sends their
    `start_interval` to Docker.
  - What its host half runs that a supported release may lack: `jq`,
    `flock`, `iptables`, GNU `timeout`, curl, and `ss` and `ip`
    (iproute2).
  - Its endpoints: GitHub's release list and downloads, and GHCR, with
    the hosts GitHub's downloads and GHCR's blobs are redirected to;
    Docker Hub's registry and its tokens, for the PostgreSQL, Valkey
    and Caddy images; Sigstore's trust root, the one Sigstore
    service a verification asks (a signature's certificate and log
    entry are kept beside it); and Google Drive and its tokens, since
    a Production update stops without its off-site copy (P-8).
    *(Proposed)* The hosts Docker Hub redirects blobs to are left out,
    an exception to HT-R-036's rule: Docker chooses and changes them, so
    naming one could refuse a server that can pull. The mode's help says
    so.
- **What `--now` does, and not yet** *(Proposed, #3549)*. A person runs
  `parishkit-stewardship-update --now` on a server whose `state.json` is
  there, with `--to` or without it. The run takes the newest release that
  fits the recorded one, each verified as `--check` verifies it.
  - `--timer` is the same run when the policy says
    ([The timer's run](#timer-and-policy), #3574), from
    `/etc/parishkit-stewardship/policy/update-policy.json`, root's alone
    until the portal's settings write it (*Proposed*, narrowing P-9's
    Decided owners, root or the product's account, until then: the
    portal's slice adds the product's account). A run with no policy
    that is not a person's is refused by the resolution itself.
  - The running release is the one `state.json` names. If `web` runs
    another image than that release's record gives, the run is refused,
    naming both.
  - A release marked failed is tried again only by its name, since only a
    person knows whether the cause is gone.
  - Not there yet: the hand-off
    ([HT-R-048](#updating-itself-first)), so a target whose host half
    speaks an unknown contract is refused before anything stops; the
    schema comparisons (HT-R-042, HT-R-043), each logged as not made;
    `link_needs`; the update intent and the holds (HT-R-053, #3622),
    which leaves a backup or an upload that runs to the host half's own
    wait; `rollback`'s own
    work; and any notice.
  - *(Proposed, [#3577](https://github.com/epiphany40223/parishkit/issues/3577))*
    The `change` hook waits until none of the project's one-off
    containers is left, before it runs the host half and before it
    judges one (HT-R-047, *When to read it*). Those are Compose's
    (`docker compose run`, by their labels) and every container the
    host half names itself, its plain `docker run` ones too (the
    retarget, the static files), by the name it gives them
    (`PROJECT-upgrade-` or `PROJECT-rollback-`, a time, its process ID
    and the step). It waits for an hour at most, the longest a
    migration may plausibly run; a wait that ends with one left fails
    the run. A run cut short before the change began starts every
    online service again (`up`) and ends abandoned. The next run's
    `undo` reads the cut-short run's progress file. *(Proposed, #3574)*
    One that says the change began is believed at once, before anything
    is asked of Docker, since a wait that failed would leave the record
    unmarked (HT-R-046); else `undo` waits the same way and judges the
    file then: no file, `outcome=abandoned`, or `phase=background` or
    `phase=stopped` last without `resumed=yes`, is a change that had
    not begun (the last two start every online service first); anything
    else began. One that ended `outcome=done` names `--resume`, since
    no run started its scheduler.
  - *(Proposed, #3577)* `barrier_off`, and the `serving` hook, see that
    the site serves as the release: one container of each service made
    from its image (`web`, `worker`, `mail-dispatch` and the scheduler),
    each of that image and healthy, and the scheduler with debug off and
    the database sources the host half checks. After a failed change
    whose migrations began, `serving` also asks that release's own
    upgrade check, as `preflight` asks the running release's.
  - *(Proposed, #3577)* `busy` asks nothing of the database while no
    `worker`, `mail-dispatch` or scheduler container runs: nothing can
    then be sent or run. A resume asks it of a site its failed change
    may have left that way, with the database partly migrated.
- **Before the site goes down** *(Proposed, #3549)*.
  `stewardship/host/before.py` has `running_release`, `preflight`,
  `prune`, `disk_needs`, `images`, `busy`, `barrier_on`, `barrier_off`
  and `serving` (#3577):
  - **Its calls** are one table (`docker.py`), each with its whole
    argument list: the hooks run no other, and the updater's lock holder
    accepts no other.
  - **The running release's own files.** The clean-up script and the busy
    query come out of the running release's image
    ([what it carries](../stewardship/operations/spec.md#compose-files-and-images)),
    copied to the run's working directory from a container that is never
    started. A running release too old to carry them is refused before
    anything stops, and the message says to upgrade once with the scripted
    upgrade. The target's host half is taken out of its verified image the
    same way, with the pull, so that a target without one is refused with
    the site up.
  - **The target's updater** *Decided (2026-12-20, #3523), as built
    (#3582, #3584).* Only a run that updates itself first
    ([HT-R-048](#updating-itself-first)) takes it out: it pulls the
    target's own image alone and copies the zipapp the verified record
    names out of a container of it that is never started, to one fixed
    name in the run's working directory, where HT-R-049's proof reads
    it, and takes none of the target's host files, which are the new
    updater's to take. A run that does not update itself takes the host
    files and no updater. The record's path must be a plain path under
    `/usr/local/share/parishkit-stewardship/`, where the image carries
    it today in `host/` beside the host files, so a later release may
    move it within that directory but a record can name nothing else in
    the image; any other path is refused before anything is pulled or
    made. An image that does not carry it at that path refuses the run
    before it stops anything.
  - **Where the installation is.** `state.json` records `root` and `yaml`
    (P-13), `project` (the Compose project) and `install_id` (the
    deployment UUID). The database's name and the backups directory come
    from `web`'s rendered settings, and the Compose file from Compose's
    own list.
- **`preflight`:** on Production, P-8's off-site precondition. *Proposed
  (#3549):* it asks the database whether off-site copies are set up (a
  folder and a sender), with the function the uploader itself reads them
  by. *Proposed (#3574):* then the uploader's cron line, as HT-R-047
  decides: the running release's host half's own crontab block (the one
  the scripts keep identical, taken out of its copy by its first and last
  lines) is run alone with no `SUDO_USER`, so it reads root's crontab and
  the system's, as the host half run by the updater does. No line refuses,
  saying where to put it; the lines found are counted in the log, never
  copied, since a crontab is not the updater's to log. The host half
  still checks it too, once the scheduler is stopped; without this check
  each firing of the timer would stop the scheduler to learn it again. A
  `--resume` makes this check too, since it runs the host half again whole.
  *Proposed
  (#3549):* also the running release's own upgrade check, which must find
  the database as that release expects. The target's image is not on the
  host yet, so the target's check stays in its host half. Two things it
  refuses first, since the run would otherwise stop the scheduler before
  it met them: a Compose file that cannot be used, and a runtime fallback
  (per-message mail transport, one mail consumer) on a container of
  `worker`, `scheduler` or `mail-dispatch`, running or stopped, as the
  scripted upgrade does.
- **`running_release`:** the image `web`'s container was created from.
- **`images`:** the application image and the PostgreSQL, Valkey and
  Caddy images it pins, each by digest.
- **`prune`:** P-15's keep list. *Proposed (#3549):* by the running
  image's own clean-up script (`stewardship-prune-images.sh --keep 2
  --keep-build-cache`, with the running and target images protected).
  - The two others are the release the running one replaced and one more:
    nothing records the replaced one's image, and a target that was pulled
    for an update then put off is newer than it. Two such targets would
    still push it out.
  - It never clears Docker's build cache, which may be another
    application's.
  - A clean-up that fails refuses the run, as the hook's row says. One
    stopped at its limit may leave its `docker` call running, which ends
    within that call's own limit of 600 seconds.
- **`disk_needs`:** *Proposed (#3549):* in the running image's unpacked
  size, twice that where Docker keeps images and once where it keeps the
  rest of its data, added up where that is one filesystem; and twice the
  size of the last whole backup where backups are kept. With Docker's
  containerd image store, Docker reports a compressed size, which is
  taken to unpack to four times as much, and images are taken to be in
  `/var/lib/containerd`, containerd's default, since Docker does not say
  where. A store the updater does not know, and a host with no whole
  backup, are refused.
- **`schema_read`:** `schema_inventory.py`'s `inventory()`, which
  already makes per-object digests for Stewardship's own
  `public.stewardship_*` objects, reused, not copied: the [schema
  baseline](../../guides/stewardship-schema.md#equivalence-and-regression-evidence)
  test and the upgrade-parity test of the [post-launch schema
  policy](../stewardship/operations/spec.md#post-launch-schema-policy)
  keep using it, so CI, those tests and the host read a schema with one
  piece of code. The hook is `pk-stewardship schema-fingerprint`
  ([how to run it](../../guides/stewardship-schema.md#the-fingerprint-of-a-live-database)).
  The hook's wrapper, not `inventory()`, adds the applied migrations
  (`django_migrations`, by name), so `schema-baseline.json` (a count and
  a digest per kind, those tests' fixture, not the release fingerprint)
  does not change with every migration.
  - **The login.** The updater's one-offs (HT-R-042 and HT-R-043) use the
    `migration` profile: its login is accepted from its own network,
    whether `web` runs or not, and the command's transaction is read-only
    ([logins and their sources](../stewardship/operations/spec.md#logins-and-their-sources)).
    The web login works only inside the running `web` container, whose
    fixed address is its one source, so it is for a run by hand. The
    inspection login cannot be used: it has no password and no source but
    the socket in the PostgreSQL container.
  - **Rights in a canonical order** (HT-R-044). `inventory()` renders
    rights as the sorted `aclexplode` set. Where a relation's or a
    function's stored list is NULL, that is the engine's default rights;
    a column has none.
  - **What a reload prints otherwise** (HT-R-044). PostgreSQL prints a
    `varchar` column's `IN` list, and an unnamed literal in a later arm
    of a subquery's `UNION`, one way when a migration first ran it and
    another once a dump was reloaded. `inventory()` renders one form
    for both; nothing else in the schema differs after a restore.
  - **What it leaves out:** data, statistics, a sequence's position,
    object numbers, the database's name and the role comments that name
    the deployment, which all differ between equal installs; and what
    the inventory does not read:
    - objects outside `public.stewardship_*`: Django's own tables, their
      rights and Stewardship's one trigger on them
      (`production_cleanup_protect` on `django_session`);
    - types, casts, extensions, event triggers, extended statistics
      objects, publications and comments;
    - partition keys and bounds, and inheritance (the schema uses none);
    - column storage, compression and statistics settings, TOAST options,
      a sequence's owning column, replica identity, the clustering mark,
      and an index's `indislive` and `indimmediate` flags (the options
      inside an index's definition count in the order they were set);
    - the `public` schema's owner and rights, database-level and default
      privileges (`pg_default_acl`), the roles' attributes and
      memberships, and the settings stored for a database or a login.

    The upgrade check already covers much of that: the logins'
    attributes, memberships and isolation, excess grants, `CREATE`
    rights, the writer guard and stray operators. Of the stored
    settings, the command itself refuses a `session_replication_role`
    other than `origin`, which would switch triggers and foreign keys
    off. The slice that adds HT-R-042's comparison decides whether any
    other, or an event trigger, needs a check.
- **`link_needs`:** on Production, the pre-upgrade backup's off-host
  copy: about the size of the last nightly backup, the off-site
  provider's endpoints, the rate the uploader's recent copies achieved,
  and the host half's limit for that copy; nothing elsewhere.
- **Holds** ([HT-R-053](#maintenance-barrier); they replace the extra
  locks, the scheduled backup's lock and the off-site copy lock, #235,
  which the core was to test). *Decided (2026-12-21, #3622):* a backup or
  an off-site copy that falls due while an update is starting or under
  way waits, and runs as soon as the update ends
  ([Backup](../stewardship/operations/spec.md#backup)). *(Proposed,
  #3622; not built yet)*:
  - **Its names** (`hold_names`):
    - `backup`, "a backup of the site", in `backup-worker`'s holds
      directory. The scheduled backup takes it first, before the startup
      interlock and the backup lock; request mode takes it once it has
      found work (a waiting request or an owed backup), before either.
      Each keeps it for the whole set. Its limit is a named constant
      derived from the backup run's floor: `BACKUP_RUN_MIN_OUTER_SECONDS`
      and a margin for the files and the manifest.
    - `offsite-copy`, "the off-site copy of backups", in
      `backup-uploader`'s holds directory. The uploader takes it after
      its copy lock, once it has read that there are sets still to copy,
      and keeps it with the lock to the copy's end. Its limit is a named
      constant, `COPY_RUN_MAX_SECONDS`, derived as the backup's floor is:
      `COPY_SECONDS`, after which no new set or retry starts, plus
      `UPLOAD_SECONDS`, by which one stalled operation can outlast it,
      plus the Drive retention's prune and a margin. A test holds each
      limit to the bounds it is derived from, as the backup's floor is
      held (PS-R-013).
  - **On a live update intent.** The scheduled backup writes an owed
    mark, `backup.owed` in its holds directory (the time it fell due),
    prints one line saying it was put off for an update, and exits 0: no
    container waits, which `change`'s wait for one-off containers would
    meet, and no shared startup interlock is held into the retarget. A
    scheduled backup that cannot write its owed mark logs an ERROR
    saying it was put off for an update and is not owed, and exits
    non-zero; the 24-hour overdue alert stays the backstop.
    Request mode reads the update intent first, and with one live exits
    without touching the database; with none it looks for work, takes
    its hold, and reads the update intent again. On a live one it
    claims nothing and exits quietly, as it does while the interlock is
    held: a waiting request stays waiting, held for the update
    ([Backup](../stewardship/operations/spec.md#backup)'s **Backups and
    updates**). Once no update intent is live it runs an owed backup in
    scheduled mode, removing the mark once the set is recorded, so it
    runs within about five minutes of the update's end, and any request
    still waiting. The uploader releases its hold and its copy lock and
    exits quietly, and the next poll copies (the sets still to copy are
    read from the database, so none is lost).
  - **A name already held.** A scheduled backup that finds `backup`
    held (a requested backup or the update's own makes its set) reads
    the update intent first, and with one live is owed at once.
    Otherwise it waits for the name and then for the backup lock within
    one deadline, `SCHEDULED_LOCK_SECONDS`, holding nothing else while
    it waits for the name, so the floor `BACKUP_RUN_MIN_OUTER_SECONDS`
    and the host half's `backup_limit` still bound the run; a wait that
    expires writes the one `lock_timeout` entry it writes today
    (PS-R-014). Request mode exits quietly, as it does when the backup
    lock is held. The uploader never meets a held name, since it takes
    its hold only under the copy lock, which lets one copy run at a time.
  - **Under the updater's own run** (`backup`, below). Step 1 of the
    host half runs the running image's backup and uploader, not the
    target's, so it passes `--for-update "$PARISHKIT_UPDATE_RUN_ID"` to
    each only when the running image carries the option. It learns that
    as it learns that the image has `upload`: from the running image's
    command list (`has_command`, the command-list probe), in which the
    release that adds the option makes it visible, as that pull request
    settles. A running release older than the holders gets no option
    and backs up and copies as today; one that carries the holders
    always gets it, since without it the backup would meet this run's
    live update intent, be put off, and abandon the run. The scripted
    upgrade, which sets no `PARISHKIT_UPDATE_RUN_ID`, passes none. A
    scripted upgrade on a server with the updater's state that meets a
    killed run's update intent before the updater has removed it (it
    holds the updater's locks meanwhile, #3550) has its backup put off,
    and abandons with nothing changed, saying why; the next firing
    removes the update intent.
  - **The uploader under `--wait-lock`.** Since the uploader's hold
    comes after the copy lock, step 1's `--wait-lock` waits for a copy
    already running exactly as today, in the scripted upgrade too, where
    no update intent stops a cron catch-up. A cron run that finds a live
    update intent keeps the copy lock only while it reads it.
  - **The owed mark** lapses after 12 hours, when the next scheduled
    backup takes over; the 24-hour overdue alert stays the backstop. The
    owed backup runs even though the update took its own: that one is the
    restore point before the change, this one after it.
  - *Test:* step 1 with an older running image (no option passed, the
    backup and the copy as today), with a running image that carries the
    holders (the option passed, and both pass over this run's update
    intent alone), and in a scripted run (none passed); step 1's
    uploader with `--wait-lock` waits for a cron copy that holds the
    copy lock and its hold, then copies; a scheduled backup that finds
    `backup` held waits within one deadline and records one
    `lock_timeout` when it expires, and with a live update intent is
    owed at once; a put-off backup whose mark cannot be written exits
    non-zero with an ERROR; request mode with neither a request nor an
    owed mark takes no hold, and with a live update intent reads no
    database; a request made during an update is not lapsed by it.
  - **Who takes none.** `worker` and `mail-dispatch`: their task runs and
    submissions are durable rows that `busy` counts and `quiesce`
    drains. The scheduler takes none either; its long jobs hold back on
    their own
    ([refreshes wait for an update](../stewardship/background-processing/spec.md#refreshes-wait-for-an-update)).
  - **The locks themselves.** The core never takes the backup or the
    copy lock, since the host half takes both itself (a held lock would
    leave its `flock` waiting out its limit). Until the holds are built,
    and as a backstop after, a backup or upload that runs is waited for
    by the host half, within its limit, as today.
- **`busy`:** *Decided (2026-12-14):* busy while a Family send, a task
  run or a message submission is in flight (what `predeploy-check.sh`
  checks today). *Proposed (#3549):* the running image's `predeploy.sql`
  counts them, run read-only in the database's container; a missing or
  malformed count is no answer: stage 2's cheap check logs it and goes
  on ([A run](#a-run)), before the barrier it means no update at that
  firing, and after `barrier_on` it counts as busy (HT-R-035's
  **Answers**, *Decided and Proposed, #3622*; until #3622 is built, no
  answer at stage 4's first check defers, as built).
  - **P-22, active Families.** *Decided (2026-12-15, #3216):* Families
    active in the last 15 minutes are logged but do not make it busy.
- **`barrier_on` and `barrier_off`:** stop and start the scheduler
  ([HT-R-023](#maintenance-barrier)). `web` serves until `change`, so a
  task an Administrator queues before the worker's stop can still
  start; `quiesce`'s stop grace lets it finish. *Proposed (#3549):* as
  in the scripted upgrade, a run that is put off or abandoned starts the
  scheduler only if it stopped it, and in the container it had, with what
  that was started with. *(Proposed, #3574)* `barrier_on` reports
  `barrier` as false when no scheduler runs, so that the run after one cut
  short starts none either (HT-R-046). One exception: after a host half
  cut short with services stopped, every online service is started, the
  scheduler among them (HT-R-047), whoever had stopped it. When that run
  finds the scheduler running since before the `changing` record was
  written, it stops it before it starts it, which waits for one still
  stopping from the cut-short run's signal; a start alone would find it
  running and leave it to stop. One started since (by a try before, say)
  is not stopped, so a change that cannot be undone for another reason
  does not restart it at every firing.
- **`quiesce`:** stops the worker, mail-dispatch and the other
  background services, with their stop grace (up to 30 minutes), and
  logs any task or send the stop ended unfinished (how the worker
  reports one is to confirm in the module PR).
- **`backup`:** the required pre-upgrade backup and its off-host copy,
  then the off-site copy lock (#235), held to the end of the change.
  *(Proposed, #3622; not yet built)* Under the updater, the host half
  runs both with `--for-update RUN-ID` when the running image carries
  the option, so each takes its hold and passes over this run's update
  intent alone ([HT-R-053](#maintenance-barrier); **Holds** above says
  when it passes the option, and that the scripted upgrade passes none).
- **`change`:** stops `web` (Caddy serves the maintenance page),
  retargets the images, runs the migrations and refreshes the static
  files. *Proposed (#3549),* for the host half that does it
  (`stewardship/host/change.py`):
  - **Its arguments.** The repository is given as `-`, since the script
    uses it for nothing; the schema argument is 1, which permits a
    migration, unless the release's record says the schema does not
    change, since a record need not say.
  - **Its progress file** is `change-progress` in the state directory, on
    disk, so that it outlives a reboot. The last run's is removed while
    the next one fetches, before anything stops.
  - **Its limit is 17 hours:** the sum of the script's own limits, each
    taken as often as a run can meet it and each with its call's 30 or 10
    seconds between TERM and KILL (about 58,200 seconds), rounded up to
    whole hours, so that only a script that hangs reaches it. With it go
    the 3,600 seconds of grace (HT-R-047). `change`'s own limit adds the
    start of the scheduler and its checks.
  - **It ends as the progress file says** (HT-R-047).
    *(Proposed, #3577)* `change`'s limit adds two
    waits for one-off containers and the start of every online service.
  - **The scheduler** is started after `outcome=done` alone; after an
    abandonment `barrier_off` starts it. If it fails its checks the
    change has failed, with `web` left up on the new release.
  - **Stopped part-way.** A signal to the updater while the host half runs
    (Ctrl-C, a dropped session, TERM) stops the host half with its grace,
    and its clean-up runs to its end. `change` then reads the progress
    file and logs how the site is left and what to do next.
    - If nothing past the point of no return changed (abandoned, or cut
      short with `phase=background` or `phase=stopped` last), the record
      is left unmarked, for the next run to undo (#3577), and the log
      says so: the next run starts again what is stopped, or
      `--record-running` does at once without updating. Behind a resume's
      failed record no run starts it, so the log gives the command.
    - Otherwise the record is marked failed, as HT-R-046's next run would
      mark it, so that the recovery tools take it
      ([#3550](https://github.com/epiphany40223/parishkit/issues/3550)),
      and the log names `--resume` and `--record-running`.
    - A signal before the host half starts leaves the scheduler stopped,
      as one at the barrier does, for the next run to start.
- **`start`:** `web` and Caddy. **`resume`:** the background services,
  only after the HTTPS check (P-7).
- **`rollback`:** P-7's rules, below. *Proposed (#3549):* until they are
  written it undoes nothing. It logs what a person does next, with the
  command, and leaves the site held, since a guess could lose data.
- **`notify`:** *(Proposed,
  [#3590](https://github.com/epiphany40223/parishkit/issues/3590))* a
  one-off in the `mail-dispatch` service, so with that service's login
  (`pk_stewardship_mail_dispatch`), address, mounts and key, from the
  replaced release's image, or the target's once a migration started,
  even partway:
  `docker compose run --rm --no-deps -T mail-dispatch update-notice
  --config FILE`. It needs PostgreSQL, which a failure leaves running,
  and the mail provider; not Valkey, `web` or `worker`. It does not check
  the whole schema and every grant as a service does at its start, since
  an update that stopped between two migrations is one it must tell. The
  chosen image may still not fit such a database: it answers 3 where its own
  table is not there yet, or a table it reads has changed. So after a 3 the
  other release's image is asked. The same goes after a 2, since the two
  may read the rendered settings differently, when the image is too old to
  have the command, and when Docker cannot start it; never after a 5. That
  try is due at once, but in the next run (the timer's next firing), with
  the hook's whole limit: the command needs most of it, and one cut short
  may already have sent.
  - **What is told.** The site held for a person, or a change that a timer
    run could not undo: a `changing` record that is still there says so. A
    run refused, put off or abandoned that left no record left the site as it
    was, so the server sends nothing, also when the engine calls `notify`
    for it, as for a failure of stages 2 and 3 (HT-R-031, #3619), such as
    a running release too old for the updater. The portal runs and tells
    of those that last, since one that the next night makes good must
    write to nobody.
    `renotify` starts no notice for a record that is not marked failed (a
    damaged one counts as marked): the next run undoes that change, or
    tells of it with `notify` at its first failed try (HT-R-046).
  - **`site_down`** is true when no `web` or no Caddy container runs, asked
    anew at each try. One in Docker's restart loop does not count: Docker
    lists it as running, but it serves nothing. Being held for a person
    says nothing of it: a site can be held and still serve. The updater
    does not know whether a site that runs also works, so that notice says
    "Running" and asks the reader to see whether it opens.
  - **Once for each trouble.** The notice names the run that left the
    trouble, the one in the `changing` record, also when a later run sends
    it, and that run's outcome: `failed` for a record marked failed, and
    `interrupted` for one cut short and not marked. So it has that run's ID
    too when that run was cut off by a signal, a kill or a power cut and
    could tell nobody. A resume that fails past the point of no return is a
    trouble of its own, under its own ID, since it may have left the site
    worse. `notice.json` holds these facts, when the last try ended and
    whether another is due. It is written before anything is asked, and
    goes with the trouble. If it is lost, the command still knows the run.
  - **Tried again** an hour or more after the last try ended: after a 3, or
    an end that is not the command's, until it is told or the trouble is
    over; after a 5, for a day from the first try. After 0 or 4, or when
    both images answered 2 or are too old, no more. A 4 that says another
    command is telling them now counts as no answer, since that command,
    left by a client that was killed, may still end undelivered. With
    `notice.json` unwritable (a full disk) nothing says when the last try
    ended, so every run tries.
  - **While Docker is stopped** (`systemctl is-active docker.service`)
    nothing is asked of it. That nobody is told is logged once for each
    stop, and the first run that finds it running tells.
  - **While `mail-dispatch` runs**, in Docker's own state, the command runs
    inside it, with `docker exec`, and no one-off is made: Docker gives the
    service's fixed address to one container at a time, and PostgreSQL
    takes this login from that address alone. No other image can then be
    asked, and Slack is left out, since its credential is not there.
    Without this, a site whose scheduler alone stayed stopped would be told
    of by the portal 20 hours later. One in Docker's restart loop, as a
    release whose `mail-dispatch` does not start leaves it, is not running:
    Docker refuses `docker exec` into it, and a one-off gets the address
    between its restarts (both seen on a real Docker).
  - **How the one-off is given its image and Slack's credential.** Compose
    has no option for either, so a second Compose file names them,
    `/run/parishkit-stewardship-notice-service.json`. The facts are in
    `/run/parishkit-stewardship-notice.json`, which bash opens as the
    command's standard input. Both are root's alone, written for each try,
    and in `/run`, so that a full disk does not keep a notice from going.
  - **What it is given** comes on standard input, never in the arguments:
    one JSON object of exactly `run` (the run ID), `outcome` (HT-R-035's
    words, "done" and "none" excepted, and "interrupted"), `running` and
    `target` (release tags, or null), `cause` (text, or null) and
    `site_down`. Anything else is refused and not quoted. The cause is
    another program's text, so only its plain words, numbers, times and
    versions are kept, 300 characters at most; each address, path or token
    becomes `[...]`.
  - **What it sends** is one operational email to each Administrator whom
    [the other operational alerts](../stewardship/background-processing/spec.md#critical-errors-and-notification)
    reach, in Testing too, and one Slack message without the cause, where
    Slack is set up. `mail-dispatch` does not mount the Slack credential,
    so the hook adds its directory (`slack` in the credentials directory
    that service's settings name), read-only and for this one-off alone;
    without it Slack is left out and the log says so. Slack goes straight
    after the first email, and the emails stop after three in a row that
    could not be sent or had no certain answer, so that a mail provider that
    does not answer cannot use up the time. Each message that was not
    accepted is logged: its channel, one closed word for what became of it
    and the time it took, with no address and nothing the provider said.
  - **It queues nothing** and reads no queue. This login may neither plan,
    address nor queue a message, which keeps the holder of the Family
    links' private key from mailing whom it likes, and an alert left in the
    outbox by a killed command is what mail-dispatch's recovery would send
    again. So it hands its message straight to the private helpers that send
    every operational alert, and its only record is one row a run
    (`stewardship_update_notice`: how the run ended, how far the notice
    got, and when), from which nothing sends. So no Family mail and no other
    alert can go with it; nor is this notice in Sent mail, in the day's
    count of messages or in a RESOLVED message's history. One thing comes
    with the row: whoever holds this login can write "sent" for a run it
    makes up and so keep a failed update from the portal's alert. It could
    hold back mail before, but neither Slack nor the incident. Home still
    shows the failure.
  - **Once for a run.** The row is made under the work order before anything
    is sent, says "sent" as soon as one message was accepted, and gets its
    end also after a signal or a limit. "Sent" is final, and one message
    accepted counts as told: an Administrator whose own email failed is not
    written to again for that run, nor is anybody by email when Slack alone
    accepted it.
  - **What may have arrived.** A helper stopped at its limit, or a command
    killed outright, leaves a message that may have arrived or may never have
    left the server, as when its outgoing traffic is dropped. A command
    killed outright also leaves its row unfinished; after five minutes nobody
    takes it for sent. When nothing was accepted, such a run may be told
    again by a later try, once an hour has passed since the row last changed
    and only within 24 hours of its creation; the database holds both limits.
    The reason: while the site is down, a possible second copy costs less
    than silence.
  - **Held mail.** While mail-dispatch's newest start has halted its sending,
    with no clear since, or last reported its circuit open until a time still
    to come, nothing is sent, to Slack either, and the run is undelivered.
  - **What it answers:** one line, and an exit status.

    | Status | The line begins | Meaning |
    | --- | --- | --- |
    | 0 | `sent` | told now |
    | 2 | `refused` | the same call would be refused again |
    | 3 | `undelivered` | not told; a later try may tell it |
    | 4 | `already told` | told before, also by the portal's own email, or being told now |
    | 5 | `unconfirmed` | a message may have arrived, but nobody is known to have been told; a later try may send again within the limits above |

    Only 0 and 4 count as told; the hook logs any other at `crit`, also an
    answer that is not the command's, such as Docker's own. It takes a
    status only with its word, since an image without the command ends with
    2 as well. The whole command is limited to four
    minutes, each message to 30 seconds, and a limit reached is logged; the
    hook's own limit on it is 270 seconds.
    `--rm` removes the container's log with it, so the update log keeps the
    command's standard error: it alone says why a notice failed.

  The portal reads the row, so one failure sends
  [one alert](../stewardship/background-processing/spec.md#the-servers-updates).
- **The policy directory.** *(Proposed)* The release that adds its
  Compose mount (slice 6) also has the host half, as root, make
  `/etc/parishkit-stewardship/policy/` with P-9's owner and mode
  before it renders the Compose file, on every host and in every mode
  (the scripted upgrade, the engine and the local `deploy`), since the
  mount does not create it
  (`runtime_topology.bind`'s `create_host_path: False`).
- **The status directory.** *(Proposed,
  [#3553](https://github.com/epiphany40223/parishkit/issues/3553))* Its
  Compose file mounts `/var/lib/parishkit-stewardship/status/` (HT-R-031)
  read-only into `web`, which draws Home, and `worker`, which raises
  [the alerts](../stewardship/background-processing/spec.md#the-servers-updates),
  and, *(Proposed, #3622)* for the update intent (HT-R-053), also into
  `backup-worker`, `backup-uploader` and the scheduler; nothing else.
  The host half makes it on every host and in every
  mode, before anything stops; the directory alone is not the updater's
  state (HT-R-033). This mount, and the holds mounts below, may also be
  made by Docker (`create_host_path: True`): no operator names its path,
  so it cannot be misspelled, and every service that mounts one must
  start on a server that never had it, by whatever way it was upgraded,
  restored or installed. A
  rollback to a release without the mount leaves the directory there,
  unused.
- **The holds directories.** *(Proposed, #3622)*
  `/var/lib/parishkit-stewardship/holds/` (HT-R-053), root's, mode 0700,
  holds `backup-worker/` and `backup-uploader/`, each 10001:10001 (the
  containers' account, `runtime_paths.APPLICATION_UID` and `_GID`), mode
  0700, and each mounted read-write into its own service alone, never
  into the other, into `web` or into any other service. The mounts may
  create them (`create_host_path: True`), as the status directory's may,
  so `backup-worker` and `backup-uploader` start on any host; a
  directory Docker made is root's, and the updater repairs it at its
  next firing (HT-R-053). The host half, as root, makes both with that
  owner and mode before it renders the Compose file, on every host and
  in every mode (the scripted upgrade, the engine and the local
  `deploy`), the installer makes them, and the updater makes and
  repairs them (HT-R-053). A rollback to a release without the mounts
  leaves them there, unused.
  - **The uploader's boundary.** Every other mount of `backup-uploader`
    is read-only (`uploader_boundaries.uploader_targets`), and it is the
    one profile with a route out. Its holds directory is the one
    writable exception, which `uploader_boundaries` admits by its exact
    path, read-write, and nothing else. `uploader_boundaries` and
    `backup_boundaries` admit the mount by its path and mode, never by
    its owner, so a directory Docker made does not stop the service. A
    taken-over uploader could then lock, empty or forge only its own
    `offsite-copy` hold (putting
    updates off within its bound, or stopping copies, which it can do
    already as the only copier) and fill the filesystem, which the disk
    check refuses on (HT-R-020); it cannot touch the backup's hold or
    its owed mark, which are in `backup-worker`'s directory. The
    security spec's rules (SEC-R-001, SEC-R-002) do not cover mounts, so
    the exception is recorded here and in HT-R-053's **Security**.
- **P-8, off-site copies.** *Decided (2026-12-15, #3216):* `setup`
  adds the backup and uploader cron lines
  ([nightly backup](../../guides/stewardship-backup-runbook.md#the-nightly-backup),
  [off-site copies](../../guides/stewardship-backup-runbook.md#off-site-copies-to-google-drive)),
  and automatic updates on Production need the off-site uploader
  configured, since the production upgrade already abandons without an
  off-host copy. Until then, a new install included, the updater only
  reports available releases, and Home says "Automatic updates wait
  for off-site backup copies".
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
  maintenance page, and a CRITICAL notice goes out for a person
  ([HT-R-046](#host-state-and-locks) says what that person can run).
  To keep that first case as wide as it safely can, `start` brings up only
  `web` and Caddy, and `resume` starts the background services after
  the HTTPS check. *Decided (2026-12-19, #3216; written in #3468):*
  under the updater
  the host half starts no background service until `web` is healthy, and
  makes its HTTPS check after that. Until the automatic rollback is built
  and the scripted rollback has been rehearsed on a host, every failure
  from the retarget on is left for a person.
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
the signed image ([checked there before it is
signed](../stewardship/operations/spec.md#compose-files-and-images)), is
the first implementation of its change, not a second path. In the first
phase it fills one coarse hook, `change`, run as one supervised child
with its own limit, from the timer and for `update --now` alike. It
covers the stages `quiesce`, `backup`, `change`, `start`, `health` and
`resume`, which the module declares as covered by its coarse `change`
(HT-R-035), so the contract test
(HT-R-039) accepts the required `backup` and `health` left out; and it
makes the comparison after the migrations and grants, under
[HT-R-043](#checks-before-and-after-a-change)'s contract. The core runs
every stage around it with the hooks written in Python from the start
(`preflight`, `running_release`, `images`, `prune`, `disk_needs`,
`schema_read`, `link_needs`, `busy`, `barrier_on`, `barrier_off`,
`rollback`, `notify`). Its progress file reports how far it got (its
phase, whether a migration started, whether a background service started,
and the comparison's result) and how it ended, which
[HT-R-047](#the-host-half-under-the-updater) specifies. Its public-origin
probe has HT-R-027's `--resolve` to the local Caddy.

Its own refusals before anything stops run later in the first phase.
Today they run in its step 1, with the site up; inside the coarse
`change` they run after `barrier_on` has stopped the scheduler, before
the host half stops anything else. They are the upgrade check, the
database access-rule (hba) check (#2111), the precondition of
migration 0171, the backup key check (#2548) and the service-image
refusals. So in the first phase each of them is an abandonment: the
scheduler stops and starts again, the run is retried in the next
window, not every 15 minutes, and a refusal that repeats is notified
once, as HT-R-042's is. They are `preflight`'s eventual content: the
port (P-11, below) moves each one into `preflight`, with the site up,
so none is dropped. Each duty the core owns is done once, by one side:

| Duty | Today (host half, or the scripted upgrade) | First phase |
|---|---|---|
| Locks and host state | the backup and off-site copy locks (#235); on a host with the tools' state, also HT-R-033's locks | the core takes its locks and writes `changing` (HT-R-046) and `state.json` around the child, and *(Proposed, #3622)* writes the update intent and reads the holds (HT-R-053); the host half keeps taking the backup and copy locks itself |
| Image pulls | pulls the application image by digest and fetches the service images, with no signature check | the core verifies and pulls all of them (HT-R-017) first; the host half skips its pulls, as its local mode skips the application's, and only checks each digest is present |
| Busy check | the operator runs `predeploy-check.sh` by hand | the core, through `busy`: once in stage 2, cheaply, then twice at the barrier |
| Barrier | step 1 stops every background service at once | the core's `barrier_on` stops the scheduler before the second busy check (`barrier_off` starts it again); the host half stops the rest, and its abandon path restarts only what it stopped. It never starts the scheduler, after a success either: the core does, once the host half has ended (HT-R-047) |
| Maintenance page | Caddy serves it once step 2 stops `web` | unchanged, in the host half |
| Pre-upgrade backup and off-site copy | step 1, abandoning without them | in the host half, under one limit (HT-R-047); the core's `preflight` checks only that the uploader is configured (P-8) |
| Schema and link checks | the version and the migration ledger; step 1's upgrade check, which proves read-only that the grants, the logins, the writer guard and the operators match the target image; each frozen file's own closing check; no comparison of the whole schema and no link check | the core, before anything stops (HT-R-041, HT-R-042); after the change, the host half, under [HT-R-043](#checks-before-and-after-a-change)'s contract |
| Health and origin probe | step 6's checks, the origin through DNS | the host half, the origin through `--resolve`; the core does not repeat the HTTPS check and takes the child's result as `health` |
| Rollback | a separate run of the scripted rollback | `rollback` runs the host half in its rollback mode, only when the child's report shows P-7's conditions hold; otherwise it fails forward |
| Prune | the laptop half runs `stewardship-prune-images.sh` after the upgrade | the core prunes before the pull with P-15's keep list (HT-R-020); *Proposed (#3549):* by the running image's own prune script |
| Logging | its own transcript, `/var/log/stewardship-upgrade-TIME.log` | kept; the core logs the run's events (HT-R-030), the child's start, end, outcome and limit among them, and names the transcript without copying it |

Porting splits the coarse hook into the fine ones, in Python, one stage
at a time, each moving its row out of the host half; it is not a second
engine. The host half retires once the coarse hook is empty and parity
is shown.

#### The host half under the updater

- **HT-R-047 Progress that survives a kill.** *Decided (2026-12-19,
  on #3216; written in
  [#3468](https://github.com/epiphany40223/parishkit/issues/3468),
  applying P-11):* the host half comes from the target's image and runs
  under the target's own updater, since the updater updates itself
  first ([HT-R-048](#updating-itself-first)), or, rarely, under a newer
  one. What passes between them is a numbered contract all the same, so
  that a mismatch is refused, never misread. This is its one
  description; **the number is 1.**
  - **The number.** The script carries it on a line of its own,
    `progress_contract=1`. The core reads that line from the copy it took
    out of the verified image. It refuses a number it does not know, or a
    script without the line, before it runs the script, so before anything
    stops. With the self-update first this refusal is a backstop: it
    meets only a defect, or a target below the floor
    ([#3517](https://github.com/epiphany40223/parishkit/issues/3517)),
    whose number the updater need no longer know.
  - **Changing it.**
    - A line with a new name keeps the number, since a reader passes over
      a name it does not know.
    - A changed meaning or order, a new value of a known name, or a
      variable the script asks for takes a new number.
    - A new number ships in the same release as the updater that knows
      it, which runs that release's script after the self-update; no
      earlier release need carry it first. An updater keeps knowing each
      earlier number while a release that uses it may still be a target.
  - **What the core sets,** beside the script's fixed arguments (the
    production profile only):
    - `PARISHKIT_UPDATE_RUN_ID`: the run's ID. It alone makes the run the
      updater's. Set but empty is refused. Without it the script behaves,
      and prints, as it always did, but on a host with the tools' state
      ([HT-R-033](#host-state-and-locks)).
    - `PARISHKIT_UPDATE_PROGRESS_FILE`: the absolute path of this run's
      progress file, in a directory that only root can write. The script
      makes the file, 0600, and refuses one that exists, with nothing read
      or stopped.
  - **What the core does itself:**
    - It puts every image on the host by digest first.
    - It stops the scheduler first, and starts it (with Compose's `up`,
      since a full stop removes its container) once the script has ended
      with `outcome=done` or `outcome=abandoned`, except in a resume, where
      only `outcome=done` starts it (HT-R-046). The script refuses a
      scheduler that runs, and neither starts nor checks it. So the core
      checks it once started: its health, its image, its debug setting and
      its database sources.
    - It keeps the deployment lock held for as long as any of the script
      runs, also when the core itself is killed (Sync's
      [R-LCK-8](../sync/host-tooling/spec.md#requirements)), and never
      starts the script while an earlier one runs.
    - It stops the script with TERM to its process group, since the script
      answers a TERM sent to it alone only after a wait for the copy lock.
      Its grace before a KILL is at least 3,600 seconds: the script's
      clean-up starts services again, which may take nearly that long.
      *(Proposed, [#3561](https://github.com/epiphany40223/parishkit/issues/3561))*
      The stop timeout of the updater's unit is longer than that grace.
    - *(Proposed, [#3561](https://github.com/epiphany40223/parishkit/issues/3561))*
      It gives the script no output file, since the script keeps a
      transcript of its own: a call that writes too much to one gets KILL
      without any grace (Sync's
      [R-PROC-22](../sync/host-tooling/spec.md#process-and-signal-safety)).
      *(Proposed, #3549)* Such a call is *silent*: its output goes to
      `/dev/null`, and only a call the product names may be.
    - It sees that the uploader's cron line is in root's crontab or the
      system's: a run that nobody started with `sudo` reads no other
      user's, and would refuse every release that checks that line.
  - **The file** is text, one `name=value` a line, only ever appended to.
    Each line is flushed to disk before the script goes on, and the file's
    directory before the first. A line marked *before* below is on disk
    before the act it announces begins; one marked *after* states what has
    happened.

    | Line | When | Meaning |
    |---|---|---|
    | `contract=1` | first | the number above |
    | `phase=prepare` | before | the checks, with nothing stopped |
    | `resumed=yes` | after | `web` did not run when the script began, so a failure starts nothing. Absent otherwise |
    | `phase=background` | before | the background services are stopped, then the backup and its off-site copy are made; `web` serves, without `resumed=yes` |
    | `phase=stopped` | before | `web` is stopped; everything can still be started again. With `resumed=yes` it comes twice: first after `resumed=yes`, for what a repeat finishes before its backup |
    | `phase=offline` | before | the retarget, **the point of no return**; then PostgreSQL and Valkey where they move, the migrations, the static files and the start of `web` |
    | `migrations=started` | before | the first change to the database. Absent when nothing has to migrate, and in a rollback |
    | `migrations=finished` | after | every migration and grant is done |
    | `phase=online` | after | `web` answers as healthy |
    | `background=started` | before | the first background service is started |
    | `undone=yes` | after | everything the script had stopped runs again, on the release it ran before |
    | `outcome=done` | last | the target runs and every check passed |
    | `outcome=abandoned` | last | the host is as the script found it: a failure in `phase=prepare` without `resumed=yes`, or `undone=yes` |
    | `outcome=failed` | last | anything else: left for a person |

    The report email conversion, which runs on every upgrade and changes
    nothing once no digest is left to convert, has no line.
  - **When to read it.** Only once the script has ended: a script that
    still runs has written no `outcome=` either, and the file cannot tell
    the two apart. The core knows it because it waited for its child, or
    because it now holds the deployment lock. A killed script's one-off
    container (the backup, the retarget or a migration) may still be
    working. The core judges the run only when none of the project's
    one-off containers is left. *(Proposed, #3574)* One exception: in the
    next run, a file that says the change began is final, so that run
    marks the change failed without waiting (HT-R-046). A container may
    then still be working, as after a signal: a resume waits for it, and
    the log tells a person to look before a rollback.
  - **How to read it.** The core reads this file alone, never the
    transcript's last line, and the exit status only to log it.
    - *No file, or none with a complete `contract=` line:* the script did
      nothing. With no `phase=` line after it, nothing was stopped.
    - *A last line without its newline is torn:* ignore it. Up to
      `phase=stopped`, what it would have announced never began; from
      `phase=offline` on, the rule for a missing `outcome=` holds.
    - *An unknown name* is logged and passed over. *An unknown value of a
      known name,* or a line that is no `name=value`, is a damaged file:
      read it as one without an outcome that reached `phase=offline`.
    - *With an `outcome=`,* believe it over the last `phase=` and over
      `undone=yes`: a signal between a line and its act leaves them one
      step apart. No line is missing, so an absent `migrations=started` or
      `background=started` proves that none was.
    - *No `outcome=`:* the script was cut short (a kill, a power cut or a
      full disk), in the phase last named, whatever its exit status. From
      `phase=offline` on, a line may be missing: take a migration and a
      background service as possibly started, even without their lines.
    - `migrations=started` without `migrations=finished` is a migration
      that may be partly done (HT-R-046's `partial`).
    - *The site,* after `outcome=failed` or without an outcome: with
      `phase=background` last, `web` serves and the background services
      may be stopped; with `phase=stopped` or `phase=offline` last, or
      `resumed=yes` before `phase=online`, take the site as down; with
      `phase=online` last, `web` serves the new release.
    - The file tells only of its own run. What an earlier, unfinished run
      did is in the core's `changing` record.
  - **Undoing a run cut short.** Without `outcome=` and `resumed=yes`, and
    with `phase=background` or `phase=stopped` last, nothing was
    retargeted, but what the script stopped is still stopped, and a later
    run that fails starts only what it stopped itself. So the core starts
    every online service of the Compose file (`up`), the scheduler among
    them, before it calls the change undone (HT-R-046). With
    `resumed=yes` it starts nothing: the change stays failed.
  - **A line that cannot be written.** Up to `phase=offline` the script
    stops before the act and starts again what it had stopped. From the
    retarget on it goes on, since stopping would only leave the site down.
    Either way it writes nothing more, so the file has no gap, no line
    follows a torn one, and there is no `outcome=`.
  - **Docker does not answer.** A question about what runs that gets no
    answer, asked before anything stops, is a refusal, never "nothing
    runs". This holds for every run, also without the run ID
    ([#3492](https://github.com/epiphany40223/parishkit/issues/3492)).
    Asked by a check after the start, it fails the run, with the site left
    up ([#3494](https://github.com/epiphany40223/parishkit/issues/3494)).
  - **Web first.** The script asks `web` itself for its health before it
    starts a background service. Whenever it fails after the retarget and
    before `phase=online`, it stops `web`, so that Caddy shows the
    maintenance page and not a site that does not work.
  - **One limit for the copy.** The backup, its off-site copy and the waits
    for the copy lock share 45 minutes, counted from the backup's start,
    because the background services are stopped meanwhile and the window
    is three hours. Reaching it is an abandonment. It is below the
    backup's own limits, which Stewardship's operations spec
    [records as an exception](../stewardship/operations/spec.md#observability-and-health).
    The longer limits, which add up to more than seven hours, stay for the
    scripted upgrade.
  - **Its clean-up is not cut short.** A signal during it, a first one
    included, is caught and only noted in the log (PS-R-016), so
    `undone=yes` and the outcome are still written. This too holds for
    every run, whose last line then says what still does not run.
  - **A call that outlives the script.** *(Proposed,
    [#3561](https://github.com/epiphany40223/parishkit/issues/3561))* The
    lock holder waits for its own process group (R-LCK-8), but the
    `timeout` of each of the script's calls leads another group. So under
    the updater the script first starts a shell that stays in the holder's
    group and does nothing but wait, through any signal but KILL, until the
    script and the last process it started have ended. Each of them
    inherits the other end of a pipe that this shell reads. A script killed
    alone, or together with the core, so leaves the locks held until the
    call it was waiting for has ended, by itself or at its limit (in a
    subshell that makes several, the last of them). The calls themselves
    get no lock (R-LCK-11) and run as without the updater.
    - The core's own KILL ends the holder and the waiting shell too. No
      call is left by then: the grace above is longer than the limit of any
      one call and than the whole clean-up.
    - *Known and accepted:* a KILL to the waiting shell as well, as one to
      the holder, lets the locks go while a call may go on. Once a client
      has ended, its one-off container may still work, which is why the
      core waits for those too (*When to read it*).
  - *Why:* a killed script or a power cut writes no last line, which is
    when the report matters most.
  - *Test:* the exact lines of good runs; each flushed before the call it
    announces; a KILL and an interrupt in every phase; a run repeated after
    a KILL; a signal during the clean-up, and one to the whole group; a
    script killed during a call and during its clean-up, also after a TERM
    to the group, which leaves something in the group until the call ends;
    the clean-up's limits, which add up to less than the grace; a
    line that cannot be written, in every phase; a file that exists
    refused; the refusals and the clean-up, with the run ID and without;
    and the existing tests of the script without it.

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
previous snapshot; `schema_read`, its SQLite schema
([HT-R-044](#the-schema-fingerprint)); `link_needs`, empty, since its
snapshot stays on the host. Sync's work is paused; when it resumes, its
remaining installer slices and its updater
([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) are
built as these hooks, its other hooks (`busy` and `notify` among them)
are settled then, *(Proposed, #3622)* as are its holds (a job run that
writes to an outside service, say) and whether its maintenance mode
reads the update intent ([HT-R-053](#maintenance-barrier)); nothing in
Sync changes while it is paused. Then, too, its platform check (Ubuntu
24.04 only today) becomes the [supported set](#supported-set).

## Order of work

*Decided (2026-12-17, #3216; replaces the order of 2026-12-14, which put
the installer before the updater):* this spec, reviewed; signed
releases with `release.json`; the shared updater, Stewardship first;
the shared installer; Sync adopts both when its work resumes; the CI
changes of [#3334](https://github.com/epiphany40223/parishkit/issues/3334)
before all of it. The Administrator decides timing on the board. The
slices this draft proposes:

1. Stewardship's release workflow: signatures, attestations in the
   registry, `release.json` and the schema fingerprint with their
   attestations (HT-R-007, HT-R-045), the fingerprint's common format
   and comparison (HT-R-044), and Stewardship's reader with its rights
   in canonical order, re-capturing `schema-baseline.json` once; the
   upgrade-parity gate on the real install path and the restore test
   (HT-R-045). (Draft-then-publish is done for both products, #3241,
   so P-23's immutable releases can then be turned on.)
2. Move `src/parishkit/sync/host/`'s product-neutral modules to a
   product-neutral package, with a product descriptor, the engine's
   hook interface ([Hooks](#hooks)) and HT-R-039's contract test,
   coarse hooks included; the product-neutral sections of Sync's
   host-tooling spec move here with it. The move itself is done: the
   shared modules, the build tool and their tests are in
   `parishkit.hosttools` and `tests/hosttools`
   ([#3521](https://github.com/epiphany40223/parishkit/issues/3521)).
3. The distribution layer and the platform checks, with the updater's
   entry point carrying only `--check-host` (HT-R-036; the update run
   comes in slice 6), P-14's other-product check and the server-wide
   lock. The platform checks, the other-product check and the
   `--check-host` run are done, in `parishkit.hosttools.platforms`
   ([#3527](https://github.com/epiphany40223/parishkit/issues/3527)),
   and the supported-platform table holds the six releases, though each
   product's tools support Ubuntu 24.04 alone so far
   ([#3611](https://github.com/epiphany40223/parishkit/issues/3611)).
   So are the updater's entry point, with Stewardship's `--check` and
   `--check-host` modes and its needs, and the server-wide lock, which
   the shared engine takes for an update run
   ([#3528](https://github.com/epiphany40223/parishkit/issues/3528)).
   So is the distribution layer, in `parishkit.hosttools.distro`
   (#3611), which nothing calls until the installer. *(Proposed)*
   Sync's tools, built from the shared core since slice 2, take that
   lock from their first build once Sync's work resumes (it is paused,
   and the builds made meanwhile, which carry the shared entry point, do
   not take it), as HT-R-018 says of every product's: it is a lock file
   on `/run` and changes nothing on disk, so it need not wait for
   slice 11.
4. The runtime interface and its Docker adapter.
5. Questions and saved answers (HT-R-010 to HT-R-012), which slice 6's
   manual prerequisites reuse at the terminal and through
   `--answers FILE` (HT-R-037).
6. The update run with `update --now`, `--resume`, `--check-schema`,
   `--record-running`, the unfinished change (HT-R-046), manual
   prerequisites, the notice from the host (HT-R-026) and the checks
   before and after a change (HT-R-040 to HT-R-043); Stewardship's
   update hooks (the scheduler stop and second busy check,
   `schema_read`, `link_needs`, `notify`, and the host half as the
   coarse `change` hook, with its origin probe through the local Caddy
   and HT-R-043's contract, P-11); the policy directory, made by the
   host half, with its Compose mount; its portal pages; and the
   updater's update of itself with its hand-off and `--install-self`
   (HT-R-048 to HT-R-052) and the `updater` field of `release.json`,
   since the first release
   that carries the updater must already be able to hand over to the
   next one's. With it,
   the scripted rollback and `pk-restore` gain HT-R-033's locks, and the
   scripted upgrade refuses a host that has the tools' state, naming
   `update --now` (both done,
   [#3550](https://github.com/epiphany40223/parishkit/issues/3550)).
   The scripted
   upgrade otherwise stays, unchanged, as the existing installation's
   upgrade path until P-12's migration.
7. Retiring the scripted upgrade, once P-12's one-off migration
   (outside the repository) has moved the one existing installation
   to the updater: its laptop half (`tools/stewardship-upgrade.sh`)
   is removed, and the deployment runbook's manual upgrade procedure is
   replaced by a pointer to `update --now` (P-24). The host half stays,
   as the coarse hook and the local environment's `deploy`.
8. Stewardship's installer hooks, the installer's `--check-host` and
   its combined memory and disk check (HT-R-021), then the bootstrap
   and its release assets (with the bootstrap's own checksum and
   attestation), and P-2b's permissive-mode test on a real RHEL-family
   VM. The deployment runbook gains a procedure for moving an
   installation to another public name.
9. The periodic installer job (P-2e).
10. The Python port of Stewardship's host half, splitting the coarse
    hook into the fine ones and moving its own refusals into
    `preflight` (P-11), at any time after slice 6.
11. Sync on the shared core. *(Proposed)* Its first step brings Sync's
    log to [HT-R-018](#host-state-and-locks)'s form; its library
    directory already has the form and stays, and its tools have taken
    the server-wide lock since slice 3. Every run of the shared tools
    for Sync does whichever of the move's steps still apply before it
    opens its log, and so before it takes any lock (the log is opened
    first so that a wait for a lock is logged), and says what it did
    in the log once that is open. The move needs no lock: no step
    replaces a file, and each is safe to repeat after a crash or to
    race with another run.
    - **Move.** If `/var/log/parishkit-sync/install.log` exists and
      `/var/log/parishkit/sync-install.log` does not, the run checks the
      old file as Sync's install log is checked when opened (a regular
      file with one name, no link followed, root's alone) and both
      directories as that log's directory is (reached through
      descriptors with no link followed, root's alone; the new one made
      first if absent, as that one is). It then links the file to the
      new name between the directories' descriptors (`linkat`, which
      never replaces a file: a name made there meanwhile fails it),
      flushes the new directory, unlinks the old name and flushes the
      old directory. Not a rename: a plain one would replace a new log
      another run had just made, and Python's standard library has no
      `renameat2` with `RENAME_NOREPLACE`.
    - **A move cut short.** A run that finds both names on one file (a
      run stopped between the link and the unlink) unlinks the old name
      and flushes its directory. Finding the old name already gone,
      another run having finished first, is not a failure.
    - **Kept.** A new log that is another file, a failed check, or a
      link that fails (one made there meanwhile, say) moves nothing: the
      run writes the new log as usual and names the old file in it, with
      why it stayed, in every run until a person moves or removes that
      file.
    - **Old directory.** Whenever a run finds `/var/log/parishkit-sync`
      with nothing in it, it removes it, flushes `/var/log` and logs
      that the move is done, so the next run finishes one stopped after
      the unlink. One with anything else left in it is kept and named,
      as a kept old file is.

    Nothing changes on any host before this slice: until then Sync's
    tools keep their paths.

**The updater ships first.** Slice 6's release is the first that
carries the updater; until it, the existing scripted upgrade (and the
release kits) remain the upgrade path, and no host has a `state.json`.
The changeover never leaves two upgrade paths able to change one host:
[P-12](#re-runs)'s steps say how, and from `state.json` on the
scripted upgrade refuses the host (slice 6), while HT-R-033's backstop
would refuse the updater's next run if one had run.

When the installer ships (slice 8), its re-run refuses a newer
release by naming `update --now` (HT-R-013), which every installed host
then has, and its assets join each release (HT-R-007).

## Decisions

Every P-item, each decided by the Administrator on 2026-12-15 (on #3216
and #3230), numbered as in the #3216 inventory (P-18 to P-24 new in
this draft). "Changed" marks a decision that differs from the proposal.

| Item | Status | Decision | Section |
|---|---|---|---|
| P-1 | Decided | Each product keeps its container runtime, behind one interface; Stewardship moves to Podman later (#3231) | [Supported set](#supported-set) |
| P-2a | Decided | Ubuntu 24.04 and 26.04, Debian 13, RHEL, Rocky and Alma 10; not Ubuntu 22.04 or Debian 12 | [Supported set](#supported-set) |
| P-2b | Decided, conditionally, changed | SELinux permissive allowed with a warning unless testing shows it causes problems, then refused (proposed: the test moves to the installer's PR) | [Checks and refusals](#checks-and-refusals) |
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
| P-11 | Decided (its progress report, HT-R-047, on 2026-12-19) | The existing bash host half is the common engine's first coarse `change` hook for Stewardship, split into fine hooks in Python later (follows from P-24) | [Stewardship](#stewardship) |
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
| P-24 | Decided, changed | One upgrade path, the updater's engine (`update --now` by hand); the scripted upgrade retires; rollback and `pk-restore` take the same locks and (2026-12-19, replacing their update of `state.json`) name `--record-running` at their end | [Host state and locks](#host-state-and-locks) |

The Administrator's directions and decisions beyond the P-items, all
on #3216 (with #3230 for 2026-12-15) but those of 2026-12-20, which
are on #3523, and those of 2026-12-21, whose issue each row names:

| Date | Decision | Section |
|---|---|---|
| 2026-12-14 | Shared tooling for both products; updates on and daily by default; a deferral; no manual go-ahead for a major release; the campaign hold is the Administrator's choice; the platforms; the installer before the updater (replaced on 2026-12-17) | [Supported set](#supported-set), [Timer and policy](#timer-and-policy) |
| 2026-12-15 | One common engine; each product supplies hooks for each standard step | [The engine and its hooks](#the-engine-and-its-hooks) |
| 2026-12-16 | The updater makes, before and after a change, the checks the scripted upgrade makes today, and goes back where it can; the database is compared with the running release's schema fingerprint before anything stops (gap 1) and with the new release's after the change, before any background service starts (gap 2); an internet link check that defers | [Checks before and after a change](#checks-before-and-after-a-change), [The schema fingerprint](#the-schema-fingerprint) |
| 2026-12-16 | The checks are common code in the shared core, for every product; a product supplies a hook only for what is its own; a missing required hook fails the product's own CI, never an update; `preflight` stays for a product's extra conditions | [Checks before and after a change](#checks-before-and-after-a-change), [HT-R-039](#the-engine-and-its-hooks) |
| 2026-12-17 | The updater before the installer: the spec; signed releases with `release.json`; the shared updater, Stewardship first; the shared installer; Sync adopts both; #3334's CI changes before all of it | [Order of work](#order-of-work) |
| 2026-12-19 | The updater updates itself first, then upgrades: the new release's verified updater runs the whole upgrade; an updater never runs only the steps it recognizes; a refusal stays only as the backstop when the self-update fails (nothing stopped, the site on its release, the failure reported) | [Updating itself first](#updating-itself-first) |
| 2026-12-19 | The draft's Proposed items of that date accepted, as the updater plan's corrections change them; each becomes Decided in the pull request that writes its correction in (HT-R-047 and P-7's start order first) | The status note at the top, [HT-R-047](#the-host-half-under-the-updater) |
| 2026-12-19 | A release record's `min_from_version` is the floor, from the first signed release (1.52.0) on, and a new major version declares its manual prerequisites, even "none" (#3517) | [Resolution](#resolution) |
| 2026-12-20 | #3523's five answers, each as the draft recommended: (Q1) a self-update for every newer release, not only for a newer contract; (Q2) a newer updater kept when its run then refuses; (Q3) a timer run under the old unit's shorter limits installs the new units and leaves the upgrade to the next firing; (Q4) `--install-self` in the first updater release; (Q5) the other Proposed items accepted on 2026-12-19 marked Decided as each slice writes its correction in | [Updating itself first](#updating-itself-first) |
| 2026-12-21 | The updater's units are made the running updater's own by every run that will install, before it installs, not only on a take-over and not at the end of every run (#3584) | [Updating itself first](#updating-itself-first) |
| 2026-12-21 | One general, two-way quiescence mechanism between the updater and critical work, not a lock per subsystem; either may delay the other (the extra-lock design superseded). Its four answers: (Q1) running work finishes first, and a backup or off-site copy due during an update runs as soon as it ends; (Q2) after three nights in a row put off, an alert and Home, with no work held back to force the update in; (Q3) no answer at stage 2's cheap check is logged, before the barrier it means no update at that firing, alerted if it lasts a day (settling #3616's question); (Q4) long deferrable scheduled jobs, the nightly ParishSoft refresh among them, hold back while an update is prepared or under way and catch up after it (#3622) | [HT-R-053](#maintenance-barrier) |

## Rejected approaches

- **Two installers or two updaters,** one per product: rejected by the
  Administrator (2026-12-14, #3216).
- **Checking `release.json` against `SHA256SUMS` on the host**
  *(proposed rejection, #3526)*: its provenance bundle already binds the
  file's sha256 to the release's exact identity, and a `SHA256SUMS`
  check adds nothing unless `SHA256SUMS`'s own bundle is verified too,
  a second cosign call per release for the same assurance.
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
  deploying by tag:** as [Sync's deployment
  spec](../sync/deployment/spec.md#rejected-approaches) says.
- **Per-product copies of the checks before and after a change,** each
  product making its own: rejected by the Administrator on 2026-12-16
  (#3216); the checks are the core's (HT-R-040).
- **A fingerprint made on the host,** from the live database at install
  or at the first update: it would bless any difference already there.
  CI makes it from the release's own fresh install (HT-R-045).
- **Per-kind digests only,** the form of Stewardship's
  `schema-baseline.json`: they cannot name the objects that differ.
- **An option that skips the schema comparison before a change**
  (a flag on `update --now`, or a policy setting): P-21's hand-run
  skips no safety check; a newer release that lists the exact
  differences it accepts is the remedy (HT-R-042).
- **Retrying an unfinished change automatically:** P-7 leaves a failure
  to a person; HT-R-046's `--resume` is that person's way forward.
- **Alerts only through the portal** after a failure: its worker is
  stopped then, so nobody would be told (HT-R-026).
- **A third-party speed-test service for the link check:** another
  outside service each host would contact on every run, measuring a
  path other than the one the upload takes; the product's own recent
  uploads measure that path.
- **Editing later releases' records after a withdrawal,** so that they
  accept an older release: records are signed and permanent (#3517).
- **The previous release as `min_from_version`, with a bridging release
  each time one is withdrawn:** easy to forget, and needed exactly when
  things are already going wrong (#3517).
- **No lower bound at all:** nothing would test the upgrade it would
  allow (#3517).
- **The installer before the updater** (the order of 2026-12-14):
  replaced on 2026-12-17, since no new install is expected before
  February 2027 and the existing installation can use the updater at
  once.
- **An updater that meets a newer contract,** decided on 2026-12-19
  (#3216; HT-R-048):
  - *refusing the release* (HT-R-047 before that date, with the updater
    replaced only after an upgrade): a host would be stuck behind it, so
    the refusal stays only as the backstop of a failed self-update;
  - *skipping it* for a later release: a host could still be stuck
    behind it, and the later one may need it;
  - *running only the steps it recognizes:* a half-upgraded site.
- **Other ways to keep the locks while a killed host half's call goes on**
  *(proposed rejections, #3561; HT-R-047)*:
  - *`timeout --foreground`,* which stays in the holder's group: it
    signals the `docker` command alone, not the Compose plugin under it,
    so a time limit could leave the plugin working; and the core's TERM to
    the group would stop the services' start in the script's clean-up;
  - *handing the script the locks,* for each `timeout` to keep: every
    command would have them unless it closed them, which R-LCK-8 and
    R-LCK-11 rule out;
  - *a holder that adopts and waits for every orphan,* or that watches the
    systemd control group: new code in the holder, and a hand-run `--now`
    shares its control group with the person's session.
- **Updating itself only when a contract number changes** *(proposed
  rejection; the Administrator decides it with HT-R-048)*: the hand-off
  would run on the rare release that changes one, so the path least
  tried would be the one that must work, and the engine and the host
  half would come from different releases the rest of the time.
- **The lock descriptors moved to fixed numbers before the exec**
  *(proposed rejection)*: a `dup2` onto a fixed number closes what is
  there, the old updater's signal wakeup pipe or selector, or another
  lock's only descriptor, which releases that lock (HT-R-050).
- **The hand-off record in `state.json`** *(proposed rejection)*:
  `--record-running` and the installer write that file too, and the
  previous copy would meet a form it does not know there (HT-R-051).
- **Fetching the updater as a release asset of its own:** a second
  download and verification path beside the image, which the run
  verifies and pulls anyway (HT-R-028's one source).
- **Releasing the locks between the two updaters with no hand-off:**
  another run could start in the gap.
- **Releasing and re-taking the locks under the server-wide lock, with a
  hand-off marker** (HT-R-050's alternative): the product's locks would
  be free for a moment, and a tool that takes them without the
  server-wide lock could start in it (Sync's host command takes its own
  host-command lock, probes the intent lock and takes the deployment
  lock shared, as [Sync's locks](../sync/host-tooling/spec.md#locks)
  say, and never touches the server-wide lock); every tool would have
  to learn to read the marker, which would need its own expiry and
  clean-up after a crash; and the
  new updater would be a process the old one started and left, which
  systemd stops with the rest of the service once its main process
  ends.
- **A child that inherits the locks while the old updater waits** (the
  lock holder's pattern): the old updater's code would stay in charge
  of the whole run (its limits, its signals, its supervision), and with
  its zipapp replaced on disk, a module it had not yet loaded would be
  read from the new file (Python's zipimport reads the archive by its
  path), mixing two releases' code in one process.
- **Moving Sync's log to HT-R-018's form now** *(proposed rejection)*:
  Sync's work is paused, and the move would change installed hosts for
  no gain until the shared tools manage Sync (slice 11).
- **The distribution layer's alternatives** *(proposed rejections,
  [#3611](https://github.com/epiphany40223/parishkit/issues/3611))*:
  - *one generic layer that probes the host for `apt-get` or `dnf` at
    run time:* the platform check already says which family a host is,
    and a second guess could disagree with it;
  - *nftables' rule first in every `inet` input chain:* it would come
    ahead of other tools' denials, such as fail2ban's bans, and let a
    banned address reach 80 and 443, and would be reported as opening
    chains, such as netavark's, that blocked nothing;
  - *reading nftables' whole ruleset:* its sets (a blocklist of many
    thousands of addresses) could pass a call's output limit and stop an
    install on a host where nothing is wrong.
- **The quiescence mechanism's alternatives**
  ([#3622](https://github.com/epiphany40223/parishkit/issues/3622);
  HT-R-053):
  - *one extra lock per subsystem, named by the product and tested by
    the core* (#3622's first design, and #3616's second question):
    superseded by the Administrator's direction of 2026-12-21. Each new
    kind of work would need its own kind of lock and its own test (an
    advisory lock read through a held call, a lock on a directory named
    at run time), and it would tell that work nothing about an update;
  - *more background work held back at the next night's window's start,
    so a site put off night after night is updated* (the design's
    question 2, option b): not taken by the Administrator, who chose to
    be told instead, as the design recommended, since the likely cause
    is a fault a person should see;
  - *the site's own scheduled jobs left running while an update is
    prepared* (the design's recommendation on its question 4): not
    taken by the Administrator, who chose to hold them back;
  - *a deferral, as before, whenever `busy` gives no answer at the
    gate* (a silent deferral): not taken by the Administrator, who chose
    no update at that firing and an alert after a day (question 3); the
    design's reason was that it can repeat every night with nobody told
    (HT-R-035's **Answers**);
  - the rest are *proposed rejections*, none of them the
    Administrator's:
    - *taking the holders' locks for the length of the update* (rejected
      in #3622's superseded issue body, a proposal): an update can take
      an hour, and a nightly backup would wait for it all;
    - *holds as rows of a database table, read by the existing `busy`
      query:* the updater has no login to write the update intent there
      (P-10), so it would still be a file; liveness would need a
      heartbeat or an advisory lock per row, and the uploader drops its
      connection for hours; the table cannot be read while the database
      is migrated, when the update intent matters most; it would need a
      forward migration with grants for several logins; and Sync would
      need its own copy;
    - *everything as holds, task runs and submissions included:* they
      are durable rows with leases already, counted by `busy` and
      drained by `quiesce`, so a file each would be bookkeeping twice;
    - *holders that wait inside their container for the update to end:*
      `change` waits for every one-off container and fails after an
      hour, and a waiting backup that keeps the shared startup interlock
      would make the retarget refuse;
    - *an updater that waits inside its run for a hold to end:* it would
      keep the server-wide lock and the scheduler stopped for up to four
      hours, where deferring to the next firing costs 15 minutes and
      keeps nothing;
    - *one reader-writer `flock`, holders shared and the updater
      exclusive:* it carries no names, no times and no update intent
      while the run prepares, and `flock` gives no writer preference, so
      a stream of holders could keep the update out for ever;
    - *the update intent in `/run`,* cleared at a reboot for free: a
      container keeps the directory it started with, and nothing would
      make it again at boot before the containers; the status directory,
      with the boot ID, is mounted already;
    - *no owed backup when the update took its own:* it saves a set but
      loses the restore point after the change, the one a later problem
      with the new release needs;
    - *one holds directory shared by every holding service:* each could
      then lock, empty or forge another's hold or mark, so the uploader
      could stop every scheduled backup;
    - *an update intent's end rewritten at each stage's start, for that
      stage's steps alone:* a coarse hook covers stages whose starts the
      engine never reaches, so the end would pass in the middle of the
      change;
    - *one last update intent in the status file, not a list:* a short
      deferral after a long one would hide the long one, and the data-age
      alarm would ring for a refresh held by it;
    - *the uploader's hold before its copy lock:* a cron catch-up would
      then make step 1's `--wait-lock` uploader exit at once instead of
      waiting for it, in the scripted upgrade too;
    - *a requested backup that lapses after 30 minutes while an update
      runs:* an update's preparation alone can take an hour, so a request
      made just before it would never run, against question 1's answer;
    - *holds directories that Docker never makes (no
      `create_host_path`):* a host reached by a way that did not make
      them (a restore, a hand repair, a variant of `deploy`) would fail
      every `backup-worker` and `backup-uploader` start, and so lose
      backups to their bookkeeping; a directory Docker makes costs only
      a gap in the protection until the updater's next firing repairs
      it, before its owner check, so no update is refused for it.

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
  hand, and keeping the scripted upgrade for existing installs: for
  the only such installation, a one-off migration costs less.
- **P-13:** rooting the tools' own files under `PARISHKIT_ROOT`, giving
  up the fixed layout.
- **P-14:** refusing a second product on a server (the draft's
  proposal); Docker Stewardship beside Podman Sync (Docker's firewall
  chains can break Podman's networking); and path prefixes or other
  ports for the shared front door (#3232 gives why).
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
