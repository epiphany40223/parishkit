"""Compare actual durable report fanout, without predicting live report contents.

Report emails replaced the Daily and Weekly digests (#1786): the counts are
of the messages a report shaped as the converted Daily or Weekly makes.
"""

from copy import copy
from datetime import timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.confirmation_digest_outcomes import digest_outcomes
from parishkit.stewardship.campaigns.models import ActivationCatchUpDemand
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint

from .campaign_builders import campaign_clock
from .report_builders import DAILY_INSTANT as DAILY
from .report_builders import WEEKLY_INSTANT as WEEKLY
from .report_builders import (
    add_digest,
    edit_report,
    execute,
    messages,
    prepare_due,
    produce,
    run_finalizers,
    set_user,
    settle_messages,
)
from .response_builders import activate_response_service
from .task_logins import task_login, web_login
from .test_catchup_preparation_postgresql import execution_arguments
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_weekly_observation_postgresql import respond

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("kind", ["daily", "weekly"])
def test_actual_report_counts_follow_positive_fanout_and_exclude_other_scopes(
    request, kind
):
    """Use real activation, catch-up and per-recipient owners, with no provider IO."""
    harness = request.getfixturevalue(
        "family_mail" if kind == "daily" else "response_service"
    )
    store = harness.service.store
    add_digest(store, harness.campaign, weekly=kind == "weekly")
    set_user(store, "second@example.org", "administrator", name="Second, Admin")
    with campaign_clock(DAILY if kind == "daily" else WEEKLY):
        harness = activate_response_service(harness)
        demand = ActivationCatchUpDemand.objects.get(campaign=harness.campaign)
        with task_login(ServiceRole.WORKER, exact=True):
            assert execute_hint(**execution_arguments(demand))
        demand.refresh_from_db()
        assert demand.completed_at
        if kind == "weekly":
            respond(harness, "Actionable live request")
        statuses = produce()
        assert statuses
        with web_login():
            before = digest_outcomes(demand)
            assert before[f"{kind}_messages"] == {"actual": 0, "complete": False}
        for status in statuses:
            execute(status)
        assert messages().count() == 2
        with web_login():
            result = digest_outcomes(demand)
            assert result[f"{kind}_messages"] == {"actual": 2, "complete": True}
            other = "weekly" if kind == "daily" else "daily"
            assert result[f"{other}_messages"]["actual"] == 0
            wrong = copy(demand)
            wrong.campaign_id = uuid4()
            assert digest_outcomes(wrong)[f"{kind}_messages"]["actual"] == 0
            future = copy(demand)
            future.created_at = demand.created_at + timedelta(days=1)
            assert digest_outcomes(future)[f"{kind}_messages"]["actual"] == 0
            earlier = copy(demand)
            earlier.cutoff = demand.cutoff - timedelta(days=40)
            assert digest_outcomes(earlier)[f"{kind}_messages"]["actual"] == 0


def test_a_report_paused_at_go_live_sends_its_one_catch_up_after_resume(
    family_mail,  # noqa: F811
):
    """Catch-up folds its overdue sends as any report's, but the scheduler
    makes the email only after Resume, and then once (#3779). Meanwhile the
    go-live outcome does not wait for it."""
    store = family_mail.service.store
    report = add_digest(store, family_mail.campaign)
    pause = {"start": DAILY.isoformat(), "end": None}
    edit_report(store, report, paused_ranges=[pause])
    with campaign_clock(DAILY):
        harness = activate_response_service(family_mail)
        demand = ActivationCatchUpDemand.objects.get(campaign=harness.campaign)
        with task_login(ServiceRole.WORKER, exact=True):
            assert execute_hint(**execution_arguments(demand))
        demand.refresh_from_db()
        assert demand.completed_at
        assert not produce()
        with web_login():
            waiting = digest_outcomes(demand)["daily_messages"]
        assert waiting == {"actual": 0, "complete": True}
    with campaign_clock(DAILY + timedelta(hours=2)):
        end = (DAILY + timedelta(hours=1)).isoformat()
        edit_report(store, report, paused_ranges=[pause | {"end": end}])
        assert len(prepare_due()) == 1
        assert messages().count() == 1
        settle_messages()
        run_finalizers()
        assert prepare_due() == []
