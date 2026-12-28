"""System logs layout: level icons, compact filters, cross-link icons, no IDs."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.actor_names import FORMER, Actor
from parishkit.stewardship.accounts.policy import Capability, Principal, allows
from parishkit.stewardship.audit import log_reads
from parishkit.stewardship.audit.log_rows import (
    AUDIT_LABEL,
    LEVEL_LABELS,
    LEVELS,
    LogQuery,
    audit_row,
    change_subject,
    log_table,
    operational_row,
    page_context,
    task_subject,
)

NOW = datetime(2026, 9, 28, 12, tzinfo=UTC)
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _operational(level, index):
    """One operational row as the view hands it to the template."""
    row = operational_row(
        {
            "id": UUID(int=100 + index),
            "created_at": NOW,
            "level": level,
            "event": "task_failed",
            "actor_id": UUID(int=900),
            "correlation_id": UUID(int=200 + index),
            "context": {"outcome": "failed"},
        }
    )
    row.update(actor=None, actor_worker=True, task_subject=False, has_related=True)
    return row


def _audit():
    """A task audit entry: its subject is the task, so it links to the task page."""
    row = audit_row(
        {
            "id": UUID(int=300),
            "created_at": NOW,
            "event_type": "task_retry_requested",
            "actor_id": UUID(int=301),
            "correlation_id": UUID(int=302),
            "campaign_reference": UUID(int=303),
            "subject_id": UUID(int=304),
            "auditcontext__context": None,
        }
    )
    row.update(
        actor="admin@example.org",
        actor_worker=False,
        task_subject=True,
        has_related=True,
    )
    return row


def _render(
    query=None,
    rows=None,
    *,
    linked=False,
    depth_limited=False,
    open_changes=False,
    request=None,
):
    """Render the page from the production context builder.

    ``depth_limited`` draws the last page paging reaches. ``open_changes``
    is what the view adds: whether the reader may open a live end-date
    change's Change status (#2874). ``request`` carries the
    reader's admitted principal, which decides whether a user's name links
    to their Timeline.
    """
    rows = (
        rows
        if rows is not None
        else [
            *(_operational(level, index) for index, level in enumerate(LEVELS)),
            _audit(),
        ]
    )
    return render_to_string(
        "stewardship/logs.html",
        page_context(
            query or LogQuery(),
            log_table(
                query or LogQuery(), rows, through=NOW, action="/admin/system/logs/"
            ),
            linked=linked,
            depth_limited=depth_limited,
        )
        | {"open_changes": open_changes, "request": request},
    )


def test_ministry_labels_are_names_without_an_activity_mark():
    """Two Ministries named alike keep their names, in name order, with no
    "(inactive)" mark and no DUID (#1123, #1267)."""
    from parishkit.stewardship.audit.log_views import choice_labels

    labels = choice_labels({4: "Choir", 9: "Choir", 2: "Ushers"})
    assert labels == [(4, "Choir"), (9, "Choir"), (2, "Ushers")]


def _ministry_select(query, ministries):
    """The Ministry filter's menu, rendered with these ``(DUID, name)`` choices."""
    html = render_to_string(
        "stewardship/logs.html",
        page_context(
            query,
            log_table(query, [], through=NOW, action="/admin/system/logs/"),
            ministries=ministries,
        ),
    )
    return re.search(r'<select id="log-ministry".*?</select>', html, re.S).group(0)


@pytest.mark.parametrize("level", [*(level.lower() for level in LEVELS), "audit"])
def test_each_level_has_its_own_decorative_icon(level):
    """One matched icon per level, hidden from assistive technology."""
    html = _render()
    icon = re.search(rf'<svg class="level-icon level-icon-{level}"[^>]*>', html)
    assert icon and 'aria-hidden="true"' in icon.group(0)
    assert 'focusable="false"' in icon.group(0)
    assert "style=" not in html


def _level_cells(html):
    """Each table row's second cell (the Level column), top to bottom.

    The row header (Time) comes first, so this also proves the column order.
    """
    return re.findall(
        r'<tr[^>]*>\s*<th scope="row"(?: class="nowrap")?>.*?</th>'
        r'\s*<td class="log-level-cell">(.*?)</td>',
        html,
        re.S,
    )


def test_level_is_the_second_column_after_time():
    """Time stays first; Level, the icon column, is second (#569)."""
    head = re.search(r"<thead>(.*?)</thead>", _render(), re.S).group(1)
    headings = re.findall(r"<th\b[^>]*>(.*?)</th>", head, re.S)
    assert "Time" in headings[0] and headings[1] == "Level"


@pytest.mark.parametrize("level", LEVELS)
def test_level_cell_shows_the_level_choices_icon_with_its_name(level):
    """An operational row's Level cell is the shared icon the level choices
    use, byte for byte, named for screen readers and as a tooltip (#569)."""
    html = _render()
    cells = _level_cells(html)
    assert len(cells) == len(LEVELS) + 1
    cell = cells[LEVELS.index(level)]
    icon = render_to_string(
        "stewardship/components/level-icon.html", {"level": level.lower()}
    )
    label = str(LEVEL_LABELS[level][1])
    # The same markup appears once beside its checkbox and once in the row.
    assert icon in cell and html.count(icon) == 2
    assert f'<span class="visually-hidden">{label}</span>' in cell
    assert f'title="{label}"' in cell
    # The icon stands alone: no visible word or source line beside it.
    assert re.sub(r"<[^>]+>", "", cell.replace(label, "")).strip() == ""


def test_audit_rows_show_the_shared_audit_icon():
    """Audit records have no level; their Level cell is the shared audit icon
    the Show choices use, named for screen readers and as a tooltip, never
    the words alone, which widened the column (#601)."""
    html = _render()
    cell = _level_cells(html)[-1]
    icon = render_to_string(
        "stewardship/components/level-icon.html", {"level": "audit"}
    )
    assert icon in cell and html.count(icon) == 2
    assert f'<span class="visually-hidden">{AUDIT_LABEL}</span>' in cell
    assert f'title="{AUDIT_LABEL}"' in cell
    assert re.sub(r"<[^>]+>", "", cell.replace(str(AUDIT_LABEL), "")).strip() == ""
    assert "log-kind" not in html


def test_audit_icon_differs_in_shape_from_every_level_icon():
    """Shape, not only color, tells the audit record from each level (#601)."""

    def shapes(level):
        """The icon's shape elements as (tag, geometry), ignoring every color.

        Only geometry attributes are kept, so two icons that differ only in
        fill or stroke color compare equal and fail the test.
        """
        icon = render_to_string(
            "stewardship/components/level-icon.html", {"level": level}
        )
        body = re.search(r"<svg[^>]*>(.*)</svg>", icon, re.S).group(1)
        geometry = ("d", "x", "y", "width", "height", "rx", "cx", "cy", "r")
        return [
            (tag, tuple(re.findall(rf'\b({"|".join(geometry)})="([^"]*)"', attrs)))
            for tag, attrs in re.findall(r"<(\w+)\b([^>]*)/?>", body)
        ]

    audit = shapes("audit")
    # The outline, drawn first, is a portrait board (a clipboard), with lines.
    tag, geometry = audit[0]
    outline = dict(geometry)
    assert tag == "rect" and float(outline["height"]) > float(outline["width"])
    for level in LEVELS:
        drawn = shapes(level.lower())
        assert drawn and drawn != audit
        # No level's outline is a board: circles, a triangle, an octagon.
        assert drawn[0][0] != "rect" and drawn[0] != audit[0]


def _choices(html):
    """The Show fieldset's checkbox labels, in order."""
    fieldset = re.search(
        r'<fieldset class="log-level-choices"[^>]*>(.*?)</fieldset>', html, re.S
    ).group(1)
    return re.findall(r"<label[^>]*>(.*?)</label>", fieldset, re.S)


def test_six_kinds_of_entry_are_one_row_of_checkboxes():
    """The five levels and audit records are six checkboxes under Show, each
    with its shared icon; the Source field is gone (#601)."""
    html = _render()
    labels = _choices(html)
    names = [re.search(r'name="(\w+)"', label).group(1) for label in labels]
    assert names == [*(level.lower() for level in LEVELS), "audit"]
    for name, label in zip(names, labels, strict=True):
        assert 'type="checkbox"' in label and 'value="yes"' in label
        icon = render_to_string(
            "stewardship/components/level-icon.html", {"level": name}
        )
        assert icon in label
    assert "Audit record</label>" in html.replace(" </label>", "</label>")
    assert "<legend>Show</legend>" in html
    assert 'name="source"' not in html and "log-source" not in html
    assert ">Source<" not in html


@pytest.mark.parametrize(
    ("values", "ticked"),
    [
        ({}, ["info", "warning", "error", "critical", "audit"]),
        ({"applied": "yes", "audit": "yes"}, ["audit"]),
        ({"applied": "yes", "debug": "yes"}, ["debug"]),
        ({"source": "operational"}, ["info", "warning", "error", "critical"]),
    ],
)
def test_checkboxes_show_the_applied_choice(values, ticked):
    """Defaults are unchanged; a legacy Source arrives as its ticks (#601)."""
    labels = _choices(_render(LogQuery.parse(values)))
    checked = [
        re.search(r'name="(\w+)"', label).group(1)
        for label in labels
        if " checked>" in label
    ]
    assert checked == ticked


def test_the_choices_gate_apply_until_one_is_ticked():
    """The complete gate keeps Apply unavailable with no box ticked (#601)."""
    html = _render()
    form = re.search(r'<form id="table-filters"[^>]*>', html).group(0)
    assert "data-require-complete" in form
    fieldset = re.search(r'<fieldset class="log-level-choices"[^>]*>', html).group(0)
    assert "data-require-one" in fieldset
    assert 'data-missing-hint="Tick at least one kind of entry to show."' in fieldset
    # The hint names the group too, as it does the gated Apply button.
    assert 'aria-describedby="log-filter-hint"' in fieldset
    # Its line stays reserved, never hidden, so the table never moves (#953).
    assert '<p class="help" id="log-filter-hint" data-complete-hint="reserve">' in html


@pytest.mark.parametrize(
    ("values", "campaign_note"),
    [
        ({"applied": "yes", "info": "yes", "campaign": str(UUID(int=5))}, True),
        ({"applied": "yes", "audit": "yes", "campaign": str(UUID(int=5))}, False),
        ({"applied": "yes", "info": "yes"}, False),
        ({"applied": "yes", "info": "yes", "subject": str(UUID(int=5))}, True),
    ],
)
def test_an_empty_campaign_filter_without_audit_says_why(values, campaign_note):
    """A campaign matches only audit records, so with Audit record unticked
    the empty table says to tick it instead of the general advice."""
    html = _render(LogQuery.parse(values), rows=[])
    note = "Campaign and subject filters list audit records only; tick Audit record."
    assert (note in html) is campaign_note
    assert ("Try a wider date range" in html) is not campaign_note


def test_critical_rows_stand_out():
    """A CRITICAL entry's row is highlighted; the others are not."""
    html = _render()
    assert html.count('class="log-row-critical"') == 1


def test_log_rows_show_no_identifiers_or_technical_details():
    """Rows hold no Technical details disclosure (#1065, #2199): a download shows
    a task's identifiers, and no identifier is page text anywhere. They still
    travel in hidden inputs and links, which are not text."""
    html = _render()
    assert "technical-details" not in html
    visible = re.sub(r"<[^>]+>", " ", html)
    assert not UUID_TEXT.search(visible)


# Each cross-link icon's id suffix, accessible name and tooltip (#1065).
LINK_LABELS = {
    "related": "Show entries related to this entry",
    "actor": "Show entries by the same actor",
    "subject": "Show audit records about the same subject",
    "campaign": "Show audit records for the same campaign",
    "task": "Open this task",
}


def _links(html, row_id):
    """Map each cross-link icon on one entry to its whole opening tag."""
    return {
        kind: tag
        for tag, kind in re.findall(
            rf'(<(?:button|a)\b[^>]*\bid="log-[a-z]+-{row_id}-(\w+)"[^>]*>)', html
        )
    }


def test_entries_cross_link_through_named_icon_buttons():
    """The cross-links are row icon buttons (#1065), each named for what it
    shows with a matching tooltip, drawing its own inline icon; the task
    icon is a link to the task page."""
    html = _render()
    links = _links(html, UUID(int=300))
    assert set(links) == set(LINK_LABELS)
    for kind, tag in links.items():
        label = LINK_LABELS[kind]
        assert f'aria-label="{label}"' in tag and f'title="{label}"' in tag
        assert "icon-button" in tag
    task = links["task"]
    assert task.startswith("<a ")
    assert f'href="/admin/system/background/{UUID(int=304)}/"' in task
    for kind in ("related", "actor", "subject", "campaign"):
        assert links[kind].startswith('<button type="submit"')
    # Every row's icons sit in the one Related cell's five fixed slots.
    assert html.count('<div class="log-link-slots">') == len(LEVELS) + 1
    # A campaign filter only ever matches audit records, so it asks for them
    # alone: Audit record ticked, every level unticked (#601).
    form = re.search(
        r"<form[^>]*log-link-campaign[^>]*>(?:(?!</form>).)*</form>", html, re.S
    )
    hidden = dict(
        re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form.group(0))
    )
    assert hidden == {"applied": "yes", "audit": "yes", "campaign": str(UUID(int=303))}


@pytest.mark.parametrize(
    ("change", "absent"),
    [
        ({"has_related": False}, {"related"}),
        ({"actor_id": None}, {"actor"}),
        # A task is the entry's subject, so no subject means no task either.
        ({"subject_id": None, "task_subject": False}, {"subject", "task"}),
        ({"campaign_id": None}, {"campaign"}),
        ({"task_subject": False}, {"task"}),
    ],
)
def test_an_icon_shows_only_when_it_has_something_to_link_to(change, absent):
    """No related entries, actor, subject, campaign or task: no icon for it
    (Administrator, 2026-10-11, #1065); the other icons stay."""
    row = _audit() | change
    links = _links(_render(rows=[row]), UUID(int=300))
    assert set(links) == set(LINK_LABELS) - absent


def test_operational_entries_show_only_related_and_actor_icons():
    """Operational entries have no subject or campaign, so no icons for them."""
    links = _links(_render(), UUID(int=100))
    assert set(links) == {"related", "actor"}


def test_identifier_filters_fold_away_unless_used():
    """The three identifier filters are closed until one of them is set."""
    closed = _render()
    part = '<details id="log-identifier-filters" class="disclosure log-more-filters"'
    assert part + ">" in closed
    used = _render(
        LogQuery.parse({"applied": "yes", "audit": "yes", "actor": str(UUID(int=5))})
    )
    assert part + " open>" in used


@pytest.mark.parametrize(
    ("event", "subject", "linked"),
    [
        ("task_retry_requested", UUID(int=1), True),
        ("background_viewed", UUID(int=1), True),
        ("background_viewed", None, False),
        ("admin_login", UUID(int=1), False),
    ],
)
def test_only_task_subjects_open_the_task_page(event, subject, linked):
    """Task entries and views of one task's page link to it; other subjects don't."""
    assert task_subject({"event": event, "subject_id": subject}) is linked


@pytest.mark.parametrize(
    "roles",
    [
        frozenset({"administrator"}),
        frozenset({"staff"}),
        frozenset({"ministry_leader"}),
        frozenset({"staff", "ministry_leader"}),
    ],
)
def test_every_log_reader_can_open_the_linked_task_page(roles):
    """The "Open task" link is shown to every log reader, so each must be able
    to open the task page; a role split that breaks this must change the link.
    """
    principal = Principal(uuid4(), roles, frozenset({1}))
    for ministry_id in (None, 1):
        if allows(principal, Capability.SYSTEM_LOGS, ministry_id=ministry_id):
            assert allows(
                principal, Capability.BACKGROUND_WORK, ministry_id=ministry_id
            )


def test_the_link_to_these_filters_leaves_identifiers_out():
    """The page draws its own address for bookmarks (#536): the link filters
    only, which ui-v1.js puts in the address bar; search text and identifiers
    stay out, and a note says so while one is applied."""
    query = LogQuery.parse(
        {"text": "lag", "ministry": "42", "correlation": str(UUID(int=5))}
    )
    html = _render(query)
    link = re.search(r'<a href="([^"]*)" data-page-address>', html).group(1)
    assert link == "/admin/system/logs/?ministry=42"
    assert str(UUID(int=5)) not in link and "lag" not in link
    note = "search and identifier filters are left out of links"
    assert note in html
    assert note in _render(LogQuery.parse({"text": "lag"}))
    assert note not in _render(LogQuery.parse({"ministry": "42"}))
    region = re.search(r'<div id="log-link" data-table-sync>', html)
    assert region is not None


def test_a_followed_links_zone_is_noted_for_the_script_to_show():
    """Only a followed link with days names its zone; the note starts hidden
    and ui-v1.js shows it when the browser's zone differs."""
    query = LogQuery.parse({"start": "2026-09-01", "zone": "Asia/Tokyo"})
    note = re.search(
        r'<div class="notice notice-info" data-link-zone="([^"]+)" hidden>',
        _render(query, linked=True),
    )
    assert note and note.group(1) == "Asia/Tokyo"
    assert "data-link-zone" not in _render(query)
    assert "data-link-zone" not in _render(LogQuery.parse({"text": "x"}), linked=True)


def test_the_table_notices_sit_below_the_upper_navigator():
    """The paging limit's and a followed link's other-zone notices come and
    go with in-place answers (#3134), so they sit in the table's region after
    its upper navigator and before the table, never above the navigator
    (UI-R-011), in the slot whose room ui-v1.js keeps (data-grow-only)."""
    slot = '<div id="log-table-notices" data-grow-only>'
    query = LogQuery.parse({"start": "2026-09-01", "zone": "Asia/Tokyo"})
    html = _render(query, linked=True, depth_limited=True)
    region = html.index('<div id="table" data-table-region>')
    places = [
        region,
        html.index('class="table-nav"', region),
        html.index(slot),
        html.index("data-depth-limited"),
        html.index("data-link-zone="),
        html.index('<div class="table-scroll"', region),
    ]
    assert places == sorted(places)


def test_search_gates_apply_and_ministry_is_chosen_by_name():
    """Search refuses an address, with a hint the complete gate shows instead
    of the browser's bubble; Ministry is a choice of names whose values are
    the DUIDs entries record, never shown (#1123)."""
    html = _render(LogQuery.parse({"text": "lag", "ministry": "42"}))
    search = re.search(r'<input id="log-text"[^>]*>', html).group(0)
    assert 'pattern="[^@]*"' in search and 'value="lag"' in search
    assert 'name="text"' in search and 'maxlength="64"' in search
    assert "Search text cannot hold an email address" in html
    choices = [(42, "Choir"), (7, "Ushers")]
    ministry = _ministry_select(LogQuery.parse({"ministry": "42"}), choices)
    assert '<option value="42" selected>Choir</option>' in ministry
    assert '<option value="7">Ushers</option>' in ministry
    assert "DUID" not in ministry and ">42<" not in ministry
    # A Ministry the current data no longer has stays chosen, by a label.
    gone = _ministry_select(LogQuery.parse({"ministry": "99"}), choices)
    assert '<option value="99" selected>A Ministry no longer in ParishSoft' in gone
    assert "selected" not in _ministry_select(LogQuery(), choices)
    # The subject filter sits with the other identifiers, opened when used.
    subject = _render(LogQuery.parse({"subject": str(UUID(int=5))}))
    assert re.search(r'<details id="log-identifier-filters"[^>]* open>', subject)


def test_search_help_says_only_a_short_word_reads_the_whole_range():
    """Since the trigram indexes (#765) only a search for fewer than three
    letters or digits in a row reads every entry; the help says so (#1572),
    in the page's Help topic since its About panel went (#3196)."""
    topic = Path(__file__).parents[2] / "src/parishkit/stewardship/help/en"
    words = " ".join((topic / "system-logs.md").read_text().split())
    assert "fewer than three letters or digits in a row" in words
    assert "so narrow the range first" in words
    assert "A search reads every entry" not in words


def test_the_activity_choice_offers_sign_in_activity_in_plain_words():
    """The filter bar's Activity choice (#953) shows its applied group, and
    its explanation never asks the reader to type a type name."""
    plain = _render()
    select = re.search(
        r'<select id="log-activity" name="activity">(.*?)</select>', plain
    )
    assert select is not None
    assert re.findall(r'<option value="([^"]*)"', select.group(1)) == [
        "",
        "sign_in",
        "configuration",
        "family_mail",
        "parishsoft",
        "downloads",
        "security",
        "family_portal",
        "refused_input",
        "updates",
    ]
    assert '<option value="" selected>All activity</option>' in plain
    chosen = _render(LogQuery.parse({"activity": "sign_in"}))
    assert '<option value="sign_in" selected>Sign-in activity</option>' in chosen
    mail = _render(LogQuery.parse({"activity": "family_mail"}))
    assert '<option value="family_mail" selected>Family mail</option>' in mail
    assert '<label for="log-activity" id="log-activity-label">Activity</label>' in plain
    # The control sits in the filter bar before the type, so nothing appears
    # or moves when it is chosen.
    assert plain.index('id="log-activity"') < plain.index('id="log-event"')


def test_same_actor_keeps_the_sign_in_activity_choice():
    """Same actor on a sign-in view lists that person's sign-in activity
    only (#953); without a group it sends the actor alone, as before."""
    row = _audit()
    grouped = _render(LogQuery.parse({"activity": "sign_in"}), rows=[row])
    form = re.search(r'name="actor" value="[^"]+">(<input[^>]*>)?', grouped)
    assert form.group(1) == '<input type="hidden" name="activity" value="sign_in">'
    plain = _render(rows=[row])
    form = re.search(r'name="actor" value="[^"]+">(<input[^>]*>)?', plain)
    assert form.group(1) is None


@pytest.mark.parametrize(
    ("values", "activity_note"),
    [
        ({"applied": "yes", "info": "yes", "activity": "sign_in"}, True),
        ({"applied": "yes", "audit": "yes", "activity": "sign_in"}, False),
        ({"applied": "yes", "info": "yes", "activity": "configuration"}, True),
        ({"applied": "yes", "info": "yes", "activity": "family_portal"}, True),
        # A group with operational entries can list them without audits.
        ({"applied": "yes", "info": "yes", "activity": "parishsoft"}, False),
        ({"applied": "yes", "info": "yes", "activity": "refused_input"}, False),
    ],
)
def test_audit_only_activity_without_audit_says_why(values, activity_note):
    """An audit-only group is audit records, so with Audit record unticked
    the empty table says to tick it."""
    html = _render(LogQuery.parse(values), rows=[])
    note = "This activity is made of audit records only; tick Audit record."
    empty = re.search(r'<td colspan="6">(.*?)</td>', html).group(1)
    assert (note in empty) is activity_note
    assert ("clearing the activity, type" in html) is not activity_note


@pytest.mark.parametrize(
    ("values", "activity_note"),
    [
        ({"applied": "yes", "audit": "yes", "activity": "refused_input"}, True),
        ({"applied": "yes", "info": "yes", "activity": "refused_input"}, False),
        ({"applied": "yes", "audit": "yes", "activity": "family_mail"}, False),
    ],
)
def test_operational_only_activity_without_a_level_says_why(values, activity_note):
    """Refused input is operational entries only (#2114), so with no level
    ticked the empty table says to tick one."""
    html = _render(LogQuery.parse(values), rows=[])
    note = "This activity is made of operational entries only; tick a level."
    empty = re.search(r'<td colspan="6">(.*?)</td>', html).group(1)
    assert (note in empty) is activity_note


def test_the_link_and_download_carry_the_activity_choice():
    """A sign-in view's own link and its download form both carry the group,
    so a bookmark and the file match the page."""
    html = _render(
        LogQuery.parse({"applied": "yes", "audit": "yes", "activity": "sign_in"})
    )
    link = re.search(r'<a href="([^"]*)" data-page-address>', html).group(1)
    assert link == "/admin/system/logs/?activity=sign_in&amp;applied=yes&amp;audit=yes"
    export = re.search(r'<form id="table-export".*?</form>', html, re.S).group(0)
    assert '<input type="hidden" name="activity" value="sign_in">' in export


def test_audit_only_activity_greys_the_levels_and_waits_for_audit():
    """While an audit-only group is chosen (#953) the five level boxes stay
    in place but are disabled (data-enabled-when), and Apply waits for Audit
    record (data-required-when), its label naming why. The groups with
    operational entries keep the levels."""
    labels = _choices(_render())
    marks = {re.search(r'name="(\w+)"', label).group(1): label for label in labels}
    for level in ("debug", "info", "warning", "error", "critical"):
        assert (
            'data-enabled-when="activity=|family_mail|parishsoft|refused_input"'
            in marks[level]
        )
        assert "data-required-when" not in marks[level]
    audit = marks["audit"]
    assert (
        'data-required-when="activity='
        'configuration|downloads|family_portal|security|sign_in|updates"'
    ) in audit
    assert 'data-enabled-when="activity!=refused_input"' in audit
    html = _render()
    label = re.search(
        r'<label data-missing-hint="([^"]*)"><input[^>]*name="audit"', html
    )
    assert label.group(1) == (
        "This activity is made of audit records only; tick Audit record."
    )


def _end_date_entry(event="campaign_end_date_requested"):
    """A live end-date change's audit entry: its subject is the request."""
    return _audit() | {"event": event, "task_subject": False, "change_subject": True}


@pytest.mark.parametrize(
    ("event", "subject", "linked"),
    [
        ("campaign_end_date_requested", UUID(int=1), True),
        ("campaign_end_date_cancelled", UUID(int=1), True),
        ("campaign_end_date_requested", None, False),
        ("configuration_requested", UUID(int=1), False),
        ("task_retry_requested", UUID(int=1), False),
    ],
)
def test_only_end_date_change_subjects_open_change_status(event, subject, linked):
    """A live end-date change's entries open its Change status (#2874);
    other configuration requests, which Change status shows only to their
    own maker, do not."""
    assert change_subject({"event": event, "subject_id": subject}) is linked


@pytest.mark.parametrize(
    "event", ["campaign_end_date_requested", "campaign_end_date_cancelled"]
)
def test_an_end_date_entry_opens_its_change_in_the_task_slot(event):
    """For a reader with the configuration capability, the entry's last
    slot opens the change's Change status ("Open this change"), in the
    task link's slot, which it never shares with a task (#2874)."""
    html = _render(rows=[_end_date_entry(event)], open_changes=True)
    links = _links(html, UUID(int=300))
    assert set(links) == {"related", "actor", "subject", "campaign", "change"}
    change = links["change"]
    assert change.startswith("<a ") and "log-link-change" in change
    assert f'href="/admin/changes/{UUID(int=304)}/"' in change
    label = "Open this change"
    assert f'aria-label="{label}"' in change and f'title="{label}"' in change


def test_a_reader_without_configuration_gets_no_change_link():
    """Defence in depth: only Administrators, who hold the configuration
    capability, read System logs today, but a reader without the capability
    Change status needs is offered no link it would refuse."""
    links = _links(_render(rows=[_end_date_entry()]), UUID(int=300))
    assert "change" not in links and "task" not in links


def test_the_change_and_task_links_share_one_grid_slot():
    """No entry has both, so they share the second row's middle slot and
    the column keeps its five slots (#2280)."""
    import parishkit.stewardship.accounts as accounts

    static = Path(accounts.__file__).parent / "static/stewardship"
    css = (static / "stewardship-logs.css").read_text()
    assert ".log-link-task, .log-link-change { grid-area: 2 / 2; }" in css


# A cancelled live end-date change's author (#2919), a current user named in
# the Users page's "Last, First" form, whose Timeline id differs from the
# account id the context records.
AUTHOR = UUID(int=2919)
AUTHOR_USER = UUID(int=2920)
AUTHOR_ACTOR = Actor("Smith, Ann", "ann@example.org", AUTHOR_USER)


def _cancelled_entry(names):
    """A cancelled end-date change's entry naming its author, as the page
    gets it once ``log_reads`` has read the page's portal users (``names``)."""
    row = audit_row(
        {
            "id": UUID(int=300),
            "created_at": NOW,
            "event_type": "campaign_end_date_cancelled",
            "actor_id": UUID(int=301),
            "correlation_id": UUID(int=302),
            "campaign_reference": UUID(int=303),
            "subject_id": UUID(int=304),
            "auditcontext__context": {"author_id": str(AUTHOR)},
        }
    )
    row.update(
        actor=Actor("Jones, Bob", "bob@example.org", UUID(int=305)),
        actor_worker=False,
        task_subject=False,
        change_subject=True,
        has_related=False,
    )
    row["detail_rows"] = log_reads._named(row, names)
    return row


def test_the_time_of_an_update_is_drawn_for_the_readers_zone():
    """The browser shows it in its own zone; a download keeps it (#3214)."""
    time = "2027-01-15T07:30:00Z"
    row = _cancelled_entry({}) | {"event": "server_update_installed"}
    row["details"] = [("update_time", time)]
    row["detail_rows"] = [("Time on the server", time)]
    drawn = log_reads._named(row, {})
    assert drawn == [
        (
            "Time on the server",
            f'<time datetime="{time}" data-local-instant>{time}</time>',
        )
    ]
    html = _render(rows=[row | {"detail_rows": drawn}])
    assert f"<dd>{drawn[0][1]}</dd>" in html
    assert row["details"] == [("update_time", time)]


def test_a_cancelled_changes_author_reads_by_name_on_screen():
    """The author reads "Change made by" and the user's name, linked to their
    Timeline for an Administrator as the Actor column's name is; the page
    shows no identifier (#2919)."""
    administrator = SimpleNamespace(
        principal=Principal(uuid4(), frozenset({"administrator"}))
    )
    html = _render(
        rows=[_cancelled_entry({str(AUTHOR): AUTHOR_ACTOR})], request=administrator
    )
    detail = re.search(r'<td class="log-detail-cell">(.*?)</td>', html, re.S).group(1)
    assert (
        f'<dt>Change made by</dt><dd><a href="/admin/users/{AUTHOR_USER}/timeline/">'
        "Smith, Ann</a></dd>"
    ) in detail
    visible = re.sub(r"<[^>]+>", " ", html)
    assert not UUID_TEXT.search(visible)
    # The entry's own sentence says what the two names mean.
    assert (
        "Change made by (author_id in downloads), when shown, is who made it." in html
    )


def test_an_authors_name_is_unlinked_for_a_reader_who_cannot_open_timelines():
    """A reader without users' Timelines gets the name alone (#2919)."""
    staff = SimpleNamespace(principal=Principal(uuid4(), frozenset({"staff"})))
    html = _render(rows=[_cancelled_entry({str(AUTHOR): AUTHOR_ACTOR})], request=staff)
    assert "<dt>Change made by</dt><dd>Smith, Ann</dd>" in html


def test_an_author_the_portal_no_longer_has_reads_as_a_former_user():
    """An account that is gone keeps the page's wording, as the Actor
    column says it, never its identifier (#2919)."""
    html = _render(rows=[_cancelled_entry({})])
    assert f"<dt>Change made by</dt><dd>{FORMER}</dd>" in html
    assert str(AUTHOR) not in html


def test_downloads_keep_the_authors_identifier():
    """The name is on screen only: every download keeps the stored field
    and its identifier, as it keeps the actor's (#2919)."""
    row = _cancelled_entry({str(AUTHOR): AUTHOR_ACTOR})
    assert row["details"] == [("author_id", str(AUTHOR))]
    body = log_reads.export_body([row], "jsonl", UTC, as_of=NOW)
    [record] = map(json.loads, body.splitlines())
    assert record["details"] == {"author_id": str(AUTHOR)}
    assert record["actor_email"] == "bob@example.org"
    csv = log_reads.export_body([row], "csv", UTC, as_of=NOW).decode("utf-8-sig")
    assert f"author_id={AUTHOR}" in csv and "Smith, Ann" not in csv


def test_only_person_fields_are_named():
    """Every other detail keeps its shown words; an id-shaped field that is
    not a person's (a snapshot id) is never looked up as one (#2919)."""
    row = audit_row(
        {
            "id": UUID(int=310),
            "created_at": NOW,
            "event_type": "report_viewed",
            "actor_id": None,
            "correlation_id": None,
            "campaign_reference": None,
            "subject_id": None,
            "auditcontext__context": {
                "snapshot_id": str(AUTHOR),
                "report_mode": "testing",
            },
        }
    )
    shown = log_reads._named(row, {str(AUTHOR): AUTHOR_ACTOR})
    assert shown == row["detail_rows"]
    assert [str(value) for _, value in shown] == ["Testing", str(AUTHOR)]
