"""The update policy in an update run: the timer's run and ``--now``
(host-tooling spec, Timer and policy: HT-R-028, HT-R-029, P-4, P-6,
P-9, P-17, P-21; #3216, #3574).

A systemd timer starts ``update --timer`` every 15 minutes (``units``
gives its two units). That run is the engine's update run
(``engine.Update``) given a ``Timing``, which asks ``policy`` what it may
do, at these points of it:

1. ``kept``, once the run holds the product's locks: the policy read
   (``policy.read``) and its last good copy kept (``policy.keep``), in
   every timer run, every ``--now`` and every ``--resume``, whatever it
   then decides.
2. ``timed``, once the records are read and any change cut short is
   settled (HT-R-046: in every run, whatever the policy says), and before
   anything is fetched, or asked of the product, for an update: the
   default, if that is what is used, read
   again in the server's own zone, which ``timedatectl`` names (asked
   only now, so a run the records refuse asks nothing); then the
   timer's decision (``policy.decide``),
   given whether systemd calls the clock synchronized, the install ID
   in ``state.json`` (the jitter), and from the status file the turn of
   the last successful check and the turn last used. A run that may not
   check ends with nothing to do, so no run outside its turn contacts
   GitHub or Docker but to settle a change cut short.
3. ``aged``, in the product's resolution: each newer release's age
   (``policy.too_new``), with no deferral while the running release is
   withdrawn. None old enough ends the timer's run deferred (``NotYet``).
4. ``installs``, once the target is named: a run that may only check
   (installing off, or held) ends deferred, the release it found waiting.
5. ``last_look``, after stage 4's first ``busy`` and just before the
   ``changing`` record and ``barrier_on``: the policy read again, the
   clock asked again and the decision made again; the run goes on only
   if it may still install, in the turn it began in.

``--now`` obeys none of it, and logs what it skips: the window, the
cadence and the hold (``timed``, ``skips``) and the deferral (``aged``).
It still keeps the copy and writes the last successful check. It asks
systemd only for the server's zone, and only when the default policy is
used. ``--resume``, a person's run too, does the same, its log naming
it. ``--record-running``, which installs nothing, has no ``Timing``.

``units`` gives the timer's two systemd units, which each updater's
zipapp carries (HT-R-048, The units). Every run that will install a
release makes them the running updater's own before it goes on, and so
does ``--install-self`` (``engine.Update.own_units``, #3584); the first
install of them is P-12's migration.
"""

import datetime

from . import platforms, policy, statefiles
from .layout import TIMEDATECTL, TOOLS_DIR
from .output import shown
from .supervise import Call, Interrupted, status

# The option the timer's unit runs the update tool with.
OPTION = "--timer"
# What systemd is asked for the server's own time zone (the IANA name
# ``/etc/localtime`` links to), for the default window (P-6). The shared
# file layer reads no link, so systemd says it.
ZONE_ASKED = ("show", "--property=Timezone", "--value")
# The whole argument lists of the two calls a run with a ``Timing`` makes,
# which a product's check of every call allows as they are.
CALLS = frozenset(
    (str(TIMEDATECTL), *asked) for asked in (platforms.CLOCK_ASKED, ZONE_ASKED)
)
# The update tool's exit status for a deferral (``engine.STATUS``), which
# its service counts as success, so a deferred run never marks it failed.
DEFERRED_STATUS = 75


class NotYet(Exception):
    """No newer release is old enough to install yet (P-4): ``tag`` is
    the oldest of them, the first to be, and the message says when."""

    def __init__(self, tag, why):
        super().__init__(why)
        self.tag = tag


def _text(value):
    """``value`` if it is non-empty text, else None: a field of a file
    another updater may have written."""
    return value if isinstance(value, str) and value else None


class Timing:
    """The policy in one update run: ``where`` is the product's policy
    file (``policy.Place``), and ``timer`` whether the run is the
    timer's (``--timer``) rather than a person's, ``by_hand`` being that
    one's option, which the log names. ``runtime`` is the program the
    product's hooks ask about its containers, with its service
    (``platforms.Program``), or None for one that has none. ``first`` is
    the timer's decision (``policy.Decision``) once made, and ``given``
    the keywords it was made with, which the last look uses again."""

    def __init__(self, where, timer, by_hand="--now", runtime=None):
        self.where, self.timer, self.by_hand = where, timer, by_hand
        self.runtime = runtime
        self.loaded = self.first = None
        self.given = {}

    def asleep(self, run):
        """Why the product's container runtime is not known to run, or None
        if it runs: asked of systemd before a timer's run asks the product
        anything, to settle a change cut short or to update, since a hook's
        own question would start one that a person stopped (as Docker's
        socket does, HT-R-036)."""
        if self.runtime is None:
            return None
        return platforms.stopped(run.plain_run, self.runtime)

    def off(self):
        """Whether the policy in force turns checking off (P-21)."""
        policy_now = self.loaded.policy
        return policy_now is not None and not policy_now.check

    def read(self, run, loaded=None):
        """The policy in force (``policy.Loaded``): the file, its copy or
        the default, the default in the server's own zone; ``loaded`` is
        one already read without the zone. The zone is asked of systemd
        only when the default is what is used."""
        if loaded is None:
            loaded = policy.read(run.store, self.where, run.files)
        if loaded.source != policy.DEFAULT or loaded.policy is None:
            return loaded
        return policy.read(run.store, self.where, run.files, self.zone(run))

    def zone(self, run):
        """The server's own time zone as systemd names it, or None when it
        cannot say (the default window is then in UTC, P-6)."""
        call = Call(
            "asking systemd for this server's time zone",
            (str(TIMEDATECTL), *ZONE_ASKED),
            platforms.LIMIT,
            platforms.GRACE,
            env=(),
        )
        try:
            result = run.plain_run(call)
        except OSError:
            return None
        said = (result.output or b"").decode("utf-8", "replace").strip()
        return said if status(result) == 0 and said else None

    def synchronized(self, run):
        """Whether systemd calls the clock synchronized (``platforms.clock``,
        which ``--check-host`` asks too); what it found is logged when it
        does not, since that says what to do."""
        found = platforms.clock(run.store, run.plain_run)
        if found.verdict != platforms.PASS:
            run.event(found.text, "policy", step="policy")
        return found.verdict == platforms.PASS

    def kept(self, run):
        """Read the policy and keep its last good copy (P-9), as every
        run with a ``Timing`` does once it holds the product's locks; say
        what is used whenever the file is not. A copy that cannot be
        written is logged, and the run goes on: the next good read
        writes it."""
        run.stage = "policy"
        # The zone matters only to the default's window, which is never
        # kept: ``timed`` asks it.
        self.loaded = policy.read(run.store, self.where, run.files)
        if self.loaded.said:
            run.event(f"The update policy: {self.loaded.said}.", "policy")
        try:
            if policy.keep(run.store, self.where, run.files, self.loaded):
                said = f"The update policy's last good copy is now {run.files.policy}."
                run.event(said, "policy", step="policy")
        except Interrupted:
            raise
        except Exception as error:
            said = f"The update policy's last good copy was not written ({error})."
            run.event(shown(said), "policy", step="policy")

    def timed(self, run):
        """Decide, under the locks, once the records are read and before
        anything is fetched: return why the run may not check, or None.
        ``--now`` decides nothing; it says what of the policy it skips."""
        loaded = self.loaded = self.read(run, self.loaded)
        last = statefiles.carried(run.store, run.files)
        checked = last.get("last_successful_check")
        checked = checked.get("turn") if isinstance(checked, dict) else None
        self.given = {
            "install_id": _text(run.state.get("install_id")),
            "checked": _text(checked),
            # Every record of the turn used: ``state.json``'s is written
            # by the change itself, so a status file not written after it
            # leaves the turn used all the same; and the ``changing``
            # record's, of a change cut short that this run just undid,
            # whose own run may have written neither (#3577).
            "used": (
                _text(last.get("turn_used")),
                _text(run.state.get("turn_used")),
                run.spent,
            ),
        }
        now = run.host.now()
        if not self.timer:
            if loaded.policy is not None:
                found = policy.decide(loaded, now, synchronized=True, **self.given)
                self.skips(run, found, loaded.barred)
            return None
        self.first = policy.decide(
            loaded, now, synchronized=self.synchronized(run), **self.given
        )
        if not self.first.check:
            return self.first.why
        if not self.first.install:
            said = "This run checks for a new release and installs none: "
            run.event(said + f"{self.first.why}.", "policy", step="policy")
        return None

    def skips(self, run, found, barred):
        """Log what of the policy ``--now`` skips (P-21: each skip): why
        by ``found`` (``policy.decide``'s) no update would be installed
        now, and the hold or installing off (``barred``) whenever that
        reason names something else first, such as the window."""
        skipped = [] if found.install else [found.why]
        if barred is not None and barred not in (found.why or ""):
            skipped.append(barred)
        for why in skipped:
            said = f"{self.by_hand} skips the update policy, by which no update "
            run.event(f"{said}would be installed now: {why}.", "policy", step="policy")

    def aged(self, run, listed, newer, running):
        """Those of ``newer`` (newest first, as (tag, version)) old enough
        to install (P-4), by their publication times in ``listed``
        (``releases.Listed``, GitHub's list, the running release's entry
        among them): with no deferral while ``running`` (its tag) is
        withdrawn (P-5). ``--now`` keeps every one and says each it keeps
        early. For the timer, none old enough raises ``NotYet``."""
        if self.loaded is None or self.loaded.policy is None:
            return newer
        withdrawn = any(e.tag == running and e.prerelease for e in listed)
        published = {entry.tag: entry.published_at for entry in listed}
        now, kept, early = run.host.now(), [], []
        for tag, version in newer:
            when = published.get(tag)
            why = (
                "GitHub's list gives no time it was published"
                if not isinstance(when, datetime.datetime)
                else policy.too_new(self.loaded.policy, when, now, withdrawn)
            )
            if why is None:
                kept.append((tag, version))
            elif self.timer:
                early.append((tag, why))
            else:
                kept.append((tag, version))
                said = f"{self.by_hand} skips the update policy's deferral for {tag}"
                run.event(f"{said}: {why}.", "policy", step="resolve")
        if early and not kept:
            tag, why = early[-1]
            raise NotYet(tag, f"{tag} cannot be installed yet: {why}")
        for tag, why in early:
            run.event(f"Not yet {tag}: {why}.", "policy", step="resolve")
        return kept

    def installs(self, target):
        """Why the timer's run, which found ``target`` (a
        ``hooks.Release``), may not install it, or None: installing off,
        or held, so the run only checked (P-21)."""
        if not self.timer or self.first.install:
            return None
        return f"{target.tag} is published; it is not installed: {self.first.why}"

    def last_look(self, run):
        """Why the timer's run may not pass ``barrier_on`` now, or None
        (``policy.last_look``): the policy read again, the clock asked
        again, and the decision made again, as at its start."""
        if not self.timer:
            return None
        loaded = self.read(run)
        if loaded.said:
            run.event(f"The update policy: {loaded.said}.", "policy")
        return policy.last_look(
            self.first,
            loaded,
            run.host.now(),
            synchronized=self.synchronized(run),
            **self.given,
        )

    def turn(self):
        """The identity of the turn the timer's run is in, for the status
        file; None for ``--now``, which is in no turn of the timer's, and
        for a run that decided nothing (``first``, which ``--now`` never
        makes)."""
        if self.first is None or self.first.turn is None:
            return None
        return self.first.turn.identity

    def night(self):
        """The night of the turn the timer's run is in, or of the next one
        outside the window (``policy.Turn.window``), which the count of
        nights put off goes by (*Proposed, #3628*); None as for ``turn``."""
        if self.first is None or self.first.turn is None:
            return None
        return self.first.turn.window


def units(product, stop_timeout, after=()):
    """The timer's two systemd units for ``product``'s update tool, by
    file name, as text (*Proposed, #3574*). ``stop_timeout`` is how many
    whole seconds systemd waits, once it has sent the run TERM, before it
    kills what is left: longer than the longest clean-up a product's
    hooks may need (Stewardship's host half has an hour, HT-R-047). A
    reboot or power-off may cut it short (the spec's "Stops the units
    do not govern").
    ``after`` names the product's own units its hooks need running
    (Stewardship's: Docker's), which the service is ordered after, so
    at a shutdown systemd stops the run before them; it neither wants
    nor requires them, so a firing never starts one a person stopped.

    The service runs the installed tool with ``--timer``, once
    (``Type=oneshot``), with no start-up limit, since a run that installs
    can take hours and each of its steps has its own; TERM to the run
    alone at a stop (``KillMode=mixed``), so it stops its own children,
    each within its grace, before the KILL to all; SIGPIPE not ignored
    (``IgnoreSIGPIPE=no``), as the plan asks, though each child already
    gets its default from the supervisor (``posix_spawn``'s
    ``setsigdef``): the unit line is defence in depth; and a deferral
    counted as success. It sets no ``TZ``: the run reads the window's
    zone from the policy file itself, so a change of the policy needs no
    new unit, and its log's times are UTC.

    The timer fires at every quarter hour by UTC, whatever the server's
    zone; a firing missed while the server was off is not made up later
    (``Persistent=false``), so a server off through its window waits for
    the next one."""
    name = f"parishkit-{product}-update"
    ordered = " ".join(("network-online.target", *after))
    service = f"""[Unit]
Description=ParishKit {product} updater: one run of the update timer
Documentation=https://github.com/epiphany40223/parishkit/blob/main/docs/specs/host-tooling/spec.md#timer-and-policy
Wants=network-online.target
After={ordered}

[Service]
Type=oneshot
ExecStart={TOOLS_DIR / name} {OPTION}
TimeoutStartSec=infinity
TimeoutStopSec={int(stop_timeout)}
KillMode=mixed
IgnoreSIGPIPE=no
SuccessExitStatus={DEFERRED_STATUS}
"""
    timer = f"""[Unit]
Description=ParishKit {product} updater: every 15 minutes

[Timer]
OnCalendar=*-*-* *:00/15:00 UTC
Persistent=false

[Install]
WantedBy=timers.target
"""
    return {f"{name}.service": service, f"{name}.timer": timer}
