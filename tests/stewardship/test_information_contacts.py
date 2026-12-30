"""How an Additional information item lists one owner's contact (#1595)."""

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.policy import (
    LEADER_CAPABILITIES,
    Capability,
    Principal,
    allows,
)
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.reports import information_contacts
from parishkit.stewardship.reports.information_contacts import (
    _details,
    add_contacts,
    family_contacts,
)


def test_invalid_addresses_are_marked_and_phones_follow_the_shown_order():
    """Source text kept for correction is marked; empty values are left out."""
    details = _details(
        "Family record",
        {
            "emails": [
                {"value": "bad-text", "valid": False},
                {"value": "a@example.org", "valid": True},
                {"value": "", "valid": False},
            ],
            "phones": {"work": "555-0102", "home": "555-0101", "mobile": ""},
        },
    )
    assert details == {
        "label": "Family record",
        "emails": [
            "bad-text (not a valid address; fix in ParishSoft)",
            "a@example.org",
        ],
        "phones": [("Home", "555-0101"), ("Work", "555-0102")],
    }
    assert _details("Head", None) == {"label": "Head", "emails": [], "phones": []}


@pytest.mark.parametrize("roles", [frozenset({"ministry_leader"}), frozenset()])
def test_readers_without_staff_follow_up_are_refused_before_any_read(roles):
    """Leaders and role-less readers never reach the query (no database here)."""
    reader = Principal(uuid4(), roles, frozenset({4}))
    with pytest.raises(PermissionError):
        family_contacts(reader, uuid4(), 1)


def test_whoever_may_download_the_two_files_may_open_the_page():
    """The files' readers (``CAMPAIGN_REPORT``) are the item page's
    (``ADDITIONAL_FOLLOWUP``), so the files show nobody more (#4386)."""
    both = (Capability.CAMPAIGN_REPORT, Capability.ADDITIONAL_FOLLOWUP)
    assert not LEADER_CAPABILITIES & {*both}
    for role in ("administrator", "staff", "ministry_leader"):
        reader = Principal(uuid4(), frozenset({role}), frozenset({4}))
        report, page = (allows(reader, capability) for capability in both)
        assert report == page == (role != "ministry_leader")


def test_a_files_cells_hold_what_the_page_lists(monkeypatch):
    """A line for each value, with whose it is; blank for a Family with none, or one
    that the data doesn't have. One read serves every row."""
    owners = [
        {"label": "Family record", "emails": ["home@example.org"], "phones": []},
        {
            "label": "Alex Example",
            "emails": ["alex@example.org"],
            "phones": [("Home", "555-555-0101"), ("Mobile", "555-555-0100")],
        },
    ]
    empty = [{"label": "Family record", "emails": [], "phones": []}]
    reads = []

    def read(snapshot_id, duids, *, current):
        """The snapshot asked for, which has Families 1 and 2."""
        reads.append((snapshot_id, duids, current))
        return "snapshot", "started", {"1": owners, "2": empty}

    monkeypatch.setattr(information_contacts, "_read", read)
    rows = [{"family_duid": duid} for duid in (1, 2, 999, 1)]
    assert add_contacts("snapshot", rows) is None
    assert reads == [("snapshot", {1, 2, 999}, True)]
    assert rows[0] == rows[3]
    assert rows[0]["phones"] == (
        "Alex Example (Home): +1 (555) 555-0101\n"
        "Alex Example (Mobile): +1 (555) 555-0100"
    )
    assert rows[0]["emails"] == (
        "Family record: home@example.org\nAlex Example: alex@example.org"
    )
    assert all(row["phones"] == row["emails"] == "" for row in rows[1:3])
    # The current data stood in for a compacted snapshot: the file says as of when.
    # A Family that left since then isn't taken for one without a phone.
    assert add_contacts("compacted", rows) == "started"
    assert rows[2]["phones"] == rows[2]["emails"] == "(Not in ParishSoft)"
    assert rows[1]["phones"] == rows[1]["emails"] == ""


def test_a_file_without_rows_reads_nothing_and_one_without_data_fails(monkeypatch):
    """Never a file whose blank cells would read as Families without a phone."""
    monkeypatch.setattr(
        information_contacts, "_read", lambda *args, **options: (None, None, None)
    )
    assert add_contacts("snapshot", []) is None
    with pytest.raises(ReadUnavailable):
        add_contacts("snapshot", [{"family_duid": 1}])
