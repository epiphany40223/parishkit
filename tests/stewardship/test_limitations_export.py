"""The Limitations download's own pieces: its choice check, file name and rows.

The page's CSV, XLSX and PDF, the admission and the event are proven
through ``pk-admin post`` in
``database/test_admin_generic_reports_postgresql.py``; these tests cover
the download's choice check, its file name and its rows. #2780 retired
``export limitations``, whose parser these tests also covered.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from parishkit.stewardship.pipeline import Placement, Stage
from parishkit.stewardship.reports import limitation_views


def test_the_choice_check_is_the_pages():
    """A known format and UTC or a supported zone pass; nothing else does."""
    assert limitation_views.export_choice("csv", "UTC") == {
        "format": "csv",
        "zone": ZoneInfo("UTC"),
    }
    chosen = limitation_views.export_choice("pdf", "America/New_York")
    assert chosen["zone"] == ZoneInfo("America/New_York")
    for fmt, zone in (("jsonl", "UTC"), ("csv", "Mars/Olympus"), ("csv", "")):
        with pytest.raises(ValueError):
            limitation_views.export_choice(fmt, zone)


def test_the_file_name_is_the_pages():
    """Stamped with the UTC instant, as the page's download was named."""
    moment = datetime(2054, 10, 3, 14, 5, 6, tzinfo=UTC)
    assert (
        limitation_views.export_file_name("xlsx", moment)
        == "stewardship-limitations-20541003-140506Z.xlsx"
    )


def test_the_download_says_a_family_left_the_campaign(monkeypatch):
    """Every format reads the in-campaign flag of every table's rows in one
    read, so both tables' ParishSoft status cells say "No longer in this
    campaign" where the page draws that badge (#2331)."""
    placement = Placement(Stage.TO_REVIEW)
    common = {
        "family_name": "Example, Pat",
        "family_duid": 1234,
        "submitted_at": datetime(2054, 10, 3, 14, 5, tzinfo=UTC),
        "placement": placement,
        "in_force": False,
    }
    member = common | {"member_name": "Pat", "proposed": False, "member_duid": 5}
    family = common | {"kind": "family"}
    giving = common | {"kind": "cannot_give"}
    read = []

    def left(campaign_id, rows):
        """A ``link_families`` stand-in: every Family has left the campaign."""
        read.append((campaign_id, len(rows)))
        for each in rows:
            each["family_active"] = False

    def late(campaign_id, rows):
        """A ``mark_late`` stand-in: every answer came after the close."""
        read.append((campaign_id, len(rows)))
        for each in rows:
            each["late"] = True

    def contacts(snapshot_id, rows):
        """An ``add_contacts`` stand-in: every Family has one phone (#4386)."""
        read.append((snapshot_id, len(rows)))
        for each in rows:
            each["phones"] = "Pat Example (Mobile): +1 (555) 555-0100"

    monkeypatch.setattr(limitation_views, "add_contacts", contacts)
    monkeypatch.setattr(limitation_views, "link_families", left)
    monkeypatch.setattr(limitation_views, "mark_late", late)
    result = {"members": [member], "families": [family], "contributions": [giving]}
    result["metadata"] = {"source_id": "snapshot"}
    lines = limitation_views.export_body(7, result, "csv", ZoneInfo("UTC"))
    lines = lines.decode("utf-8-sig").splitlines()
    assert read == [(7, 3), (7, 3), ("snapshot", 3)]
    found = [line for line in lines if line.startswith(("Pat,", '"Example, Pat"'))]
    assert len(found) == 3
    assert all("No longer in this campaign" in line for line in found)
    assert all("(Mobile): +1 (555) 555-0100" in line for line in found)
    assert all("Late: after the campaign closed." in line for line in found)
