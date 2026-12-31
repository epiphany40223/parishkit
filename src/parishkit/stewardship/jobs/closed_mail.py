"""The one rule for an email that the campaign's close leaves unsent (#4426).

Mail dispatch never sends an invitation or reminder once the campaign has
closed: it cancels the email when it next looks at it
(``family_mail_dispatch._scheduled_disposition``, ``campaign_closed``). For one
that the mail service refused for now, that is the time of its next try, up to
12 hours later. Until then the email still reads ``retry_wait``, though nobody
will send it. So the pages that count the emails still to send, or name the
next try, leave it out through this module. The same goes for the later tries of
a delivered email at a second address (``address_retry``), which the close ends
too: the words on them of Mail queue and of the email's own page follow the
same rule (#4439).

Only the pages read this rule. The close itself doesn't touch the email: the
database binds a task's due time to its retry, and the close must neither wait
for mail nor fail because of it. Confirmations and report emails still go out
after the close, so the rule never covers them.
"""

from django.db.models import DateTimeField, Exists, Func, OuterRef, Q

from .stuck_mail import WAITING_STATES

# The states of a campaign that has closed, and the emails that end with it.
CLOSED_STATES = ("closed", "archived")
ENDING_PURPOSES = ("initial", "reminder")

# Whether the campaign ``%(campaign)s`` has closed, or its end has passed and
# the task that closes it is about to run, as dispatch decides it.
CLOSED_SQL = (
    "SELECT c.state IN ('closed','archived') "
    "OR public.stewardship_campaign_now_v1()>=cc.ends_at AS closed "
    "FROM stewardship_campaign c "
    "JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id "
    "WHERE c.id=%(campaign)s"
)


def closed_unsent():
    """The rule as a filter on outbox messages: waiting, and never to be sent.

    It reads the campaign only for the few waiting invitations and reminders.
    It is never NULL, so it can be negated.
    """
    return Q(state__in=WAITING_STATES, purpose__in=ENDING_PURPOSES) & campaign_closed()


def campaign_closed():
    """``CLOSED_SQL`` as a filter on outbox messages: their campaign has closed."""
    from parishkit.stewardship.campaigns.models import Campaign

    now = Func(
        function="public.stewardship_campaign_now_v1", output_field=DateTimeField()
    )
    closed = Campaign.objects.filter(pk=OuterRef("campaign_id")).filter(
        Q(state__in=CLOSED_STATES) | Q(active_configuration__ends_at__lte=now)
    )
    return Q(Exists(closed))
