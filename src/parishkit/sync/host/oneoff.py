"""One-off containers, for the host command and the installer alike.

The host-tooling spec's Layout (``oneoff``) and these requirements:

- **Naming** (R-OTH-1): each one-off is ``parishkit-sync-run-NUMBER-RANDOM``,
  a number and 64 random bits (a token of ``durable``'s one form), so no
  other run's one-off, even one a killed run left under the same number,
  has its name. A host command gives its process ID and a token of its
  own. The updater's and the installer's hooks are given no process ID:
  theirs is the run's own ID, 64 random bits too, after the number of the
  one-off in the run (``calls.OneOffs``). A container that already has the
  name is refused, never removed or run over; removal is by that exact
  name.
- **Hardening** (R-OTH-2, R-OTH-4, R-OTH-7): ``--rm``, ``--pull=never`` (only
  an image the installer verified and pulled runs), ``--log-driver none``
  (nothing a command prints, a setup code say, reaches the journal),
  exactly smoke.sh's ``HARDENED`` flags (a test keeps them the same), and
  the image by digest, after every option: a digest reference starts
  with a letter or digit, so it can never be read as an option.
- **The run-time check** (R-OTH-2; the spec's Structural tests): each host's
  ``run`` calls ``check`` before it starts anything, and refuses a ``podman
  run`` or ``podman create`` that does not start with the flags above,
  held under a lock holder or not. It fails closed: the flags must come
  first, as ``run_call`` writes them, so no option's value can pass for
  one, and ``podman container run``, or an option before Podman's
  command, is refused outright. The options after them are read as
  Podman's pflag reads them, by arity (``OPTIONS``): an option that takes
  a value takes the next argument, whatever it looks like (``--name
  --rm``, ``--volume --``), or its ``=value``; one that takes none takes
  nothing. Any option the flows never write, in any form, is refused, so
  nothing whose arity this table does not know can shift where the image
  is. The image is then the first argument that is not an option, or the
  one after a ``--`` that is not a value. Podman takes a repeated flag's
  last value, so a later ``--rm``, ``--pull`` or ``--log-driver``, in
  any spelling (``--pull always``, ``--log-driver=journald``), before
  the image is refused too: the required flags are the ones Podman acts
  on.
- **Podman's answers** (R-REF-10): a lookup answers "absent" only by
  Podman's documented status for it (``container exists``: 0 exists, 1
  does not; ``rm``: 1, no such container); a timeout or any other status
  refuses (``OneOffError``), saying what Podman said. A ``run`` that
  Podman refuses because a container has its name already (``FAILED``,
  in its words for that: ``name_taken``) made nothing of this run's.
- **Leftovers** (R-LCK-12, R-LCK-16, R-PROC-10): ``listing`` finds every
  one-off by its prefix, so a run refuses while one exists; one whose
  client ended any way but cleanly is removed by its exact name
  (``remove``), never by a pattern. What an administrator is told of one is
  ``left``'s, the same from every tool.

Pure logic: each function takes ``run``, which runs one ``supervise.Call``
and returns its ``supervise.Result`` (a host's ``run``, or one that holds
the call under a lock holder), so all of it is tested against the fake
Podman of the tests' harness.
"""

import posixpath
import re

from parishkit.hosttools import supervise
from parishkit.hosttools.locks import program
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import Call

from . import paths
from .state import HELP, UNIT_PREFIX, by_digest, few

# Every one-off's name starts so (the installer and the end-to-end test
# look for it), then the run's process ID, or the one-off's number in it,
# and 16 lowercase hexadecimal characters.
PREFIX = "parishkit-sync-run-"
NAME = re.compile(r"parishkit-sync-run-[1-9][0-9]*-[0-9a-f]{16}")
# The commands of Sync's that must not be cut off: each changes the whole
# database, and may leave it half changed. Sync's others change it in
# transactions, or not at all. How an administrator sees a one-off's command.
WHOLE = ("migrate", "restore")
SEE = f"sudo podman ps --all --no-trunc --filter name=^{PREFIX}"

# Exactly smoke.sh's HARDENED and Sync's unit's hardening: no
# capabilities, no privilege gain, a read-only root filesystem and a
# private /tmp (tests/sync/host/test_oneoff.py keeps them the same).
HARDENED = (
    *("--cap-drop", "ALL"),
    *("--security-opt", "no-new-privileges"),
    "--read-only",
    *("--tmpfs", str(paths.IMAGE_TMP)),
)

# What each Podman command that makes a container must start with; ``run``
# writes them first, ``check`` refuses a call without them.
REQUIRED = {
    "run": ("--rm", "--pull=never", "--log-driver", "none"),
    "create": ("--log-driver", "none"),
}
# The options none may give again after REQUIRED's, before the image:
# pflag takes a repeated flag's last value, so a later ``--rm``,
# ``--pull=always`` or ``--log-driver journald`` would undo the required
# one, and ``--log-opt`` configures the log driver ``none`` turns off.
# Podman has no short or abbreviated spelling of any of them.
GUARDED = {
    "run": ("--rm", "--pull", "--log-driver", "--log-opt"),
    "create": ("--log-driver", "--log-opt"),
}

# Every option the flows write for ``podman run`` or ``create``, by its
# arity as Podman's pflag reads it: True for one that takes a value
# (``--name NAME`` or ``--name=NAME``), False for a flag, which takes none
# and is written bare. ``check`` refuses any other option, and any other
# form of these (``--rm=false``, a short ``-v``): it cannot know where an
# unknown option's value ends, so where the image is. Each later task
# that writes another option adds it here.
OPTIONS = {
    **dict.fromkeys(
        ("--name", "--log-driver", "--pull", "--cap-drop", "--security-opt"), True
    ),
    **dict.fromkeys(("--tmpfs", "--network", "--volume"), True),
    **dict.fromkeys(("--rm", "--read-only", "--interactive", "--tty"), False),
}

# Sync's network and volumes, as its units name them (deploy/sync/host).
NETWORK = "parishkit-sync"
DATA_VOLUME = "parishkit-sync-data"
STATIC_VOLUME = "parishkit-sync-static"

# Podman's documented statuses: ``container exists`` answers 0 or 1 and
# ``rm`` 1 for a container that is not there (R-REF-10); 125 is Podman's
# own failure, before the container's command ran.
EXISTS = 0
ABSENT = 1
FAILED = 125

# The limit of a lookup or a removal, and the grace of every Podman call,
# in seconds.
CALL_LIMIT = 60.0
GRACE = 10.0
# The two longest waits of the hooks' calls (``calls.LIMITS``): an image's pull;
# and Sync's start. The pair's start jobs follow each other, 300 s each; then
# comes the slower verdict on a container's health, Sync's: its start period,
# 120 s, and three checks of 70 s.
PULL_LIMIT = 3600.0
START_LIMIT = 930.0


def minutes(limit):
    """The whole minutes that a held call of ``limit`` seconds may go on once its
    tool is gone: until its limit and its grace (``locks.Holder``), rounded up."""
    return -int(-(limit + GRACE) // 60)


# A call has no input, so bash opens the file a one-off reads and then
# becomes Podman: ``bash -c READ bash FILE podman run ...``. ``check`` reads
# the Podman call inside it, and lets bash run nothing but that and what follows.
READ = 'exec "${@:2}" <"$1"'
READING = (str(paths.BASH), "-c", READ, "bash")
# And the quadlet generator's dry run, over the units in a directory: bash sets
# the variable that names it, so that it is among the arguments a holder checks,
# and becomes the generator.
DRY = 'export QUADLET_UNIT_DIRS="$2"; exec "$1" --dryrun'
DRY_RUN = (str(paths.BASH), "-c", DRY, "bash")
# The waits (the deployment plan's "How the hooks wait"): each a bash loop that
# asks, and sleeps while the answer is "not yet", so that a signal to the call's
# group or the call's limit ends it, its ``sleep`` too. Each is given systemctl,
# Podman, the hold's path and the services, in one argument, and looks at all of
# them each time round, so it ends with 0 only if one look found every one right.
# No answer ends it, and so does a clear "no"; a job of systemd's for the service,
# queued or running, is always "not yet", since what it says until then is old.
# Its count of restarts is from after the start only because ``units.start`` has
# it reset first: systemd keeps it through a stop that ends a crash loop.
# What it waits for, and why it gave up, is its output.
LOOP = """last= show={{{{.State.Health.Status}}}}
while :; do
  waiting=
  for unit in $4; do
    name=${{unit%.service}}
    said=$("$1" show --property=ActiveState,SubState,Job,NRestarts "$unit") || exit 1
    case $said in
      *Job=[1-9]*) waiting="$waiting $unit" ;;
{cases}
    esac
  done
  [ -n "$waiting" ] || exit 0
  [ "$waiting" = "$last" ] || echo "Waiting for$waiting"
  last=$waiting
  sleep 2
done"""
# systemd has no job for them.
IDLE = "      *) ;;"
# They are down, and no container of theirs has a process: one may outlive its
# service, also paused or stopping, which Podman 4.9's ``ps`` leaves out without
# ``--all`` (and "stopping" is no status that it can filter on). ``--sync`` has it
# look again at a state that it saved: one that a ``podman rm`` left behind when
# it was cut off would otherwise stay. It is asked twice, since it also fails if
# a container goes while it looks. A container that is left of a service that is
# down is said as SERVICE=CONTAINER. Podman's units name a container after the
# unit, or else with "systemd-" first.
LEFT = r"""      *ActiveState=inactive*|*ActiveState=failed*)
        left=$(
          for try in 1 2; do
            "$2" ps --all --sync --format "{{.State}} {{.Names}}" \
              --filter "name=^(systemd-)?$name\$" && exit
            sleep 1
          done
          exit 1
        ) || exit 1
        while read -r state container; do
          case $state in
            ""|created|stopped|exited|removing) ;;
            *) waiting="$waiting $unit=$container" ;;
          esac
        done <<<"$left" ;;
"""
DOWN = LEFT + '      *) waiting="$waiting $unit" ;;'
# None that is down has such a container; one that is up, or that systemd is about to
# start again, is right as it is. Asked before Sync is held, so nothing stops yet.
CLEAR = LEFT + "      *) ;;"
# They are up: a unit that systemd restarted, or is about to, has failed.
FAILED_START = """      *NRestarts=[1-9]*|*SubState=auto-restart*)
        echo "$unit stopped again after it was started"; exit 1 ;;"""
NOT_UP = """      *ActiveState=activating*) waiting="$waiting $unit" ;;
      *) echo "$unit did not start"; exit 1 ;;"""
UP = f"""{FAILED_START}
      *ActiveState=active*) ;;
{NOT_UP}"""
# They are up, with the hold gone, and Podman calls each container healthy.
HEALTHY = f"""{FAILED_START}
      *ActiveState=active*)
        if [ -e "$3" ] || [ -L "$3" ]; then echo "$3 is there again"; exit 1; fi
        health=$("$2" container inspect --format "$show" "$name") || exit 1
        case $health in
          healthy) ;;
          starting) waiting="$waiting $unit" ;;
          *) echo "$unit is not healthy: $health"; exit 1 ;;
        esac ;;
{NOT_UP}"""


def _wait(cases):
    """A wait's arguments, all but its services."""
    asked = (str(paths.SYSTEMCTL), str(paths.PODMAN), str(paths.HOLD))
    return (str(paths.BASH), "-c", LOOP.format(cases=cases), "bash", *asked)


WAITS = {
    "idle": _wait(IDLE),
    "clear": _wait(CLEAR),
    "down": _wait(DOWN),
    "up": _wait(UP),
    "healthy": _wait(HEALTHY),
}
# The services that a call about several may name, in its one last argument: the
# script has the shell split it, so nothing else may be in it.
MOST_SERVICES = 32
SERVICE = UNIT_PREFIX + r"[a-z0-9-]*\.service"
SERVICES = f"{SERVICE}(?: {SERVICE}){{0,{MOST_SERVICES - 1}}}"
# A wait for Sync's running steps to end (``drain``): at most ``$3`` seconds, asking
# Sync's container every five, and again if that gives no answer. The last line of its
# output is then ``/health``'s answer. While Sync cannot say whether a step runs, as
# when its database fails, this ends after one pause, never at once: its caller asks
# again. Told to ``ask``, it ends at the first answer, whatever runs. With a reason in
# ``$4`` it first raises the maintenance flag. Once a hook is told to end (Ctrl-C, a
# lost connection, a stop) it may start nothing, so the call itself lowers the flag, if
# it is to (``$2``). Each command is in the background, so that bash acts on the signal
# at once, and not when the command has ended.
#
# The signal also ends Podman's client, but not what it started in the container. So a
# "maintenance on" that was just asked for may still raise the flag after the "off".
# Then "off" is asked again every second, as long as the call's grace (``GRACE``) lets
# it. What is left in the container has none of the locks.
DRAIN = """podman=$1 told=$2 reason=${4-} raising=
run() { "$@" & wait $!; }
lower() {
  trap "" HUP INT TERM
  ends=$((SECONDS + 7))
  while [ "$told" = lower ]; do
    "$podman" exec parishkit-sync parishkit-sync maintenance off
    [ -n "$raising" ] && [ $SECONDS -lt $ends ] || break
    sleep 1
  done
  exit 1
}
trap lower HUP INT TERM
until=$((SECONDS + $3))
if [ -n "$reason" ]; then
  raising=yes
  run "$podman" exec parishkit-sync parishkit-sync maintenance on "$reason" ||
    exit 1
  raising=
fi
while [ $SECONDS -lt $until ]; do
  idle=0
  if [ "$told" != ask ]; then
    run "$podman" exec parishkit-sync python3 -m parishkit.sync.healthcheck --idle
    idle=$?
  fi
  case $idle in 0 | 3) ;; *) run sleep 5 ;; esac
  [ $idle = 3 ] ||
    { run "$podman" exec parishkit-sync python3 -m parishkit.sync.healthcheck --json &&
      exit; }
  run sleep 5
done
run "$podman" exec parishkit-sync python3 -m parishkit.sync.healthcheck --json"""
DRAINING = (str(paths.BASH), "-c", DRAIN, "bash", str(paths.PODMAN))
LOWER, LEAVE, ASK_ONLY = "lower", "leave", "ask"
# How long one such call waits. A tool that is killed leaves its call, which holds
# the locks until it ends: so the calls are short, and the tool makes one after another.
TURN = 55
# For how long a Sync that gives no answer is asked again.
PATIENCE = 60
# systemctl asked to do one thing, ``$2``, to several services, without waiting.
# One it cannot do it to does not stop the others: a wait tells how each ended.
ALL = 'exec "$1" --no-block "$2" $3'
SYSTEMCTL_ALL = (str(paths.BASH), "-c", ALL, "bash", str(paths.SYSTEMCTL))
VERBS = ("reset-failed", "start", "stop")
# Which of some services are not active now, each on a line.
ASK = 'for unit in $2; do "$1" is-active --quiet "$unit" || echo "$unit"; done'
NOT_ACTIVE = (str(paths.BASH), "-c", ASK, "bash", str(paths.SYSTEMCTL))


class Unsafe(ValueError):
    """A Podman call the run-time check refuses, before anything starts."""


class OneOffError(Exception):
    """Podman's answer was neither of the ones a lookup or removal expects
    (R-REF-10): the run refuses, saying what Podman said."""


def name(number, token):
    """Return a one-off's name: the run's process ID, or the one-off's number
    in the run, and a token."""
    made = f"{PREFIX}{number}-{token}"
    if not NAME.fullmatch(made):
        raise ValueError(f"not a one-off's name: {made!r}")
    return made


def is_name(found):
    """Whether ``found`` is shaped as a one-off's name (``NAME``)."""
    return NAME.fullmatch(found) is not None


def is_of(found, token):
    """Whether the one-off ``found`` is of the run with this ``token``."""
    return is_name(found) and found.removeprefix(PREFIX).partition("-")[2] == token


def check(call):
    """Refuse a Podman call that would make a container without the flags
    it must have (R-OTH-2): each host's ``run`` calls this before it
    starts anything, whatever the flow built.

    Podman is recognised by its program's name, wherever it is installed,
    also where bash opens a file for it (``READ``; bash may also make the
    generator's ``DRY_RUN``, and nothing else); its command must come
    first (no global option before it), and a ``run`` or ``create`` must
    start with ``REQUIRED``'s flags, in order; the options after them are
    read by arity (``options``), and none may be one of ``GUARDED``. A call
    run through a held descriptor must be of one of Sync's held programs
    (``paths.LAYOUT.held_programs``), as the supervisor Sync's tools build
    holds it to too.
    """
    # A call run through a held descriptor runs that file, so its argv[0]
    # cannot say whether it is Podman: only a program the supervisor allows
    # to be run that way (none of them Podman) may be, should a call get
    # past the supervisor's own guard.
    held = paths.LAYOUT.held_programs
    if call.program_fd is not None and call.argv[0] not in held:
        raise Unsafe(
            f"{call.what}: only {', '.join(held)} may run through a held descriptor"
        )
    argv = tuple(program(call))
    known = [(*SYSTEMCTL_ALL, verb) for verb in VERBS]
    known += [*WAITS.values(), NOT_ACTIVE]
    if argv[:-1] == (*DRY_RUN, str(paths.GENERATOR)):
        return
    if argv[: len(DRAINING)] == DRAINING:
        told = argv[len(DRAINING) :]
        raises = len(told) == 3 and told[:2] == (LOWER, "0")
        turns = [(LOWER, str(TURN)), (LEAVE, str(TURN)), (ASK_ONLY, str(PATIENCE))]
        if not raises and told not in turns:
            raise Unsafe(f"{call.what}: not a wait for Sync's running job")
        return
    if argv[:-1] in known:
        if not re.fullmatch(SERVICES, argv[-1]):
            raise Unsafe(f"{call.what}: not services of Sync's: {shown(argv[-1])}")
        return
    if posixpath.basename(argv[0]) == "bash":
        # Only as READ has it, and only to become Podman.
        argv = argv[len(READING) + 1 :] if argv[: len(READING)] == READING else ()
        if argv[:1] != (str(paths.PODMAN),):
            raise Unsafe(
                f"{call.what}: bash may only open the file Podman reads, make the "
                "quadlet generator's dry run, or start, stop or wait for Sync's "
                "services"
            )
    if posixpath.basename(argv[0]) != "podman":
        return
    rest = tuple(argv[1:])
    if not rest or rest[0].startswith("-"):
        raise Unsafe(f"{call.what}: Podman's command must come first")
    if rest[0] == "container" and rest[1:2] in (("run",), ("create",)):
        raise Unsafe(f"{call.what}: write podman {rest[1]}, not podman container")
    if rest[0] not in REQUIRED:
        return
    required = REQUIRED[rest[0]]
    if rest[1 : 1 + len(required)] != required:
        raise Unsafe(
            f"{call.what}: podman {rest[0]} must start with {' '.join(required)}"
        )
    for name, argument in options(call.what, rest[1 + len(required) :]):
        if name in GUARDED[rest[0]]:
            raise Unsafe(
                f"{call.what}: podman {rest[0]} may not give {shown(argument)} "
                f"again after {' '.join(required)}"
            )


def options(what, arguments):
    """Read ``arguments`` (a ``run``'s or ``create``'s, after the required
    flags) as Podman's pflag does, up to the image; return each option as
    ``(name, how it was written)``.

    A value option (``OPTIONS``) takes its ``=value`` or the next
    argument, whatever that looks like, ``--`` included; a flag takes
    nothing and is written bare. The options end at the first argument
    that is not one (the image), or at a ``--`` read where an option
    would be, the image then the argument after it. Anything else that
    starts with ``-`` (an option the flows never write, a flag given a
    value, a value option with none left) is refused (``Unsafe``), and so
    is a call with no image.
    """
    found = []
    at = 0
    while at < len(arguments) and arguments[at] != "--":
        argument = arguments[at]
        if not argument.startswith("-"):
            return found
        name, equals, _ = argument.partition("=")
        takes = OPTIONS.get(name)
        if (takes is False and not equals) or (takes and equals):
            # A bare flag, or a value option with its value after "=".
            at += 1
        elif takes and at + 1 < len(arguments):
            argument = f"{argument} {arguments[at + 1]}"
            at += 2
        else:
            raise Unsafe(f"{what}: podman may not be given {shown(argument)} here")
        found.append((name, argument))
    if at + 1 >= len(arguments):
        raise Unsafe(f"{what}: podman is given no image")
    return found


def mounts(keyring_writable):
    """Sync's volumes and bootstrap file, as its unit mounts them, and the
    keyring at its host path (named to Sync with ``--keyring-dir``, so the
    key commands print a path the administrator can use), read-write only
    for the key commands (R-OTH-4)."""
    keys = "rw" if keyring_writable else "ro"
    return (
        *("--volume", f"{DATA_VOLUME}:{paths.IMAGE_DATA}"),
        *("--volume", f"{STATIC_VOLUME}:{paths.IMAGE_STATIC}"),
        *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
        *("--volume", f"{paths.KEYRING}:{paths.KEYRING}:{keys}"),
    )


def run_call(what, one_off, image, options, arguments, limit, terminal=False):
    """The call that runs ``arguments`` in the one-off ``one_off`` of
    ``image``: hardened, removed when it ends, never pulled, no log driver,
    with ``options`` (its network and mounts) and the image by digest
    after them all (R-OTH-1, 2, 4, 7)."""
    if not NAME.fullmatch(one_off):
        raise ValueError(f"{what}: not a one-off's name: {one_off!r}")
    if not by_digest(image):
        raise ValueError(f"{what}: the image must be named by its digest")
    argv = (
        str(paths.PODMAN),
        "run",
        *REQUIRED["run"],
        *("--name", one_off),
        *HARDENED,
        *options,
        image,
        *arguments,
    )
    return Call(what, argv, limit, GRACE, terminal=terminal)


def _podman(what, *arguments):
    """A bounded call of Podman, for a lookup or a removal."""
    return Call(what, (str(paths.PODMAN), *arguments), CALL_LIMIT, GRACE)


def _said(result):
    """What Podman's end said, for a refusal (``supervise.said``)."""
    return supervise.said(result, "podman")


def name_taken(result, one_off):
    """Whether Podman refused a ``run`` of the one-off ``one_off`` because
    a container has that name already: its own failure (``FAILED``) and
    its words for that (libpod's, for a name in use). That container is
    not this run's, so it is never removed (R-OTH-1). A terminal call's
    output went to the terminal, not to ``result``, so it never shows."""
    said = f'the container name "{one_off}" is already in use'.encode()
    return supervise.status(result) == FAILED and said in (result.output or b"")


def exists(run, one_off):
    """Whether a container named ``one_off`` exists: Podman's 0 or 1 only
    (R-REF-10); anything else raises ``OneOffError``."""
    result = run(
        _podman(
            f"looking for a container named {one_off}", "container", "exists", one_off
        )
    )
    status = supervise.status(result)
    if status == EXISTS:
        return True
    if status == ABSENT:
        return False
    raise OneOffError(
        f"Could not tell whether a container named {one_off} exists "
        f"({_said(result)}), so nothing was run."
    )


def volume_exists(run, volume):
    """Whether Podman has a volume named ``volume``: its 0 or 1 only
    (R-REF-10); anything else raises ``OneOffError``. A lookup, which
    changes nothing: the installer's, for Sync's data volume as a mark
    of an installation (R-REF-2, B-5)."""
    result = run(
        _podman(f"looking for the volume {volume}", "volume", "exists", volume)
    )
    status = supervise.status(result)
    if status not in (EXISTS, ABSENT):
        raise OneOffError(
            f"Could not tell whether the volume {volume} exists ({_said(result)})."
        )
    return status == EXISTS


def image_exists(run, image):
    """Whether Podman has the image ``image``, named by its digest: its
    0 or 1 only (R-REF-10); anything else raises ``OneOffError``. A
    lookup, which changes nothing: the installer's disk check's, for
    the images ``state.json`` names (B-21)."""
    if not by_digest(image):
        raise ValueError(f"the image must be named by its digest: {image!r}")
    result = run(_podman(f"looking for the image {image}", "image", "exists", image))
    status = supervise.status(result)
    if status not in (EXISTS, ABSENT):
        raise OneOffError(
            f"Could not tell whether the image {image} exists ({_said(result)})."
        )
    return status == EXISTS


def listing(run):
    """The names of every one-off there is, running or not (R-LCK-12), as
    Podman lists them by the prefix. A failed listing, or one that lists
    a name without the prefix, raises ``OneOffError``."""
    result = run(
        _podman(
            "listing the one-off containers",
            *("ps", "--all", "--filter", f"name=^{PREFIX}"),
            *("--format", "{{.Names}}"),
        )
    )
    if supervise.status(result) != 0:
        raise OneOffError(
            f"Could not list the one-off containers ({_said(result)}), so "
            "nothing was run."
        )
    names = (result.output or b"").decode("utf-8", "replace").split()
    for found in names:
        if not found.startswith(PREFIX):
            raise OneOffError(
                f"Listing the one-off containers gave {shown(found)}, which is "
                "not one; nothing was run."
            )
    return sorted(names)


def left(names):
    """Why a tool refuses while the one-offs ``names`` are there (R-LCK-12,
    R-LCK-16), and what to do: every tool says it so. One whose client was killed
    may still do its work, so it is waited for first, and one of ``WHOLE`` is
    never to be removed unasked."""
    return (
        "A container that one of Sync's tools started for one task is still there, and "
        f"may still be at work: {few(map(shown, names), 2)}",
        f"Wait some minutes, then look again: {SEE}. Once that lists none, run this "
        f"again. If one stays, see its COMMAND. With the word {' or '.join(WHOLE)} it "
        "may be changing the database: leave it and ask for help, since removing it "
        f"cuts that off ({HELP}). With neither, remove the container: sudo podman "
        "rm --force and its name. Then run this again.",
    )


def minder(run, container):
    """The process ID of the conmon that minds ``container``, as text, or None if
    Podman does not surely say (no such container, one that does not run, or no
    answer). It holds the ports that the container publishes, also when systemd
    has given the container's service up. A lookup, which changes nothing."""
    result = run(
        _podman(
            f"asking which process minds {container}",
            *("container", "inspect", "--format", "{{.State.ConmonPid}}", container),
        )
    )
    found = (result.output or b"").decode("utf-8", "replace").strip()
    sure = supervise.status(result) == 0 and re.fullmatch("[1-9][0-9]{0,9}", found)
    return found if sure else None


def removal(one_off):
    """The call that removes the one-off ``one_off`` by its exact name,
    running or not (R-PROC-10); each tool's holder mode accepts this
    shape and no other removal (``is_removal``)."""
    if not NAME.fullmatch(one_off):
        raise ValueError(f"not a one-off's name: {one_off!r}")
    return _podman(
        f"removing the one-off container {one_off}", "rm", "--force", one_off
    )


def is_removal(argv):
    """Whether ``argv``, Podman's program and arguments, is exactly
    ``removal``'s call for one one-off's name, as each tool's holder mode
    accepts it (``command.flow_holds``)."""
    podman = tuple(argv[1:])
    if podman[:2] != ("rm", "--force") or len(podman) != 3:
        return False
    return is_name(podman[2]) and argv == removal(podman[2]).argv


def named(argv):
    """The one-off a ``podman run`` names, its ``--name``'s value, or None
    for any other call, or a name that is not a one-off's (``is_name``):
    what a holder mode's check builds the call it accepts for."""
    podman = tuple(argv[1:])
    if podman[:1] != ("run",) or "--name" not in podman[:-1]:
        return None
    found = podman[podman.index("--name") + 1]
    return found if is_name(found) else None


def remove(run, one_off):
    """Remove the one-off ``one_off`` (``removal``); one already gone is
    Podman's 1, as removed. Anything else raises ``OneOffError``, naming
    it."""
    result = run(removal(one_off))
    if supervise.status(result) not in (0, ABSENT):
        raise OneOffError(
            f"Could not remove the one-off container {one_off} ({_said(result)})."
        )
