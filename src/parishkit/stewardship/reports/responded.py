"""How many campaign Families have responded: one rule, with two readers.

The rule is the Response dashboard's default population, "In this campaign
today" (``portal_eligible``), and the answers that count now (``ResponseScope``:
the live ones in Production, the rehearsal's in Testing; a response Staff
entered for a Family counts as the Family's own). Home's "Campaign Families
responded" tile counts with it, and so does ``{{ families_responded }}`` in an
invitation or reminder (#3261). A database test compares both with the
dashboard's own figure.

Every function returns a total only, never a Family.
"""

from django.db.models import Exists, OuterRef, Q, Subquery

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilyEligibilityChange,
)
from parishkit.stewardship.responses.models import Submission


def answers(scope):
    """The submissions ``scope`` counts for one outer Family row."""
    return Submission.objects.filter(
        family=OuterRef("pk"),
        mode=scope.response_mode,
        rehearsal_epoch_id=scope.rehearsal_epoch_id,
    )


def responded(scope):
    """The Family filter: in the campaign today, with an answer that counts."""
    return Q(portal_eligible=True) & Q(Exists(answers(scope)))


def responded_families(scope, as_of=None):
    """Count the Families of ``scope`` that have responded: now, or at ``as_of``.

    At an instant, membership comes from the append-only eligibility history
    (each Family's newest change by then) and answers from their immutable
    submission instants, so the same instant always gives the same number,
    whatever a later response or ParishSoft refresh changes. The caller holds
    the work-order lock, under which every response and refresh commits, or
    accepts that one still in progress is not counted.
    """
    families = FamilyCampaign.objects.filter(campaign_id=scope.campaign_id)
    if as_of is None:
        return families.filter(responded(scope)).count()
    member = (
        FamilyEligibilityChange.objects.filter(
            family=OuterRef("pk"), created_at__lte=as_of
        )
        .order_by("-family_version")
        .values("portal_eligible")[:1]
    )
    return (
        families.alias(member=Subquery(member))
        .filter(Exists(answers(scope).filter(submitted_at__lte=as_of)), member=True)
        .count()
    )


def responded_now(campaign_id=None):
    """The count an editor's sample shows: now, for the answers that count now.

    ``campaign_id`` is the current campaign's when not given; before the
    first campaign the count is 0.
    """
    from .response_dashboard import counted_now

    if campaign_id is None:
        campaign_id = SystemConfiguration.objects.values_list(
            "current_campaign_id", flat=True
        ).first()
        if campaign_id is None:
            return 0
    return responded_families(counted_now(campaign_id))
