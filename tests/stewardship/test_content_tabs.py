"""Pages and emails' tabs: which one lists a page or an email, and its address
(#1063). The drawn page is in the database and browser tests."""

import re

import pytest
from django.http import QueryDict
from django.template.loader import get_template
from django.urls import reverse

from parishkit.stewardship.accounts import admin_navigation
from parishkit.stewardship.accounts.campaign_wizard_models import item_key
from parishkit.stewardship.accounts.content_editor import SIGNED_OUT_PAGES
from parishkit.stewardship.accounts.content_forms import EMAIL_LABELS, PAGE_LABELS
from parishkit.stewardship.accounts.content_tabs import (
    OUTSIDE,
    TABS,
    catalog_url,
    content_tabs,
    item_tab,
    origin_tab,
    outcome_id,
    patch_tab,
    tab_of,
)

PATH = "/admin/campaign/content/"


def test_every_text_is_on_one_tab():
    """The texts outside the form are those a Family sees signed out; every other
    page, the parish's own among them, is on the Family form's tab."""
    assert set(OUTSIDE) == SIGNED_OUT_PAGES <= set(PAGE_LABELS)
    for slot in [*PAGE_LABELS, "own_1"]:
        assert tab_of("page", slot) == ("outside" if slot in OUTSIDE else "form")
    for slot in EMAIL_LABELS:
        assert tab_of("email", slot) == "emails"


@pytest.mark.parametrize(
    ("query", "chosen"),
    [
        ("", "form"),
        ("tab=form", "form"),
        ("tab=outside", "outside"),
        ("tab=emails", "emails"),
        ("tab=other", "form"),
    ],
)
def test_the_address_names_the_tab(query, chosen):
    """One that names no tab shows the first; each tab's link is its address."""
    tabs = content_tabs(PATH, QueryDict(query))
    assert tabs.selected == chosen
    assert tabs.chosen.href.endswith(f"?tab={chosen}")
    assert reverse("admin:content_catalog") == PATH
    assert catalog_url(tab="emails") == PATH + "?tab=emails"


def test_every_tab_starts_with_the_line_of_an_editors_change():
    """It is the first thing that each tab draws, so it is in view when the tab opens
    again (#4493); Add a page ends there too."""
    include = '{% include "stewardship/components/review-outcome.html"'
    for key, _label, template in TABS:
        assert outcome_id(key) == f"content-outcome-{key}"
        source = get_template(template).template.source
        drawn = re.sub(r"{% comment %}.*?{% endcomment %}", "", source, flags=re.S)
        assert f"{include} with outcome_id=outcome_id %}}" in drawn
        assert drawn.index(include) < drawn.index("<h2"), template
        assert 'class="panel"' not in drawn[: drawn.index(include)], template
    added = get_template("stewardship/own-page-add.html").template.source
    assert "return_url=catalog_url outcome_id=outcome_id" in added


def test_a_kept_item_and_a_saved_change_name_their_tab():
    """The campaign wizard returns by what was kept or saved."""
    identifier = "12345678-1234-4234-8234-123456789abc"
    assert item_tab(item_key("page", "welcome")) == "form"
    assert item_tab(item_key("page", "login_help")) == "outside"
    assert item_tab(item_key("page", "access_denied", identifier)) == "outside"
    assert item_tab(item_key("email", "initial", identifier)) == "emails"
    row = {"operation": "add", "section": "content", "id": identifier}
    saved = row | {"values": {"kind": "email", "slot": "reminder"}}
    assert patch_tab([row, saved]) == "emails"
    schedule = {"section": "schedules", "values": {"kind": "email"}}
    assert patch_tab([schedule, row, None]) == "form"


@pytest.mark.parametrize(
    "origin,query,tab",
    [
        (("content_edit", {"kind": "page", "slot": "login_help"}), "", "outside"),
        (("content_revision", {"kind": "email", "slot": "initial"}), "", "emails"),
        (("content_catalog", {}), "tab=emails", "emails"),
        (("content_catalog", {}), "", None),
        (("schedule_settings", {}), "", None),
        (None, None, None),
    ],
)
def test_a_removal_returns_to_the_tab_it_was_made_on(origin, query, tab):
    """Its change names no text, so the page it was confirmed on says it."""
    assert origin_tab(origin, query) == tab


def test_a_remembered_page_keeps_its_query():
    """Change status leads back to the tab the change was made on."""

    class Request:
        session = {}

    request = Request()
    admin_navigation.remember_origin(request, "a", path=catalog_url(tab="emails"))
    admin_navigation.remember_origin(request, "b", path=PATH)
    assert admin_navigation.change_query(request, "a") == "tab=emails"
    assert admin_navigation.change_query(request, "b") == ""
    assert admin_navigation.change_query(request, "c") == ""
