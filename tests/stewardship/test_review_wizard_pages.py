"""Review one at a time's start page by role, and its pages' headings (#2397).

Rendered from the browser fixtures' contexts (``review_wizard_components``)
with no database: a Ministry leader's start page has no stream line and
the Sort under Advanced; Staff keep the stream line and the Sort below the
filters; the review-one-at-a-time topic, a section for each, is its help
(#3196, batch 1) (review pipeline spec, "Wizard flow" and "Wizard
filters and sort"). A run page's heading names the subject it
decides: the Family on a Family page, the Member on a Member page with
the Family on the smaller line under it ("Wizard pages").
"""

import re
from datetime import UTC, datetime, timedelta

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.reports.review_wizard_views import page_url
from parishkit.stewardship.web import review_live

from .browser.review_wizard_components import (
    CONTEXTS,
    LEADER,
    MINISTRY_JOIN,
    RUN,
    STAFF,
    ministry_context,
    page_context,
    start_context,
)
from .browser.review_work_components import chrome

NOW = datetime(2054, 10, 1, 12, tzinfo=UTC)
# The chrome's session times, as the browser fixtures give them.
ADMIN = {
    "admin": True,
    "server_now": NOW,
    "idle_deadline": NOW + timedelta(hours=1),
    "absolute_deadline": NOW + timedelta(hours=12),
}
# The Sort control's wrapper, with its attributes.
SORT = re.compile(
    r'<div class="field"([^>]*)><label class="label" for="review-sort">Sort</label>'
)


def start_page(reader, only=None):
    """The start page ``reader`` sees, offered ``only`` that stream or all."""
    configuration, admin_chrome = chrome(ADMIN, reader, {})
    return render_to_string(
        "stewardship/review-wizard-start.html",
        {
            "csrf_token": "a" * 64,
            "admin_chrome": admin_chrome,
            "principal": reader,
            "configuration": configuration,
        }
        | start_context(reader, only=only),
    )


def run_page(position, /, **values):
    """Page ``position`` of the fixtures' run (1: Family, 2: Member, 3: New
    Member), as Staff see it, with ``values`` over its context."""
    configuration, admin_chrome = chrome(ADMIN, STAFF, {})
    return render_to_string(
        "stewardship/review-wizard-page.html",
        {
            "csrf_token": "a" * 64,
            "admin_chrome": admin_chrome,
            "principal": STAFF,
            "configuration": configuration,
        }
        | page_context(position)
        | values,
    )


def header(page):
    """The page's heading and the line under it, as markup."""
    heading = re.search(r"<h1 [^>]*data-review-heading>(.*?)</h1>", page, re.S)[1]
    return heading, re.search(r"data-review-family>(.*?)</p>", page, re.S)[1]


def text(markup):
    """Markup's text, tags removed."""
    return re.sub(r"<[^>]+>", "", markup)


def test_a_leaders_start_page_has_no_stream_line_and_sorts_under_advanced():
    """A leader reviews one stream: the stream is posted, never named, and
    the Sort shows only while Advanced is chosen."""
    page = start_page(LEADER, only="ministry")
    assert '<input type="hidden" name="stream" value="ministry">' in page
    assert "Stream:" not in page
    assert SORT.search(page)[1] == ' data-show-when="mode=advanced"'


def test_staff_keep_the_stream_line_and_the_sort_below_the_filters():
    """Staff offered one stream still see it named; the Sort is shown in
    Basic and Advanced alike."""
    page = start_page(STAFF, only="ministry")
    assert "<p>Stream: Ministry requests</p>" in page
    assert SORT.search(page)[1] == ""
    # Several streams: the radio group, no stream line, the same Sort.
    page = start_page(STAFF)
    assert 'id="review-stream-census"' in page and "Stream:" not in page
    assert SORT.search(page)[1] == ""


def test_limitations_filters_follow_the_campaign(monkeypatch):
    """Advanced's Show for Limitations is the table's own: without Ministries
    it has no "Cannot participate in Ministries" (#3895)."""
    choice = '<option value="cannot_serve">'
    assert choice in start_page(STAFF, only="limitations")
    monkeypatch.setitem(CONTEXTS["limitations"], "no_ministries", True)
    page = start_page(STAFF, only="limitations")
    assert choice not in page and '<option value="cannot_attend">' in page


def test_a_family_page_is_headed_by_the_family():
    """A Family page's heading is the Family line; the line under it is
    drawn empty. (The fixtures have no signed-in request, so the Family
    name is plain text; the PostgreSQL tests check its hub link.)"""
    heading, second = header(run_page(1))
    assert text(heading) == "Family: Squyres, Jeff and Tracy (DUID 4123, envelope 312)"
    assert second == ""


def test_a_member_page_is_headed_by_the_member_then_the_family():
    """A Member page's heading is the Member (their name opening the hub's
    tab for Staff); the Family follows on the smaller line under it."""
    heading, second = header(run_page(2))
    assert text(heading) == "Member: Squyres, Jeff (DUID 77001)"
    assert '<a href="/admin/reports/families/' in heading and "?tab=member-2" in heading
    assert text(second) == "Family: Squyres, Jeff and Tracy (DUID 4123)"
    # A New Member: the hub's badge in the heading, and no DUID yet.
    heading, second = header(run_page(3))
    assert text(heading) == "Member: Squyres, Jeff New Member"
    assert '<span class="status-badge">New Member</span>' in heading
    assert text(second) == "Family: Squyres, Jeff and Tracy (DUID 4123)"


def test_a_member_page_without_the_hub_names_the_member_in_plain_text():
    """Without the hub (a Ministry leader's page), the Member's name is not
    a link."""
    heading, second = header(run_page(2, member_url=None))
    assert "<a " not in heading
    assert text(heading) == "Member: Squyres, Jeff (DUID 77001)"
    assert text(second).startswith("Family: ")


def test_a_subject_no_longer_listed_names_no_one():
    """A page whose subject is no longer listed names neither line; the
    heading's words sit on the name's row (#3422)."""
    heading, second = header(run_page(2, listed=False, heading=None))
    assert heading == '<span class="review-wizard-name">No longer listed</span>'
    assert second == ""


def test_the_start_and_wizard_pages_name_their_help_section():
    """The hooks H4's section links will read (#2756; help topic
    review-one-at-a-time): the start panel, by reader, and a wizard page.
    Only the help panel carries data-help-topic, as the shared panel's
    contract asks (#3196)."""
    hook = 'data-help-section="{}"'
    assert hook.format("leader-start") in start_page(LEADER, only="ministry")
    assert hook.format("start") in start_page(STAFF)
    assert hook.format("pages") in run_page(1)


def drawn(page):
    """The items a page drew for its check, as ``{key: token}``."""
    return dict(re.findall(r'data-live-item="([^"]+)" data-live-token="([^"]+)"', page))


@pytest.mark.parametrize("position", [1, 2, 3])
def test_a_pages_section_is_checked_while_it_is_open(position):
    """The section is a whole review region at the page's own address, and
    each of its items (a New Member's addition line too) is drawn with its
    key and token, which follow a colleague's decision (#3803)."""
    page = run_page(position)
    address = page_url(RUN, position)
    assert f'data-live-items="{address}" data-live-whole data-review-section' in page
    assert "data-review-page data-live-hold" in page
    items = drawn(page)
    changes = page_context(position)["section"].dialogs[0].rows
    assert set(items) == {review_live.item_key(row["id"]) for row in changes}
    assert review_live.changed_count(run_page(position), items) == 0
    decided = run_page(position, **page_context(position, decision="approved"))
    assert review_live.changed_count(decided, items) == 1


def test_contact_details_are_redrawn_with_their_requests():
    """A Ministry page's Contact details are part of its first request's
    row, so both show the same when either changes (#3803)."""
    page = run_page(2, **ministry_context(None))
    key = review_live.item_key(MINISTRY_JOIN)
    section = re.search(r'<section id="review-ministry-contact"[^>]*>', page)[0]
    assert f'data-live-part="{key}"' in section
    assert key in drawn(page)


def test_a_page_with_nothing_listed_checks_nothing():
    """A subject no longer listed draws no item, so its page sends none."""
    assert drawn(run_page(2, listed=False, heading=None)) == {}
