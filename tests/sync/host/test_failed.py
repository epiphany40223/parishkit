"""What a failed command of Sync's image wrote, as a person and the log get it
(tier L).

The tracebacks are real ones: of Django's own database code, over a file that is no
database, and of errors raised here.
"""

import traceback

import pytest
from django.db import utils
from django.db.backends.sqlite3.base import DatabaseWrapper, SQLiteCursorWrapper

from parishkit.sync.host import failed

NAME = "Maria Example"


class Result:
    """How a call ended: with ``wrote``, and in time unless told otherwise."""

    def __init__(self, wrote, status=1, timed_out=False, overflowed=False):
        self.output, self.ended = wrote, self
        self.status, self.timed_out, self.overflowed = status, timed_out, overflowed


def no_database(tmp_path):
    """What Python writes of a database file that is none, through Django."""
    place = tmp_path / "sync.sqlite3"
    place.write_bytes(b"This is no database. " * 20)
    settings = {"NAME": str(place), "OPTIONS": {}, "TIME_ZONE": None}
    settings |= {"CONN_MAX_AGE": 0, "AUTOCOMMIT": True, "CONN_HEALTH_CHECKS": False}
    database = DatabaseWrapper(settings)
    # Without ``ensure_connection``, which pytest-django keeps from a test like this.
    # Some SQLites look at the file as they open it, others at the first query.
    with pytest.raises(utils.DatabaseError) as error, database.wrap_database_errors:
        opened = database.get_new_connection(database.get_connection_params())
        opened.cursor(SQLiteCursorWrapper).execute("SELECT * FROM sqlite_master")
    return "".join(traceback.format_exception(error.value)).encode()


def raised(error):
    """What Python writes of ``error``, raised here."""
    with pytest.raises(type(error)) as found:
        raise error
    return "".join(traceback.format_exception(found.value)).encode()


def test_the_line_that_matters_is_said_and_all_of_it_is_kept(tmp_path):
    wrote = no_database(tmp_path)
    assert len(wrote) > 1000 and wrote.startswith(b"Traceback")
    ended = Result(b"  Applying sync_audit.0002_module..." + wrote)
    assert failed.traced(ended)
    said = failed.words(ended, "it")
    assert said.startswith("it exited with status 1: ")
    assert said.endswith("DatabaseError: file is not a database")
    lines = failed.whole(ended)
    assert lines[:2] == ["  Applying sync_audit.0002_module...", failed.BEGINS]
    assert any("sqlite3/base.py" in line for line in lines)
    assert lines[-1].endswith("DatabaseError: file is not a database")
    assert "left out" not in "".join(lines)


@pytest.mark.parametrize(
    "error",
    [
        ValueError(f"invalid name: {NAME!r}"),
        RuntimeError(f"no secret for {NAME}"),
        ValueError(f"two lines\n    {NAME}\n{NAME}"),
        KeyError(NAME),
        utils.IntegrityError(
            f"The row in table 'sync_people' with primary key '{NAME}' has an invalid "
            f"foreign key: sync_people.home_id contains a value '{NAME}' that does not "
            "have a corresponding value in sync_home.id."
        ),
    ],
)
def test_what_may_quote_stored_data_is_left_out(error):
    ended = Result(raised(error))
    shown = "\n".join([failed.words(ended, "it"), *failed.whole(ended)])
    assert NAME not in shown and "left out" in shown
    assert type(error).__name__ in failed.words(ended, "it")
    assert "test_failed.py" in shown  # Where it was raised.
    if isinstance(error, utils.IntegrityError):
        assert "'sync_people'" in failed.words(ended, "it")


def test_an_error_while_another_was_handled_is_the_last_one():
    try:
        try:
            raise ValueError(NAME)
        except ValueError:
            raise PermissionError(13, "Permission denied", "static") from None
    except PermissionError as error:
        error.__suppress_context__ = False
        wrote = "".join(traceback.format_exception(error)).encode()
    ended = Result(wrote)
    assert failed.words(ended, "it").endswith(
        "PermissionError: [Errno 13] Permission denied: 'static'"
    )
    lines = failed.whole(ended)
    assert NAME not in "".join(lines)
    assert any(line.startswith("During handling of the above") for line in lines)


@pytest.mark.parametrize(
    "line",
    [
        "CommandError: Conflicting migrations detected",
        "Error: short-name resolution enforced",
        "parishkit-sync: the database cannot be opened",
    ],
)
def test_a_programs_own_last_line_is_said(line):
    wrote = f"Operations to perform:\n  Apply all migrations: a, b\n{line}\n"
    ended = Result(wrote.encode(), 125)
    assert not failed.traced(ended)
    assert failed.words(ended, "podman") == f"podman exited with status 125: {line}"
    assert failed.whole(ended) == wrote.splitlines()


def test_any_other_line_is_counted_and_left_out():
    ended = Result(f"hello {NAME}\n\nbye {NAME}\n".encode())
    assert failed.whole(ended) == ["(2 more lines are left out.)"]
    assert NAME not in failed.words(ended, "it")
    assert "left out" in failed.words(ended, "it")
    assert failed.whole(Result(b"")) == []
    assert failed.words(Result(b""), "it") == "it exited with status 1"


def test_the_log_gets_a_bounded_part_the_last():
    wrote = b"CommandError: first\n" + b"CommandError: x%s\n" % (b"y" * 900) * 400
    lines = failed.whole(Result(wrote + b"CommandError: last\n"))
    assert len(lines) == failed.MOST + 1
    assert lines[-2:] == ["CommandError: last", "(252 more lines are left out.)"]
    assert all(len(line) < failed.LONGEST + 50 for line in lines)


def test_a_command_that_was_stopped_is_said_to_be(tmp_path):
    wrote = no_database(tmp_path)
    late = failed.words(Result(wrote, timed_out=True), "it")
    assert late == "it did not finish within its limit"
    assert "more output" in failed.words(Result(wrote, overflowed=True), "it")
