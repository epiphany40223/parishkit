"""Where ``{{ families_responded }}`` is offered, refused and filled in (#3261).

The count itself, its one instant per send and the dashboard's agreement are
in ``database/test_families_responded_postgresql.py``.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.content_forms import (
    ContentForm,
    counts_now,
    sample_render,
)
from parishkit.stewardship.accounts.content_schema import validate_content_records
from parishkit.stewardship.mail_layout import NOTICE_STYLE
from parishkit.stewardship.readiness_mail import (
    COUNT_NOTE,
    ReadinessMail,
    counted_text,
)
from parishkit.stewardship.reports import report_email_editor, responded
from parishkit.stewardship.responses.page_content import public_values
from parishkit.stewardship.web.content import (
    ADMIN_DIGEST_PLACEHOLDERS,
    FAMILY_CREDENTIAL_PLACEHOLDERS,
    FAMILY_SEND_PLACEHOLDERS,
    PLACEHOLDERS,
    SEND_ONLY_MESSAGE,
    SHARE_PLACEHOLDERS,
    names_placeholder,
    offered_placeholders,
    validate_admin_digest_content,
    validate_page_content,
    validate_receipt_content,
)

from . import test_family_send_rest as family_send_rest
from .campaign_factory import campaign
from .content_factory import content
from .report_samples import report
from .test_report_schedule import NEW_YORK

USED = "Families who have already responded: {{ families_responded }}."
ACCESS = "{{ family_code }} {{ family_url }}"
EMAILS = {("email", "initial"), ("email", "reminder")}
OTHERS = [("page", "welcome"), ("page", "thank_you"), ("email", "confirmation")]
REFUSED = (
    "families_responded works only in an Initial invitation or a Reminder. "
    "Remove it here."
)
NOTE = (
    "The number of Families that have responded is the count right now. "
    "Each send takes its own count when it starts."
)


def editor(kind, slot, **values):
    """The bound editor of one page or email whose text uses the count."""
    data = {
        "base_digest": "a" * 64,
        "subject": "Please respond",
        "html": f"<p>{USED} {ACCESS if kind == 'email' else ''}</p>",
        "generate_text": "on",
        "text": "",
    }
    if slot == "confirmation":
        data["html"] = f"<p>{USED}</p>"
    return ContentForm(data | values, kind=kind, slot=slot)


@pytest.mark.parametrize("identity", sorted(EMAILS))
def test_an_invitation_and_a_reminder_offer_it(identity):
    """Both accept it in every part; the invitation's 0 is never refused."""
    assert "families_responded" in offered_placeholders(*identity)
    form = editor(*identity)
    form.data["subject"] = USED
    assert form.is_valid(), form.errors
    assert USED in form.cleaned_data["prepared"].text


@pytest.mark.parametrize("identity", OTHERS)
def test_a_page_and_a_receipt_refuse_it_at_the_field_by_name(identity):
    """Neither belongs to a send, so there is no one number to show. Generated
    plain text is the HTML source's, so the sentence is said once."""
    assert "families_responded" not in offered_placeholders(*identity)
    # The receipt refuses the Family's code and link as well.
    receipt = identity == ("email", "confirmation")
    assert set(offered_placeholders(*identity)) == (
        PLACEHOLDERS
        - FAMILY_SEND_PLACEHOLDERS
        - (FAMILY_CREDENTIAL_PLACEHOLDERS if receipt else set())
    )
    form = editor(*identity)
    assert not form.is_valid()
    assert form.errors == {"html": [REFUSED]}
    # A placeholder that does not exist is named by its own refusal.
    form = editor(*identity, html="<p>{{ nothing }}</p>")
    assert not form.is_valid()
    assert "{{ nothing }} isn't a placeholder" in form.errors["html"][0]


@pytest.mark.parametrize("field", ["subject", "html", "text"])
def test_the_confirmation_refuses_it_at_each_field(field):
    """The subject, the HTML source and typed plain text each say it."""
    plain = {"subject": "Thank you", "html": "<p>Thanks</p>", "text": "Thanks"}
    form = editor("email", "confirmation", generate_text="", **plain | {field: USED})
    assert not form.is_valid()
    assert form.errors == {field: [REFUSED]}


def test_an_email_with_no_mail_type_yet_is_not_refused_for_it():
    """New scheduled email refuses its missing mail type itself."""
    form = editor("email", None)
    assert form.is_valid(), form.errors


@pytest.mark.parametrize(
    "uses,fields",
    [
        ({"subject": USED}, ["subject"]),
        ({"intro_html": f"<p>{USED}</p>", "intro_text": USED}, ["html"]),
        ({"intro_html": "<p>Hello</p>", "intro_text": USED}, ["text"]),
        ({"subject": USED, "intro_html": f"<p>{USED}</p>"}, ["subject", "html"]),
    ],
)
def test_a_report_email_refuses_it_at_each_field(uses, fields):
    """In the same words, not the general sentence about both parts."""
    found = report_email_editor.value_problems(
        report(**uses),
        saved=None,
        others=[],
        users=[],
        campaign=NEW_YORK,
        now=datetime(2026, 10, 20, 16, 0, tzinfo=UTC),
        sent=False,
    )
    assert [(field, error.messages) for field, error in found] == [
        (field, [REFUSED]) for field in fields
    ]
    assert str(SEND_ONLY_MESSAGE) == REFUSED


def test_no_other_text_accepts_it():
    """Applied configuration, reports and share options refuse it too."""
    assert not FAMILY_SEND_PLACEHOLDERS & (
        ADMIN_DIGEST_PLACEHOLDERS | SHARE_PLACEHOLDERS
    )
    for refuse in (validate_receipt_content, validate_admin_digest_content):
        for parts in ((USED, "", ""), ("", USED, ""), ("", "", USED)):
            with pytest.raises(ValueError):
                refuse(*parts)
    for parts in ((USED, ""), ("", USED)):
        with pytest.raises(ValueError):
            validate_page_content(*parts)
    parish = {"name": "Sample Parish", "website": "https://example.org", "phone": ""}
    owner = campaign()
    assert "families_responded" not in public_values(
        parish | {"phone": "+12125550100"}, owner["values"]
    )
    for kind, slot, accepted in (
        ("email", "reminder", True),
        ("email", "confirmation", False),
        ("page", "welcome", False),
    ):
        body = USED + (f" {ACCESS}" if accepted else "")
        options = {} if kind == "page" else {"subject": "Please respond"}
        row = content(
            owner["id"], kind=kind, slot=slot, html=f"<p>{body}</p>", text=body
        )
        row["values"] |= options
        document = {"sections": {"campaigns": [owner], "content": [row]}}
        if accepted:
            validate_content_records(document)
        else:
            with pytest.raises(Exception, match="onfiguration"):
                validate_content_records(document)


@pytest.mark.parametrize(
    "count,shown", [(0, "0"), (1, "1"), (212, "212"), (1234, "1,234")]
)
def test_a_sample_shows_the_count_now_in_every_part(monkeypatch, count, shown):
    """Grouped like every other number, the same in HTML and plain text."""
    asked = []
    monkeypatch.setattr(
        responded, "responded_now", lambda owner=None: asked.append(owner) or count
    )
    value = {"subject": USED, "html": f"<p>{USED}</p>", "text": USED}
    sample = sample_render(
        value, parish={"name": "Sample Parish"}, campaign=campaign()["values"]
    )
    expected = f"Families who have already responded: {shown}."
    assert sample == {
        "subject": expected,
        "html": f"<p>{expected}</p>",
        "text": expected,
    }
    assert asked == [None]


def test_a_sample_without_it_reads_no_count(monkeypatch):
    """Every other text's sample stays free of any query."""
    monkeypatch.setattr(responded, "responded_now", lambda *_: pytest.fail("read"))
    value = {"subject": None, "html": "<p>{{ campaign_name }}</p>", "text": "x"}
    assert sample_render(
        value, parish={"name": "Sample Parish"}, campaign=campaign()["values"]
    )


def test_the_count_is_never_marked_and_its_note_follows_the_legend(monkeypatch):
    """On a page the values filled in for each Family are marked (#3227 D19);
    the count is real, so it is not, and each has its own explanation."""
    monkeypatch.setattr(responded, "responded_now", lambda owner=None: 212)
    text = "{{ family_name }}: {{ families_responded }}"
    sample = sample_render(
        {"subject": text, "html": f"<p>{text}</p>", "text": text},
        parish={"name": "Sample Parish"},
        campaign=campaign()["values"],
        mark=True,
    )
    for marked in (sample["html"], sample["marked_subject"]):
        assert marked.count("<mark") == 1 and "</mark>: 212" in marked
    drawn = render_to_string(
        "stewardship/content-sample.html", {"sample": sample, "counts_now": True}
    )
    assert drawn.count(NOTE) == 1
    assert drawn.index("Highlighted") < drawn.index(NOTE) < drawn.index("<h3 ")


def test_a_page_says_what_the_number_in_its_sample_is():
    """Once, above the subject or above both of a review's samples, and only
    when a sample shows the number."""
    value = {"subject": USED, "html": "<p>Hello</p>", "text": "Hello"}
    plain = value | {"subject": "Please respond"}
    assert counts_now(None, plain, value) and not counts_now(None, plain)
    for used in (True, False):
        sample = render_to_string(
            "stewardship/content-sample.html", {"sample": value, "counts_now": used}
        )
        review = render_to_string(
            "stewardship/content-review.html",
            {"before": value, "after": plain, "counts_now": used, "label": "Reminder"},
        )
        rest = family_send_rest.region(
            {
                "rest_preview": family_send_rest.preview(
                    sample=value | {"counts_now": used}
                )
            }
        )
        for drawn, before in (
            (sample, "<h3 "),
            (review, "Current content"),
            (rest, "Subject:"),
        ):
            assert drawn.count(NOTE) == used
            assert not used or drawn.index(NOTE) < drawn.index(before)
    schedule = render_to_string(
        "stewardship/schedule-review.html",
        {"changes": [], "preview": "signed", "email": value, "counts_now": True},
    )
    assert schedule.count(NOTE) == 1


def test_a_test_email_says_what_its_number_is():
    """In both versions' test notice. The stored test keeps its closed
    fields, so the sentence is its plain text's first paragraph."""

    def sent(text):
        """The test's two versions, read back from what is stored."""
        mail = ReadinessMail(
            uuid4(),
            "office@example.org",
            "reply@example.org",
            "test@example.org",
            "Please respond",
            "<p>Responded: 212</p>",
            text,
        )
        message = ReadinessMail.from_payload(mail.payload()).message()
        return [part.get_content() for part in message.iter_parts()]

    plain, html = sent(counted_text("Responded: 212"))
    assert plain.index("made up.") < plain.index(COUNT_NOTE)
    assert plain.index(COUNT_NOTE) < plain.index("Responded: 212")
    notice = html.split(f'<td style="{NOTICE_STYLE}">')[1].split("</td>")[0]
    assert notice.endswith("in this sample are made up. " + COUNT_NOTE)
    assert COUNT_NOTE not in "".join(sent("Responded: 212"))


def test_names_placeholder_reads_whole_names_in_any_part():
    """Spacing does not matter, an absent subject is fine and text is not a use."""
    assert names_placeholder("families_responded", None, "{{families_responded}}")
    assert not names_placeholder("families_responded", None, "families_responded")
    assert not names_placeholder("family_name", "{{ all_family_member_names }}")


@pytest.mark.parametrize("slot,drawn", [("initial", True), ("reminder", False)])
def test_only_the_invitations_editor_holds_the_warning(slot, drawn):
    """Drawn hidden; the page script shows it while the text uses the count."""
    html = render_to_string(
        "stewardship/content-fields.html",
        {"form": ContentForm(kind="email", slot=slot), "visual": ""},
    )
    assert ("data-send-count-notice hidden" in html) is drawn
    assert ("the number is normally 0" in html) is drawn
