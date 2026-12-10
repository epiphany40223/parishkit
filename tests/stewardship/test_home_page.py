"""Home on the converted base (#2757, step A4 of #2420), without a database.

Every count on Home reads with its words in the singular, the plural and,
where a zero is shown, at zero (admin-portal spec, "Home page"); the
Getting started card marks the campaign's part of the year and links the
help centre's guide only while the build has one.
"""

import re
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import home_steps
from parishkit.stewardship.accounts.admin_dashboard import family_tiles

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


def test_the_card_marks_one_part_in_words_and_links_no_guide_yet():
    """ "You are here" in words beside the current part, aria-current on it,
    and no guide link while this build has no help centre (#2614)."""
    html = home({"campaign": campaign("active"), "campaign_facts": {}})
    card = re.search(r"<section [^>]*data-getting-started.*?</section>", html, re.S)[0]
    assert card.count('aria-current="step"') == 1
    assert re.search(
        r'<li aria-current="step" data-phase="during">\s*<h3>During the campaign'
        r'</h3> <span class="badge badge-info">.*?You are here</span>',
        card,
        re.S,
    )
    assert "data-getting-started-guide" not in card
    none = home({})
    assert "data-getting-started" in none and 'aria-current="step"' not in none


def test_the_card_links_the_guide_once_the_help_centre_exists(monkeypatch):
    """When the help centre's URL name resolves, the card links it."""
    real = home_steps.reverse

    def reverse(name, *args, **kwargs):
        """The help centre's address, as #2614 names it; others as before."""
        return "/admin/help/" if name == "admin:help" else real(name, *args, **kwargs)

    monkeypatch.setattr(home_steps, "reverse", reverse)
    assert home_steps.getting_started(None).guide == "/admin/help/"
    html = home({"campaign": campaign("closed"), "campaign_facts": {}})
    assert (
        '<a href="/admin/help/" data-getting-started-guide>'
        "Open the getting-started guide</a>" in html
    )


@pytest.mark.parametrize("count", [0, 1, 2])
def test_a_link_cards_count_reads_with_its_words(count):
    """A Next steps card: its stages, the count and its note, at 0, 1 and 2,
    and the other mode's small link with its count (#1576)."""
    cards = [
        home_steps.Step("Census changes", "/c/", count=count, stage="To review"),
        home_steps.Step(
            "Ministry requests to enter by hand",
            "/m/",
            count=count,
            note="to enter by hand",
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
        f"Census changes To review: {count}",
        f"Ministry requests to enter by hand {count} to enter by hand",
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
