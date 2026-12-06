"""Stage the real first-campaign setup with dates relative to the SQL clock.

Several confirmed-campaign fixtures need a campaign that starts a few days
from today (a future start is confirmed as scheduled) or that started a few
days ago (it becomes active with a catch-up). They all wrap the same two
setup inputs, so this is the one place that does it.
"""

from datetime import timedelta

from parishkit.stewardship.accounts.sessions import database_now

from . import test_setup_preparation_postgresql as setup_inputs


def dated_setup(monkeypatch, days):
    """Make setup's first campaign start ``days`` from the SQL date; return the start.

    The genuine setup owners still run: the campaign's ``start_date`` and
    ``end_date`` (30 days later) and the initial invitation's ``date`` are
    the only inputs that change.
    """
    start = database_now().date() + timedelta(days=days)
    original_campaign, original_schedule = (
        setup_inputs.first_campaign,
        setup_inputs.schedule,
    )

    def dated_campaign(*args, **kwargs):
        """Preserve the genuine setup owner with dates relative to the SQL clock."""
        return original_campaign(
            *args,
            **(
                kwargs
                | {
                    "start_date": start.isoformat(),
                    "end_date": (start + timedelta(days=30)).isoformat(),
                }
            ),
        )

    def dated_schedule(*args, **kwargs):
        """Keep the real invitation on the campaign's first day."""
        return original_schedule(*args, **(kwargs | {"date": start.isoformat()}))

    monkeypatch.setattr(setup_inputs, "first_campaign", dated_campaign)
    monkeypatch.setattr(setup_inputs, "schedule", dated_schedule)
    return start
