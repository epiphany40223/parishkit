"""The shared updater's entry point: what a product's update tool runs.

A product's update tool (its zipapp comes with slice 11) calls ``main``
with its parts (``Parts``): its module (``hooks.Module``, which names
what its hooks run held), its ``releases`` (as ``engine.Update`` takes
them), this updater's identity (its release and sha256), its check of
every call, and its own modes (``Mode``). ``main`` owns the tool's one
argument grammar, so every product's update tool reads its arguments,
says its help and refuses a mistake alike:

- ``hold ...`` (``locks.HOLD``): a lock holder for one held call of an
  update run. Before it starts anything it proves that it inherited
  the deployment lock at ``syscalls.HELD`` and the server-wide lock just
  above, both exclusive, as the engine's holder keeps them
  (``engine.Update.holder_keeps``), that its program is one of the
  module's and that the call is one the module holds (``flow.held_call``);
  anything else is refused on standard error with nothing run.
- ``self-test FORM`` (``selfupdate.SELF_TEST``): the self-test an
  installed updater runs of a new one before it puts it in place
  (HT-R-049, ``selfupdate.self_test``), answering in the one form,
  ``selfupdate.FORM``; another form is a usage mistake. Like ``hold``,
  it is the updater's own, so the usage does not show it.
- ``-h`` or ``--help`` alone: the usage on standard output, status 0.
- A product's mode alone (``Parts.modes``, such as Stewardship's
  ``--check``): that mode, run over the real machine.
- ``--now [--to TAG] [--despite-schema]``: a hand-run update
  (``engine.Update``) under a fresh run ID, to the release
  ``releases.resolve`` names for ``TAG`` (the eligible one when no tag is
  given), resolved inside the run once it holds the locks. It waits
  briefly for another product's install or update to let the server-wide
  lock go, and then refuses. With
  ``--despite-schema`` (``engine.DESPITE``, #3591) this one run
  goes on although the database differs from the running release's
  fingerprint; the comparison is made and its differences named all the
  same. The engine reads it from the run's arguments, which a hand-off
  keeps.
- ``--timer`` alone (``timer.OPTION``): the timer's run, which the
  timer's unit starts every 15 minutes: an update run to the eligible
  release when the update policy lets it (``timer.Timing``), deferred
  at once if another install or update holds the server-wide lock.
  *(Proposed, #3574)* Nothing at all is a usage mistake, not a timer
  run, so that a person who runs the bare command is shown the usage
  rather than a run started outside the unit's limits.
- ``--resume [--now] [--to TAG]`` and ``--record-running`` alone
  (``RUNS``, #3577): the engine's two runs after a change that did not
  finish (``engine.RESUME``, ``engine.RECORD``), each a hand-run.
  ``--resume`` skips the update policy as ``--now`` does;
  ``--record-running``, which installs nothing, reads none.
- ``--install-self`` alone (``selfupdate.INSTALL_SELF``, HT-R-052,
  #3584): the way out by hand when the installed updater cannot update
  itself, run from a copy taken out of a verified image
  (``engine.INSTALL``); it reads no policy.
- ``handoff RUN_ID --locks S,I,D`` (``selfupdate.HANDOFF``, HT-R-050):
  the run an updater handed over by exec, the locks' descriptors still
  open. The hand-off record names the run's own arguments, which are read
  as above for the run's kind, and its target, to which the run is pinned
  (HT-R-048); the engine then proves the locks and checks the record
  before anything else. Like ``hold``, it is the updater's own, so the
  usage does not show it.

Any other arguments are a usage mistake: said on standard error with the
usage, nothing touched, and status ``USAGE_STATUS`` (64, ``EX_USAGE``),
which no outcome of a run gives (``engine.STATUS``). Tier P runs this
with a fake product, two engines against real locks and an engine killed
at each stage.
"""

import dataclasses

from . import engine, entry, handoff, locks, selfupdate, statefiles, timer
from .output import Output, shown

# A usage mistake's status, and a holder mode's refusal's (Proposed, "A
# run"): EX_USAGE, so that no caller mistakes one for a run's outcome
# (2 is a failed run's, which may have left the site down).
USAGE_STATUS = 64
HELP = ("-h", "--help")
# The runs besides an update that a person asks for by name (#3577), by
# option, as the engine knows them; each is a hand-run. ``--record-running``
# is given alone; ``--resume`` takes ``--to`` and ``--now``.
RUNS = {
    "--resume": engine.RESUME,
    "--record-running": engine.RECORD,
    selfupdate.INSTALL_SELF: engine.INSTALL,
}
# The update run's own options, which no product's mode may take.
OPTIONS = ("--now", "--to", engine.DESPITE, timer.OPTION)
OPTIONS += (*RUNS, locks.HOLD, *HELP)


@dataclasses.dataclass(frozen=True)
class Mode:
    """A product's own mode of its update tool, given alone (``--check``):
    ``run(host, supervisor)``, given the real machine (``entry.machine``,
    the supervisor not yet prepared), returns the exit status; ``help``
    is its line in the usage; ``check`` is its own check of every call,
    when it makes others than the rest of the tool does (None: the
    tool's, ``Parts.check``), so no other mode gains its programs."""

    run: object
    help: str
    check: object = None


@dataclasses.dataclass(frozen=True)
class Parts:
    """A product's update tool's parts: its ``module`` (with the programs
    and calls its hooks run held, ``hooks.Module.programs`` and
    ``holds``); its ``releases``, as ``engine.Update`` takes them, which
    also name the target (``resolve(tag, running)``, the eligible release
    for a tag of None);
    this updater's identity, ``updater``; its ``check`` of every call
    (``host.Host``'s); its own ``modes``, by option (``Mode``), each
    starting ``--`` and none the update run's own; and the cosign it
    pins, ``pinned`` (``cosign.Pinned``) with ``pin(machine)``, that
    machine's name and sha256 (``cosign.Refused`` for one it has none
    for), without which its self-test fails; and its update policy's
    file, ``policy`` (``policy.Place``), without which it has no timer
    run, and ``runtime`` (``timer.Timing``'s), the container runtime
    that run never starts."""

    module: object
    releases: object
    updater: dict
    check: object
    modes: dict = dataclasses.field(default_factory=dict)
    pinned: object = None
    pin: object = None
    policy: object = None
    runtime: object = None

    def __post_init__(self):
        for option in self.modes:
            if not option.startswith("--") or option in OPTIONS:
                raise ValueError(f"{option} cannot be a mode of the update tool")


def tool(parts):
    """The update tool's name: ``parishkit-PRODUCT-update``."""
    return f"parishkit-{parts.module.name}-update"


def usage(parts):
    """The update tool's usage: its forms, the update run's options, the
    product's modes and the release this updater is."""
    name = tool(parts)
    by_hand = "a run by hand: wait briefly for another install or update, then refuse"
    rows = [
        ("--now", by_hand),
        ("--to TAG", "update to the release TAG, not the eligible one"),
        (
            engine.DESPITE,
            "with --now, for this run alone, update although the database "
            "differs from what the release that runs says it should be; each "
            "difference is still named",
        ),
        (
            "--resume",
            "by hand, go on with a change marked failed, to its target or with "
            "--to to that or a newer release, running its change again; without "
            "--to, only its last checks if nothing else is left of it",
        ),
        (
            "--record-running",
            "by hand, record the release that runs, and remove a failed "
            "change's record once the site serves as it",
        ),
        (
            selfupdate.INSTALL_SELF,
            "by hand, from a copy taken out of a verified release image, "
            "install that copy as this server's updater, with its units",
        ),
        *((option, mode.help) for option, mode in parts.modes.items()),
        ("-h, --help", "show this help"),
    ]
    width = max(len(option) for option, _ in rows)
    lines = [f"usage: {name} --now [--to TAG] [{engine.DESPITE}]"]
    lines += [f"       {name} --resume [--to TAG]"]
    alone = ("--record-running", selfupdate.INSTALL_SELF, *parts.modes)
    lines += [f"       {name} {option}" for option in alone]
    lines += [
        f"       {name} -h | --help",
        f"The timer runs {name} {timer.OPTION}: an update when the update "
        "policy says, put off at once if another install or update is "
        "changing this server.",
        *(f"  {option:<{width}}  {words}" for option, words in rows),
        f"({name} {parts.updater.get('release')})",
    ]
    return "\n".join(lines)


def main(parts, arguments, launcher):
    """Run the update tool with ``arguments`` (its own, after its name);
    return the exit status. ``launcher`` is the argument list that starts
    the tool again, as its lock holder (``locks.Locks.held``)."""
    entry.start()
    if arguments[:1] == [locks.HOLD]:
        return entry.holder(arguments, holder_mode(parts), parts.check)
    out = Output(None, secrets=parts.module.layout.secrets)
    if arguments[:1] == [selfupdate.SELF_TEST]:
        return self_test(parts, arguments[1:], out)
    if arguments[:1] == [selfupdate.HANDOFF]:
        return handed_over(parts, arguments[1:], launcher, out)
    if len(arguments) == 1 and arguments[0] in HELP:
        out.say(usage(parts))
        return 0
    try:
        mode, now, tag = options(arguments, parts.modes)
        if not (mode or now or parts.policy):
            raise ValueError(f"{parts.module.name} has no update policy, so no timer")
    except ValueError as error:
        out.error(f"{tool(parts)}: {error}.\n{usage(parts)}")
        return USAGE_STATUS
    chosen = parts.modes.get(mode)
    check = chosen.check if chosen and chosen.check else parts.check
    host, supervisor = entry.machine(check, parts.module.layout.held_programs)
    if chosen is not None:
        return chosen.run(host, supervisor)
    run = update(parts, (host, supervisor), launcher, (mode, now), arguments)
    return run.perform(engine.Wanted(tag), None)


def update(parts, machine, launcher, how, arguments, run_id=None):
    """The engine's run (``engine.Update``) over ``machine`` (the host and
    its supervisor), of the kind ``how`` says (``options``' mode and
    ``--now``) under a fresh run ID, or a handed-over run's ``run_id``;
    ``arguments`` are the run's own, which a hand-off record keeps."""
    (host, supervisor), (mode, now) = machine, how
    kind, timing = RUNS.get(mode), None
    if parts.policy is not None and kind not in (engine.RECORD, engine.INSTALL):
        # A resume is a person's run, with ``--now`` or without it.
        by_timer = not now and kind is None
        by_hand = mode or "--now"
        timing = timer.Timing(parts.policy, by_timer, by_hand, parts.runtime)
    return engine.Update(
        parts.module,
        host,
        supervisor,
        launcher,
        parts.releases,
        run_id or host.token(),
        parts.updater,
        now=now or kind is not None,
        kind=kind,
        timing=timing,
        arguments=arguments,
        environment=entry.environment(),
    )


def handed_over(parts, arguments, launcher, out):
    """``handoff RUN_ID --locks S,I,D`` (HT-R-050): the run an updater
    handed over by exec; return the exit status. Arguments in any other
    form are refused as a usage mistake, with nothing run. The hand-off
    record says the run's own arguments and its target; one that cannot
    be read refuses the run, with nothing changed. The engine proves the
    locks first of all, then reads the record again under them and
    checks that it names this run, this process and this updater, before
    anything else (``engine.Update.records``)."""
    whose = f"{tool(parts)} {selfupdate.HANDOFF} is for an updater's own use"
    try:
        if len(arguments) != 3 or arguments[1] != selfupdate.LOCKS or not arguments[0]:
            raise ValueError(f"it takes a run's ID and {selfupdate.LOCKS} S,I,D")
        fds = handoff.parse_locks(arguments[2])
    except ValueError as error:
        out.error(f"{whose}, and refuses: {error}. Nothing was run.")
        return USAGE_STATUS
    host, supervisor = entry.machine(parts.check, parts.module.layout.held_programs)
    try:
        found = statefiles.read_handoff(host.durable(), parts.module.files)
        given = found["options"].get("arguments")
        if not isinstance(given, list) or not all(isinstance(a, str) for a in given):
            raise ValueError("its options name no arguments")
        how = options(given)[:2]
        if how[0] not in (None, "--resume"):
            # Only an update or a resume hands over (HT-R-048): a mode given
            # alone (--install-self, --record-running) would skip the checks
            # that the record names this run.
            raise ValueError(f"its options are not an update's ({shown(how[0])})")
    except (OSError, ValueError) as error:
        out.error(f"{whose}, and the hand-off record cannot be used: {error}.")
        return 1
    run = update(parts, (host, supervisor), launcher, how, given, arguments[0])
    target = engine.Wanted(found["target"]["release"])
    return run.perform(target, handoff.Handoff(fds, host.start_time()))


def self_test(parts, arguments, out):
    """The self-test mode, over the real machine, for the one form it can
    answer in; return the exit status."""
    if arguments != [str(selfupdate.FORM)]:
        out.error(
            f"{tool(parts)} {selfupdate.SELF_TEST} is for an updater's own use, "
            f"and answers only in form {selfupdate.FORM}."
        )
        return USAGE_STATUS
    machine = entry.machine(parts.check, parts.module.layout.held_programs)
    return selfupdate.self_test(parts, *machine, out)


def options(arguments, modes=()):
    """Read the update tool's arguments (``-h``, ``hold`` and
    ``self-test`` aside): return ``(mode, now, tag)``, a product's mode or
    ``--record-running`` given alone (one of ``modes``), or ``--resume``
    or None, and the run's ``--now`` and ``--to TAG`` (None for the
    eligible release, or a resume's own target); ``--timer`` alone is
    ``(None, False, None)``. Anything else, nothing at all, an option
    given twice, ``--to`` with neither ``--now`` nor ``--resume``,
    ``--despite-schema`` with anything but ``--now`` and ``--to`` (a resume
    never needs it, and the timer never has it), a mode
    or ``--timer`` with anything else, or a missing tag (``--to`` with
    nothing, or with an option, after it) is a ``ValueError`` saying
    which."""
    alone = (*modes, "--record-running", selfupdate.INSTALL_SELF)
    if len(arguments) == 1 and arguments[0] in alone:
        return arguments[0], False, None
    if arguments == [timer.OPTION]:
        return None, False, None
    if not arguments:
        said = f"it needs --now, --resume, {timer.OPTION} or one of its modes"
        raise ValueError(said)
    now, tag, resume, rest = False, None, None, list(arguments)
    despite = False
    while rest:
        argument = rest.pop(0)
        if argument in (*alone, timer.OPTION):
            raise ValueError(f"{shown(argument)} takes no other argument")
        if argument == "--resume" and resume is None:
            resume = argument
        elif argument == "--now" and not now:
            now = True
        elif argument == "--to" and tag is None:
            if not rest or not rest[0] or rest[0].startswith("-"):
                raise ValueError("--to needs a release's tag after it")
            tag = rest.pop(0)
        elif argument == engine.DESPITE and argument not in rest:
            despite = True
        else:
            raise ValueError(f"{shown(argument)} is not an argument it takes here")
    if despite and (resume or not now):
        raise ValueError(f"{engine.DESPITE} is for a new update by hand, with --now")
    if not (now or resume):
        # The timer's run is to the eligible release alone.
        raise ValueError("--to is for a run by hand, with --now or --resume")
    return resume, now, tag


def holder_mode(parts):
    """The update tool's holder mode (``entry.holding``), for the module's
    programs and calls (``hooks.Module.programs`` and ``holds``): what the
    engine checks each held call against before it runs one
    (``hooks.accepts``)."""
    module = parts.module

    def holds(argv, store):
        """Whether ``argv`` is a call the module's hooks hold."""
        return module.holds is not None and module.holds(argv, store)

    return entry.holding(
        tool(parts), module.layout, holds, module.programs, USAGE_STATUS
    )
