"""A step's process and ``ctx`` (jobs spec, Child processes and Module API;
#2214 tasks 3.2 and 3.3), in this process against the made-up modules of
``fake_module.working``. What needs a real process is in
``test_jobs_worker_process.py``.
"""

import ast
import asyncio
import errno
import io
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import OperationalError, connection
from django.dispatch import Signal

import parishkit.sync
from parishkit.sync import runtime, worker
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import context, protocol, queue, traces
from parishkit.sync.jobs.context import Outbox, StepFailed, context_for
from parishkit.sync.jobs.datasets import Datasets
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import Kind, PreviewDocument, State, Step
from parishkit.sync.jobs.protocol import (
    Change,
    Counts,
    Heartbeat,
    Log,
    Progress,
    Reader,
    Result,
)
from parishkit.sync.modules import storage
from parishkit.sync.modules.models import ConfigRevision, ModuleState, StateEntry
from parishkit.sync.secrets import credentials, kinds, slots
from parishkit.sync.secrets.kinds import KINDS

from .fake_module import working
from .planned_jobs import NOW
from .revisions import plant_revision

SOURCE = Path(parishkit.sync.__file__).parent
ACTOR = "pat@example.org"
API_KEY = "ps-api-key-0123456789abcdef"
SYNC = JobKey("lists", "sync")
ZOE, YAN = "zoe@example.org", "yan@example.org"
CHOIR = {"id": "r1", "name": "choir", "members": [ZOE]}
USHERS = {"id": "r2", "name": "ushers", "members": []}

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def lists(settings, monkeypatch):
    """The lists module, on, with its key, and what its service holds."""
    settings.SYNC_MODULES = [f"{working.HERE}.LISTS"]
    ModuleState.objects.create(module="lists", enabled=True)
    bind("lists", "lists")
    upstream = {"choir": {YAN}, "ushers": set()}
    monkeypatch.setattr(working, "UPSTREAM", upstream)
    return upstream


def bind(owner, slot, value=API_KEY):
    """Fill a slot with an API key."""
    name, _ = credentials.save("api_key", {"key": value}, label=slot, actor=ACTOR)
    slots.bind(owner, slot, name, actor=ACTOR)


def configure(*lists, **settings):
    """Save the module's settings."""
    newest = ConfigRevision.objects.filter(module="lists").first()
    return plant_revision(
        module="lists",
        number=newest.number + 1 if newest else 1,
        actor=ACTOR,
        config_version=1,
        document={"report_to": "", "lists": list(lists), **settings},
        kind="save",
        collections=["lists"],
    )


def started():
    """A started step of the lists job."""
    queue.run_now(SYNC, ACTOR, NOW)
    return queue.start_next(NOW, 1)


def previewed(*lists, record="", **settings):
    """A started Preview step of edits that were not saved."""
    run = queue.add(Kind.PREVIEW, [SYNC], [SYNC], NOW, actor=ACTOR)
    document = {"report_to": "", "lists": list(lists), **settings}
    PreviewDocument.objects.create(
        run=run, module="lists", record=record, document=document
    )
    return queue.start_next(NOW, 1)


def run(step, term=None):
    """Run a step here: its exit status, events and result."""
    out, into = os.pipe()
    told = []
    try:
        status = worker.run(
            getattr(step, "pk", step), worker.Pipe(into), term or worker.Term()
        )
    finally:
        os.close(into)
        with os.fdopen(out, "rb") as pipe:
            data = pipe.read()
    reader = Reader(told.append)
    events = reader.feed(data)
    reader.close()
    assert told == []
    assert API_KEY.encode() not in data
    return status, events, reader.result


def kind(events, wanted):
    """The events of one kind."""
    return [event for event in events if isinstance(event, wanted)]


def test_a_module_that_is_off_gives_its_credentials_to_a_preview_alone():
    """Not to a step of any other run, however it came to start."""
    tried = previewed()
    queue.finish(tried, State.CANCELLED, NOW)
    real = started()
    ModuleState.objects.update(enabled=False)
    ctx, _ = ctx_of(real)
    with pytest.raises(StepFailed):
        ctx.credentials["lists"]
    queue.finish(real, State.CANCELLED, NOW)
    ctx, _ = ctx_of(previewed())
    assert ctx.credentials["lists"] == API_KEY


def ctx_of(step):
    """A step's context, and the events it sends."""
    events = []
    outbox = Outbox(lambda line: events.append(protocol.decode(line)))
    return context_for(step, outbox), events


# ---- A whole step ------------------------------------------------------------


def test_a_job_does_its_work(lists):
    """Everything but datasets, used as a real module would."""
    configure(CHOIR, USHERS)
    status, events, result = run(started())
    assert (status, result) == (0, Result("succeeded", "Updated 2 lists.", ""))
    assert lists == {"choir": {ZOE}, "ushers": set()}
    assert kind(events, Counts)[-1] == Counts(1, 1, 0, 1, 0)
    progress = kind(events, Progress)
    assert (progress[0].done, progress[-1].done, progress[-1].total) == (0, 2, 2)
    assert Log(20, "Lists updated", {"lists": 2}) in events
    assert storage.state.get("lists", "runs") == 1
    # Names of people are for a Preview's list alone.
    assert not kind(events, Change) and ZOE not in str(events)


def test_a_preview_changes_nothing(lists):
    """It lists what it would do, mail included, for the record it is of."""
    configure(CHOIR)
    storage.state.set("lists", "runs", 7)
    before = ConfigRevision.objects.count()
    edited = {**CHOIR, "members": [ZOE, YAN]}
    step = previewed(edited, USHERS, record="r1", report_to="office@example.org")
    status, events, result = run(step)
    assert (status, result.summary) == (0, "Updated 1 lists.")
    assert kind(events, Change) == [
        Change("Add to choir", ZOE, "Named in the settings"),
        Change("Send the email “Lists updated”", "office@example.org", ""),
    ]
    assert lists == {"choir": {YAN}, "ushers": set()}
    assert StateEntry.objects.get().value == 7
    assert ConfigRevision.objects.count() == before


def test_a_step_reads_the_revision_it_started_with():
    """Not one that was saved before its process got to read."""
    first = configure(CHOIR)
    step = started()
    configure(USHERS)
    ctx, _ = ctx_of(step)
    assert step.config_revision == first.number
    assert [each.name for each in ctx.config.lists] == ["choir"]
    assert (ctx.preview, ctx.preview_record) == (False, None)
    assert storage.current("lists")[0].number == first.number + 1


def test_a_preview_of_the_modules_own_settings_has_no_record():
    """``None``, not the empty text that is stored."""
    ctx, _ = ctx_of(previewed(CHOIR))
    assert (ctx.preview, ctx.preview_record) == (True, None)


# ---- How a step fails --------------------------------------------------------


def test_a_reason_the_job_gives():
    """``StepFailed``'s text is the reason, and it is no crash."""
    configure({**CHOIR, "name": "gone"})
    status, _, result = run(started())
    assert status == 1
    assert result == Result("failed", "", "The list with the id r1 doesn't exist.")


def database_error(code):
    """Django's error for one of SQLite's, as its wrapper raises it."""
    cause = sqlite3.OperationalError(ZOE)
    cause.sqlite_errorcode = code
    error = OperationalError(ZOE)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize(
    ("error", "words"),
    [
        (OSError(errno.ENOSPC, "No space"), "The server's disk is full."),
        (OSError(errno.EIO, "I/O error"), "Sync can't use its files on the server."),
        (database_error(sqlite3.SQLITE_FULL), "The server's disk is full."),
        (
            # An extended code, whose lowest byte is the plain one.
            database_error(sqlite3.SQLITE_BUSY_SNAPSHOT),
            "Sync's database was busy for too long.",
        ),
        (database_error(sqlite3.SQLITE_CORRUPT), "Sync can't use its database."),
        (OperationalError(ZOE), "Sync can't use its database."),
        (KeyError(ZOE), "Sync had a problem of its own, not in the job."),
    ],
)
def test_trouble_of_syncs_own_is_no_crash(monkeypatch, when, error, words):
    """Before the job's function or after it. The log gets the place."""

    def broken(*args):
        """Fail as Sync's own code would."""
        raise error

    if when == "before":
        monkeypatch.setattr(context, "context_for", broken)
    else:
        monkeypatch.setattr(Datasets, "publish", broken)
    status, _, result = run(started())
    assert (status, result.reason, result.crashed) == (1, words, False)
    assert result.where.startswith(f"{type(error).__name__}: ")
    assert "in perform" in result.where
    assert ZOE not in str(result)


def test_an_error_of_the_systems_in_the_job_itself_is_a_crash(monkeypatch):
    """As any other that the job didn't catch."""

    def broken(ctx):
        """Write to a full disk."""
        raise OSError(errno.ENOSPC, "No space")

    monkeypatch.setattr(working, "sync_lists", broken)
    assert run(started())[2].crashed


def test_a_group_of_reported_failures_is_one(monkeypatch):
    """As of a job's task group, also one in another, each reason once. One
    other exception in it makes it a crash."""
    gone, cut = StepFailed("It is gone."), StepFailed("It was cut.")
    groups = [
        BaseExceptionGroup(ZOE, [gone, BaseExceptionGroup(ZOE, [cut, gone])]),
        BaseExceptionGroup(ZOE, [gone, ValueError(ZOE)]),
    ]
    monkeypatch.setattr(
        working, "sync_lists", lambda ctx: (_ for _ in ()).throw(groups.pop(0))
    )
    step = started()
    first, second = run(step)[2], run(step)[2]
    assert (first.reason, first.crashed) == ("It is gone. It was cut.", False)
    assert second.crashed and second.where.startswith("BaseExceptionGroup: ")


class Unspeakable(Exception):
    """An exception that has no text to give."""

    def __str__(self):
        raise RuntimeError(ZOE)

    __repr__ = __str__


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError(ZOE),
        SystemExit(ZOE),
        MemoryError(ZOE),
        KeyboardInterrupt(ZOE),
        asyncio.CancelledError(ZOE),
        BaseExceptionGroup(ZOE, [KeyboardInterrupt(ZOE)]),
        Unspeakable(),
    ],
    ids=lambda error: type(error).__name__,
)
def test_any_other_exception_shows_only_its_type(monkeypatch, capfd, error):
    """In the log, and plain words on the page. Whatever it is, the step has a
    result. Its text could hold anything: a name here. The result says where in
    Sync's code it came from."""

    def broken(ctx):
        """A job with a mistake in it."""
        raise error

    monkeypatch.setattr(working, "sync_lists", broken)
    step = started()
    status, events, result = run(step)
    name = type(error).__name__
    assert status == 1 and events == [result] and result.crashed
    assert result.reason == "The job stopped because of an unexpected error."
    # The made-up job is no code of Sync's.
    assert result.where.startswith(f"{name}: parishkit/sync/worker.py:")
    assert "in perform" in result.where and "broken" not in result.where
    monkeypatch.setattr(traces, "OUR_CODE", (Path(__file__).parents[1],))
    assert run(step)[2].where.endswith("in broken")
    assert ZOE not in str(events) + "".join(capfd.readouterr())


def test_a_step_failure_passes_except_exception(monkeypatch):
    """A job that goes on after one bad record still ends without its key.
    What concerns one record is an exception that it can catch."""
    slots.unbind("lists", "lists", actor=ACTOR)

    def stubborn(ctx):
        """Each record on its own."""
        for bad in (lambda: ctx.mail.send(to=[], subject="Hi", text="Hello"), None):
            try:
                bad() if bad else ctx.credentials["lists"]
            except Exception:
                ctx.count(errors=1)
        return "Done."

    monkeypatch.setattr(working, "sync_lists", stubborn)
    _, events, result = run(started())
    assert result.status == "failed" and "is not available" in result.reason
    assert kind(events, Counts) == [Counts(0, 0, 0, 0, 1)]


def test_nothing_else_prints_an_exceptions_text(monkeypatch, tmp_path, capsys):
    """Neither ``main``, outside the job, nor Python's own three reports."""
    for holder, name in (
        (sys, "excepthook"),
        (threading, "excepthook"),
        (sys, "unraisablehook"),
    ):
        monkeypatch.setattr(holder, name, getattr(holder, name))
    worker.quiet()
    error = Unspeakable()
    sys.excepthook(Unspeakable, error, None)
    for hook in (threading.excepthook, sys.unraisablehook):
        hook(SimpleNamespace(exc_type=Unspeakable, exc_value=error))
        hook(SimpleNamespace(exc_type=Unspeakable, exc_value=None))
    assert capsys.readouterr().err == "worker: Unspeakable at []\n" * 5
    with monkeypatch.context() as patch:
        patch.setattr(worker, "where", lambda error: 1 / 0)
        worker.say(Unspeakable, error)
    assert capsys.readouterr().err == ""

    def broken(paths):
        """Django that doesn't load."""
        raise KeyboardInterrupt(ZOE)

    monkeypatch.setattr(worker, "OOM_FILE", tmp_path / "oom")
    monkeypatch.setattr(worker, "Pipe", lambda number: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *args: None)
    monkeypatch.setattr(worker, "start_django", broken)
    command = worker.command(7, paths(tmp_path), parent=41, pipe=5)
    assert worker.main(command[4:], bind=lambda parent: None) == 1
    said = capsys.readouterr().err
    assert "KeyboardInterrupt at [parishkit/sync/worker.py:" in said
    assert ZOE not in said


def test_a_job_returns_text_or_nothing(monkeypatch):
    """Anything else is a mistake."""
    monkeypatch.setattr(working, "sync_lists", lambda ctx: None)
    step = started()
    assert run(step)[2] == Result("succeeded", "", "")
    monkeypatch.setattr(working, "sync_lists", lambda ctx: 12)
    assert run(step)[2].where.startswith("TypeError: ")


def test_damaged_config_fails_with_its_reason():
    """The one ``storage.current`` gives."""
    plant_revision(
        module="lists",
        number=1,
        actor=ACTOR,
        config_version=1,
        document={"lists": "none"},
        kind="save",
        collections=["lists"],
    )
    status, _, result = run(started())
    assert status == 1 and "settings are damaged" in result.reason


def test_edits_that_dont_pass_fail_plainly():
    """Without the value, or a validator's words."""
    _, _, result = run(previewed({**CHOIR, "name": ""}))
    assert result.reason == "The edits don't pass the module's checks."


def test_a_step_that_isnt_there_to_run(settings):
    """Nothing but a step the scheduler has started runs."""
    step = started()
    settings.SYNC_MODULES = []
    assert run(step)[2].reason == "This job is no longer part of Sync."
    Step.objects.filter(pk=step.pk).update(stuck=True)
    assert run(step)[2].reason == "There is no such step to run."
    Step.objects.filter(pk=step.pk).update(stuck=False)
    queue.finish(step, State.SUCCEEDED, NOW)
    for number in (step.pk, step.pk + 1):
        assert run(number)[2].reason == "There is no such step to run."


def test_a_preview_whose_document_is_gone():
    """It never falls back to the saved settings."""
    step = previewed(CHOIR)
    PreviewDocument.objects.all().delete()
    assert run(step)[2].reason == "The settings to run with are gone."


def test_unsaved_edits_are_for_a_preview_alone():
    """A step that isn't one never runs with them."""
    step = previewed(CHOIR)
    Step.objects.filter(pk=step.pk).update(preview=False)
    step.refresh_from_db()
    assert run(step)[2].reason == "The settings to run with are gone."


# ---- ctx ---------------------------------------------------------------------


def test_credentials_by_name():
    """The module's own and Sync's, and a plain failure without one."""
    bind("core", "parishsoft", "another-key-entirely")
    ctx, events = ctx_of(started())
    assert ctx.credentials["lists"] == API_KEY
    assert ctx.credentials["parishsoft"] == "another-key-entirely"
    assert ctx.credentials.get("extra") is None
    with pytest.raises(StepFailed, match=r"lists \(extra\) is not available"):
        ctx.credentials["extra"]
    with pytest.raises(KeyError, match="names no credential slot 'other'"):
        ctx.credentials.get("other")
    assert "lists" in ctx.credentials and "extra" not in ctx.credentials
    # What was handed out is hidden from here on, whichever way.
    ctx.phase(f"With {API_KEY}", unit="another-key-entirely")
    (sent,) = events
    assert (sent.phase, sent.unit) == ("With [redacted]", "[redacted]")


def test_secrets_never_leave_in_an_event():
    """Wherever they stand, also where the event would have cut them in
    two. A text too short to be a secret stays."""
    events = []
    outbox = Outbox(lambda line: events.append(line.decode()))
    outbox.hide(API_KEY)
    outbox.hide(API_KEY + "-and-more")
    outbox.hide("abc")
    quoted = 'hüsh"hüsh'
    outbox.hide(quoted)
    outbox.send(Log, level=20, msg=json.dumps([quoted]), fields={})
    assert protocol.decode(events[0].encode()).msg == '["[redacted]"]'
    outbox.send(Log, level=20, msg=f"abc {API_KEY}", fields={"a": [API_KEY]})
    outbox.send(Result, status="failed", summary="", reason=API_KEY + "-and-more")
    limit = protocol.TEXT["reason"]
    outbox.send(Result, status="failed", summary="", reason="x" * (limit - 9) + API_KEY)
    sent = "".join(events)
    assert API_KEY[:8] not in sent and "-and-more" not in sent
    assert "abc [redacted]" in sent


PEM_LINES = ["MIIBmadeup" + letter * 54 for letter in "abc"] + ["madeupEnd="]
# What an administrator enters for each kind, and its secrets.
ENTERED = {
    "api_key": ({"key": API_KEY}, [API_KEY]),
    "slack_token": ({"token": "xoxb-made-up"}, ["xoxb-made-up"]),
    "oauth": (
        {"client_id": "client-id-7", "client_secret": "client-hush-7"},
        ["client-hush-7", "access-hush-7", "refresh-hush-7"],
    ),
    "google_service_account": (
        {
            "subject": "office@example.org",
            "key_json": json.dumps(
                {
                    "type": "service_account",
                    "client_email": "robot@example.org",
                    "private_key_id": "key-id-7",
                    "private_key": "\n".join(
                        [
                            "-----BEGIN PRIVATE KEY-----",
                            *PEM_LINES,
                            "-----END PRIVATE KEY-----",
                            "",
                        ]
                    ),
                }
            ),
        },
        PEM_LINES,
    ),
}


@pytest.mark.parametrize("name", KINDS)
def test_every_kinds_secrets_are_hidden(name):
    """At any depth of the value, as it is, as JSON spells it and line by
    line. What the Credentials page shows of it may be said."""
    fields, secrets = ENTERED[name]
    value = KINDS[name].build(fields)
    if name == "oauth":
        value = kinds.with_tokens(
            value, access="access-hush-7", refresh="refresh-hush-7", expires=NOW
        )
    events = []
    outbox = Outbox(lambda line: events.append(protocol.decode(line)))
    outbox.hide(value)
    data = json.loads(value) if name in ("oauth", "google_service_account") else value
    key = data["key"]["private_key"] if "key" in data and name[0] == "g" else value
    for text in (value, key, json.dumps(key), json.dumps(data), *secrets):
        outbox.send(Log, level=20, msg=text, fields={"nested": [data, text]})
    sent = str(events)
    assert len(events) == 4 + len(secrets)
    assert not [secret for secret in secrets if secret in sent]
    for shown in KINDS[name].shown(value).values():
        assert shown in sent


def test_the_time_zone():
    """The parish's. An unknown one fails only a job that asks for it, as
    the queue then runs none but on request."""
    step = started()
    # Nothing is stored where a Preview could be the first to ask.
    CoreSettings.objects.all().delete()
    ctx, _ = ctx_of(step)
    assert ctx.zone.key == "UTC" and not CoreSettings.objects.exists()
    CoreSettings.objects.create(timezone="America/Chicago")
    assert ctx_of(step)[0].zone.key == "America/Chicago"
    CoreSettings.objects.update(timezone="Mars/Olympus")
    ctx, _ = ctx_of(step)
    with pytest.raises(StepFailed, match="Choose the parish's time zone again"):
        ctx.zone  # noqa: B018


def test_logged_exceptions_and_fields_are_safe():
    """An exception's text stays out, secret names are redacted, and a
    record that can't be sent costs only itself."""
    events = []
    handler = context.EventHandler(
        Outbox(lambda line: events.append(protocol.decode(line)))
    )
    logger = logging.Logger("made-up")
    logger.addHandler(handler)
    try:
        raise ValueError(ZOE)
    except ValueError:
        logger.exception("Oops", extra={"fields": {"password": "p", "ids": {1}}})
    logger.info("%d", ZOE)
    loop = []
    loop.append(loop)
    logger.critical("Loop", extra={"fields": {"loop": loop}})
    first, *lost = events
    assert first.fields["password"] == "[redacted]" and first.fields["ids"] == [1]
    assert first.fields["exception"] == "ValueError" and ZOE not in str(events)
    assert [event.msg for event in lost] == [
        "A log record was lost (TypeError).",
        "A log record was lost (RecursionError).",
    ]


def test_libraries_messages_that_quote_exceptions_are_replaced():
    """What asyncio says of a lost task, and Django of a signal's receiver:
    only the type and the place are sent."""
    signals = Signal()

    def receiver(**options):
        """A receiver with a mistake in it."""
        raise ValueError(ZOE)

    async def lost():
        """A task that nobody waits for."""
        raise ValueError(ZOE)

    async def main():
        """Lose it."""
        task = asyncio.ensure_future(lost())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        del task

    signals.connect(receiver)
    events = []
    with worker.logging_to(Outbox(lambda line: events.append(protocol.decode(line)))):
        asyncio.run(main())
        signals.send_robust(None)
        logging.getLogger("asyncio").error("Lost %r", ZOE)
    ours = [event for event in events if event.level >= logging.ERROR]
    assert [event.msg.split(",")[0] for event in ours] == [
        "A message from asyncio",
        "A message from django",
        "A message from asyncio",
    ]
    assert [event.fields.get("exception") for event in ours] == [
        "ValueError",
        "ValueError",
        None,
    ]
    assert ours[2].fields["where"].startswith("test_jobs_worker:")
    assert ZOE not in str(events)


@pytest.mark.parametrize("change", ["set", "delete"])
def test_a_state_change_waits_for_the_database(monkeypatch, change):
    """In tries, between which a stop is seen, and not for ever. Another
    error is raised at once."""
    clock, tries, term = [0.0], [], worker.Term()
    ctx, _ = ctx_of(started())
    ctx.state._outbox.check = term.check
    monkeypatch.setattr(context.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(context.time, "sleep", lambda seconds: None)

    def locked(*args, code=sqlite3.SQLITE_BUSY):
        """One try: it waits, then the third succeeds if ``last`` is 3."""
        tries.append(args)
        clock[0] += worker.LOCK_WAIT
        if len(tries) == last:
            return
        cause = sqlite3.OperationalError("made up")
        cause.sqlite_errorcode = code
        raise OperationalError from cause

    use = getattr(ctx.state, change)
    arguments = ("k", 1) if change == "set" else ("k",)
    monkeypatch.setattr(storage.state, change, locked)
    last = 3
    use(*arguments)
    assert len(tries) == 3
    tries.clear()
    last = None
    with pytest.raises(OperationalError):
        use(*arguments)
    assert len(tries) == 7
    tries.clear()
    monkeypatch.setattr(
        storage.state, change, lambda *args: locked(code=sqlite3.SQLITE_FULL)
    )
    with pytest.raises(OperationalError):
        use(*arguments)
    assert len(tries) == 1
    monkeypatch.setattr(storage.state, change, locked)
    monkeypatch.setattr(
        context.time, "sleep", lambda seconds: setattr(term, "came", True)
    )
    with pytest.raises(worker.Stopped):
        use(*arguments)
    assert len(tries) == 2


def test_state_keeps_plain_data():
    """What a job sets is there for its next run."""
    ctx, _ = ctx_of(started())
    assert ctx.state.get("last", "never") == "never"
    for value in ({"a": [1, None]}, None, "2027-01-04"):
        ctx.state.set("last", value)
        assert ctx.state.get("last", "never") == value
    assert storage.state.get("lists", "last") == "2027-01-04"


def test_a_preview_forgets_its_state():
    """The job sees what it set, as it would for real. Nobody else does."""
    storage.state.set("lists", "last", [1])
    ctx, _ = ctx_of(previewed())
    assert ctx.state.get("last") == [1]
    value = [2]
    ctx.state.set("last", value)
    value.append(3)
    assert ctx.state.get("last") == [2]
    ctx.state.delete("last")
    assert StateEntry.objects.get().value == [1]


@pytest.mark.parametrize("preview", [False, True])
def test_states_keys_come_and_go(preview):
    """The same in a Preview, where another module's stay out too."""
    StateEntry.objects.create(module="other", key="theirs", value=1)
    for key in ("b", "a"):
        storage.state.set("lists", key, 1)
    ctx, _ = ctx_of(previewed() if preview else started())
    ctx.state.set("c", None)
    ctx.state.delete("b")
    ctx.state.delete("never")
    assert ctx.state.keys() == ["a", "c"]
    assert ctx.state.get("b", "gone") == "gone"
    ctx.state.set("b", 2)
    assert ctx.state.keys() == ["a", "b", "c"]
    left = StateEntry.objects.filter(module="lists").values_list("key", "value")
    assert len(left) == (2 if preview else 3)


@pytest.mark.parametrize("preview", [False, True])
def test_a_modules_state_has_a_limit_in_all(preview):
    """Its keys count, a value that is replaced doesn't, and other modules
    have their own."""
    StateEntry.objects.create(module="other", key="k", value="x" * 2**20)
    ctx, _ = ctx_of(previewed() if preview else started())
    # A key of 2 characters, and the quotes around the value.
    full = "é" * ((context.MAX_STATE - 4) // 6)
    size = 2 + len(json.dumps(full))
    most = context.MAX_STATE_IN_ALL // size
    for n in range(most):
        ctx.state.set(f"{n:02}", full)
    ctx.state.set("00", full)
    with pytest.raises(ValueError, match="state would be over"):
        ctx.state.set("zz", full)
    assert len(ctx.state.keys()) == most
    assert storage.state.size("lists") == (0 if preview else most * size)
    ctx.state.delete("00")
    ctx.state.delete("00")
    ctx.state.set("zz", full)
    with pytest.raises(ValueError, match="state would be over"):
        ctx.state.set("00", full)


def test_a_previews_changes_of_what_is_stored_count_once(monkeypatch):
    """What the module had before is part of its sum, until it is replaced or
    deleted, and the table is added up only once."""
    full = "x" * (context.MAX_STATE - 2)
    monkeypatch.setattr(context, "MAX_STATE_IN_ALL", 2 * (context.MAX_STATE + 1))
    for key in ("a", "b"):
        storage.state.set("lists", key, full)
    ctx, _ = ctx_of(previewed())
    sums, real = [], storage.state.size
    monkeypatch.setattr(
        storage.state, "size", lambda *args: sums.append(args) or real(*args)
    )
    ctx.state.set("a", full)
    with pytest.raises(ValueError, match="state would be over"):
        ctx.state.set("c", full)
    ctx.state.delete("b")
    ctx.state.set("c", full)
    assert len(sums) == 1


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("", 1),
        ("k" * 201, 1),
        (1, 1),
        ("k\ud800", 1),
        ("k\0", 1),
        ("k", {1}),
        ("k", float("nan")),
        ("k", "x" * context.MAX_STATE),
    ],
)
def test_state_refuses_what_it_cant_keep(preview, key, value):
    """In a Preview as well, so that one shows the mistake."""
    ctx, _ = ctx_of(previewed() if preview else started())
    with pytest.raises(ValueError):
        ctx.state.set(key, value)
    assert not StateEntry.objects.exists()


@pytest.mark.parametrize("preview", [True, False])
def test_a_job_must_say_whether_a_change_loses_something(preview):
    """In a real run as well, which lists nothing."""
    ctx, events = ctx_of(previewed() if preview else started())
    with pytest.raises(TypeError, match="loses"):
        ctx.change("Remove", ZOE, "Left")
    ctx.change("Remove", ZOE, "Left", loses=True)
    assert events == ([Change("Remove", ZOE, "Left", True)] if preview else [])


def test_mail():
    """A Preview lists it; a real run can't send until #2468."""
    message = {"to": [ZOE], "cc": [YAN], "subject": "Hi", "text": "Hello"}
    ctx, events = ctx_of(previewed())
    ctx.mail.send(**message)
    assert events == [Change("Send the email “Hi”", f"{ZOE}, {YAN}", "")]
    with pytest.raises(TypeError):
        ctx.mail.send(**{**message, "to": ZOE})
    with pytest.raises(ValueError):
        ctx.mail.send(to=[], subject="Hi", text="Hello")
    assert len(events) == 1


def test_mail_to_many_says_how_many():
    """Never a list that is cut without a word."""
    ctx, events = ctx_of(previewed())
    people = [f"person{n:03}@example.org" for n in range(400)]
    ctx.mail.send(to=people, subject="Hi", text="Hello")
    named, _, more = events[0].whom.rpartition(" and ")
    named = named.split(", ")
    assert named == people[: len(named)] and len(named) > 10
    assert more == f"{400 - len(named)} more"


def test_mail_of_a_real_run_fails_plainly():
    """Never silently: the job would take it for sent."""
    ctx, events = ctx_of(started())
    with pytest.raises(StepFailed, match="can't send email yet"):
        ctx.mail.send(to=[ZOE], subject="Hi", text="Hello")
    assert events == []


def test_progress_is_sent_now_and_then(monkeypatch):
    """A job can report every record without a flood, and the last word is
    never lost."""
    clock = [100.0]
    monkeypatch.setattr(context.time, "monotonic", lambda: clock[0])
    ctx, events = ctx_of(started())
    phase = ctx.phase("Reading", total=1000, unit="people")
    for _ in range(999):
        phase.advance()
        ctx.count(updated=1)
        ctx.heartbeat()
    assert [type(event) for event in events] == [Progress, Counts, Heartbeat]
    clock[0] += context.EVERY
    ctx.heartbeat()
    assert len(events) == 4
    phase.advance()
    assert events[-1].done == 1000
    ctx.phase("Writing")
    assert events[-2].updated == 999
    assert (events[-1].phase, events[-1].total) == ("Writing", None)
    for wrong in (-1, 1.5, True):
        with pytest.raises(ValueError):
            phase.advance(wrong)
        with pytest.raises(ValueError):
            ctx.count(added=wrong)


# ---- The process around it ---------------------------------------------------


def paths(tmp_path):
    """Made-up bootstrap paths."""
    return runtime.Bootstrap(
        **{key: tmp_path / key for key in runtime.PATH_KEYS},
        keyring_host_dir="/host/keys",
        allowed_hosts=("sync.example.org",),
        trusted_proxies=(),
        bind="0.0.0.0:8000",
    )


def test_the_command_holds_numbers_and_paths(tmp_path):
    """Nothing else, and the worker reads back the same paths."""
    given = paths(tmp_path)
    command = worker.command(7, given, parent=41, pipe=5)
    assert command[1:9] == [
        "-P",
        "-m",
        "parishkit.sync.worker",
        "7",
        "--parent",
        "41",
        "--pipe",
        "5",
    ]
    options = worker.parse(command[4:])
    assert (options.step, options.parent, options.pipe) == (7, 41, 5)
    read = worker.bootstrap(options)
    for key in runtime.PATH_KEYS:
        assert getattr(read, key) == getattr(given, key)
        assert str(getattr(given, key)) in command
    assert len(command) == 9 + 2 * len(runtime.PATH_KEYS)


def test_the_environment_is_made_from_nothing(monkeypatch):
    """PS-R-002: nothing of the portal's own gets in."""
    before = worker.environment()
    for name in ("PATH", "PYTHONPATH", "LD_PRELOAD", "HTTPS_PROXY", "API_KEY"):
        monkeypatch.setenv(name, "hostile")
    assert worker.environment() == before
    assert set(before) == {
        "DJANGO_SETTINGS_MODULE",
        "LANG",
        "PATH",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
    }


class Libc:
    """A kernel that records ``prctl``, and a parent that may end in it."""

    def __init__(self, calls, refuse=False):
        self.calls, self.refuse = calls, refuse

    def prctl(self, what, value, *rest):
        """Note the call."""
        self.calls.append((what, value.value))
        return -1 if self.refuse else 0


def test_the_death_signal_comes_before_the_parents_number(monkeypatch):
    """A parent that ends between the two is then always noticed."""
    calls = []
    monkeypatch.setattr(worker.sys, "platform", "linux")
    monkeypatch.setattr(worker.ctypes, "CDLL", lambda *a, **k: Libc(calls))
    monkeypatch.setattr(worker.os, "getppid", lambda: calls.append("parent") or 41)
    worker.die_with(41)
    assert calls == [(1, signal.SIGKILL), "parent"]
    for other in (42, 1, 0):
        with pytest.raises(worker.Refused, match="has ended"):
            worker.die_with(other)
    # An orphan's parent is process 1, so a match with it proves nothing.
    monkeypatch.setattr(worker.os, "getppid", lambda: 1)
    with pytest.raises(worker.Refused, match="has ended"):
        worker.die_with(1)
    monkeypatch.setattr(worker.ctypes, "CDLL", lambda *a, **k: Libc(calls, refuse=True))
    with pytest.raises(worker.Refused, match="no death signal"):
        worker.die_with(41)


def test_only_linux_runs_a_step(monkeypatch, tmp_path, capsys):
    """Elsewhere the worker refuses before it does anything."""
    monkeypatch.setattr(worker.sys, "platform", "darwin")
    monkeypatch.setattr(
        worker, "start_django", lambda paths: pytest.fail("Django was started")
    )
    monkeypatch.setattr(worker, "OOM_FILE", tmp_path / "oom")
    command = worker.command(7, paths(tmp_path), parent=os.getppid(), pipe=5)
    assert worker.main(command[4:]) == 1
    assert "only on Linux" in capsys.readouterr().err
    assert not (tmp_path / "oom").exists()


def test_main_in_order(monkeypatch, tmp_path):
    """Tied to its parent first, and TERM handled before Django is loaded."""
    done = []
    score = tmp_path / "oom"
    score.write_text("700\n")
    monkeypatch.setattr(worker, "OOM_FILE", score)
    monkeypatch.setattr(worker, "Pipe", lambda number: done.append(number))
    monkeypatch.setattr(worker.signal, "signal", lambda number, _: done.append(number))
    monkeypatch.setattr(worker, "start_django", lambda paths: done.append("django"))
    monkeypatch.setattr(worker, "run", lambda *args: done.append(args[0]) or 0)
    command = worker.command(7, paths(tmp_path), parent=41, pipe=5)
    assert worker.main(command[4:], bind=done.append) == 0
    assert done == [41, 5, signal.SIGTERM, "django", 7]
    assert score.read_text() == "1000"

    def stopped(*args):
        """TERM in the middle."""
        raise worker.Stopped

    monkeypatch.setattr(worker, "run", stopped)
    assert worker.main(command[4:], bind=done.append) == 143


def test_term_runs_the_jobs_clean_up(monkeypatch):
    """It passes ``except Exception``, is raised once, and leaves no result,
    also when the job caught it and went on."""
    term, cleaned = worker.Term(), []

    def job(ctx):
        """A job that TERM reaches, twice."""
        try:
            try:
                term(signal.SIGTERM, None)
            except Exception:
                pytest.fail("the job took it for one of its own errors")
        finally:
            term(signal.SIGTERM, None)
            cleaned.append(True)

    def deaf(ctx):
        """A job that catches everything."""
        try:
            again(signal.SIGTERM, None)
        except BaseException:
            return "Done."

    again = worker.Term()
    step = started()
    monkeypatch.setattr(working, "sync_lists", job)
    with pytest.raises(worker.Stopped):
        run(step, term)
    assert cleaned == [True]
    monkeypatch.setattr(working, "sync_lists", deaf)
    with pytest.raises(worker.Stopped):
        run(step, again)


def stopped_run(step, term):
    """The events of a step that a stop ended."""
    sent = []
    pipe = SimpleNamespace(write=lambda line: sent.append(protocol.decode(line)))
    with pytest.raises(worker.Stopped):
        worker.run(step.pk, pipe, term)
    return sent


def test_a_stop_loses_no_counts(monkeypatch):
    """How far the job came is sent before its process ends, its clean-up's
    counts included."""
    term = worker.Term()

    def job(ctx):
        """Stopped in the middle."""
        phase = ctx.phase("Reading", total=9)
        try:
            for n in range(5):
                phase.advance()
                ctx.count(updated=1)
                if n == 3:
                    term(signal.SIGTERM, None)
        finally:
            try:
                raise ValueError
            except ValueError:
                ctx.count(errors=1)

    monkeypatch.setattr(context, "EVERY", 1000)
    monkeypatch.setattr(working, "sync_lists", job)
    events = stopped_run(started(), term)
    assert kind(events, Progress)[-1].done == 4
    assert kind(events, Counts)[-1] == Counts(0, 0, 4, 0, 1)
    assert not kind(events, Result)


def test_a_discarded_stop_is_raised_again(monkeypatch):
    """Python drops an exception raised in a ``__del__``, and a job may catch
    it. The next use of ``ctx`` ends the job all the same."""
    term, done = worker.Term(), []
    monkeypatch.setattr(sys, "unraisablehook", lambda args: done.append(args.exc_type))

    class Holder:
        """TERM comes while it is deleted."""

        def __del__(self):
            term(signal.SIGTERM, None)

    def job(ctx):
        """Goes on, until it uses ``ctx``."""
        Holder()
        done.append("went on")
        ctx.state.get("any")
        done.append("never")

    monkeypatch.setattr(working, "sync_lists", job)
    assert stopped_run(started(), term) == []
    assert done == [worker.Stopped, "went on"]


def test_only_the_main_thread_uses_ctx(monkeypatch):
    """Anything else is refused clearly, but for the log, which libraries
    write to from wherever they are."""
    refused = []

    def job(ctx):
        """Asks for everything in a thread."""
        uses = [
            lambda: ctx.credentials["lists"],
            lambda: ctx.state.get("k"),
            lambda: ctx.state.set("k", 1),
            lambda: ctx.state.delete("k"),
            lambda: ctx.state.keys(),
            lambda: ctx.mail.send(to=[ZOE], subject="Hi", text="Hello"),
            lambda: ctx.zone,
            lambda: ctx.phase("Reading"),
            lambda: ctx.count(added=1),
            lambda: ctx.change("Add", ZOE, "", loses=False),
            lambda: ctx.heartbeat(),
            phase.advance if (phase := ctx.phase("Here")) else None,
        ]
        with ThreadPoolExecutor(1) as pool:
            for use in uses:
                refused.append(str(pool.submit(use).exception()))
            pool.submit(ctx.log.info, "From a thread").result()

    monkeypatch.setattr(working, "sync_lists", job)
    _, events, result = run(started())
    assert result.status == "succeeded"
    assert refused == ["Only the job's main thread may use ctx."] * 12
    assert [event.msg for event in kind(events, Log)] == ["From a thread"]


def test_the_wait_for_the_database_is_short(monkeypatch):
    """Shorter than the 5 s between TERM and KILL when Sync stops."""
    options = dict(connection.settings_dict["OPTIONS"])
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", options)
    worker.shorten_lock_wait()
    assert options["timeout"] == worker.LOCK_WAIT < 5
    assert connection.get_connection_params()["timeout"] == worker.LOCK_WAIT


def test_a_line_that_term_cut_harms_no_other(monkeypatch):
    """What clean-up sends after it starts on a line of its own."""
    written = bytearray()

    def write(number, data):
        """A pipe that takes 5 bytes at a time and is interrupted once."""
        if len(written) == 5:
            written.extend(b"!")
            raise worker.Stopped
        written.extend(data[:5])
        return len(data[:5])

    out, into = os.pipe()
    try:
        pipe = worker.Pipe(into)
        assert not os.get_inheritable(into)
        monkeypatch.setattr(worker.os, "write", write)
        beat = protocol.encode(Heartbeat())
        with pytest.raises(worker.Stopped):
            pipe.write(beat)
        pipe.write(beat)
        pipe.write(beat)
    finally:
        os.close(out)
        os.close(into)
    told = []
    assert Reader(told.append).feed(bytes(written)) == [Heartbeat()] * 2
    assert len(told) == 1


def test_a_line_in_the_middle_of_another_comes_after_it(monkeypatch):
    """As when Python deletes something in the middle of a write, and its
    ``__del__`` logs."""
    written = bytearray()

    def write(number, data):
        """Takes 5 bytes at a time, and is called again in the first."""
        if not written:
            written.extend(data[:5])
            pipe.write(protocol.encode(Log(20, "within", {})))
            return 5
        written.extend(data[:5])
        return len(data[:5])

    out, into = os.pipe()
    try:
        pipe = worker.Pipe(into)
        monkeypatch.setattr(worker.os, "write", write)
        pipe.write(protocol.encode(Heartbeat()))
    finally:
        os.close(out)
        os.close(into)
    told = []
    events = Reader(told.append).feed(bytes(written))
    assert events == [Heartbeat(), Log(20, "within", {})] and told == []


def test_the_pipe_is_no_standard_stream():
    """Nor a number that isn't open."""
    for number in (0, 1, 2, 987654):
        with pytest.raises(worker.Refused):
            worker.Pipe(number)


def test_logging_is_put_back():
    """And while a step runs, nothing writes the log table but its parent."""
    sync = logging.getLogger("parishkit.sync")
    before = sync.handlers[:]
    assert before
    with worker.logging_to(Outbox(lambda line: None)):
        assert sync.handlers == []
        (only,) = logging.getLogger().handlers
        assert isinstance(only, context.EventHandler)
    assert sync.handlers == before


def test_credentials_are_taken_out_of_what_is_printed(monkeypatch, capsys):
    """In pieces, as bytes and in a last line without an end; also by what
    keeps the stream after the job."""
    kept = []

    def job(ctx):
        """Prints its key in every way."""
        key = ctx.credentials["lists"]
        print("a", key[:5], end="", sep="")
        print(key[5:], "b")
        sys.stdout.buffer.write(key.encode() + b"\xff\n")
        sys.stderr.write(f"c {key}")
        kept.append(sys.stderr)

    before = sys.stdout, sys.stderr
    monkeypatch.setattr(working, "sync_lists", job)
    status, *_ = run(started())
    assert status == 0 and (sys.stdout, sys.stderr) == before
    said = capsys.readouterr()
    assert said.out == "a[redacted] b\n[redacted]\N{REPLACEMENT CHARACTER}\n"
    assert said.err == "c [redacted]"
    print("later", file=kept[0])
    assert capsys.readouterr().err == "later\n"


def test_a_printed_line_without_end_is_passed_on(capsys):
    """Its memory is bounded."""
    with worker.printing_to(Outbox(lambda line: None)):
        print("x" * (worker.LONGEST_LINE + 1), end="")
        assert len(capsys.readouterr().out) == worker.LONGEST_LINE + 1


def cleaned(outbox, *pieces):
    """What each of these leaves in the output once it is written."""
    raw = io.BytesIO()
    # It has a buffer of its own, as a real standard output may.
    stream = worker.Cleaned(
        io.TextIOWrapper(io.BufferedWriter(raw, 2**20), "utf-8", newline=""), outbox
    )
    shown = []
    for piece in pieces:
        stream.write(piece)
        shown.append(raw.getvalue())
    stream.finish()
    return [*shown, raw.getvalue()]


def test_what_is_printed_is_passed_on_at_once():
    """Nothing waits in the stream's own buffer, as KILL would lose it."""
    assert cleaned(Outbox(lambda line: None), b"a\nb") == [b"a\n", b"a\nb"]


@pytest.mark.parametrize("length", [40, 41, 42, 43])
def test_no_key_is_cut_in_a_long_line(monkeypatch, length):
    """Wherever it stands, one that holds another too, and no character is cut
    in half. What is kept stays bounded."""
    monkeypatch.setattr(worker, "LONGEST_LINE", length)
    outbox = Outbox(lambda line: None)
    for key in ("hush-é-hush", "hush-é-hush-and-more"):
        outbox.hide(key)
    for before in range(3 * length):
        text = "é" * before + "hush-é-hush-and-more" + "é" * 50 + "hush-é-hush"
        line = text.encode()
        for size in (1, 7, len(line)):
            pieces = [line[at : at + size] for at in range(0, len(line), size)]
            shown = cleaned(outbox, *pieces)
            want = "é" * before + "[redacted]" + "é" * 50 + "[redacted]"
            assert shown[-1].decode() == want
            if size == 1:
                half = len(line) // 2
                assert half - len(shown[half]) <= length + 2 * 23


def test_a_credential_made_of_itself_is_passed_on(monkeypatch):
    """No cut is free of it, and it still takes no more memory."""
    monkeypatch.setattr(worker, "LONGEST_LINE", 40)
    outbox = Outbox(lambda line: None)
    outbox.hide("aaaaaaa")
    shown = cleaned(outbox, b"a" * 70)
    assert shown == [b"[redacted]" * 10] * 2


# ---- What the source must not do ---------------------------------------------


def test_only_a_steps_thread_starts_the_worker():
    """Nothing else in Sync names it, and nothing passes the ``bind`` that is
    there for these tests."""
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path == SOURCE / "jobs" / "supervise.py":
            assert "bind" not in text and "worker.main" not in text
        elif path != SOURCE / "worker.py":
            found = {
                alias.name
                for node in ast.walk(ast.parse(text))
                if isinstance(node, ast.Import | ast.ImportFrom)
                for alias in node.names
            }
            assert "sync.worker" not in text and "worker" not in found, path
        else:
            assert text.count("bind=") == 1 and 'bind="",' in text
            assert "sys.exit(main())" in text


# Modules that start processes, and the calls and arguments that do, or that
# leave the step's group or signal one.
# Not ParishKit's own two by their whole path: tools/ci/affected.py follows one
# in a string like an import.
PROCESS_MODULES = {"subprocess", "multiprocessing", "pty", "_posixsubprocess"}
PROCESS_NAMES = {
    "child_start",
    "pk_cron_runner",
    "ProcessPoolExecutor",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "fork",
    "forkpty",
    "kill",
    "killpg",
    "popen",
    "posix_spawn",
    "posix_spawnp",
    "process_group",
    "setpgid",
    "setpgrp",
    "setsid",
    "start_new_session",
    "subprocess_exec",
    "subprocess_shell",
    "system",
}


def process_starts(source):
    """The names in a module's source that start or leave a process group."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(node, ast.keyword):
            names = [node.arg or ""]
        for name in names:
            if PROCESS_NAMES & set(name.split(".")) or name.startswith(
                ("spawn", "exec")
            ):
                found.add(name)
            found |= {m for m in PROCESS_MODULES if f"{name}.".startswith(f"{m}.")}
    return found


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess",
        "from subprocess import run",
        "import multiprocessing.pool",
        "from concurrent.futures import ProcessPoolExecutor",
        "import os\nos.fork()",
        "from os import setsid",
        "import os as o\no.execv('/bin/sh', [])",
        "start(x, start_new_session=True)",
        "from parishkit import child_start",
        "from parishkit.child_start import start_child",
        "import parishkit.child_start",
    ],
)
def test_the_check_below_finds_each_way(source):
    """It has failing examples of its own."""
    assert process_starts(source)


def test_no_module_starts_a_process():
    """Sync could not be sure to stop it (jobs spec, Never twice at once).
    Each installed module's whole package is read."""
    from parishkit.sync.settings import base

    assert not process_starts(Path(working.__file__).read_text(encoding="utf-8"))
    for manifest in base.SYNC_MODULES:
        package = SOURCE.parents[1].joinpath(*manifest.split(".")[:-1])
        files = list(package.rglob("*.py")) or [package.with_suffix(".py")]
        for path in files:
            assert not process_starts(path.read_text(encoding="utf-8")), path


def test_the_made_up_jobs_are_where_their_manifests_say(settings):
    """As the modules spec asks of each module."""
    from django.utils.module_loading import import_string

    for manifest in (working.LISTS, working.PROBE):
        for job in manifest.jobs:
            assert callable(import_string(job.run))
