"""Stage the real first-campaign setup with dates relative to the SQL clock.

Several confirmed-campaign fixtures need a campaign that starts a few days
from today (a future start is confirmed as scheduled) or that started a few
days ago (it becomes active with a catch-up). They all wrap the same two
setup inputs, so this is the one place that does it.

``dated_variant`` tells a snapshot key (#2742) which dates are staged, so
a dated build is snapshotted under its own key rather than building every
time.
"""

from datetime import timedelta

from parishkit.stewardship.accounts.sessions import database_now

from . import test_setup_preparation_postgresql as setup_inputs

# The setup inputs dated_setup wraps, as imported, before any test patches.
ORIGINALS = (setup_inputs.first_campaign, setup_inputs.schedule)
# How applied_patches names those two patches.
PATCHES = frozenset(
    f"{setup_inputs.__name__}.{name}" for name in ("first_campaign", "schedule")
)
# The start offsets snapshotted so far (#2742 converts +2 days, the
# scheduled campaign); any other offset builds every time.
SNAPSHOT_DAYS = frozenset({2})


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

    # What dated_variant reads: the offset, the start and what was wrapped.
    dated_campaign.dated = dated_schedule.dated = (
        days,
        start,
        (original_campaign, original_schedule),
    )
    monkeypatch.setattr(setup_inputs, "first_campaign", dated_campaign)
    monkeypatch.setattr(setup_inputs, "schedule", dated_schedule)
    return start


def dated_variant():
    """How setup's first-campaign inputs stand, for a snapshot key.

    Returns ``(suffix, reason)``. The suffix is ``""`` for the module
    originals, or `` start=<date>`` when ``dated_setup`` wrapped those
    originals with a snapshotted offset: the start date fixes every dated
    input, and a new day gives a new key. Otherwise the suffix is None and
    ``reason`` says why the build cannot be snapshotted.
    """
    current = (setup_inputs.first_campaign, setup_inputs.schedule)
    if current[0] is ORIGINALS[0] and current[1] is ORIGINALS[1]:
        return "", None
    marks = [getattr(function, "dated", None) for function in current]
    if marks[0] is None or marks[0] is not marks[1]:
        return None, "first_campaign or schedule patched"
    days, start, wrapped = marks[0]
    if wrapped[0] is not ORIGINALS[0] or wrapped[1] is not ORIGINALS[1]:
        return None, "dated over a patched first_campaign or schedule"
    if days not in SNAPSHOT_DAYS:
        return None, f"a start {days:+d} days away is not snapshotted"
    return f" start={start.isoformat()}", None
