"""Staff's decisions on census changes, as the worklist records them.

Shared by every test that needs a change reviewed or marked: one decision
through the service on the restricted web login (``decide``), Accept and Entered
by hand in one step (``mark``), and the change as stored (``fresh``).
"""

from uuid import uuid4

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.census_review import decide_census_changes
from parishkit.stewardship.responses.models import ProposedChange

from .task_logins import task_login


def fresh(row):
    """The proposal as stored now."""
    return ProposedChange.objects.get(pk=row.pk)


def decide(harness, actor, rows, action, *, note="", value=None, bulk=None, key=None):
    """One worklist decision through the service on the restricted web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return decide_census_changes(
            harness.service.store,
            actor,
            action,
            {row.pk: row.version for row in rows},
            note=note,
            request_key=key or uuid4(),
            bulk=len(rows) > 1 if bulk is None else bulk,
            value=value,
        )


def mark(harness, actor, rows, *, note="", key=None, **options):
    """Entered by hand on ``rows``, accepting each still To review first.

    Entered by hand follows an Accept (strict phase order, #1890): the old
    one-step mark of a To review By hand change is refused, so a test that
    only needs a change marked accepts it first, as Staff now do. A change
    already accepted, or Entered by hand (marked again over Entered
    incorrectly), is marked as it is. Returns the mark's result. A Member's
    name or contact change is marked too while the site's ParishSoft update is
    off, as it is in tests unless they switch it on (#3713).
    """
    waiting = [
        fresh(row)
        for row in rows
        if fresh(row).decision == "unreviewed" and fresh(row).execution == "pending"
    ]
    if waiting:
        decide(harness, actor, waiting, "accept")
    return decide(
        harness,
        actor,
        [fresh(row) for row in rows],
        "entered_by_hand",
        note=note,
        key=key,
        **options,
    )
