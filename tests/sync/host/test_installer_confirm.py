"""The installer's confirmation and its one more look at systemd's jobs
(tier L, task 7.1e2b).

The confirmation (R-REF-15, B-14): a rollback's banner, the summary
(the run's kind, the name, the portal's move, the host's changes), then
one question through ``Installer.ask`` unless ``--yes``; only ``y`` or
``yes`` confirms. Then systemd's jobs once more, with no wait
(R-PROC-20). Every refusal here comes before any change, so each runs
through ``refused`` (R-REF-12).
"""

import io
import signal

import pytest
from hosttools.fakecurl import scripted
from hosttools.test_supervise import START, Fake

from parishkit.hosttools.supervise import (
    BadAnswer,
    Interrupted,
    NoTerminal,
    Supervisor,
    Unanswered,
)
from parishkit.sync.host import installer as tool
from parishkit.sync.host import paths
from parishkit.sync.host.release import url

from .fakepodman import Outcome
from .test_command import FIELDS
from .test_installer import (
    ROLLBACK,
    ZIPAPP,
    free,
    installer_run,
    log_of,
    pinned,
    published,
)
from .test_installer_name import LISTED, QUESTION
from .test_installer_state import (
    BACKUP,
    HELD_NOTE,
    JOBS,
    REHEARSAL,
    ROLLBACK_ARG,
    acquired,
    change,
    host_with,
    passes,
    refused,
    release,
)

NOT_CONFIRMED = "Not confirmed (only y or yes confirms). Nothing was changed."
HOST_CHANGES = (
    "This changes the host: it installs with apt whichever of podman, "
    "netavark, aardvark-dns, ca-certificates and curl are missing, installs "
    "cosign v3.1.6 itself, from GitHub, if the one there is missing or not "
    "exactly that release, root's and unwritable by others, adds a 1 GiB "
    "swapfile if no swap is in use, "
    "turns multipathd "
    "off (its service and socket), adds the account parishkit-sync (uid and "
    "gid 10001) if it is missing, and runs the portal."
)
AT = "for the portal at sync.example.org"
RULER = "#" * 64


def confirmation(text):
    """The confirmation's question as the fake host notes it."""
    return ("the confirmation", text, 600.0)


def asked_once(host, kind, where=AT):
    """Whether the run asked exactly the confirmation, of ``kind`` and
    ``where``, one line naming the run, its release and its name."""
    text = f"{kind[:1].upper()}{kind[1:]}, {where}{LISTED}"
    return host.asked == [confirmation(text)]


@pytest.mark.parametrize("answer", ["y", "yes", "Y", "YES", "  yes ", "yEs"])
def test_only_y_or_yes_confirms_in_any_case_spaces_dropped(answer):
    host = host_with()
    host.answers = [answer]
    passes(host)
    assert asked_once(host, "install Sync sync-v1.2.3 again")
    asking = "Asking at the terminal for the confirmation: Install Sync"
    assert asking in log_of(host)


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize(
    "answer",
    [
        *(None, "", " ", "n", "no", "N", "yes please", "ye", "yess", "y\r"),
        # ASCII first, as typed: a fullwidth y never lowercases to one.
        *("\ty", "y\t", "\xa0yes", "ｙ", "ｙes", "yes\x1b[2J"),
    ],
)
def test_anything_else_refuses_unechoed(answer, held):
    host = host_with(held=held)
    host.answers = [answer]
    out = refused(host)
    assert out.startswith(NOT_CONFIRMED) and (held or out == f"{NOT_CONFIRMED}\n")
    assert len(host.asked) == 1
    # Nothing of the answer is said or logged; no look follows.
    for part in ("please", "[2J", "ｙ", "yess"):
        assert part not in out + log_of(host)
    assert host.systemctl.calls == [JOBS[1:]]


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (NoTerminal("the confirmation needs the terminal"), "needs the terminal."),
        (Unanswered("the confirmation", 600.0, 600.0), "gave up after 600.0 s."),
        (BadAnswer("The answer to the confirmation was too long."), "too long."),
    ],
)
def test_a_confirmation_unasked_or_unanswered_says_to_give_yes(raised, said):
    host = host_with()
    host.answers = [raised]
    out = refused(host)
    assert out.endswith(
        f"{said} Nothing was changed. To change this host without being asked, "
        "give --yes.\n"
    )


def test_an_interrupt_at_the_confirmation_ends_the_run_as_any_interrupt():
    host = host_with()
    supervisor = Supervisor(Fake(), None, held=())

    def answer(what, text, limit=600.0, record=None):
        """A TERM while the question waits, as the supervisor counts it."""
        supervisor.interrupts.handle(signal.SIGTERM)
        raise Interrupted(signal.SIGTERM)

    host.answer = answer
    status, out, errors = installer_run(host, supervisor=supervisor)
    assert (status, errors) == (128 + signal.SIGTERM, "")
    assert out.endswith(f"{HOST_CHANGES}\nStopped by signal 15; cleaning up.\n")
    assert host.systemctl.calls == [JOBS[1:]] and free(host)


def test_yes_asks_nothing_logs_that_and_still_says_the_summary():
    host = host_with()
    host.answers = []
    out = acquired(host, "--yes", summary=True)
    summary = f"Ready to install Sync sync-v1.2.3 again, {AT}.\n{HOST_CHANGES}\n"
    assert out == f"{summary}{tool.NOT_YET}\n"
    assert host.asked == []
    assert log_of(host).count("Not asked: --yes was given.") == 1


# Each kind of run, its summary and its question.
OLD_ROLLBACK = {**ROLLBACK, "restored": True}
KINDS = {
    "first install": (None, None, (), "install Sync sync-v1.2.3 for the first time"),
    "again": (FIELDS, None, (), "install Sync sync-v1.2.3 again"),
    "upgrade": (
        release("1.1.0"),
        None,
        (),
        "upgrade Sync from sync-v1.1.0 to sync-v1.2.3",
    ),
    "over a rehearsal": (
        REHEARSAL,
        None,
        (),
        "replace a rehearsal with Sync sync-v1.2.3",
    ),
    "an unfinished upgrade": (
        release("1.1.0"),
        change("1.1.0", "1.2.3"),
        (),
        "finish the unfinished change from sync-v1.1.0 to sync-v1.2.3",
    ),
    "an unfinished first install": (
        None,
        change(None, "1.2.3"),
        (),
        "finish the unfinished first install of Sync sync-v1.2.3",
    ),
    "an unfinished rollback, restored": (
        release("1.3.0"),
        OLD_ROLLBACK,
        (),
        "finish the unfinished change from sync-v1.3.0 to sync-v1.2.3",
    ),
    "a rollback": (
        release("1.3.0"),
        None,
        ROLLBACK_ARG,
        "go back from sync-v1.3.0 to sync-v1.2.3, restoring a backup",
    ),
    "a rollback, unfinished": (
        release("1.3.0"),
        ROLLBACK,
        ROLLBACK_ARG,
        "go back from sync-v1.3.0 to sync-v1.2.3, restoring a backup",
    ),
    "back during an upgrade": (
        release("1.1.0"),
        change("1.1.0", "1.3.0"),
        ROLLBACK_ARG,
        "go back from sync-v1.3.0 to sync-v1.2.3, restoring a backup",
    ),
    # L5: --rollback again, its backup restored by an earlier run.
    "a rollback, restored": (
        release("1.3.0"),
        OLD_ROLLBACK,
        ROLLBACK_ARG,
        "finish going back from sync-v1.3.0 to sync-v1.2.3, its backup restored",
    ),
}
RESTORED = (
    "ROLLBACK: going back from sync-v1.3.0 to sync-v1.2.3. An earlier run "
    "already restored its backup, so this run restores none and finishes "
    "going back."
)
KEPT_FIRST = f"the database as it is now is kept as {paths.SNAPSHOT} first"
KEPT_BEFORE = (
    f"the snapshot {paths.SNAPSHOT}, taken before the unfinished change began, is kept"
)


@pytest.mark.parametrize("name", KINDS)
def test_each_kind_of_run_is_said_then_asked_naming_its_release_and_name(name):
    installed, record, arguments, kind = KINDS[name]
    host = host_with(installed, record, held=record is not None)
    host.answers = [*host.answers[: installed is None], "yes"]
    if installed is None:
        host.answers[0] = "sync.example.org"
    out = acquired(host, *arguments, summary=True)
    summary = f"Ready to {kind}, {AT}.\n{HOST_CHANGES}\n"
    if arguments:
        # The rollback's banner, the bash's, and no test-mode one (R-OTH-21).
        kept = KEPT_BEFORE if record else KEPT_FIRST
        banner = kind.replace("go back", "going back").removesuffix(
            ", restoring a backup"
        )
        text = (
            f"ROLLBACK: {banner}. The database is replaced by the backup "
            f"{BACKUP} ({kept})."
        )
        text = RESTORED if name.endswith("restored") else text
        summary = f"{RULER}\n# {text}\n{RULER}\n{summary}"
    assert out.startswith(f"{summary}{tool.NOT_YET}")
    assert "TEST" not in out and "REHEARSAL" not in out
    assert host.asked[-1] == confirmation(f"{kind[:1].upper()}{kind[1:]}, {AT}{LISTED}")
    # The question never gives the backup's path.
    assert str(BACKUP) not in host.asked[-1][1]


def test_a_first_install_asks_the_name_then_the_confirmation_naming_it():
    host = host_with(None)
    host.answers = ["portal.example.net", "yes"]
    passes(host)
    assert host.asked == [
        QUESTION,
        confirmation(
            "Install Sync sync-v1.2.3 for the first time, for the portal at "
            f"portal.example.net{LISTED}"
        ),
    ]


def test_a_name_that_does_not_resolve_refuses_before_the_confirmation():
    host = host_with()
    del host.getent.names["sync.example.org"]
    host.answers = ["yes"]
    assert "does not resolve from this host" in refused(host)
    assert host.asked == [] and host.answers == ["yes"]


def test_a_host_that_moves_the_portal_names_both_names():
    host = host_with()
    host.answers = ["yes"]
    out = acquired(host, "--host", "portal.example.net", summary=True)
    moving = "moving the portal from sync.example.org to portal.example.net"
    assert out.startswith(f"Ready to install Sync sync-v1.2.3 again, {moving}.\n")
    assert asked_once(host, "install Sync sync-v1.2.3 again", moving)


def test_the_longest_question_is_one_printable_line_under_1024_bytes():
    # N-c: the longest kind (a rollback finished, its backup restored),
    # two releases of the longest form state.json takes (nine digits a
    # part, 35 characters) and two names of 253 characters.
    old, new = (f"{(letter * 61 + '.') * 4}{letter * 5}" for letter in "ab")
    assert len(old) == len(new) == 253 and tool.public(new)
    origin, target = "999999999.999999999.999999999", "999999999.999999998.999999999"
    restored = {"restored": True, "rollback_backup": str(BACKUP)}
    record = change(origin, target, rollback_from=f"sync-v{origin}", **restored)
    host = host_with({**release(origin), "host": old}, record, held=True)
    host.getent.names[new] = ["203.0.113.9"]
    host.answers = ["yes"]
    host.curl.defaults[url(target)] = scripted(body=published(target))
    # Run directly: the harness allows only the fixtures' names' lookups,
    # and this installer's release is the target's.
    arguments = ["--host", new, *ROLLBACK_ARG]
    supervisor, out = Supervisor(Fake(), None, held=()), io.StringIO()
    with pinned():
        status = tool.run(arguments, host, supervisor, str(ZIPAPP), target, out)
    assert status == 1 and f"\n{tool.NOT_YET} Sync is held" in out.getvalue()
    text = host.asked[0][1]
    assert len(f"sync-v{origin}") == len(f"sync-v{target}") == 35
    assert f"Finish going back from sync-v{origin} to sync-v{target}, its" in text
    assert old in text and new in text and text.isprintable()
    assert len(text.encode()) < 1024


def test_the_question_names_where_the_list_is_when_output_is_a_file(tmp_path):
    # PM-Q1: standard output a file, so only the question is seen; it
    # names the summary's list, which the install log holds too.
    host = host_with()
    host.answers = ["yes"]
    with (tmp_path / "out").open("w") as out, pinned():
        tool.run([], host, Supervisor(Fake(), None, held=()), str(ZIPAPP), "1.2.3", out)
    assert str(paths.INSTALL_LOG) in host.asked[0][1]
    assert "changes listed above" in host.asked[0][1]
    assert HOST_CHANGES in log_of(host)
    assert HOST_CHANGES in (tmp_path / "out").read_text()


# systemd's jobs once more (R-PROC-20).

JOB = b"  1234 parishkit-sync.service start running\n"


@pytest.mark.parametrize("arguments", [(), ("--yes",)])
def test_a_job_that_came_meanwhile_refuses_at_once_with_no_wait(arguments):
    host = host_with()
    host.answers = ["yes"]
    host.systemctl.scripted["list-jobs"] = [Outcome(0), Outcome(0, JOB)]
    supervisor = Supervisor(Fake(), None, held=())
    assert refused(host, *arguments, supervisor=supervisor) == (
        "systemd has a job for Sync's units that came after the installer's "
        "first look found none: parishkit-sync.service (start, running, job "
        "1234). Nothing was changed. Run the installer again once systemctl "
        "list-jobs shows none of them.\n"
    )
    # No pause: the fake clock never moved, and systemd was asked twice.
    assert supervisor.syscalls.clock == START
    assert host.systemctl.calls == [JOBS[1:], JOBS[1:]]
    assert host.asked == ([] if arguments else host.asked[:1])
    # Within the wait's own budget for one lookup.
    assert host.calls[-1].limit == 58.0


def test_a_listing_that_cannot_be_read_the_second_time_refuses():
    host = host_with()
    host.answers = ["yes"]
    host.systemctl.scripted["list-jobs"] = [Outcome(0), Outcome(1, b"bus")]
    out = refused(host)
    assert out == (
        "Could not tell whether systemd has a job for Sync's units (systemctl "
        "exited with status 1: bus). Nothing was changed.\n"
    )


def test_while_held_a_refusal_after_the_question_names_the_ways_out():
    host = host_with(held=True)
    host.answers = ["no"]
    assert HELD_NOTE in refused(host)
