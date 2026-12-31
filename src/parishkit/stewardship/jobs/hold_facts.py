"""What the decision to send a Family email reads, for dispatch and for pages.

``receipt_dispatch.receipt_disposition``,
``family_mail_dispatch._scheduled_disposition`` and
``family_test_dispatch.family_test_disposition`` decide whether an unsent
email goes out, is cancelled or waits (a ``mail_holds.Hold``). They ask a
``facts`` object for every row they judge, so one body of rules serves both
readers and a page cannot drift from what dispatch does (#3734):

- ``DispatchFacts``, dispatch's own: one email, each row read when the
  decision asks for it, under the work order and with its row locks.
- ``PageFacts``, a page's: the waiting emails of one page of Sent mail (or
  one email's page), read without any lock, once per page rather than once
  per email. It is a hint for a reader and never authority to send.
"""

from functools import cached_property

from django.core.exceptions import ObjectDoesNotExist
from django.db import connection

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.family_schedule_planning import (
    _planning_scope,
    snapshot_planning_scope,
)
from parishkit.stewardship.campaigns.family_send_stop import occurrence_stopped
from parishkit.stewardship.campaigns.models import CampaignWorkGate, RestoreDeliveryHold
from parishkit.stewardship.campaigns.restore_review import later_reminder_reached
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
from parishkit.stewardship.source.snapshot_models import SourceCurrent

from .admission import WorkScope, _scope
from .loop_settings import LoopSettings
from .mail_holds import FamilyDeliveryHeld, Hold
from .outbox_models import OutboxMessage
from .ownership import database_now

# The Family emails whose wait a page explains. A report email waits for
# reasons of its own (report-emails spec), of which the pages name one
# (``report_email_cohort.leaving_recipients``, #4144), and notices for none.
FAMILY_PURPOSES = frozenset({"initial", "reminder", "receipt", "family_test"})
FAMILY_FACTS = (
    "id",
    "campaign_id",
    "source_generation",
    "active",
    "portal_eligible",
    "email_eligible",
    "email_deliverable",
)


def _unsettled(**scope):
    """Emails being handed over, or whose outcome nobody knows yet."""
    return OutboxMessage.objects.filter(
        state__in=("submitting", "delivery_unknown"), **scope
    )


def unsettled_hold(states):
    """The hold of another email to the Family in one of ``states``, or None.

    One not sure it arrived waits for a person; one being handed to the mail
    service settles by itself.
    """
    if "delivery_unknown" in states:
        return Hold.UNSETTLED
    return Hold.SENDING if states else None


def address_hold(family, population):
    """Why the Family's row gives an email no address to go to, or None.

    ``family`` is its ``FAMILY_FACTS`` (or None), judged against the source
    generation ``population`` was last brought up to.
    """
    if (
        family is None
        or family["source_generation"] != population.source_generation
        or not family["active"]
    ):
        return Hold.LEFT
    if not family["email_eligible"]:
        # A Family chosen for the campaign lacks only an address.
        return Hold.NO_ADDRESS if family["portal_eligible"] else Hold.LEFT
    return None if family["email_deliverable"] else Hold.REFUSED


class DispatchFacts:
    """Each row when the decision asks for it, under dispatch's locks."""

    def runtime(self):
        """The system configuration."""
        return SystemConfiguration.objects.get()

    def scope(self, campaign_id, *, share=False):
        """The locked runtime and campaign rows (``admission._scope``)."""
        return _scope(campaign_id, share=share)

    def planning(self, campaign_id):
        """Refuse (PermissionError) while ordinary planning is held."""
        _planning_scope(campaign_id, share=True)

    def population(self, campaign_id):
        """The campaign's credential row, or None."""
        return CampaignCredentialState.objects.filter(campaign_id=campaign_id).first()

    def epoch_active(self, epoch_id, campaign_id):
        """Whether the rehearsal is the campaign's and still active."""
        return RehearsalEpoch.objects.filter(
            pk=epoch_id, campaign_id=campaign_id, state="active"
        ).exists()

    def gated(self, campaign_id):
        """Whether other campaign work holds the campaign."""
        return (
            CampaignWorkGate.objects.filter(campaign_id=campaign_id)
            .exclude(state="released")
            .exists()
        )

    def source_current(self, population):
        """Whether the campaign's Families match the current ParishSoft data."""
        return SourceCurrent.objects.filter(
            snapshot_id=population.source_snapshot_id,
            generation=population.source_generation,
        ).exists()

    def receipt(self, message):
        """The confirmation's submission, its binding proved."""
        from .receipt_dispatch import bound_receipt

        return bound_receipt(message)

    def ticket(self, message):
        """The chosen-Family test's ticket, its binding proved."""
        from .family_test_dispatch import bound_family_test

        return bound_family_test(message)

    def template(self, message, scope):
        """The active version of the test's template record, or None."""
        from .family_test_dispatch import active_template

        return active_template(message, scope)

    def ticket_live(self, ticket, configuration_id, template):
        """Whether the test's own scope still stands."""
        from .family_test_dispatch import _ticket_scope_live

        return _ticket_scope_live(ticket, configuration_id, template)

    def released(self, message):
        """Whether an Administrator released this one email from the pause."""
        from .delivery_pause import message_released

        return message_released(message)

    def occurrence(self, message):
        """The scheduled email's occurrence, with its definition."""
        return ScheduleOccurrence.objects.select_related("definition").get(
            pk=message.semantic_key
        )

    def stopped(self, occurrence, mode):
        """Whether an Administrator stopped the occurrence's send."""
        return occurrence_stopped(occurrence, mode)

    def family(self, message):
        """The Family's ``FAMILY_FACTS`` in the email's campaign, or None."""
        return (
            FamilyCampaign.objects.filter(
                pk=message.family_id, campaign_id=message.campaign_id
            )
            .values(*FAMILY_FACTS)
            .first()
        )

    def unsettled(self, message):
        """The states of the Family's other emails not settled yet."""
        return set(
            _unsettled(
                family_id=message.family_id,
                campaign_id=message.campaign_id,
                mode=message.mode,
            )
            .exclude(pk=message.pk)
            .values_list("state", flat=True)
        )

    def invitation_unreviewed(self, message, occurrence):
        """Whether the Family's invitation awaits its decision after a restore."""
        return RestoreDeliveryHold.objects.filter(
            definition__campaign_id=message.campaign_id,
            definition__kind="initial",
            mode=message.mode,
            target=occurrence.target,
            slot="once",
            state="unreviewed",
        ).exists()

    def _own(self, message, occurrence):
        """The restore holds on this very email."""
        return RestoreDeliveryHold.objects.filter(
            definition_id=occurrence.definition_id,
            mode=message.mode,
            target=occurrence.target,
            slot=occurrence.slot,
        )

    def own_holds(self, message, occurrence):
        """The states of the restore holds that keep this email unsent."""
        return set(
            self._own(message, occurrence)
            .filter(state__in=("unreviewed", "assumed_delivered"))
            .values_list("state", flat=True)
        )

    def superseded(self, message, occurrence):
        """Whether a later reminder overtook this one, sent again after a restore."""
        return self._own(message, occurrence).filter(
            state="resend_authorized"
        ).exists() and later_reminder_reached(
            occurrence.definition, message.mode, occurrence.target, occurrence.due_at
        )

    def now(self):
        """The database's clock, which ``not_before`` is written on."""
        return database_now()


DISPATCH = DispatchFacts()


class PageFacts(DispatchFacts):
    """The same facts for the waiting ``messages`` of one page, without locks.

    What belongs to the campaign is read once (``LoopSettings``, the
    scheduler's own unlocked copy); what belongs to an email or its Family
    is read for all of them in one query, and only if a decision asks for it.

    Three facts are left out, because they only cancel an email that dispatch
    is about to look at: a test whose template or requester is gone
    (``template``, ``ticket_live``) and an overtaken reminder
    (``superseded``). Such an email reads as waiting without a reason until
    then.
    """

    def __init__(self, messages):
        """Read nothing yet."""
        self.messages = messages
        self.settings = LoopSettings()
        self._memo = {}

    def _once(self, key, read):
        """``read()``, once per page for ``key``."""
        if key not in self._memo:
            self._memo[key] = read()
        return self._memo[key]

    def _families(self):
        """The Family ids of the page's emails."""
        return {message.family_id for message in self.messages}

    def _purposes(self, *purposes):
        """The page's emails of these kinds."""
        return [row for row in self.messages if row.purpose in purposes]

    def runtime(self):
        """The configuration, read once."""
        return self.settings.runtime

    def scope(self, campaign_id, *, share=False):
        """The current campaign's rows, unlocked.

        An email of another campaign is never sent. Refused here, it reads
        as waiting without a reason.
        """
        if campaign_id is None or campaign_id != self.settings.campaign_id:
            raise PermissionError("The email's campaign is not the current one.")
        return self._once(
            "scope", lambda: WorkScope(self.runtime(), self.settings.campaign, _now())
        )

    def _planning(self):
        """The refusal the scheduler's unlocked planning read meets, or None."""
        try:
            snapshot_planning_scope(self.settings)
        except PermissionError as error:
            return error
        return None

    def planning(self, campaign_id):
        """Refuse as ``_planning_scope`` does, from the same predicate."""
        error = self._once("planning", self._planning)
        if error is not None:
            raise error

    def population(self, campaign_id):
        """Once per campaign."""
        return self._once(
            ("population", campaign_id),
            lambda: super(PageFacts, self).population(campaign_id),
        )

    def epoch_active(self, epoch_id, campaign_id):
        """Once per rehearsal."""
        return self._once(
            ("epoch", epoch_id, campaign_id),
            lambda: super(PageFacts, self).epoch_active(epoch_id, campaign_id),
        )

    def gated(self, campaign_id):
        """The scheduler's unlocked copy; ``scope`` admits only its campaign."""
        return self.settings.gated

    def source_current(self, population):
        """Once per campaign."""
        return self._once(
            ("source", population.pk),
            lambda: super(PageFacts, self).source_current(population),
        )

    @cached_property
    def _submissions(self):
        """The confirmations' submissions, by id, without any answer."""
        from parishkit.stewardship.responses.models import Submission

        return Submission.objects.only("id", "rehearsal_epoch_id").in_bulk(
            [row.semantic_key for row in self._purposes("receipt")]
        )

    def receipt(self, message):
        """Only its rehearsal is read; dispatch alone proves the binding."""
        if message.semantic_key not in self._submissions:
            raise ObjectDoesNotExist("The confirmation's submission is missing.")
        return self._submissions[message.semantic_key]

    def ticket(self, message):
        """The email itself carries its ticket's rehearsal."""
        return message

    def template(self, message, scope):
        """Assumed current; see the class."""
        return True

    def ticket_live(self, ticket, configuration_id, template):
        """Assumed live; see the class."""
        return True

    @cached_property
    def _released(self):
        """The emails released from the pause, each judged in one statement."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM unnest(%s::uuid[]) AS id "
                "WHERE stewardship_delivery_message_released_v1(id)",
                [[row.pk for row in self.messages]],
            )
            return {identifier for (identifier,) in cursor.fetchall()}

    def released(self, message):
        """Whether the email is among them."""
        return message.pk in self._released

    @cached_property
    def _occurrences(self):
        """The scheduled emails' occurrences, by id."""
        return ScheduleOccurrence.objects.select_related("definition").in_bulk(
            [row.semantic_key for row in self._purposes("initial", "reminder")]
        )

    def occurrence(self, message):
        """The email's occurrence."""
        if message.semantic_key not in self._occurrences:
            raise ObjectDoesNotExist("The email's occurrence is missing.")
        return self._occurrences[message.semantic_key]

    def stopped(self, occurrence, mode):
        """Once per send: a page holds the emails of a few sends at most."""
        return self._once(
            (
                "stopped",
                occurrence.definition_id,
                occurrence.revision_id,
                occurrence.production_cycle,
                mode,
            ),
            lambda: super(PageFacts, self).stopped(occurrence, mode),
        )

    @cached_property
    def _family_rows(self):
        """Each Family's ``FAMILY_FACTS``, by id."""
        rows = FamilyCampaign.objects.filter(pk__in=self._families())
        return {row["id"]: row for row in rows.values(*FAMILY_FACTS)}

    def family(self, message):
        """The Family's row, if it is the email's campaign's.

        Without a snapshot, a refresh may land between reading the campaign's
        row and the Families': they are then newer, not gone from the campaign.
        """
        row = self._family_rows.get(message.family_id)
        if row is None or row["campaign_id"] != message.campaign_id:
            return None
        population = self.population(message.campaign_id)
        if row["source_generation"] > population.source_generation:
            raise FamilyDeliveryHeld("The Families were just updated.", Hold.SOURCE)
        return row

    @cached_property
    def _unsettled_rows(self):
        """These Families' unsettled emails, oldest first, by Family."""
        found = {}
        for row in (
            _unsettled(family_id__in=self._families())
            .order_by("created_at", "id")
            .values("id", "purpose", "state", "family_id", "campaign_id", "mode")
        ):
            key = (row["family_id"], row["campaign_id"], row["mode"])
            found.setdefault(key, []).append(row)
        return found

    def _others(self, message):
        """The Family's other unsettled emails, oldest first."""
        key = (message.family_id, message.campaign_id, message.mode)
        rows = self._unsettled_rows.get(key, ())
        return [row for row in rows if row["id"] != message.pk]

    def unsettled(self, message):
        """Their states."""
        return {row["state"] for row in self._others(message)}

    def uncertain_email(self, message):
        """The oldest of them that may not have arrived, or None."""
        return next(
            (
                row
                for row in self._others(message)
                if row["state"] == "delivery_unknown"
            ),
            None,
        )

    @cached_property
    def _restore_rows(self):
        """The undecided and assumed-sent restore holds of these Families."""
        return list(
            RestoreDeliveryHold.objects.filter(
                target__in=[f"family:{family}" for family in self._families()],
                state__in=("unreviewed", "assumed_delivered"),
            ).values(
                "definition_id",
                "definition__campaign_id",
                "definition__kind",
                "mode",
                "target",
                "slot",
                "state",
            )
        )

    def invitation_unreviewed(self, message, occurrence):
        """As dispatch asks, among the rows read."""
        return any(
            row["definition__campaign_id"] == message.campaign_id
            and row["definition__kind"] == "initial"
            and row["slot"] == "once"
            and row["state"] == "unreviewed"
            and (row["mode"], row["target"]) == (message.mode, occurrence.target)
            for row in self._restore_rows
        )

    def own_holds(self, message, occurrence):
        """As dispatch asks, among the rows read."""
        own = (occurrence.definition_id, message.mode, occurrence.target)
        return {
            row["state"]
            for row in self._restore_rows
            if (row["definition_id"], row["mode"], row["target"]) == own
            and row["slot"] == occurrence.slot
        }

    def superseded(self, message, occurrence):
        """Not read; see the class."""
        return False

    def now(self):
        """One instant for the page, which may read outside a transaction."""
        from parishkit.stewardship.accounts.sessions import database_now

        return self._once("now", database_now)


def _decide(message, facts):
    """What dispatch would decide about ``message`` now, by its own rules."""
    from .family_mail_dispatch import _scheduled_disposition
    from .family_test_dispatch import family_test_disposition
    from .receipt_dispatch import receipt_disposition

    if message.purpose == "receipt":
        return receipt_disposition(message, facts=facts)
    if message.purpose == "family_test":
        return family_test_disposition(message, facts=facts)
    return _scheduled_disposition(message, facts)


def _hold(message, facts):
    """The ``Hold`` an unsent email waits for, or None.

    None for one that dispatch would send, or cancel, when it next looks at
    it, except that one the close cancels says so (#4426): dispatch looks at
    it only when its next try is due, up to 12 hours later. While email is
    paused, an email that another uncertain one holds as well names that one:
    a person can settle it now, and must before mail can resume.
    """
    try:
        reason = _decide(message, facts)
    except FamilyDeliveryHeld as error:
        return error.reason
    except (PermissionError, ObjectDoesNotExist):
        return None
    if reason == "campaign_closed":
        return Hold.CLOSED
    if reason != "delivery_paused":
        return None
    return Hold.UNSETTLED if facts.uncertain_email(message) else Hold.PAUSED


def read_waits(message_ids):
    """``{message id: (Hold or None, other email or None)}`` for a page's emails.

    ``message_ids`` are emails still waiting to be sent; one of a kind that is
    no Family's is left out of the answer. The other email (``id`` and
    ``purpose``) is the oldest of the Family's that may not have arrived, for
    ``Hold.UNSETTLED``. No lock is taken and nothing is written. The number
    of queries does not grow with the number of emails, and is zero without
    any.
    """
    from .family_mail_dispatch import DISPOSITION_FIELDS

    if not message_ids:
        return {}
    messages = list(
        OutboxMessage.objects.only(*DISPOSITION_FIELDS).filter(
            pk__in=message_ids,
            purpose__in=FAMILY_PURPOSES,
            state__in=("pending", "retry_wait"),
        )
    )
    facts = PageFacts(messages)
    waits = {}
    for message in messages:
        reason = _hold(message, facts)
        other = facts.uncertain_email(message) if reason == Hold.UNSETTLED else None
        waits[message.pk] = (reason, other)
    return waits
