"""``ctx.wanted``: what a run's jobs want of the one that makes their data
(jobs spec, Module API; #2729)."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.sync.jobs import queue
from parishkit.sync.jobs import wanted as wanted_module
from parishkit.sync.jobs.context import Outbox, context_for
from parishkit.sync.jobs.models import Kind, PreviewDocument
from parishkit.sync.jobs.wanted import Wanted
from parishkit.sync.modules import registry
from parishkit.sync.modules.models import ConfigRevision
from parishkit.sync.modules.references import Use

from .planned_jobs import CALENDARS, CONTACTS, DOWNLOAD, GROUPS, NOW, ROSTERS, turn_on
from .revisions import plant_revision

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("planned")]
WHO = "admin@example.org"


def rule(number, *ministries, on=True):
    """A Google Groups rule of these ministries, and a workgroup."""
    return {
        "id": f"r{number}",
        "group": f"g{number}@example.org",
        "enabled": on,
        "notify": "",
        "sources": [
            {"type": "ministries", "ministries": list(ministries)},
            {"type": "workgroup", "base": 200 + number, "leaders": []},
        ],
    }


def groups(*rules):
    """Google Groups' settings."""
    return {"leader_roles": [], "rules": list(rules)}


def roster(*ministries):
    """The rosters' settings, with one."""
    target = {"type": "ministry", "ministries": list(ministries), "role_sheets": []}
    return {"rosters": [{"id": "x", "spreadsheet": "sheet", "target": target}]}


def save(key, document, number=1):
    """Save a module's settings."""
    plant_revision(
        module=key.module,
        number=number,
        actor=WHO,
        config_version=1,
        document=document,
        kind="save",
        collections=[],
    )


def first(*keys):
    """The ``ctx`` of the first step of a run that is asked for these jobs."""
    queue.add(Kind.MANUAL, keys, keys, NOW, actor=WHO)
    return context_for(queue.start_next(NOW, 1), Outbox(lambda line: None))


def ministries(ctx):
    """The ministries that are wanted, in order."""
    return sorted(ctx.wanted.of("ps_ministry"))


def test_what_the_readers_in_the_run_refer_to():
    """All of it, by kind, and which settings were looked at."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CONTACTS)
    save(GROUPS, groups(rule(1, 300, 301), rule(2, 301)), number=1)
    save(ROSTERS, roster(302), number=4)
    save(CONTACTS, {"update_names": False, "mappings": []})
    ctx = first(DOWNLOAD, GROUPS, ROSTERS)
    assert ctx.module == DOWNLOAD.module
    assert ministries(ctx) == [300, 301, 302]
    assert ctx.wanted.of("ps_member_workgroup") == {201, 202}
    assert ctx.wanted.of("ps_family_workgroup") == frozenset()
    assert ctx.wanted.of("google_group") == {"g1@example.org", "g2@example.org"}
    # Constant Contact is on, and has no job in this run.
    assert ctx.wanted.settings == {GROUPS.module: 1, ROSTERS.module: 4}


def test_only_the_newest_settings_count():
    """And a record that is off: a Preview may be of it."""
    turn_on(DOWNLOAD, GROUPS)
    save(GROUPS, groups(rule(1, 300)), number=1)
    save(GROUPS, groups(rule(1, 301, on=False)), number=2)
    ctx = first(DOWNLOAD, GROUPS)
    assert ministries(ctx) == [301] and ctx.wanted.settings == {GROUPS.module: 2}


def test_run_now_on_the_producer_itself():
    """It has no reader, so it is for all that are on."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    save(GROUPS, groups(rule(1, 300)))
    save(ROSTERS, roster(302))  # off
    ctx = first(DOWNLOAD)
    assert ministries(ctx) == [300] and ctx.wanted.settings == {GROUPS.module: 1}


def test_a_preview_wants_what_its_edits_name():
    """In place of what is saved."""
    turn_on(DOWNLOAD, GROUPS)
    save(GROUPS, groups(rule(1, 300)))
    run = queue.add(Kind.PREVIEW, [GROUPS], [DOWNLOAD, GROUPS], NOW, actor=WHO)
    PreviewDocument.objects.create(
        run=run,
        module=GROUPS.module,
        record="r1",
        document=groups(rule(1, 305)),
        config_version=1,
    )
    ctx = context_for(queue.start_next(NOW, 1), Outbox(lambda line: None))
    assert ctx.preview and ministries(ctx) == [305]
    assert ctx.wanted.settings == {GROUPS.module: None}


def test_a_preview_with_another_reader(monkeypatch):
    """Of that one, what is saved counts."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    save(GROUPS, groups(rule(1, 300)))
    save(ROSTERS, roster(302), number=3)
    order = [DOWNLOAD, GROUPS, ROSTERS]
    run = queue.add(Kind.PREVIEW, [GROUPS], order, NOW, actor=WHO)
    PreviewDocument.objects.create(
        run=run,
        module=GROUPS.module,
        record="r1",
        document=groups(rule(1, 305)),
        config_version=1,
    )
    ctx = context_for(queue.start_next(NOW, 1), Outbox(lambda line: None))
    assert ministries(ctx) == [302, 305]
    assert ctx.wanted.settings == {GROUPS.module: None, ROSTERS.module: 3}


def test_other_runs_do_not_count():
    """Neither their steps nor the edits of their Previews."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    save(GROUPS, groups(rule(1, 300)))
    save(ROSTERS, roster(302))
    ctx = first(DOWNLOAD, GROUPS)
    queue.add(Kind.MANUAL, [ROSTERS], [DOWNLOAD, ROSTERS], NOW, actor=WHO)
    other = queue.add(Kind.PREVIEW, [GROUPS], [DOWNLOAD, GROUPS], NOW, actor=WHO)
    PreviewDocument.objects.create(
        run=other,
        module=GROUPS.module,
        record="r1",
        document=groups(rule(1, 305)),
        config_version=1,
    )
    assert ministries(ctx) == [300] and ctx.wanted.settings == {GROUPS.module: 1}


def test_a_module_without_settings_wants_what_its_defaults_name():
    """They are saved as its first, as when its own job starts."""
    turn_on(DOWNLOAD, GROUPS)
    ctx = first(DOWNLOAD, GROUPS)
    assert ctx.wanted == Wanted(frozenset(), {GROUPS.module: 1})
    assert ConfigRevision.objects.filter(module=GROUPS.module).count() == 1


def test_it_is_worked_out_only_when_it_is_asked_for(monkeypatch):
    """And once: an edit that is saved meanwhile changes nothing."""
    turn_on(DOWNLOAD, GROUPS)
    save(GROUPS, groups(rule(1, 300)))
    asked = []
    real = wanted_module.wanted
    monkeypatch.setattr(
        "parishkit.sync.jobs.context.wanted",
        lambda *given: asked.append(given) or real(*given),
    )
    ctx = first(DOWNLOAD, GROUPS)
    ctx.count(added=1)
    assert ctx.config is not None and ctx.zone and asked == []
    assert ministries(ctx) == [300]
    save(GROUPS, groups(rule(1, 301)), number=2)
    assert ministries(ctx) == [300] and len(asked) == 1


@pytest.mark.parametrize("key", [GROUPS, CALENDARS])
def test_data_that_nobody_reads_costs_nothing(key):
    """Not one question to the database."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    with CaptureQueriesContext(connection) as asked:
        found = wanted_module.wanted(1, registry.get(key.module))
    assert found == Wanted(frozenset(), {}) and len(asked) == 0


def test_each_id_stays_with_its_kind():
    """A ministry and a workgroup may have one number."""
    found = Wanted(
        frozenset({Use("ps_ministry", 7), Use("ps_member_workgroup", 8)}), {}
    )
    assert found.of("ps_ministry") == {7} and found.of("ps_member_workgroup") == {8}
