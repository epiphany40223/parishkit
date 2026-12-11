"""Synthetic pledge review items and rows for the Pledges tests."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.reports.pledge_models import PledgeReview
from parishkit.stewardship.reports.pledge_review import Item, placement
from parishkit.stewardship.responses.financial import ShareOption

SUBMITTED = datetime(2054, 10, 6, 15, 30, tzinfo=UTC)


ONLINE = "11111111-1111-4111-8111-111111111111"


OTHER = "22222222-2222-4222-8222-222222222222"


def review(
    decision="accepted", *, entered=False, amount=None, frequency=None, shares=None
):
    """An unsaved latest decision row, as the selection would return it."""
    row = PledgeReview(
        actor_id=uuid4(),
        decision=decision,
        reviewed_annual_pledge=amount,
        reviewed_frequency=frequency,
        reviewed_shares=shares,
        entered=entered,
        note="Checked with the Family",
    )
    row.created_at = SUBMITTED
    return row


def item(
    stage="to_review",
    latest=None,
    *,
    in_force=True,
    sequence=None,
    check=None,
    observed=None,
    base=None,
):
    """One pledge item; ``sequence`` defaults to 1 with a row, 0 without.

    ``stage`` is the shared selection's final stage and ``base`` the one
    its decision rows give (``stage`` unless given); ``check`` and
    ``observed`` are its latest counting refresh check's (#1704, #1747).
    """
    return Item(
        family_id=uuid4(),
        family_duid=101,
        submission_id=uuid4(),
        sequence=(1 if latest else 0) if sequence is None else sequence,
        stage=stage,
        review=latest,
        in_force=in_force,
        base_stage=base or stage,
        check=check,
        observed=None if observed is None else Decimal(observed),
    )


def pledge_row(found=None, **extra):
    """One shaped Financial stewardship row with its item, as the page reads it."""
    found = found or item(
        "to_enter_by_hand",
        review("accepted_edited", amount=Decimal("1300.00"), frequency="monthly"),
    )
    row = {
        "id": str(found.submission_id),
        "family_name": "Smith, Ann and Bob",
        "family_duid": 101,
        "active": True,
        "cannot_give": False,
        "annual": MoneyAmount(120000),
        "frequency": "weekly",
        "shares": [
            {"id": ONLINE, "label": "Online giving", "short": "Online", "text": ""},
            {"id": OTHER, "label": "Other", "short": "Other", "text": "Stock gift"},
        ],
        # What an Edit's share methods are worded and offered from (#2177).
        "family_shares": {ONLINE: "", OTHER: "Stock gift"},
        "wording": {ONLINE: ("Online giving", "Online"), OTHER: ("Other", "Other")},
        "options": (
            ShareOption(ONLINE, "Online giving", False),
            ShareOption(OTHER, "Other", True),
        ),
        "submitted_at": SUBMITTED,
        "item": found,
        "placement": placement(found),
        "decided_by": "staff@example.org" if found.review else "",
        "decided_at": SUBMITTED if found.review else None,
        "note": found.review.note if found.review else "",
    } | extra
    row["stage"] = row["placement"].stage.value
    return row
