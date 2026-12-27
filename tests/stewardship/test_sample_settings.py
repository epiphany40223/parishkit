"""What must still be Start's when Production is confirmed (#4026).

Every section, campaign key and integration that a configuration can have is
decided here. A new one fails until somebody says whether Start's sample test
showed it; the SQL confirmation guard must say the same, which
database/test_go_live_changes_postgresql.py checks for each part named here.
"""

import copy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import (
    authority,
    configuration_schema,
    confirmation_readiness,
)
from parishkit.stewardship.accounts.confirmation_readiness import (
    NOT_IN_SAMPLE,
    SAMPLE_INTEGRATIONS,
    SAMPLE_SECTIONS,
    sample_outdated,
    sample_settings,
)
from parishkit.stewardship.campaigns import configuration

# Compared by their parts, below.
SPLIT = {"campaigns", "integrations"}
# Not compared: people; Parish settings, which are corrected without a new sample
# although emails show some; the rule some reminders came from; and records that
# nothing uses.
SECTIONS_OUT = {
    "login_rules",
    "parish",
    "schedule_series",
    "share_options",
    "ministries",
    "funds",
}
# Compared: the sample shows them, or what goes out follows them.
CAMPAIGN = {
    "name",
    "year_label",
    "timezone",
    "start_date",
    "end_date",
    "modules",
    "ministry_duids",
    "financial",
    "share_options",
    "content_versions",
    "additional_information",
    "talent_options",
    "artwork",
    "campaign_families",
    "family_pages",
    "family_boxes",
    "family_questions",
}
# Not compared: they send no Family email.
INTEGRATIONS_OUT = {"parishsoft", "google_oauth", "slack", "backup", "backup_key"}


def example():
    """A configuration with every section, campaign key and integration."""
    sections = {
        name: [{"id": name, "values": {"text": "before"}}]
        for name in authority._SECTIONS - SPLIT
    }
    keys = configuration.CAMPAIGN_KEYS | configuration.optional_campaign_keys()
    sections["campaigns"] = [
        {"id": "campaign", "values": {key: "before" for key in sorted(keys)}}
    ]
    sections["integrations"] = [
        {
            "id": kind,
            "values": {
                "kind": kind,
                "settings": {"text": "before"},
                "credential_fingerprint": "before",
            },
        }
        for kind in sorted(configuration_schema.INTEGRATION_FIELDS)
    ]
    return {"sections": sections}


def variants():
    """``(name, document, compared)`` for one change of each part of ``example``."""
    for name in sorted(authority._SECTIONS - SPLIT):
        for what in ("changed", "removed", "gone"):
            document = example()
            if what == "changed":
                document["sections"][name][0]["values"]["text"] = "after"
            elif what == "removed":
                document["sections"][name] = []
            else:
                del document["sections"][name]
            yield f"{name} {what}", document, name in SAMPLE_SECTIONS
    for key in example()["sections"]["campaigns"][0]["values"]:
        document = example()
        document["sections"]["campaigns"][0]["values"][key] = "after"
        yield f"campaign {key} changed", document, key in CAMPAIGN
        document = example()
        del document["sections"]["campaigns"][0]["values"][key]
        yield f"campaign {key} gone", document, key in CAMPAIGN
    document = example()
    document["sections"]["campaigns"].append({"id": "another", "values": {}})
    yield "another campaign", document, True
    for place, row in enumerate(example()["sections"]["integrations"]):
        kind, compared = row["id"], row["id"] in SAMPLE_INTEGRATIONS
        for field, value in (
            ("settings", {"text": "after"}),
            ("credential_fingerprint", "after"),
            ("credential_fingerprint", None),
        ):
            document = example()
            document["sections"]["integrations"][place]["values"][field] = value
            yield f"{kind} {field} {value}", document, compared
        document = example()
        del document["sections"]["integrations"][place]
        yield f"{kind} gone", document, compared


def test_every_known_part_is_decided():
    """A new section, campaign key or integration fails here until somebody says
    whether the sample test shows it, here, in Python and in the SQL guard."""
    compared = {*SAMPLE_SECTIONS, *SPLIT}
    assert compared | SECTIONS_OUT == authority._SECTIONS
    assert not compared & SECTIONS_OUT
    known = configuration.CAMPAIGN_KEYS | configuration.optional_campaign_keys()
    assert known == CAMPAIGN | NOT_IN_SAMPLE
    assert not CAMPAIGN & NOT_IN_SAMPLE
    kinds = set(configuration_schema.INTEGRATION_FIELDS)
    assert {*SAMPLE_INTEGRATIONS} | INTEGRATIONS_OUT == kinds
    assert not {*SAMPLE_INTEGRATIONS} & INTEGRATIONS_OUT


@pytest.mark.parametrize(
    "document, compared",
    [
        pytest.param(changed, compared, id=name)
        for name, changed, compared in variants()
    ],
)
def test_only_the_decided_parts_are_compared(document, compared):
    """A change of each part is seen exactly when it is decided to be."""
    before = copy.deepcopy(document)
    assert (sample_settings(document) != sample_settings(example())) is compared
    assert document == before


def test_each_pair_of_versions_is_read_once(monkeypatch):
    """Every Admin page asks while going live (#4039): the same version asks
    nothing, and another pair reads its two documents once in a process."""
    start, people, sender, back = (uuid4() for _ in range(4))
    documents = {key: example() for key in (start, people, sender, back)}
    documents[people]["sections"]["login_rules"] = []
    documents[sender]["sections"]["integrations"] = []
    reads = []

    def in_bulk(keys):
        """The versions ``keys``, as the database gives them."""
        reads.append(keys)
        return {key: SimpleNamespace(canonical_document=documents[key]) for key in keys}

    monkeypatch.setattr(
        confirmation_readiness,
        "AppliedConfigurationVersion",
        SimpleNamespace(objects=SimpleNamespace(in_bulk=in_bulk)),
    )
    assert sample_outdated(start, start) is False and not reads
    for _ in range(3):
        assert sample_outdated(start, people) is False
        assert sample_outdated(start, sender) is True
        assert sample_outdated(start, back) is False
    assert reads == [[start, people], [start, sender], [start, back]]
