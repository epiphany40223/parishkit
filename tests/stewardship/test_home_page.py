"""Home on the converted base (#2757, step A4 of #2420), without a database.

Every count on Home reads with its words in the singular, the plural and,
where a zero is shown, at zero (admin-portal spec, "Home page"); the
Getting started card marks the campaign's part of the year and links the
help centre's guide only while the build has one.
"""

import re
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import update_status
from parishkit.stewardship.accounts import go_live_banner, home_steps
from parishkit.stewardship.accounts.admin_dashboard import campaign_facts, family_tiles
from parishkit.stewardship.accounts.memberships_ending import EndingMemberships
from parishkit.stewardship.accounts.next_mail import held_since, unsent_draft
from parishkit.stewardship.help.rendering import topic_url
from parishkit.stewardship.help.topics import load_topics
from parishkit.stewardship.update_notes import Choice, NewVersion

NOW = datetime(2054, 10, 1, 12, tzinfo=UTC)


def campaign(state="active"):
    """A stand-in current campaign with what Home's campaign panel reads."""
    settings = SimpleNamespace(
        name="Stewardship 2055",
        start_date=date(2054, 9, 1),
        end_date=date(2054, 10, 31),
        timezone="America/New_York",
    )
    return SimpleNamespace(state=state, active_configuration=settings)


def home(dashboard):
    """Home's page as the index view draws it for ``dashboard``."""
    return render_to_string(
        "stewardship/home.html",
        {
            "admin_chrome": {"admin": True},
            "suppress_admin_session_chrome": True,
            "dashboard": dashboard,
        },
    )


def text(html, marker):
    """The words of the element carrying ``marker``, tags and spacing gone."""
    element = re.search(rf"<(\w+) [^>]*{marker}[^>]*>(.*?)</\1>", html, re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", element[2]).split())


@pytest.mark.parametrize(
    ("key", "marker", "one", "many"),
    [
        (
            "failed_tasks",
            "data-home-failed-tasks",
            "1 background task failed in the past 24 hours.",
            "2 background tasks failed in the past 24 hours.",
        ),
        (
            "new_leaders",
            "data-home-new-leaders",
            "1 new Ministry leader in ParishSoft can't sign in yet.",
            "2 new Ministry leaders in ParishSoft can't sign in yet.",
        ),
        (
            "automation_pending",
            "data-home-automation",
            "1 automation notice to acknowledge.",
            "2 automation notices to acknowledge.",
        ),
        (
            "held_emails",
            "data-home-held-emails",
            "1 email held after a restore is not decided, so it is not sent.",
            "2 emails held after a restore are not decided, so they are not sent.",
        ),
    ],
)
def test_each_attention_count_agrees_with_its_words(key, marker, one, many):
    """A Needs attention line says one or many as its count does, and at
    zero it is not drawn at all (the row reserves no space)."""
    assert one in text(home({key: 1}), marker)
    assert many in text(home({key: 2}), marker)
    assert marker not in home({key: 0})


def test_failed_tasks_lead_to_the_failed_emails_among_them():
    """Sent mail's Failed list comes before the tasks, only when an email is
    among them (#4415)."""
    tasks = '<a href="/admin/system/background/?state=failed">See failed tasks</a>'
    emails = '<a href="/admin/mail/sent/?state=permanent_failure">See failed emails</a>'
    html = home({"failed_tasks": 2, "failed_emails": True})
    assert f"{emails} · {tasks}</li>" in html
    html = home({"failed_tasks": 2, "failed_emails": False})
    assert f"past 24 hours. {tasks}</li>" in html
    assert "See failed emails" not in html


def stopped(**values):
    """Home's page for the stopped send ``values`` describe."""
    base = {"kind": "initial", "families": 590}
    return home({"stopped_send": SimpleNamespace(**base | values)})


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ({}, "The invitation was stopped. 590 Families have not got it."),
        ({"families": 1}, "The invitation was stopped. 1 Family has not got it."),
        ({"families": 1031}, "The invitation was stopped. 1,031 Families have"),
        (
            {"families": None},
            "The invitation was stopped. Some Families may not have got it.",
        ),
        (
            {"kind": "reminder", "families": 2},
            "A reminder was stopped. 2 Families have not got it.",
        ),
    ],
)
def test_a_stopped_send_says_who_is_left_out(values, words):
    """The email and how many Families lack it, with a link to the offer line
    on Mail queue, where Send to the rest is (#4051): a warning for the
    invitation, information without a state word for a reminder."""
    html = stopped(**values)
    line = text(html, "data-home-stopped-send")
    reminder = values.get("kind") == "reminder"
    lead, level = ("", "info") if reminder else ("Warning ", "warning")
    assert line.startswith(lead + words) and line.endswith("See Mail queue")
    assert f'<li class="notice notice-{level}" data-home-stopped-send>' in html
    assert '<a href="/admin/mail/queue/#send-stop">See Mail queue</a>' in html
    # The line alone is enough to draw the row.
    assert 'class="home-alerts"' in html
    assert "data-home-stopped-send" not in home({})


@pytest.mark.parametrize("kind", ["initial", "reminder"])
def test_a_stopped_send_stands_by_its_urgency(kind):
    """The invitation comes after what failed and before a Ministry that is
    gone, which costs no Family its email; a reminder comes after the
    warnings, before the other information lines (#4051)."""
    html = home(
        {
            "failed_tasks": 1,
            "stopped_send": SimpleNamespace(kind=kind, families=2),
            "ministry_catalog": gone(1),
            "automation_pending": 1,
        }
    )
    order = ["failed-tasks", "missing-ministries", "automation"]
    order.insert(1 if kind == "initial" else 2, "stopped-send")
    assert html.count("data-home-stopped-send") == 1
    places = [html.index(f"data-home-{name}") for name in order]
    assert places == sorted(places)


def test_new_leaders_are_information_that_leads_to_their_import():
    """A parish may leave a leader out on purpose (#4064), so the line is no
    warning: it comes after the warnings, first of what waits for a decision,
    and links the tab that imports them. It alone draws the row."""
    html = home(
        {"ministry_catalog": gone(1), "new_leaders": 2, "automation_pending": 1}
    )
    assert '<li class="notice notice-info" data-home-new-leaders>' in html
    assert '<a href="/admin/users/?tab=leaders">See Leaders to add</a>' in html
    order = ("missing-ministries", "new-leaders", "automation")
    places = [html.index(f"data-home-{name}") for name in order]
    assert places == sorted(places)
    assert 'class="home-alerts"' in home({"new_leaders": 1})


@pytest.mark.parametrize(
    ("count", "words"),
    [
        (1, "1 Ministry membership ends too early, on October 20, 2054."),
        (1972, "1,972 Ministry memberships end too early, from October 20, 2054."),
    ],
)
def test_memberships_that_end_too_early_say_how_many_and_from_when(count, words):
    """The number and the first date (#4152), and a link to the help section that
    says what a Family then sees and by when to extend them. The line alone draws
    the row."""
    html = home({"memberships_ending": EndingMemberships(count, date(2054, 10, 20))})
    line = text(html, "data-home-memberships-ending")
    assert line == f"Warning {words} See what to do"
    assert f'<a href="{topic_url("ministries", "ending")}">See what to do</a>' in html
    assert "ending" in load_topics()["ministries"].anchors
    assert 'class="home-alerts"' in html
    assert "data-home-memberships-ending" not in home({"memberships_ending": None})


def test_memberships_that_end_too_early_stand_with_the_warnings():
    """After what failed and what is gone, before what only informs."""
    html = home(
        {
            "failed_tasks": 1,
            "ministry_catalog": gone(1),
            "memberships_ending": EndingMemberships(2, date(2054, 10, 20)),
            "new_leaders": 2,
        }
    )
    order = ("failed-tasks", "missing-ministries", "memberships-ending", "new-leaders")
    places = [html.index(f"data-home-{name}") for name in order]
    assert places == sorted(places)


def gone(count, campaign_id="c"):
    """A Ministry catalog notice with ``count`` campaign Ministries missing."""
    names = ("Choir", "Greeters")[:count]
    return {
        "missing": [{"duid": 8, "name": name} for name in names],
        "refreshes": [],
        "campaign_id": campaign_id,
    }


@pytest.mark.parametrize(
    ("count", "words"),
    [
        (1, "1 campaign Ministry is no longer in ParishSoft."),
        (2, "2 campaign Ministries are no longer in ParishSoft."),
    ],
)
def test_gone_campaign_ministries_are_a_warning_that_leads_to_their_panel(count, words):
    """Counted in Needs attention (#3885), after what failed and before what
    waits for a decision, linking the panel on the same page."""
    html = home(
        {
            "ministry_catalog": gone(count),
            "failed_tasks": 1,
            "automation_pending": 1,
        }
    )
    marker = "data-home-missing-ministries"
    assert text(html, marker) == (
        f"Warning {words} See which campaign Ministries are no longer in ParishSoft"
    )
    assert f'<li class="notice notice-warning" {marker}>' in html
    assert (
        '<a href="#ministry-catalog">See which<span class="visually-hidden"> '
        "campaign Ministries are no longer in ParishSoft</span></a>"
    ) in html
    assert html.count('id="ministry-catalog"') == 1
    places = [
        html.index(name)
        for name in ("data-home-failed-tasks", marker, "data-home-automation")
    ]
    assert places == sorted(places)
    # The line alone is enough to draw the row.
    assert 'class="home-alerts"' in home({"ministry_catalog": gone(count)})


@pytest.mark.parametrize(
    ("notice", "panel"),
    [(None, False), (gone(0), True), (gone(1, campaign_id=None), True)],
    ids=["no-notice", "other-changes-only", "closed"],
)
def test_no_line_for_what_nobody_can_or_need_clear(notice, panel):
    """Other Ministry changes get no line, nor does a closed campaign, whose
    Ministries can no longer change: the panel alone says it (#3885)."""
    html = home({"ministry_catalog": notice})
    assert "data-home-missing-ministries" not in html
    assert "home-alerts" not in html
    assert ('id="ministry-catalog"' in html) is panel


@pytest.mark.parametrize("count", [1, 2])
def test_ministries_with_no_leader_are_the_strips_last_fact(count):
    """A Ministry may have no leader on purpose (#3801): the count is a fact of
    the campaign, its words linking Leaders by Ministry, and brings no Needs
    attention row. At zero it is left out."""
    html = home({"campaign": campaign(), "leaderless": count})
    strip = re.search(r'<dl class="facts home-facts">.*?</dl>', html, re.S)[0]
    fact = strip[strip.rindex("<div") :]
    assert fact.startswith("<div data-home-leaderless>")
    assert text(html, "data-home-leaderless") == f"Ministries with no leader {count}"
    assert (
        '<dt><a href="/admin/parish/ministries/?tab=by-ministry">'
        "Ministries with no leader</a></dt>"
    ) in fact
    assert "home-alerts" not in html
    assert "data-home-leaderless" not in home({"campaign": campaign(), "leaderless": 0})


def test_the_system_problems_count_agrees_with_its_words():
    """One problem, many problems; the line leads with its state word."""
    problems = [SimpleNamespace(kind="a"), SimpleNamespace(kind="b")]
    one = text(home({"health_problems": problems[:1]}), "data-home-health")
    assert one.startswith("Warning 1 system problem.")
    many = home({"health_problems": problems, "health_severity": "error"})
    assert text(many, "data-home-health").startswith("Error 2 system problems.")
    assert 'class="notice notice-danger" data-home-health' in many


@pytest.mark.parametrize(
    ("facts", "words"),
    [
        ({"days_left": 0}, "Time left Last day"),
        ({"days_left": 1}, "Time left 1 day"),
        ({"days_left": 2}, "Time left 2 days"),
        ({"opens_in": 1}, "Opens in 1 day"),
        ({"opens_in": 2}, "Opens in 2 days"),
    ],
)
def test_the_countdown_agrees_with_its_words(facts, words):
    """The campaign panel's countdown: a day, days, or the last day."""
    html = home({"campaign": campaign(), "campaign_facts": facts})
    assert text(html, "data-days-left") == words


EASTERN = ZoneInfo("America/New_York")


def ending(end, state="active"):
    """A campaign in ``state`` whose last day is ``end``, from two months before."""
    row = campaign(state)
    row.active_configuration.start_date = end - timedelta(days=60)
    row.active_configuration.end_date = end
    return row


# An ordinary end, one whose last week holds the autumn change (November 1,
# 2054) and one whose last week holds the spring change (March 14, 2055),
# and one that ends on the day of each change.
@pytest.mark.parametrize(
    "end",
    [
        date(2055, 2, 7),
        date(2054, 11, 3),
        date(2054, 11, 1),
        date(2055, 3, 17),
        date(2055, 3, 14),
    ],
)
def test_the_last_week_starts_and_ends_at_the_campaigns_midnight(end):
    """The line on extending the end date (#527) shows for seven calendar
    days, from midnight in the campaign's time zone to the close, whichever
    way the clocks change within them."""
    first = datetime.combine(end - timedelta(days=6), datetime.min.time(), EASTERN)
    close = datetime.combine(end + timedelta(days=1), datetime.min.time(), EASTERN)
    second = timedelta(seconds=1)
    row = ending(end)

    def until(moment):
        """The fact at ``moment``, read in UTC as the database clock is."""
        return campaign_facts(row, moment).get("extend_until")

    first, close = first.astimezone(UTC), close.astimezone(UTC)
    assert until(first - second) is None
    assert until(first) == until(close - second) == end
    # From the close on there is nothing, even while the close job is late.
    assert campaign_facts(row, close) == {}


@pytest.mark.parametrize("state", ["draft", "scheduled", "closed", "archived"])
def test_only_a_running_campaign_says_until_when_it_can_be_extended(state):
    """No line in any other state, whatever the date (#527)."""
    end = date(2055, 2, 7)
    now = datetime(2055, 2, 7, 12, tzinfo=UTC)
    assert "extend_until" not in campaign_facts(ending(end, state), now)


def test_the_last_week_line_names_the_close_and_links_campaign_settings():
    """The panel's line (#527): the day whose end is the close, that the close
    is final, and where to extend; without the fact nothing is drawn."""
    end = date(2055, 2, 7)
    facts = campaign_facts(ending(end), datetime(2055, 2, 5, 12, tzinfo=UTC))
    html = home({"campaign": ending(end), "campaign_facts": facts})
    assert text(html, "data-home-extend") == (
        "The campaign closes when February 7, 2055 ends and can't be reopened. "
        "Until then, you can extend it in Campaign settings ."
    )
    line = re.search(r"<p [^>]*data-home-extend>.*?</p>", html, re.S)[0]
    assert '<a href="/admin/campaign/settings/">Campaign settings</a>.' in line
    # Inside the campaign panel, after its facts.
    panel = re.search(r"<section [^>]*data-home-campaign>.*?</section>", html, re.S)[0]
    assert panel.index("</dl>") < panel.index("data-home-extend")
    earlier = home({"campaign": ending(end), "campaign_facts": {"days_left": 7}})
    assert "data-home-extend" not in earlier


def draft_home(moment, step=None, state="draft"):
    """Home at ``moment`` for a campaign of September 1 to October 31."""
    row = campaign(state)
    context = {
        "admin_chrome": {"admin": True, "go_live_step": step},
        "configuration": SimpleNamespace(mode="testing"),
        "suppress_admin_session_chrome": True,
        "dashboard": {
            "campaign": row,
            "campaign_facts": campaign_facts(row, moment),
        },
    }
    return render_to_string("stewardship/home.html", context)


@pytest.mark.parametrize(
    ("moment", "lead"),
    [
        # Midnight in New York is 4 AM in UTC.
        (datetime(2054, 8, 29, 3, 59, tzinfo=UTC), None),
        (datetime(2054, 8, 29, 4, tzinfo=UTC), "The campaign starts on"),
        (datetime(2054, 9, 1, 3, 59, tzinfo=UTC), "The campaign starts on"),
        (datetime(2054, 9, 1, 4, tzinfo=UTC), "The campaign was to start on"),
        (datetime(2054, 11, 1, 3, 59, tzinfo=UTC), "The campaign was to start on"),
        (datetime(2054, 11, 1, 4, tzinfo=UTC), None),
    ],
)
def test_a_draft_close_to_its_start_says_it_isnt_live(moment, lead):
    """From three days before the start until the end date, by the campaign's
    own days (#4019), Needs attention says what will not happen by itself."""
    html = draft_home(moment)
    if lead is None:
        assert "data-home-not-live" not in html
        return
    assert text(html, "data-home-not-live") == (
        f"Warning {lead} September 1, 2054. It isn't live yet, and no email "
        "goes to Families until it is. Go live"
    )
    assert 'aria-label="Needs attention"' in html
    assert "data-home-not-live" not in draft_home(moment, state="scheduled")


@pytest.mark.parametrize("state", go_live_banner.WORDS)
def test_while_going_live_home_asks_only_when_it_waits(state):
    """Waiting for Confirm Production reads differently from never started and
    links the step that waits; while the site works by itself there is no
    line before the start date, and one without a link from then on."""
    step = go_live_banner.step(state, admin=True)
    html = draft_home(datetime(2054, 8, 31, 12, tzinfo=UTC), step)
    assert ("data-home-not-live" in html) is step.waits
    if step.waits:
        assert text(html, "data-home-not-live") == (
            "Warning The campaign starts on September 1, 2054. Going live waits "
            "for you: no email goes to Families until you confirm Production. "
            f"{step.label}"
        )
        line = re.search(r"<li [^>]*data-home-not-live.*?</li>", html, re.S)[0]
        assert f'<a href="{step.url}">' in line
    # On the start date the campaign is late, whoever is at work (#4019).
    late = draft_home(datetime(2054, 9, 1, 12, tzinfo=UTC), step)
    if step.waits:
        assert "Going live waits for you: " in text(late, "data-home-not-live")
    else:
        assert text(late, "data-home-not-live") == (
            "Warning The campaign was to start on September 1, 2054. It isn't "
            "live yet, and no email goes to Families until it is."
        )


@pytest.mark.parametrize(
    ("state", "label"),
    [
        ("draft", "Next Family mailing, once live"),
        ("scheduled", "Next Family mailing"),
        ("active", "Next Family mailing"),
    ],
)
def test_a_drafts_next_mailing_waits_for_the_campaign(state, label):
    """Nothing goes to Families before the campaign is live (#3885)."""
    html = home({"campaign": campaign(state), "next_mail": {"due_at": NOW}})
    assert f"<dt>{label}</dt><dd><time " in html
    assert html.count("Next Family mailing") == 1


def test_a_late_drafts_invitation_goes_out_on_going_live():
    """The invitation's time has passed (#4455): no time is named, nor a
    reminder as what comes next."""
    row = {"kind": "initial", "due_at": NOW, "held": "go_live"}
    html = home({"campaign": campaign("draft"), "next_mail": row})
    assert text(html, "data-home-invitation-due") == (
        "Invitation goes out As soon as you go live"
    )
    assert "Next Family mailing" not in html


def test_until_the_first_emails_are_prepared_home_names_the_invitation():
    """Going live hasn't prepared its mail, or failed to (#4479): no reminder is
    next, and the page that shows it, with its Retry, is linked."""
    row = {"kind": "initial", "due_at": NOW, "held": "preparing"}
    html = home({"campaign": campaign(), "next_mail": row})
    assert text(html, "data-home-invitation-waits") == (
        "Invitation waits for Production activation"
    )
    assert '<a href="/admin/campaign/production/">Production activation</a>' in html
    assert "Family mailing" not in html


@pytest.mark.parametrize(
    ("state", "ends", "unsent"),
    [
        ("draft", timedelta(seconds=1), True),
        # A draft can't go live from the end of its last day on.
        ("draft", timedelta(0), False),
        ("scheduled", timedelta(days=1), False),
        ("active", timedelta(days=1), False),
        ("closed", timedelta(days=1), False),
    ],
)
def test_only_a_draft_that_can_go_live_has_sent_nothing(state, ends, unsent):
    """A live campaign's sends whose time has passed are never named again."""
    one = campaign(state)
    one.active_configuration.ends_at = NOW + ends
    assert unsent_draft(one, NOW) is unsent


@pytest.mark.parametrize(
    ("held", "label"),
    [
        ("ahead", "Next Family mailing, once mail is resumed"),
        ("overdue", "Overdue Family mailing, once mail is resumed"),
    ],
)
def test_a_paused_campaigns_next_mailing_waits_for_the_resume(held, label):
    """The planned time stands, but its label says what it waits for (#4146)."""
    row = {"due_at": NOW, "held": held}
    html = home({"campaign": campaign(), "next_mail": row})
    assert f"<dt>{label}</dt><dd><time " in html
    assert html.count("Family mailing") == 1


@pytest.mark.parametrize(
    ("paused", "state", "held"),
    [
        (True, "scheduled", True),
        (True, "active", True),
        # A Testing pause ends before going live; a closed campaign's held
        # Family emails are never sent.
        (True, "draft", False),
        (True, "closed", False),
        (False, "active", False),
    ],
)
def test_only_a_live_campaigns_pause_holds_the_next_mailing(paused, state, held):
    """``held_since`` is the pause's start exactly while Resume sends the mail."""
    one = SimpleNamespace(delivery_paused=paused, state=state, paused_at=NOW)
    assert held_since(one) == (NOW if held else None)


@pytest.mark.parametrize(
    ("held", "words"),
    [
        (None, "The invitation to Families is planned for {}."),
        (
            "ahead",
            "The invitation to Families is planned for {}. Mail is paused, so it "
            "goes out only once mail is resumed.",
        ),
        (
            "overdue",
            "The invitation to Families was planned for {}. Mail is paused, so it "
            "goes out only once mail is resumed.",
        ),
        (
            "preparing",
            "The invitation to Families was planned for {}. It goes out once this "
            "preparation is done.",
        ),
    ],
)
def test_the_planned_invitation_says_what_it_waits_for(held, words):
    """Production activation's line, in one paragraph in every case (#4146,
    #4479)."""
    html = render_to_string(
        "stewardship/planned-invitation.html", {"at": NOW, "held": held}
    )
    assert html.count("<p ") == 1
    line = re.sub(r"<[^>]+>", "", html).strip()
    assert line == words.format(re.search(r'datetime="([^"]+)"', html)[1])


@pytest.mark.parametrize(
    ("responded", "eligible", "share"),
    [(0, 0, "out of 0"), (1, 1, "out of 1 (100%)"), (0, 2, "out of 2 (0%)")],
)
def test_the_response_tiles_read_at_zero_and_one(responded, eligible, share):
    """The tiles' numbers and their explanations at the edges."""
    counts = {"eligible": eligible, "eligible_responded": responded}
    tiles = family_tiles(counts, recent=0)
    html = home(
        {
            "campaign": campaign(),
            "campaign_facts": {},
            "families": counts,
            "family_tiles": tiles,
        }
    )
    row = text(html, 'aria-label="Family participation"')
    assert f"Campaign Families {eligible}" in row
    assert f"Campaign Families responded {responded} {share}" in row
    assert "Families who submitted in the past 24 hours 0" in row


@pytest.mark.parametrize(
    ("state", "current"),
    [
        ("draft", "before"),
        ("scheduled", "before"),
        ("active", "during"),
        ("closed", "after"),
        ("archived", "after"),
        ("purging", None),
    ],
)
def test_getting_started_marks_the_campaigns_part(state, current):
    """The part of the year comes from the campaign's state alone."""
    card = home_steps.getting_started(campaign(state))
    assert card.current == current
    assert [key for key, _title, _summary in card.phases] == [
        "before",
        "during",
        "after",
    ]
    assert home_steps.getting_started(None).current is None


def getting_started(dashboard):
    """Home's Getting started panel for ``dashboard``, as drawn."""
    html = home(dashboard)
    return re.search(r"<section [^>]*data-getting-started.*?</section>", html, re.S)[0]


@pytest.mark.parametrize(
    ("state", "current", "title"),
    [
        ("draft", "before", "Before the campaign"),
        ("scheduled", "before", "Before the campaign"),
        ("active", "during", "During the campaign"),
        ("closed", "after", "After the campaign"),
        ("archived", "after", "After the campaign"),
    ],
)
def test_the_compact_card_shows_the_current_part(state, current, title):
    """Compact (#3028): the heading row marks the campaign's part, "You are
    here" in words, with All three parts, whose band (closed) lists the
    three, each with its line, the same part marked in words and with
    aria-current; then the guide link."""
    card = getting_started({"campaign": campaign(state), "campaign_facts": {}})
    header = re.search(
        r'<div class="panel-header">(.*?)</div>\s*<div class="panel-body"', card, re.S
    )[1]
    here = re.search(
        r'<p class="home-start-here" data-phase="(\w+)">(.*?)</p>', header, re.S
    )
    assert here[1] == current
    assert here[2].endswith(f"<strong>You are here: {title}</strong>")
    assert "#i-step-current" in here[2]
    more = re.search(
        r"<button [^>]*data-getting-started-more[^>]*>(.*?)</button>", header
    )
    assert more[1] == "All three parts"
    assert 'aria-expanded="false"' in more[0]
    assert 'aria-controls="getting-started-parts"' in more[0]
    assert header.index("home-start-here") < header.index("data-getting-started-guide")
    band = re.search(
        r'<div class="panel-body" id="getting-started-parts" hidden>(.*?)</div>',
        card,
        re.S,
    )
    assert re.findall(r'data-phase="(\w+)"', band[1]) == ["before", "during", "after"]
    for _key, _title, line in home_steps.PHASES:
        assert f"<p>{line}</p>" in band[1]
    assert card.count('aria-current="step"') == 1
    assert re.search(
        rf'<li aria-current="step" data-phase="{current}">\s*<h3>{title}'
        r'</h3> <span class="badge badge-info">.*?You are here</span>',
        band[1],
        re.S,
    )
    assert "data-getting-started-parts" not in card
    assert (
        '<a href="/admin/help/" data-getting-started-guide>'
        "Open the getting-started guide</a>" in header
    )


@pytest.mark.parametrize("dashboard", [{}, {"campaign": campaign("purging")}])
def test_with_no_certain_part_the_card_names_the_three(dashboard):
    """With no current campaign, or a state in no certain part, nothing is
    marked: the heading row names the three parts, with the guide link,
    and there is no All three parts."""
    dashboard = dashboard and dashboard | {"campaign_facts": {}}
    card = getting_started(dashboard)
    parts = re.search(r"<p [^>]*data-getting-started-parts>(.*?)</p>", card, re.S)
    assert parts[1] == "Before the campaign · During the campaign · After the campaign"
    assert "You are here" not in card and 'aria-current="step"' not in card
    assert "getting-started-parts" not in card.replace("data-getting-started-parts", "")
    assert "data-getting-started-more" not in card and "panel-body" not in card
    assert "data-getting-started-guide" in card
    assert home_steps.getting_started(None).guide == "/admin/help/"


@pytest.mark.parametrize(
    ("dashboard", "controls"),
    [
        ({}, "getting-started-now"),
        ({"campaign": campaign("active")}, "getting-started-now getting-started-parts"),
    ],
)
def test_the_card_can_be_hidden_per_browser(dashboard, controls):
    """Hide comes right after the heading, before what it hides, and
    controls the part and the band, shown as drawn; both labels are there
    for the stylesheet to swap, each naming the panel to a screen reader,
    and home-start-v1.js, straight after the panel, applies a remembered
    Hide before what follows is drawn (#3028)."""
    dashboard = dashboard and dashboard | {"campaign_facts": {}}
    html = home(dashboard)
    card = getting_started(dashboard)
    button = re.search(
        r"<button [^>]*data-getting-started-toggle[^>]*>(.*?)</button>", card, re.S
    )
    assert 'type="button"' in button[0] and 'aria-expanded="true"' in button[0]
    assert f'aria-controls="{controls}"' in button[0]
    # Each label names the panel to a screen reader: "Hide Getting started".
    hidden = '<span class="visually-hidden"> Getting started</span>'
    assert button[1] == (
        f'<span data-when="shown">Hide{hidden}</span>'
        f'<span data-when="hidden">Show{hidden}</span>'
    )
    assert '<div class="home-start-now" id="getting-started-now">' in card
    # The button comes right after the heading, before the part it hides
    # and the guide link (ui-conventions "Disclosures").
    row = re.search(r'<div class="home-start-row">(.*?)</div>\s*</div>', card, re.S)
    assert re.match(
        r'<h2 id="getting-started-heading">Getting started</h2>\s*<button ', row[1]
    )
    assert row[1].index("data-getting-started-toggle") < row[1].index(
        'id="getting-started-now"'
    )
    assert row[1].index('id="getting-started-now"') < row[1].index(
        "data-getting-started-guide"
    )
    assert (
        '</section><script src="/static/stewardship/home-start-v1.js"></script>' in html
    )


@pytest.mark.parametrize("count", [0, 1, 2])
def test_a_link_cards_count_reads_with_its_words(count):
    """A Next steps card: its stages, the count and its note, at 0, 1 and 2;
    the count alone where the name says what it counts (#3885); and the other
    mode's small link with its count (#1576)."""
    cards = [
        home_steps.Step("Census changes", "/c/", count=count, stage="To review"),
        home_steps.Step(
            "Ministry requests to enter by hand",
            "/m/",
            count=count,
        ),
        home_steps.Step(
            "Sent mail",
            "/s/",
            count=count,
            note="may not have arrived",
            other=home_steps.Other("/t/", count, "in Testing", "may not have arrived"),
        ),
    ]
    html = render_to_string(
        "stewardship/components/link-cards.html",
        {"cards": cards, "cards_labelledby": "h"},
    )
    names = [
        " ".join(re.sub(r"<[^>]+>", " ", link).split())
        for link in re.findall(r"<a [^>]*>(.*?)</a>", html, re.S)
    ]
    assert names == [
        f"Census changes To review {count}",
        f"Ministry requests to enter by hand {count}",
        f"Sent mail {count} may not have arrived",
        f"{count} in Testing may not have arrived",
    ]


@pytest.mark.parametrize("recent", [0, 1, 2])
def test_the_past_day_tile_reads_its_count(recent):
    """The Families who submitted in the past 24 hours tile at 0, 1 and 2."""
    counts = {"eligible": 3, "eligible_responded": 1}
    html = home(
        {
            "campaign": campaign(),
            "campaign_facts": {},
            "families": counts,
            "family_tiles": family_tiles(counts, recent=recent),
        }
    )
    row = text(html, 'aria-label="Family participation"')
    assert f"Families who submitted in the past 24 hours {recent}" in row


LOOKED = datetime(2054, 10, 1, 7, tzinfo=UTC)
INSTALLED = datetime(2054, 9, 20, 7, tzinfo=UTC)
LOOKED_TEXT, INSTALLED_TEXT = "2054-10-01T07:00:00+00:00", "2054-09-20T07:00:00+00:00"


SEE_UPDATES = '<a href="/admin/system/updates/">See Updates</a>'


def updates_home(*fields, choice=None, new=None, **named):
    """Home with ``update_status.Updates`` of these fields, the ``choice`` and the
    ``new`` version."""
    found = update_status.Updates(*fields, **named)
    said = {"update_choice": choice, "new_version": new}
    return home({"updates": found, "installed": "1.61.0"} | said)


@pytest.mark.parametrize(
    ("updates", "words"),
    [
        (
            ("known", None, LOOKED, INSTALLED, True),
            f"Last check for updates: {LOOKED_TEXT} Last update: {INSTALLED_TEXT}",
        ),
        (
            ("known", None, LOOKED),
            f"Last check for updates: {LOOKED_TEXT} Last update: none yet",
        ),
        (
            ("known", None, LOOKED, INSTALLED, False),
            f"Last check for updates: {LOOKED_TEXT} "
            f"Last update: {INSTALLED_TEXT} (not finished)",
        ),
        # Checks turned off (*Proposed, #3641*): that time is no check's.
        (
            ("known", None, LOOKED, INSTALLED, True, None, (), LOOKED, None),
            f"Checks for updates: turned off (as of {LOOKED_TEXT} ) See Updates "
            f"Last update: {INSTALLED_TEXT}",
        ),
        (("missing",), "Updates: automatic updates are not set up"),
        (("unreadable",), "Updates: the updater’s last report cannot be used"),
        (
            ("newer", "2.0.0"),
            "Updates: the updater on the server is newer than this site "
            "(version 2.0.0), so its report cannot be shown here",
        ),
        (
            ("newer",),
            "Updates: the updater on the server is newer than this site, "
            "so its report cannot be shown here",
        ),
    ],
)
def test_the_updates_line_says_each_state(updates, words):
    """One quiet line, after everything else on Home, and no notice (#3553)."""
    html = updates_home(*updates)
    assert text(html, "data-home-updates") == f"Installed version: 1.61.0 {words}"
    assert html.count("data-home-updates") == 1
    assert html.index("data-home-updates") > html.index("no current campaign")
    assert "home-alerts" not in html


@pytest.mark.parametrize(
    ("version", "name"), [("1.62.0", "version 1.62.0"), (None, "a newer version")]
)
def test_a_rollback_is_a_quiet_fact_of_the_updates_line(version, name):
    """#3835: a person went back on purpose, so nothing needs attention."""
    back = update_status.RolledBack(LOOKED, version)
    html = updates_home("known", None, LOOKED, INSTALLED, True, rolled_back=back)
    assert text(html, "data-home-updates").endswith(
        f"Rolled back: from {name} (recorded {LOOKED_TEXT} )"
    )
    assert "home-alerts" not in html


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("held", "on hold for the campaign"),
        ("reporting", "turned off"),
    ],
)
def test_updates_on_hold_or_not_installed_are_a_quiet_fact(kind, words):
    """#3214: somebody chose it, so nothing needs attention."""
    html = updates_home("known", None, LOOKED, choice=Choice(kind, INSTALLED))
    assert text(html, "data-home-updates") == (
        f"Installed version: 1.61.0 Last check for updates: {LOOKED_TEXT} Last "
        f"update: none yet Installing updates: {words} (as of {INSTALLED_TEXT} ) "
        "See Updates"
    )
    assert html.count(SEE_UPDATES) == 1
    assert "home-alerts" not in html


def test_updates_that_wait_for_off_site_copies_link_their_page():
    """#4014: what an Administrator can set up, in the same place."""
    html = updates_home("known", None, LOOKED, choice=Choice("offsite", LOOKED))
    assert text(html, "data-home-updates").endswith(
        "Installing updates: waiting until off-site backup copies are set up. "
        "Set up off-site backups"
    )
    row = html[html.index("data-home-update-choice") :]
    assert SEE_UPDATES not in html
    assert 'href="/admin/system/integrations/backup/"' in row
    assert "home-alerts" not in html


def test_a_server_that_waits_for_off_site_copies_says_first_what_to_do():
    """#4014: the Administrator's own step, before any call to the IT person."""
    trouble = update_status.Trouble("stopped", LOOKED)
    choice = Choice("offsite", LOOKED)
    html = updates_home("known", None, LOOKED, trouble=trouble, choice=choice)
    assert text(html, "data-home-update-trouble") == (
        "Warning The server could not install updates when it last looked ( "
        f"{LOOKED_TEXT} ). It installs none until off-site backup copies are set "
        "up. Set up off-site backups . If this is still here the day after that, "
        "ask your IT person to look at the updater on the server."
    )
    assert html.count('href="/admin/system/integrations/backup/"') == 2


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("ready", f"1.62.0 is ready to install (found {INSTALLED_TEXT} )"),
        ("found", f"1.62.0 (found {INSTALLED_TEXT} )"),
        ("young", f"1.62.0 is not installed before {INSTALLED_TEXT}"),
    ],
)
def test_the_version_that_waits_is_a_quiet_fact(kind, words):
    """#3214, P-21: named after what keeps it from going in, and no notice."""
    new = NewVersion(kind, "1.62.0", INSTALLED)
    choice = None if kind == "young" else Choice("reporting", LOOKED)
    html = updates_home("known", None, LOOKED, choice=choice, new=new)
    assert text(html, "data-home-updates").endswith(f" New version: {words}")
    assert "home-alerts" not in html
    assert "New version" not in updates_home("known", None, LOOKED, choice=choice)


def test_checks_turned_off_are_said_once():
    """Their own words say it, and no second fact about installing."""
    choice = Choice("off", LOOKED)
    html = updates_home("known", None, LOOKED, allowed=None, choice=choice)
    assert "Checks for updates: turned off" in text(html, "data-home-updates")
    assert "Installing updates" not in html


PROMISES = ("tries again", "newer one", "newer version")


@pytest.mark.parametrize("kind", ["failed", "stopped", "put_off", "unanswered"])
def test_no_trouble_promises_an_update_that_somebody_stopped(kind):
    """The updates line says that none is installed (#3214)."""
    trouble = update_status.Trouble(kind, LOOKED, "1.62.0")
    report = ("known", None, LOOKED, INSTALLED, True, trouble)
    said = text(updates_home(*report), "data-home-update-trouble")
    assert any(promise in said for promise in PROMISES)
    for chosen in ("off", "reporting", "held", "offsite"):
        html = updates_home(*report, choice=Choice(chosen, LOOKED))
        said = text(html, "data-home-update-trouble")
        assert "ask your IT person" in said or "Ask your IT person" in said
        assert not any(promise in said for promise in PROMISES)


@pytest.mark.parametrize(
    ("trouble", "level", "words"),
    [
        (
            ("held",),
            "danger",
            "Error An update did not finish. Nothing more is updated until a person "
            "settles it: ask your IT person to look at the updater on the server.",
        ),
        (
            ("failed", LOOKED, "1.62.0", "start background"),
            "warning",
            f"Warning The update to version 1.62.0 failed ( {LOOKED_TEXT} ). It "
            "stopped at the step “start background”. This site runs version 1.61.0. "
            "The failed update is not tried again by itself, only a newer one; to "
            "try it again, ask your IT person.",
        ),
        (
            ("failed", LOOKED),
            "warning",
            f"Warning The update to a newer version failed ( {LOOKED_TEXT} ). This "
            "site runs version 1.61.0. The failed update is not tried again by "
            "itself, only a newer one; to try it again, ask your IT person.",
        ),
        (
            ("stale", LOOKED, None, None, True),
            "warning",
            "Warning No check for updates has worked for three days or more (the "
            f"last one that worked was {LOOKED_TEXT} ), so newer versions are not "
            "installed. Ask your IT person to look at the updater on the server.",
        ),
        # None has worked: the time is when the file was first written, or
        # the last check, whose result Home does not know.
        (
            ("stale", LOOKED),
            "warning",
            "Warning No check for updates has worked for three days or more (none "
            f"has worked since {LOOKED_TEXT} ), so newer versions are not "
            "installed. Ask your IT person to look at the updater on the server.",
        ),
        (
            ("stopped", LOOKED),
            "warning",
            "Warning The server could not install updates when it last looked "
            f"( {LOOKED_TEXT} ). It tries again by itself. If this lasts more "
            "than a day, or you were sent an alert about it, ask your IT person to "
            "look at the updater on the server.",
        ),
        # A stuck update (#3628), once it has lasted as its alert waits.
        (
            ("put_off",),
            "warning",
            "Warning Updates have been put off on three or more nights because "
            "the site was busy when the server tried. The site keeps working with "
            "the version it has, and the server tries again at its next update "
            "time. If this goes on, ask your IT person to look at what keeps the "
            "site busy at night.",
        ),
        (
            ("unanswered", LOOKED),
            "warning",
            f"Warning Since {LOOKED_TEXT} , the server has not been able to tell "
            "whether the site is busy, so it has not installed updates. It tries "
            "again by itself. Ask your IT person to look at the updater on the "
            "server.",
        ),
        (
            ("unreadable",),
            "warning",
            "Warning The updater’s last report cannot be used, so Home cannot tell "
            "whether updates still work. If this is still here tomorrow, ask your "
            "IT person to look at the updater on the server.",
        ),
    ],
)
def test_update_trouble_is_one_needs_attention_line(trouble, level, words):
    """What went wrong and what to do (HT-R-032), beside the quiet line."""
    found = update_status.Trouble(*trouble)
    html = updates_home("known", None, LOOKED, INSTALLED, True, found)
    assert text(html, "data-home-update-trouble") == words
    # Only for the settings (test_update_settings_fault.py): the page sends any
    # other trouble back to Home.
    assert SEE_UPDATES not in html
    assert f'<li class="notice notice-{level}" data-home-update-trouble' in html
    assert html.count('class="home-alerts"') == 1
    assert html.count("data-home-updates") == 1


@pytest.mark.parametrize(
    ("kind", "words", "action"),
    [
        ("unselected", "switching to it did not finish", "Finish switching"),
        ("abandoned", "a key change did not finish", "See what to do"),
    ],
)
def test_home_says_what_an_unfinished_key_change_stops(kind, words, action):
    """One given up on is not offered Finish switching (#3795)."""
    key = {
        "target": "google_workspace",
        "label": "Google Workspace mail",
        "stopped": "email is held and not sent",
        "kind": kind,
    }
    html = home({"unfinished_keys": [key]})
    danger = r'<li class="notice notice-danger" role="alert">.*?</li>'
    (line,) = re.findall(danger, html, re.S)
    assert words in line and "so email is held and not sent." in line
    assert f">{action}<" in line
    assert ("Finish switching" in line) == (kind == "unselected")


def test_home_without_an_updates_answer_says_nothing_about_them():
    """A person who may not see it is given none (admin_dashboard.observe)."""
    html = home({})
    assert "data-home-update" not in html and "Installed version" not in html


def test_with_no_campaign_home_says_who_to_ask():
    """With no current campaign and none to create, Home says what a new one
    needs and who to ask (#3424)."""
    html = render_to_string(
        "stewardship/home.html",
        {
            "admin_chrome": {"admin": True},
            "suppress_admin_session_chrome": True,
            "dashboard": {},
        },
    )
    assert (
        "<p>There is no current campaign. A new campaign needs a new "
        "installation: ask your IT person.</p>"
    ) in html
    assert html.count("There is no current campaign") == 1
