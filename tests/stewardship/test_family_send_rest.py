"""Send to the rest (#2546): its pure parts, without a database.

The new send time, the offer line's state, the signed binding's shape, the
due-time refusal, and the offer's, preview's and outcome's markup, in the
admin-portal spec's words ("Send to the rest"). The flows themselves run
against PostgreSQL in database/test_family_send_rest_postgresql.py.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import family_send_rest_commands as rests
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.jobs.send_rest_offer import RestOffer
from parishkit.stewardship.storage import StaleRecordError

NOW = datetime(2054, 10, 1, 14, 0, 37, tzinfo=UTC)
ADMIN = Actor("Pat Admin")


def test_the_new_time_is_now_to_the_minute_in_the_campaign_zone():
    """Seconds dropped, in the campaign's zone; the saved time itself is one
    minute earlier, so the change always makes a new revision."""
    zone = "America/New_York"
    assert rests.send_time(NOW, zone, {}) == ("2054-10-01", "10:00:00")
    saved = {"date": "2054-10-01", "time": "10:00:00"}
    assert rests.send_time(NOW, zone, saved) == ("2054-10-01", "09:59:00")
    # Just after midnight, the minute before is the day before.
    midnight = datetime(2054, 10, 2, 4, 0, 5, tzinfo=UTC)
    saved = {"date": "2054-10-02", "time": "00:00:00"}
    assert rests.send_time(midnight, zone, saved) == ("2054-10-01", "23:59:00")


def offer(**values):
    """A stopped invitation's offer, ready; ``values`` override its fields,
    and ``remaining`` / ``uncertain`` its counts."""
    counts = SimpleNamespace(
        remaining=values.pop("remaining", 0),
        uncertain=values.pop("uncertain", 0),
        sent=412,
        failed=0,
    )
    base = dict(
        definition_id=uuid4(),
        revision_id=uuid4(),
        kind="initial",
        mode="testing",
        cycle=0,
        due_at=NOW - timedelta(hours=1),
        values={"date": "2054-10-01", "time": "09:00:00"},
        stopped_at=NOW - timedelta(minutes=50),
        stopped_by=uuid4(),
        counts=counts,
        families=590,
        send_at=NOW.replace(second=0),
    )
    return RestOffer(**(base | values))


@pytest.mark.parametrize(
    ("values", "state"),
    [
        ({}, "ready"),
        ({"families": None}, "ready"),
        ({"request_id": uuid4(), "own": True, "remaining": 3}, "pending"),
        ({"request_id": uuid4(), "remaining": 3}, "changing"),
        ({"remaining": 3, "uncertain": 2, "families": 0}, "sending"),
        ({"uncertain": 2, "families": 0, "rule": True}, "unknown"),
        ({"families": 0, "rule": True}, "nobody"),
        ({"rule": True}, "rule"),
    ],
)
def test_the_offer_line_says_the_first_state_that_applies(values, state):
    """Being applied, another change waits, still going out, not sure they
    arrived, nobody left, the rule, then ready, in that order."""
    assert offer(**values).state == state


def test_a_send_not_yet_due_is_never_sent_to_the_rest(monkeypatch):
    """The preview refuses a stopped revision whose time is still to come
    (a reminder is never sent early), and one whose own Send to the rest is
    being applied; a due one passes."""
    runtime = SimpleNamespace(mode="testing")
    campaign = SimpleNamespace(production_cycle=1)
    found = {}
    monkeypatch.setattr(rests, "read_offer", lambda *args: found["offer"])
    found["offer"] = offer(due_at=NOW + timedelta(minutes=1))
    with pytest.raises(StaleRecordError) as caught:
        rests._stopped(runtime, campaign, NOW)
    assert str(caught.value) == str(rests.NOT_DUE)
    found["offer"] = offer(request_id=uuid4(), own=True)
    with pytest.raises(StaleRecordError) as caught:
        rests._stopped(runtime, campaign, NOW)
    assert str(caught.value) == str(rests.ALREADY_APPLYING)
    found["offer"] = None
    with pytest.raises(StaleRecordError):
        rests._stopped(runtime, campaign, NOW)
    found["offer"] = offer(due_at=NOW)
    assert rests._stopped(runtime, campaign, NOW) is found["offer"]


def test_the_review_adds_its_own_reasons_after_the_offers():
    """Work the panel does not count blocks it; a rule the review refuses,
    or no intent, is the rule; the offer's own state comes first."""
    ready = offer()
    good = {"blocking": 0, "preview": "intent"}
    assert rests._reason(ready, good, ()) is None
    assert rests._reason(ready, good | {"blocking": 1}, ()) == "sending"
    assert rests._reason(ready, None, ("Every reminder …",)) == "rule"
    assert rests._reason(ready, good | {"preview": None}, ()) == "rule"
    assert rests._reason(offer(families=0), good, ()) == "nobody"


def binding(**values):
    """A signed binding with every field; ``values`` override them."""
    base = {
        "key": str(uuid4()),
        "actor": str(uuid4()),
        "campaign": str(uuid4()),
        "definition": str(uuid4()),
        "revision": str(uuid4()),
        "kind": "initial",
        "mode": "testing",
        "cycle": 0,
        "families": 5,
        "send_at": NOW.isoformat(),
        "intent": "signed",
    }
    return signing.dumps(base | values, salt=rests.SALT)


def test_the_binding_admits_only_its_own_shape():
    """A count is a positive number or None (not known yet), never 0; the
    kind, mode, cycle and intent are checked; another salt is refused."""
    assert rests.binding(binding())["families"] == 5
    assert rests.binding(binding(families=None))["families"] is None
    for wrong in (
        {"families": 0},
        {"families": "5"},
        {"kind": "notice"},
        {"mode": "live"},
        {"cycle": "0"},
        {"intent": None},
        {"extra": 1},
    ):
        with pytest.raises(ValueError):
            rests.binding(binding(**wrong))
    with pytest.raises(signing.BadSignature):
        rests.binding(signing.dumps({}, salt="another"))
    with pytest.raises(ValueError):
        rests.binding(None)


def preview(**values):
    """A preview of an invitation stopped in Production; ``values`` override."""
    base = dict(
        campaign_id=uuid4(),
        definition_id=uuid4(),
        revision_id=uuid4(),
        kind="initial",
        mode="production",
        due_at=NOW - timedelta(hours=1),
        stopped_at=NOW - timedelta(minutes=50),
        stopped_by=ADMIN,
        sent=412,
        send_at=NOW.replace(second=0),
        families=590,
        blocking=0,
        problems=(),
        paused=False,
        expires_at=NOW + timedelta(minutes=5),
        token="signed-token",
    )
    return rests.RestPreview(**(base | values))


def region(stop, **extra):
    """The Send to the rest markup for the step result ``stop``."""
    return render_to_string(
        "stewardship/mail-queue-rest.html", {"stop": {"flow": "rest"} | stop} | extra
    )


def test_the_preview_gives_its_context_and_names_its_button():
    """The context line, Families who get it, the new time on Dates and mail
    schedules, the final line, and a button that names what it does: Send to
    N Families, Send to 1 Family, Send to the rest while not known yet."""
    html = region({"rest_preview": preview()})
    assert "Invitation email" in html and "Pat Admin" in html
    assert "412 Families got it before the stop." in html
    assert "Families who get it: 590." in html
    assert "Dates and mail schedules will show this email at" in html
    assert "instead of" in html and "It leaves its series." not in html
    assert str(rests.NOT_AGAIN) in html and str(rests.REMINDERS_FOLLOW) in html
    assert "Send to 590 Families</button>" in html
    assert (
        "Nothing is sent until you choose Send to 590 Families. If something is "
        "still wrong, Stop this send works on the new send too." in html
    )
    assert "Keep it stopped</button>" in html and ">Cancel<" not in html
    assert "Still stopped; nothing was sent." in html
    assert "Testing mode" not in html and "Email content last changed" not in html
    html = region({"rest_preview": preview(families=1, sent=1)})
    assert "Send to 1 Family</button>" in html
    assert "1 Family got it before the stop." in html
    html = region({"rest_preview": preview(families=None, sent=0)})
    assert "not known yet" in html and "Send to the rest</button>" in html
    assert "No Family got it before the stop." in html
    assert "it: 0" not in html


def test_testing_sends_test_emails_and_a_reminder_may_leave_its_series():
    """In Testing the button says Send N test emails; a reminder has no
    reminders behind it; Production while paused waits; the failed
    breakdown and the content line show when they apply."""
    html = region({"rest_preview": preview(mode="testing")})
    assert "Send 590 test emails</button>" in html
    assert "Nothing is sent until you choose Send 590 test emails." in html
    assert "Testing mode: these emails go only to the Testing recipient." in html
    assert "(Testing)" in html
    assert "Send 1 test email</button>" in region(
        {"rest_preview": preview(mode="testing", families=1)}
    )
    html = region(
        {
            "rest_preview": preview(
                kind="reminder",
                paused=True,
                failed=2,
                leaves_series=True,
                content_at=NOW - timedelta(days=2),
                content_by=ADMIN,
            )
        }
    )
    assert str(rests.REMINDERS_FOLLOW) not in html
    assert "Live delivery is paused" in html and "Testing mode" not in html
    assert (
        "Families who get it: 590 (the 588 the stop skipped and 2 whose email failed)."
        in html
    )
    assert "It leaves its series." in html
    assert "Email content last changed" in html


@pytest.mark.parametrize(
    ("values", "words"),
    [
        (
            {"reason": "changing", "request_id": uuid4()},
            str(rests.CHANGE_WAITING),
        ),
        (
            {"reason": "sending", "sending": 3},
            "Waiting for 3 emails of this send to finish going out.",
        ),
        (
            {"reason": "sending", "sending": 1},
            "Waiting for 1 email of this send to finish going out.",
        ),
        (
            {"reason": "unknown", "unknown": 2},
            "2 emails of this send are not sure they arrived. Resolve them on",
        ),
        ({"reason": "nobody", "families": 0}, str(rests.NO_FAMILY)),
        (
            {"reason": "rule", "problems": ("Every reminder must be sent after.",)},
            "shows each email's send time.",
        ),
        ({"reason": "rule"}, "can't be sent to the rest"),
    ],
)
def test_a_preview_with_nothing_to_confirm_says_why(values, words):
    """No confirm button and no final line; one notice in the offer line's
    words (the rule's own words, neutrally, for a review refusal); Keep it
    stopped."""
    html = region({"rest_preview": preview(token=None, **values)})
    assert words in html
    assert 'name="token"' not in html and 'value="rest_cancel"' in html
    assert "Nothing is sent until" not in html


def test_see_the_email_comes_after_the_buttons_and_is_collapsed():
    """The sample is a closed disclosure after the actions, saying it is a
    sample; without one there is no disclosure."""
    sample = {"subject": "Our pledge", "html": "<p>Dear Sample Family</p>"}
    html = region({"rest_preview": preview(sample=sample)})
    assert html.index("Keep it stopped") < html.index("See the email")
    assert '<details class="rest-sample" data-rest-sample>' in html
    assert "A sample with made-up Family details." in html
    assert "Our pledge" in html and "Dear Sample Family" in html
    assert "See the email" not in region({"rest_preview": preview()})


def test_the_outcome_says_it_is_recorded_not_sent():
    """Its own heading and line; paused Production says it waits for live
    delivery too; a count not known is left out."""
    sent = rests.RestRequest(
        receipt=SimpleNamespace(request_id=uuid4()),
        created=True,
        definition_id=uuid4(),
        revision_id=uuid4(),
        kind="initial",
        send_at=NOW,
        families=588,
    )
    stop = {"flow": "rest", "rest_sent": sent}
    html = render_to_string("stewardship/mail-queue-stop.html", {"stop": stop})
    assert "Send to the rest recorded</h2>" in html
    assert (
        "Send to the rest recorded for 588 Families. Its emails start once the "
        "change is applied." in html
    )
    assert "See the change&#x27;s status" in html or "See the change's status" in html
    paused = rests.RestRequest(**(vars(sent) | {"paused": True, "families": None}))
    html = region({"rest_sent": paused})
    assert "Send to the rest recorded. Its emails start once the change is " in html
    assert "and once live delivery resumes." in html


def offer_line(rest, **extra):
    """The offer markup for the offer ``rest``."""
    send = SimpleNamespace(counts=SimpleNamespace(stoppable=False))
    by = {"stopped": ADMIN, "requested": ADMIN}
    return render_to_string(
        "stewardship/mail-queue-stop-offer.html",
        {"send": send, "rest": rest, "rest_by": by} | extra,
    )


def test_the_offer_line_keeps_its_space_and_says_its_state():
    """The slot is always drawn; ready is a submit button; every other
    state is aria-disabled with its words as the reason; being applied has
    no button, only its words and the change's status."""
    assert "data-rest-slot></div>" in offer_line(None)
    ready = offer_line(offer())
    assert "Invitation email stopped" in ready and "590 Families not reached." in ready
    assert 'type="submit"' in ready and 'value="rest_preview"' in ready
    assert "aria-disabled" not in ready
    assert "1 Family not reached." in offer_line(offer(families=1))
    assert "Families not reached: not known yet." in offer_line(offer(families=None))
    for values, words in (
        ({"remaining": 3}, "Waiting for 3 emails of this send to finish going out."),
        ({"uncertain": 1}, "1 email of this send is not sure it arrived."),
        ({"families": 0}, str(rests.NO_FAMILY)),
        ({"rule": True}, "every reminder must be sent after the invitation"),
        ({"request_id": uuid4()}, str(rests.CHANGE_WAITING)),
    ):
        html = offer_line(offer(**values))
        assert words in html
        assert 'aria-disabled="true"' in html
        assert 'aria-describedby="send-rest-reason"' in html
        assert 'type="submit"' not in html
    pending = offer_line(
        offer(request_id=uuid4(), own=True, requested_at=NOW - timedelta(minutes=1))
    )
    assert "Send to the rest is being applied" in pending and "Pat Admin" in pending
    assert "See the change" in pending and "<button" not in pending
    assert 'data-rest-offer="pending"' in pending
