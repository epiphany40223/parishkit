"""ParishSoft Ministry catalog differences for the Admin home notice (#342)."""

import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.observability import (
    Event,
    SafeJsonFormatter,
    emit,
    emit_failure,
)
from parishkit.stewardship.source import ministry_catalog
from parishkit.stewardship.source.catalog_names import clean_ministry_name
from parishkit.stewardship.source.ministry_catalog import (
    MAX_LISTED,
    _entries,
    _missing,
    catalog_changes,
    catalog_notice,
    configured_organization,
    last_names,
    selected_ministries,
)

CAMPAIGN = UUID("00000000-0000-4000-8000-000000000342")


def test_an_unchanged_catalog_records_nothing():
    """Identical catalogs, and changes the Admin could not see, are no change."""
    assert catalog_changes({}, {}) is None
    assert catalog_changes({3: "Choir"}, {3: "Choir"}) is None
    # Names are compared as shown, so trimming alone is not a rename.
    assert catalog_changes({3: "Choir "}, {3: " Choir"}) is None


def test_added_removed_and_renamed_ministries_are_recorded_by_duid():
    """Each kind lists DUIDs in order, with cleaned names and full counts."""
    before = {3: "Choir", 5: "Ushers", 8: "Old Ministry", 9: None}
    after = {3: "X-Choir", 5: "Ushers", 9: "Lectors", 12: "Food\x00 pantry"}
    assert catalog_changes(before, after) == {
        "counts": {"added": 1, "removed": 1, "renamed": 2},
        "added": [{"duid": 12, "name": "Food pantry"}],
        "removed": [{"duid": 8, "name": "Old Ministry"}],
        "renamed": [
            {"duid": 3, "before": "Choir", "name": "X-Choir"},
            # A blank name shows as "Ministry <DUID>" (#341).
            {"duid": 9, "before": "Ministry 9", "name": "Lectors"},
        ],
    }


def test_long_lists_are_capped_but_counted():
    """A wholesale change keeps the cursor bounded and still says how many."""
    after = {duid: f"Ministry name {duid}" for duid in range(1, MAX_LISTED + 21)}
    changes = catalog_changes({}, after)
    assert changes["counts"] == {"added": MAX_LISTED + 20, "removed": 0, "renamed": 0}
    assert len(changes["added"]) == MAX_LISTED
    assert changes["added"][-1]["duid"] == MAX_LISTED


@pytest.mark.parametrize(
    "name", ["102-Altar Servers", "A-Lectors", "X-Choir", "x-Choir", "1. Ushers"]
)
def test_a_prefixed_name_is_an_opaque_string(name):
    """A leading number, letter or "X-" is kept and means nothing (#971).

    Such prefixes are one parish's naming convention, not ParishSoft's, so
    the full name is shown and a rename to it carries no hint.
    """
    assert clean_ministry_name(5, name) == (name, False)
    assert catalog_changes({5: "Choir"}, {5: name})["renamed"] == [
        {"duid": 5, "before": "Choir", "name": name}
    ]
    record = {"renamed": [{"duid": 5, "before": "Choir", "name": name}]}
    assert _entries(record, "renamed", frozenset({5})) == [
        {"duid": 5, "name": name, "in_campaign": True, "before": "Choir"}
    ]


def _configuration(state, duids):
    """A configuration and campaign carrying only what the notice reads."""
    document = {
        "sections": {
            "campaigns": [
                {"id": str(CAMPAIGN), "values": {"ministry_duids": duids}},
                {"id": "other", "values": {"ministry_duids": [99]}},
            ]
        }
    }
    configuration = SimpleNamespace(
        current_campaign_id=CAMPAIGN,
        active_configuration=SimpleNamespace(canonical_document=document),
    )
    return configuration, SimpleNamespace(pk=CAMPAIGN, state=state)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("draft", {3, 5}),
        ("scheduled", {3, 5}),
        ("active", {3, 5}),
        # Its requests are still being decided (#3801).
        ("closed", {3, 5}),
        ("archived", set()),
    ],
)
def test_selected_ministries_until_the_campaign_is_archived(state, expected):
    """An archived campaign's selections no longer need attention."""
    configuration, campaign = _configuration(state, [3, 5])
    assert selected_ministries(configuration, campaign) == expected
    assert selected_ministries(configuration, None) == frozenset()


def test_missing_ministries_without_a_recent_record_are_looked_up_together(
    monkeypatch,
):
    """One lookup for all that no recent removal names, in the configured
    organization (#3774), and none while there is nothing to look up."""
    asked = []

    def names(model, organization, duids):
        """Every kept snapshot's names: none has Ministry 9."""
        asked.append((model.__name__, organization, duids))
        return {5: "Ushers ", 7: "Lectors"}

    monkeypatch.setattr(ministry_catalog, "last_names", names)
    configuration, _ = _configuration("active", [])
    document = configuration.active_configuration.canonical_document
    document["sections"]["integrations"] = [
        {"values": {"kind": "slack", "settings": {}}},
        {"values": {"kind": "parishsoft", "settings": {"organization_id": "12"}}},
    ]
    selected, removed = frozenset({3, 4, 5, 7, 9}), {4: "Greeters"}
    assert _missing(selected, {3}, removed, configuration) == [
        {"duid": 4, "name": "Greeters"},
        {"duid": 5, "name": "Ushers"},
        {"duid": 7, "name": "Lectors"},
        {"duid": 9, "name": "Ministry 9"},
    ]
    assert asked == [("SnapshotMinistry", "12", [5, 7, 9])]
    assert _missing(frozenset({3, 4}), {3}, removed, configuration) == [
        {"duid": 4, "name": "Greeters"}
    ]
    assert _missing(frozenset(), set(), {}, None) == []
    assert len(asked) == 1


def test_no_lookup_without_an_organization_or_a_ministry():
    """No name is borrowed from another organization, and nothing is read."""
    assert configured_organization({"sections": {}}) is None
    assert last_names(None, None, [5]) == {}
    assert last_names(None, "12", []) == {}


WHEN = datetime(2026, 9, 30, 6, tzinfo=UTC)
# The notice's own words, once for one Ministry or many (#3801, #3885).
GONE = (
    "These campaign Ministries are no longer in ParishSoft. Families cannot see "
    "them, and their leaders no longer see their requests."
)


def _record(added=(), removed=(), renamed=()):
    """One refresh's recorded changes, from ``(DUID, name)`` pairs."""
    listed = {"added": added, "removed": removed, "renamed": renamed}
    return {"counts": {kind: len(rows) for kind, rows in listed.items()}} | {
        kind: [
            {"duid": duid, "name": name, "before": f"Old {name}"} for duid, name in rows
        ]
        for kind, rows in listed.items()
    }


def _notice(monkeypatch, state, records, *, present=frozenset({3})):
    """The notice of a campaign with Ministries 3 and 5, and its panel."""
    read = [(WHEN, number, record) for number, record in enumerate(records)]
    monkeypatch.setattr(ministry_catalog, "_read", lambda _now, _duids: (read, present))
    configuration, campaign = _configuration(state, [3, 5])
    notice = catalog_notice(configuration, campaign, None, promoted=True)
    html = render_to_string(
        "stewardship/ministry-catalog-notice.html", {"notice": notice}
    )
    return notice, html


def test_the_panel_names_each_gone_ministry_once_and_then_the_other_changes(
    monkeypatch,
):
    """Ministry 5 is gone and in the refresh's Removed list: the notice names
    it, and the other changes leave it out (#3885)."""
    notice, html = _notice(
        monkeypatch,
        "active",
        [
            _record(
                added=[(12, "Lectors")],
                removed=[(5, "Greeters"), (8, "Ushers")],
                renamed=[(3, "X-Choir")],
            )
        ],
    )
    assert notice["missing"] == [{"duid": 5, "name": "Greeters"}]
    assert "ParishSoft Ministry changes" in html
    assert html.count("Greeters") == 1
    order = [
        GONE,
        "<li>Greeters</li>",
        "If the parish ended a Ministry",
        "<h3>Other changes in the past 7 days</h3>",
        f'<time datetime="{WHEN.isoformat()}" data-local-instant>',
        "<li>Lectors</li>",
        "<li>Ushers</li>",
        # The full new name, with no "possibly retired" guess (#971).
        "Old X-Choir → X-Choir — in the current campaign",
        "Campaigns never change their Ministries on their own.",
        'href="/admin/parish/ministries/"',
    ]
    places = [html.index(words) for words in order]
    assert places == sorted(places)
    # Each Ministry is named, never shown by its DUID (#1123).
    assert "DUID" not in html and "retired" not in html
    # One link to the fix, in the advice.
    assert html.count("/admin/campaign/settings/#ministry-selections") == 1


def test_a_refresh_with_nothing_else_to_show_is_left_out(monkeypatch):
    """The gone Ministry's removal was the older refresh's only change."""
    records = [_record(added=[(12, "Lectors")]), _record(removed=[(5, "Greeters")])]
    notice, html = _notice(monkeypatch, "active", records)
    assert [refresh["added"][0]["name"] for refresh in notice["refreshes"]] == [
        "Lectors"
    ]
    assert html.count("Found by the ParishSoft refresh at") == 1
    notice, html = _notice(monkeypatch, "active", records[1:])
    assert notice["missing"] and notice["refreshes"] == []
    assert "in the past 7 days" not in html and "Found by" not in html


def test_and_more_still_counts_what_the_record_does_not_name(monkeypatch):
    """Leaving the gone Ministry out does not add it to "and N more", and the
    ones a record only counts are still said when it was the last one named."""
    record = _record(removed=[(5, "Greeters"), (8, "Ushers")])
    record["counts"]["removed"] = 4
    notice, html = _notice(monkeypatch, "active", [record])
    (refresh,) = notice["refreshes"]
    assert [row["name"] for row in refresh["removed"]] == ["Ushers"]
    assert refresh["more"]["removed"] == 2
    assert "<li>Ushers</li><li>and 2 more</li>" in html
    record = _record(removed=[(5, "Greeters")])
    record["counts"]["removed"] = 3
    notice, html = _notice(monkeypatch, "active", [record])
    assert len(notice["refreshes"]) == 1
    assert "<p>Removed:</p>" in html and "<ul><li>and 2 more</li></ul>" in html


def test_a_gone_ministry_is_named_once_whatever_happened_before(monkeypatch):
    """Back for a while, or renamed, and then gone: neither is told below the
    notice, where it would read as if the Ministry were still there."""
    gone = _record(removed=[(5, "Greeters")])
    for before in ({"added": [(5, "Greeters")]}, {"renamed": [(5, "Greeters")]}):
        notice, html = _notice(monkeypatch, "active", [gone, _record(**before)])
        assert notice["missing"] == [{"duid": 5, "name": "Greeters"}]
        assert notice["refreshes"] == [] and html.count("Greeters") == 1


@pytest.mark.parametrize("kind", ["added", "renamed"])
def test_and_more_stands_alone_in_every_list(monkeypatch, kind):
    """A list whose only named entry left still says how many more there are."""
    record = _record(**{kind: [(5, "Greeters")]})
    record["counts"][kind] = 3
    notice, html = _notice(monkeypatch, "active", [record])
    assert notice["missing"] and len(notice["refreshes"]) == 1
    assert f"<p>{kind.capitalize()}:</p>" in html
    assert "<ul><li>and 2 more</li></ul>" in html


def test_a_ministry_that_came_back_stays_in_the_changes(monkeypatch):
    """Only a Ministry the notice names leaves the Removed list."""
    notice, html = _notice(
        monkeypatch,
        "active",
        [_record(added=[(5, "Greeters")]), _record(removed=[(5, "Greeters")])],
        present={3, 5},
    )
    assert notice["missing"] == [] and len(notice["refreshes"]) == 2
    assert html.count("<li>Greeters — in the current campaign</li>") == 2
    # With none missing, the changes stand alone, with their own link.
    assert GONE not in html and "Other changes" not in html
    assert "<h3>Changes in the past 7 days</h3>" in html
    assert "If the parish ended" not in html and "already sent" not in html
    assert html.count("/admin/campaign/settings/#ministry-selections") == 1


@pytest.mark.parametrize(
    ("state", "changeable"),
    [("draft", True), ("scheduled", True), ("active", True), ("closed", False)],
)
def test_a_closed_campaign_lists_gone_ministries_without_offering_a_change(
    monkeypatch, state, changeable
):
    """Its leaders lose requests still being decided (#3801), but its
    selections never change, so nothing says to remove the Ministry. In each
    state it is a warning, and no alert: a standing state (#3885)."""
    notice, html = _notice(monkeypatch, state, [])
    assert notice["missing"] == [{"duid": 5, "name": "Ministry 5"}]
    assert notice["campaign_id"] == (CAMPAIGN if changeable else None)
    assert GONE in html and "<li>Ministry 5</li>" in html
    assert '<p class="notice notice-warning"><svg' in html
    assert "notice-danger" not in html and "role=" not in html
    advice = (
        "<p>If the parish ended a Ministry, remove it in "
        '<a href="/admin/campaign/settings/#ministry-selections">Campaign '
        "settings</a>. You can't add it back unless ParishSoft lists it again. "
        "If it should still be there, check it in ParishSoft first.</p>"
    )
    assert (advice in html) is changeable
    assert ("/admin/campaign/settings/" in html) is changeable
    decided = "<p>Staff or an Administrator decides the requests already sent.</p>"
    assert (decided in html) is not changeable


@pytest.mark.parametrize("step", ["ministry_catalog", "source_changes"])
def test_a_shaping_failure_names_its_comparison(caplog, step):
    """Two display-only comparisons share one event; a closed word tells them apart."""
    with caplog.at_level(logging.DEBUG):
        emit_failure(
            ValueError("PRIVATE"),
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping=step,
        )
    (record,) = caplog.records
    output = SafeJsonFormatter().format(record)
    payload = json.loads(output)
    assert payload["message"] == "report_shaping_failed"
    assert payload["extra"]["shaping"] == step
    assert "PRIVATE" not in output


@pytest.mark.parametrize(
    ("event", "step"),
    [
        (Event.REPORT_SHAPING_FAILED, "free text"),
        (Event.TASK_FAILED, "ministry_catalog"),
    ],
)
def test_a_shaping_step_is_a_reviewed_word_on_its_event(event, step):
    """No other event, and no unreviewed text, can carry the field."""
    with pytest.raises(ValueError):
        emit(event, shaping=step)
