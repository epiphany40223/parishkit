"""Tier L: a fingerprint read and its differences in words (``host.schema``,
HT-R-042), and ``parishkit-stewardship-update --check-schema`` against the
fake host (``StewardshipHost``).

test_change.py has the comparisons of an update run.
"""

import json

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakeprogram import Outcome
from hosttools.imports import SOURCE

from parishkit import schema_fingerprint
from parishkit.hosttools import hooks, releases, statefiles
from parishkit.hosttools.supervise import Call, Interrupted, Unfinished
from parishkit.stewardship.host import (
    change,
    docker,
    paths,
    programs,
    published,
    schema,
)
from parishkit.stewardship.host import update as tool

from .fakedocker import SCHEMA
from .test_before import NEXT, OWN, RUNNING, STATE, server
from .test_change import release_of
from .test_update import fingerprint, publish_fingerprint, started

A, B = "a" * 64, "b" * 64


def test_every_kind_has_words_and_the_statuses_are_the_applications():
    assert tuple(schema.KINDS) == schema_fingerprint.KIND_ORDER
    # Read, not imported: that module loads the database's library.
    image = (SOURCE / "parishkit/stewardship/schema_read.py").read_text()
    named = (
        f"\nEQUAL, REFUSED, DIFFERENT = 0, {change.REFUSED_STATUS}, {tool.DIFFERS}\n"
    )
    assert named in image and f'"{change.NOT_READ.rstrip()}' in image


def test_what_the_application_writes_is_read_as_it_was_made():
    made = schema_fingerprint.build(
        product="stewardship",
        release="1.60.0",
        engine="postgresql",
        engine_version="18.7",
        objects=SCHEMA,
    )
    text = schema_fingerprint.render(made)
    assert schema.document(text.encode(), "1.60.0") == made
    assert schema.count(made) == 3


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"format": "another"}, "not a schema fingerprint"),
        ({"format_version": 2}, "another format version"),
        ({"format_version": True}, "no format version"),
        ({"more": 1}, "header is malformed"),
        ({"engine_version": 18}, "header is malformed"),
        ({"product": "sync"}, "its product is sync, not stewardship"),
        ({"engine": "other"}, "its engine is other"),
        ({"release": "1.59.0"}, "its release is 1.59.0, not 1.60.0"),
        ({"objects": []}, "objects are malformed"),
        ({"objects": {"columns": []}}, "objects are malformed"),
        ({"objects": {"columns": {"a": "short"}}}, "objects are malformed"),
        ({"objects": {}}, "it names no object"),
        ({"objects": {"rules": {}}}, "it names no object"),
    ],
)
def test_one_that_is_not_this_releases_is_refused(fields, why):
    with pytest.raises(ValueError, match=why):
        schema.document(fingerprint("1.60.0", **fields), "1.60.0")


@pytest.mark.parametrize("data", [b"", b"[]", b"\xff", b'{"a": 1, "a": 1}'])
def test_one_that_is_no_document_is_refused(data):
    with pytest.raises(ValueError):
        schema.document(data, "1.60.0")


def test_two_known_formats_are_each_read_and_never_compared(monkeypatch):
    # The updater of a release that raises the format reads the release
    # before too (#3591).
    monkeypatch.setattr(schema_fingerprint, "KNOWN_VERSIONS", (1, 2))
    old, new = (
        schema.document(fingerprint("1.60.0", format_version=n), "1.60.0")
        for n in (1, 2)
    )
    assert schema.differences(old, old) == schema.differences(new, new) == []
    with pytest.raises(ValueError, match="another format version"):
        schema.differences(old, new)


def test_the_differences_are_in_words_and_in_the_applications_order():
    expected = {
        "policies": {"p": A},
        "columns": {"t.gone": A, "t.same": A, "t.other": A},
        "zebra": {"z": A},
    }
    live = {
        "columns": {"t.same": A, "t.other": B, "t.new": B},
        "migrations": {"stewardship.0002_x": B},
        "aardvark": {"a\x1b[2J": B},
    }
    release, database = (
        schema.document(fingerprint("1.60.0", each), "1.60.0")
        for each in (expected, live)
    )
    assert schema.differences(release, database) == [
        f"In the database only: applied migration stewardship.0002_x (found {B}).",
        f"Missing from the database: column t.gone (expected {A}).",
        f"In the database only: column t.new (found {B}).",
        f"Different in the database: column t.other (expected {A}, found {B}).",
        f"Missing from the database: row policy p (expected {A}).",
        f"In the database only: aardvark a\\x1b[2J (found {B}).",
        f"Missing from the database: zebra z (expected {A}).",
    ]
    assert schema.differences(database, database) == []


def test_only_the_first_differences_are_named():
    said = []
    published.name_differences(said.append, [str(n) for n in range(53)])
    assert len(said) == 51 and said[-1] == "And 3 more, not named here."
    said.clear()
    published.name_differences(said.append, [str(n) for n in range(50)])
    assert len(said) == 50


@pytest.fixture
def host():
    """A server that runs 1.60.0 and is set up for updates."""
    found = server()
    found.plant_dir(paths.LIB_DIR.parent)
    found.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    found.plant_dir(paths.STATE_DIR, mode=0o700)
    statefiles.write_state(found.durable(), paths.FILES, STATE)
    release_of(found, "1.60.0", OWN)
    return found


def compared(host):
    """Run ``--check-schema``; return its status and lines. Whatever it
    finds, nothing changed: neither the services nor the updater's records,
    and nothing is left."""
    before = dict(host.docker.running), host.read(paths.FILES.state)
    kept = host.names(paths.STATE_DIR)
    status, out, errors = started(host, "--check-schema", check=docker.reading)
    assert (dict(host.docker.running), host.read(paths.FILES.state)) == before
    assert host.names(paths.STATE_DIR) == kept
    assert host.stat(paths.WORK_DIR) is None and not host._handles
    # Every call it made is one that mode's check lets through.
    allowed = {"is-active", "ps", "inspect", "rm", "compose ls", "schema"}
    assert set(host.docker.done) <= allowed
    return status, (out + errors).splitlines()


BEGINS = (
    f"Comparing the database's schema with the one {RUNNING.tag}, which runs, says "
    "it should have. This changes nothing."
)


def test_a_database_that_matches(host):
    assert compared(host) == (
        0,
        [BEGINS, f"The database matches {RUNNING.tag}: all 3 objects."],
    )
    assert host.docker.read_by == [OWN]
    # cosign has a minute for the fingerprint, its own limit for the record.
    path = str(paths.WORK_DIR / releases.FINGERPRINT)
    (asked,) = [call for call in host.calls if call.limit == 60 and path in call.argv]
    assert asked.argv[0].endswith("cosign") or asked.program_fd is not None


def test_a_database_that_differs_names_each_difference(host):
    host.docker.schema = SCHEMA | {"indexes": {"by_hand": A}}
    status, lines = compared(host)
    assert status == 3
    assert lines == [
        BEGINS,
        f"In the database only: index by_hand (found {A}).",
        f"The database differs from {RUNNING.tag}: 1 difference, named above. This "
        "changed nothing. If somebody here changed the database by hand, have "
        "them undo exactly that; if a guide's step was left half done, finish it; "
        "change nothing else in it (the deployment runbook, When the database "
        "differs from its release). Report what nobody here made at "
        f"{tool.release.REPORT}. That page is public: look first, and "
        "leave out any name that a person at your parish made. While they differ, "
        "an update is refused with the site up, unless the release it installs "
        "accepts this; its last line says how to make it all the same.",
    ]


# Names of 1.56.0's, by kind: some hold exactly a token's 43 characters, and
# the function's is its longest.
LONG = "stewardship_family_test_names_export_snapshot"
NAMES = {
    "migrations": [
        "account.0003_alter_emailaddress_create_unique_verified_email",
        f"stewardship.0400_{'a_name_of_a_token_s_length_with_its_number'[:38]}",
    ],
    "columns": ["stewardship_fact_verification_request.timezone_configuration_id"],
    "constraints": [
        f"{LONG}.stewardship_family_test_names_export__configuration_id_not_null",
        "stewardship_campaign_control.stewardship_campaign_control_request_id_key",
    ],
    "indexes": ["stewardship_campaign_control_request_id_key"],
    "functions": [
        "stewardship_due_work_since_v1(previous_signal text, previous_observed "
        "timestamp with time zone, previous_start timestamp with time zone, "
        "previous_since timestamp with time zone, signal text, scan_start "
        "timestamp with time zone, instant timestamp with time zone)",
        "stewardship_campaign_control_request_id_key(signal text)",
    ],
}


def test_every_objects_name_comes_whole_to_the_terminal_and_the_log(host):
    named = {kind: dict.fromkeys(names, A) for kind, names in NAMES.items()}
    token = "stewardship-" + "Aa1_" * 7 + "xyz"
    assert paths.TOKEN.fullmatch(token)
    named["indexes"][token] = A
    host.docker.schema = SCHEMA | named
    status, lines = compared(host)
    log = host.read(paths.UPDATE_LOG).decode()
    assert status == 3
    for name in [name for names in NAMES.values() for name in names]:
        assert any(f" {name} (found " in line for line in lines), name
        assert f" {name} (found " in log
    # A token is still removed, also as a name or beside one.
    assert token not in log and token not in "".join(lines)
    assert f"In the database only: index [secret removed] (found {A})." in lines


def no_state(host):
    """No state.json."""
    host.durable().remove(paths.FILES.state)


def damaged(host):
    """A state.json that is none."""
    host.place(paths.FILES.state, b"{", truncate=True)


def another_image(host):
    """The web service runs another image than the record names."""
    host.docker.running["web"] = NEXT


def no_fingerprint(host):
    """The release published none."""
    url = releases.asset_url(RUNNING.tag, releases.FINGERPRINT)
    host.curl.defaults[url] = scripted(code=b"404", status=22)


def forged(host):
    """The release's fingerprint is another's."""
    publish_fingerprint(host, "1.60.0", data=fingerprint("1.59.0"))


def scripted_end(kind, outcome):
    """A call of Docker that ends so."""
    return lambda host: host.docker.ends.update({kind: outcome})


NOT_COMPARED = {
    "no state": (no_state, "state.json is missing: this server is not set up"),
    "damaged": (damaged, "state.json cannot be used: "),
    "Docker stopped": (
        lambda host: setattr(host.docker, "unit", "inactive"),
        "docker is not running (docker.service is inactive)",
    ),
    "web down": (lambda host: host.docker.running.pop("web"), "web"),
    "another image": (another_image, f"web runs another image ({NEXT}), not the one"),
    "no command": (
        scripted_end("schema", Outcome(2, b"error: invalid command; choose\n")),
        "the release's image does not have the command",
    ),
    "a hang": (
        scripted_end("schema", Outcome(-15, timed_out=True)),
        "the live schema was not read: ",
    ),
    "no fingerprint": (no_fingerprint, "schema-fingerprint.json"),
    "another's": (forged, "its release is 1.59.0, not 1.60.0"),
}


@pytest.mark.parametrize(("breaks", "why"), NOT_COMPARED.values(), ids=NOT_COMPARED)
def test_whatever_stops_the_comparison_ends_it_with_status_1(host, breaks, why):
    breaks(host)
    status, lines = compared(host)
    assert status == 1
    assert "Not compared: " in lines[-1] and why in lines[-1], lines


def test_a_stopped_docker_is_asked_nothing(host):
    host.docker.unit = "inactive"
    compared(host)
    assert host.docker.done == ["is-active"]


def test_an_update_that_did_not_finish_is_said(host):
    record = {"from": {"release": RUNNING.tag}}
    host.place(paths.FILES.changing, json.dumps(record).encode(), fresh=True)
    status, lines = compared(host)
    said = "An update of this server did not finish"
    assert status == 0 and lines[1].startswith(said)
    # With a difference: that update first, and nothing to report yet.
    host.docker.schema = SCHEMA | {"indexes": {"by_hand": A}}
    status, lines = compared(host)
    assert status == 3 and lines[1].startswith(said)
    assert lines[-1].endswith(
        "Do not change the database yourself. Finish that update first (the "
        "deployment runbook, On a server with the updater), then run this again."
    )
    assert "Report" not in lines[-1]


def test_a_signal_ends_it(host):
    host.docker.ends["schema"] = Outcome(raises=Interrupted(15))
    status, lines = compared(host)
    assert status != 0 and lines[-1].startswith("Stopped by signal 15")


def test_a_reading_that_cannot_be_stopped_ends_it(host):
    host.docker.ends["schema"] = Outcome(raises=Unfinished("the reading"))
    assert compared(host)[0] == 1
    assert host.docker.done[-1] == "schema"


def test_it_works_alone(host):
    status, _, errors = started(host, "--check-schema", "--now", check=docker.reading)
    assert status == 64 and "--check-schema takes no other argument" in errors
    assert host.calls == []


def test_its_check_of_every_call_lets_nothing_change_the_site():
    where = {"project": "parish", "compose": "/srv/app/compose.yaml"}
    stops = docker.argv("stop", **where)
    assert docker.holds(stops)
    for argv, given in (
        (stops, {}),
        (docker.argv("awake"), {"silent": True}),
        (docker.argv("projects"), {"env": (("A", "b"),)}),
    ):
        with pytest.raises(programs.Unsafe):
            docker.reading(Call("x", argv, 5, 1, **given))
    for name in ("awake", "projects", "remove"):
        docker.reading(Call("x", docker.argv(name), 5, 1))


def test_a_reading_that_is_no_text_is_compared_with_no_download_unless_read():
    # What was not read is said as it is, before GitHub is asked anything.
    target = hooks.Release("stewardship-v1.60.0", "1.60.0", OWN)
    assert published.Releases().compared(target, "it was not read") == "it was not read"
