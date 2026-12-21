"""A schedule's email list tells look-alike emails apart and describes each (#446)."""

from html import unescape
from types import SimpleNamespace

import pytest

from parishkit.stewardship.accounts.campaign_mail import admits_test_mail
from parishkit.stewardship.accounts.schedule_forms import (
    Schedules,
    copy_name,
    copy_numbers,
    copy_suffix,
    email_choices,
    email_names,
    email_usage,
    excerpt,
    schedule_labels,
    schedule_order,
)

from .campaign_factory import campaign, schedule
from .content_factory import content

OWNER = campaign()


def emails():
    """Two reminder emails with the same subject and one initial invitation."""
    owner = OWNER["id"]
    return [
        content(owner, kind="email", slot="initial", subject="Invitation"),
        content(owner, kind="email", slot="reminder", subject="Please respond"),
        content(
            owner,
            kind="email",
            slot="reminder",
            subject="Please respond",
            text="A   second\nreminder  for {{ parish_name }}.",
        ),
    ]


def saved(rows):
    """An invitation and two reminders, each sending a saved email."""
    owner = OWNER["id"]
    initial, first, second = rows
    return [
        schedule(
            owner,
            kind="reminder",
            date="2054-10-20",
            template_version=first["id"],
            subject="Please respond",
        ),
        schedule(owner, template_version=initial["id"], subject="Invitation"),
        schedule(
            owner,
            kind="reminder",
            date="2054-10-10",
            template_version=first["id"],
            subject="Please respond",
        ),
    ]


def formset(templates, previous, **options):
    """The page's unbound formset."""
    return Schedules(
        prefix="schedules",
        previous=previous,
        templates=templates,
        campaign_id=OWNER["id"],
        campaign=OWNER["values"],
        **options,
    )


def test_schedule_labels_number_reminders_in_the_given_order():
    """The same names as the schedules table and Family email history."""
    rows = formset(emails(), saved(emails())).previous
    assert schedule_labels(rows) == [
        "Initial invitation",
        "Reminder 1",
        "Reminder 2",
    ]


def test_choices_say_who_sends_each_email_and_never_read_the_same():
    """Usage says who sends an email; its name tells look-alikes apart (#878)."""
    rows = emails()
    initial, first, second = rows
    labels = dict(email_choices(rows, {first["id"]: ["Reminder 1", "Reminder 2"]}))
    assert labels[first["id"]] == ("Please respond — sent by Reminder 1, Reminder 2")
    assert labels[second["id"]] == (
        "Please respond (copy 2) — not sent by any schedule"
    )
    assert labels[initial["id"]] == "Invitation — not sent by any schedule"


def test_email_names_number_only_a_shared_subject_of_one_type():
    """Two reminders share a subject; an invitation with it would not count.

    The later one in writing order reads "(copy 2)"; the first keeps its
    subject alone (#3421), and no name holds any part of an ID (#878).
    """
    rows = emails()
    initial, first, second = rows
    names = email_names(rows)
    assert names == {
        initial["id"]: "Invitation",
        first["id"]: "Please respond",
        second["id"]: "Please respond (copy 2)",
    }
    assert email_names([initial, first]) == {
        initial["id"]: "Invitation",
        first["id"]: "Please respond",
    }
    same = content(OWNER["id"], kind="email", slot="initial", subject="Please respond")
    assert email_names([same, first])[same["id"]] == "Please respond"


def test_copies_are_numbered_in_writing_order():
    """The order given is the order numbered, whatever the IDs (#3421)."""
    owner = OWNER["id"]
    rows = [
        content(owner, kind="email", slot="reminder", subject="Same") for _ in range(3)
    ]
    assert copy_numbers(rows) == {
        rows[0]["id"]: None,
        rows[1]["id"]: 2,
        rows[2]["id"]: 3,
    }
    backwards = list(reversed(rows))
    assert [email_names(backwards)[row["id"]] for row in backwards] == [
        "Same",
        "Same (copy 2)",
        "Same (copy 3)",
    ]


def test_a_copy_passes_over_a_name_another_subject_has():
    """Someone's own subject "Same (copy 2)" keeps that name to itself: the
    second "Same" is copy 3, whichever was written first (#3421)."""
    owner = OWNER["id"]
    first, second, typed = (
        content(owner, kind="email", slot="reminder", subject=subject)
        for subject in ("Same", "Same", "Same (copy 2)")
    )
    for order in ([first, second, typed], [typed, first, second]):
        assert email_names(order) == {
            first["id"]: "Same",
            second["id"]: "Same (copy 3)",
            typed["id"]: "Same (copy 2)",
        }


def test_deleting_a_copy_moves_only_later_ones_down():
    """Numbers stay dense: the first keeps its plain name, later ones close up.

    Deleting copy 2 of three makes copy 3 the new copy 2; deleting the
    first makes copy 2 the plain subject. Nothing before a deleted email
    changes its name.
    """
    owner = OWNER["id"]
    first, second, third = (
        content(owner, kind="email", slot="reminder", subject="Same") for _ in range(3)
    )
    assert email_names([first, third]) == {
        first["id"]: "Same",
        third["id"]: "Same (copy 2)",
    }
    assert email_names([second, third]) == {
        second["id"]: "Same",
        third["id"]: "Same (copy 2)",
    }
    assert email_names([first, second]) == {
        first["id"]: "Same",
        second["id"]: "Same (copy 2)",
    }


def test_copy_name_reads_the_subject_then_its_copy():
    """A first email is its subject; a later one adds "(copy N)"."""
    assert copy_name("Please respond", None) == "Please respond"
    assert copy_name("Please respond", 2) == "Please respond (copy 2)"
    assert str(copy_suffix(12)) == "(copy 12)"


def test_a_saved_reminder_offers_its_type_with_usage_labels():
    """Only reminder emails, labelled by the schedules that send them."""
    rows = emails()
    initial, first, second = rows
    schedules = formset(rows, saved(rows))
    reminder = schedules.forms[1]
    assert reminder.fields["template_version"].choices == [
        ("", "Choose a template"),
        (
            first["id"],
            "Please respond — sent by Reminder 1, Reminder 2",
        ),
        (
            second["id"],
            "Please respond (copy 2) — not sent by any schedule",
        ),
    ]


def test_options_carry_the_links_only_when_asked():
    """The page script reads each option's addresses, and nothing else (#2130)."""
    rows = emails()
    initial, first, second = rows
    plain = str(formset(rows, saved(rows)).forms[1]["template_version"])
    assert "data-edit-url" not in plain and "data-test-url" not in plain
    linked = unescape(
        str(formset(rows, saved(rows), email_links=True).forms[1]["template_version"])
    )
    assert f'data-test-url="/admin/campaign/content/test/{first["id"]}/"' in linked
    assert (
        f'data-edit-url="/admin/campaign/content/email/reminder/{first["id"]}/"'
        in linked
    )
    assert "data-used-by" not in linked and "data-excerpt" not in linked
    # The blank new row gets the same details, so a new schedule's choice is
    # described as well.
    blank = str(formset(rows, saved(rows), email_links=True).empty_form)
    assert "data-edit-url" in blank


def test_no_test_link_while_the_campaign_admits_no_test_mail():
    """A live campaign's options say why there is no test, not link one (#923)."""
    rows = emails()
    initial, first, second = rows
    linked = unescape(
        str(
            formset(rows, saved(rows), email_links=True, test_mail=False).forms[1][
                "template_version"
            ]
        )
    )
    assert "data-test-url" not in linked
    assert (
        'data-test-note="Test emails can be sent only while the campaign is being '
        'tested, or while live email delivery is paused."' in linked
    )
    # Editing the email still works, so its link stays.
    assert (
        f'data-edit-url="/admin/campaign/content/email/reminder/{first["id"]}/"'
        in linked
    )


@pytest.mark.parametrize(
    ("mode", "state", "paused", "expected"),
    [
        ("testing", "draft", False, True),
        ("testing", "scheduled", False, False),
        ("production", "active", False, False),
        ("production", "active", True, True),
        ("production", "scheduled", True, True),
        ("production", "closed", True, True),
        ("production", "archived", True, False),
        ("production", "draft", True, False),
    ],
)
def test_test_mail_follows_the_sql_admission(mode, state, paused, expected):
    """The page check mirrors stewardship_campaign_mail_live_v1's lifecycle part."""
    row = SimpleNamespace(state=state, delivery_paused=paused)
    assert admits_test_mail(mode, row) is expected


def test_excerpt_is_one_line_cut_at_a_word():
    """Long text is shortened without splitting a word."""
    assert excerpt("one\n\ntwo   three") == "one two three"
    assert excerpt("alpha beta gamma", limit=12) == "alpha beta …"
    assert excerpt(None) == ""
    # A cut never ends inside a placeholder.
    assert excerpt("Dear {{ family_name }} friend", limit=12) == "Dear …"
    assert excerpt("Dear {{ family_name }} friend", limit=24) == (
        "Dear {{ family_name }} …"
    )
    # A placeholder at the very start leaves only the ellipsis.
    assert excerpt("{{ family_name }} " + "word " * 30, limit=12) == "…"


def test_email_usage_names_senders_in_sending_order():
    """Each email maps to the schedules that send it, named as on the table."""
    rows = emails()
    usage = email_usage(sorted(saved(rows), key=schedule_order))
    initial, first, second = rows
    assert usage[initial["id"]] == ["Initial invitation"]
    assert usage[first["id"]] == ["Reminder 1", "Reminder 2"]
    assert second["id"] not in usage


def test_the_re_save_list_names_emails_by_copy(monkeypatch):
    """Go live and System health name a flagged email as its row does (#3421)."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import content_views

    row = {
        "subject": "Same",
        "name": "Same (copy 2)",
        "url": "/edit",
        "resave": SimpleNamespace(blocked=True),
    }
    emails = [{"label": "Reminder", "revisions": [row]}]
    monkeypatch.setattr(content_views, "catalog_entries", lambda *_: ([], emails))
    (flagged,) = content_views.resave_recommended(None, None)
    assert (flagged["label"], flagged["subject"]) == ("Reminder", "Same (copy 2)")
