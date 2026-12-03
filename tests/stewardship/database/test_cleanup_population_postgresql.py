"""A population larger than the production batch budget exercises real cleanup."""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCheckpoint,
    ProductionTransitionRequest,
)

from .campaign_builders import campaign_clock
from .credential_builders import family_campaign, rehearse, sign_in_testing
from .test_cleanup_tasks_postgresql import queued, run

pytestmark = pytest.mark.django_db(transaction=True)


def populated_cleanup(tmp_path, count):
    """Sign every Family in to Testing, through the real login function."""
    _, campaign, _, rings = family_campaign(tmp_path, count=count)
    with campaign_clock(campaign.active_configuration.starts_at):
        rehearse(campaign, rings)
        for family in FamilyCampaign.objects.all():
            sign_in_testing(rings, family)
        status = queued(SimpleNamespace(campaign=campaign))
    return status


def test_default_batch_cleans_more_than_one_population_window(tmp_path):
    """Real default-size batches make bounded progress across a bulk manifest."""
    status = populated_cleanup(tmp_path, 501)
    assert status.inventory_total == 1_002
    assert run(status)
    request = ProductionTransitionRequest.objects.get(pk=status.request_id)
    checkpoints = list(
        ProductionCleanupCheckpoint.objects.filter(request=request)
        .order_by("sequence")
        .values_list("deleted_count", flat=True)
    )
    assert len(checkpoints) >= 3 and max(checkpoints) == 500
    assert sum(checkpoints) == 1_002
    assert request.state == "cleanup_complete"
