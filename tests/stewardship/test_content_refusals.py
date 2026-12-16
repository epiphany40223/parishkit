"""A refused placeholder is named, placed and given its nearest match (#3268)."""

import pytest

from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.content_forms import GENERATE_LABEL, ContentForm
from parishkit.stewardship.accounts.content_refusals import (
    placeholder_problems,
    size_problem,
)
from parishkit.stewardship.accounts.schedule_email import ScheduleEmailForm
from parishkit.stewardship.web.content import MAX_TEXT_BYTES, PLACEHOLDERS

ACCESS = '<p><a href="{{ family_url }}">Open</a></p><p>Code: {{ family_code }}</p>'


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "<p>Dear {{ famly_name }}:</p>",
            "{{ famly_name }}, after “Dear”, isn't a placeholder. "
            "Did you mean {{ family_name }}?",
        ),
        (
            "<p>{{ Family Name }} and friends</p>",
            "{{ Family Name }}, before “and friends”, isn't a placeholder. "
            "Did you mean {{ family_name }}?",
        ),
        (
            "<p>{{ zzz }}</p>",
            "{{ zzz }} isn't a placeholder. Check its spelling, or remove it.",
        ),
        (
            '<p>Go <a href="{{ famly_url }}">here</a></p>',
            "{{ famly_url }} isn't a placeholder. Did you mean {{ family_url }}?",
        ),
        (
            "<p>Dear {{ family_name, welcome</p>",
            "{{, after “Dear”, has no match. A placeholder has two braces on each "
            "side, like {{ parish_name }}.",
        ),
        (
            "<p>{{ family_<strong>name</strong> }}</p>",
            "Part of a placeholder is bold, italic or a link on its own. Delete "
            "that placeholder and put it in again.",
        ),
        (
            "<p>One two three four five six seven eight {{ nme }}</p>",
            "{{ nme }}, after “four five six seven eight”, isn't a placeholder. "
            "Check its spelling, or remove it.",
        ),
    ],
)
def test_each_mistake_is_named_with_its_place(value, expected):
    """Which placeholder, the words beside it, and what was probably meant."""
    found = placeholder_problems(value, PLACEHOLDERS, html=True)
    assert [str(message) for message in found] == [expected]


def test_every_mistake_is_listed_once_in_order_and_no_endless_list():
    """Two mistakes are two sentences, a repeat is one, and five is enough."""
    value = "{{ a_name }} {{ zzz }} {{ a_name }}\n" + " ".join(
        "{{ q" + "q" * index + " }}" for index in range(9)
    )
    found = [str(message) for message in placeholder_problems(value, PLACEHOLDERS)]
    assert len(found) == 5 and found[0].startswith("{{ a_name }}")
    assert found[1].startswith("{{ zzz }}")


def email(**changes):
    """An invitation's posted fields."""
    return {
        "base_digest": "a" * 64,
        "subject": "Please answer",
        "html": ACCESS,
        "text": "",
        "generate_text": "on",
    } | changes


def test_an_invitation_says_its_mistake_and_what_is_missing_together():
    """Both at the writing area, in words, the summary linking there."""
    form = ContentForm(
        email(html='<p>{{ famly_name }} <a href="{{ family_url }}">Open</a></p>'),
        kind="email",
        slot="initial",
    )
    assert not form.is_valid() and list(form.errors) == ["html"]
    mistake, missing = form.errors["html"]
    assert "Did you mean {{ family_name }}?" in mistake
    assert missing == (
        "This text needs the Family's code ({{ family_code }}). Add it where the "
        "Family should see it."
    )
    errors = summary_errors(form)
    assert [error["field_id"] for error in errors] == ["content-editor-pane"] * 2
    assert all(error["message"].startswith("Email text: ") for error in errors)


def test_a_schedule_s_own_email_links_its_own_fields():
    """Its page has no writing area, so its HTML source is the place."""
    form = ScheduleEmailForm(
        {"subject": "Hi", "html": "<p>{{ zzz }}</p>", "generate_text": "on"},
        kind="email",
        slot="initial",
    )
    assert not form.is_valid()
    assert {error["field_id"] for error in summary_errors(form)} == {"id_html"}


def test_the_subject_and_the_plain_text_name_theirs_too():
    """Each at its own field; a subject with a line break keeps its rule."""
    form = ContentForm(
        email(subject="Hello {{ parsh_name }}"), kind="email", slot="initial"
    )
    assert not form.is_valid()
    assert "Did you mean {{ parish_name }}?" in form.errors["subject"][0]
    form = ContentForm(email(subject="Two\nlines"), kind="email", slot="initial")
    assert not form.is_valid() and "on one line" in form.errors["subject"][0]
    written = "{{ family_code }} {{ family_url }} {{ parsh_name }}"
    form = ContentForm(
        email(generate_text="", text=written), kind="email", slot="initial"
    )
    assert not form.is_valid() and list(form.errors) == ["text"]
    assert "Did you mean {{ parish_name }}?" in form.errors["text"][0]


def test_a_confirmation_names_the_code_it_cannot_carry():
    """Its refusal was about the whole email; now it is at the field."""
    form = ContentForm(
        email(html="<p>{{ family_code }}</p>"), kind="email", slot="confirmation"
    )
    assert not form.is_valid()
    assert form.errors == {"html": ["{{ family_code }} can't be used here. Remove it."]}


def test_a_text_too_long_says_by_how_much():
    """The limit is not a placeholder mistake, so it is not told as one."""
    assert str(size_problem("x" * (MAX_TEXT_BYTES + 1))) == (
        "This text is too long: 129 KB, and the most is 128 KB. Shorten it."
    )
    form = ContentForm(
        {"base_digest": "a" * 64, "html": "é" * 70000}, kind="page", slot="welcome"
    )
    assert not form.is_valid() and "137 KB" in form.errors["html"][0]


def test_the_refusals_name_the_box_as_it_is_labelled():
    """A refusal that sends a reader to the box uses its label."""
    form = ContentForm(email(text="Other words"), kind="email", slot="initial")
    assert not form.is_valid()
    assert str(GENERATE_LABEL) in form.errors["text"][0]
    assert str(form["generate_text"].label) == str(GENERATE_LABEL)
