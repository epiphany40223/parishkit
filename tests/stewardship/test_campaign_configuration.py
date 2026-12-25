"""Strict campaign schema, historical parser preservation, and cross-record rules."""

import re
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.configuration_schema import validator_for
from parishkit.stewardship.accounts.request_patch import build_candidate
from parishkit.stewardship.campaigns.active_roles import (
    RosterRole,
    merge_roles,
    saveable,
)
from parishkit.stewardship.campaigns.configuration import (
    REMINDER_WORKGROUP_NAME,
    REMINDER_WORKGROUP_SLUG,
    ROLE_NAME_LIMIT,
    campaign_values,
    leader_role_key,
    leader_role_label,
    schedule_values,
    validate_campaign_sections,
)

from .campaign_factory import campaign, financial, schedule
from .configuration_factory import configuration_document, configuration_version
from .policy_factory import address


def document():
    """Independent v3 candidate retaining the required explicit Administrator."""
    value = configuration_document()
    value["sections"]["login_rules"] = [address()]
    row = campaign()
    value["sections"]["campaigns"] = [row]
    value["sections"]["schedules"] = [schedule(row["id"])]
    return value


def test_complete_campaign_round_trip():
    """Module-specific values and version references retain their exact input
    identity.
    """
    values = campaign(
        modules=["census", "financial", "ministry"],
        ministry_duids=[1, 2],
        financial=financial(),
        share_options=[
            {"id": str(uuid4()), "label": "{pronoun} will give", "free_text": False}
        ],
        content_versions={"thank_you": str(uuid4())},
        year_label=None,
    )["values"]
    assert campaign_values(values).start == datetime(2054, 10, 1, 4, tzinfo=UTC)
    value = document()
    value["sections"]["campaigns"][0]["values"] = values
    assert (
        configuration_version(value).document()["sections"]["campaigns"][0]["values"]
        == values
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("name", ""),
        ("name", " secret\n"),
        ("year_label", 2027),
        ("timezone", "Unknown/Private"),
        ("timezone", None),
        ("start_date", "20261001"),
        ("end_date", "2054-10-01"),
        ("end_date", "9999-12-31"),
        ("start_date", None),
        ("end_date", "2054-09-30"),
        ("modules", []),
        ("modules", ["census", "census"]),
        ("modules", ["ministry", "census"]),
        ("modules", ["private"]),
        ("modules", True),
        ("ministry_duids", [1]),
        ("ministry_duids", [True]),
        ("ministry_duids", [1.0]),
        ("ministry_duids", [2, 1]),
        ("ministry_duids", [0]),
        ("ministry_duids", [2**63]),
        ("ministry_duids", "private"),
        ("financial", financial()),
        ("share_options", [{}]),
        ("share_options", {}),
        ("content_versions", []),
        ("content_versions", {"private": str(uuid4())}),
        ("content_versions", {"welcome": "private"}),
        ("additional_information", 1),
    ],
)
def test_invalid_campaign_fields(key, value):
    """Reject malformed or module-inapplicable fields without echoing their values."""
    with pytest.raises(ConfigError) as error:
        campaign_values(campaign(**{key: value})["values"])
    assert "private" not in str(error.value).lower()


@pytest.mark.parametrize(
    "overrides",
    [
        {"end": "2055-12-30"},
        {"comparison_end": "2026-12-30"},
        {"fund_duids": [True]},
        {"comparison_fund_duids": [1, 1]},
        {"overlap_confirmed": 1},
        {"start": "9999-01-01", "end": "9999-12-30"},
    ],
)
def test_invalid_financial_periods(overrides):
    """Both periods obey whole-year semantics, and the retired overlap answer
    is still a boolean."""
    with pytest.raises(ConfigError):
        campaign_values(
            campaign(modules=["financial"], financial=financial(**overrides))["values"]
        )


@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2027-01-01", "2027-12-31"),
        ("2027-01-15", "2028-01-14"),
        ("2027-02-08", "2028-02-07"),
    ],
)
def test_the_commitment_period_may_overlap_the_campaign(start, end, confirmed):
    """A period starting before, during or after the campaign is valid,
    whatever the retired overlap answer says (#3256)."""
    campaign_values(
        campaign(
            start_date="2027-01-05",
            end_date="2027-02-07",
            modules=["financial"],
            financial=financial(start=start, end=end, overlap_confirmed=confirmed),
        )["values"]
    )


def test_overlap_and_leap_anniversary():
    """Overlapping and leap-start financial years use the shared resolver."""
    values = campaign(
        modules=["financial"],
        financial=financial(
            start="2054-01-01",
            end="2054-12-31",
            overlap_confirmed=True,
            comparison_start="2024-02-29",
            comparison_end="2025-02-27",
        ),
    )["values"]
    campaign_values(values)


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": []},
        {"kind": "private"},
        {"campaign_id": "private"},
        {"template_version": "private"},
        {"subject": ""},
        {"date": "2054-11-01"},
        {"time": "09:00"},
        {"time": "09:00:00+00:00"},
        {"time": "09:00:00.000001"},
        {"time": None},
        {"weekday": True},
        {"kind": "daily_digest"},
        {"kind": "weekly_digest", "date": None, "weekday": True},
        {"kind": "weekly_digest", "date": None, "weekday": 7},
    ],
)
def test_invalid_schedule_fields(overrides):
    """Only canonical local dates/times and type-specific weekday fields are
    accepted.
    """
    row = campaign()
    with pytest.raises(ConfigError):
        schedule_values(schedule(row["id"], **overrides)["values"], row["values"])


@pytest.mark.parametrize(
    "kind,weekday", [("daily_digest", None), ("weekly_digest", 0), ("weekly_digest", 6)]
)
def test_recurring_schedules(kind, weekday):
    """Recurring definitions have no fabricated one-time instant."""
    row = campaign()
    assert (
        schedule_values(
            schedule(row["id"], kind=kind, date=None, weekday=weekday)["values"],
            row["values"],
        )
        is None
    )


@pytest.mark.parametrize(
    "case",
    [
        "owner",
        "name",
        "duplicate_initial",
        "early_reminder",
        "only_reminder",
        "duplicate_digest",
        "same_time",
    ],
)
def test_cross_record_constraints(case):
    """Global identities, chronological reminders and digest cardinality cannot
    drift.
    """
    value = document()
    campaigns, schedules = (
        value["sections"]["campaigns"],
        value["sections"]["schedules"],
    )
    if case == "owner":
        schedules[0]["values"]["campaign_id"] = str(uuid4())
    elif case == "name":
        campaigns.append(campaign(name="ANNUAL CAMPAIGN"))
    elif case == "only_reminder":
        schedules[0]["values"]["kind"] = "reminder"
    elif case == "duplicate_digest":
        schedules.extend(
            [
                schedule(campaigns[0]["id"], kind="daily_digest", date=None)
                for _ in range(2)
            ]
        )
    else:
        schedules.append(
            schedule(
                campaigns[0]["id"],
                kind="initial" if case == "duplicate_initial" else "reminder",
                time="08:00:00" if case == "early_reminder" else "09:00:00",
            )
        )
    with pytest.raises(ConfigError):
        validate_campaign_sections(value)


def test_frozen_schemas_and_patch_semantics():
    """V3 does not silently widen either historical validation or intent parsers."""
    value = document()
    version = configuration_version(value)
    for schema in ("parish-integrations-v1", "foundation-policy-v2"):
        with pytest.raises(ConfigError):
            validator_for(schema)(value)
    row = value["sections"]["campaigns"][0]
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": row["id"],
            "values": {"name": "Updated"},
        }
    ]
    result = build_candidate(version, patch, candidate_id=uuid4())
    assert (
        result.candidate.document()["sections"]["campaigns"][0]["values"]["name"]
        == "Updated"
    )
    for schema in ("parish-integrations-patch-v1", "foundation-policy-patch-v2"):
        with pytest.raises(ConfigError):
            build_candidate(version, patch, candidate_id=uuid4(), request_schema=schema)
    with pytest.raises(ConfigError):
        build_candidate(
            version,
            [
                {"operation": "remove", "section": "campaigns", "id": row["id"]},
                {
                    "operation": "remove",
                    "section": "schedules",
                    "id": value["sections"]["schedules"][0]["id"],
                },
            ],
            candidate_id=uuid4(),
        )


def test_schedule_identity_and_option_uniqueness():
    """Changing a logical schedule's type or duplicating share-option identity fails."""
    value = document()
    row = value["sections"]["schedules"][0]
    patch = [
        {
            "operation": "update",
            "section": "schedules",
            "id": row["id"],
            "values": {"kind": "daily_digest", "date": None},
        }
    ]
    with pytest.raises(ConfigError):
        build_candidate(configuration_version(value), patch, candidate_id=uuid4())
    option = {"id": str(uuid4()), "label": "Give", "free_text": True}
    for options in (
        [option, deepcopy(option)],
        [option | {"free_text": 1}],
        [option] * 101,
    ):
        with pytest.raises(ConfigError):
            campaign_values(
                campaign(modules=["financial"], share_options=options)["values"]
            )


def test_share_option_short_labels_are_bounded_plain_and_distinct():
    """A share option may carry a short label (#1569): stored only when set,
    plain visible text of at most 12 characters, distinct ignoring case.
    A talent option never carries one."""

    def options(*shorts):
        """One share option per short label; None leaves the key out."""
        return [
            {"id": str(uuid4()), "label": f"Give {index}", "free_text": False}
            | ({} if short is None else {"short_label": short})
            for index, short in enumerate(shorts)
        ]

    def values(**changes):
        """A financial campaign's values with these changes."""
        return campaign(modules=["financial"], **changes)["values"]

    campaign_values(values(share_options=options("Check", None, "Online gift")))
    for refused in (
        options(""),
        options(" Check"),
        options("A" * 13),
        options("{{ year }}"),
        options("Check", "CHECK"),
        options("Tab\there"),
    ):
        with pytest.raises(ConfigError):
            campaign_values(values(share_options=refused))
    with pytest.raises(ConfigError):
        campaign_values(values(talent_options=options("Check")))


@pytest.mark.parametrize("slot", ["ministry", "financial", "additional"])
def test_disabled_content_slot_is_rejected(slot):
    """Disabled feature content is a stray module-dependent value, not hidden state."""
    with pytest.raises(ConfigError):
        campaign_values(
            campaign(
                additional_information=False, content_versions={slot: str(uuid4())}
            )["values"]
        )


def test_campaign_interval_is_reused_for_all_schedules(monkeypatch):
    """One campaign validation suffices for a configuration with many reminders."""
    from parishkit.stewardship.campaigns import configuration

    value = document()
    identifier = value["sections"]["campaigns"][0]["id"]
    value["sections"]["schedules"].extend(
        schedule(identifier, kind="reminder", date=f"2054-10-{day:02}")
        for day in range(2, 20)
    )
    calls, original = [], configuration.campaign_values

    def tracked(values):
        """Count structural validation without changing its result."""
        calls.append(1)
        return original(values)

    monkeypatch.setattr(configuration, "campaign_values", tracked)
    validate_campaign_sections(value)
    assert len(calls) == 1


@pytest.mark.parametrize("value", ["", " padded", "line\nbreak", "x" * 201, 7, None])
def test_reminder_workgroup_name_is_bounded_trimmed_text(value):
    """The optional Reminder WorkGroup (#861) is a trimmed name, else absent."""
    with pytest.raises(ConfigError):
        campaign_values(campaign(reminder_workgroup=value)["values"])


def test_reminder_workgroup_displayed_name_and_slug():
    """The displayed name (#1061) is not the retired one, and its slug is a
    plain lowercase, hyphenated URL segment."""
    assert "Reminder WorkGroup" not in REMINDER_WORKGROUP_NAME
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", REMINDER_WORKGROUP_SLUG)
    assert REMINDER_WORKGROUP_SLUG == "no-reminders-workgroup"


def test_reminder_workgroup_is_set_and_cleared_by_patch():
    """A patch sets the name; a None value removes the key (the setting is off)."""
    value = document()
    version = configuration_version(value)
    row = value["sections"]["campaigns"][0]

    def patched(base, name):
        """Apply one Reminder WorkGroup update and return the campaign values."""
        patch = [
            {
                "operation": "update",
                "section": "campaigns",
                "id": row["id"],
                "values": {"reminder_workgroup": name},
            }
        ]
        result = build_candidate(base, patch, candidate_id=uuid4())
        return result, result.candidate.document()["sections"]["campaigns"][0]["values"]

    result, values = patched(version, "Active: Stewardship 2027")
    assert values["reminder_workgroup"] == "Active: Stewardship 2027"
    campaign_values(values)
    _, cleared = patched(configuration_version(result.candidate.document()), None)
    assert "reminder_workgroup" not in cleared


@pytest.mark.parametrize(
    "value",
    [
        [],
        ["Staff", "staff"],
        # The same name once whitespace is collapsed, as SQL compares it.
        ["Team 1 leader", "Team\u00a01  Leader"],
        [" Staff"],
        [""],
        ["x" * 201],
        ["Staff"] * 2,
        [f"Role {index}" for index in range(51)],
        "Staff",
        None,
        [7],
    ],
)
def test_ministry_leader_roles_are_distinct_trimmed_names(value):
    """A present leader-role list (#922) is 1 to 50 distinct names, else absent."""
    with pytest.raises(ConfigError):
        campaign_values(campaign(ministry_leader_roles=value)["values"])


def test_ministry_leader_roles_are_optional_and_kept_by_patch():
    """Absent means the default; a patch sets the list and validation admits it."""
    campaign_values(campaign()["values"])
    campaign_values(
        campaign(ministry_leader_roles=["Chairperson", "Team 1 leader"])["values"]
    )
    value = document()
    row = value["sections"]["campaigns"][0]
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": row["id"],
            "values": {"ministry_leader_roles": ["Chairperson"]},
        }
    ]
    result = build_candidate(configuration_version(value), patch, candidate_id=uuid4())
    values = result.candidate.document()["sections"]["campaigns"][0]["values"]
    assert values["ministry_leader_roles"] == ["Chairperson"]
    campaign_values(values)


@pytest.mark.parametrize(
    "value",
    [
        ["Inactive", "inactive "],
        [None, None],
        ["Inactive", " INACTIVE"],
        [" Inactive"],
        [""],
        [" "],
        ["x" * 201],
        [f"Role {index}" for index in range(201)],
        "Inactive",
        None,
        [7],
        # A leader role always counts.
        ["staff"],
    ],
)
def test_inactive_ministry_roles_are_distinct_names_or_no_role(value):
    """A present list (#3369) is distinct names, and null for no role given."""
    values = campaign(ministry_leader_roles=["Staff"])["values"]
    with pytest.raises(ConfigError):
        campaign_values(values | {"ministry_inactive_roles": value})


@pytest.mark.parametrize("value", [[], [None], ["Inactive", None, "No role given"]])
def test_inactive_ministry_roles_are_optional(value):
    """Absent and empty both mean every role counts; null is not a name."""
    campaign_values(campaign()["values"])
    campaign_values(campaign(ministry_inactive_roles=value)["values"])


# The whitespace class in SQL's stewardship_ministry_leader_role_key_v1.
LEADER_MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "src/parishkit/stewardship/schema/migrations/0042_ministry_leaders_from_roles.sql"
)


def test_sql_collapses_exactly_the_whitespace_python_splits_on():
    """SQL's whitespace class is str.isspace(), character for character (#939).

    Python's re reads the class's \\uXXXX escapes as PostgreSQL does, so
    the class from the frozen file is checked against every code point.
    """
    text = LEADER_MIGRATION.read_text(encoding="utf-8")
    start = text.index("regexp_replace(name,")
    end = text.index("]+'", start) + 2
    pattern = re.compile(text[text.index("'", start) + 1 : end])
    spaces = {code for code in range(0x110000) if chr(code).isspace()}
    matched = {code for code in range(0x110000) if pattern.fullmatch(chr(code))}
    assert matched == spaces
    assert 0xA0 in matched and 0x200B not in matched


def test_role_names_compare_with_whitespace_collapsed_and_ascii_case_folded():
    """The comparison key: whitespace runs as one space, trimmed, ASCII lowered."""
    assert leader_role_label("\u00a0Team\t 1\u2003 Leader ") == "Team 1 Leader"
    assert leader_role_key("\u00a0Team\t 1\u2003 Leader ") == "team 1 leader"
    # Only ASCII letters fold; other characters stay exactly as they are.
    assert leader_role_key("L\u00c9AD") == "l\u00c9ad"
    assert leader_role_key("\u200bStaff") == "\u200bstaff"


def test_offered_role_labels_can_all_be_saved():
    """Roster labels offered as choices are collapsed, distinct and saveable."""
    labels = [
        "Staff",
        "\u00a0Staff\u2003",
        "Team\u00a0 1 leader",
        "team 1 LEADER",
        "L" * (ROLE_NAME_LIMIT + 1),
        "L" * ROLE_NAME_LIMIT,
        "Bad\x7fcontrol",
        " \u00a0 ",
    ]
    roles = merge_roles([(name, 1, ["3"]) for name in labels])
    # A blank label is no role, which isn't a name and comes last.
    assert roles.pop() == RosterRole(None, 1, 1)
    assert [role.memberships for role in roles] == [1, 2, 2]
    # One Member with two spellings of a role is one person.
    assert [role.people for role in roles] == [1, 1, 1]
    offered = [role.label for role in roles]
    assert offered == ["L" * ROLE_NAME_LIMIT, "Staff", "Team 1 leader"]
    assert all(saveable(name) for name in offered)
    assert not saveable("L" * (ROLE_NAME_LIMIT + 1)) and not saveable("")
    # Every offered label can be saved as the campaign's list.
    campaign_values(campaign(ministry_leader_roles=offered)["values"])


def test_a_live_lock_compares_share_options_without_short_labels():
    """The installer's structure lock leaves short labels open (#1569) and
    keeps everything else about the share options fixed."""
    from parishkit.stewardship.campaigns.admission import _locked_part

    option = {"id": str(uuid4()), "label": "Give", "free_text": False}
    before = {"name": "A", "share_options": [option]}
    shortened = {"name": "B", "share_options": [option | {"short_label": "Gift"}]}
    assert _locked_part(before, {"name"}) == _locked_part(shortened, {"name"})
    relabelled = {"name": "A", "share_options": [option | {"label": "Other"}]}
    assert _locked_part(before, {"name"}) != _locked_part(relabelled, {"name"})
