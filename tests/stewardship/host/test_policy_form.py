"""The portal and the updater agree on the update settings' file (#3214).

The portal may not import the updater's code, so ``update_policy`` repeats the
file's place, form and strict reading. Here both read the same files, good and
bad, and what the portal writes is read by the updater. Only the time zones may
differ: the portal has its own fixed list, the updater the server's.
"""

import dataclasses
import json
from itertools import product

import pytest
from hosttools.fakeproduct import FILES, installed
from hosttools.test_policy import NULL, WINDOW, content

from parishkit.hosttools import jsondata, policy
from parishkit.stewardship import runtime_paths, update_policy
from parishkit.stewardship.schema_primitives import canonical_timezone, timezone_names

PORTAL = runtime_paths.APPLICATION_UID
PLACE = policy.place("stewardship", owners=(0, PORTAL), campaigns=True)


def test_the_file_its_limits_and_its_words_are_the_same():
    assert str(update_policy.DIRECTORY / update_policy.NAME) == str(PLACE.path)
    for name in ("FORMAT", "LIMIT", "CADENCES", "WEEKDAYS", "MOST_DAYS", "SHORTEST"):
        assert getattr(update_policy, name) == getattr(policy, name), name
    assert update_policy.WINDOW == policy.WINDOW_FIELDS
    assert update_policy.DEPTH == jsondata.DEPTH
    # Every field the portal writes is one the updater knows, and no other.
    settings = update_policy.settings_of(json.loads(content()))
    assert set(settings.fields()) == {*policy.FIELDS, "campaign_hold"}


def updater(data, mode=0o755):
    """The updater's ``Loaded`` from a file of ``data``, the portal's own, or
    from none, in the portal's directory of ``mode``."""
    machine = installed()
    machine.plant_dir(PLACE.path.parent.parent)
    machine.plant_dir(PLACE.path.parent, mode=mode, uid=PORTAL)
    if data is not None:
        machine.plant(PLACE.path, data, mode=0o644, uid=PORTAL)
    return policy.read(machine.durable(), PLACE, FILES)


@pytest.fixture
def agree(tmp_path):
    """Read ``data`` with both, compare all they say, and give whether they
    accept it."""

    def compare(data):
        """One file."""
        (tmp_path / update_policy.NAME).write_bytes(data)
        (tmp_path / update_policy.NAME).chmod(0o644)
        ours, theirs = update_policy.read(tmp_path), updater(data)
        accepted = theirs.source == policy.FILE
        assert (ours.state == update_policy.KNOWN) == accepted, (data, theirs.said)
        if accepted:
            chosen, its = ours.settings, theirs.policy
            day = its.weekday
            assert chosen == update_policy.Settings(
                check=its.check,
                install=its.install,
                cadence=its.cadence,
                start=f"{its.start:%H:%M}",
                end=f"{its.end:%H:%M}",
                time_zone=its.time_zone,
                deferral_days=its.deferral_days,
                campaign_hold=its.campaign_hold,
                weekday=None if day is None else policy.WEEKDAYS[day],
            )
        return accepted

    return compare


# Values that a field may have by mistake or on purpose. None leaves it out, and
# is null in the window (``test_policy.content``).
ANY = [None, NULL, True, False, 0, 1, 2, -1, 2.0, 30, 31, "", "1", "true", [], {}]
INSIDE = [value for value in ANY if value is not NULL]
CHOICES = {
    "format": ANY,
    "check": ANY,
    "install": ANY,
    "campaign_hold": ANY,
    "deferral_days": [*ANY, 29, 10**30, "2"],
    "cadence": [*ANY, *policy.CADENCES, "Daily", "monthly", ["daily"]],
    "weekday": [*ANY, *policy.WEEKDAYS, "Sunday", "sun", ["sunday"]],
    "window": [NULL, [], "02:00-05:00", {}, {**WINDOW, "more": 1}],
    "added": ANY,
    "start": [
        *INSIDE,
        "00:00",
        "23:59",
        "24:00",
        "2:00",
        "02:60",
        "02:00:00",
        "02:00\n",
    ],
    "end": [*INSIDE, "02:00", "02:59", "03:00", "01:00", "01:01", "0\u0665:00"],
    "time_zone": [
        *INSIDE,
        *("UTC", "Etc/UTC", "US/Eastern", "Europe/Paris", "EST5EDT"),
        *("America", "America/Nowhere", "/etc/passwd", "../../etc/passwd"),
        *("\ud800", "America/New_York ", "America/New_York\u0000"),
    ],
}


@pytest.mark.parametrize("name", CHOICES)
def test_each_value_of_a_field_is_judged_alike(agree, name):
    answers = {agree(content(**{name: value})) for value in CHOICES[name]}
    assert True in answers or name == "window"
    assert False in answers or name == "added"


@pytest.mark.parametrize(
    "zone", ["a" * 100, "a" * 101, "/".join("a" * 250), "/".join("a" * 1500)]
)
def test_a_zone_name_of_any_length_is_refused_by_both(tmp_path, zone):
    """The portal looks names up in its list, whose longest is far shorter than
    the updater's limit of 100."""
    assert max(map(len, timezone_names())) < 100
    data = content(time_zone=zone)
    (tmp_path / update_policy.NAME).write_bytes(data)
    assert update_policy.read(tmp_path).state == update_policy.DAMAGED
    assert updater(data).source != policy.FILE


def test_values_that_depend_on_each_other_are_judged_alike(agree):
    days = [None, NULL, "sunday", "someday"]
    accepted = [
        agree(content(cadence=cadence, weekday=day))
        for cadence, day in product(policy.CADENCES, days)
    ]
    assert accepted.count(True) == 7
    clocks = ["00:00", "00:59", "01:00", "12:30", "23:00", "23:01", "23:59"]
    windows = [agree(content(start=a, end=b)) for a, b in product(clocks, clocks)]
    assert True in windows and False in windows


@pytest.mark.parametrize(
    ("data", "accepted"),
    [
        (b"", False),
        (b"\n", False),
        (b"null", False),
        (b"[]", False),
        (content()[:-3], False),
        (content() + b"{}", False),
        (b"\xef\xbb\xbf" + content(), False),
        (content().decode().encode("utf-16"), False),
        (content().replace(b'"format"', b'"\xff"'), False),
        (content().replace(b"{", b'{"check": true, ', 1), False),
        (content(added=float("nan")), False),
        (content(added=float("inf")), False),
        (content().replace(b"{", b'{"added": 1e999, ', 1), False),
        (content().replace(b"{", b'{"added": 1e99, ', 1), True),
        (content().replace(b"{", b'{"added": ' + b"9" * 3500 + b", ", 1), True),
        (content(filler="x" * policy.LIMIT), False),
        (content(filler="x" * (policy.LIMIT - len(content(filler="")))), True),
        # The object itself is the first level.
        *(
            (
                content().replace(
                    b"{", b'{"added": ' + b"[" * deep + b"]" * deep + b", ", 1
                ),
                deep < jsondata.DEPTH,
            )
            for deep in (1, jsondata.DEPTH - 1, jsondata.DEPTH, 1500)
        ),
    ],
    ids=str,
)
def test_the_text_itself_is_read_as_strictly(agree, data, accepted):
    assert agree(data) is accepted


@pytest.mark.parametrize("data", [content(), None])
@pytest.mark.parametrize("mode", [0o755, 0o700, 0o775, 0o757, 0o1777])
def test_a_directory_is_trusted_alike(tmp_path, data, mode):
    place = tmp_path / "policy"
    place.mkdir()
    if data is not None:
        (place / update_policy.NAME).write_bytes(data)
        (place / update_policy.NAME).chmod(0o644)
    place.chmod(mode)
    theirs = updater(data, mode)
    trusted = not mode & 0o022
    assert update_policy.writable(place) == trusted
    assert theirs.damaged != trusted
    expected = update_policy.KNOWN if data else update_policy.MISSING
    state = update_policy.read(place).state
    assert state == (expected if trusted else update_policy.DAMAGED)


def test_the_updater_reads_what_the_portal_writes(tmp_path):
    """Every kind of settings, for every time zone the portal offers."""
    first = update_policy.settings_of(json.loads(content()))
    chosen = [
        dataclasses.replace(first, cadence=cadence, weekday=day, deferral_days=wait)
        for cadence, day, wait in (
            ("hourly", None, 0),
            ("daily", None, 30),
            *(("weekly", day, 2) for day in policy.WEEKDAYS),
        )
    ]
    chosen.append(dataclasses.replace(first, check=False, campaign_hold=True))
    chosen.append(dataclasses.replace(first, start="22:00", end="22:00"))
    zones = sorted({canonical_timezone(zone) for zone in timezone_names()})
    chosen += [dataclasses.replace(first, time_zone=zone) for zone in zones]
    for settings in chosen:
        with update_policy.editing(tmp_path) as edit:
            edit.replace(settings)
        loaded = updater((tmp_path / update_policy.NAME).read_bytes())
        assert (loaded.source, loaded.said) == (policy.FILE, None), settings
        assert update_policy.settings_of(dict(loaded.fields)) == settings
