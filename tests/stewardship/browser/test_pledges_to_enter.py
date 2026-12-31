"""Pledges reviews pledges in place (#1686).

The page is the view's own context over sample rows
(``pledges_components``); each POST is answered with the page after the
decision, as the view answers with its page redrawn, or, for an Edit value
the server refuses, with the view's own JSON refusal. A mark outside every
region shows the page never reloaded. In Chromium and WebKit.
"""

import json
import re

import pytest

from .pledges_components import (
    ACCEPTED,
    ACCEPTED_NOTICE,
    ADDRESS,
    CHECKED,
    EDITED,
    EDITED_NOTICE,
    EVERY,
    EVERY_ADDRESS,
    PATH,
    UNDONE,
    UNDONE_NOTICE,
)
from .test_bulk_bar import assert_accessible
from .test_table_sorting import MARK, MARKED, fulfil_post_with
from .waits import available, focused, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

ACTION = "**/admin/reports/financial/pledges/"

# The row editor's own body, which the Edit icon must not replace (R40c F1).
BODY = (
    "Record this value as the reviewer's value. The item is Accepted (edited), "
    "and the Family's answer stays beside it. The Family will see this value "
    "the next time it signs in."
)


def row(page, index):
    """Family ``index``'s row (its response id is ``UUID(int=index)``)."""
    return page.locator(f"#pledges-row-00000000-0000-0000-0000-{index:012x}")


ACTIONS = {
    "Accept": "accept",
    "Edit": "edit",
    "Ignore": "ignore",
    "Mark": "entered_by_hand",
}


def icon(page, index, label):
    """Row ``index``'s ``label`` icon (Accept, Edit, Ignore or Mark), by its
    action: a pressed icon's name says what choosing it does (#2131)."""
    return row(page, index).locator(f'button[data-row-action="{ACTIONS[label]}"]')


def undo(page, index):
    """Row ``index``'s Back to review: its pressed icon (#2131), or the icon
    of its own on a row with nothing pressed."""
    return row(page, index).locator(
        'button[data-row-undo], button[data-row-action="back_to_review"]'
    )


def offered(locator):
    """The decisions a row's available icons record, in order; a pressed
    one records Back to review."""
    return [
        "back_to_review"
        if node.get_attribute("data-row-undo") is not None
        else node.get_attribute("data-row-action")
        for node in locator.locator(".table-actions button:not([aria-disabled])").all()
    ]


def posts_to(page, origin, answer):
    """Answer every POST to the page's action with the fixture ``answer``."""
    sent = []

    def choose(request):
        """Keep the body and answer with the page after the decision."""
        sent.append(request.post_data)
        return answer

    fulfil_post_with(page, ACTION, origin, choose)
    return sent


@pytest.mark.parametrize("width", [320, 1280])
def test_the_worklist_lists_pledges_to_review(
    page, component_origin, axe_source, width
):
    """Stage leads the always-open filters, with each stage's count; a To
    review row offers Accept, Edit and Ignore; the export buttons sit below
    the table; the page fits a phone and has no WCAG violation."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    filters = page.locator("#table-filters")
    assert filters.locator("xpath=ancestor::details").count() == 0
    assert filters.locator("label").first.inner_text() == "Stage"
    stage = filters.get_by_label("Stage")
    assert stage.locator("option").all_inner_texts() == [
        "To review (3)",
        "Conflict (0)",
        "To enter by hand (1)",
        "Entered by hand (1)",
        "Entered incorrectly (0)",
        "Confirmed (0)",
        "Ignored (1)",
        "Every stage (6)",
    ]
    visible(filters.get_by_label("Search Family name or Family DUID"))
    assert page.locator("#table tbody tr").count() == 3
    assert [
        node.get_attribute("data-row-action")
        for node in row(page, 1).locator(".table-actions button").all()
    ] == ["accept", "edit", "ignore", "entered_by_hand"]
    assert offered(row(page, 1)) == ["accept", "edit", "ignore"]
    assert "$1,200.00 a year,\nWeekly ($23.08 each)" in row(page, 1).inner_text()
    assert "$0.00, No frequency" in row(page, 2).inner_text()
    bar = page.locator(".bulk-bar")
    assert [node.inner_text() for node in bar.locator("[data-bulk-action]").all()] == [
        "Accept",
        "Ignore",
        "Back to review",
        "Entered by hand",
    ]
    assert bar.get_by_role("button", name="Add").count() == 0
    table = page.locator(".table-scroll").bounding_box()
    export = page.locator(".export-pane").bounding_box()
    assert export["y"] >= table["y"] + table["height"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_accessible(page, axe_source)


def test_every_stage_shows_each_decision_in_force(page, component_origin):
    """An accepted pledge offers Entered by hand and Back to review, its Accept
    drawn pressed as the undo (#2131); a marked one's pressed mark is its
    Back to review (#1840); an ignored one can be reopened."""
    page.goto(component_origin + EVERY)
    chosen = icon(page, 4, "Accept")
    assert chosen.get_attribute("aria-pressed") == "true"
    assert undo(page, 4).get_attribute("data-row-action") == "accept"
    name = "Mark Family 04 (Family DUID 1004) entered by hand"
    visible(row(page, 4).get_by_role("button", name=name))
    marked = row(page, 5)
    visible(marked.locator("input[data-select-row]"))
    assert undo(page, 5).get_attribute("data-row-action") == "entered_by_hand"
    assert icon(page, 5, "Mark").get_attribute("aria-pressed") == "true"
    assert "Entered by staff@example.org" in marked.inner_text()
    assert undo(page, 6).get_attribute("data-row-action") == "ignore"


def test_a_reload_keeps_the_applied_stage(page, component_origin):
    """Changing the Stage in place puts the view's own address in the address
    bar, so a reload draws the Stage on screen, not the old one (#1820)."""
    page.goto(component_origin + ADDRESS)
    posts_to(page, component_origin, EVERY)
    page.get_by_label("Stage").select_option("all")
    page.get_by_role("button", name="Apply filters").click()
    page.wait_for_url(component_origin + EVERY_ADDRESS)
    page.reload()
    assert page.url == component_origin + EVERY_ADDRESS
    assert page.get_by_label("Stage").input_value() == "all"
    assert page.locator("#table tbody tr").count() == 6


def test_back_to_review_undoes_a_mark_with_a_note_in_place(page, component_origin):
    """Back to review on an Entered by hand pledge (#1840), its pressed mark
    chosen again (#2131): the dialog says
    the mark is undone and the decision kept, Record waits for the required
    note, and the answer redraws the row in place at To enter by hand."""
    page.goto(component_origin + EVERY)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, UNDONE)
    undo(page, 5).click()
    dialog = page.locator("#pledges-decide-dialog")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Entered by hand is undone: the item goes back to To enter by hand, "
        "with its decision kept. Say why.",
    )
    record = dialog.get_by_role("button", name="Record")
    assert record.get_attribute("aria-disabled") == "true" or record.is_disabled()
    dialog.get_by_label("Note (required)").fill("Not typed yet")
    available(record)
    record.click()
    has_text(page.locator("#pledges-notice"), UNDONE_NOTICE)
    hidden(dialog)
    body = sent[-1]
    assert "decide=back_to_review" in body and "note=Not+typed+yet" in body
    has_text(row(page, 5).locator(".stage-chip .status-word"), "To enter by hand")
    name = "Mark Family 05 (Family DUID 1005) entered by hand"
    visible(row(page, 5).get_by_role("button", name=name))
    assert icon(page, 5, "Mark").get_attribute("aria-pressed") == "false"
    assert page.evaluate(MARKED) == "kept"


def test_a_bulk_back_to_review_needs_a_note_while_a_marked_row_is_ticked(
    page, component_origin
):
    """A bulk Back to review over an accepted and a marked pledge asks for
    the note, as the marked row needs one (#1840)."""
    page.goto(component_origin + EVERY)
    page.get_by_label("Select Family 04").check()
    page.get_by_label("Select Family 05").check()
    back = page.locator(".bulk-bar").get_by_role(
        "button", name="Back to review", exact=True
    )
    available(back)
    back.click()
    dialog = page.locator("#pledges-bulk-dialog")
    visible(dialog.get_by_label("Note (required)"))
    record = dialog.get_by_role("button", name="Record")
    assert record.get_attribute("aria-disabled") == "true" or record.is_disabled()
    dialog.get_by_label("Note (required)").fill("Both wrong")
    available(record)


def test_bulk_accept_records_in_place(page, component_origin):
    """Tick the pledges, Accept them together: the dialog counts them, the
    post names each with its version, and the answer redraws in place."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, ACCEPTED)
    page.get_by_label("Select Family 01").check()
    page.get_by_label("Select Family 02").check()
    accept = page.locator(".bulk-bar").get_by_role("button", name="Accept", exact=True)
    available(accept)
    accept.click()
    dialog = page.locator("#pledges-bulk-dialog")
    has_text(dialog.locator("h2"), "Accept 2 pledges?")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#pledges-notice"), ACCEPTED_NOTICE)
    hidden(dialog)
    body = sent[-1]
    assert "bulk=accept" in body and "bulk_key=" in body and "stage=to_review" in body
    assert "item=00000000-0000-0000-0000-000000000001%3A0" in body
    assert "item=00000000-0000-0000-0000-000000000002%3A0" in body
    assert page.locator("#table tbody tr").count() == 1
    assert page.evaluate(MARKED) == "kept"
    # The ticks were sent and decided, so no "not kept" line (#2123); the
    # bulk form is outside the redrawn region, so it is kept as it was.
    assert page.locator("[data-edits-lost]").count() == 0


def test_an_answer_in_place_brings_the_menus_number(page, component_origin):
    """The menu's number beside Pledges follows each answer taken in place
    (#4447), in the same link, and goes at zero; while the pointer is over the
    menu nothing in it changes. The answers here are Apply filters', which take
    the same path as a decision's."""
    from playwright.sync_api import expect

    def entry(count):
        """The menu's Pledges entry with ``count``, as admin-shell.html draws
        it, in a list of its own at the menu's top."""
        said = (
            f' <span class="nav-todo" aria-hidden="true" title="To review: {count}">'
            f'{count}</span><span class="visually-hidden">(To review: {count})</span>'
            if count
            else ""
        )
        return f'<ul><li><a id="counted" href="{ADDRESS}">Pledges{said}</a></li></ul>'

    counts = [3, 1, 0]

    def handle(route):
        """The page after an Apply, its menu at the next count."""
        if route.request.method != "POST":
            route.continue_()
            return
        answer = route.fetch(url=component_origin + PATH, method="GET")
        opening = re.search(r'<nav class="nav" [^>]*>', answer.text()).group(0)
        body = answer.text().replace(opening, opening + entry(counts.pop(0)), 1)
        route.fulfill(response=answer, body=body)

    page.route(ACTION, handle)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + ADDRESS)
    page.evaluate(MARK)
    page.locator("#sidebar .nav").first.evaluate(
        "(menu, html) => menu.insertAdjacentHTML('afterbegin', html)", entry(5)
    )
    counted = page.locator("#counted")
    counted.evaluate("link => { link.dataset.kept = 'yes'; }")
    apply = page.get_by_role("button", name="Apply filters")

    def answered():
        """Send the filters from the keyboard, so the pointer stays put."""
        apply.focus()
        with page.expect_response(ACTION):
            page.keyboard.press("Enter")
        expect(page.locator("[aria-busy=true]")).to_have_count(0)

    page.mouse.move(1270, 5)
    answered()
    expect(counted).to_have_accessible_name("Pledges (To review: 3)")
    counted.hover()
    answered()
    expect(counted).to_have_accessible_name("Pledges (To review: 3)")
    page.mouse.move(1270, 5)
    answered()
    expect(counted).to_have_accessible_name("Pledges")
    expect(counted.locator(".nav-todo")).to_have_count(0)
    assert counted.get_attribute("data-kept") == "yes"
    assert page.evaluate(MARKED) == "kept"


def test_edit_saves_the_reviewers_pledge(page, component_origin):
    """Edit opens the row's pledge editor holding the Family's pledge; Save
    posts the amount and frequency, and the row shows the reviewer's value."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, EDITED)
    icon(page, 3, "Edit").click()
    editor = page.locator("#pledges-edit-dialog-00000000-0000-0000-0000-000000000003")
    has_text(editor.locator("h2"), "Edit Family 03 (Family DUID 1003)")
    has_text(editor.locator("[data-confirm-body]"), BODY)
    amount = editor.get_by_label("Annual pledge in dollars")
    frequency = editor.get_by_label("Frequency")
    assert amount.input_value() == "1200.00"
    assert frequency.input_value() == "weekly"
    save = editor.get_by_role("button", name="Save")
    amount.fill("12.345")
    assert save.is_disabled()
    amount.fill("1,500")
    frequency.select_option("annual")
    available(save)
    save.click()
    has_text(page.locator("#pledges-notice"), EDITED_NOTICE)
    body = sent[-1]
    assert "decide=edit" in body and "value_amount=1%2C500" in body
    assert "value_frequency=annual" in body and "version=0" in body
    # Accepted (edited) rows leave To review; the page answered in place.
    assert page.locator("#table tbody tr").count() == 2
    assert page.evaluate(MARKED) == "kept"
    # What was typed was saved, so no "not kept" line (#2123); the edited
    # row leaves the table, so its editor is not drawn again.
    assert page.locator("[data-edits-lost]").count() == 0


def signed_out():
    """The server's answer to a post without a session, as a script gets it."""
    from parishkit.stewardship.accounts.role_refusal import signed_out_response

    return {
        "status": 403,
        "content_type": "application/json",
        "body": signed_out_response().content.decode(),
    }


def role_refused():
    """The answer when the person's role may not do it."""
    from parishkit.stewardship.accounts import role_refusal

    refused = role_refusal.response(role_refusal.role_denied_for("administrator"))
    return signed_out() | {"body": refused.content.decode()}


# The CSRF check's plain answer: the form's token is from the old sign-in.
OLD_TOKEN = {
    "status": 403,
    "content_type": "text/plain; charset=utf-8",
    "body": "Access is not authorized.\n",
}
# An out-of-date page.
OUT_OF_DATE = {
    "status": 409,
    "content_type": "application/json",
    "body": json.dumps({"refusal": {"message": "This changed.", "link": None}}),
}


def typed_edit(page, origin, answers):
    """Row 3's editor with a typed amount; its posts are refused with each of
    ``answers`` in turn, then saved. Returns the editor, its Save and the
    posts sent."""
    page.goto(origin + PATH)
    sent = posts_to(page, origin, EDITED)
    left = list(answers)

    def refuse(route):
        """Refuse a post while an answer is left."""
        if route.request.method != "POST" or not left:
            route.fallback()
            return
        sent.append(route.request.post_data)
        route.fulfill(**left.pop(0))

    page.route(ACTION, refuse)
    icon(page, 3, "Edit").click()
    editor = page.locator("#pledges-edit-dialog-00000000-0000-0000-0000-000000000003")
    editor.get_by_label("Annual pledge in dollars").fill("1,500")
    save = editor.get_by_role("button", name="Save")
    available(save)
    return editor, save, sent


def test_save_can_be_chosen_again_after_the_sign_in_ended(page, component_origin):
    """Refused because the sign-in ended (#4460), nothing was saved: Save
    stays, with what was typed, also when it is chosen again before the page
    has the new sign-in's token. Each press sends the same post, with the same
    request key, so none can record twice."""
    editor, save, sent = typed_edit(page, component_origin, [signed_out(), OLD_TOKEN])
    amount = editor.get_by_label("Annual pledge in dollars")
    refusal = editor.locator("[data-confirm-error]")
    for words in (
        re.compile("Your sign-in has ended.*Sign in again to continue"),
        re.compile("not noticed your new sign-in yet. Wait half a minute"),
    ):
        save.click()
        has_text(refusal, words)
        available(save)
        focused(save)
        assert amount.input_value() == "1,500"
    save.click()
    has_text(page.locator("#pledges-notice"), EDITED_NOTICE)
    assert len(sent) == 3 and sent[0] == sent[1] == sent[2]
    assert "request_key=" in sent[0] and "value_amount=1%2C500" in sent[0]


def test_save_waits_for_the_answer_before_it_can_be_chosen_again(
    page, component_origin
):
    """While a post is under way a second press sends nothing, also the one
    that follows a sign-in refusal."""
    editor, save, sent = typed_edit(page, component_origin, [])
    held = []
    page.route(
        ACTION,
        lambda route: (
            held.append(route) if route.request.method == "POST" else route.fallback()
        ),
    )
    for number in (1, 2):
        save.click()
        has_text(editor.locator("[data-confirm-status]"), re.compile("\\S"))
        assert save.get_attribute("aria-disabled") == "true"
        save.dispatch_event("click")
        page.wait_for_timeout(100)
        assert len(held) == number
        held[-1].fulfill(**signed_out())
        has_text(
            editor.locator("[data-confirm-error]"), re.compile("sign-in has ended")
        )
        available(save)
    assert not sent


@pytest.mark.parametrize("kind", ["role", "out of date", "old token"])
def test_any_other_refusal_keeps_save_unavailable(page, component_origin, kind):
    """A role that may not, an out-of-date page, and a plain 403 that follows
    no sign-in refusal: the same post would be refused again."""
    answer = {
        "role": role_refused(),
        "out of date": OUT_OF_DATE,
        "old token": OLD_TOKEN,
    }[kind]
    editor, save, sent = typed_edit(page, component_origin, [answer])
    save.click()
    visible(editor.locator("[data-confirm-error]"))
    assert save.is_disabled() and len(sent) == 1
    focused(editor.get_by_role("button", name="Cancel"))


def test_a_refused_edit_is_shown_at_its_field(page, component_origin):
    """A pledge above zero with no frequency is refused at Frequency, and
    Save waits until the field is changed."""
    page.goto(component_origin + PATH)

    def refuse(route):
        """The view's answer to that Edit (``_edit_refusal``)."""
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps(
                {
                    "errors": [
                        {
                            "code": "invalid",
                            "field_id": "value_frequency",
                            "message": "Check this value.",
                        }
                    ],
                    "refusal": {
                        "message": "Choose how often the Family gives: a pledge "
                        "above zero needs one.",
                        "fix": "Correct the value, then save it again.",
                    },
                }
            ),
        )

    page.route(ACTION, refuse)
    icon(page, 1, "Edit").click()
    editor = page.locator("#pledges-edit-dialog-00000000-0000-0000-0000-000000000001")
    editor.get_by_label("Frequency").select_option("")
    save = editor.get_by_role("button", name="Save")
    save.click()
    error = editor.locator(".errorlist")
    has_text(
        error,
        "Choose how often the Family gives: a pledge above zero needs one. "
        "Correct the value, then save it again.",
    )
    frequency = editor.get_by_label("Frequency")
    assert frequency.get_attribute("aria-invalid") == "true"
    assert save.is_disabled()
    frequency.select_option("monthly")
    available(save)


def test_the_longest_stage_choice_shows_its_count_whole(page, component_origin):
    """The choice that Finish the campaign links (#4459), with 9,999 of them: the
    menu is as wide as it would be without its limit, at 1366 pixels."""
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(component_origin + CHECKED)
    stage = page.locator("#table-filters").get_by_label("Stage")
    given, needed = stage.evaluate(
        """menu => {
            const option = menu.querySelector('option[value=amount_changed]');
            option.textContent = 'Confirmed, amount changed (9,999)';
            menu.value = option.value;
            const free = menu.cloneNode(false);
            free.append(option.cloneNode(true));
            free.style.cssText = 'position: absolute; inset: auto; width: max-content';
            menu.after(free);
            const widths = [menu, free].map((one) => one.getBoundingClientRect().width);
            free.remove();
            return widths;
        }"""
    )
    assert needed > 150 and given >= needed - 1, (given, needed)


@pytest.mark.parametrize("width", [320, 1280])
def test_refresh_checks_show_on_the_worklist(page, component_origin, axe_source, width):
    """What a refresh found (#1704): Entered incorrectly in its danger chip
    with ParishSoft now beside the Reviewer's value; Not seen in ParishSoft
    as a flag on Entered by hand, chosen on its own; Confirmed; each
    offering only Back to review (#1840); an Ignored pledge only noted; and
    (#1747) a Conflict offering Accept, Edit and Ignore beside ParishSoft
    now, its earlier Accept shown not in force, and a To review and a To
    enter by hand pledge ParishSoft already holds, which keep their stage
    and say so (#1890). The page fits a phone and has no WCAG violation."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + CHECKED)
    stage = page.locator("#table-filters").get_by_label("Stage")
    assert stage.locator("option").all_inner_texts() == [
        "To review (1)",
        "Conflict (2)",
        "To enter by hand (1)",
        "Entered by hand (1)",
        "Entered incorrectly (1)",
        "Confirmed (2)",
        "Ignored (1)",
        "Not seen in ParishSoft (1)",
        "Confirmed, amount changed (1)",
        "Every stage (9)",
    ]
    # ParishSoft now is a labelled line of a row's values cell (#2124).
    assert page.locator(".values-cell .value-label", has_text="ParishSoft now").count()
    incorrect = row(page, 7)
    chip = incorrect.locator(".stage-chip.status-error")
    assert chip.inner_text().strip() == "Entered incorrectly"
    assert "$1,100.00" in incorrect.inner_text()
    assert offered(incorrect) == ["back_to_review"]
    flagged = row(page, 8)
    flag = flagged.locator(".stage-chip.status-warning")
    assert flag.inner_text().strip() == "Not seen in ParishSoft"
    said = "Nothing on the campaign's funds and dates"
    assert said in flagged.locator(".values-cell").inner_text()
    confirmed = row(page, 9)
    assert confirmed.locator(".stage-chip").inner_text().strip() == "Confirmed"
    visible(undo(page, 9))
    # The amount that changed since stands on a Confirmed row alone, with no
    # warning chip (#4459).
    assert "ParishSoft now" not in confirmed.inner_text()
    changed = row(page, 14)
    assert changed.locator(".stage-chip").inner_text().strip() == "Confirmed"
    assert "$2,400.00" in changed.locator(".values-cell").inner_text()
    assert "changed after this was Confirmed" in changed.inner_text()
    assert "ParishSoft now holds the Family's amount." in row(page, 6).inner_text()
    # #1747: a Conflict is decided again against ParishSoft now. #1890: a
    # pledge ParishSoft already holds keeps its stage and says so: To review
    # offers the decisions (never Entered by hand), To enter by hand its
    # mark.
    for index, amount in ((10, "$900.00"), (11, "$950.00")):
        conflict = row(page, index)
        assert conflict.locator(".stage-chip").inner_text().strip() == "Conflict"
        assert amount in conflict.inner_text()
        for label in ("Accept", "Edit", "Ignore"):
            visible(icon(page, index, label))
    assert "Earlier: Accepted, not in force." in row(page, 11).inner_text()
    assert "Earlier:" not in row(page, 10).inner_text()
    for index, stage_word, actions in (
        (12, "To review", ["accept", "edit", "ignore"]),
        (13, "To enter by hand", ["back_to_review", "entered_by_hand"]),
    ):
        already = row(page, index)
        assert already.locator(".stage-chip").inner_text().strip() == stage_word
        assert (
            "ParishSoft already holds this amount. Check the frequency."
            in already.inner_text()
        )
        assert offered(already) == actions
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert_accessible(page, axe_source)


# --- Share methods on an Edit (#2177) --------------------------------------

ONLINE = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


def share_editor(page, index):
    """Row ``index``'s pledge editor, opened, and its share-method group."""
    icon(page, index, "Edit").click()
    editor = page.locator(f"#pledges-edit-dialog-00000000-0000-0000-0000-{index:012x}")
    visible(editor)
    return editor, editor.locator("fieldset.choice-group")


def test_edit_changes_the_share_methods_in_the_dialog(page, component_origin):
    """The editor shows the Family form's share methods, ticked as the Family
    answered, Other's details shown while it is ticked; unticking every one
    of a pledge above zero holds Save; Save posts the ticked ones, and the
    row shows the reviewer's share methods beside the Family's answer."""
    from .pledges_components import SHARES, SHARES_EVERY

    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, SHARES)
    editor, group = share_editor(page, 3)
    visible(group)
    online = group.get_by_label("Online giving")
    other = group.get_by_label("Other", exact=True)
    details = group.get_by_label("Details for Other")
    assert online.is_checked() and other.is_checked()
    assert details.input_value() == "Stock gift"
    save = editor.get_by_role("button", name="Save")
    # Cancel and reopen: the boxes start again ticked as drawn.
    other.uncheck()
    hidden(details)
    editor.get_by_role("button", name="Cancel").click()
    editor, group = share_editor(page, 3)
    online = group.get_by_label("Online giving")
    other = group.get_by_label("Other", exact=True)
    details = group.get_by_label("Details for Other")
    assert online.is_checked() and other.is_checked()
    visible(details)
    save = editor.get_by_role("button", name="Save")
    # Other ticked without details: Save waits, saying what the box needs.
    details.fill("")
    assert save.is_disabled()
    has_text(
        page.locator("#" + save.get_attribute("aria-describedby")),
        "Enter the details this share method asks for, in at most 2,000 characters.",
    )
    details.fill("Stock gift")
    other.uncheck()
    hidden(details)
    online.uncheck()
    # None ticked for a pledge above zero: the Family form's rule.
    assert save.is_disabled()
    online.check()
    available(save)
    save.click()
    has_text(page.locator("#pledges-notice"), EDITED_NOTICE)
    body = sent[-1]
    assert "value_shares=1" in body and f"value_share_{ONLINE}=on" in body
    assert f"value_share_{OTHER}" not in body and "value_share_text_" not in body
    assert "value_amount=1200.00" in body and "value_frequency=weekly" in body
    assert page.evaluate(MARKED) == "kept"
    # The value in force, with the Family's answer beside it (an editor
    # drawn from it is database/test_pledge_share_methods_postgresql's).
    from playwright.sync_api import expect

    page.goto(component_origin + SHARES_EVERY)
    # The values cell clamps each value (#2124): read the value itself, not
    # the cell with its Show all control and full-text bubble.
    cells = row(page, 3).locator(".value-clamp")
    expect(cells.filter(has_text="Stock gift")).to_have_count(1)
    # Each method by its short label; the full label is its tooltip and the
    # visually hidden text a screen reader hears (#2198).
    shown = (
        "c => { const d = c.cloneNode(true);"
        " d.querySelectorAll('.visually-hidden').forEach((e) => e.remove());"
        " return d.textContent; }"
    )
    family = cells.filter(has_text="Stock gift")
    assert family.evaluate(shown) == (
        "$1,200.00 a year, Weekly ($23.08 each)Online, Other: Stock gift"
    )
    assert family.locator("[title]").first.get_attribute("title") == "Online giving"
    assert family.locator(".visually-hidden").first.text_content() == "Online giving"
    reviewer = cells.filter(has_text="Weekly").last
    assert reviewer.evaluate(shown) == ("$1,200.00 a year, Weekly ($23.08 each)Online")


def test_a_pledge_s_year_and_payment_make_no_row_taller(page, component_origin):
    """On a laptop the amount, each payment and the share methods are whole,
    each on its line, in a row as tall as one with a single line (its
    decisions take that height), and the table still fits its box (#4460)."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + PATH)
    value = row(page, 1).locator(".value-clamp")
    assert value.inner_text().split("\n")[:2] == [
        "$1,200.00 a year,",
        "Weekly ($23.08 each)",
    ]
    assert value.evaluate("e => e.scrollHeight <= e.clientHeight + 1")
    assert row(page, 1).locator(".cell-more").count() == 0
    heights = [row(page, index).bounding_box()["height"] for index in (1, 2)]
    assert abs(heights[0] - heights[1]) < 1, heights
    assert page.locator(".table-scroll").first.evaluate(
        "e => e.scrollWidth <= e.clientWidth"
    )


@pytest.mark.parametrize("width", [320, 700, 900, 1100, 1280, 1366])
def test_no_pledge_is_cut_without_show_all(page, component_origin, width):
    """A pledge's three lines can wrap where the column is narrow: a value
    that isn't whole then has its Show all (#4460)."""
    from .pledges_components import SHARES, SHARES_EVERY

    page.set_viewport_size({"width": width, "height": 768})
    cut = []
    for path in (PATH, SHARES, SHARES_EVERY):
        page.goto(component_origin + path)
        cut += page.evaluate(
            """() => [...document.querySelectorAll('.value-clamp')]
              .filter((e) => e.checkVisibility() &&
                e.scrollHeight > e.clientHeight + 1 &&
                !e.parentElement.querySelector('.tip-toggle'))
              .map((e) => e.innerText)"""
        )
    assert cut == []


def test_a_zero_pledge_hides_and_sends_no_share_methods(page, component_origin):
    """No frequency (a zero pledge) hides the share methods, as the Family
    form does; the post says none were sent for it."""
    page.goto(component_origin + PATH)
    sent = posts_to(page, component_origin, EDITED)
    editor, group = share_editor(page, 3)
    editor.get_by_label("Annual pledge in dollars").fill("0")
    editor.get_by_label("Frequency").select_option("")
    hidden(group)
    editor.get_by_role("button", name="Save").click()
    has_text(page.locator("#pledges-notice"), EDITED_NOTICE)
    body = sent[-1]
    assert "value_shares=1" in body and "value_share_" not in body


def test_a_stale_share_method_edit_is_refused_in_place(page, component_origin):
    """An Edit someone else's change made stale is answered with the page as
    it is, saying nothing was recorded; the row stays To review."""
    from .pledges_components import STALE, STALE_NOTICE

    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    posts_to(page, component_origin, STALE)
    editor, group = share_editor(page, 3)
    group.get_by_label("Online giving").uncheck()
    editor.get_by_role("button", name="Save").click()
    has_text(page.locator("#pledges-notice"), STALE_NOTICE)
    assert offered(row(page, 3)) == ["accept", "edit", "ignore"]
    assert page.evaluate(MARKED) == "kept"
