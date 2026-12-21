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
  conflict refuses. No package cache is emptied afterwards.
- Every firewall is looked for whatever the family (firewalld can run
  on Debian), and each active one is opened.
- firewalld: the ports go in its default zone, at once and in its saved
  configuration, so no reload drops another rule made at run time.
- nftables: an accept rule, marked ``MARK`` so a re-run finds it and
  adds none, goes first in each base chain of an ``inet`` table hooked
  on input. Other families' tables are left alone: iptables-nft keeps
  its own there, and a rule nft adds to one breaks iptables' reading of
  it (Stewardship's host half uses iptables). The rule is in the running
  rules only: the service's file is the operator's, so the message
  names it and asks for the rule to be added there.

Nothing calls this layer yet: the installer (the spec's slice 8) is its
first caller. Whether that one holds the changing calls under a lock
holder, as Sync's installer holds apt's (7.2-Q10), is the installer's
to settle: the layer runs every call through the one ``run`` it is
given.
"""

import re
from dataclasses import dataclass

from . import jsondata
from .layout import (
    APT_GET,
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
# apt's status and the start of its line for a lock it could not get.
LOCKED = 100
LOCK_LINE = "E: Could not get lock "

# rpm's question, one name a line for each installed package (twice for
# one installed for two architectures), and its line for one that is not.
RPM_QUERY = ("-q", "--queryformat", "%{NAME}\\n")
RPM_ABSENT = re.compile(r"package (\S+) is not installed")
# dnf's install: no question, its metadata refreshed first, no weak
# dependencies; without --allowerasing it never removes a package.
DNF_INSTALL = ("install", "-y", "-q", "--refresh", "--setopt=install_weak_deps=False")
# What dnf says while another dnf holds its lock (dnf 4's words, to
# confirm on a real RHEL 10 image, P-2e).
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
# An nftables table's or chain's name, as nft reads one unquoted.
NFT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
# systemctl is-active's statuses for a unit that does not run: not
# active, and no such unit (systemctl(1), Exit status).
NOT_RUNNING = (3, 4)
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
    (its status, or stopped at its limit, with the limit and the time it
    ran, or for its output) and its last lines, each shown bounded."""
    ended = result.ended
    if ended.timed_out:
        how = (
            f"did not finish within its limit ({call.limit:.0f} s; it ran "
            f"{ended.elapsed:.0f} s)"
        )
    elif ended.overflowed:
        how = "wrote more output than its limit, so it was stopped"
    else:
        how = f"exited with status {ended.status}"
    lines = [shown(line) for line in _text(result).splitlines() if line.strip()]
    last = f"; its last lines: {' | '.join(lines[-LAST_LINES:])}" if lines else ""
    return f"{shown(' '.join(call.argv))} {how}{last}."


def _absent(firewall, program):
    """What ``open_web`` says of a firewall that is not installed."""
    return Found(firewall, ABSENT, f"{firewall} is not installed ({program}).")


def _left(firewall):
    """What ``open_web`` says of a firewall that is not active."""
    return Found(
        firewall,
        LEFT,
        f"{firewall} is installed but not active, so it was left off: the tools "
        "never turn a firewall on (P-20).",
    )


def apt_call(command, wait, names=()):
    """apt-get's ``command`` (``APT_COMMANDS``): ``wait`` the whole seconds
    apt may wait for dpkg's lock, ``names`` the packages ``install``
    installs; its limit is ``STEP_LIMIT`` on top of ``wait``."""
    argv = (str(APT_GET), "-o", f"DPkg::Lock::Timeout={wait}")
    argv += (*APT_COMMANDS[command], *names)
    return Call(f"apt-get {command}", argv, STEP_LIMIT + wait, GRACE, APT_ENVIRONMENT)


def dnf_call(names):
    """dnf's install of ``names``: its limit bounds the wait for dnf's own
    lock (``LOCK_WAIT``) on top of the step's time."""
    argv = (str(DNF), *DNF_INSTALL, *names)
    return Call("dnf install", argv, STEP_LIMIT + LOCK_WAIT, GRACE)


def input_chains(data):
    """From ``nft --json list ruleset``'s answer: the chains P-20's rule
    goes in, as ``(family, table, chain)``, and those already holding it
    (by its comment, ``MARK``). The chains are the base chains of the
    ``inet`` family that filter on the input hook, but firewalld's own
    table's (firewalld's to open). ``ValueError`` for an answer that is
    not nft's, or a name nft would not read unquoted."""

    def checked(fields):
        """What is wrong with nft's answer, or None."""
        if isinstance(fields, dict) and isinstance(fields.get("nftables"), list):
            return None
        return "it holds no list of nftables' objects"

    chains, marked = [], set()
    for item in jsondata.parsed(data, checked)["nftables"]:
        if not isinstance(item, dict):
            raise ValueError("an object of it is not a JSON object")
        chain, rule = item.get("chain"), item.get("rule")
        if isinstance(rule, dict) and rule.get("comment") == MARK:
            marked.add((rule.get("family"), rule.get("table"), rule.get("chain")))
        if not isinstance(chain, dict):
            continue
        kind = (chain.get("family"), chain.get("type"), chain.get("hook"))
        if kind != ("inet", "filter", "input") or chain.get("table") == "firewalld":
            continue
        names = (chain.get("table"), chain.get("name"))
        if not all(
            isinstance(name, str) and NFT_NAME.fullmatch(name) for name in names
        ):
            raise ValueError(f"a chain's name is not one nft reads plainly: {names!r}")
        chains.append(("inet", *names))
    return chains, marked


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
        found = (self._ufw(), self._firewalld(), self._nftables())
        for one in found:
            self.say(one.words)
        if all(one.state in (ABSENT, LEFT) for one in found):
            self.say(
                "No active firewall was found on this host, so none was changed. "
                "A cloud provider's firewall is the operator's: allow TCP 80 and "
                "443 in it."
            )
        return found

    def _ask(self, what, program, *arguments):
        """Run one lookup; return the call and its result."""
        call = Call(what, (str(program), *arguments), LOOK_LIMIT, GRACE)
        return call, self.run(call)

    def _change(self, what, program, *arguments):
        """Run one change to a firewall; ``Refused`` unless it ends well."""
        call = Call(what, (str(program), *arguments), CHANGE_LIMIT, GRACE)
        result = self.run(call)
        if status(result) != 0:
            raise Refused(f"{failed(call, result)} {AGAIN}")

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
        which starts nothing); ``Refused`` when it cannot tell."""
        call, result = self._ask(
            f"asking whether {unit} runs", SYSTEMCTL, "is-active", unit
        )
        code = status(result)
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
            "now and after a restart.",
        )

    def _nftables(self):
        """nftables, through its service: active when the service runs;
        opened by a marked rule first in each chain ``input_chains``
        names that lacks one, in the running rules only (the service's
        file is the operator's)."""
        if not self._present(NFT):
            return _absent("nftables", NFT)
        if not self._active("nftables.service"):
            return _left("nftables")
        call, result = self._ask(
            "reading nftables' rules", NFT, "--json", "list", "ruleset"
        )
        if status(result) != 0:
            raise Refused(f"nftables' rules could not be read: {failed(call, result)}")
        try:
            chains, marked = input_chains(result.output or b"")
        except ValueError as error:
            raise Refused(
                f"nftables' rules could not be read ({shown(str(error))}), so no "
                f"rule was added. Allow TCP 80 and 443 in {self.nftables_conf} "
                "and load it, then run the installer again."
            ) from None
        if not chains:
            return Found(
                "nftables",
                NO_CHAIN,
                "nftables is active, but has no inet chain on the input hook for "
                "the tools to open, so it was left as it is. If its rules filter "
                f"what reaches this host, allow TCP 80 and 443 in "
                f"{self.nftables_conf}.",
            )
        ports = NFT_PORTS
        for family, table, chain in chains:
            if (family, table, chain) in marked:
                continue
            # nft joins its arguments and parses them as one rule, so the
            # set and the quoted comment are each one argument; the names
            # are those input_chains checked.
            self._change(
                f"opening TCP 80 and 443 in nftables' chain {family} {table} {chain}",
                NFT,
                *("insert", "rule", family, table, chain, "tcp", "dport", ports),
                *("accept", "comment", f'"{MARK}"'),
            )
        named = ", ".join(" ".join(chain) for chain in chains)
        return Found(
            "nftables",
            OPENED,
            f"nftables is active: TCP 80 and 443 are open in its running rules "
            f"({named}), until it loads its rules again, as at a reboot. Add the "
            f'same rule (tcp dport {ports} accept comment "{MARK}") to '
            f"{self.nftables_conf} to keep it.",
        )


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
                    "for more than one architecture."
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
        to do: a stopped update or install may leave dpkg's work half
        done, and so may an install that failed otherwise."""
        now = self.supervisor.syscalls.now
        start = now()
        end = start + LOCK_WAIT
        told = False
        while True:
            call = apt_call(command, max(0, int(end - now())), names)
            result = self.run(call)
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
                hint = APT_STOPPED if stopped else APT_HALF if names else AGAIN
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
        result = self.run(call)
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
