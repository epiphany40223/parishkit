"""Previews: asking for one, its result and how long that is kept (jobs spec,
Preview runs; #2214 task 9), against the planned modules. Nothing here starts
a process."""

import ast
import dataclasses
import json
import logging
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone

from parishkit.sync import jobs
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.jobs import alerts, datasets, history, previews, queue
from parishkit.sync.jobs.catalog import entries
from parishkit.sync.jobs.models import (
    JobClock,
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

from .planned_jobs import (
    CALENDARS,
    DOWNLOAD,
    GROUPS,
    NOW,
    ROSTERS,
    planted,
    turn_on,
)
from .revisions import rewrite_revision
from .test_jobs_scheduler import nothing_real, sent, stage  # noqa: F401

pytestmark = pytest.mark.usefixtures("planned", "maintenance_flag")
PAT, SAM = "pat@example.org", "sam@example.org"
RULE = {"group": "lectors@example.org", "enabled": True, "notify": "", "sources": []}
MODULE = GROUPS.module
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(hours=24)
YAN = "Yan Example"
CHANGES = (Change("Add a member", YAN, "Yan is a lector."),)
# The real one, for the test of it.
MISSING = previews.missing_credential


@pytest.fixture(autouse=True)
def filled(monkeypatch):
    """Every slot has its credential, but where a test says otherwise."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")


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


def stored(**fields):
    """Put values into the stored rule that no save would: None leaves one out."""
    revision = storage.newest(MODULE)
    kept = revision.document["rules"][0] | fields
    revision.document["rules"][0] = {
        name: value for name, value in kept.items() if value is not None
    }
    rewrite_revision(revision)


def test_a_problem_that_the_record_had_before_is_marked_in_the_form(rule):
    """A save leaves it, as it adds none. A Preview can't run with it, and it
    isn't another part's."""
    stored(enabled="perhaps")
    change = edit(rule, enabled="perhaps", notify="office@example.org")
    with pytest.raises(storage.Invalid) as wrong:
        storage.draft(change)
    assert list(wrong.value.errors) == list(wrong.value.types) == ["rules.0.enabled"]
    other = {**RULE, "group": "ushers@example.org"}
    added = storage.edit_new(MODULE, "rules", other, record_id="b" * 12)
    with pytest.raises(storage.Refused, match="Other settings of this module"):
        storage.draft(added)
    whole = storage.edit_module(MODULE, {}, base=storage.module_base(MODULE))
    with pytest.raises(storage.Refused, match="Other settings of this module"):
        storage.draft(whole)


def test_a_copy_is_refused_once_its_source_has_changed(rule):
    """As its save is: the page shows the old one."""
    data = {**RULE, "group": "ushers@example.org"}
    base = storage.record_base(MODULE, rule)
    new = {"record_id": "b" * 12, "source": (rule, base)}
    assert storage.draft(storage.edit_new(MODULE, "rules", data, **new))
    storage.save_record(
        MODULE, "rules", rule, {**RULE, "enabled": False}, actor=SAM, base=base
    )
    with pytest.raises(storage.OutOfDate):
        storage.draft(storage.edit_new(MODULE, "rules", data, **new))


def test_a_field_that_an_update_added_makes_nothing_out_of_date(rule):
    """What is saved is read with its default, as a save reads it."""
    stored(notify=None)
    assert "notify" not in storage.newest(MODULE).document["rules"][0]
    draft = storage.draft(edit(rule))
    assert draft.document["rules"][0]["notify"] == ""
    assert previews.current_mark(MODULE, rule) == draft.mark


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
    with pytest.raises(storage.Refused, match="Your Preview of this module is under"):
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
    with pytest.raises(
        storage.Refused, match="ParishSoft download has no ParishSoft key"
    ):
        ask(rule)
    value = {"key": "ps-api-key-0123456789abcdef"}
    key, _ = credentials.save("api_key", value, label="PS", actor=PAT)
    slots.bind(slots.CORE, "parishsoft", key, actor=PAT)
    with pytest.raises(storage.Refused, match="Groups has no Google Workspace cred"):
        ask(rule)
    assert not Run.objects.exists()


def test_a_page_sees_only_that_a_credential_is_chosen(monkeypatch):
    """To open it, and so to find that it can't be read, is for the press."""
    monkeypatch.setattr(previews, "missing_credential", MISSING)
    module = DOWNLOAD.module
    assert "has no ParishSoft key" in previews.lacking(module)
    value = {"key": "ps-api-key-0123456789abcdef"}
    key, _ = credentials.save("api_key", value, label="PS", actor=PAT)
    slots.bind(slots.CORE, "parishsoft", key, actor=PAT)
    opened, unreadable = [], slots.SlotStatus(slots.UNREADABLE)
    monkeypatch.setattr(slots, "status", lambda *a: opened.append(a) or unreadable)
    assert previews.lacking(module) == "" and opened == []
    assert "has no ParishSoft key that it can use." in previews.refusal(module).message
    assert opened == [(slots.CORE, "parishsoft")]
    # Chosen when the slot took its kind, which it no longer does.
    slot = dataclasses.replace(
        slots.declared(slots.CORE, "parishsoft"), kinds=("slack_token",)
    )
    monkeypatch.setattr(slots, "declared", lambda *_: slot)
    assert "has no ParishSoft key" in previews.lacking(module)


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


def test_one_that_left_something_behind_keeps_no_list(stage, rule):  # noqa: F811
    """It reported success, and counts as failed."""
    ask(rule)
    play_out(stage(), stuck=True, reason="Left behind.", changes=CHANGES)
    assert previews.shown(MODULE, rule, NOW).changes == []


def test_a_list_of_the_download_is_not_the_previews(stage, rule):  # noqa: F811
    """Only the module's own job says what would change."""
    ask(rule)
    play = stage()
    play.look()
    play.threads[-1].end(changes=CHANGES)
    play.look(10)
    assert previews.shown(MODULE, rule, NOW).changes == []


# Where a log or a notification is made in words of its own, and what those are.
OWN_WORDS = {
    # A stop's: its kind, and its limit.
    ("supervise.py", "_record"),
    # It returns the reason, and logs how the process ended.
    ("supervise.py", "_judge"),
    # In the job's process: which ministry or group is missing, and for which rules.
    ("missing.py", "reported"),
    # It hands a stop's on, and logs a fault of its own.
    ("supervise.py", "_supervise"),
}


def says(node):
    """Whether this is a call that logs or tells something."""
    if not isinstance(node, ast.Call):
        return False
    called = ast.unparse(node.func)
    return called.startswith("LOGGER.") or called in (
        "alert",
        "tell",
        "notify.send",
    )


def bare(node):
    """A step's words below this that don't go through ``told``."""
    if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("told"):
        return
    name = getattr(node, "attr", getattr(node, "id", None))
    if name in ("reason", "summary") and isinstance(node.ctx, ast.Load):
        yield ast.unparse(node)
    for child in ast.iter_child_nodes(node):
        yield from bare(child)


def test_whatever_logs_or_tells_asks_first_whose_words_they_are():
    """By the source: a function that logs or sends anything reads a step's
    reason or summary only through ``queue.told``, whatever it does with it."""
    found, seen = {}, set()
    for path in sorted(Path(jobs.__file__).parent.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.FunctionDef):
                continue
            if any(says(each) for each in ast.walk(node)):
                seen.add((path.name, node.name))
                if words := list(bare(node)):
                    found[path.name, node.name] = words
    assert {("loop.py", "_settle"), ("queue.py", "log_skip")} <= seen
    assert set(found) == OWN_WORDS, found


@pytest.mark.parametrize("stuck", [False, True])
def test_no_name_is_said_wherever_it_ends(stage, sent, rule, caplog, stuck):  # noqa: F811
    """Stopped with Sync before its end was recorded, or stuck, which is told,
    and then found by the next start."""
    caplog.set_level(logging.DEBUG)
    ask(rule)
    play = stage()
    play.look()
    play.threads[-1].end()
    play.look(10)
    words = {"reason": f"No {YAN}.", "summary": f"Added {YAN}."}
    play.threads[-1].end(State.TIMED_OUT, stuck=stuck, **words)
    if stuck:
        play.look(10)
        ((subject, body),) = sent
        assert subject == "Google Groups sync could not be stopped in a Preview"
        assert queue.PRIVATE in body and "All jobs go on, this one as well" in body
        assert YAN in Step.objects.get(module=MODULE).reason
    play.loop._say_what_is_lost()
    stage().look()
    assert ("before it could record" in caplog.text) is not stuck
    assert "is interrupted. " in caplog.text
    assert YAN not in caplog.text and YAN not in str(sent)


def test_after_a_restart_nobody_is_told_of_a_preview(stage, sent, rule):  # noqa: F811
    """There is nothing to check, as it changes nothing."""
    ask(rule)
    queue.start_next(NOW, 1)
    turn_on(CALENDARS)
    stage().look()
    assert sent == []
    step = Step.objects.get(module=DOWNLOAD.module)
    assert step.reason == queue.PREVIEW_LEFT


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


def get_stuck(play):
    """Its own step can't be stopped, after words with a name in them."""
    play.look()
    play.threads[-1].live = Live(Progress(f"At {YAN}", 1, None, "", ""))
    play_out(
        play, state=State.TIMED_OUT, stuck=True, reason=f"{YAN}.", summary=f"{YAN}."
    )


def kept():
    """Everything that the steps say."""
    return json.dumps(list(Step.objects.values()), default=str)


def test_a_day_counts_for_one_that_could_not_be_stopped(stage, rule):  # noqa: F811
    """From then on, as its run has no end until Sync is restarted. That gives
    it no new day."""
    ask(rule)
    play = stage()
    get_stuck(play)
    at = PreviewResult.objects.get().stuck_at
    assert previews.shown(MODULE, rule, at + DAY - MINUTE) and YAN in kept()
    assert previews.shown(MODULE, rule, at + DAY) is None
    play.seconds += DAY.total_seconds() - 600
    queue.settle(play.now())
    assert Run.objects.get().ended_at > at
    assert previews.shown(MODULE, rule, at + DAY) is None
    play.look(600)
    assert not PreviewResult.objects.exists() and YAN not in kept()


def test_without_a_restart_its_words_go_as_well(stage, rule):  # noqa: F811
    """Though its step counts as running for as long."""
    ask(rule)
    play = stage()
    get_stuck(play)
    assert PreviewDocument.objects.exists()
    play.look(DAY.total_seconds())
    assert not PreviewResult.objects.exists() and YAN not in kept()
    assert not PreviewDocument.objects.exists()
    step = Step.objects.get(module=MODULE)
    assert step.stuck and step.state == State.RUNNING


def test_the_next_one_clears_what_a_stuck_one_said(stage, rule):  # noqa: F811
    """Or nothing would find it again."""
    ask(rule)
    play = stage()
    get_stuck(play)
    run = ask(rule, now=play.now())
    assert YAN not in kept()
    assert PreviewDocument.objects.get().run == run


def test_what_still_runs_behind_a_stuck_one_is_waited_for(stage, rule):  # noqa: F811
    """It may yet say something."""
    ask(rule)
    get_stuck(stage())
    PreviewResult.objects.update(stuck_at=NOW - 2 * DAY)
    Step.objects.filter(module=DOWNLOAD.module).update(state=State.RUNNING)
    assert previews.forget_old(NOW) == 0
    Step.objects.filter(module=DOWNLOAD.module).update(state=State.SUCCEEDED)
    assert previews.forget_old(NOW) == 1


@pytest.mark.parametrize("stuck", [None, -DAY, -DAY + MINUTE, HOUR, HOUR + MINUTE])
@pytest.mark.parametrize("ended", [None, -DAY, -DAY + MINUTE, HOUR, HOUR + MINUTE])
def test_what_is_hidden_is_what_is_deleted(rule, stuck, ended):
    """The same rule, once for a page and once for the database."""
    run = ask(rule)
    PreviewResult.objects.update(stuck_at=stuck and NOW + stuck)
    Run.objects.update(ended_at=ended and NOW + ended)
    run = Run.objects.get()
    old = PreviewResult.objects.filter(previews.are_old(NOW)).exists()
    assert previews.too_old(run, NOW) is old


@pytest.mark.django_db
def test_the_runs_own_pages_keep_to_the_day(stage, rule, signed_in):  # noqa: F811
    """Also where nothing has deleted the words, as after a restore. The run
    stays."""
    run = ask(rule)
    play_out(stage(), state=State.FAILED, reason=f"No {YAN}.")
    now = timezone.now()
    pages = (f"/runs/{run.pk}/", "/runs/past/")
    for ago, there in ((DAY - HOUR, True), (DAY + HOUR, False)):
        Run.objects.update(ended_at=now - ago)
        for page in pages:
            html = signed_in.get(page).content.decode()
            assert (YAN in html) is there
            assert "Google Groups sync" in html
    other = Run.objects.create(kind=Kind.MANUAL, queued_at=NOW, ended_at=now - 9 * DAY)
    assert not previews.too_old(other, now)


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


@pytest.mark.parametrize("limit", [1, 2])
def test_a_job_stands_in_line_once_behind_a_long_one(rule, limit, monkeypatch):
    """Its next times are neither skipped nor counted, nor in the history:
    also between two steps of the Preview, and where the other place is taken
    by another job."""
    told = []
    monkeypatch.setattr(queue, "alert", lambda *words: told.append(words))
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW, limit)
    ask(rule)
    if limit == 2:
        turn_on(DOWNLOAD, GROUPS, CALENDARS)
        queue.run_now(CALENDARS, PAT, NOW)
    for _ in range(limit):
        running = queue.start_next(NOW, limit)
    turn_on(DOWNLOAD, GROUPS)
    step = Step.objects.get(preview=True, module=DOWNLOAD.module)
    assert running is not None
    first = queue.tick(NOW + HOUR, limit)
    for hours in range(2, 6):
        assert queue.start_next(NOW + hours * HOUR, limit) is None
        assert queue.tick(NOW + hours * HOUR, limit) is None
    queue.finish(step, State.SUCCEEDED, NOW + 5 * HOUR)
    assert queue.tick(NOW + 6 * HOUR, limit) is None
    step = queue.start_next(NOW + 6 * HOUR, limit)
    assert step.preview and queue.key_of(step) == GROUPS
    assert queue.tick(NOW + 7 * HOUR, limit) is None
    clock = JobClock.objects.get(module=GROUPS.module)
    assert (clock.skips, clock.settled_at, told) == (0, NOW + 7 * HOUR, [])
    queue.finish(step, State.SUCCEEDED, NOW + 7 * HOUR)
    assert queue.start_next(NOW + 7 * HOUR, limit).run_id == first.pk
    # Behind its own run it is skipped as ever.
    late = queue.tick(NOW + 8 * HOUR, limit)
    assert [each.state for each in late.steps.all()] == [State.SKIPPED]


@pytest.mark.parametrize("held", ["its turn", "the room"])
def test_a_job_that_a_preview_keeps_waiting_with_a_place_free(rule, held, monkeypatch):
    """Its module's turn is the Preview's, or the Preview's data takes the room
    that its download needs."""
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW, 3)
    run = ask(rule)
    step = queue.start_next(NOW, 3)
    if held == "the room":
        queue.finish(step, State.SUCCEEDED, NOW)
        assert queue.start_next(NOW, 3).run_id == run.pk
        full = {str(run.pk): datasets.MAX_IN_ALL}
        monkeypatch.setattr(datasets, "kept", lambda: full)
    first = queue.tick(NOW + HOUR, 3)
    assert queue.start_next(NOW + HOUR, 3) is None
    for hours in (2, 3, 4):
        assert queue.tick(NOW + hours * HOUR, 3) is None
    assert {step.state for step in first.steps.all()} == {State.QUEUED}
    assert JobClock.objects.get(module=GROUPS.module).skips == 0


def test_a_job_that_waits_for_more_than_a_preview_is_skipped(rule):
    """One that stands behind it is no reason."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.tick(NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.start_next(NOW, 1)
    ask(rule)
    queue.run_now(GROUPS, PAT, NOW)
    due = queue.tick(NOW + HOUR)
    reasons = {queue.key_of(each): each.reason for each in due.steps.all()}
    assert "still waiting to start" in reasons[GROUPS]


def test_a_job_whose_turn_has_just_come_is_not_skipped(rule, stage):  # noqa: F811
    """The Preview ends, and the job's next time comes, in one pass: its end
    is recorded before the times are looked at, and the start comes last."""
    turn_on(DOWNLOAD, GROUPS)
    play = stage()
    play.look()
    ask(rule)
    play.look(10)
    play.threads[-1].end()
    play.look(10)
    play.look(HOUR.total_seconds())
    first = Run.objects.get(kind=Kind.SCHEDULE)
    play.threads[-1].end()
    play.look(HOUR.total_seconds())
    assert Run.objects.get(kind=Kind.SCHEDULE) == first
    assert play.threads[-1].order.run == first.pk
    assert JobClock.objects.get(module=GROUPS.module).skips == 0


def due_at(hours, limit=1):
    """Why Google Groups is skipped at that hour, or None if it isn't."""
    run = queue.tick(NOW + hours * HOUR, limit)
    return run and {queue.key_of(each): each for each in run.steps.all()}[GROUPS].reason


def test_one_that_stands_behind_the_job_is_no_reason(rule):
    """Nothing runs, and another job has the only place before it."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.tick(NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(GROUPS, PAT, NOW)
    ask(rule)
    assert "still waiting to start" in due_at(1)


def test_a_job_behind_another_is_skipped_once_the_preview_is_over(rule):
    """The place that it left is the other's."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.tick(NOW)
    ask(rule)
    step = queue.start_next(NOW, 1)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(GROUPS, PAT, NOW)
    queue.finish(step, State.FAILED, NOW + MINUTE)
    assert "still waiting to start" in due_at(1)


def test_a_job_that_waits_for_its_data_is_skipped_beside_a_preview(rule):
    """Its download runs for another job, so it would wait without the Preview
    too."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    queue.tick(NOW, 2)
    queue.run_now(ROSTERS, PAT, NOW)
    queue.start_next(NOW, 2)
    ask(rule)
    queue.start_next(NOW, 2)
    queue.run_now(GROUPS, PAT, NOW)
    assert "still waiting to start" in due_at(1, 2)


@pytest.mark.parametrize("key", [GROUPS, DOWNLOAD])
def test_it_is_refused_beside_a_stuck_job(rule, key):
    """Of its module or of a producer's: it would only be skipped. A stuck
    Preview is no reason, nor is another module's job."""
    planted(ROSTERS, stuck=True)
    planted(key, kind=Kind.PREVIEW, stuck=True)
    assert previews.refusal(MODULE) is None
    stuck = planted(key, stuck=True)
    words = f"could not be stopped in run {stuck.run_id} and may still be running"
    with pytest.raises(storage.Refused, match=words) as caught:
        ask(rule)
    assert caught.value.code == "blocked"
    assert not Run.objects.filter(kind=Kind.PREVIEW, ended_at=None, actor=PAT).exists()


def test_a_stuck_one_blocks_no_run(rule, monkeypatch):
    """And the Dashboard says what it is, not that the job can't run."""
    monkeypatch.setattr(alerts, "of_scheduler", lambda entries: [])
    ask(rule)
    queue.finish(queue.start_next(NOW, 1), State.SUCCEEDED, NOW)
    queue.stick(queue.start_next(NOW, 1), State.TIMED_OUT, NOW)
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW)
    JobClock.objects.update(skips=3)
    found = [(each.level, each.title) for each in alerts.standing(entries())]
    assert found == [
        ("warning", "Google Groups sync could not be stopped in a Preview"),
        ("warning", "Google Groups sync was skipped three times in a row"),
    ]
    assert "can go ahead" in alerts.standing(entries())[1].text
    run = queue.tick(NOW + HOUR)
    for key in (DOWNLOAD, GROUPS):
        step = queue.start_next(NOW + HOUR, 1)
        assert (step.run_id, queue.key_of(step)) == (run.pk, key)
        queue.finish(step, State.SUCCEEDED, NOW + HOUR)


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
