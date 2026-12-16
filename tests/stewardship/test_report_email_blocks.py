"""A row of the report email editor's Blocks list (#3279, UI-R-019), drawn
alone: what it posts and which rows can move. What the page does with it is
tests/stewardship/browser/test_report_email_blocks.py's."""

import re

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.reports.report_blocks import REGISTRY
from parishkit.stewardship.reports.report_email_editor import CHART_LABELS
from parishkit.stewardship.reports.report_email_editor_views import _block_row

# Besides its ``block`` key, only these rows post anything: their options.
OPTIONS = {"day_by_day": {"days_shown"}, "participation_charts": {"charts"}}


def row(key):
    """Block ``key``'s row as the page draws it."""
    campaign = {"modules": ["financial"]}
    block = _block_row(key, list(CHART_LABELS), campaign)
    return render_to_string(
        "stewardship/report-email-block.html", {"block": block, "form": {}}
    )


@pytest.mark.parametrize("key", list(REGISTRY))
def test_a_row_posts_its_block_and_options_alone(key):
    """The Position menu has no name, so the posted fields, which the command
    line reads too, are as they were: the rows' order is the order."""
    assert set(re.findall(r'\sname="([^"]*)"', row(key))) == {"block"} | OPTIONS.get(
        key, set()
    )


def test_only_a_block_that_stays_last_cannot_move():
    """Every block has a Position menu and a handle but the one after the
    dashboard button, which is marked for the shared drag's limit."""
    for key in REGISTRY:
        html = row(key)
        last = key == "compared_with_past_campaigns"
        assert ("data-reorder-last" in html) is last, key
        assert ("data-block-position" in html) is not last, key
        assert ("data-reorder-handle" in html) is not last, key
        assert ("Always last" in html) is last, key
