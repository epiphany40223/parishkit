"""The next Family email that the applied mail schedules send, by its own moment.

Home names it (admin-portal spec, "Home page"), and so do Confirm Production
and Production activation for the invitation (#4019), which would otherwise
leave a small parish expecting the emails the moment it confirms.
"""

from parishkit.stewardship.campaigns.models import ScheduleRevision


def next_family_mail(version_id, campaign_id, now, kinds=("initial", "reminder")):
    """The next send still ahead at ``now`` as ``{"kind", "due_at"}``, or None.

    ``version_id`` is the applied configuration version (an id, or a query
    that selects it).
    """
    return (
        ScheduleRevision.objects.filter(
            configuration_id=version_id,
            campaign_id=campaign_id,
            kind__in=kinds,
            due_at__gt=now,
        )
        .order_by("due_at", "record_id")
        .values("kind", "due_at")
        .first()
    )


def planned_invitation(campaign_id, now):
    """When the invitation goes out, while that is still ahead, or None.

    None once it is due: the counts of the emails due at once say it then.
    """
    from .runtime_models import SystemConfiguration

    applied = SystemConfiguration.objects.values("active_configuration_id")[:1]
    planned = next_family_mail(applied, campaign_id, now, kinds=("initial",))
    return planned and planned["due_at"]
