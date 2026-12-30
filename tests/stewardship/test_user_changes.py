"""The Users page's change builder (#952 slice 5), decided by pure code.

``plan_changes`` turns the page's entries into one
``login_rules`` patch with each user's Name and role before and after, or
refuses with a field and a plain message: a valid, new address, a usable
Name, one of the three roles, a real change and the last-Administrator
guard.
"""

import pytest

from parishkit.stewardship.accounts.user_changes import (
    DEFAULT_ROLE,
    UserRefused,
    high_impact,
    only_administrator,
    plan_changes,
    refuse_own_demotion,
    saved_users,
)
from parishkit.stewardship.accounts.user_rows import ROLE_HELP, ROLE_LABELS, role_labels

from .policy_factory import user

ADMIN = user("admin@example.org", "administrator", "Admin, Ada")
STAFF = user("staff@example.org", "staff", "Staff, Sam")
RECORDS = [ADMIN, STAFF]


def refused(entries, records=RECORDS, **options):
    """The refusal ``plan_changes`` gives, as (code, field, index)."""
    with pytest.raises(UserRefused) as caught:
        plan_changes(records, entries, **options)
    return caught.value.code, caught.value.field, caught.value.index


def test_a_new_user_is_normalized_and_defaults_to_ministry_leader():
    """Trimmed, lowercased address; trimmed Name; Ministry leader by default."""
    (change,), patch = plan_changes(
        RECORDS, [{"email": "  New@Example.ORG ", "name": "  Person, New "}]
    )
    assert DEFAULT_ROLE == "ministry_leader"
    assert change.operation == "add" and change.before is None
    assert change.after == {
        "name": "Person, New",
        "role": "ministry_leader",
        "pledges": False,
    }
    assert not change.grants_administrator
    (operation,) = patch
    assert operation["operation"] == "add" and operation["section"] == "login_rules"
    assert operation["id"] == change.id
    assert operation["values"] == {
        "kind": "user",
        "email": "new@example.org",
        "name": "Person, New",
        "role": "ministry_leader",
    }


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"email": "", "name": "X"}, ("email_required", "email")),
        ({"email": "a@b@c", "name": "X"}, ("email_invalid", "email")),
        ({"email": "STAFF@example.org", "name": "X"}, ("email_taken", "email")),
        ({"email": "n@example.org"}, ("name_required", "name")),
        ({"email": "n@example.org", "name": "x" * 201}, ("name_invalid", "name")),
        ({"email": "n@example.org", "name": "a\nb"}, ("name_invalid", "name")),
        (
            {"email": "n@example.org", "name": "X", "role": "owner"},
            ("role_invalid", "role"),
        ),
        ({"email": "n@example.org", "name": "X", "grants": {}}, ("invalid", None)),
    ],
)
def test_a_new_user_is_refused_at_its_field(entry, expected):
    """Each problem names its field and a closed code, never the value."""
    code, field, _ = refused([entry])
    assert (code, field) == expected
    assert str(UserRefused(code).message)


def test_an_edit_changes_only_what_differs():
    """Name and role change by ID; the address never does; no-op is refused."""
    (change,), patch = plan_changes(
        RECORDS, [{"id": STAFF["id"], "role": "administrator"}]
    )
    # Made an Administrator, the user now holds Family pledges by role
    # (#3018), so Review says so too.
    assert change.changed == ["role", "pledges"] and change.grants_administrator
    assert patch == [
        {
            "operation": "update",
            "section": "login_rules",
            "id": STAFF["id"],
            "values": {"role": "administrator"},
        }
    ]
    assert refused([{"id": STAFF["id"], "name": " Staff, Sam "}])[0] == "unchanged"
    assert refused([{"id": STAFF["id"], "email": "x@example.org"}])[0] == "invalid"
    assert refused([{"id": "not-a-uuid", "role": "staff"}])[0] == "missing"
    assert refused([{"id": user()["id"], "role": "staff"}])[0] == "missing"
    repeated = [{"id": STAFF["id"], "name": "A"}, {"id": STAFF["id"], "name": "B"}]
    assert refused(repeated) == ("repeated", None, 1)


def _values(changes_patch):
    """The one patch operation's values."""
    (_change,), (operation,) = changes_patch
    return operation.get("values")


def test_the_family_pledges_designation_is_a_staff_users_alone():
    """Only Staff take the designation (#3018); it is a key only when held,
    is taken away by removing the key, and a move off Staff drops it."""
    # Added designated: the key is in the values, and Review says so.
    (change,), (operation,) = plan_changes(
        RECORDS,
        [{"email": "n@example.org", "name": "N", "role": "staff", "pledges": True}],
    )
    assert operation["values"]["pledges"] is True and change.grants_pledges
    # Added undesignated: no key at all.
    assert "pledges" not in _values(
        plan_changes(
            RECORDS,
            [
                {
                    "email": "n@example.org",
                    "name": "N",
                    "role": "staff",
                    "pledges": False,
                }
            ],
        )
    )
    # Never on another role, nor anything but a bool.
    for role in ("ministry_leader", "administrator"):
        entry = {"email": "n@example.org", "name": "N", "role": role, "pledges": True}
        assert refused([entry])[:2] == ("pledges_invalid", "pledges")
    assert refused([{"id": STAFF["id"], "pledges": "yes"}])[:2] == (
        "pledges_invalid",
        "pledges",
    )
    # Ticked on a saved Staff user: "Family pledges: No → Yes".
    (change,), patch = plan_changes(RECORDS, [{"id": STAFF["id"], "pledges": True}])
    assert change.changed == ["pledges"] and change.grants_pledges
    assert patch[0]["values"] == {"pledges": True}
    designated = STAFF | {"values": STAFF["values"] | {"pledges": True}}
    records = [ADMIN, designated]
    # Unticked: the key goes (None removes it, ``request_patch``).
    (change,), patch = plan_changes(records, [{"id": STAFF["id"], "pledges": False}])
    assert change.changed == ["pledges"] and not change.grants_pledges
    assert patch[0]["values"] == {"pledges": None}
    # A Name change keeps it; a move off Staff drops it, which Review shows.
    assert _values(plan_changes(records, [{"id": STAFF["id"], "name": "S"}])) == {
        "name": "S"
    }
    (change,), patch = plan_changes(
        records, [{"id": STAFF["id"], "role": "ministry_leader"}]
    )
    assert change.changed == ["role", "pledges"]
    assert patch[0]["values"] == {"role": "ministry_leader", "pledges": None}
    assert refused(
        [{"id": STAFF["id"], "role": "ministry_leader", "pledges": True}], records
    )[:2] == ("pledges_invalid", "pledges")
    # The same tick again is no change.
    assert refused([{"id": STAFF["id"], "pledges": True}], records)[0] == "unchanged"
    # An Administrator demoted to designated Staff saw pledges by role, so
    # Review does not say they will now; a Ministry leader made designated
    # Staff does.
    second = user("second@example.org")
    (change,), patch = plan_changes(
        [ADMIN, second], [{"id": second["id"], "role": "staff", "pledges": True}]
    )
    assert patch[0]["values"] == {"role": "staff", "pledges": True}
    assert change.changed == ["role", "pledges"] and not change.grants_pledges
    leader = user("leader@example.org", "ministry_leader", "Leader")
    (change,), _ = plan_changes(
        [ADMIN, leader], [{"id": leader["id"], "role": "staff", "pledges": True}]
    )
    assert change.grants_pledges


def test_the_last_administrator_stays():
    """No change may leave no Administrator; another one makes it possible."""
    assert refused([{"id": ADMIN["id"], "role": "staff"}])[0] == "last_administrator"
    assert refused([{"id": ADMIN["id"], "delete": True}])[0] == "last_administrator"
    # Promoting someone else in the same change keeps an Administrator.
    changes, _ = plan_changes(
        RECORDS,
        [
            {"id": ADMIN["id"], "delete": True},
            {"id": STAFF["id"], "role": "administrator"},
        ],
    )
    assert [change.operation for change in changes] == ["remove", "update"]
    assert changes[0].removes_administrator
    users = saved_users(RECORDS)
    assert only_administrator(users, ADMIN["id"])
    assert not only_administrator(users, STAFF["id"])
    second = user("second@example.org")
    assert not only_administrator(saved_users([*RECORDS, second]), ADMIN["id"])
    (change,), _ = plan_changes(
        [*RECORDS, second], [{"id": ADMIN["id"], "delete": True}]
    )
    assert change.operation == "remove" and change.after is None


def test_an_administrator_never_demotes_or_deletes_their_own_user():
    """The own-Administrator guard holds even while another Administrator stays.

    Edit's refusal names the Role field and Delete's the change as a whole;
    another Administrator's change to the same user, and the acting
    Administrator's change to someone else, still plan.
    """
    second = user("second@example.org")
    records = [*RECORDS, second]
    own = {"own_email": "admin@example.org"}
    assert refused([{"id": ADMIN["id"], "role": "staff"}], records, **own) == (
        "own_administrator",
        "role",
        0,
    )
    assert refused(
        [{"id": STAFF["id"], "name": "S"}, {"id": ADMIN["id"], "delete": True}],
        records,
        **own,
    ) == ("own_administrator", None, 1)
    # A Name change of one's own user keeps the role, so it plans.
    (change,), _ = plan_changes(records, [{"id": ADMIN["id"], "name": "A"}], **own)
    assert change.changed == ["name"]
    # Another Administrator may demote or delete this one.
    (change,), _ = plan_changes(
        records,
        [{"id": ADMIN["id"], "role": "staff"}],
        own_email="second@example.org",
    )
    assert change.removes_administrator
    # The own guard speaks first for the only Administrator, too.
    assert refused([{"id": ADMIN["id"], "delete": True}], **own)[0] == (
        "own_administrator"
    )


def test_a_recorded_request_repeats_the_own_administrator_guard():
    """``refuse_own_demotion`` checks a request's patch against its base."""
    records = [*RECORDS, user("second@example.org")]
    for operation in (
        {"operation": "update", "id": ADMIN["id"], "values": {"role": "staff"}},
        {"operation": "remove", "id": ADMIN["id"]},
    ):
        with pytest.raises(UserRefused) as caught:
            refuse_own_demotion(
                records,
                [operation | {"section": "login_rules"}],
                "admin@example.org",
            )
        assert caught.value.code == "own_administrator"
    allowed = [
        {
            "operation": "update",
            "section": "login_rules",
            "id": ADMIN["id"],
            "values": {"name": "A"},
        },
        {"operation": "remove", "section": "login_rules", "id": STAFF["id"]},
    ]
    refuse_own_demotion(records, allowed, "admin@example.org")
    # Another Administrator's request, and an actor with no user, pass.
    refuse_own_demotion(
        records,
        [{"operation": "remove", "section": "login_rules", "id": ADMIN["id"]}],
        "second@example.org",
    )
    refuse_own_demotion(records, allowed, None)


def test_high_impact_changes_are_read_from_a_recorded_patch():
    """Granting, demoting or deleting an Administrator is high impact; a
    Name change, a lower role change or a new Ministry leader is not, and
    agrees with ``plan_changes``' own reading."""

    def recorded(entries):
        """The patch plan_changes records, read back by high_impact."""
        changes, patch = plan_changes(RECORDS, entries)
        expected = any(
            change.grants_administrator or change.removes_administrator
            for change in changes
        )
        assert high_impact(RECORDS, patch) is expected
        return expected

    assert recorded([{"id": STAFF["id"], "role": "administrator"}])
    assert recorded(
        [{"email": "new@example.org", "name": "New, Nell", "role": "administrator"}]
    )
    assert not recorded([{"id": STAFF["id"], "name": "Other, Sam"}])
    assert not recorded([{"id": STAFF["id"], "role": "ministry_leader"}])
    assert not recorded([{"email": "new@example.org", "name": "New, Nell"}])
    assert not recorded([{"id": STAFF["id"], "delete": True}])
    records = [*RECORDS, user("second@example.org", "administrator", "Two, Tia")]
    second = records[-1]["id"]
    for patch in (
        [{"operation": "remove", "section": "login_rules", "id": second}],
        [
            {
                "operation": "update",
                "section": "login_rules",
                "id": second,
                "values": {"role": "staff"},
            }
        ],
    ):
        assert high_impact(records, patch)
    # Another section's operation is not a user change.
    assert not high_impact(
        records, [{"operation": "remove", "section": "parish", "id": second}]
    )


def test_a_default_name_is_used_only_when_none_is_given():
    """A new user is named from ParishSoft by default; a given Name wins."""
    asked = []

    def default(email):
        """The first ParishSoft name, as ``member_names`` would give it."""
        asked.append(email)
        return "Smith, Ann"

    (change,), _ = plan_changes(
        RECORDS, [{"email": "ann@example.org"}], default_name=default
    )
    assert change.after["name"] == "Smith, Ann" and asked == ["ann@example.org"]
    (change,), _ = plan_changes(
        RECORDS, [{"email": "bob@example.org", "name": "Bob"}], default_name=default
    )
    assert change.after["name"] == "Bob" and asked == ["ann@example.org"]
    # No ParishSoft name and none given: the Name is required, as on the page.
    assert refused([{"email": "cy@example.org"}], default_name=lambda email: None)[
        :2
    ] == ("name_required", "name")


@pytest.mark.parametrize(
    "typed",
    [
        "ann@exam\u200bple.org",
        "a\u200bnn@example.org",
        "\ufeff ann@example.org\u200b",
        "ann@example\u00ad.org\u2060",
    ],
)
def test_new_users_email_loses_invisible_characters(typed):
    """A pasted zero-width character isn't kept or refused (#4330)."""
    from parishkit.stewardship.accounts.user_views import UserForm, _entries

    form = UserForm({"email": typed, "name": "Doe, Ann", "role": "staff"})
    assert form.is_valid()
    (change,), _patch = plan_changes(RECORDS, _entries(form, None))
    assert change.email == "ann@example.org"


def test_an_address_stored_with_an_invisible_character_can_be_removed():
    """Its user can be edited or deleted, and the clean address added (#4330)."""
    odd = user("ann@exam\u200bple.org", "staff", "Doe, Ann")
    records = [*RECORDS, odd]
    (gone,), _patch = plan_changes(records, [{"id": odd["id"], "delete": True}])
    assert gone.operation == "remove" and gone.email == odd["values"]["email"]
    (edited,), _patch = plan_changes(records, [{"id": odd["id"], "name": "Doe, A."}])
    assert edited.after["name"] == "Doe, A."
    (added,), _patch = plan_changes(
        records, [{"email": "ann@example.org", "name": "Doe, Ann", "role": "staff"}]
    )
    assert added.email == "ann@example.org"


def test_documents_are_bounded():
    """An empty, oversized or malformed change document is refused."""
    assert refused([])[0] == "invalid"
    assert refused(["x"])[0] == "invalid"
    many = [{"email": f"u{index}@example.org", "name": "U"} for index in range(101)]
    assert refused(many)[0] == "invalid"
    assert refused(
        [
            {"email": "dup@example.org", "name": "A"},
            {"email": "DUP@example.org", "name": "B"},
        ]
    ) == ("email_repeated", "email", 1)


def test_role_words_are_listed_highest_first_with_help():
    """Every role has a label and a plain-language line, highest first."""
    assert list(ROLE_LABELS) == ["administrator", "staff", "ministry_leader"]
    assert set(ROLE_HELP) == set(ROLE_LABELS)
    assert [
        str(label) for label in role_labels(["ministry_leader", "administrator"])
    ] == [
        "Administrator",
        "Ministry leader",
    ]


def test_the_lines_say_what_staff_and_the_pledges_box_open():
    """#4330: each line against what the code really lets that user do."""
    from uuid import uuid4

    from parishkit.stewardship.accounts.policy import Capability, Principal, allows
    from parishkit.stewardship.accounts.user_rows import PLEDGES_HELP

    staff = Principal(uuid4(), frozenset({"staff"}))
    designated = Principal(uuid4(), frozenset({"staff"}), pledges=True)
    line, box = str(ROLE_HELP["staff"]), str(PLEDGES_HELP)
    assert "every Family's contact details and answers" in line
    for capability in (
        Capability.FAMILY_DIRECTORY,
        Capability.VIEW_CENSUS,
        Capability.ADDITIONAL_FOLLOWUP,
        Capability.CAMPAIGN_REPORT,
    ):
        assert allows(staff, capability), capability
    assert allows(staff, Capability.MINISTRY_FOLLOWUP, ministry_id=1)
    assert "A Family's pledge needs the box below." in line
    assert "a Family's code or fill in its form by phone" in box
    for capability in (Capability.FINANCIAL_DETAIL, Capability.FAMILY_CODES):
        assert not allows(staff, capability) and allows(designated, capability)
