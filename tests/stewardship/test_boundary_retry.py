"""When a failed start or close of the campaign can be retried (#4074), without a
database: one case for each condition, so that dropping one is noticed.

The page, the retry itself and its SQL are tested in
``database/test_boundary_retry_postgresql.py``.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.campaigns import boundary_retry

STARTS = datetime(2054, 10, 1, tzinfo=UTC)
ENDS = datetime(2054, 11, 10, tzinfo=UTC)


class Rows:
    """A model whose one read this module makes: ``exists`` or ``get``.

    ``exclude`` and ``filter`` are the reads' own conditions, which the
    database tests cover; ``found`` is what is left after them.
    """

    def __init__(self, found):
        self.objects, self.found = self, found

    def filter(self, **_):
        return self

    exclude = filter

    def exists(self):
        return self.found

    def get(self):
        return self.found


def occurrence(kind="close", **values):
    """A due start or close of a live campaign, still to be carried out."""
    campaign = SimpleNamespace(
        pk=uuid4(),
        state="active",
        active_configuration=SimpleNamespace(starts_at=STARTS, ends_at=ENDS),
    )
    due = STARTS if kind == "start" else ENDS
    row = dict(kind=kind, state="pending", reason=None, due_at=due, campaign=campaign)
    return SimpleNamespace(**(row | values))


@pytest.fixture
def site(monkeypatch):
    """Set what the site holds: by default nothing that stops a retry."""

    def settle(row, *, gate=False, released=True, **runtime):
        """Install the reads for ``row``'s campaign."""
        root = {
            "current_campaign_id": row.campaign.pk,
            "mode": "production",
            "restore_review_required": False,
        } | runtime
        for name, found in {
            "SystemConfiguration": SimpleNamespace(**root),
            "CampaignWorkGate": gate,
            "CampaignCredentialState": released,
        }.items():
            monkeypatch.setattr(boundary_retry, name, Rows(found))
        return row

    return settle


@pytest.mark.parametrize("kind", ["start", "close"])
@pytest.mark.parametrize("state", ["scheduled", "active", "closed"])
def test_a_failed_start_or_close_that_still_matters_can_be_retried(site, kind, state):
    row = site(occurrence(kind))
    row.campaign.state = state
    assert boundary_retry.refusal(row) is None


@pytest.mark.parametrize(
    "held",
    [
        {"current_campaign_id": uuid4()},
        {"mode": "testing"},
        {"restore_review_required": True},
        {"gate": True},
        {"released": False},
    ],
    ids=lambda held: next(iter(held)),
)
def test_each_hold_on_the_campaign_refuses_the_retry_for_now(site, held):
    assert boundary_retry.refusal(site(occurrence(), **held)) == boundary_retry.HELD


def test_a_campaign_that_is_not_live_refuses_the_retry_for_now(site):
    row = site(occurrence())
    row.campaign.state = "archived"
    assert boundary_retry.refusal(row) == boundary_retry.HELD


@pytest.mark.parametrize("kind", ["start", "close"])
def test_a_changed_date_refuses_it_before_a_new_task_replaces_it(site, kind):
    """The other boundary's date is no match either."""
    row = site(occurrence(kind, due_at=ENDS if kind == "start" else STARTS))
    assert boundary_retry.refusal(row) == boundary_retry.REPLACED


def test_a_finished_or_replaced_start_or_close_needs_no_retry():
    done = occurrence(state="succeeded")
    replaced = occurrence(state="skipped", reason="boundary_replaced")
    assert boundary_retry.refusal(done) == boundary_retry.DONE
    assert boundary_retry.refusal(replaced) == boundary_retry.REPLACED
    assert boundary_retry.refusal(None) == boundary_retry.REPLACED


@pytest.mark.parametrize(
    ("mode", "state", "now", "read"),
    [
        ("production", "active", ENDS, True),
        ("production", "scheduled", ENDS, True),
        ("testing", "active", ENDS, False),
        ("production", "draft", ENDS, False),
        ("production", "closed", ENDS, False),
        ("production", "archived", ENDS, False),
        ("production", "active", ENDS - timedelta(seconds=1), False),
    ],
)
def test_the_menu_asks_only_about_a_live_campaign_past_its_end(
    monkeypatch, mode, state, now, read
):
    """And only once for each campaign row."""
    campaign, task, asked = occurrence().campaign, uuid4(), []
    campaign.state = state

    def failed_close(campaign_id):
        """Record the read."""
        asked.append(campaign_id)
        return task

    monkeypatch.setattr(boundary_retry, "failed_close", failed_close)
    monkeypatch.setattr(admin_context, "timezone", SimpleNamespace(now=lambda: now))
    for _ in range(2):
        found = admin_context.close_failed(campaign, mode)
        assert found == (task if read else None)
    assert asked == ([campaign.pk] if read else [])
