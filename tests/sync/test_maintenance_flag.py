"""``parishkit-sync maintenance``: a contract with every later updater (the
deployment spec's "The image's commands for the host")."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from parishkit.sync import cli, maintenance, maintenance_flag


@pytest.fixture
def flag(settings, tmp_path):
    """The flag file's path, in a data directory of its own."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "data" / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.parent.mkdir()
    return settings.SYNC_MAINTENANCE_FILE


def run(flag, *args):
    """Run the command as the image does, bootstrap included."""
    return cli.main(["--maintenance-file", str(flag), "maintenance", *args])


def answer(capsys):
    """The one line of JSON the command printed."""
    (line,) = capsys.readouterr().out.splitlines()
    return json.loads(line)


def test_on_and_off_answer_whether_they_changed_it(flag, capsys):
    """Each is safe to repeat: the status is the same, and the answer says
    whether the flag moved. A repeated ``on`` sets the reason again."""
    assert run(flag, "on", "Updating to 0.0.2") == 0
    assert answer(capsys) == {"format": 1, "maintenance": True, "changed": True}
    assert maintenance.active() and maintenance.reason() == "Updating to 0.0.2"
    assert run(flag, "on", "Going back to 0.0.1") == 0
    assert answer(capsys) == {"format": 1, "maintenance": True, "changed": False}
    assert maintenance.reason() == "Going back to 0.0.1"
    assert run(flag, "off") == 0
    assert answer(capsys) == {"format": 1, "maintenance": False, "changed": True}
    assert not maintenance.active()
    assert run(flag, "off") == 0
    assert answer(capsys) == {"format": 1, "maintenance": False, "changed": False}
    assert os.listdir(flag.parent) == []


def test_the_reason_is_optional_cleaned_and_cut(flag):
    """One printable line of at most 200 characters, whatever is given."""
    assert run(flag, "on") == 0
    assert maintenance.active() and maintenance.reason() is None
    assert run(flag, "on", "a\n\x1b[31mb\u202ec" + "d" * 300) == 0
    text = flag.read_text()
    assert text.startswith("a [31mb c") and len(text) == 201
    assert maintenance.reason() == text[:-1]


def test_a_flag_that_is_up_can_be_kept_with_its_reason(flag, capsys):
    """What an update asks of a Sync that is down: the flag is up afterwards, and
    somebody's reason stays."""
    assert run(flag, "on", "--keep", "Updating to 0.0.2") == 0
    assert answer(capsys) == {"format": 1, "maintenance": True, "changed": True}
    assert maintenance.reason() == "Updating to 0.0.2"
    assert run(flag, "on", "--keep", "Another") == 0
    assert answer(capsys) == {"format": 1, "maintenance": True, "changed": False}
    assert maintenance.reason() == "Updating to 0.0.2"
    # Without the option it is as ever: the reason is set again.
    assert run(flag, "on", "Another") == 0
    assert maintenance.reason() == "Another"
    assert os.listdir(flag.parent) == ["maintenance"]


def test_a_kept_flag_that_is_a_link_stays_one(flag, tmp_path):
    """Anything at the name counts as up."""
    flag.symlink_to(tmp_path / "nowhere")
    assert run(flag, "on", "--keep", "ours") == 0
    assert flag.is_symlink() and maintenance.active()


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("Updating to 0.0.2\n", "Updating to 0.0.2"),
        ("", ""),
        ("by\n hand\x1b", "by hand"),
    ],
)
def test_the_reason_is_read_where_the_configuration_has_the_flag(
    tmp_path, capsys, text, said
):
    """Also with a key that only a newer release knows, as after an update; and a flag
    that somebody made by hand is a line of plain text too."""
    (tmp_path / "another").write_text(text)
    config = tmp_path / "sync.yaml"
    config.write_text(f"maintenance_file: {tmp_path}/another\nlater_key: 1\n")
    assert cli.main(["--config", str(config), "maintenance", "reason"]) == 0
    assert capsys.readouterr().out == f"{said}\n"
    assert (tmp_path / "another").read_text() == text


@pytest.mark.parametrize(
    ("before_it", "said"), [(4093, "why"), (4094, "wh"), (4096, "")]
)
def test_no_more_than_the_first_4096_bytes_of_a_flag_are_read(
    flag, capsys, before_it, said
):
    """However long a file somebody has put there."""
    flag.write_text(" " * before_it + "why" + " more" * 100_000)
    assert run(flag, "reason") == 0
    assert capsys.readouterr().out == f"{said}\n"


@pytest.mark.parametrize("how", ["down", "a link", "a directory", "a pipe"])
def test_a_reason_that_cannot_be_read_is_a_failure(flag, tmp_path, capsys, how):
    """Never an empty reason, which is an answer. No link is followed."""
    (tmp_path / "other").write_text("theirs")
    if how == "a link":
        flag.symlink_to(tmp_path / "other")
    elif how == "a directory":
        flag.mkdir()
    elif how == "a pipe":
        os.mkfifo(flag)
    assert run(flag, "reason") == 1
    done = capsys.readouterr()
    assert done.out == "" and "maintenance reason failed: " in done.err
    assert maintenance.active() is (how != "down")


@pytest.mark.parametrize(
    "reason", ["-x", "--help", "--version", "--config=/x", "--keep"]
)
def test_a_reason_is_never_read_as_an_option(flag, reason):
    """After the command, everything is the command's own."""
    assert run(flag, "on", reason) == 0
    assert maintenance.reason() == reason


@pytest.mark.parametrize(
    "args, status",
    [
        *(([], 2), (["on", "a", "b"], 2), (["off", "a"], 2), (["drain"], 4)),
        *((["reason", "a"], 2), (["reasons"], 4)),
        *((["ON"], 4), (["on", "--other", "a"], 2), (["on", "a", "--keep"], 2)),
        *((["on", "--keep", "a", "b"], 2), (["off", "--keep", "a"], 2)),
    ],
)
def test_other_arguments_change_nothing(flag, capsys, args, status):
    """2 for a wrong call, 4 for an action this release does not know."""
    assert run(flag, *args) == status
    done = capsys.readouterr()
    assert done.out == "" and "usage" in done.err
    assert not maintenance.active()


@pytest.mark.parametrize("there", [True, False], ids=["to a file", "dangling"])
def test_a_link_at_the_name_is_never_followed(flag, tmp_path, there):
    """It counts as raised; ``on`` replaces it and ``off`` removes it, and
    what it points to stays as it was."""
    other = tmp_path / "other"
    if there:
        other.write_text("theirs")
    for args in (["on", "ours"], ["off"]):
        flag.unlink(missing_ok=True)
        flag.symlink_to(other)
        assert maintenance.active() and maintenance.reason() is None
        assert run(flag, *args) == 0
        assert not flag.is_symlink()
        assert maintenance.active() is (args[0] == "on")
    assert other.exists() is there
    assert not there or other.read_text() == "theirs"


@pytest.mark.parametrize("args", [["on", "again"], ["off"]])
def test_what_a_killed_run_left_is_removed(flag, tmp_path, args):
    """A leftover under the temporary name, a link included, stops nothing
    and is never written through."""
    other = tmp_path / "other"
    other.write_text("theirs")
    (flag.parent / ".maintenance.new").symlink_to(other)
    assert run(flag, *args) == 0
    assert os.listdir(flag.parent) == (["maintenance"] if args[0] == "on" else [])
    assert other.read_text() == "theirs"


def test_a_link_made_at_the_temporary_name_meanwhile_is_never_written_to(
    flag, tmp_path, monkeypatch
):
    """After the leftover is removed, one put there again fails the command:
    the file is always a new one (O_EXCL, O_NOFOLLOW)."""
    other = tmp_path / "other"
    other.write_text("theirs")
    remove = maintenance_flag._remove

    def raced(name, directory):
        done = remove(name, directory)
        if not (flag.parent / name).is_symlink():
            (flag.parent / name).symlink_to(other)
        return done

    monkeypatch.setattr(maintenance_flag, "_remove", raced)
    assert run(flag, "on", "ours") == 1
    assert other.read_text() == "theirs" and not maintenance.active()


@pytest.mark.parametrize("args", [["on", "why"], ["off"]])
def test_the_directory_is_flushed_last(flag, monkeypatch, args):
    """A power cut after the answer undoes neither: the file first, where
    there is one, and then the directory that names it."""
    flag.touch()
    done = []

    def watched(name):
        real = getattr(os, name)

        def call(*given, **options):
            what = name
            if name == "fsync":
                mode = os.fstat(given[0]).st_mode
                what = "flush directory" if stat.S_ISDIR(mode) else "flush file"
            done.append(what)
            return real(*given, **options)

        return call

    for name in ("fsync", "rename", "unlink"):
        monkeypatch.setattr(maintenance_flag.os, name, watched(name))
    assert run(flag, *args) == 0
    # The first unlink is of a leftover.
    change = ["flush file", "rename"] if args[0] == "on" else ["unlink"]
    assert done == ["unlink", *change, "flush directory"]


@pytest.mark.parametrize("step", ["fsync", "rename"])
def test_a_failure_before_the_rename_leaves_the_flag_as_it_was(
    flag, monkeypatch, capsys, step
):
    """Status 1, no answer, the earlier reason whole, nothing left over."""
    assert run(flag, "on", "first") == 0
    capsys.readouterr()

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(maintenance_flag.os, step, full)
    assert run(flag, "on", "second") == 1
    done = capsys.readouterr()
    assert done.out == "" and "No space left" in done.err
    assert maintenance.reason() == "first"
    assert os.listdir(flag.parent) == ["maintenance"]


@pytest.mark.parametrize("args", [["on"], ["off"]])
def test_it_fails_where_it_cannot_act(flag, tmp_path, args):
    """A missing data directory (a volume not mounted) is never made, and a
    directory at the name is never removed."""
    assert run(tmp_path / "gone" / "maintenance", *args) == 1
    assert not (tmp_path / "gone").exists()
    flag.mkdir()
    assert run(flag, *args) == 1
    assert flag.is_dir() and os.listdir(flag.parent) == ["maintenance"]


def test_a_flag_that_cannot_be_looked_at_is_not_down(flag, monkeypatch):
    """Only "nothing there" lowers the barrier; another error is raised."""

    def refused(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(maintenance_flag.os, "lstat", refused)
    with pytest.raises(PermissionError):
        maintenance.active()


def test_a_fifo_at_the_name_never_makes_a_page_wait(flag):
    """It counts as raised, with no reason."""
    os.mkfifo(flag)
    assert maintenance.active() and maintenance.reason() is None


def test_it_needs_neither_django_nor_the_database(tmp_path):
    """The flag can be moved while the database cannot be used."""
    program = (
        "import sys\n"
        "from parishkit.sync import cli\n"
        "assert cli.main(['--data-dir', sys.argv[1], 'maintenance', 'on']) == 0\n"
        "assert not [m for m in sys.modules if m.split('.')[0] == 'django']\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)],
        env={"PYTHONPATH": str(Path(cli.__file__).parents[2])},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "maintenance").is_file()
