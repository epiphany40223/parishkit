"""Previews: asking for one, its result and how long that is kept (jobs spec,
Preview runs; #2214 task 9), against the planned modules. Nothing here starts
a process."""

import ast
import json
import logging
from datetime import timedelta
from pathlib import Path

import pytest

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.jobs import history, previews, queue
from parishkit.sync.jobs.catalog import entries
from parishkit.sync.jobs.models import (
    Kind,
    PreviewDocument,
    PreviewResult,
    Run,
    State,
    Step,
)
from parishkit.sync.jobs.protocol import TEXT, Change, Progress
from parishkit.sync.jobs.supervise import Live
from parishkit.sync.logbook.models import LogRecord
from parishkit.sync.modules import registry, storage
from parishkit.sync.modules.models import ConfigRevision, ModuleState
from parishkit.sync.secrets import credentials, slots

from .planned_jobs import CALENDARS, DOWNLOAD, GROUPS, NOW, turn_on
from .test_jobs_scheduler import nothing_real, sent, stage  # noqa: F401

pytestmark = pytest.mark.usefixtures("planned", "maintenance_flag")
PAT, SAM = "pat@example.org", "sam@example.org"
RULE = {"group": "lectors@example.org", "enabled": True, "notify": "", "sources": []}
MODULE = GROUPS.module
MINUTE, DAY = timedelta(minutes=1), timedelta(hours=24)
YAN = "Yan Example"
CHANGES = (Change("Add a member", YAN, "Yan is a lector."),)
# The real one, for the test of it.
MISSING = previews.missing_credential


@pytest.fixture(autouse=True)
def filled(monkeypatch):
    """Every slot has its credential, but where a test says otherwise."""
    monkeypatch.setattr(previews, "missing_credential", lambda module: "")


@pytest.fixture
def rule():
    """A stored rule's id."""
    return storage.add_record(MODULE, "rules", RULE, actor=PAT)[1]


def edit(rule, **fields):
    """A change of that rule, as its page sends it now."""
    base = storage.record_base(MODULE, rule)
    return storage.edit_record(MODULE, "rules", rule, {**RULE, **fields}, base=base)


def ask(rule, actor=PAT, now=NOW, **fields):
    """Ask for a Preview of that rule with these changes."""
    return previews.ask(storage.draft(edit(rule, **fields)), actor, now)


def play_out(play, **end):
    """Let a Preview's steps run, and the last one end like this."""
    for values in ({}, end):
        play.look(10)
        play.threads[-1].end(**values)
    play.look(10)


# ---- The edits ---------------------------------------------------------------


def test_a_draft_is_what_a_save_would_store(rule):
    """And nothing is stored by it."""
    change = edit(rule, notify="office@example.org")
    draft = storage.draft(change)
    assert ConfigRevision.objects.filter(module=MODULE).count() == 2
    assert (draft.record, draft.number) == (rule, 2)
    saved = storage.write(MODULE, change.apply, actor=PAT, kind=change.kind)
    assert saved.document == draft.document
    assert previews.current_mark(MODULE, rule) == draft.mark


def test_a_draft_is_refused_as_the_save_would_be(rule, maintenance_flag):
    """Each in the words that the form shows."""
    stale = storage.edit_record(MODULE, "rules", rule, RULE, base=1)
    with pytest.raises(storage.OutOfDate):
        storage.draft(stale)
    with pytest.raises(storage.Invalid) as wrong:
        storage.draft(edit(rule, enabled="perhaps"))
    assert list(wrong.value.errors) == ["rules.0.enabled"]
    again = storage.edit_new(MODULE, "rules", RULE, record_id=rule)
    with pytest.raises(storage.Refused, match="added already"):
        storage.draft(again)
    maintenance_flag.touch()
    with pytest.raises(storage.Refused) as refused:
        storage.draft(edit(rule))
    assert refused.value.code == "maintenance"


def test_problems_of_another_part_refuse_it(rule, monkeypatch):
    """A save may leave them, but no job runs with them."""
    titled = storage.Invalid({"leader_roles": "No."}, {"leader_roles": "x"})

    def fails(manifest, tree, document):
        """Another part was wrong before."""
        raise titled

    monkeypatch.setattr(
        storage, "applied", lambda *a, **k: (storage.newest(MODULE), {}, {}, None)
    )
    monkeypatch.setattr(storage, "validated", fails)
    with pytest.raises(storage.Refused, match="Leader roles.*Fix them first"):
        storage.draft(edit(rule))


def test_the_mark_is_of_what_would_be_saved(rule):
    """Not of how it is spelled, nor of other records. But the module's own
    fields count, as the job goes by them."""
    mark = storage.draft(edit(rule)).mark
    spelled = dict(reversed(RULE.items()))
    base = storage.record_base(MODULE, rule)
    same = storage.edit_record(MODULE, "rules", rule, spelled, base=base)
    assert storage.draft(same).mark == mark
    assert storage.draft(edit(rule, enabled=False)).mark != mark
    other = {**RULE, "group": "ushers@example.org"}
    storage.add_record(MODULE, "rules", other, actor=SAM)
    assert storage.draft(edit(rule)).mark == mark
    base = storage.module_base(MODULE)
    storage.save(MODULE, {"leader_roles": ["Chair"]}, actor=SAM, base=base)
    assert storage.draft(edit(rule)).mark != mark


# ---- Asking ------------------------------------------------------------------


def test_it_is_queued_with_its_data_and_audited(rule):
    """Also for a module that is off, without what is in the record."""
    run = ask(rule, notify="office@example.org")
    assert (run.kind, run.actor) == (Kind.PREVIEW, PAT)
    steps = run.steps.order_by("position")
    assert [(queue.key_of(step), step.preview) for step in steps] == [
        (DOWNLOAD, True),
        (GROUPS, True),
    ]
    document = PreviewDocument.objects.get(run=run)
    assert (document.record, document.config_version) == (rule, 1)
    assert document.document["rules"][0]["notify"] == "office@example.org"
    record = AuditRecord.objects.get(action="module.preview")
    assert (record.actor, record.target) == (PAT, MODULE)
    assert record.details == {"run": run.pk, "record": rule}
    assert storage.newest(MODULE).document["rules"][0]["notify"] == ""


def test_one_at_a_time_in_each_module(rule):
    """Whoever asked, and whichever record it is of."""
    first = ask(rule)
    with pytest.raises(storage.Refused, match="Your Preview of this module is still"):
        ask(rule)
    with pytest.raises(storage.Refused, match=f"{PAT}'s Preview .*run {first.pk}"):
        ask(rule, SAM)
    assert Run.objects.count() == 1
    base = storage.module_base("calendars")
    other = storage.draft(storage.edit_module("calendars", {}, base=base))
    previews.ask(other, SAM, NOW)
    queue.cancel(first, SAM, NOW)
    assert ask(rule, SAM).pk > first.pk


def test_one_that_could_not_be_stopped_holds_up_no_other(rule):
    """It has no end until Sync is restarted."""
    ask(rule)
    queue.stick(queue.start_next(NOW, 1), State.TIMED_OUT, NOW)
    assert ask(rule).ended_at is None


def test_a_credential_that_is_missing_refuses_it(rule, monkeypatch):
    """Its own or its data's, before anything runs."""
    monkeypatch.setattr(previews, "missing_credential", MISSING)
    with pytest.raises(storage.Refused, match="ParishSoft download has no credential"):
        ask(rule)
    value = {"key": "ps-api-key-0123456789abcdef"}
    key, _ = credentials.save("api_key", value, label="PS", actor=PAT)
    slots.bind(slots.CORE, "parishsoft", key, actor=PAT)
    with pytest.raises(storage.Refused, match="Google Groups has .* Google Workspace"):
        ask(rule)
    assert not Run.objects.exists()


def test_only_a_previews_context_gets_credentials_of_a_module_that_is_off():
    """By the source: no other file even names ``for_preview``, which is
    accepted only by its name, and the context passes on what the step's own
    row says."""
    source = Path(slots.__file__).parents[1]
    texts = {
        str(path.relative_to(source)): path.read_text()
        for path in source.rglob("*.py")
        if "for_preview" in path.read_text()
    }
    assert sorted(texts) == ["jobs/context.py", "secrets/slots.py"]
    calls = [
        ast.unparse(node)
        for node in ast.walk(ast.parse(texts["jobs/context.py"]))
        if isinstance(node, ast.Call)
    ]
    passed = [each for each in calls if each.startswith("slots.value_for(")]
    assert passed == ["slots.value_for(owner, name, for_preview=self._preview)"]
    made = [each for each in calls if each.startswith("Credentials(")]
    assert made == ["Credentials(manifest, outbox, preview)"]
    built = [each for each in calls if each.startswith("Context(")]
    assert len(built) == 1 and "preview=step.preview," in built[0]
    with pytest.raises(TypeError):
        slots.value_for(MODULE, "google", True)


# ---- Its end and its result --------------------------------------------------


def test_what_it_would_do_is_kept_and_its_document_is_not(stage, rule):  # noqa: F811
    """With how many more there were."""
    run = ask(rule)
    play_out(stage(), changes=CHANGES, changes_dropped=1200)
    found = previews.shown(MODULE, rule, NOW + MINUTE)
    assert (found.run, found.dropped) == (run, 1200)
    assert found.changes == [["Add a member", YAN, "Yan is a lector."]]
    assert found.run.outcome == State.SUCCEEDED
    assert not PreviewDocument.objects.exists()
    assert previews.shown(MODULE, "", NOW) is None


def test_one_that_failed_keeps_no_list(stage, rule):  # noqa: F811
    """It would be only the start of one."""
    ask(rule)
    play_out(stage(), state=State.FAILED, reason="No answer.", changes=CHANGES)
    found = previews.shown(MODULE, rule, NOW)
    assert (found.changes, found.run.outcome) == ([], State.FAILED)


def test_the_words_of_a_list_are_limited(rule):
    """Each, where it is read from the job."""
    long = Change("a" * 5000, "b" * 5000, "c" * 5000)
    for name in ("what", "whom", "why"):
        assert len(getattr(long, name)) == TEXT[name] <= 500


@pytest.mark.parametrize("state", [State.SUCCEEDED, State.FAILED])
def test_no_name_reaches_the_log_or_a_notification(
    stage,  # noqa: F811
    sent,  # noqa: F811
    rule,
    caplog,
    state,
    django_capture_on_commit_callbacks,
):
    """Not even if the module puts one where none belongs."""
    caplog.set_level(logging.DEBUG)
    ask(rule)
    words = {"reason": f"No {YAN}."} if state == State.FAILED else {}
    with django_capture_on_commit_callbacks(execute=True):
        play_out(
            stage(), state=state, summary=f"Added {YAN}.", changes=CHANGES, **words
        )
    assert queue.PRIVATE in caplog.text
    assert YAN not in caplog.text and YAN not in str(sent)
    assert not LogRecord.objects.filter(message__contains=YAN).exists()


def test_a_download_that_fails_ends_it_without_its_words_in_the_log(
    stage,  # noqa: F811
    rule,
    caplog,
    django_capture_on_commit_callbacks,
):
    """The job behind it is skipped, which is logged too."""
    ask(rule)
    play = stage()
    play.look()
    play.threads[-1].end(State.FAILED, reason=f"No {YAN}.")
    with django_capture_on_commit_callbacks(execute=True):
        play.look(10)
    assert YAN in Step.objects.get(module=MODULE).reason
    assert "Skipped: " in caplog.text and YAN not in caplog.text


def test_a_day_after_its_end_it_is_neither_shown_nor_kept(stage, rule):  # noqa: F811
    """Not shown even where nothing has deleted it, as in a database that was
    restored. The steps' own words go too, and the run stays."""
    run = ask(rule)
    play = stage()
    play.look()
    play.threads[-1].live = Live(Progress(f"At {YAN}", 1, None, "", ""))
    play_out(play, summary=f"Added {YAN}.", changes=CHANGES)
    run.refresh_from_db()
    ended = run.ended_at
    assert previews.shown(MODULE, rule, ended + DAY - MINUTE)
    assert previews.shown(MODULE, rule, ended + DAY) is None
    assert PreviewResult.objects.exists()
    play.look(DAY.total_seconds() - 60)
    assert PreviewResult.objects.exists()
    play.look(60)
    assert not PreviewResult.objects.exists()
    assert YAN not in json.dumps(list(Step.objects.values()), default=str)
    assert Run.objects.get() == run


def test_a_clock_that_was_put_back_keeps_none_for_long(stage, rule):  # noqa: F811
    """An end that is still to come is no reason to go on showing it."""
    ask(rule)
    play_out(stage(), changes=CHANGES)
    Run.objects.update(ended_at=NOW + 300 * DAY)
    assert previews.shown(MODULE, rule, NOW) is None
    assert previews.forget_old(NOW) == 1


def test_a_pass_with_nothing_to_delete_takes_no_lock(rule, django_assert_num_queries):
    """Only one look: a transaction would hold up every other writer."""
    ask(rule)
    with django_assert_num_queries(1):
        assert previews.forget_old(NOW) == 0


def test_the_next_one_of_a_record_takes_its_place(stage, rule):  # noqa: F811
    """As soon as it is asked for. Another record's stays."""
    other = storage.add_record(
        MODULE, "rules", {**RULE, "group": "ushers@example.org"}, actor=PAT
    )[1]
    play = stage()
    for each in (rule, other):
        previews.ask(storage.draft(edit_of(each)), PAT, play.now())
        play_out(play, summary=f"Added {YAN}.", changes=CHANGES)
    previews.ask(storage.draft(edit_of(rule)), SAM, play.now())
    assert previews.shown(MODULE, rule, play.now()).changes == []
    assert previews.shown(MODULE, other, play.now()).changes != []
    with_words = Step.objects.exclude(summary="")
    assert [step.run.preview_result.record for step in with_words] == [other]


def edit_of(rule):
    """The stored rule, unchanged."""
    _, stored = storage.find(storage.newest(MODULE).document, "rules", rule)
    fields = {name: value for name, value in stored.items() if name != "id"}
    return edit(rule, **fields)


# ---- Beside the other runs, an update and a restart --------------------------


def test_it_never_makes_a_due_job_skipped(rule):
    """That waits in line, for the Preview's own length."""
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW)
    ask(rule)
    queue.start_next(NOW, 1)
    due = queue.tick(NOW + timedelta(hours=1))
    assert {step.state for step in due.steps.all()} == {State.QUEUED}
    assert queue.start_next(NOW + timedelta(hours=1), 1) is None


def test_it_waits_through_an_update(rule, stage, maintenance_flag):  # noqa: F811
    """It is refused during one. One that waits stays over the restart, and
    goes on once the update has ended."""
    run = ask(rule)
    maintenance_flag.touch()
    with pytest.raises(storage.Refused):
        storage.draft(edit(rule))
    play = stage()
    play.look()
    assert play.threads == []
    maintenance_flag.unlink()
    play.look(10)
    assert [thread.order.run for thread in play.threads] == [run.pk]


@pytest.mark.parametrize("gone", [False, True])
def test_an_update_that_changes_the_settings_ends_it(rule, settings, gone):
    """Its document is of the old version, which no upgrade was made for."""
    run = ask(rule)
    PreviewDocument.objects.update(config_version=7)
    if gone:
        PreviewDocument.objects.update(module="gone")
    assert queue.start_next(NOW, 1) is None
    run.refresh_from_db()
    assert run.outcome == State.SKIPPED
    assert {step.reason for step in run.steps.all()} == {queue.OUTDATED}
    assert previews.shown(MODULE, rule, NOW).run == run
    assert not PreviewDocument.objects.exists()


def test_after_a_restart_while_it_ran_it_is_interrupted(rule):
    """Its document goes, and what it was of stays to be shown."""
    ask(rule)
    queue.start_next(NOW, 1)
    queue.settle(NOW + MINUTE)
    found = previews.shown(MODULE, rule, NOW + MINUTE)
    assert found.run.outcome == State.INTERRUPTED
    assert not PreviewDocument.objects.exists()
    assert ask(rule, now=NOW + MINUTE)


def test_it_changes_nothing_that_the_job_remembers(rule):
    """Neither its clock nor its crashes, and the module stays off."""
    ask(rule)
    for _ in range(2):
        queue.finish(queue.start_next(NOW, 1), State.SUCCEEDED, NOW)
    entry = entries()[GROUPS]
    assert not entry.on and not entry.paused
    assert not ModuleState.objects.filter(enabled=True).exists()


def test_the_dashboards_recent_runs_leave_it_out(rule):
    """They show how the jobs do. The history has it."""
    run = ask(rule)
    queue.cancel(run, PAT, NOW)
    assert history.latest(entries()) == []
    real = queue.run_now
    turn_on(CALENDARS)
    other = real(CALENDARS, PAT, NOW)
    queue.cancel(other, PAT, NOW)
    assert [row["run"] for row in history.latest(entries())] == [other]


def test_registry_gives_each_module_a_first_job():
    """Which a Preview runs, whatever else the module has."""
    for manifest in registry.all():
        assert previews.first_job(manifest.name).job == manifest.jobs[0].name
