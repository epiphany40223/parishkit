"""The distribution layer: packages and the firewall, one small layer a family.

The host-tooling spec's Distribution layer (docs/specs/host-tooling/spec.md,
#3611). A host's family comes from its platform check (the ``Release``
``platforms.distribution`` found, its ``family``), never from probing
for a package manager again: ``layer`` gives ``Apt`` for the
Ubuntu/Debian family and ``Dnf`` for the RHEL family, each behind one
narrow interface:

- ``missing(names)``: which of the packages are not installed, by
  dpkg's or rpm's answer, read strictly;
- ``install(names)``: install those missing, then check that each is
  installed. The packages are the caller's, from its product's module;
  this layer knows none;
- ``add_source(path, ...)``, apt's alone (#3665): a package source, its
  signing key in the same file. Address, suite and key are the caller's;
- ``open_web()``: P-20's firewall rule. ufw, firewalld and nftables are
  each looked for: one that is active gets TCP 80 and 443 opened, one
  that is not is left as it is (never turned on), and what was found of
  each is said and returned.

Every call goes through the ``run`` the layer is given (the run's
supervised call: a limit on each, stopped and reaped as the supervisor
does, PS-R-012 to PS-R-015), in the fixed base environment that
``syscalls`` gives every child and no call may replace
(``LC_ALL=C.UTF-8``, R-OTH-9). A failure raises ``Refused``, naming the
command and quoting its last lines (``failed``). Asking starts nothing:
whether a firewall's service runs is asked of systemd (``systemctl
is-active``), never of the firewall's own client, which can start its
service through D-Bus.

**Lock waits.** apt waits for dpkg's lock itself
(``DPkg::Lock::Timeout``), but not for its lists' or its cache's, which
a new VM's own ``apt-daily`` often holds at first boot. So while apt
ends saying it could not get a lock, it is tried again every ``RETRY``
seconds through the supervisor's pause (which a signal ends at once),
for at most ``LOCK_WAIT`` seconds in all, as Sync's installer does
(``parishkit.sync.host.packages``, which stays Sync's until Sync moves
to the shared core). dnf waits for its own lock with no bound of its
own, so its call's limit bounds that wait: ``LOCK_WAIT`` on top of the
step's own time.

**What the spec left open**, each the simplest reading, and *Proposed*
in its Distribution layer section:

- dnf refreshes its metadata first (``--refresh``, as apt's ``update``
  does) and installs no weak dependencies (as apt's
  ``--no-install-recommends``); neither removes a package, so a
  conflict refuses. No package cache is emptied afterwards. dnf runs
  without ``-q``, so that it says when it waits for another dnf's lock.
- Every firewall is looked for whatever the family (firewalld can run
  on Debian), and each active one is opened. A firewalld or nftables
  service still starting refuses: run the installer again once it is up.
- firewalld: the ports go in its default zone, at once and in its saved
  configuration, so no reload drops another rule made at run time.
- nftables: an accept rule, marked ``MARK`` so a re-run finds it and
  adds none, is appended to each base chain of the ``inet`` family that
  filters on the input hook with a policy of drop, outside another
  tool's table (``OTHERS``): only there is it needed, and only there can
  it undo no other tool's denial. Appended, the chain's earlier rules
  still apply. Other families' tables are left alone: iptables-nft keeps
  its own there, and a rule nft adds to one breaks iptables' reading of
  it (Stewardship's host half uses iptables). Every input chain left
  alone whose policy drops is named, since it may still stop the ports.
  The rule is in the running rules only: the service's file is the
  operator's, so the message names it and asks for the rule to be added
  there.

The layer runs every call through the one ``run`` it is given. The shared
installer, its one caller, runs each that changes the server under a lock
holder, as Sync's installer runs apt's (7.2-Q10): ``change`` says which
those are, and what each installs.
"""

import re
from dataclasses import dataclass

from . import jsondata, records
from .durable import unopened_file
from .layout import (
    APT_GET,
    APT_SOURCES,
    APT_SOURCES_DIR,
    DNF,
    DPKG_QUERY,
    FIREWALL_CMD,
    NFT,
    NFTABLES_DEBIAN,
    NFTABLES_RHEL,
    RPM,
    SYSTEMCTL,
    UFW,
)
from .output import reason, shown
from .supervise import Call, status

# A lookup's limit, and every call's grace between TERM and KILL, in
# seconds: a lookup ends at once on a healthy host.
LOOK_LIMIT = 30.0
GRACE = 10.0
# A firewall's change: a rule added, its configuration saved.
CHANGE_LIMIT = 120.0
# A package manager's step (apt's update, an install) on top of the wait
# for its locks; that wait, all of a command's tries together, in whole
# seconds; and how often apt is tried again meanwhile (Sync's values).
STEP_LIMIT = 900.0
LOCK_WAIT = 600
RETRY = 5.0
# How many of a failed command's last lines its failure quotes.
LAST_LINES = 5
# A package's name, as both families write one: a letter or digit
# first, so that none is read as an option (PS-R-001).
PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]*")

# dpkg-query's call (its format's \n is dpkg-query's own escape), the
# words of dpkg's db:Status-Status (dpkg-query(1)), the one that counts
# as installed, and its line and status for a package it does not know.
SHOW = ("--show", "--showformat=${Package} ${db:Status-Status}\\n")
STATUSES = frozenset(
    ("not-installed", "config-files", "half-installed", "unpacked")
    + ("half-configured", "triggers-awaited", "triggers-pending", "installed")
)
INSTALLED = "installed"
NOT_FOUND = "dpkg-query: no packages found matching "
NONE_FOUND = 1
# apt-get's commands, each after ``-o DPkg::Lock::Timeout=N``. Install
# never removes a package (``--no-remove``: a conflict refuses, changing
# nothing), installs no recommended ones, and keeps a configuration file
# an administrator changed (dpkg's confdef and confold).
APT_COMMANDS = {
    "update": ("update", "-q"),
    "install": ("install", "-y", "-q", "--no-install-recommends", "--no-remove")
    + ("-o", "Dpkg::Options::=--force-confdef")
    + ("-o", "Dpkg::Options::=--force-confold"),
}
# What apt-get's calls add to the base: no question from debconf; Ubuntu's
# needrestart hook restarts no service and asks nothing; ucf keeps a file
# an administrator changed; apt-listchanges shows no news and waits for
# none.
APT_ENVIRONMENT = (
    ("DEBIAN_FRONTEND", "noninteractive"),
    ("NEEDRESTART_SUSPEND", "1"),
    ("UCF_FORCE_CONFFOLD", "1"),
    ("APT_LISTCHANGES_FRONTEND", "none"),
)
# The endings of the names of the source files that apt reads
# (sources.list(5)); one it ignores without a word (apt.conf(5),
# Dir::Ignore-Files-Silently); and the packages' architecture
# (``platforms.MACHINES``), as Debian names it.
SOURCE_NAMES = (".list", ".sources")
TURNED_OFF = ".disabled"
ARCHITECTURE = "amd64"
# apt's status and the start of its line for a lock it could not get.
LOCKED = 100
LOCK_LINE = "E: Could not get lock "

# rpm's question, one name a line for each installed package (twice for
# one installed for two architectures), and its line for one that is not.
RPM_QUERY = ("-q", "--queryformat", "%{NAME}\\n")
RPM_ABSENT = re.compile(r"package (\S+) is not installed")
# dnf's install: no question, its metadata refreshed first, no weak
# dependencies; without --allowerasing it never removes a package. No
# ``-q``: dnf 4 says it is waiting for another dnf's lock at its info
# level, which ``-q`` hides, and its transaction's summary belongs in the
# log anyway.
DNF_INSTALL = ("install", "-y", "--refresh", "--setopt=install_weak_deps=False")
# What dnf says while another dnf holds its lock (dnf 4's words, to
# confirm on a real RHEL 10 image, P-2e, as are apt 3's and dpkg's words
# above on Debian 13 and Ubuntu 26.04).
DNF_WAITING = "Waiting for process with pid"

# What a failed step says to do.
AGAIN = "Put that right, then run the installer again."
DPKG_FINISH = "run sudo dpkg --configure -a, then run the installer again."
APT_STOPPED = (
    "apt-get was stopped before it ended, which can leave dpkg's work half "
    f"done: {DPKG_FINISH}"
)
APT_HALF = f"If dpkg had started, its work may be half done: {DPKG_FINISH}"
DNF_HALF = (
    "If its transaction had begun, check the host with sudo dnf check and "
    "put right what it names, then run the installer again."
)
DNF_LOCKED = (
    "It was waiting for another dnf to finish: wait for that one, then run "
    "the installer again."
)

# The ports P-20 opens, TCP 80 and 443, as each firewall writes them; and
# the mark on the nftables rule that opens them, by which a re-run finds
# it.
UFW_PORTS = "80,443/tcp"
FIREWALLD_PORTS = ("--add-port=80/tcp", "--add-port=443/tcp")
NFT_PORTS = "{ 80, 443 }"
MARK = "parishkit-web"
NFT_RULE = f'tcp dport {NFT_PORTS} accept comment "{MARK}"'
# The programs the layer changes a server with, and its fixed changes to a
# firewall (``change``); and apt's wait for dpkg's lock, as ``apt_call``
# writes it, at most ``LOCK_WAIT``'s three digits.
PROGRAMS = (APT_GET, DNF, UFW, FIREWALL_CMD, NFT)
FIREWALL_CHANGES = frozenset(
    (
        (str(UFW), "allow", UFW_PORTS),
        (str(FIREWALL_CMD), *FIREWALLD_PORTS),
        (str(FIREWALL_CMD), "--permanent", *FIREWALLD_PORTS),
    )
)
# The layer's lookups whose arguments are fixed (``asks``).
LOOKUPS = frozenset(
    (
        (str(UFW), "status"),
        (str(SYSTEMCTL), "is-active", "firewalld.service"),
        (str(SYSTEMCTL), "is-active", "nftables.service"),
        (str(NFT), "--json", "list", "chains"),
    )
)
APT_WAIT = re.compile(r"DPkg::Lock::Timeout=([0-9]{1,3})")
# An nftables table's or chain's name, as nft reads one unquoted.
NFT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
# The tables other tools keep in nftables, whose chains the rule never
# joins whatever their policy, a second guard beside the policy's (their
# chains accept what they do not deny): firewalld's own (firewalld's to
# open); fail2ban's nftables action's, where an accept ahead of its
# bans would let a banned address reach 80 and 443 again; and Podman's
# netavark's, which netavark rebuilds.
OTHERS = frozenset(("firewalld", "f2b-table", "netavark"))
# The families whose input chains can stop TCP 80 and 443 reaching the
# host: the rule joins ``inet`` chains only, and the others, iptables-nft's
# among them, are reported when their policy drops.
INPUT_FAMILIES = ("inet", "ip", "ip6")
# systemctl is-active's statuses for a unit that does not run: not
# active, and no such unit (systemctl(1), Exit status); and its word, on
# its first line, for a unit still starting, which also comes with 3.
NOT_RUNNING = (3, 4)
STARTING = "activating"
# What ``open_web`` found of each firewall.
ABSENT, LEFT, OPENED, NO_CHAIN = "absent", "inactive", "opened", "no input chain"


class Refused(Exception):
    """A package or firewall step failed: the message names the command,
    quotes its last lines and says what to do."""


@dataclass(frozen=True)
class Found:
    """What ``open_web`` found of one firewall: its name, its ``state``
    (``ABSENT``, ``LEFT``, ``OPENED`` or ``NO_CHAIN``) and the words said
    of it."""

    firewall: str
    state: str
    words: str


def _text(result):
    """What a call wrote, as text."""
    return (result.output or b"").decode("utf-8", "replace")


def packages(names):
    """``names`` as a tuple, checked: one or more package names
    (``PACKAGE``), none twice; ``ValueError`` otherwise, since the names
    are a product's own, never a value read from outside."""
    names = tuple(names)
    if not names or len(set(names)) != len(names):
        raise ValueError("packages are one or more names, none twice")
    for name in names:
        if not (isinstance(name, str) and PACKAGE.fullmatch(name)):
            raise ValueError(f"not a package's name: {name!r}")
    return names


def failed(call, result):
    """A command's failure in words (R-OTH-9): the command, how it ended
    (its status, or the signal that ended it, which ``syscalls`` gives
    as a negative status, or stopped at its limit, with the limit and
    the time it ran, or for its output) and its last lines, each shown
    bounded."""
    ended = result.ended
    if ended.timed_out:
        how = (
            f"did not finish within its limit ({call.limit:.0f} s; it ran "
            f"{ended.elapsed:.0f} s)"
        )
    elif ended.overflowed:
        how = "wrote more output than its limit, so it was stopped"
    elif isinstance(ended.status, int) and ended.status < 0:
        how = f"was ended by signal {-ended.status}"
    else:
        how = f"exited with status {ended.status}"
    lines = [shown(line) for line in _text(result).splitlines() if line.strip()]
    last = f"; its last lines: {' | '.join(lines[-LAST_LINES:])}" if lines else ""
    return f"{shown(' '.join(call.argv))} {how}{last}."


def _absent(firewall, program):
    """What ``open_web`` says of a firewall that is not installed."""
    return Found(firewall, ABSENT, f"{firewall} is not installed ({program}).")


def _left(firewall, also=""):
    """What ``open_web`` says of a firewall that is not active, with
    ``also`` after it."""
    return Found(
        firewall,
        LEFT,
        f"{firewall} is installed but not active, so it was left off: the tools "
        f"never turn a firewall on (P-20).{also}",
    )


def apt_call(command, wait, names=()):
    """apt-get's ``command`` (``APT_COMMANDS``): ``wait`` the whole seconds
    apt may wait for dpkg's lock, ``names`` the packages ``install``
    installs; its limit is ``STEP_LIMIT`` on top of ``wait``."""
    argv = (str(APT_GET), "-o", f"DPkg::Lock::Timeout={wait}")
    argv += (*APT_COMMANDS[command], *names)
    return Call(f"apt-get {command}", argv, STEP_LIMIT + wait, GRACE, APT_ENVIRONMENT)


def source(address, suite, component, key):
    """The content of one of apt's source files (deb822, sources.list(5)):
    packages from ``address``, trusted only if signed by ``key``, an armoured
    public key, which the file holds itself. There a line of a value starts
    with a space, and an empty one is a dot."""
    lines = (
        "# Written by ParishKit's installer, which replaces any change made here.",
        *("Types: deb", f"URIs: {address}", f"Suites: {suite}"),
        *(f"Components: {component}", f"Architectures: {ARCHITECTURE}", "Signed-By:"),
        *(f" {line or '.'}" for line in key.strip().splitlines()),
    )
    return "".join(f"{line}\n" for line in lines).encode("ascii")


def dnf_call(names):
    """dnf's install of ``names``: its limit bounds the wait for dnf's own
    lock (``LOCK_WAIT``) on top of the step's time."""
    argv = (str(DNF), *DNF_INSTALL, *names)
    return Call("dnf install", argv, STEP_LIMIT + LOCK_WAIT, GRACE)


def nft_add(chain):
    """nft's arguments that append P-20's rule to ``chain``, as ``(family,
    table, chain)``. nft joins them and parses them as one rule, so the set
    and the quoted comment are each one argument."""
    rule = ("tcp", "dport", NFT_PORTS, "accept", "comment", f'"{MARK}"')
    return ("add", "rule", *chain, *rule)


def change(argv):
    """The packages that ``argv``, a change this layer makes, installs
    (none for a list's update or a firewall's change); None for any other
    call, the layer's own lookups among them. The installer runs exactly
    these under a lock holder, whose own check reads them here too, so each
    argument is held to what the layer writes (#3659)."""
    argv = tuple(argv)
    if argv in FIREWALL_CHANGES:
        return ()
    if argv[0] == str(NFT):
        family, table, name = chain = (*argv[3:6], "", "", "")[:3]
        ours = family == "inet" and table not in OTHERS
        named = NFT_NAME.fullmatch(table) and NFT_NAME.fullmatch(name)
        return () if ours and named and argv[1:] == nft_add(chain) else None
    begins = dnf_call(()).argv
    if wait := APT_WAIT.fullmatch(argv[2]) if len(argv) > 2 else None:
        if argv == apt_call("update", int(wait[1])).argv:
            return ()
        begins = apt_call("install", int(wait[1])).argv
    if argv[: len(begins)] != begins:
        return None
    try:
        return packages(argv[len(begins) :])
    except ValueError:
        return None


def asks(argv):
    """Whether ``argv`` is one of this layer's lookups, which change nothing
    and run unheld: so a product's check of every call can allow them, each
    argument held to what the layer writes (#3685)."""
    argv = tuple(argv)
    if argv[:4] == (str(NFT), "--json", "list", "chain"):
        names = argv[5:]
        named = len(names) == 2 and all(map(NFT_NAME.fullmatch, names))
        return argv[4:5] == ("inet",) and named
    for begins in ((str(DPKG_QUERY), *SHOW), (str(RPM), *RPM_QUERY)):
        if argv[: len(begins)] == begins:
            try:
                return bool(packages(argv[len(begins) :]))
            except ValueError:
                return False
    return argv in LOOKUPS


def half_done(argv):
    """What to do once the change ``argv`` was stopped after it had started:
    for an install, how to finish or check the package manager's work, else
    nothing (an update of apt's lists runs no dpkg)."""
    if not change(argv):
        return ""
    return APT_HALF if argv[0] == str(APT_GET) else DNF_HALF


def nft_objects(data):
    """The objects of nft's JSON answer, from what its call wrote.

    The host's run writes a call's standard output and error to one file,
    so nft's answer is taken from the one line of it that starts a JSON
    object (nft writes its whole answer on one line, after any warning it
    writes to standard error, which is fully written first: to confirm on
    each real image, P-2e); every other line is left unread. ``ValueError``
    unless exactly one such line is there and it holds nftables' list of
    JSON objects."""

    def checked(fields):
        """What is wrong with nft's answer, or None."""
        if isinstance(fields, dict) and isinstance(fields.get("nftables"), list):
            return None
        return "it holds no list of nftables' objects"

    answers = [line for line in data.splitlines() if line.startswith(b"{")]
    if len(answers) != 1:
        raise ValueError(f"it wrote {len(answers)} JSON answers, not one")
    objects = jsondata.parsed(answers[0], checked)["nftables"]
    if not all(isinstance(item, dict) for item in objects):
        raise ValueError("an object of it is not a JSON object")
    return objects


def input_chains(data):
    """From ``nft --json list chains``'s answer: the chains P-20's rule
    goes in, as ``(family, table, chain)``, and, in words, the other input
    chains that drop what they do not allow, which it leaves alone.

    The rule goes only where it is needed and cannot undo another rule:
    in the ``inet`` family's base chains that filter on the input hook
    with a policy of drop, but no table of ``OTHERS``. A chain whose
    policy accepts lets 80 and 443 through already, unless one of its
    rules denies them, as fail2ban's and netavark's do for the addresses
    they ban, and an accept there would undo that. ``ValueError`` for an
    answer that is not nft's, or a chosen chain's name nft would not
    read unquoted."""
    chosen, left = [], []
    for item in nft_objects(data):
        chain = item.get("chain")
        if not isinstance(chain, dict) or chain.get("hook") != "input":
            continue
        family, table, name = (chain.get(key) for key in ("family", "table", "name"))
        drops = chain.get("policy") == "drop"
        kind = (family, chain.get("type"), drops)
        if kind == ("inet", "filter", True):
            names = (table, name)
            if not all(
                isinstance(one, str) and NFT_NAME.fullmatch(one) for one in names
            ):
                raise ValueError(f"a chain's name is not one nft reads: {names!r}")
            if table not in OTHERS:
                chosen.append((family, table, name))
                continue
        if drops and family in INPUT_FAMILIES:
            left.append(" ".join(shown(str(one)) for one in (family, table, name)))
    return chosen, left


def marked(data, chain):
    """Whether ``nft --json list chain``'s answer for ``chain``, as
    ``(family, table, chain)``, holds P-20's rule (by its comment,
    ``MARK``); ``ValueError`` for an answer that is not nft's."""
    rules = [item.get("rule") for item in nft_objects(data)]
    return any(
        isinstance(rule, dict)
        and rule.get("comment") == MARK
        and (rule.get("family"), rule.get("table"), rule.get("chain")) == chain
        for rule in rules
    )


class Layer:
    """One family's layer over ``run`` (a ``Call`` to its ``Result``: the
    run's supervised call), ``store`` (the durable store, to look whether
    a program is there), ``supervisor`` (its pause and clock, for apt's
    lock waits) and ``say`` (a message for the terminal and the log).

    A family names its package manager (``manager``) and the file its
    nftables service loads (``nftables_conf``), and gives ``missing`` and
    ``_install``; the firewall's rule is the same in each.
    """

    manager = ""
    nftables_conf = None
    # What to do when a package is still not installed after an install
    # that ended well.
    unfinished = ""

    def __init__(self, run, store, supervisor, say):
        self.run = run
        self.store = store
        self.supervisor = supervisor
        self.say = say

    def missing(self, names):
        """Those of ``names`` that are not installed, in their order."""
        raise NotImplementedError

    def _install(self, names):
        """Install ``names``, all missing; ``Refused`` if that fails."""
        raise NotImplementedError

    def install(self, names):
        """Install those of ``names`` that are missing, in their order,
        then check that every one is installed; return those it installed
        (none, and nothing run but the lookup, when all were). ``Refused``
        when a step fails, or a package is still not installed after an
        install that ended well."""
        names = packages(names)
        wanted = self.missing(names)
        if wanted:
            self._install(wanted)
            left = self.missing(names)
            if left:
                verb = "is" if len(left) == 1 else "are"
                raise Refused(
                    f"{self.manager} install ended well, but {', '.join(left)} "
                    f"{verb} still not installed. {self.unfinished}"
                )
        return wanted

    def open_web(self):
        """P-20: open TCP 80 and 443 in each active firewall of ufw,
        firewalld and nftables, leaving one that is not active as it is;
        say and return what was found of each (``Found``), and say so
        when none was active. ``Refused`` if one cannot be asked or
        changed."""
        ufw, firewalld = self._ufw(), self._firewalld()
        found = (ufw, firewalld, self._nftables(firewalld.state == OPENED))
        for one in found:
            self.say(one.words)
        if all(one.state in (ABSENT, LEFT) for one in found):
            self.say(
                "No active firewall was found on this host, so none was changed. "
                "If your hosting company has a firewall of its own, allow TCP ports "
                "80 and 443 in it."
            )
        return found

    def _run(self, call):
        """Run ``call``; ``Refused`` if its program could not be started
        (as when its path is a link to nothing, which ``_present`` counts
        as there) or its output could not be kept."""
        try:
            return self.run(call)
        except OSError as error:
            raise Refused(
                f"{shown(' '.join(call.argv))} could not be run: {reason(error)}. "
                f"{AGAIN}"
            ) from None

    def _ask(self, what, program, *arguments):
        """Run one lookup; return the call and its result."""
        call = Call(what, (str(program), *arguments), LOOK_LIMIT, GRACE)
        return call, self._run(call)

    def _change(self, what, program, *arguments, hint=AGAIN):
        """Run one change to a firewall; ``Refused`` unless it ends well,
        saying ``hint``."""
        call = Call(what, (str(program), *arguments), CHANGE_LIMIT, GRACE)
        result = self._run(call)
        if status(result) != 0:
            raise Refused(f"{failed(call, result)} {hint}")

    def _present(self, program):
        """Whether anything is at ``program``'s path; ``Refused`` if that
        cannot be looked at."""
        try:
            self.store.lstat(program)
        except FileNotFoundError:
            return False
        except OSError as error:
            raise Refused(
                f"{program} could not be looked at: {reason(error)}."
            ) from None
        return True

    def _active(self, unit):
        """Whether systemd says ``unit`` runs (``systemctl is-active``,
        which starts nothing); ``Refused`` when it cannot tell, and while
        the unit is still starting, since it may then filter what reaches
        the host once it is up (it is never started here)."""
        call, result = self._ask(
            f"asking whether {unit} runs", SYSTEMCTL, "is-active", unit
        )
        code = status(result)
        word = (_text(result).splitlines() or [""])[0].strip()
        if code in NOT_RUNNING and word == STARTING:
            raise Refused(
                f"{unit} is still starting (systemd says it is {STARTING}), so "
                "whether it will stop TCP 80 and 443 cannot be told yet. Run the "
                "installer again once it is up."
            )
        if code == 0 or code in NOT_RUNNING:
            return code == 0
        raise Refused(f"Could not tell whether {unit} runs: {failed(call, result)}")

    def _ufw(self):
        """ufw: active by ``ufw status``'s first line; opened by one rule,
        which ufw also saves."""
        if not self._present(UFW):
            return _absent("ufw", UFW)
        call, result = self._ask("asking ufw whether it is active", UFW, "status")
        first = (_text(result).splitlines() or [""])[0].strip()
        if status(result) == 0 and first == "Status: inactive":
            return _left("ufw")
        if status(result) != 0 or first != "Status: active":
            raise Refused(
                f"Could not tell whether ufw is active: {failed(call, result)}"
            )
        self._change("allowing TCP 80 and 443 in ufw", UFW, "allow", UFW_PORTS)
        return Found("ufw", OPENED, "ufw is active: TCP 80 and 443 are allowed in it.")

    def _firewalld(self):
        """firewalld: active by its service; opened in its default zone, at
        once and in its saved configuration (no reload, which would drop
        another rule made at run time)."""
        if not self._present(FIREWALL_CMD):
            return _absent("firewalld", FIREWALL_CMD)
        if not self._active("firewalld.service"):
            return _left("firewalld")
        ports = FIREWALLD_PORTS
        self._change("opening TCP 80 and 443 in firewalld", FIREWALL_CMD, *ports)
        self._change(
            "saving TCP 80 and 443 in firewalld's configuration",
            FIREWALL_CMD,
            "--permanent",
            *ports,
        )
        return Found(
            "firewalld",
            OPENED,
            "firewalld is active: TCP 80 and 443 are open in its default zone, "
            "now and after a restart. If this host's public interface is in "
            "another zone, open them there too (sudo firewall-cmd --zone=ZONE "
            "--add-port=80/tcp --add-port=443/tcp, then the same with "
            "--permanent).",
        )

    def _nft_read(self, what, parse, *arguments):
        """One of nft's JSON lists (``nft --json list ...``), read by
        ``parse``; ``Refused``, with nothing added, if it cannot be."""
        call, result = self._ask(what, NFT, "--json", "list", *arguments)
        if status(result) != 0:
            raise Refused(f"nftables' rules could not be read: {failed(call, result)}")
        try:
            return parse(result.output or b"")
        except ValueError as error:
            raise Refused(
                f"nftables' rules could not be read ({shown(str(error))}), so no "
                f"rule was added. Allow TCP 80 and 443 in {self.nftables_conf} "
                "and load it, then run the installer again."
            ) from None

    def _nftables(self, beside_firewalld):
        """nftables, through its service: active when the service runs;
        opened by a marked rule appended to each chain ``input_chains``
        chooses that lacks one, in the running rules only (the service's
        file is the operator's). Its chains are listed, not its whole
        ruleset, whose sets (a blocklist of many thousands of addresses)
        could pass a call's output limit; then only the chosen chains,
        each for the rule's mark, and every one is read before any rule
        is added. ``beside_firewalld``: firewalld, active, was opened, and
        keeps its rules in nftables while nftables' own service is off."""
        if not self._present(NFT):
            return _absent("nftables", NFT)
        if not self._active("nftables.service"):
            also = (
                " firewalld, which is active, keeps its own rules in nftables "
                "and was opened above."
                if beside_firewalld
                else ""
            )
            return _left("nftables", also)
        chains, left = self._nft_read(
            "listing nftables' chains", input_chains, "chains"
        )
        wanted = [
            chain
            for chain in chains
            if not self._nft_read(
                f"reading nftables' chain {' '.join(chain)}",
                lambda data, chain=chain: marked(data, chain),
                "chain",
                *chain,
            )
        ]
        conf = self.nftables_conf
        for family, table, chain in wanted:
            # Appended, so the chain's earlier rules (an operator's
            # blocklist or rate limit) still apply to 80 and 443. The names
            # are those input_chains checked, and one that is a word of
            # nft's own refuses here, as nft says.
            self._change(
                f"opening TCP 80 and 443 in nftables' chain {family} {table} {chain}",
                NFT,
                *nft_add((family, table, chain)),
                hint=(
                    f"Add the rule by hand (sudo nft add rule {family} {table} "
                    f"{chain} '{NFT_RULE}'), and to {conf}, or put right what nft "
                    "names, then run the installer again."
                ),
            )
        return self._nft_found(chains, wanted, left)

    def _nft_found(self, chains, wanted, left):
        """What ``_nftables`` says of an active nftables: the chains it
        chose (``chains``), those of them it added the rule to
        (``wanted``; the others already had it) and the input chains it
        left alone that drop what they do not allow (``left``)."""

        def named(some):
            """Chains, as nft names them."""
            return ", ".join(" ".join(chain) for chain in some)

        conf = self.nftables_conf
        if chains:
            state, words = OPENED, ["nftables is active."]
        else:
            state = NO_CHAIN
            words = [
                "nftables is active, but has no inet input chain that drops what "
                "it does not allow outside another tool's table (firewalld's, "
                "fail2ban's or netavark's, which are never changed), so no rule "
                f"was added. If its rules stop TCP 80 and 443, allow them in {conf}."
            ]
        if wanted:
            words.append(
                f"An accept rule for TCP 80 and 443 was added at the end of "
                f"{named(wanted)}, in its running rules only, until it loads its "
                f"rules again, as at a reboot. Add the same rule ({NFT_RULE}) to "
                f"{conf} to keep it. A rule earlier in the chain that drops or "
                "rejects that traffic still comes first."
            )
        had = [chain for chain in chains if chain not in wanted]
        if had:
            words.append(f"{named(had)} already had the rule ({MARK}).")
        if left:
            words.append(
                "These input chains drop what they do not allow and were left "
                f"alone, so they may still stop TCP 80 and 443: {', '.join(left)}. "
                "Allow the ports there if they do."
            )
        return Found("nftables", state, " ".join(words))


class Apt(Layer):
    """The Ubuntu/Debian family's: dpkg-query says what is installed,
    apt-get's update and install install it."""

    manager = "apt-get"
    nftables_conf = NFTABLES_DEBIAN
    unfinished = f"dpkg's work is not finished: {DPKG_FINISH}"

    def missing(self, names):
        """Those of ``names`` dpkg does not say are installed, in their
        order. Read strictly: one ``NAME STATUS`` line for each package
        dpkg knows, dpkg-query's own line for each it does not (which
        only status 1 may come with), each package once, in any order
        (the second form is its standard error); ``Refused`` otherwise.
        A package listed twice is installed for two architectures, and
        which status counts cannot be told."""
        names = packages(names)
        call, result = self._ask(
            "asking dpkg which packages are installed", DPKG_QUERY, *SHOW, *names
        )
        found = {}
        for line in _text(result).splitlines():
            if line.startswith(NOT_FOUND):
                name, word = line.removeprefix(NOT_FOUND), None
            else:
                name, _, word = line.partition(" ")
                word = word if word in STATUSES else ""
            if name in found:
                raise Refused(
                    f"Could not tell whether {shown(name)} is installed: dpkg-query "
                    "listed it more than once, as it does for a package installed "
                    "for more than one architecture. Install it for this host's "
                    f"own architecture by hand (sudo apt-get install {shown(name)}), "
                    "and remove the other architecture's copy if nothing needs it "
                    "(dpkg -l shows each), then run the installer again."
                )
            found[name] = word
        unknown = None in found.values()
        if (
            sorted(found) != sorted(names)
            or "" in found.values()
            or status(result) != (NONE_FOUND if unknown else 0)
        ):
            raise Refused(
                f"Could not tell which packages are installed: {failed(call, result)}"
            )
        return tuple(name for name in names if found[name] != INSTALLED)

    def add_source(self, path, address, suite, component, key):
        """Have apt install from ``address`` too (``source``), by the file
        ``path``, the caller's own; return whether it had to be written.
        Any other content there is replaced: a changed key, or a repair.
        ``Refused``, nothing written, if another file names the address:
        apt reads no source at all while two give one address different
        keys. apt reads the new file at its next update (``install``)."""
        self._refuse_others(path, address)
        content = source(address, suite, component, key)
        try:
            if records.whole(self.store, path) == content:
                return False
        except (FileNotFoundError, ValueError):
            pass  # not there, or not a plain file that only root may change
        self.store.write(path, content, mode=0o644)
        return True

    def _refuse_others(self, path, address):
        """Refuse a source file but ``path`` that names ``address``, by
        http too, outside a comment, or that cannot be read."""
        place = address.partition("://")[2]
        files = [APT_SOURCES_DIR / name for name in self.store.entries(APT_SOURCES_DIR)]
        for file in (APT_SOURCES, *files):
            if file == path or not file.name.endswith(SOURCE_NAMES):
                continue
            try:
                text = self.store.read(file, records.LIMIT).decode("utf-8", "replace")
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                known = isinstance(error, OSError)
                why = unopened_file(error) if known else "is too large to read"
                raise Refused(
                    f"{shown(str(file))} {why}, so whether it names {address} cannot "
                    f"be known. {AGAIN}"
                ) from None
            lines = [line for line in text.splitlines() if place in line]
            if any(not line.lstrip().startswith("#") for line in lines):
                name = shown(str(file))
                raise Refused(
                    f"{name} already gives apt the address {address}. The installer "
                    "adds that address itself, and apt stops working if two files "
                    "give it with different keys. If the file holds nothing else, "
                    f"turn it off: sudo mv {name} {name}{TURNED_OFF}. If it holds "
                    "other entries too, put a # before each line of this one (in a "
                    ".sources file, all lines up to the next empty one). Then run "
                    "the installer again."
                )

    def _install(self, names):
        """apt-get's update, then its install of ``names``."""
        self._apt("update")
        self._apt("install", names)

    def _apt(self, command, names=()):
        """Run apt-get's ``command`` until it ends well, tried again while
        it could not get a lock, for at most ``LOCK_WAIT`` seconds in all,
        each try waiting for dpkg's lock for what is left of that, in
        whole seconds; the wait is said once. ``Refused`` past it, naming
        the lock and the time spent, or on any other failure, with what
        to do: a stopped install, or one that failed otherwise, may leave
        dpkg's work half done; an update runs no dpkg, so it is only put
        right and run again."""
        now = self.supervisor.syscalls.now
        start = now()
        end = start + LOCK_WAIT
        told = False
        while True:
            call = apt_call(command, max(0, int(end - now())), names)
            result = self._run(call)
            code = status(result)
            if code == 0:
                return
            held = [
                line
                for line in _text(result).splitlines()
                if line.startswith(LOCK_LINE)
            ]
            if code != LOCKED or not held:
                ended = result.ended
                stopped = ended.timed_out or ended.overflowed
                hint = (APT_STOPPED if stopped else APT_HALF) if names else AGAIN
                raise Refused(f"{failed(call, result)} {hint}")
            lock = shown(held[0].removeprefix("E: "))
            if now() >= end:
                raise Refused(
                    f"{call.what} could not get its lock within {LOCK_WAIT} s (it "
                    f"waited {now() - start:.0f} s): {lock}. Wait for what holds it "
                    "to finish, then run the installer again."
                )
            if not told:
                self.say(
                    f"{call.what} is waiting for a lock ({lock}); trying again "
                    f"every {RETRY:.0f} s, for up to {LOCK_WAIT} s."
                )
                told = True
            self.supervisor.pause(min(end, now() + RETRY))


class Dnf(Layer):
    """The RHEL family's: rpm says what is installed, dnf installs it."""

    manager = "dnf"
    nftables_conf = NFTABLES_RHEL
    unfinished = (
        "A name that another package only provides is not installed by that "
        "name: name the package itself. Otherwise check the host with sudo "
        "dnf check, then run the installer again."
    )

    def missing(self, names):
        """Those of ``names`` rpm does not say are installed, in their
        order. Read strictly: each line a package's name (an installed
        one, once for each architecture it is installed for) or rpm's
        line for one not installed, each package one way or the other,
        and the status 0 exactly when none is missing; ``Refused``
        otherwise."""
        names = packages(names)
        call, result = self._ask(
            "asking rpm which packages are installed", RPM, *RPM_QUERY, *names
        )
        installed, absent, other = set(), set(), False
        for line in _text(result).splitlines():
            not_there = RPM_ABSENT.fullmatch(line)
            if line in names:
                installed.add(line)
            elif not_there and not_there[1] in names:
                absent.add(not_there[1])
            else:
                other = True
        code = status(result)
        if (
            other
            or installed | absent != set(names)
            or installed & absent
            or code is None
            or (code == 0) != (not absent)
        ):
            raise Refused(
                f"Could not tell which packages are installed: {failed(call, result)}"
            )
        return tuple(name for name in names if name in absent)

    def _install(self, names):
        """dnf's install of ``names``, in one call; a call stopped while
        dnf said it was waiting for another dnf's lock says so."""
        call = dnf_call(names)
        result = self._run(call)
        if status(result) == 0:
            return
        lines = [line for line in _text(result).splitlines() if line.strip()]
        waiting = bool(lines) and lines[-1].startswith(DNF_WAITING)
        hint = DNF_LOCKED if result.ended.timed_out and waiting else DNF_HALF
        raise Refused(f"{failed(call, result)} {hint}")


# Each family's layer, by ``platforms.Family``'s key.
LAYERS = {"debian": Apt, "rhel": Dnf}


def layer(release, run, store, supervisor, say):
    """The distribution layer for ``release``, the one the platform check
    found (``platforms.distribution``): its family's, never one found by
    probing the host again. ``ValueError`` for a family with no layer."""
    try:
        kind = LAYERS[release.family]
    except KeyError:
        raise ValueError(
            f"{release.name}'s family ({release.family}) has no distribution layer"
        ) from None
    return kind(run, store, supervisor, say)
