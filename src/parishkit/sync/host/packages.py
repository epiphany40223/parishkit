"""The packages Sync needs on the host, installed with apt (task 7.2b).

The host-tooling spec's Layout (``packages``) and The installer's
acquisition, its first step after the sweep (7.2-Q12): what is missing,
by ``dpkg-query`` read strictly (``missing``, R-REF-10); then apt-get's
``update``, ``install`` and ``clean`` (``apt``, ``clean``), each held
(7.2-Q10) in exactly ``apt_call``'s shape, which the installer's holder
mode accepts through ``holds``, on the fixed base (``LC_ALL=C.UTF-8``)
and ``ENVIRONMENT``, with a bounded wait for apt's locks (R-OTH-9); and
then every package checked installed (``all_installed``). A signal stops
an apt-get call at once (R-PROC-2); the installer then adds ``STOPPED``
(7.2-Q9), as the refusal of an update or install stopped at its limit
does. The 7.2-Q labels are task 7.2's decisions, as the host-tooling
spec's installer section records them.
"""

import re

from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import Call, program_answer, status

from . import paths
from .oneoff import CALL_LIMIT, GRACE

# What Sync needs, in this order everywhere: Podman and its network stack
# (netavark, and aardvark-dns, a named network's DNS), the CA
# certificates, and curl, the downloader (7.2c on, 7.2-Q7). Each is named, even
# where Ubuntu's podman already depends on it.
PACKAGES = ("podman", "netavark", "aardvark-dns", "ca-certificates", "curl")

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
# never removes a package: ``-y`` would let apt remove one that conflicts
# (Docker CE's containerd.io, say), which the administrator never
# consented to, so with ``--no-remove`` apt refuses, changing nothing,
# and its lines name the conflict. dpkg asks about a configuration file
# an administrator changed even so (DEBIAN_FRONTEND covers debconf
# only), with no one to answer: it keeps theirs, or takes the default.
COMMANDS = {
    "update": ("update", "-q"),
    "install": ("install", "-y", "-q", "--no-install-recommends", "--no-remove")
    + ("-o", "Dpkg::Options::=--force-confdef")
    + ("-o", "Dpkg::Options::=--force-confold"),
    "clean": ("clean",),
}
# What apt-get's calls add to the fixed base: no question from debconf;
# Ubuntu's needrestart hook, which apt runs after an install, restarts
# no service (the portal's included) and asks nothing; ucf keeps a
# configuration file an administrator changed, as dpkg's confold does;
# and apt-listchanges, if installed, shows no news and waits for none.
ENVIRONMENT = (
    ("DEBIAN_FRONTEND", "noninteractive"),
    ("NEEDRESTART_SUSPEND", "1"),
    ("UCF_FORCE_CONFFOLD", "1"),
    ("APT_LISTCHANGES_FRONTEND", "none"),
)
# The wait for apt's locks, all tries together, in whole seconds; how
# often apt is tried again meanwhile; and each try's own time, on top of
# what is left of the wait (the bash's APT_LOCK_WAIT, APT_RETRY and
# STEP_LIMIT), so a long wait never eats the time the step needs.
APT_LOCK_WAIT = 600
# clean, a warning only, waits for no lock: one try, and a lock is its
# warning.
CLEAN_WAIT = 0
APT_RETRY = 5.0
STEP_LIMIT = 900.0
WAIT = re.compile(r"DPkg::Lock::Timeout=(0|[1-9][0-9]{0,2})")
# apt's status and line for a lock it could not get (apt 2.7's words):
# another process holds it, named or not (it may have ended between
# apt's reads, or be out of apt's sight: /proc's hidepid, another PID
# namespace), or its open failed.
LOCKED = 100
LOCK_LINE = "E: Could not get lock "
LOCK = re.compile(
    re.escape(LOCK_LINE)
    + r"(\S+?)(?:\. It is held by process ([0-9]{1,10})(?: \((.*)\))?"
    + r"| - open \([^()]*\))"
)
# How many of apt's last lines a failure says (the bash's).
LAST_LINES = 5
# What a failed apt-get step says to do, after how it failed.
AGAIN = (
    "Put that right (for a lock, wait for the process that holds it to "
    "finish), then run the installer again."
)
# How dpkg's work left half done is finished; what an apt-get call
# stopped before its end adds (7.2-Q9); and what an install that failed
# any other way adds, since dpkg may have run (a maintainer script that
# failed, a process the kernel killed for memory).
FINISH = "run sudo dpkg --configure -a, then run the installer again."
STOPPED = (
    f"apt-get was stopped before it ended, which can leave dpkg's work half "
    f"done: {FINISH}"
)
HALF = f"If dpkg had started, its work may be half done: {FINISH}"


class Refused(Exception):
    """The packages cannot be looked up or installed: the message says
    why. It comes after the sweep, so it never says nothing was changed;
    the installer adds what the run did."""


def _text(result):
    """What a call wrote, as text."""
    return (result.output or b"").decode("utf-8", "replace")


def missing(look):
    """The packages of ``PACKAGES`` that are not installed, in its order;
    ``Refused`` if dpkg-query's answer cannot be read (R-REF-10).

    ``look`` runs the call unheld (the run's ``plain_run``). dpkg-query
    writes its line for a package it does not know to standard error,
    which the call's output file takes with the rest, in an order that
    is not fixed: so lines are read as a set, each package exactly once.
    """
    call = Call(
        "looking up the packages Sync needs",
        (str(paths.DPKG_QUERY), *SHOW, *PACKAGES),
        CALL_LIMIT,
        GRACE,
    )
    result = look(call)
    code, said = program_answer(result, "dpkg-query")
    found, twice = {}, []
    for line in _text(result).splitlines():
        if line.startswith(NOT_FOUND):
            name, word = line.removeprefix(NOT_FOUND), None
        else:
            name, _, word = line.partition(" ")
            word = word if word in STATUSES else ""
        if name in found:
            twice.append(name)
        found[name] = word
    if twice:
        # A package installed for two architectures is listed once for
        # each: which status counts cannot be told.
        raise Refused(
            "Could not tell which of the packages Sync needs are installed: "
            f"dpkg-query listed {shown(twice[0])} more than once, as it does "
            "for a package installed for more than one architecture."
        )
    unknown = None in found.values()
    if (
        sorted(found) != sorted(PACKAGES)
        or "" in found.values()
        or code != (NONE_FOUND if unknown else 0)
    ):
        raise Refused(
            f"Could not tell which of the packages Sync needs are installed ({said})."
        )
    return tuple(name for name in PACKAGES if found[name] != INSTALLED)


def all_installed(look):
    """Refuse (``Refused``) unless dpkg now says every package of
    ``PACKAGES`` is installed, after an install apt said succeeded: one
    still not (a trigger pending, a package half configured) fails
    closed, naming each, and says how to finish dpkg's work."""
    left = missing(look)
    if left:
        verb = "is" if len(left) == 1 else "are"
        raise Refused(
            f"apt-get install ended well, but dpkg says {', '.join(left)} {verb} "
            f"still not installed, so dpkg's work is not finished: {FINISH}"
        )


def apt_call(command, wait, names=()):
    """apt-get's ``command`` (``COMMANDS``), as the flow runs it and as the
    installer's holder mode accepts it (``holds``): ``wait`` the whole
    seconds apt may wait for dpkg's lock, ``names`` the packages
    ``install`` installs. Its limit is ``STEP_LIMIT`` on top of ``wait``."""
    argv = (str(paths.APT_GET), "-o", f"DPkg::Lock::Timeout={wait}")
    argv += (*COMMANDS[command], *names)
    return Call(f"apt-get {command}", argv, STEP_LIMIT + wait, GRACE, ENVIRONMENT)


def holds(argv):
    """Whether ``argv`` is exactly one of ``apt_call``'s (B-3): its wait a
    whole number from 0 to ``APT_LOCK_WAIT``, written as the builder
    writes it, and for ``install`` the packages one or more of
    ``PACKAGES``, in its order, none twice; for the others none."""
    argv = tuple(argv)
    found = WAIT.fullmatch(argv[2]) if len(argv) > 3 else None
    if found is None or int(found[1]) > APT_LOCK_WAIT or argv[3] not in COMMANDS:
        return False
    command, wait = argv[3], int(found[1])
    names = argv[len(apt_call(command, wait).argv) :]
    if command != "install":
        if names:
            return False
    elif not names or names != tuple(name for name in PACKAGES if name in names):
        return False
    return argv == apt_call(command, wait, names).argv


def lock(result):
    """The lock apt says it could not get, and its holder, in words
    (shown bounded), from apt's first line for one; None if it wrote
    none, or one of another form, which is then a plain failure."""
    for line in _text(result).splitlines():
        if line.startswith(LOCK_LINE):
            found = LOCK.fullmatch(line)
            if found is None:
                return None
            holder = ""
            if found[2]:
                name = f", {shown(found[3])}" if found[3] is not None else ""
                holder = f" (process {found[2]}{name})"
            return f"the lock {shown(found[1])}{holder}"
    return None


def failed(call, result):
    """apt-get's failure in words (R-OTH-9): how it ended (its status, or
    stopped at its limit, with the limit and the time it ran, R-PROC-1,
    or for its output, R-PROC-22) and its last lines, each shown
    bounded."""
    ended = result.ended
    how = f"exited with status {ended.status}."
    if ended.timed_out:
        how = (
            f"did not finish within its limit ({call.limit:.0f} s; it ran "
            f"{ended.elapsed:.0f} s)."
        )
    elif ended.overflowed:
        how = "wrote more output than its limit, so it was stopped."
    lines = [shown(line) for line in _text(result).splitlines() if line.strip()]
    last = f" Its last lines: {' | '.join(lines[-LAST_LINES:])}." if lines else ""
    return f"{call.what} {how}{last}"


def apt(run, supervisor, say, command, names=(), advice=AGAIN, wait=APT_LOCK_WAIT):
    """Run apt-get's ``command`` (``apt_call``) through ``run``, the run's
    held run, until it succeeds; ``Refused`` if it fails, naming how
    (``failed``), then ``advice``; but an update or install stopped at
    its limit says ``STOPPED`` instead, and an install that failed any
    other way, ``HALF`` (7.2-Q9): only a lock is sure to come before
    dpkg.

    apt waits for dpkg's lock itself (``DPkg::Lock::Timeout``), but not
    for its lists' or its cache's (apt 2.7 takes those through
    ``pkgAcquire::GetLock``, which never waits). So while apt ends with
    ``LOCKED`` and its line for a lock (``lock``), it is tried again
    every ``APT_RETRY`` seconds through the supervisor's pause, which a
    signal ends at once (R-PROC-2); the wait is said once (``say``).
    All tries of this command together wait at most ``wait`` seconds
    (each command its own): each try may wait for dpkg's lock for what
    is left of it, in whole seconds, so the first gets all of it and the
    last, once it has run out, none. Past it, the refusal names the
    lock, its holder, the limit and the time spent.
    """
    clock = supervisor.syscalls.now
    start = clock()
    end = start + wait
    waiting = False
    while True:
        call = apt_call(command, max(0, int(end - clock())), names)
        result = run(call)
        if status(result) == 0:
            return
        held = lock(result) if status(result) == LOCKED else None
        if held is None:
            # The hint's words say to run the installer again, in place of
            # ``advice``; clean's failure is only a warning (7.2-Q8).
            ended = result.ended
            stopped = command != "clean" and (ended.timed_out or ended.overflowed)
            hint = STOPPED if stopped else HALF if command == "install" else advice
            raise Refused(
                " ".join(part for part in (failed(call, result), hint) if part)
            )
        if clock() >= end:
            # A command that waits (update, install) says how long; clean
            # waits for none.
            spent = f"it waited {clock() - start:.0f} s"
            within = (
                f" within the wait for apt's locks (the limit is {wait} s; {spent})"
            )
            raise Refused(
                f"{call.what} could not get {held}"
                f"{within if wait else ', and waits for no lock'}. {advice}".strip()
            )
        if not waiting:
            say(
                f"{call.what} could not get {held}; trying again every "
                f"{APT_RETRY:.0f} s, for up to {wait} s."
            )
            waiting = True
        supervisor.pause(min(end, clock() + APT_RETRY))


def clean(run, supervisor, say):
    """Empty apt's package cache (``apt-get clean``) after an install, so
    its room is free before the images are pulled; a failure is a
    warning only (7.2-Q8), said, and the run goes on. It waits for no
    lock (``CLEAN_WAIT``): one held, its warning says so."""
    try:
        apt(run, supervisor, say, "clean", advice="", wait=CLEAN_WAIT)
    except Refused as refusal:
        say(
            f"Warning: {refusal} apt's package cache is left as it is; the run goes on."
        )
