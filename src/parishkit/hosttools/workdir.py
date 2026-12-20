"""A tool's working directory in ``/run``: made fresh, removed at cleanup.

Sync's host-tooling spec's R-PROC-11, first written for Sync's installer
and shared since Stewardship's updater downloads into one too (#3526).
Each tool that downloads has one, its layout's ``work_dir``, a directory
of root's alone in ``/run`` that only its run uses (the locks it holds
keep a second run out). ``WorkDir.make`` removes whatever an earlier run
killed outright left at its name, by that name alone, then makes it
anew; ``WorkDir.remove``, a cleanup step, removes the one this run made
and nothing else. The words name the tool (``tool``, "installer" or
"updater") and what a person runs to remove it (``remove_command``), and
a refusal is the tool's own class (``refused``), so the tool says it as
it says every other.

Pure logic over the ``durable`` store it is given, so all of it is
tested against the fake host.
"""

import errno
import stat

from . import durable
from .output import reason, shown


def remove_command(where):
    """The command that removes the working directory ``where`` and stays
    on its filesystem (a mount inside it is left)."""
    return f"sudo rm -rf --one-file-system --preserve-root=all {where}"


def mounted(where, tool):
    """What a mount at the working directory's very name is told: no
    ``rm``, which would empty that filesystem."""
    return (
        f"Something is mounted at {where}; unmount it (sudo umount {where}), "
        f"then run the {tool} again."
    )


def not_ours(where, tool):
    """What a leftover directory not as ``make`` makes it is told."""
    return (
        f"{where}, an earlier run's working directory, is not root's own 0700 "
        "directory: look at what it holds and remove it yourself, then run "
        f"the {tool} again."
    )


def unremoved(where, error):
    """Why a tree at ``where`` in ``/run`` could not be removed, in words:
    where the walk stopped (names read from the disk, shown bounded and
    plain) and why (``durable.NotRemoved``), or the system's reason."""
    if isinstance(error, durable.NotRemoved):
        stopped = where.parent
        for name in error.way:
            stopped /= name  # each one name from a listing: no "/" in it
        return f"{shown(str(stopped))} {error.why}"
    if error.errno == errno.EPERM:
        return f"{reason(error)}; it may be immutable (lsattr, then chattr -i)"
    return reason(error)


class WorkDir:
    """One run's working directory: ``layout.work_dir``, the ``tool``
    whose it is ("installer"), and ``refused``, the class its refusals
    are. Once made, ``at`` is ``/run``'s descriptor, ``fd`` its own and
    ``made`` its device and inode as made, for cleanup."""

    def __init__(self, layout, tool, refused):
        self.where = layout.work_dir
        self.tool = tool
        self.refused = refused
        self.at = self.fd = self.made = None

    @property
    def remove_command(self):
        """What a person runs to remove it."""
        return remove_command(self.where)

    def make(self, store, record):
        """Make it (R-PROC-11), in ``/run`` (walked to from ``/``,
        ``Durable.open_trusted``): whatever an earlier run killed outright
        left at its name removed first, by that name alone
        (``Durable.remove_tree_at``), and the removal given to ``record``
        (the tool's log alone), a trace of that run; then a fresh
        directory made, root's 0700, its descriptor and its device and
        inode kept for cleanup (``remove``). A ``/run`` the walk refuses
        refuses in the walk's words; a leftover that cannot be removed,
        or a directory that cannot be made, refuses naming the command
        that removes what is there."""
        where, name, tool = self.where, self.where.name, self.tool
        try:
            self.at = store.open_trusted(where.parent)
        except durable.Untrusted as refusal:
            # The walk's own words: it names / or /run, paths of ours.
            raise self.refused(
                f"The {tool}'s working directory {where} cannot be made: "
                f"{refusal.component} {refusal.why}."
            ) from None
        try:
            self.leftover(store)
            gone = store.remove_tree_at(self.at, name)
        except (durable.NotRemoved, OSError) as error:
            raise self.refused(
                f"{where}, an earlier run's working directory, could not be "
                f"removed: {unremoved(where, error)}. Remove it "
                f"({self.remove_command}), then run the {tool} again."
            ) from None
        if gone:
            record(f"Removed {where}, which an earlier run killed outright left.")
        try:
            self.fd = store.make_dir_at(self.at, name, 0o700, 0, 0)
        except OSError as error:
            raise self.refused(
                f"{where} could not be made ({reason(error)}). Remove whatever "
                f"is there ({self.remove_command}), then run the {tool} again."
            ) from None
        found = store.fstat(self.fd)
        self.made = (found.st_dev, found.st_ino)

    def leftover(self, store):
        """Refuse a directory at its name that the walk is not to remove:
        one on another filesystem, a mount at the name itself, which is
        told to unmount it (``mounted``: no ``rm``, which would empty
        that filesystem); and one that is not root's own 0700 directory,
        as ``make`` makes it (``not_ours``: another account able to write
        in it could rename what it likes into it while root empties it).
        Anything else there is the walk's."""
        try:
            found = store.stat_at(self.at, self.where.name)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(found.st_mode):
            return
        if found.st_dev != store.fstat(self.at).st_dev:
            raise self.refused(mounted(self.where, self.tool))
        if (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) != (0, 0, 0o700):
            raise self.refused(not_ours(self.where, self.tool))

    def remove(self, store, say):
        """Cleanup's removal of it (R-PROC-11), by its exact name, while
        its own descriptor stays open (so its inode cannot be reused),
        and only as the walk proves, on the very descriptors it opens,
        that it is the one ``make`` made (its device and inode,
        ``remove_tree_at``'s ``expected``). Without that identity (its
        ``fstat`` failed) nothing is removed: the directory is left, and
        said. Then both descriptors are closed: a close that fails is
        cleanup's own failure, never said as a removal's."""
        at, fd, self.at, self.fd = self.at, self.fd, None, None
        if at is None:
            return
        try:
            if fd is not None and self.made is None:
                # Made, but its identity never read: never removed blind.
                say(
                    f"Ownership of {self.where} could not be established, "
                    "so it was left."
                )
            elif fd is not None:
                self.remove_made(store, at, say)
        finally:
            try:
                if fd is not None:
                    store.close(fd)
            finally:
                store.close(at)

    def remove_made(self, store, at, say):
        """Remove the one this run made, in ``/run`` open at ``at``:
        anything else at its name is left, and said; nothing there is
        said, since this run did not remove it; a removal that fails is
        said, naming the command that removes it (the next run removes
        it too)."""
        where = self.where
        try:
            gone = store.remove_tree_at(at, where.name, expected=self.made)
        except (durable.NotRemoved, OSError) as error:
            if isinstance(error, durable.Replaced) and len(error.way) == 1:
                say(f"Left {where} as it is: it is not the one this run made.")
            else:
                say(
                    f"Could not remove {where} ({unremoved(where, error)}): the "
                    f"next run removes it, or {self.remove_command}."
                )
            return
        if not gone:
            say(f"{where} was gone already: this run did not remove it.")
