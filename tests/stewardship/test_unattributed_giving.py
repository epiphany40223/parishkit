"""The parish-wide totals of giving no current Family holds (#2922)."""

from datetime import date
from uuid import uuid4

import pytest

from parishkit.stewardship.source.canonical import InvalidSourcePayload
from parishkit.stewardship.source.giving import unattributed_payload
from parishkit.stewardship.source.snapshots import stage_entities


def record(kind="pledge", fund=9, amount="100.00", day="2025-09-01", **changes):
    """One stored payload, as the giving load makes it."""
    return {
        **unattributed_payload(
            kind=kind,
            fund=fund,
            amount=amount,
            day=date.fromisoformat(day),
            reason=changes.pop("reason", "anonymous"),
        ),
        **changes,
    }


@pytest.mark.parametrize(
    "changes",
    [{"kind": "gift"}, {"reason": "lost"}, {"fund_key": ""}, {"kind": None}],
)
def test_staging_refuses_an_unattributed_record_outside_its_vocabulary(changes):
    """Staging checks the stored columns before any database work."""
    with pytest.raises(InvalidSourcePayload):
        stage_entities(
            uuid4(),
            None,
            kind="unattributed",
            entities={"pledge:1": record(**changes)},
            admit=None,
        )
