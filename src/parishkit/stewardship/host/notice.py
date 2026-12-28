"""Telling Administrators, from the server, of an update that left the site
in trouble (#3590; HT-R-026 of the host-tooling spec).

``HOOKS`` are the engine's ``notify`` and ``renotify``, both ``tell``. What
it tells of is an update whose ``changing`` record is still there: one left
for a person, or one cut short that this run could not undo. After any
other end the site runs as it did, so nothing goes from here; the portal
itself tells of those that last.

The words, the recipients and the sending are the image's
(``pk-stewardship update-notice``); this gives it the facts, and keeps in
``StateFiles.notice`` what it needs to tell each trouble once:

- the run it names is the one that left the trouble, also in a later run,
  so that the command and the portal know them for one, with that run's
  outcome, as its record has it;
- it is written before anything is asked, so a notice that a power cut or a
  signal stopped is tried again by the next run;
- told, or not worth another try, is ``settled``: later runs ask nothing.
  Else the next run an hour or more later tries again, whatever that run
  itself does, and a message that may have arrived for a day at most, since
  the command then sends no more;
- the engine's event of a hand-off cut short that a run cleared (#3635) is
  no trouble of the site's: nothing is sent or kept for it;
- while Docker is stopped nothing is asked of it, which would start it. That
  nobody is told is said once, and the first run that finds it running tells;
- ``renotify`` starts no notice for a record cut short and not marked
  failed: the next run undoes that change, or tells of it with ``notify``
  at its first failed try (HT-R-046).

While ``mail-dispatch`` really runs, the command runs inside it, since a
one-off would take the same fixed address; one in Docker's restart loop
refuses ``exec``, and leaves the address free for the one-off between its
restarts. The one-off is of the release the change went from, or the one it
went to once a migration may have started. When that one did not tell, the
other is asked at the next run, with the whole limit: the command needs most
of it, and one cut short may yet send.
"""

import dataclasses

from parishkit.hosttools import records, statefiles, supervise
from parishkit.hosttools.hooks import DONE, FAILED, HookFailed
from parishkit.hosttools.layout import ROOT
from parishkit.hosttools.output import shown
from parishkit.hosttools.releases import version_of

from . import before, docker, paths, release

# The command's exit statuses, and the word its line begins with (its
# ``WORDS``): the status alone may be Docker's, or an older image's.
WORDS = {
    0: "sent",
    2: "refused",
    3: "undelivered",
    4: "already told",
    5: "unconfirmed",
}
TOLD, REFUSED, MAYBE = (0, 4), 2, 5
# What an image that does not have the command yet says (``cli``), with the
# status of any wrong argument; and what stands for its answer here.
NO_COMMAND, TOO_OLD = "invalid command", "too old"
# The command's 4 while another command of the same run may still be
# sending (``update_notice._earlier``): an orphan of a client that was
# killed, which may yet end undelivered, so not told.
BUSY = "another command is telling them now"
# When to try again, in seconds: not within the hour in which the command
# would not send, and one that may have arrived only for a day.
AGAIN_AFTER, AGAIN_WITHIN = 3600, 24 * 3600
# The command limits itself to 240 s and 15 more to record its end; the
# hook has 300 in all, so one call a run.
LIMIT, GRACE = 270.0, 20.0
# The most of the message that is handed on, and of the command's own log.
# Written as JSON's ASCII, a character may take 12 bytes: the facts stay
# well under the command's 16 KiB, and it keeps 300 characters at most.
CAUSE_LIMIT, LOG_LIMIT = 1000, 4000
QUIET = (
    "Nothing is sent from here: the site runs the release from before this update, "
    "and tells its Administrators itself, from the status file: of an update that "
    "failed at once, of anything else if it lasts."
)
# The engine's event of a hand-off cut short that this run cleared
# (HT-R-051, #3635), by its outcome and step, and what is said of it.
HAND_OFF = ("interrupted", "handoff")
CLEARED = (
    "Nothing is sent: the hand-off cut short had stopped nothing, and its record "
    "is cleared."
)
INSIDE = (
    "mail-dispatch runs, so the command runs inside it, where Slack's credential "
    "is not: no Slack message goes."
)
ASLEEP = "Docker is not known to run, so the first run that finds it running tells"
NO_SLACK = "Slack's credential was not found, so no Slack message goes."
OTHER = "the other release is asked at the next run"
UNMARKED = (
    "Nothing is sent yet: this change was cut short and is not marked failed, "
    "so the next run undoes it, or tells of it if it cannot."
)


class Settled(HookFailed):
    """Nobody is known to have been told, and no later try can tell."""


class Later(HookFailed):
    """The first image did not tell: the other is due at the next run.
    ``refused`` is whether this one refused or was too old."""

    def __init__(self, reason, refused):
        super().__init__(reason)
        self.refused = refused


@dataclasses.dataclass(frozen=True)
class Answer:
    """What became of one start of the command: its status (``TOO_OLD`` from
    an image without it, None for any end that is not its own or that is
    not yet known to be one), and that in words."""

    status: object
    said: str


def tell(context, notice, hook):
    """Tell of the trouble the ``changing`` record stands for, unless that
    is done or was tried within the hour; ``HookFailed`` says why nobody is
    known to have been told. ``hook`` is the engine's name for the call.

    A hand-off cut short is told of to nobody, also with a failed change's
    record there: its words are not that change's cause, and a notice kept
    with them would stay so. The run's own end tells of that change."""
    if (notice.outcome, notice.step) == HAND_OFF:
        context.note(CLEARED)
        return
    kept = recall(context)
    record = trouble(context.store)
    if notice.outcome == DONE or record is None:
        if kept is not None:
            context.store.remove(paths.FILES.notice)
        elif notice.outcome != DONE:
            context.note(QUIET)
        return
    if kept is None or is_new(context, notice, record, kept):
        # A record not marked failed is one the next run settles (HT-R-046):
        # a notice now would tell of a change it may simply undo.
        if hook == "renotify" and record and not record["failed"]:
            context.note(UNMARKED)
            return
        kept = owed(context, notice, record)
        keep(context, kept)
    tried = kept["tried"]
    waits = tried is not None and abs(context.clock() - tried) <= AGAIN_AFTER
    if kept["settled"] or waits:
        return
    said = docker.result(context.run, "awake", "asking whether Docker runs")
    if docker.why(said):
        if not kept["asleep"]:
            keep(context, kept | {"asleep": True})
            raise HookFailed(ASLEEP)
        return
    # The day a message that may have arrived is tried for counts from the
    # first try, as the command's own row does; a later stop of Docker is
    # said again.
    kept |= {"first": kept["first"] or int(context.clock()), "asleep": False}
    try:
        attempt(context, kept, record)
    except Later as why:
        # Due at once: ``tried`` stays as the last whole try left it.
        keep(context, kept | {"other": True, "refused": why.refused})
        raise
    except HookFailed as why:
        keep(context, ended(context, kept, isinstance(why, Settled)))
        raise
    keep(context, ended(context, kept, True))


def notify(context, notice):
    """The engine's ``notify``: ``tell`` once for a trouble."""
    return tell(context, notice, "notify")


def renotify(context, notice):
    """The engine's ``renotify``: ``tell`` at the end of every other run."""
    return tell(context, notice, "renotify")


HOOKS = {"notify": notify, "renotify": renotify}


def ended(context, kept, settled):
    """``kept`` once a try has ended with no other image due: when, and
    whether any later try is."""
    done = {"tried": int(context.clock()), "settled": settled}
    return kept | done | {"other": False, "refused": False}


def trouble(store):
    """The ``changing`` record that is there, ``{}`` for a damaged one, or
    None."""
    try:
        return statefiles.read_changing(store, paths.FILES)
    except FileNotFoundError:
        return None
    except ValueError:
        return {}


def is_new(context, notice, record, kept):
    """Whether the trouble is not the one ``kept`` is about: another
    change's, or this run failed too, past the point of no return (a
    resume), which may have left the site worse."""
    again = notice.outcome == FAILED and context.run_id != kept["run"]
    return kept["change"] != record.get("run") or again


def owed(context, notice, record):
    """A new notice's fields. The run it names is this one if it failed
    itself, else the one that left the record; and so is the outcome, so
    that the notice says what became of the run it names: that one failed
    (its record is marked) or was cut short."""
    change = record.get("run")
    failed = notice.outcome == FAILED or change is None
    run = context.run_id if failed else change
    outcome = notice.outcome
    if run != context.run_id:
        outcome = FAILED if record["failed"] else "interrupted"
    return {
        "change": change,
        "run": run,
        "outcome": outcome,
        "running": tag(record, "from"),
        "target": tag(record, "to"),
        "cause": notice.message[:CAUSE_LIMIT],
        "first": None,
        "tried": None,
        "settled": False,
        "asleep": False,
        "other": False,
        "refused": False,
    }


def tag(record, side):
    """The release a record goes ``from`` or ``to``, if it names one of
    Stewardship's, or None."""
    found = record.get(f"{side}_release", "")
    return found if version_of(found, release.PRODUCT) else None


def recall(context):
    """The notice kept, or None; a damaged one is said and taken for none,
    which is safe, since the command knows the runs it told of."""
    try:
        return statefiles.read_notice(context.store, paths.FILES, problem)
    except FileNotFoundError:
        return None
    except ValueError as error:
        context.note(f"{paths.FILES.notice} cannot be used: {error}.")
        return None


def keep(context, kept):
    """Keep the notice. One that cannot be written (a full disk) is said,
    and still told."""
    try:
        statefiles.write_notice(context.store, paths.FILES, kept, problem)
    except OSError as error:
        context.note(f"{paths.FILES.notice} was not written: {shown(error)}.")


def problem(fields):
    """What is wrong with a notice's fields, or None."""
    forms = {
        **dict.fromkeys(("change", "running", "target"), (str, type(None))),
        **dict.fromkeys(("run", "outcome", "cause"), (str,)),
        **dict.fromkeys(("settled", "asleep", "other", "refused"), (bool,)),
        **dict.fromkeys(("first", "tried"), (int, type(None))),
    }
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    wrong = [name for name in forms if type(fields.get(name, ...)) not in forms[name]]
    return f"{', '.join(wrong)} is missing or of another form" if wrong else None


def attempt(context, kept, record):
    """Ask one image to tell, and return once it told; ``HookFailed``
    otherwise: ``Later`` while the other image is owed a try, ``Settled``
    where no later try can do better."""
    up = running(context, "web") and running(context, "caddy")
    names = ("run", "outcome", "running", "target", "cause")
    facts = {name: kept[name] for name in names} | {"site_down": not up}
    context.store.write(paths.NOTICE_FACTS, records.dumped(facts, lambda found: None))
    does = "runs" if up else "is down"
    context.note(f"Telling Administrators of run {kept['run']}; the site {does}.")
    # Whether this answer is the last one owed, and an earlier refusal of
    # the other image's that a refusal now makes two of.
    last, earlier = True, True
    if mail := running(context, "mail-dispatch"):
        answer = inside(context, mail)
    else:
        order = images(context, record)
        second = kept["other"] and len(order) > 1
        answer = one_off(context, *order[second])
        last, earlier = second or len(order) == 1, not second or kept["refused"]
    if answer.status in TOLD:
        return
    refused = answer.status in (REFUSED, TOO_OLD)
    if answer.status == MAYBE:
        late = context.clock() - kept["first"] >= AGAIN_WITHIN
        raise (Settled if late else HookFailed)(answer.said)
    if not last:
        raise Later(f"{answer.said}; {OTHER}", refused)
    raise (Settled if refused and earlier else HookFailed)(answer.said)


def running(context, service):
    """The IDs of the containers of ``service`` that really run."""
    return before.runs(context, service, "find running")


def inside(context, found):
    """The answer of the command run inside the running ``mail-dispatch``,
    whose ``found`` IDs Docker gave."""
    context.note(INSIDE)
    if len(found) != 1:
        raise HookFailed(f"{len(found)} containers of mail-dispatch run, not one")
    where = docker.valid("container", found[0], "the ID Docker gave for mail-dispatch")
    return ask(context, "tell inside", "mail-dispatch", container=where)


def one_off(context, name, image):
    """The answer of the one-off of ``image``, of the release ``name``."""
    (root,) = before.site(context, "root")
    files = before.compose(context)
    service = {"image": image, "pull_policy": "never"} | slack(context, root)
    adds = {"services": {"mail-dispatch": service}}
    context.store.write(paths.NOTICE_SERVICE, records.dumped(adds, lambda found: None))
    return ask(context, "tell", name, **files)


def images(context, record):
    """The images to ask, each with its release's name: the one the change
    went from, then the one it went to; the other way round once a
    migration may have started. A damaged record names neither: then the
    one ``state.json`` names."""
    if not record:
        image = context.state.get(release.PRODUCT.image_field)
        return [("the recorded release", docker.valid("image", image, "its image"))]
    sides = ("from", "to") if record["migrations"] == "none" else ("to", "from")
    return [
        (
            record[f"{side}_release"],
            docker.valid("image", record[f"{side}_image"], "the record's image"),
        )
        for side in sides
    ]


def slack(context, root):
    """What mounts Slack's credential in the one-off, read-only, if its
    directory is there (the path the command itself expects); else nothing,
    said."""
    what = "reading where credentials are kept"
    try:
        found = docker.answer(context.run, "credentials", what, root=root).strip()
        directory = ROOT / docker.valid("root", found, "the credentials directory")
    except HookFailed as why:
        context.note(f"{NO_SLACK} {why}.")
        return {}
    directory /= "slack"
    if not records.present(context.store, directory):
        context.note(NO_SLACK)
        return {}
    mount = {"type": "bind", "source": str(directory), "target": str(directory)}
    mount |= {"read_only": True, "bind": {"create_host_path": False}}
    return {"volumes": [mount]}


def ask(context, name, whose, **fields):
    """Make the call ``name`` and log all it wrote; return the ``Answer``,
    in words that name ``whose`` image it is."""
    (root,) = before.site(context, "root")
    what = f"telling Administrators ({whose})"
    ended = docker.result(context.run, name, what, LIMIT, GRACE, root=root, **fields)
    wrote = [line.strip() for line in docker.output(ended).splitlines()]
    status = supervise.status(ended)
    word = WORDS.get(status)
    for line in reversed(wrote):
        if word is not None and line.startswith(f"{word}: "):
            wrote.remove(line)
            said = shown(line).rstrip(".")
            # Another command of this run may yet end undelivered: a try.
            status = None if BUSY in line else status
            break
    else:
        old = status == REFUSED and NO_COMMAND in " ".join(wrote)
        status = TOO_OLD if old else None
        why = docker.why(ended) or "it said nothing"
        said = "too old to have the command" if old else f"no answer ({why})"
    said = f"{whose}: {said}"
    context.note(f"{said}.")
    # ``--rm`` takes the container's log with it: nothing else has this.
    if rest := " | ".join(filter(None, wrote)):
        context.note(f"It wrote: {shown(rest, LOG_LIMIT)}")
    return Answer(status, said)
