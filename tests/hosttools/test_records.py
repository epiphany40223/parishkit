"""The tools' JSON records, read strictly and written to be read back
(tier L).

``records`` is every product's (#3528): its reading of a whole file
(R-DUR-3: an empty or cut-short file is damaged, never "none"), its
strict parse and its writer's read-back, over the fake host. Sync's
``tests/sync/host/test_state.py`` holds Sync's files to them too.
"""

from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import records

from .fakehost import FakeHost

DIRECTORY = PurePosixPath("/var/lib/parishkit-example")
RECORD = DIRECTORY / "record"


def machine():
    """A fake host with a state directory, and durable over it."""
    host = FakeHost()
    host.plant_dir(DIRECTORY, mode=0o700)
    return host, host.durable()


def nothing_wrong(fields):
    """A check of a record's fields that finds nothing wrong."""


@pytest.mark.parametrize(
    ("plant", "why"),
    [
        (lambda h: h.plant(RECORD, b""), "it is empty"),
        (lambda h: h.plant(RECORD, b'{"a": 1}'), "it is cut short"),
        (lambda h: h.plant(RECORD, b"{}\n", uid=1000), "it is not root's"),
        (
            lambda h: h.plant(RECORD, b"{}\n", mode=0o666),
            "users other than root may change it",
        ),
        (lambda h: h.plant_dir(RECORD), "it is not a plain file"),
        (lambda h: h.plant_link(RECORD, "/nowhere"), "it is not a plain file"),
        (
            lambda h: h.plant(RECORD, b" " * records.LIMIT + b"{}\n"),
            "it is larger than any file the tools write",
        ),
        (lambda h: h.plant(RECORD, b'{"a": 1, "a": 2}\n'), "a field appears"),
        (lambda h: h.plant(RECORD, b"[]\n"), "checked"),
    ],
)
def test_a_damaged_record_is_never_taken_for_none(plant, why):
    host, store = machine()
    plant(host)

    def checked(fields):
        return None if isinstance(fields, dict) else "checked"

    with pytest.raises(ValueError, match=f"^{why}"):
        records.load(store, RECORD, checked)


def test_a_missing_record_is_none_and_present_says_so():
    host, store = machine()
    with pytest.raises(FileNotFoundError):
        records.load(store, RECORD, nothing_wrong)
    assert records.present(store, RECORD) is False
    host.plant_link(RECORD, "/nowhere")
    assert records.present(store, RECORD) is True


def test_what_is_written_reads_back_and_keeps_unknown_fields():
    host, store = machine()
    fields = {"known": 1, "added_later": {"by": "a newer release"}}
    store.write(RECORD, records.dumped(fields, nothing_wrong))
    assert records.load(store, RECORD, nothing_wrong) == fields


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"x": float("nan")}, "it holds a value JSON does not allow"),
        ({"x": {1, 2}}, "it holds a value JSON cannot hold"),
        ({"x": "y" * records.LIMIT}, "it is larger than any file the tools write"),
        ({"x": 1}, "refused by its check"),
    ],
)
def test_nothing_is_made_that_a_reader_would_refuse(fields, why):
    def checked(found):
        return "refused by its check" if found == {"x": 1} else None

    with pytest.raises(ValueError, match=f"^{why}"):
        records.dumped(fields, checked)
