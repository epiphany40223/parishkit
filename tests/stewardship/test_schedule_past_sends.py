"""What a schedule review says of an email whose send time has passed (#3740).

No database: the campaign's state and stops are given, so these tests pin
when such an email goes out in each state (``when_sent``), which of a
change's schedules the review names (``past_sends``) and the words the review
draws. The review pages, through real PostgreSQL, are in
``database/test_schedule_past_sends_postgresql.py``.
"""

from datetime import UTC, datetime, timedelta
from html import unescape
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.automation.extract import extract
from parishkit.stewardship import admin_automation
from parishkit.stewardship.accounts import past_sends as module
from parishkit.stewardship.accounts.past_sends import When, past_sends, when_sent
from parishkit.stewardship.campaigns.schedule_evaluation import SchedulePlan

from .campaign_factory import campaign, schedule

# 9:05 AM in New York on October 5, 2054, inside the factory campaign.
NOW = datetime(2054, 10, 5, 13, 5, tzinfo=UTC)
UNTRUE = ("No more sends", "it does not send any email", "nothing is sent now")


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        # In setup: a draft whose Family links are not made yet.
        ({"links": False}, When.TESTING_LINKS),
        ({}, When.TESTING),
        ({"paused": True}, When.TESTING_PAUSED),
        ({"held": True}, When.TESTING_HELD),
        ({"ended": True}, When.ENDED),
        # Production: scheduled only until its start is processed.
        ({"mode": "production", "state": "scheduled"}, When.NOW),
        ({"mode": "production", "state": "active"}, When.NOW),
        ({"mode": "production", "state": "active", "paused": True}, When.RESUME),
        ({"mode": "production", "state": "active", "held": True}, When.HELD),
        ({"mode": "production", "state": "active", "preparing": True}, When.PREPARING),
        # Resume waits for go-live's catch-up, and is the Administrator's.
        (
            {
                "mode": "production",
                "state": "active",
                "paused": True,
                "preparing": True,
            },
            When.RESUME,
        ),
        ({"mode": "production", "state": "active", "ended": True}, When.ENDED),
        ({"mode": "production", "state": "closed"}, When.ENDED),
    ],
)
def test_when_a_passed_email_goes_out_follows_the_campaigns_state(facts, expected):
    """Each state's answer; an ended campaign sends nothing in either mode."""
    given = {"mode": "testing", "state": "draft", "ended": False} | facts
    assert when_sent(**given) is expected


def test_no_email_can_have_passed_before_the_campaign_starts():
    """A send time before the start is refused, so a campaign scheduled to
    start has no email whose time has passed."""
    owner = campaign(start_date="2054-10-06")
    values = schedule(owner["id"], date="2054-10-05")["values"]
    with pytest.raises(ValueError):
        SchedulePlan.from_values(values, owner["values"])


@pytest.fixture
def reviewed(monkeypatch):
    """``past_sends`` for a campaign in the given state, with given stops."""

    def review(changes, prior, when=When.NOW, *, mode="production", stops=(), **extra):
        """The answer for ``changes`` against the ``prior`` rows."""
        monkeypatch.setattr(module, "_read_when", lambda *_: when)
        monkeypatch.setattr(module, "_stopped", lambda ids, *_: set(stops) & set(ids))
        owner = SimpleNamespace(
            active_configuration=SimpleNamespace(values=OWNER["values"])
        )
        return past_sends(
            changes,
            {row["id"]: row["values"] for row in prior},
            mode=mode,
            campaign=owner,
            window=extra.pop("window", OWNER["values"]),
            now=NOW,
            **extra,
        )

    return review


OWNER = campaign()


def saved(kind="reminder", **values):
    """A saved schedule of the campaign, by default at 10:00 AM today."""
    given = {"date": "2054-10-05", "time": "10:00:00", "subject": f"{kind} mail"}
    return schedule(OWNER["id"], kind=kind, **(given | values))


def edited(row, **values):
    """An update of ``row`` with ``values`` changed."""
    return {
        "operation": "update",
        "id": row["id"],
        "values": row["values"] | values,
    }


def test_an_edit_into_the_past_says_it_goes_out_at_once(reviewed):
    """The issue's case: 9:00 typed at 9:05."""
    row = saved("initial")
    past = reviewed([edited(row, time="09:00:00")], [row])
    assert past == {
        "notices": [
            {
                "text": "This email's send time has passed: Initial invitation "
                "(initial mail). It goes out right after this change is applied, "
                "to the Families still owed it, and cannot be recalled.",
                "caution": True,
            }
        ],
        "sends": "now",
    }


def test_new_once_and_a_series_edits_reminder_are_named_too(reviewed):
    """An added schedule (New, or a series edit's re-added reminder) with a
    passed time is named by its email's name."""
    row = saved(time="09:05:00")
    names = {row["values"]["template_version"]: "First reminder"}
    past = reviewed([{"operation": "add", **row}], [], names=names)
    assert "Reminder (First reminder)" in past["notices"][0]["text"]
    assert past["sends"] == "now"


def test_a_time_still_ahead_a_delete_and_a_report_say_nothing(reviewed):
    """Only an invitation or reminder left with a passed time is named; a
    passed email moved to later is not."""
    ahead, gone, late = saved(), saved(time="09:00:00"), saved(time="09:00:00")
    report = {"kind": "report", "schedule": {"type": "once"}}
    changes = [
        edited(ahead, time="09:06:00"),
        {"operation": "remove", "id": gone["id"]},
        edited(late, time="11:00:00"),
        {"operation": "update", "id": "report", "values": report},
    ]
    assert reviewed(changes, [ahead, gone, late]) is None


def test_a_new_time_zone_can_put_an_untouched_email_in_the_past(reviewed):
    """10:00 AM in New York is ahead; in Halifax it was five minutes ago."""
    row = saved()
    window = OWNER["values"] | {"timezone": "America/Halifax"}
    unchanged = [edited(row)]
    assert reviewed(unchanged, [row]) is None
    assert reviewed(unchanged, [row], window=window)["sends"] == "now"


def test_a_passed_time_left_as_it_was_still_goes_out_unless_stopped(reviewed):
    """Changing only the email makes a new send that is due at once. A
    stopped one stays stopped (#2553), but not once its time changes."""
    row = saved(time="09:00:00")
    email = [edited(row, subject="Other")]
    assert reviewed(email, [row])["sends"] == "now"
    assert reviewed(email, [row], stops=[row["id"]]) is None
    moved = [edited(row, time="08:59:00")]
    assert reviewed(moved, [row], stops=[row["id"]])["sends"] == "now"
    # Going live makes a new cycle, which the Testing stop does not cover.
    past = reviewed(email, [row], When.TESTING, mode="testing", stops=[row["id"]])
    assert past["sends"] == "later"
    text = past["notices"][0]["text"]
    assert "Its Testing send was stopped and stays stopped. Once you go live" in text


def test_two_owed_emails_say_a_family_gets_only_one(reviewed):
    """A Family owed the passed invitation and reminder gets the invitation
    (``plan_recovery``), unless the invitation has already been sent."""
    invitation = saved("initial", time="08:00:00")
    row = saved()
    changes = [edited(row, time="09:00:00")]
    only_one = "gets only one: the Initial invitation, or else the latest reminder."
    text = reviewed(changes, [invitation, row])["notices"][0]["text"]
    assert text.endswith(only_one)
    sent = reviewed(changes, [invitation, row], sent={invitation["id"]})
    assert only_one not in sent["notices"][0]["text"]
    # A stopped invitation is owed to nobody, and holds the reminder.
    held = "Families it did not reach get no reminder."
    for reached in (set(), {invitation["id"]}):
        halted = reviewed(
            changes, [invitation, row], stops=[invitation["id"]], sent=reached
        )["notices"][0]["text"]
        assert only_one not in halted and halted.endswith(held)
    assert held not in text
    both = [edited(invitation, time="08:30:00"), *changes]
    text = reviewed(both, [invitation, row])["notices"][0]["text"]
    assert text.startswith(
        "These emails' send times have passed: Initial invitation (initial "
        "mail), Reminder (reminder mail). They go out right after"
    )


def test_a_stopped_rehearsal_invitation_holds_only_testings_reminder(reviewed):
    """Going live makes a new cycle, which owes the invitation again."""
    invitation, row = saved("initial", time="08:00:00"), saved()
    text = reviewed(
        [edited(row, time="09:00:00")],
        [invitation, row],
        When.TESTING,
        mode="testing",
        stops=[invitation["id"]],
    )["notices"][0]["text"]
    assert text.endswith(
        "in Testing no reminder goes out for Families it did not reach. Once "
        "you go live, it goes out at once to the Families. A Family owed more "
        "than one email whose time has passed gets only one: the Initial "
        "invitation, or else the latest reminder."
    )


# The states that wait for somebody, or in which nothing goes out.
RECALLABLE = {When.RESUME, When.TESTING_PAUSED, When.TESTING_STOPPED, When.ENDED}


@pytest.mark.parametrize("when", list(When))
def test_each_states_words(when):
    """Every state words one email and several; Testing's say what go-live
    does; every email that goes out by itself, at once or when a wait ends,
    cannot be recalled, and only then is the notice a caution (UI-R-024)."""
    one, several = module.notice(when, ["A"]), module.notice(when, ["A", "B"])
    assert when.value[0] in one["text"] and when.value[1] in several["text"]
    testing = when.name.startswith("TESTING")
    assert ("Once you go live, it goes out at once" in one["text"]) is testing
    assert ("Once you go live, they go out at once" in several["text"]) is testing
    for item in (one, several):
        assert item["caution"] is (when not in RECALLABLE)
        assert ("cannot be recalled" in item["text"]) is item["caution"]
        owed = "still owed" in item["text"]
        assert owed is (when not in {When.TESTING_STOPPED, When.ENDED})


def drawn(past, **extra):
    """The review as the dialog shows it, for ``past``."""
    context = {"changes": [], "preview": "signed", "past": past} | extra
    return unescape(render_to_string("stewardship/schedule-review.html", context))


@pytest.mark.parametrize("extra", [{}, {"new": True, "confirmation": True}])
@pytest.mark.parametrize("when", list(When))
def test_the_review_and_its_apply_say_the_same(reviewed, when, extra):
    """The notice comes first and describes the dialog. When Apply sends, the
    question and the button say so, and the command line needs --yes
    (#3772); no untrue sentence is drawn."""
    row = saved()
    past = reviewed([edited(row, time="09:00:00")], [row], when)
    text = drawn(past, **extra)
    assert 'data-review-describedby="schedule-review-past"' in text
    assert past["notices"][0]["text"] in text
    sends = when in module.SENDS_NOW
    assert ('data-review-accept="Apply and send"' in text) is sends
    assert ("send it now?" in text or "send email now?" in text) is sends
    assert ('data-pk-confirm="destructive"' in text) is sends
    assert ("data-pk-confirm" in text) is sends
    assert ("data-irreversible-caution" in text) is (when not in RECALLABLE)
    if when is When.ENDED and not extra:
        # Here it is true.
        assert "it does not send any email" in text
    else:
        assert not any(words in text for words in UNTRUE)


@pytest.mark.parametrize("when", list(When))
def test_the_host_command_reads_the_same_notice(reviewed, when):
    """``pk-admin post`` answers with the review's notices, in its words."""
    row = saved()
    past = reviewed([edited(row, time="09:00:00")], [row], when)
    document = extract(
        f"<main>{drawn(past)}</main>",
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"page": "index", "args": {}, "query": {}},
    )
    assert [notice["text"] for notice in document["notices"]] == [
        past["notices"][0]["text"]
    ]


def test_a_review_without_a_passed_email_is_unchanged():
    """The usual words, question and button."""
    text = drawn(None)
    assert "it does not send any email." in text
    assert "data-review-accept" not in text and "data-review-title" not in text
    assert "data-pk-confirm" not in text
    text = drawn(None, new=True, confirmation=True)
    assert "nothing is sent now." in text
    assert 'data-review-title="Add this scheduled email?"' in text


def sender(state, *, process="main", ago=timedelta(seconds=30), until=None):
    """One mail sender's stored row, which it last reported ``ago`` ago."""
    return {
        "service": "mail-dispatch",
        "process": process,
        "target": None,
        "started_at": NOW - timedelta(days=1),
        "reported_at": NOW - ago,
        "application_version": "1",
        "debug_logging": False,
        "sender_state": state,
        "sender_since": NOW - timedelta(hours=1),
        "sender_until": until,
    }


@pytest.fixture
def held(monkeypatch):
    """``_sender_held`` for the given stored rows and last day's sends."""
    from parishkit.stewardship.jobs import family_mail_dispatch
    from parishkit.stewardship.jobs.service_status_models import ServiceStatus

    def answer(*rows, sent=0):
        """Whether the review says the mail waits for its senders."""
        manager = SimpleNamespace(
            filter=lambda **_: SimpleNamespace(values=lambda: rows)
        )
        monkeypatch.setattr(ServiceStatus, "objects", manager)
        monkeypatch.setattr(family_mail_dispatch, "daily_sends", lambda: sent)
        return module._sender_held(NOW)

    return answer


SOON, PAST = NOW + timedelta(minutes=5), NOW - timedelta(minutes=5)
MANY = 1_000_000


def test_a_stopped_mail_sender_is_not_a_hold(held):
    """Only a running sender's own report holds the mail, as System health
    reads it; a record from before a restart does not."""
    assert held(sender("halted"))
    assert not held(sender("running")) and not held()
    assert not held(sender("halted", ago=timedelta(hours=1)))


def test_the_mail_waits_only_while_every_sender_holds_it(held):
    """Mail dispatch runs two senders, each with its own hold; one that still
    sends, or may, sends the email right after Apply."""
    paused = sender("outage_paused", until=SOON)
    for state, until in (("outage_paused", SOON), ("gmail_held", SOON)):
        one = sender(state, until=until)
        assert held(one, sender("gmail_held", process="mail", until=SOON))
        assert not held(one, sender("running", process="mail"))
    assert not held(sender("halted"), sender("running", process="mail"))
    stale = sender("halted", process="mail", ago=timedelta(hours=1))
    assert not held(paused, stale)


def test_a_hold_that_has_ended_is_not_one(held):
    """An idle sender still reports a pause or a daily limit that is over."""
    for state in ("outage_paused", "gmail_held"):
        assert not held(sender(state, until=PAST))
        assert not held(sender(state))
        assert held(sender(state, until=SOON))
    assert held(sender("daily_limit"), sent=MANY)
    assert not held(sender("daily_limit"))
