"""Union fields in a browser: the Type select, its fields, and numbered
items, and their states under axe (#2216 tasks 3.1 and 3.2, against the
fake module).

UI-R-010, UI-R-011, UI-R-013, UI-R-014, UI-R-015, UI-A-002.
"""

from urllib.parse import parse_qs

import pytest
from playwright.sync_api import expect

from parishkit.sync.modules import registry, storage

from ..revisions import rewrite_revision
from .conftest import ENGINES, axe_violations, refill, visit
from .test_modules_browser import (
    ADMIN,
    MODULE,
    NAME,
    SCHEMES,
    WIDTHS,
    add_rule,
    history_tab,
    save,
)
from .test_settings_browser import hold_posts

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

MINISTRY = {"type": "ministry", "ministries": ["Lectors"]}
WORKGROUP = {"type": "workgroup", "workgroup": "Readers", "leaders_only": True}
SOURCES = [MINISTRY, WORKGROUP]
TOP = "el => el.getBoundingClientRect().top + window.scrollY"


def open_rule(page, app, sources):
    """A rule with these sources, its page open; returns its id."""
    rule = add_rule(sources=sources)
    visit(page, app.url(f"{MODULE}rules/{rule}/"))
    return rule


def sources_of(rule):
    """A rule's sources as the newest revision stores them."""
    return storage.find(storage.newest(NAME).document, "rules", rule)[1]["sources"]


def saved(page):
    """Selects Save and waits for its outcome."""
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")


# ---- The Type select (3.1) ---------------------------------------------------


def test_a_type_shows_only_its_own_fields(page, app):
    """UI-R-014: another type's fields show in place of the old one's,
    which are kept until Save; the line under Type names what the save
    drops, and only the chosen type's fields are sent. The select keeps
    focus and its place (UI-R-010, UI-R-011)."""
    rule = open_rule(page, app, [MINISTRY])
    select = page.locator("#f-sources--0--type")
    ministries = page.locator("#f-sources--0--ministry--ministries")
    workgroup = page.locator("#f-sources--0--workgroup--workgroup")
    drops = page.locator("#f-sources--0--type-drops")
    expect(ministries).to_be_visible()
    expect(workgroup).to_be_hidden()
    expect(drops).to_have_text("")
    top = select.evaluate(TOP)
    # One line of room for those words, and not one more for a problem.
    room = drops.evaluate("el => el.offsetHeight")
    under = drops.evaluate(TOP) - top - select.evaluate("el => el.offsetHeight")
    assert room >= 20 and under < 10
    select.focus()
    select.select_option("workgroup")
    expect(workgroup).to_be_visible()
    expect(ministries).to_be_hidden()
    expect(drops).to_have_text("Saving drops Ministry › Ministries.")
    expect(select).to_be_focused()
    assert abs(select.evaluate(TOP) - top) < 0.5
    assert abs(drops.evaluate("el => el.offsetHeight") - room) < 0.5
    workgroup.fill("Ushers")
    # Back again: what was there is still there, and the other type's
    # words are kept too.
    select.select_option("ministry")
    expect(ministries).to_have_value("Lectors")
    expect(drops).to_have_text("Saving drops Workgroup › Workgroup.")
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
    select.select_option("workgroup")
    expect(workgroup).to_have_value("Ushers")
    with page.expect_request(lambda request: request.method == "POST") as posted:
        saved(page)
    body = posted.value.post_data
    assert "sources.0.workgroup.workgroup" in body
    assert "sources.0.ministry" not in body, parse_qs(body)
    assert sources_of(rule) == [
        {"type": "workgroup", "workgroup": "Ushers", "leaders_only": False}
    ]
    # Saved: what it dropped is gone.
    expect(drops).to_have_text("")
    select.select_option("ministry")
    expect(ministries).to_have_value("")


def test_a_type_refilled_as_the_page_shows_has_its_own_fields(page, app):
    """A type that the browser refills without an event on Back shows its
    own fields (UI-R-014), and Save follows."""
    open_rule(page, app, [MINISTRY])
    refill(page, "#f-sources--0--type", "workgroup")
    expect(page.locator("#f-sources--0--workgroup--workgroup")).to_be_editable()
    expect(page.locator("#f-sources--0--ministry--ministries")).to_be_hidden()
    expect(page.locator("#cf-save")).not_to_have_attribute("aria-disabled", "true")


def test_a_refused_save_keeps_the_other_types_fields(page, app):
    """Until a save succeeds, what was typed for another type is kept,
    though it was never sent; the mark on a field goes when its type does
    (UI-R-015)."""
    rule = open_rule(page, app, [MINISTRY])
    select = page.locator("#f-sources--0--type")
    page.locator("#f-sources--0--ministry--ministries").fill("Lectors\nChoir")
    select.select_option("workgroup")
    workgroup = page.locator("#f-sources--0--workgroup--workgroup")
    workgroup.fill("x" * 41)
    page.locator("#cf-save").click()
    entry = page.locator("#cf-region .error-summary li")
    expect(entry).to_have_text("Source 1 › Workgroup: Enter at most 40 characters.")
    expect(workgroup).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#f-sources--0--type-drops")).to_have_text(
        "Saving drops Ministry › Ministries."
    )
    select.select_option("ministry")
    ministries = page.locator("#f-sources--0--ministry--ministries")
    expect(ministries).to_have_value("Lectors\nChoir")
    expect(ministries).to_be_editable()
    expect(entry).to_be_hidden()
    saved(page)
    assert sources_of(rule) == [
        {"type": "ministry", "ministries": ["Lectors", "Choir"]}
    ]


def test_a_save_that_gets_no_answer_keeps_every_field(page, app):
    """No answer: nothing on the page changed, hidden fields included, and
    every control works again."""
    open_rule(page, app, [MINISTRY])
    select = page.locator("#f-sources--0--type")
    select.select_option("workgroup")
    held = hold_posts(page, "/rules/")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saving")
    held[0].abort()
    expect(page.locator("#cf-status")).not_to_contain_text("Saving…")
    select.select_option("ministry")
    expect(page.locator("#f-sources--0--ministry--ministries")).to_have_value("Lectors")
    page.locator("#f-sources-add").click()
    expect(page.locator("[data-cf-title]")).to_have_text(["Source 1", "Source 2"])


# ---- Items (3.1) -------------------------------------------------------------


def test_items_are_added_and_removed_in_place(page, app):
    """Add puts a new item last, focus on its Type, and moves nothing above
    it, itself included (UI-R-011); Remove renumbers the rest and gives
    focus to the next item, else Add. The list's line says each, and Save
    follows (UI-R-013)."""
    rule = open_rule(page, app, SOURCES)
    titles = page.locator("[data-cf-title]")
    line = page.locator("#f-sources-changed")
    add = page.locator("#f-sources-add")
    save_button = page.locator("#cf-save")
    expect(titles).to_have_text(["Source 1", "Source 2"])
    expect(save_button).to_have_attribute("aria-disabled", "true")
    top = add.evaluate(TOP)
    add.focus()
    page.keyboard.press("Enter")
    expect(titles).to_have_text(["Source 1", "Source 2", "Source 3"])
    expect(page.locator("#f-sources--n1--type")).to_be_focused()
    expect(line).to_have_text("Added source 3.")
    expect(save_button).not_to_have_attribute("aria-disabled", "true")
    assert abs(add.evaluate(TOP) - top) < 0.5  # engines round differently
    page.locator("#f-sources--n1--ministry--ministries").fill("Choir")
    page.get_by_role("button", name="Remove source 1").click()
    expect(titles).to_have_text(["Source 1", "Source 2"])
    expect(page.locator("#f-sources--1--type")).to_be_focused()
    expect(line).to_have_text("Removed source 1. Saving keeps the change.")
    assert abs(add.evaluate(TOP) - top) < 0.5
    expect(page.get_by_role("group", name="Source 2")).to_contain_text("Ministries")
    saved(page)
    assert sources_of(rule) == [
        WORKGROUP,
        {"type": "ministry", "ministries": ["Choir"]},
    ]


def test_removing_the_last_item_says_the_list_is_empty(page, app):
    """The only item removed: focus on Add, the empty words shown, and the
    removal alone is a change, saved, and guarded when leaving."""
    rule = open_rule(page, app, [MINISTRY])
    none = page.locator("#f-sources [data-cf-none]")
    expect(none).to_be_hidden()
    page.get_by_role("button", name="Remove source 1").click()
    expect(none).to_be_visible()
    expect(page.locator("#f-sources-add")).to_be_focused()
    page.get_by_role("link", name="Return to Fake module").click()
    expect(page.locator("#leave-dialog")).to_be_visible()
    page.get_by_role("button", name="Stay on this page").click()
    saved(page)
    assert sources_of(rule) == []
    expect(none).to_be_visible()


def test_an_added_then_removed_item_is_no_change(page, app):
    """Back to the items as drawn, nothing is left to save."""
    open_rule(page, app, [MINISTRY])
    page.locator("#f-sources-add").click()
    page.get_by_role("button", name="Remove source 2").click()
    expect(page.locator("#f-sources--0--type")).to_be_focused()
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")


def test_a_list_inside_a_variant_works_the_same(page, app):
    """The module's own union: Not set, then a type with a list of unions,
    whose copied item has names of its own."""
    visit(page, app.url(MODULE))
    page.locator("#f-delivery--type").select_option("folder")
    page.locator("#f-delivery--folder--copies-add").click()
    page.locator("#f-delivery--folder--copies--n1--type").select_option("workgroup")
    page.locator("#f-delivery--folder--copies--n1--workgroup--workgroup").fill("Ushers")
    page.locator("#f-delivery--type").select_option("by-email")
    drops = page.locator("#f-delivery--type-drops")
    expect(drops).to_have_text("Saving drops Folder › Copies.")
    expect(page.locator("#f-delivery--by_2d_email--options--tone")).to_be_visible()
    page.locator("#f-delivery--type").select_option("folder")
    saved(page)
    assert storage.newest(NAME).document["delivery"] == {
        "type": "folder",
        "address": "reports",
        "copies": [{"type": "workgroup", "workgroup": "Ushers", "leaders_only": False}],
    }


def test_a_default_item_edited_is_named_as_dropped(page, app, monkeypatch):
    """A list that starts with an item: untouched, it is no edit to lose;
    edited, the list is named, though its items are the same ones."""
    copies = registry.tree(NAME).child("delivery").variants["folder"].child("copies")
    monkeypatch.setattr(copies, "default", [WORKGROUP])
    visit(page, app.url(MODULE))
    select = page.locator("#f-delivery--type")
    drops = page.locator("#f-delivery--type-drops")
    select.select_option("folder")
    select.select_option("by-email")
    expect(drops).to_have_text("")
    select.select_option("folder")
    page.locator("#f-delivery--folder--copies--0--workgroup--workgroup").fill("Ushers")
    select.select_option("by-email")
    expect(drops).to_have_text("Saving drops Folder › Copies.")


# ---- Config that fails today's checks ----------------------------------------


def open_stuck(page, app, sources):
    """A rule whose sources an older Sync saved, which fail today's checks;
    its page open. Returns its id."""
    rule = add_rule()
    revision = storage.newest(NAME)
    revision.document["rules"][0]["sources"] = sources
    rewrite_revision(revision)
    visit(page, app.url(f"{MODULE}rules/{rule}/"))
    return rule


def test_the_error_summary_follows_the_items(page, app):
    """UI-R-015: once an item is removed or its type changed, the summary
    has no entry for anything in it, a read-only field's and one about no
    field included, and the others name their items by their new numbers."""
    open_stuck(
        page,
        app,
        [
            {**WORKGROUP, "workgroup": "x" * 41 + "\nx"},  # read-only
            WORKGROUP,
            WORKGROUP,
            MINISTRY,
        ],
    )
    for key in "12":
        page.locator(f"#f-sources--{key}--workgroup--workgroup").fill("x" * 41)
    page.locator("#cf-save").click()
    entries = page.locator("#cf-region .error-summary li")
    shown = page.locator("#cf-region .error-summary li:not(.is-cleared)")
    long = "Workgroup: Enter at most 40 characters."
    expect(entries).to_have_count(3)
    # One about a part of source 4 no field shows, as notices.html draws it
    # (no model here refuses such a part of what a form sends).
    page.locator("#cf-region .error-summary ul").evaluate(
        """list => {
            const entry = document.createElement("li");
            entry.setAttribute("data-error-inside", "f-sources--3--type");
            const item = document.createElement("span");
            item.setAttribute("data-error-item", "f-sources--3-title");
            item.textContent = "Source 4";
            entry.append(item, " › an unexpected field: No.");
            list.append(entry);
        }"""
    )
    expect(entries.nth(0)).to_have_text(f"Source 1 › {long}")
    expect(entries.nth(2)).to_have_text(f"Source 3 › {long}")
    expect(entries.nth(3)).to_contain_text("Source 4 › an unexpected field: ")
    page.locator("#f-sources--0--type").select_option("ministry")
    expect(shown).to_have_count(3)
    expect(page.locator("#f-sources--0--workgroup--workgroup-error")).to_have_text("")
    page.get_by_role("button", name="Remove source 2").click()
    expect(shown).to_have_count(2)
    expect(shown.nth(0)).to_have_text(f"Source 2 › {long}")
    expect(shown.nth(1)).to_contain_text("Source 3 › an unexpected field: ")
    page.locator("#f-sources--3--type").select_option("workgroup")
    expect(shown).to_have_count(1)
    page.get_by_role("button", name="Remove source 2").click()
    expect(shown).to_have_count(0)
    expect(page.locator("#cf-region .error-summary")).to_be_hidden()


def test_an_unknown_types_fields_are_named_until_the_save(page, app):
    """A stored type that is no choice: its fields are shown read-only and
    named once another is chosen, through a refused save too, after which
    it can still be chosen again; the save that drops them says so."""
    rule = open_stuck(page, app, [{"type": "retired", "name": "Choir"}])
    select = page.locator("#f-sources--0--type")
    drops = page.locator("#f-sources--0--type-drops")
    name = page.locator("#f-sources--0--retired--name")
    workgroup = page.locator("#f-sources--0--workgroup--workgroup")
    expect(name).to_have_text("Choir")
    select.select_option("workgroup")
    expect(name).to_be_hidden()
    expect(drops).to_have_text("Saving drops Retired › Name.")
    workgroup.fill("x" * 41)
    page.locator("#cf-save").click()
    expect(page.locator("#cf-region .error-summary li")).to_have_count(1)
    expect(drops).to_have_text("Saving drops Retired › Name.")
    select.select_option("retired")
    expect(name).to_be_visible()
    select.select_option("workgroup")
    workgroup.fill("Ushers")
    saved(page)
    assert sources_of(rule)[0]["workgroup"] == "Ushers"
    assert storage.newest(NAME).summary.endswith("; dropped Name")


# ---- History (3.2) -----------------------------------------------------------


def change_type(rule):
    """Another session changes a rule's source to a workgroup."""
    record = storage.find(storage.newest(NAME).document, "rules", rule)[1]
    storage.save_record(
        NAME,
        "rules",
        rule,
        {**record, "sources": [WORKGROUP]},
        actor=ADMIN,
        base=storage.record_base(NAME, rule),
    )


def test_compare_and_revert_across_a_change_of_type(page, app):
    """Compare names each variant and what went with the old one; Revert
    puts the old type and its fields back."""
    rule = add_rule(sources=[MINISTRY])
    change_type(rule)
    visit(page, app.url(f"{MODULE}rules/{rule}/"))
    history_tab(page)
    page.locator("#compare-3").click()
    expect(page.locator(".cf-diff-field h4")).to_have_text(
        [
            "Sources › Source 1 (Workgroup) › Type",
            "Sources › Source 1 (Ministry) › Ministries",
            "Sources › Source 1 (Workgroup) › Workgroup",
            "Sources › Source 1 (Workgroup) › Leaders only",
        ]
    )
    page.locator("#revert-2").click()
    page.locator("#revert-go").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Reverted to revision 2")
    assert sources_of(rule) == [MINISTRY]
    page.get_by_role("tab", name="Rule").click()
    expect(page.locator("#f-sources--0--type")).to_have_value("ministry")


# ---- States under axe --------------------------------------------------------


def show_changed(page):
    """Another type chosen (its drops said) and an item added."""
    page.locator("#f-sources--0--type").select_option("workgroup")
    page.locator("#f-sources-add").click()
    expect(page.locator("[data-cf-title]")).to_have_count(3)


def show_refused(page):
    """A problem inside an item."""
    page.locator("#f-sources--1--workgroup--workgroup").fill("x" * 41)
    page.locator("#cf-save").click()
    expect(page.locator("#cf-region .error-summary li a")).to_have_count(1)


def show_compare(page):
    """A change of type compared."""
    history_tab(page)
    page.locator("#compare-3").click()
    expect(page.locator(".cf-diff-panel")).to_be_visible()


STATES = {
    "items": (SOURCES, None),
    "no-items": ([], None),
    "changed": (SOURCES, show_changed),
    "refused": (SOURCES, show_refused),
    "compare": ([MINISTRY], show_compare),
    "nested": (None, None),
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_union_states_have_no_axe_violations(
    browser_engine, app, axe_source, state, width, scheme
):
    """Each state, at each width, in each scheme; none scrolls sideways."""
    sources, show = STATES[state]
    if state == "nested":
        save(delivery={"type": "folder", "copies": SOURCES})
        url = MODULE
    else:
        rule = add_rule(sources=sources)
        url = f"{MODULE}rules/{rule}/"
        if state == "compare":
            change_type(rule)
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(url))
        if show:
            show(page)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
