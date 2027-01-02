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
decision (2026-12-14 to 2026-12-22, on #3214, #3215, #3216, #3523,
[#3230](https://github.com/epiphany40223/parishkit/pull/3230) and the
issues that [Decisions](#decisions) names; each gives its date and
source) or an existing Stewardship policy they reaffirmed, and covers
only what the decision says. *Proposed* marks a detail awaiting the
Administrator, and says nothing about the code: most such details are
built, the issue beside the marker closed, and one that is not built says
so. Everything else is the draft's design. On 2026-12-19 the
Administrator accepted the Proposed items then in this draft, as the
updater plan's corrections change them (#3216);
each marker becomes *Decided* in the pull request that writes its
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
of [Stewardship's needs](#stewardship) looks for the same program
*(Proposed, #3671)*.

*(Proposed, #3671)* What else Stewardship's updater asks for on Ubuntu
26.04, by Ubuntu's package lists, manual pages and release notes (read
2026-12-22):

- GNU's `timeout` is `/usr/bin/gnutimeout`, in the package
  `gnu-coreutils`, which the default `coreutils` needs too.
- `docker`, `jq`, `flock`, `curl`, `ss` and `ip` are at the paths the
  updater uses, in the packages it names, and Compose is in the one it
  names for Ubuntu's Docker. That Docker (29.1.3) and Compose (2.40.3) are
  above its floors.
- `sudo` is sudo-rs by default. The updater runs no `sudo`; only its
  advice to a person does.
- `/usr/sbin/iptables` is a link that its package makes when it is
  installed, so it is not in the package's list of files.
- Only a real server can show what each program answers when asked for
  its version, that `iptables` works, and that the host half runs with
  the other core utilities, which are uutils' but for `cp`, `mv`, `rm`,
  `df` and `true`.

- **P-2a, the version table.** *Decided (2026-12-15, #3216):* the six
  releases above: Ubuntu 24.04 and 26.04, Debian 13, and RHEL, Rocky
  Linux and AlmaLinux 10. Ubuntu 22.04 (Python 3.10) and Debian 12
  (Python 3.11, and a Podman without quadlets; its regular security
  support ended 2026-07-12, by Debian's announcement of that day, leaving
  only Debian LTS) are excluded, since the tools need the host's
  Python 3.12.
  - *Decided (2026-12-22, #3216):* Ubuntu 26.04 and 24.04 are the first
    systems the installer supports, each after a real test install; the
    others follow later.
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
  - *Decided (2026-12-22, #3216):* the interface waits until a second
    runtime needs it. Docker is its only user today.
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
  - *(Proposed, #3656)* To the installer, the product is installed once
    `state.json` is there. An install that did not finish is still a
    first install, so an ended release refuses it.
  - Each release carries the table, so extending a date needs a new
    release.
- **HT-R-036 Check only.** `parishkit-PRODUCT-install --check-host`,
  and *(Proposed)* `parishkit-PRODUCT-update --check-host` from the
  first release that carries the updater (which ships before the
  installer, see [Order of work](#order-of-work)), run the platform checks
  (HT-R-001 to HT-R-005, the end date as P-2d says for an installed
  host, the clock's, below, and the other-product check), print each
  result with
  HT-R-002's wording, and stop: they ask nothing, pull no image, take
  no lock, write no log and change nothing (the installer's through
  the bootstrap too: `| sudo bash -s -- --check-host`), and exit
  non-zero when a check refuses. Every check runs, whatever the others
  found, so a person fixes them all at once. The installer's contacts
  no server. They skip the product's own checks, which an installed
  product's own ports would fail; *(Proposed, #3685)* on a server without
  `state.json` and `answers.json` the installer's makes those too
  (`host_checks`), and elsewhere it says that it did not. Both run on an
  installed host.
  *(Proposed, #3656)* The installer's judges an ended release as an
  install would there (HT-R-005), and refuses to run from a file that
  others may change, as every run of it does
  ([The install sequence](#the-install-sequence)). Like the updater's, it
  refuses a clock that is not kept synchronized, since certificates and
  signatures are checked against it.
  - *(Proposed, #3639)* **The update policy.** After the checks, the
    updater's reads the policy as the timer's run does
    ([Timer and policy](#timer-and-policy)) and prints it in plain
    words: where it came from (P-9's file, its last good copy or the
    default); what is wrong with the file, if anything, as a warning
    with what to do; whether the policy lets updates install by
    themselves, and why not if not; and each setting. A missing file
    is a warning only if there is a last good copy, since every server
    starts with neither. It does not look at whether the timer is on;
    where the policy lets updates install, it gives the command that
    tells. The policy is information, not a check: it is read once the
    checks' results are said, is not counted among them and never
    changes the exit status, except when a signal ends the run or the
    question below cannot be stopped. One that cannot be read because
    of an unexpected error is said while the checks' result stands. It
    never writes the last good copy. Text from the file is printed
    escaped. When the default is used, and only then, it asks systemd
    for the server's zone, the one call this adds to those the check
    may make. A product with no policy prints none.
    - *Test:* on fake hosts with a good, damaged and missing file,
      with and without a last good copy, it prints the policy the
      timer would use, writes nothing, and exits as the checks alone
      would.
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
    against the list its module's needs give (and the policy's one,
    above, *Proposed, #3639*), a narrower check than the
    updater's other runs have. A question can itself start a service
    that is stopped, as any `docker` command can start Docker through
    its socket, and the site with it. So a program that answers through
    a service names it, and is asked only once systemd says the service
    runs; otherwise the check refuses, and says how to start it. It
    reads nothing of the product's own (but the policy's file and its
    copy, which may be missing, *Proposed, #3639*), so it works on a
    server where the updater was never set up, and where the site is
    stopped. It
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
  says for apt). The packages each product needs are its module's, and so
  is any package source: a product whose runtime needs one has its
  `runtime` hook ([Hooks](#hooks)) add it *(Proposed, #3665)* through the
  layer, which knows how, but no address or key.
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
the tools' fixed `C.UTF-8` locale. The shared installer calls it, each
change under a lock holder *(Proposed, #3659)*
([The install sequence](#the-install-sequence)). *(Proposed, #3611)* Where
this section leaves a detail open, the layer takes the simplest reading:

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
  and says what to do. *Decided (2026-12-21, #3216):* after a
  stopped call, only a package install sends the operator to
  `dpkg --configure -a`; a stopped `apt-get update`, which runs no dpkg,
  only asks for another run. As built, an install that fails without
  being stopped gives that advice too, in case dpkg had started.
  *Decided (2026-12-21,
  [#3611](https://github.com/epiphany40223/parishkit/issues/3611)):* a
  package that apt's layer finds installed for a second CPU architecture
  too stops the install, since the tools are tested only on a narrow set of
  platforms. *(Proposed, #3611)* The refusal says how to put it right.
- **A package source** *(Proposed, #3665)*, for apt alone: one file in
  `/etc/apt/sources.list.d`, root's and readable by all, that holds the
  address, the suite, the component, `amd64` and the signing key itself
  (`Signed-By` takes a whole key). So no key is downloaded on the server,
  `gpg` is not needed, and no second file can disagree. The caller names
  the file and gives the rest. A plain file of root's with exactly that
  text is left alone; anything else there is replaced, by an atomic write.
  First every other file that apt reads there, and
  `/etc/apt/sources.list`, if there, is looked at: one that names the same
  address, by `http` too, is refused by name, since apt reads no source at
  all while two give one address different keys. The refusal gives the
  command that turns the file off, by adding `.disabled` to its name, which
  apt ignores without a word (apt.conf(5)), and, for a file with other
  entries too, says to put a `#` before that entry's lines. Neither then
  counts. An entry turned off by `Enabled: no` still does. A file there
  that is a link or cannot be read is refused too. apt reads the source at
  the update before the next install.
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
  any change. *Decided (2026-12-21, #3611):* the rule is added to the
  running rules only, the installer writes no boot-time rule file of its
  own, and the report names the file to add the rule to, or it is gone at
  the next reboot. *(Proposed, #3611)* That file is the service's, which is
  the operator's; and an active nftables with no such chain is reported and
  left as it is.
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
  *(Proposed, [#3688](https://github.com/epiphany40223/parishkit/issues/3688))*
  For Stewardship's installer the whole install below takes the weekly job's
  place. It runs on each ready pull request that changes the installer's own
  modules, by hand, and, once a release carries the installer, after each
  release: that needs no look at what has changed, and tests the very file
  that people download.
- **The whole install in CI** *(Proposed, #3688)*:
  `.github/workflows/stewardship-install.yml` runs
  `tools/ci/stewardship_install_e2e.py`, which installs one site on GitHub's
  own Ubuntu 24.04 runner.
  - **The server** is the runner itself, a VM that is thrown away, since the
    installer refuses a container. The workflow first takes away what no new
    server has, such as the runner's own Docker. The script refuses to run
    anywhere but on a runner of GitHub's, as root, with a file there that
    names this run. It cleans up nothing.
  - **The installer** on a pull request is the branch's, stamped with the
    newest published release, so it verifies and installs a really signed
    release, and has no option for a test. A change that needs both the
    installer and the image is red until its release, so the job is no
    required check.
  - **The one-command script** *(Proposed, #3215)* on a pull request is the
    branch's, stamped for the newest published release and that release's own
    installer, so that it downloads and checks real, signed files. If that
    release has no installer, it is left out.
  - **At a terminal** *(Proposed, #3215, #4080)*: `curl … | sudo bash` with the
    real sudo and the branch's own script, and `sudo python3 INSTALLER | tee`,
    both up to the installer's first question. The
    installer is the branch's too, so no release is needed. The script's
    downloads come from the runner itself, and its cosign is a stand-in. A job
    of its own does the same on Ubuntu 24.04 and 26.04 with a stand-in for the
    installer, which does not support 26.04 yet; it asks with the installer's
    own code, and installs nothing.
  - **After each release** *(Proposed,
    [#3689](https://github.com/epiphany40223/parishkit/issues/3689))* it is the
    file that the release published, fetched and checked with the
    [guide's commands](../../guides/stewardship-install.md), as is its
    one-command script *(Proposed, #3215)*, and the cases are
    the release's own. The end of a successful release run starts it, so it can
    neither delay nor fail a release. A red run alerts nobody: whoever
    [makes the release](../../guides/stewardship-operator-scripts.md#making-a-release)
    looks for this run too.
    `gh workflow run stewardship-install.yml -f tag=stewardship-vX.Y.Z` tests
    any release that has an installer.
  - **The certificate** is of an authority made on the spot, which that
    server trusts. The test puts it where Caddy keeps its own while an install
    is stopped, so the Caddyfile stays Production's and nobody is asked for
    one.
  - **The cases**, on one server in this order: `--check-host`, by the
    installer and by the one-command script piped into bash, which must leave
    nothing; runs, the first of them started by the script if it is the
    release's own, of which each stops after one more of the first start's commands, and one
    is killed while its command goes on; a run stopped between the import's
    commit and its record of it, where a lock in the database holds it; a run
    to the end, which must run the import alone again, with the site's inner
    page, the updater, its timer and the firewall looked at; and a repair with
    another Google client, after which only `web` is new and the backups' cron
    lines run and stay quiet.
  - **Not proved there:** the questions answered at the terminal by a person; a
    public certificate, the ports as the Internet sees them, a Google sign-in,
    a restart of the server, somebody's SSH session, Docker's default image store (the runner uses the older one, for a mirror
    of Docker Hub), and the times on a small server. A person's install on a
    real server proves those.
- **One whole update in CI**
  *(Proposed, [#3830](https://github.com/epiphany40223/parishkit/issues/3830))*:
  `tests/stewardship/test_whole_update.py` may run an updater that is never
  published, built by the real build code from every shipped module byte for
  byte and one module more, which puts a stand-in cosign's sha256 where the pin
  is. It runs that updater, its lock holder, the clean-up and the host half
  together: one update to its end, and one whose clean-up is killed while a
  `docker` call of it still works. *(Proposed,
  [#3842](https://github.com/epiphany40223/parishkit/issues/3842))* Three more
  start from the running release's updater, with the target's in its image. One
  replaces the first with the second and hands the run over, while another
  process waits for each of the three locks, from the first updater's clean-up
  on, and gets none before the update is recorded (HT-R-048 to HT-R-051). In the
  two others nothing is replaced or stopped (HT-R-049), which the terminal, the
  update log and the status file say (HT-R-052): in one the target's updater is
  not the one its record names; in the other it is that one but lacks a module, so it
  fails its self-test, and the next run, with a whole one in the image, makes
  the update. *(Proposed, #3214)* In one more the new `web` is never healthy
  and nothing is to be migrated, so the updater goes back by itself (P-7): the
  host half runs again as a rollback, and the old release ends up running
  whole, with nothing held and the new one marked failed. *(Proposed,
  [#4336](https://github.com/epiphany40223/parishkit/issues/4336))* One more does
  the same while the backup made for going back cannot be copied off-site
  (**Without the copy**), which the progress file, the update log, the terminal,
  the rollback's transcript and the backup log then say. The test runs as
  root, by an
  [exception to PS-R-019](../process-safety/spec.md#tests).
  - **Two releases' code** *(Proposed,
    [#3842](https://github.com/epiphany40223/parishkit/issues/3842))*: one more
    run starts from the newest release before the checkout, whose updater starts
    the update and whose clean-up both updaters run; the checkout's updater
    takes over and runs the checkout's host half. It holds them to the locks,
    the exit status and the order, not to the older release's words.
    `tools/ci/older_release.py` takes that release's source out of its tag: the
    newest in the checkout's history or, in CI's shallow checkout, the newest
    that is no newer than the checkout's `.release-please-manifest.json`, so
    never one published later. A release's own tag is passed over: a checkout
    of it updates from the release before. Without such a tag CI fails, and a
    run elsewhere leaves this one out. It is also left out, to save every pull
    request its time, while everything the test runs, and the test itself, is
    as that release has it.
  - **Not proved there:** verification, which
    `tests/hosttools/process/test_recorded_release.py` (the real cosign on a
    recorded release), `test_release.py` and `test_update.py` in
    `tests/stewardship/host/`, and `tests/test_host_cosign_pins.py` prove;
    an update from a release older than the newest one, or from a published
    image, since the older release's files are its tag's and its updater is
    built from them; any failure once the new file is in place, so after its
    self-test (HT-R-049), with the first updater put back, which
    `test_selfupdate.py`, `test_engine.py` and `test_handoff_recovery.py` in
    `tests/hosttools/` prove on a simulated host; a timer's run, since every run
    is `--now`: `test_engine.py` there has the old unit's limits (HT-R-048), but
    no test has `--timer` read back from the hand-off record by an updater that
    takes over; and a target that pins another cosign, whose download and check
    `tests/hosttools/test_cosign.py` proves.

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
    and its build-provenance attestation as a Sigstore bundle asset
    *(Proposed, [#3689](https://github.com/epiphany40223/parishkit/issues/3689):
    the job that signs builds it, from the tagged checkout, and the job that
    publishes uploads only those bytes)*;
  - and with it the one-command script (below, "the bootstrap script"),
    `parishkit-PRODUCT-install-X.Y.Z.sh`, with its own sha256 in
    `SHA256SUMS` and its own build-provenance attestation, as the
    installer has *(Proposed,
    [#3215](https://github.com/epiphany40223/parishkit/issues/3215): now, and
    no longer only after the first install on a real server (#3689); the job
    that signs stamps it, for the installer it has just built, and the job that
    publishes uploads only those bytes)*.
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
  - It starts only `uname`, `curl`, `sha256sum`, `mktemp`, *(Proposed,
    #3215)* `chmod`, `rm` and cosign,
    and signals nothing: it has no kill path (the shell clauses of
    [process safety](../process-safety/spec.md#shell-scripts) apply).
    `chmod` makes the checked cosign a program, and `rm` removes the
    downloads.
  - *(Proposed, #3215)* **As built.** The template is
    `parishkit.hosttools`'s `bootstrap.sh`, for every product, and
    `bootstrap.py` stamps it.
    - **The last line** calls the function inside a `{ …; }` group. Without
      the group, a download cut just before the arguments would run without
      them, so a `--check-host` would become an install.
    - **Under another shell** it says to use bash. It is written so that `sh`
      can read all of it.
    - **What stays.** A run that stops removes its directory. Before the
      installer starts, cosign and the bundle are removed. The installer's own
      file stays, since it starts itself again while it runs, and the script
      says where it is and when it may be deleted. With `--check-host` alone the installer is started as
      a child and not by `exec`, so that the file is removed too and nothing
      is changed ([HT-R-036](#checks-and-refusals)).
    - **sudo's terminal.** sudo starts the script in the background of a
      terminal of its own, since a pipe is its standard input. The installer
      comes to the foreground by itself before it asks
      ([Which terminal](#questions-and-answers)). For that it must be the very
      process that sudo started, so the script ends with `exec` and starts no
      child.
    - **Its programs** get an empty standard input and an environment of the
      script's own, as does the installer, but for its terminal. Without one
      the installer's standard input is empty, and the installer decides.
    - **Downloads** use no proxy, as the tools' own do. Each has a limit of
      its own, 900 s and a size.
    - **A release with minor releases** (the RHEL family's, HT-R-001) cannot
      be stamped yet: the script compares whole versions.
  - *Why:* with the script intact, the stamped checksums and the
    identity-pinned attestation make the installer that runs exactly
    the one the release workflow built; checking the host first means an
    unsupported host is refused before anything is downloaded.
  - *Test:* a structural test checks the function-on-last-line form,
    the stamps and the curl options; a container test feeds it a changed
    installer, a changed cosign, a cut-short script, an unsupported
    `/etc/os-release` and an arm64 `uname -m`, and each runs nothing.
    *(Proposed, #3215)* That test needs no container, since it can reach
    nothing real: every program is a stand-in, and every path of the server's
    in the script is replaced by one of the test's
    (`tests/stewardship/test_install_script.py`). With a real terminal, whose
    test wakes the script as each sudo does, it runs in a container alone
    (`test_install_script_terminal.py`). The real path is the
    [whole install's](#periodic-installer-tests).
- **HT-R-009 Version-pinned documentation.** Install guides give the
  newest release's pinned URL, never one that follows `main` or the
  latest release. *(Proposed, #3215)* So that no release has to change a
  guide, each release's own notes have the finished line, its number filled in,
  and the guide says to copy it from the newest release's.

## Questions and answers

- **HT-R-010 Questions at the terminal.** The installer asks what it
  needs at the terminal (*Proposed, #3653:* no longer "`/dev/tty`"; see
  below), each question with its current or default answer, and checks
  each answer as it is given (for example a DNS name that resolves;
  *Proposed, #3655:* not "to this host", since a server behind a router
  does not know its public address; on a new server a wrong address shows
  when no certificate can be issued, so HT-R-027's check fails). The
  product's `questions` hook lists them. It changes
  nothing until the Administrator confirms the whole set, or passes
  `--yes` (as Sync's
  [R-REF-15](../sync/host-tooling/spec.md#refusals-and-state-checks)
  says).
  - *(Proposed, #3653)* **Which terminal.** Standard input's own, never
    `/dev/tty` opened by name
    ([an answer at the terminal](../sync/host-tooling/spec.md#processes-and-signals));
    the bootstrap makes `/dev/tty` the standard input
    ([The one command](#the-one-command)).
  - *(Proposed, [#4080](https://github.com/epiphany40223/parishkit/issues/4080))*
    **From the background.** Its output may be a pipe:
    `sudo python3 INSTALLER | tee install.log` is asked and answered as
    without `tee`. sudo starts such a command in the background, and the
    installer comes forward before its first question
    ([an answer at the terminal](../sync/host-tooling/spec.md#processes-and-signals)).
    The log then has all that the installer says, but no question and nothing
    typed, since those are on the terminal alone. Started with `&` at a shell,
    the installer stops before its first question and waits, with its locks,
    until `fg`, as other programs do. With `tee`, sudo must start the
    installer directly, not a script that starts it: sudo might wake the
    script alone. A run that asks nothing (`--yes`,
    `--check-host`) never stops so.
  - *(Proposed, #3653)* **Asking again.** Enter keeps the current answer:
    a text is checked again, a file in place is not read. A wrong answer
    is told why and asked again, three tries for each question; then the
    run stops. A line too long or not UTF-8, the end of input, no answer
    in time and no terminal stop it at once, saying how to answer without
    a terminal. A signal ends the run as it ends any, up to the end of the
    confirmation, and with `--yes` too. Only `y` or `yes` confirms.
    Nothing has changed in any of these.
  - *(Proposed, #3653)* **Two kinds of question.** One takes a line of
    text: printable, of 1 to 255 bytes, spaces around it dropped. The
    other takes the path of a file whose content is the answer. The log
    has each question, never what was typed.
  - *(Proposed, #3653)* **No file yet.** A question for a file may say
    what to do without one (P-19's steps). With no file in place, an
    empty answer then says that and stops the run at once, as no wrong
    answer; with `--yes` it stands in the refusal for the missing answer.
- **HT-R-011 Secrets.** *Decided (2026-12-22, #3653):* a secret answer (a
  credential file's content) is read from a file only, never typed or
  pasted at the terminal. It is never echoed, never logged and never
  saved among the answers; the answers record only where it was placed
  and its fingerprint.
  - *(Proposed, #3653)* **The file** is named by an absolute path,
    printable and with no `..`: a plain file of at most 64 KiB, with no
    link followed at its name or on the way. It is read once, so the
    content checked is the content used, and the operator's own copy is
    never changed or removed. Whoever may write its directory is not
    looked at, since it may be the operator's own.
  - *(Proposed, #3653)* **Kept out of messages.** The output scrubs a
    secret file's own text from before the product's check runs, and the
    strings the check names once it returns. Each is scrubbed whole,
    without the blanks at its ends, and line by line, also in the escaped
    form that messages use. A line of fewer than 4 characters is not
    scrubbed by itself, since a JSON file's `{` or `},` is no secret and
    would garble later messages. A part of a line is scrubbed only if the
    check names it. A secret's check that names nothing, or shows
    something it names, is a defect. The reason a check gives for a wrong
    answer is scrubbed too, and one that is not a printable line is a
    defect. A check that fails unexpectedly is told by its error's type
    alone.
- **HT-R-012 Saved answers.** The non-secret answers are saved in the
  product's `answers.json` *(Proposed, #3653, in place of `state.json`;
  see [Host state](#host-state-and-locks))*. An unattended run (the
  periodic tests, a scripted rebuild) gives `--answers FILE`, a JSON file
  of the same form, with `--yes`.
  - *(Proposed, #3653)* **The saved file,** root's, 0600, is written
    atomically after the confirmation and before the first change to the
    server:

    ```json
    {
      "format": 1,
      "answers": {
        "public_name": "stewardship.example.org",
        "google_oauth": {"file": "/path/the/product/keeps/it/at", "sha256": "64 hexadecimal digits"}
      }
    }
    ```

    A text answer is text. A file's entry is where the product keeps it
    and the sha256 of what the product was given to keep: a record, by
    which nothing is decided later, since the product may place another
    form of it and the portal may replace the file. A secret's sha256 is
    never shown or logged. A file kept in place keeps its entry, if it
    has one. *(Proposed, #3659)* Beside `answers`, the field `unplaced`
    lists the questions whose given file `setup` may not have placed yet
    ([The install sequence](#the-install-sequence)). A missing state
    directory is made, root's, 0700.
  - *(Proposed, #3653)* **Reading it.** A field or question not known is
    kept, so a newer release's file stays readable; another `format` is
    refused. So is a damaged file, or one that users other than root may
    change: it is never read as none. The state directory is refused,
    here and before saving, if it or a directory above it is a link or
    may be changed by anyone but root. No tool deletes the file
    (HT-R-014), and it never says that the product is installed:
    `state.json` alone does. A refusal of a damaged file says to put it
    right, or back from a copy, and never to remove it or move it aside,
    since it says whether an installation was finished (HT-R-013). With no
    copy it says to ask for help: a site that is installed runs and is
    updated without the file.
  - *(Proposed, #3653)* **`--answers FILE`** is named by an absolute path
    and read as HT-R-011's file is. A file's entry there names the file to
    read; its sha256 may be left out, and must match when given. An entry
    that names the product's own file, as every saved one does, means
    "keep the file in place" instead: the file is not read and the sha256
    not compared, so a saved `answers.json` can be given back after the
    product changed its file. It is a wrong answer while the product has
    no file in place. A text is held to what a typed one can be
    (HT-R-010), without spaces around it. A question that is not asked, or
    an answer of the other kind, refuses the file before anything is
    asked, so an answer kept from another release, to a question no longer
    asked, must be taken out first. What it leaves out, or gives wrongly,
    is asked for at the terminal, unless it may not change (HT-R-013).
    With `--yes` nothing is asked, and one refusal names every missing or
    wrong answer.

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
  - *(Proposed, #3653)* An answer that may not change is shown as it is
    saved, at the terminal with the reason, and not asked. It is not
    checked again, so a check that fails today (a name that does not
    resolve) never stops a repair. One given in `--answers FILE` counts as
    the same if its text is the saved one, or its file is the product's own
    file, *(Proposed, #3685)* or if the product's module says that it is
    equal, so that the same command can be given again after a run that
    stopped or finished; any other is refused with the reason, before
    anything is asked.
  - *(Proposed, #3656)* **What is on the server** is decided from the
    product's state directory, releases compared as numbers. With
    `state.json` there the product is installed, whatever the mark
    ([The install sequence](#the-install-sequence)) says:

    | Found | The run |
    |---|---|
    | none of the files below | a new server; `host_checks`, which is required, must refuse any sign of an installation, since all of these may be lost |
    | `answers.json` with the `install` mark, no `state.json` | goes on with the first install that did not finish; an installer older than the mark's release is refused; `host_checks` must refuse a site already in use, *(Proposed, #3681)* unless the product can tell that it is this very install's |
    | `state.json` and `answers.json`, the installer's release | a repair |
    | the same, another release | refused, a newer installer naming `parishkit-PRODUCT-update --now --to` and its tag, *(Proposed, #3659)* then itself, to be run again after the update, since a run that stopped may have left the update timer off; an older one naming the installed release's installer |
    | `state.json`, no `answers.json` | refused, *Decided (2026-12-22, #3216)*: the site was moved to the updater by hand (P-12), or the file was lost; the updater keeps looking after the site |
    | a failed `changing` record beside `state.json` | refused, naming the updater's `--resume` and `--record-running` |
    | another `changing` record, or a `handoff` record, beside `state.json` | refused, naming `parishkit-PRODUCT-update --now --to` and the installed release's tag, which settles the record and installs nothing newer |
    | either record and no `state.json` | refused: `state.json` was lost, and the updater can settle nothing without it |
    | no `state.json` and no mark, but `answers.json`, the updater's program, one of its two units, its status file, its copy of the policy or the product's `notice.json` | refused: `state.json` was lost. With the mark these say nothing, since a first install puts them there before `state.json` |
    | a `state.json`, or a mark that is read, naming no release of the product's | refused: it cannot be compared |
    | a `state.json`, `answers.json` or `changing` that is damaged, or that users other than root may change; a mark that is read, without its fields | refused, never read as missing |

  - **A repair and the timer.** *Decided (2026-12-22, #3216):* a repair
    turns the update timer back on if a person turned it off, and says so.
    Updates are turned off in the update settings instead
    ([Timer and policy](#timer-and-policy)).
  - *Test:* each row, on a fake host, with its message, its status and
    nothing changed. An equal answer goes on and changes nothing, and
    another is refused.
- **HT-R-014 Nothing is reset.** No run of the installer or the updater
  deletes or regenerates a product's data, keys, keyrings or identity
  (Stewardship's deployment UUID, emailed Family codes and links; Sync's
  keyring). There is no flag that does; removing an installation is a
  documented manual procedure in each product's guide.
  - *(Proposed, #3659)* The installer makes the install ID once, saves it
    before its first other change and gives it to every hook after that, for
    a product whose identity it is (Stewardship's deployment UUID). A run
    that goes on with an unfinished install, and a repair, use the one there.
  - *Test:* a re-run and a repair on a fake installed host leave every
    data, key and identity path untouched.
- **P-12, existing installs.** *Decided (2026-12-15, #3216):* the tools
  have no mode for taking over an installation made by hand. The one
  Stewardship installation made by hand moves to the updater by a
  one-off migration run by hand, and nothing for it is committed: no
  mode, no tests and no runbook text. *Proposed (reordered in #3640 to
  what the updater accepts as built):* its steps, in this order, each
  stopping the migration when it fails; the scripted upgrade stays the
  host's upgrade path until step 2, and its last run delivers a release
  that carries the updater (slice 6's or later,
  [Order of work](#order-of-work)):
  1. Verify that release's image with cosign (HT-R-017), extract its
     updater zipapp to a temporary directory and run
     `update --check-host` (HT-R-036) from there, so nothing is
     installed on a host that fails. Every platform check must pass.
  2. End the nightly scripted deploy for this host. From here no
     scripted upgrade runs against it, and once step 3's file is there
     one refuses ([HT-R-033](#host-state-and-locks)).
  3. Write the first `state.json` by hand
     (`/var/lib/parishkit-stewardship/state.json`, root's, mode 0600; the
     host half has made the directory, [Stewardship](#stewardship)),
     since steps 4 and 5 refuse without it. Its fields: `release`, the
     running release's tag; `project`, Compose's; `root` and `yaml`,
     P-13's runtime root and YAML path; and `install_id`, the deployment
     UUID. The file must end with a newline: one without is refused as
     cut short.
  4. Run `update --install-self` from step 1's copy
     ([HT-R-052](#updating-itself-first)). It installs the updater and its
     units ([HT-R-028](#timer-and-policy)) and does not enable the timer.
  5. Run `update --record-running` ([HT-R-033](#host-state-and-locks)).
     It proves which release runs and that the site serves as it, and
     adds that release's version and images to `state.json`.
  6. Write the policy file by hand, root's and writable by nobody else
     (P-9), into the directory the host half has made
     ([Stewardship](#stewardship)), as the deployment runbook's
     [steps](../../guides/stewardship-deployment-runbook.md#the-update-policy)
     say, with the Administrator's window and its time zone, deferral, and
     campaign hold (chosen, not defaulted, since the installation's
     campaign runs in January). Read it back with `update --check-host`,
     as HT-R-036 says. *(Proposed, #3214)* On a server that has the
     directory, the Administrator saves these choices on the portal's
     [Updates page](../stewardship/admin-portal/spec.md#updates) instead
     (P-9), and this step only reads them back.
  7. Enable the timer, within three days of step 4 or of the last
     `update --now` that worked, since the portal's alert for no
     successful check counts from there ([HT-R-031](#logging-and-status)).

  *Proposed:* what a person does if a step fails. No step stops or changes
  the site. Put right what the step names and run it again; if that cannot
  be done:
  - **Step 1:** nothing has changed, and the nightly deploy goes on.
  - **Steps 2 to 7, while the updater has begun no update:** go back to the
    nightly deploy. Turn the timer off if it is on; remove `state.json`, so
    that the host no longer counts as having the tools' state
    ([HT-R-033](#host-state-and-locks)) and the scripted upgrade runs
    again; remove the status file (`status/update-status.json` beside it),
    so that the portal raises no alert for checks that no longer come; and
    start the nightly deploy again. The updater and its units may stay,
    since nothing starts them. A later try begins at step 1.
  - **Once the updater has begun an update,** the migration is over, and
    the deployment runbook's
    [steps for a server with the updater](../../guides/stewardship-deployment-runbook.md#on-a-server-with-the-updater)
    apply.

  One part waits for what is not built:
  - **The schema comparison before the migration**
    ([#3591](https://github.com/epiphany40223/parishkit/issues/3591)).
    The updater's own updates make it, and a difference refuses them
    (HT-R-042), the first one included. But no step of the migration makes
    one yet: `--check-schema` needs `state.json`, which the migration has
    yet to write. Once it runs without that file, step 1 also runs
    `update --check-schema` (HT-R-042, read-only), given P-13's runtime
    root and YAML path. A difference stops the migration with nothing
    changed: the nightly deploy goes on, and the difference goes to the
    Administrator, whose remedy is a later release delivered by that
    deploy (HT-R-042), before the migration is run again.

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
    Only HT-R-042's comparison reads it. *As built (#3591):* an entry's
    fields are `release` (the tag), `kind`, `name`, `expected`, `live` and
    `issue` (a number). With an entry in another form, none is accepted.
    An older updater ignores the list. No release can carry one yet
    (HT-R-042, **Present state**).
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
  names it at each check, and the failure's own notice (HT-R-026) is
  not repeated each window. *(Proposed)* Home says nothing of it once that
  release or a newer one runs, though the mark stays, and says first what
  needs a person more: a site held for one (HT-R-031), checks that stopped,
  or a server that could not install updates when it last looked. So a
  check that finds no eligible release only because one is marked failed
  ends as one with nothing to install, never as a refusal. *(Proposed,
  [#3646](https://github.com/epiphany40223/parishkit/issues/3646))* That
  holds for the timer's run and for a `--now` that names no release alike
  (exit status 0), also when a release older than the failed one, but
  newer than the running one, is published: it is not installed. The log
  names the failed release, and the command that tries it again while it
  is still published; if it was withdrawn (P-5), the log says that it
  no longer is.
  *(Proposed, [#3835](https://github.com/epiphany40223/parishkit/issues/3835))*
  A release that ran and that a person then went back from carries the
  same mark, with the outcome `rolled back from` (HT-R-033), so that it is
  not installed again; but nothing failed, so the portal says that it was
  rolled back, and alerts nobody. The log's words, that the release is not
  installed by itself on this server, are true of both. A refusal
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
  *(Proposed, #3668)* One exception: a first install begun with a release
  may be finished with that release's installer even if it was withdrawn
  since, because once the data is prepared no other can
  ([Stewardship](#stewardship), another release's first install).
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
3. **`release.json`** is checked by its provenance bundle alone, with
   the pinned cosign against the exact release identity, before any
   field of it is used; the images it names are still verified on their
   own (step 4). The bundle binds the file's own sha256 to that
   identity, and `SHA256SUMS` would add nothing unless its own bundle
   were verified too, so the host does not read it; `SHA256SUMS` stays
   a release asset for people and other tools. *Decided (2026-12-20,
   [#3526](https://github.com/epiphany40223/parishkit/issues/3526)):*
   the updater's `--check` may skip `SHA256SUMS` and rely on the
   record's own signature. *(Proposed, #3526)* Every other run, the
   installer's too, reads the record the same way. See
   [Rejected approaches](#rejected-approaches).
4. **The images** are verified with cosign, then pulled and run by
   digest only (HT-R-017, below).
5. **The updater and Stewardship's host half** come out of that
   verified image ([HT-R-028](#timer-and-policy), P-11); a new updater
   is also checked against `release.json`'s sha256 and tried before it
   replaces the running one ([HT-R-049](#updating-itself-first)).
6. **The schema fingerprint** is checked as `release.json` is (step 3)
   ([HT-R-045](#the-schema-fingerprint)). *(Proposed, #3526: as step
   3 reads the record, by its provenance bundle alone, not against
   `SHA256SUMS`.)*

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
  | *(Proposed, #3653)* Saved answers (HT-R-012) | `/var/lib/parishkit-PRODUCT/answers.json` |
  | *(Proposed)* Status, which the portal mounts (HT-R-031) | `/var/lib/parishkit-PRODUCT/status/` |
  | Host configuration and the update policy | `/etc/parishkit-PRODUCT/` |
  | Locks | `/run/parishkit-PRODUCT-install.lock`, `.intent`, `/run/parishkit-PRODUCT-command.lock` |
  | Server-wide update lock (every product) | `/run/parishkit-server.lock` |
  | Logs | `/var/log/parishkit/PRODUCT-install.log`, `/var/log/parishkit/PRODUCT-update.log` |
  | *(Proposed)* Library: the pinned cosign | `/usr/local/lib/parishkit-PRODUCT/` |
  | *(Proposed)* The tools' working directories: downloads, cosign's `HOME` | `/run/parishkit-PRODUCT-install/` (installer), `/run/parishkit-PRODUCT-update/` (updater), each made fresh by each run and removed at its end; *(Proposed, #3685)* Stewardship's installer uses the updater's, since they share the calls that write there and their locks never let both run |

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
  seconds, then refuses, naming `fuser`. *(Proposed, #3656)* So does the
  installer, which then takes the product's two and holds all three to
  its end, also while a question waits: a timer run meanwhile is
  deferred, and `--now` refuses. A killed updater's lock holder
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
    cannot be looked into; the directory alone, which the host half
    makes on every host ([Stewardship](#stewardship)), does not count.
    On any other host the tools behave, and print, as they always did. A
    `handoff` record is no reason to refuse: its run stopped nothing
    (HT-R-051).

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
      it went from. The first rule stays open. *(Proposed,
      [#3835](https://github.com/epiphany40223/parishkit/issues/3835))*
      The mark of that target says that its update did not finish: the
      outcome `failed, then rolled back from`, the stage the change reached
      as its step, and the time it began, or now when the record's time is
      none or still to come. It also replaces a `rolled back from` mark of
      the same release, from before that update. No field or `format` is
      new: a portal from before takes both marks for a failure, as it
      always did.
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
  - **Without the internet.** *(Proposed,
    [#4023](https://github.com/epiphany40223/parishkit/issues/4023))* The
    updater's `--resume` needs the internet: it reads the published releases
    and verifies the image again (HT-R-017). For a site that is down while
    the connection is bad, the way on is the scripted upgrade with
    `STEWARDSHIP_BESIDE_UPDATER=1` and `STEWARDSHIP_WITHOUT_INTERNET=1`, and
    the way back is the scripted rollback with
    `STEWARDSHIP_WITHOUT_INTERNET=1`
    ([Stewardship's operations spec](../stewardship/operations/spec.md)).
    Both start only images that are on the host by their digest, which the
    updater verified before the change began. `--record-running` follows once
    the connection is back. Run without it, it settles a change cut short
    (HT-R-046), then ends refused, since it can't name the release.
    *Rejected:* a `--resume` that trusts an earlier verification, which would
    have to be kept on the host, bound to the release and the image, and
    checked by a second path through the engine.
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
    *(Proposed, [#3828](https://github.com/epiphany40223/parishkit/issues/3828))*
    The updater's own run of the clean-up, its step `prune`, is none of
    these: the core holds the locks, so the script takes none and reads
    no record, or it would wait for the run that started it and every
    update would be refused. It knows such a run by two things together:
    - `PARISHKIT_UPDATE_RUN_ID`, the run's ID, not empty, which the core
      gives it as it gives it to the host half
      ([HT-R-047](#the-host-half-under-the-updater)), under the same check
      of every call. Of the core's calls only these two have a variable;
    - the process that started it has the server-wide and the deployment
      lock files open, as the core's lock holder does. So the variable
      alone, left in a person's shell, spares a run no lock. A run that
      has the variable but not this says so before it takes the locks.

    In such a run nothing but the lock holder keeps the locks, and it
    waits only for its own process group (R-LCK-8). So the script runs
    each Docker call with `timeout --foreground`, which keeps the call in
    that group: a script killed alone leaves the locks held until its call
    ends, and the core's TERM and KILL to the group reach the call too.
    HT-R-047 rejects that option for the host half, for reasons that do not
    hold here: a plugin does the work of none of these calls (the build
    cache is kept), and the script has no clean-up that a TERM must spare.
    Docker itself may still finish the one removal it was asked for. A
    person's run is as before.

    The script is the running release's, and the updater may be another
    release's (after a self-update, or put in place by hand), so neither
    sign may change. An updater or a clean-up script from before #3828
    knows no such variable: with either, an update is refused at `prune`,
    with nothing stopped. So a server's first update by the updater needs
    both from a release with it, which the scripted upgrade installs.
    *Test:* the real script, and every other script and shell line the
    core starts, run as the core starts them while it holds the locks;
    the clean-up's calls run in its holder's process group, and a
    person's do not.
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
    removes a failed record only once the product's `serving` hook
    passes (and later HT-R-027's HTTPS check too: *Proposed, #3661*,
    below), and logs each change; it changes nothing else. *(Proposed, #3656)*
    The installer's repair (HT-R-013) does not record: while another
    image runs than `state.json` names, it refuses, naming
    `--record-running`. With nothing running it goes on.
    *(Proposed, #3577, as built):*
    - It is given alone, and refuses a host without `state.json`: the
      first one stays [P-12](#re-runs)'s step by hand until `--root` and
      `--yaml` come with the installer's slice.
    - It names the running image's release from the image itself (its
      version) and that release's verified record, which must name the
      image, then checks the image as HT-R-017 does. So a release the
      backstop could not name is recorded too.
    - It records nothing until the product's `serving` hook says the site
      serves as that release, with a failed record or without one; then
      a failed record is removed.
      Stewardship's checks every service of its image (`web`, `worker`,
      `mail-dispatch`, the scheduler): their images and health, the
      scheduler's debug setting and sources, and, after a failed change
      whose migrations began, that release's upgrade check. Without the
      hook it records the release only where no failed record is; behind
      one it records nothing and keeps the record.
    - *(Proposed, [#3661](https://github.com/epiphany40223/parishkit/issues/3661))*
      Then it makes HT-R-027's HTTPS check, if the product has a `page`
      hook. In this first version a site that does not pass, or a `page`
      hook that fails, is one warning in the log, and the release is
      recorded and a failed record removed all the same: this is a way
      out of a held site. The check is to be required here later, once a
      real switch and a real update have passed it. A signal during the
      check ends the run with nothing recorded. A call that could not be
      stopped makes the exit status 1, though the release is recorded.
    - *(Proposed, [#3608](https://github.com/epiphany40223/parishkit/issues/3608),
      as built)* It adds no `updater` to `state.json` (one already there
      is kept): it puts no updater in place, and every tool tells the
      installed updater from its own file
      ([HT-R-051](#updating-itself-first)). It sends no notice.
      *(Proposed, #3635)* One that first clears a hand-off record left by
      a run cut short names the installed updater there, as any run that
      clears one does (HT-R-051's **Cut short**).
    - The failed mark is cleared, as on success (HT-R-032).
    - *(Proposed, [#3832](https://github.com/epiphany40223/parishkit/issues/3832))*
      It starts nothing. A product may have it name what does not run, but
      never give a command that starts it
      ([Stewardship's](#the-host-half-under-the-updater), "The way back of
      a change that only stopped services").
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
    verified running release, refuses an unverified one, keeps a failed
    record while the site does not serve as that release, and, while the
    HTTPS check fails, warns and records all the same *(Proposed, #3661;
    to be required later)*; an installer re-run with a newer release is
    refused, naming `update --now`.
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
        of it. *Decided (2026-12-21, #3623):* Administrators get one
        message when a change was cut short and the next timer run cannot
        make its own tools ready before it undoes the change: that is a
        failed try like the rest, with the same cause, naming the change's
        release, and a message that says a change is still to be undone.
        *(Proposed, #3623)* So is a timer run that cannot remove the record
        after.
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
    that far, keeps what the record says. *(Proposed, #3591)* A difference
    found before a resume's change is logged and never refuses it: the
    database may be between two releases. Under P-11's coarse hook the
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
    - *(Proposed,
      [#3664](https://github.com/epiphany40223/parishkit/issues/3664))*
      **Only the last checks again.** When all that failed is the change's
      last checks, `--resume` makes those alone again and, if they pass,
      starts what waited for them and records the release, with nothing
      stopped: no busy check, barrier, prune, pull or backup, and of the
      schema comparisons only the last (HT-R-043). The
      product's `recheck` decides, by proof and not by the record's word
      ([Stewardship's](#stewardship)); it is asked only for the very image
      the record went to, by an updater with none newer to hand over to.
      - Any doubt, or a product without `recheck`, runs the resume in
        full, logged with why. So does `--resume --to TAG`, also with the
        record's own target: a person's way to the whole upgrade when the
        checks keep failing.
      - Checks that fail again refuse the run: nothing was changed, the
        record stays failed, and `--resume` may be tried again.
      - A run cut short at any point leaves the record as it was, so
        `--resume` takes it.
      - A change whose release `state.json` already names is over, however
        its record is marked: its run, a resume or not, passed every check,
        and was cut short before it removed the record, or could not. The
        next run, the timer's too, removes the record and goes on as if
        there were none. `--record-running` first sees that the site
        serves, as always.
    - Until the hand-off ([#3584](https://github.com/epiphany40223/parishkit/issues/3584)),
      a target that needs a newer updater is refused before anything
      stops. Stewardship's needs one when its host half speaks a
      contract this updater does not know.
    - Stewardship's preflight leaves out the running release's upgrade
      check once `migrations` began, since the database is no longer
      the running release's.
  - *(Proposed, #3214)* **Going back by itself** (P-7) changes none of the
    record's fields: the record goes once the replaced release serves. A run
    cut short while it goes back, by a signal or a lost power, leaves the
    record of a failed change, which is marked failed at once or by the next
    run. It is never taken for undone, since the release did fail.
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
  refusal with a notice, before anything stops, that gives the need and
  the free space in GiB. So the disk peak during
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
  asks its database's container, with the image's own query.
  - **When it cannot tell.** *Decided (2026-12-21,
    [#3622](https://github.com/epiphany40223/parishkit/issues/3622),
    the Administrator's answer 3):* stage 2's cheap check logs it and
    goes on, as built ([A run](#a-run), #3616); before the barrier, no
    answer means no update that firing; it tries again 15 minutes later,
    and if it still cannot tell a day later, the Administrator gets an
    alert. *(Proposed, #3628, the details):* the next firing tries
    again within the window. No answer from either of stage 4's checks
    (a failure, an overrun or no list of reasons) ends the firing
    deferred at `busy`, with nothing changed (behind the barrier,
    `barrier_off` first), as a busy site does, its log saying that
    whether the site is busy cannot be told, not that it is busy. The
    status file says since when (HT-R-031's **A stuck update**), and
    the portal alerts once a check at the next update time, at least 20
    hours after the first, still has no answer. It is never counted as
    a night put off because the site was busy. The cheap check's
    failure alone neither starts nor ends that time; a `busy` that
    answers, at any stage, ends it, as does a run that shows nothing
    stuck (**A stuck update**).
  - **Put off night after night.** *Decided (2026-12-21, #3622, the
    Administrator's answer 2, "a"):* after three nights in a row put off
    because the site was busy, the server tells the Administrator, by an
    alert and on Home; it does not hold back other work to force the
    update in. *(Proposed, #3628)* How the nights are counted is
    HT-R-031's **A stuck update**.
  - **Work that ends behind the barrier.** *Decided (2027-01-01,
    [#2226](https://github.com/epiphany40223/parishkit/issues/2226)), for
    Sync:* a product may instead let its running work end behind the
    barrier, in `quiesce`, within a limit that it declares; its `busy` then
    names only work that cannot be stopped. [Sync](#sync) does. Such a
    product's `busy` still fails, or gives no answer, when the product
    cannot say what runs, and never answers "busy" for that: the firing is
    put off all the same, but as **When it cannot tell** says, so that the
    portal alerts after a day and it is no night put off because the site
    was busy.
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
  - **A product whose work ends behind the barrier** (HT-R-022; *Decided
    2027-01-01, #2226, for Sync*) is asked the same twice, but work in
    flight that can be stopped is no reason then. `quiesce` waits for it to
    end, and the update goes on at once when it has. At the limit the product
    ends what still runs, and the update goes on too.
    - **The limit** of `quiesce` in the module's `limits` covers that wait,
      the end of what still runs and the stop of the writers. Each held call
      in it gets only what is left.
    - **When `quiesce` fails,** the run ends abandoned, not deferred:
      `barrier_off` lets work start again, the release stays, and the timer
      tries again in its next turn, not 15 minutes later
      ([Timer and policy](#timer-and-policy), A turn). As for
      any hook, a call that could not be stopped leaves the site held for a
      person instead, and in a resume the failed record stays and
      `barrier_off` is not called (HT-R-046).
    - **The change may come after the window.** The timer's last look is
      before the barrier, so neither the window's end nor a hold set during
      the wait stops the run: the change may begin later than that look by as
      much as the limit, and the backup's time.
    - **The locks are held throughout,** the server-wide one and the
      product's own. So the product's host commands refuse meanwhile. On
      that server another product's timer run is put off to its next firing,
      and a run of it by hand is refused.
    - **The portal keeps serving** during the wait (HT-R-024), and says why
      nothing new starts.
  - *Test:* in a product that defers, work that starts between the first
    check and the barrier is found by the second check, and the run is
    deferred with the product running as before.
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
  download rules. Each product's `page` hook names the address,
  `https://NAME/PATH`, with a port if not 443
  ([Product modules](#product-modules)).
  *(Proposed, [#3661](https://github.com/epiphany40223/parishkit/issues/3661),
  as built):*
  - Only HTTP 200 is an answer. A redirect is not followed and is not
    one; nor is a 503, which a maintenance page is too.
  - Each try takes at most 20 seconds. After a failed one the check waits,
    then tries again, but starts no try after its limit. Curl's own
    `--retry` is not used: it obeys a maintenance page's `Retry-After`.
    The caller gives the limit, the wait and what to say before each
    wait. In an update and in `--record-running` they are 60 seconds and
    5 seconds, and each failed try that another follows is logged.
    *(Proposed, [#3676](https://github.com/epiphany40223/parishkit/issues/3676))*
    In an install they are 5 minutes and 10 seconds, since a new site's
    first certificate can take minutes. The run says first what it asks for
    and for how long at most, then why it still waits, at the first failed
    try and about once a minute after it, not at each try.
  - A failure says why (the HTTP code, no connection, no answer in time,
    or the certificate or the secure connection), with curl's own words,
    the number of tries and the time they took.
  - In an update the core makes the check after `start` and before
    `health`; a failure is `failed`, at the step `page`. A product whose
    `change` covers `health` makes the check there, and the core does not
    repeat it. A module that gives `health` without `page` is refused as
    defective (HT-R-039).
  - `--record-running` only warns for now (HT-R-033).
  - *(Proposed, #3676)* The installer makes the check after `health`, on a
    first install and on a repair, so that a product that is down costs no
    minutes of waiting. It only asks: it never restarts the web server,
    whose every start may be another failed try against the certificate
    authority's limit. A page that does not answer stops the run before
    `state.json`, with the failure's own words. For a certificate it then
    says to wait ten minutes, with the module's advice, if it gives any
    (`page_advice`: the DNS name and port 80, say); for any other failure,
    to run the installer again and to report it if it repeats. A later run
    asks again. A signal ends the wait at once. An address that is not a
    page by a public name is a fault of the installer.
  - *Test:* the whole curl call; each failure in its own words; the tries,
    the waits and their limit; a signal during a wait; the check's place
    in an update, and none where `change` covers `health`;
    `--record-running` warns and still records. *(Proposed, #3676)* In an
    install: the check's place, and none after a failed `health`; its
    limit and how often it speaks; what it says to do for a certificate and
    for another failure; a signal during the wait and a page that does not
    answer leave `state.json` as it was, and the next run finishes.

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
  files, its release-record image fields); it
  never re-implements a stage.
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
  - **A hook's own advice.**
    *(Proposed, [#3686](https://github.com/epiphany40223/parishkit/issues/3686))*
    After the reason of an installer's hook the core says "Put that right.
    Then run the installer again." A failure for which that is wrong or not
    enough (ask for help, wait, restore first) carries its own advice, and
    the core then says that alone, also in the ending of a run that changed
    the server. A reason in the list of `host_checks` or `health` may carry
    its own too. It is then said beside that reason, and one line after the
    whole list, "Do only what this list says.", takes the place of the
    core's. Failures of the updater's hooks carry none.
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
      window (P-6); *(Proposed, #3628)* one put off at `busy` that lasts
      is told by the product's portal, not by a notice of the updater's
      for a stuck update as such (a failing `busy` is notified as
      HT-R-031's **Busy** says): three nights in a row with the site
      busy, or a day with no answer from `busy` (HT-R-022, HT-R-031's
      **A stuck update**);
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
    healthy; anything else counts as no answer, which is a reason
    (`busy`'s puts the firing off as busy does, but is told apart from
    it, *Proposed, #3628*, HT-R-022's **When it cannot tell**).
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

*(Proposed, [#3656](https://github.com/epiphany40223/parishkit/issues/3656),
the order.)* The images come after the container runtime that pulls them,
and the timer after `state.json`, without which a timer run is refused.
Steps 1 to 5 are in `parishkit.hosttools.install`, and steps 6 to 15
([#3659](https://github.com/epiphany40223/parishkit/issues/3659)) in
`parishkit.hosttools.install_steps`. *(Proposed,
[#3685](https://github.com/epiphany40223/parishkit/issues/3685))*
Stewardship's installer runs it ([Stewardship](#stewardship)).

1. **Start:** the arguments are read (Options, below), and the
   installer's own file is proved: only root can change it or a directory
   above it, and no link leads to it, since root starts it again as a lock
   holder. Then the install log is opened (HT-R-030).
2. **Check:** HT-R-001 to HT-R-005, the clock and the other-product
   check, where `--check-host` stops (HT-R-036).
3. **Lock and read:** the locks (HT-R-018), *(Proposed, #3659)* the install
   log rotated if it is full (HT-R-030), then the state directory's records,
   once the directory is proved root's alone.
4. **Decide** what is on the server (HT-R-013), on a repair with
   `running_release`; then `host_checks`.
5. **Ask:** the core asks the `questions`, checks the answers, shows the
   summary, the product's own if its hook gives one, and confirms
   (HT-R-010 to HT-R-012). *(Proposed, #3659)* Then it checks that its path
   still holds the file it was started from, held open since step 1, and
   refuses if not, since each held call starts whatever is there.
6. **Save** the answers, a first install's with the mark that it has begun
   (below): the first change.
7. **Packages:** the core installs the module's packages and `tzdata`
   (P-6) and opens the firewall (P-20); then `runtime`. *(Proposed, #3659)*
   Then each program the module needs must be there and answer. The
   accounts and directories (HT-R-018) are `setup`'s, not the core's: they
   are the product's own.
8. **Fetch:** cosign is had, and this installer's own release verified: its
   record, then its image (HT-R-017). *(Proposed, #3659)* A record that names
   no updater, or not every image the product pairs, is refused. Then `fetch`
   pulls each image the record names by its digest and takes the updater,
   and whatever its later hooks need, out of the verified image, and the
   updater must have the sha256 the record gives. Nothing of a release is
   used before this step.
9. **Set up:** `setup`, whose fields for `state.json` the core keeps. It may
   give none of the core's own.
10. **Start:** `first_start`.
11. **Verify:** `health`: any reason stops the run. *(Proposed, #3676)* Then
    the HTTPS check (HT-R-027) of the address that `page` names, which stops
    the run too. *(Proposed, #3659)* The installer does not make the check
    that follows yet, and the log says so: *(Proposed)* on a first install,
    the database compared with the release's fingerprint as after an update
    ([#3591](https://github.com/epiphany40223/parishkit/issues/3591),
    [HT-R-043](#checks-before-and-after-a-change)). A difference stops
    the install before `state.json`, naming the differences, with the
    release before its first-use setup (it has served no one and sent
    nothing); a re-run repeats the install and compares again.
12. **The updater** and its units, from the verified image (HT-R-028).
    *(Proposed, #3659)* An updater newer than the release stays, with its
    own units ([Never older](#updating-itself-first)), and `state.json` then
    names it. The very same one is not written again. systemd is always told
    to read the units again, since an earlier run may have stopped before it
    was.
13. **Record:** the core writes `state.json`, with its `updater`
    ([HT-R-051](#updating-itself-first)). From here the product is
    installed. Then it takes the mark out of the answers.
14. **Timer:** the update timer is turned on, by a repair too, which says
    so if it was off (HT-R-013).
15. **Hand over:** `handoff`'s lines are printed. *(Proposed, #3659)* Its
    failure is only logged, and the run says to see the install guide.

What holds for the whole sequence *(Proposed, #3656)*:

- **A run that stopped.** Steps 6 to 15 are each safe to repeat, so the
  next run goes through them all again, and nothing records how far the
  last one got. *(Proposed, #3659)* A file that was given is not kept
  before `setup` has placed it. So the ending of a run stopped earlier says
  to keep the file and to give it again, and step 6 lists its question in
  `answers.json` (`unplaced`) until `setup` has returned. The next run asks
  a listed question as if no file were in place, and refuses `--yes` without
  one: a repair never goes on with the old file unnoticed. To keep that one,
  a copy of it is given.
- *(Proposed, #3659)* **The endings.** Before step 6's write every ending
  says that nothing was changed, and after it none does. It then says which
  step stopped, by number and name, why, whether the installation or the
  repair is unfinished or the product is installed all the same (from
  `state.json` on), and what to do: put the cause right and run the
  installer again, or, when nobody on the server can put it right, to
  report it; *(Proposed, #3686)* or only what the hook's own advice says
  ([HT-R-035](#the-engine-and-its-hooks)). Before step 6 the run says once
  that it can show nothing new for minutes. A signal stops the call that runs. If that was a package
  install, the ending also says how to finish the package manager's work;
  not for an update of apt's lists, which runs no `dpkg`. *(Proposed, #3685)*
  After the first change the ending names the install log.
- *(Proposed, #3659)* **Held calls.** Every package, firewall and product
  call that changes the server runs under a lock holder, which keeps the
  deployment and server-wide locks if the run is killed, and never the
  intent lock, as the updater's does (HT-R-018). The holder accepts only
  the package layer's exact changes, installing no package but the module's,
  those it names as from its own source, and `tzdata`, and the calls that
  the module's own check accepts. The calls of systemd in steps 12 and 14
  are not held, as the updater's are not.
- **The mark** is the field `install` of `answers.json`, with the install
  ID (`id`), the `release` it installs and *(Proposed, #3659)* the release
  that `began` it. The install ID is made once, a UUID, and becomes
  `state.json`'s `install_id`. A newer installer that goes on with an
  unfinished install writes its own `release` before its first other
  change, and keeps the other two. Only a first install writes the mark: a
  repair never does, and its step 6 takes out one it finds. With no
  `state.json` it says that a first install did not finish. Beside
  `state.json` it says nothing: its removal was cut short. Were
  `state.json` lost before a repair took it out, only `host_checks` could
  tell that the site is in use (HT-R-013). *(Proposed, #3681)* Stewardship's
  then goes on if the site is that install's own
  ([Stewardship](#stewardship)): the run writes `state.json` again, but
  `setup` refuses if an update has changed the site's release since. Saved
  answers with neither are of a server whose `state.json` was lost.
- *(Proposed, #3659)* **A newer installer** may go on with an unfinished
  install, but not every product can: Stewardship's provisioning records the
  image that it ran with. So every hook is given both releases, the one that
  began the install and the installer's own, and a product that cannot go on
  refuses in `host_checks`, before anything is changed, naming the installer
  to run instead.
- **Options.** `--check-host` alone; `--yes`, to ask nothing; `--answers
  FILE` (HT-R-012); `-h` or `--help` alone. None names a release: an
  installer installs its own.
- **Exit status.** 0 for done, or every check passed; 1 for refused or
  stopped with nothing changed, which the run says; 2 for stopped after
  the first change; 64 for a usage mistake, as the updater's
  ([A run](#a-run)); 128 plus the signal when a signal ends it.
- *Test:* on a fake host with a made-up product, no hook is called before
  the locks are held and no question asked before every check has passed;
  every ending before step 6 leaves all but the log and the lock files as
  it was; an installer whose file others may change does not run; an answer
  that takes longer than a hook's limit is still checked. *(Proposed,
  #3659)* A first install and a repair stopped at each step by a failure, by
  a signal and by being killed, and a first install killed at each file
  operation and before and after each program, are finished by the next run,
  which leaves the same files as a run that was never stopped, but for the
  temporary file that a cut-short write can leave; every ending after the
  first change names its step and what to do; a failed signature, image or
  updater stops before `setup`; the holder refuses any other call; a file
  given to a repair that stopped before `setup` is asked for again, and
  `--yes` without it is refused.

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
   named refuses the run, logged and *(Proposed, #3623)* notified once
   while it repeats ([HT-R-031](#logging-and-status)'s **The engine's
   own checks**).
2. **Decide:** nothing to do, refused (a manual prerequisite not yet
   supplied, P-16, or `preflight`), deferred (outside the window,
   held, or a first, cheap `busy` that spares a busy site stage 3's
   work) or go. An updater that will hand the run over (stage 3) makes
   only the timing decisions and the cheap `busy` here; the rest are the
   new updater's ([HT-R-048](#updating-itself-first)). *Decided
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
   (HT-R-023): stage 3 can take an hour. *Decided (2026-12-21,
   [#3616](https://github.com/epiphany40223/parishkit/issues/3616)):* a cheap
   `busy` that fails or gives no answer does not defer: it is logged,
   naming why, and the run goes on, since stage 4's checks put the
   firing off at no answer before anything stops (HT-R-022's **When it
   cannot tell**, which also says what the status file counts of it,
   #3628). A product's `busy`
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
   *Decided (2026-12-21, #3616):* the cheap `busy`'s own failure is only
   logged. *(Proposed, #3619)* It ends nothing; when stage 4's first
   `busy` fails too, that deferral names a cause of `busy`'s
   (HT-R-031's **Busy**). A call
   that could not be stopped, or a signal, still ends the run
   ([R-PROC-19](../sync/host-tooling/spec.md#process-and-signal-safety)).
   *(Proposed, #3574)* A `preflight` refusal is notified once while it
   repeats, as HT-R-020's is: it is a condition a person must put right,
   and since it uses no turn the timer meets it at every firing in the
   window.
3. **Prepare, with the site up:** the core takes the locks (a run
   handed over already holds them), reads any
   unfinished change ([HT-R-046](#host-state-and-locks)), compares
   `state.json` with `running_release` (HT-R-033), runs `prune` and
   checks the disk
   against `disk_needs` (HT-R-020), verifies and pulls the `images`
   (only the product's image, in an updater that will hand over),
   and, when the target's updater is newer than the one running,
   updates itself and hands the run over to it, the locks still held
   ([HT-R-048](#updating-itself-first)): the new updater starts the run
   again at stage 1, and does the rest of it. Then the core
   verifies the running and target releases' schema fingerprints,
   compares the database with the running release's
   ([HT-R-042](#checks-before-and-after-a-change)), and checks each
   prerequisite's answer again
   ([Manual prerequisites](#manual-prerequisites)).
   *Decided (2026-12-21, #3619):* a failure of any hook of this stage,
   as with stage 2's `preflight`, leaves the site as it was and meets the
   timer again at every firing, so it is notified once while the same
   failure repeats, and again when it changes
   ([HT-R-031](#logging-and-status)'s **The refusal notified**).
   *(Proposed, #3623)* So is a failure of the core's own checks of this
   stage (**The engine's own checks** there).
4. **Gate and barrier** ([HT-R-022, HT-R-023](#maintenance-barrier)):
   the window again (a timer run now past its end is deferred to the
   next window, since stage 3 can take an hour),
   `busy`, the `changing` record (HT-R-046), `barrier_on`, `busy` again
   (busy: `barrier_off`, deferred), then `quiesce`.
5. **Pre-change copy** (HT-R-025): `backup`.
6. **Change:** `change`; a `during` prerequisite pauses the run at the
   stage it declares. Then the comparison with the target release's
   fingerprint ([HT-R-043](#checks-before-and-after-a-change)); while
   that is only reported, it comes after stage 9 instead (HT-R-043,
   **Present state**).
7. **Start and verify:** `start`, the HTTPS check (HT-R-027) of the
   address `page` names, `health`'s own checks, then `resume`.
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
   then ends the run.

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
*Decided (2026-12-31, #3591):* `--now`, with `--to` or without, may take
`--despite-schema`
([HT-R-042](#checks-before-and-after-a-change)); nothing else may. A
hand-off's record keeps it with the run's other arguments, so a later
updater must go on taking it. Then each of the
product's own modes (`--check`, `--check-host` and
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
| No backup in the way of the offline work | [P-6](#timer-and-policy) | nothing: *Decided (2026-12-21, [#3622](https://github.com/epiphany40223/parishkit/issues/3622)),* the core tests no lock of the product's | the product's own host half (Stewardship: **Backups during a change**, in [its module](#stewardship)) | the host half abandons, before anything changed |
| Not busy, checked twice | [HT-R-022, HT-R-023](#maintenance-barrier) | the two checks, the barrier's undo and the deferral; before them, stage 2's cheap check ([A run](#a-run), #3616); the count of nights put off and of a check with no answer (HT-R-031's **A stuck update**, #3628) | `busy`, `barrier_on`, `barrier_off` | deferred |
| The database as the running release left it | HT-R-042 | the fingerprints, the comparison, the named differences, the accepted differences, the refusal | `schema_read`: reads the live schema | refused |
| The database as the new release should leave it | HT-R-043 | the same comparison, before any background service starts | `schema_read` | failed |
| Health through HTTPS | [HT-R-027](#snapshots-and-rollback) | all of it | `page`: the address; `health`: its own checks | failed |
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
- **HT-R-041 The internet link before anything stops.** *Retired
  (Administrator decision, 2026-12-27,
  [#3214](https://github.com/epiphany40223/parishkit/issues/3214); it
  replaces the link check decided on 2026-12-16).* No product's updater tests the
  internet link, and there is no hook for it.
  - *Why:* a bad link never takes a running site down; it only delays the
    update. Everything the change needs is downloaded and verified in
    stage 3, with nothing stopped, and under the updater the host half
    pulls nothing. (HT-R-043's comparison, while it only reports,
    downloads its fingerprint again once the update is done.) The one
    large transfer after stage 3 is Stewardship's off-site copy of the
    pre-upgrade backup. It ends before `web` stops; when it fails, or
    meets the 45 minutes it shares with the backup (HT-R-047, **One limit
    for the copy**), the run is abandoned: the background services start
    again on the release that ran.
  - *A site already down:* when a failed change has left the site down,
    each way out that a person takes needs the link: `--resume` and
    Stewardship's scripted rollback, each of which makes a new backup with its
    off-site copy. A bad link then keeps the site down longer. (Its updater's
    going back by itself, P-7, does not wait for that copy: `rollback`,
    **Without the copy**.) The check would not have helped: it could only have put the
    resume off. The scripts alone can do without the link, when a person says
    so ([HT-R-033](#host-state-and-locks), **Without the internet**).
  - *What stays:* on a night when the copy fails, the background services,
    mail among them, pause for up to about 45 minutes plus the time to stop
    and start them, and the night's turn is used. A check could avoid that
    only for a link already bad when it ran. It would also defer, which is
    no trouble to the portal, so a link that stays bad would hold updates
    back unsaid; an abandoned update alerts once a later day's check could
    not install either.
  - *A slow or metered line:* the image downloads and the off-site copy
    have no rate limit, so they compete with the site's visitors, and a
    download that fails uses no turn, so it is tried again every quarter
    hour in the window.
- **HT-R-042 The database as the running release left it.** *Decided
  (2026-12-16, #3216, gap 1):* in stage 3, with the site up and before
  anything stops, the core compares the live database, read-only, with
  the running release's [schema fingerprint](#the-schema-fingerprint),
  and refuses, naming the differences. *Proposed (the details):*
  - **Present state, for Stewardship**
    ([#3591](https://github.com/epiphany40223/parishkit/issues/3591)):
    **a difference refuses the update,** since three updates of a real
    server, six comparisons, showed no false one. **A comparison that could
    not be made refuses nothing.** HT-R-043's comparison is still only
    logged. In detail:
    - The release's image reads, and the updater compares, since the
      expected fingerprint is the updater's to download and verify. The
      comparison is the image command's own (`parishkit.schema_fingerprint`),
      the one module of the application that the updater carries.
    - The log names the first 50 differences, a line each, with both
      digests, and says how many more there are. The refusal comes after
      them. It says how many differ, that the site runs as before, and the
      command of **Despite a difference**, below. It also says what to do: a
      change that somebody at the site made by hand is theirs to undo, since
      no release will accept it, and a guide's step left half done is to be
      finished. Only what nobody made is reported. The status file keeps the
      message too, so it names the log, not the lines above it.
    - `--check` makes no comparison, and says so, naming `--check-schema`.
    - A `--resume` is never refused (HT-R-046), also when the change it was
      to go on with is undone and it becomes an ordinary update. Any other
      run after an update cut short compares as usual: that change was
      undone only on proof that it had not begun, so the database is still
      the running release's. Where it had begun, or may have, its record
      holds the site before anything is compared.
    - The engine calls `notify` once while a timer's refusal repeats, with
      the cause `schema`. For Stewardship that sends nothing from the host,
      as for every refusal that leaves the site as it was. The site's own
      portal tells its Administrators, from the status file, if updates
      cannot be installed for a day. Home and that alert have no words of
      their own for a database that differs yet.
    - The updater reads accepted differences from the target's record. **No
      release can list one yet:** `tools/ci/release_record.py` writes none
      and refuses a record with any, until the release workflow can prove
      an entry as below. A list in a form the updater does not know accepts
      nothing, and the log says so.
    - A comparison that cannot be made is logged as "not compared: …", with
      the reason, and the update goes on: a release below the floor
      (Stewardship's is 1.53.0), an image without the command, a reading
      that fails or is stopped, a fingerprint that is missing or not
      verified for that release (**No fingerprint**, below), or triggers
      found switched off ([The schema fingerprint](#the-schema-fingerprint)
      says why). Before the change, a signal still ends the run, and so does
      a call that could not be stopped, since it may still act.
    - A comparison's time is bounded: the image stops its own reading after
      120 seconds, and all of `schema_read` ends within its hook's 300;
      each of the fingerprint's two downloads has 60 seconds, and cosign
      60. So one takes at most about 8 minutes, and normally some seconds.
      The fingerprint is downloaded again for each comparison and kept
      nowhere.
  - **Who reads.** *(The plan; **Present state** says what is built.)*
    `schema_read` runs from a one-off of the running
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
  - **Despite a difference.** *Decided (2026-12-31, #3591),* narrowing
    P-21's "never a safety check" for this comparison alone: a false
    difference must never cut a site off from an urgent repair, and a newer
    release that accepts it takes time. So a person at the server may run
    `parishkit-PRODUCT-update --now --despite-schema` (with `--to TAG` or
    without). That one run makes the comparison, names each difference and
    goes on, saying why. The refusal's own last words are this command,
    always with the refused release's tag: the timer passes over releases
    too young for it, which `--now` alone would install. The timer never
    uses it, nothing remembers it, and the check after the change is made
    all the same.
  - **Accepted differences.** No option skips the comparison: every run
    makes it, `update --now` included (P-21), and `--despite-schema`
    only has one run go on after it. The target release's verified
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
    difference that nobody at the site made is a newer release, published
    through the usual review, never an edit of the production database to
    match. *(Proposed, #3591)* A change that somebody at the site made is
    undone there instead, exactly that and nothing else. Each entry is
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
    *As built for Stewardship (#3591):* it compares with the running
    release alone, the one `state.json` names, whose verified record must
    name the image `web` runs; without `state.json` it refuses. It takes
    the product's two locks and not the server's, since it installs
    nothing; it never starts a stopped Docker; and it writes only its log
    and, where missing, the updater's own cosign, as `--check` does. Exit
    status 0 says that the two match, 3 that they differ (the image
    command's own), and 1 that they were not compared, with the reason.
    A difference is to be reported on the public issue page, without any
    name that a person at the parish made; while a `changing` record is
    there, that update is to be finished first instead.
  - **No fingerprint.** A running release older than the product's
    first fingerprinted release (a floor each release of the tools
    carries) skips this check, logged with the reason. *Decided
    (2026-12-31, #3591):* a comparison that could not be made refuses
    nothing. So a later release whose fingerprint is missing, cannot be
    downloaded or is not verified is logged as not compared, and does not
    refuse either: a download must not cut a server off from its updates.
    A deleted asset can therefore switch the check off for that release,
    which the log shows at each update.
  - *Why:* nothing compared the whole schema before a change (the
    [duty table](#stewardship) says what is read today), so a database
    changed by hand, or left by a migration that half-failed, would be
    migrated as if it were as expected.
  - *Test:* a live schema with an extra, a missing and a changed object
    is refused with all three named and nothing stopped; an equal one
    goes on; an entry matching one difference exactly accepts that one
    only, and one with another digest, another release or a `null` on
    the wrong side accepts nothing; a release below the floor, and one
    above it without a fingerprint, are logged as not compared and go on;
    `--despite-schema` goes on after naming the differences;
    `--check-schema` changes nothing.
- **HT-R-043 The database as the new release should leave it.**
  *Decided (2026-12-16, #3216, gap 2):* in stage 6, after `change` and
  before `start`, so before any background service of the new release
  starts, the core makes the same comparison with the target release's
  fingerprint, `schema_read` running from a one-off of the target's
  image. A difference is a failure (HT-R-035), under P-7 for
  Stewardship, and the notice names the differences. *(Proposed)* It
  runs for every release, whether or not its `schema_change` is set,
  and accepts nothing (HT-R-042's entries do not apply here).
  - **Present state, for Stewardship**
    ([#3591](https://github.com/epiphany40223/parishkit/issues/3591)):
    this comparison is made after the update is recorded and reported
    done, with every service of the new release already running, since it
    only reports. So nothing there, a signal or a reboot included, leaves a
    finished update held for a person; it is only logged. The product's module says so
    (`schema_only_reported`); for any other the engine compares after
    `change`, as this rule says. **The slice in which a difference fails
    the update must put it elsewhere:** before any background service
    starts, so in the host half (**Under a coarse hook**, below). It must
    then also settle what a signal or a power cut during it leaves, and
    what `undo` says of that.
    - **Why not in the updater.** When `change` returns, the host half has
      started the background services. A comparison between that and the
      new release's record would leave a finished update held for a person
      after a signal or a power cut, and a false difference would do so too.
    - **What is missing** before a difference can fail the update:
      - the contract of **Under a coarse hook**, below, in the host half and
        in the updater, under a new contract number: the verified
        fingerprint handed over before anything stops, the comparison, and
        its line `schema=`;
      - a way on for a person. The migrations are then finished, so P-7
        does not go back, and the site is down. `--resume` would meet the
        same difference again, and this rule accepts none. So a false
        difference would keep the site down until a restore or a newer
        release;
      - the same comparison in the host half's mode `check`;
      - tests of the real host half, in a container: cut short before,
        during and after the comparison, by a signal and by a power cut.
  - **After the last checks alone** *(Proposed, #3664)*: a resume that
    `recheck` finishes (HT-R-046) makes this comparison with the release it
    goes to, since the failed change ended before it: for Stewardship once
    the run is reported done, as after any update; for a product whose
    differences count once `recheck` has returned, so with what waited for
    the checks already started. One found there fails the resume, with the
    record kept. It makes none before, as it changes nothing first. The
    slice that moves the comparison into the host half must have its mode
    `check` make it too.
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
    A change that raises it keeps the version before among those that are
    read (`KNOWN_VERSIONS`): the newer updater compares the release before
    too, by that release's own image and file (HT-R-048). Two versions are
    never compared with each other.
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
    ([Stewardship](#stewardship)); for Sync, SQLite's table, column,
    index and foreign-key pragmas. For SQLite, `sqlite_master`'s SQL
    text is read only for the facts that no pragma reports: checks,
    triggers, views, whether a foreign key is deferred,
    `AUTOINCREMENT`, a column's collation, an index's expressions, a
    partial one's condition, and a full-text table's definition. That
    text keeps each object as it was typed, and `ALTER TABLE`, a rename
    or Django's rebuilding of a table leave other text in an equal
    schema. So each of these facts is read into a form of its own, and
    no table's whole text is ever compared. A text that the reader
    cannot take apart is an error that names the object, never "no
    difference".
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
      An accepted difference's run (HT-R-042) is not built: it comes
      before the first release that lists one, and until then none can.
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

*(Proposed, #3656)* The installer's hooks are `host_checks`, `questions`,
`running_release`, `runtime`, `fetch` *(Proposed, #3659)*, `setup`,
`first_start`, `health`, `page` *(Proposed, #3676)* and `handoff`. The core
keeps them in a table of their own, with HT-R-039's check made of a
product's install module alone: in one table, an update module without
install hooks would count as faulty, and its updater would refuse to run.
The first two are also given what is on the server (HT-R-013): new,
unfinished or a repair. For a hook that changes nothing, the short limit is
of the whole hook, its lookups included; for
`questions` it is of each lookup, since the checks it gives make theirs
while a person answers. A hook's own reason is said whole, up to 1,000
characters. A hook that fails unexpectedly, or runs over its limit, is to be
reported if it repeats. *(Proposed, #3659)* Every
installer's hook is told the release that began the installation and the
installer's own ([The install sequence](#the-install-sequence)). Those from
`runtime` on are also given the answers and the install ID, those from
`fetch` on the verified release (`runtime` comes before it can be verified),
and those after `setup` the fields it returned. Each may be called again
after a run that stopped anywhere. A hook that changes the server makes all
its calls held, within its declared limit; any other makes only lookups.
*(Proposed, #3680)* A hook may wait (`pause`): never past its limit, and a
signal ends the wait at once. It is told how much of the limit is left.

*(Proposed, #3659)* What the writer of these hooks must also know:

- **A repair or a first install.** The `state` a hook is given is the whole
  `state.json` on a repair. On a first install, one that goes on from an
  unfinished one too, it has no `release`.
- **Lookups in a hook that changes the server** are held too, so the
  module's check of held calls must accept them as well. A call that it does
  not accept stops the run as a fault of the installer.
- **Saved is not placed.** From step 6 on, the saved answers name a given
  file where the product keeps it, before `setup` has put it there. So
  whether a file is in place is read from the disk, never from them.
- **A file kept in place** has neither content nor sha256 in the answers,
  and `setup` leaves that file alone.
- **The working directory** is the installer's own (`Layout.work_dir`). The
  core makes it before `fetch` and removes it when the run ends, so it may
  also hold what `setup` needs for this run only.

| Hook | Inputs → outputs | Changes the host | Limit | A failure | May be empty |
|---|---|---|---|---|---|
| `host_checks` | → pass, or refusals in HT-R-002's form | no | short | refused | no |
| `questions` | the saved answers' whole file, or none → *(Proposed, #3656)* a refusal of its own, said whole; or, with an optional function that makes the summary shown before the confirmation from the checked answers, each question with its default, check, whether secret and whether a re-run may change it; *(Proposed, #3653)* also whether it takes a file, which file is in place, where the product keeps it, what to do without one and, if a re-run may not change it, why | no | short | refused | no |
| `runtime` | *(Proposed, #3659)* answers, the platform's release (which Ubuntu, say, since a package source depends on it) and *(Proposed, #3656)* the package layer ([Distribution layer](#distribution-layer)) → the container runtime installed and running; the module names the packages it installs from a source of its own (`own_source`), and any of them may then be installed through the layer, as the module's other packages | yes | declared | the install stops with nothing started; a re-run goes on | yes (its packages are enough) |
| `fetch` | *(Proposed, #3659)* answers, the verified images' references → each pulled by its digest, and what the later hooks need taken out of the product's own; where in the working directory the updater from that image is | yes | declared | the install stops with nothing started; a re-run goes on | no |
| `setup` | answers → the product's accounts, directories and host pieces in place, with each file that was given, data kept (HT-R-014); *(Proposed, #3659)* the product's own fields for `state.json` | yes | declared | the install stops with nothing started; a re-run goes on | no |
| `first_start` | answers, release → the release running (on a repair, again) | yes | declared | the install stops; a re-run finishes it | no |
| `handoff` | *(Proposed, #3659)* answers → lines to print: where to sign in, what to keep off the host | no | short | logged only | yes |
| `running_release` | → the image digest the running containers were created from; the core maps it to a release by the image's version label and that release's verified `release.json`, which must name the digest; *(Proposed, #3656)* the installer asks it on a repair only and compares the digest with `state.json`'s alone, and there nothing running is an answer, also when the runtime is stopped or missing, which a repair puts right, so the updater's own hook may not serve | no | short | refused | no |
| `images` | the verified release record → the digests to verify and pull; *(Proposed, #3656)* the updater's only, since the installer pulls what the record names | no | short | refused | no |
| `page` | *(Proposed, #3676)* in an install, answers *(Proposed, #3661)* → the address HT-R-027 checks, `https://NAME/PATH`: a page that answers 200 in every healthy state of the site | no | short | *(Proposed, #3676)* install: stops; update: failed; `--record-running`: a warning only | in an install, no; in an update, only where a coarse hook covers `health` (then `--record-running` makes no HTTPS check) |
| `health` | *(Proposed, #3659)* in an install, answers → the product's own checks' results | no | short | install: stops; update: failed | no (unless a coarse hook covers it, HT-R-035) |
| `preflight` | target release → go, or refused with reasons | no | short | refused | yes |
| `validate_prerequisite` | prerequisite ID, answer → valid, or why not | no | short | refused | yes (type and bounds only) |
| `prune` | running and target releases → the images to keep; removes only the product's disposable data | yes | declared | refused | yes (keeps the running release's images) |
| `disk_needs` | target release → space for its images and the pre-change copy | no | short | refused | no |
| `schema_read` | the release whose image reads → the live schema as HT-R-044's fingerprint, read in one read-only transaction | no | short | before the barrier: refused; after `change`: failed | no |
| `busy` | → idle, or busy with reasons; no answer puts the firing off as busy does, told apart in the status file ([HT-R-022](#maintenance-barrier), *Proposed, #3628*; but at stage 2's cheap check, [A run](#a-run): logged, *Proposed, #3616*) | no | short | deferred | no |
| `barrier_on` | → new work blocked, undoably | yes | declared | `barrier_off`, deferred | no |
| `barrier_off` | → work allowed again, as before the barrier | yes | declared | failed, left for a person; in a timer run, the next firing's to undo (HT-R-046) | no |
| `quiesce` | → work in flight ended, writers stopped | yes | declared (the drain or stop grace) | abandoned | yes |
| `backup` | → the pre-change copy and where it is | yes | declared | abandoned | no (unless a coarse hook covers it, HT-R-035) |
| `change` | target release, the copy → the new release in place; how far it got | yes | declared | failed | no |
| `start` | → the new release serving its health check, with no background work | yes | declared | failed | yes |
| `resume` | → the barrier lifted on the new release | yes | declared | failed | yes |
| `rollback` | the failure, `change`'s report → rolled back, or left for a person | yes | declared | left for a person | yes (left for a person) |
| `undo` | *(Proposed, #3577)* → a `changing` record at `change`, not marked failed, undone because its change had not begun; or why it had (`outcome=failed`), told apart from no answer | yes | declared | the record marked failed, refused; in a timer run with no answer, refused, the next firing's to undo (HT-R-046) | yes (marked failed) |
| `recheck` | *(Proposed, #3664)* target release, in a resume of a failed change to it → true once the change's last checks, made again alone, passed and what waited for them was started; or why the resume must run in full, with nothing changed | yes | declared | refused, with nothing changed; failed, if what it started failed | yes (the resume runs in full) |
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
  policy file, the portal's answers file, the update log or the status
  file; other answers and confirmations in that answers file, a bounded
  one beside the policy file, read as P-9 says. Once every `before`
  prerequisite is answered and checked, the release is eligible at the
  next window like any other, and P-16's notice goes. The engine checks
  each answer again on the host before the barrier (stage 3), so the
  downtime never starts with a bad answer; a bad one is a refusal, with
  nothing changed.
  - **When the portal cannot ask** (it or its database is down, or a
    prerequisite cannot be collected in a browser): `update --now` at a
    terminal asks for each one as the installer asks (HT-R-010,
    HT-R-011); without a terminal it reads `--answers FILE`, the
    form of the installer's `answers.json` (HT-R-012), a secret naming a
    file to read. A missing or bad answer stops it before the barrier, with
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
    if the updater's own copy of cosign is missing) or *(Proposed, #3635)*
    to verify an installed updater that a hand-off record left by a run
    cut short does not name (GitHub, HT-R-051's **Cut short**). It decides
    under the locks rather than before them, so that the turns it compares
    are ones no other run is writing, and its status file, which needs the
    locks, says why. A run that may only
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
  window; a backup already running is waited for, and one that would
  start during the change does not (the backup row of
  [the checks](#checks-before-and-after-a-change), #3622). A
  named zone needs the system's time-zone database, which the standard
  library's `zoneinfo` reads (no Python package may supply it), so the
  installer installs the distribution's `tzdata` package. So the window
  does not move at daylight-saving changes. *(Proposed, #3214)* A save in
  the portal that leaves day, start and end as shown keeps the stored times
  and zone, whatever zone the reader is in; one that changes any of them
  stores all three as typed, with the reader's zone. *(Proposed)* With no policy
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
  portal's settings (Stewardship: an Administrator-only page, Updates, in
  the System menu group, *Proposed, #3214*; Sync: its Settings) write a
  small, non-secret policy file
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
  the portal does. *(Proposed, #3214)* Both stay accepted after that,
  each of the two with either owner whichever the other has: a file
  written by hand is valid in the portal's directory until the portal's
  first save replaces it. The account gains nothing by it, since it may
  write a file of its own there; every other check is the same for both
  owners. A file with another name is refused, but one that a save
  replaced just after the updater opened it, so has no name left, is
  read: it is whole, and the next run reads the new one.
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
    inside `window` is (`window.NAME`). *(Proposed, #3214)* The first
    five such fields are named and the rest counted. A change from
    `daily` to `hourly` names the turns anew ([A turn](#timer-and-policy)),
    so a night whose turn was used may have one more update.
  - **Nothing in the file stops a run.** *(Proposed, #3214)* Whatever
    error its content causes in the updater, foreseen or not, makes the
    file damaged, so the last good copy or the default is used and the
    run goes on; a change cut short is still settled. A time zone's name
    of more than 100 characters names none.
  - **What the portal writes.** *(Proposed,
    [#3214](https://github.com/epiphany40223/parishkit/issues/3214); no
    page calls it yet)* Stewardship's `update_policy` reads the file as
    strictly as the updater does, and `accounts.update_settings.save`
    writes it for an Administrator:
    - **Whole.** Under a lock on the directory, so that one save runs at
      a time, it writes a hidden file beside the policy file, flushes it,
      renames it over the policy file and flushes the directory. So
      nobody reads half a file. The next save removes what a killed one
      left.
    - **What was reviewed.** A save is refused if the file is no longer
      the one that the Administrator looked at, changed by another save
      or by hand. One whose settings are in the file already changes
      nothing, unless the file names the time zone by an old name.
    - **With its audit event.** The rename is the last step before the
      database commits `update_settings_changed`
      ([the event](../stewardship/data/spec.md#job-outbox-and-audit-records)).
      If that commit fails, the old file is put back, and the process log
      says so. *Accepted:* killed between the rename and the commit, the
      portal leaves the new settings without their event; a connection
      lost during the commit may leave an event for settings that were
      put back; and a timer run that reads the file just before it is
      put back keeps the new settings as its last good copy, which holds
      if the old file was missing or damaged.
    - **Forms.** It keeps the fields it does not know, which a newer
      updater may read, and never replaces a file of a `format` it does
      not know. It replaces a damaged file, moving it aside first.
      *Accepted:* killed just then, it leaves no file, so the last good
      copy holds, or without one the default, which installs updates.
    - **The directory.** It saves only into one that the updater trusts,
      by owner and mode.
    - **The time zone** is one of the portal's own list, under its
      present name (`America/New_York`, never `US/Eastern`), since a
      server may lack the old names.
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
    ([HT-R-031](#logging-and-status)). *(Proposed, #3639)*
    `--check-host` prints the whole policy, whatever its source
    ([HT-R-036](#checks-and-refusals)).
- **P-17, campaign hold.** *Decided (2026-12-15, #3216):* when the
  Administrator turns the hold on, it holds every release, security
  fixes included, for as long as it is on, and Home says so
  (*Proposed, #3214:* in its
  [updates line](../stewardship/admin-portal/spec.md#home-page)).
- **P-21, checking, installing and the hand-run update.** *Decided
  (2026-12-15, #3216):* two separate settings.
  - **Check for new releases** (on or off). Off, the updater makes no
    scheduled contact with GitHub, so it learns of neither a new nor a
    withdrawn release (P-5), and Home says checks are off.
  - **Install updates automatically** (on or off, with the cadence),
    which applies only while checking is on. With checking on and
    installing off, the updater checks once a day, at the first check
    inside the window, and reports an available release on Home and in
    the log, installing nothing. *(Proposed, #3214)* The status file keeps
    it for Home (**The release not installed**,
    [HT-R-031](#logging-and-status)), whose
    [updates line](../stewardship/admin-portal/spec.md#home-page) names it.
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
them, but for the parts each rule still marks *Proposed*, and
[#3635](https://github.com/epiphany40223/parishkit/issues/3635)
the recovery from a hand-off cut short (HT-R-051). One rule it
built differs from the text the Administrator first saw, and the
Administrator chose it on 2026-12-21: the units are made the running
updater's own by every run that will install, before it installs, not
at the end of every run (HT-R-048's **The units**).

- **HT-R-048 Update itself first, once.** *Decided (2026-12-20,
  #3523), as built (#3584; stage 2's first, cheap `busy` by #3616), but
  for the part of **The old unit's limits** marked not yet built. The
  extra locks it once named, which would have put a run off, were dropped
  on 2026-12-21 (#3622): Stewardship's host half takes the upgrade and
  copy locks, and tests the startup interlock, itself. **The units**'
  timing was decided on 2026-12-21 (#3584).* *(Proposed, #3635)* A
  hand-off record that a run cut short left is handled as HT-R-051's
  **Cut short** says.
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
    hold) or by stage 2's first, cheap `busy`, and a run with nothing to
    install never replace the updater. A run the new updater then
    refuses (a manual prerequisite not supplied, `preflight`, a target
    withdrawn meanwhile) or defers (busy at the barrier)
    has replaced it already. That is intended: the new updater is newer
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
      reads only the running release;
    - its own units, as every installing run makes them (**The
      units**), which the new updater then makes its own in turn;
    - stage 3 up to the pull: the locks, the unfinished change, a
      hand-off record (HT-R-051), HT-R-033's backstop (these four made
      first, before stage 2's decisions, as stage 1 says), the extra
      locks, `prune` and the disk check, then the target's product image
      verified and pulled by digest, the one image it needs.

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
    go as the process ends. *(Proposed, #3623)* Once the locks are proved
    held, it is also notified (`handoff: missing`, `handoff: damaged` or
    `handoff: another run's`, [HT-R-031](#logging-and-status)). The next
    run, which finds the record left, clears it (HT-R-051's **Cut
    short**, #3635); or, when it cannot, is notified again, as `handoff`,
    on purpose: that second notice is the one that names the way on.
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
  `--record-running` writes no `updater` of its own accord. **Cut
  short** is built (#3635) and stays Proposed, but for the parts marked
  Decided in it; **Replaced while it waited** is built (#3636) and stays
  Proposed.*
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
    13, each new updater as it takes over, before it removes the record
    (HT-R-050), `--install-self` (HT-R-052) and *(#3635)* a run
    that clears a record cut short (below). A server [P-12](#re-runs)
    moved has a `state.json` that names no `updater` (written by hand
    until `--record-running` takes `--root` and `--yaml`, P-12's step
    3), and neither `--record-running`
    ([HT-R-033](#host-state-and-locks)) nor an update run adds one, but
    by clearing such a record; one already there is kept. So such a
    server has none until its first self-update or `--install-self`, and
    a hand-off cut short past the swap leaves it naming the updater
    before, or none. No tool therefore relies on it, and on every server
    the installed updater is told as above. As in Sync's `state.json`, a
    reader accepts a field it does not know, and a field keeps its name
    and meaning in later releases, so the previous copy reads what a
    newer updater wrote.
  - **Cut short.** *(Proposed,
    [#3635](https://github.com/epiphany40223/parishkit/issues/3635), as
    built.)* A kill or a power cut between the record and the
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
    - neither: something else put an updater there since
      (`--install-self`, a person), or the run cut short was
      started from a copy, such as the previous one run by hand (**An
      updater that cannot start**), and never swapped. When the running
      updater is the installed one and its sha256 is `updater.sha256` in
      its own release's verified `release.json`, the record is stale.
      Otherwise it is a refusal that names all three and changes nothing,
      as HT-R-033's backstop does; its remedy is `--install-self`
      (HT-R-052), which removes the record once it has verified what it
      installs.

    In the first two cases, and for a stale record, the record is
    removed, `state.json`'s `updater` names the installed updater, the
    event is logged and notified once (HT-R-026; Stewardship's `notify`
    sends nothing for it), and the run goes on like any other, updating
    itself if its target is newer than the installed updater. This run
    stopped nothing, so it is not an unfinished change and needs no
    `--resume`. A failed `changing` record of an earlier run stays as it
    was (HT-R-046), and `--resume` stays the way on from it.
    *(Proposed, #3656)* An installer repair removes no record: it refuses
    (HT-R-013). *(Proposed, #3635, the details):*
    - **Which runs act.** Any update run (the timer's, `--now`,
      `--resume`) and `--record-running`, once they hold the locks and
      have read `state.json`, before the `changing` record is judged.
      None goes on with the cut-short run's own options: a `--now --to`
      cut short is given again by the person. `--now` acts whatever the
      policy says. `--resume` then goes on with the failed change.
      `--record-running` acts too, though it installs nothing: it is the
      person's way on from a held site, and sends no notice.
      `--install-self` compares nothing: it proves itself, then removes
      the record (HT-R-052).
    - **The timer acts at every firing,** also outside its window, as it
      settles a change cut short (HT-R-046), but for a run that only
      checks (HT-R-048): one whose policy lets it install nothing at any
      time. *Decided (2026-12-21, #3635):* with updates off or on hold
      (checking or installing off, or the campaign hold), the record stays
      until updates are on again or a person runs one by hand.
      *(Proposed, #3635)* So it does with no policy the run can use. Such
      a run logs the record, leaves it and everything else, sends no
      notice, and goes on with its check, since it replaces no updater.
      `--check` and `--check-host` read no record.
    - **The same file twice.** The updater taking over is compared
      first. A run that waited for the locks while another one replaced
      its updater can hand over naming its own release with the new
      file's sha256, so that both have one sha256; only the release of
      the one taking over comes from a verified record. *(Proposed,
      #3636)* Only an updater from before **Replaced while it waited**
      (below) can still do so.
    - **The new file.** In the first case, it is removed only when its
      name is an atomic write's leftover of the installed name, only root
      can change it, and its sha256 is the one the record names as taking
      over. Any other
      leftover proves nothing, and is left for the sweep that the next
      self-update makes first (HT-R-049); so is the new file of a
      hand-off begun from a copy.
    - **The order.** The new file goes; the updater's directory is
      flushed, in every case, since a kill between the swap's rename and
      its flush leaves a rename that a power cut could still undo;
      `state.json` is written; and the record goes last, flushed. So a
      recovery itself cut short leaves the record until all else is
      done, and the next run makes each step again. A step that fails
      refuses the run (`handoff: failed unexpectedly`), the record left.
    - **Cut short again and again.** Nothing limits how often: a hand-off
      uses no turn, so if something cut every one short before its swap,
      each firing in the window would clear the record, hand over and be
      cut short again. No likely cause is known, nothing stops, and the
      status file's last check, which no such run writes, stops moving,
      which the portal shows (P-10).
    - **The stale record.** The running updater proves itself as
      `--install-self` does: run from the installed path, its own
      release's record verified, naming the installed file's sha256. When
      that cannot be done now (GitHub does not answer, say), the run is
      refused, and the next one tries again.
    - **The way on a refusal names** fits its reason, since
      `--install-self` makes the same checks:
      - the installed updater cannot be verified now: the next run tries
        again; if that lasts, the `--install-self` of a copy of the
        updater taking over, from its verified image;
      - its verified record does not name it: that copy's;
      - it cannot be read, or others may change it: that copy's too, once
        the installed file is moved aside, since `--install-self` reads
        it to tell its release (HT-R-052);
      - the run was started from another file, or the record cannot be
        read: the installed updater's own; if that refuses or cannot
        start, a copy's.
    - **A record that cannot be read** names no updater to compare, so it
      is refused in every run, one that only checks included, until
      `--install-self` clears it. An atomic write cut short never leaves
      one.
    - **Said once.** The engine calls `notify` as soon as the record is
      gone, with the outcome `interrupted`, the step `handoff` and the
      hand-off's target: before the run goes on, since it may itself hand
      over, and then reports nothing. The run's own end is told as any
      run's is. A kill just before that call leaves the event in the log
      alone; it is never told twice.
  - **Replaced while it waited.** *(Proposed,
    [#3636](https://github.com/epiphany40223/parishkit/issues/3636), as
    built.)* Another run can replace the file a run was started from (the
    installed updater, or the previous copy, which every swap writes)
    before that run holds the locks: a run by hand waits for the
    server-wide lock, and any run may wait for the product's own. The run
    is then still the old updater, whose name for itself, previous copy,
    units and undo of a change would all be wrong. So a run opens the file
    it was started from as it begins, once its log is open, and, once it
    holds every lock and before any other step (the recovery above and the
    undo of a change included), checks that its path still holds that very
    file, by device and inode. The file is held open until then, since the
    inode number of a file no longer there may be given to a new one, but
    not while it is open. When the path holds another file, or none, then
    or already as the run opens it:
    - **the timer's run** ends deferred, and the next firing starts
      whatever updater is there;
    - **a run by hand** (`--now`, `--resume`, `--record-running` or
      `--install-self`) ends refused, and says to run it again.

    Either names the path and, for a path with no file left at it, the
    way on: the `--install-self` of a verified copy (HT-R-052). Either
    changes nothing: it lets the locks go, is logged, sends no notice and,
    as a run refused at the locks, writes no status file, so it is no busy
    night, uses no turn and leaves the last check as it was. Any other
    file counts, one with the same bytes too. A run started from a copy
    elsewhere goes on, whatever happens to the installed updater, since
    its own file is still there. A run handed over is not checked: its
    record proves it (HT-R-050). A file that is there but cannot be opened
    is not taken for one replaced: the run goes on, and the step that must
    read it refuses ([HT-R-031](#logging-and-status)). *Not covered:* a
    swap while the updater starts (it loads its modules and opens its
    log), before it opens that file; and `--check`, which waits for the
    product's locks too, but installs no release: after a swap it reports
    as the old updater, and may put that one's pinned cosign back until
    the next run puts its own in.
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
    the record, removes it, reports once and goes on; the recovery itself
    cut after each of its steps is finished by the next run, and so is
    HT-R-052's undo of an exec that failed; a leftover
    that is not the hand-off's stays; a check-only run
    reports it and leaves it; an earlier failed `changing` record stays
    as it was; a stale record under a verified installed
    updater is removed; one under an unverified updater refuses until
    `--install-self` runs, each refusal naming the way on for its reason;
    a record that names one sha256 twice gives the release taking over;
    *(Proposed, #3636)* each kind of run whose updater is replaced while
    a run by hand waits, or between its start and each lock, changes
    nothing, also when the new file has a used inode number or the file is
    gone as the run begins, and the next run goes on; so does a run from
    the previous copy, when that is replaced; a run from a copy elsewhere
    and one handed over are not stopped; a cut during the swap leaves one
    whole zipapp at the installed path; a newer updater's `state.json` is
    read by the previous copy;
    *(Proposed, #3608)* on a server whose `state.json` names no updater
    (P-12's, which `--record-running` leaves so), a run from the
    installed path and `--install-self` from a copy tell the installed
    updater alike, by its file: the same release (its version), and the
    run also its sha256.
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
  know no product's. *(Proposed, #3655)* Stewardship's spares the start of
  a Google client ID, which can be as long and is no secret, only right
  before `.apps.googleusercontent.com`. *(Proposed, #3591)* It spares the
  names of the database's own objects too, which a schema that differs is
  reported by: only `stewardship_`, or a migration's four digits and `_`,
  followed by lowercase letters, digits and `_`.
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
  at once. *(Proposed, #3636)* A run that HT-R-051's **Replaced while
  it waited** ends has ended before that. *(Proposed)* A log of 4 MiB
  or more becomes `NAME.1`, each earlier file moves up one number and
  four are kept, the oldest replaced. Each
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
    says), the two fields of **A stuck update** (#3628), how often
    the policy checks (**How often it checks**, #3641), the policy
    used (**The settings in force**, #3214) and the release not installed
    (**The release not installed**, #3214), and reading nothing from one
    of a newer `format`, so no field outlives the updater that meant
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
    check included, or `barrier_on`) carries over one that was a trouble
    (refused, abandoned, failed or interrupted), which it does not show
    to be over; after any other it writes its own. So a trouble that has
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
    check, or while it is null since `first_written` (**How often it
    checks** says how it knows). So a server that
    stops checking for any reason (a timer that no longer fires, a
    clock never synchronized, no time-zone database), or never starts,
    is noticed. Its form is
    `{"time": "2027-01-15T07:30:00Z", "turn": "2027-01-15"}`; `turn` is
    null for `--now`, which is in no turn of the timer's, so the timer's
    once-a-day check with installing off still runs that night.
    - *(Proposed,
      [#3642](https://github.com/epiphany40223/parishkit/issues/3642))* A
      resolution also succeeded when it ended refused only because no
      newer release (or not the published one that `--to` names) may be
      installed: each waits for manual prerequisites, itself or
      behind another (P-16), or is too new to install over the running
      one. (*Proposed, #3646:* with none newer than one that failed on
      this host, the check is no refusal but finds nothing to install,
      HT-R-032, and counts as any such check.) The product's resolution
      says so to the core by a type of its own (`NoneEligible`), never by
      its words; the refusal, its notice and its exit status stay as they
      are. Such an answer is complete and verified, so it counts even
      when it comes after the resolution's time limit. A list that could
      not be fetched or read, a record that failed verification, a
      resolution stopped at its time limit before it had its answer, a
      release named only after that limit, and a `--to` that names no
      published newer release never count.
  - **The turn used.** *(Proposed, #3574)* `turn_used` is the name of
    the turn in which a timer run last started a change
    ([Timer and policy](#timer-and-policy), A turn), so the next firing
    in that turn installs nothing. It is written only by such a run, or
    by one that finds the `changing` record such a run left (HT-R-046),
    and carried over otherwise; `state.json` keeps it too once that change
    succeeds or is undone.
  - **The policy used.** *(Proposed, #3574)* `policy` says, for a run
    that read the update policy, which it used (`source`: `file`,
    `last good copy` or `default`, or null with no time-zone database)
    and what the log says of it (`said`, scrubbed: what is wrong with
    the file when it is not used, or fields of it this updater does not
    know; null when there is nothing to say), so Home can say so
    whether or not a release is waiting (P-9).
  - **The settings in force.** *(Proposed,
    [#3214](https://github.com/epiphany40223/parishkit/issues/3214))*
    `policy` has three more fields, by which the portal's settings page
    says whether the server uses what was saved, and when updates may
    start next. A portal that does not know them passes over them, and one
    that finds none (an older updater's file) cannot tell:

    ```json
    {
      "source": "file",
      "said": null,
      "settings": {
        "format": 1,
        "check": true,
        "install": true,
        "cadence": "daily",
        "weekday": null,
        "deferral_days": 2,
        "window": {
          "start": "02:00",
          "end": "05:00",
          "time_zone": "America/New_York"
        },
        "campaign_hold": false
      },
      "read_at": "2027-01-15T06:59:00Z",
      "next": {
        "opens": "2027-01-15T07:00:00Z",
        "closes": "2027-01-15T10:00:00Z"
      }
    }
    ```

    - `settings` is the policy in force in the policy file's own form
      (P-9), the last good copy's or the default's when that is used:
      every field this updater knows, `weekday` null where none is named,
      `campaign_hold` only for a product with campaigns. It is null with no
      time-zone database.
    - `read_at` is when the run read it: at its start, or at its last look
      ([Timer and policy](#timer-and-policy)), which a hold saved while the
      run prepared is told by. It moves with every run that reads the
      policy: it is the last read, not since when the settings are in
      use.
    - `next` is the turn in which an update may next start: the one the
      run ended in, or the next, but never one already used
      (`turn_used`, here or in `state.json`). It is null while the policy
      starts none: checking or installing off, held, or a damaged file
      with no good copy. It tells the policy alone: the server's jitter, a
      release not yet old enough, a busy site, a clock not synchronized or
      a site held for a person may each still put an update off. A reader
      takes one whose `closes` is past as not known. *(Proposed, #4058)* The
      default itself always has one, so null beside `default` tells the
      portal that nothing is installed for want of settings that can be used
      (P-9), and not that nobody ever saved any.
    - A run that reads no policy (`--record-running`, `--install-self`)
      carries `policy` over as it was, these five fields and no others,
      but without `next` when it is the first to find the turn of a change
      cut short used, since `next` may name that turn. So
      does a run refused before it asked for the server's zone, with the
      default in use, if the last run used that default too; else it
      writes `source` and `said` alone, since its window would be told in
      the wrong zone. If the three cannot be reckoned, the log says so and
      the file is written without them: no update depends on them.
  - **The release not installed.** *(Proposed, #3214)* `available` names
    the release that this server could install and has not, so that the
    portal can tell of it while nothing installs it by itself (P-21).
    `waiting` cannot serve: it is what this run alone did not install, so
    the next firing, which looks for nothing, clears it.

    ```json
    {
      "release": "stewardship-v1.60.0",
      "found": "2027-01-15T07:30:00Z",
      "not_before": null
    }
    ```

    - `found` is since when it is the release named here, without a break.
      `not_before` is null for a release whose record the run verified and
      that may be installed. It is a time while no newer release is old
      enough (P-4): from then on the oldest of them, which this then names,
      is. That one is not verified yet. The time goes by the policy of the
      run that looked: a changed `deferral_days` counts from the next look.
    - Each run whose resolution gave an answer writes it anew, with null when
      no release may be installed: none newer, each withdrawn (P-5), marked on
      this server or behind such a one (HT-R-032), or waiting for a person or
      for a newer running release. Any other run carries it over: one that
      looks for nothing, that got no answer, or that was cut short. So does
      one to a release that `--to` names, if that one may not be installed or
      the one kept is newer, since it verified none above that; one withdrawn
      meanwhile goes at the next look.
    - It is never a release that runs or is older than the one that does. So
      an update, and `--record-running`, end it; a person's rollback does too,
      by its mark. While a change waits for a person it may stay, and the
      portal does not show it.
    - It is always written. A file of an updater before this has none, which
      reads as none known, also when such an updater writes the file between
      two runs of a newer one: the next look finds the release again. So does
      a value in no form. A `found` still to come, from a clock put right,
      starts again now.
    - It does not say whether a release carries security fixes, since
      [the release record](#the-release-record) does not.
    - No notice tells of it (HT-R-026): installing turned off is somebody's
      choice.
  - **How often it checks.** *(Proposed,
    [#3641](https://github.com/epiphany40223/parishkit/issues/3641))*
    `checks` is `{"every": "day", "since": null}`, by which the portal
    knows how long without a successful check is too long:

    | The policy in force | `every` | Too long |
    |---|---|---|
    | Daily or hourly | `day` | three days |
    | Weekly, and releases may be installed | the weekday (`sunday`) | ten days |
    | Weekly, with installing off or held (it then checks daily, P-21) | `day` | three days |
    | Checking off | null | never |
    | Not known: no `checks` (an older updater), or a value in no form | | three days |

    `since` is when a run first found `every` changed, or null while no
    change was seen. The portal counts from it when it is later than the
    last successful check: that check was made by the policy before, and
    the first by the new one may be days away, so checks turned on
    again, a weekly server made daily, or another weekday is no sign that
    checks stopped. A daily server made weekly keeps `since` as it was:
    its next check comes within ten days of the last daily one. A run that
    reads no policy (`--record-running`,
    `--install-self`), or can use none (no time-zone database), carries
    the field over. `--now` writes it as the timer's run does. A value in
    no form does not make the file unusable, as another field's does: it
    is taken as not known, the shortest limit. So does the portal take a
    `since` still to come, from a clock put right, until the next run
    writes its own time in its place.
    - *Accepted:* the file says what the last run used. A policy changed
      while the timer does not run is judged by the old one: a weekly
      server made daily alerts after ten days, and one whose checks were
      off when the timer stopped never alerts, though Home's "as of" time
      shows how old that answer is. A change of policy while the alert is
      open can end it, even if checks still fail; it opens again if none
      works within the new limit.
  - **The refusal notified.** `notified` names the cause of the last
    refusal notified and the release it was for, so that one that
    repeats firing after firing is notified once: HT-R-020's disk,
    HT-R-033's backstop, HT-R-042's schema, a site held for a person
    (HT-R-046), the updater's units and self-update and a hand-off
    record a run cut short left that no run can clear (HT-R-048,
    HT-R-052, HT-R-051), and
    *(Proposed, #3574)* `preflight`'s reasons and a change the timer
    could not undo. *Decided (2026-12-21,
    [#3619](https://github.com/epiphany40223/parishkit/issues/3619)):*
    so is every failure of a hook of stages 2 and 3
    ([A run](#a-run)): `running_release`, `preflight`, `prune`,
    `disk_needs`, `images`, `schema_read` before the change
    and, once the engine asks it, `validate_prerequisite`
    (HT-R-037), whether it refuses, fails unexpectedly or overruns its
    limit, or, for `disk_needs` and `images`, gives no answer, once
    while the same failure repeats and again when it changes. A site
    found busy names no cause, nor does a signal. *(Proposed,
    [#3623](https://github.com/epiphany40223/parishkit/issues/3623))*
    Every failure of the engine's own checks and steps before the
    barrier is notified the same way (**The engine's own checks**).
    *(Proposed, #3619, the details)*:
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
      tag, is notified once more. *Decided (2026-12-21, #3623):* two
      different failures that alternate are each treated as new, so each
      is notified at every change.
    - **The engine's own checks.** *(Proposed, #3623)* Each names what
      failed and how, by the same rule: making the updater's own tools
      ready (`begin: failed`), the running release's identity
      (`identify: failed`), naming the target (`resolve: failed`, or
      `resolve: overran` past its limit; a release not yet old enough is
      a deferral, no failure), the images' fetch and verification
      (`fetch: failed`), a directory of `disk_needs` that cannot be
      checked (`disk: failed`; too little room stays `disk`), a state
      directory that cannot be trusted (`state directory: failed`), a
      `state.json` that is not there or damaged (`state.json: missing`,
      `state.json: damaged`), a hand-off record that the run it was
      handed to cannot take (`handoff: missing`, `handoff: damaged`,
      `handoff: another run's`), the running updater's own file that
      cannot be read (`updater: failed`), and any other step of the
      engine's that stops the run before the barrier, by its name
      (`record: failed unexpectedly`, when a new `changing` record cannot
      be written). A refusal and a crash of a check are both `failed`:
      the product's own code raises either.
      - The fetch has one cause in a run that will hand over and in an
        ordinary one, since the same pull or signature may fail in both.
        An updater before #3623 recorded the first as `self-update`, so
        a server with that recorded is told of it at most once more.
        `self-update` stays the cause of the steps of HT-R-052.
      - *Not notified:* a state directory that cannot be opened (not
        there, no directory, a link, an input/output error), since the
        status file is under it: that it was told could not be kept,
        and every firing would tell it again (one with the wrong owner or
        mode is told, since the status file can still be written there);
        a timer run that finds the container runtime stopped, since a
        notice may start it (HT-R-046); and a run refused at the locks,
        *(Proposed, #3636)* or one whose updater was replaced while it
        waited (HT-R-051), which writes no status.
      - *A limit, older than #3623:* while the status file cannot be
        written for another reason (a full or read-only filesystem), any
        cause is notified again at each firing that reaches it. That is
        left so: a full disk is worth telling.
      - *While a change cut short waits to be undone* (a `changing`
        record not marked failed), a timer run that cannot make its tools
        ready names the cause `undo`, as one that cannot undo the change
        does (HT-R-046), so it is told once: what tells of it may be
        stopped (*Decided, 2026-12-21, #3623*). *(Proposed, #3623)* So
        does one that cannot remove the record. A run refused before it
        can read the record names another cause, and reaches `notify`
        with the record there too: `state directory: failed`; and `held`,
        as any record holds the site when `state.json` or a hand-off record refuses the run
        first. Stewardship's `notify` can send nothing for the first,
        since `state.json`, not read, says which site to ask Docker of;
        that nobody was told is logged at `crit`.
    - **Busy.** Stage 2's cheap `busy` that fails is only logged, since
      it ends nothing and the run goes on. When stage 4's first `busy`
      then fails too (refuses, fails unexpectedly, overruns or gives no
      answer), its deferral names the cause `busy` and how that one
      failed (`busy: refused`), so a `busy` that always fails is
      notified once while it repeats, not deferred unseen at every
      firing. One that fails at stage 4 alone names none, since there no
      answer puts the firing off as busy does (HT-R-022); it is told
      once it lasts a day (**A stuck update**, #3628). A deferral at
      stage 4's second `busy` names no cause either, but still calls
      `notify`, as any run that wrote a `changing` record does; a
      signal calls none.
    - **Kept while nothing shows it over.** A run that names no cause
      of its own carries the refusal notified over when it keeps the
      last check (a timer run that checks nothing, or one put off as
      busy after a trouble, at stage 2 or 4, as **The last check** says,
      and `--install-self`, which checks no release), and when a signal
      ended it, which is taken to show nothing wherever it came. Else
      the first firing outside the window would drop it, and the same
      refusal would be notified again each night. A run that writes a
      last check of its own shows the trouble over and drops it (one
      that installs, one that only checks, one put off at the last look
      or at the units, or one with checking off), so the same trouble
      back after it is notified again. A busy deferral at stage 4 keeps
      it although the run went past the step that refused: nothing told
      anyone that trouble was over. *(Proposed, #3623)* So does a refusal
      that names no cause (the container runtime stopped, say), which
      stopped before it could show that, though it writes a last check of
      its own. `--record-running` and `--install-self` send no notice
      (HT-R-033, HT-R-052), so whatever refuses them, a site held for a
      person or a hand-off record left included, is not recorded as
      notified: the timer's next run would take it for told. They keep
      the refusal notified as it was, but for a `--record-running` that
      recorded the release that runs, which drops it: the site is no
      longer held, so one held again is told.
    - **A hand-off record cleared.** *(Proposed, #3635)* It is an event,
      not a refusal, so it names no cause and is not kept in `notified`:
      its record is gone, so it cannot repeat. Any run that writes the
      status file with no hand-off record there drops a refusal notified
      of one (`handoff`, or `handoff:` and how), whichever run removed
      it, so that one left later is told as new; but not
      `handoff: missing`, whose trouble is that no record is there.
    - **What a notice sends** is the product's `notify`'s:
      Stewardship's sends nothing from the server for a run that left
      no `changing` record, which the portal tells of once it lasts
      ([Stewardship](#stewardship)'s `notify`).
  - **A stuck update.** *Decided (2026-12-21,
    [#3622](https://github.com/epiphany40223/parishkit/issues/3622),
    the Administrator's answers 2 and 3, HT-R-022):* an update put off
    three nights in a row because the site was busy is told by an alert
    and on Home (answer 2), and a busy check that still cannot tell a
    day later by an alert (answer 3). *(Proposed, #3628, the details):*
    Home shows the second too; the updater counts both in the status
    file, and the portal alerts. The updater sends no notice for a stuck
    update as such (a failing `busy` is notified as **Busy** says).
    - **`put_off`** is `{"nights": 2, "night": "2027-01-15", "busy":
      true}`: `nights`, how many of the timer's nights in a row ended
      with the update put off because `busy` answered busy (at stage 2's
      cheap check or either of stage 4's); `night`, the night of the
      turn the last timer's run that decided anything was in or, outside
      the window, of the next turn (the local date its window opened
      for, so that an hourly cadence's turns are one night); `busy`,
      whether that night's last decisive firing so far was put off
      because the site was busy. A night is counted once a timer's run
      finds itself in a later one, as a rule the first firing after its
      window closed, so `nights` counts only windows that have ended,
      and the third night alerts once its window has ended without the
      update. With the weekly cadence a night is a weekly window.
    - **The night's last decisive firing.** Each timer's run in a night
      that reaches a decision sets `busy` to its own: a deferral because
      `busy` answered busy sets it; a refusal, an abandoned or failed
      update, or one a signal cut short clears it, since the update was
      then tried, or stopped, for another reason, which its own alert
      tells. Any other deferral (by the policy or the release's age,
      say) and a check with no answer leave it. So a night counts only
      when its last decisive firing was put off as busy. A night that
      does not count does not break the count either: busy, refused,
      busy, busy is three.
    - **What starts it again.** An update (a run that installs a
      release, `done`) or a run that finds nothing to install sets
      `nights` to 0 and `busy_unanswered` to null. So does a timer's run
      held on purpose: checking off, installing off or the campaign hold
      (P-21). *Coordinator's decision (Proposed, #3628):* the updater is
      then not trying, so nothing is stuck, and once the hold ends three
      fresh busy nights, or a fresh day with no answer, are needed; this
      departs from #3628's "a timing deferral leaves it unchanged" only
      for holds. A release not yet old enough (P-4) still leaves both,
      since the updater still tries, and so does a damaged policy, which
      is a fault, not a choice. A run by hand put off as busy is in no
      night and leaves the count. A night in which the server did not
      try (it was off) neither counts nor breaks the count.
    - **`busy_unanswered`** is `{"since": TIME, "last": TIME}` while
      stage 4's `busy` has given no answer, the first such firing's time
      and the latest's, or null once any `busy` answers or a run shows
      nothing stuck. A run that asks none carries it over, rebuilt from
      its two times, and so does one whose only failure was stage 2's
      cheap check, which ends nothing. The portal alerts once `last` is
      at least 20 hours after `since`, so a check at the next update
      time, which a three-hour window can bring that much sooner than a
      day, still could not tell. The same night's tries do not alert
      unless the window is 20 hours or longer (`window` may be up to a
      day), when a night's own later tries may.
    - *Why counted this way:* only the last firing of a window says the
      night was lost, and no run knows it is the last; the first firing
      after the window does. *Accepted edges:* nights are compared only
      for equality, since a clock put right may go back, so a clock that
      jumps forward and back while synchronized can count one night
      twice; and a window moved later on the same date between nights
      (02:00 to 23:00) opens for the date of that morning's window, so
      the two count as one night.
    - Both are always written; a file of an updater before #3628 has
      neither, which reads as none put off and no check without an
      answer, and a value in no form is read the same by the updater
      (the portal takes it as a report that cannot be used, as any field
      of the wrong type, or a time still to come).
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
    (Stewardship's is `update_status`;
    [Home](../stewardship/admin-portal/spec.md#home-page) says what each
    looks like). A last check more than ten minutes ahead of the server's
    clock makes the file one that cannot be used, since it would hide that
    the checks have stopped. Too long with no successful check (**How
    often it checks**) is a warning, and an alert
    ([Stewardship's two](../stewardship/background-processing/spec.md#the-servers-updates)).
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
  automatic updates are not set up. *(Proposed, #3214)* One part of
  that decision changes: no portal takes the update log's lines, nor a copy
  of them. The log stays root's alone, as the install log is (0600, in a
  directory of root's alone), and no container follows a rotating root log. A
  copy would fill the portal's logs with checks that found nothing, one
  every 15 minutes, and the status file already says what an office asks. So
  a portal records, from the status file, only the runs that changed the
  site, failed or were stopped: Stewardship's as
  [Update runs in System logs](../stewardship/background-processing/spec.md#the-servers-updates)
  says, and Sync's in the same way, in Sync's slice. The step-by-step
  events stay in the update log on the server.
- **The install log** keeps the same JSON-line form, at the path above.

## Product modules

Each module lists only its hook implementations ([Hooks](#hooks)); the
steps themselves are the product's, in its own specs.

### Stewardship

Stewardship's steps are in its
[operations spec](../stewardship/operations/spec.md#startup-and-upgrades)
and its [deployment runbook](../../guides/stewardship-deployment-runbook.md);
its hooks run them.

**The installer** *(Proposed,
[#3685](https://github.com/epiphany40223/parishkit/issues/3685))* is
`parishkit-stewardship-install`, a zipapp of its own that
`parishkit.stewardship.host.tools` builds beside the updater's. Neither
carries a module that only the other needs. Its options, its help and its exit
statuses are the shared ones ([The install sequence](#the-install-sequence)).
What it gives the shared run is in `parishkit.stewardship.host.installer`:

- **Packages:** those of every program that an update needs, but Docker
  (`needs`), `cron` for the backups and `ca-certificates`. Docker's come from
  its own source (`runtime`). The programs are looked for once `runtime` has
  ended, so an installed server has what its updates need.
- **Files:** the updater's locks, working directory and cosign, and a log of
  its own (HT-R-018).
- **The check of every call.** Each hook's calls are its module's own table,
  and the installer joins those tables. A held call must be in the table of a
  hook that changes the server, or a change of the package layer that installs
  only the packages above; any other must be a known lookup, the site's page
  or a download into the installer's own places. Only apt's calls have
  variables, and exactly their own. cosign runs only through the descriptor
  that was checked.
- **Its own file** is proved by the path that Python was given, so a link to
  it is refused, not followed.
- *Test:* the parts' own fakes joined into one server, on which each hook finds
  what the one before it left: a first install to its end, its answers typed or
  from a file; a repair right after it by the same command, which leaves every
  file, container and package as it was; `--check-host`, which writes nothing
  at all; a run stopped as each step begins, by a signal or killed, and one
  killed before each call, finished by the same command again; a refusal in
  each of steps 7 to 12 and 14. A call that the tables lack is refused in each
  of these, and each call of the tables is made in one of them.

Install hooks:

- *(Proposed, #3686)* **Their own advice**
  ([HT-R-035](#the-engine-and-its-hooks)). Every refusal or failure of these
  hooks that says to ask for help or to wait carries its own advice, and says
  to run the installer again only where that is safe. One exception is a
  Docker or Compose that is too old: its advice, to upgrade it and to ask for
  help if the version stays the same, is followed by the core's line.
  - *Test:* the hooks' source has no such words outside an advice.
- **`host_checks`** *(Proposed, #3662, the details)*, in
  `parishkit.stewardship.host.install_host`. It changes nothing, starts
  nothing and contacts no other server; every call it and
  `running_release` make is in one table, but for two of the shared
  modules' own: dpkg's list of packages, and Docker's version. Each refusal
  says what was found, why it matters and what to do. *(Proposed, #3662,
  awaiting the Administrator)* It leaves out the supported releases, which
  [HT-R-002](#checks-and-refusals) asks of every refusal: another release
  would put none of these right, and the core has already checked the
  server's own. What it checks depends on what is on the server
  ([HT-R-013](#re-runs)):

  | Check | New | Unfinished | Repair |
  |---|---|---|---|
  | a sign of a site | refused | – | – |
  | the site already in use | – | refused, *(Proposed, #3681)* unless it is this install's own | – |
  | *(Proposed, #3668)* provisioning begun by another release | – | refused | – |
  | Docker stopped, or gone with containers left | refused | refused | – |
  | anyone who would be cut off | refused | refused | refused |
  | other Docker packages, an older Docker, TCP 80 and 443 | refused | refused | – |
  | a container, memory, disk | refused | – | – |

  - **A site comes first.** If one of the first four rows refuses, only
    those rows are told: the advice of the others (stop what holds port 80,
    remove these packages) would take a site down whose `state.json` was
    lost. Otherwise everything found is told at once.
  - **Signs of a site.** Any one refuses, and all are named, with the advice
    to remove none of them and to put `state.json` back from a copy or ask
    for help: one of provisioning's two marker files in the runtime root
    (`/opt/parishkit`; a site that P-13 lets have another is found by its
    other signs only); the deployment YAML,
    `/etc/parishkit/stewardship-deployment.yaml`; the unit of the one-shot
    networks' `INPUT` drop; a line that names `backup-worker` or
    `backup-uploader` in the system's crontab, a file of `/etc/cron.d` that
    cron reads, or any user's crontab, comments aside; and a container,
    running or not, of the release image, of the Compose project
    `parishkit-stewardship`, or of a service named `mail-dispatch`,
    `backup-worker` or `backup-uploader`.
  - **A runtime root that is not empty,** with no marker, is refused with a
    message of its own: the older ParishKit command-line tools use the same
    directory, which is no sign of a site by itself, but provisioning needs
    it empty.
  - **What cannot be known is refused.** A directory or crontab that cannot
    be read, or is a link, may hide a site. So may a Docker that is stopped:
    systemd is asked first, and Docker nothing, since any question starts it
    and whatever ran in it. The refusal says to start it or, where it has no
    such service, first how to finish an install of Docker's packages that
    stopped half-way *(Proposed, #3665)*, then how to remove Podman's
    `docker` command. With no Docker, containers left in
    `/var/lib/docker/containers` are refused, saying to install Docker
    Engine so that they can be looked at. A Docker that is just starting or
    stopping, or a lookup that gives no clear answer, fails the check.
  - **A first install that did not finish** is refused if the setup wizard
    was completed, as the database in the running `postgres` container says,
    in a session that can change nothing. A database without its tables is
    not in use. One that is stopped is refused with the command that starts
    it, and one that gives no answer with the command that shows its log. Of
    two containers the refusal says to start or remove neither, since a
    second database on the same data would ruin it. Data in the runtime
    root's `run/persistent/postgresql` with no container is refused too.
  - *(Proposed, #3681)* **A site set up before its install was recorded.** A
    new site can be used from `first_start` on, but is recorded only after
    the checks that follow, and its certificate may take a while. If the
    setup wizard was completed meanwhile, the unfinished install goes on, and
    the run says that the site is set up already and only the installation is
    left to finish. The database is asked first, as above. Then the
    bootstrap's record, `config/deployment/bootstrap.json` in the runtime
    root, must have `version` 1, the `state` `materialized`, and as
    `deployment` the install ID in the mark. Its other fields are not
    compared here.
    - The record belongs to the images' user. So it is read with no link
      followed on the way from the root's own parent, must be a plain file
      with one name and at most 64 KiB, is parsed strictly, and none of it is
      told.
    - A record that is missing, cannot be read or says anything else leaves
      the refusal as it was, in the same words. Every other check of an
      unfinished install still holds, another release's refusal too.
    - `setup` then changes no data: provisioning and the static files are done,
      and a credential file in place stays unless another is given (below).
    - The later hooks see a first install (their `state` has no `release`), so
      `first_start` must run no bootstrap or database command on such a site,
      and `handoff` must ask whether the wizard is done before it says to go
      through it.
  - *(Proposed, #3668)* **Another release's first install** (why:
    [a newer installer](#the-install-sequence)). Once one of provisioning's
    two marker files is in the runtime root, only an installer of the release
    in the mark goes on. Any other is refused, naming that release and saying
    to ask for help if its installer cannot finish either. That installer may
    finish the install even if its release was withdrawn since
    ([P-5](#resolution)). Until then a newer one may go on. A site already in
    use that is not this install's own is told instead, alone.
  - **Nobody is cut off.** The site's networks have three fixed ranges
    (172.29.240.0/24, 172.29.241.0/24 and 172.29.242.0/24), and the `INPUT`
    drop is for the last. A route or an IPv4 address of the server that
    overlaps one is refused, once for each interface, and so is an SSH
    connection now open that comes from one, an IPv4 address written in IPv6
    form included. Default routes do not count, nor any broader than /8,
    which a VPN writes in place of one; nor, on a server where a site was
    begun, the networks Docker made (`br-` and 12 digits), most likely the
    site's own. An SSH connection from 172.17.0.0 to 172.19.255.255, which
    Docker gives its first three networks, is refused too: Docker cannot see
    a network behind a gateway, so it would take the range and cut the
    connection. One from the network of an address of the server's own
    passes, since Docker takes no range that such a network is in; the
    addresses of `docker0` and of the networks Docker made do not count. So
    does any on a repair with Docker running, whose networks are there
    already. Not seen are SSH by another program than `sshd` (Tailscale's,
    Dropbear, a console in a browser), a network nobody is connected from
    during the run, and ranges Docker takes after its first three.
  - **Docker.** Refused, with the command that removes them, are the
    packages Docker's install page for Ubuntu says to remove first
    (`docker.io`, `docker-compose`, `docker-compose-v2`, `docker-doc`,
    `docker-buildx`, `podman-docker`, `containerd`, `runc`), and Docker as a
    snap. So is a Docker Engine below the updater's floor, with the command
    that upgrades Docker's own packages. The installer removes and upgrades
    none itself, since that stops what runs in it. The advice is to use
    another server if anything in the packages is needed, and else to
    remove the containers first, or the next run refuses those left (above);
    after a first install that did not finish it says to leave the site's
    own, without which nobody can tell whether the site is in use. A
    repair does not look: the updater accepts Ubuntu's Docker. An active
    `nftables` service is a warning, since its rules usually begin by
    removing Docker's.
  - **Ports.** A program that listens on TCP 80 or 443, at any address, is
    refused by name. If it may be SSH, the message says to move SSH first,
    never only to stop it. The site's own Caddy may hold them after a first
    install that did not finish, through Docker's proxy or Docker itself.
  - **What the server needs** *(Proposed, #3662: the numbers are not
    measured yet, and await the Administrator)*: at least 3.5 GiB of memory,
    with a warning under 7 GiB; at least 20 GiB free on each filesystem that
    is to hold the runtime root, Docker's data or containerd's; and not a
    container (LXC, WSL), where Docker and `iptables` may not work.
    HT-R-021's combined minimums are not built: the only other product runs
    on Podman, so its server is refused already.
  - **Other containers** *(Proposed, #3662, awaiting the Administrator)* are
    allowed, with a warning that names them.
  - *Test:* on a fake host: each sign alone; each limit just under and at
    it; a stopped Docker is asked nothing; every call is one of the table's
    or the shared two, and nothing is written. The runtime root, the
    database's directory and name, the project and the services are held to
    the golden Compose file of a production site; the markers, the ranges,
    the YAML path, the unit's name and the setup question to the code that
    owns them. Nothing holds what belongs to the system: Docker's list of
    packages, and the paths of cron, the snap and Docker's data.
- **`running_release`** for a repair *(Proposed, #3662)*, in the same
  module: the image that the running `web` container of `state.json`'s
  project was made from. With no Docker, a stopped one or no running `web`,
  nothing runs, which the repair puts right; the updater's own hook fails
  there. Two such containers, an image that is no release's by digest, or a
  Docker that is just starting is a failure.
- **`questions`:** the public DNS name (an A record to this host and no
  AAAA record, as
  [production ingress](../stewardship/operations/spec.md#production-ingress-and-tls)
  requires), the initial Administrator's Google address, the Google OAuth
  client JSON and the backup public key (P-19). *Decided (2026-12-22,
  #3216):* the operational alert recipients are not asked for: alerts
  already go to every Administrator. The checks below are in
  `parishkit.stewardship.host.install_questions`, each at least as strict
  as the site's own of the same value, but for the numbers in the backup
  key (below). *(Proposed, #3685)* On every run the hook is told which files
  are in place and which answers an earlier run used for good; only on a
  repair, that the product is installed.
  - *(Proposed, #3655)* **The public name** is held to the form of
    [Sync's portal name](../sync/host-tooling/spec.md#the-installer),
    shared in `parishkit.hosttools.names`, and saved in lowercase. It is
    then looked up twice with `getent`, each time-limited. No IPv4
    address is refused, saying that the A record may be missing or this
    server's DNS failing, since `getent` cannot tell them apart; so is a
    lookup with no clear answer. An IPv6 address is refused with the
    reason (all IPv6 visitors would seem to be one, and so share the
    sign-in limits), but for an IPv4 address written in IPv6 form. A lookup
    that finds no address at all there, or gives no clear answer, is a
    warning that this could not be checked: `getent` may find none on a
    server with no IPv6 of its own, whatever the name has. The summary shows
    the IPv4 address, to compare with the server's public one, and warns if
    it is not a public address; a loopback one is told as the server itself,
    most likely from its hosts file, so that DNS was not checked.
  - *(Proposed, #3655)* **The initial Administrator** is one plain email
    address, of at most 254 characters, saved in lowercase. The question
    says that it must be a Google account and that this is not checked.
  - *(Proposed, #3655)* **The Google client** is taken as the two-field
    file the site reads or as Google's own download, both fields under
    `web`; the answer is the two-field form of either. A byte-order mark
    before it is ignored. A desktop client, a service account's key and the
    local test placeholder are refused. So are two values that look
    swapped, a secret with the ID's usual ending or an ID with the start of
    Google's newer secrets (`GOCSPX-`), before the ID, then the secret, is
    shown. A secret that is part of the client ID is too, since it must be
    hidden and the client ID, which the summary shows, must not. A missing
    secret is told as one that Google gives only when it is created. A
    client ID without Google's usual ending is a warning, and so, in the
    summary alone, is a download that does not list
    `https://NAME/admin/oauth/callback`: it may be older than Google's
    settings.
  - *(Proposed, #3655)* **The backup public key** is one PEM block of at
    most 4,096 bytes holding an ML-KEM-1024 key, told by its length and
    its fixed first bytes. A file that holds a private key is refused
    first, saying to delete it from the server and make a new pair, since
    that key counts as exposed. It is known by its label or, without it or
    under a public key's, by how the common private keys start (PKCS#8,
    encrypted or not, and the older RSA and EC forms), in base64 or not; a
    raw key without such a start is only refused as no public key. The
    summary shows the key's fingerprint, as the runbook's command prints
    it, to compare. The image's `backup-key-check` proves the key itself,
    in `setup`. With no key in place, an empty answer gives P-19's steps; on
    an installed server it says to give the same key again, since the
    backups made so far need its private half.
- **`runtime`** *(Proposed, #3656, moved from `setup`)*: Docker Engine and
  Compose at the required version floor. *Decided (2026-12-22, #3216):* on
  Ubuntu too they come from Docker's own repository, whose signing key the
  installer pins, not from Ubuntu's packages, whose security fixes
  come much later. *(Proposed, #3665, the details)* It is in
  `parishkit.stewardship.host.install_docker`. It removes and upgrades no
  package and undoes nothing when it fails. Stopped anywhere, it goes on in
  the next run, but for one case: apt stopped with Docker's command there and
  its service not yet. The checks of the server then refuse the next run,
  unless it is a repair, and say how to finish that install first (above).
  In order:
  - **Docker's settings.** `/etc/docker/daemon.json` with `iptables` set to
    `false` is refused, before anything is installed: without its firewall
    rules, containers reach nothing. So is one with `userns-remap` set,
    which changes the users of the containers: the site's services run as
    fixed users and could not use their own files. So is a file there that
    is a link, too large or not whole JSON. `iptables` given on Docker's
    command line is not seen; `userns-remap` is, once Docker runs (below).
  - **The packages** are the five that Docker's install page for Ubuntu
    names: `docker-ce`, `docker-ce-cli`, `containerd.io`,
    `docker-buildx-plugin` and `docker-compose-plugin`. With all five there
    and no source of this installer's, they are used and no source is
    added: somebody else chose where they come from. A source of this
    installer's that was deleted is therefore not put back by a repair,
    since nothing on the server tells the two apart: dpkg does not record
    where a package came from. Otherwise `parishkit-docker.sources` is
    written or put right ([Distribution layer](#distribution-layer)), and
    those missing are installed. A source of Docker's that somebody else
    added is refused then, by name. Of a Docker only partly there, apt may
    bring a package up to date if a missing one needs that.
  - **Ubuntu's own Docker** (`docker.io`), which only a repair can meet, is
    left as it is with no source added, since the updater accepts it.
  - **The suite** is `noble` on Ubuntu 24.04 and `resolute` on 26.04, from the
    module's own table, never from the server's text; another release is
    refused. The updater does not accept 26.04 yet, and this changes nothing
    there.
  - **The key** is in the package, in `docker_key`. A test computes its
    fingerprint and compares it with the one Docker's install page gave
    until 2021, `9DC8 5822 9FC7 DD38 854A E2D8 8D81 803C 0EBF CD88`. When
    Docker changes its key, a new installer release brings it, and a repair
    rewrites the source.
  - **A failed fetch** says that the server may not be allowed to reach
    `download.docker.com`, and whom to ask, beside apt's own words: apt's
    update can end well without a source it could not reach, and its install
    then finds no such package.
  - **The service** is enabled and started, always, which changes nothing
    where both are so already. On a repair that starts a stopped site too.
    Then Docker Engine and Compose are held to the updater's own floors,
    with the command that upgrades Docker's own packages, or, for Ubuntu's
    Docker, the updater's advice. A rootless Docker, which root's client may
    have been set to ask, is refused, and so is one that changes the users
    of its containers, wherever that was set.
  - **What the person is told:** what was installed; and who is in the group
    `docker`, whose members are root in effect, and how to take somebody out
    (nobody is added). Docker's later updates are told of at the end
    (`handoff`); who installs them is not decided yet (#3216).
  - *Test:* on a fake host, with the real package layer: the whole source
    file for each release; each state of the packages; a run killed at each
    file operation and before and after each call, then finished by the
    next; and every call but the layer's lookups one that the lock holder
    accepts.
- **`fetch`** *(Proposed, #3659)*: each image pulled by its digest, unless
  Docker has it; then the updater taken out of the application image.
  *(Proposed, #3685)* It is the updater's own code (`before.fetch_updater`),
  from a container that never starts. The host half stays in the image: no
  hook of the installer uses it. The run says first how long this can take.
- **`setup`** *(Proposed, #3668 and #3674)* is
  `parishkit.stewardship.host.install_setup`, with what it puts outside the
  runtime root in `install_server`. Each step looks before it acts, in this
  order, but for the deployment UUID, which is only used, and the one-offs,
  which are told of together:
  - **The backup key's check** *(Proposed, #3674)*. A key that was given is
    first checked by the image's own `backup-key-check`, before anything of
    the site is written. It reads a copy in the run's working directory,
    removed again after it. A key that it refuses stops the run, which says to
    copy the key again from where the pair was made. The check's own reason is
    not shown: its words are for the portal's page, where a key is pasted.
  - **The deployment UUID** is the install ID (HT-R-014), which the shared run
    keeps in the mark. The hook gives `state.json` the fields `project`
    (`parishkit-stewardship`), `root` and `yaml`.
  - **The runtime root,** `/opt/parishkit`, is a directory of user and group
    10001 with mode 0700. An empty one with another owner or mode is made
    anew. One that holds anything goes on only with one of provisioning's
    markers and the right owner and mode. Any other, or a link, is refused.
  - **The deployment YAML,** at `/etc/parishkit/stewardship-deployment.yaml`,
    root's with mode 0644, holds what the
    [runbook](../../guides/stewardship-deployment-runbook.md#before-you-start)
    lists for it. The site's parser has no field for the UUID, so a comment
    has it. One that is there must have each of the installer's lines once,
    under the same keys. Settings that a person added are kept, and the run
    names them; blank lines and other comments do not count. It is refused if
    one of the installer's lines is missing, different or set again, naming
    the key, what is there and what was expected, and never saying to replace
    the file. So is one with a line whose place only a YAML parser could tell,
    such as a text of several lines, and one that not every user may read.
    One difference is written over: the public name, before provisioning has
    begun, in a file that is otherwise exactly what the installer wrote.
  - **A setting that moves something is refused** *(Proposed, #3674)*, whatever
    its value, so every path below is a fixed one. The refusal says to take
    the setting out, unless Stewardship has already run on the server.
    - **Always,** `deployment.runtime_network.offline`: the firewall rule is
      for the usual block, the one that `host_checks` proved to cut nobody
      off.
    - **Until the site is installed,** every setting that is a path: those
      under `deployment.paths` but the root, `deployment.secrets`, and the
      `password_file`, `password_files` and `download_password_file` of
      `deployment.postgres` and `deployment.valkey`. `provision-runtime` is
      given the runtime root alone, so with a path outside it, it would fail
      once it had begun, and it then goes on only with the same settings.
    - **On a repair,** only those that move what the repair itself places:
      `deployment.paths.credentials`, `deployment.secrets.google_oauth` and
      `deployment.secrets.backup_data`. It provisions nothing, so every other
      one, such as a backup folder on a larger disk, is kept and told as any
      added setting.
  - **`provision-runtime`** runs unless its completed marker is there. The
    marker does not hold the UUID, so it is held to the public name, the root
    and the image, and refused if one differs. One cut short is run again and
    goes on by itself.
  - **`collect-static`** fills `cache/static.next`, as in an upgrade. Then
    all in it is flushed and it is renamed to `cache/static`, which only an
    empty directory may hold. So a tree in place is always whole, and of this
    image. A `static.next` that an earlier run left is moved to
    `cache/static.unfinished-RUN`, never deleted, and the run says so.
  - **The credential files** *(Proposed, #3674)*, the backup public key and
    then the Google client, are `credentials/backup_data/credential` and
    `credentials/google_oauth/credential` in the runtime root, each of user
    and group 10001 with mode 0600, in the directory that provisioning made.
    Each is written atomically through its directory's descriptor, with no
    link followed, since the directory belongs to the images' user. What a
    stopped write left there is removed first, since the site refuses a
    directory that holds it. A file that is right stays. One with the right
    content but another owner or mode is written again.
    - **Another Google client** than the one there is replaced, after the run
      says so.
    - **Another backup key** than the one there is refused: it is never
      replaced or removed, since a backup may have been made with it. The
      refusal says to give the first key again, or a copy of the file there.
      The same key with other line ends is not another, and the file stays.
    - **A missing or empty file** for which none was given is refused, asking
      for it.
    - **A file with a second name** is refused if none was given, since a link
      could bring in any file of the server. One that was given is written as
      a file of its own.
    - Nothing of the Google client is in a call, a message or the log.
  - **The one-shot networks'
    [`INPUT` drop](../../guides/stewardship-backup-runbook.md#the-hosts-input-drop)**
    *(Proposed, #3674)*, which Production requires from the contract release
    on. On the RHEL family, where `iptables` is deprecated in favour of
    nftables, the rule's form is to confirm on a real RHEL 10 image in the
    platform-layer PR. The unit's text is in
    `install_server`, and a test holds the runbook's to it. A unit that is
    missing is written, and one that differs is written again, saying so. Then,
    each time, `systemctl` is given `daemon-reload`, `enable` and `restart`,
    which puts back a rule that is gone or no longer first, and finishes a run
    that stopped after it wrote the file. The unit removes the old rule before
    it adds the new one, so a failed `restart` says that the rule may be
    missing now. Last, the first `-A INPUT` line of
    `iptables -S INPUT` must be the rule, in the words that the upgrade looks
    for. The upgrade also accepts harmless rules before it. Right after a
    restart there are none, so this is stricter and simpler, and whatever it
    accepts the upgrade does too.
  - **The status directory** *(Proposed, #3674)*,
    `/var/lib/parishkit-stewardship/status`, is made of root with group 10001
    and mode 0750, as the upgrade makes it. One of another owner or mode is
    refused with the two commands that put it right, and never replaced,
    since a site that runs holds a mount of it.
  - **The policy directory** *(Proposed,
    [#3214](https://github.com/epiphany40223/parishkit/issues/3214))*,
    `/etc/parishkit-stewardship/policy`, is made of user and group 10001 with
    mode 0755, in a parent of root's with mode 0700, as the upgrade makes them
    ([why](#stewardship)). Either, if of another owner or mode, is put right,
    not refused, the parent first, since ones made by hand or by Docker are
    root's; what is in them stays as it is, and neither is ever replaced. A
    link or a file at either name is refused.
  - **The one-offs** run from the verified image by digest, held, each with
    its runbook's command (for
    [the first two](../../guides/stewardship-deployment-runbook.md#commands-and-generated-paths),
    for [the key](../../guides/stewardship-backup-runbook.md#installing-the-public-key))
    but for two things: nothing is pulled, and a fixed name takes the place
    of `--rm`, so that the next run first removes a container that outlived
    the run that started it. The key's check also mounts the one file, not
    its directory, and runs as user 10001, as the others do.
  - **A repair** compares the YAML, at `state.json`'s path. One that is
    missing is refused too, since a person may have had more in it. It then
    sees to the credential files, the unit and the two directories as a first
    run does, and checks a key that was given. The root's own owner and mode,
    the markers and the static files are not looked at.
  - *Test:* on a fake host, a run killed at each operation on a file and at
    each moment of each call is finished by the next, which leaves the same
    files, unit and rules, a static tree moved aside and an atomic write's
    leftover excepted (but never a credential's), and a third run changes no
    file. The YAML goes through the site's own parser, and provisioning's
    record of it is what the hook reads. The Google client goes through the
    site's own reader, and its secret is looked for in every call and message,
    also of runs that fail at each operation on a file.
- **`first_start`:** the first deployment's order
  ([the runtime guide](../../guides/stewardship-runtime.md#first-database-and-application-startup)).
  *(Proposed, #3679)* It is `parishkit.stewardship.host.install_start`, which
  makes these calls in this order, always with `compose.json`, each held and
  with its own limit. It says once how long they can take, and before each
  what the run now waits for:

  | Call | Limit |
  |---|---|
  | `up` of `postgres` and `valkey` | 3,000 s |
  | the commands of that guide's steps 2 to 6, on a first install only: `database-roles`, bootstrap `prepare`, `migration`, `database-grants`, bootstrap `import` | 1,800 s each |
  | `up` of `web` | 3,000 s |
  | `up` of every other service that runs all the time, but Caddy | 3,000 s |
  | `up` of `caddy` | 3,000 s |

  `web` starts alone, since they all load the same program and would slow each
  other down on a small server. Caddy starts last, so nobody meets a site that
  cannot answer, and none of Let's Encrypt's few tries is spent on one. Each
  `up` waits up to 900 s for health, pulls nothing and starts no service that
  it does not name. The other services are those that
  `docker compose config --services` lists, asked before anything starts:
  every one without a profile. `health` reads the same list, so an installer
  and an image that do not start the same services still agree
  ([#3901](https://github.com/epiphany40223/parishkit/issues/3901)). A list
  without one of the four above or without any other service is refused, and
  so is a one-shot command in it, which only a profile keeps from running. The
  five commands run as `setup`'s one-offs do, in a container of a fixed name.
  The hook's own limit, 22,500 s, covers all its calls together, with the
  questions and the removals. Then comes the cron file.
  - **Where the site is** is asked before the commands, never remembered: of
    the bootstrap's own record (`config/deployment/bootstrap.json`), and of
    the running database, in a session that can change nothing: whether
    `stewardship_system_configuration` has its row. The record alone would
    not do. The import commits that row before it changes the record, and from
    then on `database-roles`, `migration` and `database-grants` ask for a
    recent backup, which nobody could have. The database is asked over TCP
    first, for up to 50 s, whether it takes connections. In an empty folder,
    PostgreSQL's image first runs a temporary server on its socket alone,
    which the service's health check takes for the real one.

    | The record says | The row | The commands that run |
    |---|---|---|
    | nothing (it is missing), or `provisioning` | missing | all five |
    | `provisioning` or `retiring_journals` | there | `import`, which goes on by itself |
    | `materialized` | there | none |
    | any other pair | | refused |

    All five run again after a stop between them. This rests on
    [#3682](https://github.com/epiphany40223/parishkit/issues/3682): before
    it, a second `database-roles` was always refused by the database's own
    login rules, so it has to be in the first release that has this hook.

  - **What is refused before anything starts:** a runtime root, or a folder in
    it that is looked at, that is missing, a link or not to be read; one with
    no `compose.json`; an empty database folder beside any record, since the
    bootstrap writes its record only once there is a database, and a start
    would make a new, empty one; a record that cannot be read, or that names
    another deployment ID or first Administrator than this installation's; a
    `compose.json` for another image than the verified one; a root that is not
    `/opt/parishkit`, since only there does this hook look; and, on a repair,
    a record that is missing or says anything but `materialized`. The
    messages say to delete nothing, and for missing data to see whether its
    disk is there or to restore a backup.
  - **What is refused with only the database and Valkey running:** a pair that
    the table does not have, a row with another deployment ID, a restore that
    is not finished, and a database that does not answer clearly within its
    time limit, which never counts as "no".
  - **A restore that is not finished** is one that `pk-restore`, or a person
    with the backup runbook's steps, loaded, going by the comment that the
    load leaves on the schema, but whose review never began, or
    one whose review is still open. The other services could then send emails
    again that the site sent before the restore. The refusal says which of the
    two it is, that nothing in the database was changed, and where the
    [backup runbook](../../guides/stewardship-backup-runbook.md#restore-for-real)
    goes on from there. Not seen are a restore, by the script or by hand, that
    stopped after it had put the files back but before it had loaded the
    database, and a restore by hand of a set whose release has no Restore
    review: its comment begins with `by-hand`.
  - **A power cut while PostgreSQL makes its files,** a matter of seconds,
    leaves a folder that no later run can use, and every run then stops at the
    database. The installer does not empty it. Without a bootstrap's record
    the message says that a site that was never in use has no data to lose.
  - **A repair** makes the four `up` calls and none of the commands. It also
    starts what a person had stopped, and says so. Compose makes a container
    again only if its service in `compose.json` or its image has changed, so
    one that runs and has not changed goes on, and Caddy is left alone. A
    newer Docker Compose, or debug logging switched on or off since, can still
    have containers made again. That does no harm: the certificate is on the
    disk.
  - **The Google client** is a file that `web` holds from its start, and
    Compose does not see it change. So its SHA-256 on the disk is compared
    with the one inside a running `web`, on each run. If they differ, `web`
    alone is made again. No hash is told or logged. The backup key is read
    anew by each backup, and nothing else that a container holds is changed by
    this installer.
  - **A call that fails** stops the run with the last two lines it wrote.
    After an `up`, the message also says how to look at the containers, and
    that `docker restart` may help one that runs but stays unhealthy, which
    `up` leaves as it is. Each run first removes a one-off container that an
    earlier one left.
  - *Test:* on a fake host whose commands refuse where the site's do, a run
    killed at each operation on a file and at each moment of each call, the
    command ending there or going on without it, is finished by the next,
    which leaves the same files, database and containers, with Caddy made
    once. Every service, path and option is held to the golden Compose file
    of a production site, the runtime guide and the command's own list of
    options. The question about a restore is held to `pk-restore`'s text and
    the site's models, and the wait to the golden health check.

  *(Proposed, #3677)* **The backup's cron file** (P-8) is the hook's last act,
  in `parishkit.stewardship.host.install_cron`:
  - **The file** is `/etc/cron.d/parishkit-stewardship`, root's with mode
    0644, written atomically. cron skips a name with a dot: this one has
    none, and the temporary file's has, so cron never reads half a file.
  - **Its lines** are the backup runbook's, run as root: the
    [scheduled backup](../../guides/stewardship-backup-runbook.md#the-nightly-backup)
    at 11:17 and 23:17, the request mode every five minutes and
    [the uploader](../../guides/stewardship-backup-runbook.md#the-uploaders-cron-line)
    every five minutes. The file sets its own `PATH`. The output is appended
    to `/var/log/stewardship-backup.log`, where the upgrade records its own
    backups; nothing rotates that log yet.
  - **The times** are by the server's own clock, since Ubuntu's cron has no
    time zone per file. Where that clock changes for summer time, two
    backups are once 11 and once 13 hours apart each year, well within the 24
    hours of the overdue alert.
  - **The Compose file** they name is `compose.json`, from the first day on.
    The three that provisioning renders differ only in the name of the
    worker's settings file, and those two settings files are the same, so the
    lines never have to change.
  - **A file that is there** is never written over, on a repair either. One
    that is not exactly the installer's text, or is a link, not root's or
    writable by others, is left alone and named with a warning: somebody may
    have switched the backups off for a restore. The warning says how to get
    the installer's own back. A missing one is written, on a repair too, and
    the run says when the backups now start. With no `/etc/cron.d` the hook
    fails, saying to install cron.
  - *Test:* the text goes through the upgrade script's own look for such
    lines, and the installer's (`host_checks`); every line is held to the
    runbook, and every service, option and path to the golden Compose file of
    a production site or the code that owns it. The three rendered files are
    compared for every profile, with overrides, a source root and a checkout.
    A run killed at any operation leaves no half file under a name that cron
    reads.
- **`health`:** the Admin sign-in page `/admin/login`, where only a 200
  is an answer, with `pk-stewardship health` run inside `web` as its own
  check. Caddy denies `/health/` publicly (the deployment runbook's
  [first installation](../../guides/stewardship-deployment-runbook.md#first-installation)).
  Not `/` ([#3660](https://github.com/epiphany40223/parishkit/issues/3660)):
  a healthy site answers 503 there while the Family portal is closed, in a
  restore review and before setup, as Caddy's maintenance page does. The
  host half asks up to six times, 5 seconds apart, each for at most 20
  seconds, and fails only when the last try fails. *(Proposed, #3661)* The
  updater's `page` hook gives the same page, at the `public_origin` of the
  web service's rendered settings, for `--record-running` alone: an
  address without `https`, with a port other than 443 or with no public
  DNS name is no answer.
  - *(Proposed, #3680)* **In an install** the hook is in
    `parishkit.stewardship.host.install_end`. It only looks, in this order,
    and stops at the first look that finds something:
    1. Every service of the Compose file without a profile runs, and is healthy
       if it has a health check. One-offs, such as a backup, do not count. One
       that ended, is missing or is unhealthy is told at once, with the command
       that shows its log. One that is still starting, or that Docker starts
       again and again, is asked for again every 5 seconds while at least 150 of
       the hook's 300 seconds are left. Then the first is told as still starting,
       not as failed, with the advice to wait ten minutes, and the other as
       stopping and starting again.
    2. What the updater's own check finds (`before.check_serving`): each service
       of the product's image runs once, from this release's, the scheduler
       without debug logging and with its database logins. The advice is to
       wait ten minutes, *(Proposed, #3686)* to run the installer again, and
       only then to ask for help, since a busy server fails this look too.
    3. `pk-stewardship health` inside `web`. With status 1 the checks that are
       false are told by their names. Status 2, a refusal to look, is told at
       once. After any other failure it is asked again every 5 seconds while at
       least 90 seconds are left, and the run says once that it waits.
  - *(Proposed, #3680)* **`page` in an install** is the sign-in page at the
    public name that was given. `page_advice` names what keeps a certificate
    from coming: the name's A record, an AAAA record, and ports 80 and 443 in
    the hosting company's own firewall or a router.
  - *Test:* each look failing alone; each exit status; a warning of Compose's
    in each of its lists; a slow service that gets well, one that does not and
    one that fails meanwhile; the time left after the longest wait. The services
    are the golden Compose file's.
- **`handoff`:** *(Proposed, #3680)* in the same module as `health`; no line
  holds a secret or anything that lets its reader in. Whatever it does not
  name is the setup wizard's:
  - **First,** what is wrong with `/health/live` and `/metrics`, which are for
    the server's own use: a visitor's request, made as HT-R-027 asks for a page,
    must be answered 404. Not `/health/` itself, which is no page and always
    answers 404. A 404 shows that visitors are kept out, not whether the web
    proxy or the application did it. They are asked for here and not in
    `health`, when a new site may have no certificate yet. An address that could
    not be asked for is said too.
  - **After a repair,** what changed: that every service runs, also any that
    somebody had stopped; a Google client that was given, with the advice to try
    it; a backup public key that was given.
  - **After every run,** the steps that are left, numbered in their order:
    1. open the sign-in page from another computer and sign in as the first
       Administrator;
    2. finish the setup wizard, its step Off-site backups too: without copies to
       Google Drive the backups are lost with the server, and no update installs
       (P-8);
    3. try a backup on System health and see that it is there (cron looks for a
       request every five minutes);
    4. have an outside uptime service watch the site's
       [`/status`](../stewardship/operations/spec.md#status-for-an-outside-monitor)
       and its certificate;
    5. *(Proposed, #3685)* if the Google client's file was given, delete that
       file, which holds a secret;
    6. save, where the backup's private key is kept: the public name, the
       deployment ID, the runtime root, the Compose project, the release with
       its image, and a copy of the YAML.

    Then that the server's own security updates, and Docker's, are a person's to
    install every month, Docker's at a quiet time, as the backup runbook says. A
    first install's text is 31 lines on a screen of 80 columns.
  - **What is done is left out,** as the database says it. If the setup wizard
    was finished, turning on the copies to Google Drive takes the place of the
    first two steps, or nothing does if they are on, which is said. A first
    install asks this too, since its site may have been set up before the
    install was recorded (`host_checks`, above). A question without an answer is
    said, and its steps stay. Steps 3, 4 and 6 are never left out: nothing
    here knows whether they were done, and a repair may follow a run that ended
    before it could say them.
  - *Test:* the whole text, with and without what is done, after either kind of
    run, and its length; an unclear or missing answer; an inner address that is
    not closed; no secret in any line; every address, page, button and guide's
    heading held to the site's source or the guide, and what to keep to the
    [runbook's list](../../guides/stewardship-deployment-runbook.md#first-installation).
- **What a re-run may change.**
  - **The OAuth client JSON,** whose redirect URIs must name the same public
    origin; *Proposed, #3655:* a download that does not list it is warned
    about, not refused, since it may be older than Google's settings, and a
    two-field file, which lists none, cannot be checked.
  - **The public name** until any Family mail has been sent (asked of the
    running release, read-only; an answer that cannot be had counts as
    sent), and **the initial Administrator's address** until the setup wizard
    has run. *(Proposed, #3655)* Until a later piece can ask the running site,
    both stay fixed once Stewardship is installed, and a re-run whose saved
    answers lack either is refused.
    - Emailed Family links carry the public origin, and the Google OAuth
      client's redirect URIs name it, so changing it breaks links already sent
      and every sign-in. The refusal says why, and it or the confirmation
      names the redirect URIs to update. Moving an installation that has sent
      Family mail to another name is a documented manual procedure in the
      deployment runbook, never an installer answer.
    - If the first Administrator's address was mistyped, so that nobody can
      sign in, the way back is
      [offline Admin-access recovery](../stewardship/operations/spec.md#offline-admin-access-recovery),
      which works before the setup wizard has run too; the refusal names it.
  - **The backup public key** only by the backup runbook's
    [Replacing the key](../../guides/stewardship-backup-runbook.md#replacing-the-key),
    which the refusal names; one whose file is missing is asked for again. The
    deployment UUID and the Compose project never change (HT-R-014).
  - *(Proposed, #3668)* **In a first install that did not finish** the public
    name is fixed once provisioning has begun, since provisioning goes on only
    with the same settings, and the first Administrator's address once the
    site has recorded one (`config/deployment/bootstrap.json` in the runtime
    root). Both are shown with the reason and not asked. The Google client may
    still be changed, and the backup key until its file is in place
    *(Proposed, #3674)*.
  - *(Proposed, #3685)* **An equal answer given again** changes nothing and is
    accepted (HT-R-013): the public name and the address in any letters, the
    key by its content, compared with the file in place.
  - *Test:* a re-run with a new name is refused on a fake host whose
    running release reports Family mail sent, and when the question
    fails; it goes on when none was sent. A key that differs from the one in
    place is refused, and the same one with other line ends is not.
- **P-19, the backup key.** *Decided (2026-12-15, #3216):* the
  installer accepts an existing public key only; without one, it
  prints the steps for making the pair on a separate computer
  ([making the pair](../../guides/stewardship-backup-runbook.md#making-the-pair))
  and stops at that question, to be run again.
- **Confirmed on Ubuntu 24.04** *(Proposed, #3688)*, first on 2026-12-22 and
  again by each run of the [whole install in CI](#periodic-installer-tests):
  - a whole install and a repair, with the real programs;
  - **`runtime`:** that apt takes the source and its key;
  - **`setup`:** that the image takes the three calls and can read the key's
    copy, whose directory on the server is root's alone; and that the rule is
    first in `iptables -S INPUT` with ufw on;
  - **`first_start`:** the whole order with the rendered login rules; that the
    wait ends on a first start, though the login rules let nobody in over that
    address; that PostgreSQL takes the three questions, the one about a restore
    answering `none` on a new site; that today's Compose leaves an unchanged
    container alone; and that `sha256sum` in `web` reads the file;
  - **the cron file:** that cron takes it and starts the two lines that are due
    every five minutes;
  - **`health`:** the words of `docker compose ps --format json`.
- **To confirm in a container or on a real Ubuntu server** before the installer
  ships:
  - **`host_checks`:** the words of `ss`, `ip -json`, `getconf`,
    `systemd-detect-virt` and `docker ps`; that the SSH session of whoever runs
    the installer is seen; which ranges Docker takes and leaves out; whether
    root's Docker client, if it was set to another server
    (`docker context use`), would ask that one; and the memory and disk that a
    site uses;
  - **`questions`:** what `getent` gives for a name with an AAAA record and for
    one without, on a server with IPv6 and on one with none;
  - **`runtime`:** that apt on 26.04 takes the source and its key, that
    Docker's packages start the service, that the commands for an install
    of Docker that stopped half-way finish it, and that `docker info` answers in
    these words;
  - **`setup`:** how long the image's three calls take on a small server (each
    has 10 minutes);
  - **`first_start`:**
    - a stop after each of the five commands, and after the import's commit,
      then a second run;
    - that the wait does not end while the temporary server runs; and that
      `timeout` in the image ends it;
    - that the question about a restore answers `none` after a review was
      ended, `loaded` after `pk-restore` loaded a set and stopped, and `review`
      while the review is open;
    - that the oldest Compose allowed (2.24.0) takes these options, and leaves
      an unchanged container alone;
    - how soon an `up` after a failure sees that a service has become healthy;
    - how long each call takes on a small server;
  - **the cron file:** that the twice daily line runs too, that Compose itself
    writes nothing to the log when all goes well (`COMPOSE_PROGRESS=quiet`),
    and that cron runs on a new server;
  - **`health`:** how long the services and `web`'s own check take on a small
    server.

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
    the others: what only a real server can show of Ubuntu 26.04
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
    (iproute2). *(Proposed, #3671)* The `timeout` is the one the host
    half would run: `gnutimeout` where it is there, else `timeout`. The
    installer asks for the same one, once its packages are installed.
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
    `/etc/parishkit-stewardship/policy/update-policy.json`, owned by root
    or by the application's account (10001), as P-9 decided. A run with
    no policy that is not a person's is refused by the resolution itself.
  - The running release is the one `state.json` names. If `web` runs
    another image than that release's record gives, the run is refused,
    naming both.
  - A release marked failed is tried again only by its name, since only a
    person knows whether the cause is gone.
  - Built: the updater's update of itself first, with its hand-off
    ([HT-R-048](#updating-itself-first) to HT-R-052, #3584), and its
    recovery by itself from a hand-off cut short (HT-R-051's **Cut
    short**, #3635), but for the parts those rules mark not yet built.
  - Built: the notices
    ([HT-R-031](#logging-and-status)'s **The refusal notified**, and
    **`notify`** below; #3590, #3619, #3623).
  - Built: going back by itself after a failed change that began nothing
    (**`rollback`** below; #3214).
  - Not built yet, each tracked on its own issue, or on
    [#3214](https://github.com/epiphany40223/parishkit/issues/3214)
    (Stewardship updates) where it has none:
    - the schema comparisons
      ([HT-R-042 and HT-R-043](#checks-before-and-after-a-change),
      [#3591](https://github.com/epiphany40223/parishkit/issues/3591))
      as far as each rule's **Present state** says: the one before the
      change refuses, and the one after it is only logged. *Decided
      (2026-12-22, #3216):* automatic updates may be turned on before both
      count.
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
    online service again (`up`) and ends abandoned, but a resume starts
    nothing and fails (HT-R-047, #3834). The next run's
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
  `prune`, `disk_needs`, `images`, `busy`, `barrier_on`, `barrier_off`,
  `serving` (#3577) and `page` (#3661):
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
  `--resume` makes this check too, unless it needs the last checks alone
  (`recheck`, below), since it runs the host half again whole.
  *Proposed
  (#3549):* also the running release's own upgrade check, which must find
  the database as that release expects. The target's image is not on the
  host yet, so the target's check stays in its host half. *Proposed
  (#4181):* rendering that check also refuses a deployment YAML that was
  changed ([Production upgrades](../stewardship/operations/spec.md#production-upgrades)),
  so the run ends refused with nothing stopped, and is notified once while
  it repeats. The log has all that the image said, since a reason is cut.
  Where the running release is from before this check, the
  target's host half refuses in its step 1, and the run ends abandoned: only
  the scheduler was stopped, and it runs again. Two things it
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
  --keep-build-cache`, with the running and target images protected),
  which leaves the locks to the core
  ([HT-R-033](#host-state-and-locks), #3828).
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
  - **The one-off** *(as built, #3591)* is Compose's own of the `migration`
    service, given the release's image by a second Compose file in the
    run's working directory, never pulled, with no other service started
    and nothing to read on standard input. Its output goes to a file there,
    at most 8 MiB, and is read as untrusted. It has the updater's one-off
    name, so one whose client was stopped is removed at once, or by the
    next run; and `barrier_on` removes it once more before anything stops,
    since Docker may have made it late, and the host half's full stop would
    wait for it with the site down.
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
    off. *(Proposed, #3591)* Now that a difference refuses an update,
    two things stay as they are:
    - Triggers found switched off are logged as not compared, by that
      setting's name, and refuse nothing yet. The image's command answers as
      it does when a reading fails, so the updater cannot tell a finding
      about the database from a failed reading but by its words. Only an
      operator's own hand sets it, and an update went on before too. It may
      become a refusal later, since a migration would then run with triggers
      and foreign keys off: that needs an answer of its own from the
      command, in a release that sites already run.
    - No other stored setting, nor an event trigger, gets a check. None is
      known to have made an update go wrong.
- **Backups during a change:** *Decided (2026-12-21,
  [#3622](https://github.com/epiphany40223/parishkit/issues/3622)).*
  The host half keeps this for itself, run by the updater and by the
  scripted upgrade alike, and the core tests no lock of Stewardship's
  (the extra locks once proposed here are dropped). Only one overlap
  matters: a backup holds the startup interlock shared, and the offline
  step's commands take it exclusively and refuse at once, after
  `phase=offline`, so a backup there would fail a change that changed
  nothing, with the site left for a person. So the host half holds the
  upgrade lock (the
  [operations specification's Backup section](../stewardship/operations/spec.md#backup)
  says what it is) from just after its own backup to the end of its
  run, waiting for a backup that began during its own, within the
  copy's limit, and abandoning with web still serving if one outlives
  it; and, just before `phase=offline`, it tests the interlock and
  abandons, nothing retargeted, if anything still holds it. The rest
  needs nothing: a backup running before the host half starts is
  waited for by its own backup (the scheduled wait for the backup
  lock), and an off-site copy by its wait for the copy lock, both
  before web stops; a backup that would start during the change does
  not start (a scheduled one logs `backup_skipped_upgrade` and the next
  scheduled run backs up as usual; a requested one waits, as for any
  other held lock, and since a change usually outlasts a request's 30
  minutes, one made during it usually lapses); and one after the run is
  an ordinary backup. What is left is an older release's one-off, or a
  person's command, taking the interlock between the test and the
  retarget's own lease, which fails as any refusal at the offline step
  does. That gap is usually seconds, but under the updater it includes
  the flush of the progress file's `phase=offline` line, which may take
  up to that flush's limit (120 seconds) on a slow disk.
- **`busy`:** *Decided (2026-12-14):* busy while a Family send, a task
  run or a message submission is in flight (what `predeploy-check.sh`
  checks today). *Proposed (#3549):* the running image's `predeploy.sql`
  counts them, run read-only in the database's container; a missing or
  malformed count is no answer, so the barrier's checks put the firing
  off ([HT-R-022](#maintenance-barrier)'s **When it cannot tell**; stage
  2's cheap check logs it and goes on, [A run](#a-run)).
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
  scheduler among them (HT-R-047), whoever had stopped it; never in a
  resume (#3834). When that run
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
- **`backup`:** the required pre-upgrade backup, then the upgrade lock
  (#3622), its off-host copy, then the off-site copy lock (#235), both
  locks held to the end of the change.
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
    seconds between TERM and KILL (about 59,700 seconds), rounded up to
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
      failed record no run starts it. *(Proposed,
      [#3834](https://github.com/epiphany40223/parishkit/issues/3834))* The
      log then gives no command that starts services, whatever the last
      phase, since an earlier try may have changed the database: it says to
      start nothing by hand, and to run `--resume` again. It says the same
      in a resume whose host half was cut short without a signal to the
      updater (HT-R-047, "Undoing a run cut short").
    - Otherwise the record is marked failed, as HT-R-046's next run would
      mark it, so that the recovery tools take it
      ([#3550](https://github.com/epiphany40223/parishkit/issues/3550)),
      and the log names `--resume` and `--record-running`.
    - A signal before the host half starts leaves the scheduler stopped,
      as one at the barrier does, for the next run to start.
- **`start`:** `web` and Caddy. **`resume`:** the background services,
  only after the HTTPS check (P-7).
- **`rollback`:** P-7's rules, below. *Proposed (#3214):* it goes back to
  the replaced release by itself only when the change's own report proves
  that this is safe. In every other case it undoes nothing, since a guess
  could lose data: it logs what a person does next, with the command, and
  leaves the site held.
  - **The proof** is the host half's progress file, byte for byte
    `contract=1`, `phase=prepare`, `phase=background`, `phase=stopped`,
    `phase=offline` and `outcome=failed`, a line each, and the change's
    record written accordingly. Each line is on disk before what it names,
    and nothing is written after a line that could not be, so with an
    `outcome` no line is missing, or what it names never began (HT-R-047):
    no migration started, and no background service of the new release. The
    scheduler is the updater's own to start, after `outcome=done` alone.
    The third condition, the previous image's upgrade check, is the host
    half's own first step in a rollback.
    - The report email conversion, which may write to the database, has no
      line, and is no exception. It runs after the target's upgrade check.
      Where that finds nothing to migrate, the database already has
      migration 0171, which refuses one with a digest left to convert, so
      the conversion has nothing to write. Where there is a migration, its
      line comes first.
  - **Left for a person,** so in every doubt:

    | How the change failed | Why |
    | --- | --- |
    | `migrations` or `background` in the file | P-7 |
    | no `outcome` from `phase=offline` on, a damaged file, or a line the updater does not know | a line may be missing, or say more |
    | `resumed=yes`, or any `--resume` | `web` was down before, or an earlier try may have gone further |
    | `phase=online` last, also without `background` | the new release serves: going back would take a working site down |
    | `phase=background` or `phase=stopped` last | nothing was retargeted: the short way back, below |
    | `outcome=done`, then the scheduler failed | the new release's background services ran |
    | a wait for one-off containers failed, or a call could not be stopped | part of the change may still work |
    | the change's record could not be written | the next run would read it as migrated |
    | `web` still runs after the failure, which the file cannot show | a rollback that then failed might start the new release's services |
    | the new release moves Valkey to a newer line | the rollback refuses to move its data back |
    | the new release has a migration of Django's or a library's own, not yet made | the rollback's backup, made in the new image, refuses a database that is so far behind |
    | a signal, or a later run that finds the change cut short | no call may be made, or nobody saw what happened since |

  - **How.** It waits for the project's one-off containers (HT-R-047,
    *When to read it*), then runs the target's host half, which this run
    has already verified and taken out, in its `rollback` mode with the
    replaced release's image. That is the scripted rollback, so it makes a
    new backup first ([HT-R-041](#backups-and-downgrades)). It has the limit, the grace and the
    held locks of the change itself, and reports in `back-progress`, beside
    `change-progress`; both are removed while the next change is fetched.
    Unlike a rollback by hand, it carries the export download window and
    the bulk send batch over
    ([#4082](https://github.com/epiphany40223/parishkit/issues/4082)): the
    replaced release ran with them minutes before, so it knows both. The
    script reads them from the rendered `worker.yaml`, which the failed
    release's retarget replaces whole or not at all, with the same values
    (or the deployment YAML's, where the site had the default). One that it
    cannot read, or that is outside the setting's limits, is left out and
    named in the transcript, and does not stop the rollback; the retarget
    itself still refuses a document that is empty or not a private file.
    Only `outcome=done` counts. Then it starts that release's scheduler
    anew, unless the update found it stopped (`barrier`), and sees the site
    serve. `barrier_off` then has nothing left to do, and asks nothing: a
    failed answer or a signal there would hold a site that runs.
  - **Without the copy.** *Decided (2026-12-28,
    [#4116](https://github.com/epiphany40223/parishkit/issues/4116)):* going
    back goes on without its backup's off-site copy, since a bad link may be
    why the update failed, and would then keep the site down.
    - *Why it is safe:* the backup from the start of the same update is
      off-site, minutes old. **The proof** above shows it: the host half
      writes `phase=stopped`, without `resumed=yes`, only after that copy
      was made, and an update never goes on without it. The host half does
      this in no other mode, nor for a rollback by hand, and the core asks for
      `rollback` only after that proof. After a lost power, or in a
      `--resume`, nothing goes back by itself, so nothing is excused.
    - *Still required:* the backup itself. When the copy did not succeed, the
      script proves the set whole on the server, as for a run without the
      internet
      ([operations spec](../stewardship/operations/spec.md#production-upgrades)).
      A backup that failed or is not whole ends going back, with the site held
      as before.
    - *Its limit* is ten minutes, or what is left of the 45 (HT-R-047, **One
      limit for the copy**) if that is less: twice the longest that the uploader
      waits for a stalled upload, so one stall does not lose the copy.
      With less than a minute left it is not begun.
    - *The copy lock.* Cron may have begun to copy the same set over the same
      link, which can hold the lock for hours. The script waits two minutes
      for it, stops that upload and tries again, twice at most, also when its
      own copy was made. Not covered: an upload of a backup that cron makes
      between the failed update and going back. The updater waits for that
      one before it calls the script, as for every one-off container, and
      after an hour the site is held.
    - *A name that cannot be looked up* does not end it either: the egress
      probe then gets a fixed public address, as for a run without the
      internet, and says so.
    - *The copy comes later.* The uploader's next pass that reaches Drive
      copies the set, as after any outage: it is newer than every set copied,
      and local retention keeps each set for a week and the newest 14.
    - *What is said.* The host half writes `copy=missing`; its transcript, the
      update log and, if going back then fails, the server's own notice say
      that the new backup is not off-site yet, and the first two that the one
      from the start of the update is. In the portal, Home's line on the failed
      update does not: it stays until a newer release runs, long after the copy
      was made. System health's Backups section says it instead, with the time of
      the last copy, and the alert on failed copies opens and ends as for any
      other backup.
    - *Between two releases.* The updater asks for nothing new. One that does
      not know `copy=missing` passes it over, and an older host half still ends
      without its copy, with the site held.
    - *Rejected:* going back without any new backup, which could lose what
      Families entered since the first one if going back failed too.
    - The ways on after a going back that failed still need the link, so "What
      to do next" names the runbook's section on a bad one.
  - **What is said.** The log says that it goes back, and where to follow it;
    then that the replaced release runs again. Only at the run's very end,
    with the mark written and the record gone, does it say that nothing needs
    doing now, that the failed release is not tried again by itself
    (HT-R-032), where to read why it failed, and that a setting must be set
    again only if the rollback's transcript says that it is not kept: the
    updater does not know that itself, so it claims neither. The run ends
    failed, the mark says `rolled back`, and nothing is held. No notice goes
    from the host: the site runs, and its portal tells the Administrators
    ([Stewardship's](../stewardship/background-processing/spec.md#the-servers-updates)).
  - **When going back fails,** is stopped by a signal, or loses its power,
    the site is left for a person as above, the record marked failed, by
    this run or the next. "What to do next" then says that going back had
    begun and names its transcript (`/var/log/stewardship-rollback-*.log`)
    beside the update's. `--resume`, and the scripted rollback followed by
    `--record-running`, are as safe as after any failed change, however far
    going back came, since no migration and no background service of the new
    release ever began. If only the replaced release's scheduler did not
    start or serve, the log gives the command that starts it. If the host
    half was done and only the mark or the record could not be written (a full
    disk), or the power was lost before that, it says that going back had
    finished, and names `--record-running` first.
  - *Test:* each row of the table that this side decides, and a report with
    its lines out of order, repeated, torn or missing; a going back that
    fails at each phase, at the wait, at the scheduler, at the mark and at the
    record; a signal and a lost power at each step; what ends the hold after
    each; and, with the real script, one with a migration still to come,
    one that keeps both settings, or cannot read them, and one whose off-site
    copy fails, hangs, is not begun, or is held up by another upload, with a
    whole backup and without; and an upgrade, also a resumed one, that ends at
    each of the same failures.
  - **The scheduler left stopped.** *(Proposed,
    [#3664](https://github.com/epiphany40223/parishkit/issues/3664))* A
    change that fails before the updater started the new scheduler leaves
    it stopped, also with `phase=online` last, when `web`, the worker and
    mail-dispatch run. Nothing then starts any task (the ParishSoft
    refresh, reminders, an export somebody asks for) until a person acts.
    So the failure's message says so and what to do (find what failed in
    the transcript, fix it, resume), and "What to do next" says it too.
    The terminal and the log give both; the notice's cause gives the
    message, as far as its 300 characters go. The words are the product's,
    in its hook's own reason; the core has none.
    - *Said* when this run's host half got past `phase=prepare`, where it
      sees the scheduler stopped, and then failed, was cut short past the
      point of no return, left a one-off container whose wait failed, or
      was done but the change's record could not be written.
      - After a signal while the host half ran, past the point of no
        return or once it was done, only "What to do next" says it, and
        that run sends no notice. The next run's notice, of a change that
        did not finish, does not name the scheduler.
      - A failure that is then gone back from does not say it; if going
        back fails, that failure's words do.
      - A resume calls no `rollback`, so it says it in its message alone,
        with no "What to do next". If its wait failed, or its record could
        not be written, it says only that what the barrier stopped may
        still be stopped.
      - A resume that is abandoned says that it changed nothing more, not
        that the old release runs, since the new one may; and, past
        `phase=prepare`, that the scheduler is still stopped.
    - *Said to be possible,* in "What to do next" alone, where nobody can
      know: a failure of the scheduler's own start or of a check after it;
      a failed start of what a host half cut short had stopped; a damaged
      progress file; a change that failed at `phase=prepare`, maybe because
      the scheduler ran; and a later run that finds that the change began,
      which did not see what happened since.
    - *Not said* after a change put off or abandoned, after which
      `barrier_off` starts it (in a resume, which does not, the engine says
      that what the barrier stopped may still be stopped); after a call
      that could not be stopped, since no `rollback` runs then; and after a
      signal during the wait for one-off containers that follows the host
      half, or later in `change`.
  - **The way back of a change that only stopped services.** *(Proposed,
    [#3832](https://github.com/epiphany40223/parishkit/issues/3832))* A
    failed change whose last phase is `background` or `stopped` changed
    nothing, but its clean-up could not start everything again (a full
    disk, say). A person then needs neither `--resume` nor a rollback:
    starting every service, the scheduler too, and `--record-running` are
    enough. These are words only; nothing starts by itself.
    - *"What to do next"* is a message a line, each command alone on its
      own. For such a change it says that nothing was changed, and that the
      site may be down after `phase=stopped`. Before `--resume` and the
      rollback it gives those two commands, the first whole, to be run once
      the cause is put right and no one-off container is left, unless a
      `--resume`, restore, rollback or upgrade by hand was begun since. (A
      resume that fails prints no "What to do next", so the last one in the
      log is still this one; #3834.) It warns that the first also starts a
      service stopped before the update, and says so of the scheduler when
      the record's `barrier` is false. The failure's message, and so the
      notice, says that nothing changed, that the site may be down after
      `phase=stopped`, and names the update log.
    - *Only the run that saw the change fail* gives the command. A later run
      that judges its file did not see how the site was left: it says that
      the change only stopped services, gives no command that starts them,
      and names `--record-running` as the way to find out what does not run.
    - *`--record-running`* never gives a command that starts services, with a
      failed record or without one. When a service has no running container
      it names every such service, says to start nothing by guess, and says
      where what to do stands: in the last lines of the restore, rollback or
      upgrade by hand that stopped it, or else, behind a failed record, of
      the failed update, unless a `--resume` was begun since, which is then
      to be run again (#3834). Then it refuses as before. It cannot know
      what was done to the site since. A restore stops the services that send until
      its review is released, and leaves the updater's progress file as it
      was.
    - *No invitation to start the scheduler* where it may be stopped on
      purpose: from `phase=offline` on, with `migrations` or `resumed=yes`
      in the file, after a damaged file, and in a resume, whose earlier try
      may have gone further.
    - *The host half,* run by the updater, cannot know of an earlier try. So
      its last line says what is stopped, the scheduler too, gives no command
      that starts anything (*Proposed, #3834*), and says where the updater
      says what to do.
    - *Test:* each text, and its absence, by last phase, in a resume and in
      a later run; the two commands end the hold; `--record-running` gives
      no command, whatever runs.
- **`recheck`:** *(Proposed,
  [#3664](https://github.com/epiphany40223/parishkit/issues/3664))* the
  shorter resume ([HT-R-046](#host-state-and-locks)), after a change that
  failed only in step 6's last checks, so with the site up and the
  scheduler stopped.
  - **The proof,** all of it asked anew, nothing stopped:
    - the change's own progress file has the line `files=` (HT-R-047), so
      every step before the last checks was done. Every run that fetches
      for another change removes that file first, so it is the last one's;
    - no scheduler runs, so none was started since;
    - `web`, the worker and mail-dispatch each run in one container, of the
      target's image, healthy;
    - the database is as the target's own upgrade check expects;
    - caddy runs, healthy, on the rendered image and Caddyfile, as the host
      half sees before it writes `files=`, since a start of caddy that fails
      does not end an upgrade;
    - the Compose file, the rendered settings and the static files have
      the digest that `files=` gives.
  - **The checks** are the host half's own, all of them, in its mode
    `check`, which reports in `checks-progress` beside the change's file,
    left as it is.
  - **Then** the scheduler is started and checked as after any change. If
    that fails, the run failed, and says that the checks had passed.
  - A scheduler that a run cut short had started runs, so the next
    `--resume` is a whole one; `--record-running` records the release
    without it, if the site serves.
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
    run could not undo: a `changing` record that is still there says so.
    *Decided (2026-12-20,
    [#3590](https://github.com/epiphany40223/parishkit/issues/3590)):* a
    run refused, put off or abandoned that left no record left the site as it
    was, so the server sends nothing. That holds also when the engine calls
    `notify` for it, as for a failure of stages 2 and 3 (HT-R-031: a hook's,
    *Decided (2026-12-21,
    [#3619](https://github.com/epiphany40223/parishkit/issues/3619))*,
    or one of the engine's own checks, #3623), such as a running release
    too old for the updater or an image that is not signed. *Decided
    (2026-12-21, #3635):* nor does it for a hand-off cut short that a run
    cleared by itself (HT-R-051): nothing had stopped and nobody need act,
    so it is in the update log alone. *(Proposed, #3635)* With an earlier
    failed change's record there, that call sends nothing either, since
    its words are not that change's cause; the run's own end tells of that
    change. The portal runs and tells of those that last, since one that
    the next night makes good must write to nobody.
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
    asked. Without this, a site whose scheduler alone stayed stopped would
    be told of by the portal 20 hours later. *Decided (2026-12-20, #3590):*
    such a notice goes by email and not to Slack, since `mail-dispatch` is
    not given Slack's credential. A `mail-dispatch` in Docker's restart
    loop, as a release whose `mail-dispatch` does not start leaves it, is
    not running: Docker refuses `docker exec` into it, and a one-off gets
    the address between its restarts (both seen on a real Docker).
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
  - **What may have arrived.** A helper stopped at its limit after it began to
    send, or a command killed outright, leaves a message that may have arrived
    or may never have left the server. One stopped
    [before that](../stewardship/background-processing/spec.md#critical-errors-and-notification),
    as when the server has no internet connection, certainly sent nothing, and
    its message is tried once more. A command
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
- **The policy directory.** *(Proposed,
  [#3214](https://github.com/epiphany40223/parishkit/issues/3214))* The
  Compose file mounts `/etc/parishkit-stewardship/policy/` (P-9) writable
  into `web` alone, whose settings are to write the policy there, and only
  behind the site's proxy. `web` refuses to start with it read-only, and any
  other service refuses to start with it.
  - **Who makes it.** The host half, as root, makes it, or puts it right, as
    10001:10001 with mode 0755, on every host and in every mode (the
    scripted upgrade, the engine and the local `deploy`), before anything
    stops and before Compose reads the rendered file; the installer does
    too. A last look at an upgrade (`check`, #3664) changes nothing here
    either. A policy file that is in it stays as it is, and valid.
  - **Its parent is root's, with mode 0700,** made or put right each time by
    the same two, before the directory, and is not mounted. So the account
    can replace what is in the directory, never the directory; and no other
    account of the server reaches what is put there, such as a set-user-ID
    program that would give it the site's account, and with it every
    credential file. A link or a file at either name stops the upgrade with
    the site up, never followed.
  - **The disk** *(accepted)*. The account can fill the filesystem that `/etc`
    is on, which with a runtime root on a disk of its own it could not before.
    A limit would need a quota on the server's root filesystem or a loop
    device mounted at each start, too much for a case that first needs `web`
    broken into.
  - **What root does in it.** Nothing by a name in it, since the account may
    put a link there: the updater reads the one file through descriptors,
    following none (P-9), and a person puts a policy there by a rename,
    which follows none
    ([the runbook](../../guides/stewardship-deployment-runbook.md#the-update-policy)).
  - **Docker may make it** (`create_host_path: True`), as it may the status
    directory: `web` must start on a server that never had it, such as one
    restored or upgraded by hand. It is then root's, so the portal cannot
    save until the next upgrade or repair puts it right.
  - **A rollback** to a release without the mount leaves it there, with its
    file, which the updater goes on reading.
  - *Rejected:* `create_host_path: False`, which would leave a restored site
    down for want of a setting; mounting the file alone, which would keep the
    old file once a new one is renamed into place.
- **The status directory.** *(Proposed,
  [#3553](https://github.com/epiphany40223/parishkit/issues/3553))* Its
  Compose file mounts `/var/lib/parishkit-stewardship/status/` (HT-R-031)
  read-only into `web`, which draws Home, and `worker`, which raises
  [the alerts](../stewardship/background-processing/spec.md#the-servers-updates),
  and nothing else. The host half makes it on every host and in every
  mode, before anything stops; the directory alone is not the updater's
  state (HT-R-033). This directory may also be made by Docker
  (`create_host_path: True`): no operator names its path,
  so it cannot be misspelled, and both must start on a server that never
  had it, by whatever way it was upgraded, restored or installed. A
  rollback to a release without the mount leaves the directory there,
  unused.
- **P-8, off-site copies.** *Decided (2026-12-15, #3216):* `setup`
  adds the backup and uploader cron lines
  ([nightly backup](../../guides/stewardship-backup-runbook.md#the-nightly-backup),
  [off-site copies](../../guides/stewardship-backup-runbook.md#off-site-copies-to-google-drive)),
  and automatic updates on Production need the off-site uploader
  configured, since the production upgrade already abandons without an
  off-host copy. Until then, a new install included, the updater only
  reports available releases, and Home says that updates wait for
  off-site backup copies (*Proposed, #4014:* in its
  [updates line](../stewardship/admin-portal/spec.md#home-page), by the
  portal's own configuration; not yet when the uploader's cron line is
  missing, or when a copy fails during an update). *Proposed (#3677):* the
  lines are written at the end of `first_start` instead of in `setup`. Until
  the site runs they could only fail, two of them every five minutes, and an
  install that waits for its next run can stay so for days.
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
  makes its HTTPS check after that. *Proposed (#3214), as built:* the
  updater goes back only where the change's own report proves the first two
  conditions, and leaves every doubt for a person (**`rollback`** above).
  The scripted rollback, which it runs, was first rehearsed on a test
  server on 2026-12-24 and 2026-12-25.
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
`schema_read`, `busy`, `barrier_on`, `barrier_off`, `rollback`,
`notify`). Its progress file reports how far it got (its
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
| Locks and host state | the upgrade and off-site copy locks and the startup interlock's test (#235, #3622); on a host with the tools' state, also HT-R-033's locks | the core takes its locks and writes `changing` (HT-R-046) and `state.json` around the child; the host half keeps taking the upgrade and copy locks and testing the interlock itself |
| Image pulls | pulls the application image by digest and fetches the service images, with no signature check | the core verifies and pulls all of them (HT-R-017) first; the host half skips its pulls, as its local mode skips the application's, and only checks each digest is present |
| Busy check | the operator runs `predeploy-check.sh` by hand | the core, through `busy`: once in stage 2, cheaply, then twice at the barrier |
| Barrier | step 1 stops every background service at once | the core's `barrier_on` stops the scheduler before the second busy check (`barrier_off` starts it again); the host half stops the rest, and its abandon path restarts only what it stopped. It never starts the scheduler, after a success either: the core does, once the host half has ended (HT-R-047) |
| Maintenance page | Caddy serves it once step 2 stops `web` | unchanged, in the host half |
| Pre-upgrade backup and off-site copy | step 1, abandoning without them | in the host half, under one limit (HT-R-047); the core's `preflight` checks only that the uploader is configured (P-8) |
| Schema checks | the version and the migration ledger; step 1's upgrade check, which proves read-only that the grants, the logins, the writer guard and the operators match the target image; each frozen file's own closing check; no comparison of the whole schema | the core, before anything stops (HT-R-042); after the change, the host half, under [HT-R-043](#checks-before-and-after-a-change)'s contract |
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
      a name it does not know. One written before a failure still ends going
      back by itself, which accepts no line but those it knows (`rollback`).
    - A new step after `phase=offline` that can write to the database, or
      start a background service, announces `migrations=started` or
      `background=started` first. Without it the updater would go back over
      what that step changed.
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
      ([HT-R-033](#host-state-and-locks)), and but for output that has lost
      its reader: that ends the updater's run at its next line in every
      phase, and a run by hand only while the site is up
      ([#4086](https://github.com/epiphany40223/parishkit/issues/4086)).
    - *(Proposed, #3214)* The mode `rollback` in place of `upgrade`, with the
      replaced release's image and the schema argument 0, to go back by
      itself (P-7). It always was a mode of the script and reports in the
      same lines, so the number stays 1. It is the target's script that
      runs, as in the change itself.
    - *(Proposed, #3664)* The mode `check` in place of `upgrade`, for a
      resume that needs the last checks alone. The script then refuses if
      `web` does not run or `files=` cannot be written, and otherwise
      writes it and makes step 6's checks. It stops, starts and changes
      nothing, but for the source check's one-off containers, so a failure
      is `abandoned`. The
      core asks for it only after a file with `files=`, which a script
      without the mode never writes, so the number stays 1. By hand it is
      refused.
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
      answers a TERM sent to it alone only after a wait for the copy lock
      or the upgrade lock.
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
    | `files=SHA256` | after | *(Proposed, #3664)* everything but the last checks was done; the value is one digest of the Compose file, the rendered settings and the static files, as the change left them. Absent when they could not be read, or caddy does not run, healthy, on the rendered image and Caddyfile |
    | `copy=missing` | after | *(Proposed, #4116)* only going back by itself (`rollback`, **Without the copy**): the backup is whole on the server, but has no off-site copy yet |
    | `undone=yes` | after | everything the script had stopped runs again, on the release it ran before |
    | `outcome=done` | last | the target runs and every check passed |
    | `outcome=abandoned` | last | the host is as the script found it: a failure in `phase=prepare` without `resumed=yes`, or `undone=yes` |
    | `outcome=failed` | last | anything else: left for a person |

    The report email conversion, which runs on every upgrade and changes
    nothing once no digest is left to convert, has no line (`rollback`,
    **The proof**, says why it needs none).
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
    `resumed=yes` it starts nothing: the change stays failed. *(Proposed,
    [#3834](https://github.com/epiphany40223/parishkit/issues/3834))*
    Nor does it start anything in a resume (`--resume`), whatever the file
    says: the earlier try may have changed the database, and the containers
    left may be the old release's, whose scheduler and mail service must not
    run on it. The resume has then failed, not been abandoned, since the
    site is not as it was found: the record stays marked failed, the site
    stays held, maybe down, the notice goes as for any failed resume, and
    the log says to start nothing by hand and to run `--resume` again.
    - *Test:* a host half cut short in each of the two phases, killed or
      ended by itself: a first try starts all again, a resume starts nothing
      and a further one goes through.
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
    When the updater goes back, reaching it at the copy is no failure
    (`rollback`, **Without the copy**).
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
hooks are: `fetch`, the pulls and the host files; `setup`, the data
volume, the keyring (`create-key`), the swapfile and `multipathd`;
`first_start`, `migrate`, `collectstatic`
and the quadlets; `health`, its health endpoint through Caddy, failing
on a failed config upgrade; `handoff`, the one-time setup URL and token;
`barrier_on`, maintenance mode; `quiesce`, the drain limit, the start
hold and stopping the old pair; `backup`, the SQLite snapshot;
`change`, `migrate` and the release's host files; `start`, the new pair
in maintenance mode; `resume`, leaving maintenance mode; `rollback`,
the snapshot and the previous release, automatically; `prune`, the
previous snapshot; `schema_read`, its SQLite schema
([HT-R-044](#the-schema-fingerprint)). Sync's work is paused; when it
resumes, its remaining installer slices and its updater
([#2226](https://github.com/epiphany40223/parishkit/issues/2226)) are
built as these hooks, its other hooks (`notify` among them)
are settled then, and its platform check (Ubuntu 24.04 only today)
becomes the [supported set](#supported-set).

**Running jobs end behind the barrier.** *Decided (2027-01-01, #2226):* the
barrier goes up although a job runs, a running job finishes first within the
drain limit, and the update goes on at once when the last one ends. This is
the exception of [HT-R-022 and HT-R-023](#maintenance-barrier), and it needs
no change of the engine:

- **The drain limit** is a setting of Sync's, 1 hour by default; *Proposed:*
  from 10 minutes to 2 hours. Sync stops what still runs then, and marks it as
  interrupted.
- **`busy`** answers "busy" only for a job that could not be stopped, which
  would keep the container from ending. When Sync cannot say what runs, `busy`
  fails.
- **`quiesce`** declares 7,900 s in the module's `limits` *(Proposed)*: with the
  longest drain limit, 7,200 s, that leaves 700 s to stop the jobs that still run
  and mark them, and to stop Sync.
- **How the Administrator hears of a `quiesce` that failed:** the status file has
  the abandoned run and why, so Home shows it, and the portal, which serves again,
  alerts once it lasts. The engine also calls `notify` after each such run, as a
  `changing` record was there. *Proposed:* that sends nothing from the server when
  Sync was left as it was, as [Stewardship](#stewardship)'s does not. A person who
  ran `--now` sees it at the terminal.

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
   (#3611), which only the shared install run calls. *(Proposed)*
   Sync's tools, built from the shared core since slice 2, take that
   lock from their first build once Sync's work resumes (it is paused,
   and the builds made meanwhile, which carry the shared entry point, do
   not take it), as HT-R-018 says of every product's: it is a lock file
   on `/run` and changes nothing on disk, so it need not wait for
   slice 11.
4. The runtime interface and its Docker adapter, once a second runtime
   needs them (P-1).
5. Questions and saved answers (HT-R-010 to HT-R-012), which slice 6's
   manual prerequisites reuse at the terminal and through
   `--answers FILE` (HT-R-037). Done, in `parishkit.hosttools.questions`
   ([#3653](https://github.com/epiphany40223/parishkit/issues/3653)),
   which only the shared install run calls.
6. The update run with `update --now`, `--resume`, `--check-schema`,
   `--record-running`, the unfinished change (HT-R-046), manual
   prerequisites, the notice from the host (HT-R-026) and the checks
   before and after a change (HT-R-040 to HT-R-043); Stewardship's
   update hooks (the scheduler stop and second busy check,
   `schema_read`, `notify`, and the host half as the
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
   installation to another public name. *(Proposed, #3656)* The shared
   install run comes first, in two pieces, both done: up to the
   confirmation, with `--check-host`, then the steps that change the server
   *(Proposed, #3659)*, with the HTTPS check *(Proposed, #3676)*. All of
   Stewardship's hooks are done and joined into one command
   ([#3655](https://github.com/epiphany40223/parishkit/issues/3655) to
   [#3685](https://github.com/epiphany40223/parishkit/issues/3685)), which
   each Stewardship release publishes as one signed file *(Proposed,
   [#3689](https://github.com/epiphany40223/parishkit/issues/3689))*, with
   its bootstrap beside it *(Proposed,
   [#3215](https://github.com/epiphany40223/parishkit/issues/3215))*.
9. The periodic installer job (P-2e); for Stewardship, *(Proposed, #3688)* the
   [whole install in CI](#periodic-installer-tests).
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
| P-2e | Decided, changed | Weekly periodic installer job, run only when something it tests changed since its last success (a skip is logged); a VM per family. *(Proposed, #3688)* For Stewardship, a whole install on each change of the installer and after each release instead | [Periodic installer tests](#periodic-installer-tests) |
| P-2f | Decided | AppArmor stays on as shipped; a host with it off is accepted | [Supported set](#supported-set) |
| P-3 | Decided | Pinned bootstrap that checks the host, then the installer's sha256 and attestation; supersedes the ban in Sync's Delivery | [The one command](#the-one-command) |
| P-4 | Decided | Deferral 2 days by default, 0 to 30; 0 means no age wait | [Resolution](#resolution) |
| P-5 | Decided | Withdraw a release by marking it a prerelease; hosts on it move to the next newer release | [Resolution](#resolution) |
| P-6 | Decided | Window 02:00 to 05:00 in a named time zone (`tzdata` installed); retry every 15 minutes | [Timer and policy](#timer-and-policy) |
| P-7 | Decided | Stewardship: no database restore; application rollback only if no migration started and no background service of the new release started | [Stewardship](#stewardship) |
| P-8 | Decided | Off-site uploader required for automatic updates on Production (a new install waits for it) | [Stewardship](#stewardship) |
| P-9 | Decided | Policy in portal settings, as a non-secret file | [Timer and policy](#timer-and-policy) |
| P-10 | Decided (the portal not reading the log's lines: *Proposed*, #3214) | JSON-line log, and a status file that the portal reads | [Logging and status](#logging-and-status) |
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
| P-21 | Decided, changed | Two settings, "Check for new releases" and "Install updates automatically"; `update --now` checks even when checks are off and skips the window, deferral, cadence and hold, never a safety check, but that `--despite-schema` has one hand run go on after the schema comparison named what differs (HT-R-042; 2026-12-31, #3591) | [Timer and policy](#timer-and-policy) |
| P-22 | Decided | Recently active Families do not defer an update | [Stewardship](#stewardship) |
| P-23 | Decided | Turn on GitHub's immutable releases once both workflows publish from drafts (joint with Sync) | [The one command](#the-one-command) |
| P-24 | Decided, changed | One upgrade path, the updater's engine (`update --now` by hand); the scripted upgrade retires; rollback and `pk-restore` take the same locks and (2026-12-19, replacing their update of `state.json`) name `--record-running` at their end | [Host state and locks](#host-state-and-locks) |

The Administrator's directions and decisions beyond the P-items. Each is
recorded on #3216 (with #3230 for 2026-12-15), except those of #2226, #3523, #3526,
and of #3574, #3584, #3590, #3611, #3616, #3619, #3622, #3623 and #3635, each
recorded on its own issue; #3653's is on both. Any other issue that a row
names is the work it belongs to:

| Date | Decision | Section |
|---|---|---|
| 2026-12-14 | Shared tooling for both products; updates on and daily by default; a deferral; no manual go-ahead for a major release; the campaign hold is the Administrator's choice; the platforms; the installer before the updater (replaced on 2026-12-17) | [Supported set](#supported-set), [Timer and policy](#timer-and-policy) |
| 2026-12-15 | One common engine; each product supplies hooks for each standard step | [The engine and its hooks](#the-engine-and-its-hooks) |
| 2026-12-16 | The updater makes, before and after a change, the checks the scripted upgrade makes today, and goes back where it can; the database is compared with the running release's schema fingerprint before anything stops (gap 1) and with the new release's after the change, before any background service starts (gap 2); an internet link check that defers (retired on 2026-12-27: HT-R-041) | [Checks before and after a change](#checks-before-and-after-a-change), [The schema fingerprint](#the-schema-fingerprint) |
| 2026-12-16 | The checks are common code in the shared core, for every product; a product supplies a hook only for what is its own; a missing required hook fails the product's own CI, never an update; `preflight` stays for a product's extra conditions | [Checks before and after a change](#checks-before-and-after-a-change), [HT-R-039](#the-engine-and-its-hooks) |
| 2026-12-17 | The updater before the installer: the spec; signed releases with `release.json`; the shared updater, Stewardship first; the shared installer; Sync adopts both; #3334's CI changes before all of it | [Order of work](#order-of-work) |
| 2026-12-19 | The updater updates itself first, then upgrades: the new release's verified updater runs the whole upgrade; an updater never runs only the steps it recognizes; a refusal stays only as the backstop when the self-update fails (nothing stopped, the site on its release, the failure reported) | [Updating itself first](#updating-itself-first) |
| 2026-12-19 | The draft's Proposed items of that date accepted, as the updater plan's corrections change them; each becomes Decided in the pull request that writes its correction in (HT-R-047 and P-7's start order first) | The status note at the top, [HT-R-047](#the-host-half-under-the-updater) |
| 2026-12-19 | A release record's `min_from_version` is the floor, from the first signed release (1.52.0) on, and a new major version declares its manual prerequisites, even "none" (#3517) | [Resolution](#resolution) |
| 2026-12-20 | #3523's five answers, each as the draft recommended: (Q1) a self-update for every newer release, not only for a newer contract; (Q2) a newer updater kept when its run then refuses; (Q3) a timer run under the old unit's shorter limits installs the new units and leaves the upgrade to the next firing; (Q4) `--install-self` in the first updater release; (Q5) the other Proposed items accepted on 2026-12-19 marked Decided as each slice writes its correction in | [Updating itself first](#updating-itself-first) |
| 2026-12-20 | The updater's `--check` may skip `SHA256SUMS` and rely on the release record's own signature (#3526) | [Verification](#verification) |
| 2026-12-20 | An update that starts and is then given up uses the night's turn; a night when nothing could start uses none (#3574) | [Timer and policy](#timer-and-policy) |
| 2026-12-20 | The server sends no notice of an update refused, put off or abandoned that left the site as it was; the portal tells of those that last. A notice that runs inside the running `mail-dispatch` goes by email only (#3590) | [Stewardship](#stewardship) |
| 2026-12-21 | nftables is opened in the running rules only, and the report names the file to add the rule to; a package installed for a second CPU architecture still blocks the install (#3611) | [Distribution layer](#distribution-layer) |
| 2026-12-21 | Only a stopped package install advises `dpkg --configure -a`; a stopped `apt-get update` advises running the tool again; Sync's own advice follows when it moves to the shared core | [Distribution layer](#distribution-layer) |
| 2026-12-21 | A cheap `busy` in stage 2 that gets no answer is logged and the run goes on (#3616) | [A run](#a-run) |
| 2026-12-21 | A failure of any hook of stages 2 and 3 (the cheap `busy` excepted, #3616) is notified once while it repeats, and again when it changes; Stewardship's server need send no message of its own for a refusal that left no `changing` record (#3619) | [HT-R-031](#logging-and-status), [Stewardship](#stewardship) |
| 2026-12-21 | The updater's units are made the running updater's own by every run that will install, before it installs, not only on a take-over and not at the end of every run (#3584) | [Updating itself first](#updating-itself-first) |
| 2026-12-21 | Only the backup that would hold the startup interlock at the offline step is fixed: Stewardship's host half holds the upgrade lock from just after its own backup and tests the interlock before `phase=offline`, so any collision ends before the point of no return; no update intent, holds, owed backups, refresh hold-back or greyed button, and the core's extra-lock tests are dropped (#3622) | [Stewardship](#stewardship), [Checks before and after a change](#checks-before-and-after-a-change) |
| 2026-12-21 | #3622's answers 2 and 3: an update put off three nights in a row because the site was busy is told by an alert and on Home, holding back no other work ("a"); a busy check with no answer means no update that firing before the barrier, the next one tries again, and an alert comes if it still cannot tell a day later (built in #3628) | [HT-R-022](#maintenance-barrier), [HT-R-031](#logging-and-status) |
| 2026-12-21 | Administrators get one message when a change was cut short and the next timer run cannot make its own tools ready; two different failures that alternate are each treated as new (#3623) | [HT-R-046](#host-state-and-locks), [HT-R-031](#logging-and-status) |
| 2026-12-21 | A hand-off that recovers by itself sends no message and is only logged; with updates off or on hold its record stays until updates are on again or a person runs one by hand (#3635) | [Updating itself first](#updating-itself-first), [Stewardship](#stewardship) |
| 2026-12-22 | A secret answer is given to the installer as a file only; pasting one at the terminal is dropped (#3653) | [HT-R-011](#questions-and-answers) |
| 2026-12-22 | The installer's first supported systems are Ubuntu 26.04 and 24.04, each after a real test install | [Supported set](#supported-set) |
| 2026-12-22 | The shared runtime interface waits until a second runtime needs it | [Supported set](#supported-set) |
| 2026-12-22 | Docker on Ubuntu comes from Docker's own repository (replacing the same day's choice of Ubuntu's own packages) | [Stewardship](#stewardship) |
| 2026-12-22 | The installer refuses a site that was moved to the updater by hand; the updater keeps looking after it (#3656) | [HT-R-013](#re-runs) |
| 2026-12-22 | A repair by the installer turns the update timer back on if a person turned it off, and says so; updates are turned off in the update settings | [HT-R-013](#re-runs) |
| 2026-12-22 | Automatic updates may be turned on before the database comparison (#3591) exists | [Stewardship](#stewardship) |
| 2026-12-22 | Stewardship's installer does not ask for the operational alert recipients: alerts already go to every Administrator (#3216) | [Stewardship](#stewardship) |
| 2026-12-31 | A person may have one hand run go on although the database differs from its release (`--despite-schema`), and a comparison that could not be made, a missing fingerprint included, refuses nothing (#3591) | [HT-R-042](#checks-before-and-after-a-change) |
| 2027-01-01 | For Sync, the barrier goes up although a job runs; a running job finishes first within a limit that is a setting (1 hour by default), and the update goes on at once when it ends (#2226) | [HT-R-022, HT-R-023](#maintenance-barrier), [Sync](#sync) |

## Rejected approaches

- **Two installers or two updaters,** one per product: rejected by the
  Administrator (2026-12-14, #3216).
- **Checking `release.json` against `SHA256SUMS` on the host**
  (for the updater's `--check`, the Administrator, 2026-12-20; for every
  other run *a proposed rejection*; #3526): its provenance bundle already
  binds the file's sha256 to the release's exact identity, and a `SHA256SUMS`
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
  differences it accepts is the remedy (HT-R-042). HT-R-042's
  `--despite-schema` (decided 2026-12-31, #3591) skips nothing: a person
  has one run go on after the comparison named each difference.
- **Retrying an unfinished change automatically:** P-7 leaves a failure
  to a person; HT-R-046's `--resume` is that person's way forward.
- **Alerts only through the portal** after a failure: its worker is
  stopped then, so nobody would be told (HT-R-026).
- **Holding new background work back to force a put-off update in**
  (#3622's answer 2, "b"): rejected by the Administrator on 2026-12-21;
  three nights put off are told instead (HT-R-022).
- **Counting a night at its first busy firing** *(proposed rejection,
  #3628)*: the window's later firings may still install, so the third
  night would alert at its start for an update that then goes in; it is
  counted once the window has ended (HT-R-031's **A stuck update**).
- **A notice from the updater for a stuck update, or an incident kind
  of its own** *(proposed rejection, #3628)*: the site still runs, so the
  portal can tell it, and its `update_failed` alert ("The server could
  not update Stewardship", whose fixed words send the reader to Home)
  fits both; a new kind would need a schema migration for no difference
  in what the Administrator is told.
- **An internet link check before anything stops** *(rejected by the
  Administrator, 2026-12-27, #3214)*, by handshakes with the off-site provider and the rate of recent
  uploads, or by a third-party speed-test service: a bad link only delays
  an update (HT-R-041).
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
    the group would stop the services' start in the script's clean-up
    (the image clean-up has neither, and uses it: HT-R-033, #3828);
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
- **Pasting a secret at the terminal** (HT-R-011): rejected by the
  Administrator on 2026-12-22 (#3653). It needs echo turned off and
  always restored, even after a kill, and a way to read many lines. A
  file needs neither, and an unattended run needs files anyway.
- **The questions' alternatives** *(proposed rejections, #3653)*:
  - *answers in `state.json`:* a first install has no release to name
    there, every reader refuses one without, and one written early would
    tell the other tools that an unfinished server is installed;
  - *answers in a temporary file, moved into `state.json` at the end:*
    two forms and a move to get right, for no gain;
  - *saving each answer as it is given:* nothing may change before the
    confirmation, and the list is short;
  - *stopping at the first wrong answer,* as Sync's one question does:
    with several questions, one typing mistake would mean starting again;
  - *a question that chooses from a list:* nothing asks one;
  - *a form or menu library:* the tools use only the standard library.
- **The install run's alternatives** *(proposed rejections, #3656)*:
  - *pulling images with a tool of our own, so that the container runtime
    can come later:* a second image client only to keep the old order;
  - *`setup` installing the runtime and pulling the images:* each product
    would verify its own release, which the core must do once for all;
  - *a list of finished steps:* every step is safe to repeat, and such a
    list can disagree with the server;
  - *the updater's `changing` record for a first install:* it must name
    the release that ran before, and the recovery tools act on it;
  - *the installer's hooks in the updater's table, as optional:* a
    forgotten one would then pass CI;
  - *moving Sync's installer into the core:* most of it is about Podman
    and Sync's own files.
- **The changing steps' alternatives** *(proposed rejections, #3659)*:
  - *the updater installed before `health`:* a site that never worked would
    have an updater;
  - *the timer turned on before `state.json`:* a timer run is refused
    without it;
  - *a given file placed when the answers are saved:* where it goes is
    `setup`'s to make;
  - *undoing the steps when one fails:* more to go wrong than running the
    installer again, and data could go with it;
  - *the core pulling the images itself:* that needs the container runtime
    interface, which waits for a second runtime (P-1);
  - *an install recorded with a warning when its page does not answer
    (#3676):* the person would be told that a site is done which nobody can
    open;
  - *the web server restarted to try again (#3676):* see HT-R-027.
- **Stewardship's questions' alternatives** *(proposed rejections,
  #3655)*:
  - *accepting only the two-field client file:* Google never gives that
    form, so everyone would convert it by hand;
  - *refusing a download that does not list the redirect address:* it can
    be older than Google's settings;
  - *comparing the name's address with the server's own:* it refuses
    correct servers behind a router;
  - *checking the backup key with `cryptography`:* the tools use only the
    standard library;
  - *moving Sync's name rule now:* Sync is paused; a test keeps the two
    copies equal.
- **The alternatives of the first half of Stewardship's `setup`** *(proposed
  rejections, #3668)*:
  - *a `provision-runtime` that may be repeated:* its refusal guards a site's
    data, and the installer can look first;
  - *`collect-static` into `cache/static` itself, with a file that says it is
    done:* a mark can disagree with the tree, and a rename cannot;
  - *deleting a half-made static tree:* moving it aside costs little;
  - *running `retarget-image` so that a newer installer can always go on:* it
    is made for a finished site, and the older installer is still there;
  - *refusing a YAML to which a person added any setting:* the runbooks allow
    for such settings, and every repair of that site would be refused. Only
    those that [the hook's list](#stewardship) names under "A setting that
    moves something is refused" are, on a repair just the four that move what
    it places or the backup networks;
  - *a YAML parser in the host tools:* Python's standard library has none, and
    the installer needs only to find its own lines.
- **The alternatives of its second half** *(proposed rejections, #3674)*:
  - *adding the firewall rule without a unit:* Docker and a restart would lose
    it;
  - *placing the backup key first and checking it after:* a run that stops
    between the two leaves a site whose backups nobody can open;
  - *following the YAML to a moved path or block:* it needs more mounts, and a
    check of who a different block would cut off, for a site that the
    installer did not make so;
  - *starting the unit only when its rule is not first:* it would also need to
    know whether systemd has read and enabled the unit, and the rule is gone
    for only a moment;
  - *making a wrong status directory anew:* a site that runs would keep the
    old one.
- **The alternatives of how Stewardship's installation ends** *(proposed
  rejections, #3680)*:
  - *every step of the runbook at the end:* nobody reads a long list;
  - *`/` as the page:* it answers 503 on a healthy site whose Family portal is
    closed;
  - *asking for the inner addresses in `health`:* a new site may have no
    certificate yet, for which the core waits next, for longer than a hook's
    short limit; and the site is up already, so a refusal protects nobody;
  - *a wait made by the shell or by Docker:* a signal could not end it as
    promptly, and the call would have to be a held one.
- **The alternatives of Stewardship's checks of the server** *(proposed
  rejections, #3662)*. [Its module](#stewardship) says why not to take
  `/opt/parishkit` as a sign of a site, to use the updater's
  `running_release`, or to remove Ubuntu's Docker packages for the person.
  The others:
  - *reading Docker's own files while it is stopped:* their form is Docker's
    to change; only whether any are left is read, once Docker is gone;
  - *choosing free network ranges:* the recovery tools, the firewall unit
    and the database's access rules depend on them, and a refusal is rare
    and clear;
  - *only a warning for an SSH connection from Docker's first ranges:* with
    `--yes` nobody reads it before the connection is cut.
- **The alternatives of installing Docker** *(proposed rejections,
  #3665)*:
  - *fetching the key during the install:* whoever answers for that
    address could then give any key;
  - *a key file beside the source, as Docker's page has it:* one more file
    that can disagree;
  - *Docker's convenience script:* it runs unchecked code as root;
  - *asking `download.docker.com` with curl first:* a server whose apt
    uses a proxy would be refused, and apt's failure says as much;
  - *upgrading an older Docker for the person:* it restarts whatever runs
    in it.
- **The alternatives of Stewardship's `first_start`** *(proposed rejections,
  #3679)*:
  - *asking for a backup first when the commands want one:* there is nothing
    to back up yet;
  - *making all services again on each run:* it interrupts a site that works.
- **The alternatives of going on with a site set up too early** *(proposed
  rejections, #3681)*:
  - *closing the site until the install is recorded:* the last check looks at
    its certificate and its page, so they must be open;
  - *recording the install before the last check:* a site that nobody can open
    would count as installed.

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
- **Backups during a change (#3622):** an update intent that every
  backup reads, with holds, backups owed for later, a held-back refresh
  and a greyed "Take a backup now" (the issue's first design): the
  Administrator narrowed it on 2026-12-21 to the one fault. The host
  half holding the startup interlock through the offline work: its own
  offline commands, each in a container of its own, take the interlock
  afresh and would refuse. The off-site copy lock as the backups'
  signal: every ordinary copy holds it, for up to four hours, so
  scheduled backups would be skipped on ordinary nights. The core's
  extra-lock tests: they would only put a run off for a backup the host
  half already waits for.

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
