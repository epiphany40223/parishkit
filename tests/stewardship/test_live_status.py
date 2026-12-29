"""Status pages mark a live region pending exactly while their work can change.

live-status-v1.js keeps polling only while the region carries
data-live-pending, so each page's running, finished and failed states are
checked here at the template boundary: running shows the worded indicator and
stays pending; success and failure stop polling and say so plainly.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.campaign_family_test_views import under_way

REQUEST = UUID(int=164)
SCRIPT = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/static/stewardship/live-status-v1.js"
)


def region(html, name):
    """Return the opening tag of the named live region."""
    match = re.search(rf'<[^>]*data-live-status="{name}"[^>]*>', html)
    assert match, f"no live region {name!r}"
    return match.group(0)


def pending(html, name):
    """True when the page asks the script to keep following its work."""
    return "data-live-pending" in region(html, name)


@pytest.mark.parametrize(
    ("state", "live", "text"),
    [
        ("staged", True, "Applying your change"),
        ("validating", True, "Applying your change"),
        ("applied", False, "Applied: your change is saved"),
        ("failed", False, "Not applied"),
        ("cancelled", False, "Not applied"),
    ],
)
def test_configuration_request_follows_until_applied_or_refused(state, live, text):
    """Running shows the indicator; both outcomes stop polling."""
    receipt = SimpleNamespace(state=state, request_id=REQUEST)
    html = render_to_string(
        "stewardship/configuration-request.html", {"receipt": receipt}
    )
    assert pending(html, "configuration") is live
    assert text in html
    assert ("live-running" in html) is live
    assert "live-status-v1.js" in html
    assert "status-refresh-v1.js" not in html


@pytest.mark.parametrize(
    ("kind", "is_pending", "text"),
    [
        ("pending", True, "Installing the new key"),
        ("updated", False, "Key updated."),
        ("failed", False, "The previous key is still in use."),
    ],
)
def test_a_key_change_is_followed_and_redrawn_in_place(kind, is_pending, text):
    """An integration's status line follows its key change while it runs;
    once it finishes, its one follow-up redraws the status line and the
    settings editor in place, quietly, never loading the page (#1568)."""
    summary = SimpleNamespace(
        kind=kind,
        message="Key updated." if kind == "updated" else "Checking…",
        at=datetime(2026, 10, 18, tzinfo=UTC),
        request_id=REQUEST,
    )
    html = render_to_string(
        "stewardship/integration-status.html",
        {
            "target": "parishsoft",
            "summary": summary,
            "pending": is_pending,
            "follow_url": "/admin/system/integrations/parishsoft/",
        },
    )
    assert pending(html, "integration") is is_pending
    assert text in html
    follow = re.findall(r"<a hidden data-live-follow[^>]*>", html)
    if is_pending:
        assert follow == []
    else:
        (link,) = follow
        assert "data-in-place " in link and "data-in-place-quiet" in link
        # The banner that other changes wait goes with it (#3795).
        assert 'data-in-place-only="integration-editor key-changes"' in link
        address = "/admin/system/integrations/parishsoft/#integration-status"
        assert f'href="{address}"' in link
    assert "/key-changes/" not in html


def test_a_key_change_given_up_on_is_an_error_without_an_action():
    """Only the installer can end it, so nothing can be dismissed (#3795)."""
    html = render_to_string(
        "stewardship/integration-summary.html",
        {
            "target": "parishsoft",
            "summary": SimpleNamespace(
                kind="abandoned",
                message="Not changed.",
                at=datetime(2026, 10, 18, tzinfo=UTC),
                request_id=REQUEST,
            ),
        },
    )
    assert "notice-danger" in html and "Not changed." in html
    assert "<form" not in html and "still in use" not in html


@pytest.mark.parametrize("target", ["google_workspace", "slack"])
def test_a_refused_key_says_that_its_save_changed_nothing(target):
    """A mailbox or channel saved with a refused key is refused with it.

    The line says nothing of what is in use now: the settings may have been
    changed since, and Slack may not be set up (#3794).
    """
    html = render_to_string(
        "stewardship/integration-summary.html",
        {
            "target": target,
            "summary": SimpleNamespace(
                kind="failed",
                message="Not accepted.",
                at=datetime(2026, 10, 18, tzinfo=UTC),
                request_id=REQUEST,
            ),
        },
    )
    assert "This save changed nothing." in html
    assert "still in use" not in html


def task(state):
    """A background task row with the fields the status templates read."""
    return SimpleNamespace(
        id=REQUEST,
        name="Report export",
        type="report_export",
        state=state,
        active=True,
        attempt=1,
        retry_sequence=0,
        initiator_id=None,
        created_at="2026-09-28T02:00:00+00:00",
        updated_at=None,
        heartbeat_at=None,
        lease_expires_at=None,
        progress=SimpleNamespace(phase="working", total=0, current=0, display=None),
    )


@pytest.mark.parametrize(
    ("state", "live", "text"),
    [
        ("queued", True, "Still working"),
        ("running", True, "Still working"),
        ("retry_wait", True, "Waiting to try again"),
        ("succeeded", False, "Finished successfully"),
        ("failed", False, "This task failed"),
        ("cancelled", False, "This task was cancelled"),
    ],
)
def test_background_task_follows_until_terminal(state, live, text):
    """Task details stop polling at every terminal task state."""
    html = render_to_string("stewardship/background-task.html", {"task": task(state)})
    assert pending(html, "task") is live
    assert text in html
    # The status fragment the page polls carries the same region.
    fragment = render_to_string(
        "stewardship/background-task-status.html", {"task": task(state)}
    )
    assert pending(fragment, "task") is live
    assert "data-live-url" not in region(fragment, "task")


def test_background_task_polls_its_passive_fragment_not_the_page():
    """Polling the audited page would log a view every few seconds (#308)."""
    html = render_to_string(
        "stewardship/background-task.html",
        {"task": task("running"), "status_url": "/admin/system/background/x/status/"},
    )
    assert 'data-live-url="/admin/system/background/x/status/"' in region(html, "task")


FOLLOW = re.compile(r"<a hidden data-live-follow data-in-place data-in-place-quiet ")


@pytest.mark.parametrize(
    ("state", "ended"),
    [
        ("queued", False),
        ("running", False),
        ("retry_wait", False),
        ("abandoned", False),
        ("succeeded", True),
        ("failed", True),
        ("cancelled", True),
    ],
)
def test_ended_task_brings_the_rest_of_its_page_up_to_date(state, ended):
    """An ended task's status asks for the page's other regions in place (#869).

    The polled fragment only holds the status line and bar; the Task history
    table and Retry panels are in-place regions the follow-up refreshes, so
    the table shows the final steps once the bar says the task ended.
    """
    fragment = render_to_string(
        "stewardship/background-task-status.html", {"task": task(state)}
    )
    assert bool(FOLLOW.search(fragment)) is ended
    page = render_to_string("stewardship/background-task.html", {"task": task(state)})
    # Retry panels sit in a region that is always drawn, so the fetched page
    # always has one to swap in.
    assert '<div id="task-actions" data-in-place-region>' in page


def test_a_failed_refresh_on_its_own_page_points_to_its_task():
    """On Refresh from ParishSoft (region_id given, #521) a failure names the
    run's Background task for its history, never a history or Retry button
    "below", which that page does not have; the task page keeps its wording,
    and the follow-up link names the region it was given."""
    task_page = render_to_string(
        "stewardship/background-task-status.html", {"task": task("failed")}
    )
    assert "Its history is below" in task_page and "Retry button" in task_page
    refresh = render_to_string(
        "stewardship/background-task-status.html",
        {"task": task("failed"), "region_id": "refresh-run"},
    )
    assert "Open this refresh's Background task for its history" in refresh
    assert "below" not in region(refresh, "task")
    assert 'href="#refresh-run"' in refresh


def test_script_follows_an_in_place_link_without_navigating():
    """An in-place follow-up naming only a fragment re-reads this page (#869)."""
    source = SCRIPT.read_text()
    assert 'follow.getAttribute("href").startsWith("#")' in source
    assert "const here = new URL(window.location.href);" in source
    assert "link.click();" in source


@pytest.mark.parametrize(
    ("item", "unsettled"),
    [
        ({"message_state": None, "state": "queued"}, True),
        ({"message_state": None, "state": "prepared"}, False),
        ({"message_state": None, "state": "failed"}, False),
        ({"message_state": "pending", "state": "prepared"}, True),
        ({"message_state": "retry_wait", "state": "prepared"}, True),
        ({"message_state": "submitting", "state": "prepared"}, True),
        ({"message_state": "delivered", "state": "prepared"}, False),
        ({"message_state": "permanent_failure", "state": "prepared"}, False),
        ({"message_state": "delivery_unknown", "state": "prepared"}, False),
        ({"message_state": "cancelled", "state": "prepared"}, False),
    ],
)
def test_family_test_list_follows_only_unsettled_sends(item, unsettled):
    """A sent or failed test stops the list's polling; a queued one keeps it."""
    assert under_way(item) is unsettled


def test_script_backs_off_pauses_and_stops_at_terminal_states():
    """Guard the polling contract the pages rely on."""
    source = SCRIPT.read_text()
    assert "const DELAYS = [2000, 2000, 3000, 4000, 6000, 8000, 10000];" in source
    assert 'document.visibilityState !== "visible"' in source
    assert "say(UPDATES_RETRYING);" in source
    # Only pending regions start polling, and a settled region finishes.
    assert 'region.hasAttribute("data-live-pending")' in source
    assert "else finish();" in source
    # Status reads never alter state: the script only issues GETs, swaps the
    # region in place (never reloads a POST response) and waits while the
    # Admin is using a control inside it.
    assert "method:" not in source
    assert "location.reload" not in source
    assert "if (busy()) {" in source
    # An unchanged poll must not rebuild the live region (no repeated
    # announcements), and the ticking elapsed time stays out of it.
    assert "freshMarkup === lastMarkup" in source


def test_running_indicator_hides_the_ticking_elapsed_time_from_screen_readers():
    """Only the stable running message is announced, not a per-second clock."""
    html = render_to_string(
        "stewardship/live-running.html",
        {"message": "Working", "since": datetime(2026, 9, 28, 2, tzinfo=UTC)},
    )
    assert '<span class="live-since" aria-hidden="true">' in html
    assert "Working" in html


def test_elapsed_time_uses_the_server_clock_and_whole_units():
    """The ticker corrects for the computer's clock and matches waited_words."""
    source = SCRIPT.read_text()
    assert 'getAttribute("data-server-now")' in source
    assert "Date.now() + skew" in source
    # Whole units rounded down, with hours: never "2 minutes" at 90 seconds
    # or "600 minutes ago".
    assert 'seconds < 3600 ? [Math.floor(seconds / 60), "minute"]' in source
    assert '[Math.floor(seconds / 3600), "hour"]' in source


def test_script_supports_a_fixed_pace_and_change_only_announcements():
    """A region may ask for a fixed pace and change-only announcements (#413).

    Without data-live-interval the back-off above still applies, and a
    region without an announcer element announces nothing extra.
    """
    source = SCRIPT.read_text()
    assert 'region.getAttribute("data-live-interval")' in source
    assert "Math.min(Math.max(interval, 2000), 60000)" in source
    assert "fixed || DELAYS[" in source
    assert 'region.getAttribute("data-live-announce")' in source
    # Change-only: the sentence last spoken for the region is shared by its
    # watchers (#519), so neither a poll nor a swap repeats it.
    assert 'if (!announcer || text === (spoken.get(name) ?? "")) return;' in source


def test_script_lets_a_region_renew_its_own_watching_limit():
    """A region may set its own watching limit, renewed by new content (#413).

    The limit is at most 3 hours and counts from the last poll that brought
    new content; other regions keep the one-hour limit from page load. It is
    judged from when the latest check was sent, so a clock jump while a check
    is in flight still leaves one fresh check at the region's pace (#425).
    Past the limit the watch slows to every 30 seconds instead of stopping,
    and names no Refresh link, since pages have none (#1586). Slowing never
    speeds a region up: one whose own fixed pace is slower (at most 60 s)
    keeps it. browser/test_report_figures.py's
    test_slow_retry_pace_never_speeds_up_past_the_hour checks that timing.
    """
    source = SCRIPT.read_text()
    assert "const GIVE_UP_MS = 60 * 60 * 1000;" in source
    assert 'region.getAttribute("data-live-give-up")' in source
    assert "Math.min(ownLimit, 3 * GIVE_UP_MS) : GIVE_UP_MS" in source
    assert "if (renews) started = Date.now();" in source
    assert "const slow = asked - started > giveUp;" in source
    assert "const SLOW_MS = 30 * 1000;" in source
    # The next check's delay: past the limit the slower of SLOW_MS and the
    # region's fixed pace (0 when it has none, so SLOW_MS), else the fixed
    # pace or the back-off.
    delay = re.search(
        r"window\.setTimeout\(check,\s*slow\s*\?\s*(.+?)\s*:\s*(.+?)\);", source
    )
    assert delay is not None
    assert delay.group(1) == "Math.max(SLOW_MS, fixed)"
    assert delay.group(2) == "fixed || DELAYS[Math.min(attempt, DELAYS.length - 1)]"
    assert "refreshLabel" not in source and "Use ${" not in source


@pytest.mark.parametrize(
    "method,header,expected",
    [
        ("get", "passive", True),
        ("head", "passive", True),
        ("get", None, False),
        ("get", "Passive", False),
        ("get", "passive, passive", False),
        ("post", "passive", False),
        ("put", "passive", False),
    ],
)
def test_only_a_get_or_head_with_the_exact_header_reads_automatically(
    method, header, expected
):
    """A settled region's in-place follow-up is admitted passively only as a
    GET or HEAD carrying exactly X-ParishKit-Read: passive (#1985): a POST
    is always the reader's own action, so the header on it is ignored."""
    from django.test import RequestFactory

    from parishkit.stewardship.accounts.sessions import automatic_read

    headers = {"HTTP_X_PARISHKIT_READ": header} if header else {}
    request = getattr(RequestFactory(), method)("/admin/", **headers)
    assert automatic_read(request) is expected


def test_every_automatic_read_that_can_be_ended_is_marked():
    """An automatic read with a time limit carries X-ParishKit-Read, so its
    lost answer never held a new session cookie (#3991). A read added with a
    limit is marked or listed here with the reason it is not."""
    import re
    from pathlib import Path

    from parishkit.stewardship import accounts

    static = Path(accounts.__file__).parent / "static/stewardship"
    script = (static / "ui-v1.js").read_text(encoding="utf-8")
    marked = {
        "a check on an export": "readExport = async",
        "the read of a change's status": "next = await read(",
        "the count of Families on the form": "await presenceLimit(",
        "the count of background work": "await backgroundLimit(",
    }
    elsewhere = {
        "a page's own re-read",  # its callers pass PASSIVE_READ
        "the wait for a confirmed change's answer",  # a person's POST
        "the read of the page after a change",  # follows a person's change
        "the read of the critical problems",  # follows a person's click
    }
    found = set(re.findall(r'limitedReads\("([^"]+)"', script))
    assert found == set(marked) | elsewhere
    for start in marked.values():
        assert script.count(start) == 1
        assert "PASSIVE_READ" in script.split(start)[1][:400]
    status = (static / "live-status-v1.js").read_text(encoding="utf-8")
    assert (
        '"X-ParishKit-Read": "passive"' in status.split("await fetch(source")[1][:400]
    )
