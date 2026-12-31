"""Why an email of the campaign is looked at again instead of being sent (#3734).

Mail dispatch looks at a held email again every 30 seconds, for as long as
the hold lasts, and records no reason. So the code that decides to hold an
email names its ``Hold`` where it refuses (``family_mail_dispatch``,
``receipt_dispatch``, ``family_test_dispatch``, ``report_dispatch`` and, for
the campaign's own state, ``campaigns.family_schedule_planning``), and Sent
mail reads the reason by running that same code without locks
(``delivery_reads._reasons``).
``WORDS`` is what the pages then say. Nothing here decides whether or when an
email is sent.
"""

from enum import StrEnum
from typing import NamedTuple

from django.utils.translation import gettext_lazy as _


class Hold(StrEnum):
    """One reason an unsent email of the campaign waits."""

    PAUSED = "paused"
    # The campaign is not open for sending: go-live or other campaign work.
    CAMPAIGN = "campaign"
    # Production is confirmed, and the mail already due is still prepared.
    PREPARING = "preparing"
    LINKS = "links"
    SOURCE = "source"
    # The Family has left the campaign, or has no address to send to.
    LEFT = "left"
    NO_ADDRESS = "no_address"
    REFUSED = "refused"
    # Another email to the Family is being sent, or may not have arrived.
    SENDING = "sending"
    UNSETTLED = "unsettled"
    RESTORE = "restore"
    NOT_DUE = "not_due"
    # A report email, whose recipient a change not applied yet takes away (#4144).
    LEAVING = "leaving"
    # An invitation or reminder after the close: dispatch cancels it when it
    # next looks at it (#4426). No hold of dispatch's; only the pages name it.
    CLOSED = "closed"
    # What the mail sender last reported of itself
    # (``service_status_models.SENDER_STATES``), not a decision on one email.
    HALTED = "halted"
    OUTAGE = "outage_paused"
    GMAIL = "gmail_held"
    DAILY = "daily_limit"


class FamilyDeliveryHeld(PermissionError):
    """Temporary admission loss is not a failed provider or rendering attempt.

    ``reason`` is the ``Hold`` a page can say, or None where no page does.
    """

    def __init__(self, message, reason=None):
        """Keep the reason beside the log's words."""
        super().__init__(message)
        self.reason = reason


class PlanningHeld(PermissionError):
    """Ordinary Family planning is held, for the ``Hold`` in ``reason``."""

    def __init__(self, message, reason):
        """Keep the reason beside the log's words."""
        super().__init__(message)
        self.reason = reason


class HoldWords(NamedTuple):
    """What the pages say of one ``Hold``.

    ``short`` is Sent mail's line in the row, ``text`` and ``todo`` the
    email's page. ``page`` is the URL name of where to act, linked as
    ``link``: ``delivery`` is the other email, ``timeline`` the Family's
    page and ``delivery_refusals`` the Family's refused addresses.
    ``attention`` says that the wait lasts until a person acts, so it is
    drawn as a warning; a wait that ends by itself never is.
    """

    short: str
    text: str
    todo: str = ""
    page: str = ""
    link: str = ""
    attention: bool = False


WORDS = {
    Hold.PAUSED: HoldWords(
        _("Waits while campaign email is paused"),
        # The page's own paused notice says it, for every kind of email.
        "",
        page="delivery_control",
    ),
    Hold.CAMPAIGN: HoldWords(
        _("Waits until the campaign is open for sending"),
        _(
            "It waits because the campaign is not open for sending right now, "
            "for example because its start date has not come, or while going live "
            "or another change to the campaign is under way."
        ),
        _("It is sent by itself once it is open. To see how sending stands, open"),
        "mail_queue",
        _("Mail queue"),
    ),
    Hold.PREPARING: HoldWords(
        _("Waits while mail is prepared after going live"),
        _(
            "It waits because the mail already due when the campaign went live "
            "is still being prepared, and none of it goes out until that is done."
        ),
        _("To see the progress, or to choose Retry if it failed, open"),
        "production_progress",
        _("Production activation"),
    ),
    Hold.LINKS: HoldWords(
        _("Waits until the Family links are made"),
        _(
            "It waits because each Testing email carries its Family's link, and "
            "the links are not made yet."
        ),
        _("A full refresh from ParishSoft makes them. Start one on"),
        "source_refresh",
        _("Refresh from ParishSoft"),
        attention=True,
    ),
    Hold.SOURCE: HoldWords(
        _("Waits while ParishSoft data is updated"),
        _(
            "It waits while the campaign's Families are brought up to date with "
            "the latest ParishSoft data. That usually takes a minute or two, and "
            "it is then sent by itself."
        ),
        _("If it takes much longer, check the last refresh on"),
        "source_refresh",
        _("Refresh from ParishSoft"),
    ),
    Hold.LEFT: HoldWords(
        _("The Family is no longer in this campaign"),
        _(
            "It waits because the latest ParishSoft data no longer puts this "
            "Family in the campaign."
        ),
        _(
            "If the Family belongs in it, correct the Family in ParishSoft: the "
            "next refresh brings that in, and this email is then sent by itself. "
            "See what the Family was sent and answered on"
        ),
        "timeline",
        _("the Family's Timeline"),
        attention=True,
    ),
    Hold.NO_ADDRESS: HoldWords(
        _("The Family has no email address"),
        _(
            "It waits because the latest ParishSoft data has no usable email "
            "address for this Family's heads of household."
        ),
        _(
            "Add one in ParishSoft: the next refresh brings it in, and this email "
            "is then sent by itself. See what the Family was sent and answered on"
        ),
        "timeline",
        _("the Family's Timeline"),
        attention=True,
    ),
    Hold.REFUSED: HoldWords(
        _("Every address of the Family is set aside"),
        _(
            "It waits because every email address of this Family is set aside, "
            "after the mail service refused it or it was reported bounced."
        ),
        _(
            "Correct the address in ParishSoft (the next refresh brings it in), or "
            "clear it once the mailbox works again. This email is then sent by "
            "itself. The addresses are on"
        ),
        "delivery_refusals",
        _("Refused addresses"),
        attention=True,
    ),
    Hold.SENDING: HoldWords(
        _("Waits while another email to the Family is sent"),
        _(
            "It waits while another email to this Family is handed to the mail "
            "service. That usually takes a minute or two, and it is then sent by "
            "itself."
        ),
    ),
    Hold.UNSETTLED: HoldWords(
        _("Another email to the Family may not have arrived"),
        _(
            "It waits because it is not certain whether another email to this "
            "Family arrived."
        ),
        _("Settle that email on its page first:"),
        "delivery",
        attention=True,
    ),
    Hold.RESTORE: HoldWords(
        _("Waits for a decision after the restore"),
        _(
            "It waits because, since a restore, an email to this Family waits for "
            "a decision."
        ),
        _("An Administrator decides on"),
        "held_emails",
        _("Held emails"),
        attention=True,
    ),
    # Its page gives the time; the list's own words say queued or waiting to
    # retry.
    Hold.NOT_DUE: HoldWords("", ""),
    Hold.LEAVING: HoldWords(
        _("Waits for a change that takes this recipient off the report"),
        _(
            "It waits because a change to the report or to Users that takes this "
            "recipient off the report, or deletes it, is not applied yet. Once it is "
            "applied, this email is cancelled. If the change is not made after all, "
            "the email is sent by itself. If it still waits after 20 minutes, ask the "
            "server operator why."
        ),
    ),
    Hold.CLOSED: HoldWords(
        _("Won't be sent: the campaign has closed"),
        _(
            "This email won't be sent, because the campaign has closed. It is "
            "cancelled by itself, so nothing is left to do."
        ),
    ),
    Hold.HALTED: HoldWords(
        "",
        _(
            "It waits because the mail sender is halted: a fault that waiting "
            "cannot fix stopped all sending."
        ),
        _("See what to do on"),
        "system_health",
        _("System health"),
        attention=True,
    ),
    Hold.OUTAGE: HoldWords(
        "",
        _(
            "It waits because sending is paused after a mail outage. It is tried "
            "again by itself."
        ),
        _("See when on"),
        "system_health",
        _("System health"),
    ),
    Hold.GMAIL: HoldWords(
        "",
        _(
            "It waits because Gmail has asked the mail sender to stop for now "
            "(Gmail's own sending limit). Sending starts again by itself."
        ),
        _("See when on"),
        "system_health",
        _("System health"),
    ),
    Hold.DAILY: HoldWords(
        "",
        _(
            "It waits because this server's daily limit for Family email is "
            "reached. It goes out by itself as the count of emails sent in the "
            "last 24 hours falls."
        ),
        _("See when on"),
        "system_health",
        _("System health"),
    ),
}
