"""The shared updater replacing itself, over the fake host (tier L, #3551).

``selfupdate``'s two sides: the installed updater proving a new one,
putting it in place and putting the old one back (HT-R-049, HT-R-050
step 4, HT-R-052), and the new one's self-test mode. The asking side's
tests answer its one call with a scripted end; the last part builds real
zipapps with the build tool and runs their own ``__main__`` in this
process, its platform checks and its real machine replaced, so that the
two sides are held to each other. Nothing here starts a program: the
self-test as a process, with the host's interpreter and a real cosign,
is tier P's (``tests/sync/host/process/test_selfupdate.py``).
"""

import ast
import contextlib
import dataclasses
import errno
import hashlib
import importlib
import io
import json
import math
import signal
import sys
import traceback
import types
import zipfile
from pathlib import Path, PurePosixPath

import pytest

from parishkit.hosttools import (
    build,
    cosign,
    durable,
    policy,
    selfupdate,
    statefiles,
    updater,
)
from parishkit.hosttools.supervise import (
    Interrupted,
    Result,
    Supervisor,
    Unfinished,
    Unwatched,
)
from parishkit.hosttools.syscalls import BASE_ENVIRONMENT

from . import test_releases
from .fakefs import PowerCut
from .fakeproduct import FILES, RUNNING, TARGET, Machine, installed
from .fakeprogram import Outcome, ended
from .neutral import EXAMPLE
from .test_supervise import Fake, Process

INSTALLED = PurePosixPath("/usr/local/sbin/parishkit-example-update")
PREVIOUS = PurePosixPath("/usr/local/sbin/parishkit-example-update.previous")
SOURCE = PurePosixPath("/run/parishkit-example-update/updater")
OLD, OLDER, NEW = b"PK old", b"PK older", b"PK new"
LAUNCHER = ("/usr/bin/python3", "-IS")
BINARY = b"\x7fELF an example's cosign"
PINNED = cosign.Pinned(
    layout=EXAMPLE,
    home=EXAMPLE.work_dir / "home",
    version="v3.1.6",
    rerun="the updater",
    report="https://example.org/issues",
)
PIN = ("amd64", hashlib.sha256(BINARY).hexdigest())
ANSWER = {
    "self_test": 1,
    "release": TARGET.tag,
    "handoffs": [1],
    "cosign_pinned": True,
}
# Every operation that only reads: all the self-test may make.
READS = {
    *("fs_open_read", "fs_read", "fs_pread", "fs_close", "fs_lstat", "fs_fstat"),
    *("fs_open_dir", "fs_open_read_at", "fs_stat_at"),
}


def target(data=NEW, release=TARGET.tag):
    """What a verified release record says of its updater."""
    return {"release": release, "sha256": hashlib.sha256(data).hexdigest()}


def world(data=NEW):
    """A fake host with the old updater installed, ``data`` taken out of
    the new image, and cosign."""
    host = installed()
    host.plant(INSTALLED, OLD, mode=0o755)
    host.plant(SOURCE, data, mode=0o644)
    host.plant(EXAMPLE.cosign, BINARY, mode=0o755)
    return host


def whole(host):
    """Assert what every failure before the swap leaves: the old updater
    installed, no other file beside it, and nothing left open."""
    assert host.read(INSTALLED) == OLD
    assert host.names(INSTALLED.parent) == [INSTALLED.name]
    assert not host._handles


def saying(output=None, calls=None, **outcome):
    """A run that ends every call with ``output`` (``ANSWER``'s line when
    not given) and ``outcome``, noting each call in ``calls``."""
    if output is None:
        output = (json.dumps(ANSWER) + "\n").encode()

    def run(call):
        if calls is not None:
            calls.append(call)
        return ended(Outcome(output=output, **outcome), call)

    return run


def prove(host, run, store=None, data=NEW, environment=None):
    """``selfupdate.prove`` of the updater at ``SOURCE``."""
    return selfupdate.prove(
        store or host.durable(),
        run,
        INSTALLED,
        SOURCE,
        target(data),
        LAUNCHER,
        environment or {},
    )


def refused(host, run, **given):
    """Prove, which must fail with nothing replaced; return its words."""
    with pytest.raises(selfupdate.Failed) as failed:
        prove(host, run, **given)
    assert str(failed.value).endswith(" Nothing was replaced.")
    assert not failed.value.swapped
    whole(host)
    return str(failed.value)


# What the target's record offers (#3582).


def offering(data=NEW, **record):
    """The fake product's target, its verified record naming the updater
    its image carries with the sha256 of ``data`` (``record``'s fields
    replacing the record's own; an ``updater`` of None leaves it out)."""
    updater = {
        "path": "/usr/share/example/update.pyz",
        "sha256": hashlib.sha256(data).hexdigest(),
        "release": "example-v1.4.0",
        "handoffs": [1],
    }
    read = test_releases.read(test_releases.fields(**{"updater": updater} | record))
    return dataclasses.replace(TARGET, record=read)


def test_a_target_without_a_record_or_its_updater_offers_none():
    assert selfupdate.offered(TARGET) is None
    assert selfupdate.offered(offering(updater=None)) is None


def test_what_the_record_offers_is_what_prove_takes():
    # The product has taken the zipapp out of the image to SOURCE.
    target = offering()
    offered = selfupdate.offered(target)
    assert offered == target.record.updater
    host = world()
    answer = (json.dumps(ANSWER | {"release": "example-v1.4.0"}) + "\n").encode()
    store = host.durable()
    new, pinned = selfupdate.prove(
        store, saying(answer), INSTALLED, SOURCE, offered, LAUNCHER, {}
    )
    assert host.read(new) == NEW and pinned is True


# Placing and trying.


def test_a_new_updater_is_tried_where_it_was_written():
    host, calls = world(), []
    environment = {"LANG": "C", "PATH": "/x", "LC_ALL": "y", "BASH_FUNC_a%%": "() {"}
    new, pinned = prove(host, saying(calls=calls), environment=environment)
    assert pinned is True
    # A leftover of the installed name, so the sweep removes it (R-DUR-26).
    assert new.parent == INSTALLED.parent
    assert durable.leftover_of(new.name) == INSTALLED.name
    assert host.stat(new) == ("file", 0o755, 0, 0) and host.read(new) == NEW
    assert host.read(INSTALLED) == OLD
    # Flushed: whatever a reboot finds at its name is whole.
    assert {found.read(new) for found in host.reboots()} <= {None, NEW}
    (call,) = calls
    assert call.argv == ("/usr/bin/python3", "-IS", str(new), "self-test", "1")
    assert (call.limit, call.locks, call.env) == (60, (), (("LANG", "C"),))


def test_what_every_program_is_given_is_left_out_of_the_trials_environment():
    # syscalls.environment_for refuses a call that names one of these.
    assert set(selfupdate.FIXED) == set(BASE_ENVIRONMENT)


def test_a_new_updater_with_one_byte_changed_is_not_run():
    host = world(b"PK nEw")
    said = refused(host, None)
    assert "its sha256 is " + hashlib.sha256(b"PK nEw").hexdigest() in said
    assert target()["sha256"] in said


class Tampering(durable.Durable):
    """A store after whose ``write_beside`` something happens to the file
    (``after``, given the host and its name)."""

    def write_beside(self, *given, **named):
        new = super().write_beside(*given, **named)
        self.after(self.fs, new)
        return new


def node(host, path):
    """The fake's own node at ``path``."""
    return host._lookup(path)


def linked(host, new):
    """Put a link at the new file's name."""
    host.fs_unlink(new)
    host.plant_link(new, str(SOURCE))


@pytest.mark.parametrize(
    ("after", "why"),
    [
        (lambda host, new: host.plant(new, b"PK nEw", mode=0o755), "its sha256 is"),
        (lambda host, new: setattr(node(host, new), "uid", 7), "belongs to user 7"),
        (
            lambda host, new: setattr(node(host, new), "mode", 0o775),
            "is writable by others than root (mode 0775)",
        ),
        (
            lambda host, new: host.fs_link(new, PurePosixPath("/usr/local/x")),
            "has another name too",
        ),
        (linked, "is a link, which is never followed"),
    ],
    ids=["content", "owner", "mode", "second-name", "link"],
)
def test_the_file_written_is_what_is_checked(after, why):
    # Not the source, whose content was right all along.
    host = world()
    store = Tampering(host, host.token, host.clock)
    store.after = after
    with pytest.raises(selfupdate.Failed) as failed:
        prove(host, None, store=store)
    assert why in str(failed.value)
    assert str(failed.value).endswith(" Nothing was replaced.")
    assert host.read(INSTALLED) == OLD
    # A link at its name is no file of ours, and is left as it is.
    left = [name for name in host.names(INSTALLED.parent) if name != INSTALLED.name]
    assert len(left) == (after is linked)


def test_a_directory_others_may_write_refuses_the_new_updater():
    host = world()
    host.plant_dir(INSTALLED.parent).mode = 0o775
    assert "/usr/local/sbin is writable by others" in refused(host, None)


@pytest.mark.parametrize(
    ("source", "why"), [(None, "No such file"), (b"x" * 9, "holds more than 8")]
)
def test_a_new_updater_that_cannot_be_read_is_refused(monkeypatch, source, why):
    monkeypatch.setattr(selfupdate, "LIMIT", 8)
    host = world(source or b"")
    if source is None:
        host.fs_unlink(SOURCE)
    assert why in refused(host, None)


@pytest.mark.parametrize(
    ("outcome", "why"),
    [
        # The last line, where the reason is, however long the rest.
        (
            {"status": 1, "output": b"Traceback\n" + b"  x\n" * 99 + b"KeyError: 7\n"},
            "it exited with status 1: KeyError: 7.",
        ),
        ({"status": 1, "output": b"a\nb" + b" c" * 150}, "b" + " c" * 99 + " ... (301"),
        ({"status": 64, "output": b""}, "it exited with status 64."),
        ({"timed_out": True, "status": -15}, "did not finish within its limit"),
        ({"overflowed": True, "status": -15}, "more output than its limit"),
        ({"raises": OSError(errno.ENOENT, "No such file")}, "could not be tried"),
        ({"raises": Unwatched("it")}, "it was stopped"),
        # A product's check of every call that does not know this one.
        ({"raises": LookupError("only curl")}, "could not be tried: only curl."),
    ],
)
def test_a_self_test_that_fails_replaces_nothing(outcome, why):
    assert why in refused(world(), saying(**outcome))


@pytest.mark.parametrize(("on_term", "most"), [(True, 60), (False, 70)])
def test_a_self_test_that_hangs_is_stopped_at_its_minute(on_term, most):
    fake, said = Fake(), []
    fake.program(Process(on_term=on_term))
    supervisor = Supervisor(fake, said.append, held=())
    supervisor.prepare()
    start = fake.clock
    why = refused(world(), lambda call: Result(supervisor.run(call), b""))
    assert "it did not finish within its limit" in why
    assert fake.clock - start == most
    # What the supervisor logs of every stop: the limit and the time.
    assert "the new updater's self-test" in said[0] and "60" in said[0]


LINE = json.dumps(ANSWER).encode()


@pytest.mark.parametrize(
    ("output", "why"),
    [
        (b"", "it is not one line"),
        (LINE, "it is not one line"),
        (b"a warning\n" + LINE + b"\n", "it is not one line: a warning"),
        (LINE + b"\nbye\n", "it is not one line"),
        (LINE + b"\n\n", "it is not one line"),
        (b"x " + LINE + b"\n", "it is not whole JSON"),
        (LINE + b" x\n", "it is not whole JSON"),
        (b"\xff\n", "it is not UTF-8 text"),
        (b"[]\n", "it is not a JSON object"),
    ],
)
def test_anything_but_the_one_line_is_no_answer(output, why):
    assert why in refused(world(), saying(output))


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"self_test": 2}, "its form's number is not 1"),
        ({"self_test": True}, "its form's number is not 1"),
        ({"release": None}, "it names no release"),
        ({"release": RUNNING.tag}, f"it is {RUNNING.tag}, not {TARGET.tag}"),
        ({"handoffs": 1}, "its hand-off numbers are not a list"),
        ({"handoffs": [True]}, "its hand-off numbers are not a list"),
        ({"handoffs": [2, 3]}, "does not accept this one's hand-off number, 1."),
        ({"handoffs": []}, "does not accept this one's hand-off number, 1."),
        ({"cosign_pinned": "no"}, "does not say whether cosign is its pin"),
    ],
)
def test_an_answer_that_does_not_fit_replaces_nothing(change, why):
    output = json.dumps(ANSWER | change).encode() + b"\n"
    assert why in refused(world(), saying(output))


def test_a_later_updater_may_accept_more_numbers_and_say_more():
    more = ANSWER | {"handoffs": [1, 2], "cosign_pinned": False, "also": "this"}
    output = json.dumps(more).encode() + b"\n"
    assert prove(world(), saying(output))[1] is False


def test_an_interrupt_removes_the_new_file_and_goes_on():
    host = world()
    with pytest.raises(Interrupted):
        prove(host, saying(raises=Interrupted(signal.SIGTERM)))
    whole(host)


def test_a_self_test_that_cannot_be_stopped_removes_the_new_file_and_goes_on():
    # The run then ends with the supervisor's own status (R-PROC-19).
    host = world()
    with pytest.raises(Unfinished):
        prove(host, saying(raises=Unfinished("it")))
    whole(host)


# Putting it in place, and back.


def ready(previous=OLDER):
    """A host with a new updater proved, and its store and name."""
    host = world()
    if previous is not None:
        host.plant(PREVIOUS, previous, mode=0o755)
    store = host.durable()
    return host, store, prove(host, saying())[0]


def swap(store, new, running=INSTALLED, check=lambda: None):
    """``selfupdate.swap``, with no signal counted unless ``check`` says."""
    selfupdate.swap(store, INSTALLED, new, running, check)


def test_a_swap_keeps_the_running_updater_as_a_copy():
    host, store, new = ready()
    swap(store, new)
    assert selfupdate.previous_of(INSTALLED) == PREVIOUS
    assert (host.read(INSTALLED), host.read(PREVIOUS)) == (NEW, OLD)
    assert host.names(INSTALLED.parent) == sorted([INSTALLED.name, PREVIOUS.name])
    for path in (INSTALLED, PREVIOUS):
        assert host.stat(path) == ("file", 0o755, 0, 0)
        # Never a second name, which the start check refuses.
        assert host.fs_lstat(path).st_nlink == 1
    # All of it flushed, so a power cut now undoes nothing.
    (after,) = host.reboots()
    assert (after.read(INSTALLED), after.read(PREVIOUS)) == (NEW, OLD)


def test_a_swap_run_from_the_previous_copy_leaves_that_copy():
    host, store, new = ready()
    before = node(host, PREVIOUS)
    swap(store, new, PREVIOUS)
    assert host.read(INSTALLED) == NEW and host.read(PREVIOUS) == OLDER
    assert node(host, PREVIOUS) is before


@pytest.mark.parametrize(
    ("running", "previous"),
    [(PREVIOUS, OLDER), (INSTALLED, OLD)],
    ids=["from-the-previous-copy", "from-the-installed-one"],
)
def test_a_signal_counted_before_the_rename_stops_the_swap(running, previous):
    host, _, new = ready()
    fake = Fake()
    supervisor = Supervisor(fake, None, held=())
    supervisor.prepare()
    real = host.fs_flush

    def flush(path):
        # The copy's last step, after every read of the running updater.
        real(path)
        fake.handler(signal.SIGTERM)

    if running == PREVIOUS:
        fake.handler(signal.SIGTERM)
    else:
        host.fs_flush = flush
    with pytest.raises(Interrupted):
        swap(host.durable(supervisor.check), new, running, supervisor.check)
    assert (host.read(INSTALLED), host.read(PREVIOUS)) == (OLD, previous)
    assert host.names(INSTALLED.parent) == sorted([INSTALLED.name, PREVIOUS.name])


def test_the_previous_copy_is_put_back_and_kept():
    host, store, new = ready()
    swap(store, new)
    selfupdate.put_back(store, INSTALLED)
    (after,) = host.reboots()
    assert (after.read(INSTALLED), after.read(PREVIOUS)) == (OLD, OLD)
    assert host.stat(INSTALLED) == ("file", 0o755, 0, 0)
    assert host.fs_lstat(INSTALLED).st_nlink == 1


def failing(host, step, **match):
    """Make the fake fail the ``step`` named by an operation and the path
    it ends with, the first time it is reached from now."""
    real = host._operation

    def operation(name, *given):
        if name == step and all(
            str(given[at]).endswith(end) for at, end in match["ends"].items()
        ):
            host._operation = real
            real(name, *given)
            raise OSError(errno.EIO, "Input/output error")
        real(name, *given)

    host._operation = operation


@pytest.mark.parametrize(
    ("step", "ends", "words", "left", "swapped"),
    [
        ("fs_rename", {1: ".previous"}, "could not be kept at", (OLD, OLDER), False),
        (
            "fs_rename",
            {1: "example-update"},
            "could not be put at",
            (OLD, OLD),
            False,
        ),
        ("fs_flush", {0: "sbin"}, "could not be kept at", (OLD, OLD), False),
    ],
    ids=["copy", "rename", "copy-flush"],
)
def test_a_failed_swap_says_what_it_replaced(step, ends, words, left, swapped):
    host, store, new = ready()
    failing(host, step, ends=ends)
    with pytest.raises(selfupdate.Failed) as failed:
        swap(store, new)
    assert words in str(failed.value) and "Input/output error" in str(failed.value)
    assert f"{INSTALLED} was not replaced" in str(failed.value)
    assert failed.value.swapped is swapped
    assert (host.read(INSTALLED), host.read(PREVIOUS)) == left
    assert host.names(INSTALLED.parent) == sorted([INSTALLED.name, PREVIOUS.name])


def test_a_swap_not_flushed_says_the_new_updater_is_in_place():
    # Run from the previous copy, the one flush is the rename's own.
    host, store, new = ready()
    failing(host, "fs_flush", ends={0: "sbin"})
    with pytest.raises(selfupdate.Failed) as failed:
        swap(store, new, PREVIOUS)
    assert failed.value.swapped
    assert f"{INSTALLED} is now the new updater" in str(failed.value)
    assert host.read(INSTALLED) == NEW


def test_a_running_updater_others_could_change_is_not_kept():
    host, store, new = ready(previous=None)
    node(host, INSTALLED).mode = 0o775
    with pytest.raises(selfupdate.Failed, match="is writable by others than root"):
        swap(store, new)
    whole(host)


@pytest.mark.parametrize(
    ("prepare", "words"),
    [
        (lambda host: host.fs_unlink(PREVIOUS), "does not exist"),
        (lambda host: setattr(node(host, PREVIOUS), "uid", 7), "belongs to user 7"),
        (
            lambda host: failing(host, "fs_rename", ends={1: "example-update"}),
            "Input/output error",
        ),
        # The content's own flush, before the rename.
        (lambda host: failing(host, "fs_fsync", ends={}), "Input/output error"),
    ],
)
def test_a_previous_copy_not_put_back_leaves_the_new_updater(prepare, words):
    host, store, new = ready()
    swap(store, new)
    prepare(host)
    with pytest.raises(selfupdate.Failed) as failed:
        selfupdate.put_back(store, INSTALLED)
    assert words in str(failed.value) and failed.value.swapped
    assert str(failed.value).endswith(f"{INSTALLED} is still the new updater.")
    assert host.read(INSTALLED) == NEW


def test_a_previous_copy_not_flushed_back_is_said():
    host, store, new = ready()
    swap(store, new)
    failing(host, "fs_flush", ends={0: "sbin"})
    with pytest.raises(selfupdate.Failed, match="a power cut could undo") as failed:
        selfupdate.put_back(store, INSTALLED)
    assert str(failed.value).startswith(f"{PREVIOUS} was put back at {INSTALLED}, but")
    assert not failed.value.swapped and host.read(INSTALLED) == OLD


def swept(host):
    """Sweep the updater's directory of its two names' leftovers, as the
    next self-update or ``--install-self`` does (``sweep``, R-DUR-26);
    return the names left, having checked that it removed each."""
    leftovers = [
        name
        for name in host.names(INSTALLED.parent)
        if durable.leftover_of(name) in (INSTALLED.name, PREVIOUS.name)
    ]
    assert selfupdate.sweep(host.durable(), INSTALLED) == leftovers
    return host.names(INSTALLED.parent)


def test_a_sweep_removes_only_the_two_names_leftovers():
    host = world()
    beside = INSTALLED.parent
    host.plant(beside / f".{INSTALLED.name}.{'1' * 16}.tmp", b"x")
    host.plant(beside / f".{PREVIOUS.name}.{'2' * 16}.tmp", b"x")
    host.plant(beside / f".other.{'3' * 16}.tmp", b"x")
    host.plant(beside / "notes", b"x")
    removed = selfupdate.sweep(host.durable(), INSTALLED)
    assert len(removed) == 2
    assert sorted(host.names(beside)) == sorted(
        [INSTALLED.name, f".other.{'3' * 16}.tmp", "notes"]
    )


def everything(host):
    """Prove, swap and put back, in order."""
    store = host.durable()
    new, _ = prove(host, saying(), store=store)
    swap(store, new)
    selfupdate.put_back(store, INSTALLED)


def test_a_stop_at_any_point_leaves_a_whole_updater_and_only_leftovers():
    host = world()
    first = len(host.operations)
    everything(host)
    steps = len(host.operations) - first
    assert steps > 30
    seen = set()
    for cut in range(steps):
        host = world()
        host.cut_at = len(host.operations) + cut
        with pytest.raises(PowerCut):
            everything(host)
        # A kill, and each state a power cut could leave.
        for found in [host.killed(), *host.reboots()]:
            names = swept(found)
            assert found.read(INSTALLED) in (OLD, NEW)
            assert found.stat(INSTALLED) == ("file", 0o755, 0, 0)
            assert found.read(PREVIOUS) in (None, OLD)
            assert set(names) <= {INSTALLED.name, PREVIOUS.name}
            seen.add((found.read(INSTALLED), found.read(PREVIOUS)))
    assert seen == {(OLD, None), (OLD, OLD), (NEW, OLD)}


# The self-test mode, through the shared entry point.


@pytest.fixture
def machine(monkeypatch):
    """The fake product's host with cosign, its files, and the entry
    point's first act and real machine replaced."""
    found = Machine(world())

    def machine_of(check, held):
        found.supervisor = Supervisor(found.fake, None, held=held)
        return found.host, found.supervisor

    monkeypatch.setattr(updater.entry, "start", lambda: None)
    monkeypatch.setattr(updater.entry, "machine", machine_of)
    return found


def parts(machine, **changed):
    """The fake product's updater's parts, with its cosign."""
    made = updater.Parts(
        machine.product.module(),
        machine.releases,
        {"release": TARGET.tag},
        lambda call: None,
        pinned=PINNED,
        pin=lambda machine: PIN,
    )
    return dataclasses.replace(made, **changed)


def self_tested(machine, capsys, *arguments, **changed):
    """Run the self-test mode; return its status, output and errors."""
    arguments = ["self-test", *(arguments or ("1",))]
    status = updater.main(parts(machine, **changed), arguments, LAUNCHER)
    said = capsys.readouterr()
    return status, said.out, said.err


def test_the_self_test_says_its_one_line_and_writes_nothing(machine, capsys):
    store = machine.host.durable()
    statefiles.write_changing(
        store, FILES, statefiles.changing_record("r", RUNNING, TARGET, "now")
    )
    before, first = machine.host.snapshot(), len(machine.host.operations)
    status, out, err = self_tested(machine, capsys)
    assert (status, err) == (0, "")
    assert out == json.dumps(ANSWER) + "\n"
    assert selfupdate.read_line(out.encode()) == ANSWER
    # Nothing on the disk changed, nor was written and put back; and no
    # call went through the host, which keeps its output in /run.
    assert machine.host.snapshot() == before
    assert set(machine.host.operation_names()[first:]) <= READS
    assert machine.host.calls == [] and not machine.host._handles
    starts = [event for event in machine.fake.events if event[0] == "spawn"]
    assert starts == [("spawn", (str(EXAMPLE.cosign), "version"))]


def test_another_cosign_than_its_pin_is_no_failure(machine, capsys):
    other = ("amd64", "d" * 64)
    status, out, _ = self_tested(machine, capsys, pin=lambda machine: other)
    assert status == 0 and json.loads(out)["cosign_pinned"] is False


def no_pin(machine):
    """A pin of a machine the updater has none for."""
    raise cosign.Refused(f"no cosign for {machine}")


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"pinned": None}, "pins no cosign"),
        ({"pin": None}, "pins no cosign"),
        ({"pin": no_pin}, "no cosign for x86_64"),
        ({"pin": lambda machine: ("amd64", "D" * 64)}, "is not a version and a sha"),
        (
            {"pinned": dataclasses.replace(PINNED, version="3.1")},
            "is not a version and a sha256",
        ),
        # Well formed only as a whole.
        ({"pin": lambda machine: ("amd64", "d" * 65)}, "is not a version and a sha"),
        (
            {"pinned": dataclasses.replace(PINNED, version="v3.1.6junk")},
            "is not a version and a sha256",
        ),
    ],
)
def test_a_pin_not_well_formed_fails_the_self_test(machine, capsys, changed, why):
    status, out, err = self_tested(machine, capsys, **changed)
    assert (status, out) == (1, "")
    assert err.startswith("The updater's self-test failed: ") and why in err


@pytest.mark.parametrize(
    ("process", "why"),
    [
        (Process(1, status=2), "does not start: it exited with status 2"),
        # Said as it is stopped, and in the last line, which the one that
        # asks shows.
        (Process(), "did not finish within its limit (20.0 s); stopping it after 20"),
        (Process(), "did not finish within its limit (20 s; stopped after 20.0 s).\n"),
    ],
)
def test_a_cosign_that_does_not_start_fails_the_self_test(
    machine, capsys, process, why
):
    machine.fake.program(process)
    status, out, err = self_tested(machine, capsys)
    assert (status, out) == (1, "") and why in err
    assert machine.fake.clock < 1000 + 60
    assert not machine.host._handles


def test_the_products_check_sees_the_self_tests_call_before_it_starts(machine):
    # It goes to the supervisor directly, not through the host's run,
    # which would make the check itself.
    def check(call):
        raise ValueError(f"{call.what} is refused")

    machine.host.call_check = check
    with pytest.raises(ValueError, match="cosign version is refused"):
        updater.main(parts(machine), ["self-test", "1"], LAUNCHER)
    assert not [event for event in machine.fake.events if event[0] == "spawn"]
    assert not machine.host._handles


def test_a_cosign_others_could_change_is_not_started(machine, capsys):
    node(machine.host, EXAMPLE.cosign).mode = 0o775
    status, out, err = self_tested(machine, capsys)
    assert (status, out) == (1, "") and "others may write it" in err
    assert not [event for event in machine.fake.events if event[0] == "spawn"]


@pytest.mark.parametrize("name", ["state", "changing", "handoff"])
def test_a_damaged_state_file_fails_the_self_test(machine, capsys, name):
    path = getattr(FILES, name)
    machine.host.plant(path, b"{}\n")
    status, out, err = self_tested(machine, capsys)
    assert (status, out) == (1, "") and f"{path} cannot be used: " in err
    assert machine.host.read(path) == b"{}\n"


def test_a_missing_state_file_fails_the_self_test(machine, capsys):
    machine.host.fs_unlink(FILES.state)
    status, _, err = self_tested(machine, capsys)
    assert status == 1 and err.endswith(f"{FILES.state} is missing.\n")


@pytest.mark.parametrize("data", [None, b"{", b'{"format": 1}\n'])
def test_the_self_test_reads_the_policy_file_whatever_it_holds(machine, capsys, data):
    # HT-R-049, #3574: read as a run reads it, which a damaged or missing
    # file does not fail (a run uses its copy or the default), and with
    # nothing written.
    where = policy.place("example")
    machine.host.plant_dir(where.path.parent)
    if data is not None:
        machine.host.plant(where.path, data, mode=0o644)
    before = machine.host.snapshot()
    status, out, err = self_tested(machine, capsys, policy=where)
    assert (status, err) == (0, "") and json.loads(out) == ANSWER
    assert machine.host.snapshot() == before


def test_a_policy_reader_that_breaks_fails_the_self_test(machine, capsys, monkeypatch):
    def broken(*arguments):
        raise KeyError("window")

    monkeypatch.setattr(policy, "read", broken)
    where = policy.place("example")
    status, out, err = self_tested(machine, capsys, policy=where)
    assert (status, out) == (1, "")
    assert err == (
        f"The updater's self-test failed: {where.path} could not be read ('window').\n"
    )


def test_an_interrupted_self_test_says_no_line(machine, capsys):
    machine.fake.signals_at = [(machine.fake.clock + 0.5, signal.SIGTERM)]
    machine.fake.program(Process())
    status, out, _ = self_tested(machine, capsys)
    assert (status, out) == (128 + signal.SIGTERM, "")


def test_a_signal_ends_the_read_of_cosign_at_once(machine, capsys):
    # The real one is far over a hundred megabytes.
    host = machine.host
    real = host.fs_open_read

    def opened(path):
        if path == EXAMPLE.cosign:
            machine.fake.handler(signal.SIGTERM)
        return real(path)

    host.fs_open_read = opened
    status, out, _ = self_tested(machine, capsys)
    assert (status, out) == (128 + signal.SIGTERM, "")
    at = host.operations.index(("fs_open_read", EXAMPLE.cosign))
    assert host.operation_names()[at:].count("fs_read") == 1


def test_a_signal_after_cosign_ended_is_in_the_status(machine, capsys, monkeypatch):
    real = selfupdate.line

    def line(*given):
        machine.fake.handler(signal.SIGTERM)
        return real(*given)

    monkeypatch.setattr(selfupdate, "line", line)
    assert self_tested(machine, capsys)[0] == 128 + signal.SIGTERM


@pytest.mark.parametrize("arguments", [("2",), ("1", "1"), ("--now",)])
def test_another_form_is_a_usage_mistake(machine, capsys, arguments):
    before = machine.host.snapshot()
    status, out, err = self_tested(machine, capsys, *arguments)
    assert (status, out) == (updater.USAGE_STATUS, "")
    assert err == (
        "parishkit-example-update self-test is for an updater's own use, and "
        "answers only in form 1.\n"
    )
    assert machine.host.snapshot() == before and not machine.fake.events


def test_the_usage_does_not_show_the_self_test(machine, capsys):
    updater.main(parts(machine), ["--help"], LAUNCHER)
    assert "self-test" not in capsys.readouterr().out


# Both sides, with real zipapps made by the build tool.

SHARED = Path(build.__file__).parent
ENTRY = "parishkit.example.host.update"
# The example's entry point, in the zipapp: the world gives it its fake
# machine, in place of the real one the shared entry would build.
TOOL = """
import sys

import selfupdate_test_world as world

from parishkit.hosttools import entry, updater


def main(release):
    entry.start = lambda: None
    entry.machine = world.machine
    made = updater.Parts(*world.parts("example-v" + release), **world.cosign)
    return updater.main(made, sys.argv[1:], ())
"""


def zipapp(tmp_path, release="1.1.0", tool=TOOL):
    """A real zipapp of the shared updater for the example product, with
    ``tool`` as its entry module's source."""
    source = tmp_path / "tree"
    left_out = {"__init__", *build.NEVER}
    names = [p.stem for p in sorted(SHARED.glob("*.py")) if p.stem not in left_out]
    files = {
        "parishkit/__init__.py": "",
        "parishkit/example/__init__.py": "",
        "parishkit/example/host/__init__.py": "",
        "parishkit/example/host/update.py": tool,
    }
    for name in ("__init__", "runtime", *names):
        files[f"parishkit/hosttools/{name}.py"] = (SHARED / f"{name}.py").read_text()
    for name, text in files.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(text)
    made = build.Tool(
        "parishkit-example-update",
        (*(f"parishkit.hosttools.{name}" for name in names), ENTRY),
        ENTRY,
        platform=("Examplix 9", "On Examplix, install them."),
    )
    return build.zipapp(made, release, source, 1_796_385_600)


@contextlib.contextmanager
def importing_from(path):
    """Have this process import ``parishkit`` afresh, from the zipapp at
    ``path`` alone, as Python does when it runs one."""
    ours = {
        name: module
        for name, module in sys.modules.items()
        if name.split(".")[0] == "parishkit"
    }
    before = list(sys.path)
    for name in ours:
        del sys.modules[name]
    sys.path.insert(0, str(path))
    try:
        yield
    finally:
        sys.path[:] = before
        for name in [n for n in sys.modules if n.split(".")[0] == "parishkit"]:
            del sys.modules[name]
        sys.modules.update(ours)
        importlib.invalidate_caches()


class Running:
    """Runs the new updater's self-test call in this process: the bytes at
    the path the call names, their own ``__main__`` (``runtime``'s source
    and the stamped call) with its platform checks left out, over
    ``machine``'s host and fakes. What it writes to standard output and
    error is its output, and a traceback its failure, as a process's
    are."""

    def __init__(self, machine, tmp_path, monkeypatch):
        self.machine, self.tmp_path = machine, tmp_path
        self.monkeypatch = monkeypatch
        self.ran = []
        world = types.ModuleType("selfupdate_test_world")
        world.machine = lambda check, held: (
            machine.host,
            Supervisor(machine.fake, None, held=held),
        )
        module = machine.product.module()
        world.parts = lambda tag: (module, None, {"release": tag}, lambda call: None)
        world.cosign = {"pinned": PINNED, "pin": lambda machine: PIN}
        monkeypatch.setitem(sys.modules, "selfupdate_test_world", world)

    def __call__(self, call):
        data = self.machine.host.read(PurePosixPath(call.argv[2]))
        path = self.tmp_path / f"run-{len(self.ran)}.pyz"
        path.write_bytes(data)
        output, status = io.StringIO(), 0
        with (
            self.monkeypatch.context() as patch,
            importing_from(path),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            patch.setattr(sys, "argv", list(call.argv[2:]))
            patch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)
            try:
                self.main(path)
            except SystemExit as stopped:
                status = stopped.code
            except Exception:
                traceback.print_exc()
                status = 1
        self.ran.append(output.getvalue())
        return ended(Outcome(status, output.getvalue().encode()), call)

    def main(self, path):
        """Run the zipapp's ``__main__``, its platform checks left out."""
        source = importlib.import_module("zipfile").ZipFile(path).read("__main__.py")
        defined, stamped = ast.parse(source), ast.parse(source)
        defined.body, stamped.body = defined.body[:-1], stamped.body[-1:]
        names = {"__name__": "__main__"}
        exec(compile(defined, str(path), "exec"), names)  # noqa: S102
        names["refusal"] = lambda needed, platform: None
        exec(compile(stamped, str(path), "exec"), names)  # noqa: S102


def built(tmp_path, monkeypatch, data):
    """A machine whose new image holds the zipapp ``data``, and what runs
    its self-test."""
    machine = Machine(world(data))
    return machine.host, Running(machine, tmp_path, monkeypatch)


def test_a_real_zipapp_proves_itself_and_is_put_in_place(tmp_path, monkeypatch):
    data = zipapp(tmp_path)
    host, run = built(tmp_path, monkeypatch, data)
    modules = {n: m for n, m in sys.modules.items() if n.startswith("parishkit")}
    before = host.read(FILES.state)
    new, pinned = prove(host, run, data=data)
    assert run.ran == [json.dumps(ANSWER) + "\n"] and pinned is True
    assert host.read(FILES.state) == before
    swap(host.durable(), new)
    assert host.read(INSTALLED) == data and host.read(PREVIOUS) == OLD
    # It ran from the zipapp's own modules, and this process has its own
    # back.
    assert all(sys.modules[name] is module for name, module in modules.items())


def test_a_real_zipapp_of_another_release_is_refused(tmp_path, monkeypatch):
    data = zipapp(tmp_path, release="1.0.0")
    host, run = built(tmp_path, monkeypatch, data)
    said = refused(host, run, data=data)
    assert "The new updater says it is example-v1.0.0, not example-v1.1.0." in said


def test_a_real_zipapp_that_fails_an_import_is_refused(tmp_path, monkeypatch):
    data = zipapp(tmp_path, tool="import parishkit.hosttools.absent\n" + TOOL)
    host, run = built(tmp_path, monkeypatch, data)
    said = refused(host, run, data=data)
    assert "failed its self-test: it exited with status 1" in said
    assert "No module named 'parishkit.hosttools.absent'" in said


def test_a_real_zipapp_that_speaks_first_is_refused(tmp_path, monkeypatch):
    data = zipapp(tmp_path, tool="print('hello')\n" + TOOL)
    host, run = built(tmp_path, monkeypatch, data)
    assert "it is not one line: hello" in refused(host, run, data=data)


# Whether to update itself first, and the units (HT-R-048, #3584).
OURS = {"release": "example-v1.1.0", "sha256": hashlib.sha256(OLD).hexdigest()}


def chosen(target, asked=None):
    """``selfupdate.chosen`` for the updater ``OURS``, noting in ``asked``
    each time its sha256 is asked for."""

    def own():
        if asked is not None:
            asked.append(True)
        return OURS["sha256"]

    return selfupdate.chosen(OURS["release"], target, own)


def at(tag, data=NEW, handoffs=(1,), **record):
    """``offering``, as the release ``tag``, its updater taking the hand-off
    numbers ``handoffs``."""
    found = offering(data, **record)
    if found.record.updater is not None:
        found.record.updater["handoffs"] = list(handoffs)
    return dataclasses.replace(found, tag=tag)


def test_a_newer_target_offers_its_updater():
    target = at("example-v1.4.0")
    assert chosen(target) == target.record.updater


@pytest.mark.parametrize(
    "target",
    [
        TARGET,
        at("example-v1.0.9"),
        at("example-v1.1.0", OLD),
        at("example-v1.1.0", updater=None),
    ],
)
def test_no_newer_updater_is_offered_by_an_older_or_the_same_release(target):
    # Never older; the same release of the same updater: this one runs it.
    # Its own sha256 is read only to compare it with its own release's.
    asked = []
    assert chosen(target, asked) is None
    same = target.tag == OURS["release"] and selfupdate.offered(target) is not None
    assert asked == ([True] if same else [])


@pytest.mark.parametrize(
    ("target", "words"),
    [
        (at("example-v1.4.0", updater=None), "names no updater to update itself to"),
        (at("example-v1.4.0", handoffs=(2,)), "does not accept this one's hand-off"),
        (at("example-v1.1.0"), "names another updater of this release"),
        (at("example-v1.x"), "cannot be compared"),
    ],
)
def test_an_updater_that_may_not_be_the_next_is_refused(target, words):
    with pytest.raises(selfupdate.Failed, match=words) as failed:
        chosen(target)
    assert str(failed.value).endswith(selfupdate.NOTHING)


def test_the_exec_names_the_installed_updater_and_the_three_locks():
    assert selfupdate.handoff_argv(LAUNCHER, INSTALLED, "r-1", [3, 7, 9]) == (
        *LAUNCHER,
        str(INSTALLED),
        "handoff",
        "r-1",
        "--locks",
        "3,7,9",
    )


def test_an_updaters_identity_is_its_files_sha256():
    host = world()
    found = selfupdate.identity(host.durable(), "example-v1.1.0", INSTALLED)
    assert found == OURS


@pytest.mark.parametrize(
    ("argv", "ok"),
    [
        (
            (
                *LAUNCHER,
                f"{INSTALLED.parent}/.{INSTALLED.name}.new-ab12",
                "self-test",
                "1",
            ),
            None,
        ),
        ((*LAUNCHER, str(INSTALLED), "self-test", "1"), False),
        ((*LAUNCHER, f"/tmp/.{INSTALLED.name}.new-ab12", "self-test", "1"), False),
        ((*LAUNCHER, f"{INSTALLED.parent}/.other.new-ab12", "self-test", "1"), False),
        (("/usr/bin/python3", "-I", f"{INSTALLED.parent}/x", "self-test", "1"), False),
    ],
)
def test_the_self_test_is_known_by_its_whole_form(argv, ok):
    if ok is None:
        # What ``prove`` really runs: a leftover name of the installed one.
        host, calls = world(), []
        prove(host, saying(calls=calls))
        argv = calls[0].argv
        ok = True
    assert selfupdate.is_trial(argv, LAUNCHER, INSTALLED) is ok
    assert not selfupdate.is_trial((*argv, "more"), LAUNCHER, INSTALLED)


def test_install_puts_the_updater_that_runs_in_place_keeping_the_old():
    host = world()
    store = host.durable()
    sha256 = hashlib.sha256(NEW).hexdigest()
    selfupdate.install(store, INSTALLED, SOURCE, sha256, lambda: None)
    assert (host.read(INSTALLED), host.read(PREVIOUS)) == (NEW, OLD)
    assert host.stat(INSTALLED) == ("file", 0o755, 0, 0)


def test_install_on_a_server_with_no_updater_keeps_nothing():
    host = world()
    store = host.durable()
    store.remove(INSTALLED)
    sha256 = hashlib.sha256(NEW).hexdigest()
    selfupdate.install(store, INSTALLED, SOURCE, sha256, lambda: None)
    assert host.read(INSTALLED) == NEW
    assert host.names(INSTALLED.parent) == [INSTALLED.name]


def test_install_that_cannot_put_the_updater_in_place_leaves_no_new_file(
    monkeypatch,
):
    host = world()
    store = host.durable()
    store.remove(INSTALLED)

    def refused(new, installed):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(store, "put_in_place", refused)
    sha256 = hashlib.sha256(NEW).hexdigest()
    with pytest.raises(selfupdate.Failed, match="could not be put at"):
        selfupdate.install(store, INSTALLED, SOURCE, sha256, lambda: None)
    assert host.names(INSTALLED.parent) == []


def stamped_zipapp(release, call=None):
    """A zipapp as the build makes one (entries stored as they are), but
    holding only ``__main__.py``: the one the build stamps ``release``
    into, or one whose stamped call's arguments are ``call``.

    Its entries carry a fixed time, as the build's do: ``writestr`` with a
    bare name would stamp the current time, so the bytes would change from
    one import to the next."""
    tool = build.Tool(
        "example-update", ("parishkit.hosttools.output",), "x", platform=("a", "b")
    )
    source = build.launcher(tool, release, b"x = 1\n")
    if call is not None:
        source = source[: source.index(selfupdate.STAMPED)] + selfupdate.STAMPED + call
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo("__main__.py"), source)
        archive.writestr(zipfile.ZipInfo("parishkit/__init__.py"), b"")
    return build.SHEBANG + buffer.getvalue()


# Named ids: the default ones would spell out each zipapp's bytes, and a
# node ID must be the same in every collection, or a CI baseline part's
# tests differ from its split's (quality_pytest, #2789).
@pytest.mark.parametrize(
    ("data", "found"),
    [
        (stamped_zipapp("1.62.0"), "1.62.0"),
        (stamped_zipapp("", call=b"'a', (), (), 'b', 1, ())\n"), None),
        (stamped_zipapp("", call=b"'a', (), (), 'b')\n"), None),
        (stamped_zipapp("", call=b"'a', (), (), 'b', '1.0.0' +\n"), None),
        (stamped_zipapp("", call=b"def (\n)\n"), None),
        (b"PK not a zip", None),
    ],
    ids=[
        "stamped",
        "release-not-text",
        "no-release",
        "call-unfinished",
        "not-python",
        "not-a-zip",
    ],
)
def test_the_release_stamped_in_a_zipapp_is_read_without_running_it(data, found):
    assert selfupdate.stamped(data) == found


def test_the_installed_updaters_release_is_known_by_its_sha256_first():
    host = world()
    store = host.durable()
    old = {"release": "example-v1.0.0", "sha256": hashlib.sha256(OLD).hexdigest()}
    own = {"release": "example-v2.0.0", "sha256": "0" * 64}
    assert selfupdate.installed_release(store, INSTALLED, own, [old]) == old["release"]
    with pytest.raises(selfupdate.Failed, match="cannot be told"):
        selfupdate.installed_release(store, INSTALLED, own, [])
    host.plant(INSTALLED, stamped_zipapp("1.5.0"), mode=0o755)
    assert selfupdate.installed_release(store, INSTALLED, own, [old]) == "1.5.0"
    store.remove(INSTALLED)
    assert selfupdate.installed_release(store, INSTALLED, own, [old]) is None


def test_install_refuses_bytes_its_record_does_not_name():
    host = world()
    with pytest.raises(selfupdate.Failed, match="is not the one its release names"):
        selfupdate.install(host.durable(), INSTALLED, SOURCE, "0" * 64, lambda: None)
    whole(host)


UNIT_DIR = PurePosixPath("/etc/systemd/system")
SERVICE = "[Service]\nTimeoutStopSec=900\nKillMode=mixed\n"
UNITS = {
    "parishkit-example-update.service": SERVICE,
    "parishkit-example-update.timer": "[Timer]\nOnCalendar=daily\n",
}


def test_only_units_that_differ_are_written():
    host = world()
    host.plant(
        UNIT_DIR / "parishkit-example-update.timer", b"[Timer]\nOnCalendar=daily\n"
    )
    store = host.durable()
    written = selfupdate.install_units(store, UNITS)
    assert written == ["parishkit-example-update.service"]
    service = UNIT_DIR / "parishkit-example-update.service"
    assert host.read(service) == UNITS["parishkit-example-update.service"].encode()
    assert host.stat(service) == ("file", 0o644, 0, 0)
    assert selfupdate.install_units(store, UNITS) == []


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("15min", 900),
        ("1h 15min", 4500),
        ("1min 30.5s", 90.5),
        ("500ms", 0.5),
        ("infinity", math.inf),
        ("0", 0),
        # systemd writes a month as "month" (``format_timespan``).
        ("1month 2w", 2629800 + 14 * 86400),
        ("1M", None),
        ("", None),
        ("soon", None),
        ("15 min", None),
        ("15min x", None),
    ],
)
def test_a_systemd_time_span_is_read_whole_or_not_at_all(text, seconds):
    assert selfupdate.span(text) == seconds


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ("TimeoutStopUSec=15min\nKillMode=mixed\n", None),
        ("TimeoutStopUSec=infinity\nKillMode=mixed\n", None),
        ("TimeoutStopUSec=14min 59s\nKillMode=mixed\n", "is shorter than 900 s"),
        ("TimeoutStopUSec=15min\nKillMode=process\n", "stops as process, not mixed"),
        ("KillMode=mixed\n", "(none) is shorter"),
        ("TimeoutStopUSec=15min\n", "stops as nothing, not mixed"),
        ("", "is shorter"),
    ],
)
def test_the_old_units_limits_are_compared_with_the_new_ones(answer, words):
    found = selfupdate.short_limits(UNITS, "example", answer)
    if words is None:
        assert found is None
    else:
        assert words in found


def test_the_units_calls_are_two_whole_ones():
    assert selfupdate.unit_calls("example") == {
        (
            "/usr/bin/systemctl",
            "show",
            "--property=TimeoutStopUSec",
            "--property=KillMode",
            "parishkit-example-update.service",
        ),
        ("/usr/bin/systemctl", "daemon-reload"),
    }
