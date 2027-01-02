"""What becomes known of an update, beside its log: the updater's ``notify`` and
``renotify`` (the host-tooling spec, Telling people).

**So far nothing outside Sync tells anybody.** Each update that ended well, failed or
went back becomes one record on Sync's Audit page, written by a one-off of the release
that runs by then, the old one or the new (``parishkit-sync host-event``).

**No record is written before the change has come to its end**
(``state.unfinished``): until then Sync's database may be half migrated, or half put
back. So while a change is left for a person, only the log and the journal say so.

What is not recorded yet is kept in ``notice.json``, and each later run tries again. An
event that was sent before is recorded only once. One that the release that runs does
not take is never sent again.

**Nothing here changes how a run ended.** Whatever fails is only said, and the one call
of an event is bounded.
"""

from parishkit.hosttools import records, statefiles
from parishkit.hosttools.hooks import DONE, FAILED, HookFailed
from parishkit.hosttools.output import error_words, timestamp
from parishkit.hosttools.supervise import Interrupted, Unfinished, said, status

from . import calls, hostfiles, paths, state

FORMAT = 1
DID, DID_NOT, WENT_BACK = "update.done", "update.failed", "update.rolled_back"
# The answers after which an event is not sent again: recorded (0), or never to be
# by this release (a wrong event, and one it does not know).
RECORDED, WRONG = 0, 2
# The most events kept, the newest, and the most of a message: written as JSON, a
# character may take 12 bytes. So they stay within what ``host-event`` takes (16 KiB)
# and what a state file may have (64 KiB).
MOST, MESSAGE = 4, 1000
# The engine's notice of a hand-over cut short that a later run cleared, by its step.
HAND_OVER = "handoff"
UNTOLD = "so far only this log and the journal say so, as Sync cannot tell anybody else"


def notify(context, notice):
    """Record how this run's update ended; ``HookFailed`` if nobody can know of a
    trouble but from the log."""
    if notice.step == HAND_OVER and notice.outcome not in (DONE, FAILED):
        context.note("That hand-over had stopped nothing, so it is only in this log.")
        return
    recorded = _tell(context, notice)
    if notice.outcome != DONE and not (recorded and notice.outcome == FAILED):
        raise HookFailed(UNTOLD)


def renotify(context, notice):
    """Record what an earlier run could not."""
    _tell(context, notice)


def _tell(context, notice):
    """Keep this run's event, if it has one, and send all that are kept, oldest first;
    whether they could be sent yet."""
    kept = _recall(context)
    new = _event(context, notice)
    if new and _name(new) not in map(_name, kept):
        kept = [*kept, new][-MOST:]
        _keep(context, kept)
    if not _ended(context):
        return False
    while kept:
        _send(context, kept[0])
        kept = kept[1:]
        _keep(context, kept)
    return True


def _name(event):
    """What makes an event one, for ``host-event`` too."""
    return event["event"], event["id"]


def _ended(context):
    """Whether no change is left unfinished, so that Sync's database may be written."""
    try:
        return state.unfinished(context.store) is None
    except state.Refused:
        return False


def _event(context, notice):
    """The event of this run's update, or None if it made none. One that finds a change
    marked failed gives that change's own: the run that made it may have been killed
    before it could."""
    try:
        record = statefiles.read_changing(context.store, paths.FILES)
    except (FileNotFoundError, ValueError):
        record = None
    run, before, to = context.run_id, notice.running, notice.target
    if notice.outcome == DONE:
        name = DID
    elif notice.outcome == FAILED:
        name = DID_NOT if notice.held_for_person else WENT_BACK
    elif record is not None and record["failed"]:
        name, run = DID_NOT, record["run"]
        before, to = record["from_release"], record["to_release"]
    else:
        return None
    updater = context.state.get("updater")
    fields = {
        "format": FORMAT,
        "event": name,
        "id": run,
        "time": timestamp(context.clock()),
        "to": to,
        "from": before,
        "updater": updater.get("release") if isinstance(updater, dict) else None,
        "step": notice.step,
        "message": notice.message[:MESSAGE],
        "held": notice.held_for_person,
    }
    # ``host-event`` refuses a null: what is not known is left out.
    return {field: value for field, value in fields.items() if value is not None}


def _send(context, event):
    """Have the release that runs record the event; ``HookFailed`` if a later run is to
    try again."""
    what = f"recording {event['event']} of run {event['id']} on the Audit page"
    image = hostfiles.unit_image(context.store)
    context.store.write(paths.EVENT, records.dumped(event, lambda found: None))
    made = calls.OneOffs(context.run_id)
    ended = made.result(context.run, "host event", what, image=image)
    answer = status(ended)
    if answer not in (RECORDED, WRONG, calls.UNKNOWN):
        why = said(ended, "podman")
        raise HookFailed(f"{what} failed: {why}. The next run tries again")
    if answer == RECORDED:
        context.note("Sync's Audit page has this update.")
    else:
        why = said(ended, "podman")
        context.note(f"{what} failed: {why}. It is not tried again.")
    context.store.remove(paths.EVENT)


def _recall(context):
    """The events kept; a file that cannot be used is said, and taken for none."""
    try:
        kept = statefiles.read_notice(context.store, paths.FILES, _problem)
    except FileNotFoundError:
        return []
    except ValueError as error:
        context.note(f"{paths.FILES.notice} cannot be used: {error}.")
        return []
    return kept["events"]


def _keep(context, events):
    """Keep what is not recorded yet. If that fails, as on a full disk, it is said, and
    the events are sent all the same: each is recorded only once."""
    try:
        if events:
            fields = {"events": events}
            statefiles.write_notice(context.store, paths.FILES, fields, _problem)
        else:
            context.store.remove(paths.FILES.notice)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        context.note(f"{paths.FILES.notice} was not written: {error_words(error)}.")


def _problem(fields):
    """What is wrong with the events kept, or None."""
    events = fields.get("events") if isinstance(fields, dict) else None
    if not isinstance(events, list) or not all(
        isinstance(each, dict)
        and all(isinstance(each.get(name), str) for name in ("event", "id"))
        for each in events
    ):
        return "it has no list of events"
    return None
