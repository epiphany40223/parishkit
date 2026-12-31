"""When a newer invitation takes a failed one off Needs attention (#4456).

Planning makes a refused invitation again once its Family can be emailed again,
and the old email then can't be sent again (#4454). It leaves Sent mail's Needs
attention only while a newer one looks after the Family: that one was delivered,
is on its way, or is on the list itself. In every other case, and in any doubt,
the old one stays, so that no Family without its invitation drops off the list.
The admin-portal spec has the table of cases ("Invitations made again").

One newer email that does this is enough, whichever attempt it is: one that failed
is on the list itself, unless a still newer one does it in its place. Of the emails of
another version of the schedule, only a delivered one counts.

``delivery_metadata.needs_attention`` alone uses the rule. It is raw SQL, for the
self-join of ``NEWER_INVITATIONS_SQL``, over rows the web login reads.
"""

from django.db.models import BooleanField, F, Func, TextField

from parishkit.stewardship.campaigns.deliverability_recovery import (
    NEWER_INVITATIONS_SQL,
)
from parishkit.stewardship.campaigns.family_send_stop import MESSAGE_STOPPED_SQL

from .closed_mail import CLOSED_SQL
from .stuck_mail import STUCK_SQL

# The latest decision on the message ``{message}`` other than a note, or ''. Never
# NULL, so that an email nobody decided on compares as not settled (#4420).
LAST_DECISION_SQL = (
    "coalesce((SELECT dr.action FROM stewardship_delivery_resolution dr "
    "WHERE dr.message_id={message} AND dr.action<>'note' "
    "ORDER BY dr.created_at DESC, dr.id DESC LIMIT 1),'')"
)

# Whether the waiting newer email ``n`` (attempt ``rn`` of definition ``rd``) can be
# expected to go out: none of what makes dispatch cancel it, or hold it until a
# person acts, is known. A pause, which somebody chose, doesn't count, nor does
# another email that is Not sure it arrived, which is on the list itself.
_ON_ITS_WAY_SQL = (
    "(n.state IN ('pending','retry_wait') "
    "AND rd.current_revision_id=rn.revision_id "
    "AND NOT coalesce((" + CLOSED_SQL % {"campaign": "n.campaign_id"} + "),true) "
    "AND NOT " + MESSAGE_STOPPED_SQL.format(message="n.id") + " "
    "AND EXISTS (SELECT 1 FROM stewardship_family_campaign nf "
    "WHERE nf.id=n.family_id AND nf.active AND nf.email_eligible "
    "AND nf.email_deliverable) "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_restore_delivery_hold nh "
    "WHERE nh.definition_id=rn.definition_id AND nh.mode=rn.mode "
    "AND nh.target=rn.target AND nh.slot=rn.slot "
    "AND nh.state IN ('unreviewed','assumed_delivered')))"
)

# Whether the Production invitation of the email ``{message}`` was delivered to its
# Family by another email in the same Production cycle, in whatever version of the
# schedule: after a changed text or Send to the rest, planning makes it in a new one.
# A delivery's record is never changed, and a delivered email never leaves that state.
_DELIVERED_SQL = (
    "EXISTS (SELECT 1 FROM stewardship_schedule_occurrence fo "
    "JOIN stewardship_schedule_definition fd ON fd.id=fo.definition_id "
    "JOIN stewardship_schedule_fulfillment ff ON ff.definition_id=fo.definition_id "
    "AND ff.mode=fo.mode AND ff.target=fo.target AND ff.slot=fo.slot "
    "AND ff.disposition='delivered' "
    "JOIN stewardship_schedule_occurrence fn ON fn.id=ff.occurrence_id "
    "AND fn.production_cycle=fo.production_cycle "
    "JOIN stewardship_outbox_message fm ON fm.id=fn.outbox_id "
    "AND fm.state='delivered' "
    "WHERE fo.outbox_id={message} AND fd.kind='initial' AND fo.mode='production')"
)

# Whether a newer invitation looks after the Family of the failed one ``{message}``.
REPLACED_SQL = (
    "(" + _DELIVERED_SQL + " OR EXISTS (" + NEWER_INVITATIONS_SQL + " AND EXISTS ("
    "SELECT 1 FROM stewardship_outbox_message n WHERE n.id=rn.outbox_id AND ("
    "n.state IN ('delivered','submitting','delivery_unknown') "
    "OR (n.state='permanent_failure' AND "
    + LAST_DECISION_SQL.format(message="n.id")
    + "<>'confirm_unsent') OR "
    + STUCK_SQL.format(m="n")
    + " OR "
    + _ON_ITS_WAY_SQL
    + "))))"
)


def _of_message(sql, output_field):
    """``sql`` about the row's own message, as an expression on outbox messages.

    The message id is an expression rather than a table name in the text, so the
    query may be nested in another one, which renames its table.
    """
    return Func(
        F("pk"),
        template=sql.format(message="%(expressions)s"),
        output_field=output_field,
    )


def last_decision():
    """``LAST_DECISION_SQL`` for a query on outbox messages."""
    return _of_message(LAST_DECISION_SQL, TextField())


def replaced():
    """``REPLACED_SQL`` as a condition on outbox messages. It is never NULL."""
    return _of_message(REPLACED_SQL, BooleanField())
