"""Closed Ministry follow-up change grammar, validated without a database."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.reports import ministry_followup_views as views
from parishkit.stewardship.reports.ministries import STATE_LABELS
from parishkit.stewardship.reports.ministries import STATES as REPORT_STATES
from parishkit.stewardship.reports.ministry_followup import (
    FILTER_OUTCOMES,
    HISTORY_STATES,
    MEMBER_STATUS_MARKS,
    NOT_IN_SOURCE,
    STATES,
    FollowupQuery,
    selection_filters,
)
from parishkit.stewardship.reports.ministry_followup import (
    STATE_LABELS as FOLLOWUP_STATE_LABELS,
)
from parishkit.stewardship.reports.ministry_followup_views import (
    FIELD_IDS,
    REFUSALS,
    _refusal_error,
    change_values,
    refusal_fields,
)
from parishkit.stewardship.web.review_worklist import NotRecorded, Recorded
from parishkit.stewardship.workflows import followup
from parishkit.stewardship.workflows.followup import (
    MAX_CONTACT_NOTES,
    MAX_NOTES,
    FollowupRefusal,
    WorkflowChange,
    bulk_key_for,
    outcomes_for,
)
from parishkit.stewardship.workflows.models import STAFF_STATES

WHO, WHEN = uuid4(), datetime(2026, 9, 20, 12, tzinfo=UTC)
BASE = dict(state="in_progress", outcome=None, notes="")


@pytest.mark.parametrize("decided", [True, False], ids=["decision", "filters"])
def test_an_outage_after_a_decision_is_no_refusal(monkeypatch, rf, decided):
    """A decision is recorded, then the page can't be read: the answer is a
    page, which the dialog's script takes for an unknown outcome ("Reload the
    page to check"), not JSON, which it takes for a refusal (#4299). Filters
    record nothing, so they keep the report's typed 503."""

    def unavailable():
        """The page's read fails."""
        raise ConfigError("synthetic private detail")

    monkeypatch.setattr(views, "_decide", lambda *_: Recorded("Smith accepted."))
    monkeypatch.setattr(views, "runtime", unavailable)
    form = {"stage": "to_review"}
    if decided:
        form |= {"decide": "accept", "item": str(uuid4()), "version": "1"}
        form |= {"request_key": str(uuid4()), "note": ""}
    response = views.queue(rf.post("/admin/", form), uuid4())
    assert response.status_code == 503 and response["Retry-After"] == "5"
    assert b"synthetic private detail" not in response.content
    if decided:
        assert response["Content-Type"].startswith("text/html")
        # The two marks by which the script knows a refusal of the page's own.
        assert b"data-review-refusal" not in response.content
        assert response.stewardship_safe_error
    else:
        assert response["Content-Type"] == "application/json"


@pytest.mark.parametrize(
    ("notice", "status"),
    [(Recorded("Smith accepted."), 503), (NotRecorded("Smith: not recorded."), 400)],
    ids=["recorded", "refused"],
)
def test_a_view_refused_after_a_decision(monkeypatch, rf, notice, status):
    """The view is read after the decision: a malformed one answers 400, "This
    was not done", only when nothing was recorded (#4299)."""
    monkeypatch.setattr(views, "_decide", lambda *_: notice)
    monkeypatch.setattr(views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(views, "_principal", lambda *_: None)
    form = {"stage": "unknown", "decide": "accept", "item": str(uuid4())}
    form |= {"version": "1", "request_key": str(uuid4()), "note": ""}
    response = views.queue(rf.post("/admin/", form), uuid4())
    assert response.status_code == status
    assert b"data-review-refusal" not in response.content


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"state": "new"},
        {"notes": "n" * MAX_NOTES},
        {"state": "resolved", "outcome": "joined"},
        {"state": "resolved", "outcome": "other", "notes": "Moved parishes"},
        {"state": "closed_no_response", "outcome": "no_response"},
        {"contact_channel": "phone", "contact_at": WHEN},
        {
            "contact_channel": "in_person",
            "contact_at": WHEN,
            "contact_notes": "c" * MAX_CONTACT_NOTES,
        },
    ],
)
def test_complete_workflow_is_accepted(values):
    """Every Staff-owned state, outcome pairing and contact shape round-trips."""
    change = WorkflowChange(**(BASE | values))
    assert all(getattr(change, key) == value for key, value in values.items())


@pytest.mark.parametrize(
    "values",
    [
        # Family- and worker-owned states are never a Staff edit.
        {"state": "cancelled"},
        {"state": "superseded"},
        {"state": "unknown"},
        # An outcome belongs to exactly its closed state.
        {"outcome": "joined"},
        {"state": "resolved"},
        {"state": "resolved", "outcome": "no_response"},
        {"state": "closed_no_response", "outcome": "declined"},
        {"state": "resolved", "outcome": "invented"},
        {"state": "resolved", "outcome": "other"},
        {"state": "resolved", "outcome": "other", "notes": "   "},
        # Follow-up has no assignee (#552): neither the state nor the field.
        {"state": "assigned"},
        # A contact attempt is complete, zoned, bounded and from a closed set.
        {"contact_channel": "phone"},
        {"contact_at": WHEN},
        {"contact_notes": "Notes without an attempt"},
        {"contact_channel": "fax", "contact_at": WHEN},
        {"contact_channel": "phone", "contact_at": WHEN.replace(tzinfo=None)},
        {"contact_channel": "phone", "contact_at": "2026-09-20"},
        {
            "contact_channel": "phone",
            "contact_at": WHEN,
            "contact_notes": "c" * (MAX_CONTACT_NOTES + 1),
        },
        {"notes": "n" * (MAX_NOTES + 1)},
        {"notes": "nul\x00byte"},
        {"notes": None},
    ],
)
def test_incomplete_or_foreign_workflow_is_rejected(values):
    """A malformed form is a client error before any lock or query."""
    with pytest.raises(ValueError):
        WorkflowChange(**(BASE | values))


def test_change_has_no_assignee_field():
    """An assignee cannot even be expressed in a change (#552)."""
    with pytest.raises(TypeError):
        WorkflowChange(**BASE, assignee_id=WHO)


FORM = {
    "expected_version": "3",
    "request_key": str(WHO),
    "state": "new",
    "outcome": "",
    "notes": "Called\r\nagain",
    "contact_channel": "",
    "contact_date": "",
    "contact_time": "",
    "contact_zone": "",
    "contact_notes": "",
}


def form(values):
    """A native form body, as Django parses one."""
    return QueryDict(urlencode(values))


def test_edit_form_has_no_assignee():
    """The edit form's closed grammar no longer has, or accepts, an assignee."""
    values = change_values(form(FORM))
    assert values["change"] == WorkflowChange(
        state="new", outcome=None, notes="Called\nagain"
    )
    for invalid in (
        FORM | {"assignee": ""},
        FORM | {"assignee": str(WHO)},
        FORM | {"state": "assigned"},
    ):
        with pytest.raises(ValueError):
            change_values(form(invalid))


# What the page sends with JavaScript: hidden fields are disabled, so only
# the always-shown ones arrive.
MINIMAL = {
    key: FORM[key]
    for key in ("expected_version", "request_key", "state", "notes", "contact_channel")
}
# The browser sends its zone with a contact attempt (#558).
CONTACT = {"contact_date": "2026-09-19", "contact_time": "15:04", "contact_zone": "UTC"}


def change(values):
    """The WorkflowChange a form body parses to."""
    return change_values(form(values))["change"]


@pytest.mark.parametrize(
    ("values", "state", "outcome"),
    [
        # Notes are optional, and hidden fields may be absent entirely.
        (MINIMAL | {"notes": ""}, "new", None),
        (MINIMAL | {"state": "in_progress", "notes": ""}, "in_progress", None),
        # An open status has no outcome; a stray one (no JavaScript) is ignored.
        (FORM | {"state": "in_progress", "outcome": "joined"}, "in_progress", None),
        # Only Resolved takes a chosen outcome.
        (MINIMAL | {"state": "resolved", "outcome": "joined"}, "resolved", "joined"),
        (FORM | {"state": "resolved", "outcome": "declined"}, "resolved", "declined"),
        # Closed: no response always records No response, whatever was sent.
        (
            MINIMAL | {"state": "closed_no_response"},
            "closed_no_response",
            "no_response",
        ),
        (
            FORM | {"state": "closed_no_response", "outcome": "joined"},
            "closed_no_response",
            "no_response",
        ),
    ],
)
def test_outcome_applies_only_where_the_status_takes_one(values, state, outcome):
    """Outcome is required for Resolved only; elsewhere it is derived or none."""
    parsed = change(values)
    assert (parsed.state, parsed.outcome) == (state, outcome)


def test_contact_details_apply_only_with_a_channel():
    """No channel: date, time and notes are ignored, present or not."""
    for values in (
        MINIMAL,
        FORM | CONTACT | {"contact_notes": "Typed, then cleared the channel"},
    ):
        parsed = change(values)
        assert (parsed.contact_channel, parsed.contact_at, parsed.contact_notes) == (
            None,
            None,
            "",
        )
    parsed = change(MINIMAL | CONTACT | {"contact_channel": "phone"})
    assert parsed.contact_at == datetime(2026, 9, 19, 15, 4, tzinfo=UTC)
    assert parsed.contact_notes == ""
    parsed = change(
        FORM | CONTACT | {"contact_channel": "email", "contact_notes": "Hi"}
    )
    assert (parsed.contact_channel, parsed.contact_notes) == ("email", "Hi")


@pytest.mark.parametrize(
    "values",
    [
        MINIMAL | {"state": "resolved"},  # Resolved needs its outcome.
        FORM | {"state": "resolved"},
        MINIMAL | {"state": "resolved", "outcome": "no_response"},
        MINIMAL
        | {"state": "resolved", "outcome": "other", "notes": ""},  # Other needs notes.
        MINIMAL | {"contact_channel": "phone"},  # A contact needs date and time.
        MINIMAL | {"contact_channel": "phone", "contact_date": "2026-09-19"},
        {key: value for key, value in MINIMAL.items() if key != "notes"},
        {key: value for key, value in MINIMAL.items() if key != "contact_channel"},
        MINIMAL | {"unexpected": "field"},
    ],
)
def test_incomplete_follow_up_forms_are_refused(values):
    """What does apply must be complete; unknown or missing core fields are refused."""
    with pytest.raises(ValueError):
        change(values)


def test_assigned_is_no_longer_offered_but_still_reads_as_new():
    """Edits, queue and report filters drop Assigned; stored ones read as New."""
    assert "assigned" not in STAFF_STATES
    assert "assigned" not in STATES and "assigned" not in REPORT_STATES
    assert STATE_LABELS["assigned"] == STATE_LABELS["new"] == "Not contacted"
    # Past history keeps what each edit recorded.
    assert HISTORY_STATES["assigned"] == "Assigned"
    assert "assignee" not in FollowupQuery().form_values()
    for invalid in ({"assignee": "any"}, {"state": "assigned"}):
        with pytest.raises(ValueError):
            FollowupQuery.parse(invalid)


def test_each_request_kind_is_offered_only_the_outcomes_it_can_record():
    """A join cannot record Left the Ministry and a leave cannot record Joined."""
    assert outcomes_for("join") == ("joined", "declined", "other")
    assert outcomes_for("leave") == ("leave_confirmed", "declined", "other")


def test_queue_drops_withdrawn_replaced_duplicate_and_history_choices():
    """The queue lists current requests and offers what a person decides (#1131).

    Withdrawn and Replaced by Family are system bookkeeping, so they are no
    Status filter, and the Request history filter is gone; Duplicate request
    is no longer offered as an outcome or an Outcome filter. Stored values
    still read: an old link's request page names its state, and a request
    resolved as Duplicate keeps its label.
    """
    assert set(STATES) == {"new", "in_progress", "resolved", "closed_no_response"}
    assert FOLLOWUP_STATE_LABELS["cancelled"] == "Withdrawn by Family"
    assert FOLLOWUP_STATE_LABELS["superseded"] == "Replaced by Family"
    assert HISTORY_STATES["superseded"] == "Replaced by Family"
    assert "duplicate" not in FILTER_OUTCOMES
    assert list(FILTER_OUTCOMES) == [
        "joined",
        "leave_confirmed",
        "declined",
        "no_response",
        "other",
    ]
    for invalid in (
        {"state": "cancelled"},
        {"state": "superseded"},
        {"history": "all"},
        {"outcome": "duplicate"},
    ):
        with pytest.raises(ValueError):
            FollowupQuery.parse(invalid)
    assert FollowupQuery.parse({"history": "current"}).history == "current"


@pytest.mark.parametrize(
    ("values", "code"),
    [
        (MINIMAL | {"state": "resolved"}, "outcome_required"),
        (
            MINIMAL | {"state": "resolved", "outcome": "other", "notes": "  "},
            "other_needs_notes",
        ),
        (MINIMAL | {"contact_channel": "phone"}, "contact_incomplete"),
        (
            MINIMAL | {"contact_channel": "phone", "contact_date": "2026-09-19"},
            "contact_incomplete",
        ),
    ],
)
def test_correctable_mistakes_are_named(values, code):
    """Each mistake a person can fix raises its own refusal code."""
    with pytest.raises(FollowupRefusal) as refused:
        change(values)
    assert refused.value.code == code


def test_refusals_name_the_one_problem_and_its_field():
    """The in-place summary says exactly what is wrong and links to the field."""
    kind = _refusal_error(
        FollowupRefusal("outcome_kind", outcome="leave_confirmed", action="join"), {}
    )
    assert (
        str(kind["message"]) == "Left the Ministry doesn't apply to a request to join."
    )
    assert kind["field_id"] == "followup-outcome"
    assert kind["fields"] == ("outcome",)
    future = _refusal_error(FollowupRefusal("contact_future"), {})
    assert future["field_id"] == "contact-date"
    assert future["fields"] == ("contact_date", "contact_time")
    # A malformed form is not a correctable refusal.
    with pytest.raises(ValueError) as refused:
        change({key: value for key, value in MINIMAL.items() if key != "notes"})
    assert not isinstance(refused.value, FollowupRefusal)


SOURCES = Path(__file__).parents[2] / "src/parishkit/stewardship"


def test_every_refusal_code_names_its_fields():
    """Every FollowupRefusal code raised anywhere has one entry naming the
    form fields it concerns, and each of those fields has an element id."""
    raised = {
        code
        for path in (
            SOURCES / "workflows/followup.py",
            SOURCES / "reports/ministry_followup_views.py",
        )
        for code in re.findall(r'FollowupRefusal\(\s*"(\w+)"', path.read_text())
    }
    assert raised == set(REFUSALS)
    expected = {
        "outcome_required": ("outcome",),
        "outcome_kind": ("outcome",),
        "other_needs_notes": ("notes",),
        "contact_incomplete": ("contact_date", "contact_time"),
        "contact_future": ("contact_date", "contact_time"),
        "contact_zone": ("contact_date", "contact_time"),
        "contact_time": ("contact_time",),
    }
    assert {code: fields for code, (_, fields) in REFUSALS.items()} == expected
    assert {name for _, fields in REFUSALS.values() for name in fields} == set(
        FIELD_IDS
    )


@pytest.mark.parametrize(
    ("typed", "message"),
    [
        ("25:00", "“25:00” has no hour 25: hours run from 0 to 23."),
        ("2:30 pmx", "“2:30 pmx” isn't a time. Try 2:00 PM, 2pm, 14:00 or 1400."),
        (
            "14:30:15",
            "“14:30:15” has seconds: these times are to the minute, so "
            "leave the seconds out.",
        ),
    ],
)
def test_unreadable_contact_time_is_refused_at_the_time_field(typed, message):
    """A contact time the shared time-of-day parser refuses (#398) is shown
    in place at Time alone, in the parser's own words."""
    with pytest.raises(FollowupRefusal) as refused:
        change(
            MINIMAL | {"contact_channel": "phone"} | CONTACT | {"contact_time": typed}
        )
    error = _refusal_error(refused.value, {})
    assert error["code"] == "contact_time"
    assert str(error["message"]) == message
    assert error["fields"] == ("contact_time",)
    assert error["field_id"] == "contact-time"


def test_contact_time_longer_than_the_field_is_a_malformed_form():
    """The page bounds the entry at 32 characters; more is not a refusal."""
    with pytest.raises(ValueError) as refused:
        change(
            MINIMAL
            | {"contact_channel": "phone"}
            | CONTACT
            | {"contact_time": "1" * 33}
        )
    assert not isinstance(refused.value, FollowupRefusal)


@pytest.mark.parametrize(
    ("submitted", "fields"),
    [
        ({"contact_date": "", "contact_time": "10:00"}, ("contact_date",)),
        ({"contact_date": "2026-09-19", "contact_time": " "}, ("contact_time",)),
        ({}, ("contact_date", "contact_time")),
        # Neither is blank, so one is malformed: both are named.
        (
            {"contact_date": "2026-13-40", "contact_time": "10:00"},
            ("contact_date", "contact_time"),
        ),
    ],
)
def test_incomplete_contact_names_the_missing_field(submitted, fields):
    """An incomplete contact attempt marks whichever of date and time is
    missing, and its summary links to the first of them."""
    refusal = FollowupRefusal("contact_incomplete")
    assert refusal_fields(refusal, submitted) == fields
    assert _refusal_error(refusal, submitted)["field_id"] == FIELD_IDS[fields[0]]


def render_refused(error):
    """The request page rendered as a refusal of ``error`` re-renders it."""
    item = dict(
        id=str(uuid4()),
        member_name="Member",
        ministry_name="Ministry",
        action="join",
        submitted_at=WHEN,
        state_label="New",
        outcome_label="",
        open=True,
        latest=True,
    )
    form = dict(
        expected_version="1",
        state="resolved",
        outcome="",
        notes="",
        contact_channel="phone",
        contact_date="2099-01-01",
        contact_time="10:00",
        contact_notes="",
    )
    return render_to_string(
        "stewardship/ministry-followup.html",
        dict(
            campaign_id=uuid4(),
            metadata=dict(name="Campaign", source_as_of=WHEN),
            item=item,
            form=form,
            mutable=True,
            staff_states=[(key, STATES[key]) for key in STAFF_STATES],
            resolved_outcomes=[],
            channels={"phone": "Phone"},
            history=[],
            errors=[error] if error else [],
            field_error=error,
            future_message=REFUSALS["contact_future"][0],
        ),
    )


@pytest.mark.parametrize("code", sorted(REFUSALS))
def test_refused_fields_are_marked_at_the_field(code):
    """Each refused field is aria-invalid and described by the message shown
    beside it (a date and time share one message after the time); the
    summary links to the first. Fields the refusal does not concern, and
    every field on an unrefused page, are left alone."""
    details = {
        "outcome_kind": {"outcome": "joined", "action": "join"},
        "contact_time": {"message": "“25:00” has no hour 25: hours run from 0 to 23."},
    }.get(code, {})
    error = _refusal_error(FollowupRefusal(code, **details), {})
    page = render_refused(error)
    message = re.escape(str(error["message"]).replace("'", "&#x27;"))
    for name, element in FIELD_IDS.items():
        tag = re.search(rf'<\w+ id="{element}"[^>]*>', page)[0]
        if name in error["fields"]:
            contact = name.startswith("contact")
            target = "contact-error" if contact else f"{element}-error"
            # The contact fields keep their zone note (#558) and How's tip
            # (#1014) before the error; Outcome keeps its tip (#1014), and
            # Notes the line that says who reads it (#4060).
            described = (
                f"contact-zone-help contact-details-help {target}"
                if contact
                else f"followup-outcome-tip {target}"
                if name == "outcome"
                else f"{element}-readers {target}"
            )
            assert f'aria-invalid="true" aria-describedby="{described}"' in tag
            assert re.search(
                rf'<ul class="errorlist" id="{target}"[^>]*><li>{message}</li></ul>',
                page,
            )
        else:
            assert "aria-invalid" not in tag
    assert f'<a href="#{error["field_id"]}">' in page
    # One message shows, even when it concerns both the date and the time;
    # the contact message element is always there, hidden when unused, for
    # the page's live check of the contact time to fill.
    shown = re.findall(r'<ul class="errorlist"(?![^>]*\bhidden\b)[^>]*>', page)
    assert len(shown) == 1
    assert 'data-not-future-message="The contact attempt&#x27;s date' in page
    clean = render_refused({})
    assert "aria-invalid" not in clean
    assert '<ul class="errorlist" id="contact-error" hidden><li></li></ul>' in clean
    assert len(re.findall(r'<ul class="errorlist"', clean)) == 1


def test_each_request_in_a_bulk_action_has_its_own_replay_key():
    """One page key derives a distinct, repeatable key per request."""
    key, first, second = uuid4(), uuid4(), uuid4()
    assert bulk_key_for(key, first) == bulk_key_for(key, first)
    assert len({bulk_key_for(key, first), bulk_key_for(key, second), key}) == 3


STAFF = Principal(WHO, frozenset({"staff"}))
LEADER = Principal(WHO, frozenset({"ministry_leader"}), frozenset({4, 5, 9}))


@pytest.fixture
def steps(monkeypatch):
    """What ``_targets`` does in its order, on requests about ``ministries``.

    ``steps.principal`` is who the policy says the actor is now.
    """
    done = SimpleNamespace(log=[], principal=STAFF, ministries=[])

    class Requests:
        """The locked rows, noting when they are read, and so locked."""

        def __getattr__(self, _name):
            """Every step of the query is the query."""
            return lambda *args, **kwargs: self

        def __iter__(self):
            """One request for each Ministry; reading them locks them."""
            done.log.append("lock")
            for duid in done.ministries:
                yield SimpleNamespace(
                    pk=duid,
                    current_ministry_duid=duid,
                    entity_kind="member",
                    submission=SimpleNamespace(campaign_id="campaign"),
                )

    def load(store, actor_id):
        """The policy, reloaded for the actor."""
        assert (store, actor_id) == ("store", WHO)
        done.log.append("load")
        return done.principal

    monkeypatch.setattr(
        followup, "MinistryRequest", SimpleNamespace(objects=Requests())
    )
    monkeypatch.setattr(followup, "answers_open", lambda prefix: prefix)
    monkeypatch.setattr(followup, "current_principal", load)
    monkeypatch.setattr(
        followup, "admit_campaign", lambda *a, **k: done.log.append("admit")
    )
    monkeypatch.setattr(followup, "_not_in_source", lambda ids: [])
    return done


@pytest.mark.parametrize("ministries", [[4], [4, 5, 9], [4, 4, 5, 5]])
@pytest.mark.parametrize("principal", [STAFF, LEADER])
def test_an_edit_loads_its_actor_once_after_the_locks(steps, principal, ministries):
    """However many Ministries it is about (#4236), and never before the
    requests are locked, or a right that ended meanwhile would still count."""
    steps.principal, steps.ministries = principal, ministries
    rows = followup._targets("store", WHO, dict(enumerate(ministries)))
    assert [row.pk for row in rows] == ministries
    assert steps.log == ["lock", "load", "admit"]


@pytest.mark.parametrize("ministries", [[77], [77, 4, 5], [4, 77, 5], [4, 5, 77]])
def test_one_ministry_out_of_scope_refuses_the_whole_edit(steps, ministries):
    """Wherever it stands among those the leader may edit."""
    steps.principal, steps.ministries = LEADER, ministries
    with pytest.raises(PermissionError, match="follow-up access is unavailable"):
        followup._targets("store", WHO, dict(enumerate(ministries)))
    assert steps.log == ["lock", "load"]


@pytest.mark.parametrize("ministries", [[], [4], [4, 5, 77]])
def test_authorizing_several_ministries_is_authorizing_each(steps, ministries):
    """The two functions never disagree."""

    def refused(check, given):
        """Whether ``check`` refuses the leader ``given``."""
        try:
            assert check("store", WHO, given) == LEADER
        except PermissionError:
            return True
        return False

    steps.principal = LEADER
    each = [refused(followup.authorize_ministry, duid) for duid in ministries]
    assert refused(followup.authorize_ministries, ministries) is any(each)


def test_members_no_longer_in_parishsoft_are_one_status_choice():
    """Every queue view asks the selection for Members still current in
    ParishSoft; the one Status choice for the others asks for them alone,
    of any status (#1217)."""
    default = json.loads(selection_filters(FollowupQuery()))
    assert (default["state"], default["presence"]) == ("unresolved", "current")
    # The roster rows ask for every Member (#1217).
    roster = json.loads(selection_filters(FollowupQuery(), every_member=True))
    assert roster["presence"] == "any"
    query = FollowupQuery.parse({"state": NOT_IN_SOURCE})
    chosen = json.loads(selection_filters(query))
    assert (chosen["state"], chosen["presence"]) == ("any", "gone")
    # Each standing the SQL function reports other than current is marked.
    assert set(MEMBER_STATUS_MARKS) == {"missing", "moved", "inactive", "deceased"}
    # The badge carries #1216's phrases; each standing has its own reason.
    assert {phrase for phrase, _ in MEMBER_STATUS_MARKS.values()} == {
        "Not in ParishSoft",
        "Inactive in ParishSoft",
        "Deceased in ParishSoft",
    }
    reasons = [reason for _, reason in MEMBER_STATUS_MARKS.values()]
    assert len(set(reasons)) == 4
