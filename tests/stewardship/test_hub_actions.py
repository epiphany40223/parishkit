"""The Family hub's row actions (#2064): the stream page's own icons and dialogs.

A hub tab's changes are given their items' rows as the stream's review
worklist decorates them (``hub_actions``), and the panel draws them through
the worklist's own includes, posting to the stream's page.
"""

from dataclasses import replace
from datetime import date
from html import unescape

from django.urls import reverse
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts.templatetags.stewardship import address_breaks
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.reports.hub_actions import (
    attach,
    attach_request,
    census_subject,
)
from parishkit.stewardship.reports.hub_census import FieldRow
from parishkit.stewardship.reports.hub_streams import participate_label

from .hub_samples import (
    ANSWERS,
    HOME_ID,
    NAMES,
    STREAM_PAGES,
    census_worklist,
    family_tab,
    hub_rows,
    hub_shape,
    pledge_tab,
    stream_page_links,
)
from .test_hub_census import render

# The first Member's change's census worklist item id (``HOME_ID`` is the
# Family tab's).
NAME_ID = "11111111-0000-4000-8000-000000000003"


def test_a_change_is_given_its_items_row_and_stage():
    """The hub row takes the worklist row and its placement; others stay."""
    worklist = census_worklist({"id": HOME_ID, "execution": "conflict"})
    items = {item["id"]: item for item in worklist.rows}
    hub_row = FieldRow("Home address", "9 Census Way", True, item_id=HOME_ID)
    acted = attach(hub_row, items)
    assert acted.item is items[HOME_ID]
    # The stage is the worklist's (a refresh check's Conflict, here).
    assert acted.placement.stage is Stage.CONFLICT
    assert acted.stage_label == "Conflict"
    # The line about an entered value the Family withdrew (#3281) comes too.
    assert acted.note == ""
    items[HOME_ID]["entry_note"] = "Withdrawn."
    assert attach(hub_row, items).note == "Withdrawn."
    unknown = FieldRow("Nickname", "B", True, item_id="none")
    assert attach(unknown, items) is unknown
    assert attach(None, items) is None


def test_a_confirmed_join_says_when_it_ends_after_its_outcome():
    """The Family's page and Review one at a time keep the outcome and add the
    worklist's end date (#4459); a leader's row, or one without a date, is as it
    was."""
    from .test_roster import request_row, requests_worklist

    marks = {request_row()["id"]: {"entered": True, "sequence": 1, "by": "", "at": ""}}
    row = FieldRow("Food pantry", "Join", True, note="Joined the Ministry")
    for ends, note in (
        (
            (date(2055, 12, 31), False),
            f"{row.note}. Ends on Dec 31, 2055 in ParishSoft.",
        ),
        (None, row.note),
    ):
        worklist = requests_worklist([request_row(ends=ends)], stage="all", marks=marks)
        found = {item["id"]: item for item in worklist.rows}
        [key] = found
        assert attach_request(replace(row, item_id=key), found).note == note
    unlisted = replace(row, item_id="none")
    assert attach_request(unlisted, found) is unlisted


NOW = '<span class="value-label">ParishSoft now</span>'


def family_rows(**values):
    """The Family tab's Changed table row for its home address change with
    ``values``, and Census changes' own decorated row for it."""
    worklist = census_worklist({"id": HOME_ID, "field": "email_address", **values})
    page = unescape(render("family", family_tab(worklist)))
    drawn = page.split(f'<tr id="hub-family-census-row-{HOME_ID}"')[1]
    return drawn.split("</tr>")[0], worklist.rows[0]


def test_a_change_says_what_census_changes_says_under_its_stage():
    """The hub's row says Census changes' own line, from the same decorated
    row: the decision, a refresh's Conflict, a value already held (#3751)."""
    said = {
        "Accepted.": {"decision": "approved", "handling": "manual"},
        "ParishSoft no longer holds the update.": {
            "execution": "conflict",
            "shaped": {"refresh_conflict": True},
        },
        "ParishSoft already holds this value.": {"shaped": {"already_held": True}},
    }
    for words, values in said.items():
        drawn, item = family_rows(**values)
        assert item["decision_label"].endswith(words)
        assert f'<span class="help">{item["decision_label"]}</span>' in drawn
        # Under the stage's chip, in the block that never widens its column.
        assert drawn.index('class="stage-chip') < drawn.index('class="stage-facts"')


def test_a_row_with_actions_keeps_room_for_its_line():
    """Before a decision an acting row draws the block empty, one line high,
    so "Accepted." does not push the rows below down (UI-R-011, #3751); a
    row with neither facts nor actions draws none."""
    from django.template.loader import render_to_string

    drawn, item = family_rows()
    assert item["icons"] and not item["decision_label"]
    assert '<span class="stage-facts"></span>' in drawn
    row = attach(FieldRow("Home address", "x", True, item_id=HOME_ID), items(item))
    bare = replace(row, item={**item, "icons": []})
    for quiet in (bare, replace(row, item=None)):
        drawn = render_to_string("stewardship/hub-stage.html", {"row": quiet})
        assert "stage-chip" in drawn and "stage-facts" not in drawn


def test_a_change_shows_what_parishsoft_holds_now_where_it_is_in_question():
    """A Conflict and a Not seen in ParishSoft change show the value now, "(blank)"
    for a read empty one, as Census changes does; any other stage does not, nor
    a value that was not read (#3751)."""
    drawn, _ = family_rows(execution="conflict", current_value="new@example.org")
    assert f"{NOW}{address_breaks('new@example.org')}</span>" in drawn
    drawn, _ = family_rows(execution="conflict", current_value="")
    assert f'{NOW}<span class="cell-blank">(blank)</span>' in drawn
    drawn, _ = family_rows(execution="conflict", current_available=False)
    assert NOW not in drawn
    drawn, _ = family_rows()
    assert NOW not in drawn and "Not seen in ParishSoft" not in drawn
    entered = {"decision": "approved", "execution": "resolved_external"}
    drawn, _ = family_rows(handling="manual", **entered, shaped={"not_seen": True})
    flag = '<span class="status-word">Not seen in ParishSoft</span>'
    assert flag in drawn and NOW in drawn


def test_an_address_under_a_stage_breaks_only_between_its_parts():
    """Before its "@" and its dots, not before the full stop after it; other
    words, markup and escaping stay as they are (#3759)."""
    from django.template.loader import render_to_string

    drawn = address_breaks("Entered: <b> pat.lee@example.org. Check it. 1.5")
    assert drawn == (
        "Entered: &lt;b&gt; "
        '<span class="email-address">pat<wbr>.lee<wbr>@example<wbr>.org.</span>'
        " Check it. 1.5"
    )
    chip = mark_safe('<i title="a@b.c">x</i>')
    assert address_breaks(chip) == chip
    assert address_breaks("") == ""
    # The line under the stage draws it too, not only ParishSoft now.
    row = FieldRow("Email address", "", True, item_id=HOME_ID)
    row = attach(row, items({**family_rows()[1], "entry_note": "Was a@example.org."}))
    drawn = render_to_string("stewardship/hub-stage.html", {"row": row})
    assert f'<span class="help">{address_breaks("Was a@example.org.")}</span>' in drawn


def test_a_new_members_line_says_its_facts_after_its_buttons():
    """On the addition's line what the stage says follows the actions, so it
    never moves them (UI-R-011)."""
    from django.template.loader import render_to_string

    worklist = census_worklist({"id": HOME_ID, "execution": "conflict"})
    row = FieldRow("New Member", "Zed", True, item_id=HOME_ID)
    item = {**worklist.rows[0], "hub_row": "hub-row"}
    subject = {"mark": "removed", "addition": attach(row, {HOME_ID: item})}
    line = render_to_string(
        "stewardship/components/review-census-section.html",
        {"subject": subject, "prefix": "p", "w": worklist},
    )
    assert line.count("stage-facts") == 1
    assert line.index("data-row-action") < line.index("stage-facts")


def test_a_ministry_leader_never_reads_the_update_phase_on_a_section():
    """Review one at a time draws a leader's request from the worklist's row,
    so an entered one reads Accepted there too (#1160, #3751)."""
    from django.template.loader import render_to_string

    from .test_roster import LEADER, request_row, requests_worklist

    marks = {request_row()["id"]: {"entered": True, "sequence": 1, "by": "", "at": ""}}
    worklist = requests_worklist(
        [request_row()], principal=LEADER, stage="accepted", marks=marks
    )
    item = worklist.rows[0]
    row = attach(FieldRow("Food pantry", "Join", True, item_id=item["id"]), items(item))
    drawn = render_to_string("stewardship/hub-stage.html", {"row": row})
    assert '<span class="status-word">Accepted</span>' in drawn
    assert "Entered by hand" not in drawn


def items(*rows):
    """Decorated worklist rows by their item id, as ``attach`` takes them."""
    return {row["id"]: row for row in rows}


def test_a_member_without_a_tab_has_the_worklists_name():
    """Only then: a Member with a tab is named as the tab is (#3497)."""
    item = {"member_name": "Hal Baker", "placement": None}
    row = FieldRow(participate_label("as drawn"), "Yes", True, item_id="m1-8")
    assert attach(row, {"m1-8": item}).label == row.label
    unnamed = replace(row, unnamed=True)
    assert attach(unnamed, {"m1-8": item}).label == participate_label("Hal Baker")
    assert attach(unnamed, {}) is unnamed


def test_the_family_tab_draws_the_census_pages_icons_and_dialogs():
    """Icons, the decision dialog and an Edit dialog, as Census changes has."""
    page = unescape(render("family", family_tab(census_worklist({"id": HOME_ID}))))
    panel = page.split('id="family-tabs-panel-family"')[1]
    region = panel.split('id="hub-family-content"')[1]
    # The tab's content is a region redrawn from the tab's own address.
    assert 'data-in-place-region data-refresh-url="/admin/reports/families/' in panel
    assert "?tab=family" in panel.split('id="hub-family-content"')[1].split(">")[0]
    assert '<th scope="col">Actions</th>' in region
    assert f'<tr id="hub-family-census-row-{HOME_ID}"' in region
    for action in ("accept", "edit", "ignore"):
        assert f'data-row-action="{action}"' in region
    # Every icon opens a dialog drawn here, which posts to Census changes.
    assert 'data-confirm-open="hub-family-census-decide-dialog"' in region
    assert 'id="hub-family-census-decide-dialog"' in region
    assert f'id="hub-family-census-edit-dialog-{HOME_ID}"' in region
    assert 'action="/admin/reports/census/"' in region
    # The hub redraws itself: its dialogs do not take the answer as theirs.
    assert "data-confirm-answer-page" not in region
    # No bulk bar or Add on the hub: one item per row.
    assert "hub-family-census-bulk-dialog" not in region
    assert "data-select-row" not in region
    # No sentence sends the reader to Census changes (#3180): the panel
    # links no stream's page, whatever the words.
    assert stream_page_links(panel) == []


def test_the_dialog_words_are_the_census_pages():
    """Each icon carries the same title and body the worklist gives it."""
    worklist = census_worklist({"id": HOME_ID})
    page = unescape(render("family", family_tab(worklist)))
    icons = worklist.rows[0]["icons"]
    icon = next(item for item in icons if item["action"] == "accept")
    assert f'data-confirm-body="{icon["body"]}"' in page
    assert f'data-title-one="{icon["title_one"]}"' in page


def test_no_actions_without_a_role_or_while_the_campaign_is_held():
    """A reader with no census role, or a held campaign, sees no icon."""
    for worklist in (census_worklist({"id": HOME_ID}, mutable=False), None):
        census = family_tab(worklist)
        page = unescape(render("family", census))
        panel = page.split('id="family-tabs-panel-family"')[1]
        assert '<th scope="col">Actions</th>' not in panel
        assert "data-row-action" not in panel
        assert "hub-family-census-decide-dialog" not in panel
        # Nor any link to a stream's page instead (#3180).
        assert stream_page_links(panel) == []


def test_an_added_members_addition_offers_its_actions_on_its_line():
    """A New Member's addition line carries its icons and is a focus row."""
    census = hub_shape(ANSWERS, NAMES, hub_rows())
    added = next(item for item in census.members if item.addition)
    assert added.addition is not None
    worklist = census_worklist(
        {
            "id": added.addition.item_id,
            "entity_kind": "proposed_member",
            "entity_key": "6f1c1b6e-0000-4000-8000-000000000001",
            "field": "new_member",
            "handling": "manual",
            "baseline_available": False,
            "baseline_value": None,
            "submitted_value": ANSWERS["proposed_members"][
                "6f1c1b6e-0000-4000-8000-000000000001"
            ],
        },
        prefix=f"hub-{added.key}-census",
    )
    members = tuple(
        census_subject(item, worklist) if item is added else item
        for item in census.members
    )
    page = unescape(render(added.key, census.__class__(census.family, members)))
    panel = page.split(f'id="family-tabs-panel-{added.key}"')[1]
    line = panel.split("Adding this Member:")[0].rsplit("<p", 1)[1]
    assert f'id="hub-{added.key}-census-row-{added.addition.item_id}"' in line
    assert "data-action-row" in line
    assert 'data-row-action="accept"' in panel
    assert f'id="hub-{added.key}-census-decide-dialog"' in panel


def test_accept_carries_the_census_pages_withdraw_warning():
    """An Accept that withdraws a parish addition says so in its dialog's
    warning, exactly as on Census changes (#2041)."""
    worklist = census_worklist(
        {"id": HOME_ID, "shaped": {"withdraws": "Home address (1 Parish Way)"}}
    )
    icons = worklist.rows[0]["icons"]
    accept = next(item for item in icons if item["action"] == "accept")
    assert accept["warning"]
    page = unescape(render("family", family_tab(worklist)))
    assert f'data-confirm-warning="{accept["warning"]}"' in page


def test_the_pledge_edit_offers_every_frequency_and_shows_the_reviewers_value():
    """The pledge's Edit is Pledges' editor with all its frequencies, and
    an edited pledge shows its Reviewer's value in the Changed table's
    column, beside the amount and the frequency it replaces, as an edited
    census field does (Administrator, R46 Part J)."""
    from parishkit.stewardship.reports.financial import FREQUENCY_LABELS
    from parishkit.stewardship.responses.financial import FREQUENCIES

    from .test_hub_streams import render as streams_render

    def panel(tab):
        """The Financial tab's panel drawn with ``tab``."""
        page = streams_render("financial", sections=("financial",), hub_financial=tab)
        return unescape(page).split('id="family-tabs-panel-financial"')[1]

    edited = panel(pledge_tab())
    assert "decide=back_to_review" in edited
    assert '<th scope="col">Reviewer\'s value</th>' in edited
    assert "Reviewer's value:" not in edited and "This pledge:" not in edited
    # The amount and frequency rows carry the Edit's values; the stage and
    # actions span the pledge's three rows, on the first, which has the id.
    annual, frequency, shares = edited.split("<tr")[2:5]
    assert annual.startswith(' id="hub-financial-pledges-row-')
    # Each amount is kept on one line (keep_money, #2258).
    assert '<td><span class="money">$1,300.00</span></td>' in annual
    assert 'rowspan="3"' in annual
    # Worded as the Family's answer beside it: with its installment.
    assert '<td>Monthly (<span class="money">$108.33</span> each)</td>' in frequency
    assert "rowspan" not in frequency
    assert "<td></td>" in shares
    assert 'action="/admin/reports/financial/pledges/"' in edited
    fresh = panel(pledge_tab(fresh=True))
    assert 'data-row-action="edit"' in fresh and "Reviewer's value" not in fresh
    assert '<th scope="col">Actions</th>' in fresh
    # Every frequency Pledges' editor lists (``pledge_review_views``).
    for key in FREQUENCIES:
        assert f">{FREQUENCY_LABELS[key]}</option>" in fresh


def test_staff_and_administrators_get_the_same_census_row_actions():
    """The role table gives an Administrator no census row action Staff lack
    (only the update run, which is no row action): both see the same icons."""
    staff = census_worklist({"id": HOME_ID})
    admin = census_worklist(
        {"id": HOME_ID}, roles=frozenset({"staff", "administrator"})
    )
    assert [icon["action"] for icon in staff.rows[0]["icons"]] == [
        icon["action"] for icon in admin.rows[0]["icons"]
    ]


def test_two_loaded_panels_share_no_element_id():
    """The Family tab and a Member tab, both acting, can share the page
    (a fetched panel): no element id of one is in the other."""
    import re

    family = family_tab(census_worklist({"id": HOME_ID}))
    member = family.members[0]
    change = member.changed[0].item_id
    acted = census_subject(
        member, census_worklist({"id": change}, prefix=f"hub-{member.key}-census")
    )
    census = family.__class__(family.family, (acted, *family.members[1:]), True)

    def ids(key):
        """The element ids in the chosen panel's markup."""
        panel = render(key, census).split(f'id="family-tabs-panel-{key}"')[1]
        panel = panel.split('class="tabs-panel"')[0]
        return set(re.findall(r'\bid="([^"]+)"', panel))

    first, second = ids("family"), ids(member.key)
    assert "hub-family-census-decide-dialog" in first
    assert f"hub-{member.key}-census-decide-dialog" in second
    assert not first & second


def test_each_acting_tab_draws_the_dialogs_focus_fallback():
    """The shared dialogs fall back to focusing ``{prefix}-notice`` when a
    decided row leaves the tab; the hub draws that element (empty and
    focusable) so focus stays in place instead of jumping to the page top."""
    worklist = census_worklist({"id": HOME_ID})
    page = unescape(render("family", family_tab(worklist)))
    assert (
        f'<p id="{worklist.notice_id}" class="visually-hidden" tabindex="-1">' in page
    )
    assert worklist.notice_id == "hub-family-census-notice"


def test_each_acting_section_keeps_room_for_a_decision_not_recorded():
    """Every section whose rows offer actions draws one empty line before its
    rows, where ui-v1.js says that a decision was not recorded (#3756); one
    that offers none draws no line, so it keeps no empty room."""
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    worklist = census_worklist({"id": HOME_ID})
    item = {**worklist.rows[0], "hub_row": "hub-row"}
    row = attach(FieldRow("Home address", "x", True, item_id=HOME_ID), {HOME_ID: item})
    line = (
        '<p id="{}-decision-notice" class="decision-notice" data-decision-notice></p>'
    )
    idle = SimpleNamespace(acting=False)
    bare = replace(row, item={**item, "icons": []})
    subject = family_tab(worklist).family
    pledge = pledge_tab(fresh=True)
    sections = {
        "census": ({"subject": subject}, {"subject": replace(subject, rows=(bare,))}),
        "pledge": (
            {"financial": pledge, "pledge": pledge.pledge},
            {"financial": pledge, "pledge": replace(pledge.pledge, actions=idle)},
        ),
        "answers": (
            {"rows": [row], "actions_column": True},
            {"rows": [bare], "actions_column": False},
        ),
        "ministry": ({"rows": [row], "w": worklist}, {"rows": [bare], "w": idle}),
    }
    for name, (acting, quiet) in sections.items():
        template = f"stewardship/components/review-{name}-section.html"
        drawn = render_to_string(template, acting | {"prefix": "p"})
        expected = line.format("p-ministry" if name == "ministry" else "p")
        assert drawn.count("data-decision-notice") == 1, name
        assert drawn.index(expected) < drawn.index("<table"), name
        drawn = render_to_string(template, quiet | {"prefix": "p"})
        assert "<table" in drawn and "data-decision-notice" not in drawn, name


def test_a_new_members_line_comes_after_the_notice():
    """The addition's buttons follow the line too, as ui-v1.js finds it."""
    from django.template.loader import render_to_string

    worklist = census_worklist({"id": HOME_ID})
    item = {**worklist.rows[0], "hub_row": "hub-row"}
    row = attach(FieldRow("New Member", "Zed", True, item_id=HOME_ID), {HOME_ID: item})
    subject = {"mark": "removed", "acting": True, "addition": row}
    drawn = render_to_string(
        "stewardship/components/review-census-section.html",
        {"subject": subject, "prefix": "p"},
    )
    assert drawn.index("data-decision-notice") < drawn.index("census-addition")


def test_an_edits_share_methods_are_named_by_short_label():
    """The Share methods row's Reviewer's value names each of an Edit's
    methods as the Family's answer beside it does: by its short label, the
    full one its tooltip (#2198)."""
    from parishkit.stewardship.reports.hub_actions import reviewed_rows
    from parishkit.stewardship.reports.hub_streams import financial_tab

    from .hub_samples import METADATA, shaped_pledge

    rows = financial_tab(shaped_pledge(), METADATA).pledge.rows
    item = {
        "reviewer_parts": ("$1,300.00", "Monthly", "$108.33"),
        "reviewer_shares": [
            {"id": "a", "label": "Online giving", "short": "Online", "text": ""},
            {"id": "b", "label": "Other", "short": "Other", "text": "Bonds"},
        ],
    }
    shares = reviewed_rows(rows, item)[2].reviewer
    assert str(shares) == (
        '<span title="Online giving"><span aria-hidden="true">Online</span>'
        '<span class="visually-hidden">Online giving</span></span>; Other: Bonds'
    )


def test_the_stream_link_finder_finds_each_stream_page():
    """stream_page_links finds a link to every stream page (with a query and
    fragment) and ignores data-href, so the "no link" checks above can't pass
    just because the finder stopped matching."""
    for name in STREAM_PAGES:
        page = reverse(name)
        html = f'<p><a class="x" href="{page}?tab=a#b">Open</a></p>'
        assert stream_page_links(html) == [f"{page}?tab=a#b"]
        assert stream_page_links(f'<a data-href="{page}" href="/x/">x</a>') == []
