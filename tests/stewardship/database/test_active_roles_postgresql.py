"""Which ParishSoft Ministry roles count as active (#3369, migration 0253).

A campaign's ``ministry_inactive_roles`` names the roles that don't count. Python's
``role_counts`` and SQL's ``stewardship_ministry_role_counts_v1`` are the one rule:
the first tests here hold the two together and find any reader of the roster that
goes around them. The rest follow the setting through a Family's form, its answers
and the requests Staff work, while the campaign is live and with no new refresh.
"""

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.active_roles import (
    affected,
    change_notes,
    inactive_keys,
    role_counts,
    roster_roles,
)
from parishkit.stewardship.campaigns.leader_roles import role_choices
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.workflows.models import MinistryRequest

from .campaign_builders import change
from .leader_builders import leader, promote_leaders
from .rebase_notes import rebase_notes
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    ministry_source,
    post,
    respond,
    revisit,
)
from .source_builders import prepare, promote
from .test_ministry_reports_postgresql import actor, page
from .test_ministry_review_postgresql import decide, requests
from .test_refresh_checks_postgresql import checks, view
from .test_refresh_checks_postgresql import started as started  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

PACKAGE = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship"
FROZEN = PACKAGE / "schema/migrations/0253_active_ministry_roles.sql"
ABSENT = object()


# --- One rule, and no way around it ------------------------------------------


ROLES = [
    "Inactive",
    " inactive\u00a0",
    "INACTIVE",
    "Interested",
    "Team 1 leader",
    "team\u2003 1\tLEADER",
    "No role given",
    "\u00c9lu",
    "\u00e9lu",
    "\u200bInactive",
    "",
    " \t\u00a0",
    None,
    ABSENT,
    7,
    ["Inactive"],
]
LISTS = [ABSENT, [], [None], ["Inactive"], ["Team 1 Leader", None], ["No role given"]]


def test_python_and_sql_are_one_rule():
    """Every kind of role, a missing one included, against every kind of list."""
    with connection.cursor() as cursor:
        for names in LISTS:
            values = {} if names is ABSENT else {"ministry_inactive_roles": names}
            for role in ROLES:
                row = {} if role is ABSENT else {"ministryRoleName": role}
                cursor.execute(
                    "SELECT stewardship_ministry_role_counts_v1(%s::jsonb,%s::jsonb)",
                    [json.dumps(row), json.dumps(values)],
                )
                told = cursor.fetchone()[0]
                assert told is role_counts(row, inactive_keys(values)), (row, values)


# What reads the stored roster without asking whether the role counts, and why
# that is right. A new reader must ask, or say here why not.
LOADS = "loads, counts or protects the source's own rows; says nothing of a Member"
LEADS = "asks for leader roles alone, which always count"
RETIRED = "no release since migration 0064 reads this column or calls it"
SQL_EXEMPT = {
    "stewardship_source_snapshot_statistics_v1": LOADS,
    "stewardship_source_snapshot_analyze_v1": LOADS,
    "stewardship_source_membership_guard": LOADS,
    "stewardship_ministry_leaders_at_v1": LEADS,
    "stewardship_leaders_without_user_v1": LEADS,
    "stewardship_ministry_leader_list_v1": LEADS,
    "stewardship_current_chair": RETIRED,
    "stewardship_ministry_packet_v2": RETIRED,
}
ASKS = "stewardship_ministry_role_counts_v1("


def test_no_database_reader_of_the_roster_goes_around_the_rule():
    """Each installed function and view that reads the roster asks, or is listed."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.proname, p.prosrc FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' "
            "UNION ALL SELECT viewname, definition FROM pg_views "
            "WHERE schemaname='public'"
        )
        readers = {
            name: re.sub(r"--[^\n]*", "", source)
            for name, source in cursor.fetchall()
            if re.search(r"stewardship_(?:snapshot|source)_roster\b", source)
        }
    around = {name for name, source in readers.items() if ASKS not in source}
    assert around == set(SQL_EXEMPT)
    assert {
        "stewardship_response_ministry_current_v1",
        "stewardship_response_ministry_held_v1",
        "stewardship_ministry_report_v5",
    } <= readers.keys() - around


# The Python files that read roster rows, whether as a model, a table or the rows
# of a promotion, and what each does with a role.
ROSTER_READ = re.compile(
    r"\bSnapshotRoster\b|\bSourceRoster\b|stewardship_(?:snapshot|source)_roster\b"
    r"|\[\"roster\"\]|\.get\(\"roster\""
)
PYTHON_ASKS = {
    # load_ministry_inputs hands every row to ministry_inputs.
    "responses/source_inputs.py": "responses/ministry.py",
    "responses/refresh_checks.py": "responses/refresh_checks.py",
    # Memberships to renew (#3361) reads the rosters itself.
    "reports/renewals.py": "reports/renewals.py",
    # The review of a Ministry change (#4079) hands its rows to held.
    "accounts/campaign_ministry_changes.py": "reports/renewals.py",
}
# Modules whose own SQL reads the rows and asks the database's rule of them.
PYTHON_ASKS_SQL = {
    # Home's count of memberships that end before the campaign does (#4152).
    "accounts/memberships_ending.py",
}
PYTHON_EXEMPT = {
    "campaigns/active_roles.py": "lists every role, for the setting itself",
    "responses/grants.py": "names the tables a login may read",
    "source/version_models.py": "the models",
    # Joins a doubled membership (#4157) while it stores the rows of a refresh.
    "source/corpus.py": "stores the rows; asks of none whether it counts",
    "accounts/admin_context.py": "another roster: the counts of entries to make",
    "system_health.py": "names the measure of a refresh; reads no row",
    # Home's count of Ministries with no leader (#3801).
    "accounts/ministries_without_leader.py": LEADS,
}


def test_no_python_reader_of_the_roster_goes_around_the_rule():
    """Each module that reads roster rows asks ``role_counts`` or, in its SQL, the
    database's own rule; or it is listed."""
    found = {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if "migrations" not in path.parts
        # The local development parish makes rosters; it reads none.
        and path.relative_to(PACKAGE).parts[0] != "local"
        and ROSTER_READ.search(path.read_text(encoding="utf-8"))
    }
    assert found == PYTHON_ASKS.keys() | PYTHON_ASKS_SQL | PYTHON_EXEMPT.keys()
    for module in PYTHON_ASKS.values():
        assert "role_counts(row, inactive_roles)" in (PACKAGE / module).read_text(
            encoding="utf-8"
        ), module
    for module in PYTHON_ASKS_SQL:
        assert ASKS in (PACKAGE / module).read_text(encoding="utf-8"), module


@pytest.mark.usefixtures("before_0276")
def test_the_migration_checks_what_it_installed():
    """0253's closing check passes as installed and raises when a part is lost."""
    text = FROZEN.read_text(encoding="utf-8")
    check = text[text.index("DO $check$") :]
    acl = text[text.index("SELECT set_config(") : text.index("), true);") + 9]
    start = text.index(
        "CREATE OR REPLACE FUNCTION public.stewardship_response_ministry_current_v1("
    )
    definition = text[start : text.index("$$;", start) + 3]
    around = re.sub(
        r"\n +AND public\.stewardship_ministry_role_counts_v1\(.*?family_id\)\)",
        "",
        definition,
        flags=re.S,
    )
    assert around != definition
    with connection.cursor() as cursor:
        with transaction.atomic():
            cursor.execute(acl)
            cursor.execute(check)
        for damage, message in (
            (around, "a roster read does not ask"),
            (
                "GRANT EXECUTE ON FUNCTION public.stewardship_campaign_pointer_v1() "
                "TO PUBLIC; ALTER FUNCTION public.stewardship_campaign_pointer_v1() "
                "SECURITY DEFINER",
                "lost or changed its owner",
            ),
            (
                "ALTER FUNCTION public.stewardship_ministry_role_key_v1(jsonb) STABLE",
                "the rule of the active Ministry roles",
            ),
        ):
            with (
                pytest.raises(DatabaseError, match=f"Migration 0253: .*{message}"),
                transaction.atomic(),
            ):
                cursor.execute(acl)
                cursor.execute(damage)
                cursor.execute(check)


# --- The setting through a live campaign -------------------------------------


def membership(number, role):
    """Member 3's current membership ``number``; ``ABSENT`` leaves the role out."""
    row = {
        "memberId": 3,
        "ministryRoleId": number,
        "ministryRoleName": role,
        "startDate": "2020-01-01",
        "endDate": None,
    }
    if role is ABSENT:
        del row["ministryRoleName"]
    return row


def roles_source(choir=(), pantry=()):
    """Member 3 in Choir (4) and Food pantry (9) with exactly these roles."""
    data = ministry_source()
    for ministry, roles in ((4, choir), (9, pantry)):
        data.ministry_type_memberships[ministry]["membership"] = [
            membership(number, role) for number, role in enumerate(roles, 1)
        ]
    return data


def refresh(harness, **roles):
    """Promote a full refresh with these roles, as the nightly one would."""
    snapshot, claim = prepare(roles_source(**roles))
    harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)
    return harness.snapshot


def save(harness, values):
    """Save campaign values through the real installer."""
    store = harness.service.store
    result = change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": values,
            }
        ],
    )
    assert result.state == "applied"


def leave_out(harness, *names):
    """Save the roles that don't count; nothing is refreshed."""
    save(harness, {"ministry_inactive_roles": list(names)})


def live(harness, **roles):
    """A live campaign asking about Choir and Food pantry, over these roles."""
    refresh(harness, **roles)
    configure(harness)
    return activate_response_service(harness)


def current(form):
    """Member 3's Ministries as the Family form lists them."""
    return form["ministries"]["members"]["3"]["current"]


def told(harness, ministry):
    """What the database's check of an answer says of Member 3 in a Ministry."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_response_ministry_current_v1(%s, family.id, '3', %s), "
            "stewardship_response_ministry_held_v1(%s, family.id, '3', %s, "
            "'2054-10-15') FROM stewardship_family_campaign family "
            "WHERE family.campaign_id=%s AND family.family_duid=1",
            [
                harness.snapshot.pk,
                ministry,
                harness.snapshot.pk,
                ministry,
                harness.campaign.pk,
            ],
        )
        stored, dated = cursor.fetchone()
    assert stored is dated
    return stored


@pytest.mark.parametrize("role", [None, "", " \u00a0\t", ABSENT])
def test_every_kind_of_missing_role_is_no_role_given(response_service, role):
    """``null``, a missing field, "" and spaces are one choice, and not a role
    somebody named "No role given"."""
    harness = live(response_service, choir=[role], pantry=["No role given"])
    assert current(load_form(harness)) == [4, 9]
    leave_out(harness, None)
    assert current(load_form(harness)) == [9]
    assert (told(harness, 4), told(harness, 9)) == (False, True)
    leave_out(harness, "no ROLE  given")
    assert current(load_form(harness)) == [4]
    assert (told(harness, 4), told(harness, 9)) == (True, False)


def test_one_role_that_counts_is_enough(response_service):
    """Two roles in one Ministry: one that counts keeps the Member in it."""
    harness = live(
        response_service, choir=["Inactive", "Interested"], pantry=["Inactive"]
    )
    leave_out(harness, "Inactive")
    assert current(load_form(harness)) == [4]
    leave_out(harness, "Inactive", "Interested")
    assert current(load_form(harness)) == []
    assert told(harness, 4) is False


def test_a_new_role_counts_and_a_saved_one_may_leave_the_data(response_service):
    """Saved is what doesn't count, so a role nobody chose about counts; a saved
    role that no membership has any more harms nothing and works once it is back."""
    harness = live(response_service, choir=["Inactive"])
    leave_out(harness, "Inactive")
    refresh(harness, choir=["Helper"])
    assert current(load_form(harness)) == [4]
    assert [role.label for role in roster_roles()] == ["Helper"]
    refresh(harness, choir=["INACTIVE "])
    assert current(load_form(harness)) == []


def test_the_default_changes_nothing(response_service):
    """No list and an empty one both let every role count."""
    harness = live(response_service, choir=["Inactive"], pantry=[None])
    values = Campaign.objects.get(pk=harness.campaign.pk).active_configuration.values
    assert "ministry_inactive_roles" not in values
    before = load_form(harness)
    leave_out(harness)
    after = load_form(harness)
    assert current(before) == current(after) == [4, 9]


def test_a_change_counts_the_memberships_and_members_it_touches(response_service):
    """The Review's numbers: current memberships in every Ministry, by role."""
    refresh(
        response_service, choir=["Inactive", " inactive"], pantry=["Inactive", None]
    )
    assert [(role.label, role.memberships) for role in roster_roles()] == [
        ("Inactive", 3),
        (None, 1),
    ]
    assert affected({"inactive"}, {None}) == ((3, 1), (1, 1))
    notes = change_notes([None], ["Inactive"])
    assert notes[0] == (
        "No longer counts as active: Inactive (3 memberships of 1 Member)."
    )
    assert notes[1].startswith("Counts as active again: No role given (")
    assert change_notes(["Inactive"], ["INACTIVE"]) == []


def test_leader_boxes_count_a_person_once(response_service):
    """People, not memberships (#3877): one Member with a role in two Ministries,
    and in two spellings, is one person; another Member, though inactive, makes
    two; an ended membership counts nobody."""
    promote_leaders(
        response_service,
        roles_source(choir=["Usher", "Reader"], pantry=[" usher", "Reader"]),
        [
            leader("second@example.org", 9, role="Reader", status="Inactive"),
            leader("ended@example.org", 9, role="Usher", ended=True),
        ],
    )
    roles = roster_roles()
    assert [(role.memberships, role.people) for role in roles] == [(3, 2), (2, 1)]
    assert role_choices(["Staff"], roles) == [
        ("Reader", "Reader (2 people)"),
        ("Staff", "Staff (0 people)"),
        ("Usher", "Usher (1 person)"),
    ]


def test_a_leader_role_always_counts(response_service):
    """Refused by the installer, and by SQL when the installer is gone around,
    for the campaign's own leader roles and the default ones."""
    harness = live(response_service, choir=["Inactive"])
    for values in (
        {"ministry_inactive_roles": ["staff "]},
        {"ministry_inactive_roles": ["Usher"], "ministry_leader_roles": ["USHER"]},
    ):
        with pytest.raises(ConfigError):
            save(harness, values)
    # The default list names them no longer once the campaign has its own.
    save(
        harness,
        {"ministry_inactive_roles": ["Staff"], "ministry_leader_roles": ["Usher"]},
    )
    with pytest.raises(ConfigError):
        save(harness, {"ministry_leader_roles": ["Staff", "Usher"]})


def test_sql_refuses_an_inactive_leader_role(response_service, monkeypatch):
    """The campaign pointer's guard, with Python's check switched off."""
    from parishkit.stewardship.campaigns import admission

    harness = live(response_service, choir=["Inactive"])
    monkeypatch.setattr(admission, "_refuse_inactive_leaders", lambda values: None)
    with pytest.raises((DatabaseError, ConfigError)) as refused:
        save(harness, {"ministry_inactive_roles": ["Chairperson"]})
    assert "A Ministry leader role must count as active" in str(
        refused.value.__cause__ or refused.value
    )


def send(harness, form, answers):
    """Submit, whatever the answer is."""
    return post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )


def test_an_open_form_of_an_affected_family_is_accepted(response_service):
    """A form open while the setting changes: the Submit is accepted as it is
    (#3371), and the next form shows the Ministry as one to join."""
    harness = live(response_service, choir=["Interested"])
    form = load_form(harness)
    answers = answers_for(form)
    answers["additional_information"] = "Please call us"
    leave_out(harness, "Interested")
    with rebase_notes() as seen:
        reply = send(harness, form, answers)
    assert reply.json()["accepted"] is True, reply.content
    # Put onto the current form, with nothing left out (#3371), so the
    # reply has no lines; nor does it recap the response (#3627).
    assert seen == [[]]
    assert "notes" not in reply.json() and "recap" not in reply.json()
    assert not MinistryRequest.objects.exists()
    fresh = revisit(harness)
    assert current(form) == [4] and current(fresh) == []
    assert fresh["additional_information"] == "Please call us"
    answers = answers_for(fresh)
    answers["ministries"]["members"]["3"] = {"join": [4], "leave": []}
    assert send(harness, fresh, answers).json()["accepted"] is True
    request = MinistryRequest.objects.get()
    assert (request.action, request.ministry_duid) == ("join", 4)


def test_an_open_form_of_an_unaffected_family_is_accepted(response_service):
    """A change that moves none of this Family's Ministries refuses nothing."""
    harness = live(response_service, choir=["Member"])
    form = load_form(harness)
    leave_out(harness, "Inactive", None)
    assert send(harness, form, answers_for(form)).json()["accepted"] is True


def submit_choices(harness, form, **choices):
    """Submit Member 3's Ministry choices; the lines for the Thank You page."""
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [], "leave": []} | choices
    reply = send(harness, form, answers)
    assert reply.json()["accepted"] is True, reply.content
    return reply.json().get("notes", [])


def member_name(form):
    """Member 3's name as the form has it."""
    (name,) = [row["display_name"] for row in form["members"] if row["id"] == "3"]
    return name


@pytest.mark.parametrize("parish_did_it", [False, True])
def test_a_stop_the_setting_leaves_no_place_for_is_named(
    response_service, parish_did_it
):
    """The Family is told that the parish was not asked (#3771), unless
    ParishSoft's own data ended the membership meanwhile."""
    harness = live(response_service, choir=["Interested"])
    form = load_form(harness)
    leave_out(harness, "Interested")
    if parish_did_it:
        refresh(harness, choir=[])
    line = (
        f"Choir is no longer one of {member_name(form)}'s ministries on this form, "
        "so your request to stop it isn't in your response. Please call the parish "
        "office."
    )
    notes = submit_choices(harness, form, leave=[4])
    assert notes == ([] if parish_did_it else [line])
    assert not MinistryRequest.objects.exists()


def test_a_join_the_setting_leaves_no_place_for_is_named(response_service):
    """The role the Member already has in Food pantry starts to count (#3771)."""
    harness = live(response_service, choir=["Member"], pantry=["Interested"])
    leave_out(harness, "Interested")
    form = load_form(harness)
    leave_out(harness)
    assert submit_choices(harness, form, join=[9]) == [
        f"The parish already lists {member_name(form)} in Food pantry, so your "
        "request to join it isn't in your response. Please call the parish office."
    ]
    assert not MinistryRequest.objects.exists()


def test_a_ministry_removed_as_the_roles_change_is_named_once(response_service):
    """One save removes Choir and stops counting the Member's role in it. Only the
    roles are read as the page had them, so the setting has no line beside the
    removal's (#3771)."""
    harness = live(response_service, choir=["Interested"])
    form = load_form(harness)
    save(harness, {"ministry_duids": [9], "ministry_inactive_roles": ["Interested"]})
    assert submit_choices(harness, form, leave=[4]) == [
        "Choir is no longer on this form, so your request to stop it isn't in your "
        "response. Please call the parish office."
    ]
    assert not MinistryRequest.objects.exists()


def test_a_stop_taken_back_after_the_setting_changed_is_named(response_service):
    """The request stays with Staff as it is, so the Family is told; repeating
    the stop needs no line (#3771)."""
    harness = live(response_service, choir=["Interested"])
    assert submit_choices(harness, load_form(harness), leave=[4]) == []
    for choices, told_back in (({"leave": [4]}, False), ({}, True)):
        leave_out(harness)
        form = revisit(harness)
        assert form["ministries"]["members"]["3"]["leave"] == [4]
        leave_out(harness, "Interested")
        notes = submit_choices(harness, form, **choices)
        assert notes == (
            [
                f"Choir is no longer one of {member_name(form)}'s ministries on this "
                "form, so taking back your request about it isn't in your response. "
                "Please call the parish office."
            ]
            if told_back
            else []
        )
        assert MinistryRequest.objects.get().state == "new"


def test_an_earlier_all_correct_is_asked_again_only_if_the_card_changed(
    response_service,
):
    """A Family that said All correct of Choir is asked about its Ministries again
    once Choir no longer counts, and not when some other role stops counting.

    The earlier card is read by the setting of that day, so both are compared
    as the Family saw them."""
    harness = live(response_service, choir=["Interested"])
    form = load_form(harness)
    cards = {"members": {"3": "ok"}, "ministries": {"3": "ok"}}
    accepted = post(
        harness.client,
        "/family/submit",
        {
            "baseline": form["baseline"],
            "answers": answers_for(form),
            "card_answers": cards,
        },
    )
    assert accepted.json()["accepted"] is True
    leave_out(harness, "Inactive")
    assert revisit(harness)["card_answers"] == cards
    leave_out(harness, "Interested")
    assert revisit(harness)["card_answers"] == {
        "members": {"3": "ok"},
        "ministries": {},
    }
    leave_out(harness)
    assert revisit(harness)["card_answers"] == cards


def test_open_requests_stay_when_the_setting_changes(response_service):
    """A stop and a join not yet worked: neither is lost, marked done or shown as
    the Family's change when the setting makes it already so, and a later
    response that doesn't touch them leaves them alone."""
    harness = live(response_service, choir=["Interested"], pantry=[])
    form = load_form(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": [4]}
    respond(harness, form, answers)
    join, leave = requests()
    staff = actor(harness, {"staff"}, ())
    assert not view(harness, staff)[str(leave.pk)]["already_held"]
    # Choir's only role stops counting: the stop is already so.
    leave_out(harness, "Interested")
    rows = view(harness, staff)
    assert rows[str(leave.pk)]["already_held"]
    assert not rows[str(join.pk)]["already_held"]
    again = revisit(harness)
    assert current(again) == []
    respond(harness, again, answers_for(again))
    for row in (join, leave):
        before = (row.state, row.outcome, row.version)
        row.refresh_from_db()
        assert (row.state, row.outcome, row.version) == before
    assert MinistryRequest.objects.count() == 2
    assert not checks(request=leave)
    # And back: the Family's stop stands as they asked it.
    leave_out(harness)
    back = revisit(harness)
    assert current(back) == [4]
    assert back["ministries"]["members"]["3"]["leave"] == [4]


def entered(harness, staff, request):
    """Staff accept a request and say it is entered in ParishSoft."""
    for action in ("accept", "entered_by_hand"):
        decide(harness, staff, action, MinistryRequest.objects.get(pk=request.pk))


def test_entered_requests_are_done_by_the_roles_that_count(response_service, started):
    """A join entered with a role that doesn't count isn't done, and a stop is
    done once the Member has no role that counts, at the next refresh. The
    database's guard of the checks agrees with Python's reading each time."""
    harness = live(response_service, choir=["Member"], pantry=[])
    form = load_form(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": [4]}
    respond(harness, form, answers)
    join, leave = requests()
    leave_out(harness, "Inactive")
    staff = actor(harness, {"staff"}, ())
    entered(harness, staff, join)
    entered(harness, staff, leave)
    # Staff gave the Member the role Inactive in both Ministries.
    refresh(harness, choir=["Inactive"], pantry=["Inactive"])
    assert checks(request=leave) == ["confirmed"]
    assert checks(request=join) == ["unchanged"]
    refresh(harness, choir=["Inactive"], pantry=["Inactive", "Member"])
    assert checks(request=join) == ["unchanged", "confirmed"]


def test_a_setting_change_decides_nothing_until_the_next_refresh(response_service):
    """An entered join already confirmed stays so when its role stops counting:
    the change itself records nothing."""
    harness = live(response_service, choir=["Member"], pantry=[])
    form = load_form(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
    respond(harness, form, answers)
    (join,) = MinistryRequest.objects.all()
    staff = actor(harness, {"staff"}, ())
    entered(harness, staff, join)
    refresh(harness, choir=["Member"], pantry=["Interested"])
    assert checks(request=join) == ["confirmed"]
    version = MinistryRequest.objects.get(pk=join.pk).version
    leave_out(harness, "Interested")
    assert checks(request=join) == ["confirmed"]
    assert MinistryRequest.objects.get(pk=join.pk).version == version


def test_the_report_agrees_with_the_form(response_service):
    """By Ministry names only a role that counts for a request to stop."""
    harness = live(response_service, choir=["Interested", "Member"])
    form = load_form(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
    respond(harness, form, answers)

    def role():
        """The current role By Ministry shows for the stop."""
        (row,) = page(harness, ministry=4, action="leave")["rows"]
        return row["current_role"]

    assert role() == "Interested, Member"
    leave_out(harness, "Interested")
    assert role() == "Member"
