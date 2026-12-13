"""The Users page's tabs (#3146; admin-portal spec, "Portal user management").

Users, Leaders to add and Email leaders are the shared tabs
(components/tabs.html, web/tabs.py), each with its table's row count, and
their three tables are the shared table parts whole: what a table needs, the
shared code has for every table (the Administrator's rule). The tables'
contents are tested in the database and browser suites.
"""

import re

import pytest

from parishkit.stewardship.accounts.user_views import user_tabs
from parishkit.stewardship.web.tables import paginate

from .test_admin_page_names import COMMENT, TEMPLATE_DIR

SHEETS = TEMPLATE_DIR.parents[1] / "static/stewardship"
PANELS = ("users", "leaders", "emails")


def table(count):
    """A drawn table of ``count`` rows, one page of 25."""
    return paginate(list(range(count)), {})


def panel(key):
    """One tab's template, without its comments."""
    return COMMENT.sub("", (TEMPLATE_DIR / f"users-{key}.html").read_text())


def test_each_tab_has_its_tables_whole_row_count():
    """Users first and the default; a count is of every row, not a page's."""
    tabs = user_tabs(
        "/admin/users/",
        {"leaders_page": "2"},
        {"users": table(4), "leaders": table(60), "emails": table(0)},
    )
    assert tabs.default == tabs.selected == "users"
    assert [(str(tab.label), tab.count) for tab in tabs.tabs] == [
        ("Users", 4),
        ("Leaders to add", 60),
        ("Email leaders", 0),
    ]
    # A tab's link carries no table's view.
    assert [tab.href for tab in tabs.tabs] == [
        f"/admin/users/?tab={key}" for key in PANELS
    ]


def test_a_table_that_is_not_there_has_no_count():
    """Leaders that could not be read, or nothing to email: left out, not 0."""
    tabs = user_tabs(
        "/admin/users/",
        {"tab": "leaders"},
        {"users": table(1), "leaders": None, "emails": None},
    )
    assert tabs.selected == "leaders"
    assert [tab.count for tab in tabs.tabs] == [1, None, None]


@pytest.mark.parametrize("key", PANELS)
def test_each_table_is_the_shared_parts_whole(key):
    """Each tab draws one .data-table in a .table-scroll, between the shared
    navigators, with the shared sort headings, and no style or script of its
    own; nothing in the page's sheet names a table or the cut-short cell."""
    text = panel(key)
    assert text.count("<table ") == text.count('<div class="table-scroll"') == 1
    assert re.search(r'<table class="data-table[ "]', text)
    assert text.count('"stewardship/table-navigator.html"') == 2
    assert "{% sort_heading " in text
    assert "<style" not in text and "<script" not in text and "style=" not in text


def test_the_page_sheet_has_no_rule_for_the_tabs_tables():
    """The Administrator's rule: a table's look is the shared sheet's, so
    stewardship-users.css names none of the three tables, no cell of a
    .data-table and not .cell-ellipsis."""
    css = re.sub(
        r"/\*.*?\*/", "", (SHEETS / "stewardship-users.css").read_text(), flags=re.S
    )
    for name in ("cell-ellipsis", "data-table", "table-scroll", "table-nav", "tabs"):
        assert f".{name}" not in css, name
    for key in PANELS:
        assert f"{key}-table" not in css, key


def test_leaders_to_add_has_no_role_column():
    """Every leader imported gets the one role, so the table leaves it out."""
    assert 'translate "Role"' not in panel("leaders")
    assert 'translate "Role"' in panel("users")
