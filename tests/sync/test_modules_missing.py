"""Something that config refers to is missing (modules spec, Missing
references; #2217): the step fails and names it, and the administrators get
one message. Everything here is made up.
"""

import asyncio
import copy
import dataclasses
import errno
import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import timedelta

import pytest
from django.db import DatabaseError, OperationalError, connection
from django.utils import timezone
from django.utils.module_loading import import_string

from parishkit.sync import notify
from parishkit.sync.jobs import context, datasets, queue
from parishkit.sync.jobs.context import (
    MissingReference,
    Outbox,
    StepFailed,
    context_for,
)
from parishkit.sync.jobs.datasets import Datasets
from parishkit.sync.jobs.errors import Stopped
from parishkit.sync.jobs.missing import reported
from parishkit.sync.jobs.models import Kind, PreviewDocument, State, Step
from parishkit.sync.jobs.protocol import Log
from parishkit.sync.modules import missing, names, references, registry, schema
from parishkit.sync.modules.models import EntityName, ModuleState
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.parishsoft import data
from parishkit.sync.settings.base import SYNC_MODULES

from . import references_gone
from .fake_module import missing as fake
from .fake_module import parish
from .fake_module.planned import PATHS, GroupsConfig
from .planned_jobs import GROUPS as SYNC
from .planned_jobs import NOW
from .references_gone import CHOIRS, GROUPS, WORLDS, check, perform
from .revisions import plant_revision
from .test_jobs_scheduler import file_database  # noqa: F401

GONE = "no longer found in ParishSoft, or no longer shared with Sync's account"
CHOIR = Use("google_group", "choir")
USHERS = Use("google_group", "ushers")
LECTORS = Use("ps_ministry", 1)
AFTER = missing.AFTER

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules."""
    settings.SYNC_MODULES = PATHS


def saved(document=None, module="google-groups", number=1):
    """Settings of a module, stored with a row for each name."""
    document = document or GROUPS.documents[0]
    tree = registry.tree(module)
    names.register(schema.references_in(document, tree))
    return plant_revision(
        module=module,
        number=number,
        actor="pat@example.org",
        config_version=1,
        document=document,
        kind="save",
        collections=[],
    )


# ---- Every module ------------------------------------------------------------


@pytest.fixture(autouse=True)
def own_directory(monkeypatch, tmp_path):
    """Where a run's data goes, for the modules that read ParishSoft's."""
    monkeypatch.setattr(datasets, "ROOT", tmp_path / "parishkit-sync")


@pytest.mark.parametrize(
    "path", [*SYNC_MODULES, f"{fake.HERE}.GROUPS", f"{parish.HERE}.CHOIRS"]
)
def test_a_module_never_takes_what_is_missing_for_empty(settings, path):
    """Each installed module that refers to anything, for each thing it can
    refer to. One without a ``World`` fails here: see ``references_gone.py``."""
    needed = parish.PATHS[:1] if path.startswith(parish.HERE) else []
    settings.SYNC_MODULES = list(dict.fromkeys([*SYNC_MODULES, *needed, path]))
    module = import_string(path).name
    if schema.reference_kinds(registry.tree(module)):
        check(module, WORLDS[path])


@pytest.mark.parametrize(
    "path, why",
    [
        ("RECKLESS", "its rule changed something"),
        ("SECOND_RECKLESS", "sync1: .* its rule changed something"),
        ("TIMID", "the others stopped"),
        ("SILENT", "the step didn't fail"),
        ("CREDULOUS", "refuse_group: stored as missing"),
    ],
)
def test_that_check_finds_a_module_that_does_it_wrong(settings, path, why):
    """One that removes people, in its first job or another, one that stops at
    the first rule, one that says nothing, and one that takes a refusal for
    "there is none"."""
    settings.SYNC_MODULES = [f"{fake.HERE}.{path}"]
    with pytest.raises(AssertionError, match=why):
        check("google-groups", GROUPS)


@pytest.mark.parametrize("way", ["take_away", "leave_out", "unusable"])
def test_that_check_finds_a_target_that_is_filled_from_half_its_rules(
    settings, monkeypatch, way
):
    """Whom only the other rule brings would be removed. That is so for a
    roster that is gone, for one that wasn't loaded and for one that can't be
    used."""
    settings.SYNC_MODULES = parish.WRONG
    for other in {"take_away", "leave_out", "unusable"} - {way}:
        monkeypatch.setattr(references_gone, other, lambda *args: None)
    with pytest.raises(AssertionError, match="its rule changed something"):
        check("choirs", CHOIRS)


def test_that_check_wants_an_unusable_roster_to_fail_the_step(settings, monkeypatch):
    """Else a group could stay out of date for months, and nobody be told."""
    settings.SYNC_MODULES = parish.PATHS
    words = {name: getattr(data.Unusable, name) for name in ("what", "why")}
    harmless = type("Harmless", (data.NotLoaded,), words)
    monkeypatch.setattr(data, "Unusable", harmless)
    with pytest.raises(AssertionError, match="unusable: the step didn't fail"):
        check("choirs", CHOIRS)


@pytest.mark.parametrize("name", ["leave_out", "spoil"])
def test_that_check_wants_a_roster_left_out_and_one_spoiled(settings, name):
    """From every module that reads the ParishSoft data."""
    settings.SYNC_MODULES = parish.PATHS
    with pytest.raises(AssertionError, match=f"needs {name}"):
        check("choirs", dataclasses.replace(CHOIRS, **{name: None}))


def test_that_check_finds_a_module_that_takes_an_unusable_roster_for_empty(settings):
    """Everyone would leave the choir."""
    settings.SYNC_MODULES = parish.CREDULOUSLY
    with pytest.raises(AssertionError, match="unusable: its rule changed something"):
        check("choirs", CHOIRS)


def test_that_check_wants_the_summary_to_say_what_was_left_alone(settings):
    """Else nobody would know why a group isn't up to date."""
    settings.SYNC_MODULES = parish.QUIETLY
    with pytest.raises(AssertionError, match="the summary doesn't say so"):
        check("choirs", CHOIRS)


@pytest.mark.parametrize("changes", [{"together": None}, {"one_each": "Never."}])
def test_that_check_wants_to_know_whether_two_can_fill_one_target(settings, changes):
    """Either which do, or why none can, and not both."""
    settings.SYNC_MODULES = parish.PATHS
    with pytest.raises(AssertionError, match="or why there can't be"):
        check("choirs", dataclasses.replace(CHOIRS, **changes))


def test_that_check_wants_two_records_for_one_target(settings):
    """It isn't enough to name one that the document doesn't have."""
    settings.SYNC_MODULES = parish.PATHS
    document = copy.deepcopy(CHOIRS.documents[0])
    del document["rules"][1]
    with pytest.raises(AssertionError, match="no two records fill one target"):
        check("choirs", dataclasses.replace(CHOIRS, documents=(document,)))


def test_that_check_goes_through_every_record_that_fills_the_target(
    settings, monkeypatch
):
    """Not only the first one's references."""
    settings.SYNC_MODULES = parish.PATHS
    gone, missed, spoiled = [], [], []
    world = dataclasses.replace(
        CHOIRS,
        take_away=lambda use: gone.append(use) or CHOIRS.take_away(use),
        leave_out=lambda use: missed.append(use) or CHOIRS.leave_out(use),
        spoil=lambda use: spoiled.append(use) or CHOIRS.spoil(use),
    )
    check("choirs", world)
    wanted = [LECTORS._replace(id=300)]
    wanted += [Use("ps_member_workgroup", each) for each in (200, 201)]
    assert gone == missed == spoiled == wanted


@pytest.mark.parametrize("trouble", ["refuse_group", "fail_group"])
def test_that_check_leaves_the_whole_target_alone_if_the_service_refuses(
    settings, monkeypatch, trouble
):
    """Here the second rule counts as one of the same group, and goes on."""
    settings.SYNC_MODULES = [f"{fake.HERE}.GROUPS"]
    other = {"refuse_group": "fail", "fail_group": "refuse"}[trouble]
    both = {
        other: lambda use: [GROUPS.refuse(each) for each in (CHOIR, USHERS)],
        "together": lambda record: {"r1", "r2"},
        "one_each": "",
    }
    monkeypatch.setattr(references_gone, "take_away", lambda *args: None)
    with pytest.raises(AssertionError, match=f"{trouble}: changed"):
        check("google-groups", dataclasses.replace(GROUPS, **both))


def test_that_check_wants_two_records(settings):
    """With one, a job that stops at the first would pass."""
    settings.SYNC_MODULES = [f"{fake.HERE}.TIMID"]
    document = copy.deepcopy(GROUPS.documents[0])
    del document["rules"][1]
    world = dataclasses.replace(GROUPS, documents=(document,))
    with pytest.raises(AssertionError, match="at least two records"):
        check("google-groups", world)


def test_that_check_wants_every_reference_field_filled(settings):
    """A new field without a case would go untested."""
    settings.SYNC_MODULES = [f"{fake.HERE}.GROUPS"]
    document = copy.deepcopy(GROUPS.documents[0])
    del document["rules"][0]["sources"][1]
    world = dataclasses.replace(GROUPS, documents=(document,))
    with pytest.raises(AssertionError, match="every reference field"):
        check("google-groups", world)


# ---- The step ----------------------------------------------------------------


def step(job, record=None, config=None):
    """Run ``job`` as a step's job, and return the reason it failed with."""
    config = config or GroupsConfig.model_validate(GROUPS.documents[0])
    with pytest.raises(StepFailed) as failed, reported("google-groups", config, record):
        job()
    return failed.value


def raises(error):
    """A job that ends with ``error()``."""

    def job():
        """Raise it."""
        raise error()

    return job


def swallowed(*uses):
    """A job that catches each of these, and goes on."""

    def job():
        """Meet them one by one."""
        for use in uses:
            try:
                raise MissingReference(*use)
            except Exception:
                continue

    return job


def in_a_thread():
    """A job whose thread meets it, and which never asks how that went."""
    with ThreadPoolExecutor(1) as pool:
        pool.submit(raises(lambda: MissingReference(*LECTORS)))


USED = f"Ministry 1 is {GONE}. It is used by rule 'Google Group choir'."


@pytest.mark.parametrize(
    "job", [swallowed(LECTORS), raises(lambda: MissingReference(*LECTORS)), in_a_thread]
)
def test_the_step_fails_and_names_the_rule_and_the_id(job):
    """Whether or not the job caught it."""
    assert step(job).reason == USED


def test_each_missing_thing_is_named_once_with_its_last_name():
    """By the names that the pages show, and the rules in their order."""
    saved()
    names.saw(
        "google_group",
        {"choir": Found("choir@example.org")},
        asked=timezone.now(),
        complete=False,
    )
    lectors = USED.replace("Google Group choir", "choir@example.org")
    assert step(swallowed(CHOIR, LECTORS, CHOIR)).reason == (
        "Google Group choir ('choir@example.org') is no longer found in Google, or "
        "no longer shared with Sync's account. It is used by rule "
        f"'choir@example.org'. {lectors}"
    )


def test_a_long_list_is_cut():
    """A reason has a limit, and so has an administrator."""
    document = copy.deepcopy(GROUPS.documents[0])
    document["rules"] = [
        {**document["rules"][0], "id": f"r{n}", "group": f"g{n}"} for n in range(5)
    ]
    config = GroupsConfig.model_validate(document)
    reason = step(
        swallowed(*(Use("ps_ministry", n) for n in range(1, 9))), config=config
    ).reason
    assert reason.count(GONE) == missing.NAMED
    assert reason.endswith("And 3 more can't be found.")
    assert "rule 'Google Group g2' and 2 more." in reason


def unusable(*uses):
    """A job that meets these, which are there and can't be used."""

    def job():
        """Meet them one by one."""
        for use in uses:
            with suppress(MissingReference):
                raise data.Unusable(*use)

    return job


@pytest.mark.parametrize("locked", [False, True])
def test_what_is_there_and_can_not_be_used_is_not_called_gone(monkeypatch, locked):
    """Beside something that is, each has its own words, also without the names
    that a locked database would give."""

    def both():
        """A gone one, and one of strangers."""
        swallowed(LECTORS)()
        unusable(LECTORS._replace(id=2))()

    if locked:
        monkeypatch.setattr(missing, "users", raises(OperationalError))
    reason = step(both).reason
    assert f"Ministry 1 is {GONE}." in reason
    assert f"Ministry 2 {data.Unusable.why}." in reason
    assert reason.count(GONE) == 1


@pytest.mark.parametrize(
    ("gone", "spoiled", "verb"), [(6, 0, "found"), (5, 1, "used"), (1, 5, "used")]
)
def test_the_rest_of_a_long_list_is_named_as_what_it_is(gone, spoiled, verb):
    """Only what is gone can't be found."""
    uses = [Use("ps_ministry", n) for n in range(1, gone + spoiled + 1)]

    def both():
        """The gone ones first."""
        swallowed(*uses[:gone])()
        unusable(*uses[gone:])()

    assert step(both).reason.endswith(f"And 1 more can't be {verb}.")


def test_one_too_many_is_counted_too(monkeypatch):
    """Of the entities and of the rules. Who uses an entity is worked out only
    for those that are named."""
    document = copy.deepcopy(GROUPS.documents[0])
    document["rules"] = [
        {**document["rules"][0], "id": f"r{n}", "group": f"g{n}"} for n in range(4)
    ]
    config = GroupsConfig.model_validate(document)
    asked, users = [], missing.users

    def counted(document, tree, use, record):
        """Note what it is asked about."""
        asked.append(use)
        return users(document, tree, use, record)

    monkeypatch.setattr(missing, "users", counted)
    uses = [Use("ps_ministry", n) for n in range(1, 7)]
    reason = step(swallowed(*uses), config=config).reason
    assert "rule 'Google Group g2' and 1 more." in reason
    assert reason.endswith("And 1 more can't be found.")
    assert asked == uses[:5]


def test_a_long_name_is_cut():
    """A service may allow hundreds of letters."""
    saved()
    long = "Lectors " * 20
    names.saw("ps_ministry", {1: Found(long)}, asked=timezone.now(), complete=False)
    assert step(swallowed(LECTORS)).reason.startswith(
        f"Ministry 1 ('{long[:79]}…') is no longer found"
    )


def test_a_preview_names_the_record_it_is_of():
    """Another rule's use of the same thing says nothing about the edits."""
    document = copy.deepcopy(GROUPS.documents[0])
    document["rules"][1]["sources"][0]["ministries"] = [1]
    config = GroupsConfig.model_validate(document)
    both = step(swallowed(LECTORS), config=config).reason
    assert both.endswith("'Google Group choir', rule 'Google Group ushers'.")
    assert step(swallowed(LECTORS), "r1", config).reason == USED


def test_a_reason_of_the_jobs_own_stays():
    """After what was missing, as a long one is cut at its end, and with its
    place in the code."""
    cause = ValueError()

    def job():
        """Catch the one, then fail with the other."""
        swallowed(LECTORS)()
        raise StepFailed("Google refused.") from cause

    failed = step(job)
    assert failed.reason == f"{USED} Google refused."
    assert failed.__cause__ is cause


def test_a_group_of_them_is_a_failure_too():
    """As a task group makes one of what its tasks raise."""
    group = raises(
        lambda: BaseExceptionGroup(
            "", [MissingReference(*LECTORS), StepFailed("Google refused.")]
        )
    )
    assert step(group).reason == f"{USED} Google refused."


@pytest.mark.parametrize(
    "error",
    [
        KeyError("x"),
        ExceptionGroup("", [MissingReference(*LECTORS), KeyError("x")]),
        SystemExit(0),
        asyncio.CancelledError(),
    ],
)
def test_another_error_stays_a_crash(error, caplog):
    """The log then says what was missing."""
    config = GroupsConfig.model_validate(GROUPS.documents[0])
    with pytest.raises(type(error)), reported("google-groups", config):
        swallowed(LECTORS)()
        raise error
    assert [record.getMessage() for record in caplog.records] == [USED]


def test_a_stop_is_passed_on_at_once(caplog, django_assert_num_queries):
    """It leaves a few seconds, which no question to the database may take."""
    config = GroupsConfig.model_validate(GROUPS.documents[0])
    with (
        django_assert_num_queries(0),
        pytest.raises(Stopped),
        reported("google-groups", config),
    ):
        swallowed(LECTORS)()
        raise Stopped
    assert not caplog.records


def test_nothing_missing_changes_nothing():
    """Neither a success nor a failure, nor what an earlier step lacked."""
    config = GroupsConfig.model_validate(GROUPS.documents[0])
    step(swallowed(LECTORS))
    with reported("google-groups", config):
        pass
    failure = StepFailed("Google refused.")
    assert step(raises(lambda: failure)) is failure


def test_a_locked_database_makes_it_no_crash(monkeypatch):
    """The names are in there. The step still says what was missing."""

    def locked(*args):
        """As SQLite says it."""
        raise OperationalError("database is locked")

    monkeypatch.setattr(names, "rows_of", locked)
    assert step(swallowed(LECTORS)).reason == f"Ministry 1 is {GONE}."


def test_what_no_rule_holds_is_named_alone():
    """Such as an ID that the job has from elsewhere."""
    assert step(swallowed(Use("ps_ministry", 99))).reason == f"Ministry 99 is {GONE}."


def test_an_id_of_another_type_is_a_mistake():
    """ "4417" is no ministry, and would never be found. A job that catches
    that mistake fails too."""
    with pytest.raises(TypeError):
        MissingReference("ps_ministry", "4417")
    failed = step(swallowed(Use("ps_ministry", "4417")))
    assert failed.reason == f"Ministry 4417 is {GONE}."
    assert str(MissingReference("ps_ministry", 4417)) == "Ministry 4417"


# ---- The worker and ``ctx`` --------------------------------------------------


@pytest.fixture
def started(settings):
    """A started step of the made-up module, a Preview if asked."""
    settings.SYNC_MODULES = [f"{fake.HERE}.GROUPS"]
    ModuleState.objects.create(module="google-groups", enabled=True)
    GROUPS.prepare()
    saved()

    def start(preview=False):
        """Start one."""
        if not preview:
            queue.run_now(SYNC, "pat@example.org", NOW)
        else:
            run = queue.add(Kind.PREVIEW, [SYNC], [SYNC], NOW, actor="pat@example.org")
            # The other rule has the Lectors too.
            document = copy.deepcopy(GROUPS.documents[0])
            document["rules"][1]["sources"][0]["ministries"] = [1]
            PreviewDocument.objects.create(
                run=run, module="google-groups", record="r1", document=document
            )
        return queue.start_next(NOW, 1)

    return start


FULL = OSError(errno.ENOSPC, "No space")


@pytest.mark.parametrize(
    "error, crashed, reason",
    [
        # The job's own error, which it didn't catch, is a crash as ever.
        (FULL, True, "The job stopped because of an unexpected error."),
        (
            ExceptionGroup("", [MissingReference(*LECTORS), FULL]),
            True,
            "The job stopped because of an unexpected error.",
        ),
        (ExceptionGroup("", [MissingReference(*LECTORS)]), False, USED),
        (
            BaseExceptionGroup(
                "",
                [StepFailed("The server's disk is full."), ExceptionGroup("", [FULL])],
            ),
            True,
            "The job stopped because of an unexpected error.",
        ),
        # As ``ctx.datasets`` says that the disk is full.
        (
            StepFailed("The server's disk is full."),
            False,
            f"{USED} The server's disk is full.",
        ),
    ],
)
def test_a_missing_reference_and_then_another_error(
    started, monkeypatch, error, crashed, reason
):
    """What the worker makes of both at once. The log has what was missing
    when the reason doesn't."""

    def job(ctx):
        """Meet the one, go on, and end with the other."""
        swallowed(LECTORS)()
        raise error

    monkeypatch.setattr(fake, "sync_groups", job)
    status, events, result = perform(started())
    assert (status, result.status) == (1, "failed")
    assert (result.reason, result.crashed) == (reason, crashed)
    logged = [each.msg for each in events if isinstance(each, Log)]
    assert logged == ([USED] if crashed else [])


def test_a_disk_that_is_full_after_the_job_is_not_reached(started, monkeypatch):
    """A step that lacked something publishes nothing, so Sync's own trouble
    with that can't come on top."""

    def full(datasets):
        """As Sync's own code would meet it."""
        raise FULL

    monkeypatch.setattr(Datasets, "publish", full)
    monkeypatch.setattr(fake, "sync_groups", lambda ctx: swallowed(LECTORS)())
    _, _, result = perform(started())
    assert (result.reason, result.crashed) == (USED, False)
    monkeypatch.setattr(fake, "sync_groups", lambda ctx: None)
    _, _, result = perform(started_again(started))
    assert (result.reason, result.crashed) == ("The server's disk is full.", False)


def started_again(started):
    """Another step, once the first has ended."""
    queue.finish(Step.objects.get(state=State.RUNNING), State.FAILED, NOW)
    return started()


def test_a_service_that_has_no_such_id(started, told):
    """It is stored, the administrators are told once, and the step fails."""
    del fake.UPSTREAM["choir"]
    step = started()
    assert "'Google Group choir'" in perform(step)[2].reason
    assert references_missing() == {CHOIR}
    assert fake.WRITTEN == ["r2"]
    # This test's own transaction kept the message until now.
    assert len(told("google_group", "choir")) == 1
    assert told("google_group", "choir") == []


def references_missing():
    """What the pages show as missing."""
    return set(references.broken({CHOIR, LECTORS}).missing)


def test_a_preview_says_it_and_stores_nothing(started):
    """It fails as a run would, for the record it is of."""
    del fake.ROSTERS["ps_ministry"][1]
    step = started(preview=True)
    status, _, result = perform(step)
    assert (status, result.reason, result.crashed) == (1, USED, False)
    fake.ROSTERS["ps_ministry"][1] = set()
    del fake.UPSTREAM["choir"]
    assert "Google Group choir is no longer found" in perform(step)[2].reason
    assert references.broken({CHOIR}) is None
    ctx = ctx_of(step)
    found = {"choir": Found("choir@example.org")}
    ctx.saw("google_group", found, asked=timezone.now(), complete=True)
    assert references.names({CHOIR}) == {}


def ctx_of(step):
    """A step's ``ctx``, whose events go nowhere."""
    return context_for(step, Outbox(lambda line: None))


def test_a_job_stores_what_a_service_calls_things(started):
    """A download passes all its names on at once."""
    ctx = ctx_of(started())
    found = {2: Found("Ushers"), 3: Found("Choir")}
    ctx.saw("ps_ministry", found, asked=timezone.now(), complete=True)
    assert references.name(Use("ps_ministry", 2)) == "Ushers"
    assert references_missing() == {LECTORS}


@pytest.mark.parametrize("error", [PermissionError(), StepFailed("x"), KeyError("x")])
def test_what_says_nothing_of_the_entity_passes(started, error):
    """A refusal or an outage makes nothing missing."""
    ctx = ctx_of(started())
    with (
        pytest.raises(type(error)) as caught,
        ctx.looking_up("google_group", "choir", gone=fake.no_such_group),
    ):
        raise error
    assert caught.value is error
    assert references.broken({CHOIR}) is None


def test_an_error_that_is_it_already_passes(started):
    """Another entity's, from inside the block: ``gone`` isn't asked."""
    ctx = ctx_of(started())
    with (
        pytest.raises(MissingReference, match="Ministry 1"),
        ctx.looking_up("google_group", "choir", gone=lambda error: True),
    ):
        raise MissingReference(*LECTORS)
    assert references.broken({CHOIR}) is None


def test_a_full_disk_or_a_clock_put_back_hides_nothing(started, monkeypatch):
    """What can't be stored is still missing."""
    ctx = ctx_of(started())

    def full(*args, **options):
        """As SQLite says it."""
        raise DatabaseError("database or disk is full")

    def look():
        """The service has no such group."""
        with (
            pytest.raises(MissingReference, match="Google Group choir"),
            ctx.looking_up("google_group", "choir", gone=fake.no_such_group),
        ):
            raise fake.NoSuchGroup

    with monkeypatch.context() as patched:
        patched.setattr(names, "saw", full)
        look()
    assert references.broken({CHOIR}) is None
    ctx = ctx_of(Step.objects.get(state=State.RUNNING))
    now = timezone.now()
    times = iter([now + timedelta(hours=1)])
    with monkeypatch.context() as patched:
        patched.setattr(context.timezone, "now", lambda: next(times, now))
        look()
    assert references_missing() == {CHOIR}


def busy():
    """SQLite's error while another process holds the database's lock."""
    cause = sqlite3.OperationalError("database is locked")
    cause.sqlite_errorcode = sqlite3.SQLITE_BUSY
    error = OperationalError("database is locked")
    error.__cause__ = cause
    return error


def test_a_job_waits_for_a_locked_database(started, monkeypatch):
    """What it stores comes through once the lock is gone."""
    ctx = ctx_of(started())
    saw, tries = names.saw, []

    def locked(*args, **options):
        """Twice, then no more."""
        tries.append(args)
        if len(tries) < 3:
            raise busy()
        saw(*args, **options)

    monkeypatch.setattr(names, "saw", locked)
    found = {2: Found("Ushers")}
    ctx.saw("ps_ministry", found, asked=timezone.now(), complete=False)
    assert len(tries) == 3
    assert references.name(Use("ps_ministry", 2)) == "Ushers"


def test_only_the_first_missing_one_waits_for_a_locked_database(
    started, monkeypatch, caplog
):
    """Hundreds would each wait, and say nothing meanwhile."""
    lines, tries = [], []
    ctx = context_for(started(), Outbox(lines.append))
    monkeypatch.setattr(context, "STATE_WAIT", 0)

    def locked(*args, **options):
        """All the time."""
        tries.append(args)
        raise busy()

    monkeypatch.setattr(names, "saw", locked)
    for group in ("choir", "ushers"):
        before = len(lines)
        ctx._outbox.flush()
        with (
            pytest.raises(MissingReference, match=group),
            ctx.looking_up("google_group", group, gone=fake.no_such_group),
        ):
            raise fake.NoSuchGroup
        ctx._outbox.flush()
        assert any(b"heartbeat" in line for line in lines[before:])
    assert len(tries) == 1
    assert caplog.messages.count("Sync couldn't store what is missing.") == 1


def test_a_dropped_stop_is_raised_again(started):
    """As by every other use of ``ctx``."""

    def check():
        """What ``Outbox.check`` does after a stop."""
        raise Stopped

    ctx = ctx_of(started(preview=True))
    ctx._outbox.check = check
    with pytest.raises(Stopped):
        ctx.saw("ps_ministry", {}, asked=timezone.now(), complete=False)
    with (
        pytest.raises(Stopped),
        ctx.looking_up("google_group", "choir", gone=fake.no_such_group),
    ):
        pass


# ---- The message -------------------------------------------------------------


@pytest.fixture
def told(monkeypatch, django_capture_on_commit_callbacks):
    """``names.saw``'s answer that some things are gone; returns the messages
    it sent the administrators."""
    sent = []
    monkeypatch.setattr(notify, "send", lambda *message: sent.append(message))

    def call(kind, *gone, found=None):
        """The service says so now."""
        sent.clear()
        with django_capture_on_commit_callbacks(execute=True):
            names.saw(
                kind,
                found or {},
                asked=timezone.now(),
                complete=found is not None,
                gone=gone,
            )
        return list(sent)

    return call


def test_one_message_when_it_goes_missing(told):
    """Not at every answer after that, but again if it was found between."""
    saved()
    others = {2: Found("Ushers"), 3: Found("Choir")}
    everything = {1: Found("Lectors"), **others}
    assert told("ps_ministry", found=everything) == []
    message = (
        logging.WARNING,
        "Ministry 1 ('Lectors') can't be found",
        f"Ministry 1 ('Lectors') is {GONE}. It is used by rule 'Google Group choir' "
        f"(Google Groups). {AFTER}",
    )
    assert told("ps_ministry", 1) == [message]
    assert told("ps_ministry", 1) == []
    assert told("ps_ministry", found=others) == []
    assert told("ps_ministry", found=everything) == []
    assert told("ps_ministry", found=others) == [message]


def test_what_goes_missing_together_makes_one_message(told):
    """An account that loses its access loses everything it had."""
    saved()
    ((_, subject, body),) = told("ps_ministry", 1, 2, 3)
    assert subject == "3 things that Sync's settings use can't be found"
    assert body.count(GONE) == 3


def test_only_what_is_in_use_makes_a_message(told):
    """An older revision keeps its name, but no rule fails for it."""
    saved()
    later = copy.deepcopy(GROUPS.documents[0])
    later["rules"][0]["sources"][0]["ministries"] = [2]
    saved(later, number=2)
    assert told("ps_ministry", 1) == []
    assert len(told("ps_ministry", 1, 2)) == 1


def test_what_is_used_again_makes_its_message_then(told):
    """It went missing while nothing used it. Now an older revision is back."""
    saved()
    without = copy.deepcopy(GROUPS.documents[0])
    without["rules"][0]["sources"][0]["ministries"] = [2]
    saved(without, number=2)
    assert told("ps_ministry", 1) == []
    saved(number=3)
    assert len(told("ps_ministry", 1)) == 1
    assert told("ps_ministry", 1) == []


@pytest.mark.parametrize("error", [OSError, Stopped])
def test_a_message_that_didnt_go_is_sent_with_the_next_answer(told, monkeypatch, error):
    """What the service said is stored all the same. Any answer about the kind
    will do."""

    def broken(*message):
        """No way to send it."""
        raise error

    saved()
    with monkeypatch.context() as patched:
        patched.setattr(notify, "send", broken)
        with suppress(Stopped):
            told("ps_ministry", 1)
    row = names.rows_of({LECTORS})[LECTORS]
    assert row.missing_since and not row.told_at
    with_ushers = told("ps_ministry", found={2: Found("Ushers"), 3: Found("x")})
    assert len(with_ushers) == 1
    assert told("ps_ministry", 1) == []


def test_one_found_while_the_message_goes_out_isnt_told_of(told, monkeypatch):
    """When it goes missing again, that is another message."""
    saved()

    def send(*message):
        """The service shows it again in this moment."""
        EntityName.objects.filter(key="1").update(missing_since=None)

    with monkeypatch.context() as patched:
        patched.setattr(notify, "send", send)
        told("ps_ministry", 1)
    assert names.rows_of({LECTORS})[LECTORS].told_at is None
    assert len(told("ps_ministry", 1)) == 1


def test_answers_at_the_same_time_make_one_message(file_database, monkeypatch):  # noqa: F811
    """Of the threads of one process."""
    saved()
    sent = []
    monkeypatch.setattr(notify, "send", lambda *message: sent.append(message))
    gate = threading.Barrier(4)

    def ask():
        """Each has its own connection."""
        gate.wait()
        try:
            names.saw("ps_ministry", {}, asked=timezone.now(), complete=False, gone=[1])
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:
        for asked in [pool.submit(ask) for _ in range(4)]:
            asked.result()
    assert len(sent) == 1


def test_settings_are_named_too():
    """For a reference that is in no record."""
    tree = registry.tree("calendars")
    document = {"domains": [], "calendars": [{"id": "c1", "calendar": "Hall@x.org"}]}
    wanted = Use("calendar", "hall@X.org")
    assert missing.users(document, tree, wanted) == ["calendar 'Calendar Hall@x.org'"]
    (field,) = [child for child in tree.children if child.name == "calendars"]
    (reference,) = [child for child in field.item.children if child.name == "calendar"]
    group = dataclasses.replace(tree, children=[reference])
    assert missing.users({"calendar": "Hall@x.org"}, group, wanted) == [
        "the module's settings"
    ]
