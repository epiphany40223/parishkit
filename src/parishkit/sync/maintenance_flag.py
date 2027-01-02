"""``parishkit-sync maintenance on [REASON]``, ``off`` and ``reason``: the update flag.

``on --keep REASON`` raises it only if it is down: one that is up keeps its
reason. ``--keep`` with nothing after it is a reason, as any one word is.

``reason`` prints the reason of a flag that is up, on a line of its own that is empty if
there is none. It fails if the flag is down or its file cannot be read. So whoever asks
need not know where ``sync.yaml`` has the file.

The host's updater runs these in the image, so the flag file on the data
volume is made and removed by the image's user, and root never writes where
that user can (R-OTH-11). ``parishkit.sync.maintenance`` is what the flag
does to the portal.

The command is a contract with every later updater, which may ask it of this
release (deployment spec, The image's commands for the host). It needs
neither Django nor the database, so it works also while the database does
not.

The file is made whole under a name of its own and renamed into place, so at
any crash the flag is there with its whole reason, or not there. Every step
is relative to the open data directory and follows no link: a link at the
flag's name is itself replaced or removed, never what it points to.
"""

import json
import os
import stat
import sys
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

# The form of the command's answer; a changed meaning takes a new number.
FORMAT = 1
# The longest reason kept and shown: a page is no place for a long one.
REASON_LENGTH = 200
# The command's statuses, and every ``parishkit-sync`` command's: FAILED also
# when the configuration cannot be read, which may be put right, USAGE for a
# wrong call alone, and UNKNOWN when this release does not know what it was
# asked, so that asking again cannot help.
DONE, FAILED, USAGE, UNKNOWN = 0, 1, 2, 4
# Two that say of the database, or of a backup, that it is whole but not this
# release's: a newer one's, and one that ``migrate`` has to bring up first. (3 is
# the health check's: wait and ask again, which never helps here.)
NEWER, MIGRATE_FIRST = 5, 6
KEEP = "--keep"
USAGE_TEXT = (
    f"usage: parishkit-sync maintenance on [REASON] | on {KEEP} REASON | off | reason"
)


def up(path: Path) -> bool:
    """Whether the flag is up: anything at its name, a link included.

    Only "nothing there" is down; any other error is raised, so a volume that
    cannot be read is never taken for a lowered flag.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def clean(reason: str) -> str:
    """``reason`` as one line of printable text, cut to ``REASON_LENGTH``."""
    text = "".join(ch if ch.isprintable() else " " for ch in reason)
    return " ".join(text.split())[:REASON_LENGTH]


def _remove(name: str, directory: int) -> bool:
    """Remove ``name`` in the open ``directory``; whether it was there."""
    try:
        os.unlink(name, dir_fd=directory)
    except FileNotFoundError:
        return False
    return True


def change(path: Path, on: bool, reason: str = "", keep: bool = False) -> bool:
    """Raise the flag with ``reason``, or lower it; whether that changed it.

    Safe to repeat: raising it again sets the reason again, unless it is to
    ``keep`` the one it has. What a killed run
    left is removed by its one fixed name. The file and its directory are
    flushed, so a power cut after the answer does not undo it. ``OSError``
    when it cannot be done, a missing data directory included: that is a
    volume which is not mounted, never one to make.
    """
    temporary = f".{path.name}.new"
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        was = up(path)
        _remove(temporary, directory)
        if on and keep and was:
            pass  # Only flushed: whoever raised it may have been cut before that.
        elif on:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            file = os.open(temporary, flags, 0o600, dir_fd=directory)
            try:
                with os.fdopen(file, "w", encoding="utf-8") as handle:
                    handle.write(f"{reason}\n" if reason else "")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.rename(
                    temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory
                )
            except BaseException:
                with suppress(OSError):
                    _remove(temporary, directory)
                raise
        else:
            _remove(path.name, directory)
        os.fsync(directory)
    finally:
        os.close(directory)
    return was != on


def _text(path: Path) -> str:
    """The start of the flag file's text; ``OSError`` if it is no plain file or cannot
    be read. It follows no link and never waits (a FIFO)."""
    file = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(file, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("the flag is no plain file")
        return handle.read(4096).decode("utf-8", "replace")


def read(path: Path) -> str:
    """``_text``, or ``""`` if there is none to read."""
    try:
        return _text(path)
    except OSError:
        return ""


def main(path: Path, args: Sequence[str]) -> int:
    """Run the command for the flag file ``path``; return its status."""
    action, reason = (args[0] if args else None), list(args[1:])
    if action not in ("on", "off", "reason"):
        print(USAGE_TEXT, file=sys.stderr)
        return USAGE if action is None else UNKNOWN
    on = action == "on"
    keep = len(reason) == 2 and reason[0] == KEEP
    if keep:
        del reason[0]
    if len(reason) > on:
        print(USAGE_TEXT, file=sys.stderr)
        return USAGE
    try:
        if action == "reason":
            print(clean(_text(path)), flush=True)
            return DONE
        changed = change(path, on, clean("".join(reason)), keep)
        answer = {"format": FORMAT, "maintenance": on, "changed": changed}
        print(json.dumps(answer), flush=True)
    except OSError as error:
        print(
            f"parishkit-sync: maintenance {action} failed: {error.strerror or error}",
            file=sys.stderr,
        )
        return FAILED
    return DONE
