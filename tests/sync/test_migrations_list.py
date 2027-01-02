"""No migration leaves Sync, or changes, without a word (the deployment spec, Only the
older release can tell a newer database).

A database keeps the row of each migration that it ever had. A release that no longer
knows one would refuse its own database, unless the name is in ``dbcopy.LEFT``."""

import json

import pytest

from parishkit.sync import dbcopy

from . import migrations_list

KEPT = {"sync_old.0001_initial": "a", "sync_core.0001_initial": "b"}


def left():
    return {".".join(pair) for pair in dbcopy.LEFT}


def test_syncs_migrations_are_those_of_the_list():
    # **Never take a line out of the list by hand.** With its migration gone too,
    # nothing here could see it, and the next release would refuse the database of
    # every server that ran it. The tool adds, and ``dbcopy.LEFT`` has what left.
    kept = json.loads(migrations_list.LIST.read_text())
    assert migrations_list.problems(kept, migrations_list.found(), left()) == []
    # It is the whole of what a start and a restore compare with.
    known = {".".join(pair) for pair in dbcopy.this_release().migrations}
    assert known == kept.keys() - left()
    # Packages' too, and no test's own.
    apps = {name.partition(".")[0] for name in kept}
    assert {"auth", "account", "socialaccount", "sessions", "sync_core"} <= apps


@pytest.mark.parametrize(
    ("now", "gone", "says"),
    [
        (KEPT, set(), None),
        ({**KEPT, "sync_new.0001_initial": "c"}, set(), "sync_new.0001_initial is new"),
        ({"sync_core.0001_initial": "b"}, set(), "sync_old.0001_initial is gone"),
        ({"sync_core.0001_initial": "b"}, {"sync_old.0001_initial"}, None),
        (
            {**KEPT, "sync_old.0001_initial": "x"},
            set(),
            "sync_old.0001_initial: edited",
        ),
        (KEPT, {"sync_old.0001_initial"}, "but Sync has it"),
        (KEPT, {"sync_odd.0001_initial"}, "but was never in Sync"),
    ],
)
def test_each_way_to_lose_one_is_seen(now, gone, says):
    found = migrations_list.problems(KEPT, now, gone)
    assert len(found) == (says is not None)
    assert says is None or says in found[0]


def test_what_was_edited_is_accepted_in_one_call():
    """A new version of a package may write several of its files anew."""
    names = ["account.0002_email", "auth.0001_initial", "sync_old.0001_initial"]
    kept = dict.fromkeys(names, "a")
    now = dict.fromkeys(names, "b")
    (found,) = migrations_list.problems(kept, now, set())
    ours, theirs, command = found.splitlines()
    assert ours.startswith("sync_old.0001_initial: ") and "new migration" in ours
    assert theirs.startswith("account.0002_email, auth.0001_initial: ")
    assert "new migration" not in theirs
    given = command.partition(f"{migrations_list.COMMAND} ")[2].split()
    assert migrations_list.brought_up(kept, now, given) == now


def test_the_tool_adds_and_never_takes_away():
    now = {"sync_core.0001_initial": "b", "sync_new.0001_initial": "c"}
    assert migrations_list.brought_up(KEPT, now, []) == {**KEPT, **now}


def test_the_tool_takes_an_edit_only_by_its_name():
    now = {**KEPT, "sync_old.0001_initial": "x"}
    with pytest.raises(ValueError, match=r"sync_old\.0001_initial"):
        migrations_list.brought_up(KEPT, now, [])
    with pytest.raises(ValueError, match=r"sync_core\.0001_initial"):
        migrations_list.brought_up(
            KEPT, now, ["sync_core.0001_initial", "sync_old.0001_initial"]
        )
    assert migrations_list.brought_up(KEPT, now, ["sync_old.0001_initial"]) == now
