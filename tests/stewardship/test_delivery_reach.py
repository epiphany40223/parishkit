"""What a page says when no address of a Family has a delivered email (#3743).

The pure rules of ``jobs.delivery_reach`` and the words of the Mail message
and Refused address pages. The reads against real rows, and that nothing more
is sent, are in database/test_delivery_reach_postgresql.py.
"""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.jobs import delivery_reach
from parishkit.stewardship.jobs.delivery_reach import (
    choose_reminder,
    in_doubt,
    unreached,
    who_has_it,
)

from .browser.delivery_components import CLEARED, DELIVERED, REPORTED, components

NOW = datetime(2054, 10, 1, 12, tzinfo=UTC)
ENDS = NOW + timedelta(days=30)
ONE, TWO = "one@example.org", "two@example.org"
UNSETTLED_ID = "00000000-0000-4000-8000-000000000001"
OTHERS_HAVE_IT = "The other addresses have this email, so it is not sent again."
OUT_OF_DATE = "the top of this page is out of date until you open the page again."


def sent_to(**outcomes):
    """The recipients of an email, by what was recorded for each address."""
    found = {f"{name}@example.org": value for name, value in outcomes.items()}
    return dict(
        routed=list(found),
        outcomes={address: value for address, value in found.items() if value},
    )


def reports(*addresses, verified=False):
    """Bounce reports of ``addresses``."""
    return [dict(address=address, verified=verified) for address in addresses]


@pytest.mark.parametrize(
    ("outcomes", "bounced", "has"),
    [
        # One address.
        (dict(one="delivered"), (), "some"),
        (dict(one="delivered"), (ONE,), "none"),
        # Two addresses, one or both bounced.
        (dict(one="delivered", two="delivered"), (ONE,), "some"),
        (dict(one="delivered", two="delivered"), (ONE, TWO), "none"),
        # One bounced, and the mail service refused the other.
        (dict(one="delivered", two="refused_permanently"), (ONE,), "none"),
        (dict(one="delivered", two="refused_for_now"), (ONE,), "none"),
        # The other is still being tried, or may have it.
        (dict(one="delivered", two="retrying"), (ONE,), "trying"),
        (dict(one="delivered", two="retry_unknown"), (ONE,), "trying"),
        # An Administrator accepted an uncertain email as delivered.
        (dict(one="unknown"), (), "some"),
        (dict(one="unknown"), (ONE,), "none"),
        # No outcome was recorded: the email is Delivered.
        (dict(one=None, two=None), (ONE,), "some"),
        (dict(one=None, two=None), (ONE, TWO), "none"),
        # No recipients to go by.
        ({}, (), "some"),
    ],
)
def test_who_has_a_delivered_email(outcomes, bounced, has):
    """Nobody has it only when every address bounced or refused it."""
    assert who_has_it(sent_to(**outcomes), reports(*bounced)) == has


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        ((), ("none", None)),
        # The next of several, however near it is.
        ((100, 50), ("reminder", 50)),
        ((1, 50), ("reminder", 1)),
        # Already due: it waits for the Family, and is made again if it was
        # skipped meanwhile (#4056).
        ((-1, 50), ("due", None)),
        # None goes out at or after the campaign's end.
        ((24 * 30,), ("none", None)),
    ],
)
def test_which_reminder_reaches_the_family_next(hours, expected):
    """The earliest still owed, or the one whose time has passed."""
    state, at = choose_reminder(
        [NOW + timedelta(hours=value) for value in hours], now=NOW, ends_at=ENDS
    )
    assert state == expected[0]
    assert at == (expected[1] and NOW + timedelta(hours=expected[1]))


@pytest.mark.parametrize(
    "changed",
    [
        # Testing email goes to the Testing recipient, and can't be reported.
        dict(mode="testing"),
        # An email that failed outright gets a new invitation by itself.
        dict(state="permanent_failure"),
        dict(family_id=None),
    ],
)
def test_only_a_delivered_production_family_email_is_asked_about(changed):
    """Any other email reads nothing and says nothing new."""
    message = dict(mode="production", state="delivered", family_id="family") | changed
    recipients = sent_to(one="delivered")
    assert unreached(message, recipients, reports(ONE), "actor") is None


@pytest.fixture
def judge(monkeypatch):
    """``unreached`` for a delivered email, without a database: given what was
    recorded for it, what speaks against the Family's addresses on any email,
    and whether an earlier try of it was not sure to arrive."""

    def answer(recipients, reported, refusals=(), tried=False):
        """The page's answer, without what comes next."""
        monkeypatch.setattr(delivery_reach, "family_refusals", lambda duid: refusals)
        monkeypatch.setattr(delivery_reach, "_tried_before", lambda message: tried)
        monkeypatch.setattr(delivery_reach, "next_email", lambda *args: "next")
        message = dict(
            mode="production",
            state="delivered",
            family_id="family",
            family__family_duid=1,
            finished_at=NOW,
        )
        found = unreached(message, recipients, reported, "actor")
        assert found is None or found["next"] == "next"
        return found and (found["has"], found["doubted"])

    return answer


def against(address, *, kind="reported_bounce", cleared=None):
    """A refusal of the Family on some email, cleared ``cleared`` hours
    after this one was delivered, or never."""
    at = None if cleared is None else NOW + timedelta(hours=cleared)
    return dict(address=address, kind=kind, verified_at=at)


def test_a_refused_read_and_an_email_somebody_has_say_nothing_new(judge):
    """The present words stay when an address has the email."""
    assert judge(None, []) is None
    two = sent_to(one="delivered", two="delivered")
    assert judge(two, reports(ONE), [against(ONE)]) is None
    trying = sent_to(one="delivered", two="retrying")
    assert judge(trying, reports(ONE), [against(ONE)]) == ("trying", False)


def test_an_earlier_try_may_have_arrived_elsewhere(judge):
    """Not sure at one address, sent again to another, which bounced: only
    the newest try's addresses can be read, so nobody is known to have it."""
    one = sent_to(one="delivered")
    assert judge(one, reports(ONE)) == ("none", False)
    assert judge(one, reports(ONE), tried=True) == ("trying", False)


@pytest.mark.parametrize("kind", ["reported_bounce", "provider"])
def test_an_address_bad_on_another_email_is_in_doubt_on_this_one(judge, kind):
    """Staff report a bounce once: the Family's other emails to the address
    may not have arrived either, unless it was cleared before they went."""
    one = sent_to(one="delivered")
    assert judge(one, [], [against(ONE, kind=kind)]) == ("doubt", False)
    assert judge(one, [], [against(ONE, kind=kind, cleared=-1)]) is None
    assert judge(one, [], [against(TWO, kind=kind)]) is None
    # Cleared afterwards: still in doubt, and a report may have been wrong.
    assert judge(one, [], [against(ONE, kind=kind, cleared=1)]) == (
        "doubt",
        kind == "reported_bounce",
    )
    # One address reported on this email, the other on another one.
    two = sent_to(one="delivered", two="delivered")
    found = judge(two, reports(ONE), [against(ONE), against(TWO, kind=kind)])
    assert found == ("doubt", False)


def test_only_a_clearance_before_an_email_speaks_for_it():
    """``in_doubt`` leaves out what was cleared before the email went."""
    before, after, never = (against(ONE, cleared=hours) for hours in (-1, 1, None))
    assert in_doubt([before, after, never], NOW) == [after, never]


def words(html):
    """A page's text, without markup."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def next_words(state, *, deliverable=False, eligible=True, paused=False, earlier=None):
    """What the pages say comes next, for one state."""
    return words(
        render_to_string(
            "stewardship/delivery-next.html",
            {
                "next": dict(
                    state=state,
                    at=NOW,
                    earlier=earlier,
                    unsettled=UNSETTLED_ID,
                    deliverable=deliverable,
                    eligible=eligible,
                    paused=paused,
                    needs_code=state in delivery_reach.NEEDS_CODE and not earlier,
                )
            },
        )
    )


@pytest.mark.parametrize(
    ("state", "said", "code"),
    [
        ("answered", "The Family has already answered, so no reminder", False),
        ("later", "A later email with the Family's code and link was", False),
        ("closed", "so no more invitations or reminders go out.", False),
        ("left", "The Family is no longer in this campaign", False),
        ("unsure", "No reminder goes to the Family until that is settled", True),
        ("held", "until an Administrator decides on Held emails", True),
        ("reminder", "The next reminder brings the Family its code and link.", True),
        ("due", "A reminder that is already due brings the Family", True),
        ("none", "so no more invitations or reminders go to it.", True),
    ],
)
def test_each_state_says_what_comes_next_and_what_to_do(state, said, code):
    """The code is offered while the Family lacks it, and ParishSoft is
    named only while no address works and the campaign can still use one."""
    for deliverable in (False, True):
        text = next_words(state, deliverable=deliverable)
        assert said in text.replace("&#x27;", "'")
        assert ("Give the Family its code now, for example by phone." in text) is code
        assert ("Correct the address in ParishSoft" in text) is (
            not deliverable and state not in {"closed", "left"}
        )
        # The code first: the correction takes the Family off the list (#4380).
        if code and not deliverable:
            assert text.index("Give the Family") < text.index("Correct the address")


def test_the_next_reminder_names_its_time_and_waits_for_an_address():
    """Only while no address works does the reminder depend on one, and then
    it waits for one past its time (#4056)."""
    condition = ", or later, once the Family has a working address."
    assert condition in next_words("reminder")
    assert condition in next_words("reminder", eligible=False)
    assert condition not in next_words("reminder", deliverable=True)
    assert "it waits until mail is resumed" in next_words("reminder", paused=True)
    assert "paused" not in next_words("reminder")


def test_an_earlier_email_that_arrived_spares_the_code():
    """A bounced reminder after an invitation that arrived: the page says so,
    still names the next reminder, and asks nobody to give the code."""
    text = next_words("reminder", earlier=NOW - timedelta(days=9))
    assert "An earlier email with the Family" in text
    assert "to an address not known to be bad." in text
    assert "The next reminder brings the Family" in text
    assert "Give the Family its code" not in text


def page(path):
    """One browser fixture's page, rendered."""
    for name, template, context in components(NOW):
        if name == path:
            return render_to_string(f"stewardship/{template}.html", context)
    raise LookupError(path)


def outcome(html):
    """The outcome panel's markup."""
    start = html.index('<div id="delivery-resolve"')
    return html[start : html.index('<div id="delivery-state"', start)]


def test_the_email_nobody_has_never_says_that_others_have_it():
    """Every address bounced: true words, the time and the set-aside list."""
    html = page("/delivery-bounced-all")
    panel = outcome(html)
    assert OTHERS_HAVE_IT not in html
    assert "Nothing is left to do." not in panel
    text = words(panel)
    assert text.startswith("No address has this email")
    assert "so no address of this Family has it. It is not sent again." in text
    assert "reported in error" not in text
    assert re.search(r'<time datetime="2054-10-06T12:00:00[^"]*" data-local-', panel)
    assert "Addresses set aside:" in text
    assert text.count("(bounce reported)") == 2
    # The line for a report just made is below the button, in its region.
    region = html[html.index('id="bounce-report"') :]
    assert region.index("Report bounce") < region.index('id="bounce-after"')
    assert "No address of this Family has this email now." in region
    assert OUT_OF_DATE in region and "It then says what comes next." in region


def test_a_report_says_that_the_top_is_out_of_date():
    """After any report the top is stale, also while the other address has
    the email (UI-R-011 keeps it from being redrawn)."""
    html = page(REPORTED)
    region = html[html.index('id="bounce-report"') :]
    assert OUT_OF_DATE in region
    assert "No address of this Family" not in region
    assert OUT_OF_DATE not in page(DELIVERED)


def test_an_email_in_doubt_says_so_and_links_what_blocks_the_reminder():
    """An address reported on another email, and a third email not sure to
    have arrived: the page never says that this one arrived."""
    html = page("/delivery-in-doubt")
    text = words(outcome(html))
    assert text.startswith("No address is known to have this email")
    assert "So it may not have arrived, and it is not sent again." in text
    assert "Nothing is left to do." not in text
    assert "Give the Family its code now" in text
    assert re.search(r'href="/admin/mail/sent/[-0-9a-f]+/">that email', html)


def test_an_email_another_address_has_keeps_its_words():
    """The present words stay, and no line is added below the reports."""
    html = page("/delivery-delivered-refused")
    assert OTHERS_HAVE_IT in outcome(html)
    assert "No address" not in html
    assert "Delivered, but an address was refused" in html


def cleared_page(**changed):
    """The page of an email nobody has, once no address is set aside."""
    for name, _template, context in components(NOW):
        if name == "/delivery-bounced-all":
            return outcome(
                render_to_string(
                    "stewardship/delivery.html",
                    context
                    | dict(refused=[], unreached=context["unreached"] | changed),
                )
            )
    raise LookupError("/delivery-bounced-all")


def test_a_corrected_or_cleared_address_still_lacks_the_email():
    """With nothing set aside any more the panel still says so; a report an
    Administrator cleared may have been made in error."""
    corrected = words(cleared_page())
    assert "no address of this Family has it" in corrected
    assert "Addresses set aside" not in corrected
    assert "reported in error" not in corrected
    assert "If a bounce was reported in error" in words(cleared_page(doubted=True))


def test_an_address_still_being_tried_is_not_called_reached():
    """One bounced while another is still tried: nobody is known to have it."""
    for name, _template, context in components(NOW):
        if name == "/delivery-delivered-refused":
            html = render_to_string(
                "stewardship/delivery.html",
                context
                | dict(
                    unreached=dict(
                        has="trying",
                        doubted=False,
                        next=dict(state="none", deliverable=True, needs_code=True),
                    )
                ),
            )
    assert OTHERS_HAVE_IT not in html
    text = words(outcome(html))
    assert text.startswith("No address is known to have this email")
    assert "An address may still get this email, or may have it already" in text
    assert "Give the Family its code now" in text


def test_the_refused_address_page_says_that_clearing_sends_nothing_again():
    """The page of a bounce that left nobody with the email says so; any
    other refusal's page keeps its words."""
    other = "It does not resend an invitation another Member of the Family"
    nobody = page("/delivery-refusal-nobody")
    assert other not in nobody
    assert "clearing does not send it again." in nobody
    assert "The next reminder brings the Family its code and link." in nobody
    assert other in page("/delivery-refusal-bounce")
    # A failed invitation can come back once an address is cleared (#4366).
    # The page says when in words, without checking; not where it says what
    # comes next, nor once the refusal is cleared.
    again = "had its invitation may get a new one by itself."
    assert again in page("/delivery-refusal-bounce")
    assert again not in nobody and again not in page(CLEARED)


def cancelled_words(state, *, reason="family_ineligible", **changed):
    """What the page of a cancelled invitation or reminder says (#4056)."""
    values = dict(
        reason=reason,
        state=state,
        at=NOW,
        earlier=None,
        unsettled=UNSETTLED_ID,
        message=None,
        active=True,
        eligible=True,
        deliverable=True,
        paused=False,
        needs_code=False,
    )
    html = render_to_string(
        "stewardship/delivery-cancelled.html", {"next": values | changed}
    )
    return words(html).replace("&#x27;", "'")


GONE = dict(active=False, eligible=False, deliverable=False)


@pytest.mark.parametrize(
    ("state", "changed", "said"),
    [
        ("answered", {}, "The Family has already answered, so nothing is left to do."),
        ("again", dict(message=UNSETTLED_ID), "made again: open the new email ."),
        ("again", {}, "The email is being made again, so nothing is left to do."),
        ("later", {}, "A later email with the Family's code and link was delivered"),
        ("closed", GONE, "so no more invitations or reminders go out."),
        ("stopped", {}, "so no new invitation goes out by itself."),
        ("invitation", GONE, "soon after a ParishSoft refresh brings the Family back"),
        ("invitation", {}, "The Family's invitation goes out by itself soon"),
        (
            "invitation",
            dict(deliverable=False),
            "goes out by itself soon after the Family has a working address.",
        ),
        ("reminder", GONE, "it gets the next reminder, which goes out on"),
        ("reminder", {}, "The next reminder brings the Family its code and link."),
        ("due", GONE, "it soon gets the latest reminder, although"),
        ("due", {}, "A reminder that is already due brings the Family"),
        ("none", GONE, "no reminder is left for it, even if it comes back."),
        ("none", {}, "so no more invitations or reminders go to it."),
    ],
)
def test_a_cancelled_email_says_why_and_what_comes_next(state, changed, said):
    """Each state's own words, and never the old promise that nothing is left
    to do while the Family still waits for an email."""
    text = cancelled_words(state, **changed)
    assert text.startswith("This email was cancelled before it was sent: ")
    assert said in text
    assert ("nothing is left to do" in text) is (
        state == "answered" or (state == "again" and "message" not in changed)
    )
    # A missing Family's code opens nothing, and its record is what to check.
    missing = changed == GONE and state != "closed"
    assert ("check its record and email address in ParishSoft" in text) is missing
    assert "Refused addresses" not in text or changed == dict(deliverable=False)


def test_a_cancelled_email_names_each_reason_and_a_pause():
    """The two reasons read apart, and a pause is said once."""
    gone = cancelled_words("due", **GONE)
    assert "ParishSoft's data did not have the Family in the campaign then" in gone
    refused = cancelled_words(
        "invitation",
        reason="no_deliverable_recipient",
        deliverable=False,
        needs_code=True,
        paused=True,
    )
    assert "the Family had no address then that could get email." in refused
    assert "Give the Family its code now" in refused
    assert refused.count("it waits until mail is resumed") == 1
    assert cancelled_words("due", paused=True).count("Campaign email is paused") == 1
    # A later reminder reached the Family first (#4145): nothing comes next.
    assert cancelled_words("", reason="later_reminder") == (
        "This email was cancelled before it was sent: a later reminder had reached "
        "the Family, or may have. Nothing is left to do."
    )


def test_a_failed_invitation_says_that_a_new_one_follows():
    """While the Family can't be emailed (#4451): why, what brings the new
    invitation, and the code meanwhile. Another failure keeps its words."""
    said = words(outcome(page("/delivery-failed-unreachable"))).replace("&#x27;", "'")
    assert "This email itself is not tried again on its own." in said
    assert "goes out by itself soon after the Family has a working address." in said
    assert "Give the Family its code now" in said
    assert "its addresses were refused or bounced, ParishSoft gives no address" in said
    assert "or has no active Member" in said
    other = page("/delivery-failed")
    assert "failed-next" not in other
    assert "It is not tried again on its own." in other


@pytest.mark.parametrize(
    "changed",
    [
        dict(purpose="reminder"),
        dict(purpose="receipt"),
        dict(mode="testing"),
        dict(state="delivery_unknown"),
    ],
)
def test_no_other_failed_email_is_promised_again(changed):
    """Only a Production invitation is made again by itself (#4451); any other
    email reads nothing."""
    message = dict(
        id=1, mode="production", state="permanent_failure", purpose="initial"
    )
    assert delivery_reach.failed_next(message | changed, "actor") is None


BACK = dict(active=True, email_eligible=True, email_deliverable=True)


@pytest.mark.parametrize(
    ("family", "facts", "state", "answers"),
    [
        # It can't be emailed now: any return from here on brings a new one.
        (dict(email_deliverable=False), {}, "invitation", True),
        (dict(active=False), {}, "invitation", True),
        # Back since the failure, or never away.
        ({}, dict(event=object()), "invitation", True),
        ({}, {}, "invitation", False),
        # Made already, whatever the Family's history says.
        ({}, dict(again=object()), "again", True),
        # A restore's decision counts the invitation as sent.
        (dict(email_deliverable=False), dict(invited=True), "invitation", False),
        ({}, dict(event=object(), invited=True), "invitation", False),
        # The question's own reason says these.
        ({}, dict(event=object()), "answered", False),
        ({}, dict(event=object()), "closed", False),
        ({}, dict(event=object()), "stopped", False),
        ({}, dict(event=object()), "held", True),
    ],
)
def test_a_failed_invitation_promises_only_what_planning_does(
    monkeypatch, family, facts, state, answers
):
    """#4451: planning makes a new one only after the Family's return
    (``recovery_event``), so the page promises none without it."""

    def rows(row):
        """A manager whose every read finds ``row``."""
        found = SimpleNamespace(first=lambda: row)
        return SimpleNamespace(
            objects=SimpleNamespace(filter=lambda **_: found, get=lambda **_: row)
        )

    row = SimpleNamespace(pk=1, **(BACK | family))
    for name, value in dict(
        ScheduleOccurrence=rows(object()),
        FamilyCampaign=rows(row),
        _made_again=lambda _: facts.get("again"),
        _invited=lambda *_: facts.get("invited", False),
        recovery_event=lambda *_: facts.get("event"),
        _follows=lambda *_: dict(state=state),
    ).items():
        monkeypatch.setattr(delivery_reach, name, value)
    message = dict(
        id=1,
        mode="production",
        state="permanent_failure",
        purpose="initial",
        family_id=1,
        campaign_id=1,
    )
    found = delivery_reach.failed_next(message, "actor")
    assert found == (dict(state=state) if answers else None)


def test_only_an_email_that_could_not_be_sent_asks_what_comes_next(monkeypatch):
    """Testing email, another state and another kind keep the short words; so
    does another reason (database/test_reminder_again_postgresql.py)."""
    occurrence = SimpleNamespace(reason="family_ineligible")
    found = SimpleNamespace(first=lambda: occurrence)
    monkeypatch.setattr(
        delivery_reach,
        "ScheduleOccurrence",
        SimpleNamespace(objects=SimpleNamespace(filter=lambda **_: found)),
    )
    message = dict(id=1, mode="production", state="cancelled", purpose="reminder")
    for changed in (
        dict(mode="testing"),
        dict(state="delivered"),
        dict(purpose="receipt"),
    ):
        assert delivery_reach.cancelled_next(message | changed, "actor") is None
    # A later reminder reached the Family first (#4145): said in Testing too.
    occurrence.reason = "later_reminder"
    for mode in ("testing", "production"):
        said = delivery_reach.cancelled_next(message | dict(mode=mode), "actor")
        assert said == dict(reason="later_reminder")
    plain = words(outcome(page("/delivery-cancelled")))
    assert "so nothing is left to do." in plain
    assert "nothing is left to do" not in words(
        outcome(page("/delivery-cancelled-missing"))
    )
