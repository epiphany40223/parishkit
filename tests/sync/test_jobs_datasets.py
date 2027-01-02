"""Datasets: what one job makes for others of its run (jobs spec, Datasets;
#2214 task 4). Steps run in this process, against the made-up modules of
``fake_module.sharing``."""

import contextlib
import datetime
import json
import signal
import stat
import tracemalloc
from types import SimpleNamespace

import pytest
from django.db import OperationalError, connection

from parishkit.sync import worker
from parishkit.sync.jobs import datasets, protocol, queue
from parishkit.sync.jobs.context import StepFailed
from parishkit.sync.jobs.graph import JobKey, plan
from parishkit.sync.jobs.models import Kind, PreviewDocument, Run, State, Step
from parishkit.sync.jobs.protocol import Change, Result
from parishkit.sync.modules.models import ModuleState

from .fake_module import sharing
from .planned_jobs import NOW

ACTOR = "pat@example.org"
CENSUS, GREETINGS = JobKey("census", "sync"), JobKey("greetings", "sync")
CORE = "census.core"
ZOE, YAN = "zoe@example.org", "yan@example.org"

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def root(settings, monkeypatch, tmp_path):
    """Both modules, on, with a little data, and a directory of our own."""
    settings.SYNC_MODULES = sharing.PATHS
    for name in ("census", "greetings"):
        ModuleState.objects.create(module=name, enabled=True)
    source = {
        "families": {7: {"name": "Adams"}, 8: {"name": "Brown"}},
        "members": {1: {"family": 7, "email": ZOE}, 2: {"family": 8, "email": YAN}},
    }
    monkeypatch.setattr(sharing, "SOURCE", source)
    monkeypatch.setattr(sharing, "SENT", [])
    monkeypatch.setattr(datasets, "_reported", set())
    monkeypatch.setattr(datasets, "ROOT", tmp_path / "parishkit-sync")
    return datasets.ROOT


@pytest.fixture
def said(monkeypatch):
    """What the code logs as errors, each time."""
    said = []
    monkeypatch.setattr(
        datasets.LOGGER, "error", lambda text, *values: said.append(text % values)
    )
    return said


def perform(step, term=None):
    """Run a step here: its events, and its result or None after a stop."""
    sent = []
    pipe = SimpleNamespace(write=lambda line: sent.append(protocol.decode(line)))
    try:
        worker.run(step.pk, pipe, term or worker.Term())
    except worker.Stopped:
        return sent, None
    return sent, sent[-1]


def begin(key=GREETINGS, limit=1):
    """Ask for a job, and start the first step of its run."""
    queue.run_now(key, ACTOR, NOW)
    return queue.start_next(NOW, limit)


def made():
    """A run whose census is done, and its next step, started."""
    step = begin()
    assert perform(step)[1].status == "succeeded"
    queue.finish(step, State.SUCCEEDED, NOW)
    return queue.start_next(NOW, 1)


def datasets_of(step, name=None):
    """What a step's job is given."""
    manifest = {"census": sharing.CENSUS, "greetings": sharing.GREETINGS}
    return datasets.Datasets(manifest[name or step.module], step.run_id, lambda: None)


def write(step, records=(), *collections):
    """A dataset of a census step, which others may read at once."""
    given = datasets_of(step, "census")
    with given.write(CORE, *(collections or ("members",))) as out:
        for record in records:
            out.add("members", record)
    given.publish()


def readable(step, records=()):
    """A dataset that the census step of a run left, and its reader."""
    write(step, records)
    Step.objects.filter(run=step.run_id, module="census").update(state="succeeded")
    return datasets_of(step, "greetings")


# ---- Two jobs of a run -------------------------------------------------------


def test_one_job_makes_what_the_next_reads(root):
    """In files that only Sync's user can read, which go with the run."""
    step = made()
    path = root / "runs" / str(step.run_id)
    for each in (root, root / "runs", path):
        assert stat.S_IMODE(each.stat().st_mode) == 0o700
    (file,) = path.iterdir()
    assert file.name == "census.core.jsonl"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    events, result = perform(step)
    assert result == Result("succeeded", "Greeted them.", "")
    assert sharing.SENT == [ZOE, YAN]
    assert ZOE not in str(events)
    datasets.sweep()
    assert path.exists()
    queue.finish(step, State.SUCCEEDED, NOW)
    datasets.sweep()
    assert list((root / "runs").iterdir()) == []


def test_a_preview_has_its_own(root):
    """Made for it alone, beside those of another run."""
    other = made()
    sharing.SOURCE["members"][2]["email"] = "xia@example.org"
    run = queue.add(Kind.PREVIEW, [GREETINGS], plan([GREETINGS]), NOW, actor=ACTOR)
    PreviewDocument.objects.create(run=run, module="greetings", document={})
    step = queue.start_next(NOW, 2)
    assert step.preview and perform(step)[1].status == "succeeded"
    queue.finish(step, State.SUCCEEDED, NOW)
    # It would wait for the other, as they are of one module.
    assert queue.start_next(NOW, 2) is None
    events, _ = perform(queue.start(run.steps.get(state=State.QUEUED), NOW))
    assert [event.whom for event in events if isinstance(event, Change)] == [
        ZOE,
        "xia@example.org",
    ]
    assert sharing.SENT == []
    perform(other)
    assert sharing.SENT == [ZOE, YAN]


# ---- Never half of one -------------------------------------------------------


def test_a_job_that_fails_leaves_nothing_to_read(root, monkeypatch):
    """Whether it fails in the middle of the dataset or after it."""
    real = sharing.take_census

    def after(ctx):
        """Writes all of it, then fails."""
        real(ctx)
        raise ValueError(ZOE)

    def within(ctx):
        """Fails in the middle."""
        with ctx.datasets.write(CORE, "members") as out:
            out.add("members", {"email": ZOE})
            raise ValueError(ZOE)

    for job, left in ((after, ["census.core.jsonl~"]), (within, [])):
        monkeypatch.setattr(sharing, "take_census", job)
        step = begin()
        events, result = perform(step)
        assert result.status == "failed" and ZOE not in str(events)
        path = root / "runs" / str(step.run_id)
        assert [each.name for each in path.iterdir()] == left
        with pytest.raises(StepFailed, match="This run has no dataset census.core"):
            datasets_of(step, "greetings").read(CORE, "members")
        queue.finish(step, State.FAILED, NOW)


def test_only_a_producer_that_succeeded_counts(root):
    """Even where its file is there: the process can fail after it. Nor does
    the data of another run."""
    step = begin()
    write(step, [{"id": 1}])
    reader = datasets_of(step, "greetings")
    for state in set(State) - {State.SUCCEEDED}:
        Step.objects.filter(pk=step.pk).update(state=state)
        with pytest.raises(StepFailed, match="has no dataset"):
            reader.read(CORE, "members")
    Step.objects.filter(pk=step.pk).update(state=State.SUCCEEDED)
    assert list(reader.read(CORE, "members")) == [{"id": 1}]
    # Another run, which has a file too, but none of its steps succeeded.
    Step.objects.filter(pk=step.pk).update(state=State.RUNNING)
    queue.finish(step, State.SUCCEEDED, NOW)
    assert begin(CENSUS, 3).run_id == step.run_id
    later = queue.start_next(NOW, 3)
    assert later.module == "census" and later.run_id != step.run_id
    write(later, [{"id": 2}])
    other = datasets_of(later, "greetings")
    with pytest.raises(StepFailed, match="has no dataset"):
        other.read(CORE, "members")
    # Nor does it help that a step of a module that doesn't make it did.
    Step.objects.filter(pk=later.pk).update(module="greetings", state="succeeded")
    with pytest.raises(StepFailed, match="has no dataset"):
        other.read(CORE, "members")


def test_what_is_there_already_is_never_used(root, tmp_path):
    """A file where a new one should go, or a link in place of the data."""
    step = begin()
    reader = readable(step, [{"id": 1}])
    file = root / "runs" / str(step.run_id) / "census.core.jsonl"
    elsewhere = tmp_path / "elsewhere"
    file.rename(elsewhere)
    file.symlink_to(elsewhere)
    with pytest.raises(StepFailed, match="couldn't be read"):
        reader.read(CORE, "members")
    (file.parent / "census.core.jsonl~").write_bytes(b"old")
    with pytest.raises(StepFailed, match="couldn't be stored: File exists"):
        write(step)


def test_term_in_the_middle(root, monkeypatch):
    """The ``with`` block deletes what there is."""
    term = worker.Term()

    def stopped(ctx):
        """TERM comes between two records."""
        with ctx.datasets.write(CORE, "members") as out:
            out.add("members", {"id": 1})
            term(signal.SIGTERM, None)

    monkeypatch.setattr(sharing, "take_census", stopped)
    step = begin()
    assert perform(step, term) == ([], None)
    assert list((root / "runs" / str(step.run_id)).iterdir()) == []


def test_a_dropped_stop_is_raised_again():
    """As by every other call of ``ctx``: with each record, both ways."""
    step = begin()
    reader = readable(step, [{"id": 1}, {"id": 2}])
    stopping = []

    def check():
        """What ``Outbox.check`` does after a stop."""
        if stopping:
            raise worker.Stopped

    reader._check = check
    found = reader.read(CORE, "members")
    assert next(found) == {"id": 1}
    stopping.append(True)
    with pytest.raises(worker.Stopped):
        next(found)
    given = datasets.Datasets(sharing.CENSUS, step.run_id, check)
    with pytest.raises(worker.Stopped):
        given.write(CORE, "members")
    stopping.clear()
    with pytest.raises(worker.Stopped), given.write(CORE, "members") as out:
        stopping.append(True)
        out.add("members", {"id": 1})


def test_a_job_must_make_all_it_declares(monkeypatch):
    """Or its step fails, and not the one that reads the data."""
    monkeypatch.setattr(sharing, "take_census", lambda ctx: "Done.")
    _, result = perform(begin())
    assert result.reason == "The job ended without the dataset census.core."


@pytest.mark.parametrize(
    "harm",
    [
        lambda data: data[: len(data) // 2],
        lambda data: data[: data.rindex(b"{")],
        lambda data: data[:-1],
        lambda data: data.replace(b'[0,{"id":2}]\n', b""),
        lambda data: data.replace(b'"id"', b"id"),
        lambda data: data.replace(b'{"end":[3]}', b"[9]"),
        lambda data: data.replace(b'{"end":[3]}', b'"end"'),
        lambda data: b"[]\n" + data,
        lambda data: b"",
        lambda data: data.replace(b"\n", b"", 2),
        lambda data: b"x" * (datasets.MAX_RECORD + 5),
    ],
)
def test_a_damaged_file_ends_the_step(root, harm):
    """Nobody takes what is left for all there is."""
    step = begin()
    reader = readable(step, [{"id": 1}, {"id": 2}, {"id": 3}])
    file = root / "runs" / str(step.run_id) / "census.core.jsonl"
    file.write_bytes(harm(file.read_bytes()))
    with pytest.raises(StepFailed, match="census.core is damaged"):
        list(reader.read(CORE, "members"))


# ---- What a module may do ----------------------------------------------------


def test_only_what_the_manifest_declares():
    """Each way, and only collections that there are."""
    step = begin()
    census = datasets_of(step)
    greetings = readable(step)
    with pytest.raises(KeyError, match="consumes no dataset"):
        census.read(CORE, "members")
    for name in ("other.core", "../7/census.core"):
        with pytest.raises(KeyError, match="produces no dataset"):
            census.write(name, "members")
        with pytest.raises(KeyError, match="consumes no dataset"):
            greetings.read(name, "members")
    with pytest.raises(KeyError, match="produces no dataset"):
        greetings.write(CORE, "members")
    with pytest.raises(KeyError, match="has no 'member'"):
        greetings.read(CORE, "member")
    # Empty, and known to be.
    assert list(greetings.read(CORE, "members")) == []
    for names in ((), ("a", "a"), ("A b",), (1,)):
        with pytest.raises(ValueError, match="one or more collections"):
            census.write(CORE, *names)


def test_a_dataset_is_written_once():
    """But a block that raised may be tried again."""
    given = datasets_of(begin())
    with pytest.raises(ZeroDivisionError), given.write(CORE, "members") as out:
        out.add("members", {"id": 1 / 0})
    with given.write(CORE, "members") as out:
        out.add("members", {"id": 1})
    with pytest.raises(ValueError, match="written already"):
        given.write(CORE, "members")
    with pytest.raises(ValueError, match="inside its with block"):
        out.add("members", {"id": 2})
    given.publish()


def test_collections_keep_their_own_order():
    """However they are mixed, and as often as they are read."""
    step = begin()
    given = datasets_of(step)
    with given.write(CORE, "a", "b") as out:
        for n in range(30):
            out.add("ab"[n % 2], {"n": n, "text": "é\n\ud800", "none": None, "f": 1.5})
    given.publish()
    Step.objects.filter(pk=step.pk).update(state=State.SUCCEEDED)
    reader = datasets_of(step, "greetings")
    for _ in range(2):
        for place, name in enumerate("ab"):
            found = list(reader.read(CORE, name))
            assert [each["n"] for each in found] == list(range(place, 30, 2))
            assert found[0]["text"] == "é\n\ud800"


def test_more_than_ten_collections_stay_apart():
    """The second's records are not taken for the eleventh's, nor the other
    way round."""
    step = begin()
    names = [f"c{n}" for n in range(12)]
    given = datasets_of(step)
    with given.write(CORE, *names) as out:
        for name in names * 2:
            out.add(name, {"in": name})
    given.publish()
    Step.objects.filter(pk=step.pk).update(state=State.SUCCEEDED)
    reader = datasets_of(step, "greetings")
    for name in names:
        assert list(reader.read(CORE, name)) == [{"in": name}] * 2


def test_a_reader_takes_no_longer_line_than_a_writer_makes(monkeypatch):
    """So that a changed file can't fill the memory. The longest one fits."""
    step = begin()
    longest = {"x": "y" * 100}
    size = len(datasets.line([0, longest]))
    reader = readable(step, [longest])
    monkeypatch.setattr(datasets, "MAX_RECORD", size)
    assert list(reader.read(CORE, "members")) == [longest]
    monkeypatch.setattr(datasets, "MAX_RECORD", size - 2)
    with pytest.raises(StepFailed, match="is damaged"):
        list(reader.read(CORE, "members"))


def circle():
    """Records that hold each other."""
    one, other = {}, {}
    one["other"], other["one"] = other, one
    return one


@pytest.mark.parametrize(
    ("record", "flaw"),
    [
        ({ZOE: {1}}, "has a value of type set in it"),
        ({1: ZOE}, "has a number as a name"),
        ({ZOE: [{None: ZOE}]}, "has None as a name"),
        ({True: ZOE}, "has a true or false as a name"),
        ({"when": datetime.date(2027, 1, 1)}, "has a date in it"),
        ({"when": [datetime.datetime(2027, 1, 1)]}, "has a date in it"),
        ({"pair": (ZOE, 1)}, "has a value of type tuple in it"),
        ({"n": float("nan")}, "has a number that isn't finite"),
        ({"n": float("inf")}, "has a number that isn't finite"),
        ({"n": 10**5000}, "has a value that JSON can't hold"),
        ([ZOE], "is a value of type list, not an object"),
        (ZOE, "is a value of type str, not an object"),
        (circle(), "holds itself, or goes too deep"),
    ],
)
def test_a_record_comes_back_as_it_was_or_not_at_all(root, record, flaw):
    """Also when the job catches it within the block: a record left out without
    a word would look like a person who has left. The reason says what kind of
    problem it is, without a name or value of the record."""
    given = datasets_of(begin())
    with pytest.raises(StepFailed) as caught, given.write(CORE, "members") as out:
        try:
            out.add("members", record)
        except BaseException:
            out.add("members", {"id": 2})
    assert caught.value.reason == (
        f"The dataset census.core can't hold a record in members, which {flaw}."
    )
    with pytest.raises(StepFailed, match="ended without"):
        given.publish()
    assert not list(root.glob("runs/*/*"))


def test_an_unknown_collection_is_not_forgotten():
    """Nor one that a job caught."""
    given = datasets_of(begin())
    writer = given.write(CORE, "members")
    with pytest.raises(KeyError, match="wasn't given 'member'"), writer as out:
        out.add("members", {"id": 1})
        with contextlib.suppress(KeyError):
            out.add("member", {"id": 1})


# ---- Limits ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limit", "value", "said"),
    [
        ("MAX_RECORD", 2000, "has a record in members that is over"),
        ("MAX_DATASET", 4000, "is over"),
        ("MAX_IN_ALL", 4000, "has no room"),
    ],
)
def test_limits_end_the_step(root, monkeypatch, limit, value, said):
    """With a reason that says which, and nothing left behind."""
    monkeypatch.setattr(datasets, limit, value)
    monkeypatch.setattr(datasets, "LOOK_EVERY", 10)
    writer = datasets_of(begin()).write(CORE, "members")
    reason = f"The dataset census.core {said}"
    with pytest.raises(StepFailed, match=reason), writer as out:
        for size in (1000, 1900, 2100):
            out.add("members", {"x": "y" * size})
    assert not list(root.glob("runs/*/*"))


def test_the_limit_in_all_counts_every_run(root, monkeypatch):
    """Not only the one that writes."""
    step = begin()
    write(step, [{"x": "y" * 3000}])
    monkeypatch.setattr(datasets, "MAX_IN_ALL", 3000)
    monkeypatch.setattr(datasets, "LOOK_EVERY", 10)
    other = datasets.Datasets(sharing.CENSUS, step.run_id + 1, lambda: None)
    with (
        pytest.raises(StepFailed, match="has no room"),
        other.write(CORE, "members"),
    ):
        pass


def test_what_is_kept_is_each_file_of_each_run(root):
    """By the run's number."""
    for run, name, size in ((7, "one", 10), (7, "two", 20), (8, "one", 5)):
        (datasets.make(run) / name).write_bytes(b"x" * size)
    assert datasets.kept() == {"7": 30, "8": 5}


def test_a_full_disk_says_so(monkeypatch):
    """In the system's words, without a path."""
    given = datasets_of(begin())
    writer = given.write(CORE, "members")

    def full(data=b""):
        """No room."""
        raise OSError(28, "No space left on device", "/a/path")

    with pytest.raises(StepFailed) as caught, writer as out:
        file = out._file
        out._file = SimpleNamespace(write=full, flush=full, close=file.close)
        out.add("members", {"id": 1})
    assert caught.value.reason == (
        "The dataset census.core couldn't be stored: No space left on device."
    )


def test_a_large_dataset_is_never_in_memory():
    """Neither as it is written nor as it is read."""
    step = begin()
    records = ({"id": n, "text": "x" * 1000} for n in range(8000))
    tracemalloc.start()
    try:
        reader = readable(step, records)
        count = sum(1 for _ in reader.read(CORE, "members"))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == 8000 and peak < 2 * datasets.MIB


# ---- Deleting ----------------------------------------------------------------


@pytest.mark.parametrize(
    "state", [State.SUCCEEDED, State.FAILED, State.TIMED_OUT, State.INTERRUPTED]
)
def test_a_runs_data_goes_however_it_ends(root, state):
    """The end is the run's: its last step's."""
    step = made()
    datasets.sweep()
    assert len(list((root / "runs").iterdir())) == 1
    queue.finish(step, state, NOW)
    datasets.sweep()
    assert list((root / "runs").iterdir()) == []


def test_a_cancelled_runs_data_goes_when_its_step_has_ended(root):
    """The step may still read it until then."""
    step = made()
    queue.cancel(step.run, ACTOR, NOW)
    datasets.sweep()
    assert len(list((root / "runs").iterdir())) == 1
    queue.finish(step, State.CANCELLED, NOW)
    datasets.sweep()
    assert list((root / "runs").iterdir()) == []


def test_a_stuck_steps_data_stays_until_sync_starts_again(root):
    """What is left of the step may still write. The next start gives the run
    its end."""
    step = begin()
    write(step)
    queue.stick(step, State.TIMED_OUT, NOW)
    datasets.sweep()
    assert len(list((root / "runs").iterdir())) == 1
    queue.finish(step, State.INTERRUPTED, NOW)
    datasets.sweep()
    assert list((root / "runs").iterdir()) == []


def test_a_run_that_starts_during_a_sweep_keeps_its_data(root, monkeypatch):
    """Whenever it starts: here between the sweep's two looks, at the
    directories and at the database, whichever comes first."""
    datasets.make(999)
    started = []
    real = type(root).iterdir

    def start():
        """A run starts, and its step writes."""
        if not started:
            started.append(None)
            step = begin()
            write(step)
            started.append(step.run_id)

    def listed(path):
        """Look at the directories."""
        found = list(real(path))
        start()
        return iter(found)

    def asked(execute, *query):
        """Look at the database."""
        found = execute(*query)
        start()
        return found

    monkeypatch.setattr(type(root), "iterdir", listed)
    with connection.execute_wrapper(asked):
        assert datasets.sweep()
    monkeypatch.undo()
    left = [path.name for path in (root / "runs").iterdir()]
    assert left == [str(started[1])]


def test_a_sweep_says_whether_it_is_done(root, monkeypatch, said):
    """Until it is, the scheduler keeps its mark that one is due."""
    assert datasets.sweep()
    datasets.make(3)

    def locked(*_):
        """The database can't be read."""
        raise OperationalError("database is locked")

    with connection.execute_wrapper(locked), pytest.raises(OperationalError):
        datasets.sweep()
    assert (root / "runs" / "3").exists()
    root.chmod(0o750)
    assert not datasets.sweep()
    root.chmod(0o700)
    assert datasets.sweep() and not (root / "runs" / "3").exists()


def test_sweep_deletes_only_what_this_code_made(root, tmp_path, said):
    """Runs the database has forgotten too, but no other name, and nothing
    that a link leads to."""
    datasets.sweep()
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "file").touch()
    datasets.make(5)
    (root / "runs" / "5" / "link").symlink_to(precious)
    (root / "runs" / "5" / "deep").mkdir()
    others = ["07", "0", "-1", "x", "７", "1.5"]
    for name in others:
        (root / "runs" / name).mkdir()
    (root / "runs" / "6").symlink_to(precious)
    datasets.sweep()
    left = {path.name for path in (root / "runs").iterdir()}
    assert left == {*others, "6"}
    assert (precious / "file").exists()
    # It tried none of the other names.
    assert len(said) == 1 and "run 6:" in said[0]


@pytest.mark.parametrize(
    "found",
    [
        {"st_mode": stat.S_IFLNK | 0o700},
        {"st_mode": stat.S_IFDIR | 0o710},
        {"st_mode": stat.S_IFDIR | 0o701},
        {"st_uid": -5},
    ],
)
def test_each_reason_to_refuse_a_directory(found):
    """A link, one that others can enter, and another user's."""
    mine = {"st_mode": stat.S_IFDIR | 0o700, "st_uid": datasets.geteuid()}
    datasets.ours(SimpleNamespace(lstat=lambda: SimpleNamespace(**mine)))
    with pytest.raises(OSError, match="isn't Sync's own"):
        datasets.ours(SimpleNamespace(lstat=lambda: SimpleNamespace(**mine | found)))


@pytest.mark.parametrize("which", ["", "runs"])
def test_a_directory_that_isnt_ours_is_left_alone(root, tmp_path, said, which):
    """A link, or one that others can use: nothing is written, read or
    deleted, and it is said once."""
    step = begin()
    reader = readable(step)
    queue.finish(begin(CENSUS, 2), State.SUCCEEDED, NOW)
    Run.objects.filter(pk=step.run_id).update(ended_at=NOW)
    place = root / which
    place.chmod(0o750)
    datasets.sweep()
    moved = tmp_path / "moved"
    place.chmod(0o700)
    place.rename(moved)
    place.symlink_to(moved)
    datasets.sweep()
    assert said == [
        "Sync could not delete the datasets of runs that have ended: The "
        "directory isn't Sync's own. It tries again."
    ]
    with pytest.raises(StepFailed, match="isn't Sync's own"):
        write(step)
    with pytest.raises(StepFailed, match="isn't Sync's own"):
        reader.read(CORE, "members")
    place.unlink()
    moved.rename(place)
    datasets.sweep()
    assert list((root / "runs").iterdir()) == [] and not datasets._reported


def test_what_cant_be_deleted_is_tried_again(root, monkeypatch, said):
    """And doesn't keep the others."""
    for run in (3, 4):
        datasets.make(run)
    real = datasets.shutil.rmtree

    def refuse(path):
        """One that can't go."""
        if path.name == "3":
            raise OSError(16, "Device or resource busy", str(path))
        real(path)

    monkeypatch.setattr(datasets.shutil, "rmtree", refuse)
    assert not datasets.sweep()
    assert not datasets.sweep()
    assert [path.name for path in (root / "runs").iterdir()] == ["3"]
    assert said == [
        "Sync could not delete the datasets of run 3: Device or resource busy. "
        "It tries again."
    ]
    monkeypatch.setattr(datasets.shutil, "rmtree", real)
    datasets.sweep()
    assert list((root / "runs").iterdir()) == [] and not datasets._reported


@pytest.mark.parametrize("run", [0, -1, True, "7", "../7", None])
def test_a_path_is_made_of_a_runs_number_alone(run):
    """Nothing else becomes a part of it."""
    with pytest.raises(ValueError):
        datasets.directory(run)


def test_the_file_holds_what_the_docstring_says(root):
    """One line for the names, one for each record, one for the numbers."""
    step = begin()
    write(step, [{"id": 1}], "members", "families")
    (file,) = root.glob("runs/*/*")
    assert [json.loads(line) for line in file.read_text().splitlines()] == [
        {"collections": ["members", "families"]},
        [0, {"id": 1}],
        {"end": [1, 0]},
    ]
