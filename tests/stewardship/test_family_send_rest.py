"""Send to the rest (#2546): its pure parts, without a database.

The new send time, the signed binding's shape, when the panel offers the
button, and the preview's and offer's markup. The flows themselves run
against PostgreSQL in database/test_family_send_rest_postgresql.py.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import family_send_rest_commands as rests
from parishkit.stewardship.jobs.send_progress import RATE_WINDOW, SendCounts

NOW = datetime(2054, 10, 1, 14, 0, 37, tzinfo=UTC)


def counts(**values):
    """A stopped send observed at NOW, settled; counts default to zero."""
    base = dict(
        kind="initial",
        sent=1,
        failed=0,
        uncertain=0,
        prepare_failed=0,
        remaining=0,
        waiting=0,
        unreachable=0,
        not_needed=0,
        started_at=NOW - timedelta(minutes=10),
        last_settled_at=None,
        recent=0,
        since=NOW - RATE_WINDOW,
        now=NOW,
        stopped=5,
        stopped_at=NOW - timedelta(minutes=5),
        stop_current=True,
    )
    return SendCounts(**(base | values))


def test_the_new_time_is_now_to_the_minute_in_the_campaign_zone():
    """Seconds dropped, in the campaign's zone; the saved time itself is one
    minute earlier, so the change always makes a new revision."""
    zone = "America/New_York"
    assert rests.send_time(NOW, zone, {}) == ("2054-10-01", "10:00:00")
    saved = {"date": "2054-10-01", "time": "10:00:00"}
    assert rests.send_time(NOW, zone, saved) == ("2054-10-01", "09:59:00")
    # Just after midnight, the minute before is the day before.
    midnight = datetime(2054, 10, 2, 4, 0, 5, tzinfo=UTC)
    saved = {"date": "2054-10-02", "time": "00:00:00"}
    assert rests.send_time(midnight, zone, saved) == ("2054-10-01", "23:59:00")


@pytest.mark.parametrize(
    ("restartable", "values", "state", "mode", "expected"),
    [
        (True, {}, "draft", "testing", "ready"),
        (True, {}, "active", "production", "ready"),
        (True, {"remaining": 2}, "active", "production", "wait"),
        (True, {"uncertain": 1}, "scheduled", "production", "wait"),
        # A campaign that no longer sends that email in the mode.
        (True, {}, "closed", "production", None),
        (True, {}, "active", "testing", None),
        # Not stopped, its schedule changed since, or a change still waiting.
        (False, {"stopped_at": None}, "draft", "testing", None),
        (False, {"stop_current": False}, "draft", "testing", None),
        (False, {"change_pending": True}, "draft", "testing", None),
    ],
)
def test_the_panel_offers_send_to_the_rest_only_for_a_settled_stopped_send(
    restartable, values, state, mode, expected
):
    """``offer`` is "ready", "wait" (shown unavailable) or None."""
    observed = counts(**values)
    assert observed.restartable is restartable
    send = SimpleNamespace(counts=observed)
    assert rests.offer(send, SimpleNamespace(state=state), mode) == expected
    assert rests.offer(None, SimpleNamespace(state=state), mode) is None
    assert rests.offer(send, None, mode) is None


def binding(**values):
    """A signed binding with every field; ``values`` override them."""
    base = {
        "key": str(uuid4()),
        "actor": str(uuid4()),
        "campaign": str(uuid4()),
        "definition": str(uuid4()),
        "revision": str(uuid4()),
        "kind": "initial",
        "mode": "testing",
        "cycle": 0,
        "families": 5,
        "send_at": NOW.isoformat(),
        "intent": "signed",
    }
    return signing.dumps(base | values, salt=rests.SALT)


def test_the_binding_admits_only_its_own_shape():
    """A count is a positive number or None (not known yet), never 0; the
    kind, mode, cycle and intent are checked; another salt is refused."""
    assert rests.binding(binding())["families"] == 5
    assert rests.binding(binding(families=None))["families"] is None
    for wrong in (
        {"families": 0},
        {"families": "5"},
        {"kind": "notice"},
        {"mode": "live"},
        {"cycle": "0"},
        {"intent": None},
        {"extra": 1},
    ):
        with pytest.raises(ValueError):
            rests.binding(binding(**wrong))
    with pytest.raises(signing.BadSignature):
        rests.binding(signing.dumps({}, salt="another"))
    with pytest.raises(ValueError):
        rests.binding(None)


def preview(**values):
    """A preview of an invitation stopped in Testing; ``values`` override."""
    base = dict(
        campaign_id=uuid4(),
        definition_id=uuid4(),
        revision_id=uuid4(),
        kind="initial",
        mode="testing",
        due_at=NOW - timedelta(hours=1),
        stopped_at=NOW - timedelta(minutes=50),
        send_at=NOW.replace(second=0),
        families=412,
        blocking=0,
        problems=(),
        paused=False,
        expires_at=NOW + timedelta(minutes=5),
        token="signed-token",
    )
    return rests.RestPreview(**(base | values))


def region(stop, **extra):
    """The Send to the rest markup for the step result ``stop``."""
    return render_to_string(
        "stewardship/mail-queue-rest.html", {"stop": {"flow": "rest"} | stop} | extra
    )


def test_the_confirm_button_names_what_it_does():
    """Send to N Families, Send to 1 Family, or Send to the rest while the
    count is not known yet; never 0."""
    html = region({"rest_preview": preview()})
    assert "Families who get it now: 412." in html
    assert "Send to 412 Families</button>" in html
    assert str(rests.NOT_AGAIN) in html
    assert str(rests.REMINDERS_FOLLOW) in html
    assert "Testing mode: these emails go only to the Testing recipient." in html
    html = region({"rest_preview": preview(families=1)})
    assert "Send to 1 Family</button>" in html
    html = region({"rest_preview": preview(families=None)})
    assert "not known yet" in html and "Send to the rest</button>" in html
    assert "now: 0" not in html
    # A reminder has no reminders behind it; Production while paused waits.
    html = region(
        {"rest_preview": preview(kind="reminder", mode="production", paused=True)}
    )
    assert str(rests.REMINDERS_FOLLOW) not in html
    assert "Live delivery is paused" in html and "Testing mode" not in html


@pytest.mark.parametrize(
    ("values", "marker"),
    [
        ({"blocking": 2, "token": None}, "data-rest-blocked"),
        (
            {"problems": ("A reminder is before the invitation.",), "token": None},
            "data-rest-refused-rule",
        ),
        ({"families": 0, "token": None}, "data-rest-nobody"),
    ],
)
def test_a_preview_with_nothing_to_confirm_says_why(values, marker):
    """No confirm button, one notice saying why, and Cancel."""
    html = region({"rest_preview": preview(**values)})
    assert marker in html
    assert 'name="token"' not in html and 'value="rest_cancel"' in html


def test_the_offer_is_unavailable_with_its_reason_while_emails_go_out():
    """ "wait": the button is aria-disabled, never submitted, its reason
    beside it; "ready": a submit button."""
    send = SimpleNamespace(counts=SimpleNamespace(stoppable=False))
    wait = render_to_string(
        "stewardship/mail-queue-stop-offer.html", {"send": send, "rest_offer": "wait"}
    )
    assert 'aria-disabled="true"' in wait
    assert 'aria-describedby="send-rest-reason"' in wait
    assert 'type="submit"' not in wait
    ready = render_to_string(
        "stewardship/mail-queue-stop-offer.html", {"send": send, "rest_offer": "ready"}
    )
    assert 'type="submit"' in ready and 'value="rest_preview"' in ready
    assert "send-rest-reason" not in ready
