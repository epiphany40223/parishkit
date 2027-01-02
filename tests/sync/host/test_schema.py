"""The database's schema against its release's (tier L): the hook that reads it, the
differences in words, and whole updates over the fake host in which it matches, differs
or cannot be compared (HT-R-042 to HT-R-044).

``tests/sync/test_schema_read.py`` has the command itself. No test reaches a real Sync,
Podman, service or server.
"""

import json
from types import SimpleNamespace

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakeprogram import ended

from parishkit import schema_fingerprint
from parishkit.hosttools import releases
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Interrupted, Unfinished
from parishkit.sync.host import oneoff, paths, published, release, schema, state

from . import test_change
from .fakepodman import Outcome
from .test_barrier import Hook, no_such_command, undone
from .test_change import run, updated, updating
from .test_hostfiles import ONE, TWO
from .test_install_setup import mine, running
from .test_update_published import publish, record

A, B = "a" * 64, "b" * 64
SCHEMA = {
    "migrations": {"sync_core.0001_initial": A},
    "relations": {"sync_core_coresettings": A},
    "columns": {"sync_core_coresettings.id": A},
}
BY_HAND = SCHEMA | {"indexes": {"by_hand": A}}


def fingerprint(version, objects=SCHEMA, **fields):
    """What the command of release ``version`` prints, ``fields`` more or in place."""
    header = {"format": "parishkit-schema-fingerprint", "format_version": 1}
    header |= {"product": "sync", "release": version}
    header |= {"engine": "sqlite", "engine_version": "3.46.1"}
    return json.dumps(header | {"objects": objects} | fields).encode()


def published_by(host, target, data=None):
    """Publish ``target``'s fingerprint, signed by its workflow."""
    data = fingerprint(target.version) if data is None else data
    made = {
        releases.FINGERPRINT: data,
        releases.FINGERPRINT_BUNDLE: fakecosign.bundle(
            data, release.SIGNED_BY.identity(target.version)
        ),
    }
    for name, body in made.items():
        host.curl.defaults[releases.asset_url(target.tag, name)] = scripted(body=body)


def live(host, **objects):
    """Have each image's command find these ``objects``, by version, or what the
    releases published."""

    def read(options, command):
        image = host.podman.started[-1][1]
        version = {ONE.image: ONE, TWO.image: TWO}[image].version
        found = objects.get(f"v{version[0]}", SCHEMA)
        return Outcome(0, fingerprint(version, found))

    host.podman.answers["schema-fingerprint"] = read


@pytest.fixture
def host(tmp_path, monkeypatch):
    """ONE installed and running, TWO published, both with their fingerprint."""
    made = updating(tmp_path, monkeypatch)
    for target in (ONE, TWO):
        published_by(made, target)
    live(made)
    return made


# A document, and the words.


def test_what_the_application_writes_is_read_as_it_was_made():
    made = schema_fingerprint.build(
        product="sync",
        release="1.0.0",
        engine="sqlite",
        engine_version="3.46.1",
        objects=SCHEMA,
    )
    text = schema_fingerprint.render(made)
    assert schema.document(text.encode(), "1.0.0") == made and schema.count(made) == 3


def test_every_kind_has_words_in_the_order_of_a_report():
    order = [kind for kind in schema_fingerprint.KIND_ORDER if kind in schema.KINDS]
    assert [*schema.KINDS] == order


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"format_version": 2}, "another format version"),
        ({"product": "stewardship"}, "its product is stewardship, not sync"),
        ({"engine": "postgresql"}, "its engine is postgresql"),
        ({"release": "1.0.1"}, "its release is 1.0.1, not 1.0.0"),
        ({"objects": {"columns": {"a": "short"}}}, "objects are malformed"),
        ({"objects": {"columns": {}}}, "it names no object"),
    ],
)
def test_one_that_is_not_this_releases_is_refused(fields, why):
    with pytest.raises(ValueError, match=why):
        schema.document(fingerprint("1.0.0", **fields), "1.0.0")


def documents(*objects):
    """A document of each."""
    return [schema.document(fingerprint("1.0.0", each), "1.0.0") for each in objects]


def test_the_differences_are_in_words_and_in_order():
    expected, found = documents(
        {"columns": {"t.gone": A, "t.same": A, "t.other": A}, "zebra": {"z": A}},
        {
            "columns": {"t.same": A, "t.other": B, "t.new": B},
            "migrations": {"sync_core.0002_x": B},
            "aardvark": {"a\x1b[2J": B},
        },
    )
    assert schema.differences(expected, found) == [
        f"In the database only: applied migration sync_core.0002_x (found {B}).",
        f"Missing from the database: column t.gone (expected {A}).",
        f"In the database only: column t.new (found {B}).",
        f"Different in the database: column t.other (expected {A}, found {B}).",
        f"In the database only: aardvark a\\x1b[2J (found {B}).",
        f"Missing from the database: zebra z (expected {A}).",
    ]
    assert schema.differences(found, found) == []


def test_only_the_first_differences_are_named():
    said = []
    published.name_differences(said.append, [str(n) for n in range(53)])
    assert len(said) == 51 and said[-1] == "And 3 more, not named here."


# The hook.


def test_the_running_releases_image_reads_it_with_no_network(host):
    hook = Hook(host)
    found = schema.schema_read(hook, ONE)
    assert found["release"] == ONE.version and found["objects"] == SCHEMA
    (call,) = host.calls
    assert ONE.image in call.argv and call.argv[-1] == "schema-fingerprint"
    assert call.argv[call.argv.index("--network") + 1] == "none"
    assert str(paths.KEYRING) not in " ".join(call.argv)
    assert not [name for name in host.podman.containers if oneoff.is_name(name)]


NOT_READ = {
    "no command": (no_such_command(), "has no command that reads"),
    "an error": (
        Outcome(1, b"CommandError: the schema was not read: odd has something\n"),
        "status 1: CommandError: the schema was not read: odd has something",
    ),
    "a hang": (Outcome(-15, timed_out=True, leaves=True), "failed: "),
    "no answer": (Outcome(0, b""), "gave no answer that can be used: "),
    "another's": (Outcome(0, fingerprint("9.9.9")), "its release is 9.9.9, not 1.0.0"),
    "no text": (Outcome(0, b"\xff"), "gave no answer that can be used: "),
    "a broken call": (Outcome(raises=OSError(5, "I/O error")), "failed: I/O error"),
}


@pytest.mark.parametrize(("ends", "why"), NOT_READ.values(), ids=NOT_READ)
def test_what_cannot_be_read_is_said_and_never_fails(host, ends, why):
    host.podman.answers["schema-fingerprint"] = lambda *_: ends
    found = schema.schema_read(Hook(host), ONE)
    assert isinstance(found, str) and why in found
    assert not [name for name in host.podman.containers if oneoff.is_name(name)]


@pytest.mark.parametrize("error", [Interrupted(15), Unfinished("the reading")])
def test_a_signal_and_a_call_that_goes_on_end_it(host, error):
    host.podman.answers["schema-fingerprint"] = lambda *_: Outcome(raises=error)
    with pytest.raises(type(error)):
        schema.schema_read(Hook(host), ONE)
    assert len(host.calls) == 1  # Nothing more is started.


def test_a_one_off_that_stays_is_said_too(host, monkeypatch):
    def stays(*_, **__):
        raise HookFailed("It may still be running. Remove it by hand")

    monkeypatch.setattr(schema.calls.OneOffs, "result", stays)
    assert "Remove it by hand" in schema.schema_read(Hook(host), ONE)


def hangs(host, monkeypatch, removals):
    """Have the reading hang and go on, and as many ``removals`` of it fail; return the
    names that were to be removed."""
    real, asked = host.podman._rm, []
    host.podman.answers["schema-fingerprint"] = lambda *_: Outcome(
        -15, timed_out=True, leaves=True
    )

    def remove(name, call):
        if not oneoff.is_name(name):
            return real(name, call)
        asked.append(name)
        if len(asked) <= removals:
            return ended(Outcome(125, b"Error: the store is locked\n"), call)
        return real(name, call)

    monkeypatch.setattr(host.podman, "_rm", remove)
    return asked


def test_a_reading_that_went_on_is_removed_once_more_before_sync_stops(
    host, monkeypatch
):
    """Else ``quiesce``, and every later run, would refuse for what it left."""
    asked = hangs(host, monkeypatch, 1)
    status, said = run(host)
    assert status == 0 and updated(host), said
    assert "not compared: " in said and "It may still be running" in said
    assert asked[0] == asked[1] and len({*asked}) == 1
    assert not [name for name in host.podman.containers if oneoff.is_name(name)]


def test_one_that_still_cannot_be_removed_is_said_and_stops_the_update(
    host, monkeypatch
):
    files = mine(host)
    asked = hangs(host, monkeypatch, 2)
    status, said = run(host)
    del host.podman.containers[asked[0]]
    assert status != 0 and undone(host, files) is None
    assert said.count("Remove it by hand: ") == 2 and "is still there" in said


# Whole updates.


def test_an_update_compares_both_releases(host):
    status, said = run(host)
    assert status == 0 and updated(host), said
    for target in (ONE, TWO):
        what = f"The database against {target.tag}'s fingerprint"
        assert f"{what}: it matches (3 objects)." in said
    readers = [
        each[1] for each in host.podman.started if each[3] == ("schema-fingerprint",)
    ]
    assert readers == [ONE.image, TWO.image]


def test_a_database_that_differs_is_not_updated_and_sync_goes_on(host):
    files = mine(host)
    live(host, v1=BY_HAND)
    status, said = run(host)
    assert status != 0 and undone(host, files) is None
    assert f"In the database only: index by_hand (found {A})." in said
    assert "1 difference, named in the update log" in said
    assert "public: look first, and leave out any name that a person" in said
    assert "refused before anything stopped" in said and state.HELP in said
    # The way to do it all the same.
    assert f"sudo parishkit-sync-update --now --to {TWO.tag} " in said
    started = {each[3][0] for each in host.podman.started if each[3]}
    assert "backup" not in started and host.stat(paths.SNAPSHOT) is None


def accepts(host, **fields):
    """Have TWO's record accept that one difference, or what ``fields`` make of it."""
    entry = {"release": ONE.tag, "kind": "indexes", "name": "by_hand"}
    entry |= {"expected": None, "live": A, "issue": 7} | fields
    upgrade = {"min_from_version": "0.0.1", "manual_prerequisites": []}
    upgrade["accepted_schema_differences"] = [entry]
    publish(host, TWO, record(TWO, upgrade=upgrade))


def test_a_difference_that_the_new_release_accepts_is_only_logged(host):
    live(host, v1=BY_HAND)
    accepts(host)
    status, said = run(host)
    assert status == 0 and updated(host), said
    assert "Accepted, issue #7. In the database only: index by_hand" in said
    assert f"(3 objects, but for 1 difference that {TWO.tag} accepts)" in said


@pytest.mark.parametrize(
    "fields",
    [{"live": B}, {"name": "another"}, {"release": "sync-v0.9.0"}, {"issue": "seven"}],
    ids=["digest", "name", "release", "form"],
)
def test_only_exactly_what_it_accepts_goes(host, fields):
    live(host, v1=BY_HAND)
    accepts(host, **fields)
    status, said = run(host)
    assert status != 0 and "1 difference, named in the update log" in said
    assert ("is not in a form this updater knows" in said) is ("issue" in fields)


def test_what_the_new_release_made_otherwise_is_only_reported(host):
    """The change has passed its own checks by then, and nothing goes back for it."""
    live(host, v2=BY_HAND)
    status, said = run(host)
    assert status == 0 and updated(host), said
    assert "In the database only: index by_hand" in said
    assert "The update is done: for now this is only reported" in said


def test_what_is_accepted_before_the_change_is_still_reported_after_it(host):
    """The list is of the old release's differences, even if it names the new one."""
    live(host, v2=BY_HAND)
    accepts(host, release=TWO.tag)
    status, said = run(host)
    assert status == 0 and updated(host), said
    assert "Accepted" not in said
    assert "The update is done: for now this is only reported" in said


def missing(host):
    """The release published none."""
    url = releases.asset_url(ONE.tag, releases.FINGERPRINT)
    host.curl.defaults[url] = scripted(code=b"404", status=22)


def another_signed(host):
    """Another workflow signed it."""
    data = fingerprint(ONE.version)
    url = releases.asset_url(ONE.tag, releases.FINGERPRINT_BUNDLE)
    body = fakecosign.bundle(data, "https://example.org/other")
    host.curl.defaults[url] = scripted(body=body)


def no_command(host):
    """The release that runs is older than the command."""
    host.podman.answers["schema-fingerprint"] = no_such_command


NOT_COMPARED = {
    "no command": (no_command, f"{ONE.tag} has no command that reads"),
    "no asset": (missing, releases.FINGERPRINT),
    "another signer": (another_signed, "is not verified as signed"),
    "another's": (
        lambda host: published_by(host, ONE, fingerprint("9.9.9")),
        "its release is 9.9.9, not 1.0.0",
    ),
}


@pytest.mark.parametrize(("breaks", "why"), NOT_COMPARED.values(), ids=NOT_COMPARED)
def test_what_cannot_be_compared_stops_no_update(host, breaks, why):
    breaks(host)
    status, said = run(host)
    assert status == 0 and updated(host), said
    begins = f"The database against {ONE.tag}'s fingerprint: not compared: "
    assert begins in said and why in said
    assert "This does not stop an update" in said


def test_a_signal_during_the_download_ends_the_run(host, monkeypatch):
    files = mine(host)
    source = published.Releases()
    source.run = SimpleNamespace()

    def signal(*_):
        raise Interrupted(15)

    monkeypatch.setattr(
        source, "_resolver", lambda _: SimpleNamespace(fingerprint=signal)
    )
    with pytest.raises(Interrupted):
        source.compared(ONE, *documents(SCHEMA))
    assert mine(host) == files and running(host) == test_change.BOTH
