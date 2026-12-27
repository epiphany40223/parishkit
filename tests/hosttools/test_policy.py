"""The update policy's file and its timing, on the fake host (tier L,
#3574): HT-R-029, P-4, P-6, P-9, P-17 and P-21. Every moment is given,
so no test reads a clock."""

import datetime
import errno
import itertools
import json
import zoneinfo

import pytest

from parishkit.hosttools import policy

from .fakeproduct import FILES, installed

OWNER = 990
PLACE = policy.place("example", owners=(0, OWNER), campaigns=True)
DIRECTORY = PLACE.path.parent
NEW_YORK, SYDNEY = "America/New_York", "Australia/Sydney"
WINDOW = {"start": "02:00", "end": "05:00", "time_zone": NEW_YORK}
FIELDS = {
    "format": 1,
    "check": True,
    "install": True,
    "cadence": "daily",
    "window": WINDOW,
    "deferral_days": 2,
    "campaign_hold": False,
}


# A field's value that is JSON's null, which ``content`` writes as such.
NULL = object()


def content(**changes):
    """The policy file's bytes, ``FIELDS`` with ``changes``; a window's
    own fields are changed by their names, None leaves one out, and
    ``NULL`` is written as null."""
    window = {name: changes.pop(name, WINDOW[name]) for name in WINDOW}
    fields = {**FIELDS, "window": window, **changes}
    fields = {
        name: None if value is NULL else value
        for name, value in fields.items()
        if value is not None
    }
    return json.dumps(fields).encode() + b"\n"


def host(data=None, copy=None, mode=0o644, uid=OWNER, directory=(0o755, OWNER)):
    """A fake host with the policy directory, the file if ``data`` is
    given, and the last good copy if ``copy`` is."""
    machine = installed()
    machine.plant_dir(DIRECTORY.parent)
    machine.plant_dir(DIRECTORY, mode=directory[0], uid=directory[1])
    if data is not None:
        machine.plant(PLACE.path, data, mode=mode, uid=uid)
    if copy is not None:
        machine.plant(FILES.policy, copy)
    return machine


def read(machine, where=PLACE, host_zone=None):
    """The policy in force on ``machine``; reading it writes nothing."""
    before = machine.snapshot()
    found = policy.read(machine.durable(), where, FILES, host_zone)
    assert machine.snapshot() == before
    return found


def loaded(**changes):
    """The policy in force from a file of ``content(**changes)``."""
    found = read(host(content(**changes)))
    assert found.source == policy.FILE, found.said
    return found


def at(text):
    """The seconds since the epoch of an ISO time with its offset."""
    return datetime.datetime.fromisoformat(text).timestamp()


def utc(text):
    """An ISO time without an offset, as UTC."""
    return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.UTC)


def decide(found, text, **given):
    """``policy.decide`` at an ISO time, by a synchronized clock."""
    return policy.decide(found, at(text), **{"synchronized": True, **given})


# The form (HT-R-029, P-9).


def test_a_good_file_is_the_policy_in_force():
    found = loaded(cadence="weekly", weekday="sunday", deferral_days=0)
    assert (found.said, found.damaged, found.barred) == (None, False, None)
    chosen = found.policy
    assert (chosen.check, chosen.install, chosen.campaign_hold) == (True, True, False)
    assert (chosen.cadence, chosen.weekday, chosen.deferral_days) == ("weekly", 6, 0)
    assert (chosen.start, chosen.end) == (datetime.time(2), datetime.time(5))
    assert chosen.zone.key == chosen.time_zone == NEW_YORK


def test_the_file_is_in_the_products_configuration_directory():
    path = "/etc/parishkit-example/policy/update-policy.json"
    assert str(PLACE.path) == path
    assert policy.place("example") == policy.Place(PLACE.path, (0,), False)
    assert FILES.policy in FILES.written


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b"", "it is empty"),
        (content()[:-9], "it is not whole JSON"),
        (b"[]\n", "it is not a JSON object"),
        (b'{"format": 1, "format": 1}\n', "a field appears more than once"),
        (content(format=2), "format is not 1"),
        (content(format=True), "format is not 1"),
        (content(format=None), "format is not 1"),
        (content(check="yes"), "check is not true or false"),
        (content(install=None), "install is not true or false"),
        (content(campaign_hold=1), "campaign_hold is not true or false"),
        (content(campaign_hold=None), "campaign_hold is not true or false"),
        (content(cadence="never"), "cadence is not one of hourly, daily, weekly"),
        (content(cadence=None), "cadence is not one of"),
        (content(cadence=["daily"]), "cadence is not one of"),
        (content(cadence="weekly"), "weekday is not one of monday, "),
        (content(cadence="weekly", weekday=NULL), "weekday is not one of"),
        (content(weekday="Sunday"), "weekday is not one of"),
        (content(weekday=6), "weekday is not one of"),
        (content(deferral_days=-1), "deferral_days is not a whole number from 0 to 30"),
        (content(deferral_days=31), "deferral_days is not"),
        (content(deferral_days=2.0), "deferral_days is not"),
        (content(deferral_days=True), "deferral_days is not"),
        (content(deferral_days=None), "deferral_days is not"),
        (content(window=[]), "window is not a JSON object"),
        (content(start="2:00"), "window's start is not a time from 00:00 to 23:59"),
        (content(start=2), "window's start is not a time"),
        (content(end="24:00"), "window's end is not a time"),
        (content(end="05:60"), "window's end is not a time"),
        (content(end="0\u0665:00"), "window's end is not a time"),
        (content(end="02:59"), "window is shorter than 60 minutes"),
        (content(start="23:30", end="00:29"), "window is shorter than 60 minutes"),
        (content(time_zone="America/Nowhere"), "America/Nowhere names no time zone"),
        (content(time_zone="America"), "time_zone America names no time zone"),
        (content(time_zone="../../etc/passwd"), "names no time zone"),
        (content(time_zone="\ud800"), "names no time zone"),
        (content(time_zone=None), "names no time zone"),
        (content(time_zone=""), "names no time zone"),
        (content(time_zone="a/" * 1000 + "b"), "names no time zone"),
        (content(time_zone="a/" * 50 + "b"), "names no time zone"),
        (content(filler="x" * policy.LIMIT), "it holds more than 4096 bytes"),
    ],
)
def test_a_file_of_another_form_is_damaged_and_installs_nothing(data, why):
    found = read(host(data))
    assert (found.source, found.damaged) == (policy.DEFAULT, True)
    assert f"{PLACE.path} cannot be used: " in found.said
    assert why in found.said
    assert found.barred == found.said
    assert found.said.endswith("nothing is installed until the file is put right")


def test_the_limits_themselves_are_accepted():
    assert loaded(deferral_days=30, start="23:30", end="00:30").policy
    size = len(content(filler=""))
    data = content(filler="x" * (policy.LIMIT - size))
    assert len(data) == policy.LIMIT
    assert read(host(data)).source == policy.FILE


def test_a_field_not_known_is_passed_over_and_said():
    found = loaded(campaign_hodl=True, added="later")
    assert not found.policy.campaign_hold
    assert found.said == (
        f"{PLACE.path} has fields not known here, passed over: added, campaign_hodl"
    )


def test_many_fields_not_known_are_counted_not_all_named():
    five = {f"a{number}": 1 for number in range(5)}
    assert loaded(**five).said.endswith("passed over: a0, a1, a2, a3, a4")
    found = loaded(**five, **{f"b{number}": 1 for number in range(300)})
    assert found.said.endswith("passed over: a0, a1, a2, a3, a4 and 300 more")


@pytest.mark.parametrize("copy", [None, content(deferral_days=9)])
def test_a_time_zone_of_many_parts_is_a_damaged_file(copy):
    # ``zoneinfo`` raises RecursionError for it, no ValueError.
    found = read(host(content(time_zone="a/" * 300 + "b"), copy))
    assert found.damaged and "names no time zone of this server" in found.said
    assert found.source == (policy.COPY if copy else policy.DEFAULT)
    assert (found.barred is None) is (copy is not None)


@pytest.mark.parametrize("part", ["_window_problem", "_policy", "_known", "_unknown"])
@pytest.mark.parametrize("error", [RecursionError, KeyError, MemoryError])
def test_an_error_nobody_foresaw_is_a_damaged_file_too(monkeypatch, part, error):
    real = getattr(policy, part)

    def fail(given, *rest):
        """The real part, but for what the file under test holds."""
        if "02:22" in str(given):
            raise error("anything")
        return real(given, *rest)

    monkeypatch.setattr(policy, part, fail)
    data = content(start="02:22")
    found = read(host(data, content(deferral_days=9)))
    assert (found.source, found.policy.deferral_days) == (policy.COPY, 9)
    assert f"cannot be used: its settings cannot be read ({error.__name__})" in (
        found.said
    )
    # The copy is read by the same check.
    found = read(host(data, data))
    assert (found.source, found.damaged) == (policy.DEFAULT, True)
    assert found.barred == found.said


def test_a_field_not_known_in_the_window_is_named_with_it():
    window = {**WINDOW, "tz": "Europe/Paris", "strat": "01:00"}
    found = loaded(added=1, window=window)
    assert found.said.endswith("passed over: added, window.strat, window.tz")
    assert found.policy.time_zone == NEW_YORK


@pytest.mark.parametrize("weekday", [None, NULL, "sunday"])
@pytest.mark.parametrize("cadence", ["daily", "hourly"])
def test_a_weekday_with_another_cadence_may_be_left_out_or_null(cadence, weekday):
    found = loaded(cadence=cadence, weekday=weekday)
    assert found.said is None
    assert found.policy.weekday == (6 if weekday == "sunday" else None)


def test_a_product_with_no_campaigns_has_no_hold():
    where = policy.Place(PLACE.path, PLACE.owners)
    found = read(host(content(campaign_hold=None)), where)
    assert (found.said, found.policy.campaign_hold) == (None, False)
    found = read(host(content(campaign_hold=True)), where)
    assert "passed over: campaign_hold" in found.said
    assert found.barred is None


# Where it is read from (R-OTH-11), and what stands in for it.


@pytest.mark.parametrize(
    ("given", "why"),
    [
        ({"uid": 1000}, "it belongs to user 1000, not root or user 990"),
        ({"mode": 0o664}, "it is writable by others than its owner (mode 0664)"),
        ({"mode": 0o646}, "it is writable by others than its owner (mode 0646)"),
        (
            {"directory": (0o755, 1000)},
            f"its directory {DIRECTORY} belongs to user 1000, not root or user 990",
        ),
        (
            {"directory": (0o775, OWNER)},
            f"its directory {DIRECTORY} is writable by others than its owner",
        ),
    ],
)
def test_a_file_others_may_change_is_damaged(given, why):
    found = read(host(content(), **given))
    assert found.damaged and why in found.said


def test_a_file_only_root_may_own_names_root_alone():
    where = policy.Place(PLACE.path, (0,), True)
    found = read(host(content(), uid=0, directory=(0o755, OWNER)), where)
    assert f"its directory {DIRECTORY} belongs to user 990, not root;" in found.said


@pytest.mark.parametrize("directory", [0, OWNER])
@pytest.mark.parametrize("uid", [0, OWNER])
def test_the_file_and_its_directory_may_each_have_either_owner(uid, directory):
    # #3214: a file root wrote stays valid in the directory given to the
    # portal, and the portal's in one a person made as root.
    found = read(host(content(), uid=uid, directory=(0o755, directory)))
    assert (found.source, found.said) == (policy.FILE, None)


@pytest.mark.parametrize("owner", [0, OWNER])
@pytest.mark.parametrize(
    ("given", "why"),
    [
        ({"uid": OWNER + 1}, "it belongs to user 991, not root or user 990"),
        ({"uid": 1}, "it belongs to user 1, not root or user 990"),
        ({"directory": (0o755, OWNER + 1)}, "belongs to user 991, not root or"),
        ({"mode": 0o664}, "it is writable by others than its owner (mode 0664)"),
        ({"mode": 0o646}, "it is writable by others than its owner (mode 0646)"),
        ({"directory": 0o775}, "is writable by others than its owner (mode 0775)"),
        ({"directory": 0o1757}, "is writable by others than its owner (mode 1757)"),
    ],
)
def test_each_owner_is_held_to_the_same_checks(owner, given, why):
    where = given.get("directory", 0o755)
    where = where if isinstance(where, tuple) else (where, owner)
    found = read(host(content(), **{"uid": owner, **given, "directory": where}))
    assert found.damaged and why in found.said
    assert found.source == policy.DEFAULT and found.barred


@pytest.mark.parametrize("owner", [0, OWNER])
def test_a_link_another_name_or_no_plain_file_is_damaged(owner):
    given = {"uid": owner, "directory": (0o755, owner)}
    machine = host(**given)
    machine.plant(DIRECTORY / "other", content(), uid=owner)
    machine.plant_link(PLACE.path, DIRECTORY / "other")
    assert "it is a link, which is never followed" in read(machine).said
    machine = host(content(), **given)
    machine.fs_link(PLACE.path, DIRECTORY / "other")
    assert "it has another name too" in read(machine).said
    machine = host(**given)
    machine.plant_fifo(PLACE.path, uid=owner)
    assert "it is not a regular file" in read(machine).said


@pytest.mark.parametrize("owner", [0, OWNER])
@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b" " * 10_000_000, "it holds more than 4096 bytes"),
        (content()[:40], "it is not whole JSON"),
        (b"", "it is empty"),
    ],
    ids=["huge", "cut short", "empty"],
)
def test_a_huge_or_cut_short_file_of_either_owner_is_damaged(owner, data, why):
    machine = host(data, uid=owner, directory=(0o755, owner))
    store, asked = machine.durable(), []
    read_open = store.read_open
    store.read_open = lambda fd, size: (asked.append(size), read_open(fd, size))[1]
    found = policy.read(store, PLACE, FILES)
    assert found.damaged and why in found.said
    # Never more than one byte past the limit, however large the file is.
    assert max(asked) <= policy.LIMIT + 1


@pytest.mark.parametrize("owner", [0, OWNER])
@pytest.mark.parametrize("swapped", ["file", "directory"])
def test_a_name_swapped_once_checked_changes_nothing(owner, swapped):
    # What was opened and checked is what is read, never its name again.
    machine = host(content(deferral_days=9), uid=owner, directory=(0o755, owner))
    store = machine.durable()
    fstat, looks = store.fstat, []

    def swap(fd):
        """Put another file or directory at the name just checked."""
        found = fstat(fd)
        looks.append(fd)
        if len(looks) == (1 if swapped == "directory" else 2):
            old = PLACE.path if swapped == "file" else DIRECTORY
            machine.fs_rename(old, old.parent / "aside")
            machine.plant_dir(DIRECTORY, mode=0o777, uid=1000)
            machine.plant(PLACE.path, content(check=False), mode=0o666, uid=1000)
        return found

    store.fstat = swap
    found = policy.read(store, PLACE, FILES)
    assert len(looks) == 2
    assert (found.source, found.policy.deferral_days) == (policy.FILE, 9)
    assert found.policy.check


def test_a_file_a_save_replaces_once_opened_is_read_whole():
    # The portal's save, a rename over the name, between the updater's open
    # and its look: the file opened has no name left, and is no damage.
    machine = host(content(deferral_days=9))
    store = machine.durable()
    open_read_at, counts = store.open_read_at, []

    def replaced(at, name):
        """Open the file, then save another at its name."""
        fd = open_read_at(at, name)
        machine.plant(DIRECTORY / ".new", content(deferral_days=3), uid=OWNER)
        machine.fs_rename(DIRECTORY / ".new", PLACE.path)
        counts.append(store.fstat(fd).st_nlink)
        return fd

    store.open_read_at = replaced
    found = policy.read(store, PLACE, FILES)
    assert counts == [0]
    assert (found.source, found.said) == (policy.FILE, None)
    assert found.policy.deferral_days == 9
    # The next read has the one saved.
    assert read(machine).policy.deferral_days == 3


@pytest.mark.parametrize("owner", [0, OWNER])
def test_a_file_that_grows_once_checked_is_read_to_the_limit_alone(owner):
    machine = host(content(), uid=owner, directory=(0o755, owner))
    store = machine.durable()
    fstat, looks = store.fstat, []

    def grow(fd):
        """Let the file's owner add to it once it was looked at."""
        found = fstat(fd)
        looks.append(fd)
        if len(looks) == 2:
            machine._handle(fd)[0].content += b" " * 100_000
        return found

    store.fstat = grow
    found = policy.read(store, PLACE, FILES)
    assert found.damaged and "it holds more than 4096 bytes" in found.said


def test_a_directory_that_is_none_or_cannot_be_trusted_is_damaged():
    machine = installed()
    machine.plant_link(DIRECTORY, "/srv")
    said = read(machine).said
    assert f"its directory {DIRECTORY} is a link, which is never followed" in said
    machine = installed()
    machine.plant_dir(DIRECTORY.parent.parent)
    machine.plant_dir(DIRECTORY.parent, mode=0o777)
    found = read(machine)
    assert found.damaged
    assert f"{DIRECTORY.parent} is writable by others than root" in found.said


def test_a_read_that_fails_is_damaged_and_closes_what_it_opened():
    machine = host(content())
    store = machine.durable()
    closed = []
    close = store.close

    def failing(fd, size):
        raise OSError(errno.EIO, "Input/output error")

    store.read_open = failing
    store.close = lambda fd: (closed.append(fd), close(fd))
    found = policy.read(store, PLACE, FILES)
    assert "it cannot be read (Input/output error)" in found.said
    # The directory above, the policy directory and the file.
    assert len(closed) == 3


@pytest.mark.parametrize("missing", ["file", "directory", "both directories"])
def test_with_no_file_and_no_copy_the_default_is_on(missing):
    machine = host() if missing == "file" else installed()
    if missing == "directory":
        machine.plant_dir(DIRECTORY.parent)
    found = read(machine, host_zone=SYDNEY)
    assert (found.source, found.damaged, found.barred) == (policy.DEFAULT, False, None)
    assert found.said == f"there is no {PLACE.path}; the default policy is used"
    chosen = found.policy
    assert (chosen.check, chosen.install, chosen.cadence) == (True, True, "daily")
    assert (chosen.start, chosen.end) == (datetime.time(2), datetime.time(5))
    assert (chosen.time_zone, chosen.deferral_days) == (SYDNEY, 2)


@pytest.mark.parametrize("zone", [None, "", "America/Nowhere"])
def test_the_defaults_zone_is_utc_when_the_servers_names_none(zone):
    assert read(host(), host_zone=zone).policy.time_zone == "UTC"


@pytest.mark.parametrize(
    ("data", "damaged", "why"),
    [(None, False, "there is no "), (b"{", True, "it is not whole JSON")],
)
def test_the_last_good_copy_stands_in_for_the_file(data, damaged, why):
    # What the Administrator last chose holds, off as well as on.
    copy = content(install=False, deferral_days=9)
    found = read(host(data, copy))
    assert (found.source, found.damaged) == (policy.COPY, damaged)
    assert why in found.said
    assert found.said.endswith("; its last good copy is used")
    assert found.policy.deferral_days == 9
    assert found.barred == "installing updates automatically is off"
    assert read(host(data, content())).barred is None


@pytest.mark.parametrize(
    ("copy", "why"),
    [
        (b"{", "it is cut short"),
        # Whole JSON, but not of the file's form.
        (content(format=2), "format is not 1"),
        (content(deferral_days=99), "deferral_days is not"),
    ],
)
@pytest.mark.parametrize(
    ("data", "said", "ending"),
    [
        (None, "there is no ", "until the file is written again"),
        (b"{", "cannot be used: it is not whole JSON", "until the file is put right"),
    ],
)
def test_with_the_copy_damaged_too_nothing_is_installed(copy, why, data, said, ending):
    found = read(host(data, copy))
    assert (found.source, found.damaged) == (policy.DEFAULT, True)
    assert said in found.said
    assert f"; its last good copy {FILES.policy} cannot be used either: {why}" in (
        found.said
    )
    default = "; the default policy is used, and nothing is installed "
    assert found.said.endswith(default + ending)
    assert found.barred == found.said


def test_the_copy_is_kept_once_for_each_change_of_the_file():
    machine = host(content())
    store = machine.durable()
    first = policy.read(store, PLACE, FILES)
    assert policy.keep(store, PLACE, FILES, first)
    assert machine.stat(FILES.policy)[1:] == (0o600, 0, 0)
    assert not policy.keep(store, PLACE, FILES, first)
    machine.plant(PLACE.path, content(check=False), uid=OWNER)
    assert policy.keep(store, PLACE, FILES, policy.read(store, PLACE, FILES))
    # A damaged file leaves the copy, which is then the policy in force.
    machine.plant(PLACE.path, b"{", uid=OWNER)
    stands = policy.read(store, PLACE, FILES)
    assert (stands.source, stands.policy.check) == (policy.COPY, False)
    assert not policy.keep(store, PLACE, FILES, stands)
    # And a damaged copy is replaced by the next good file.
    machine.plant(FILES.policy, b"{")
    assert policy.keep(store, PLACE, FILES, first)
    assert json.loads(machine.read(FILES.policy)) == FIELDS


def test_the_copy_keeps_only_the_fields_known_here():
    # 200 levels deep is a 600-byte file, but indented it would be more
    # than any file the tools write.
    deep = json.loads("[" * 200 + "]" * 200)
    window = {**WINDOW, "deep": deep}
    machine = host(content(extra=deep, window=window, weekday=NULL))
    store = machine.durable()
    found = policy.read(store, PLACE, FILES)
    assert found.said.endswith("passed over: extra, window.deep")
    assert policy.keep(store, PLACE, FILES, found)
    assert json.loads(machine.read(FILES.policy)) == {**FIELDS, "weekday": None}
    # Compared without them too: the copy is not written again.
    assert not policy.keep(store, PLACE, FILES, found)
    assert not policy.keep(store, PLACE, FILES, policy.read(store, PLACE, FILES))


@pytest.mark.parametrize(
    "error",
    [zoneinfo.ZoneInfoNotFoundError("UTC"), PermissionError(errno.EACCES, "denied")],
)
def test_a_server_with_no_time_zone_database_does_nothing(monkeypatch, error):
    def none(name):
        raise error

    monkeypatch.setattr(policy.zoneinfo, "ZoneInfo", none)
    found = read(host(content(), content()))
    assert (found.policy, found.damaged) == (None, True)
    decision = decide(found, "2026-12-20T08:00Z")
    assert decision == policy.Decision(False, False, policy.NO_ZONES)
    assert "install the tzdata package" in decision.why
    assert found.barred == policy.NO_ZONES


# The window. Every moment below is UTC, and New York is five hours
# behind it in winter and four in summer.


@pytest.mark.parametrize(
    ("changes", "moment", "identity", "opens", "closes"),
    [
        # A plain night: before, at the start, at the end.
        ({}, "2026-01-15T06:59", "2026-01-15", "01-15T07:00", "01-15T10:00"),
        ({}, "2026-01-15T07:00", "2026-01-15", "01-15T07:00", "01-15T10:00"),
        ({}, "2026-01-15T10:00", "2026-01-16", "01-16T07:00", "01-16T10:00"),
        # Spring in the north: 02:00 to 03:00 does not exist on March 8.
        ({}, "2026-03-08T07:00", "2026-03-08", "03-08T07:00", "03-08T09:00"),
        (
            {"start": "02:30"},
            "2026-03-08T07:00",
            "2026-03-08",
            "03-08T07:00",
            "03-08T09:00",
        ),
        (
            {"end": "03:00"},
            "2026-03-08T07:00",
            "2026-03-09",
            "03-09T06:00",
            "03-09T07:00",
        ),
        (
            {"end": "03:00"},
            "2026-03-08T06:00",
            "2026-03-09",
            "03-09T06:00",
            "03-09T07:00",
        ),
        # Autumn in the north: 01:00 to 02:00 comes twice on November 1.
        (
            {"start": "00:30", "end": "02:30"},
            "2026-11-01T06:30",
            "2026-11-01",
            "11-01T04:30",
            "11-01T07:30",
        ),
        (
            {"start": "01:30", "end": "03:00"},
            "2026-11-01T05:30",
            "2026-11-01",
            "11-01T05:30",
            "11-01T08:00",
        ),
        (
            {"start": "00:30", "end": "01:30"},
            "2026-11-01T05:00",
            "2026-11-01",
            "11-01T04:30",
            "11-01T05:30",
        ),
        # Both in the south: Sydney's clocks skip 02:00 to 03:00 on October
        # 4, and repeat it on April 5.
        (
            {"time_zone": SYDNEY},
            "2026-10-03T16:00",
            "2026-10-04",
            "10-03T16:00",
            "10-03T18:00",
        ),
        (
            {"time_zone": SYDNEY},
            "2026-04-04T16:30",
            "2026-04-05",
            "04-04T15:00",
            "04-04T19:00",
        ),
        # Across midnight, named by the day it opens.
        (
            {"start": "23:00", "end": "01:00"},
            "2026-01-15T05:30",
            "2026-01-14",
            "01-15T04:00",
            "01-15T06:00",
        ),
        # The whole day, 25 hours of it.
        (
            {"start": "00:00", "end": "00:00"},
            "2026-11-02T04:59",
            "2026-11-01",
            "11-01T04:00",
            "11-02T05:00",
        ),
        # No whole hours from UTC: 5:45 ahead, and half an hour's change.
        (
            {"time_zone": "Asia/Kathmandu"},
            "2026-01-14T21:00",
            "2026-01-15",
            "01-14T20:15",
            "01-14T23:15",
        ),
        (
            {"time_zone": "Australia/Lord_Howe"},
            "2026-10-03T15:45",
            "2026-10-04",
            "10-03T15:30",
            "10-03T18:00",
        ),
        # Weekly: January 18 is a Sunday; the day is the one it opens on.
        (
            {"cadence": "weekly", "weekday": "sunday"},
            "2026-01-15T08:00",
            "2026-01-18",
            "01-18T07:00",
            "01-18T10:00",
        ),
        (
            {
                "cadence": "weekly",
                "weekday": "sunday",
                "start": "23:00",
                "end": "01:00",
            },
            "2026-01-19T05:00",
            "2026-01-18",
            "01-19T04:00",
            "01-19T06:00",
        ),
        # Hourly: a turn for each hour from the opening, the last cut off.
        (
            {"cadence": "hourly", "end": "04:30"},
            "2026-01-15T06:00",
            "2026-01-15T02:00-05:00",
            "01-15T07:00",
            "01-15T08:00",
        ),
        (
            {"cadence": "hourly", "end": "04:30"},
            "2026-01-15T08:00",
            "2026-01-15T03:00-05:00",
            "01-15T08:00",
            "01-15T09:00",
        ),
        (
            {"cadence": "hourly", "end": "04:30"},
            "2026-01-15T09:29",
            "2026-01-15T04:00-05:00",
            "01-15T09:00",
            "01-15T09:30",
        ),
        # An installed policy that installs nothing checks daily (P-21).
        (
            {"cadence": "weekly", "weekday": "sunday", "install": False},
            "2026-01-15T08:00",
            "2026-01-15",
            "01-15T07:00",
            "01-15T10:00",
        ),
        (
            {"cadence": "hourly", "campaign_hold": True},
            "2026-01-15T08:30",
            "2026-01-15",
            "01-15T07:00",
            "01-15T10:00",
        ),
    ],
)
def test_the_turn_of_a_moment(changes, moment, identity, opens, closes):
    found = policy.turn(loaded(**changes), at(f"{moment}Z"))
    expected = policy.Turn(identity, utc(f"2026-{opens}"), utc(f"2026-{closes}"))
    assert found == expected


def test_a_run_that_began_in_its_turn_is_past_it_at_its_end():
    # The look just before the barrier, after a long preparation.
    turn = decide(loaded(), JANUARY).turn
    assert not turn.holds(at("2026-01-15T06:59:59Z"))
    assert turn.holds(at("2026-01-15T09:59:59Z"))
    assert not turn.holds(at("2026-01-15T10:00Z"))


def test_a_day_the_zone_skipped_has_no_window():
    # Samoa went from December 29 to 31, 2011, across the date line.
    found = loaded(time_zone="Pacific/Apia")
    turn = policy.turn(found, at("2011-12-30T10:00Z"))
    assert (turn.identity, turn.opens) == ("2011-12-31", utc("2011-12-30T12:00"))


def test_an_hours_name_stays_when_the_start_moves_by_whole_hours():
    # At 03:10 EST the hour from 03:00 is the second of a window from
    # 02:00 and the first of one from 03:00: one name, so one install.
    moment = at("2026-01-15T08:10Z")
    names = {
        policy.turn(loaded(cadence="hourly", start=start), moment).identity
        for start in ("01:00", "02:00", "03:00")
    }
    assert names == {"2026-01-15T03:00-05:00"}


@pytest.mark.parametrize("cadence", ["daily", "hourly"])
def test_every_turn_of_a_window_is_of_the_night_it_opened_for(cadence):
    # *Proposed, #3628*: the count of nights put off goes by the window,
    # so an hourly turn after midnight is still the night before's.
    found = loaded(cadence=cadence, start="23:00", end="02:00")
    # 23:30 on the 15th and 01:30 on the 16th, New York.
    turns = [policy.turn(found, at(f"2026-01-16T{t}Z")) for t in ("04:30", "06:30")]
    assert [turn.window for turn in turns] == ["2026-01-15", "2026-01-15"]
    if cadence == "hourly":
        # Compared without it: a turn is its identity and its span.
        first = turns[0]
        assert first == policy.Turn(first.identity, first.opens, first.closes)


def test_each_reading_of_a_repeated_hour_has_its_own_name():
    found = loaded(cadence="hourly", start="00:30", end="02:30")
    names = [
        policy.turn(found, at(f"2026-11-01T{moment}Z")).identity
        for moment in ("04:30", "05:30", "06:30")
    ]
    assert names == [
        "2026-11-01T00:30-04:00",
        "2026-11-01T01:30-04:00",
        "2026-11-01T01:30-05:00",
    ]


QUARTER = datetime.timedelta(minutes=15)


@pytest.mark.parametrize(
    ("start", "end", "zone", "nights"),
    [
        ("02:00", "05:00", NEW_YORK, 729),
        # Not on the two nights whose clocks skip it whole.
        ("02:00", "03:00", NEW_YORK, 727),
        ("02:15", "03:15", SYDNEY, 730),
        ("23:30", "01:30", NEW_YORK, 729),
        ("01:30", "01:30", "Australia/Lord_Howe", 731),
        ("00:00", "02:00", "America/Havana", 729),
    ],
)
def test_every_quarter_hour_of_two_years_is_open_exactly_in_its_window(
    start, end, zone, nights
):
    """Against a plain walk through time: ``reached`` is the latest the
    zone's clocks have read so far, so a repeated hour counts once; a
    moment is open when ``reached`` is inside the window of a day."""
    found = loaded(start=start, end=end, time_zone=zone)
    info = zoneinfo.ZoneInfo(zone)
    starts, ends = (datetime.time.fromisoformat(text) for text in (start, end))
    moment = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
    reached = datetime.datetime.min
    opened = {}
    while moment.year < 2028:
        reached = max(reached, moment.astimezone(info).replace(tzinfo=None))
        day = reached.date()
        if reached.time() < starts:
            day -= datetime.timedelta(days=1)
        last = day + datetime.timedelta(days=int(ends <= starts))
        expected = reached < datetime.datetime.combine(last, ends)
        turn = policy.turn(found, moment.timestamp())
        assert turn.holds(moment.timestamp()) is expected, moment
        if expected:
            assert turn.identity == day.isoformat()
            opened.setdefault(turn.identity, []).append(moment)
            assert turn.opens == opened[turn.identity][0] or len(opened) == 1
        else:
            assert turn.identity not in opened
        moment += QUARTER
    # One unbroken run of quarter hours to each identity.
    for moments in opened.values():
        assert all(b - a == QUARTER for a, b in itertools.pairwise(moments))
    assert len(opened) == nights


# What a run may do.

JANUARY = "2026-01-15T08:00Z"
NEXT = utc("2026-01-16T07:00")


@pytest.mark.parametrize(
    ("changes", "moment", "given", "may", "why", "after"),
    [
        ({}, JANUARY, {}, (True, True), None, None),
        # Outside the window.
        (
            {},
            "2026-01-15T10:00Z",
            {},
            (False, False),
            "the update window is closed; this server's next turn begins at "
            "2026-01-16 02:00 EST (America/New_York)",
            NEXT,
        ),
        # One install a window, however it went; another turn's is past.
        (
            {},
            JANUARY,
            {"used": ("2026-01-15",)},
            (False, False),
            "an update already ran in this turn; the next turn begins at "
            "2026-01-16 02:00 EST (America/New_York)",
            NEXT,
        ),
        # Either record of the turn used will do: the status file's may
        # be an older turn's (or none) when its write failed (#3574).
        (
            {},
            JANUARY,
            {"used": ("2026-01-14", "2026-01-15")},
            (False, False),
            "an update already ran in this turn; the next turn begins at "
            "2026-01-16 02:00 EST (America/New_York)",
            NEXT,
        ),
        ({}, JANUARY, {"used": ("2026-01-14", None)}, (True, True), None, None),
        # One a clock years ahead left: compared for equality alone.
        ({}, JANUARY, {"used": ("2041-01-15",)}, (True, True), None, None),
        # A check that found nothing does not end the turn.
        ({}, JANUARY, {"checked": "2026-01-15"}, (True, True), None, None),
        # The hourly cadence: the next hour is another turn.
        (
            {"cadence": "hourly"},
            JANUARY,
            {"used": ("2026-01-15T03:00-05:00",)},
            (False, False),
            "an update already ran in this turn; the next turn begins at "
            "2026-01-15 04:00 EST (America/New_York)",
            utc("2026-01-15T09:00"),
        ),
        (
            {"cadence": "hourly"},
            JANUARY,
            {"used": ("2026-01-15T02:00-05:00",)},
            (True, True),
            None,
            None,
        ),
        # Installing off, or held: one check a day, and why.
        (
            {"install": False},
            JANUARY,
            {"used": ("2026-01-15",)},
            (True, False),
            "installing updates automatically is off",
            None,
        ),
        (
            {"campaign_hold": True},
            JANUARY,
            {},
            (True, False),
            "the campaign hold is on, and it holds every release",
            None,
        ),
        (
            {"install": False},
            JANUARY,
            {"checked": "2026-01-15"},
            (False, False),
            "today's check is done, and installing updates automatically is off; "
            "the next turn begins at 2026-01-16 02:00 EST (America/New_York)",
            NEXT,
        ),
        # Checking off stops installing too (P-21).
        (
            {"check": False},
            JANUARY,
            {},
            (False, False),
            "checking for new releases is off",
            None,
        ),
        # A clock that may be wrong decides nothing.
        (
            {},
            JANUARY,
            {"synchronized": False},
            (False, False),
            "the server's clock is not synchronized, so the time cannot be trusted",
            None,
        ),
    ],
)
def test_what_a_run_may_do(changes, moment, given, may, why, after):
    decision = decide(loaded(**changes), moment, **given)
    assert ((decision.check, decision.install), decision.why) == (may, why)
    assert decision.next == after


def test_a_damaged_file_still_checks_and_says_why_it_installs_nothing():
    found = read(host(b"{"))
    decision = decide(found, "2026-01-15T03:00Z")
    assert (decision.check, decision.install) == (True, False)
    assert decision.why == found.said


def test_a_server_begins_at_its_own_minute_of_the_first_half():
    found = loaded()
    turn = policy.turn(found, at(JANUARY))
    begins = {turn.begins(f"install-{number}") for number in range(2000)}
    # Every whole minute of the first 90 of 180, and no other.
    minutes = {(moment - turn.opens) / policy.MINUTE for moment in begins}
    assert minutes == set(range(90))
    assert turn.begins("install-1") == turn.begins("install-1")
    # A turn of under two minutes still has a beginning.
    short = policy.Turn("x", turn.opens, turn.opens + policy.MINUTE)
    assert short.begins("install-1") == short.opens


def test_before_its_minute_a_server_waits_and_after_it_tries_again():
    found = loaded()
    turn = policy.turn(found, at(JANUARY))
    name = next(
        name
        for name in map("install-{}".format, range(2000))
        if turn.begins(name) == utc("2026-01-15T07:20")
    )
    early = decide(found, "2026-01-15T07:19Z", install_id=name)
    assert (early.check, early.install) == (False, False)
    assert early.next == utc("2026-01-15T07:20")
    assert early.why == (
        "the update window is open, but this server's turn in it begins at "
        "2026-01-15 02:20 EST (America/New_York)"
    )
    for moment in ("07:20", "07:35", "09:59"):
        decision = decide(found, f"2026-01-15T{moment}Z", install_id=name)
        assert (decision.check, decision.install) == (True, True)
        assert decision.turn == turn
    used = decide(found, "2026-01-15T07:35Z", install_id=name, used=(turn.identity,))
    assert used.next == utc("2026-01-16T07:20")


@pytest.mark.parametrize(
    ("changes", "moment", "why"),
    [
        ({}, "2026-01-15T09:59Z", None),
        # The policy changed while the run prepared (P-17, P-21).
        (
            {"campaign_hold": True},
            "2026-01-15T08:45Z",
            "the campaign hold is on, and it holds every release",
        ),
        (
            {"install": False},
            "2026-01-15T08:45Z",
            "installing updates automatically is off",
        ),
        ({"check": False}, "2026-01-15T08:45Z", "checking for new releases is off"),
        # The window closed meanwhile.
        ({}, "2026-01-15T10:00Z", "the update window is closed; this server's next"),
        # Another hour, in which the policy alone would let it install.
        (
            {"cadence": "hourly"},
            "2026-01-15T09:05Z",
            "the turn this run began in, 2026-01-15T03:00-05:00, has ended",
        ),
    ],
)
def test_the_last_look_reads_the_policy_again_and_keeps_to_the_turn(
    changes, moment, why
):
    hourly = {"cadence": "hourly"} if changes.get("cadence") else {}
    first = decide(loaded(**hourly), "2026-01-15T08:50Z")
    assert first.install
    again = policy.last_look(first, loaded(**changes), at(moment), synchronized=True)
    assert (again is None) == (why is None)
    assert again is None or again.startswith(why)


# What the status file tells of it (HT-R-031, #3214).


def told(found, where=PLACE):
    """``policy.settings``, shown to be a policy file itself: read again it
    is the same policy."""
    fields = policy.settings(found, where)
    assert policy.problem(fields, where.campaigns) is None
    again = read(host(json.dumps(fields).encode()), where)
    assert (again.policy, again.said) == (found.policy, None)
    return fields


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, {}),
        ({"weekday": NULL, "added": 1, "deferral_days": 0}, {"deferral_days": 0}),
        # A day not used is told as the file has it.
        ({"weekday": "friday"}, {"weekday": "friday"}),
        ({"cadence": "weekly", "weekday": "sunday"}, None),
        ({"check": False, "install": False, "campaign_hold": True}, None),
        ({"cadence": "hourly", "window": {**WINDOW, "tz": 1}}, {"cadence": "hourly"}),
    ],
)
def test_the_settings_told_are_the_files_every_field_named(changes, expected):
    expected = changes if expected is None else expected
    found = loaded(**changes)
    assert told(found) == {**FIELDS, "weekday": None, **expected}


def test_the_settings_told_are_the_copys_or_the_defaults_when_they_are_used():
    copy = read(host(b"{", content(deferral_days=9)))
    assert copy.source == policy.COPY
    assert told(copy) == {**FIELDS, "weekday": None, "deferral_days": 9}
    window = {**WINDOW, "time_zone": SYDNEY}
    default = {**FIELDS, "weekday": None, "window": window}
    for data in (None, b"{"):
        assert told(read(host(data), host_zone=SYDNEY)) == default


def test_a_product_with_no_campaigns_is_told_no_hold():
    where = policy.Place(PLACE.path, PLACE.owners)
    fields = told(read(host(content(campaign_hold=None)), where), where)
    assert "campaign_hold" not in fields


def test_with_no_time_zone_database_there_are_no_settings_and_no_turn():
    none = policy.Loaded(None, None, policy.NO_ZONES, True)
    assert policy.settings(none, PLACE) is None
    assert policy.opening(none, at(JANUARY)) is None


NIGHT = ("2026-01-15T07:00", "2026-01-15T10:00")
SUNDAY = {"cadence": "weekly", "weekday": "sunday"}
HOURLY = {"cadence": "hourly"}
WHOLE_DAY = {"start": "02:00", "end": "02:00"}


@pytest.mark.parametrize(
    ("changes", "moment", "used", "span"),
    [
        # Before, in and at the end of the window.
        ({}, "2026-01-15T06:59", (), NIGHT),
        ({}, "2026-01-15T07:00", (), NIGHT),
        ({}, "2026-01-15T09:59", (None, "2026-01-14"), NIGHT),
        ({}, "2026-01-15T10:00", (), ("2026-01-16T07:00", "2026-01-16T10:00")),
        # The turn used does not count, by either record, nor if both name
        # one each (a clock put back).
        (
            {},
            "2026-01-15T08:00",
            ("2026-01-15", None),
            ("2026-01-16T07:00", "2026-01-16T10:00"),
        ),
        (
            {},
            "2026-01-15T08:00",
            ("2026-01-16", "2026-01-15"),
            ("2026-01-17T07:00", "2026-01-17T10:00"),
        ),
        # Weekly: Sundays the 18th and 25th.
        (SUNDAY, "2026-01-15T08:00", (), ("2026-01-18T07:00", "2026-01-18T10:00")),
        (
            SUNDAY,
            "2026-01-18T08:00",
            ("2026-01-18",),
            ("2026-01-25T07:00", "2026-01-25T10:00"),
        ),
        # Hourly: the next hour, and after the last the next night.
        (
            HOURLY,
            "2026-01-15T08:20",
            ("2026-01-15T03:00-05:00",),
            ("2026-01-15T09:00", "2026-01-15T10:00"),
        ),
        (
            HOURLY,
            "2026-01-15T09:20",
            ("2026-01-15T04:00-05:00",),
            ("2026-01-16T07:00", "2026-01-16T08:00"),
        ),
        # Over midnight, asked after it.
        (
            {"start": "23:00", "end": "01:00"},
            "2026-01-15T05:30",
            (),
            ("2026-01-15T04:00", "2026-01-15T06:00"),
        ),
        (
            {"start": "23:00", "end": "01:00"},
            "2026-01-15T05:30",
            ("2026-01-14",),
            ("2026-01-16T04:00", "2026-01-16T06:00"),
        ),
        # The whole day: the turn after a used one opens as it closes.
        (
            WHOLE_DAY,
            "2026-01-15T20:00",
            ("2026-01-15",),
            ("2026-01-16T07:00", "2026-01-17T07:00"),
        ),
        # Spring forward, March 8: 02:00 is not there, so it opens at 03:00
        # EDT, an hour shorter; the night before, used, leads to it.
        ({}, "2026-03-07T11:00", (), ("2026-03-08T07:00", "2026-03-08T09:00")),
        (
            {},
            "2026-03-07T08:00",
            ("2026-03-07",),
            ("2026-03-08T07:00", "2026-03-08T09:00"),
        ),
        # A window wholly in the hour skipped is passed over.
        (
            {"end": "03:00"},
            "2026-03-07T08:00",
            (),
            ("2026-03-09T06:00", "2026-03-09T07:00"),
        ),
        # Autumn back, November 1: an hour longer, or a day of 25 hours.
        (
            {"start": "01:00", "end": "03:00"},
            "2026-10-31T12:00",
            (),
            ("2026-11-01T05:00", "2026-11-01T08:00"),
        ),
        (
            {"start": "00:00", "end": "00:00"},
            "2026-10-31T12:00",
            ("2026-10-31",),
            ("2026-11-01T04:00", "2026-11-02T05:00"),
        ),
        # The two readings of the hour repeated are two turns.
        (
            {**HOURLY, "start": "01:00", "end": "03:00"},
            "2026-11-01T05:10",
            ("2026-11-01T01:00-04:00",),
            ("2026-11-01T06:00", "2026-11-01T07:00"),
        ),
        # None: held, installing off, or checking off.
        ({"campaign_hold": True}, "2026-01-15T08:00", (), None),
        ({"install": False}, "2026-01-15T08:00", (), None),
        ({"check": False}, "2026-01-15T08:00", (), None),
        # A deferral is of a release, which the turn does not know.
        ({"deferral_days": 30}, "2026-01-15T08:00", (), NIGHT),
    ],
)
def test_the_turn_in_which_an_update_may_next_start(changes, moment, used, span):
    found = policy.opening(loaded(**changes), at(f"{moment}Z"), used)
    if span is None:
        assert found is None
        return
    assert (found.opens, found.closes) == tuple(map(utc, span))
    # As ``decide`` has it: it lets this turn's first moment install.
    first = max(found.opens, utc(moment)).isoformat()
    assert decide(loaded(**changes), first, used=used).install


def test_a_damaged_file_with_no_copy_opens_no_turn():
    assert policy.opening(read(host(b"{")), at(JANUARY)) is None
    # A file never there does, by the default; so does the copy.
    assert policy.opening(read(host()), at(JANUARY)) is not None
    assert policy.opening(read(host(b"{", content())), at(JANUARY)) is not None


def test_the_last_look_asks_for_a_synchronized_clock_too():
    found = loaded()
    first = decide(found, JANUARY)
    why = policy.last_look(first, found, at(JANUARY), synchronized=False)
    assert why.startswith("the server's clock is not synchronized")


def test_the_repeated_hour_is_said_with_its_abbreviation():
    found = loaded(start="01:00", end="03:00")
    decision = decide(found, "2026-11-01T04:00Z")
    assert "2026-11-01 01:00 EDT (America/New_York)" in decision.why


# A release's age (P-4).


@pytest.mark.parametrize(
    ("days", "now", "why"),
    [
        (
            2,
            "2026-01-15T07:59:59Z",
            "it is not yet 2 days old; it will be at 2026-01-15 03:00 EST "
            "(America/New_York)",
        ),
        (2, "2026-01-15T08:00Z", None),
        (0, "2026-01-13T08:00Z", None),
        (
            0,
            "2026-01-13T07:59:59Z",
            "it was published later than this server's clock says it is now",
        ),
        (
            2,
            "1970-01-01T00:00Z",
            "it was published later than this server's clock says it is now",
        ),
    ],
)
def test_whether_a_release_is_old_enough(days, now, why):
    chosen = loaded(deferral_days=days).policy
    assert policy.too_new(chosen, utc("2026-01-13T08:00"), at(now)) == why


def test_a_withdrawn_running_release_skips_the_deferral_but_not_the_clock():
    # P-5: the fix is taken as soon as it is published.
    chosen = loaded(deferral_days=30).policy
    published = utc("2026-01-13T08:00")
    assert (
        policy.too_new(chosen, published, at("2026-01-13T08:00Z"), withdrawn=True)
        is None
    )
    assert policy.too_new(chosen, published, at("2026-01-13T08:00Z")).startswith(
        "it is not yet 30 days old"
    )
    early = policy.too_new(chosen, published, at("2026-01-13T07:59Z"), withdrawn=True)
    assert early == "it was published later than this server's clock says it is now"


def test_the_deferral_counts_days_of_24_hours_over_a_change_of_the_clock():
    chosen = loaded(deferral_days=1).policy
    published = utc("2026-03-07T12:00")
    assert policy.too_new(chosen, published, at("2026-03-08T11:59:59Z"))
    assert policy.too_new(chosen, published, at("2026-03-08T12:00Z")) is None
