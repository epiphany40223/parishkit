"""Sync's state files and R-DUR-26's sweep, on the fake host (tier L).

R-REF-1 to 3 (``state.json`` and the record, as the shared tools write
them, refused in fixed words), R-DUR-3 (an empty or cut-short file is
damaged), R-DUR-19 (the
pending list's form), R-DUR-16's hold as a file, and R-DUR-26 (the sweep
removes exactly the leftovers of atomic writes, through ``durable``).
"""

import errno
import json
import os
from pathlib import Path, PurePosixPath

import pytest
from hosttools.fakefs import PowerCut, token

from parishkit.hosttools import (
    durable,
    hooks,
    install_steps,
    jsondata,
    records,
    statefiles,
)
from parishkit.sync.host import paths, release, state

from .synchost import SyncHost

DIGEST = "@sha256:" + "a" * 64
IMAGE = "ghcr.io/example/sync" + DIGEST
OTHER_IMAGE = "ghcr.io/example/sync@sha256:" + "b" * 64
# A name with a tag and a digest both, the shape of deploy/sync/caddy-image.
TAGGED = "docker.io/library/caddy:2.11.9" + DIGEST
# The checkout's own Caddy pin, as the image's label and release.json carry
# it (deployment spec).
CADDY_PIN = Path(__file__).resolve().parents[3] / "deploy" / "sync" / "caddy-image"
CURRENT = {
    "release": "sync-v1.2.3",
    "version": "1.2.3",
    "sync_image": IMAGE,
}
BEFORE = hooks.Release("sync-v1.2.3", "1.2.3", IMAGE)
AFTER = hooks.Release("sync-v1.3.0", "1.3.0", OTHER_IMAGE, {"caddy_image": TAGGED})
UPGRADE = statefiles.changing_record("run-1", BEFORE, AFTER, "2026-12-19T03:00:00Z")
# The shared installer's saved answers: with its mark, while a first
# install is unfinished, and without it.
RELEASE = "sync-v1.2.3"
UNFINISHED = {"install": {"id": "0" * 16, "began": RELEASE, "release": RELEASE}}
ANSWERS = {"format": 1, "answers": {"host": "sync.example.org"}}


def write_state(store, fields):
    """``state.json``, as the shared tools alone write it."""
    statefiles.write_state(store, paths.FILES, fields)


def write_record(store, fields):
    """The ``changing`` record, as the shared updater alone writes it."""
    statefiles.write_changing(store, paths.FILES, fields)


def begin(store):
    """A first install's mark, which comes before its first change."""
    store.write(paths.FILES.answers, dumped({**ANSWERS, **UNFINISHED}))


def machine():
    """A fake host with Sync's state directory, and durable over it."""
    host = SyncHost()
    host.plant_dir(paths.STATE_DIR, mode=0o700)
    return host, host.durable()


def deep(levels):
    """A list nested ``levels`` deep."""
    value = []
    for _ in range(levels):
        value = [value]
    return value


def dumped(fields):
    """A JSON state file's content as the tools write it."""
    return (json.dumps(fields, indent=2, sort_keys=True) + "\n").encode()


# state.json (R-REF-1, R-DUR-3).


def test_state_is_written_atomically_and_read_back():
    host, store = machine()
    write_state(store, {**CURRENT, "turn_used": "x"})
    assert state.read_state(store) == {**CURRENT, "turn_used": "x"}
    assert host.stat(paths.STATE) == ("file", 0o600, 0, 0)
    assert host.read(paths.STATE).endswith(b"\n")
    # durable's atomic write: a temporary beside it, renamed over it.
    assert (
        "fs_rename",
        paths.STATE_DIR / f".state.json.{token(1)}.tmp",
        paths.STATE,
    ) in (host.operations)


def observed(store):
    """What a run finds in the state files, as the readers read them: a
    damaged file raises ``Refused``."""
    try:
        current = state.read_state(store)
    except FileNotFoundError:
        current = None
    return (
        current,
        state.read_record(store),
        state.held(store),
        state.read_pending(store),
    )


def at(*calls):
    """A step that makes ``calls`` (each a function of the store) in turn."""

    def step(store):
        for call in calls:
            call(store)

    return step


def both_pending(store):
    """The pending list with both items."""
    state.record_pending(store, ["daemon-reload", "restart"])


def restart_pending(store):
    """The pending list with its last item only."""
    state.record_pending(store, ["restart"])


def write_current(store):
    """state.json naming CURRENT."""
    write_state(store, CURRENT)


# Each state call, from a host its flows call it on: (before, call).
STATE_CALLS = [
    pytest.param(
        write_current,
        lambda s: write_state(s, {**CURRENT, "turn_used": "x"}),
        id="write_state",
    ),
    pytest.param(write_current, lambda s: write_record(s, UPGRADE), id="write_record"),
    pytest.param(
        at(write_current, lambda s: write_record(s, UPGRADE)),
        lambda s: write_record(s, {**UPGRADE, "failed": True}),
        id="write_record-again",
    ),
    pytest.param(write_current, state.place_hold, id="place_hold"),
    pytest.param(
        at(write_current, state.place_hold), state.place_hold, id="place_hold-again"
    ),
    pytest.param(at(write_current, state.place_hold), state.lift_hold, id="lift_hold"),
    pytest.param(write_current, both_pending, id="record_pending"),
    pytest.param(
        at(write_current, both_pending),
        lambda s: state.record_pending(s, []),
        id="record_pending-none",
    ),
    pytest.param(
        at(write_current, both_pending),
        lambda s: state.clear_pending(s, "daemon-reload"),
        id="clear_pending",
    ),
    pytest.param(
        at(write_current, restart_pending),
        lambda s: state.clear_pending(s, "restart"),
        id="clear_pending-last",
    ),
]


@pytest.mark.parametrize(("before", "call"), STATE_CALLS)
def test_a_power_cut_anywhere_in_a_state_call_leaves_it_before_or_after(before, call):
    # Every reboot, once swept, reads as the host before the call or after
    # it, and holds no leftover: what the whole-flow sweeps rely on.
    probe, store = machine()
    before(store)
    start = len(probe.operations)
    call(store)
    end = len(probe.operations)
    ends = [observed(store)]
    host, store = machine()
    before(store)
    ends.append(observed(store))
    for index in range(start, end):
        host, store = machine()
        before(store)
        host.cut_at = index
        with pytest.raises(PowerCut):
            call(store)
        for rebooted in host.reboots():
            found = rebooted.durable()
            sweep(found)
            assert observed(found) in ends
            assert not [
                n for n in rebooted.names(paths.STATE_DIR) if n.endswith(".tmp")
            ]


def test_a_field_this_release_does_not_know_is_kept():
    host, store = machine()
    host.plant(paths.STATE, dumped({**CURRENT, "added_later": {"x": [1]}}))
    assert state.read_state(store)["added_later"] == {"x": [1]}


def damaged(why, **change):
    """A pytest param: CURRENT with fields changed (None removes one)."""
    fields = {k: v for k, v in {**CURRENT, **change}.items() if v is not None}
    return pytest.param(dumped(fields), why, id=why)


BAD_FIELDS = [
    damaged("release is missing", release=None),
    damaged("version is missing", version=None),
    damaged("sync_image is missing", sync_image=None),
    damaged("release is not valid", release="v1.2.3"),
    damaged("release is not valid", release="rehearsal"),
    damaged("release is not valid", release="sync-v1.2"),
    damaged("version is not valid", version="1.2.3-rc1"),
    damaged("version is not valid", version="١.2.3"),
    damaged("version is not valid", version=123),
    damaged("sync_image is not valid", sync_image="ghcr.io/example/sync:latest"),
    damaged("sync_image is not valid", sync_image=IMAGE.upper()),
    damaged("sync_image is not valid", sync_image=IMAGE + "\n"),
    damaged("sync_image is not valid", sync_image=IMAGE[:-1]),
    # REGISTRY/NAME (R-REF-1): a registry and a name, no component empty.
    damaged("sync_image is not valid", sync_image="sync" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io//" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/example/" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr..io/sync" + DIGEST),
    damaged("sync_image is not valid", sync_image="-ghcr.io/sync" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/.sync" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync-" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io:/sync" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io" + DIGEST),
    # A registry has a dot or a port, or is localhost: a bare first
    # component is a name Podman would look up through its aliases.
    damaged("sync_image is not valid", sync_image="example/sync" + DIGEST),
    damaged("sync_image is not valid", sync_image="localhostx/sync" + DIGEST),
    # A tag: not empty, at most 128 characters, starting with a letter,
    # digit or underscore, and only after the name.
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:-1" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:.1" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:1+2" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:" + "t" * 129 + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:1/a" + DIGEST),
    damaged("sync_image is not valid", sync_image="ghcr.io/sync:1:2" + DIGEST),
    damaged("caddy_image is not valid", caddy_image="caddy"),
    damaged("caddy_image is not valid", caddy_image="docker.io/library/caddy:2.11.9"),
    damaged("release does not match version", version="1.2.4"),
]
BAD_FILES = [
    pytest.param(b"", "it is empty", id="empty"),
    pytest.param(dumped(CURRENT)[:-1], "it is cut short", id="no-newline"),
    pytest.param(dumped(CURRENT)[:40], "it is cut short", id="cut"),
    pytest.param(
        b'{"release": "sync-v1.2.3",\n', "it is not whole JSON", id="cut-at-a-line"
    ),
    pytest.param(b"[]\n", "it is not a JSON object", id="list"),
    pytest.param(b"\xff{}\n", "it is not UTF-8 text", id="binary"),
    pytest.param(
        dumped(CURRENT)[:-2] + b', "release": "sync-v1.2.3"}\n',
        "a field appears more than once",
        id="twice",
    ),
    pytest.param(
        dumped({**CURRENT, "cosign": {"version": "1"}}).replace(
            b'"version": "1"', b'"version": "1", "version": "2"'
        ),
        "a field appears more than once",
        id="twice-inside",
    ),
    pytest.param(
        dumped(CURRENT)[:-2] + b', "extra": NaN}\n',
        "it holds a value JSON does not allow",
        id="nan",
    ),
    pytest.param(
        dumped(CURRENT)[:-2] + b', "extra": -1e999}\n',
        "it holds a value JSON does not allow",
        id="infinite",
    ),
    pytest.param(
        dumped({**CURRENT, "padding": "x" * records.LIMIT}),
        "it is larger than any file the tools write",
        id="large",
    ),
    pytest.param(
        dumped(CURRENT)[:-2] + b', "deep": ' + b"[" * 30000 + b"]" * 30000 + b"}\n",
        "it is nested too deeply",
        id="deep",
    ),
    pytest.param(
        dumped(CURRENT)[:-2] + b', "long": ' + b"9" * 5000 + b"}\n",
        "it holds a number too long",
        id="long-number",
    ),
]


@pytest.mark.parametrize(("content", "why"), BAD_FIELDS + BAD_FILES)
def test_a_damaged_state_is_refused_naming_why(content, why):
    host, store = machine()
    host.plant(paths.STATE, content)
    with pytest.raises(state.Refused) as raised:
        state.read_state(store)
    assert str(raised.value).startswith(f"{paths.STATE} cannot be used: {why}")
    assert "Put back the copy" in str(raised.value)


PARSE = ("binary", "twice", "twice-inside", "nan", "infinite", "deep")
PARSE += ("long-number",)


@pytest.mark.parametrize(
    ("content", "why"), [file for file in BAD_FILES if file.id in PARSE]
)
def test_any_modules_json_is_parsed_as_strictly(content, why):
    # The shared parse alone (``release`` reads its own file through it):
    # a checker that finds nothing wrong still never sees what the parse
    # refuses.
    with pytest.raises(ValueError, match=f"^{why}"):
        jsondata.parsed(content, lambda fields: None)
    assert jsondata.parsed(b'{"a": [1]}', lambda fields: None) == {"a": [1]}
    with pytest.raises(ValueError, match="^checked$"):
        jsondata.parsed(b"{}", lambda fields: "checked")


@pytest.mark.parametrize(
    ("plant", "why"),
    [
        (lambda h: h.plant(paths.STATE, dumped(CURRENT), uid=1000), "it is not root's"),
        (lambda h: h.plant(paths.STATE, dumped(CURRENT), gid=5), None),
        (
            lambda h: h.plant(paths.STATE, dumped(CURRENT), mode=0o620),
            "users other than root may change it",
        ),
        (
            lambda h: h.plant(paths.STATE, dumped(CURRENT), mode=0o602),
            "users other than root may change it",
        ),
        (lambda h: h.plant(paths.STATE, dumped(CURRENT), mode=0o644), None),
        (lambda h: h.plant_dir(paths.STATE), "it is not a plain file"),
        (lambda h: h.plant_fifo(paths.STATE), "it is not a plain file"),
        (
            lambda h: (
                h.plant(paths.STATE_DIR / "real", dumped(CURRENT)),
                h.plant_link(paths.STATE, paths.STATE_DIR / "real"),
            ),
            "it is not a plain file",
        ),
        (
            lambda h: (
                h.plant(paths.STATE, dumped(CURRENT)),
                h.fs_link(paths.STATE, paths.STATE_DIR / "second"),
            ),
            "it has another name too",
        ),
    ],
)
def test_state_must_be_a_plain_file_root_alone_may_change(plant, why):
    host, store = machine()
    plant(host)
    if why is None:
        assert state.read_state(store) == CURRENT
        return
    with pytest.raises(state.Refused, match=f"cannot be used: {why}"):
        state.read_state(store)


def test_a_state_that_cannot_be_read_is_refused():
    host, store = machine()
    host.plant(paths.STATE, dumped(CURRENT))
    host.failures[1] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(state.Refused, match=r"cannot be read \(Input/output error\)"):
        state.read_state(store)


@pytest.mark.parametrize(
    ("index", "words"), [(0, "it cannot be looked at"), (1, "it cannot be read")]
)
def test_an_error_without_words_is_refused_in_fixed_ones(index, words):
    # An OSError raised with no strerror would print as "(None)".
    host, store = machine()
    host.plant(paths.STATE, dumped(CURRENT))
    host.failures[index] = OSError(errno.EIO)
    with pytest.raises(state.Refused, match=rf"{words} \(no reason given\)\."):
        state.read_state(store)


def test_a_refusal_is_the_same_words_every_time_and_repeats_nothing_read():
    # R-REF-1: the installer and the host command call the same reader, so
    # the same damage gives the same words; none comes from the file.
    secretish = "Z" * 43
    words = set()
    for _ in range(2):
        host, store = machine()
        host.plant(paths.STATE, dumped({**CURRENT, "release": secretish}))
        with pytest.raises(state.Refused) as raised:
            state.read_state(store)
        words.add(str(raised.value))
    (message,) = words
    assert secretish not in message
    assert message == (
        f"{paths.STATE} cannot be used: release is not valid. It says which "
        "release Sync's database is. Nothing was changed. Put back the "
        "copy of it you keep with your backups (root's, mode 0600), then "
        "run this again."
    )


@pytest.mark.parametrize(
    "image",
    [
        IMAGE,
        TAGGED,
        "localhost/sync" + DIGEST,
        "localhost:5000/sync" + DIGEST,
        "registry:5000/sync" + DIGEST,
        "registry.example.org:5000/sync" + DIGEST,
        "registry.example.org/a/b__c/d-e.f/sync" + DIGEST,
        "ghcr.io/sync:_" + DIGEST,
        "ghcr.io/sync:Latest_1.x-Y" + DIGEST,
        "ghcr.io/sync:" + "t" * 128 + DIGEST,
    ],
)
def test_these_images_by_digest_are_valid(image):
    fields = {**CURRENT, "sync_image": image, "caddy_image": image}
    assert state.state_problem(fields) is None


def test_the_checkouts_own_caddy_pin_is_valid():
    # The pin names Caddy by a tag and a digest both, and the image's label
    # and release.json carry it as it is, so state.json must take it.
    pin = CADDY_PIN.read_text().strip()
    assert "@sha256:" in pin
    host, store = machine()
    write_state(store, {**CURRENT, "caddy_image": pin})
    assert state.read_state(store)["caddy_image"] == pin


@pytest.mark.parametrize(
    ("extra", "why"),
    [
        (float("nan"), "it holds a value JSON does not allow"),
        ({"inside": float("-inf")}, "it holds a value JSON does not allow"),
        ("x" * records.LIMIT, "it is larger than any file the tools write"),
        ({1, 2}, "it holds a value JSON cannot hold"),
        (b"bytes", "it holds a value JSON cannot hold"),
        ({"a": 1, 2: 3}, "it holds a value JSON cannot hold"),
        (deep(100_000), "it is nested too deeply"),
    ],
)
def test_nothing_is_written_that_a_reader_would_refuse(extra, why):
    # A field no table checks is written as given, so the writers read
    # back what they would write, as the readers do.
    host, store = machine()
    with pytest.raises(ValueError, match=f"state.json would be refused: {why}"):
        write_state(store, {**CURRENT, "added_later": extra})
    with pytest.raises(ValueError, match=f"changing would be refused: {why}"):
        write_record(store, {**UPGRADE, "added_later": extra})
    assert host.operations == []


def test_a_value_too_deep_is_refused_before_json_writes_anything(monkeypatch):
    # #3537: Python 3.14's json would write the levels out, indented into
    # gigabytes, before the size check; the depth is refused first.
    def written(*args, **kwargs):
        raise AssertionError("json.dumps ran on a value nested too deeply")

    monkeypatch.setattr(records.json, "dumps", written)
    _, store = machine()
    too_deep = deep(jsondata.DEPTH - 1)  # one level past the limit
    with pytest.raises(ValueError, match=f"would be refused: {jsondata.DEEP}"):
        write_state(store, {**CURRENT, "added_later": too_deep})


def test_a_value_nested_to_the_readers_limit_is_written_and_read_back(monkeypatch):
    # Read limit == write limit: what the reader accepts can be written back.
    # Indented that deep a file is over the size limit, so lift that here.
    monkeypatch.setattr(records, "LIMIT", 10_000_000)
    # ``deep(n)`` is n + 1 lists and the object holding it is one more
    # level, so n = DEPTH - 2 is exactly DEPTH levels.
    host, store = machine()
    fields = {**CURRENT, "added_later": deep(jsondata.DEPTH - 2)}
    write_state(store, fields)
    assert state.read_state(store)["added_later"] == fields["added_later"]


def test_the_spec_names_the_readers_depth():
    # The spec's module table copies the number; this keeps it from
    # drifting. Here, not beside the shared reader's tests: only Sync's
    # tests may read Sync's documentation (tests/test_ci_affected.py).
    spec = Path(__file__).resolve().parents[3]
    spec = spec / "docs/specs/sync/host-tooling/spec.md"
    assert f"nested at most {jsondata.DEPTH} deep" in spec.read_text()


# A missing state.json (R-REF-2).


def test_a_host_with_no_installation_has_no_state():
    host, store = machine()
    assert state.installed_state(store) is None
    host.plant(paths.STATE, dumped(CURRENT))
    assert state.installed_state(store) == CURRENT


def test_a_held_host_with_state_lost_says_to_stop_and_ask_for_help():
    host, store = machine()
    state.place_hold(store)
    host.plant(paths.CHANGING, dumped(UPGRADE))
    with pytest.raises(state.Refused) as raised:
        state.installed_state(store)
    assert str(raised.value) == (
        f"{paths.STATE} is missing while Sync is held stopped ({paths.HOLD} "
        "exists), so nothing on this host says for certain which release its "
        "database is. Nothing was changed. Stop here and ask for help: "
        "https://github.com/epiphany40223/parishkit/issues/2579"
    )


MARKS = [
    lambda h: h.plant(paths.CHANGING, dumped(UPGRADE)),
    # Whatever is in it: only an update makes one.
    lambda h: h.plant(paths.CHANGING, b"{"),
    lambda h: h.plant(paths.FILES.handoff, b"{}\n"),
    lambda h: h.plant(paths.FILES.answers, dumped(ANSWERS)),
    lambda h: h.plant(paths.FILES.policy, b"{}\n"),
    lambda h: h.plant(paths.FILES.status, b"{}\n"),
    lambda h: h.plant(paths.FILES.notice, b"{}\n"),
    lambda h: h.plant(paths.PENDING, b"restart\n"),
    lambda h: h.plant(paths.SNAPSHOT, b"SQLite format 3\x00"),
    lambda h: h.plant(paths.ROLLBACK_DIR / "copy.sqlite3.partial", b"x"),
    lambda h: h.plant(paths.ROLLBACK_DIR, b"not a directory"),
    lambda h: h.plant_link(paths.ROLLBACK_DIR, "/nowhere"),
    lambda h: h.plant_link(paths.SNAPSHOT, "/nowhere"),
]


@pytest.mark.parametrize("mark", MARKS)
def test_a_missing_state_on_an_installed_host_is_refused(mark):
    host, store = machine()
    mark(host)
    with pytest.raises(state.Refused) as raised:
        state.installed_state(store)
    assert str(raised.value).startswith(f"{paths.STATE} is missing, but this host")
    assert "not a first install" in str(raised.value)


def test_a_caller_adds_marks_of_an_installation():
    host, store = machine()
    unit = PurePosixPath("/etc/containers/systemd/parishkit-sync.container")
    assert state.installed_state(store, marks=[unit]) is None
    host.plant(unit, b"[Container]\n")
    with pytest.raises(state.Refused, match=str(unit)):
        state.installed_state(store, marks=[unit])


def test_a_mark_the_caller_found_counts_as_it_is_given():
    # B-5: what a lookup of the caller's found (Podman's answer for the
    # data volume) is no path to look at again.
    host, store = machine()
    with pytest.raises(state.Refused, match=r"\(the volume parishkit-sync-data\)"):
        state.installed_state(store, found=["the volume parishkit-sync-data"])
    # Once a first install began it is no mark, nor is a path of the
    # caller's: both are that install's own work.
    begin(store)
    host.plant(UNIT, b"[Container]\n")
    assert state.installed_state(store, [UNIT], ["the volume x"]) is None


@pytest.mark.parametrize(
    "name",
    [
        *("parishkit-sync.container", "parishkit-sync-caddy.container"),
        *("parishkit-sync-data.volume", "parishkit-sync.network"),
        "parishkit-sync-2-old.container",
    ],
)
def test_every_unit_of_syncs_pattern_is_found_whatever_it_is(name):
    # B-7: the pattern, not a list, so another release's unit counts.
    host, store = machine()
    assert state.installed_units(store) == []
    host.plant_dir(paths.QUADLET_DIR)
    for other in ("parishkit-sync.container.bak", "other.container", "x.volume"):
        host.plant(paths.QUADLET_DIR / other)
    host.plant(paths.QUADLET_DIR / "parishkit-syncX.container")
    host.plant(paths.QUADLET_DIR / "parishkit-sync.service")
    host.plant(paths.QUADLET_DIR / "a-parishkit-sync.container")
    assert state.installed_units(store) == []
    host.plant_link(paths.QUADLET_DIR / name, "/elsewhere")
    assert state.installed_units(store) == [paths.QUADLET_DIR / name]


@pytest.mark.parametrize("planted", ["link", "file"])
def test_a_quadlet_directory_that_cannot_be_listed_is_itself_a_mark(planted):
    host, store = machine()
    if planted == "link":
        host.plant_link(paths.QUADLET_DIR, "/elsewhere")
    else:
        host.plant(paths.QUADLET_DIR)
    assert state.installed_units(store) == [paths.QUADLET_DIR]
    with pytest.raises(state.Refused, match=str(paths.QUADLET_DIR)):
        state.installed_state(store, marks=state.installed_units(store))


def test_a_damaged_state_is_refused_even_with_no_other_mark():
    host, store = machine()
    host.plant(paths.STATE, b"")
    with pytest.raises(state.Refused, match="it is empty"):
        state.installed_state(store)


def test_an_empty_rollback_directory_is_no_mark():
    # As the bash branch's: only what is in it shows an installation.
    host, store = machine()
    host.plant_dir(paths.ROLLBACK_DIR)
    assert state.installed_state(store) is None


def test_a_held_host_with_nothing_else_says_to_ask_for_help():
    # A first install is marked before it places the hold (State files), so
    # the hold alone is never a first install's.
    host, store = machine()
    state.place_hold(store)
    with pytest.raises(state.Refused, match="Stop here and ask for help"):
        state.installed_state(store)


# A first install that began and is not recorded yet, whatever it left: that
# installer is run again.

UNIT = PurePosixPath("/etc/containers/systemd/parishkit-sync.container")


def test_the_mark_of_a_first_install_is_the_shared_installers():
    assert install_steps.MARK == state.BEGAN


def test_an_interrupted_first_install_is_no_installation():
    # Each of what it makes alone, then all of it, the status file and the
    # notice included; Sync may even run, held no more.
    whole_host, whole = machine()
    begin(whole)
    for path in (paths.HOLD, paths.PENDING, UNIT, paths.FILES.status):
        host, store = machine()
        begin(store)
        for planted in (host, whole_host):
            planted.plant(path, b"restart\n")
        assert state.installed_state(store, marks=[UNIT]) is None
    assert state.installed_state(whole, marks=[UNIT]) is None


# A first install's writes before state.json, in its order (State files):
# the mark, then the hold, then the pending list.
FIRST_INSTALL_STEPS = (
    begin,
    state.place_hold,
    lambda store: state.record_pending(store, ["daemon-reload", "restart"]),
)


def cut_first_install(steps):
    """What the next run finds after a power cut at each operation of a
    first install's ``steps``, on every reboot, once swept: a set of
    (marked, held, ``installed_state``'s answer or refusal)."""
    probe, store = machine()
    for step in steps:
        step(store)
    found = set()
    for index in range(len(probe.operations)):
        host, store = machine()
        host.cut_at = index
        with pytest.raises(PowerCut):
            for step in steps:
                step(store)
        for rebooted in host.reboots():
            after = rebooted.durable()
            sweep(after)
            try:
                answer = state.installed_state(after)
            except state.Refused as refused:
                answer = str(refused)
            found.add((state.began(after), state.held(after), answer))
    return found


def test_a_first_install_cut_anywhere_is_run_again():
    # The mark is written before the hold, so every cut leaves either no
    # trace or the mark (held or not): the installer is run again. The
    # window between mark and hold is among the cuts.
    found = cut_first_install(FIRST_INSTALL_STEPS)
    assert found >= {(False, False, None), (True, False, None), (True, True, None)}
    assert {answer for _, _, answer in found} == {None}
    assert all(marked for marked, held, _ in found if held)


def test_a_hold_placed_before_the_mark_would_ask_for_help():
    # The order the test above checks matters: the other order leaves a
    # bare hold, which no run can tell from a held, installed host.
    hold_first = (FIRST_INSTALL_STEPS[1], FIRST_INSTALL_STEPS[0])
    refusals = [
        answer
        for marked, held, answer in cut_first_install(hold_first)
        if held and not marked
    ]
    assert refusals
    assert all("Stop here and ask for help" in answer for answer in refusals)


NEVER_FIRST_MARKS = [
    lambda h: h.plant(paths.SNAPSHOT, b"SQLite format 3\x00"),
    lambda h: h.plant(paths.ROLLBACK_DIR / "copy.sqlite3", b"x"),
    lambda h: h.plant(paths.ROLLBACK_DIR, b"not a directory"),
    lambda h: h.plant(paths.CHANGING, b"{"),
    lambda h: h.plant(paths.FILES.handoff, b"{}\n"),
    lambda h: h.plant(paths.SNAPSHOT_FOR, b"{}\n"),
    lambda h: h.plant(paths.SNAPSHOT_NEW, b""),
    lambda h: h.plant_dir(paths.SNAPSHOT_WORK),
]


@pytest.mark.parametrize("mark", NEVER_FIRST_MARKS)
@pytest.mark.parametrize(
    ("held", "words"),
    [(False, "this is not a first install"), (True, "Stop here and ask for help")],
)
def test_what_a_first_install_never_makes_still_marks_an_installation(
    mark, held, words
):
    # A snapshot, a rollback copy or an update's record says Sync was
    # installed before, so the mark cannot be trusted (R-REF-2).
    host, store = machine()
    begin(store)
    if held:
        state.place_hold(store)
    mark(host)
    with pytest.raises(state.Refused, match=words):
        state.installed_state(store)


@pytest.mark.parametrize("content", [b"", b"{", b"[]\n", b"{}\n"])
def test_saved_answers_that_cannot_be_read_are_never_taken_for_either(content):
    host, store = machine()
    host.plant(paths.FILES.answers, content)
    with pytest.raises(state.Refused, match="Stop here and ask for help"):
        state.installed_state(store)
    # With state.json there, nothing depends on them.
    write_state(store, CURRENT)
    assert state.installed_state(store) == CURRENT


@pytest.mark.parametrize("number", [errno.EIO, errno.EACCES, errno.ENOTDIR])
@pytest.mark.parametrize(
    ("reader", "path"),
    [(state.read_state, paths.STATE), (state.read_record, paths.CHANGING)],
)
def test_a_file_that_cannot_be_looked_at_is_refused(reader, path, number):
    host, store = machine()
    host.failures[0] = OSError(number, os.strerror(number))
    with pytest.raises(state.Refused) as raised:
        reader(store)
    assert str(raised.value).startswith(
        f"{path} cannot be used: it cannot be looked at ({os.strerror(number)})"
    )
    assert host.operations[0] == ("fs_lstat", path)


def test_a_state_directory_replaced_by_a_file_is_refused_not_absent():
    host = SyncHost()
    host.plant(paths.STATE_DIR, b"not a directory")
    with pytest.raises(state.Refused, match="it cannot be looked at"):
        state.installed_state(host.durable())


# The record of an unfinished change (R-DUR-14, R-REF-3).


@pytest.mark.parametrize("record", [UPGRADE, {**UPGRADE, "added_later": 1}])
def test_a_record_of_the_shared_form_is_read(record):
    host, store = machine()
    write_record(store, record)
    assert state.read_record(store) == record
    assert host.stat(paths.CHANGING) == ("file", 0o600, 0, 0)


def bad_record(why, **change):
    """A pytest param: UPGRADE with fields changed (... removes one)."""
    fields = {k: v for k, v in {**UPGRADE, **change}.items() if v is not ...}
    return pytest.param(fields, why, id=why)


# The form's own tests are the shared module's: here, that Sync's reader
# holds a record to it, the bash branch's first install included, which
# went from no release.
BAD_RECORDS = [
    bad_record("to_image is missing or not text", to_image=...),
    bad_record("from_release is missing or not text", from_release=None),
    bad_record("stage is not one of barrier, backup, change", stage=...),
]


@pytest.mark.parametrize(("record", "why"), BAD_RECORDS)
def test_a_record_out_of_form_is_refused_naming_the_way_out(record, why):
    host, store = machine()
    host.plant(paths.CHANGING, dumped(record))
    with pytest.raises(state.Refused) as raised:
        state.read_record(store)
    assert str(raised.value) == (
        f"{paths.CHANGING} cannot be used: {why}. It records a change of "
        "release that did not finish, so Sync's database may be the newer "
        f"release's already, though {paths.STATE} names the older. Nothing was "
        "changed. Do not move or remove that file: without it the older release "
        "could be started on the newer database. Stop here and ask for help: "
        f"{state.HELP}. Have ready: {state.COLLECT}"
    )


def test_a_damaged_record_is_never_to_be_moved_aside():
    # Without it, the hold and state.json look like a repair cut short, and a
    # repair starts the release that state.json names, the older one.
    host, store = machine()
    write_current(store)
    host.plant(paths.SNAPSHOT, b"SQLite format 3\x00")
    host.plant(paths.CHANGING, b"")
    state.place_hold(store)
    with pytest.raises(state.Refused) as raised:
        state.unfinished(store)
    said = str(raised.value)
    assert "sudo mv" not in said and "installer" not in said
    assert "Do not move or remove that file" in said and state.HELP in said
    # What who helps needs holds no secret.
    asked = said.split("Have ready: ")[1]
    for secret in (paths.KEYRING, paths.SYNC_YAML, paths.FILES.answers):
        assert str(secret) not in asked
    assert "Never send a key" in asked


@pytest.mark.parametrize(("content", "why"), BAD_FILES)
def test_a_damaged_record_is_refused_never_taken_for_none(content, why):
    host, store = machine()
    host.plant(paths.CHANGING, content)
    with pytest.raises(state.Refused, match=f"cannot be used: {why}"):
        state.read_record(store)


def test_no_record_is_no_unfinished_change():
    host, store = machine()
    assert state.read_record(store) is None


# The start hold.


def test_the_hold_is_placed_atomically_and_lifted_durably():
    host, store = machine()
    assert state.held(store) is False
    state.place_hold(store)
    assert state.held(store) is True
    assert host.read(paths.HOLD) == state.HOLD_TEXT
    assert {r.read(paths.HOLD) for r in host.reboots()} == {state.HOLD_TEXT}
    # Placed again (an earlier run's): written and flushed again.
    count = len(host.operations)
    state.place_hold(store)
    assert ("fs_flush", paths.STATE_DIR) in host.operations[count:]
    state.lift_hold(store)
    assert state.held(store) is False
    assert {r.read(paths.HOLD) for r in host.reboots()} == {None}


@pytest.mark.parametrize(
    "plant",
    [
        lambda h: h.plant(paths.HOLD, b""),
        lambda h: h.plant_dir(paths.HOLD),
        lambda h: h.plant_link(paths.HOLD, "/nowhere"),
    ],
)
def test_anything_at_the_holds_name_holds_sync(plant):
    host, store = machine()
    plant(host)
    assert state.held(store) is True


# The pending list (R-DUR-19, R-DUR-3).


@pytest.mark.parametrize("action", [state.place_hold, state.lift_hold])
def test_a_directory_at_the_holds_name_is_refused_naming_it(action):
    host, store = machine()
    host.plant_dir(paths.HOLD)
    count = len(host.operations)
    with pytest.raises(state.Refused, match=f"{paths.HOLD} is a directory"):
        action(store)
    assert host.operation_names()[count:] == ["fs_lstat"]
    assert state.held(store) is True


def test_no_list_is_nothing_pending():
    host, store = machine()
    assert state.read_pending(store) == ()


def test_the_list_is_recorded_in_order_and_cleared_one_by_one():
    host, store = machine()
    state.record_pending(store, ["restart", "daemon-reload"])
    assert host.read(paths.PENDING) == b"daemon-reload\nrestart\n"
    assert state.read_pending(store) == ("daemon-reload", "restart")
    state.clear_pending(store, "daemon-reload")
    assert host.read(paths.PENDING) == b"restart\n"
    assert state.read_pending(store) == ("restart",)
    # The list goes with its last item, durably: never left empty.
    state.clear_pending(store, "restart")
    assert host.read(paths.PENDING) is None
    assert {r.read(paths.PENDING) for r in host.reboots()} == {None}
    assert state.read_pending(store) == ()


@pytest.mark.parametrize(
    "plant",
    [
        lambda h: h.plant(paths.PENDING, b""),
        lambda h: h.plant(paths.PENDING, b"restart"),
        lambda h: h.plant(paths.PENDING, b"restar"),
        lambda h: h.plant(paths.PENDING, b"\n"),
        lambda h: h.plant(paths.PENDING, b"restart\nrestart\n"),
        lambda h: h.plant(paths.PENDING, b"reload\n"),
        lambda h: h.plant(paths.PENDING, b"restart \n"),
        lambda h: h.plant(paths.PENDING, b"\xffrestart\n"),
        lambda h: h.plant(paths.PENDING, b"restart\n", uid=1000),
        lambda h: h.plant(paths.PENDING, b"restart\n", mode=0o666),
        lambda h: h.plant_dir(paths.PENDING),
        lambda h: h.plant_link(paths.PENDING, "/nowhere"),
        lambda h: h.plant(paths.PENDING, b"restart\n" * records.LIMIT),
    ],
)
def test_a_list_that_cannot_be_read_is_everything_pending(plant):
    host, store = machine()
    plant(host)
    assert state.read_pending(store) == state.PENDING_ITEMS


def test_clearing_an_unreadable_list_writes_the_rest_of_everything():
    host, store = machine()
    host.plant(paths.PENDING, b"")
    state.clear_pending(store, "daemon-reload")
    assert host.read(paths.PENDING) == b"restart\n"


def test_an_empty_list_is_never_written():
    host, store = machine()
    state.record_pending(store, ["restart"])
    state.record_pending(store, [])
    assert host.read(paths.PENDING) is None
    assert "fs_create" not in host.operation_names()[-2:]


def test_an_unknown_item_is_refused_before_anything_is_written():
    host, store = machine()
    with pytest.raises(ValueError, match="not a pending item"):
        state.record_pending(store, ["restart", "reboot"])
    state.record_pending(store, ["restart"])
    count = len(host.operations)
    with pytest.raises(ValueError, match="not a pending item: 'reload'"):
        state.clear_pending(store, "reload")
    assert len(host.operations) == count
    assert state.read_pending(store) == ("restart",)


def test_items_may_be_given_once_through():
    host, store = machine()
    state.record_pending(store, (item for item in ["restart", "daemon-reload"]))
    assert host.read(paths.PENDING) == b"daemon-reload\nrestart\n"


def test_each_state_file_is_in_the_table_of_files_written_atomically():
    # R-DUR-26 sweeps the table's names only.
    for path in (*paths.FILES.written, paths.HOLD, paths.PENDING, paths.EVENT):
        assert path in paths.WRITTEN_ATOMICALLY


def test_cosign_is_in_the_table_in_a_directory_the_installer_trust_checks():
    # R-DUR-23: its temporary file, a power cut's or a killed download's
    # leftover, is swept by its name (R-DUR-26).
    assert paths.COSIGN in paths.WRITTEN_ATOMICALLY
    assert paths.COSIGN.parent == paths.LIB_DIR and paths.LIB_DIR in paths.OWN_DIRS


# R-DUR-26's sweep.

SBIN = paths.HOST_COMMAND.parent


def sweep(store):
    """What ``Installer.sweep`` does, with no run around it: remove the
    regular leftovers ``state.leftovers`` finds, each checked; return
    those removed."""
    regular, _ = state.leftovers(store)
    return [leftover for leftover in regular if store.remove_leftover(leftover)]


def swept_machine():
    """A host with every directory of paths' table, holding the leftovers
    of each name's atomic writes and, beside them, what is not one."""
    host, store = machine()
    host.plant_dir(SBIN)
    host.plant_dir(paths.LOG_DIR)
    ours = []
    for number, path in enumerate(sorted(paths.WRITTEN_ATOMICALLY), start=101):
        for token_ in (token(number), "abcdef0123456789"):
            leftover = path.parent / f".{path.name}.{token_}.tmp"
            host.plant(leftover, b"half")
            ours.append(leftover)
    host.plant(paths.STATE, dumped(CURRENT))
    return host, store, ours


NOT_OURS = [
    # The wrong token: length or case.
    lambda h: h.plant(paths.STATE_DIR / f".state.json.{token(1)[1:]}.tmp"),
    lambda h: h.plant(paths.STATE_DIR / f".state.json.{token(1)}0.tmp"),
    lambda h: h.plant(paths.STATE_DIR / ".state.json.ABCDEF0123456789.tmp"),
    # A name not in the table, or a leftover's beside the wrong directory.
    lambda h: h.plant(paths.STATE_DIR / f".snapshot.sqlite3.{token(1)}.tmp"),
    lambda h: h.plant(paths.STATE_DIR / f".install.log.{token(1)}.tmp"),
    lambda h: h.plant(paths.LOG_DIR / f".state.json.{token(1)}.tmp"),
    lambda h: h.plant(SBIN / f".changing.{token(1)}.tmp"),
    lambda h: h.plant(SBIN / f".cosign.{token(1)}.tmp"),
    lambda h: h.plant(paths.LIB_DIR / ".cosign.tmp"),
    # Not a regular file.
    lambda h: h.plant_dir(paths.STATE_DIR / f".state.json.{token(9)}.tmp"),
    lambda h: h.plant_fifo(paths.STATE_DIR / f".changing.{token(9)}.tmp"),
    lambda h: h.plant_link(paths.STATE_DIR / f".hold.{token(9)}.tmp", paths.STATE),
    lambda h: h.plant_link(paths.STATE_DIR / f".pending.{token(9)}.tmp", "/nowhere"),
]


def test_the_sweep_removes_every_leftover_of_the_tables_names():
    host, store, ours = swept_machine()
    removed = sweep(store)
    assert sorted(removed) == sorted(ours)
    for leftover in ours:
        assert host.stat(leftover) is None
    assert host.read(paths.STATE) == dumped(CURRENT)
    # Through durable's checked removal only: a lstat before each unlink,
    # and no lock taken (the installer holds the deployment lock).
    names = host.operation_names()
    assert set(names) == {"fs_list", "fs_lstat", "fs_unlink"}
    assert names.count("fs_unlink") == len(ours)
    for index, operation in enumerate(host.operations):
        if operation[0] == "fs_unlink":
            assert host.operations[index - 1] == ("fs_lstat", operation[1])


@pytest.mark.parametrize("plant", NOT_OURS)
def test_the_sweep_removes_nothing_that_is_not_its_own(plant):
    host, store, ours = swept_machine()
    plant(host)
    for leftover in ours:
        host.fs_unlink(leftover)
    before = host.snapshot()
    assert sweep(store) == []
    assert host.snapshot() == before


def test_the_sweep_follows_no_link_to_a_file():
    host, store = machine()
    target = PurePosixPath("/srv/precious")
    host.plant(target, b"keep")
    host.plant_link(paths.STATE_DIR / f".state.json.{token(1)}.tmp", target)
    assert sweep(store) == []
    assert host.read(target) == b"keep"
    assert host.stat(paths.STATE_DIR / f".state.json.{token(1)}.tmp")[0] == "link"


def test_the_sweep_follows_no_link_to_a_directory():
    host, store = machine()
    elsewhere = PurePosixPath("/srv/elsewhere")
    host.plant(elsewhere / f".parishkit-sync.{token(1)}.tmp", b"keep")
    host.plant_dir(SBIN.parent)
    host.plant_link(SBIN, elsewhere)
    with pytest.raises(state.Unlisted) as raised:
        sweep(store)
    assert (raised.value.path, raised.value.error.errno) == (SBIN, errno.ELOOP)
    assert host.names(elsewhere) == [f".parishkit-sync.{token(1)}.tmp"]


def test_the_sweep_lists_nothing_through_a_directory_replaced_by_a_file():
    # Any error listing a table's directory reaches the caller (task 7.1
    # refuses it, naming the path), never passed over.
    host, store = machine()
    host.plant(SBIN, b"not a directory")
    with pytest.raises(state.Unlisted) as raised:
        sweep(store)
    assert (raised.value.path, raised.value.error.errno) == (SBIN, errno.ENOTDIR)


def failing(host, primitive, path, error):
    """Make the fake host's ``primitive`` raise ``error`` for ``path``
    alone, before it is counted, as the real call would fail."""
    real = getattr(host, primitive)

    def fails(*arguments):
        """Fail for ``path``; otherwise the real primitive."""
        if arguments[0] == path:
            raise error
        return real(*arguments)

    setattr(host, primitive, fails)


def test_the_first_pass_lists_each_directory_once_and_removes_nothing():
    # B-24: the state directory holds four of the table's names.
    host, store, ours = swept_machine()
    before = host.snapshot()
    assert state.leftovers(store) == (sorted(ours), [])
    listed = [
        operation[1] for operation in host.operations if operation[0] == "fs_list"
    ]
    assert listed == sorted({path.parent for path in paths.WRITTEN_ATOMICALLY})
    assert host.snapshot() == before


def test_what_is_at_a_leftovers_name_but_no_regular_file_is_found_and_left():
    host, store, ours = swept_machine()
    for plant in NOT_OURS[-4:]:
        plant(host)
    regular, other = state.leftovers(store)
    assert regular == sorted(ours)
    assert [path.name for path in other] == [
        f".{name}.{token(9)}.tmp" for name in ("changing", "hold", "pending")
    ] + [f".state.json.{token(9)}.tmp"]
    assert sweep(store) == sorted(ours)
    assert all(host.stat(path) is not None for path in other)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO, errno.ENOTDIR])
def test_a_directory_that_cannot_be_listed_stops_the_sweep_before_any_removal(code):
    # /usr/local/lib/parishkit-sync and /usr/local/sbin are listed
    # first; their leftovers stay, since the state directory, listed
    # after them, fails.
    host, store, ours = swept_machine()
    failing(host, "fs_list", paths.STATE_DIR, OSError(code, os.strerror(code)))
    with pytest.raises(state.Unlisted) as raised:
        sweep(store)
    assert (raised.value.path, raised.value.error.errno) == (paths.STATE_DIR, code)
    assert all(host.stat(leftover) is not None for leftover in ours)


def test_a_leftover_that_cannot_be_looked_at_stops_the_sweep_naming_it():
    host, store, ours = swept_machine()
    last = sorted(ours)[-1]
    failing(host, "fs_lstat", last, OSError(errno.EIO, "Input/output error"))
    with pytest.raises(state.Unlisted) as raised:
        sweep(store)
    assert (raised.value.path, raised.value.error.errno) == (last, errno.EIO)
    assert str(raised.value) == f"{last}: Input/output error"
    assert all(host.stat(leftover) is not None for leftover in ours)


def test_a_leftover_gone_by_its_look_is_passed_over():
    # L9: as a missing directory is; nothing else could tell it apart.
    host, store, ours = swept_machine()
    last = sorted(ours)[-1]
    failing(host, "fs_lstat", last, FileNotFoundError(errno.ENOENT, "No such file"))
    assert state.leftovers(store) == (sorted(ours)[:-1], [])


def test_a_table_directory_not_trust_checked_is_refused_before_any_listing(
    monkeypatch,
):
    host, store, ours = swept_machine()
    extra = PurePosixPath("/usr/local/bin/cosign")
    monkeypatch.setattr(paths, "WRITTEN_ATOMICALLY", {*paths.WRITTEN_ATOMICALLY, extra})
    with pytest.raises(state.Unswept) as raised:
        state.leftovers(store)
    assert raised.value.directory == extra.parent
    assert host.operations == []
    # A test's own table, over a real disk, is not paths' and passes.
    assert state.leftovers(store, {extra}) == ([], [])


def test_the_sweep_passes_over_missing_directories():
    host = SyncHost()
    assert sweep(host.durable()) == []


@pytest.mark.parametrize("path", sorted(paths.WRITTEN_ATOMICALLY))
def test_the_sweep_reaches_each_name_in_the_table(path):
    host, store = machine()
    leftover = path.parent / durable.TEMPORARY.format(name=path.name, token=token(3))
    host.plant(leftover)
    assert sweep(store) == [leftover]


def test_the_sweep_leaves_a_write_power_cut_left_whole():
    # A power cut mid-write of state.json; after the reboot the sweep
    # removes the temporary, and state.json is the old one, whole.
    host, store = machine()
    write_state(store, CURRENT)
    host.cut_at = len(host.operations) + 3
    with pytest.raises(PowerCut):
        write_state(store, {**CURRENT, "turn_used": "x"})
    for rebooted in host.reboots():
        rebooted_store = rebooted.durable()
        sweep(rebooted_store)
        assert rebooted.names(paths.STATE_DIR) == ["state.json"]
        assert state.read_state(rebooted_store) == CURRENT


def test_what_cannot_be_looked_at_counts_as_there():
    # A hold or mark that lstat cannot see is taken as present: missing
    # one would start Sync, or take an installed host for a first install.
    host, store = machine()
    host.failures[0] = PermissionError(errno.EACCES, "Permission denied")
    assert state.held(store) is True
    assert state.present(store, paths.SNAPSHOT) is False


def test_the_shared_updaters_records_are_ones_syncs_readers_accept():
    # HT-R-019: one protocol over Sync's state files. A first install's
    # state.json, all of it, and an update's over it, every other field
    # kept; and the record of that change (UPGRADE).
    updater = {"release": RELEASE, "sha256": "0" * 64}
    for begun in ({}, {**CURRENT, "updater": updater}):
        fields, _ = statefiles.succeeded(begun, AFTER, release.PRODUCT.image_field)
        host, store = machine()
        write_state(store, {"updater": updater, **fields})
        assert state.installed_state(store) == {
            "release": "sync-v1.3.0",
            "version": "1.3.0",
            "sync_image": OTHER_IMAGE,
            "caddy_image": TAGGED,
            "updater": updater,
        }
