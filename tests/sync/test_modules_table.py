"""The collection table on a module's page (#2216 task 2.4; Sync UI spec,
"Collection table"), against the fake module's rules: the view in the
address (search, the Show filter, sorting, paging, and nonsense in each),
its region read in place, and every answer to Turn on, Turn off, Delete
and Undo: 200 with the region, the outcome and its Undo; 400, 404, 409
out of date (naming who and when, UI-R-004) or with the config's lock;
503 during an update; and the plain-browser forms (UI-R-003)."""

import re
from contextlib import contextmanager
from urllib.parse import unquote
from uuid import uuid4

import pytest
from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext

from parishkit.sync.modules import storage, table, views

from .lines import parts
from .revisions import plant_revision, rewrite_revision
from .test_csp import inline_parts
from .test_modules_pages import settings_form

NAME = "fake-module"
B = "b@example.org"
ADMIN = "admin@example.org"
MODULE = f"/modules/{NAME}/"
BULK = f"{MODULE}rules/bulk/"
UNDO = f"{MODULE}rules/undo/"
SCRIPT = {"X-ParishKit-Inplace": "1"}
TABLE = {**SCRIPT, "X-ParishKit-Region": "ct-rules"}
ALL = ["lectors@example.org", "readers@example.org", "ushers@example.org"]

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_module")]


def add_rule(group, actor=B, **fields):
    """Add a rule through storage; return its id."""
    _, record_id = storage.add_record(
        NAME, "rules", {"group": group, **fields}, actor=actor
    )
    return record_id


def words(response):
    """The status line words an answer carries."""
    return unquote(response.headers.get("X-ParishKit-Status", ""))


def body(response):
    """An answer's HTML, its apostrophes as typed."""
    return response.content.decode().replace("&#x27;", "'")


def names(html):
    """The rules the table lists, in order (their row headers)."""
    return re.findall(
        r'<th class="ct-name" scope="row"><a href="[^"]+"[^>]*>([^<]+)</a>', html
    )


def stored(record_id):
    """A rule as the newest revision stores it, or None."""
    return storage.find(storage.newest(NAME).document, "rules", record_id)[1]


def bulk(client, action, ids, view="", headers=TABLE, bases=None):
    """Post a bulk change for ``ids`` with each one's current token (or
    ``bases``), as the table does: carrying the page's address (``view``,
    its query), as every request from the page does."""
    data = {"action": action, "ids": ids}
    for record_id in ids:
        base = (bases or {}).get(record_id)
        data[f"base-{record_id}"] = str(
            storage.record_base(NAME, record_id) if base is None else base
        )
    return client.post(BULK + ("?" + view if view else ""), data, headers=headers)


def plant_rules(count, actor=B):
    """Store ``count`` rules (rule-000 …, every other one on, priorities
    1 to 9) as one revision, as a large real config would be after its
    import; return their ids in name order."""
    seed = add_rule("seed@example.org", actor=actor)
    newest = storage.newest(NAME)
    template = stored(seed)
    planted = [
        {
            **template,
            "id": uuid4().hex,
            "group": f"rule-{index:03}@example.org",
            "enabled": index % 2 == 0,
            "priority": index % 9 + 1,
        }
        for index in range(count)
    ]
    ids = [rule["id"] for rule in planted]
    plant_revision(
        module=NAME,
        number=newest.number + 1,
        actor=actor,
        config_version=newest.config_version,
        document={**newest.document, "rules": planted},
        kind="save",
        touched={"module": False, "records": sorted([*ids, seed])},
        collections=["rules"],
    )
    return ids


@pytest.fixture
def rules():
    """Three rules: lectors (priority 7, on), readers (2, off), ushers
    (5, on), added in that order by B."""
    return {
        "lectors": add_rule("lectors@example.org", priority=7, enabled=True),
        "readers": add_rule("readers@example.org", priority=2),
        "ushers": add_rule("ushers@example.org", enabled=True),
    }


# ---- The table and its view ---------------------------------------------------


def test_the_table_lists_each_rule_with_its_columns_and_actions(signed_in, rules):
    """Each rule's row: its name as the row header linking to its page, its
    scalar fields (the unique group address is the name, not a column),
    who changed it last, its Status as a word and an icon (UI-R-022), a
    tickbox and Edit, Duplicate and Delete named for it (UI-A-003), and
    its revision token. Nothing selected: the bar's actions are
    unavailable with the reason (UI-R-013)."""
    response = signed_in.get(MODULE)
    html = body(response)
    assert names(html) == ALL
    headings = re.findall(r'id="ct-sort-rules-([^"]+)"', html)
    assert headings == ["record-name", "priority", "last-change", "on-off"]
    assert 'aria-sort="ascending"><button class="sort"' in html
    lectors = rules["lectors"]
    row = html[html.index(f'data-ct-row="{lectors}"') :]
    row = row[: row.index("</tr>")]
    assert '<td class="num">7</td>' in row
    assert f'<span class="cell-sub">{B}</span>' in row
    assert "badge badge-success" in row and ">On</span>" in row
    assert 'aria-label="Select lectors@example.org"' in row
    for action in ("Edit", "Duplicate", "Delete"):
        assert f'aria-label="{action} lectors@example.org"' in row
    assert f'href="{MODULE}rules/new/?from={lectors}"' in row
    token = storage.record_base(NAME, lectors)
    assert f'name="base-{lectors}" value="{token}" form="ct-bulk-rules"' in row
    assert f'href="{MODULE}rules/new/"' in html
    for action in ("on", "off", "delete"):
        assert re.search(rf'id="ct-{action}-rules" aria-disabled="true"', html)
    reason = "Select rules to turn them on or off, or to delete them."
    assert (
        'id="ct-reason-rules" data-ct-reason data-reason-owner data-line-parts>'
        f"{parts('ct-reason-rules', reason=reason)}</span>" in html
    )
    assert "Showing 1–3 of 3." in html
    assert inline_parts(response.content.decode()) == []


def test_every_action_is_marked_for_the_reload_lock(signed_in, rules):
    """Add, the bar's actions, Duplicate and Delete name the line their
    reason goes on (data-cf-action): config-form.js makes them
    unavailable once the page shows settings no longer stored."""
    html = signed_in.get(MODULE).content.decode()
    marked = re.findall(r'<(?:a|button)[^>]*data-cf-action="ct-reason-rules"', html)
    # Add, Turn on, Turn off, Delete, then Duplicate and Delete per row.
    assert len(marked) == 4 + 2 * len(rules)


def test_an_empty_table_says_why_and_what_to_do(signed_in):
    """UI-R-031: headings kept, why it is empty and the next step."""
    html = body(signed_in.get(MODULE))
    assert 'id="ct-sort-rules-record-name"' in html
    assert "No rules yet" in html and "Select Add rule to add the first." in html
    assert ">Add a rule to use these actions.</span>" in html
    assert "No rules shown." in html


def test_search_matches_names_and_column_values(signed_in, rules):
    """Search is case-insensitive over the name and the values shown, and
    a search with no match names it and offers to clear it."""
    assert names(body(signed_in.get(MODULE + "?q=READ"))) == ["readers@example.org"]
    assert names(body(signed_in.get(MODULE + "?q=7"))) == ["lectors@example.org"]
    html = body(signed_in.get(MODULE + "?q=zumba"))
    assert names(html) == []
    assert "No rules match “zumba”" in html
    assert "3 rules in all." in html and 'data-ct-clear="search">Clear search' in html
    assert 'value="zumba" aria-label="Search rules"' in html


def test_the_show_filter_lists_the_rules_that_are_off(signed_in, rules):
    """?status=off: only rules that are off, the choice checked, the counts
    beside it; with none off, or none matching, the empty row says so."""
    html = body(signed_in.get(MODULE + "?status=off"))
    assert names(html) == ["readers@example.org"]
    assert re.search(
        r'value="off" checked data-ct-filter>Off '
        r'<span class="count" id="ct-count-off-rules">1<',
        html,
    )
    assert 'id="ct-count-all-rules">3<' in html
    assert "Showing 1–1 of 1 (3 in all)." in html
    storage.set_enabled(
        NAME,
        "rules",
        {rules["readers"]: storage.record_base(NAME, rules["readers"])},
        True,
        actor=B,
    )
    html = body(signed_in.get(MODULE + "?status=off"))
    assert (
        "No rules are off" in html and 'data-ct-clear="filter">Show all rules' in html
    )
    html = body(signed_in.get(MODULE + "?status=off&q=zumba"))
    assert "No rules that are off match “zumba”" in html
    assert 'data-ct-clear="all">Show all rules' in html


@pytest.mark.parametrize(
    ("sort", "order", "aria"),
    [
        ("", ["lectors", "readers", "ushers"], ("record-name", "ascending")),
        (
            "-record-name",
            ["ushers", "readers", "lectors"],
            ("record-name", "descending"),
        ),
        ("priority", ["readers", "ushers", "lectors"], ("priority", "ascending")),
        ("-priority", ["lectors", "ushers", "readers"], ("priority", "descending")),
        ("on-off", ["lectors", "ushers", "readers"], ("on-off", "ascending")),
        ("-on-off", ["readers", "lectors", "ushers"], ("on-off", "descending")),
        ("last-change", ["lectors", "readers", "ushers"], ("last-change", "ascending")),
        (
            "-last-change",
            ["ushers", "readers", "lectors"],
            ("last-change", "descending"),
        ),
    ],
)
def test_sorting_by_each_heading(signed_in, rules, sort, order, aria):
    """Each heading sorts its column, ascending first, then the other way
    (its button asks for the next); only the sorted heading has
    aria-sort, and ties keep name order."""
    html = body(signed_in.get(f"{MODULE}?sort={sort}"))
    assert names(html) == [f"{rule}@example.org" for rule in order]
    assert re.findall(
        r'aria-sort="([a-z]+)"><button[^>]*id="ct-sort-rules-([^"]+)"', html
    ) == [(aria[1], aria[0])]
    following = f"-{aria[0]}" if aria[1] == "ascending" else aria[0]
    assert re.search(rf'value="{following}" id="ct-sort-rules-{aria[0]}"', html)
    if sort:
        assert f'name="sort" value="{sort}" form="ct-nav-rules"' in html


def many(count):
    """``count`` rules, rule-00 … (their names sort in that order)."""
    return [add_rule(f"rule-{index:02}@example.org") for index in range(count)]


def test_paging_shows_25_50_100_or_all_rows(signed_in):
    """25 rows a page by default; Next and Previous ask for their page; a
    page past the end shows the last; All shows every row."""
    many(30)
    html = body(signed_in.get(MODULE))
    assert len(names(html)) == 25 and "Showing 1–25 of 30." in html
    assert 'name="p" value="2" id="ct-next-rules"' in html
    assert re.search(r'id="ct-previous-rules" aria-disabled="true"', html)
    html = body(signed_in.get(MODULE + "?p=2"))
    assert names(html)[0] == "rule-25@example.org" and "Showing 26–30 of 30." in html
    assert 'name="p" value="1" id="ct-previous-rules"' in html
    assert "Showing 26–30 of 30." in body(signed_in.get(MODULE + "?p=99"))
    html = body(signed_in.get(MODULE + "?per_page=all"))
    assert len(names(html)) == 30
    assert '<option value="all" selected>All</option>' in html


@pytest.mark.parametrize(
    "query",
    [
        "status=broken",
        "status=",
        "sort=group",
        "sort=--priority",
        "sort=id",
        "sort=enabled",
        "per_page=7",
        "per_page=",
        "p=0",
        "p=-1",
        "p=²",
        "p=99999999999999",
        "p=1.5",
        "q=" + "x" * 500,
        "status=off&status=junk",
    ],
)
def test_nonsense_in_the_view_is_read_as_the_default(signed_in, rules, query):
    """Nonsense in any of the view's names is the default, never a 500."""
    response = signed_in.get(f"{MODULE}?{query}")
    assert response.status_code == 200
    html = body(response)
    if not query.startswith("q="):
        assert names(html) == ALL
        assert (
            'aria-sort="ascending"><button class="sort" type="submit" '
            'form="ct-nav-rules" name="sort" value="-record-name"'
        ) in html


def test_a_long_search_is_cut_and_its_spaces_folded():
    """The server reads at most 200 characters, spaces folded."""
    view = table.read_view(
        QueryDict("q=" + "  a   b " + "x" * 400), "", [table.NAME], ("all", "off")
    )
    assert view.q.startswith("a b x") and len(view.q) == table.MAX_SEARCH


def test_a_view_comes_back_from_its_query():
    """The address a view gives reads back as the same view; defaults are
    left out, and another table's prefix keeps them apart."""
    keys = table.sort_keys(views.registry.tree(NAME).child("rules").item)
    view = table.View("lect", "off", "priority", True, "50", 2)
    query = view.query("rules.")
    assert query == (
        "rules.q=lect&rules.status=off&rules.sort=-priority&rules.per_page=50&rules.p=2"
    )
    offered = table.filters(True, False)
    assert table.read_view(QueryDict(query), "rules.", keys, offered) == view
    assert table.read_view(QueryDict(query), "", keys, offered) == table.View()
    assert table.View().query() == ""


def test_only_a_filter_that_is_offered_is_read():
    """Off needs records that turn on and off; Broken needs to know what is
    broken. Any other is read as All."""
    assert table.filters(True, True) == ("all", "broken", "off")
    for enabled, known, read in (
        (True, True, ["broken", "off"]),
        (True, False, ["all", "off"]),
        (False, True, ["broken", "all"]),
        (False, False, ["all", "all"]),
    ):
        offered = table.filters(enabled, known)
        assert [
            table.read_view(QueryDict(f"status={status}"), "", [], offered).status
            for status in ("broken", "off")
        ] == read


def test_a_read_answers_with_the_table_region(signed_in, rules):
    """The helper's read gets the region alone, what it shows on the
    reads' line, and the counts beside the Show filter; never an Undo."""
    response = signed_in.get(MODULE + "?status=off", headers=TABLE)
    assert response.status_code == 200
    assert response.headers["X-ParishKit-Region"] == "ct-rules"
    assert words(response) == "Showing 1–1 of 1 (3 in all)."
    html = body(response)
    assert html.startswith(f'<div class="ct-view" data-url="{MODULE}?status=off"')
    assert '<template data-inplace-also="ct-count-off-rules">1</template>' in html
    assert 'data-inplace-also="ct-undo-rules"' not in html
    assert "<html" not in html


def test_enter_in_the_search_sends_the_sort_shown(signed_in, rules):
    """The reads' form's first submit button, its default (which Enter in
    the search box clicks, script or not), is a hidden one before every
    heading's sort, marking a new search (``search``; with script it
    clears the page instead); the sort shown goes as a hidden field."""
    html = body(signed_in.get(MODULE + "?sort=-priority"))
    nav = html[html.index('<form class="ct-nav"') :]
    first = nav[: nav.index("</form>")]
    assert re.search(
        r'data-ct-nav><button class="visually-hidden" type="submit" tabindex="-1"'
        r' aria-hidden="true" name="search" value="1" data-inplace-resets="p">'
        r"Search</button>",
        first,
    )
    assert first.index("visually-hidden") < html.index("ct-sort-rules-") - html.index(
        '<form class="ct-nav"'
    )
    assert (
        '<input type="hidden" name="sort" value="-priority" form="ct-nav-rules">'
    ) in html


def test_a_search_sent_without_script_starts_on_the_first_page(signed_in):
    """Enter in the search box without script sends the page shown too
    (its hidden control) and the default button's mark: the new search
    starts on the first page, and the mark is never in the address the
    answer names, nor carried by a read (the form owns it)."""
    many(30)
    html = body(signed_in.get(MODULE + "?q=rule&p=2&search=1"))
    assert "Showing 1–25 of 30" in html
    assert f'<div class="ct-view" data-url="{MODULE}?q=rule"' in html
    assert 'data-owns="q status sort per_page p search"' in html
    # The page alone (a pager's, a re-read's) is kept.
    assert "Showing 26–30 of 30" in body(signed_in.get(MODULE + "?q=rule&p=2"))


def test_the_page_address_keeps_the_view(signed_in, rules):
    """The page names its address with the table's view (config-form.js
    puts a region's address in the bar)."""
    html = body(signed_in.get(MODULE + "?status=off&sort=-priority&rows=50"))
    assert f'data-url="{MODULE}?rows=50&amp;status=off&amp;sort=-priority"' in html


# ---- Turn on, Turn off, Delete and Undo ----------------------------------------


def test_turning_rules_on_is_one_revision_with_undo(signed_in, rules):
    """Turn on: one bulk revision for every rule named; the answer is the
    table in the view it came from, the outcome, the counts and an Undo
    of that revision beside the bar."""
    ids = [rules["readers"], rules["lectors"]]
    before = storage.newest(NAME).number
    response = bulk(signed_in, "on", ids, view="sort=-priority")
    assert response.status_code == 200, words(response)
    revision = storage.newest(NAME)
    assert (revision.number, revision.kind) == (before + 1, "bulk")
    assert stored(rules["readers"])["enabled"] is True
    assert words(response) == (
        f"Turned on 1 rule. Saved as revision {revision.number}; the next run uses it."
    )
    html = body(response)
    assert names(html) == [
        "lectors@example.org",
        "ushers@example.org",
        "readers@example.org",
    ]
    assert f'name="number" value="{revision.number}"' in html
    assert '<template data-inplace-also="ct-count-off-rules">0</template>' in html
    assert "data-inplace-focus" not in html  # focus stays on the button


def test_turning_rules_off(signed_in, rules):
    """Turn off, named for each rule it changed."""
    response = bulk(signed_in, "off", [rules["lectors"], rules["ushers"]])
    assert response.status_code == 200
    assert words(response).startswith("Turned off 2 rules. Saved as revision")
    assert stored(rules["ushers"])["enabled"] is False


def test_turning_on_what_is_on_changes_nothing_and_offers_no_undo(signed_in, rules):
    """Nothing saved, so the Undo beside the bar goes."""
    before = storage.newest(NAME).number
    response = bulk(signed_in, "on", [rules["lectors"]])
    assert response.status_code == 200
    assert words(response) == "Nothing changed: the selected rule was already on."
    assert storage.newest(NAME).number == before
    html = body(response)
    assert '<template data-inplace-also="ct-undo-rules"></template>' in html


def test_deleting_one_rule_names_it_and_focuses_the_table(signed_in, rules):
    """A row's Delete: one revision, the rule named, and the table frame
    takes focus with the outcome on the bar's line (the row is gone)."""
    response = bulk(signed_in, "delete", [rules["readers"]])
    assert response.status_code == 200
    assert stored(rules["readers"]) is None
    assert words(response).startswith("Deleted readers@example.org. Saved as revision")
    html = body(response)
    assert 'data-inplace-focus data-inplace-status="ct-status-rules"' in html
    assert "readers@example.org" not in names(html)
    assert 'data-inplace-also="ct-undo-rules"><form' in html


def test_deleting_several_rules_counts_them(signed_in, rules):
    """The selection's Delete: all of them in one revision."""
    response = bulk(signed_in, "delete", [rules["readers"], rules["ushers"]])
    assert words(response).startswith("Deleted 2 rules.")
    assert storage.newest(NAME).touched["records"] == sorted(
        [rules["readers"], rules["ushers"]]
    )


def test_a_page_past_the_end_after_deleting_shows_the_last(signed_in):
    """Deleting the last page's rows answers with the last page left."""
    ids = many(26)
    response = bulk(signed_in, "delete", [ids[-1]], view="p=2")
    html = body(response)
    assert "Showing 1–25 of 25." in html
    assert f'<div class="ct-view" data-url="{MODULE}"' in html


def test_undo_puts_the_rules_back(signed_in, rules):
    """Undo restores what the bulk change changed, as a new revision; the
    table takes focus and the Undo goes."""
    bulk(signed_in, "delete", [rules["readers"]])
    undone = storage.newest(NAME).number
    response = signed_in.post(UNDO, {"number": undone}, headers=TABLE)
    assert response.status_code == 200, words(response)
    assert stored(rules["readers"]) is not None
    revision = storage.newest(NAME)
    assert revision.kind == "undo"
    assert words(response) == (
        f"Undid revision {undone}. "
        f"Saved as revision {revision.number}; the next run uses it."
    )
    html = body(response)
    assert "data-inplace-focus" in html
    assert '<template data-inplace-also="ct-undo-rules"></template>' in html


def test_undo_after_a_later_change_is_out_of_date(signed_in, rules):
    """A later change to a rule the bulk change touched refuses its Undo
    (409), naming who changed it."""
    bulk(signed_in, "off", [rules["lectors"]])
    undone = storage.newest(NAME).number
    storage.save_record(
        NAME,
        "rules",
        rules["lectors"],
        {**stored(rules["lectors"]), "priority": 3},
        actor="c@example.org",
        base=storage.record_base(NAME, rules["lectors"]),
    )
    response = signed_in.post(UNDO, {"number": undone}, headers=TABLE)
    assert response.status_code == 409
    assert response.json()["error"] == "out_of_date"
    assert "c@example.org saved a change just now" in response.json()["message"]


@pytest.mark.parametrize("number", ["", "x", "99"])
def test_undo_of_nothing_or_no_bulk_change_is_refused(signed_in, rules, number):
    """No number (400), no such revision (404), not a bulk change (409)."""
    if number == "99":
        response = signed_in.post(UNDO, {"number": 1}, headers=TABLE)
        assert response.status_code == 409
        assert response.json()["error"] == "not_undoable"
        number = "999"
    response = signed_in.post(UNDO, {"number": number}, headers=TABLE)
    assert response.status_code == (404 if number == "999" else 400)


def test_a_bulk_change_after_someone_elses_is_out_of_date(signed_in, rules):
    """UI-R-004: a rule changed since its row was shown refuses the whole
    change (all or none), naming who and when; nothing is saved."""
    shown = storage.record_base(NAME, rules["readers"])
    storage.set_enabled(
        NAME, "rules", {rules["readers"]: shown}, True, actor="c@example.org"
    )
    before = storage.newest(NAME).number
    response = bulk(
        signed_in,
        "off",
        [rules["lectors"], rules["readers"]],
        bases={rules["readers"]: shown},
    )
    assert response.status_code == 409
    assert response.json() == {
        "error": "out_of_date",
        "message": "Not saved: this page is out of date. c@example.org saved a "
        "change just now. Reload the page, then try again.",
    }
    assert storage.newest(NAME).number == before
    assert stored(rules["lectors"])["enabled"] is True


def test_changes_to_different_rules_are_both_saved(signed_in, rules):
    """Two administrators on the same table: changes to different rules
    are each checked against their own rows, so both are saved."""
    shown = {key: storage.record_base(NAME, value) for key, value in rules.items()}
    storage.set_enabled(
        NAME, "rules", {rules["readers"]: shown["readers"]}, True, actor="c@example.org"
    )
    response = bulk(
        signed_in, "delete", [rules["ushers"]], bases={rules["ushers"]: shown["ushers"]}
    )
    assert response.status_code == 200
    assert (
        stored(rules["readers"])["enabled"] is True and stored(rules["ushers"]) is None
    )


def test_a_rule_deleted_meanwhile_is_gone(signed_in, rules):
    """404, nothing changed."""
    shown = storage.record_base(NAME, rules["readers"])
    storage.delete_records(
        NAME, "rules", {rules["readers"]: shown}, actor="c@example.org"
    )
    response = bulk(
        signed_in, "off", [rules["readers"]], bases={rules["readers"]: shown}
    )
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"action": "rename", "ids": ["x"]}, "Choose Turn on, Turn off or Delete."),
        ({"action": "on"}, "Select the rules to change first."),
        ({"action": "delete", "ids": []}, "Select the rules to change first."),
    ],
)
def test_a_bulk_change_needs_an_action_and_rules(signed_in, rules, data, message):
    """400 with the reason, nothing saved."""
    response = signed_in.post(BULK, data, headers=TABLE)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid", "message": message}


def test_table_changes_are_refused_during_an_update(signed_in, rules, maintenance_flag):
    """503 (UI-R-013), for a bulk change and for Undo."""
    bulk(signed_in, "off", [rules["lectors"]])
    undone = storage.newest(NAME).number
    maintenance_flag.write_text("Installing 1.2\n")
    response = bulk(signed_in, "on", [rules["lectors"]])
    assert response.status_code == 503 and response.json()["error"] == "maintenance"
    response = signed_in.post(UNDO, {"number": undone}, headers=TABLE)
    assert response.status_code == 503
    assert storage.newest(NAME).number == undone


def test_config_not_upgraded_shows_every_action_unavailable(signed_in, rules):
    """Config one version behind: no row can be listed, Add and the bar's
    actions are unavailable with storage's reason (UI-R-013), and a bulk
    change is refused with it."""
    revision = storage.newest(NAME)
    revision.config_version = 2
    rewrite_revision(revision)
    html = body(signed_in.get(MODULE))
    assert "Rules can't be listed until this module's settings are upgraded." in html
    for action in ("add", "on", "off", "delete"):
        assert re.search(rf'id="ct-{action}-rules" aria-disabled="true"', html), action
    assert f'data-ct-lock="{storage.NOT_UPGRADED}"' in html
    assert f">{storage.NOT_UPGRADED}</span>" in html
    response = bulk(signed_in, "off", [rules["lectors"]])
    assert response.status_code == 409
    assert response.json()["error"] == "not_upgraded"


def test_damaged_config_refuses_table_changes(signed_in, rules):
    """Damaged config: the table's changes are refused as storage refuses
    every write but a repair (the page shows none of them)."""
    revision = storage.newest(NAME)
    revision.document = {**revision.document, "options": True}
    rewrite_revision(revision)
    html = body(signed_in.get(MODULE))
    assert "data-ct-bulk" not in html and 'id="ct-add-rules"' not in html
    assert names(html) == ALL
    response = bulk(signed_in, "delete", [rules["lectors"]])
    assert response.status_code == 409
    assert response.json()["error"] == "damaged"


def test_changes_posted_without_the_helper(signed_in, rules):
    """A browser posting the form itself goes back to the module page in
    the view it came from (303), or gets a page saying nothing changed."""
    response = bulk(signed_in, "off", [rules["lectors"]], view="status=off", headers={})
    assert response.status_code == 303
    assert response["Location"] == f"{MODULE}?status=off"
    undone = storage.newest(NAME).number
    response = signed_in.post(UNDO, {"number": undone})
    assert (response.status_code, response["Location"]) == (303, MODULE)
    response = signed_in.post(BULK, {"action": "nonsense"})
    assert response.status_code == 400
    assert "Nothing was changed" in response.content.decode()


# ---- Values stored in another kind (config failing today's checks) ------------


def plant_document(rules, actor=B):
    """Store ``rules`` (dicts, each given an id) as the newest revision, as
    config failing today's checks may hold them; return their ids."""
    newest = storage.newest(NAME)
    planted = [
        {"id": f"{newest.number:016x}{n:016x}", **rule} for n, rule in enumerate(rules)
    ]
    plant_revision(
        module=NAME,
        number=newest.number + 1,
        actor=actor,
        config_version=newest.config_version,
        document={**newest.document, "rules": planted},
        kind="save",
        touched={"module": False, "records": sorted(r["id"] for r in planted)},
        collections=["rules"],
    )
    return [rule["id"] for rule in planted]


def a_rule(group, **fields):
    """A whole stored rule (every field), as planted config holds it."""
    return {
        "group": group,
        "enabled": False,
        "priority": 5,
        "handling": {"when_leaving": "remove", "tone": "plain"},
        "link": None,
        "sources": [],
        **fields,
    }


def test_names_that_read_as_numbers_sort_as_text(signed_in):
    """A name is text, whatever it looks like: "Nan" (a given name, which
    Decimal reads as not-a-number) sorts beside "12" and "1_000" without
    failing, case aside, in either direction."""
    plant_document([a_rule("Nan"), a_rule("12"), a_rule("1_000"), a_rule("abe")])
    for query, order in (
        ("", ["12", "1_000", "abe", "Nan"]),
        ("?sort=-record-name", ["Nan", "abe", "1_000", "12"]),
    ):
        response = signed_in.get(MODULE + query)
        assert response.status_code == 200
        assert names(body(response)) == order


def test_a_number_column_sorts_numbers_then_other_values_then_nothing():
    """Values of a number column stored in another kind (text, "nan", a
    flag) sort after the numbers, as text, in either direction; nothing
    is last. Keys never compare a number with text."""
    item = views.registry.tree(NAME).child("rules").item

    def row(label, priority):
        """A row whose priority is ``priority``."""
        return table.Row(
            id=label,
            label=label,
            url="",
            duplicate="",
            state="",
            status="",
            cells=[{"key": "priority", "order": table.order(priority, "integer")}],
            base=0,
            who="",
            at=None,
            index=0,
        )

    rows = [
        row("a", 9),
        row("b", "nan"),
        row("c", 2),
        row("d", None),
        row("e", True),
        row("f", "10"),
        row("g", float("nan")),
    ]
    assert item.child("priority").kind == "integer"
    up = table.sorted_rows(rows, table.View(sort="priority"))
    # Other values as text, A to Z ("10", "nan", "nan", "true"), ties in
    # name order, after the numbers either way.
    assert [r.id for r in up] == ["c", "a", "f", "b", "g", "e", "d"]
    down = table.sorted_rows(rows, table.View(sort="priority", descending=True))
    assert [r.id for r in down] == ["a", "c", "f", "b", "g", "e", "d"]
    assert table.order("sNaN", "decimal") == (table.OTHER, "snan")
    assert table.order("0.5", "decimal")[0] == table.VALID


@pytest.mark.parametrize(
    ("value", "shown_as"),
    [("maybe", "Maybe (not a valid choice)"), (None, "Not set (not a valid choice)")],
)
def test_an_on_off_that_is_neither_is_shown_and_both_actions_repair_it(
    signed_in, value, shown_as
):
    """A stored enabled that isn't true or false is shown as stored, never
    as Off; it isn't counted or filtered as off; and Turn on and Turn off
    each change it (storage.enabled_is, the test both use)."""
    (odd,) = plant_document([a_rule("odd", enabled=value)])
    html = body(signed_in.get(MODULE))
    row = html[html.index(f'data-ct-row="{odd}"') :]
    row = row[: row.index("</tr>")]
    assert 'data-ct-state="invalid"' in row
    assert f"{shown_as}</span>" in row and ">Off<" not in row
    assert 'id="ct-count-off-rules">0<' in html
    assert names(body(signed_in.get(MODULE + "?status=off"))) == []
    assert not storage.enabled_is(stored(odd), True)
    assert not storage.enabled_is(stored(odd), False)
    response = bulk(signed_in, "off", [odd])
    assert words(response).startswith("Turned off 1 rule. Saved as revision")
    assert stored(odd)["enabled"] is False


@pytest.mark.parametrize("action", ["on", "off"])
@pytest.mark.parametrize("value", [0, 1, 0.0])
def test_a_number_stored_as_on_off_is_neither_and_both_actions_repair_it(
    signed_in, value, action
):
    """0, 1 and 0.0 are no On or Off (schema.display: "0 (not a valid
    choice)"): the row is neither, isn't counted or filtered as off, and
    Turn on and Turn off each save a change (schema.same: 0 is not false).
    Only config failing today's checks keeps such a value ("maybe" here:
    valid config is normalized to true or false)."""
    odd, _ = plant_document(
        [a_rule("odd", enabled=value), a_rule("x", enabled="maybe")]
    )
    html = body(signed_in.get(MODULE))
    row = html[html.index(f'data-ct-row="{odd}"') :]
    row = row[: row.index("</tr>")]
    assert 'data-ct-state="invalid"' in row and "(not a valid choice)</span>" in row
    assert 'id="ct-count-off-rules">0<' in html
    assert not storage.enabled_is(stored(odd), True)
    assert not storage.enabled_is(stored(odd), False)
    response = bulk(signed_in, action, [odd])
    assert response.status_code == 200, words(response)
    assert words(response).startswith(f"Turned {action} 1 rule. Saved as")
    assert stored(odd)["enabled"] is (action == "on")


# ---- What depends on the newest revision (views.page_state) -------------------


def test_a_table_change_answers_with_history_and_the_revert_token(signed_in, rules):
    """The answer puts History (the new revision current) and the Revert
    token for the new revision in place, the same as the page renders
    them, so a Revert from the same page is not out of date."""
    response = bulk(signed_in, "off", [rules["lectors"]])
    newest = storage.newest(NAME).number
    html = body(response)
    history = html[html.index('<template data-inplace-also="history-region">') :]
    history = history[: history.index("</template>")]
    assert f'<td class="num">{newest}</td>' in history
    assert f'id="revert-{newest}"' in history and 'data-revert="1"' in history
    assert (
        '<template data-inplace-also="revert-base"><input type="hidden" '
        f'name="base" value="{newest}" data-revert-next="{newest + 1}"></template>'
    ) in html
    page = body(signed_in.get(MODULE))
    base = f'<input type="hidden" name="base" value="{newest}"'
    assert f'<span id="revert-base">{base}' in page
    reverted = signed_in.post(
        f"{MODULE}revert/", {"number": 1, "base": newest}, headers=views_region()
    )
    assert reverted.status_code == 200, reverted.content


def views_region():
    """The in-place helper's headers for the page's region."""
    return {**SCRIPT, "X-ParishKit-Region": "cf-region"}


def test_a_read_finding_the_config_changed_state_answers_with_the_reload_lock(
    signed_in, rules
):
    """A read names the state its page was drawn for (shown). The same
    state: nothing more. Another (damaged since, by another session): the
    switch redrawn for it and the reload lock's words, which make every
    action unavailable (config-form.js; UI-R-013), as storage now refuses
    every change but a repair."""
    response = signed_in.get(MODULE + "?shown=ok", headers=TABLE)
    assert "data-cf-reload" not in body(response)
    assert 'data-inplace-also="switch-fake-module"' not in body(response)
    newest = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=newest.number + 1,
        actor="c@example.org",
        config_version=newest.config_version,
        document={**newest.document, "options": True},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    html = body(signed_in.get(MODULE + "?shown=ok", headers=TABLE))
    assert f'data-cf-reload="{views.STATE_RELOAD}"' in html.replace("&#x27;", "'")
    assert '<template data-inplace-also="switch-fake-module">' in html
    assert storage.can_change(NAME, storage.newest(NAME)).code == "damaged"
    # A page drawn for the damage reads it without the lock.
    assert "data-cf-reload" not in body(
        signed_in.get(MODULE + "?shown=damaged", headers=TABLE)
    )


def test_a_read_finding_the_config_upgraded_answers_with_the_reload_lock(
    signed_in, rules
):
    """A page drawn for config not upgraded, read after it was: the lock."""
    html = body(signed_in.get(MODULE + "?shown=not_upgraded", headers=TABLE))
    assert "data-cf-reload" in html


def test_only_a_tables_read_honours_shown(signed_in, rules):
    """``shown`` is a table read's question: a full page with it in its
    address (bookmarked, or from a read made without script) and the
    page's own region answer are drawn for the state now, with no reload
    lock that would come back on every load (review F4)."""
    assert "data-cf-reload" in body(
        signed_in.get(MODULE + "?shown=not_upgraded", headers=TABLE)
    )
    assert "data-cf-reload" not in body(signed_in.get(MODULE + "?shown=not_upgraded"))
    assert "data-cf-reload" not in body(
        signed_in.get(MODULE + "?shown=not_upgraded", headers=views_region())
    )


def test_a_write_never_honours_shown(signed_in, rules):
    """A table's write (a POST to its region) answers for the state now,
    whatever ``shown`` its address still holds: module-requests.js gives a
    write the page's query less shown and search, and the server asks
    only a GET read (review r8 #3). Here the address says the page was
    drawn for config not upgraded, as a bookmarked read made without
    script would."""
    view = f"shown=not_upgraded&{table.SEARCHED}=1&status=on"
    response = bulk(signed_in, "off", [rules["readers"]], view=view)
    assert response.status_code == 200, words(response)
    assert stored(rules["readers"])["enabled"] is False
    assert "data-cf-reload" not in body(response)


def test_a_read_without_script_with_shown_is_unchanged(signed_in, rules):
    """The no-script read (the nav form's GET, with shown and search in
    its address) still answers with the page for the view asked, drawn
    for the state now, with no reload lock."""
    view = f"shown=not_upgraded&{table.SEARCHED}=1&q=read"
    response = signed_in.get(f"{MODULE}?{view}")
    assert response.status_code == 200
    html = body(response)
    assert names(html) == ["readers@example.org"]
    assert "data-cf-reload" not in html


def test_the_page_renders_its_state_for_reads_to_name(signed_in, rules):
    """The reads' form names the state the page was drawn for."""
    html = body(signed_in.get(MODULE))
    assert '<input type="hidden" name="shown" value="ok">' in html


# ---- The view kept across the page's own changes (UI-R-012) --------------------


def test_a_save_keeps_the_tables_view_and_historys(signed_in, rules):
    """Save posts with the page's address (module-requests.js): its answer
    shows the table in that view and keeps it, and History's, in the
    address it gives (config-form.js puts it in the bar)."""
    query = "status=off&q=read&rows=50"
    response = signed_in.post(
        f"{MODULE}?{query}", settings_form(retries="4"), headers=views_region()
    )
    assert response.status_code == 200, words(response)
    assert words(response).startswith("Saved as revision")
    html = body(response)
    assert names(html) == ["readers@example.org"]
    assert f'data-url="{MODULE}?rows=50&amp;q=read&amp;status=off"' in html


def test_a_revert_and_a_reset_keep_the_tables_view(signed_in, rules):
    """Revert answers on History with the table's view kept; so does a
    Reset of damaged config."""
    newest = storage.newest(NAME).number
    response = signed_in.post(
        f"{MODULE}revert/?status=off",
        {"number": 1, "base": newest},
        headers=views_region(),
    )
    assert response.status_code == 200
    assert f'data-url="{MODULE}?tab=history&amp;status=off"' in body(response)
    newest = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=newest.number + 1,
        actor=B,
        config_version=newest.config_version,
        document={**newest.document, "options": True},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    response = signed_in.post(
        f"{MODULE}reset/?q=x", {"base": newest.number + 1}, headers=views_region()
    )
    assert response.status_code == 200, words(response)
    assert f'data-url="{MODULE}?q=x"' in body(response)


def test_historys_address_keeps_the_tables_view(signed_in, rules):
    """A page of History, read with the page's address, gives an address
    that keeps the table's view."""
    response = signed_in.get(
        f"{MODULE}?tab=history&rows=50&status=off",
        headers={**SCRIPT, "X-ParishKit-Region": "history-region"},
    )
    assert f'data-url="{MODULE}?tab=history&amp;rows=50&amp;status=off"' in body(
        response
    )


# ---- Refusals by the module's checks ------------------------------------------


@contextmanager
def strict_model(fake_module):
    """The fake module's model with two checks of its own, in place for a
    ``with`` block: keep at least one rule (a whole-config check) and at
    most two (the Rules field's)."""
    from pydantic import field_validator, model_validator

    original = fake_module.config_model

    class Strict(original):
        """The same fields, with the checks."""

        @model_validator(mode="after")
        def keep_one(self):
            """At least one rule."""
            if not self.rules:
                raise ValueError("Keep at least one rule.")
            return self

        @field_validator("rules")
        @classmethod
        def at_most_two(cls, value):
            """At most two rules."""
            if len(value) > 2:
                raise ValueError("Keep at most two rules")
            return value

    object.__setattr__(fake_module, "config_model", Strict)
    try:
        yield
    finally:
        object.__setattr__(fake_module, "config_model", original)


def test_a_delete_the_modules_checks_refuse_names_the_rule_and_problem(
    signed_in, fake_module
):
    """400, naming what was deleted and the problem in the module's words,
    for the table's line (the form's "problems shown" would point at
    nothing there); nothing saved."""
    lectors = add_rule("lectors@example.org")
    before = storage.newest(NAME).number
    with strict_model(fake_module):
        response = bulk(signed_in, "delete", [lectors])
    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid",
        "message": "Not saved: deleting lectors@example.org would break this "
        "module's checks. Keep at least one rule.",
    }
    assert storage.newest(NAME).number == before


def test_an_undo_the_modules_checks_refuse_names_the_change_and_problem(
    signed_in, fake_module
):
    """Undo of a delete that would leave three rules: refused naming the
    revision and what it changed, and the problem by its field's title."""
    one, two = add_rule("one@example.org"), add_rule("two@example.org")
    bulk(signed_in, "delete", [two])
    undone = storage.newest(NAME).number
    add_rule("three@example.org")
    with strict_model(fake_module):
        response = signed_in.post(UNDO, {"number": undone}, headers=TABLE)
    assert response.status_code == 400
    assert response.json()["message"] == (
        f"Not saved: undoing revision {undone} (Deleted two@example.org) would "
        "break this module's checks. Rules: Keep at most two rules."
    )
    assert stored(one) is not None


def test_get_is_not_allowed_on_table_changes(signed_in):
    """Changes are POSTs only."""
    assert signed_in.get(BULK).status_code == 405
    assert signed_in.get(UNDO).status_code == 405


def test_an_unknown_collection_is_not_found(signed_in):
    """A collection the module doesn't have is 404."""
    response = signed_in.post(f"{MODULE}nope/bulk/", {"action": "on"}, headers=TABLE)
    assert response.status_code == 404


# ---- Scale (the real configs: 102 group rules, 76 rosters) ---------------------


@pytest.mark.parametrize(
    "query", ["", "?per_page=all", "?sort=-priority&status=off", "?q=rule-05"]
)
def test_the_tables_queries_do_not_grow_with_its_rows(signed_in, query):
    """The module page and the table's region read the same number of
    queries for 3 rules as for 120 (no query per row)."""

    def count(url, **headers):
        """The queries one GET of ``url`` makes."""
        with CaptureQueriesContext(connection) as queries:
            assert signed_in.get(url, headers=headers).status_code == 200
        return len(queries)

    plant_rules(3)
    small = (count(MODULE + query), count(MODULE + query, **TABLE))
    plant_rules(120)
    assert len(names(body(signed_in.get(MODULE + "?per_page=all")))) == 120
    assert (count(MODULE + query), count(MODULE + query, **TABLE)) == small


def test_bulk_changes_and_undo_of_many_rules_take_a_fixed_number_of_queries(
    signed_in,
):
    """Turning off 100 rules, and its Undo, read and write in a number of
    queries that doesn't grow with the rules named."""

    def count(ids):
        """The queries of one Turn off of ``ids`` and of its Undo."""
        touches = storage.last_touches(NAME)
        bases = {record_id: touches[record_id][0] for record_id in ids}
        with CaptureQueriesContext(connection) as changed:
            assert bulk(signed_in, "off", ids, bases=bases).status_code == 200
        undone = storage.newest(NAME).number
        with CaptureQueriesContext(connection) as undo:
            response = signed_in.post(UNDO, {"number": undone}, headers=TABLE)
            assert response.status_code == 200
        return len(changed), len(undo)

    ids = plant_rules(200)[::2]  # the rules that are on
    assert count(ids[:2]) == count(ids)
