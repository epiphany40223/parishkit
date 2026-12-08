"""The schedule change logic the pages share (``admin_changes``).

Pure tests: how a change document becomes the Dates and mail schedules
page's own posted form (``form_data``, which New and Edit scheduled email,
Campaign settings' live end-date check and Send to the rest use), its
refusals' closed codes, and the repeat rule check. The ``schedule
preview``, ``schedule confirm`` and ``config request`` commands, with their
documents and change-document parser, were retired by #2780.
"""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from parishkit.stewardship import admin_changes
from parishkit.stewardship.campaigns.recurrence import canonical_rule
from parishkit.stewardship.storage import StaleRecordError

from .campaign_factory import campaign as campaign_record
from .campaign_factory import schedule as schedule_record

SCHEDULE = "00000000-0000-4000-8000-000000000003"
TEMPLATE = "00000000-0000-4000-8000-000000000004"
# The factory campaign's own dates and zone, never restated here.
FACTORY = campaign_record()["values"]
START = date.fromisoformat(FACTORY["start_date"])
END = date.fromisoformat(FACTORY["end_date"])
ZONE = FACTORY["timezone"]
SEND_DAY = (START + timedelta(days=1)).isoformat()
REMINDER_DAY = (START + timedelta(days=19)).isoformat()
EARLIER_END = (END - timedelta(days=11)).isoformat()


def saved(owner, **values):
    """A saved schedule record of ``owner``."""
    return schedule_record(owner["id"], template_version=TEMPLATE, **values)


def bind(document, previous, campaign, *, editable=True, end_only=False):
    """The posted form for a change document (``window`` and ``schedules``)."""
    return admin_changes.form_data(
        {"window": {}, "schedules": [], "series": []} | document,
        previous,
        campaign,
        editable=editable,
        base_digest="f" * 64,
        end_only=end_only,
    )


def test_named_schedules_keep_what_the_document_leaves_out():
    """Saved rows in the page's order, merged; omitted ones unchanged; new last."""
    owner = campaign_record()
    reminder = saved(owner, kind="reminder", date=REMINDER_DAY)
    initial = saved(owner, date=SEND_DAY)
    document = {
        "schedules": [
            {"id": reminder["id"], "delete": True},
            {"kind": "daily_digest", "time": "07:00:00", "template_version": TEMPLATE},
            {"id": initial["id"], "time": "10:30:00"},
        ]
    }
    data, identifiers = bind(document, [reminder, initial], owner["values"])
    # The invitation sends first, so the page lists it first.
    assert identifiers == [initial["id"], reminder["id"], "new0"]
    assert data["action"] == "preview" and data["base_digest"] == "f" * 64
    assert data["schedules-TOTAL_FORMS"] == "3"
    assert data["schedules-INITIAL_FORMS"] == "2"
    assert data["schedules-0-id"] == initial["id"]
    assert data["schedules-0-time"] == "10:30:00"
    assert data["schedules-0-date"] == SEND_DAY
    # The form has no weekday field since #2102, so none is posted.
    assert not any(name.endswith("-weekday") for name in data)
    assert "schedules-0-DELETE" not in data
    assert data["schedules-1-DELETE"] == "on"
    assert data["schedules-1-date"] == REMINDER_DAY
    assert "schedules-2-id" not in data
    assert data["schedules-2-kind"] == "daily_digest"
    assert data["schedules-2-date"] == ""
    # The window is posted as the page posts it, unchanged.
    assert data["window-end_date"] == FACTORY["end_date"]
    assert "window-overlap_confirmed" not in data


def test_the_window_is_posted_only_while_the_dates_may_change():
    """Locked dates: no window fields; a changed window is the page's refusal."""
    owner = campaign_record()
    data, _ = bind({}, [], owner["values"], editable=False)
    assert not any(name.startswith("window-") for name in data)
    same = {"window": {"end_date": FACTORY["end_date"]}}
    data, _ = bind(same, [], owner["values"], editable=False)
    assert not any(name.startswith("window-") for name in data)
    with pytest.raises(StaleRecordError):
        bind({"window": {"end_date": EARLIER_END}}, [], owner["values"], editable=False)
    data, _ = bind({"window": {"end_date": EARLIER_END}}, [], owner["values"])
    assert data["window-end_date"] == EARLIER_END


def test_a_live_campaign_posts_only_its_end_date():
    """Live (#912): the end date alone, posted changed or not; the rest locked."""
    owner = campaign_record()
    data, _ = bind({}, [], owner["values"], editable=False, end_only=True)
    assert [name for name in data if name.startswith("window-")] == ["window-end_date"]
    assert data["window-end_date"] == FACTORY["end_date"]
    moved = {"window": {"end_date": EARLIER_END}}
    data, _ = bind(moved, [], owner["values"], editable=False, end_only=True)
    assert data["window-end_date"] == EARLIER_END
    for window in ({"start_date": "2054-10-02"}, {"timezone": "Asia/Tokyo"}):
        with pytest.raises(StaleRecordError):
            bind({"window": window}, [], owner["values"], editable=False, end_only=True)


def test_a_weekday_is_refused_by_field_and_a_null_one_is_accepted():
    """The retired digests' weekday (#2102): null is no change; any other
    value is invalid, named at the schedule's weekday, as the form did."""
    owner = campaign_record()
    initial = saved(owner, date=SEND_DAY)
    data, _ = bind(
        {"schedules": [{"id": initial["id"], "weekday": None}]},
        [initial],
        owner["values"],
    )
    assert data["schedules-0-date"] == SEND_DAY
    added = {"kind": "reminder", "date": REMINDER_DAY, "time": "09:00:00"}
    document = {
        "schedules": [
            {"id": initial["id"], "weekday": 2},
            added | {"template_version": TEMPLATE, "weekday": 0},
        ]
    }
    with pytest.raises(admin_changes.InvalidChange) as refused:
        bind(document, [initial], owner["values"])
    message = admin_changes.NO_WEEKDAY
    assert refused.value.fields == [
        {
            "field": f"schedules.{initial['id']}.weekday",
            "code": "invalid",
            "message": message,
        },
        {"field": "schedules.new0.weekday", "code": "invalid", "message": message},
    ]
    assert [problem.logged for problem in refused.value.fields] == [
        "schedules-weekday",
        "schedules-weekday",
    ]


def test_an_unknown_schedule_id_is_named_in_the_refusal():
    """No saved schedule of this campaign: invalid, with that id as the field."""
    owner = campaign_record()
    with pytest.raises(admin_changes.InvalidChange) as refused:
        bind({"schedules": [{"id": SCHEDULE, "time": "10:00:00"}]}, [], owner["values"])
    assert refused.value.fields == [
        {
            "field": f"schedules.{SCHEDULE}",
            "code": "invalid",
            "message": "No saved schedule of this campaign has this id.",
        }
    ]


def test_field_problems_carry_the_closed_error_code():
    """A missing value is ``required``; any other problem is ``invalid``."""
    from django.forms.utils import ErrorList

    from parishkit.stewardship.accounts.schedule_forms import ScheduleWindow

    window = ScheduleWindow(
        {"window-timezone": ZONE, "window-start_date": "", "window-end_date": "x"},
        prefix="window",
        previous=FACTORY,
        editable=True,
    )
    assert not window.is_valid()
    between = ErrorList(["Only one Initial invitation is allowed."])
    schedules = SimpleNamespace(forms=[], non_form_errors=lambda: between)
    problems = admin_changes.field_errors(window, schedules, [])
    codes = {problem["field"]: problem["code"] for problem in problems}
    assert codes == {
        "window.start_date": "required",
        "window.end_date": "invalid",
        "schedules": "invalid",
    }
    assert all(problem["message"] for problem in problems)


@pytest.mark.parametrize(
    ("rule", "reason", "detail"),
    [
        (
            {"frequency": "weekly", "start": "2054-10-01", "end": "2054-10-31"},
            "weekdays",
            None,
        ),
        (
            {
                "frequency": "monthly",
                "start": "2054-10-01",
                "end": "2054-11-30",
                "monthly": {"day": 31},
            },
            "missing",
            ("months", ("2054-11",)),
        ),
        (
            {"frequency": "daily", "start": "2054-10-01", "end": "2054-11-30"},
            "count",
            ("count", 61),
        ),
    ],
)
def test_checked_rule_says_why_it_refuses(rule, reason, detail):
    """The command line's repeat check names each refusal's reason (#1808),
    which Edit scheduled email's Change the repeat words itself; the message
    stays the command line's, and it is still a ValueError."""
    with pytest.raises(admin_changes.RuleRefused) as refused:
        admin_changes.checked_rule(rule)
    assert isinstance(refused.value, ValueError)
    assert refused.value.reason == reason
    if detail is not None:
        assert getattr(refused.value, detail[0]) == detail[1]


def test_checked_rule_returns_the_canonical_rule_and_its_dates():
    """A rule the check accepts comes back canonical, with its dates."""
    rule = {
        "frequency": "weekly",
        "start": "2054-10-01",
        "end": "2054-10-14",
        "weekdays": [6, 2],
    }
    checked, dates = admin_changes.checked_rule(rule)
    assert checked == canonical_rule(rule)
    assert dates == ["2054-10-04", "2054-10-07", "2054-10-11", "2054-10-14"]
