"""Staff's decisions on census changes, as the worklist records them.

Shared by every test that needs a change reviewed or marked: one decision
through the service on the restricted web login (``decide``), Accept and Entered
by hand in one step (``mark``), and the change as stored (``fresh``). Also the
mark of an Automatic change (``mark_automatic``), which only the database admits.
"""

from uuid import uuid4

from django.db.models import F

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.census_review import decide_census_changes
from parishkit.stewardship.responses.models import ProposalResolution, ProposedChange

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
    incorrectly), is marked as it is. Returns the mark's result.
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


def mark_automatic(actor, proposal):
    """Record Entered by hand on an Automatic change as the web login would.

    The service refuses that mark (#3713), so this writes what it records for any
    other change, its history row, its result and its audit event, and leaves the
    decision to the database. Returns the change as stored then.
    """
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), work_transaction():
        resolution = ProposalResolution.objects.create(
            actor_id=actor,
            request_key=uuid4(),
            proposal_id=proposal.pk,
            expected_version=proposal.version,
            action="entered",
            note="Typed it in",
        )
        ProposedChange.objects.filter(pk=proposal.pk).update(
            version=F("version") + 1, execution="resolved_external"
        )
        record_action(
            Action.CENSUS_CHANGE_UPDATED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor,
            subject_id=resolution.pk,
            campaign_id=proposal.submission.campaign_id,
            current_parish=True,
            context={
                "outcome": Outcome.CHANGED,
                "before_version": proposal.version,
                "after_version": proposal.version + 1,
            },
        )
    return fresh(proposal)
