"""``ctx.datasets``: data one job makes for others of its run (jobs spec,
Datasets).

A dataset has named **collections**, such as the families and the members of
``parishsoft.core``, and each holds **records**: objects of plain JSON data.

The module whose manifest ``produces`` it writes it, all collections named at
the start and their records in any order::

    with ctx.datasets.write("parishsoft.core", "families", "members") as out:
        for family in families:
            out.add("families", {"id": family.id, "name": family.name})
        ...

A job of a module that ``consumes`` it reads one collection at a time, its
records in the order they were added::

    wanted = {
        member["email"]
        for member in ctx.datasets.read("parishsoft.core", "members")
        if member["active"]
    }
    if not wanted:
        raise StepFailed("ParishSoft lists no active members.")
    ...

* **Read to the end, then act.** That a file was cut or changed shows only at
  the end of a read, which then ends the step. So take what you need from
  every record first, and change nothing until the read is done.
* **An empty collection may be a fault upstream.** Sync can't tell, so a job
  that removes people who are not in the data checks for it, as above.
* **All or nothing.** Others see the dataset once the whole job has succeeded.
  If the ``with`` block raises, nothing is left of it. A job that ends without
  each dataset its manifest declares fails.
* **A record comes back exactly as it was added**, so one that JSON would
  change is refused: with numbers as names, tuples, dates, or records that
  hold each other. Store a date as text (``isoformat()``), and name another
  record by its id.
* **One bad record, no dataset.** ``add`` raises ``StepFailed``, as a record
  left out without a word would look like a person who has left. A job that
  catches it inside the ``with`` block gets it again at the block's end. One
  that catches it outside can write the dataset anew, and otherwise fails as
  it ends without it.
* **Name a collection that is empty too.** To read one that the dataset
  doesn't have is a mistake in the module (``KeyError``), never an empty list.
* **Limits:** a record takes at most ``MAX_RECORD`` bytes as JSON, a dataset
  ``MAX_DATASET``, and all that Sync holds at once ``MAX_IN_ALL``. A job
  that makes one starts only when there is room for it beside the others'
  (``queue.no_room``). Keep in memory only what you need of each record.
* **Neither ``add`` nor ``read`` shows that the job is alive.** Long work on
  each record reports with ``ctx.count`` or ``phase.advance``, as elsewhere.
* **It holds people's data**, so it is never kept: it goes when its run ends.

A dataset is a file in its run's own directory, which only Sync's user can
read. The first line names the collections, each record has a line, and the
last line has the number of records of each. The job writes it under another
name, and ``publish`` gives it its own. ``sweep`` is the scheduler's: nothing
else deletes a directory.
"""

import errno
import json
import logging
import shutil
import stat
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import date
from math import isfinite
from os import O_CREAT, O_EXCL, O_NOFOLLOW, O_RDONLY, O_WRONLY, fdopen, geteuid
from os import open as open_number
from pathlib import Path
from typing import IO, Any, Self

from parishkit.sync.modules import registry
from parishkit.sync.modules.manifest import Manifest, dotted

from .errors import StepFailed
from .models import Run, State, Step

# In the container ``/tmp`` is memory, and goes with the container.
ROOT = Path("/tmp/parishkit-sync")
MIB = 1024 * 1024
# All three are "Proposed" (jobs spec, Datasets). The whole ParishSoft
# download of a parish of 1,300 families takes 7.4 MB, and the smallest server
# should have about 46 to 76 MB of memory free while a job runs.
MAX_RECORD = MIB
MAX_DATASET = 16 * MIB
MAX_IN_ALL = 32 * MIB
# How many bytes are written between two looks at what there is in all.
LOOK_EVERY = MIB
# How deep ``flaw`` looks into a record, well within what JSON can store.
DEEPEST = 500

LOGGER = logging.getLogger(__name__)
# The runs whose directory could not be deleted, each reported once.
_reported: set[int] = set()


# ---- Directories -------------------------------------------------------------


def directory(run: int) -> Path:
    """Where a run's datasets are. Nothing but its number is in the path."""
    if type(run) is not int or run < 1:
        raise ValueError("a run has a number")
    return ROOT / "runs" / str(run)


def ours(path: Path) -> None:
    """Refuse a path that isn't a directory, not a link to one, that Sync's
    user alone can use. Below such a directory nobody else can change a name,
    so checking from ``ROOT`` down is enough."""
    found = path.lstat()
    if (
        not stat.S_ISDIR(found.st_mode)
        or found.st_uid != geteuid()
        or stat.S_IMODE(found.st_mode) & 0o077
    ):
        raise OSError(errno.EPERM, "The directory isn't Sync's own")


def make(run: int) -> Path:
    """A run's directory, made if it isn't there."""
    path = directory(run)
    for each in (ROOT, ROOT / "runs", path):
        each.mkdir(mode=0o700, exist_ok=True)
        ours(each)
    return path


def sweep() -> bool:
    """Delete the directory of every run that isn't under way, and say whether
    none of them is left.

    For the scheduler alone, on its own thread (jobs spec, Datasets): once it
    has settled what the last container left, before it starts a step, and then
    in each of its passes, after it has recorded the ends. It goes by the runs' rows, so
    it deals with every way a run can end, and with what it missed before. A
    run with a stuck step has not ended, and what is left of that step may
    still write, so its data stays until Sync starts again.

    What can't be deleted is reported once and tried again at the next call.
    A database that can't be read raises, and nothing is deleted.
    """
    # The directories first: one made after this isn't in the list, and the
    # run of one made before it is in the database by the time that is asked.
    try:
        ours(ROOT)
        ours(ROOT / "runs")
        names = [path.name for path in (ROOT / "runs").iterdir()]
    except FileNotFoundError:
        return True
    except OSError as error:
        report(0, error)
        return False
    _reported.discard(0)
    under_way = set(Run.objects.filter(ended_at=None).values_list("pk", flat=True))
    clean = True
    for name in names:
        # Only names that ``directory`` makes: "7", not "07" or "７".
        if not name.isdecimal() or str(int(name)) != name or name == "0":
            continue
        run = int(name)
        if run in under_way:
            continue
        try:
            # It refuses a link, and follows none below.
            shutil.rmtree(directory(run))
        except OSError as error:
            report(run, error)
            clean = False
        else:
            _reported.discard(run)
    return clean


def report(run: int, error: OSError) -> None:
    """Say once that data is still there; 0 stands for all runs'."""
    if run not in _reported:
        _reported.add(run)
        LOGGER.error(
            "Sync could not delete the datasets of %s: %s. It tries again.",
            f"run {run}" if run else "runs that have ended",
            why(error),
        )


def why(error: OSError) -> str:
    """The system's words, without the path."""
    return error.strerror or type(error).__name__


def kept() -> dict[str, int]:
    """What the datasets of each run take now, in bytes, by its number."""
    found: dict[str, int] = {}
    for path in (ROOT / "runs").glob("*/*"):
        # Another run's can go meanwhile.
        with suppress(FileNotFoundError):
            run = path.parent.name
            found[run] = found.get(run, 0) + path.lstat().st_size
    return found


# ---- Writing -----------------------------------------------------------------


def line(value: Any) -> bytes:
    """A line of a dataset's file. All of it is ASCII."""
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode() + b"\n"


def kind(value: Any) -> str:
    """What sort of thing a value is, without the value."""
    if isinstance(value, bool):
        return "a true or false"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, date):
        return "a date"
    return "None" if value is None else f"a value of type {type(value).__name__}"


def flaw(record: Any) -> str:
    """Why a record can't be stored, for the administrator and the module's
    author. It names the kind of problem, never a name or value in it."""
    if not isinstance(record, dict):
        return f"is {kind(record)}, not an object"
    waiting = [(record, 0)]
    while waiting:
        value, depth = waiting.pop()
        if depth > DEEPEST:
            return "holds itself, or goes too deep"
        if isinstance(value, dict):
            for name in value:
                if not isinstance(name, str):
                    return f"has {kind(name)} as a name"
            waiting.extend((each, depth + 1) for each in value.values())
        elif isinstance(value, list):
            waiting.extend((each, depth + 1) for each in value)
        elif isinstance(value, float) and not isfinite(value):
            return "has a number that isn't finite"
        elif value is not None and not isinstance(value, str | int | float):
            return f"has {kind(value)} in it"
    return "has a value that JSON can't hold"


class Writer:
    """A dataset that is being written (``Datasets.write``)."""

    def __init__(
        self,
        run: int,
        name: str,
        collections: tuple[str, ...],
        check: Callable[[], None],
    ):
        self._run, self._name, self._check = run, name, check
        self._counts = dict.fromkeys(collections, 0)
        self._places = {name: place for place, name in enumerate(collections)}
        self._path: Path | None = None
        self._file: IO[bytes] | None = None
        self._size = self._looked = 0
        # The last problem, raised again at the block's end if the job caught it.
        self._problem: BaseException | None = None
        # Written to its end, without a problem.
        self.complete = False

    def __enter__(self) -> Self:
        """Start the file, which must not be there."""
        try:
            self._path = make(self._run) / f"{self._name}.jsonl~"
            flags = O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW
            self._file = fdopen(open_number(self._path, flags, 0o600), "wb")
        except OSError as error:
            raise self._failed(f"couldn't be stored: {why(error)}") from None
        try:
            self._write(line({"collections": list(self._counts)}))
        except BaseException:
            self._discard()
            raise
        return self

    def add(self, collection: str, record: dict[str, Any]) -> None:
        """Add one record to a collection that ``write`` was given."""
        self._check()
        if self._file is None:
            raise ValueError("A dataset is written inside its with block.")
        if collection not in self._places:
            self._problem = KeyError(f"The dataset wasn't given {collection!r}.")
            raise self._problem
        try:
            data = line([self._places[collection], record])
            same = isinstance(record, dict) and json.loads(data)[1] == record
        except (TypeError, ValueError, RecursionError):
            same = False
        if not same:
            raise self._failed(
                f"can't hold a record in {collection}, which {flaw(record)}"
            )
        if len(data) > MAX_RECORD:
            raise self._failed(
                f"has a record in {collection} that is over {MAX_RECORD // MIB} MiB"
            )
        self._write(data)
        self._counts[collection] += 1

    def __exit__(self, kind, error, trace) -> None:
        """Finish the file, or delete it if the block raised."""
        try:
            if kind is None:
                if self._problem is not None:
                    raise self._problem
                self._write(line({"end": list(self._counts.values())}))
                self._close()
                self.complete = True
        finally:
            if not self.complete:
                self._discard()

    def _write(self, data: bytes) -> None:
        """Write one line, within the limits."""
        self._size += len(data)
        if self._size > MAX_DATASET:
            raise self._failed(f"is over {MAX_DATASET // MIB} MiB")
        try:
            if self._size >= self._looked:
                self._looked = self._size + LOOK_EVERY
                self._file.flush()
                if sum(kept().values()) > MAX_IN_ALL - LOOK_EVERY:
                    raise self._failed(
                        f"has no room: all datasets together take {MAX_IN_ALL // MIB} "
                        "MiB at most"
                    )
            self._file.write(data)
        except OSError as error:
            raise self._failed(f"couldn't be stored: {why(error)}") from None

    def _close(self) -> None:
        """Close the file, which can write the last of it."""
        try:
            self._file.close()
        except OSError as error:
            raise self._failed(f"couldn't be stored: {why(error)}") from None
        self._file = None

    def _discard(self) -> None:
        """Delete the file. If that fails, it goes with its run."""
        if self._file is not None:
            with suppress(OSError):
                self._file.close()
            self._file = None
        with suppress(OSError):
            self._path.unlink()

    def _failed(self, problem: str) -> StepFailed:
        """What ends the step, in words without a record's contents."""
        self._problem = StepFailed(f"The dataset {self._name} {problem}.")
        return self._problem


# ---- Reading -----------------------------------------------------------------


def records(
    file: IO[bytes], name: str, place: int, check: Callable[[], None]
) -> Iterator[dict[str, Any]]:
    """The records of one collection, one at a time, from a file whose first
    line was read. Its end must be there and agree."""
    mine = b"[%d," % place
    found = 0
    with file:
        while (data := next_line(file, name)).startswith(b"["):
            if data.startswith(mine):
                check()
                found += 1
                yield parsed(data, name)[1]
        end = parsed(data, name)
        counts = end.get("end") if isinstance(end, dict) else None
        if not isinstance(counts, list) or counts[place : place + 1] != [found]:
            raise damaged(name)


def next_line(file: IO[bytes], name: str) -> bytes:
    """One whole line, never more than a writer writes."""
    try:
        data = file.readline(MAX_RECORD + 1)
    except OSError as error:
        raise StepFailed(
            f"The dataset {name} couldn't be read: {why(error)}."
        ) from None
    if not data.endswith(b"\n"):
        raise damaged(name)
    return data


def parsed(data: bytes, name: str) -> Any:
    """What a line holds."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise damaged(name) from None


def damaged(name: str) -> StepFailed:
    """What ends a step whose data was cut or changed."""
    return StepFailed(f"The dataset {name} is damaged.")


# ---- What a job is given -----------------------------------------------------


class Datasets:
    """A step's ``ctx.datasets``. See the module's docstring."""

    def __init__(self, manifest: Manifest, run: int, check: Callable[[], None]):
        self._manifest = manifest
        self._run = run
        self._check = check
        self._written: dict[str, Writer] = {}

    def write(self, name: str, *collections: str) -> Writer:
        """Begin dataset ``name``, which the manifest ``produces``, with these
        collections; for a ``with`` block. Once for each dataset, unless the
        block raised."""
        self._check()
        if name not in self._manifest.produces:
            raise KeyError(f"The manifest produces no dataset {name!r}.")
        if (
            not collections
            or len(set(collections)) < len(collections)
            or not all(map(dotted, collections))
        ):
            raise ValueError(
                "A dataset has one or more collections, each with a name of its "
                "own in lowercase letters, digits, - and _."
            )
        if name in self._written and self._written[name].complete:
            raise ValueError(f"The dataset {name!r} was written already.")
        writer = Writer(self._run, name, collections, self._check)
        self._written[name] = writer
        return writer

    def read(self, name: str, collection: str) -> Iterator[dict[str, Any]]:
        """The records of one collection of dataset ``name``, which the
        manifest ``consumes``. It can be read more than once."""
        self._check()
        if name not in self._manifest.consumes:
            raise KeyError(f"The manifest consumes no dataset {name!r}.")
        # The queue starts no step whose producer didn't succeed in this run.
        # This is the same rule where the data is read.
        makers = [each.name for each in registry.all() if name in each.produces]
        if not Step.objects.filter(
            run=self._run, module__in=makers, state=State.SUCCEEDED
        ).exists():
            raise StepFailed(f"This run has no dataset {name}.")
        try:
            path = directory(self._run)
            for each in (ROOT, ROOT / "runs", path):
                ours(each)
            number = open_number(path / f"{name}.jsonl", O_RDONLY | O_NOFOLLOW)
            file = fdopen(number, "rb")
        except FileNotFoundError:
            raise StepFailed(f"This run has no dataset {name}.") from None
        except OSError as error:
            raise StepFailed(
                f"The dataset {name} couldn't be read: {why(error)}."
            ) from None
        try:
            header = parsed(next_line(file, name), name)
            collections = header.get("collections") if type(header) is dict else None
            if not isinstance(collections, list):
                raise damaged(name)
            if collection not in collections:
                raise KeyError(f"The dataset {name!r} has no {collection!r}.")
        except BaseException:
            file.close()
            raise
        return records(file, name, collections.index(collection), self._check)

    def publish(self) -> None:
        """Let others read what this step wrote. Sync calls it once the job's
        function has returned, before it says that the step succeeded."""
        for name in self._manifest.produces:
            if name not in self._written or not self._written[name].complete:
                raise StepFailed(f"The job ended without the dataset {name}.")
        path = directory(self._run)
        for name in self._manifest.produces:
            try:
                (path / f"{name}.jsonl~").rename(path / f"{name}.jsonl")
            except OSError as error:
                raise StepFailed(
                    f"The dataset {name} couldn't be stored: {why(error)}."
                ) from None
