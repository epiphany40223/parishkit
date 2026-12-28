"""When a ParishSoft refresh lost so many Families that it is told (#4052).

The rule itself (``source.families_lost.families_lost``), refresh by refresh, and
the words it is told with. The manifests it reads, the incident and its alert are
in ``database/test_families_lost_postgresql.py``.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import system_health
from parishkit.stewardship.jobs.operational_content import (
    INSTRUCTIONS,
    RESOLVED_INSTRUCTIONS,
    IncidentKind,
)
from parishkit.stewardship.source.families_lost import (
    DAYS,
    FamiliesLost,
    Reading,
    families_lost,
)
from parishkit.stewardship.source.refreshing import TREND_DAYS

NOW = datetime(2054, 10, 20, 12, tzinfo=UTC)


def ago(days):
    """The instant ``days`` before now."""
    return NOW - timedelta(days=days)


def look(*nights, later=0):
    """The loss after nightly refreshes with these counts, oldest first.

    The last was a minute ago, ``later`` days before the look.
    """
    readings = [
        Reading(ago(index) - timedelta(minutes=1), count)
        for index, count in enumerate(reversed(nights))
    ]
    return families_lost(readings, NOW + timedelta(days=later))


@pytest.mark.parametrize(
    "before,after,told",
    [
        (1500, 1425, False),  # exactly 5 percent
        (1500, 1424, True),
        (100, 91, False),  # 9 percent, but 9 Families
        (100, 90, True),
        (10, 0, True),
        (1500, 1500, False),
        (1424, 1500, False),
    ],
)
def test_more_than_five_percent_and_at_least_ten_families(before, after, told):
    """Both limits, at their edges."""
    lost = look(before, after)
    assert (lost is not None) is told
    if told:
        assert (lost.before, lost.after, lost.fewer) == (before, after, before - after)
        assert lost.since == NOW - timedelta(minutes=1)


def test_a_first_refresh_and_none_at_all_lose_nothing():
    """There is nothing to compare with."""
    assert look() is None
    assert look(1500) is None


def test_small_losses_night_after_night_add_up():
    """Four percent a night is told on the second night, since that night."""
    assert look(1500, 1440) is None
    lost = look(1500, 1440, 1383)
    assert lost == FamiliesLost(1500, 1383, NOW - timedelta(minutes=1))
    lost = look(1500, 1440, 1383, 1328)
    assert lost == FamiliesLost(1500, 1328, ago(1) - timedelta(minutes=1))


@pytest.mark.parametrize(
    "before,after,lasts",
    [
        (1500, 1426, True),  # one is back
        (1500, 1462, True),
        (1500, 1463, False),  # 2.5 percent is still missing
        (1500, 1500, False),
        (100, 95, True),
        (100, 96, False),
    ],
)
def test_a_loss_that_was_told_lasts_until_half_a_limit(before, after, lasts):
    """A count that moves about the limit neither ends it nor starts it again."""
    minute = timedelta(minutes=1)
    readings = [Reading(NOW - minute, after), Reading(ago(1), before)]
    assert families_lost(readings, NOW) is None
    assert (families_lost(readings, NOW, still=True) is not None) is lasts


@pytest.mark.parametrize("nights_after", [0, 1, 3])
def test_it_ends_a_week_after_the_refresh_that_lost_them(nights_after):
    """Whether or not later refreshes found the same."""
    counts = [1500, *[1300] * (nights_after + 1)]
    left = DAYS - nights_after
    assert look(*counts, later=left - 0.01) is not None
    assert look(*counts, later=left + 0.01) is None


def test_a_refresh_after_a_long_pause_is_compared_with_the_one_before_it():
    """However old that is."""
    readings = [Reading(ago(0), 1300), Reading(ago(40), 1500), Reading(ago(41), 1900)]
    assert families_lost(readings, NOW) == FamiliesLost(1500, 1300, ago(0))


def test_the_week_is_the_25_percent_checks_week():
    """One idea of "lately" for both."""
    assert DAYS == TREND_DAYS


def sentence(lost):
    """The page's sentence as plain words."""
    html = render_to_string("stewardship/families-lost.html", {"lost": lost})
    return " ".join(html.split())


def test_the_sentence_has_both_counts_the_time_and_what_to_do():
    """And nothing that names a Family."""
    text = sentence(FamiliesLost(1500, 1380, NOW))
    assert text.startswith(
        "After a ParishSoft refresh, the campaign has 120 fewer Families (since <time"
    )
    assert (
        ": 1,380 now, 1,500 before. Those that are gone get no email and can't sign in."
    ) in text
    assert (
        "Look in ParishSoft. If they are missing by mistake, put them back, then "
        "choose Refresh now on Refresh from ParishSoft."
    ) in text


def test_the_sentence_and_the_alert_say_the_same():
    """What to do is the same in both, and both say that it may be right."""
    page = sentence(FamiliesLost(1500, 1380, NOW))
    alert = INSTRUCTIONS[IncidentKind.FAMILIES_LOST]
    for words in (
        "Look in ParishSoft. If they are missing by mistake, put them back, then "
        "choose Refresh now on Refresh from ParishSoft. Otherwise they return only "
        "with the next scheduled refresh. If this is right, there is nothing to do",
    ):
        assert words in page and words in alert
    # The end proves nothing, so System logs never says "Recovered".
    assert IncidentKind.FAMILIES_LOST in RESOLVED_INSTRUCTIONS


def test_system_health_reads_the_counts_only_while_the_incident_is_open(monkeypatch):
    """A healthy page asks nothing more."""
    asked = []
    monkeypatch.setattr(
        "parishkit.stewardship.source.families_lost.current_loss",
        lambda now: asked.append(now),
    )
    assert system_health._families_lost({"source_stale": NOW}, NOW) is None
    assert asked == []
    system_health._families_lost({"families_lost": NOW}, NOW)
    assert asked == [NOW]


def test_only_the_new_kind_is_a_warning_that_is_told():
    """Its name in each trigger of the installed file, and in both checks."""
    text = (
        Path(system_health.__file__).parent / "schema/operational_incidents.sql"
    ).read_text(encoding="utf-8")
    assert "NEW.level='CRITICAL' OR NEW.kind='families_lost'" in text
    (shape,) = (line for line in text.splitlines() if '"ops_incident_shape"' in line)
    assert shape.count("'families_lost'") == 2
