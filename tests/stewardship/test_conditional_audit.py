"""Server-known prerequisites shown unavailable with why (#563, the audit's rest).

Each page here renders an action the server would refuse as a disabled
button named by its visible reason (``aria-describedby``), instead of
leaving it out or enabled. The browser behavior is in
browser/test_conditional_audit.py.
"""

import re
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from django.template import Context, Template
from django.template.loader import render_to_string

from parishkit.stewardship.campaigns.restore_review import (
    HeldEmails,
    HeldGroup,
    ReviewState,
)
from parishkit.stewardship.jobs.delivery_reads import (
    clear_blocked,
    question_choices,
)

TEMPLATES = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/templates/stewardship"
)


def test_an_empty_aria_value_is_left_out():
    """``aria-describedby=reason`` names a reason only while there is one."""
    template = Template(
        "{% load stewardship %}"
        '{% button type="submit" enabled=ok aria-describedby=ok|yesno:",why" %}'
        "Go{% endbutton %}"
    )
    assert "aria-describedby" not in template.render(Context({"ok": True}))
    refused = template.render(Context({"ok": False}))
    assert 'disabled data-server-disabled aria-describedby="why"' in refused


def page(state, choices, **extra):
    """The Mail message page for ``state`` with ``choices`` (read_detail's
    rows, as the view hands them to the template, #1563)."""
    rows = {
        row["choice"]: row | {"id": uuid4(), "reason": f"why {row['unavailable']}"}
        for row in choices
    }
    return render_to_string(
        "stewardship/delivery.html",
        {
            "delivery": {"id": uuid4(), "state": state, "version": 1},
            "outcome": "needs_resolution",
            "choices": rows,
            "choice_rows": list(rows.values()),
        }
        | extra,
    )


def test_the_mail_message_page_shows_send_again_unavailable_with_why():
    """A refused retry stays in the question, its Yes disabled and named by
    the reason that says why, with no form to send (#563, #1563)."""
    html = page(
        "permanent_failure",
        question_choices(
            "permanent_failure",
            "failed",
            ["note"],
            blocked=None,
            refusal="family_responded",
        ),
    )
    assert re.search(
        r'<input type="radio" name="retry" value="yes" disabled '
        r'aria-describedby="reason-retry-family_responded">',
        html,
    )
    assert 'id="reason-retry-family_responded"' in html
    assert 'value="retry_failed"' not in html
    assert '<input type="hidden" name="action" value="note">' in html


def test_delivery_confirms_never_wait_for_a_sign_in():
    """Each reviewed control's Confirm is its form, whatever the sign-in's
    age (#1547): no sign-in notice names it."""
    text = (TEMPLATES / "delivery-control.html").read_text()
    assert "fresh" not in text.replace("refresh", "")
    assert text.count('<input type="hidden" name="action" value="confirm">') == 3


@pytest.mark.parametrize(
    ("name", "reason", "count", "notices"),
    [
        ("report-export.html", "export-locked", 2, 1),
        # The Response dashboard's export button (#1537), and its unavailable
        # stand-in without a chart, which then names both reasons.
        ("response-dashboard.html", "participation-export-locked", 2, 1),
        # Additional information's notice (#1685): its worklist offers no
        # decision while held, and its export pane's button names the notice.
        ("information.html", "information-locked", 0, 1),
        ("information-worklist-export.html", "information-locked", 1, 0),
        # A request page's Save and Save and next (both of its branches).
        ("ministry-followup.html", "followup-locked", 3, 1),
        # The review worklist (#1684) draws no action while the page is held,
        # so its notice is named by nothing.
        ("ministry-requests.html", "followup-locked", 0, 1),
    ],
)
def test_locked_report_actions_name_the_notice_that_says_why(
    name, reason, count, notices
):
    """While other campaign work holds them, the buttons name its notice."""
    text = (TEMPLATES / name).read_text()
    assert text.count(f'id="{reason}"') == notices
    # The notice's own id, then one mention in each button that names it.
    assert text.count(reason) == count + notices


@pytest.mark.parametrize("entered", [False, True])
def test_a_held_roster_tick_is_shown_unavailable_with_why(entered):
    """While other campaign work holds follow-up, the request page's
    Entered by hand toggle (#2131) is drawn disabled, named by the locked
    notice; otherwise it is the plain enabled button. Pressed, it opens Back
    to review's dialog, so it is no submit button and has no
    data-server-disabled."""
    pressed = f'aria-pressed="{"true" if entered else "false"}"'
    label = "Entered by hand"
    row = {
        "id": uuid4(),
        "roster_eligible": True,
        "roster_entered": entered,
        "roster_sequence": 1,
    }
    undo = {
        "title": "Entered by hand; select to undo Entered by hand for Anne — Choir",
        "dialog_title": "Send Anne — Choir back to To enter by hand?",
        "body": "Entered by hand is undone.",
        "done": "Anne — Choir sent back to To enter by hand.",
    }
    context = {
        "row": row,
        "can_tick": True,
        "roster_key": uuid4(),
        "roster_undo": undo,
    }
    template = "stewardship/roster-tick.html"
    held = render_to_string(template, context | {"mutable": False})
    assert re.search(
        rf"<button[^>]*disabled(?: data-server-disabled)?"
        rf' aria-describedby="followup-locked"[^>]*>{label}</button>',
        held,
    )
    assert re.search(rf"<button[^>]*{pressed}[^>]*>{label}</button>", held)
    open_ = render_to_string(template, context | {"mutable": True})
    assert re.search(rf"<button(?![^>]*disabled)[^>]*>{label}</button>", open_)
    assert "followup-locked" not in open_


def test_participation_exports_without_their_data_are_shown_unavailable():
    """With no chart the Response dashboard's export buttons are drawn
    disabled, named by the sentence that says why, and also by the locked
    notice while other campaign work holds exports."""
    text = (TEMPLATES / "response-dashboard.html").read_text()
    reason = "participation-chart-export-unavailable"
    assert text.count(f'id="{reason}"') == 1
    assert (
        '{% export_actions "csv" "xlsx" "pdf" name="participation" '
        "zone_value=query.timezone enabled=False describedby=export_allowed"
        f'|yesno:"{reason},{reason} participation-export-locked" %}}'
    ) in text


def test_family_portal_message_error_is_shown_at_the_field():
    """A refused message comes back in its field, marked, with the reason."""
    html = render_to_string(
        "stewardship/family-portal-maintenance.html",
        {
            "state": {"closed": False},
            "message_limit": 500,
            "message": "Write to a@b.org",
            "message_error": "The maintenance message cannot contain an email address.",
        },
    )
    (field,) = re.findall(r"<textarea[^>]*>", html)
    assert 'aria-invalid="true"' in field
    assert "maintenance-message-error" in field
    assert 'data-pattern="[^@]*"' in field
    assert '<ul class="errorlist" id="maintenance-message-error">' in html
    assert "Write to a@b.org</textarea>" in html


def unavailable(html, label, reason):
    """Assert ``label``'s every button is disabled and names ``reason``,
    whose element is on the page."""
    buttons = re.findall(rf"<button[^>]*>{re.escape(str(label))}</button>", html)
    assert buttons, label
    for button in buttons:
        assert " disabled" in button, button
        assert re.search(rf'aria-describedby="[^"]*\b{reason}\b', button), button
    assert f'id="{reason}"' in html


def test_start_go_live_needs_no_recent_sign_in():
    """Start go-live's dialog has no sign-in step to refuse with (#1547)."""
    text = (TEMPLATES / "go-live-start-review.html").read_text()
    assert "step-up" not in text and "reauthenticate" not in text


def test_held_decisions_on_the_mail_message_page_are_unavailable():
    """While campaign work holds the email, every answer is named by the held
    notice, with no form to send (#1331, #1563)."""
    html = page(
        "delivery_unknown",
        question_choices(
            "delivery_unknown", "failed", [], blocked="held", refusal=None
        ),
    )
    radios = re.findall(r'<input type="radio" name="found"[^>]*>', html)
    assert len(radios) == 3
    for radio in radios:
        assert 'disabled aria-describedby="reason-found-held"' in radio
    # The reason is said once, however many answers it holds.
    assert html.count('id="reason-found-held"') == 1
    assert "<form" not in html.split('id="delivery-state"')[0]


def test_no_question_for_a_failed_email_of_no_campaign():
    """A Failed notice or Ministry leader email is never sent again from
    its page (#2295, #2300): it asks nothing, so no answer is drawn
    unavailable, and nothing can be sent (#1562, #1563)."""
    choices = question_choices(
        "permanent_failure", "failed", ["note"], blocked=None, refusal=None, notice=True
    )
    assert choices == []
    html = page("permanent_failure", choices)
    assert "disabled" not in html.split('id="delivery-state"')[0]
    assert "<form" not in html.split('id="delivery-state"')[0]


@pytest.mark.parametrize(
    ("flags", "reason"),
    [
        (
            dict(current=False, archived=False, admitted=False, fresh=False),
            "no_campaign",
        ),
        (dict(current=True, archived=True, admitted=True, fresh=True), "archived"),
        (dict(current=True, archived=False, admitted=False, fresh=False), "busy"),
        (dict(current=True, archived=False, admitted=True, fresh=False), "stale"),
        (dict(current=True, archived=False, admitted=True, fresh=True), None),
    ],
)
def test_a_refusal_clearance_names_its_first_missing_condition(flags, reason):
    """The first condition a clearance lacks names why Clear is unavailable."""
    assert clear_blocked(**flags) == reason


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("no_campaign", "there is no current campaign"),
        ("archived", "the current campaign is archived"),
        ("busy", "the campaign is not accepting changes now"),
        ("stale", "up-to-date parish data from ParishSoft"),
    ],
)
def test_clear_is_unavailable_with_its_specific_reason(reason, words):
    """Clear stays in view, named by its specific reason (#1331)."""
    html = render_to_string(
        "stewardship/delivery-refusal.html",
        {
            "refusal": {"id": uuid4(), "family_duid": 1, "address": "a@b.org"},
            "can_clear": False,
            "clear_blocked": reason,
            "source": {"snapshot_id": uuid4(), "generation": 1},
        },
    )
    # The family's unavailable button: focusable, described by its reason
    # (UI-R-013, #2770).
    assert (
        '<button type="button" aria-disabled="true" '
        'aria-describedby="refusal-clear-unavailable"'
    ) in html
    assert 'id="refusal-clear-unavailable"' in html
    assert words in html
    assert "<textarea" not in html


def _review(groups=(), needed=0):
    """A Restore review with ``groups`` found and ``needed`` still to hold."""
    from django.utils import timezone

    now = timezone.now()
    return ReviewState(
        restore_id=uuid4(),
        runtime_version=1,
        backup_at=now,
        restored_at=now,
        mode="production",
        campaign_name="2054",
        campaign_state="active",
        listed=bool(groups),
        groups=tuple(groups),
        in_flight=0,
        needed=needed,
    )


GROUP = HeldGroup(uuid4(), "initial", None, unreviewed=2, reachable=2)


def _restore_page(review, *, refusal="", step=None):
    """The Restore review page as its view renders it."""
    return render_to_string(
        "stewardship/restore-review.html",
        {
            "review": review,
            "step": step or {},
            "release_ready": not refusal,
            "release_refusal": refusal,
            "page_url": "/admin/maintenance",
        },
    )


def test_release_while_a_campaign_change_runs_is_unavailable_with_why():
    """A running purge or campaign change, found on GET, holds Release (#1331)."""
    html = _restore_page(_review(), refusal="blocked")
    unavailable(html, "Release the site", "restore-release-reason")
    assert "a campaign change or a purge is still running" in html


def test_a_production_review_asks_for_emails_only_when_one_needs_a_hold():
    """With nothing to hold, Release the site is the one step named first,
    though Find stays offered; needed or found emails come first (#3961)."""
    first = "first find the emails that may have gone out"
    nothing = _restore_page(_review())
    assert first not in nothing and "There are no emails to decide on." in nothing
    assert "Find emails that may have gone out" in nothing
    for state in (_review(needed=2), _review([GROUP])):
        assert first in _restore_page(state)


@pytest.mark.parametrize(("count", "them"), [(1, "it"), (2, "them")])
def test_emails_in_hand_at_the_backup_are_settled_on_sent_mail(count, them):
    """The page names where they are settled, not a warning (#4195)."""
    said = f"after release, settle {them} on Sent mail."
    assert said in _restore_page(replace(_review(), in_flight=count))
    assert "on Sent mail." not in _restore_page(_review())


def test_restore_decisions_need_no_recent_sign_in():
    """Every decision and the release are available whatever the sign-in's age
    (#1547); a step refused because the session ended says so after the
    panel's controls."""
    page = _restore_page(_review([GROUP]))
    assert "restore-fresh-reason" not in page
    for label in ("Assume these were sent", "Send these again"):
        buttons = re.findall(rf"<button[^>]*>{label}</button>", page)
        assert buttons and all(" disabled" not in button for button in buttons)
    refused = _restore_page(
        _review([GROUP]), step={"refused": "signed_out", "panel": "release"}
    )
    assert 'data-restore-refused="signed_out"' in refused
    assert refused.index("Release the site") < refused.index(
        'data-restore-refused="signed_out"'
    )


def test_held_email_decisions_need_no_recent_sign_in():
    """The Held emails page offers its decisions the same way (#1547)."""
    held = HeldEmails(groups=(GROUP,))
    html = render_to_string(
        "stewardship/held-emails.html",
        {"held": held, "step": {}, "page_url": "/held"},
    )
    assert "restore-fresh-reason" not in html
    for label in ("Assume these were sent", "Send these again"):
        buttons = re.findall(rf"<button[^>]*>{label}</button>", html)
        assert buttons and all(" disabled" not in button for button in buttons)
