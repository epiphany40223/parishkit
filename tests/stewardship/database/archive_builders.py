"""An archived campaign built through its genuine lifecycle owners.

Nothing in the product archives a campaign any more (an installation runs one
campaign, #145), but the database still admits the ``archived`` state until
#145's later PRs narrow it, so pages and guards are still tested against it.
These scenarios moved here from the removed Copy campaign tests.
"""

from uuid import uuid4

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.runtime import return_to_testing

from ..content_factory import content
from .campaign_builders import (
    add_draft,
    admit_test_work,
    campaign_clock,
    change,
    close_campaign,
    command,
)


def archived_campaign(store, *, archived=True, before_archive=None, returned=True):
    """Archive with genuine lifecycle owners rather than editing protected state.

    Adds a draft with an invitation email, then (when ``archived``) activates,
    closes and archives it. ``before_archive(owner_id)`` may apply extra
    source content first. With ``returned=False`` the archived campaign stays
    the current campaign (no Return to Testing), so its campaign pages remain
    addressable (#525). Returns the campaign.
    """
    actor = uuid4()
    result, owner, mail = add_draft(store, store.active(), actor)
    assert result.state == "applied"
    if before_archive:
        before_archive(owner["id"])
    row = content(owner["id"], kind="email", slot="initial")
    assert (
        change(
            store,
            store.active(),
            actor,
            [
                {"operation": "add", "section": "content", **row},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": mail["id"],
                    "values": {
                        "template_version": row["id"],
                        "subject": row["values"]["subject"],
                    },
                },
            ],
        ).state
        == "applied"
    )
    campaign = Campaign.objects.get()
    if archived:
        with campaign_clock(campaign.active_configuration.starts_at):
            command(campaign, actor, Action.ACTIVATE)
        close_campaign(campaign, actor)
        command(campaign, actor, Action.ARCHIVE)
    if archived and returned:
        return_to_testing(
            campaign_id=campaign.pk,
            request_id=uuid4(),
            expected_runtime_version=SystemConfiguration.objects.get().version,
            actor_id=actor,
            correlation_id=uuid4(),
            admit=admit_test_work,
        )
    return campaign
