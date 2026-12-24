"""When a waiting Family email is sent, cancelled or held, and what decides first.

The three decisions mail dispatch asks before it hands an email over
(``receipt_disposition``, ``_scheduled_disposition`` and
``family_test_disposition``) run here on plain values, without a database.
Every expected answer below is written by hand from the specification and is
the point of this file: if one fails after a change made for Sent mail's words
(#3734), that change decides who is mailed.

Each table lists one decision's conditions in the order it judges them. Each
alone gives its answer, and of any two together the earlier one answers.
"""

from datetime import UTC, datetime, timedelta
from itertools import combinations
from types import SimpleNamespace as Values

import pytest

from parishkit.stewardship.jobs.family_mail_dispatch import _scheduled_disposition
from parishkit.stewardship.jobs.family_test_dispatch import family_test_disposition
from parishkit.stewardship.jobs.mail_holds import (
    FamilyDeliveryHeld,
    Hold,
    PlanningHeld,
)
from parishkit.stewardship.jobs.receipt_dispatch import receipt_disposition

NOW = datetime(2054, 10, 1, 12, tzinfo=UTC)
SECOND = timedelta(seconds=1)


def state(purpose, mode="production"):
    """An email of ``purpose`` that goes out now, and all it is judged by."""
    testing = mode == "testing"
    return Values(
        message=Values(
            pk="email",
            purpose=purpose,
            mode=mode,
            campaign_id="campaign",
            credential_namespace="general",
            rehearsal_epoch_id="epoch",
            not_before=NOW,
        ),
        runtime=Values(
            mode=mode,
            current_campaign_id="campaign",
            restore_review_required=False,
            active_configuration_id="configuration",
        ),
        campaign=Values(
            pk="campaign",
            state="draft" if testing else "active",
            delivery_paused=False,
            production_cycle=1,
            active_configuration=Values(ends_at=NOW + SECOND),
        ),
        population=Values(
            rehearsal_epoch_id="epoch",
            go_live_gate=False,
            population_dirty=False,
            source_generation=7,
        ),
        occurrence=Values(
            state="pending",
            revision_id="revision",
            definition=Values(current_revision_id="revision"),
            production_cycle=1,
        ),
        family=dict(
            source_generation=7,
            active=True,
            portal_eligible=True,
            email_eligible=True,
            email_deliverable=True,
        ),
        planning=None,
        template="template",
        others=set(),
        own_holds=set(),
        epoch_active=True,
        gated=False,
        source_current=True,
        ticket_live=True,
        released=False,
        stopped=False,
        invitation_unreviewed=False,
        superseded=False,
    )


class Facts:
    """The rows a decision asks for, from a ``state``, in the order asked."""

    def __init__(self, values):
        """Nothing read yet."""
        self.values = values
        self.read = []

    def __getattr__(self, name):
        """``facts.name(...)``: the value of that name, noted as read."""

        def answer(*arguments, **options):
            """A stored value, whatever is asked about it."""
            self.read.append(name)
            return getattr(self.values, name)

        return answer

    def receipt(self, message):
        """The submission, of the rehearsal the email was made in."""
        self.read.append("receipt")
        return Values(rehearsal_epoch_id=self.values.message.rehearsal_epoch_id)

    def ticket(self, message):
        """The test's ticket, of the same rehearsal."""
        self.read.append("ticket")
        return Values(rehearsal_epoch_id=self.values.message.rehearsal_epoch_id)

    def scope(self, campaign_id, *, share=False):
        """The runtime and campaign rows; scheduled email shares their lock."""
        self.read.append("scope, shared" if share else "scope")
        return Values(
            runtime=self.values.runtime, campaign=self.values.campaign, instant=NOW
        )

    def planning(self, campaign_id):
        """Refuse as the campaign's planning does."""
        self.read.append("planning")
        if self.values.planning is not None:
            raise self.values.planning

    def unsettled(self, message):
        """The states of the Family's other emails."""
        self.read.append("unsettled")
        return self.values.others

    def now(self):
        """The database's clock."""
        self.read.append("now")
        return NOW


def decide(values, **options):
    """``(answer, what was read)``: "sent", "held: reason", or why not sent."""
    decision = {"receipt": receipt_disposition, "family_test": family_test_disposition}
    facts = Facts(values)
    judge = decision.get(values.message.purpose, _scheduled_disposition)
    try:
        answer = judge(values.message, facts=facts, **options) or "sent"
    except FamilyDeliveryHeld as held:
        answer = f"held: {held.reason}"
    return answer, facts.read


def put(path, value):
    """The change that sets ``path`` ("campaign.state") to ``value``."""

    def change(values):
        """Set it."""
        *owners, name = path.split(".")
        for owner in owners:
            values = getattr(values, owner)
        if isinstance(values, dict):
            values[name] = value
        else:
            setattr(values, name, value)

    return change


def add(name, value):
    """The change that adds ``value`` to the set ``name``."""
    return lambda values: getattr(values, name).add(value)


def not_chosen(values):
    """The Family is no longer the campaign's, so has no address either."""
    values.family.update(portal_eligible=False, email_eligible=False)


OTHERS = [
    ("another may not have arrived", add("others", "delivery_unknown"), "unsettled"),
    ("another is being sent", add("others", "submitting"), "sending"),
]
OTHERS = [(name, change, f"held: {reason}") for name, change, reason in OTHERS]
NOT_DUE = [("not due", put("message.not_before", NOW + SECOND), "held: not_due")]
SOURCE = [
    ("Families changing", put("population.population_dirty", True), "held: source"),
    ("older Families", put("source_current", False), "held: source"),
]
# A confirmation waits for the Family's address, however long that takes.
ADDRESS = [
    ("no Family row", put("family", None), "held: left"),
    ("an older Family row", put("family.source_generation", 6), "held: left"),
    ("Family inactive", put("family.active", False), "held: left"),
    ("Family not chosen", not_chosen, "held: left"),
    ("no address", put("family.email_eligible", False), "held: no_address"),
    (
        "every address set aside",
        put("family.email_deliverable", False),
        "held: refused",
    ),
]
GATES = [
    ("restore under review", put("runtime.restore_review_required", True)),
    ("going live", put("population.go_live_gate", True)),
    ("campaign work", put("gated", True)),
]
GATES = [(name, change, "held: campaign") for name, change in GATES]
PAUSED = [("paused", put("campaign.delivery_paused", True), "delivery_paused")]

CONFIRMATION = [
    ("another campaign", put("runtime.current_campaign_id", "x"), "held: campaign"),
    ("another mode", put("runtime.mode", "testing"), "held: campaign"),
    ("campaign a draft", put("campaign.state", "draft"), "held: campaign"),
    ("campaign archived", put("campaign.state", "archived"), "held: campaign"),
    *GATES,
    *PAUSED,
    *SOURCE,
    *ADDRESS,
    *OTHERS,
    *NOT_DUE,
]
TESTING_CONFIRMATION = [
    ("in Production", put("runtime.mode", "production"), "scope_replaced"),
    ("another campaign", put("runtime.current_campaign_id", "x"), "scope_replaced"),
    ("another rehearsal", put("message.rehearsal_epoch_id", "x"), "scope_replaced"),
    ("rehearsal over", put("epoch_active", False), "scope_replaced"),
    ("not a draft", put("campaign.state", "scheduled"), "held: campaign"),
    *GATES,
    *PAUSED,
    *SOURCE,
    *ADDRESS,
    *OTHERS,
    *NOT_DUE,
]
# From the occurrence's own state to the restore's decisions, as every
# invitation and reminder is judged.
SCHEDULED = [
    ("old", put("message.credential_namespace", "rehearsal"), "scope_replaced"),
    ("another campaign", put("runtime.current_campaign_id", "x"), "scope_replaced"),
    ("another mode", put("runtime.mode", "x"), "scope_replaced"),
    ("rescheduled", put("occurrence.revision_id", "x"), "scope_replaced"),
    ("skipped", put("occurrence.state", "skipped"), "scope_replaced"),
    ("coalesced", put("occurrence.state", "coalesced"), "scope_replaced"),
]
OPEN = [
    ("send stopped", put("stopped", True), "send_stopped"),
    (
        "at its end",
        put("campaign.active_configuration.ends_at", NOW),
        "campaign_closed",
    ),
    ("closed", put("campaign.state", "closed"), "campaign_closed"),
    ("archived", put("campaign.state", "archived"), "campaign_closed"),
    (
        "mail being prepared",
        put("planning", PlanningHeld("held", Hold.PREPARING)),
        "held: preparing",
    ),
    ("not admitted", put("planning", PermissionError("held")), "held: campaign"),
    *PAUSED,
]
OWN = [
    ("assumed sent", add("own_holds", "assumed_delivered"), "restore_assumed_sent"),
    ("undecided", add("own_holds", "unreviewed"), "held: restore"),
]
CYCLE = [("another cycle", put("occurrence.production_cycle", 2), "scope_replaced")]
UNREAD = [("no campaign row", put("population", None), "held: source")]
INVITATION = [
    *SCHEDULED,
    *CYCLE,
    *OPEN,
    *UNREAD,
    *SOURCE,
    *OTHERS,
    *OWN,
    *NOT_DUE,
]
REMINDER = [
    *SCHEDULED,
    *CYCLE,
    *OPEN,
    *UNREAD,
    *SOURCE,
    *OTHERS,
    ("invitation undecided", put("invitation_unreviewed", True), "held: restore"),
    *OWN,
    ("overtaken", put("superseded", True), "restore_superseded"),
    *NOT_DUE,
]
TESTING_INVITATION = [
    *SCHEDULED,
    ("no campaign row", put("population", None), "scope_replaced"),
    ("another rehearsal", put("message.rehearsal_epoch_id", "x"), "scope_replaced"),
    *OPEN,
    *SOURCE,
    *OTHERS,
    *OWN,
    *NOT_DUE,
]
# A chosen-Family test for a Family without an address is cancelled, never
# held: nothing would settle it.
CHOSEN_FAMILY = [
    ("old", put("message.credential_namespace", "rehearsal"), "scope_replaced"),
    ("in Production", put("runtime.mode", "production"), "scope_replaced"),
    ("another campaign", put("runtime.current_campaign_id", "x"), "scope_replaced"),
    ("not a draft", put("campaign.state", "scheduled"), "scope_replaced"),
    ("no campaign row", put("population", None), "scope_replaced"),
    ("another rehearsal", put("message.rehearsal_epoch_id", "x"), "scope_replaced"),
    ("rehearsal over", put("epoch_active", False), "scope_replaced"),
    ("no template", put("template", None), "scope_replaced"),
    *GATES,
    ("its scope gone", put("ticket_live", False), "scope_replaced"),
    *SOURCE,
    *[(name, change, "family_ineligible") for name, change, _ in ADDRESS],
    ("not chosen", put("family.portal_eligible", False), "family_ineligible"),
    *OTHERS,
    *NOT_DUE,
]
TABLES = {
    ("receipt", "production"): CONFIRMATION,
    ("receipt", "testing"): TESTING_CONFIRMATION,
    ("initial", "production"): INVITATION,
    ("reminder", "production"): REMINDER,
    ("initial", "testing"): TESTING_INVITATION,
    ("family_test", "testing"): CHOSEN_FAMILY,
}
EMAILS = pytest.mark.parametrize("email", TABLES, ids=" ".join)


@EMAILS
def test_each_condition_alone_gives_its_answer(email):
    """And without any the email goes out."""
    assert decide(state(*email))[0] == "sent"
    found, expected = {}, {}
    for name, change, answer in TABLES[email]:
        values = state(*email)
        change(values)
        found[name], expected[name] = decide(values)[0], answer
    assert len(expected) == len(TABLES[email])
    assert found == expected


@EMAILS
def test_of_two_conditions_the_earlier_one_answers(email):
    """Every pair, so exchanging any two that answer differently fails."""
    wrong = []
    for (first, change, answer), (second, later, _) in combinations(TABLES[email], 2):
        values = state(*email)
        # Of two values for one thing, the earlier condition's stays.
        later(values)
        change(values)
        if (found := decide(values)[0]) != answer:
            wrong.append((first, second, found))
    assert wrong == []


def test_what_does_not_hold_an_email():
    """The conditions that each decision leaves to another kind of email."""
    # A confirmation goes to a Family with an address that is no longer
    # chosen for the campaign; a test, in the same state, is cancelled.
    for purpose, answer in (("receipt", "sent"), ("family_test", "family_ineligible")):
        values = state(purpose, "testing")
        values.family["portal_eligible"] = False
        assert decide(values)[0] == answer
    # A confirmation is owed after the campaign closes, and before it opens.
    for name in ("scheduled", "active", "closed"):
        values = state("receipt")
        values.campaign.state = name
        assert decide(values)[0] == "sent"
    # One released from the pause goes out; a resend is admitted during it.
    values = state("receipt")
    values.campaign.delivery_paused = True
    assert decide(values, paused_ok=True)[0] == "sent"
    values.released = True
    assert decide(values)[0] == "sent"
    # Only a reminder waits for its invitation or is overtaken.
    values = state("initial")
    values.invitation_unreviewed = values.superseded = True
    assert decide(values)[0] == "sent"
    # A chosen-Family test is sent while campaign email is paused.
    values = state("family_test", "testing")
    values.campaign.delivery_paused = True
    assert decide(values)[0] == "sent"


@pytest.mark.parametrize(
    ("email", "read"),
    [
        (
            ("receipt", "production"),
            "receipt, scope, population, gated, source_current, family, unsettled, now",
        ),
        (
            ("receipt", "testing"),
            "receipt, scope, population, epoch_active, gated, source_current, family, "
            "unsettled, now",
        ),
        (
            ("initial", "production"),
            "runtime, population, occurrence, scope, shared, stopped, planning, "
            "source_current, unsettled, own_holds, now",
        ),
        (
            ("reminder", "production"),
            "runtime, population, occurrence, scope, shared, stopped, planning, "
            "source_current, unsettled, invitation_unreviewed, own_holds, superseded, "
            "now",
        ),
        (
            ("family_test", "testing"),
            "ticket, scope, population, template, epoch_active, gated, ticket_live, "
            "source_current, family, unsettled, now",
        ),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, tuple) else "",
)
def test_an_email_that_goes_out_is_judged_by_these_rows_in_this_order(email, read):
    """Dispatch locks rows as it reads them, so their order is its lock order."""
    assert ", ".join(decide(state(*email))[1]) == read
