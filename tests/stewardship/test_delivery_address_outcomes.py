"""How the Mail message page joins addresses with their outcomes (#806).

``email_recipients`` reads the addresses (0058) and each routed address's
latest outcome (0068) through two definer reads; these tests replace both
reads with fixed rows, so they need no database.
"""

import pytest

from parishkit.stewardship.jobs import delivery_reads

ADDRESSES = ["first@example.org", "second@example.org"]


def recipients(
    monkeypatch,
    rows,
    outcomes,
    state="delivered",
    follow_ups=(),
    reason="attempts",
    closed=False,
):
    """``email_recipients`` over fixed recipient, outcome and follow-up rows
    (None = refused), for an email now in ``state``. The follow-up read
    (#806 slice 2) is made only when an address was refused for now;
    ``reason`` is why that follow-up ended, if it did, and ``closed`` whether
    it only waits for the campaign's close to end it."""
    answers = iter([rows, outcomes, list(follow_ups)])
    monkeypatch.setattr(delivery_reads, "_definer_rows", lambda *args: next(answers))
    monkeypatch.setattr(delivery_reads, "follow_up_reason", lambda message: reason)
    monkeypatch.setattr(delivery_reads, "closed_follow_up", lambda message: closed)
    return delivery_reads.email_recipients("message", "actor", state)


def listed(intended, routed):
    """The recipients read's (kind, address) rows."""
    return [("intended", value) for value in intended] + [
        ("routed", value) for value in routed
    ]


def labels(rows):
    """Each row's label as plain text, or None."""
    return [(address, label and str(label)) for address, label in rows]


def test_production_outcomes_follow_the_to_addresses(monkeypatch):
    """In Production the routed list is the To: list, so it carries them,
    and a partly accepted attempt says how many it reached."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ADDRESSES),
        [(ADDRESSES[0], "delivered"), (ADDRESSES[1], "refused_for_now")],
    )
    assert labels(result["intended_rows"]) == [
        (ADDRESSES[0], "delivered"),
        (ADDRESSES[1], "refused for now"),
    ]
    assert result["outcomes"] == {
        ADDRESSES[0]: "delivered",
        ADDRESSES[1]: "refused_for_now",
    }
    assert result["reached"] == (1, 2) and result["refused_for_now"]


@pytest.mark.parametrize(
    ("outcomes", "reached"),
    [
        (["delivered", "delivered"], None),
        (["not_delivered", "not_delivered"], None),
        (["refused_permanently", "delivered"], (1, 2)),
        (["refused_for_now", "unknown"], None),
    ],
)
def test_reached_only_when_some_but_not_all_were_delivered(
    monkeypatch, outcomes, reached
):
    """The count line is for an accepted attempt that missed some addresses."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ADDRESSES),
        list(zip(ADDRESSES, outcomes, strict=True)),
    )
    assert result["reached"] == reached
    assert result["refused_for_now"] == ("refused_for_now" in outcomes)


def test_testing_outcomes_follow_the_testing_recipient(monkeypatch):
    """In Testing mode only the routed (Testing) line carries outcomes."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ["testing@example.org"]),
        [("testing@example.org", "delivered")],
    )
    assert labels(result["intended_rows"]) == [(a, None) for a in ADDRESSES]
    assert labels(result["routed_rows"]) == [("testing@example.org", "delivered")]


def test_outcomes_for_another_list_are_not_shown(monkeypatch):
    """A rendering made between the two reads must not mislabel an address,
    and no outcome (before the first attempt) shows none."""
    for outcomes in ([("other@example.org", "delivered")], []):
        result = recipients(monkeypatch, listed(ADDRESSES, ADDRESSES), outcomes)
        assert labels(result["intended_rows"]) == [(a, None) for a in ADDRESSES]
        assert result["reached"] is None and not result["refused_for_now"]


def test_a_refused_read_returns_none(monkeypatch):
    """Either read refused leaves the page to its final authority recheck."""
    assert recipients(monkeypatch, None, None) is None
    assert recipients(monkeypatch, listed(ADDRESSES, ADDRESSES), None) is None


@pytest.mark.parametrize(
    ("outcome", "state", "label"),
    [
        # The provider's uncertainty shows only while the email is uncertain:
        # an Administrator's acceptance, "not sent" record or authorized
        # resend settles it, so the address shows nothing.
        ("unknown", "delivery_unknown", "not sure it arrived"),
        ("unknown", "delivered", None),
        ("unknown", "permanent_failure", None),
        ("unknown", "pending", None),
        # Not delivered is final only once nothing more will be sent.
        ("not_delivered", "retry_wait", "not delivered yet"),
        ("not_delivered", "pending", "not delivered yet"),
        ("not_delivered", "submitting", "not delivered yet"),
        ("not_delivered", "permanent_failure", "not delivered"),
        ("not_delivered", "cancelled", "not delivered"),
        # What the provider said about one address does not change.
        ("delivered", "delivered", "delivered"),
        ("refused_for_now", "delivered", "refused for now"),
        ("refused_permanently", "permanent_failure", "refused permanently"),
    ],
)
def test_labels_follow_the_emails_current_state(outcome, state, label):
    """A label never contradicts what has since happened to the email."""
    shown = delivery_reads.outcome_label(outcome, state)
    assert (shown and str(shown)) == label


def test_a_resolved_uncertain_email_shows_no_uncertain_label(monkeypatch):
    """After an Administrator resolves "not sure it arrived", the addresses
    no longer say so, and no count line appears."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ADDRESSES),
        [(ADDRESSES[0], "unknown"), (ADDRESSES[1], "refused_for_now")],
        state="delivered",
    )
    assert labels(result["intended_rows"]) == [
        (ADDRESSES[0], None),
        (ADDRESSES[1], "refused for now"),
    ]
    assert result["reached"] is None


@pytest.mark.parametrize(
    ("follow_ups", "label", "reached", "retrying", "given_up"),
    [
        # Still being tried: the page says so instead of "not sent again".
        ([(1, "retrying")], "refused for now, trying again", (1, 2), True, False),
        # The follow-up delivered it: every address is delivered.
        ([(1, "delivered")], "delivered", None, False, False),
        ([(1, "refused_permanently")], "refused permanently", (1, 2), False, False),
        # An uncertain follow-up says so whatever the email's own state.
        ([(1, "retry_unknown")], "not sure it arrived", (1, 2), False, False),
        # Given up (or never followed up): not sent this email again.
        ([(1, "refused_for_now")], "refused for now", (1, 2), False, True),
        ([], "refused for now", (1, 2), False, True),
    ],
)
def test_a_follow_up_replaces_refused_for_now(
    monkeypatch, follow_ups, label, reached, retrying, given_up
):
    """What the follow-up to an address refused for now did (#806 slice 2)
    replaces the attempt's label, and the count line says whether such an
    address is still being tried."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ADDRESSES),
        [(ADDRESSES[0], "delivered"), (ADDRESSES[1], "refused_for_now")],
        follow_ups=follow_ups,
    )
    assert labels(result["intended_rows"]) == [
        (ADDRESSES[0], "delivered"),
        (ADDRESSES[1], label),
    ]
    assert result["reached"] == reached
    assert result["retrying"] is retrying
    assert result["refused_for_now"] is given_up


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        ("family_responded", "the Family has answered"),
        ("workgroup_excluded", "the Family is in the No-reminders WorkGroup"),
        ("send_stopped", "the send was stopped"),
        ("campaign_closed", "the campaign has closed"),
    ],
)
def test_a_follow_up_that_became_moot_says_why(monkeypatch, reason, why):
    """(#4136) Only its own address says so; the recorded outcome, which
    ``delivery_reach`` reads, stays that the address does not have it."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ADDRESSES),
        [(ADDRESSES[0], "delivered"), (ADDRESSES[1], "refused_for_now")],
        follow_ups=[(1, "refused_for_now")],
        reason=reason,
    )
    assert labels(result["intended_rows"]) == [
        (ADDRESSES[0], "delivered"),
        (ADDRESSES[1], f"refused for now; not tried again because {why}"),
    ]
    assert result["reached"] == (1, 2)
    assert result["outcomes"][ADDRESSES[1]] == "refused_for_now"


def test_the_close_changes_only_the_label_of_an_address_still_tried(monkeypatch):
    """(#4439) The outcome, which ``delivery_reach`` reads, stays "retrying"."""
    result = recipients(
        monkeypatch,
        listed(ADDRESSES, ADDRESSES),
        [(ADDRESSES[0], "delivered"), (ADDRESSES[1], "refused_for_now")],
        follow_ups=[(1, "retrying")],
        closed=True,
    )
    assert labels(result["intended_rows"]) == [
        (ADDRESSES[0], "delivered"),
        (
            ADDRESSES[1],
            "refused for now; not tried again because the campaign has closed",
        ),
    ]
    assert result["outcomes"][ADDRESSES[1]] == "retrying"
    assert result["retrying"] and not result["refused_for_now"]


def test_only_the_address_given_up_says_why(monkeypatch):
    """(#4136) One email, four addresses, each with another end."""
    four = [*ADDRESSES, "third@example.org", "fourth@example.org"]
    result = recipients(
        monkeypatch,
        listed(four, four),
        [
            (four[0], "delivered"),
            *((address, "refused_for_now") for address in four[1:]),
        ],
        follow_ups=[
            (1, "delivered"),
            (2, "refused_permanently"),
            (3, "refused_for_now"),
        ],
        reason="family_responded",
    )
    assert labels(result["intended_rows"]) == [
        (four[0], "delivered"),
        (four[1], "delivered"),
        (four[2], "refused permanently"),
        (four[3], "refused for now; not tried again because the Family has answered"),
    ]
    assert result["reached"] == (2, 4)


def test_a_refused_follow_up_read_refuses_the_whole_answer(monkeypatch):
    """When the follow-up read is refused, so is the recipients answer."""
    answers = iter(
        [
            listed(ADDRESSES, ADDRESSES),
            [(ADDRESSES[0], "delivered"), (ADDRESSES[1], "refused_for_now")],
            None,
        ]
    )
    monkeypatch.setattr(delivery_reads, "_definer_rows", lambda *args: next(answers))
    assert delivery_reads.email_recipients("message", "actor", "delivered") is None


def test_follow_up_positions_outside_the_envelope_are_ignored():
    """Only positions of the routed envelope are replaced."""
    outcomes = [(ADDRESSES[0], "refused_for_now")]
    assert delivery_reads.followed_up(
        outcomes, [(0, "retrying"), (5, "delivered")]
    ) == [(ADDRESSES[0], "retrying")]
