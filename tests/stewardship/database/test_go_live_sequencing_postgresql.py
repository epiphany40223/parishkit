"""Go-live sequencing: attempts, the refresh hold and the draft's links (#462, #205).

A go-live request whose cleanup completed, started by a real Administrator.
Start's refresh is queued with ``begin_attempt``; promotions are real source
promotions, which make the Testing draft's Family links when it has none
(#205), so go-live itself prepares, replaces and discards no link. Link
tasks of a preparation made before #205 run as the worker
(``run_link_task``), so every step goes through the owners and their SQL
checks.
"""

import logging
from datetime import timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns import go_live_sequencing as sequencing
from parishkit.stewardship.campaigns.activation_models import (
    ProductionTokenPreparation,
)
from parishkit.stewardship.campaigns.activation_tasks import token_handler
from parishkit.stewardship.campaigns.activation_tokens import (
    CLEANUP_TASK_TYPE,
    TASK_TYPE,
)
from parishkit.stewardship.campaigns.credential_models import (
    FamilyAccessToken,
    FamilyAccessTokenGeneration,
)
from parishkit.stewardship.campaigns.go_live_sequencing import (
    ATTEMPT_CAP,
    REFRESH_HOLD,
    attempts,
    begin_attempt,
    held_until,
    refresh_command_id,
    refreshes_held,
)
from parishkit.stewardship.campaigns.link_tokens import covers_population
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.observability import Event
from parishkit.stewardship.source.refresh_models import SourceRefreshCommand
from parishkit.stewardship.storage import StaleRecordError

from .auth_builders import signed_in, unguarded
from .credential_builders import without_draft_links
from .response_builders import response_source
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_scheduler_link_preparation_postgresql import cleaned_up

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def go_live(response_service, google):
    """The requester and their cleaned-up go-live request."""
    _, login = signed_in()
    assert login.status_code == 302
    admin = PortalUser.objects.get().pk
    request = ProductionTransitionRequest.objects.get(
        pk=cleaned_up(response_service, admin)
    )
    return response_service, admin, request


def start(request, admin, number=None):
    """Begin the next attempt as Start (or Refresh and check again) will."""
    return begin_attempt(
        request,
        number=len(attempts(request)) + 1 if number is None else number,
        actor_id=admin,
        correlation_id=uuid4(),
        authorize=lambda scope: True,
    )


def refreshed(harness):
    """Promote a real full refresh of the unchanged corpus."""
    snapshot, claim = prepare(response_source())
    return promote(snapshot, claim, harness.campaign, harness.rings)


def run_link_task(harness, task_id, *, cleanup=False):
    """Run one link task as the worker, through the maintained dispatcher.

    For a link preparation or discard recorded through the links owner, as
    one made before #205 was; go-live itself records none.
    """
    handlers = {
        TASK_TYPE: token_handler(public=harness.rings.public),
        CLEANUP_TASK_TYPE: token_handler(cleanup=True),
    }
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        return execute_hint(
            task_id, queue=WorkQueue.GENERAL, worker_id=uuid4(), handlers=handlers
        )


def current(request):
    """The request as stored now."""
    return ProductionTransitionRequest.objects.get(pk=request.pk)


def test_attempts_are_their_refresh_commands_with_bounded_holds(go_live):
    """Attempt n is refresh command uuid5(request, "refresh:n"); holds end on time."""
    harness, admin, request = go_live
    assert attempts(request) == () and not refreshes_held(database_now())
    assert start(request, admin) == 1
    command = SourceRefreshCommand.objects.get(pk=refresh_command_id(request.pk, 1))
    assert (command.cause, command.actor_id) == ("manual", admin)
    (first,) = attempts(request)
    # Before its refresh promotes, the hold lasts at most the cap.
    assert first.promoted_at is None
    assert first.hold_end == first.started_at + ATTEMPT_CAP
    assert refreshes_held(database_now())
    promoted = refreshed(harness)
    (first,) = attempts(request)
    assert first.promoted_at == promoted.promoted_at
    # Cleanup completed before the refresh promoted, so the hour runs from
    # the promotion.
    assert first.hold_end == promoted.promoted_at + REFRESH_HOLD
    # The data-age alarm counts a slot due inside the hold from its end.
    inside = first.started_at + timedelta(minutes=5)
    assert held_until(inside) == first.hold_end
    assert held_until(first.started_at - timedelta(minutes=1)) < first.started_at
    # A second attempt is a new command, never the first one again.
    assert start(request, admin) == 2
    assert len(attempts(request)) == 2
    # A replayed click returns the attempt it began; a stale page's number
    # cannot begin another.
    assert start(request, admin, number=2) == 2
    with pytest.raises(StaleRecordError):
        start(request, admin, number=4)
    with pytest.raises(StaleRecordError):
        start(request, admin, number=1)
    assert len(attempts(request)) == 2


def test_cancelling_the_request_ends_the_hold_at_once(go_live):
    """Activation or cancellation ends the hold at its own time."""
    _, admin, request = go_live
    start(request, admin)
    stored = current(request)
    ended = database_now()
    # As the cancellation owner would record it (the guard is bypassed here).
    with unguarded():
        ProductionTransitionRequest.objects.filter(pk=request.pk).update(
            state="cancelled", version=stored.version + 1, updated_at=ended
        )
    assert not refreshes_held(database_now())
    (attempt,) = attempts(current(request))
    assert attempt.hold_end == ended


def test_the_attempts_refresh_makes_the_drafts_links_once(go_live):
    """A go-live started before the draft has links gets them from its refresh.

    The attempt's refresh promotes and its population run makes the draft's
    one active generation, covering every Portal-eligible Family; a later
    promotion keeps that generation (no link goes stale or is replaced).
    Go-live records no link preparation (#205).
    """
    harness, admin, request = go_live
    campaign = Campaign.objects.get(pk=harness.campaign.pk)
    without_draft_links(campaign)
    start(request, admin)
    refreshed(harness)
    campaign.refresh_from_db()
    generation = FamilyAccessTokenGeneration.objects.get(
        pk=campaign.active_token_generation_id
    )
    assert (generation.state, generation.configuration_request_id) == (
        "active",
        None,
    )
    assert covers_population(campaign)
    tokens = set(
        FamilyAccessToken.objects.filter(generation=generation).values_list(
            "pk", "digest"
        )
    )
    assert tokens
    refreshed(harness)
    campaign.refresh_from_db()
    assert campaign.active_token_generation_id == generation.pk
    assert tokens <= set(
        FamilyAccessToken.objects.filter(generation=generation).values_list(
            "pk", "digest"
        )
    )
    assert not ProductionTokenPreparation.objects.exists()


def test_scheduled_refreshes_wait_for_the_attempt(go_live, caplog):
    """Every scheduled slot, full or quick, waits; logging names the go-live.

    No durable bulk-send entry is written, and once the request is cancelled
    the slots are created as usual.
    """
    from parishkit.stewardship.audit.models import OperationalLog
    from parishkit.stewardship.source.production import produce_refreshes
    from parishkit.stewardship.source.refresh_models import SourceRefreshTick

    _, admin, request = go_live
    start(request, admin)
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    with scheduler_session() as guard:
        assert produce_refreshes(guard, skipped=set()) == ()
    assert not SourceRefreshTick.objects.exists()
    assert any(r.msg is Event.GO_LIVE_REFRESH_HELD for r in caplog.records)
    assert not any(r.msg is Event.SOURCE_HELD for r in caplog.records)
    assert not OperationalLog.objects.filter(event="source_refresh_held").exists()
    stored = current(request)
    with unguarded():
        ProductionTransitionRequest.objects.filter(pk=request.pk).update(
            state="cancelled", version=stored.version + 1, updated_at=database_now()
        )
    with scheduler_session() as guard:
        assert produce_refreshes(guard, skipped=set())
    assert SourceRefreshTick.objects.exists()


def test_held_until_reads_as_the_scheduler_and_the_worker(go_live):
    """The health check (worker) and refresh producer (scheduler) can read it."""
    harness, admin, request = go_live
    start(request, admin)
    refreshed(harness)
    (attempt,) = attempts(request)
    inside = attempt.started_at + timedelta(minutes=1)
    for role in (ServiceRole.SCHEDULER, ServiceRole.WORKER):
        with task_login(role, exact=True, reconnect=True):
            assert held_until(inside) == attempt.hold_end
            assert refreshes_held(database_now()) is True


def test_the_latest_hold_end_is_the_last_one_already_passed(go_live, monkeypatch):
    """last_hold_end names the newest hold end at or before the instant."""
    from parishkit.stewardship.campaigns.go_live_sequencing import last_hold_end

    harness, admin, request = go_live
    assert last_hold_end(database_now()) is None
    monkeypatch.setattr(sequencing, "REFRESH_HOLD", timedelta(0))
    start(request, admin)
    refreshed(harness)
    (first,) = attempts(request)
    assert last_hold_end(first.hold_end) == first.hold_end
    assert last_hold_end(first.hold_end - timedelta(microseconds=1)) is None
    start(request, admin)
    refreshed(harness)
    first, second = attempts(request)
    assert last_hold_end(database_now()) == max(first.hold_end, second.hold_end)


def test_the_pages_say_held_only_while_the_go_live_holds(go_live):
    """The web login's refresh status says held, and until when, from the
    attempt's start until its hold ends; outside a go-live it costs no query
    more than the status without it (#3793)."""
    from django.db import connection, transaction
    from django.test.utils import CaptureQueriesContext

    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.source.refresh_status import (
        full_refresh_status,
        refresh_schedule,
    )

    harness, admin, request = go_live
    moment = timedelta(microseconds=1)

    def read(now=None, *, notice=True):
        """The status at ``now`` and how many statements it took."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            configuration = SystemConfiguration.objects.select_related(
                "active_configuration", "current_campaign"
            ).get()
            # A refresh every quarter hour, so one always falls due during
            # the hold, whatever time of day the test runs.
            schedule = refresh_schedule(configuration) | {"frequency": "quarter_hour"}
            now = now or database_now()
            with CaptureQueriesContext(connection) as queries:
                found = full_refresh_status(schedule, now, notice=notice)
        assert found.next_full_at is not None
        return found.go_live_hold_end, len(queries)

    # The request is open, but no attempt has begun: nothing is held.
    assert read()[0] is None
    start(request, admin)
    # Until the refresh and cleanup finished, the cap ends the hold.
    (attempt,) = attempts(request)
    cap = attempt.started_at + ATTEMPT_CAP
    assert read()[0] == cap
    assert read(cap - moment)[0] == cap
    assert read(cap)[0] is None
    # Both finished: the hold ends an hour later, unconfirmed, with the
    # request still open.
    end = refreshed(harness).promoted_at + REFRESH_HOLD
    assert read()[0] == end
    assert read(end - moment)[0] == end
    assert read(end)[0] is None
    stored = current(request)
    with unguarded():
        ProductionTransitionRequest.objects.filter(pk=request.pk).update(
            state="cancelled", version=stored.version + 1, updated_at=database_now()
        )
    held, count = read()
    assert held is None
    assert count == read(notice=False)[1]
