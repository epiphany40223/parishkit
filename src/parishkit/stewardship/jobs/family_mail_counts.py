"""``{{ families_responded }}`` in Family mail: one number for a whole send.

Family mail keeps no values of its own: each email is rendered when it is
prepared and again just before it is sent, hours apart for a paused send. So
the number is not stored. It is counted as of one instant that the send's own
rows fix (``send_instant``), from history that only grows
(``reports.responded``), and every Family, retry and restart gets the same one.
The render that is sent is made under the work-order lock after that instant,
so everything up to it has committed; one prepared earlier is only a draft.
"""

from django.db.models import Min

from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
from parishkit.stewardship.web.presentation import number

from .family_mail_models import FamilyMailTest


def send_instant(identity):
    """The instant the send ``identity`` belongs to is counted at.

    A send is one revision of one schedule in one mode and Production cycle
    (``send_history``). Its instant is its due time, or when its first email
    was planned (its first occurrence created) if that is later: a campaign
    activated after the due time, or the first rehearsal opened after it.
    Neither changes: a revision's due time is immutable and occurrences are
    only added. Planning goes on while mail is paused, so a send paused at its
    due time keeps that instant however late it resumes. A chosen-Family test
    is no send; its instant is when the Administrator asked for it.

    Two rare cases remain (spec, "The count of Families responded"): a
    rehearsal opened after a go-live was cancelled before its cleanup keeps
    the earlier rehearsal's instant, and a restored backup can lose answers
    given before the instant.
    """
    if identity.purpose == "family_test":
        return FamilyMailTest.objects.values_list("created_at", flat=True).get(
            pk=identity.semantic_key
        )
    send = ScheduleOccurrence.objects.values(
        "definition_id", "revision_id", "mode", "production_cycle", "due_at"
    ).get(pk=identity.semantic_key)
    due = send.pop("due_at")
    planned = ScheduleOccurrence.objects.filter(**send).aggregate(
        first=Min("created_at")
    )["first"]
    return max(due, planned)


def families_responded(identity):
    """The send's count as an email shows it, with thousands separators."""
    from parishkit.stewardship.reports.responded import responded_families
    from parishkit.stewardship.reports.response_metrics import ResponseScope

    scope = ResponseScope(
        identity.campaign_id, identity.mode, identity.rehearsal_epoch_id
    )
    return number(responded_families(scope, as_of=send_instant(identity)))
