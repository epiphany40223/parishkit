"""What a schedule review says of an email whose send time has passed (#3740).

No database: the campaign's state and stops are given, so these tests pin
when such an email goes out in each state (``when_sent``), which of a
change's schedules the review names (``past_sends``) and the words the review
draws. The review pages, through real PostgreSQL, are in
``database/test_schedule_past_sends_postgresql.py``.
"""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from html import unescape
from types import SimpleNamespace

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string

from parishkit.automation.extract import extract
from parishkit.stewardship import admin_automation
from parishkit.stewardship.accounts import past_sends as module
from parishkit.stewardship.accounts.past_sends import (
    REPORT_WHEN,
    When,
    past_sends,
    report_notice,
    report_past,
    together,
    when_sent,
)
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


@pytest.mark.parametrize("when", list(When))
def test_a_reminder_that_goes_out_says_whom_it_skips(reviewed, when):
    """Whether or not any Family is left out (#4145); an invitation never is."""
    row, invitation = saved(), saved("initial", time="08:00:00")
    text = reviewed([edited(row, time="09:00:00")], [row], when)["notices"][0]["text"]
    goes = when not in {When.TESTING_STOPPED, When.ENDED}
    assert (module.LATER_REMINDER_SKIPS in text) is goes
    changes = [edited(invitation, time="08:30:00")]
    text = reviewed(changes, [invitation], when)["notices"][0]["text"]
    assert module.LATER_REMINDER_SKIPS not in text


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


def test_the_daily_limit_holds_family_mail_before_a_report(held, monkeypatch):
    """The limit keeps some sends in reserve, which a report may use."""
    from parishkit.stewardship.jobs import family_mail_dispatch

    assert held(sender("daily_limit"), sent=family_mail_dispatch.DAILY_SEND_LIMIT - 1)
    assert not module._sender_held(NOW, "report")


def test_a_counted_email_says_how_many_families(reviewed):
    """One email names its count (#3776); several, which one Family may both
    be owed, and one whose Families could not be counted do not."""
    first, second = saved(time="08:00:00"), saved(time="09:00:00")
    rows, texts = [first, second], []
    for changed, count in (([first], 1), ([first], 1234), ([first], None), (rows, 3)):
        families = {row["id"]: count for row in changed}
        email = [edited(row, subject="Other") for row in changed]
        past = reviewed(email, rows, families=families)
        texts.append(past["notices"][0]["text"])
    assert "cannot be recalled. Right now that is 1 Family." in texts[0]
    assert "Right now that is 1,234 Families." in texts[1]
    assert not any("Right now" in text for text in texts[2:])


@pytest.fixture
def new_text(monkeypatch):
    """``content_views._past`` of a new text for the given saved schedules."""
    from parishkit.stewardship.accounts import content_views

    def answer(rows, *, owed, when=When.NOW, stopped=(), links=True, others=()):
        """The review's answer; ``owed`` counts each schedule's Families, or
        is the error that counting them raises. ``others`` keep their text."""
        asked = []

        def owed_afresh(_campaign, key, _kind, _mode, _cycle):
            asked.append(key)
            if isinstance(owed, Exception):
                raise owed
            return owed

        monkeypatch.setattr(content_views, "owed_afresh", owed_afresh)
        monkeypatch.setattr(content_views.transaction, "atomic", nullcontext)
        monkeypatch.setattr(content_views, "work_summary", lambda _campaign: {})
        monkeypatch.setattr(content_views, "campaign_email_names", lambda *_: {})
        monkeypatch.setattr(content_views.admin_editing, "database_now", lambda: NOW)
        monkeypatch.setattr(module, "_read_when", lambda *_: when)
        monkeypatch.setattr(module, "_stopped", lambda ids, *_: set())
        owner = SimpleNamespace(
            pk=OWNER["id"],
            production_cycle=1,
            active_token_generation_id=1 if links else None,
            active_configuration=SimpleNamespace(values=OWNER["values"]),
        )
        values = {"template_version": "new", "subject": "New subject"}
        patch = [{"section": "content", "id": "new", "operation": "add", "values": {}}]
        patch += [
            {"section": "schedules", "id": row["id"], "values": values} for row in rows
        ]
        past = content_views._past(
            {"sections": {"schedules": [*rows, *others]}},
            patch,
            owner,
            SimpleNamespace(mode="production", active_configuration=None),
            set(stopped),
        )
        return past, asked

    return answer


def test_a_new_text_says_that_it_goes_out_to_the_families_still_owed_it(new_text):
    """#3776: a passed schedule's new text is a new send, due at once."""
    row = saved("initial", time="09:00:00")
    past, _asked = new_text([row], owed=3)
    assert past == {
        "notices": [
            {
                "text": "This email's send time has passed: Initial invitation "
                "(New subject). It goes out right after this change is applied, to "
                "the Families still owed it, and cannot be recalled. Right now "
                "that is 3 Families.",
                "caution": True,
            }
        ],
        "sends": "now",
    }
    # The Families cannot be counted while their list is being refreshed.
    past, _asked = new_text([row], owed=None)
    assert past["sends"] == "now" and "Right now" not in past["notices"][0]["text"]
    past, _asked = new_text([row], owed=3, when=When.RESUME)
    assert past["sends"] == "later"
    assert "goes out when mail resumes" in past["notices"][0]["text"]


def test_a_new_text_that_sends_nothing_says_nothing(new_text):
    """A send still ahead, a stopped one, one owed to no Family and one whose
    campaign has ended add no line; only a passed one is counted."""
    ahead, passed = saved(), saved(time="09:00:00")
    assert new_text([ahead], owed=3) == (None, [])
    assert new_text([passed], owed=3, stopped=[passed["id"]]) == (None, [])
    assert new_text([passed], owed=0) == (None, [passed["id"]])
    assert new_text([passed], owed=3, when=When.ENDED)[0] is None
    past, asked = new_text([passed], owed=0, when=When.TESTING_LINKS, links=False)
    assert past["sends"] == "later" and asked == []


def test_a_reminders_count_is_left_out_while_a_later_one_is_owed(new_text):
    """Each Family then gets only the latest, so the count would be too high;
    an earlier reminder, or one still ahead, changes nothing."""
    first, second = saved(time="08:00:00"), saved(time="09:00:00")
    ahead = saved()
    text = new_text([first], owed=3, others=[second])[0]["notices"][0]["text"]
    assert "Right now" not in text and "gets only one" in text
    text = new_text([second], owed=3, others=[first, ahead])[0]["notices"][0]["text"]
    assert "Right now that is 3 Families." in text


def test_a_count_that_fails_is_logged_and_left_out(new_text, monkeypatch):
    """A database error in the count never refuses the review."""
    from parishkit.stewardship.accounts import content_views

    logged = []
    monkeypatch.setattr(
        content_views, "emit_failure", lambda error, **_: logged.append(error)
    )
    error = DatabaseError("canceled")
    past, _asked = new_text([saved("initial", time="09:00:00")], owed=error)
    assert past["sends"] == "now" and logged == [error]
    assert "Right now" not in past["notices"][0]["text"]


@pytest.mark.parametrize("when", list(When))
def test_the_content_review_and_its_apply_say_the_same(reviewed, when):
    """The notice comes first; the question, the button and the command
    line's mark follow it, and nothing is drawn without one (#3776)."""
    row = saved(time="09:00:00")
    past = reviewed([edited(row, subject="Other")], [row], when)
    context = {"label": "Invitation", "before": None, "after": None}
    name = "stewardship/content-review.html"
    text = unescape(render_to_string(name, context | {"past": past}))
    assert text.index(past["notices"][0]["text"]) < text.index("Fictional sample")
    sends = when in module.SENDS_NOW
    assert ('data-review-accept="Apply and send"' in text) is sends
    assert ("send email now?" in text) is sends
    assert ('data-pk-confirm="destructive"' in text) is sends
    text = render_to_string(name, context | {"past": None})
    for mark in ("schedule-review-past", "data-review-accept", "data-pk-confirm"):
        assert mark not in text


@pytest.fixture
def reports(monkeypatch):
    """``report_past`` of a campaign's reports, all owing an email or none."""
    from parishkit.stewardship.campaigns import family_send_stop
    from parishkit.stewardship.reports import report_email_ownership

    def answer(count=1, *, mode="production", owed=True, now=NOW, off=(), **facts):
        """The answer for ``count`` reports in the state ``facts``, those whose
        index is in ``off`` paused."""
        monkeypatch.setattr(report_email_ownership, "owes_send", lambda *_: owed)
        waits = facts.pop("preparing", False)
        monkeypatch.setattr(family_send_stop, "stop_waits", lambda *_: waits)
        monkeypatch.setattr(module, "_sender_held", lambda *_: facts.pop("held", False))
        # No Family links: a report never waits for them.
        owner = SimpleNamespace(
            pk=1,
            delivery_paused=facts.get("paused", False),
            active_token_generation_id=None,
        )
        shared = {"content_required": facts.get("content_required", False)}
        pause = [{"start": now.isoformat(), "end": None}]
        return report_past(
            [
                (
                    index,
                    shared
                    | {"name": f"Report {index + 1}"}
                    | {"paused_ranges": pause if index in off else []},
                )
                for index in range(count)
            ],
            mode=mode,
            campaign=owner,
            window=OWNER["values"],
            now=now,
            named=count > 1,
        )

    return answer


@pytest.mark.parametrize(
    ("facts", "words", "sends"),
    [
        ({}, REPORT_WHEN[When.NOW], "now"),
        ({"paused": True}, REPORT_WHEN[When.RESUME], "later"),
        ({"preparing": True}, REPORT_WHEN[When.PREPARING], "later"),
        ({"held": True}, REPORT_WHEN[When.HELD], "later"),
        ({"mode": "testing"}, REPORT_WHEN[When.TESTING], "now"),
        (
            {"mode": "testing", "paused": True},
            REPORT_WHEN[When.TESTING_PAUSED],
            "later",
        ),
        (
            {"mode": "testing", "now": datetime(2054, 9, 1, tzinfo=UTC)},
            module.REPORT_WAITS_FOR_START,
            "later",
        ),
        # Its own pause holds it, whatever else does (#3779).
        ({"off": {0}}, module.REPORT_PAUSED, "later"),
        ({"off": {0}, "paused": True}, module.REPORT_PAUSED, "later"),
        ({"off": {0}, "mode": "testing"}, module.REPORT_PAUSED_TESTING, "later"),
        # A report still sends after the campaign's end.
        ({"now": datetime(2054, 12, 1, tzinfo=UTC)}, REPORT_WHEN[When.NOW], "now"),
    ],
)
def test_a_reports_passed_sends_follow_the_campaigns_state(
    reports, facts, words, sends
):
    """What a review says of a report email owed one (#3776)."""
    past = reports(**facts)
    assert past["sends"] == sends
    [item] = past["notices"]
    assert item["text"] == (
        "Send times of this report have already passed. "
        + words % {"email": "One email for them"}
    )
    assert item["caution"] is ("cannot be recalled" in words)


def test_changed_dates_say_which_reports_wait_for_their_own_resume(reports):
    """New dates that move a paused report send nothing of it, while another
    report's email goes out at once: each is named by what happens (#3779)."""
    past = reports(3, off={1, 2})
    assert past["sends"] == "now" and past["waits_for_resume"]
    now, waits = (item["text"] for item in past["notices"])
    assert "passed: Report 1. One email for them goes out right after" in now
    assert waits == (
        "Send times of these report emails have already passed: Report 2, Report 3. "
        "One email for each waits while the report is paused, and goes out after "
        "Resume, to the recipients still owed it."
    )
    assert [item["caution"] for item in past["notices"]] == [True, False]
    assert not reports()["waits_for_resume"]


def test_a_report_that_may_have_nothing_to_report_says_so(reports):
    """Its setting can leave the email unsent, so the notice is hedged."""
    words = module.REPORT_MAY_BE_EMPTY
    assert reports(content_required=True)["notices"][0]["text"].endswith(words)
    assert words not in reports()["notices"][0]["text"]


def test_no_report_owing_an_email_says_nothing(reports):
    """The usual case, in which the review's words do not change."""
    assert reports(owed=False) is None


def test_changed_dates_name_the_reports_that_send_at_once(reports, reviewed):
    """The dates' review never says that nothing is sent when a report's
    email goes out (#3776), alone or beside an invitation that waits."""
    past = together(None, reports(2))
    text = drawn(past, dates=True, reports=["Report 1", "Report 2"])
    assert (
        "Send times of these report emails have already passed: Report 1, Report 2. "
        "One email for each goes out right after this change is applied, to the "
        "recipients still owed it, and cannot be recalled."
    ) in text
    assert 'data-review-accept="Apply and send"' in text
    assert 'data-pk-confirm="destructive"' in text
    assert not any(words in text for words in (*UNTRUE, "Nothing is sent now"))
    row = saved(time="09:00:00")
    waits = reviewed([edited(row)], [row], When.RESUME)
    both = together(waits, past)
    assert both["sends"] == "now" and len(both["notices"]) == 2
    assert together(waits, None) == waits and together(None, None) is None


def test_the_short_confirmation_is_only_for_a_change_that_sends_nothing():
    """It says "Nothing is sent now.", so a report owed an email gets the
    full review instead."""
    from parishkit.stewardship.accounts.schedule_views import pane_confirmation

    from .test_review_dialog import scheduled

    change = scheduled()
    change["operation"] = "add"
    change["after"] = {
        "kind": "reminder",
        "date": "2054-10-20",
        "occurrences": {"state": "shown", "days": [], "dst_note": False},
    }
    review = {"changes": [change], "window_changes": {}, "blocking": 0}
    review |= {"preview": "signed", "past": None}
    assert pane_confirmation(review)["pane_confirmation"] is True
    past = {"notices": [report_notice(When.RESUME, ["Weekly"])], "sends": "later"}
    assert pane_confirmation(review | {"past": past}) == {}
