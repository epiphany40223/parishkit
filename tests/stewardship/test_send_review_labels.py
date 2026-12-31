"""Reviews whose accept sends email name the send (#2549), without a database.

UX conventions, "Review dialog", an accept label that names a send: a
review or in-place confirmation whose accept sends email to people outside
the Admin portal says what it sends and how many, with the right singular
or plural, instead of Apply, and its last line names that label. Email
Ministry leaders (#2547, test_leader_emails) and Send to the rest (#2546,
test_family_send_rest) are pinned in their own tests; these are the rest.
"""

from datetime import UTC, datetime
from types import SimpleNamespace as Value

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.campaigns.domain import Percentage

from .test_prerequisite_gates import family_page


def bulk_review(kind="retry_failed", count=12, continuing=False, left_out=0):
    """Sent mail's bulk review answer for ``count`` emails of ``kind``."""
    review = Value(
        kind=kind,
        count=count,
        continuing=continuing,
        left_out=left_out,
        purposes=[],
        note="n",
        token="t",
    )
    return render_to_string(
        "stewardship/delivery-bulk-review.html", {"review": review, "view": []}
    )


@pytest.mark.parametrize(
    ("count", "continuing", "send"),
    [
        (1, False, "Send 1 email again"),
        (12, False, "Send 12 emails again"),
        (1, True, "Send 1 more email again"),
        (12, True, "Send 12 more emails again"),
        # Counts are grouped, as every count is (UX conventions, numbers).
        (1031, False, "Send 1,031 emails again"),
        (1031, True, "Send 1,031 more emails again"),
    ],
)
def test_send_again_accepts_with_the_send(count, continuing, send):
    """Send again's accept label names the send and its count, and the
    review's last line names that label instead of Apply."""
    text = bulk_review(count=count, continuing=continuing)
    assert f'data-review-title="{send}?"' in text
    assert f'data-review-accept="{send}"' in text
    assert f"<p>Nothing is sent until you choose {send}. Each email is then" in text
    assert "Apply" not in text
    # No sample: each email goes again as it was made, with its own code.
    assert "See the email" not in text


@pytest.mark.parametrize(
    ("left_out", "words"),
    [
        (0, None),
        (1, "1 selected email is left out: a change to the report or to Users"),
        (2, "2 selected emails are left out: a change to the report or to Users"),
    ],
)
def test_the_review_says_which_emails_it_leaves_out(left_out, words):
    """A report email whose recipient a waiting change removes is not sent (#4137)."""
    text = bulk_review(left_out=left_out)
    assert words in text if words else "left out" not in text


@pytest.mark.parametrize(
    ("count", "title"),
    [
        (1, "Record 1 email as not sent?"),
        (1031, "Record 1,031 emails as not sent?"),
    ],
)
def test_record_as_not_sent_sends_nothing_and_keeps_apply(count, title):
    """Record as not sent sends no email, so it keeps the dialog's Apply.
    It names the only proof: a copy missing from Sent is none."""
    text = bulk_review(kind="confirm_unsent", count=count)
    assert f'data-review-title="{title}"' in text
    assert "data-review-accept" not in text
    assert "Nothing changes until you choose Apply." in text
    assert "only when the Google Workspace email log shows" in text
    assert "missing from the Sent folder doesn't show it" in text


def confirm_review(target="active", messages=590, reports=0):
    """The Confirm Production dialog's review answer, with ``messages``
    Family emails and ``reports`` report emails due at once."""
    readiness = Value(
        target_state=target,
        campaign=Value(
            active_configuration=Value(starts_at=datetime(2054, 10, 1, tzinfo=UTC))
        ),
    )
    return render_to_string(
        "stewardship/go-live-confirm-review.html",
        {
            "review": "signed",
            "shown": Value(target=target, preview=Value(readiness=readiness)),
            "families": Value(messages=messages),
            "report_messages": reports,
            "email_eligibility": Percentage(9, 10),
        },
    )


@pytest.mark.parametrize(
    ("messages", "reports", "send"),
    [
        (1, 0, "Go live and send 1 email"),
        (1234, 0, "Go live and send 1,234 emails"),
        # Report emails go out at once too, possibly to outside addresses.
        (590, 8, "Go live and send 598 emails"),
        (0, 1, "Go live and send 1 email"),
    ],
)
def test_going_live_now_names_the_emails_it_sends(messages, reports, send):
    """Going live now with Family or report emails due at once names the
    send, counting both, as the dialog lists them; the review's last line,
    after the typed word, names it too."""
    text = confirm_review(messages=messages, reports=reports)
    assert f'data-review-accept="{send}"' in text
    assert f"<dt>Report emails due at once</dt><dd>{reports}</dd></dl>" in text
    line = f"<p>Nothing is sent until you choose {send}.</p>"
    assert text.index('id="go-live-confirm-typed"') < text.index(line)
    assert text.index(line) < text.index("data-review-preview")


@pytest.mark.parametrize(("target", "messages"), [("active", 0), ("scheduled", 5)])
def test_going_live_with_nothing_sent_at_apply_keeps_apply(target, messages):
    """A scheduled start, or one with no email due at once, sends nothing
    at Apply, so the dialog's Apply stays."""
    text = confirm_review(target=target, messages=messages)
    assert "data-review-accept" not in text
    assert "Nothing is sent until you choose" not in text


@pytest.mark.parametrize(
    ("target", "first"),
    [
        ("active", "Families can open the form and emails start being sent."),
        (
            "scheduled",
            "From the campaign start, Families can open the form and emails are sent.",
        ),
    ],
)
def test_the_caution_says_when_a_scheduled_campaign_opens(target, first):
    """Under "nothing is sent until then", the caution doesn't say that
    emails start being sent at once (#4443)."""
    text = confirm_review(target=target)
    assert ("nothing is sent until then" in text) is (target == "scheduled")
    caution = text.split("data-irreversible-caution", 1)[1].split("</p>", 1)[0]
    words = f"{first} This cannot be undone after the campaign starts."
    assert f">{words}<" in caution
    assert text.count("data-irreversible-caution") == 1


def held_preview(action="resend", reachable=12, inert=0, whole=False):
    """A held-email send's open preview (Restore review, Held emails): its
    confirm form's end, or the ``whole`` preview."""
    group = Value(
        definition_id=7,
        kind="initial",
        due_at=None,
        reachable=reachable,
        inert=inert,
        unreviewed=reachable + inert,
        settles=reachable + inert,
        assumed=0,
        resend=0,
        reason_id="reason-7",
        resend_blocked="",
    )
    text = render_to_string(
        "stewardship/components/held-email-groups.html",
        {
            "groups": [],
            "step": Value(group=group, group_action=action),
            "page_url": "/admin/maintenance",
            "after_release": True,
        },
    )
    if whole:
        return text
    # The confirm form's submit button, after the note's help.
    return text[text.index('id="restore-evidence-help"') :]


@pytest.mark.parametrize(
    ("reachable", "send"),
    [
        (1, "Send 1 email again"),
        (12, "Send 12 emails again"),
        (1031, "Send 1,031 emails again"),
    ],
)
def test_held_emails_send_again_names_the_send(reachable, send):
    """The send-again confirm says the send, as its preview's heading does,
    with the count grouped."""
    confirm = held_preview(reachable=reachable)
    assert f'data-submit-waits class="btn btn-primary">{send}</button>' in confirm
    assert f'<h3 tabindex="-1" data-in-place-focus>{send}</h3>' in held_preview(
        reachable=reachable, whole=True
    )
    assert "Confirm: send again" not in confirm


def test_held_emails_that_send_nothing_keep_their_confirm():
    """A send whose emails would none be sent now settles them, sending
    nothing, so it keeps Confirm: send again; assume keeps its own."""
    assert "Confirm: send again" in held_preview(reachable=0, inert=3)
    assume = held_preview(action="assume")
    assert "Confirm: assume sent" in assume and "Send 12" not in assume


@pytest.mark.parametrize(
    ("count", "send"), [(1, "Send 1 test email"), (3, "Send 3 test emails")]
)
def test_chosen_family_tests_name_the_send(count, send):
    """Try this email as real Families' Send names how many test emails it
    sends (#3227 D7)."""
    families = [
        {
            "name": "Sample",
            "called": "Sample",
            "duid": 1234 + n,
            "eligible": True,
            "label": "Ready",
            "remove": "Remove Sample",
        }
        for n in range(count)
    ]
    html = family_page(
        confirm=Value(preview=""),
        sendable=True,
        families=families,
    )
    assert f">{send}</button>" in html
    assert "Send test emails" not in html
