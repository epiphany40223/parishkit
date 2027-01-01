"""The shared review dialog of Admin editors (#750; UX conventions, "Review
dialog"): the markup ui-v1.js relies on, and the Users and New and Edit
scheduled email pages that use it.

The behaviour (focus, busy state, refusals, the return to the list) is
checked in real browsers (tests/stewardship/browser/test_review_dialog.py,
test_schedule_list.py) and the server's answers under PostgreSQL
(database/test_user_views_postgresql.py,
test_schedule_entry_postgresql.py).
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse

from parishkit.stewardship.accounts.integration_views import _unchecked
from parishkit.stewardship.accounts.user_changes import plan_changes
from parishkit.stewardship.accounts.user_views import TEST_VOIDED, review_lines

from .policy_factory import user

TEMPLATES = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/templates/stewardship"
)
DIALOG = "stewardship/components/confirm-dialog.html"


def caution(text, **context):
    """The family's irreversible caution saying ``text`` (UI-R-024), as the
    shared partial draws it."""
    return render_to_string(
        "parishkit/irreversible-caution.html", {"caution": text} | context
    )


def only_apply_form(text):
    """Whether an answer's one form is its own Apply ({% reviewapply %}).

    A review answer is a fragment for the dialog, never a page: its one
    form is the server-rendered Apply the dialog posts and the command
    line's post reads (AUTO-R-016).
    """
    return text.count("<form") == 1 and "data-review-apply-form" in text


def dialog(**values):
    """The review dialog as a page includes it."""
    return render_to_string(
        DIALOG,
        {
            "review": True,
            "dialog_id": "thing-review",
            "title": "Review thing",
            "apply_url": "/admin/things/",
            "outcome_id": "things-outcome",
            "fallback": "thing-form",
        }
        | values,
    )


def test_the_dialog_is_labelled_by_its_focusable_title():
    """aria-labelledby names the title, which takes focus (tabindex=-1)."""
    text = dialog()
    assert 'aria-labelledby="thing-review-title"' in text
    assert re.search(
        r'<h2 id="thing-review-title" tabindex="-1" data-review-title>', text
    )
    assert "Review thing" in text
    assert "<dialog " in text and "data-review-dialog" in text
    # Not the row-action dialog: no row-action wiring.
    assert "data-confirm-dialog" not in text and "data-confirm-form" not in text


def test_apply_posts_the_signed_preview_and_status_sits_below_the_buttons():
    """Apply and Cancel, then the reserved status line, then the refusal."""
    text = dialog()
    apply = re.search(r"<form ([^>]*)>(.*?)</form>", text, re.S)
    assert 'action="/admin/things/"' in apply.group(1)
    assert 'name="action" value="confirm"' in apply.group(2)
    # The review's own hidden fields (its preview) are added by the script.
    assert 'name="preview"' not in apply.group(2)
    actions = text.index('class="dialog-actions"')
    status = text.index('role="status" data-confirm-status')
    error = text.index('role="alert" data-confirm-error hidden')
    said = text.index('<p class="visually-hidden" role="status" data-confirm-said></p>')
    assert said < error
    assert text.index("data-review-body") < actions < status < error
    assert "Apply" in text[actions:status] and "Cancel" in text[actions:status]
    # Apply is the ordinary primary button, not the Delete dialog's danger.
    assert "button-danger" not in text


def test_the_end_state_names_the_page_and_its_status_line():
    """A return address for New and Edit; none means a redraw in place."""
    returning = dialog(return_url="/admin/users/")
    assert 'data-review-return="/admin/users/"' in returning
    assert 'data-review-outcome="things-outcome"' in returning
    assert 'data-review-return=""' in dialog()
    assert 'data-applied-at="Applied at {time}."' in returning


def test_the_row_action_dialog_is_unchanged():
    """Without review=True the include is still the Delete dialog (#879)."""
    text = render_to_string(
        DIALOG,
        {
            "dialog_id": "user-delete",
            "form_id": "user-actions",
            "title_many": "Delete {count} users?",
            "body": "Gone.",
            "accept": "Delete",
        },
    )
    assert "data-confirm-dialog" in text and 'data-confirm-form="user-actions"' in text
    assert "data-review-dialog" not in text and "data-review-body" not in text


# A button partial whose dialog its page includes instead: System health's
# action buttons (#1356), drawn in the region and in the polled copy alike,
# while the dialogs sit outside every region on the page.
DIALOG_PAGES = {
    "system-health-backup-button.html": "system-health.html",
    "system-health-debug-button.html": "system-health.html",
    # Finish switching on an integration's status line (#1568).
    "integration-summary.html": "integration-settings.html",
    # Send to the Testing recipient's dialog, which the directory and the
    # Timeline include (#3235; test_family_link_email.py checks both do).
    "family-link-email.html": "components/family-link-email-dialog.html",
    # Rename, in a dialog of the Family pages list (#1063).
    "own-page-rename.html": "page-order-list.html",
}


def test_every_review_form_names_a_review_dialog_on_its_page():
    """A form marked data-review-open names a review dialog its template
    (or, for a button partial, its page) includes, so the script never falls
    back to a native submission."""
    found = 0
    for path in sorted(TEMPLATES.rglob("*.html")):
        source = path.read_text(encoding="utf-8")
        if path.name in DIALOG_PAGES:
            source = (TEMPLATES / DIALOG_PAGES[path.name]).read_text(encoding="utf-8")
        for name in re.findall(
            r'<form [^>]*data-review-open="([\w-]+)"', path.read_text(encoding="utf-8")
        ):
            found += 1
            assert re.search(
                r'confirm-dialog\.html" with review=True dialog_id="'
                + re.escape(name)
                + '"',
                source,
            ), (path.name, name)
    assert found >= 2


def test_the_status_line_keeps_its_space_and_is_polite():
    """role=status, focusable, reserved, outside every in-place region."""
    text = render_to_string(
        "stewardship/components/review-outcome.html", {"outcome_id": "users-outcome"}
    )
    assert re.search(
        r'<p class="review-outcome" id="users-outcome" role="status" '
        r'tabindex="-1" data-review-outcome></p>',
        text,
    )
    # The Admin pages' shared parts (the classic sheet's copy went, #3076).
    css = (
        TEMPLATES.parents[1] / "static/stewardship/stewardship-parts.css"
    ).read_text()
    # The shared rule, not Campaign images' slot lines (.artwork-slot, #1410).
    rule = re.search(r"^\.review-outcome \{([^}]*)\}", css, re.M).group(1)
    assert "min-height" in rule and "white-space: nowrap" in rule
    # Above its tab's table region (#3146), outside it, so a redraw keeps the
    # line: where the reader acted.
    for key in ("users", "leaders", "emails"):
        source = (TEMPLATES / f"users-{key}.html").read_text(encoding="utf-8")
        line = source.index(f'review-outcome.html" with outcome_id="{key}-outcome"')
        assert source.count("<section id=") == 1
        assert line < source.index("<section id="), key


def access_warning(name, words):
    """The start of the warning notice, with its icon, that a user review
    gives the access note ``name`` (UI-R-024's exception, #3806)."""
    return (
        f'<p class="notice notice-warning" id="user-review-{name}">'
        '<svg class="icon" aria-hidden="true">'
        f'<use href="{static("parishkit/icons.svg")}#i-warning"/></svg>'
        f'<span class="notice-body">{words}'
    )


def review_fragment():
    """New user's review, as ``user_views._review`` draws it."""
    records = [user("admin@example.org", "administrator", "Admin, Ada")]
    (change,), _patch = plan_changes(
        records, [{"email": "new@example.org", "name": "Smith, Ann", "role": "staff"}]
    )
    return render_to_string(
        "stewardship/user-review.html",
        {"change": change, "lines": [], "preview": "signed"},
    )


def test_the_user_review_is_a_fragment_for_the_dialog():
    """No page, form, heading 1 or second-screen link: the dialog's body."""
    text = review_fragment()
    assert "data-review-answer" in text
    assert 'data-review-done="User added."' in text
    assert re.search(r'name="preview" value="signed" data-review-preview', text)
    assert only_apply_form(text) and "<h1" not in text and "<html" not in text
    # Apply posts to Users, not to New user, where Review posted.
    assert 'id="user-review-apply" method="post" action="/admin/users/"' in text
    assert "Return to" not in text and "Cancel" not in text


def test_granting_family_pledges_is_in_the_dialogs_description():
    """Granting the designation says what it shows, in a warning notice that
    the dialog's description names (UI-R-024's exception, #3806), not the
    irreversible caution; a review without it has no note."""
    records = [user(), user("ann@example.org", "staff", "Smith, Ann")]
    (change,), _patch = plan_changes(
        records, [{"id": records[1]["id"], "pledges": True}]
    )
    text = render_to_string(
        "stewardship/user-review.html",
        {"change": change, "lines": review_lines(change), "preview": "signed"},
    )
    assert access_warning("pledges", "This person will see each Family") in text
    assert "data-irreversible-caution" not in text
    assert 'data-review-describedby="user-review-summary user-review-pledges"' in text
    assert "notice" not in review_fragment()


def test_a_change_that_voids_the_test_email_says_so_in_the_description():
    """A plain note that the dialog's description names (#4500); without it, neither."""
    records = [user("admin@example.org", "administrator", "Admin, Ada")]
    (change,), _patch = plan_changes(
        records, [{"email": "new@example.org", "name": "Smith, Ann", "role": "staff"}]
    )
    text = render_to_string(
        "stewardship/user-review.html",
        {"change": change, "preview": "signed", "test_voided": TEST_VOIDED},
    )
    assert f'<p class="notice" id="user-review-test">{TEST_VOIDED}</p>' in text
    assert 'data-review-describedby="user-review-summary user-review-test"' in text
    assert "user-review-test" not in review_fragment()


def test_new_user_confirms_without_repeating_the_form():
    """New user's Review is a confirmation (#1356): one sentence the dialog
    names as its description, and none of the form's values; making the
    person an Administrator adds its warning notice, named in the description
    (UI-R-024's exception, #3806)."""
    text = review_fragment()
    assert '<p id="user-review-summary">This adds the user' in text
    assert "new@example.org" not in text and "Smith, Ann" not in text
    assert "Staff" not in text and "(none)" not in text and "<table" not in text
    records = [user("admin@example.org", "administrator", "Admin, Ada")]
    (change,), _patch = plan_changes(
        records,
        [{"email": "new@example.org", "name": "Smith, Ann", "role": "administrator"}],
    )
    granted = render_to_string(
        "stewardship/user-review.html", {"change": change, "preview": "signed"}
    )
    warning = access_warning("administrator", "This makes the person an Administrator")
    assert warning in granted
    assert "data-irreversible-caution" not in granted
    assert (
        'data-review-describedby="user-review-summary user-review-administrator"'
        in granted
    )
    assert 'data-review-describedby="user-review-summary"' in text
    source = (TEMPLATES / "user-entry.html").read_text(encoding="utf-8")
    assert 'translate "Add the user" %}{% endbutton %}' in source
    assert 'translate "Add this user?" as review_title' in source
    assert 'describedby="user-review-summary" %}' in source


def test_new_user_says_that_no_email_goes_and_where_to_sign_in(settings):
    """#4330: the address is the configured one, as text, and is absent while
    none is configured; a change of a saved user says nothing of it."""
    from parishkit.stewardship.accounts.user_views import sign_in_address

    settings.STEWARDSHIP_PUBLIC_ORIGIN = "https://stewardship.parish.example/"
    address = sign_in_address()
    assert address == "https://stewardship.parish.example/admin/"
    records = [user(), user("ann@example.org", "staff", "Smith, Ann")]
    (new,), _patch = plan_changes(
        records, [{"email": "new@example.org", "name": "Smith, Ann"}]
    )
    (edited,), _patch = plan_changes(
        records, [{"id": records[1]["id"], "name": "Jones, Ann"}]
    )

    def drawn(change, **context):
        """The dialog's body for ``change``, with its lines as the view gives."""
        lines = review_lines(change) if change.operation == "update" else []
        return render_to_string(
            "stewardship/user-review.html",
            {"change": change, "lines": lines, "preview": "signed"} | context,
        )

    text = drawn(new, sign_in_address=address, leads_none=True)
    assert (
        "They get no invitation by email: tell them to sign in at "
        f'<strong class="portal-address">{address}</strong> with the Google '
        "Account for the address you entered.</p>"
    ) in text
    assert f'href="{address}' not in text
    # A Ministry leader who leads nothing: Staff may be what was meant.
    assert "choose Cancel, then Staff. If they lead a Ministry" in text
    assert "invitation" not in drawn(edited, sign_in_address=address)
    settings.STEWARDSHIP_PUBLIC_ORIGIN = ""
    assert sign_in_address() == ""
    assert "tell them to sign in to this portal with" in drawn(new)


@pytest.mark.parametrize(
    ("before", "after", "ends"),
    [
        ("staff", "ministry_leader", True),
        ("administrator", "ministry_leader", True),
        ("administrator", "staff", False),
        ("ministry_leader", "staff", False),
        (None, "ministry_leader", False),
    ],
)
def test_a_user_made_a_ministry_leader_leaves_the_report_emails(before, after, ends):
    """No report email goes to a Ministry leader, so the review says so (#4372)."""
    records = [user()]
    if before:
        records.append(user("ann@example.org", before, "Smith, Ann"))
        entry = {"id": records[1]["id"], "role": after}
    else:
        entry = {"email": "ann@example.org", "name": "Smith, Ann", "role": after}
    (change,), _patch = plan_changes(records, [entry])
    text = render_to_string(
        "stewardship/user-review.html",
        {"change": change, "lines": review_lines(change), "preview": "signed"},
    )
    said = "Report emails no longer go to this person as a user.</p>"
    assert (said in text) is ends


def test_edit_user_is_a_compact_review_of_each_changed_field():
    """Edit user (class A2, #1356): one "Field: old → new" line per changed
    field, the lines describing the dialog; no table and no email heading.
    The Administrator removal note stays plain (UI-R-024), and an unchanged
    field has no line."""
    records = [user(), user("ann@example.org", "administrator", "Smith, Ann")]
    (change,), _patch = plan_changes(
        records, [{"id": records[1]["id"], "name": "Jones, Ann", "role": "staff"}]
    )
    # An Administrator made Staff no longer holds Family pledges (#3018).
    assert review_lines(change) == [
        {"label": "Name", "before": "Smith, Ann", "after": "Jones, Ann"},
        {"label": "Role", "before": "Administrator", "after": "Staff"},
        {"label": "Family pledges", "before": "Always", "after": "No"},
    ]
    text = render_to_string(
        "stewardship/user-review.html",
        {"change": change, "lines": review_lines(change), "preview": "signed"},
    )
    assert '<ul class="compact-review" id="user-review-summary">' in text
    assert "Smith, Ann" in text and "Jones, Ann" in text
    assert "<table" not in text and "<h3" not in text and "ann@example.org" not in text
    assert '<p class="notice">This person is no longer an Administrator' in text
    assert "Nothing changes until" not in text
    (renamed,), _patch = plan_changes(
        records,
        [{"id": records[1]["id"], "name": "Jones, Ann", "role": "administrator"}],
    )
    assert [line["label"] for line in review_lines(renamed)] == ["Name"]
    source = (TEMPLATES / "user-entry.html").read_text(encoding="utf-8")
    assert 'translate "Save" %}{% endbutton %}' in source
    assert 'translate "Save this user change?" as review_title' in source
    assert 'describedby="user-review-summary" %}' in source


def test_the_leader_review_offers_apply_only_with_someone_to_import():
    """Nobody to import: no preview, so the dialog shows no Apply."""
    leader = {
        "email": "ann@example.org",
        "name": "Jones, Ann",
        "member_duid": 901,
    }
    some = render_to_string(
        "stewardship/user-leader-import.html",
        {"added": [leader], "skipped": [], "preview": "signed", "limit": 100},
    )
    assert "data-review-answer" in some and "data-review-preview" in some
    assert 'data-review-done="1 leader imported at {time}."' in some
    assert 'data-review-title="Import 1 Ministry leader?"' in some
    assert "data-review-refresh" not in some
    assert only_apply_form(some) and "<h1" not in some
    none = render_to_string(
        "stewardship/user-leader-import.html",
        {"added": [], "skipped": [], "preview": None, "limit": 100},
    )
    assert "Nobody to import" in none and "data-review-preview" not in none
    # Closing it brings the lists up to date in place (#2419), with the
    # dialog's own title.
    assert "data-review-refresh" in none and "data-review-title" not in none
    assert "Closing this brings the lists up to date." in none
    assert "reload" not in none


def test_importing_every_ticked_leader_is_a_confirmation():
    """Import selected with nobody skipped or left over (#1356): the
    question and sentence the dialog takes, the signed preview, and none of
    the ticked rows."""
    leaders = [
        {"email": f"{name}@example.org", "name": name, "member_duid": 900 + number}
        for number, name in enumerate(("ann", "bob"))
    ]
    text = render_to_string(
        "stewardship/user-leader-import.html",
        {
            "added": leaders,
            "skipped": [],
            "preview": "signed",
            "limit": 100,
            "confirmation": True,
        },
    )
    assert 'data-review-title="Import 2 Ministry leaders?"' in text
    assert 'data-review-describedby="leader-import-summary"' in text
    assert (
        '<p id="leader-import-summary">This adds the 2 chosen leaders as users '
        "with the role Ministry leader.</p>" in text
    )
    assert 'name="preview" value="signed" data-review-preview' in text
    assert "ann@example.org" not in text and "<table" not in text


def test_new_and_edit_user_review_in_the_dialog_and_return_to_users():
    """The entry form opens user-review; Apply posts to Users, then returns."""
    source = (TEMPLATES / "user-entry.html").read_text(encoding="utf-8")
    assert 'id="user-entry-form" data-review-open="user-review"' in source
    assert re.search(
        r'review=True dialog_id="user-review" title=review_title '
        r"apply_url=apply_url return_url=list_url "
        r'outcome_id="users-outcome"',
        source,
    )
    # The leader import stays on Users and redraws in place: no return.
    users = (TEMPLATES / "users-leaders.html").read_text(encoding="utf-8")
    include = re.search(r'review=True dialog_id="leader-review"[^%]*%', users).group(0)
    assert "return_url" not in include and 'outcome_id="leaders-outcome"' in include


def test_the_dialog_body_is_a_focusable_region_named_by_the_title():
    """A long review with nothing else to focus can still be scrolled by
    keyboard (axe's scrollable-region-focusable)."""
    assert re.search(
        r'<div class="dialog-body" tabindex="0" role="region" '
        r'aria-labelledby="thing-review-title" data-review-body>',
        dialog(),
    )


def schedule_fragment(changes, *, new=True, blocking=0):
    """New or Edit scheduled email's review, as the view answers it."""
    return render_to_string(
        "stewardship/schedule-review.html",
        {
            "campaign": {"active_configuration": {"name": "Stewardship 2054"}},
            "changes": changes,
            "window_changes": {},
            "blocking": blocking,
            "preview": None if blocking else "signed",
            "new": new,
        },
    )


def scheduled(operation="add", **impact):
    """One schedule change as build_preview describes it (no schedules)."""
    return {
        "label": "Reminder",
        "operation": operation,
        "before": None,
        "after": None,
        "impact": impact,
    }


def test_the_schedule_review_is_a_fragment_for_the_dialog():
    """Headings under the dialog's title, the signed preview, and the line
    the list starts its status with; no page, form or second-screen link."""
    text = schedule_fragment([scheduled()])
    assert "data-review-answer" in text
    assert 'data-review-done="Scheduled email added."' in text
    assert re.search(r'name="preview" value="signed" data-review-preview', text)
    assert "<h3>Reminder — Add</h3>" in text and "<h4>Current schedule</h4>" in text
    assert only_apply_form(text) and "<h1" not in text and "<h2" not in text
    # Apply posts to Dates and mail schedules, where every schedule applies.
    assert (
        'id="schedule-review-apply" method="post" action="/admin/campaign/schedules/"'
        in text
    )
    assert "Return to" not in text and "Apply all changes" not in text
    repeated = schedule_fragment([scheduled() for _ in range(30)])
    assert repeated.count("Reminder — Add") == 30
    assert 'data-review-done="30 reminders added."' in repeated
    edited = schedule_fragment([scheduled("update")], new=False)
    assert 'data-review-done="Scheduled email changed."' in edited


def test_a_one_time_new_schedule_confirms_without_repeating_the_form():
    """New scheduled email adding one schedule that sends once is a
    confirmation (#1356): it names its own question and sentence, which the
    dialog takes for this answer, and lists no schedule or counts. A Repeat,
    a recurring schedule or an Edit is not."""
    from parishkit.stewardship.accounts.schedule_entry_views import _sends_once

    once = scheduled() | {"after": {"date": "2054-10-15"}}
    reviewed = {
        "changes": [once],
        "window_changes": {},
        "series": [],
        "blocking": 0,
        "preview": "signed",
    }
    assert _sends_once(reviewed, None)
    assert not _sends_once(reviewed | {"changes": [once, once]}, None)
    recurring = scheduled() | {"after": {"date": None}}
    assert not _sends_once(reviewed | {"changes": [recurring]}, None)
    assert not _sends_once(
        reviewed | {"changes": [once | {"operation": "update"}]}, None
    )
    assert not _sends_once(reviewed | {"window_changes": {"end_date": 1}}, None)
    assert not _sends_once(reviewed | {"series": [{"id": "x"}]}, None)
    text = render_to_string(
        "stewardship/schedule-review.html",
        {"changes": [once], "preview": "signed", "new": True, "confirmation": True},
    )
    assert re.search(
        r'<div data-review-answer data-review-done="Scheduled email added." '
        r'data-review-title="Add this scheduled email\?" '
        r'data-review-describedby="schedule-review-summary">',
        text,
    )
    assert '<p id="schedule-review-summary">This schedules the email' in text
    assert 'name="preview" value="signed" data-review-preview' in text
    assert "Current schedule" not in text and "Reminder — Add" not in text
    source = (TEMPLATES / "schedule-entry.html").read_text(encoding="utf-8")
    assert 'translate "Add the scheduled email" %}' in source


def test_only_a_schedule_that_has_sent_says_sent_email_is_not_recalled():
    """The not-recalled notice shows only when build_preview counts email
    the changed schedules already sent (R40b): never for a future send."""
    notice = "Email already sent cannot be recalled."
    assert notice not in schedule_fragment([scheduled("update")], new=False)
    sent = render_to_string(
        "stewardship/schedule-review.html",
        {
            "changes": [scheduled("update", delivered=3)],
            "delivered": 3,
            "preview": "signed",
        },
    )
    assert caution(notice) in sent


def test_delete_marks_only_a_schedule_that_has_sent_for_its_caution():
    """Delete scheduled email's caution is for sent email only (R40b): a
    row's Delete is marked data-confirm-caution only with sent email, and
    the dialog's caution starts hidden for ui-v1.js to show for marked
    rows. Without caution_marked, a dialog's caution is always said, and is
    in the dialog's description; a hidden one is not, so it is not heard.
    Either way it is the family's irreversible caution (UI-R-024)."""
    from django.template import Context, Template

    actions = Template(
        "{% load stewardship %}{% table_actions name='Reminder 1' delete='x' "
        "confirm='schedule-delete' field='schedule_id' caution=sent %}"
    )
    assert "data-confirm-caution" in actions.render(Context({"sent": 4}))
    assert "data-confirm-caution" not in actions.render(Context({"sent": 0}))
    marked = render_to_string(
        DIALOG,
        {"dialog_id": "schedule-delete", "caution": "Never.", "caution_marked": True},
    )
    drawn = caution("Never.", caution_id="schedule-delete-caution")
    assert f"<div data-confirm-caution-marked hidden>{drawn}</div>" in marked
    assert 'aria-describedby="schedule-delete-body"' in marked
    plain = render_to_string(DIALOG, {"dialog_id": "x", "caution": "Never."})
    assert caution("Never.", caution_id="x-caution") in plain
    assert "data-confirm-caution-marked" not in plain
    assert 'aria-describedby="x-body x-caution"' in plain
    none = render_to_string(DIALOG, {"dialog_id": "x", "warning": True})
    assert 'aria-describedby="x-body x-warning"' in none
    source = (TEMPLATES / "schedule-settings.html").read_text(encoding="utf-8")
    assert "{% if row.delivered %} data-confirm-caution{% endif %}" in source
    assert "caution=row.delivered %}" in source


def test_a_dialogs_plain_note_is_a_plain_notice():
    """A note that is not about what cannot be undone (Sign out sessions'
    "They can sign in again…", Delete email's "Email already sent is never
    changed…") is the dialog's plain_note: the plain notice it was before
    #3050, never the irreversible caution's warning look (UI-R-024)."""
    html = render_to_string(DIALOG, {"dialog_id": "x", "plain_note": "Still fine."})
    assert '<p class="notice">Still fine.</p>' in html
    assert "data-irreversible-caution" not in html
    for page, words in (
        ("signed-in-sessions.html", "They can sign in again with Google"),
        ("content-emails.html", "Email already sent is never changed."),
    ):
        source = (TEMPLATES / page).read_text(encoding="utf-8")
        assert words in source and "plain_note=plain_note" in source, page
        assert "caution=" not in source, page


def test_a_blocked_schedule_review_offers_no_apply():
    """Sends in progress block the change: the reason, and no preview."""
    text = schedule_fragment([scheduled("update", blocking=2)], new=False, blocking=2)
    assert "Sends blocking the change: 2" in text
    assert "data-review-preview" not in text
    # The page the message names is linked (navigation rule 6, #521).
    assert f'<a href="{reverse("admin:deliveries")}">Sent mail</a>' in text


def test_new_and_edit_scheduled_email_review_in_the_dialog():
    """The entry form is gated on a change and opens schedule-review; Apply
    posts to Dates and mail schedules, then returns there to its line.

    Inside the campaign wizard the form saves directly instead (#1404 PR
    4b), with the same change gate.
    """
    source = (TEMPLATES / "schedule-entry.html").read_text(encoding="utf-8")
    assert re.search(
        r'id="schedule-entry-form" data-schedule-entry \{% if direct %\}'
        r"data-direct-save [^\n]*?"
        r'\{% else %\}data-review-open="schedule-review"\{% endif %\} '
        r'data-require-change="base_digest"',
        source,
    )
    assert re.search(
        r'review=True dialog_id="schedule-review" title=review_title '
        r"apply_url=apply_url return_url=list_url "
        r'outcome_id="schedules-outcome"',
        source,
    )
    assert "data-unchanged-hint data-idle" in source
    listing = (TEMPLATES / "schedule-settings.html").read_text(encoding="utf-8")
    assert 'review-outcome.html" with outcome_id="schedules-outcome"' in listing


def test_a_confirmation_is_described_by_its_sentence():
    """A confirmation (#1356) names its one-sentence summary as the dialog's
    description, and a page whose own address cannot be read once the change
    applies redraws from Apply's answer; an ordinary review does neither."""
    text = dialog(describedby="thing-summary", redraw_answer=True)
    assert 'aria-describedby="thing-summary"' in text
    assert 'data-review-redraw="answer"' in text
    plain = dialog()
    assert "aria-describedby" not in plain and "data-review-redraw" not in plain


def test_create_the_campaign_confirms_without_repeating_the_form():
    """Create the campaign's Review is a confirmation (#1356): its form's
    button carries the action's label, and its fragment holds the summary the
    dialog names, the server's page-and-email count and the signed preview,
    and no changed values."""
    page = (TEMPLATES / "campaign-create.html").read_text()
    assert 'data-review-open="campaign-create-review"' in page
    assert 'describedby="campaign-create-summary"' in page
    assert "redraw_answer=True" in page
    assert 'translate "Review changes"' not in page
    assert 'translate "Create the campaign and continue" %}{% endbutton %}' in page
    fragment = render_to_string(
        "stewardship/campaign-create-review.html",
        {"review": {"content": 1, "preview": "signed", "next_url": "/next/"}},
    )
    assert re.search(r'<div data-review-answer data-review-done="[^"]+"', fragment)
    # Once applied, the dialog opens the next Campaign setup step (#1404).
    assert (
        'data-review-return="/next/" data-review-return-outcome="campaign-step-outcome"'
        in fragment
    )
    assert '<p id="campaign-create-summary">' in fragment
    assert "It starts with 1 page or email in the default text." in fragment
    assert 'name="preview" value="signed" data-review-preview' in fragment
    assert "Current" not in fragment and "Proposed" not in fragment


def artwork_fragment(removing):
    """Campaign images' review fragment: a removal, or a staged upload."""
    from types import SimpleNamespace
    from uuid import UUID

    asset = SimpleNamespace(pk=UUID(int=1), label="section", width=256, height=256)
    return render_to_string(
        "stewardship/artwork-review.html",
        {
            "review": {
                "removing": removing,
                "slot": "welcome",
                "bundle": UUID(int=2),
                "asset": None if removing else asset,
                "label": "Welcome page icon",
                "preview": "signed",
            }
        },
    )


def test_removing_a_campaign_image_is_a_confirmation():
    """Remove this image is a confirmation (#1356): the answer names its own
    question and its one sentence, which describes the dialog, and drops the
    fixed "nothing changes" line. An upload keeps the dialog's own title,
    since the staged image is new (class C)."""
    removal = artwork_fragment(True)
    assert 'data-review-title="Remove this image?"' in removal
    assert 'data-review-describedby="artwork-review-summary"' in removal
    assert (
        '<p id="artwork-review-summary">Welcome page icon: Families will see no'
        " image there until you upload a new one.</p>"
    ) in removal
    assert "Nothing changes until" not in removal
    assert 'name="preview" value="signed" data-review-preview' in removal
    upload = artwork_fragment(False)
    assert "data-review-title" not in upload and "artwork-review-summary" not in upload
    assert "not yet in use" in upload


def test_apply_may_post_another_action_and_a_drawn_refusal_is_shown():
    """Apply posts "confirm" unless the page names another action
    (apply_action, System health's steps, #1356), and a refusal the server
    draws (data-review-refusal) is shown as drawn, step-up included."""
    assert 'name="action" value="confirm"' in dialog()
    named = dialog(apply_action="debug_off_confirm")
    assert 'name="action" value="debug_off_confirm"' in named
    script = (TEMPLATES.parents[1] / "static/stewardship/ui-v1.js").read_text()
    assert '.querySelector("[data-review-refusal]")' in script
    assert "text: refusalMarkup(text) || refusalText(response.status, text)," in script
    # Review, Apply, a key confirmation's Apply (#1568) and a two-step
    # review's second step (#2419).
    assert len(re.findall(r"[^\w]answerRefusal\(answer\)", script)) == 4
    # Redrawn from Apply's answer itself, without reading the page again.
    assert 'data-review-redraw="body"' in dialog(redraw_body=True)
    assert 'dialog.dataset.reviewRedraw === "body"' in script


def test_the_compact_review_draws_one_line_per_changed_field():
    """A compact review (#1356, class A2): "Field: old → new" per change, the
    arrow hidden from screen readers, which hear "old, becomes new"; a line
    with no old value draws the new one alone; values are escaped."""
    text = render_to_string(
        "stewardship/components/compact-review.html",
        {
            "summary_id": "thing-summary",
            "changes": [
                {"label": "Role", "before": "Staff", "after": "Ministry leader"},
                {"label": "Added", "before": None, "after": "<b>Stock</b>"},
            ],
        },
    )
    assert text.startswith('<ul class="compact-review" id="thing-summary">')
    assert (
        '<li><span class="compact-review-field">Role:</span> Staff '
        '<span aria-hidden="true">→</span><span class="visually-hidden">, '
        "becomes</span> Ministry leader</li>"
    ) in text
    assert (
        '<li><span class="compact-review-field">Added:</span> '
        "&lt;b&gt;Stock&lt;/b&gt;</li>"
    ) in text
    assert text.count("<li>") == 2 and "<table" not in text


def share_option(identity, label, free_text=False, short=None):
    """One saved share option, as the campaign's values hold it."""
    option = {"id": identity, "label": label, "free_text": free_text}
    return option | ({"short_label": short} if short else {})


def test_share_options_review_names_short_label_changes():
    """A set, changed or cleared short label (#1569) is its own line, and an
    added option's short label follows its Added line."""
    from parishkit.stewardship.accounts.option_editing import option_changes

    before = [
        share_option("a", "Check"),
        share_option("b", "Online", short="Web"),
        share_option("c", "Stock", short="Shares"),
    ]
    after = [
        share_option("a", "Check", short="Bank"),
        share_option("b", "Online"),
        share_option("c", "Stock", short="Stock gift"),
        share_option("n", "Envelopes", short="Envelopes"),
    ]
    assert [
        (str(line["label"]), line["before"], str(line["after"]))
        for line in option_changes(before, after)
    ] == [
        ("Short label for “Check”", "Not set", "Bank"),
        ("Short label for “Online”", "Web", "Not set"),
        ("Short label for “Stock”", "Shares", "Stock gift"),
        ("Added", None, "Envelopes"),
        ("Short label for “Envelopes”", "Not set", "Envelopes"),
    ]


def test_share_options_mark_only_what_changed():
    """Share options' compact review (#1356) has one line per real change,
    in the new order then the removed options: an addition, a relabel, a
    free-text change and a move, but no line for the options the move or
    the removal only shifted."""
    from parishkit.stewardship.accounts.option_editing import option_changes

    before = [
        share_option("a", "Check"),
        share_option("b", "Online"),
        share_option("c", "Stock"),
        share_option("d", "IRA"),
        share_option("e", "Other", True),
        share_option("f", "Cash"),
    ]
    after = [
        share_option("d", "IRA gift"),
        share_option("a", "Check"),
        share_option("c", "Stock"),
        share_option("e", "Other"),
        share_option("f", "Cash"),
        share_option("n", "Envelopes", True),
    ]
    assert [
        (str(line["label"]), line["before"], str(line["after"]))
        for line in option_changes(before, after)
    ] == [
        ("Full label", "IRA", "IRA gift"),
        ("Position of “IRA gift”", "4", "1"),
        ("Asks for details, for “Other”", "Yes", "No"),
        ("Added", None, "Envelopes (asks for details)"),
        ("Removed", None, "Online"),
    ]
    assert option_changes(before, before) == []
    # Deleting the first option shifts every other one, but moves none.
    assert [str(line["label"]) for line in option_changes(before, before[1:])] == [
        "Removed"
    ]
    text = render_to_string(
        "stewardship/share-options-review.html",
        {"review": {"changes": option_changes(before, after), "preview": "signed"}},
    )
    assert '<ul class="compact-review" id="share-review-summary">' in text
    assert text.count("<li>") == 5 and "<ol>" not in text
    assert 'name="preview" value="signed" data-review-preview' in text
    page = (TEMPLATES / "share-settings.html").read_text()
    assert 'describedby="share-review-summary" %}' in page


def test_share_option_reorders_name_the_first_longest_run_as_kept():
    """Ties between equally long kept runs go to the first found (#1356):
    swapping two neighbours names only the later-listed one as moved, and
    swapping two blocks names the block that now comes last."""
    from parishkit.stewardship.accounts.option_editing import option_changes

    def moves(order, new_order):
        """The review's lines, as (label, before, after), for a reorder."""
        options = {key: share_option(key, key.upper()) for key in order}
        return [
            (str(line["label"]), line["before"], str(line["after"]))
            for line in option_changes(
                [options[key] for key in order], [options[key] for key in new_order]
            )
        ]

    assert moves("abc", "bac") == [("Position of “A”", "1", "2")]
    assert moves("abcd", "cdab") == [
        ("Position of “A”", "1", "3"),
        ("Position of “B”", "2", "4"),
    ]


def test_a_small_campaign_settings_change_is_a_compact_review():
    """Campaign settings (#1356): one or two short settings changed is a
    compact review, which names its own question and description and keeps
    the change's notes; more settings, or a long one, keep the full table
    under the dialog's own title."""
    from parishkit.stewardship.accounts.campaign_views import _compact

    assert _compact({"name": "Renamed"})
    assert _compact({"name": "Renamed", "modules": ["census"]})
    assert not _compact({"name": "A", "modules": ["census"], "end_date": "x"})
    for key in ("ministry_duids", "financial", "share_options"):
        assert not _compact({key: []})
    changes = [{"label": "Campaign name", "before": "Old", "after": "New"}]

    def fragment(compact, notes=()):
        """The review fragment as campaign_views._review draws it."""
        return render_to_string(
            "stewardship/campaign-settings-review.html",
            {
                "review": {
                    "changes": changes,
                    "notes": list(notes),
                    "compact": compact,
                    "preview": "signed",
                }
            },
        )

    compact = fragment(True, ["Share options go."])
    assert 'data-review-title="Save this change?"' in compact
    assert 'data-review-describedby="campaign-review-summary"' in compact
    assert '<ul class="compact-review" id="campaign-review-summary">' in compact
    assert "<table" not in compact and "Nothing changes until" not in compact
    assert '<p class="notice" role="note">Share options go.</p>' in compact
    assert 'name="preview" value="signed" data-review-preview' in compact
    full = fragment(False)
    assert "data-review-title" not in full and "campaign-review-summary" not in full
    assert "<table" in full and "Nothing changes until you choose Apply." in full


def test_parish_settings_is_a_compact_review():
    """Parish settings (#1356 PR 5): every setting is short, so every change
    is a compact review, one "Setting: old → new" line each, described by
    its lines and asked as "Save the Parish settings?", keeping a new
    timezone's note; an unset online giving address reads "Not set", never
    an empty side."""
    from parishkit.stewardship.accounts.parish_views import TIMEZONE_NOTE, _shown

    assert str(_shown("online_giving_url", "")) == "Not set"
    assert _shown("name", "Sample Parish") == "Sample Parish"
    text = render_to_string(
        "stewardship/parish-settings-review.html",
        {
            "review": {
                "changes": [
                    {"label": "Online giving", "before": "Not set", "after": "x"},
                    {"label": "Parish timezone", "before": "A", "after": "B"},
                ],
                "notes": [TIMEZONE_NOTE],
                "preview": "signed",
            }
        },
    )
    assert '<ul class="compact-review" id="parish-review-summary">' in text
    assert text.count("<li>") == 2 and "<h3>" not in text
    assert "Current:" not in text and "Nothing changes until" not in text
    assert f'<p class="notice" role="note">{TIMEZONE_NOTE}</p>' in text
    assert 'name="preview" value="signed" data-review-preview' in text
    page = (TEMPLATES / "parish-settings.html").read_text()
    assert '"Save the Parish settings?" as review_title' in page
    assert 'describedby="parish-review-summary" %}' in page
    assert "label=save_label" in page and "Review Parish settings" not in page


def test_the_page_reads_a_pasted_key_as_the_server_does():
    """ui-v1.js's SERVER_SPACE, which decides whether an integration's key
    field holds a key (data-review-key, #750, #1568), is exactly the set of
    characters Python's str.strip() removes (str.isspace): the server and
    the key field's cleaning use str.strip(), so the page reviews the key's
    confirmation exactly when the server takes the key-save path. JavaScript's
    own trim() differs (U+FEFF, U+0085, U+001C-U+001F)."""
    script = (TEMPLATES.parents[1] / "static/stewardship/ui-v1.js").read_text()
    (body,) = re.findall(r"const SERVER_SPACE = /\^\[(.+?)\]\*\$/;", script)
    space = re.compile(f"[{body}]")
    for code in range(0x110000):
        character = chr(code)
        assert bool(space.fullmatch(character)) == character.isspace(), hex(code)
    assert "\N{ZERO WIDTH NO-BREAK SPACE}".strip() and not "\x85".strip()


def _key_confirmation(target, **values):
    """An integration's key confirmation (#1568), as the dialog receives it."""
    from html import unescape

    return unescape(
        render_to_string(
            "stewardship/integration-review.html",
            {"kind": "key", "target": target, "label": target, "changes": []} | values,
        )
    )


MAILBOX = ("google_workspace", {"delegated_email": "old@example.org"})
ADDRESSES = (
    "email",
    {
        "sender": "old@example.org",
        "sender_name": "Example",
        "reply_to": "office@example.org",
    },
)
PAUSED_END = " If sending has also halted, choose Clear the halt on System health too."
RESUME = " Then resume delivery on that page; email stays held until you do."
RESOLVE = " Then use Resolve held messages on that page; email stays held until you do."


def _address_review(page, mode="production", state="active", paused=False, **after):
    """The review of ``page``'s addresses changed to ``after``, as its markup
    and its words, for a campaign in ``state`` (None: no campaign)."""
    target, before = page
    campaign = SimpleNamespace(state=state, delivery_paused=paused)
    unchecked = _unchecked(
        SimpleNamespace(mode=mode, current_campaign=campaign if state else None),
        target,
        before,
        before | after,
    )
    html = render_to_string(
        "stewardship/integration-review.html",
        {
            "kind": "compact",
            "target": target,
            "label": target,
            "changes": [],
            "preview": "signed",
            "unchecked": unchecked,
        },
    )
    return html, " ".join(re.sub(r"<[^>]+>", "", html).split())


@pytest.mark.parametrize(
    "state, ending", [("scheduled", RESUME), ("active", RESUME), ("closed", RESOLVE)]
)
def test_a_new_address_on_a_live_campaign_says_it_is_not_checked(state, ending):
    """A mailbox, From or Reply-to address changed without a key is applied
    unchecked, so the review says so in the dialog's description, with the
    steps for the site's state up to how email starts again (a closed
    campaign has no Resume), and Apply as ever (#3773)."""
    html, words = _address_review(MAILBOX, state=state, delegated_email="n@example.org")
    assert (
        "The new address isn't checked when you apply it, and the next email "
        "sent uses it. If sending has halted, apply this change now, then "
        "choose Clear the halt on System health. Otherwise, to try it first, "
        "choose Cancel, pause live email delivery on Pause and resume mail, "
        "make this change again, then send a sample test from that page." + ending
    ) in words
    assert "also halted" not in words and "Reply to the test" not in words
    assert f'href="{reverse("admin:delivery_control")}"' in html
    assert f'href="{reverse("admin:system_health")}"' in html
    assert (
        'data-review-describedby="integration-review-summary '
        'integration-review-unchecked"'
    ) in html
    assert 'settings changed."' in html
    assert only_apply_form(html) and "disabled" not in html
    # Already paused: the test can be sent once the change is applied, and the
    # status line that outlives the dialog names it.
    html, words = _address_review(
        MAILBOX, state=state, paused=True, delegated_email="n@example.org"
    )
    assert (
        "The new address isn't checked when you apply it. Live email delivery "
        "is paused: after you apply this change, send a sample test from Pause "
        "and resume mail." + ending + PAUSED_END
    ) in words
    assert "choose Cancel" not in words
    assert (
        "settings changed. Next, send a sample test from Pause and resume mail."
    ) in html
    # An accepted test says nothing of the Reply-to address: reply to it.
    _, words = _address_review(ADDRESSES, state=state, reply_to="n@example.org")
    assert (
        "from that page. Reply to the test, and check that your reply arrives." + ending
    ) in words
    _, words = _address_review(
        ADDRESSES, state=state, sender="n@example.org", reply_to="r@example.org"
    )
    assert "The new addresses aren't checked when you apply them, and" in words


def test_only_a_new_address_on_a_live_campaign_has_the_notice():
    """Before Go live, which needs its own check and test, without a campaign,
    and for a new From name, the review is as it was (#3773)."""
    new = {"sender": "n@example.org"}
    for html, words in (
        _address_review(ADDRESSES, mode="testing", state="draft", **new),
        _address_review(ADDRESSES, state=None, **new),
        _address_review(ADDRESSES, state="archived", **new),
        _address_review(ADDRESSES, sender_name="Another"),
    ):
        assert "checked when you apply" not in words
        assert 'data-review-describedby="integration-review-summary"' in html


def test_a_pasted_key_is_a_confirmation_without_any_field():
    """Save with a key pasted asks its own question and says what happens
    next; it has no hidden field (no preview: Apply posts the form itself),
    and only ParishSoft's and Slack's sentences name the key's last
    characters, which the page script fills in from the field (#1568)."""
    for target, question, tail in (
        ("parishsoft", "Replace the ParishSoft key?", True),
        ("google_workspace", "Replace the Google Workspace key?", False),
        ("slack", "Replace the Slack bot token?", True),
    ):
        text = _key_confirmation(target)
        assert f'data-review-title="{question}"' in text
        assert "data-review-key " in text and "<input" not in text
        assert ("{tail}" in text) is tail
        assert "This usually takes a minute." in text
        # No page brings the replaced key back (#4372).
        name = "token" if target == "slack" else "key"
        assert (
            f"To go back to the current {name}, you would have to paste it again: "
            "this site never shows it."
        ) in text
    setup = _key_confirmation("slack", setup=True)
    assert 'data-review-title="Set up Slack?"' in setup
    assert "Slack is set up once the check passes" in setup
    assert "To go back" not in setup
    script = (TEMPLATES.parents[1] / "static/stewardship/ui-v1.js").read_text()
    # The key is left out of the Review, and Apply posts the form itself.
    assert "data.delete(form.dataset.reviewKey);" in script
    assert 'data.append("key_review", "yes");' in script
    assert "new URLSearchParams(new FormData(form))" in script
    assert "reviewNative" not in script


def test_finish_switching_is_a_confirmation_carrying_its_key_change():
    """Finish switching's confirmation (#1568) says the integration is
    stopped, lists the settings the key was checked with and carries the signed
    preview and the key change's id that Apply posts."""
    from html import unescape

    text = unescape(
        render_to_string(
            "stewardship/integration-review.html",
            {
                "kind": "finish",
                "target": "parishsoft",
                "label": "ParishSoft",
                "changes": [
                    {
                        "label": "Slack channel ID",
                        "before": "C0123456789",
                        "after": "C0987654321",
                    }
                ],
                "preview": "signed",
                "request_id": "0b9e1c4e-8a8e-4f43-9a51-3f6c1d2e7a10",
            },
        )
    )
    assert 'data-review-title="Finish switching to the new key?"' in text
    assert "ParishSoft is stopped until you finish switching" in text
    assert "Settings the new key was checked with" in text
    # Its own Apply form carries the action, the preview and the key change.
    assert re.findall(r'<input type="hidden" name="(\w+)"', text) == [
        "action",
        "preview",
        "request_id",
    ]
    assert only_apply_form(text) and 'data-pk-confirm="privileged"' in text
    summary = (TEMPLATES / "integration-summary.html").read_text()
    assert 'data-review-region="integration-editor"' in summary
    assert "/key-changes" not in summary and "Key replacement status" not in summary


def test_the_content_review_is_a_full_review_fragment_for_the_dialog():
    """Pages and emails' Preview changes (#750) answers a fragment: the
    fictional sample's current and proposed content, the schedules the
    text switches with their instant for the browser to show, and the
    signed preview; no page, form, Apply button or second-screen link.
    Schedules that already sent are listed apart, so "switches these
    schedules" never claims a finished send (pk-local R40c F2)."""
    from datetime import UTC, datetime

    from parishkit.stewardship.accounts.schedule_table import ScheduleRow

    text = render_to_string(
        "stewardship/content-review.html",
        {
            "label": "Welcome page",
            "before": None,
            "after": {"subject": "", "html": "<p>Hello</p>", "text": "Hello"},
            "affected": [
                ScheduleRow(
                    id="b",
                    label="Reminder 2",
                    kind="reminder",
                    subject="Please reply",
                    email="Please reply (copy 2)",
                    status="upcoming",
                    due=datetime(2054, 10, 15, 13, 0, tzinfo=UTC),
                )
            ],
            "already_sent": [
                ScheduleRow(
                    id="a",
                    label="Reminder 1",
                    kind="reminder",
                    subject="Please reply",
                    status="sent",
                    due=datetime(2054, 10, 8, 13, 0, tzinfo=UTC),
                )
            ],
            "preview": "signed",
        },
    )
    assert '<div data-review-answer data-review-done="Welcome page changed.">' in text
    assert "Fictional sample preview" in text
    assert '<h3 id="content-review-current">Current content</h3>' in text
    assert "Empty — no content will be shown in this slot." in text
    assert "<p>Hello</p>" in text and "Schedules using this template" in text
    assert (
        '<time datetime="2054-10-15T13:00:00+00:00" data-local-instant data-day-time>'
        in text
    )
    upcoming, sent = text.split('<h4 id="content-review-sent">Already sent</h4>')
    assert "<li>Reminder 2 — " in upcoming and "Reminder 1" not in upcoming
    # The email's one name, copy number and all (#3421).
    assert "— Please reply (copy 2)</li>" in upcoming
    assert "switches these schedules" in upcoming
    assert "<li>Reminder 1 — " in sent and "not sent them again" in sent
    assert re.search(r'name="preview" value="signed" data-review-preview', text)
    assert only_apply_form(text) and "<h1" not in text and "<h2" not in text
    assert "Apply changes" not in text and "Return to" not in text
    assert "data-review-title" not in text


def test_the_content_review_lists_a_stopped_send_as_staying_stopped():
    """A schedule whose send an Administrator stopped is listed under Stays
    stopped, apart from the schedules the text switches and those that
    already sent, each with what Send to the rest would then do (#2553):
    the Families the stop skipped, counted, not known, or none left."""
    from datetime import UTC, datetime

    from parishkit.stewardship.accounts.content_views import StoppedRow
    from parishkit.stewardship.accounts.schedule_table import ScheduleRow

    def row(label, kind="reminder"):
        """One schedule the change switches, as the review lists it."""
        return ScheduleRow(
            id=label,
            label=label,
            kind=kind,
            subject="Please reply",
            email="Please reply",
            status="sent",
            due=datetime(2054, 10, 8, 13, 0, tzinfo=UTC),
        )

    text = render_to_string(
        "stewardship/content-review.html",
        {
            "label": "Invitation",
            "before": None,
            "after": {"subject": "Hi", "html": "<p>Hello</p>", "text": "Hello"},
            "affected": [],
            "already_sent": [],
            "stays_stopped": [
                StoppedRow(row("Initial invitation", "initial"), 1590),
                StoppedRow(row("Reminder 1"), 1),
                StoppedRow(row("Reminder 2"), None),
                StoppedRow(row("Reminder 3"), 0),
            ],
            "preview": "signed",
        },
    )
    assert "Schedules using this template" in text
    assert "switches these schedules" not in text and "Already sent" not in text
    stopped = text.split('<h4 id="content-review-stopped">Stays stopped</h4>')[1]
    assert "They switch to the new text too, but stay stopped" in stopped
    lines = re.findall(r"<li data-stays-stopped>(.*?)</li>", stopped)
    assert [line.split(" — ")[0] for line in lines] == [
        "Initial invitation",
        "Reminder 1",
        "Reminder 2",
        "Reminder 3",
    ]
    assert lines[0].endswith(
        "Please reply<br>Use Send to the rest on the Mail queue to email the "
        "1,590 Families the stop skipped."
    )
    assert lines[1].endswith("email the 1 Family the stop skipped.")
    assert lines[2].endswith("to email the Families the stop skipped.")
    assert lines[3].endswith("<br>No Family is left to email.")


def test_the_content_editor_reviews_in_the_dialog_and_returns_to_its_list():
    """Outside the campaign wizard the editor's form opens content-review,
    whose Apply posts to the editor and returns to Pages and emails, which
    reserves the status line; inside the wizard it saves directly (#1404
    PR 4b) with no dialog. The separate review page is gone."""
    source = (TEMPLATES / "content-settings.html").read_text(encoding="utf-8")
    assert re.search(
        r'data-content-form\{% if not direct %\} data-review-open="content-review"'
        r"\{% endif %\}",
        source,
    )
    assert re.search(
        r'\{% if not direct %\}[^\n]*review=True dialog_id="content-review" '
        r"title=review_title apply_url=post_url return_url=catalog_url "
        r"return_focus=save_focus outcome_id=outcome_id",
        source,
    )
    for tab in ("page-order-list", "content-outside", "content-emails"):
        listing = (TEMPLATES / f"{tab}.html").read_text(encoding="utf-8")
        assert 'review-outcome.html" with outcome_id=' in listing, tab
    assert not (TEMPLATES / "content-preview.html").exists()


def test_the_new_schedule_panes_review_is_a_short_confirmation():
    """R45: a date-change review that only adds the New schedule pane's
    schedule (with at most the proposed dates) says what it adds, each send
    drawn by the one schedule preview, and the date change on its own line;
    no Current or Proposed schedule. A change to a saved schedule, a digest
    or a financial acknowledgement keeps the full review."""
    from datetime import UTC, datetime

    from parishkit.stewardship.accounts.schedule_changes import describe
    from parishkit.stewardship.accounts.schedule_views import pane_confirmation

    from .campaign_factory import campaign, schedule

    owner = campaign()
    now = datetime(2054, 10, 5, 12, tzinfo=UTC)

    def added(day, kind="reminder"):
        """One added schedule as build_preview describes it."""
        values = schedule(owner["id"], kind=kind, date=day)["values"]
        after = describe(values, owner["values"], now=now, zone="America/New_York")
        return scheduled() | {"after": after}

    review = {
        "campaign": {"active_configuration": owner["values"]},
        "changes": [added("2054-10-12"), added("2054-10-19")],
        "window_changes": {"end_date"},
        "before_window": owner["values"],
        "after_window": owner["values"] | {"end_date": "2054-11-02"},
        "series": [],
        "blocking": 0,
        "preview": "signed",
        "dates": True,
    }
    extra = pane_confirmation(review)
    assert extra["pane_confirmation"] is True
    text = render_to_string("stewardship/schedule-review.html", review | extra)
    assert '<p id="schedule-review-summary">Add 2 reminders:</p>' in text
    assert 'data-review-describedby="schedule-review-summary"' in text
    assert text.count("<li ") == 2 and 'class="occurrence-list"' in text
    assert "Monday, Oct" in text or "Monday, October" in text
    assert "Campaign end date:" in text and "→" in text
    # A live campaign's earlier end is called final, in the short confirmation
    # and in the full review alike (#4366).
    final = review | {"closes": "It closes for good."}
    for context in (final | extra, final):
        drawn = render_to_string("stewardship/schedule-review.html", context)
        assert drawn.count("<p>It closes for good.</p>") == 1
    assert "It closes for good." not in text
    assert 'name="preview" value="signed" data-review-preview' in text
    assert "Current schedule" not in text and "Reminder — Add" not in text
    one = review | {"changes": [added("2054-10-12", "initial")], "window_changes": {}}
    text = render_to_string(
        "stewardship/schedule-review.html", one | pane_confirmation(one)
    )
    assert '<p id="schedule-review-summary">Add the Initial invitation:</p>' in text
    assert "Campaign end date:" not in text
    # Anything more than the pane's schedule keeps the full review.
    edited = review["changes"][0] | {"operation": "update"}
    assert pane_confirmation(review | {"changes": [edited]}) == {}
    assert pane_confirmation(review | {"window_changes": {"financial"}}) == {}
    assert pane_confirmation(review | {"blocking": 1}) == {}
    assert pane_confirmation(review | {"changes": []}) == {}
    assert pane_confirmation(review | {"series": [{"id": "x"}]}) == {}
    assert pane_confirmation(review | {"series_changes": [{"id": "x"}]}) == {}
    mixed = [added("2054-10-12", "initial"), added("2054-10-19")]
    assert pane_confirmation(review | {"changes": mixed}) == {}
    unshown = added("2054-10-12")
    unshown["after"] = unshown["after"] | {
        "occurrences": unshown["after"]["occurrences"] | {"state": "unavailable"}
    }
    assert pane_confirmation(review | {"changes": [unshown]}) == {}
    zoned = review | {"window_changes": {"timezone"}}
    zoned["after_window"] = owner["values"] | {"timezone": "America/Chicago"}
    text = render_to_string(
        "stewardship/schedule-review.html", zoned | pane_confirmation(zoned)
    )
    assert "Campaign time zone:" in text and "America/Chicago." in text


def test_a_review_answer_carries_its_own_complete_apply_form():
    """{% reviewapply %}: the answer's server-rendered Apply form, with where
    it posts (the review's own address unless named), the CSRF token, the
    action and the fields, and the confirm mark the command line reads
    (AUTO-R-010, AUTO-R-016)."""
    import pytest
    from django.template import Context, Template, TemplateSyntaxError
    from django.test import RequestFactory

    request = RequestFactory().post("/admin/parish/settings/?view=all")
    text = Template(
        '{% load stewardship %}{% reviewapply id="thing-review-apply" '
        'confirm="privileged" %}<input type="hidden" name="preview" '
        'value="s&amp;t" data-review-preview>{% endreviewapply %}'
    ).render(Context({"request": request, "csrf_token": "tok"}))
    assert text == (
        '<form id="thing-review-apply" method="post" '
        'action="/admin/parish/settings/?view=all"'
        ' autocomplete="off" data-review-apply-form '
        'data-pk-confirm="privileged"><input type="hidden" '
        'name="csrfmiddlewaretoken" value="tok"><input type="hidden" '
        'name="action" value="confirm"><input type="hidden" name="preview" '
        'value="s&amp;t" data-review-preview></form>'
    )
    text = Template(
        '{% load stewardship %}{% reviewapply url=apply_url action="stop" %}'
        "{% endreviewapply %}"
    ).render(Context({"request": request, "apply_url": "/admin/go-live/x/"}))
    assert text == (
        '<form method="post" action="/admin/go-live/x/"'
        ' autocomplete="off" data-review-apply-form>'
        '<input type="hidden" name="action" value="stop"></form>'
    )
    with pytest.raises(TemplateSyntaxError):
        Template("{% load stewardship %}{% reviewapply target=x %}{% endreviewapply %}")
