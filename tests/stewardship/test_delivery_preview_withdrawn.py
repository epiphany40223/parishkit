"""Pause and resume mail's previews follow their forms (#3782).

Confirm posts only the signed preview, so an edit of the form after Preview
must withdraw it: each preview names its form (``data-review-of``), and
ui-v1.js does the rest (``browser/test_delivery_pause.py``). Resolve held
messages drawn with its preview keeps what was previewed, so previewing again
never starts from another decision.
"""

import re
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts import next_mail
from parishkit.stewardship.accounts.next_mail import held_by_a_pause

COUNTS = {"queued": 0, "held": 3, "submitting": 0, "unknown": 0}
TYPES = {kind: COUNTS for kind in commands.RESOLVABLE_ORDER}
INVENTORY = COUNTS | {"stranded": 0, "types": TYPES}


def draw(
    action, selection=None, *, state="active", testing=False, holds_up=None, **preview
):
    """The page with ``action``'s form and, given a selection, its preview."""
    values = {
        "testing": testing,
        "campaign": SimpleNamespace(
            active_configuration=None,
            state=state,
            delivery_paused=action != "pause",
            paused_at=datetime(2054, 10, 20, tzinfo=UTC),
        ),
        "available": True,
        "health": {"ready": True},
        "inventory": INVENTORY,
        "next_due": {},
        "resume_available": action == "resume",
        "resolve_available": action == "resolve",
        "resolution": commands.resolution_choices(INVENTORY, {"ready": True}),
        "coverage_labels": commands.COVERAGE_LABELS,
        "cautions": commands.CAUTIONS,
        "holds_up": holds_up,
    }
    if selection is not None:
        values["control_token"] = "synthetic-preview"
        values["preview"] = {
            "action": action,
            "reason": "Reviewed",
            "inventory": INVENTORY,
            "selection": selection,
        } | preview
    return render_to_string("stewardship/delivery-control.html", values)


@pytest.mark.parametrize(
    "action,button,selection",
    [
        ("pause", "Preview pause", {}),
        ("resume", "Preview resume", {"plan": "before_start"}),
        (
            "resolve",
            "Preview held-message resolution",
            {"decision": "cancel", "types": ["receipt"], "coverage": {}},
        ),
    ],
)
def test_each_preview_names_the_form_it_is_of(action, button, selection):
    """The preview, with its Confirm, is marked as its own form's, and its
    withdrawn line names that form's button. The form's id is its action,
    which is also the name the command line posts it by."""
    html = draw(action, selection)
    name = f"preview_{action}"
    form = re.search(rf'<form id="{name}".*?</form>', html, re.S)[0]
    assert f'name="action" value="{name}"' in form
    assert f">{button}</button>" in form
    preview = re.search(
        r"<section class=\"panel mail-preview\".*?</section>", html, re.S
    )
    opening = preview[0][: preview[0].index(">")]
    assert f'data-review-of="{name}"' in opening
    assert f'Choose {button} again."' in opening
    assert 'value="synthetic-preview"' in preview[0]
    # The line is there, empty, from the start, so its words are announced.
    assert preview[0].endswith('<p data-review-note role="status"></p></section>')
    # Without a preview there is nothing to withdraw.
    assert "data-review-of" not in draw(action)
    # The browser goes to the preview's heading after either post (#4450).
    assert html.count('action="#mail-result"') == 2
    assert html.count('id="mail-result" tabindex="-1"') == 1
    assert 'id="mail-result"' not in draw(action)


@pytest.mark.parametrize("decision,chosen", [("release", []), ("cancel", ["cancel"])])
def test_a_previewed_resolution_keeps_its_choices(decision, chosen):
    """The decision and types stay as previewed; a first visit has neither
    ticked nor preselected anything. Release needs no mark, being the first
    choice, nor does Clear, which is offered only alone."""
    types = ["receipt", "weekly_digest"]
    html = draw("resolve", {"decision": decision, "types": types, "coverage": {}})
    box = r'<input type="checkbox" name="(\w+)" value="yes" checked>'
    assert re.findall(box, html) == types
    assert re.findall(r'<option value="(\w+)" selected>', html) == chosen
    first = draw("resolve")
    assert " checked>" not in first and " selected>" not in first


def test_the_previews_say_which_email_is_never_sent():
    """A Cancel's, and a pause's while the campaign can still close; neither a
    Release's nor a pause in Testing or after the close (#4366)."""
    cancelled = "Cancelled emails are never sent. Families' answers are kept."
    for decision in ("cancel", "release"):
        selection = {"decision": decision, "types": ["receipt"], "coverage": {}}
        html = draw("resolve", selection, state="closed")
        assert (cancelled in html) is (decision == "cancel")
    held = (
        "Invitations and reminders still held when the campaign closes are never sent."
    )
    assert held in draw("pause", {}) and held in draw("pause", {}, state="scheduled")
    assert held not in draw("pause")
    assert held not in draw("pause", {}, state="closed")
    assert held not in draw("pause", {}, state="draft", testing=True)


@pytest.mark.parametrize("kind,name", [("initial", "invitation"), ("reminder",) * 2])
@pytest.mark.parametrize(
    "held,words",
    [
        ("making", "is being prepared. Its emails not made yet wait too."),
        ("preparing", "waits until its preparation is done and you resume."),
        ("ahead", "waits until you resume."),
    ],
)
def test_a_pause_preview_names_the_mailing_it_holds_up(kind, name, held, words):
    """The count of unsent messages leaves out the emails that aren't made yet,
    so the preview names their mailing, with its time (#4479)."""
    due = datetime(2054, 10, 22, 13, tzinfo=UTC)
    html = draw("pause", {}, holds_up=[{"kind": kind, "due_at": due, "held": held}])
    line = re.search(r"<p data-pause-holds-up=.*?</p>", html)[0]
    assert "<time data-local-instant datetime=" in line
    at = re.search(r'datetime="([^"]+)"', line)[1]
    assert re.sub(r"<[^>]+>", "", line) == f"The {name} planned for {at} {words}"
    assert "data-pause-holds-up" not in draw("pause", {})


@pytest.mark.parametrize(
    "send",
    [
        None,
        SimpleNamespace(stopped_at=None, unprepared=0),
        SimpleNamespace(stopped_at=datetime(2054, 10, 20, tzinfo=UTC), unprepared=3),
    ],
)
def test_a_due_mailing_with_no_email_left_to_make_is_not_named(monkeypatch, send):
    """No send, one whose unsent emails the count holds already, and a stopped
    one: the pause's preview names only the mailing still to come (#4479)."""
    ahead = {"kind": "reminder", "due_at": None, "held": "ahead"}
    monkeypatch.setattr(next_mail, "read_transaction", nullcontext)
    monkeypatch.setattr(next_mail, "read_send", lambda *_: send)
    monkeypatch.setattr(next_mail, "next_family_mail", lambda *_, **__: ahead)
    monkeypatch.setattr(next_mail, "_applied", lambda: None)
    campaign = SimpleNamespace(pk=None, state="active", production_cycle=1)
    assert held_by_a_pause(campaign, None) == [ahead]


@pytest.mark.parametrize("state", ["draft", "closed"])
def test_a_pause_holds_up_no_mailing_unless_the_campaign_is_live(state):
    """Asked without a query: a Testing pause ends before going live, and a
    closed campaign sends no Family mailing (#4479)."""
    campaign = SimpleNamespace(state=state)
    assert held_by_a_pause(campaign, datetime(2054, 10, 20, tzinfo=UTC)) == []


@pytest.mark.parametrize("reminder", ["2055-01-12T14:00:00+00:00", None])
def test_a_resume_preview_gives_the_reminder_that_follows(reminder):
    """The preview is drawn with the reminder's time, shown as the page's
    other times are, or without the sentence (#4034)."""
    counts = {"selected": 3, "coalesced": 0, "skipped": 0, "slots": 0}
    selection = {"plan": "family", "family": counts, "digests": counts}
    html = draw("resume", selection, reminder=reminder)
    words = "A reminder goes out soon after these invitations, on <time"
    assert (words in html) is bool(reminder)
    if reminder:
        assert f'data-local-instant datetime="{reminder}">{reminder}</time>' in html
        assert "Campaign calendar</a> before you resume." in html
