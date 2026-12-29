"""A draft that needs its earlier ParishSoft data again gets one refresh (#4198).

Financial stewardship off and on again changes the scope of the data and changes it
back. Each scope has its scheduled slot once a day, so the scheduler asks once more
for the scope that is needed, and never repeats a refresh that failed. The passes are
the scheduler's own, under its login; the loads are the worker's, with only
ParishSoft faked.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.urls import resolve, reverse

from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.accounts.share_forms import default_share_options
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.admission import WorkScope, _scope
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.source import production
from parishkit.stewardship.source.errors import SourceScopeChanged
from parishkit.stewardship.source.failures import settle_failed_read
from parishkit.stewardship.source.production import SourceProducer
from parishkit.stewardship.source.readiness import source_readiness
from parishkit.stewardship.source.refresh_models import (
    SourceRefreshCommand,
    SourceRefreshRequest,
    SourceRefreshTick,
)
from parishkit.stewardship.source.refresh_status import full_refresh_status
from parishkit.stewardship.source.requests import (
    TASK_TYPE,
    RefreshReceipt,
    _organization,
    _window,
)
from parishkit.stewardship.source.superseding import refresh_to_repeat

from ..campaign_factory import financial
from ..source_samples import page
from .auth_builders import unguarded
from .campaign_builders import change
from .refresh_harness import Refreshes
from .source_builders import delay, pages
from .task_logins import task_login
from .test_source_requests_postgresql import claim
from .test_source_snapshots_postgresql import source_singletons  # noqa: F401

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("source_singletons"),
]


class Draft:
    """A Testing draft whose loaded data has no giving periods, and its scheduler."""

    def __init__(self, tmp_path, monkeypatch):
        self.refreshes = Refreshes(tmp_path, monkeypatch)
        self.campaign = campaign_wizard._system().current_campaign
        self.options = default_share_options()
        self.producer = SourceProducer(uuid4())
        # The day's slot for "off": it is asked for, and overtaken at once.
        assert self.tick() == ["succeeded", "queued"]

    def switch(self, on):
        """Switch Financial stewardship, with the same periods each time."""
        funds = {"fund_duids": [9], "comparison_fund_duids": [9]}
        values = {
            "modules": ["census", "financial"] if on else ["census"],
            "financial": financial(**funds) if on else None,
            "share_options": self.options if on else [],
        }
        patch = {
            "operation": "update",
            "section": "campaigns",
            "id": str(self.campaign.pk),
            "values": values,
        }
        store = self.refreshes.store
        assert change(store, store.active(), uuid4(), [patch]).state == "applied"

    def tick(self, producer=None):
        """One whole scheduler pass; every refresh's state, oldest first."""
        with task_login(ServiceRole.SCHEDULER), scheduler_session() as guard:
            (producer or self.producer)(guard)
        return self.states()

    def states(self):
        """Every refresh run's state, oldest first."""
        rows = TaskRun.objects.filter(task_type=TASK_TYPE).order_by("created_at")
        return list(rows.values_list("state", flat=True))

    def newest(self):
        """The newest request's receipt."""
        request = SourceRefreshRequest.objects.order_by("-created_at").first()
        command = SourceRefreshCommand.objects.filter(request=request).first()
        return RefreshReceipt(command.pk, request.pk, request.task_root_id)

    def load(self, *, on):
        """The worker loads the newest request. With giving periods it also reads
        the fund's pledges, and its gifts in the one period that has begun."""
        delay(2.05)
        giving = [page([]), page([])] if on else []
        self.refreshes._run(self.newest(), pages() + giving)

    def end(self, state):
        """Settle the newest run as ``state``, without a load."""
        with unguarded():
            TaskRun.objects.filter(pk=self.newest().task_root_id).update(state=state)

    def reading(self):
        """What the Load step and Check's own reading of the data say."""
        system = campaign_wizard._system()
        match = resolve(reverse("admin:source_refresh"))
        wizard = campaign_wizard.for_request(match, system.current_campaign, system)
        with work_transaction():
            reason = source_readiness(_scope(self.campaign.pk)).reason
        return wizard.load_view, reason

    def replaced(self):
        """Loaded with its periods, then without them, and switched on again."""
        self.switch(True)
        assert self.tick()[-2:] == ["cancelled", "queued"]
        self.load(on=True)
        assert self.reading() == ("loaded", "ready")
        self.switch(False)
        # The first "off" slot was cancelled, so this is asked for again too.
        assert self.tick()[-2:] == ["succeeded", "queued"]
        self.load(on=False)
        self.switch(True)
        assert self.reading() == ("loaded", "source_scope_changed")


@pytest.fixture
def draft(tmp_path, monkeypatch):
    """A draft with loaded data."""
    return Draft(tmp_path, monkeypatch)


def test_replaced_data_is_read_again_once(draft):
    """Point 2 of the issue: the periods come back without waiting for the night."""
    draft.replaced()
    ticks = SourceRefreshTick.objects.count()
    before = len(draft.states())
    assert draft.tick()[before:] == ["queued"]
    again = SourceRefreshCommand.objects.get(pk=draft.newest().command_id)
    assert (again.cause, again.kind, again.actor_id) == ("initial", "full", None)
    assert SourceRefreshTick.objects.count() == ticks
    assert draft.reading()[0] == "refreshing"
    # Another scheduler, and more passes, while it waits and while it runs.
    assert draft.tick(SourceProducer(uuid4()))[before:] == ["queued"]
    draft.load(on=True)
    assert draft.reading() == ("loaded", "ready")
    for _ in range(2):
        assert draft.tick()[before:] == ["succeeded"]


@pytest.mark.parametrize("clock", ["steady", "set back"])
def test_a_refresh_that_failed_is_never_repeated(draft, clock):
    """Neither by later passes nor by another scheduler, whatever the clock says.

    A refusal of the drop check ends the run as failed too. With the clock set
    back, the older request looks like the newest one."""
    draft.replaced()
    before = len(draft.states())
    assert draft.tick()[before:] == ["queued"]
    draft.end("failed")
    if clock == "set back":
        with work_transaction():
            digest = _window(_scope(draft.campaign.pk)).digest
        older = SourceRefreshRequest.objects.filter(window_digest=digest).exclude(
            pk=draft.newest().request_id
        )
        with work_transaction():
            later = database_now() + timedelta(hours=1)
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {SourceRefreshRequest._meta.db_table}"
                " SET created_at = %s WHERE id = %s",
                [later, older.get().pk],
            )
            assert cursor.rowcount == 1
        assert draft.newest().request_id == older.get().pk
    states = draft.states()
    for producer in (None, None, SourceProducer(uuid4())):
        assert draft.tick(producer) == states
    assert draft.reading()[1] == "source_scope_changed"


def test_a_running_repeat_is_not_asked_for_twice(draft):
    """The request that a worker has picked up counts as under way."""
    draft.replaced()
    before = len(draft.states())
    draft.tick()
    assert claim(draft.newest())
    assert draft.tick()[before:] == ["running"]


def test_quick_switches_ask_at_most_once_each(draft):
    """Off and on before anything loads: the data in use fits again, so nothing is
    asked for. On, off and on: each change has at most one request."""
    states = draft.states()
    draft.switch(True)
    states = [*states[:-1], "cancelled", "queued"]
    assert draft.tick() == states
    draft.switch(False)
    # The data loaded first fits: the refresh for "on" goes, and none comes.
    states[-1] = "cancelled"
    assert draft.tick() == draft.tick() == states
    assert draft.reading() == ("loaded", "ready")
    # Home, System health and the ParishSoft page report no failure either.
    assert full_refresh_status().failed_at is None
    for _ in range(2):
        draft.switch(True)
        states.append("queued")
        assert draft.tick() == draft.tick() == states
        draft.switch(False)
        states[-1] = "cancelled"
        assert draft.tick() == draft.tick() == states
    # Between two passes nothing changes hands.
    draft.switch(True)
    draft.switch(False)
    assert draft.tick() == states


def test_a_refresh_that_runs_when_its_data_is_not_needed(draft):
    """It is left alone, ends as cancelled, and nothing more is asked for."""
    draft.switch(True)
    draft.tick()
    execution = claim(draft.newest())
    draft.switch(False)
    assert draft.tick()[-1] == "running"
    settle_failed_read(execution, SourceScopeChanged("changed"))
    assert draft.states()[-1] == "retry_wait"
    states = draft.tick()
    assert states[-1] == "cancelled"
    assert draft.tick() == states
    assert draft.reading() == ("loaded", "ready")


@pytest.mark.parametrize("hold", ["refreshes_held", "daytime_held"])
def test_a_hold_makes_the_repeat_wait(draft, monkeypatch, hold):
    """A go-live or a bulk send holds it like a slot; afterwards it is asked for."""
    draft.replaced()
    states = draft.states()
    with monkeypatch.context() as patch:
        patch.setattr(production, hold, lambda instant: True)
        assert draft.tick() == states
    assert draft.tick() == [*states, "queued"]


def test_only_a_draft_is_asked_for_again(draft):
    """In any other state the campaign's scope can't have changed and come back."""
    draft.replaced()
    system = campaign_wizard._system()
    campaign = system.current_campaign
    scope = WorkScope(system, campaign, None)
    inputs = (_organization(scope), _window(scope).digest)
    assert refresh_to_repeat(scope, *inputs) is not None
    for state in ("scheduled", "active", "closed", "archived"):
        campaign.state = state
        assert refresh_to_repeat(scope, *inputs) is None
    assert refresh_to_repeat(WorkScope(system, None, None), *inputs) is None
