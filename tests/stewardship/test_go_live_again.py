"""What the going-live pages say when a step fails, or waits (#4479).

Prepare (deleting the Testing data) and Production activation (preparing the
first emails), drawn by their own templates without a database. What Home and
the schedules say meanwhile is in test_home_page.py and test_schedule_table.py.
"""

import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import confirmation_views, go_live_check, stages
from parishkit.stewardship.accounts.go_live_prepare import STAGES, Prepare

NOW = datetime(2055, 1, 5, 14, tzinfo=UTC)
CHROME = dict.fromkeys(("server_now", "idle_deadline", "absolute_deadline"), NOW)
RETRYING = "ran into a problem, and the system is retrying it by itself."


def words(html, marker):
    """The words of the paragraph carrying ``marker``, or None without one."""
    found = re.search(rf"<p[^>]*{marker}[^>]*>(.*?)</p>", html, re.S)
    return found and " ".join(re.sub(r"<[^>]+>", "", found[1]).split())


def prepare(state, box, **values):
    """The Prepare step while, or after, it deletes the Testing data."""
    stage = Prepare(
        state,
        reason="cleanup",
        boxes=tuple(stages.rows(STAGES, 0, box)),
        controls={"stop": "stop", "retry": "retry"},
        **values,
    )
    return render_to_string(
        "stewardship/go-live-prepare.html",
        {
            "stage": stage,
            "wizard": go_live_check.bar("started", current="prepare"),
            "sample_problem": "Send a new test email.",
            "admin_chrome": CHROME,
        },
    )


def production(state, control="retry", **values):
    """Production activation of a direct activation, by the view's own context."""
    shown = {
        "campaign": SimpleNamespace(
            state="active",
            delivery_paused=False,
            active_configuration=SimpleNamespace(name="Stewardship 2055"),
        ),
        "receipt": SimpleNamespace(created_at=NOW),
        "demand": SimpleNamespace(items_completed=0, failure_code=""),
        "task": SimpleNamespace(state=state, updated_at=NOW),
        "complete": state == "succeeded",
        "control": control,
        "outcomes": [],
        "invitation_at": None,
        "invitation_held": None,
        "withdrawal_available": False,
    }
    return render_to_string(
        "stewardship/production-progress.html",
        confirmation_views._context(shown | values) | {"admin_chrome": CHROME},
    )


def test_prepare_says_what_to_do_when_retry_fails_again():
    """The next step, and that no harm is done yet."""
    note = words(prepare("failed", "failed", failed_at=NOW), "data-go-live-note")
    assert note == (
        "Retry tries the same task again and changes no data. If it fails again, "
        "call your IT person. No invitation email has gone to any Family."
    )


@pytest.mark.parametrize("retrying", [True, False])
def test_prepare_says_that_the_deletion_is_tried_again(retrying):
    """In Production activation's words, beside how far the deletion is."""
    html = prepare("running", "active", done=2, total=35, retrying=retrying)
    detail = words(html, "data-go-live-detail")
    assert detail == "2 of 35 Testing records deleted" + (
        f". The deletion {RETRYING}" if retrying else ""
    )
    retried = SimpleNamespace(items_completed=0, failure_code="outcome_failed")
    said = words(production("queued", None, demand=retried), "data-production-detail")
    assert said.endswith(f"Preparation {RETRYING}")


def test_production_activation_says_what_to_do_when_retry_fails_again():
    """And what doesn't happen until then; without Retry, its own words stay."""
    calls = "call your IT person now: no invitation goes out until this is fixed."
    note = words(production("failed"), "data-production-note")
    assert note == (f"Retry repeats no work already done. If it fails again, {calls}")
    other = words(production("failed", None), "data-production-note")
    assert other.startswith("Retry isn't available") or "&#x27;t available" in other
    assert "If it fails again" not in other


@pytest.mark.parametrize("state", ["running", "failed", "succeeded"])
def test_an_invitation_still_ahead_is_named_after_going_live_at_once(state):
    """Confirmed minutes before its time: the page says when it goes out."""
    named = "The invitation to Families is planned for"
    html = production(state, invitation_at=NOW)
    assert words(html, "data-planned-invitation").startswith(named)
    assert words(production(state), "data-planned-invitation") is None
