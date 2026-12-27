"""The page-wide going-live notice's words, links and look (#4019)."""

import re

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts import go_live_banner
from parishkit.stewardship.accounts.go_live_views import PROBLEMS

# Each state's step to open, or None while the site works by itself.
LINKS = {
    "running": None,
    "stopping": None,
    "ready": "go_live_confirm",
    "again": "go_live_prepare",
    "failed": "go_live_prepare",
    "closed": "go_live_prepare",
    "sample": "go_live_prepare",
}


def drawn(step):
    """The notice's markup for ``step``."""
    return render_to_string("stewardship/go-live-banner.html", {"step": step})


@pytest.mark.parametrize("state", LINKS)
def test_the_notice_asks_an_administrator_only_while_it_waits(state):
    """A state that waits for a person is a warning with one link to its step;
    one in which the site works by itself is information with none."""
    step = go_live_banner.step(state, admin=True)
    name = LINKS[state]
    assert step.waits is (name is not None)
    assert step.url == (reverse(f"admin:{name}") if name else None)
    html = drawn(step)
    assert ("notice-warning" in html, "notice-info" in html) == (
        step.waits,
        not step.waits,
    )
    assert re.findall(r'<a [^>]*href="([^"]+)"', html) == (
        [step.url] if step.url else []
    )
    assert str(step.title) in html.replace("&#x27;", "'")
    assert "role=" not in html


@pytest.mark.parametrize("state", LINKS)
def test_staff_and_leaders_read_what_it_means_for_them(state):
    """They can't act on it, so they get no link and nothing to confirm."""
    step = go_live_banner.step(state, admin=False)
    assert (step.url, step.label) == (None, None)
    assert step.line == "The Family form can't be tried meanwhile."
    assert "you" not in f"{step.title} {step.line}".split()
    assert ("an Administrator" in step.title) is step.waits


def test_a_sample_that_no_longer_counts_is_said_in_confirms_own_words():
    """The notice's title and line are parts of Confirm Production's problem, so
    there is no second wording (#4039); every state has a case above."""
    assert set(LINKS) == set(go_live_banner.WORDS)
    problem = str(PROBLEMS["go_live_settings_changed"])
    title, line, _ = go_live_banner.WORDS["sample"]
    assert str(title).replace("The sample", "the sample") in problem
    assert str(line) in problem


def test_a_go_live_that_is_over_keeps_the_notices_place():
    """A step watched to its end says so in the same place, with no link."""
    html = drawn(None)
    assert "This go-live is no longer in progress." in html
    assert "notice-info" in html and "<a " not in html
