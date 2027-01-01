"""Something that config refers to is missing (modules spec, Missing
references; #2217): the step fails and names it, and the administrators get
one message. Everything here is made up.
"""

import copy
import dataclasses
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import OperationalError
from django.utils import timezone
from django.utils.module_loading import import_string

from parishkit.sync import notify
from parishkit.sync.jobs.errors import StepFailed
from parishkit.sync.jobs.missing import MissingReference, reported
from parishkit.sync.modules import missing, names, registry, schema
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.settings.base import SYNC_MODULES

from .fake_module import missing as fake
from .fake_module.planned import PATHS, GroupsConfig
from .references_gone import GROUPS, WORLDS, check
from .revisions import plant_revision

GONE = "no longer found in ParishSoft, or no longer shared with Sync's account"
CHOIR = Use("google_group", "choir")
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


@pytest.mark.parametrize("path", [*SYNC_MODULES, f"{fake.HERE}.GROUPS"])
def test_a_module_never_takes_what_is_missing_for_empty(settings, path):
    """Each installed module that refers to anything, for each thing it can
    refer to. One without a ``World`` fails here: see ``references_gone.py``."""
    settings.SYNC_MODULES = list(dict.fromkeys([*SYNC_MODULES, path]))
    module = import_string(path).name
    if schema.reference_kinds(registry.tree(module)):
        check(module, WORLDS[path])


@pytest.mark.parametrize(
    "path, why",
    [("RECKLESS", "its rule changed something"), ("TIMID", "the others stopped")],
)
def test_that_check_finds_a_module_that_does_it_wrong(settings, path, why):
    """One that removes people, and one that stops at the first rule."""
    settings.SYNC_MODULES = [f"{fake.HERE}.{path}"]
    with pytest.raises(AssertionError, match=why):
        check("google-groups", GROUPS)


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


def test_a_preview_names_the_record_it_is_of():
    """Another rule's use of the same thing says nothing about the edits."""
    document = copy.deepcopy(GROUPS.documents[0])
    document["rules"][1]["sources"][0]["ministries"] = [1]
    config = GroupsConfig.model_validate(document)
    both = step(swallowed(LECTORS), config=config).reason
    assert both.endswith("'Google Group choir', rule 'Google Group ushers'.")
    assert step(swallowed(LECTORS), "r1", config).reason == USED


def test_a_reason_of_the_jobs_own_stays():
    """Together with what was missing, and its place in the code."""
    cause = ValueError()

    def job():
        """Catch the one, then fail with the other."""
        swallowed(LECTORS)()
        raise StepFailed("Google refused.") from cause

    failed = step(job)
    assert failed.reason == f"Google refused. {USED}"
    assert failed.__cause__ is cause


def test_a_group_of_them_is_a_failure_too():
    """As a task group makes one of what its tasks raise."""
    group = raises(
        lambda: BaseExceptionGroup(
            "", [MissingReference(*LECTORS), StepFailed("Google refused.")]
        )
    )
    assert step(group).reason == f"Google refused. {USED}"


@pytest.mark.parametrize(
    "error",
    [
        KeyError("x"),
        ExceptionGroup("", [MissingReference(*LECTORS), KeyError("x")]),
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

    class Stop(BaseException):
        """As the worker's."""

    config = GroupsConfig.model_validate(GROUPS.documents[0])
    with (
        django_assert_num_queries(0),
        pytest.raises(Stop),
        reported("google-groups", config),
    ):
        swallowed(LECTORS)()
        raise Stop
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
    """ "4417" is no ministry, and would never be found."""
    with pytest.raises(TypeError):
        MissingReference("ps_ministry", "4417")
    assert str(MissingReference("ps_ministry", 4417)) == "Ministry 4417"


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


def test_trouble_with_the_message_undoes_nothing(told, monkeypatch):
    """What the service said is stored all the same."""

    def broken(*message):
        """No way to send it."""
        raise OSError

    saved()
    monkeypatch.setattr(notify, "send", broken)
    told("ps_ministry", 1)
    assert names.rows_of({LECTORS})[LECTORS].missing_since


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
