"""The shared updater's own files, on the fake host (tier L).

``statefiles`` writes and reads ``state.json`` (HT-R-033), the
``changing`` record (HT-R-046), the ``handoff`` record (HT-R-051) and the
status file (HT-R-031): each read back as a reader reads it, each field
it does not know kept, so an older updater reads what a newer one wrote.
"""

import pytest

from parishkit.hosttools import statefiles

from .fakeproduct import FILES, RUNNING, TARGET, UPDATER, installed

HANDOFF = {
    "run": "run-1",
    "time": "2026-12-19T03:00:00Z",
    "options": {"now": True, "to": "example-v1.1.0"},
    "target": {"release": "example-v1.1.0", "sha256": "d" * 64},
    "from": {"release": "example-v1.0.0", "sha256": "e" * 64},
    "to": UPDATER,
    "pid": 4321,
    "start_time": 777,
    "locks": [3, 4, 5],
}
CHANGING = statefiles.changing_record("run-1", RUNNING, TARGET, "2026-12-19T03:00:00Z")


def test_the_hand_off_record_keeps_its_numbered_form_and_unknown_fields():
    host = installed()
    store = host.durable()
    statefiles.write_handoff(store, FILES, {**HANDOFF, "added_later": 1})
    found = statefiles.read_handoff(store, FILES)
    assert found == {"handoff": 1, **HANDOFF, "added_later": 1}
    assert host.stat(FILES.handoff)[1:] == (0o600, 0, 0)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"handoff": 2}, "its hand-off number is not 1"),
        ({"run": ""}, "run is missing"),
        ({"to": {"release": "x", "sha256": "no"}}, "to does not hold a sha256"),
        ({"target": None}, "target does not name a release"),
        ({"options": []}, "options is not a JSON object"),
        ({"locks": [3, 4]}, "three lock descriptors"),
        ({"pid": True}, "three lock descriptors"),
        ({"start_time": -1}, "three lock descriptors"),
    ],
)
def test_a_hand_off_record_of_another_form_is_refused(changes, why):
    host = installed()
    with pytest.raises(ValueError, match=why):
        statefiles.write_handoff(host.durable(), FILES, {**HANDOFF, **changes})
    assert host.read(FILES.handoff) is None


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"stage": "resume"}, "stage is not one of"),
        ({"migrations": "some"}, "migrations is not one of"),
        ({"failed": "no"}, "failed is not true or false"),
        ({"to_release": None}, "to_release is missing"),
        ({"from_image": ""}, "from_image is missing"),
        # A timer run's turn (#3574), when there is one, names a turn.
        ({"turn": ""}, "turn is missing or not text"),
        ({"turn": None}, "turn is missing or not text"),
        # What ``barrier_on`` found (#3574), when it says.
        ({"barrier": None}, "barrier is not true or false"),
    ],
)
def test_a_changing_record_of_another_form_is_never_written(changes, why):
    host = installed()
    with pytest.raises(ValueError, match=why):
        statefiles.write_changing(host.durable(), FILES, {**CHANGING, **changes})
    assert host.read(FILES.changing) is None


def test_state_json_keeps_a_products_fields_and_checks_the_updaters():
    host = installed()
    store = host.durable()
    fields = {"release": "example-v1.0.0", "images": ["x"], "updater": UPDATER}
    statefiles.write_state(store, FILES, fields)
    assert statefiles.read_state(store, FILES) == fields
    with pytest.raises(ValueError, match="updater does not hold a sha256"):
        statefiles.write_state(store, FILES, {**fields, "updater": {"release": "x"}})
    with pytest.raises(ValueError, match="failed does not name"):
        statefiles.write_state(store, FILES, {**fields, "failed": {"release": "x"}})


def test_the_status_file_is_written_whole_with_its_format():
    host = installed()
    store = host.durable()
    statefiles.write_status(store, FILES, {"last_update": {"outcome": "done"}})
    statefiles.write_status(store, FILES, {"last_check": {"result": "deferred"}})
    found = statefiles.read_status(store, FILES)
    assert found == {
        "format": statefiles.STATUS_FORMAT,
        "last_check": {"result": "deferred"},
    }
    assert host.stat(FILES.status)[1:] == (0o644, 0, 0)
    statefiles.write_status(store, FILES, {}, gid=33)
    assert host.stat(FILES.status)[1:] == (0o640, 0, 33)


def test_only_the_carried_fields_of_this_format_are_carried_over():
    host = installed()
    store = host.durable()
    fields = {"last_update": {"outcome": "done"}, "notified": {"cause": "disk"}}
    fields["policy"] = {"source": "file", "said": None}
    statefiles.write_status(store, FILES, {**fields, "waiting": None})
    assert statefiles.carried(store, FILES) == fields
    # A newer format's, a damaged one or none: nothing.
    host.plant(FILES.status, b'{"format": 2, "last_update": {}}\n')
    assert statefiles.carried(store, FILES) == {}
    host.plant(FILES.status, b"{")
    assert statefiles.carried(store, FILES) == {}
    host.fs_unlink(FILES.status)
    assert statefiles.carried(store, FILES) == {}


def test_success_writes_the_release_and_its_images_and_clears_its_mark():
    mark = {"release": TARGET.tag, "time": "t", "step": "change", "outcome": "x"}
    before = {"release": RUNNING.tag, "install_id": "i", "failed": mark}
    fields, cleared = statefiles.succeeded(before, TARGET, "example_image")
    assert cleared
    assert fields == {
        "release": TARGET.tag,
        "version": TARGET.version,
        "example_image": TARGET.image,
        **TARGET.paired,
        "install_id": "i",
    }
    # Another release's mark stays.
    other = {**before, "failed": {**mark, "release": "example-v9.0.0"}}
    fields, cleared = statefiles.succeeded(other, TARGET, "example_image")
    assert not cleared and fields["failed"]["release"] == "example-v9.0.0"
