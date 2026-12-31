"""Acknowledgments and typed reasons say why their action waits (#563).

These checks pin the markup the page script reads: which forms use the
complete gate (data-require-complete) so a reason or note of only spaces
counts as empty, the hint each control gives, and where each hint sits
(after the button, so it never moves a control above it). The typed
"Production" pattern must accept exactly what the server accepts. The
browser behavior itself is in browser/test_acknowledgment_hints.py.
"""

import re
from datetime import UTC, datetime
from types import SimpleNamespace as Value
from uuid import uuid4

import pytest
from django.template.loader import render_to_string

from .browser.delivery_components import components as delivery_components

NOW = datetime(2054, 10, 1, 12, tzinfo=UTC)
CAMPAIGN = Value(
    pk=uuid4(),
    active_configuration=Value(name="Annual census", starts_at=NOW, ends_at=NOW),
)


def delivery_page(path):
    """Render one synthetic Mail delivery component page by its path."""
    for name, template, context in delivery_components(NOW):
        if name == path:
            return render_to_string(f"stewardship/{template}.html", context)
    raise LookupError(path)


def tag(html, pattern):
    """The single opening tag matching ``pattern``."""
    (found,) = re.findall(pattern, html)
    return found


def hint_follows(html, button_label, hint_id):
    """Assert the button names the hint and the hint comes right after it."""
    button = tag(html, rf"<button[^>]*>{re.escape(button_label)}</button>")
    assert f'aria-describedby="{hint_id}"' in button
    after = html.split(button, 1)[1]
    assert after.startswith(
        f'<p class="help" id="{hint_id}" data-complete-hint hidden></p>'
    )


def cancel_review():
    """Render the Cancel go-live dialog's review, with its reason field."""
    inventory = dict.fromkeys(
        ("occurrences", "cancellable", "messages", "failed", "delivered", "blocking"),
        0,
    )
    return render_to_string(
        "stewardship/production-cancel-review.html",
        {"review": "synthetic", "inventory": inventory, "reason_max": 2000},
    )


def test_cancel_go_live_waits_for_a_reason():
    """The reason holds Apply in the Cancel go-live dialog, and posts with Apply.

    As the typed Production word (below), the review dialog's gate
    (data-review-require, ui-v1.js) reads the field's hint; the field names
    the dialog's Apply form. Apply is the acknowledgement that deleted
    Testing data cannot be restored, so there is no tick box (#1585 slice 5).
    """
    html = cancel_review()
    reason = tag(html, r'<input id="production-cancel-reason"[^>]*>')
    assert "data-review-require" in reason
    assert 'form="production-cancel-review-apply"' in reason
    assert 'name="reason"' in reason and "required" in reason
    assert 'maxlength="2000"' in reason
    assert 'data-missing-hint="Enter the reason for cancelling go-live."' in reason
    assert 'name="review" value="synthetic" data-review-preview' in html
    assert 'type="checkbox"' not in html


def test_cancel_go_live_names_the_leader_emails_its_counts_leave_out():
    """They belong to no campaign, so no count holds them, but mail dispatch
    cancels them once the mode has changed (#4146)."""
    assert (
        "Emails to Ministry leaders that have not been sent are cancelled too, "
        "soon afterwards, but aren't counted here."
    ) in cancel_review()


def test_cancel_go_live_says_what_becomes_of_codes_in_posted_letters():
    """The codes are kept and open the form in Testing (#4443): said before
    the caution, which stays the dialog's only one."""
    html = cancel_review()
    said = (
        "<p>If letters with Family codes are already posted, those codes then "
        "open the form in Testing mode. What a Family enters there is deleted "
        "when you go live again.</p>"
    )
    assert html.index(said) < html.index("data-irreversible-caution")
    assert html.count("data-irreversible-caution") == 1


@pytest.mark.parametrize("reason", ["Fix dates", " x ", "\tWrong start", "", "   "])
def test_the_reason_pattern_accepts_what_the_server_accepts(reason):
    """A reason of only spaces is empty, as the server's ``strip()`` says."""
    (pattern,) = re.findall(r'pattern="([^"]+)"', cancel_review())
    assert bool(re.fullmatch(pattern, reason)) == bool(reason.strip())


def test_delivery_resolutions_wait_for_a_note():
    """Every answer's form uses the gate, with a hint per form right after
    its button, whose line is reserved so it never moves the slot (#1563)."""
    html = delivery_page("/delivery")
    forms = re.findall(r'<form id="answer-[^>]*resolution/[^>]*>', html)
    assert len(forms) == 4 and all("data-require-complete" in form for form in forms)
    notes = re.findall(r'<textarea class="textarea" id="note-[^>]*>', html)
    assert len(notes) == len(forms)
    for note in notes:
        assert 'data-missing-hint="Enter the note."' in note, note
    for label, choice in (
        ("Mark as delivered", "sent"),
        ("Send it again", "resend"),
        ("Record as not sent", "not_sent"),
        ("Save note", "unsure"),
    ):
        hint = f"complete-hint-{choice}"
        button = tag(html, rf"<button[^>]*>{re.escape(label)}</button>")
        assert f'aria-describedby="{hint}"' in button
        after = html.split(button, 1)[1]
        assert after.startswith(
            f'<p class="help" id="{hint}" data-complete-hint="reserve"></p>'
        )


def test_mark_as_delivered_says_that_it_is_final():
    """In its own answer, as its neighbours say what follows them (#4366)."""
    html = delivery_page("/delivery")
    said = (
        "It counts as delivered and can&#x27;t be sent again. If you "
        "aren&#x27;t certain, choose “I can&#x27;t tell yet”."
    )
    assert html.replace("'", "&#x27;").count(said) == 1
    answer = html.split('<form id="answer-sent"', 1)[1].split("</form>", 1)[0]
    assert said in answer.replace("'", "&#x27;")


def test_refusal_removal_waits_for_a_note_and_its_tick():
    """Clear verified refusal uses the gate, with its hint after it."""
    html = delivery_page("/delivery-refusal")
    assert tag(html, r'<form method="post" action="[^"]*"[^>]*data-require-complete>')
    note = tag(html, r'<textarea class="textarea" id="verification-note"[^>]*>')
    assert 'data-missing-hint="Describe how you verified the mailbox."' in note
    box = tag(html, r'<input type="checkbox" name="verified"[^>]*>')
    assert 'data-missing-hint="Tick the box to confirm that you verified' in box
    hint_follows(html, "Clear verified refusal", "refusal-complete-hint")


def confirmation_page():
    """Render the Confirm Production dialog's review, with the word to type."""
    from parishkit.stewardship.campaigns.domain import Percentage

    readiness = Value(target_state="active", campaign=CAMPAIGN, observed_at=NOW)
    return render_to_string(
        "stewardship/go-live-confirm-review.html",
        {
            "review": "synthetic",
            "shown": Value(target="active", preview=Value(readiness=readiness)),
            "email_eligibility": Percentage(2, 3),
            "families": Value(messages=2),
            "report_messages": 1,
        },
    )


def test_confirm_production_waits_for_the_typed_word():
    """The typed field holds Apply in the dialog, and posts with Apply.

    The review dialog's gate (data-review-require, ui-v1.js) reads the
    field's hint; the field names the dialog's Apply form, so Apply posts it
    beside the signed review it carries.
    """
    html = confirmation_page()
    typed = tag(html, r'<input id="go-live-confirm-typed"[^>]*>')
    assert "data-review-require" in typed
    assert 'form="go-live-confirm-review-apply"' in typed
    assert 'name="typed"' in typed and "required" in typed
    assert 'data-missing-hint="Type Production exactly as shown to confirm."' in typed
    assert 'name="review" value="synthetic" data-review-preview' in html


@pytest.mark.parametrize(
    "typed",
    [
        "Production",
        " Production",
        "Production  ",
        "\tProduction\n",
        "production",
        "Productio",
        "Production!",
        "Pro duction",
        "",
        "  ",
    ],
)
def test_the_typed_pattern_accepts_what_the_server_accepts(typed):
    """The browser's pattern (anchored, as HTML anchors it) agrees with the
    server's ``typed.strip() == "Production"`` for ordinary input."""
    (pattern,) = re.findall(r'pattern="([^"]+)"', confirmation_page())
    assert bool(re.fullmatch(pattern, typed)) == (typed.strip() == "Production")
