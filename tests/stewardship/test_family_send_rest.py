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
from parishkit.stewardship.jobs import send_reads, send_rest_offer
from parishkit.stewardship.jobs.send_rest_offer import RestOffer, pick
from parishkit.stewardship.storage import StaleRecordError

NOW = datetime(2054, 10, 1, 14, 0, 37, tzinfo=UTC)
ADMIN = Actor("Pat Admin")
# The preview's paused line, the same in Testing and Production (#2558).
PAUSED_LINE = "Mail is paused, so these emails wait until it resumes."


def test_a_reminders_new_time_is_now_to_the_minute_in_the_campaign_zone():
    """Seconds dropped, in the campaign's zone; the saved time itself is one
    minute earlier, so the change always makes a new revision. The stopped
    revision's due time does not matter for a reminder."""
    zone = "America/New_York"
    assert rests.send_time(NOW, zone, {}) == ("2054-10-01", "10:00:00")
    saved = {"date": "2054-10-01", "time": "10:00:00"}
    assert rests.send_time(NOW, zone, saved) == ("2054-10-01", "09:59:00")
    assert rests.send_time(NOW, zone, saved, "reminder", NOW - timedelta(days=3)) == (
        "2054-10-01",
        "09:59:00",
    )
    # Just after midnight, the minute before is the day before.
    midnight = datetime(2054, 10, 2, 4, 0, 5, tzinfo=UTC)
    saved = {"date": "2054-10-02", "time": "00:00:00"}
    assert rests.send_time(midnight, zone, saved) == ("2054-10-01", "23:59:00")


def written(day, clock, zone="America/New_York"):
    """The instant a schedule saved as ``day`` and ``clock`` is due at, as
    the installer reads it (a repeated hour's first occurrence)."""
    return send_rest_offer.instant(day, clock, zone, NOW)


@pytest.mark.parametrize(
    ("saved", "new", "earlier"),
    [
        # An ordinary time: one minute before, whatever now is.
        (("2054-10-01", "09:00:00"), ("2054-10-01", "08:59:00"), 1),
        # Across midnight: the day before.
        (("2054-10-02", "00:00:00"), ("2054-10-01", "23:59:00"), 1),
        # Spring forward (2:00 AM becomes 3:00 AM on 2055-03-14): 3:00 AM
        # just after the gap becomes 1:59 AM, exactly one minute earlier,
        # never the nonexistent 2:59 AM, which would read as 3:00 AM again.
        (("2055-03-14", "03:00:00"), ("2055-03-14", "01:59:00"), 1),
        # Fall back (2:00 AM becomes 1:00 AM again on 2054-11-01): 2:00 AM
        # becomes 1:59 AM, which reads as the first 1:59 AM, 61 minutes
        # earlier: still past and before every reminder.
        (("2054-11-01", "02:00:00"), ("2054-11-01", "01:59:00"), 61),
    ],
)
def test_an_invitation_keeps_its_time_one_minute_earlier(saved, new, earlier):
    """An invitation's new time is its stopped revision's due instant less
    one minute, written in the campaign's zone (#2563), so it differs from
    the saved one (a new revision) and is never later; now does not
    matter."""
    due = written(*saved)
    later = due + timedelta(days=9)
    assert (
        rests.send_time(
            later,
            "America/New_York",
            dict(zip(("date", "time"), saved, strict=True)),
            "initial",
            due,
        )
        == new
    )
    assert new != saved
    assert due - written(*new) == timedelta(minutes=earlier)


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
        ({"request_id": uuid4(), "remaining": 3, "early": True}, "changing"),
        ({"early": True, "remaining": 3, "families": 0}, "notdue"),
        ({"remaining": 3, "uncertain": 2, "families": 0}, "sending"),
        ({"uncertain": 2, "families": 0, "rule": True}, "unknown"),
        ({"families": 0, "rule": True}, "nobody"),
        ({"rule": True}, "rule"),
    ],
)
def test_the_offer_line_says_the_first_state_that_applies(values, state):
    """Being applied, another change waits, not due yet, still going out,
    not sure they arrived, nobody left, an invitation in the campaign's
    first minute (the rule), then ready, in that order."""
    assert offer(**values).state == state


def test_a_send_not_yet_due_is_previewed_with_nothing_to_confirm(monkeypatch):
    """The preview reads the offer's own choice in full; a stopped revision
    whose time is still to come is previewed as not due (the confirmation
    refuses it, so a reminder is never sent early), and one whose own Send
    to the rest is being applied is refused."""
    runtime = SimpleNamespace(mode="testing")
    campaign = SimpleNamespace(production_cycle=1)
    found = {}

    def read(*args, full=False):
        """The offer, read in full as the preview asks."""
        assert full
        return found["offer"]

    monkeypatch.setattr(rests, "read_offer", read)
    found["offer"] = offer(due_at=NOW + timedelta(minutes=1), early=True)
    assert rests._stopped(runtime, campaign, NOW).state == "notdue"
    assert rests._reason(found["offer"], None, ()) == "notdue"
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
    assert str(rests.NOT_AGAIN) in html and str(rests.REMINDERS_SKIPPED) in html
    assert str(rests.REMINDER_LATE) not in html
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
    assert "(Testing)" in html and PAUSED_LINE not in html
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
    # A reminder's own line: Families reached late skip it (#2563).
    assert str(rests.REMINDERS_SKIPPED) not in html
    # So do those that a later reminder reached (#4145).
    assert f"{rests.REMINDER_LATE} {rests.REMINDER_OVERTAKEN}" in html
    assert PAUSED_LINE in html and "Testing mode" not in html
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
            {"reason": "changing", "request_id": uuid4(), "changes_email": True},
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
        ({"reason": "rule"}, "set for the campaign's first minute, so it can't"),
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
    assert '<details class="disclosure rest-sample" data-rest-sample>' in html
    assert "A sample with made-up Family details." in html
    assert "Our pledge" in html and "Dear Sample Family" in html
    assert "See the email" not in region({"rest_preview": preview()})


def test_a_testing_pause_says_the_emails_wait_in_the_preview():
    """A Testing pause holds a rehearsal's emails as a Production pause
    holds live ones (#2558), so the preview says so under the Testing line,
    in the same mode-neutral words; unpaused, neither mode says it."""
    html = region({"rest_preview": preview(mode="testing", paused=True)})
    testing = "Testing mode: these emails go only to the Testing recipient."
    assert testing in html and PAUSED_LINE in html
    assert html.index(testing) < html.index(PAUSED_LINE)
    assert "Live delivery" not in html
    assert PAUSED_LINE not in region({"rest_preview": preview()})


def test_the_outcome_says_it_is_recorded_not_sent():
    """Its own heading and line; paused, in either mode, it says it waits
    for mail to resume too; a count not known is left out."""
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
    assert "and once mail resumes." in html and "live delivery" not in html


@pytest.mark.parametrize(
    ("values", "named"),
    [
        ({}, True),
        ({"families": None}, True),
        ({"rule": True}, True),
        ({"early": True}, True),
        ({"remaining": 3}, True),
        ({"uncertain": 1}, True),
        ({"request_id": uuid4()}, True),
        ({"request_id": uuid4(), "own": True}, False),
        ({"families": 0}, False),
        (None, False),
    ],
)
@pytest.mark.parametrize("mode", ["testing", "production"])
def test_home_names_the_offers_send_while_it_leaves_families_out(
    monkeypatch, values, named, mode
):
    """Home's reading (#4051) is the offer's own, for the Production cycle:
    nothing once Send to the rest is chosen, once nobody is left or without an
    offer. In Testing it asks nothing."""
    found = None if values is None else offer(**values)
    asked = []

    def read_offer(*args):
        """The offer, noting what it was asked for."""
        asked.append(args)
        return found

    monkeypatch.setattr(send_reads, "read_offer", read_offer)
    monkeypatch.setattr(send_reads, "campaign_now", lambda: NOW)
    campaign = SimpleNamespace(production_cycle=4)
    configuration = SimpleNamespace(current_campaign=campaign, mode=mode)
    live = mode == "production"
    assert send_reads.read_stopped(configuration) is (found if named and live else None)
    assert asked == ([(campaign, mode, 4, NOW)] if live else [])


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
        ({"rule": True}, "set for the campaign's first minute"),
        ({"request_id": uuid4(), "changes_email": True}, str(rests.CHANGE_WAITING)),
        ({"early": True}, "has not come yet"),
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


def test_a_send_that_cant_be_acted_on_never_hides_one_that_can():
    """The offer names the first send in the best tier: ready, then waiting
    (being applied, another change, not due, going out, not sure), then
    an invitation in the campaign's first minute (#2563), whose Families are
    left out all the same (#4051), then nobody left; within one, the first in
    the statement's order (the invitation, then the most recently stopped). It
    reads no further than the first ready one."""
    nobody, rule = offer(families=0), offer(rule=True)
    sending, ready = offer(remaining=3), offer(kind="reminder")
    assert pick([nobody, ready]) is ready
    assert pick([rule, nobody]) is rule and pick([nobody, rule]) is rule
    assert pick([rule, sending]) is sending
    assert pick([sending, ready]) is ready
    first, second = offer(), offer(kind="reminder")
    assert pick([first, second]) is first
    assert pick([nobody, offer(families=0)]) is nobody
    assert pick([]) is None
    read = []

    def lazily():
        """Each offer, noting how far the pick read."""
        for each in (nobody, first, second):
            read.append(each)
            yield each

    assert pick(lazily()) is first and read == [nobody, first]


class Cursor:
    """A cursor that answers the offer's one statement."""

    def __init__(self, rows):
        """Answer ``_STOPPED`` with ``rows``."""
        self.rows, self.statements = rows, []

    def __enter__(self):
        """Itself, as ``connection.cursor()`` is used."""
        return self

    def __exit__(self, *exc):
        """Nothing to close."""
        return False

    def execute(self, statement, values):
        """Note the statement."""
        self.statements.append(statement)

    def fetchall(self):
        """The stopped sends."""
        return self.rows


def stopped_row(kind="reminder", request=None, due_at=None):
    """One ``_STOPPED`` row: a send of ``kind``, due an hour ago unless
    ``due_at``, with an unfinished ``request`` (``"own"`` for its own Send
    to the rest, ``"other"`` for another change). The stop is the
    revision's own, not carried (#2553), so the revision first stopped is
    the send's."""
    revision = uuid4()
    return (
        uuid4(),
        kind,
        revision,
        due_at or NOW - timedelta(hours=1),
        {"date": "2054-10-01", "time": "09:00:00"},
        NOW - timedelta(minutes=50),
        uuid4(),
        uuid4() if request else None,
        NOW - timedelta(minutes=1) if request else None,
        uuid4() if request else None,
        request == "own",
        False,
        revision,
    )


@pytest.fixture
def reads(monkeypatch):
    """Run ``read_offer`` on fake rows; note each send's counts and
    Families read, keyed by revision. ``counts`` and ``owed`` (by
    revision) set what each read answers."""
    calls = SimpleNamespace(counts=[], owed=[], answers={}, owed_answers={})

    def count_send(campaign, definition, revision, kind, mode, cycle, now):
        """The send's counts, noted."""
        calls.counts.append(revision)
        remaining, uncertain = calls.answers.get(revision, (0, 0))
        return SimpleNamespace(
            definition_id=definition,
            revision_id=revision,
            remaining=remaining,
            uncertain=uncertain,
            sent=1,
            failed=0,
        )

    def owed_afresh(campaign, definition, kind, mode, cycle):
        """The Families owed, noted by definition."""
        calls.owed.append(definition)
        return calls.owed_answers.get(definition, 5)

    monkeypatch.setattr(send_rest_offer, "count_send", count_send)
    monkeypatch.setattr(send_rest_offer, "owed_afresh", owed_afresh)
    campaign = SimpleNamespace(
        pk=uuid4(),
        state="draft",
        active_configuration=SimpleNamespace(
            values={"timezone": "UTC"}, starts_at=NOW - timedelta(days=30)
        ),
    )
    calls.campaign = campaign

    def run(rows, shown=None, full=False):
        """``read_offer`` over ``rows``."""
        cursor = Cursor(rows)
        monkeypatch.setattr(
            send_rest_offer, "connection", SimpleNamespace(cursor=lambda: cursor)
        )
        return send_rest_offer.read_offer(campaign, "testing", 0, NOW, shown, full)

    calls.run = run
    return calls


def test_a_newer_stop_with_nobody_left_does_not_hide_an_older_one(reads):
    """The reviewer's case: a later stop with no Family left, an earlier one
    with Families to reach. The offer names the earlier, ready one."""
    newer, older = stopped_row(), stopped_row()
    reads.owed_answers[newer[0]] = 0
    found = reads.run([newer, older])
    assert found.revision_id == older[2] and found.state == "ready"
    assert found.families == 5


def test_only_an_invitation_in_the_campaigns_first_minute_is_refused(reads):
    """The offer's rule state (#2563): an invitation whose new time, one
    minute before its own, is before the campaign's start; never a reminder,
    whose new time is now, and never an invitation anywhere later, however
    many reminders' times have passed."""
    start = reads.campaign.active_configuration.starts_at
    first = stopped_row(kind="initial", due_at=start)
    found = reads.run([first])
    assert found.state == "rule" and found.send_at == start - timedelta(minutes=1)
    later = stopped_row(kind="initial", due_at=start + timedelta(minutes=1))
    found = reads.run([later])
    assert found.state == "ready" and found.send_at == start
    reminder = stopped_row(kind="reminder", due_at=start)
    assert reads.run([reminder]).state == "ready"
    # Nobody left comes first, so it is never hidden by the rule.
    reads.owed_answers[first[0]] = 0
    assert reads.run([first]).state == "nobody"


def test_the_stop_previews_caution_says_late_reminders_are_skipped():
    """Stop this send's preview of an invitation says the Families it skips
    skip the reminders whose time passes before the invitation reaches them
    (#2563); a reminder's says nothing of reminders."""
    from parishkit.stewardship.accounts import family_send_stop_commands as stops

    assert str(stops.REMINDERS_WAIT) == (
        "Reminders whose time passes before the invitation reaches them are "
        "skipped for those Families."
    )
    assert str(stops.REMINDERS_WAIT) in stops.caution("initial")
    assert str(stops.REMINDERS_WAIT) not in stops.caution("reminder")


def test_the_offer_reads_each_send_only_as_far_as_its_state_needs(reads):
    """Being applied and not due need no counts; still going out needs no
    Families; the first ready send ends the reading; the panel's own
    counts are reused; the preview (``full``) reads the named send in
    full."""
    pending = stopped_row(kind="initial", request="own")
    early = stopped_row(due_at=NOW + timedelta(hours=1))
    going, ready, later = stopped_row(), stopped_row(), stopped_row()
    reads.answers[going[2]] = (3, 0)
    found = reads.run([pending, early, going, ready, later])
    assert found.revision_id == ready[2]
    assert reads.counts == [going[2], ready[2]]
    assert reads.owed == [ready[0]]
    reads.counts.clear(), reads.owed.clear()
    found = reads.run([pending, early])
    assert found.state == "pending" and found.counts is None
    assert reads.counts == [] and reads.owed == []
    found = reads.run([pending, early], full=True)
    assert found.state == "pending" and found.families == 5
    assert reads.counts == [pending[2]] and reads.owed == [pending[0]]
    reads.counts.clear(), reads.owed.clear()
    shown = SimpleNamespace(
        definition_id=ready[0], revision_id=ready[2], remaining=0, uncertain=0
    )
    assert reads.run([ready], shown).counts is shown and reads.counts == []
    assert reads.run([early]).state == "notdue"


def test_the_offer_line_says_not_due_and_words_another_change_by_kind():
    """Not due yet names the send time; a waiting change to the email says
    it makes a new send of it, any other change is worded neutrally."""
    html = offer_line(offer(early=True, due_at=NOW + timedelta(hours=1)))
    assert "Its send time," in html
    assert ", has not come yet, so it can be sent to the rest only from then." in html
    assert 'data-rest-offer="notdue"' in html and 'aria-disabled="true"' in html
    email = offer_line(offer(request_id=uuid4(), changes_email=True))
    assert str(rests.CHANGE_WAITING) in email
    schedule = offer_line(offer(request_id=uuid4()))
    assert str(rests.SCHEDULE_CHANGE_WAITING) in schedule.replace("&#x27;", "'")
    assert str(rests.CHANGE_WAITING) not in schedule


def test_a_preview_not_due_or_waiting_on_a_schedule_change_says_why():
    """The preview's notice in the offer line's words, with no confirm
    button."""
    html = region({"rest_preview": preview(token=None, reason="notdue")})
    assert 'data-rest-blocked="notdue"' in html and "has not come yet" in html
    assert 'name="token"' not in html
    html = region(
        {"rest_preview": preview(token=None, reason="changing", request_id=uuid4())}
    )
    assert str(rests.SCHEDULE_CHANGE_WAITING) in html.replace("&#x27;", "'")
    html = region(
        {
            "rest_preview": preview(
                token=None, reason="changing", request_id=uuid4(), changes_email=True
            )
        }
    )
    assert str(rests.CHANGE_WAITING) in html


def test_a_poll_with_no_stopped_send_does_no_further_query(reads):
    """No stop: the offer is None before the campaign's timezone is read."""

    class Untouched:
        """A configuration whose values must not be read."""

        @property
        def values(self):
            """Fail: nothing should ask for the timezone."""
            raise AssertionError("read the configuration with no stops")

    campaign = SimpleNamespace(
        pk=uuid4(), state="draft", active_configuration=Untouched()
    )
    reads.run([])  # installs the cursor; its campaign has a timezone
    assert send_rest_offer.read_offer(campaign, "testing", 0, NOW) is None


def test_a_renderer_key_error_is_not_taken_for_a_missing_sample(monkeypatch):
    """Only a missing sender or reply-to, or a ValueError, leaves the sample
    out; a KeyError raised by the renderer is a bug and surfaces."""
    from parishkit.stewardship.accounts import (
        configuration_models,
        content_models,
        hosted_files,
    )
    from parishkit.stewardship.jobs import family_mail_content

    def first(value):
        """A manager whose every filter finds ``value``."""
        return SimpleNamespace(filter=lambda **_: SimpleNamespace(first=lambda: value))

    # The body must pass FamilyMailTemplate's own check (code and link).
    body = "{{family_code}} {{family_url}}"
    template = SimpleNamespace(pk=1, subject="s", html=body, text=body, slot="a")
    settings = {"sender": "a@example.org", "reply_to": "b@example.org"}
    email = SimpleNamespace(settings=settings)
    monkeypatch.setattr(
        content_models, "ContentVersion", SimpleNamespace(objects=first(template))
    )
    monkeypatch.setattr(
        configuration_models,
        "AppliedIntegration",
        SimpleNamespace(objects=first(email)),
    )
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "https://x.example.org")

    def boom(**_):
        """A renderer bug."""
        raise KeyError("renderer bug")

    monkeypatch.setattr(family_mail_content, "render_family_mail", boom)
    version = SimpleNamespace(pk=1, canonical_document={})
    runtime = SimpleNamespace(active_configuration=version, testing_recipient=None)
    campaign = SimpleNamespace(
        pk=uuid4(), active_configuration=SimpleNamespace(values={"name": "C"})
    )
    given = SimpleNamespace(template_id=1, mode="production", kind="initial")
    with pytest.raises(KeyError):
        rests.sample_email(runtime, campaign, given)
    # A missing reply-to is no sample, and the renderer is never reached.
    del settings["reply_to"]
    assert rests.sample_email(runtime, campaign, given) is None
