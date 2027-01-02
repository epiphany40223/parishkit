"""What becomes known of an update, beside its log: the updater's ``notify`` and
``renotify`` (the host-tooling spec, Telling people).

**So far nothing outside Sync tells anybody.** Each update that ended well, failed or
went back becomes one record on Sync's Audit page, written by a one-off of the release
that runs by then, the old one or the new (``parishkit-sync host-event``).

**No record is written before the change has come to its end**
(``state.unfinished``): until then Sync's database may be half migrated, or half put
back. So while a change is left for a person, only the log and the journal say so.

What is not recorded yet is kept in ``notice.json``, and later runs try again: each of
the next two, then one a day, for a week (``_due``, ``_given_up``). An event that was
sent before is recorded only once. One that the release that runs does not take is never
sent again. One that fails holds no other back.

**A change that a signal, a kill or a power cut ended** was told by nobody. The first
run that finds it keeps its event (``left``, ``keep``), before a person's command can
end it.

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
# How often an event is tried before it is once a day, and a day and a week in seconds.
OFTEN, DAY, WEEK = 3, 86400, 7 * 86400
# The tries of a week. Fewer never end it: a clock that jumped says nothing of the time.
TRIES = OFTEN + 7
# The most that may fail in one run, as each may take ``calls.limit``'s time.
MOST_FAILED = 2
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


def left(context):
    """The record of a change that an earlier run left for a person, or None. This run's
    own is told by the run itself. One whose release ``state.json`` names ended well,
    and only its record's removal failed. A damaged record is the engine's to say."""
    try:
        record = statefiles.read_changing(context.store, paths.FILES)
    except (FileNotFoundError, ValueError):
        return None
    if not record["failed"] or record["run"] == context.run_id:
        return None
    ended_well = context.state.get("release") == record["to_release"]
    return None if ended_well else record


def told_of(context, record):
    """Whether the event of that change is kept. If not, no run lived to tell how it
    ended."""
    return (DID_NOT, record["run"]) in map(_name, _recall(context))


def was_said(context, record):
    """Whether the run that made the change said itself how it failed: it then marked
    the release too. Only its event is lost, as on a full disk."""
    mark = context.state.get("failed") or {}
    named = mark.get("release") == record["to_release"]
    return named and mark.get("time", "") >= record["time"]


def keep(context, record, message):
    """Keep the event of the change of ``record``, which was left for a person."""
    _add(
        context,
        _fields(
            *(context, DID_NOT, record["run"]),
            *(record["from_release"], record["to_release"]),
            *(record["stage"], message, True),
        ),
    )


def _add(context, new):
    """Keep ``new`` with the others, unless it is there; all of them."""
    kept = _recall(context)
    if new and _name(new) not in map(_name, kept):
        kept = [*kept, new][-MOST:]
        _keep(context, kept)
    return kept


def _tell(context, notice):
    """Keep this run's event, if it has one, and send those that are due, the least
    tried and then the oldest first; whether they could be sent yet."""
    kept = _add(context, _event(context, notice))
    if not _ended(context):
        return False
    now, failed = int(context.clock()), []
    for event in sorted(kept, key=lambda each: _tried(each)["times"]):
        if len(failed) == MOST_FAILED:
            break
        if not _due(event, now):
            continue
        # Counted before it is sent: a call that cannot be stopped ends the run.
        first = min(_tried(event).get("first", now), now)
        times = _tried(event)["times"] + 1
        event["tried"] = {"times": times, "first": first, "last": now}
        _keep(context, kept)
        try:
            _send(context, event)
        except (Interrupted, Unfinished):
            raise
        except Exception as error:
            why = error_words(error)
            if not _given_up(times, now - first):
                failed.append(f"{why}. A later run tries again")
                continue
            context.note(
                f"{why}. It is not tried again after 7 days, so only this log has it."
            )
        _remove(context, paths.EVENT)
        kept = [each for each in kept if each is not event]
        _keep(context, kept)
    if failed:
        raise HookFailed(". ".join(failed))
    return True


def _tried(event):
    return event.get("tried", {"times": 0})


def _due(event, now):
    """Whether to try an event now. A clock that was put back makes it due."""
    tried = _tried(event)
    return tried["times"] < OFTEN or not 0 <= now - tried["last"] < DAY


def _given_up(times, since):
    """Whether an event that failed ``times`` times, first ``since`` seconds ago, is not
    tried again."""
    return times >= TRIES and since >= WEEK


def _name(event):
    """What makes an event one, for ``host-event`` too."""
    return event["event"], event["id"]


def _ended(context):
    """Whether no change is left unfinished, so that Sync's database may be written."""
    try:
        return state.unfinished(context.store) is None
    except (state.Refused, OSError):
        return False


def _event(context, notice):
    """The event of this run's update, or None if it made none."""
    if notice.outcome == DONE:
        name = DID
    elif notice.outcome == FAILED:
        name = DID_NOT if notice.held_for_person else WENT_BACK
    else:
        return None
    return _fields(
        *(context, name, context.run_id, notice.running, notice.target),
        *(notice.step, notice.message, notice.held_for_person),
    )


def _fields(context, name, run, before, to, step, message, held):
    """An event as ``host-event`` takes it."""
    updater = context.state.get("updater")
    fields = {
        "format": FORMAT,
        "event": name,
        "id": run,
        "time": timestamp(context.clock()),
        "to": to,
        "from": before,
        "updater": updater.get("release") if isinstance(updater, dict) else None,
        "step": step,
        "message": message[:MESSAGE],
        "held": held,
    }
    # ``host-event`` refuses a null: what is not known is left out.
    return {field: value for field, value in fields.items() if value is not None}


def _send(context, event):
    """Have the release that runs record the event; an error if it did not."""
    what = f"recording {event['event']} of run {event['id']} on the Audit page"
    image = hostfiles.unit_image(context.store)
    given = {field: value for field, value in event.items() if field != "tried"}
    context.store.write(paths.EVENT, records.dumped(given, lambda found: None))
    made = calls.OneOffs(context.run_id)
    ended = made.result(context.run, "host event", what, image=image)
    answer = status(ended)
    if answer not in (RECORDED, WRONG, calls.UNKNOWN):
        why = said(ended, "podman")
        raise HookFailed(f"{what} failed: {why}")
    if answer == RECORDED:
        context.note("Sync's Audit page has this update.")
    else:
        why = said(ended, "podman")
        context.note(f"{what} failed: {why}. It is not tried again.")


def _recall(context):
    """The events kept; a file that cannot be used is said, and taken for none. A
    damaged one goes, so that it is said once."""
    try:
        kept = statefiles.read_notice(context.store, paths.FILES, _problem)
    except FileNotFoundError:
        return []
    except OSError as error:
        context.note(f"{paths.FILES.notice} cannot be read: {error_words(error)}.")
        return []
    except ValueError as error:
        context.note(f"{paths.FILES.notice} cannot be used: {error}. It is removed.")
        _remove(context, paths.FILES.notice)
        return []
    return kept["events"]


def _keep(context, events):
    """Keep what is not recorded yet. If that fails, as on a full disk, it is said, and
    the events are sent all the same: each is recorded only once."""
    if not events:
        return _remove(context, paths.FILES.notice)
    try:
        fields = {"events": events}
        statefiles.write_notice(context.store, paths.FILES, fields, _problem)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        context.note(f"{paths.FILES.notice} was not written: {error_words(error)}.")


def _remove(context, path):
    """Remove a file of these; if that fails it is said, and costs nothing else."""
    try:
        context.store.remove(path)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        context.note(f"{path} was not removed: {error_words(error)}.")


def _problem(fields):
    """What is wrong with the events kept, or None."""
    events = fields.get("events") if isinstance(fields, dict) else None
    if not isinstance(events, list) or not all(
        isinstance(each, dict)
        and all(isinstance(each.get(name), str) for name in ("event", "id"))
        and _counted(each)
        for each in events
    ):
        return "it has no list of events"
    return None


def _counted(event):
    """Whether what is noted of an event's tries is in its form."""
    if "tried" not in event:
        return True
    tried, names = event["tried"], ("times", "first", "last")
    return isinstance(tried, dict) and all(
        isinstance(tried.get(name), int) for name in names
    )
