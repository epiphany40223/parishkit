"""The installer's sweep of interrupted writes' leftovers, its first
change, the interim end, and the tests of the "something was changed"
harness (tier L, task 7.1e2b).

``acquired`` (``test_installer_state``; 7.1e2b's ``changed``, widened in
7.2b) is ``refused``'s converse, for every ending after the sweep's
first removal or acquisition's start, here and in later tasks: it fails
unless the run removed exactly the leftovers it is given, through
``durable``'s checked removal, and installed exactly the packages it is
given, with apt held, and nothing else, never said "nothing was
changed" but always that nothing of the portal's was, and named each
removal (R-DUR-26, R-REF-12, 7.2-Q11). Its own tests give it endings that
are not that.

The sweep (B-24): every directory of ``paths``' table listed first, so a
listing that fails refuses with nothing removed; anything at a
leftover's name that is no regular file left and said (Q10); then each
regular one removed, ``Installer.looking`` cleared just before the
first.
"""

import errno
import os
import signal
from pathlib import PurePosixPath

import pytest
from hosttools.test_supervise import Fake

from parishkit.hosttools import durable
from parishkit.hosttools.supervise import (
    BadAnswer,
    Call,
    Interrupted,
    NoTerminal,
    Supervisor,
    Unanswered,
    Unfinished,
)
from parishkit.sync.host import installer as tool
from parishkit.sync.host import packages, paths, state

from .test_installer import installer_run, log_of
from .test_installer_state import (
    SHOW,
    acquired,
    changes,
    host_with,
    refused,
    unsummarised,
)
from .test_state import failing

SBIN = paths.HOST_COMMAND.parent


def leftover(directory, name, number=1):
    """A leftover's path for the table's ``name`` in ``directory``."""
    return directory / durable.TEMPORARY.format(name=name, token=f"{number:016x}")


def with_leftovers(count=1, **more):
    """An installed host (``host_with``, ``more`` its options), answered
    yes, with ``count`` leftovers of state.json's writes and one of the
    host command's; return it and the leftovers, sorted."""
    host = host_with(**more)
    host.answers = [*host.answers, "yes"]
    host.plant_dir(SBIN)
    left = [leftover(SBIN, paths.HOST_COMMAND.name)]
    left += [leftover(paths.STATE_DIR, "state.json", n) for n in range(count)]
    for path in left:
        host.plant(path, b"half")
    return host, sorted(left)


# The harness's own tests.


def gone(run, *paths_):
    """Remove each of ``paths_`` as the sweep does, noting each."""
    for path in paths_:
        run.store.remove_leftover(path)
        run.record(f"Removed {path}, the leftover of an interrupted write.")


# apt-get's update and install of curl, and dpkg-query's look.
UPDATE = packages.apt_call("update", packages.APT_LOCK_WAIT)
CURL = packages.apt_call("install", packages.APT_LOCK_WAIT, ("curl",))
LOOK = Call("x", SHOW, 60.0, 10.0)
CASES = {
    "removes and says nothing was changed": lambda run, left: (
        gone(run, *left),
        tool.Refusal(f"Removed {left[0]}, {left[1]}. Nothing was changed."),
    ),
    "removes one it is not given": lambda run, left: (
        gone(run, *left),
        tool.Refusal(f"Removed {left[0]}."),
    ),
    "removes without a look first": lambda run, left: (
        [run.host.fs_unlink(path) for path in left],
        [
            run.record(f"Removed {p}, the leftover of an interrupted write.")
            for p in left
        ],
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
    "writes a file too": lambda run, left: (
        gone(run, *left),
        state.place_hold(run.store),
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
    "appends to another file too": lambda run, left: (
        gone(run, *left),
        changes(run)["appends to another file than the log"](),
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
    "names no way out while held": lambda run, left: (
        gone(run, *left),
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
    "logs no removal": lambda run, left: (
        [run.store.remove_leftover(path) for path in left],
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
    "names none": lambda run, left: (gone(run, *left), tool.Refusal("Stopped.")),
    "says nothing of the portal": lambda run, left: (
        gone(run, *left),
        tool.Refusal(""),
    ),
    "names a rehearsal as a release": lambda run, left: (
        gone(run, *left),
        tool.Refusal(f"Removed {left[0]}, {left[1]}. Run rehearsal's installer."),
    ),
    "says a command that downloads": lambda run, left: (
        gone(run, *left),
        tool.Refusal(f"Removed {left[0]}, {left[1]}. curl -O https://x.org/i.pyz"),
    ),
    "rewrites the log's earlier lines": lambda run, left: (
        gone(run, *left),
        run.host.plant(paths.INSTALL_LOG, b"rewritten\n", mode=0o600),
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
    "runs apt unheld": lambda run, left: (
        *(gone(run, *left), run.plain_run(UPDATE)),
        tool.Refusal(""),
    ),
    "runs dpkg-query held": lambda run, left: (
        *(gone(run, *left), run.held_run(LOOK)),
        tool.Refusal(""),
    ),
    "installs a package not given": lambda run, left: (
        *(gone(run, *left), run.held_run(CURL)),
        tool.Refusal(""),
    ),
    "removes them and installs curl": lambda run, left: (
        gone(run, *left),
        *(run.plain_run(LOOK), run.held_run(UPDATE), run.held_run(CURL)),
        tool.Refusal(f"Removed {left[0]}, {left[1]}."),
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_the_harness_passes_only_a_run_that_removed_exactly_what_it_said(
    monkeypatch, case
):
    host, left = with_leftovers(held="held" in case)
    host.apt.installed["curl"] = "config-files"
    expected = left[:1] if case == "removes one it is not given" else left
    log = host.durable().open_log(paths.INSTALL_LOG, "Sync", "install log")
    log("An earlier run's line.\n")
    log.close()

    def go(self, options, version):
        """Take the locks, do the case's removals, then end."""
        self.held = self.locks.for_installer()
        raise CASES[case](self, left)[-1]

    # Every case but one says the portal's words, as the note would.
    words = "" if "portal" in case else tool.PORTAL
    monkeypatch.setattr(tool.Installer, "go", go)
    monkeypatch.setattr(tool.Installer, "note", lambda self, ending: words)
    if case == "removes them and installs curl":
        out = acquired(host, removed=left, installed=("curl",))
        assert out == f"Removed {left[0]}, {left[1]}. {tool.PORTAL}\n"
        return
    with pytest.raises(AssertionError):
        acquired(host, removed=expected)


# The sweep and the interim end.


def removals(left):
    """How a message names the removals of ``left``: twenty at most."""
    named = ", ".join(str(path) for path in left[:20])
    more = f" and {len(left) - 20} more" if len(left) > 20 else ""
    noun = "leftover" if len(left) == 1 else "leftovers"
    return f"{len(left)} {noun} of interrupted writes: {named}{more}"


def ended(left):
    """The interim end after the sweep removed ``left``."""
    return f"{tool.NOT_YET} Before this, the installer removed {removals(left)}.\n"


@pytest.mark.parametrize("arguments", [(), ("--yes",)])
def test_leftovers_in_every_directory_are_removed_and_named(arguments):
    host, left = with_leftovers()
    assert acquired(host, *arguments, removed=left) == ended(left)
    assert host.names(SBIN) == [] and host.names(paths.STATE_DIR) == ["state.json"]


def test_a_leftover_of_cosigns_download_is_removed_and_named():
    # 7.2d: cosign's directory is one of the installer's own, and cosign
    # in the table, so what a download cut short left is swept too.
    host, left = with_leftovers()
    cosign = leftover(paths.LIB_DIR, paths.COSIGN.name)
    host.plant(cosign, b"half a download", mode=0o755)
    left = sorted([*left, cosign])
    assert acquired(host, removed=left) == ended(left)
    assert host.names(paths.LIB_DIR) == [paths.COSIGN.name]
    said = f"Removed {cosign}, the leftover of an interrupted write."
    assert said in log_of(host)


def test_with_none_the_run_ends_saying_nothing_of_the_portals_was_changed():
    # 7.2-Q11: acquisition has begun, which may change the host.
    host = host_with()
    host.answers = ["yes"]
    assert acquired(host) == f"{tool.NOT_YET}\n"
    assert tool.NOT_YET == (
        "This installer ends here: the change itself is not written yet "
        "(#2225). Nothing of the portal's was changed (its units, files, "
        "state and data are as they were)."
    )


@pytest.mark.parametrize("count", [19, 20, 21, 30])
def test_a_message_names_twenty_removals_at_most_and_the_log_each(count):
    host, left = with_leftovers(count - 1)
    out = acquired(host, removed=left)
    assert out == ended(left)
    assert (f"and {count - 20} more" in out) == (count > 20)
    assert str(left[min(count, 20) - 1]) in out
    assert count < 21 or str(left[20]) not in out


@pytest.mark.parametrize(
    "answer",
    [
        *("no", None),
        NoTerminal("the confirmation needs the terminal"),
        Unanswered("the confirmation", 600.0, 600.0),
        BadAnswer("The answer to the confirmation was too long."),
    ],
)
def test_no_consent_leaves_every_leftover(answer):
    # N-a: whatever stands for no answer; refused() holds the tree too.
    host, left = with_leftovers()
    host.answers = [answer]
    assert "Nothing was changed." in refused(host)
    assert all(host.stat(path) for path in left)


@pytest.mark.parametrize("found", ["regular", "other", "none"])
@pytest.mark.parametrize("arguments", [(), ("--yes",)])
def test_the_summary_names_the_sweep_only_when_it_will_remove(found, arguments):
    # N-e: the first pass, before the summary, decides it.
    host, left = with_leftovers()
    for path in left:
        host.fs_unlink(path)
        if found == "other":
            host.plant_dir(path)
    if found == "regular":
        host.plant(left[0], b"half")
    status, out, _ = installer_run(host, *arguments)
    summary = f"{tool.HOST_CHANGES}\n{tool.SWEEPS}\n"
    assert status == 1 and (summary in out) == (found == "regular")
    assert out.count(tool.SWEEPS) == (found == "regular")


def test_a_table_directory_the_trust_check_misses_refuses_unlisted(monkeypatch):
    # S-1: a later task's file written atomically outside OWN_DIRS.
    host, left = with_leftovers()
    cosign = PurePosixPath("/usr/local/bin/cosign")
    monkeypatch.setattr(
        paths, "WRITTEN_ATOMICALLY", {*paths.WRITTEN_ATOMICALLY, cosign}
    )
    assert refused(host) == (
        "/usr/local/bin holds a file the tools write atomically but is not "
        "one of the directories the installer checks first, so its leftovers "
        "are not swept. Nothing was changed. This is the installer's own "
        "fault: report it.\n"
    )
    # Before the question, and before any directory of the table is listed.
    listed = {
        operation[1] for operation in host.operations if operation[0] == "fs_list"
    }
    assert host.asked == [] and not listed & {SBIN, paths.STATE_DIR}


@pytest.mark.parametrize("how", ["look", "unlink"])
def test_a_leftover_gone_by_its_removal_is_said_and_passed_over(monkeypatch, how):
    # L1: as one gone by its first look is (L9); not a refusal.
    host, left = with_leftovers()
    gone = f"{left[0]} was gone already: nothing to remove.\n"
    if how == "unlink":
        failing(host, "fs_unlink", left[0], FileNotFoundError(errno.ENOENT, "gone"))
        assert acquired(host, removed=left[1:]) == gone + ended(left[1:])
        return
    swap(monkeypatch, host, left[:1], make=False)
    status, out, _ = installer_run(host)
    assert status == 1 and unsummarised(out) == gone + ended(left[1:])
    assert gone[:-1] in log_of(host)


def test_what_is_no_regular_file_is_named_twenty_at_most_and_logged_each():
    # L2: as the removals are named.
    host = host_with()
    host.answers = ["yes"]
    odd = [leftover(paths.STATE_DIR, "state.json", n) for n in range(22)]
    for path in odd:
        host.plant_dir(path)
    out = acquired(host)
    assert out.startswith(
        "Left as they are, since only a regular file is removed: "
        f"{', '.join(map(str, odd[:20]))} and 2 more, each at the name"
    )
    assert all(f"Left {path} as it is." in log_of(host) for path in odd)


def test_what_is_no_regular_file_at_a_leftovers_name_is_left_and_said():
    host = host_with()
    host.answers = ["yes"]
    odd = [leftover(paths.STATE_DIR, name) for name in ("changing", "hold")]
    host.plant_dir(odd[0])
    host.plant_link(odd[1], paths.STATE)
    # Nothing was removed (Q10); acquisition then began (7.2-Q11).
    assert acquired(host) == (
        "Left as they are, since only a regular file is removed: "
        f"{odd[0]}, {odd[1]}, each at the name of an interrupted write's "
        f"leftover.\n{tool.NOT_YET}\n"
    )


@pytest.mark.parametrize("where", ["directory", "leftover"])
@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO, errno.ENOTDIR])
def test_what_cannot_be_looked_at_refuses_with_nothing_removed(where, code):
    host, left = with_leftovers()
    path = paths.STATE_DIR if where == "directory" else left[-1]
    primitive = "fs_list" if where == "directory" else "fs_lstat"
    failing(host, primitive, path, OSError(code, os.strerror(code)))
    assert refused(host) == (
        f"{path} cannot be looked at ({os.strerror(code)}), so the leftovers "
        "of interrupted writes cannot all be found. Nothing was changed.\n"
    )


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("code", [errno.EROFS, errno.EBUSY, errno.EIO])
@pytest.mark.parametrize("which", [0, 1])
def test_a_removal_that_fails_never_says_nothing_was_changed(which, code, held):
    host, left = with_leftovers(held=held)
    failing(host, "fs_unlink", left[which], OSError(code, os.strerror(code)))
    out = acquired(host, removed=left[:which])
    said = (
        f"{left[which]}, the leftover of an interrupted write, could not be "
        f"removed ({os.strerror(code)}). Put that right, then run the "
        "installer again."
    )
    before = f" Before this, the installer removed {removals(left[:1])}."
    said += f" {tool.PORTAL}{before if which else ''}"
    assert out.startswith(said) and (out == f"{said}\n") != held


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize(
    ("ending", "said"),
    [
        (Interrupted(signal.SIGTERM), "Stopped by signal 15; cleaning up. "),
        (Unfinished("the lookup"), ""),
    ],
)
def test_any_ending_after_a_removal_names_it_and_never_only_looked(
    monkeypatch, ending, said, held
):
    host, left = with_leftovers(held=held)
    sweep = tool.Installer.sweep

    def then(self, *found):
        """Sweep, then end as the case says."""
        sweep(self, *found)
        assert self.looking is False
        raise ending

    monkeypatch.setattr(tool.Installer, "sweep", then)
    out = acquired(host, removed=left)
    assert out.startswith(
        f"{said}{tool.PORTAL} Before this, the installer removed {removals(left)}."
    )
    assert tool.ONLY_LOOKED not in out


@pytest.mark.parametrize("ending", [Interrupted(signal.SIGTERM), Unfinished("it")])
def test_an_ending_at_the_check_before_the_first_removal_changed_nothing(
    monkeypatch, ending
):
    # L8: after the confirmation and the whole first pass, and before
    # looking is cleared, so a lookup's end still only looked.
    host, left = with_leftovers()
    supervisor = Supervisor(Fake(), None, held=())
    said, status = tool.ONLY_LOOKED, 1
    if isinstance(ending, Interrupted):
        # A TERM while the first pass looked, as the supervisor counts it.
        said, status = "Stopped by signal 15; cleaning up.", 143
        look = host.fs_lstat

        def signalled(path):
            """Look at ``path``, a TERM coming at the last leftover's."""
            if path == left[-1]:
                supervisor.interrupts.handle(signal.SIGTERM)
            return look(path)

        host.fs_lstat = signalled
    else:

        def check(self):
            """A lookup's end at the check before the first removal."""
            raise ending

        monkeypatch.setattr(tool.Supervisor, "check", check)
    ended, out, _ = installer_run(host, supervisor=supervisor)
    assert ended == status and out.endswith(f"{said}\n")
    assert len(host.asked) == 1 and "Before this" not in out
    assert all(host.stat(path) for path in left)
    done = [operation[:2] for operation in host.operations]
    assert {("fs_list", paths.STATE_DIR), ("fs_lstat", left[-1])} <= set(done)
    assert "fs_unlink" not in host.operation_names()


@pytest.mark.parametrize("count", [0, 1])
def test_a_signal_during_a_removal_ends_the_sweep_before_anything_more(count):
    # M1 (R-PROC-2): the check before each later removal, or, after the
    # last, before the interim end.
    host, left = with_leftovers(count)
    supervisor = Supervisor(Fake(), None, held=())
    unlink = host.fs_unlink

    def signalled(path):
        """Remove ``path``, a TERM coming meanwhile."""
        unlink(path)
        supervisor.interrupts.handle(signal.SIGTERM)

    host.fs_unlink = signalled
    out = acquired(host, removed=left[:1], supervisor=supervisor, status=143)
    assert out.startswith(
        f"Stopped by signal 15; cleaning up. {tool.PORTAL} Before this, the "
        f"installer removed {removals(left[:1])}."
    )
    assert all(host.stat(path) for path in left[1:])


def test_with_no_regular_leftover_the_run_still_only_looked(monkeypatch):
    host = host_with()
    host.answers = ["yes"]
    sweep = tool.Installer.sweep

    def then(self, *found):
        """Sweep, finding nothing, then end as a lookup that would not."""
        sweep(self, *found)
        raise Unfinished("the lookup")

    monkeypatch.setattr(tool.Installer, "sweep", then)
    assert refused(host) == f"{tool.ONLY_LOOKED}\n"


def swap(monkeypatch, host, swapped, make=True):
    """Have each of ``swapped`` made a directory, or removed unless
    ``make``, just after the first pass, as only root could."""
    first = state.leftovers

    def then(store):
        """The first pass, then the swap."""
        found = first(store)
        for path in swapped:
            host.fs_unlink(path)
            if make:
                host.plant_dir(path)
        return found

    monkeypatch.setattr(state, "leftovers", then)


def gone_by(path):
    """What the sweep says of a leftover no longer a regular file (L2)."""
    return f"Left {path} as it is: it is no longer a regular file.\n"


def test_a_leftover_no_regular_file_by_its_removal_is_left_and_said(monkeypatch):
    # The removal checks again (durable's); only what it removed is
    # named as removed, and the one left is said and logged (L2).
    host, left = with_leftovers()
    swap(monkeypatch, host, left[:1])
    status, out, _ = installer_run(host)
    assert status == 1 and unsummarised(out) == gone_by(left[0]) + ended(left[1:])
    assert host.stat(left[0])[0] == "dir" and gone_by(left[0])[:-1] in log_of(host)


def test_with_every_leftover_swapped_the_end_says_nothing_was_changed(monkeypatch):
    # L1: looking is cleared and removals tried, yet none is made, so it
    # is still true.
    host, left = with_leftovers()
    swap(monkeypatch, host, left)
    status, out, _ = installer_run(host)
    said = "".join(gone_by(path) for path in left)
    assert status == 1 and unsummarised(out) == f"{said}{tool.NOT_YET}\n"
