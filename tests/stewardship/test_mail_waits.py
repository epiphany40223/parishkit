"""What a waiting email waits for: its reasons and their words (#3734).

The decision itself is read on real rows in
database/test_mail_waits_postgresql.py; here each reason has words, a link
that resolves and the right tone, and the two judgements dispatch and the
pages share are checked case by case.
"""

import re
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.utils.html import escape

from parishkit.stewardship.jobs import delivery_reads, hold_facts
from parishkit.stewardship.jobs.hold_facts import (
    DispatchFacts,
    PageFacts,
    address_hold,
    unsettled_hold,
)
from parishkit.stewardship.jobs.mail_holds import (
    WORDS,
    FamilyDeliveryHeld,
    Hold,
)
from parishkit.stewardship.jobs.service_status_models import SENDER_STATES
from parishkit.stewardship.reports import report_email_cohort

from .browser.delivery_components import components, wait

MESSAGE = dict(
    family_id="00000000-0000-0000-0000-000000000011", family__family_duid=12345
)
# The waits that last until a person acts; every other ends by itself.
FOR_A_PERSON = {
    Hold.LINKS,
    Hold.LEFT,
    Hold.NO_ADDRESS,
    Hold.REFUSED,
    Hold.UNSETTLED,
    Hold.RESTORE,
    Hold.HALTED,
}


def test_every_reason_has_words_and_the_right_tone():
    """A warning only where a person must act, and always with a link to it."""
    assert set(WORDS) == set(Hold)
    assert {hold for hold, words in WORDS.items() if words.attention} == FOR_A_PERSON
    for hold, words in WORDS.items():
        said = f"{words.short} {words.text} {words.todo}"
        assert "Family ID" not in said and "outbox" not in said
        assert bool(words.todo) <= bool(words.page)
        assert not words.attention or (words.text and words.todo and words.page), hold
    assert set(SENDER_STATES) - {"running"} <= set(Hold)


@pytest.mark.parametrize("hold", [hold for hold in Hold if WORDS[hold].page])
def test_every_link_opens_a_page(hold):
    """Each names an Admin page; one about addresses opens the Family's."""
    href = wait(MESSAGE, hold)["href"]
    assert href.startswith("/admin/")
    assert ("?duid=12345" in href) is (hold == Hold.REFUSED)
    assert (MESSAGE["family_id"] in href) is (hold in {Hold.LEFT, Hold.NO_ADDRESS})


def family(**changes):
    """A Family that dispatch may mail, with ``changes``."""
    return (
        dict(
            source_generation=7,
            active=True,
            portal_eligible=True,
            email_eligible=True,
            email_deliverable=True,
        )
        | changes
    )


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (family(), None),
        (None, Hold.LEFT),
        (family(source_generation=6), Hold.LEFT),
        (family(active=False), Hold.LEFT),
        (family(portal_eligible=False, email_eligible=False), Hold.LEFT),
        (family(email_eligible=False), Hold.NO_ADDRESS),
        (family(email_deliverable=False), Hold.REFUSED),
    ],
)
def test_a_family_without_an_address_to_send_to(row, reason):
    """Why its email has nowhere to go."""
    assert address_hold(row, SimpleNamespace(source_generation=7)) == reason


def test_an_uncertain_email_outranks_one_being_sent():
    """Only an uncertain one needs a person."""
    assert unsettled_hold(set()) is None
    assert unsettled_hold({"submitting"}) == Hold.SENDING
    assert unsettled_hold({"submitting", "delivery_unknown"}) == Hold.UNSETTLED


def test_a_hold_without_a_reason_stays_a_plain_refusal():
    """The other owners raise it with their words alone."""
    error = FamilyDeliveryHeld("held")
    assert str(error) == "held" and error.reason is None


@pytest.mark.parametrize(
    ("states", "purpose", "reason"),
    [
        (["running"], "receipt", None),
        ([], "receipt", None),
        (["daily_limit", "halted"], "receipt", Hold.HALTED),
        (["outage_paused"], "initial", Hold.OUTAGE),
        (["gmail_held"], "receipt", Hold.GMAIL),
        (["daily_limit"], "initial", Hold.DAILY),
        # A confirmation goes out past the limit on Family email.
        (["daily_limit"], "receipt", None),
    ],
)
def test_the_senders_own_state_explains_an_email_only_waiting_its_turn(
    monkeypatch, states, purpose, reason
):
    """As the running senders last reported it."""
    lines = [SimpleNamespace(sender_state=state) for state in states]
    monkeypatch.setattr(delivery_reads, "_running_senders", lambda now: lines)
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.sessions.database_now", lambda: None
    )
    assert delivery_reads._sender_hold(purpose) == reason


def test_a_page_without_a_waiting_email_reads_nothing():
    """No query at all: this test has no database."""
    rows = [
        dict(id=1, shown_state=state, purpose="receipt")
        for state in ("delivered", "stuck", "submitting", "delivery_unknown")
    ] + [
        dict(id=2, shown_state="pending", purpose=purpose)
        for purpose in ("operational", "leader_email")
    ]
    assert [row["wait"] for row in delivery_reads.with_waits(rows)] == [None] * 6


def test_a_report_email_waits_only_for_its_recipients_removal(monkeypatch):
    """Sent mail and the email's page name it, for all of a page in one read; an
    email of the same report to somebody else waits only for its turn (#4144)."""
    asked = []

    def leaving(message_ids):
        """The first email's recipient is being removed."""
        asked.append(list(message_ids))
        return {1} & set(message_ids)

    monkeypatch.setattr(report_email_cohort, "leaving_recipients", leaving)
    monkeypatch.setattr(
        delivery_reads, "transaction", SimpleNamespace(atomic=nullcontext)
    )
    rows = [
        MESSAGE | dict(id=key, shown_state="pending", purpose="admin_report")
        for key in (1, 2)
    ]
    waits = [row["wait"] for row in delivery_reads.with_waits(rows)]
    assert (waits[0]["reason"], waits[1]) == ("leaving", None)
    assert asked == [[1, 2]]
    assert delivery_reads.email_wait(rows[0])["reason"] == "leaving"
    assert delivery_reads.email_wait(rows[1]) is None


def test_a_failed_check_of_the_reports_leaves_the_family_emails_reasons(monkeypatch):
    """It costs only the reports' own hint, and is logged (#4144)."""

    def broken(message_ids):
        """The stored settings can't be read."""
        raise KeyError("sections")

    logged = []
    monkeypatch.setattr(report_email_cohort, "leaving_recipients", broken)
    monkeypatch.setattr(
        hold_facts,
        "read_waits",
        lambda ids: {each: (Hold.SOURCE, None) for each in ids},
    )
    monkeypatch.setattr(
        delivery_reads, "transaction", SimpleNamespace(atomic=nullcontext)
    )
    monkeypatch.setattr(
        delivery_reads, "emit_failure", lambda error, **_: logged.append(error)
    )
    rows = [
        MESSAGE | dict(id=1, shown_state="pending", purpose="receipt"),
        MESSAGE | dict(id=2, shown_state="pending", purpose="admin_report"),
    ]
    waits = [row["wait"] for row in delivery_reads.with_waits(rows)]
    assert (waits[0]["reason"], waits[1]) == ("source", None)
    assert [type(error) for error in logged] == [KeyError]


def test_a_failed_reason_leaves_the_emails_shown(monkeypatch):
    """Whatever fails, the pages lose only the hint, and it is logged."""

    def broken(message_ids):
        """A row nobody expected."""
        raise KeyError("state")

    logged = []
    monkeypatch.setattr(hold_facts, "read_waits", broken)
    monkeypatch.setattr(
        delivery_reads, "transaction", SimpleNamespace(atomic=nullcontext)
    )
    monkeypatch.setattr(
        delivery_reads, "emit_failure", lambda error, **_: logged.append(error)
    )
    row = MESSAGE | dict(id=1, shown_state="pending", purpose="receipt")
    assert delivery_reads.with_waits([row]) == [row | {"wait": None}]
    assert delivery_reads.email_wait(row) is None
    assert [type(error) for error in logged] == [KeyError] * 2


def test_a_page_reads_every_row_in_its_own_way():
    """What dispatch reads, a page must read without locks and once for all its
    emails: a method added to dispatch's facts alone would run its queries, and
    perhaps its locks, for each email of the page."""

    def public(kind):
        """The methods a decision calls."""
        return {name for name in vars(kind) if not name.startswith("_")}

    assert public(DispatchFacts) <= public(PageFacts)


@pytest.mark.parametrize(
    ("generation", "reason"), [(6, Hold.LEFT), (8, Hold.SOURCE), (7, None)]
)
def test_a_refresh_between_two_reads_is_not_a_family_that_left(generation, reason):
    """A page may read the Families after a refresh and the campaign before it."""
    message = SimpleNamespace(family_id=1, campaign_id=2)
    facts = PageFacts([message])
    row = family(id=1, campaign_id=2, source_generation=generation)
    # The cached rows, as the queries would leave them.
    facts._family_rows = {1: row}
    population = SimpleNamespace(source_generation=7)
    facts._memo[("population", 2)] = population
    try:
        found = address_hold(facts.family(message), population)
    except FamilyDeliveryHeld as error:
        found = error.reason
    assert found == reason


def test_sent_mail_names_each_wait_in_its_row():
    """The reason, linked where there is a page for it, and the warning's icon
    and word only where a person must act; none is said twice."""
    (html,) = (
        render_to_string(f"stewardship/{template}.html", context)
        for path, template, context in components(datetime(2054, 10, 1, tzinfo=UTC))
        if path == "/deliveries-waits"
    )
    shown = dict(
        re.findall(r'<span class="cell-detail" data-wait="(\w+)">(.*?)</span>', html)
    )
    assert set(shown) == {str(hold) for hold in Hold if WORDS[hold].short}
    for name, cell in shown.items():
        words = WORDS[Hold(name)]
        assert escape(str(words.short)) in cell
        assert ("#i-warning" in cell and "Warning:" in cell) is words.attention
        assert ("<a href=" in cell) is bool(words.page)
