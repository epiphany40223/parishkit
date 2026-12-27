"""The shared updater's own files in a product's state directory.

The host-tooling spec's HT-R-018 puts them in ``/var/lib/parishkit-PRODUCT``
(``layout.StateFiles``), each written atomically (``durable``) and read
strictly (``records``), as Sync's state files are, and under Sync's field
names (HT-R-019), so Sync's own readers accept what the engine writes:

- ``state.json`` (HT-R-033): the running ``release``, its ``version``
  and the product's image fields, written from the verified record on
  success (``succeeded``); an installed ``updater`` (its release and
  sha256, HT-R-051), when a take-over, ``--install-self`` or a run that
  cleared a hand-off cut short wrote one: ``--record-running`` writes none
  otherwise, so no reader relies on it, and the
  installed updater is told from its own file
  (``selfupdate.installed_release``); and the mark of a failed release
  (``failed``: the release, time, step and outcome, HT-R-032). Every
  other field (an install ID, P-13's runtime root and YAML path) is
  kept as it is;
- the ``changing`` record (HT-R-046): Sync's change-record fields (the
  release, version and image it goes from and to) and HT-R-046's: the
  run, the time, the stage, whether the writers are stopped, how far the
  migrations got, whether a background service started, whether it was
  marked failed (``changing_record``), and, once ``barrier_on`` found
  nothing to stop, ``barrier`` as false;
- the ``handoff`` record (HT-R-051): its form, number 1, is the one
  interface between two releases' updaters;
- the status file (HT-R-031): what the product's portal shows, with its
  ``format`` number, written whole each run (``write_status``), in a
  directory of its own, which the portal mounts;
- what the product's hooks keep of a notice (HT-R-026, *Proposed, #3590*):
  its fields, and their check, are the product's.

Every reader accepts a field it does not know, and ``state.json``'s
writer keeps one, so an older updater reads what a newer one wrote
(HT-R-031, HT-R-051). Each reader raises ``ValueError`` saying what is
wrong and ``FileNotFoundError`` when nothing is there; the engine says
what the file is and what to do.
"""

import re

from . import records
from .durable import PRIVATE

# The status file's form (HT-R-031) and the hand-off's (HT-R-050's
# numbered form); a changed meaning takes a new number.
STATUS_FORMAT = 1
HANDOFF_FORM = 1
# A changing record's stages and its ``migrations`` (HT-R-046).
STAGES = ("barrier", "backup", "change")
MIGRATIONS = ("none", "partial", "finished")
# The status fields a run carries over from the last status file when it
# does not make its own: the last update, the last refusal notified (sent
# once while its cause repeats), the last check (``engine.Update``'s
# ``last_check``), and the timer's three (#3574): the last successful
# check, when the first status file of this format was written, and the
# turn last used (``engine.Update.timed_status``); and the nights put off
# because the site was busy and since when ``busy`` has given no answer
# (*Proposed, #3628*, ``engine.Update.busy_status``); and how often the
# policy has the timer check (*Proposed, #3641*, ``engine.Update.checks_due``);
# the policy the last run that read one used (*Proposed, #3214*,
# ``engine.Update.policy_used``); and the release found that is not installed
# (*Proposed, #3214*, ``engine.Update.not_installed``).
CARRIED = (
    *("last_update", "notified", "last_check", "last_successful_check"),
    *("first_written", "turn_used", "put_off", "busy_unanswered", "checks"),
    *("policy", "available"),
)
# The fields of ``policy``, and the only ones of it carried over.
POLICY = ("source", "said", "settings", "read_at", "next")
SHA256 = re.compile(r"[0-9a-f]{64}")
# The status file and its directory: the product's account's group may read
# them (Proposed, HT-R-031); with no group given, anyone may. Nothing secret
# is in either.
GROUP_READABLE, GROUP_DIRECTORY = 0o640, 0o750
READABLE, DIRECTORY = 0o644, 0o755


def _text(fields, *names):
    """What is wrong with the named fields of ``fields`` that must be
    non-empty strings, or None."""
    for name in names:
        if not isinstance(fields.get(name), str) or not fields[name]:
            return f"{name} is missing or not text"
    return None


def _updater(value, name):
    """What is wrong with an updater's identity (``{"release",
    "sha256"}``) in the field ``name``, or None."""
    if not isinstance(value, dict) or _text(value, "release"):
        return f"{name} does not name a release"
    if not isinstance(value.get("sha256"), str) or not SHA256.fullmatch(
        value["sha256"]
    ):
        return f"{name} does not hold a sha256"
    return None


def _state_problem(fields):
    """What is wrong with ``state.json``'s fields, or None: only the
    fields this module reads are checked; any other is kept as it is."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if "updater" in fields and (problem := _updater(fields["updater"], "updater")):
        return problem
    if "failed" in fields and (
        not isinstance(fields["failed"], dict)
        or _text(fields["failed"], "release", "time", "step", "outcome")
    ):
        return "failed does not name a release, time, step and outcome"
    return _text(fields, "release")


def _changing_problem(fields):
    """What is wrong with a ``changing`` record's fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    names = ("run", "time", "from_release", "from_version", "from_image")
    if problem := _text(fields, *names, "to_release", "to_version", "to_image"):
        return problem
    if fields.get("stage") not in STAGES:
        return "stage is not one of " + ", ".join(STAGES)
    if fields.get("migrations") not in MIGRATIONS:
        return "migrations is not one of " + ", ".join(MIGRATIONS)
    for name in ("writers_stopped", "background", "failed"):
        if not isinstance(fields.get(name), bool):
            return f"{name} is not true or false"
    if not isinstance(fields.get("barrier", True), bool):
        return "barrier is not true or false"
    if "turn" in fields and (problem := _text(fields, "turn")):
        return problem
    return None


def _handoff_problem(fields):
    """What is wrong with a ``handoff`` record's fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if fields.get("handoff") != HANDOFF_FORM:
        return f"its hand-off number is not {HANDOFF_FORM}"
    if problem := _text(fields, "run", "time"):
        return problem
    for name in ("target", "from", "to"):
        if problem := _updater(fields.get(name), name):
            return problem
    if not isinstance(fields.get("options"), dict):
        return "options is not a JSON object"
    numbers = [fields.get("pid"), fields.get("start_time"), *fields.get("locks", ())]
    if len(fields.get("locks", ())) != 3 or not all(
        type(number) is int and number >= 0 for number in numbers
    ):
        return "its process or its three lock descriptors are not whole numbers"
    return None


def _status_problem(fields):
    """What is wrong with the status file's fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if type(fields.get("format")) is not int:
        return "format is not a number"
    return None


def read_state(store, files):
    """``state.json``'s fields, checked."""
    return records.load(store, files.state, _state_problem)


def write_state(store, files, fields):
    """Write ``state.json``; fields a reader would refuse raise
    ``ValueError`` before anything is written."""
    _write(store, files.state, fields, _state_problem)


def succeeded(state, release, image_field, turn=None):
    """``state.json`` once ``release`` (a ``hooks.Release``) runs: its
    tag, version, the product's own image (``image_field``) and its
    paired images, from its verified record, every other field kept; a
    failed mark for that release cleared (HT-R-032); and the timer's
    ``turn`` the change was in, if any, as ``turn_used`` (#3574), so a
    run that installed and then lost its status file's write still used
    it. Returns the fields and whether a mark was cleared."""
    fields = {**state, "release": release.tag, "version": release.version}
    fields |= {image_field: release.image, **release.paired}
    if turn is not None:
        fields["turn_used"] = turn
    cleared = fields.get("failed", {}).get("release") == release.tag
    if cleared:
        del fields["failed"]
    return fields, cleared


def changing_record(run_id, running, target, time, turn=None):
    """A new ``changing`` record (HT-R-046) of a change from ``running``
    to ``target`` (each a ``hooks.Release``), written before
    ``barrier_on``: nothing stopped, no migration, not failed; with the
    timer's ``turn`` the change is in, if it is the timer's (#3574),
    which ``succeeded`` carries into ``state.json``."""
    record = {"run": run_id, "time": time}
    for side, release in (("from", running), ("to", target)):
        record[f"{side}_release"] = release.tag
        record[f"{side}_version"] = release.version
        record[f"{side}_image"] = release.image
    record |= {"stage": "barrier", "migrations": "none", "failed": False}
    if turn is not None:
        record["turn"] = turn
    return record | {"writers_stopped": False, "background": False}


def read_changing(store, files):
    """The ``changing`` record's fields, checked."""
    return records.load(store, files.changing, _changing_problem)


def write_changing(store, files, fields):
    """Write the ``changing`` record, checked first."""
    _write(store, files.changing, fields, _changing_problem)


def read_handoff(store, files):
    """The ``handoff`` record's fields, checked."""
    return records.load(store, files.handoff, _handoff_problem)


def write_handoff(store, files, fields):
    """Write the ``handoff`` record, checked first (the handing-over
    updater's step 3, HT-R-050)."""
    _write(store, files.handoff, {"handoff": HANDOFF_FORM, **fields}, _handoff_problem)


def read_status(store, files):
    """The status file's fields, checked."""
    return records.load(store, files.status, _status_problem)


def carried(store, files):
    """The ``CARRIED`` fields of the last status file, for a run that
    does not make its own; none from one that cannot be read or has
    another ``format`` (a newer updater's, whose meanings this one does
    not know)."""
    try:
        found = read_status(store, files)
    except (OSError, ValueError):
        return {}
    if found["format"] != STATUS_FORMAT:
        return {}
    return {name: found[name] for name in CARRIED if name in found}


def write_status(store, files, fields, gid=None):
    """Write the status file whole, with this updater's ``format``: a
    snapshot, so no field of an earlier file lasts unless the caller
    carries it (``carried``). Group-readable by ``gid`` (the product's
    account's group), or readable by anyone with none given. Its directory
    is made if it is missing, and never replaced or changed: a portal that
    runs holds a mount of it, which would keep the old one."""
    mode, directory = READABLE, DIRECTORY
    if gid is not None:
        mode, directory = GROUP_READABLE, GROUP_DIRECTORY
    if not records.present(store, files.status_dir):
        store.make_dir(files.status_dir, directory, gid=gid or 0)
    whole = {**fields, "format": STATUS_FORMAT}
    _write(store, files.status, whole, _status_problem, mode, gid or 0)


def read_notice(store, files, checked):
    """The notice the product's hooks keep, checked by their ``checked``."""
    return records.load(store, files.notice, checked)


def write_notice(store, files, fields, checked):
    """Write the notice the product's hooks keep, checked first."""
    _write(store, files.notice, fields, checked)


def _write(store, path, fields, checked, mode=PRIVATE, gid=0):
    """Write one of these files atomically, once ``records.dumped`` has
    read it back as a reader would; ``ValueError`` names the file."""
    try:
        data = records.dumped(fields, checked)
    except ValueError as error:
        raise ValueError(f"{path} would be refused: {error}") from None
    store.write(path, data, mode=mode, gid=gid)
