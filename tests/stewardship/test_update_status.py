"""The portal's reader of the updater's status file (#3553; HT-R-031).

It trusts nothing about the file: each thing that can be wrong with it is an
answer, never an exception, and no text of the file's own gets out.
"""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.update_status import Available, InUse, Trouble, Updates

NOW = datetime(2054, 10, 2, 12, tzinfo=UTC)
CHECKED = datetime(2054, 10, 2, 3, tzinfo=UTC)
UPDATED = datetime(2054, 9, 20, 3, 4, 5, tzinfo=UTC)
BROKE = datetime(2054, 10, 1, 3, 5, 6, tzinfo=UTC)
LAST = {
    "time": "2054-09-20T03:04:05Z",
    "from": "stewardship-v1.60.0",
    "to": "stewardship-v1.61.0",
    "step": "cleanup",
    "outcome": "done",
    "message": "Updated.",
}
REPORT = {
    "format": 1,
    "product": "stewardship",
    "updater": {"release": "stewardship-v1.61.0", "sha256": "a" * 64},
    "running": "stewardship-v1.61.0",
    "held_for_person": False,
    "failed": None,
    "waiting": None,
    "last_check": {"time": "2054-10-02T03:00:00Z", "result": "none"},
    "last_update": LAST,
}
FAILED = {
    "release": "stewardship-v1.62.0",
    "time": "2054-10-01T03:05:06Z",
    "step": "start_background",
    "outcome": "rolled back",
}
FAILURE = Trouble("failed", BROKE, "1.62.0", "start background")
UNREADABLE = Updates("unreadable", trouble=Trouble("unreadable"))
MARKUP = "<script>alert(1)</script>"


@pytest.fixture
def answer(tmp_path, monkeypatch):
    """Write a report (bytes as they are, anything else as JSON) and read it,
    as a site that runs 1.61.0."""
    monkeypatch.setattr(update_status, "VERSION", "1.61.0")

    def read(content, now=NOW):
        path = tmp_path / "update-status.json"
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        path.write_bytes(content)
        return update_status.read(now, path)

    return read


def test_an_ordinary_report(answer):
    """The last check and the last update, in UTC, and nothing to do."""
    found = answer(REPORT)
    assert found == Updates("known", None, CHECKED, UPDATED, True, since=CHECKED)


def test_a_server_that_has_never_updated(answer):
    """The updater's first checks report no update at all."""
    first = {key: value for key, value in REPORT.items() if key != "last_update"}
    assert answer(first) == Updates("known", None, CHECKED, since=CHECKED)


STOPPED = Trouble("stopped", CHECKED)


@pytest.mark.parametrize(
    ("result", "alone", "marked"),
    [
        # Nothing to install, a busy site (tried again), an unknown word.
        *((word, None, FAILURE) for word in ("none", "done", "deferred", "new word")),
        # The mark stays for weeks, and must not hide that nothing installs.
        *((word, STOPPED, STOPPED) for word in ("refused", "abandoned", "interrupted")),
        ("failed", STOPPED, FAILURE),
    ],
)
def test_each_result_of_a_check(answer, result, alone, marked):
    """Its trouble, without and with a failed release's mark (HT-R-032)."""
    report = {**REPORT, "last_check": {**REPORT["last_check"], "result": result}}
    assert answer(report).trouble == alone
    assert answer({**report, "failed": FAILED}).trouble == marked


@pytest.mark.parametrize(
    ("release", "said"),
    [("1.60.0", False), ("1.61.0", False), ("1.61.1", True), ("1.100.0", True)],
)
def test_a_failure_is_settled_once_that_release_or_a_newer_one_runs(
    answer, release, said
):
    """The updater keeps its mark until that release itself runs (HT-R-032)."""
    failed = {**FAILED, "release": f"stewardship-v{release}"}
    found = answer({**REPORT, "failed": failed}).trouble
    assert found == (FAILURE._replace(version=release) if said else None)


# What ``--record-running`` leaves on a release a person went back from
# (*Proposed, #3835*).
WENT_BACK = {**FAILED, "step": "record-running", "outcome": "rolled back from"}
TO_IT = {**LAST, "to": "stewardship-v1.62.0"}
STOPPED_TO_IT = {**TO_IT, "outcome": "interrupted", "step": "backup"}


@pytest.mark.parametrize("last", [None, LAST, TO_IT, STOPPED_TO_IT])
def test_a_release_a_person_went_back_from_is_no_trouble(answer, last):
    """Whatever the last update was: the mark alone says it (#3835)."""
    found = answer({**REPORT, "failed": WENT_BACK, "last_update": last})
    assert (found.trouble, found.troubles) == (None, ())
    assert found.rolled_back == update_status.RolledBack(BROKE, "1.62.0")
    # Another trouble is still told.
    held = {**REPORT, "failed": WENT_BACK, "held_for_person": True}
    assert answer(held).trouble == Trouble("held")


@pytest.mark.parametrize(
    "outcome",
    ["rolled back", "left for a person", "failed, then rolled back from", 7, None],
)
def test_any_other_mark_is_a_failure(answer, outcome):
    found = answer({**REPORT, "failed": {**FAILED, "outcome": outcome}})
    assert (found.trouble, found.rolled_back) == (FAILURE, None)


@pytest.mark.parametrize("release", ["1.60.0", "1.61.0"])
def test_a_rollback_is_settled_once_that_release_or_a_newer_one_runs(answer, release):
    mark = {**WENT_BACK, "release": f"stewardship-v{release}"}
    found = answer({**REPORT, "failed": mark})
    assert (found.trouble, found.rolled_back) == (None, None)


@pytest.mark.parametrize("outcome", ["failed", "interrupted", "abandoned", None])
def test_an_update_held_for_a_person(answer, outcome):
    """It comes first, and names no release: the last update may be an earlier
    one, as after a run killed outright. Only a "done" update was installed."""
    last = {**LAST, "outcome": outcome}
    held = {**REPORT, "held_for_person": True, "failed": FAILED, "last_update": last}
    for now in (NOW, NOW + timedelta(days=30)):
        found = answer(held, now)
        assert (found.trouble, found.done) == (Trouble("held"), False)


def test_an_old_report(answer):
    """No check for more than three days: nothing is installed, whatever the
    last one said."""
    later = CHECKED + timedelta(days=3)
    assert answer(REPORT, later).trouble is None
    later += timedelta(seconds=1)
    refused = {**REPORT, "last_check": {**REPORT["last_check"], "result": "refused"}}
    for report in (REPORT, refused, {**REPORT, "failed": FAILED}):
        assert answer(report, later).trouble == Trouble("stale", CHECKED)


def test_every_trouble_that_holds(answer):
    """Home says the first; the alerts must see the failure behind it."""
    refused = {**REPORT["last_check"], "result": "refused"}
    report = {**REPORT, "failed": FAILED, "last_check": refused}
    stale = Trouble("stale", CHECKED)
    later = CHECKED + timedelta(days=4)
    assert answer(REPORT).troubles == ()
    assert answer(report).troubles == (STOPPED, FAILURE)
    found = answer({**report, "held_for_person": True}, later)
    assert found.troubles == (Trouble("held"), stale, STOPPED, FAILURE)
    assert found.trouble == found.troubles[0]
    stuck = {**report, "put_off": {"nights": 3}, "busy_unanswered": UNANSWERED}
    # No answer first (review B P3-1): it is what holds now, while the
    # count of nights may be days old.
    assert answer(stuck).troubles == (STOPPED, NO_ANSWER, PUT_OFF, FAILURE)


# A stuck update (*Proposed, #3628*): the updater's count of nights put off
# because the site was busy, and since when its busy check gave no answer.
PUT_OFF = Trouble("put_off")
SINCE = datetime(2054, 10, 1, 7, tzinfo=UTC)
UNANSWERED = {"since": "2054-10-01T07:00:00Z", "last": "2054-10-02T03:00:00Z"}
NO_ANSWER = Trouble("unanswered", SINCE)


@pytest.mark.parametrize(
    ("put_off", "trouble"),
    [
        # Two nights alert nobody: the third may still go in.
        ({"nights": 2, "night": "2054-10-02", "busy": True}, None),
        ({"nights": 3, "night": "2054-10-03", "busy": False}, PUT_OFF),
        ({"nights": 40}, PUT_OFF),
        # An update, or a night with nothing to install, starts again.
        ({"nights": 0, "night": "2054-10-02", "busy": False}, None),
        # An updater before #3628 writes none.
        (None, None),
    ],
)
def test_three_nights_put_off_because_the_site_was_busy(answer, put_off, trouble):
    report = REPORT if put_off is None else {**REPORT, "put_off": put_off}
    assert answer(report).trouble == trouble


@pytest.mark.parametrize(
    ("last", "trouble"),
    [
        # The same night, or the next night's earliest try under 20 hours on.
        ("2054-10-01T09:45:00Z", None),
        ("2054-10-02T02:59:59Z", None),
        # The next night's (a day later; a window of three hours and a
        # clock change can bring it that much sooner).
        ("2054-10-02T03:00:00Z", NO_ANSWER),
        ("2054-10-02T07:00:00Z", NO_ANSWER),
    ],
)
def test_a_busy_check_with_no_answer_for_a_day(answer, last, trouble):
    unanswered = {"since": "2054-10-01T07:00:00Z", "last": last}
    assert answer({**REPORT, "busy_unanswered": unanswered}).trouble == trouble


def test_a_busy_check_that_answers_again_clears_it(answer):
    """The updater writes null once a check answers, and none before #3628."""
    for report in ({**REPORT, "busy_unanswered": None}, REPORT):
        assert answer(report).troubles == ()


@pytest.mark.parametrize(
    "fields",
    [
        {"put_off": {"nights": "3"}},
        {"put_off": {"nights": True}},
        {"put_off": {"nights": -1}},
        {"put_off": {}},
        {"put_off": 3},
        # Of the wrong type, though not true (review B P3-7).
        {"put_off": 0},
        {"put_off": False},
        {"put_off": []},
        {"busy_unanswered": ""},
        {"busy_unanswered": 0},
        {"busy_unanswered": {"since": "2054-10-01T07:00:00Z"}},
        {"busy_unanswered": {"since": 5, "last": "2054-10-02T03:00:00Z"}},
        {"busy_unanswered": "2054-10-01T07:00:00Z"},
        # A time still to come, as for any other (review A P3-5).
        {"busy_unanswered": {**UNANSWERED, "last": "2054-10-03T03:00:00Z"}},
    ],
)
def test_a_stuck_update_in_no_form_makes_the_report_unusable(answer, fields):
    """As any other field of the wrong type: nothing of it is shown."""
    assert answer({**REPORT, **fields}) == UNREADABLE


def test_a_check_in_the_future(answer):
    """A few minutes are a clock set right. More is no time of a check, which
    would otherwise hide for years that the checks have stopped."""
    ahead = CHECKED - update_status.AHEAD
    assert answer(REPORT, ahead).trouble is None
    assert answer(REPORT, ahead - timedelta(seconds=1)) == UNREADABLE


def stamp(moment):
    """A time as the updater writes it."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


SUCCEEDED = datetime(2054, 9, 28, 3, tzinfo=UTC)
WORKED = stamp(SUCCEEDED)
FIRST = datetime(2054, 9, 25, 3, 1, 2, tzinfo=UTC)
# Far beyond any time these tests read the file at.
LATER = "2055-01-01T00:00:00Z"


@pytest.mark.parametrize(
    ("fields", "since"),
    [
        # An updater from before #3574 writes neither field.
        ({}, None),
        (
            {
                "last_successful_check": {"time": WORKED, "turn": "2054-09-28"},
                "first_written": stamp(FIRST),
            },
            SUCCEEDED,
        ),
        # The turn means nothing here, whatever it holds (null for --now).
        ({"last_successful_check": {"time": WORKED, "turn": None}}, SUCCEEDED),
        ({"last_successful_check": {"time": WORKED, "turn": [1]}}, SUCCEEDED),
        ({"last_successful_check": {"time": WORKED}}, SUCCEEDED),
        # No check has succeeded: from when the file was first written ...
        ({"last_successful_check": None, "first_written": stamp(FIRST)}, FIRST),
        # ... or, when that cannot be used, from the last check.
        ({"last_successful_check": None}, None),
        ({"last_successful_check": None, "first_written": None}, None),
        ({"last_successful_check": None, "first_written": "2054-09-25"}, None),
        ({"last_successful_check": None, "first_written": FIRST.timestamp()}, None),
        ({"last_successful_check": None, "first_written": LATER}, None),
    ],
    ids=str,
)
def test_stale_counts_from_the_last_successful_check(answer, fields, since):
    """A timer's updater writes the last check every run, so that alone would
    never grow old: three days are counted from the last check that worked
    (``since``; None here means the last check's own time). Only that time is
    one Home may call a check that worked."""
    report = {**REPORT, **fields}
    if since is None:
        since = CHECKED
    else:
        # The last check is a quarter of an hour old, whatever happens.
        late = since + update_status.STALE - timedelta(minutes=15)
        report["last_check"] = {"time": stamp(late), "result": "none"}
    edge = since + update_status.STALE
    found = answer(report, edge)
    assert (found.since, found.trouble) == (since, None)
    found = answer(report, edge + timedelta(seconds=1))
    stale = Trouble("stale", since, worked=since == SUCCEEDED)
    assert (found.since, found.trouble) == (since, stale)


def test_a_successful_check_in_the_future(answer):
    """Refused as the last check is: it would hide that checks stopped."""

    def report(moment):
        succeeded = {"time": stamp(moment), "turn": None}
        return {**REPORT, "last_successful_check": succeeded}

    ahead = CHECKED + update_status.AHEAD
    assert answer(report(ahead), CHECKED).since == ahead
    assert answer(report(ahead + timedelta(seconds=1)), CHECKED) == UNREADABLE


def test_no_file_means_updates_are_not_set_up(tmp_path):
    """Neither the file, nor the directory, nor a directory at all."""
    (tmp_path / "file").write_text("x")
    for path in ("update-status.json", "status/update-status.json", "file/x"):
        assert update_status.read(NOW, tmp_path / path) == Updates("missing")


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"\xff\xfe\x00",
        b"[" * 60000,
        b"9" * 6000,
        b'{"format": 1',
        b" " * update_status.LIMIT + json.dumps(REPORT).encode(),
        [],
        {},
        {**REPORT, "format": True},
        {**REPORT, "format": 0},
        {**REPORT, "last_check": None},
        {**REPORT, "last_check": {"time": CHECKED.timestamp(), "result": "none"}},
        {**REPORT, "last_check": {"time": "2054-10-02", "result": "none"}},
        {**REPORT, "last_check": {"time": "2054-13-02T03:00:00Z", "result": "none"}},
        {**REPORT, "last_check": {"time": "2054-10-02T03:00:00Z", "result": []}},
        {**REPORT, "last_update": "done"},
        {**REPORT, "last_update": {"outcome": "done"}},
        {**REPORT, "held_for_person": None},
        {**REPORT, "failed": "yes"},
        {**REPORT, "failed": {"release": "stewardship-v1.62.0"}},
        {**REPORT, "last_successful_check": "2054-10-02T03:00:00Z"},
        {**REPORT, "last_successful_check": {}},
        {**REPORT, "last_successful_check": {"time": CHECKED.timestamp()}},
        {**REPORT, "last_successful_check": {"time": "2054-10-02", "turn": None}},
    ],
    ids=lambda content: str(content)[:40],
)
def test_a_file_that_cannot_be_understood(answer, content):
    """Anything but the form this release knows is unreadable, never an error."""
    assert answer(content) == UNREADABLE


def test_a_file_that_is_not_a_plain_readable_file(tmp_path):
    """A link is not followed, a pipe is not waited for, and a directory or
    a file it may not read is no more than unreadable."""
    path = tmp_path / "update-status.json"
    real = tmp_path / "real.json"
    real.write_text(json.dumps(REPORT))
    path.symlink_to(real)
    assert update_status.read(NOW, path) == UNREADABLE
    path.unlink()
    path.mkdir()
    assert update_status.read(NOW, path) == UNREADABLE
    path.rmdir()
    os.mkfifo(path)
    assert update_status.read(NOW, path) == UNREADABLE


def test_a_refused_read_is_unreadable(monkeypatch, tmp_path):
    """The directory's owner or mode may not let the portal in."""

    def refused(*_):
        raise PermissionError("no")

    monkeypatch.setattr(update_status.os, "open", refused)
    assert update_status.read(NOW, tmp_path) == UNREADABLE


@pytest.mark.parametrize(
    ("updater", "version"),
    [
        ({"release": "stewardship-v2.0.0"}, "2.0.0"),
        ({"release": MARKUP}, None),
        ({"release": 2}, None),
        ({}, None),
        ("stewardship-v2.0.0", None),
        (None, None),
    ],
)
def test_a_newer_form_names_its_updaters_release(answer, updater, version):
    """Nothing else of a form this release does not know is read (HT-R-031)."""
    found = answer({"format": 2, "updater": updater, "last_check": MARKUP})
    assert found == Updates("newer", version)


def test_no_text_of_the_files_own_gets_out(answer):
    """A release is a version number and a step a plain word, or nothing;
    an unknown field is passed over."""
    failed = {**FAILED, "release": MARKUP, "step": MARKUP}
    last = {**LAST, "to": MARKUP, "message": MARKUP}
    report = {**REPORT, "failed": failed, "last_update": last, "added": MARKUP}
    found = answer(report)
    assert found.trouble == Trouble("failed", BROKE)
    assert MARKUP not in repr(found)
    for name in ("stewardship-v1.2.3\n", "stewardship-v1.2", "sync-v1.2.3", "1.2.3"):
        failed = {**FAILED, "release": name}
        assert answer({**REPORT, "failed": failed}).trouble.version is None


def checked_every(every, since=None):
    """``REPORT``, its last check that worked at ``SUCCEEDED``, by an updater
    whose policy checks this often (*Proposed, #3641*)."""
    worked = {"time": WORKED, "turn": None}
    checks = {"every": every, "since": since}
    last = {"time": WORKED, "result": "none"}
    report = {**REPORT, "last_check": last, "last_successful_check": worked}
    return {**report, "checks": checks}


DAILY, WEEKLY = timedelta(days=3), timedelta(days=10)


@pytest.mark.parametrize(
    ("every", "limit"),
    [("day", DAILY), *((day, WEEKLY) for day in sorted(update_status.WEEKDAYS))],
)
def test_the_limit_follows_how_often_the_policy_checks(answer, every, limit):
    report, edge = checked_every(every), SUCCEEDED + limit
    found = answer(report, edge)
    assert (found.allowed, found.trouble) == (limit, None)
    found = answer(report, edge + timedelta(seconds=1))
    assert found.trouble == Trouble("stale", SUCCEEDED, worked=True)


def test_with_checks_off_none_is_too_long_ago(answer):
    found = answer(checked_every(None), SUCCEEDED + timedelta(days=900))
    assert (found.allowed, found.trouble) == (None, None)
    # Another trouble is still told.
    held = {**checked_every(None), "held_for_person": True}
    assert answer(held).trouble == Trouble("held")


@pytest.mark.parametrize(
    "checks",
    [
        *(None, [], "day", 7, {}, {"since": WORKED}),
        *({"every": every} for every in ("month", "Sunday", "", 7, False, ["day"], {})),
        {"every": None, "since": 5},
        {"every": None, "since": "2054-09-28"},
        {"every": None, "since": LATER},
        {"every": "sunday", "since": LATER},
        {"every": "day", "since": LATER},
        {"every": MARKUP, "since": WORKED},
    ],
    ids=str,
)
def test_how_often_in_no_form_keeps_three_days(answer, checks):
    """The report still counts, and nothing in the field hides that the
    checks stopped. Nor does a missing one, an older updater's."""
    report = {**checked_every("day"), "checks": checks}
    older = {name: value for name, value in report.items() if name != "checks"}
    for given in (report, older):
        edge = SUCCEEDED + DAILY
        assert answer(given, edge).trouble is None
        found = answer(given, edge + timedelta(seconds=1))
        assert found.trouble == Trouble("stale", SUCCEEDED, worked=True)
        assert found.allowed == DAILY


@pytest.mark.parametrize(("every", "limit"), [("day", DAILY), ("sunday", WEEKLY)])
def test_a_changed_policy_starts_the_count_again(answer, every, limit):
    """Checks turned on again, or weekly ones made daily: the last check is
    old by the policy before. No check is known to have worked since."""
    changed = SUCCEEDED + timedelta(days=60)
    report = checked_every(every, stamp(changed))
    found = answer(report, changed + limit)
    assert (found.since, found.trouble) == (changed, None)
    found = answer(report, changed + limit + timedelta(seconds=1))
    assert found.trouble == Trouble("stale", changed)


def test_a_change_before_the_last_check_that_worked_counts_for_nothing(answer):
    found = answer(checked_every("day", stamp(FIRST)), SUCCEEDED + DAILY)
    assert (found.since, found.trouble) == (SUCCEEDED, None)


SETTINGS = {
    "format": 1,
    "check": True,
    "install": True,
    "cadence": "weekly",
    "weekday": "sunday",
    "deferral_days": 2,
    "window": {"start": "02:00", "end": "05:00", "time_zone": "America/New_York"},
    "campaign_hold": False,
}
POLICY = {
    "source": "file",
    "said": MARKUP,
    "settings": SETTINGS,
    "read_at": "2054-10-02T03:00:00Z",
    "next": {"opens": "2054-10-04T06:00:00Z", "closes": "2054-10-04T09:00:00Z"},
}
IN_USE = InUse(
    "file",
    update_policy.settings_of(SETTINGS),
    CHECKED,
    datetime(2054, 10, 4, 6, tzinfo=UTC),
    datetime(2054, 10, 4, 9, tzinfo=UTC),
)


def test_the_settings_the_updater_goes_by(answer):
    """What its last run used, and when an update may next start (#3214)."""
    found = answer({**REPORT, "policy": POLICY})
    assert found == answer(REPORT)._replace(in_use=IN_USE)
    assert MARKUP not in repr(found)
    none = IN_USE._replace(opens=None, closes=None)
    assert answer({**REPORT, "policy": {**POLICY, "next": None}}).in_use == none
    # A window that is past says nothing of the next one.
    after = answer({**REPORT, "policy": POLICY}, now=IN_USE.closes)
    assert after.in_use == none
    # Only the default is said to be barred: a file or a copy may be on hold. One
    # that leaves the window out, as a run cut short may, tells nothing.
    default = {**POLICY, "source": "default"}
    barred = {**default, "next": None}
    left_out = {name: value for name, value in default.items() if name != "next"}
    for policy, expected in ((default, False), (barred, True)):
        assert answer({**REPORT, "policy": policy}).in_use.barred == expected
    assert answer({**REPORT, "policy": left_out}).in_use is None
    kept = answer({**REPORT, "policy": {**left_out, "source": "last good copy"}})
    assert kept.in_use.source == "last good copy" and not kept.in_use.barred
    past = answer({**REPORT, "policy": default}, now=IN_USE.closes)
    assert past.in_use.opens is None and not past.in_use.barred
    copy = {**POLICY, "source": "last good copy", "later": 1}
    assert answer({**REPORT, "policy": copy}).in_use.source == "last good copy"


@pytest.mark.parametrize(
    "policy",
    [
        *(None, [], "file", {}, {"source": "file", "said": None}),
        *({**POLICY, "source": value} for value in (None, [], MARKUP)),
        *({**POLICY, "settings": value} for value in (None, [], MARKUP, {})),
        {**POLICY, "settings": {**SETTINGS, "format": 2}},
        {**POLICY, "settings": {**SETTINGS, "cadence": MARKUP}},
        *({**POLICY, "read_at": value} for value in (None, 1, "2055-01-01T00:00:00Z")),
        *({**POLICY, "next": value} for value in ([], {}, {"opens": 1, "closes": 2})),
        {**POLICY, "next": {name: "2054-10-04T06:00:00Z" for name in POLICY["next"]}},
    ],
)
def test_settings_in_no_form_are_not_known_and_change_nothing_else(answer, policy):
    """The alerts must go on whatever this one field holds."""
    assert answer({**REPORT, "policy": policy}) == answer(REPORT)


WAITS = {
    "release": "stewardship-v1.62.0",
    "found": "2054-10-01T03:05:06Z",
    "not_before": None,
}
YOUNG = WAITS | {"not_before": "2054-10-03T12:00:00Z"}


def test_the_release_that_waits(answer):
    """The one the updater found and has not installed (#3214, P-21)."""
    found = answer({**REPORT, "available": WAITS | {"later": MARKUP}})
    assert found == answer(REPORT)._replace(available=Available("1.62.0", BROKE))
    ready = datetime(2054, 10, 3, 12, tzinfo=UTC)
    young = Available("1.62.0", BROKE, ready)
    assert answer({**REPORT, "available": YOUNG}).available == young
    # Old enough now, but no run has verified it yet.
    assert answer({**REPORT, "available": YOUNG}, now=ready).available is None


@pytest.mark.parametrize(
    "value",
    [
        *(None, [], MARKUP, 5, True, {}),
        *({name: WAITS[name] for name in WAITS if name != left} for left in WAITS),
        *(
            WAITS | {"release": name}
            for name in (
                *(None, 5, [], "", MARKUP, "1.62.0", "sync-v1.62.0"),
                *("stewardship-v1.62", "stewardship-v1.62.0\n", "stewardship-v01.62.0"),
                *("stewardship-v1.62.0-rc1", f"stewardship-v1.{'9' * 300}.0"),
                "stewardship-v1.\u0666\u0662.0",
            )
        ),
        # No time, or one still to come, as a clock since put back leaves it.
        *(
            WAITS | {"found": time}
            for time in (None, 5, MARKUP, "2054-10-02", "2054-10-02T12:11:00Z")
        ),
        *(WAITS | {"not_before": time} for time in (5, "", MARKUP, "2054-10-03")),
        # Further ahead than any setting puts it.
        WAITS | {"not_before": "2054-11-01T12:11:00Z"},
        # What runs, or older: an update killed before it wrote the file.
        *(WAITS | {"release": f"stewardship-v1.{v}"} for v in ("61.0", "60.9", "9.0")),
    ],
    ids=lambda value: repr(value)[:60],
)
def test_one_in_no_form_or_that_runs_is_none_and_changes_nothing_else(answer, value):
    """No alert depends on it, so the rest of the report stands."""
    assert answer({**REPORT, "available": value}) == answer(REPORT)


@pytest.mark.parametrize("mark", [FAILED, WENT_BACK], ids=["failed", "went back"])
def test_one_marked_on_this_server_does_not_wait(answer, mark):
    """HT-R-032: the mark's own line tells of it. A newer one waits."""
    report = {**REPORT, "failed": mark}
    assert answer({**report, "available": WAITS}) == answer(report)
    newer = WAITS | {"release": "stewardship-v1.62.1"}
    assert answer({**report, "available": newer}).available.version == "1.62.1"
    unnamed = {**REPORT, "failed": {**mark, "release": MARKUP}}
    assert answer({**unnamed, "available": newer}).available is None
