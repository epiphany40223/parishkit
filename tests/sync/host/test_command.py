"""The host command's flow, entry point and holder mode (tier L).

``command.run`` against the fake host and its fake Podman, with a
supervisor over test_supervise's recording ``Syscalls``: one host command
at a time and its state checks (R-LCK-16, R-REF-11), the one-offs it
refuses (R-LCK-12, R-LCK-16, R-REF-10), its own one-off (R-OTH-1, 2, 4, 7)
and its removal by exact name (R-PROC-10), the messages the install log
failed to take, said again after cleanup with the exit status unchanged,
and a call that could not be watched (``Unwatched``). ``main`` and
``hold`` with their machine replaced: descriptors 0 to 2 first, the
holder's environment and its messages at ``syscalls.REPORT``, the
launcher. Nothing here starts a program or sends a signal: the guard
holds every test to that. Tier P runs a held call through the built
zipapp (process/test_command.py).
"""

import errno
import io
import json
import os
import re
import signal
import stat

import pytest
from hosttools.fakefs import Tokens
from hosttools.fakehost import PID
from hosttools.test_locks import HolderFake
from hosttools.test_locks import holding as holding_on
from hosttools.test_supervise import ME, Fake, Process

from parishkit.hosttools import (
    durable,
    flow,
    locks,
    statefiles,
    supervise,
    syscalls,
)
from parishkit.hosttools import host as real_host
from parishkit.hosttools.hooks import Release
from parishkit.hosttools.supervise import (
    Interrupted,
    NoTerminal,
    Supervisor,
    Unfinished,
    Unwatched,
)
from parishkit.sync.host import command as tool
from parishkit.sync.host import oneoff, paths, release, state, tools

from .fakepodman import Container, Outcome
from .synchost import SyncHost

# Sync's image as a release publishes it (``release.SYNC_REPOSITORY``).
IMAGE = f"{release.SYNC_REPOSITORY}@sha256:" + "b" * 64
FIELDS = {
    "release": "sync-v1.2.3",
    "version": "1.2.3",
    "sync_image": IMAGE,
}
LAUNCHER = ("/usr/bin/python3", "-IS", "/usr/local/sbin/parishkit-sync")
LEFT = "parishkit-sync-run-77-00000000000000ff"
CODE = "Q" * 43  # shaped like a setup code
LISTING = ("ps", "--all", "--filter", "name=^parishkit-sync-run-")
LISTING += ("--format", "{{.Names}}")


# The group /var/log is writable by on stock Ubuntu (syslog's).
SYSLOG = 102


def installed(log_dir=True):
    """A fake host with Sync installed: its state, /var/log as stock
    Ubuntu has it (root:syslog 0775) with the log's directory (root's
    alone) unless ``log_dir`` is false, /run for the locks and the image
    pulled."""
    host = SyncHost()
    for directory in ("/run", "/var/lib/parishkit-sync"):
        host.plant_dir(directory)
    host.plant_dir("/var/log", mode=0o775, gid=SYSLOG)
    if log_dir:
        host.plant_dir(paths.LOG_DIR, mode=0o700)
    statefiles.write_state(host.durable(), paths.FILES, FIELDS)
    host.plant(paths.FILES.answers, b'{"format": 1, "answers": {}}\n')
    host.podman.images.add(IMAGE)
    return host


@pytest.fixture
def host():
    return installed()


@pytest.fixture
def supervisor():
    return Supervisor(Fake(), None, held=())


def host_command(host, *arguments, supervisor=None):
    """Run the host command; return its status, output and errors."""
    supervisor = supervisor or Supervisor(Fake(), None, held=())
    out, errors = io.StringIO(), io.StringIO()
    status = tool.run(list(arguments), host, supervisor, LAUNCHER, "1.2.3", out, errors)
    return status, out.getvalue(), errors.getvalue()


def log_of(host):
    """The host command's own log's text."""
    return host.read(paths.COMMAND_LOG).decode()


def one_off(host):
    """The name of the one-off the run started."""
    (started,) = host.podman.started
    return started[0]


def podman_calls(host):
    """Podman's calls, each as its arguments and whether it was held."""
    return [(oneoff.program(call)[1:], bool(call.locks)) for call in host.calls]


def another(host):
    """Another tool's Locks over the same host."""
    other = Supervisor(Fake(), None, held=())
    other.prepare()
    return locks.Locks(host.durable(), other, [].append, paths.LAYOUT.locks)


def holding(host, **changes):
    """``test_locks.holding`` over Sync's lock files: a holder's fake and
    store, as a host command's holder inherits its locks."""
    return holding_on(host, paths.LAYOUT.locks, **changes)


def locks_free(host):
    """Whether a host command could take its locks now (it lets them go)."""
    other = another(host)
    try:
        taken = other.for_command("parishkit-sync other")
    except locks.LockRefused:
        return False
    other.release(*taken)
    return True


# A command, in its one-off.


def test_a_command_runs_in_a_held_hardened_one_off_of_the_installed_image(host):
    host.podman.outcomes.append(Outcome(0, f"Open https://x/setup/{CODE}\n".encode()))
    status, out, errors = host_command(host, "setup", "--force")
    assert (status, errors) == (0, "")
    name = one_off(host)
    assert re.fullmatch(rf"parishkit-sync-run-{PID}-[0-9a-f]{{16}}", name)
    # The lookups unheld; the one-off held, keeping both locks (R-LCK-8,
    # R-LCK-16); a clean end (--rm removed it) calls nothing more.
    run_call = host.calls[-1]
    assert podman_calls(host) == [
        (LISTING, False),
        (("container", "exists", name), False),
        (oneoff.program(run_call)[1:], True),
    ]
    assert run_call.argv[: len(LAUNCHER) + 1] == (*LAUNCHER, locks.HOLD)
    assert len(run_call.locks) == 2
    assert oneoff.program(run_call) == (
        "/usr/bin/podman",
        "run",
        *("--rm", "--pull=never", "--log-driver", "none"),
        *("--name", name),
        *oneoff.HARDENED,
        *("--network", "parishkit-sync"),
        *oneoff.mounts(keyring_writable=False),
        IMAGE,
        *("--keyring-dir", str(paths.KEYRING), "setup", "--force"),
    )
    assert (run_call.what, run_call.limit, run_call.terminal) == (
        "parishkit-sync setup",
        tool.LIMIT,
        False,
    )
    assert host.podman.containers == {}
    # Its output reaches the terminal as it is, never the log (R-OTH-3).
    assert out == f"Open https://x/setup/{CODE}\n"
    assert "x/setup" not in log_of(host)
    assert locks_free(host)


@pytest.mark.parametrize(
    ("command", "network", "keys", "terminal"),
    [
        ("create-key", "none", "rw", False),
        ("rotate-key", "parishkit-sync", "rw", True),
        ("delete-key", "parishkit-sync", "rw", True),
        ("recover", "parishkit-sync", "ro", False),
        ("migrate", "parishkit-sync", "ro", False),
    ],
)
def test_only_the_key_commands_get_the_keyring_read_write(
    host, command, network, keys, terminal
):
    # R-OTH-4; the two that ask the administrator to confirm are terminal
    # calls, the terminal theirs for the call (R-PROC-7).
    host_command(host, command)
    (_, _, options, arguments, started_terminal) = host.podman.started[0]
    assert options["--network"] == [network]
    assert options["--volume"][-1] == f"{paths.KEYRING}:{paths.KEYRING}:{keys}"
    assert (started_terminal, "--tty" in options, "--interactive" in options) == (
        terminal,
        terminal,
        terminal,
    )
    assert arguments == ("--keyring-dir", str(paths.KEYRING), command)


def test_the_commands_status_is_the_runs_and_its_one_off_is_removed_by_name(host):
    host.podman.outcomes.append(Outcome(3, b"CommandError: no such key\n", leaves=True))
    status, out, _ = host_command(host, "delete-key", "k1")
    assert status == 3
    # Removed by its exact name after any end but a clean one, held too
    # (R-PROC-10, R-LCK-8).
    name = one_off(host)
    assert podman_calls(host)[-1] == (("rm", "--force", name), True)
    assert host.podman.containers == {}
    assert locks_free(host)
    assert "CommandError" not in out  # a terminal call: its output was its own


def test_a_failing_commands_output_is_passed_on(host):
    host.podman.outcomes.append(Outcome(1, b"failed\n"))
    status, out, errors = host_command(host, "migrate")
    assert (status, out, errors) == (1, "failed\n", "")
    # It may have been left: removed by name, and one already gone is fine.
    assert podman_calls(host)[-1] == (("rm", "--force", one_off(host)), True)


def test_a_one_off_stopped_at_its_limit_fails_the_run_and_is_removed(host):
    host.podman.outcomes.append(Outcome(timed_out=True, leaves=True))
    assert host_command(host, "setup")[0] == 1
    assert host.podman.containers == {}


def test_a_removal_that_fails_is_said_naming_the_one_off(host):
    host.podman.outcomes.append(Outcome(137, leaves=True))
    host.podman.scripted["rm"] = [Outcome(125, b"Error: storage is locked\n")]
    status, out, _ = host_command(host, "setup")
    name = one_off(host)
    assert status == 137
    assert f"The one-off container {name} could not be removed" in out
    assert f"sudo podman rm --force {name}" in out
    assert name in host.podman.containers
    assert locks_free(host)


def test_only_its_own_one_off_is_removed_never_a_name_like_it(host):
    # R-OTH-1: by its exact name. One that appeared meanwhile, though no
    # other host command runs, is not this run's to remove.
    other = "parishkit-sync-run-99-00000000000000ee"
    podman = host.podman

    def appearing(argv, call):
        """Podman, with another one-off made while this one runs."""
        if argv[1] == "run":
            podman.containers[other] = object()
        return podman(argv, call)

    host.programs[str(paths.PODMAN)] = appearing
    podman.outcomes.append(Outcome(1, leaves=True))
    host_command(host, "setup")
    assert list(podman.containers) == [other]
    rms = [arguments for arguments, _ in podman_calls(host) if arguments[0] == "rm"]
    assert rms == [("rm", "--force", one_off(host))]


def taking_the_name(host, answer=None):
    """Make Podman's ``run`` meet a container of another's with the run's
    own name, made after the run looked for one; or, with ``answer``,
    answer the run with ``answer(name)``, an ``Outcome``."""
    podman = host.podman

    def taking(argv, call):
        """Podman, with the one-off's name taken just before it starts."""
        if argv[1] == "run":
            name = argv[argv.index("--name") + 1]
            if answer is None:
                podman.containers[name] = Container("another-image")
            else:
                podman.scripted["run"] = [answer(name)]
        return podman(argv, call)

    host.programs[str(paths.PODMAN)] = taking


def looked_for(host):
    """The name the run looked for before it started its one-off."""
    (name,) = [a[2] for a, _ in podman_calls(host) if a[:2] == ("container", "exists")]
    return name


def test_a_one_off_whose_name_was_taken_meanwhile_is_never_removed(host):
    # R-OTH-1: Podman refuses the start, saying the name is in use, so
    # this run made no container; the one with the name is another's,
    # left as it is, and said so. Podman's own words are passed on.
    taking_the_name(host)
    status, out, _ = host_command(host, "setup")
    assert status == oneoff.FAILED
    name = looked_for(host)
    assert [arguments[0] for arguments, _ in podman_calls(host)] == [
        "ps",
        "container",
        "run",
    ]
    assert host.podman.containers[name].image == "another-image"
    assert f'the container name "{name}" is already in use' in out
    assert f"A container named {name} appeared after this command" in out
    assert f"A container named {name} appeared" in log_of(host)
    assert locks_free(host)


@pytest.mark.parametrize(
    "answer",
    [
        # Podman's own failure in other words; the same words for another
        # name; this name's words with the command's own status.
        lambda name: Outcome(125, b"Error: OCI runtime error\n", leaves=True),
        lambda name: Outcome(
            125, b'the container name "parishkit-sync" is already in use', leaves=True
        ),
        lambda name: Outcome(
            1, f'the container name "{name}" is already in use'.encode(), leaves=True
        ),
    ],
    ids=["other-failure", "other-name", "not-podmans-failure"],
)
def test_any_other_failed_start_is_still_removed_by_name(host, answer):
    taking_the_name(host, answer)
    host_command(host, "setup")
    assert podman_calls(host)[-1] == (("rm", "--force", looked_for(host)), True)


def test_a_terminal_command_ended_by_a_signal_is_128_plus_it(host):
    # A terminal call's status is the supervisor's: minus the signal.
    host.podman.outcomes.append(Outcome(-signal.SIGKILL, leaves=True))
    assert host_command(host, "rotate-key")[0] == 128 + signal.SIGKILL
    assert host.podman.containers == {}


def test_a_cleanup_step_that_fails_is_said_and_every_other_still_runs(
    host, monkeypatch
):
    # R-PROC-9: every step is tried. The removal is the first; the locks
    # still go after it fails, and the run's status is the command's.
    def failing(job):
        """A removal step that fails outright."""
        raise RuntimeError("the removal step broke")

    monkeypatch.setattr(tool.Job, "remove", failing)
    host.podman.outcomes.append(Outcome(3, leaves=True))
    status, out, _ = host_command(host, "setup")
    assert status == 3
    assert "A step of the cleanup failed: the removal step broke" in out
    assert locks_free(host)


# A call that could not be watched, an interrupt, a group left running.


def test_a_call_that_could_not_be_watched_ends_the_run_failing(host):
    host.podman.outcomes.append(Outcome(raises=Unwatched("parishkit-sync setup")))
    assert host_command(host, "setup")[0] == 1
    # Its one-off is removed by its exact name all the same.
    assert podman_calls(host)[-1] == (("rm", "--force", one_off(host)), True)
    assert host.podman.containers == {}


@pytest.mark.parametrize("command", sorted(tool.PROMPTING))
def test_a_prompting_command_without_a_terminal_is_refused_and_nothing_removed(
    host, command
):
    # Over ssh without -t, or from cron: the spawn refuses the terminal
    # call before its holder or Podman starts (R-PROC-7), so the run says
    # why, fails, lets its locks go, and removes nothing: no container was
    # made, and a held removal of a name that never existed would only be
    # one more call.
    said = (
        f"parishkit-sync {command} needs a terminal, and the tool's standard "
        "input is not one (piped or redirected?): run it directly in a terminal"
    )
    host.podman.scripted["run"] = [Outcome(raises=NoTerminal(said))]
    status, out, errors = host_command(host, command)
    assert (status, errors) == (1, "")
    assert said in out.splitlines()
    assert said in log_of(host)
    assert [arguments[0] for arguments, _ in podman_calls(host)] == [
        "ps",
        "container",
        "run",
    ]
    assert host.podman.containers == {} and host.podman.started == []
    assert locks_free(host)


def test_an_interrupt_ends_the_run_with_128_plus_it_after_cleanup(host, supervisor):
    supervisor.interrupts.handle(signal.SIGINT)
    host.podman.outcomes.append(Outcome(raises=Interrupted(signal.SIGINT)))
    status, out, _ = host_command(host, "setup", supervisor=supervisor)
    assert status == 128 + signal.SIGINT
    assert f"Stopped by signal {signal.SIGINT.value}; cleaning up." in out
    assert host.podman.containers == {}
    assert locks_free(host)


def test_a_one_off_stopped_for_its_output_fails_the_run_and_is_removed(host):
    # R-PROC-22: the supervisor stopped it, killed, so its client may have
    # left the container: removed by its exact name, and the run fails.
    host.podman.outcomes.append(Outcome(-signal.SIGKILL, overflowed=True, leaves=True))
    assert host_command(host, "migrate")[0] == 1
    assert podman_calls(host)[-1] == (("rm", "--force", one_off(host)), True)
    assert host.podman.containers == {}


@pytest.mark.parametrize(
    ("command", "status"),
    [
        ("ps", -signal.SIGKILL),
        # A Podman that ends cleanly on TERM: its 0 or 1 is still no answer.
        ("ps", 0),
        ("container", 1),
    ],
)
def test_a_lookup_stopped_for_its_output_refuses_saying_so(host, command, status):
    host.podman.scripted[command] = [Outcome(status, overflowed=True)]
    got, out, _ = host_command(host, "setup")
    assert got == 1
    assert "it wrote more output than its limit, so it was stopped" in out
    assert host.podman.started == []


NO_PODMAN = OSError(errno.ENOENT, os.strerror(errno.ENOENT), "/usr/bin/podman")


@pytest.mark.parametrize(
    ("command", "step"),
    [
        # The first call, a lookup: a host whose Podman is missing.
        ("ps", "listing the one-off containers"),
        ("container", "looking for a container named"),
        # The one-off itself: its spawn, its output file or its read-back.
        ("run", "parishkit-sync setup"),
    ],
)
def test_a_program_that_cannot_be_run_is_said_naming_its_step(host, command, step):
    host.podman.scripted[command] = [Outcome(raises=NO_PODMAN)]
    status, out, errors = host_command(host, "setup")
    assert (status, errors) == (1, "")
    (said,) = [line for line in out.splitlines() if line.startswith("Stopped: ")]
    assert said.startswith(f"Stopped: {step}")
    assert said.endswith(f"failed ({NO_PODMAN}).")
    # Said, so in the install log too, and cleanup ran: the locks are free.
    assert said in log_of(host)
    assert locks_free(host)


def test_an_unexpected_failure_still_cleans_up_and_repeats_the_logs_losses(
    host, supervisor
):
    # The one-off may have started before its call failed: it counts as
    # running, so it is removed by its exact name; and every message the
    # log failed to take is said again, this one's included.
    failing_log(host)
    host.podman.scripted["run"] = [Outcome(raises=OSError(errno.EIO, "read back"))]
    status, out, errors = host_command(host, "setup", supervisor=supervisor)
    assert status == 1
    assert podman_calls(host)[-1][0][:2] == ("rm", "--force")
    assert "Stopped: parishkit-sync setup failed ([Errno 5] read back)." in errors
    assert "is incomplete" in errors.splitlines()[-1]
    assert locks_free(host)


@pytest.mark.parametrize("status", [0, 3])
def test_a_log_that_cannot_be_closed_is_said_and_the_status_kept(
    host, monkeypatch, status
):
    # PS-R-014: closing the log may report a write it lost (EIO); said on
    # standard error, never in place of the command's status.
    def failing_close(log):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(durable.Log, "close", failing_close)
    host.podman.outcomes.append(Outcome(status))
    got, _, errors = host_command(host, "setup")
    assert got == status
    assert errors == (
        f"The command log {paths.COMMAND_LOG} may be incomplete: it could not "
        f"be closed ([Errno 5] {os.strerror(errno.EIO)}).\n"
    )


def test_a_group_that_would_not_empty_ends_the_run_with_1(host, supervisor):
    supervisor.unfinished.append("parishkit-sync setup")
    host.podman.outcomes.append(Outcome(raises=Unfinished("parishkit-sync setup")))
    assert host_command(host, "setup", supervisor=supervisor)[0] == 1


def test_the_supervisor_is_prepared_first_and_reports_to_the_log(host, supervisor):
    podman = host.podman

    def reporting(argv, call):
        """Podman, while the supervisor reports (a timeout, say)."""
        if argv[1] == "run":
            supervisor.report("said by the supervisor")
        return podman(argv, call)

    host.programs[str(paths.PODMAN)] = reporting
    status, out, _ = host_command(host, "setup", supervisor=supervisor)
    assert status == 0
    assert supervisor.syscalls.events[0] == ("prepare",)
    assert "said by the supervisor" in out
    assert "said by the supervisor" in log_of(host)


# The install log, and what it failed to take (PS-R-014).


def failing_log(host):
    """Make every write of a line to the install log fail, as on a full
    /var/log (each starts with its UTC timestamp, in 2023)."""
    write = host.fs_write

    def fs_write(fd, data):
        if bytes(data).startswith(b"2023-"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return write(fd, data)

    host.fs_write = fs_write


def test_messages_the_log_failed_to_take_are_said_again_after_cleanup(host):
    failing_log(host)
    host.podman.containers[LEFT] = object()
    status, out, errors = host_command(host, "setup")
    assert status == 1 and "is still there" in out
    assert errors.splitlines() == [
        out.rstrip("\n"),
        f"The command log {paths.COMMAND_LOG} is incomplete: the message above "
        "could not be written to it ([Errno 28] No space left on device).",
    ]


@pytest.mark.parametrize("status", [0, 3])
def test_the_exit_status_is_unchanged_by_what_the_log_failed_to_take(
    host, supervisor, status
):
    failing_log(host)
    # One of the supervisor's own (a timeout's, say) and one of the flow's
    # (a removal that failed, for a one-off that ended uncleanly): each
    # said again, in order, once cleanup has ended.
    supervisor.report_failures.append(("setup timed out", OSError("disk full")))
    host.podman.outcomes.append(Outcome(status, leaves=True))
    host.podman.scripted["rm"] = [Outcome(125)]
    got, _, errors = host_command(host, "setup", supervisor=supervisor)
    assert got == status
    lines = errors.splitlines()
    assert lines[0] == "setup timed out"
    removal = [line for line in lines if line.startswith("The one-off container")]
    assert len(removal) == (1 if status else 0)
    count = "2 messages" if status else "message"
    assert lines[-1].startswith(
        f"The command log {paths.COMMAND_LOG} is incomplete: the {count} above"
    )


def test_a_log_that_cannot_be_opened_loses_no_message(host):
    host.plant_dir(paths.COMMAND_LOG)  # a directory where the log belongs
    host.podman.containers[LEFT] = object()
    status, out, errors = host_command(host, "setup")
    assert status == 1
    assert errors.splitlines()[0] == out.rstrip("\n")
    assert "is incomplete" in errors and "Is a directory" in errors


def test_the_logs_directory_is_made_roots_alone_in_a_stock_var_log():
    # B-18: /var/log is root:syslog 0775; the log's directory, absent, is
    # made root:root 0700, and the log is opened in it.
    host = installed(log_dir=False)
    host.podman.containers[LEFT] = object()
    _, out, errors = host_command(host, "setup")
    assert errors == ""
    assert host.stat(paths.LOG_DIR) == ("dir", 0o700, 0, 0)
    assert "is still there" in log_of(host)


def test_a_log_directory_not_roots_alone_loses_no_message():
    # One the syslog group could have renamed into place: the log is not
    # opened there, and every message is said again on standard error.
    host = installed(log_dir=False)
    host.plant_dir(paths.LOG_DIR, mode=0o770, gid=SYSLOG)
    host.podman.containers[LEFT] = object()
    status, out, errors = host_command(host, "setup")
    assert status == 1
    assert errors.splitlines()[0] == out.rstrip("\n")
    assert "is incomplete" in errors
    assert (
        f"sudo chown root:root {paths.LOG_DIR} && sudo chmod 0700 {paths.LOG_DIR}"
        in errors
    )
    assert host.names(paths.LOG_DIR) == []


def test_an_install_log_not_roots_alone_loses_no_message_and_is_left_alone():
    # B-18: never re-owned or re-moded (another service's, in a directory
    # renamed into place, say); the run goes without it, every message
    # said again on standard error with the commands that make it right.
    host = installed(log_dir=False)
    host.plant_dir(paths.LOG_DIR, mode=0o700)
    host.plant(paths.COMMAND_LOG, b"theirs\n", mode=0o644, uid=1000)
    host.podman.containers[LEFT] = object()
    status, out, errors = host_command(host, "setup")
    assert status == 1
    assert errors.splitlines()[0] == out.rstrip("\n")
    log = paths.COMMAND_LOG
    assert "is incomplete" in errors
    assert "it is 1000:0 with mode 0644" in errors
    assert f"sudo chown root:root {log} && sudo chmod 0600 {log}" in errors
    assert host.stat(log) == ("file", 0o644, 1000, 0)
    assert host.read(log) == b"theirs\n"


def test_a_log_that_takes_everything_leaves_standard_error_empty(host):
    host.podman.containers[LEFT] = object()
    status, _, errors = host_command(host, "setup")
    assert (status, errors) == (1, "")
    assert LEFT in log_of(host)


# One host command at a time, and the state checks.


def test_a_second_host_command_is_refused_at_once_naming_the_first(host):
    first = another(host).for_command("parishkit-sync rotate-key")
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert (
        f"Another host command is running (parishkit-sync rotate-key, process {ME})"
        in out
    )
    assert len(first) == 2


def test_a_host_command_is_refused_while_the_installer_runs(host):
    another(host).for_installer()
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert locks.BUSY in out


def test_the_lock_names_this_command_for_a_second_one(host):
    host.podman.outcomes.append(Outcome(0))
    host_command(host, "setup")
    store = host.durable()
    note = store.read_note(store.open_lock(paths.COMMAND_LOCK))
    assert note == f"parishkit-sync setup, process {ME}"


def changing(**fields):
    """The record of an update from the installed release to the next."""
    running = Release("sync-v1.2.3", "1.2.3", IMAGE, {})
    target = Release("sync-v1.3.0", "1.3.0", IMAGE.replace("b", "c"), {})
    record = statefiles.changing_record(
        "run-1", running, target, "2027-01-01T00:00:00Z"
    )
    record |= {"stage": "change", "migrations": "finished", **fields}
    return json.dumps(record).encode() + b"\n"


AGAIN = "Run the installer of sync-v1.2.3 again. Then run this again."


def going_back(step, to="sync-v1.1.0", **fields):
    """The record that Sync goes back to ``to``, as a later updater writes it."""
    fields = {"format": 1, "step": step, "to_release": to, **fields}
    return json.dumps(fields).encode() + b"\n"


@pytest.mark.parametrize(
    ("planted", "content", "what", "way"),
    [
        (paths.PENDING, b"restart\n", "a restart of Sync is still pending", AGAIN),
        (paths.PENDING, b"", "a restart of Sync is still pending", AGAIN),
        (paths.HOLD, b"", f"Sync is held stopped ({paths.HOLD})", AGAIN),
        (
            *(paths.CHANGING, changing(), "sync-v1.3.0 that was cut short"),
            "sudo parishkit-sync-update --now --to sync-v1.2.3.",
        ),
        (
            *(paths.CHANGING, changing(failed=True), "sync-v1.3.0 that failed"),
            "sudo parishkit-sync-update --resume.",
        ),
        (
            *(paths.CHANGING, b"{}\n", f"{paths.CHANGING} cannot be used"),
            f"Stop here and ask for help: {state.HELP}",
        ),
        # Until the older release is recorded, state.json names the newer one's image.
        (
            *(paths.GOING_BACK, going_back("begun"), "back to sync-v1.1.0 has not"),
            "sudo parishkit-sync-update --go-back.",
        ),
        (
            *(paths.GOING_BACK, going_back("ended", later=1), "is not recorded yet"),
            "sudo parishkit-sync-update --record-running.",
        ),
        (
            *(paths.GOING_BACK, b"{}\n", f"{paths.GOING_BACK} cannot be used"),
            f"Stop here and ask for help: {state.HELP}",
        ),
    ],
)
def test_an_unfinished_change_refuses_and_names_what_ends_it(
    host, planted, content, what, way
):
    # R-REF-11: the portal may run the release before, or its database be
    # between releases, until the work is ended.
    host.plant(planted, content)
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert what in out and way in out
    assert "recover" not in out
    assert locks_free(host)


@pytest.mark.parametrize(
    "record",
    [going_back("copied"), going_back("ended", "sync-v1.2.3")],
    ids=["nothing-changed-yet", "recorded"],
)
def test_a_going_back_that_changed_nothing_or_is_recorded_refuses_nothing(host, record):
    host.plant(paths.GOING_BACK, record)
    host.podman.outcomes.append(Outcome(0))
    assert host_command(host, "setup")[0] == 0


def test_a_run_killed_after_the_new_release_started_runs_no_old_image(host):
    # The updater starts the new release before state.json names it. Killed
    # there, it leaves no hold and nothing pending: only the record says that
    # the database is the new release's.
    store = host.durable()
    state.place_hold(store)
    state.record_pending(store, ["restart"])
    host.plant(paths.CHANGING, changing())
    state.lift_hold(store)
    state.clear_pending(store, "restart")
    assert not state.held(store) and state.read_pending(store) == ()
    for command in ("setup", "migrate"):
        status, out, _ = host_command(host, command)
        assert (status, host.podman.started) == (1, [])
        assert "so nothing was run. The updater's next run ends it" in out


def test_a_lock_that_a_killed_run_left_says_how_long_it_can_be(host):
    store = host.durable()
    host.fs_flock(store.open_lock(paths.DEPLOYMENT_LOCK), True)
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert f"sudo fuser -v {paths.DEPLOYMENT_LOCK}. {tool.STILL_ENDING}" in out
    assert "after at most 16 minutes, any other after at most 61." in out


def test_without_an_installation_nothing_is_run(host):
    host.fs_unlink(paths.STATE)
    host.fs_unlink(paths.FILES.answers)
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert tool.NOT_INSTALLED in out
    # Nor beside a first install that began and has not finished.
    mark = {"id": "0", "began": "sync-v1.2.3", "release": "sync-v1.2.3"}
    mark = {"format": 1, "answers": {}, "install": mark}
    host.plant(paths.FILES.answers, json.dumps(mark).encode() + b"\n")
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert "has not finished, so nothing was run. Run the installer again." in out


def test_a_damaged_state_file_is_refused_in_the_installers_words(host):
    host.fs_unlink(paths.STATE)
    host.plant(paths.STATE, b"{}\n")
    with pytest.raises(state.Refused) as refused:
        state.installed_state(host.durable())
    status, out, _ = host_command(host, "setup")
    assert (status, host.calls) == (1, [])
    assert str(refused.value) in out


# The one-offs it refuses (R-LCK-12, R-LCK-16) and its own name (R-OTH-1).


def test_a_leftover_one_off_refuses_naming_it_and_how_to_remove_it(host):
    host.podman.containers[LEFT] = object()
    status, out, _ = host_command(host, "setup")
    assert status == 1
    # In the installer's own words: waited for first, and one that migrates or
    # restores is never to be removed unasked.
    why, advice = oneoff.left([LEFT])
    assert f"{why}, so nothing was run. {advice}" in out and LEFT in why
    # Refused and never removed: only the listing was made.
    assert podman_calls(host) == [(LISTING, False)]
    assert LEFT in host.podman.containers
    assert locks_free(host)


def test_a_leftover_whose_name_is_as_long_as_a_setup_code_is_named_whole(host):
    # A seven-digit process ID makes the name 43 characters, a setup
    # code's length: it is still named, in the log too.
    left = "parishkit-sync-run-1000000-00000000000000aa"
    host.podman.containers[left] = object()
    status, out, _ = host_command(host, "setup")
    assert status == 1 and len(left) == 43
    assert f"at work: {left}, so nothing was run" in out
    assert out.rstrip() in log_of(host)


def test_two_leftovers_are_named_and_the_others_counted(host):
    names = [f"parishkit-sync-run-78-00000000000000f{n}" for n in range(4)]
    host.podman.containers.update({name: object() for name in names[:2]})
    out = host_command(host, "setup")[1]
    assert f"at work: {names[0]}, {names[1]}, so nothing" in out
    host.podman.containers.update({name: object() for name in names})
    out = host_command(host, "setup")[1]
    assert f"at work: {names[0]}, {names[1]} and 2 more, so nothing" in out


def test_a_listing_that_fails_refuses(host):
    host.podman.scripted["ps"] = [Outcome(125, b"Error: database is locked\n")]
    status, out, _ = host_command(host, "setup")
    assert status == 1 and "Could not list the one-off containers" in out
    assert host.podman.started == []


def test_a_setup_code_in_what_a_run_says_is_scrubbed_on_the_terminal_and_log(host):
    # #3538: shown() knows no product's secrets; the run's own output
    # (flow.Run's, given Sync's layout) is what scrubs a code from it.
    host.podman.scripted["ps"] = [Outcome(125, f"Error: {CODE}\n".encode())]
    status, out, errors = host_command(host, "setup")
    assert status == 1 and "[setup code removed]" in out
    assert "[setup code removed]" in log_of(host)
    assert CODE not in out + errors + log_of(host)


def test_a_container_that_has_the_runs_name_already_is_refused_and_kept(host):
    host.token = Tokens("00000000000000aa")
    name = f"parishkit-sync-run-{PID}-00000000000000aa"
    host.podman.containers[name] = object()
    # A name the listing does not show (one made between the two looks,
    # say) is still never run over.
    host.podman.scripted["ps"] = [Outcome(0, b"")]
    status, out, _ = host_command(host, "setup")
    assert status == 1
    assert f"A container named {name} exists already" in out
    assert name in host.podman.containers
    assert [arguments for arguments, _ in podman_calls(host)] == [
        LISTING,
        ("container", "exists", name),
    ]


def test_a_failed_check_of_the_runs_name_refuses(host):
    host.podman.scripted["container"] = [Outcome(125, b"Error: boom\n")]
    status, out, _ = host_command(host, "setup")
    assert status == 1 and "Could not tell whether a container named" in out
    assert host.podman.started == []


# Usage.


@pytest.mark.parametrize(
    ("arguments", "status"),
    [
        ((), 2),
        (("--keyring-dir", "/x", "setup"), 2),
        (("Setup",), 2),
        (("recover", ""), 2),
        (("-h",), 0),
        (("--help",), 0),
    ],
)
def test_a_usage_mistake_runs_nothing(host, supervisor, arguments, status):
    got, out, _ = host_command(host, *arguments, supervisor=supervisor)
    assert (got, host.calls, supervisor.syscalls.events) == (status, [], [])
    assert "usage: sudo parishkit-sync COMMAND" in out and "1.2.3" in out
    assert ", ".join(tool.COMMANDS) in out


def test_the_commands_are_those_the_deployment_spec_lists():
    # setup, recover, the key commands and migrate, then backup (6.2),
    # whose one-off is backup.backup_call's, never command_call's.
    listed = ("setup", "recover", "create-key", "rotate-key", "delete-key")
    assert tool.COMMANDS == (*listed, "migrate", "backup")  # noqa: SIM300
    assert tool.RUNS == (*listed, "migrate")  # noqa: SIM300
    # The backup's own flow is named apart from the list's order.
    assert tool.BACKUP == "backup" and tool.BACKUP in tool.COMMANDS
    assert set(tool.RUNS) >= tool.KEY_COMMANDS | tool.OFFLINE | tool.PROMPTING
    with pytest.raises(ValueError, match="'backup' is not a command run so"):
        tool.command_call("x", LEFT, IMAGE, "backup", ("/parishkit/x",))


@pytest.mark.parametrize(
    "name", ["serve", "restore", "shell", "dbshell", "runserver", "flush", "x"]
)
def test_a_command_not_on_the_list_never_reaches_sync(host, supervisor, name):
    # Defence in depth for a command run as root: an unknown name is a
    # usage mistake, refused before any lock, log line or Podman call.
    got, out, _ = host_command(host, name, "--force", supervisor=supervisor)
    assert (got, host.calls, host.podman.calls) == (tool.USAGE_STATUS, [], [])
    assert supervisor.syscalls.events == []
    assert out.startswith(f"parishkit-sync does not run {name}.\n")
    assert not host.names(paths.LOG_DIR)


def test_a_setup_code_given_as_a_command_is_scrubbed(host, supervisor):
    # #3538: the output run makes before any run starts is given Sync's
    # secrets too, so a code typed as the command is never said back.
    got, out, errors = host_command(host, CODE, supervisor=supervisor)
    assert got == tool.USAGE_STATUS
    assert out.startswith("parishkit-sync does not run [setup code removed].\n")
    assert CODE not in out + errors


# The entry point: main, its launcher and the holder mode.


def test_the_launcher_starts_the_zipapp_with_python_isolated():
    assert tool.launcher("/usr/local/sbin/parishkit-sync") == LAUNCHER
    assert tool.launcher("x.pyz") == (
        "/usr/bin/python3",
        "-IS",
        os.path.realpath("x.pyz"),
    )


def test_the_launcher_names_the_real_file_not_a_link_or_a_relative_path(
    tmp_path, monkeypatch
):
    # Decision C: a link, or a path relative to a directory that may
    # change, could later name another file; the holder runs the file
    # this run started from, by its absolute path with no link in it.
    real = tmp_path / "real" / "parishkit-sync"
    real.parent.mkdir()
    real.write_bytes(b"")
    link = tmp_path / "link"
    link.symlink_to(real)
    expected = ("/usr/bin/python3", "-IS", os.path.realpath(real))
    assert tool.launcher(str(link)) == expected
    monkeypatch.chdir(tmp_path)
    assert tool.launcher("link") == expected
    assert tool.launcher("real/../real/parishkit-sync") == expected


def test_main_resolves_its_own_path_at_start_up(recorded, monkeypatch, tmp_path):
    real = tmp_path / "parishkit-sync"
    real.write_bytes(b"")
    (tmp_path / "link").symlink_to(real)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tool.sys, "argv", ["link", "setup"])
    tool.main("1.2.3")
    launcher = recorded.events[1][1][3]
    assert launcher[-1] == os.path.realpath(real)


class Recorded:
    """Records the calls main makes of what replaces its machine."""

    def __init__(self):
        self.events = []

    def __call__(self, name, result=None):
        """A stand-in for ``name`` that records its arguments."""

        def record(*arguments):
            self.events.append((name, arguments))
            return result

        return record


@pytest.fixture
def recorded(monkeypatch):
    """main's machine and flows replaced by recorders."""
    seen = Recorded()
    # The shared entry builds the machine for main (#3528).
    monkeypatch.setattr(tool.entry, "standard_descriptors", seen("descriptors"))
    monkeypatch.setattr(tool.entry, "report_stream", seen("stream", "STREAM"))
    monkeypatch.setattr(tool, "hold", seen("hold", 7))
    monkeypatch.setattr(tool, "run", seen("run", 5))
    return seen


@pytest.mark.parametrize("first", ["setup", locks.HOLD])
def test_main_first_makes_sure_of_descriptors_0_to_2(recorded, monkeypatch, first):
    monkeypatch.setattr(tool.sys, "argv", ["/x/parishkit-sync", first])
    tool.main("1.2.3")
    assert recorded.events[0] == ("descriptors", ())


def test_main_in_holder_mode_reads_its_environment_and_reports_to_report(
    recorded, monkeypatch
):
    arguments = [locks.HOLD, "parishkit-sync setup", "30.0", "10.0", "/usr/bin/podman"]
    monkeypatch.setattr(tool.sys, "argv", ["/x/parishkit-sync", *arguments])
    monkeypatch.setenv("PARISHKIT_TEST_VARIABLE", "kept")
    assert tool.main("1.2.3") == 7
    assert [name for name, _ in recorded.events] == ["descriptors", "hold"]
    held, machine, store, environment, stream = recorded.events[1][1]
    assert held == arguments and isinstance(machine, syscalls.Syscalls)
    # The real host's filesystem, for the lock files' own names.
    assert isinstance(store, durable.Durable) and isinstance(store.fs, real_host.Host)
    assert environment == dict(os.environ) and environment is not os.environ
    assert environment["PARISHKIT_TEST_VARIABLE"] == "kept"
    # The stream at REPORT is opened only when hold asks for it.
    assert stream() == "STREAM"
    assert recorded.events[2] == ("stream", (syscalls.REPORT,))


def test_main_runs_a_host_command_with_its_own_launcher(recorded, monkeypatch):
    monkeypatch.setattr(tool.sys, "argv", ["/x/parishkit-sync", "setup", "-v"])
    assert tool.main("1.2.3") == 5
    assert [name for name, _ in recorded.events] == ["descriptors", "run"]
    arguments, machine, supervisor, launcher, release = recorded.events[1][1]
    assert (arguments, launcher, release) == (
        ["setup", "-v"],
        tool.launcher("/x/parishkit-sync"),
        "1.2.3",
    )
    assert isinstance(machine, real_host.Host) and machine.supervisor is supervisor
    assert isinstance(supervisor.syscalls, syscalls.Syscalls)
    # Sync's own checks reach the shared host and supervisor (#3469).
    assert machine.call_check is oneoff.check
    assert supervisor.held == paths.LAYOUT.held_programs == (str(paths.COSIGN),)


def test_a_run_is_given_syncs_layout_and_without_one_is_refused():
    # The shared run reads no path of Sync's: the host command gives it
    # Sync's layout, and a run given none, or something else, is refused
    # before it touches anything (#3469).
    host = SyncHost()
    supervisor = Supervisor(Fake(), None, held=())
    job = tool.Job(host, supervisor, ("launcher",))
    assert job.layout is paths.LAYOUT
    for given in (None, paths.LAYOUT.locks):
        with pytest.raises(TypeError, match="product's layout"):
            flow.Run(given, host, supervisor, ("launcher",))
    assert host.operations == []


# A held call's program, as the flow holds it: its one-off, of the
# installed image, and the one-off's removal.
HELD_RUN = tool.command_call(
    "parishkit-sync setup", LEFT, IMAGE, "setup", ("--force",), 5.0
).argv
HELD_RM = ("/usr/bin/podman", "rm", "--force", LEFT)
NOT_HELD = "is not a call the flow holds"


def holder_arguments(*argv, limit="5.0"):
    """A holder mode's arguments for ``argv``, as ``Locks.held`` writes
    them."""
    return [locks.HOLD, "parishkit-sync setup", limit, "2.0", *argv]


def unopened():
    """A stream hold must not open: it is refused before."""
    raise AssertionError("the stream at REPORT was opened")


@pytest.mark.parametrize("argv", [HELD_RUN, HELD_RM], ids=["run", "rm"])
def test_the_holders_messages_go_to_its_stream_never_to_standard_output(
    host, capsys, argv
):
    # The program outlives its limit: the holder says so, to the stream
    # main gives it (the tool's standard error, at REPORT), and nothing
    # reaches its own standard output, which is the call's output.
    fake, store = holding(host)
    fake.program = Process()
    stream = io.StringIO()
    environment = {"PATH": "/usr/bin"}
    arguments = holder_arguments(*argv)
    status = tool.hold(arguments, fake, store, environment, lambda: stream)
    assert status == 128 + signal.SIGTERM
    assert "parishkit-sync setup did not finish within its limit" in stream.getvalue()
    assert capsys.readouterr() == ("", "")
    # Its locks are proved first; then it runs the program with the
    # environment main read (R-PROC-21).
    assert [event[0] for event in fake.events[:4]] == [
        "inherited_lock",
        "inherited_lock",
        "prepare",
        "spawn_member",
    ]
    assert fake.events[3] == ("spawn_member", argv, environment)


def refused(fake, store, arguments):
    """Run hold mode; return its status and what it said on standard
    error, once it is shown to have started nothing."""
    errors = io.StringIO()
    status = tool.hold(arguments, fake, store, {}, unopened, errors=errors)
    assert [event for event in fake.events if event[0] != "inherited_lock"] == []
    said = errors.getvalue()
    assert said.startswith("parishkit-sync hold is for the host command's own use")
    assert said.endswith(". Nothing was run.\n")
    return status, said


def test_a_holder_mode_run_directly_without_the_locks_is_refused(host):
    # ``sudo parishkit-sync hold x 60 1 /bin/sh``: sudo closes every
    # descriptor from 3 up, so none holds a lock, and nothing runs.
    fake = HolderFake()
    store = host.durable()
    status, said = refused(fake, store, holder_arguments("/bin/sh"))
    assert status == tool.USAGE_STATUS
    assert "descriptor 3 is not an open lock (Bad file descriptor)" in said
    assert fake.events == [("inherited_lock", 3)]


def test_a_holder_modes_refusal_scrubs_a_setup_code(host):
    # #3538: the refusal names the program it was given, which hold mode
    # scrubs with Sync's secrets (command.hold gives flow.hold them).
    fake, store = holding(host)
    status, said = refused(fake, store, holder_arguments(CODE))
    assert status == tool.USAGE_STATUS
    assert "refuses: [setup code removed] is not /usr/bin/podman" in said
    assert CODE not in said


def test_a_holder_mode_with_another_lock_is_refused(host):
    fake, store = holding(host)
    found, _ = fake.inherited[3]
    fake.inherited[3] = (found, frozenset())
    _, said = refused(fake, store, holder_arguments(*HELD_RUN))
    assert f"descriptor 3 does not hold {paths.DEPLOYMENT_LOCK} (shared)" in said


# Where the one-off's options end and its image starts, in HELD_RUN.
AT_IMAGE = HELD_RUN.index(IMAGE)


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        (("/bin/sh", "-c", "id"), "/bin/sh is not /usr/bin/podman"),
        (("/usr/local/bin/podman", "ps"), "is not /usr/bin/podman"),
        # The installer's apt-get is never a host command's (B-4).
        (("/usr/bin/apt-get", "update"), "/usr/bin/apt-get is not /usr/bin/podman."),
        (("/usr/bin/podman", "run", "--rm", IMAGE), NOT_HELD),
        # A bind of the host's root, with no other widening: refused for
        # its shape, not for --privileged (which oneoff.check refuses).
        ((*HELD_RUN[:AT_IMAGE], "--volume", "/:/host", IMAGE, "sh"), NOT_HELD),
        ((*HELD_RUN[:6], "--rm=false", IMAGE), NOT_HELD),
        (("/usr/bin/podman", "exec", "parishkit-sync", "sh"), NOT_HELD),
        (("/usr/bin/podman", "rm", "--force", "parishkit-sync"), NOT_HELD),
        (("/usr/bin/podman", "rm", LEFT), NOT_HELD),
        (("/usr/bin/podman", "rm", "--force", LEFT, "x"), NOT_HELD),
    ],
)
def test_a_holder_mode_with_a_program_the_flow_never_holds_is_refused(host, argv, why):
    fake, store = holding(host)
    status, said = refused(fake, store, holder_arguments(*argv))
    assert status == tool.USAGE_STATUS
    assert why in said


def widened(argv, at, *inserted, drop=0):
    """``argv`` with ``inserted`` put in at ``at``, ``drop`` arguments
    there replaced."""
    return (*argv[:at], *inserted, *argv[at + drop :])


CADDY = "docker.io/library/caddy@sha256:" + "c" * 64
NETWORK_AT = HELD_RUN.index("--network") + 1
READ_ONLY = HELD_RUN.index("--read-only")
# The one-off's run of each command but setup, as the flow writes it, for
# a widening that would fit another command's shape.
ROTATE = tool.command_call("x", LEFT, IMAGE, "rotate-key", ()).argv
CREATE = tool.command_call("x", LEFT, IMAGE, "create-key", ()).argv


@pytest.mark.parametrize(
    "argv",
    [
        # The review's call: a bind of the host's root, the host's
        # network, seccomp off, Caddy's image (always there, root by
        # default), each of them alone after it.
        (
            *("/usr/bin/podman", "run", "--rm", "--pull=never"),
            *("--log-driver", "none", "--volume", "/:/host", "--network", "host"),
            *("--security-opt", "seccomp=unconfined", CADDY, "sh"),
        ),
        widened(HELD_RUN, AT_IMAGE, "--volume", "/:/host"),
        widened(HELD_RUN, NETWORK_AT, "host", drop=1),
        widened(HELD_RUN, AT_IMAGE, "--security-opt", "seccomp=unconfined"),
        widened(HELD_RUN, AT_IMAGE, CADDY, drop=1),
        # The installed image by a tag, not its digest.
        widened(
            HELD_RUN, AT_IMAGE, "ghcr.io/epiphany40223/parishkit-sync:1.2.3", drop=1
        ),
        widened(HELD_RUN, AT_IMAGE, "--cap-add", "SYS_ADMIN"),
        widened(HELD_RUN, AT_IMAGE, "--privileged"),
        # The hardening out of run_call's order (--read-only last).
        widened(widened(HELD_RUN, READ_ONLY, drop=1), AT_IMAGE - 1, "--read-only"),
        # The terminal flags apart, or for a command that does not prompt.
        widened(HELD_RUN, AT_IMAGE, "--interactive"),
        widened(HELD_RUN, AT_IMAGE, "--tty"),
        widened(HELD_RUN, AT_IMAGE, "--interactive", "--tty"),
        widened(ROTATE, ROTATE.index("--tty"), drop=1),
        # The keyring read-write for a command that is not a key command.
        widened(HELD_RUN, AT_IMAGE - 1, f"{paths.KEYRING}:{paths.KEYRING}:rw", drop=1),
        # A mount of another volume in place of one of Sync's.
        widened(HELD_RUN, AT_IMAGE - 3, "other:/parishkit/sync", drop=1),
        # Another network for create-key, or none for another command.
        widened(CREATE, CREATE.index("none"), "host", drop=1),
        widened(HELD_RUN, NETWORK_AT, "none", drop=1),
        # Not a one-off's name; an option slipped in before the image.
        widened(HELD_RUN, HELD_RUN.index(LEFT), "parishkit-sync", drop=1),
        widened(HELD_RUN, AT_IMAGE, "--"),
        widened(HELD_RUN, 2, "--rm", drop=0),
        # A command Sync's flow never runs in a one-off.
        widened(HELD_RUN, AT_IMAGE + 3, "serve", drop=1),
        # A removal of more than one one-off, or with another option.
        ("/usr/bin/podman", "rm", "--force", "--all"),
        ("/usr/bin/podman", "rm", "-f", LEFT),
        ("/usr/bin/podman", "rm", "--force", "--volumes", LEFT),
    ],
)
def test_hold_mode_refuses_every_widening_of_the_flows_shape(host, argv):
    # Defence in depth: were the descriptor check ever passed, the
    # program check still bounds a holder mode to exactly what the flow
    # runs. Each case is one change from a call the flow holds.
    fake, store = holding(host)
    status, said = refused(fake, store, holder_arguments(*argv))
    assert status == tool.USAGE_STATUS
    assert NOT_HELD in said


def test_the_trip_wire_widenings_pass_oneoff_check():
    # So the refusals above are the flow's shape's own, not the run-time
    # check's: these widenings get past it, as the review found.
    for argv in (
        widened(HELD_RUN, AT_IMAGE, "--volume", "/:/host"),
        widened(HELD_RUN, NETWORK_AT, "host", drop=1),
        widened(HELD_RUN, AT_IMAGE, "--security-opt", "seccomp=unconfined"),
        widened(HELD_RUN, AT_IMAGE, CADDY, drop=1),
    ):
        oneoff.check(supervise.Call("x", argv, 5.0, 1.0))


@pytest.mark.parametrize("damage", ["missing", "damaged"])
def test_hold_mode_without_a_readable_state_file_refuses_a_run(host, damage):
    # The image a run may use is the installed one: with no state.json to
    # say which, no run is held. A removal needs no image.
    fake, store = holding(host)
    if damage == "missing":
        store.remove(paths.STATE)
    else:
        store.write(paths.STATE, b"{}\n")
    _, said = refused(fake, store, holder_arguments(*HELD_RUN))
    assert f"{paths.STATE} cannot be read for the installed image" in said
    assert tool.held_call(holder_arguments(*HELD_RM), fake, store).argv == HELD_RM


def test_hold_mode_pins_the_image_to_the_installed_one(host):
    # Another digest of Sync's own image, one installed before, say.
    fake, store = holding(host)
    other = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "d" * 64
    _, said = refused(
        fake, store, holder_arguments(*widened(HELD_RUN, AT_IMAGE, other, drop=1))
    )
    assert NOT_HELD in said


@pytest.mark.parametrize("command", tool.RUNS)
def test_hold_mode_accepts_every_call_the_flow_holds(host, command):
    # Each command's one-off (its network, its keyring's mode, a terminal
    # for a prompting one), with Sync's own arguments, and its removal
    # after an end that is not clean: exactly what the flow hands its
    # holders, read back from the calls it made.
    host.podman.outcomes.append(Outcome(3, leaves=True))
    status, _, _ = host_command(host, command, "--name", "x", "--", "-y")
    assert status == 3
    held = [call for call in host.calls if call.locks]
    assert [oneoff.program(call)[1] for call in held] == ["run", "rm"]
    fake, store = holding(host)
    for call in held:
        arguments = list(call.argv[len(LAUNCHER) :])
        assert tool.held_call(arguments, fake, store).argv == oneoff.program(call)


def test_the_flows_shapes_cover_each_network_keyring_and_terminal():
    # What the test above accepts, so no shape is left out of it.
    shapes = {
        (
            call[call.index("--network") + 1],
            call[call.index(IMAGE) - 1][-2:],
            "--tty" in call,
        )
        for call in (
            tool.command_call("x", LEFT, IMAGE, command, ()).argv
            for command in tool.RUNS
        )
    }
    assert shapes == {
        ("parishkit-sync", "ro", False),
        ("none", "rw", False),
        ("parishkit-sync", "rw", True),
    }


@pytest.mark.parametrize(
    "arguments",
    [
        [locks.HOLD],
        holder_arguments(*HELD_RUN, limit="soon"),
        holder_arguments(*HELD_RUN, limit="inf"),
    ],
)
def test_a_holder_mode_with_arguments_held_did_not_write_is_refused(host, arguments):
    fake, store = holding(host)
    assert refused(fake, store, arguments)[0] == tool.USAGE_STATUS


# The host's own pieces the entry point uses.


def descriptor_open(fd):
    """Whether ``fd`` is open in this process."""
    try:
        os.fstat(fd)
    except OSError:
        return False
    return True


def test_a_closed_standard_descriptor_gets_dev_null_in_its_place():
    first, second = os.pipe()
    os.close(first)
    os.close(second)
    null = os.stat(paths.DEV_NULL)
    try:
        # One above a closed one: /dev/null is moved there, and the
        # descriptor it opened at first is closed again.
        real_host.standard_descriptors((second,))
        assert not descriptor_open(first)
        # The lowest closed one, as 0 is: /dev/null opens there itself.
        real_host.standard_descriptors((first,))
        for fd in (first, second):
            found = os.fstat(fd)
            assert stat.S_ISCHR(found.st_mode) and found.st_rdev == null.st_rdev
            assert os.get_inheritable(fd)
    finally:
        for fd in (first, second):
            if descriptor_open(fd):
                os.close(fd)


def test_an_open_standard_descriptor_is_left_as_it_is():
    read, write = os.pipe()
    try:
        real_host.standard_descriptors((read, write))
        assert stat.S_ISFIFO(os.fstat(read).st_mode)
        assert not os.get_inheritable(read)
    finally:
        os.close(read)
        os.close(write)


@pytest.fixture
def output_file(tmp_path):
    """A call's output file, as the host reads it back: open read-write,
    left at its end, as the call left it."""
    fd = os.open(tmp_path / "output", os.O_RDWR | os.O_CREAT, 0o600)
    yield fd
    os.close(fd)


def test_a_calls_output_is_read_back_whole_within_the_limit(output_file):
    os.write(output_file, b"0123456789")
    assert real_host.read_all(output_file, limit=10) == b"0123456789"
    assert real_host.read_all(output_file) == b"0123456789"


def test_a_calls_output_past_the_limit_is_cut_saying_how_much(output_file):
    # R-PROC-22: at most the limit is read back, so a runaway call cannot
    # exhaust the tool's memory; the rest is named, never silently lost.
    os.write(output_file, b"x" * 25)
    assert real_host.read_all(output_file, limit=10) == (
        b"x" * 10 + b"\n[15 more bytes of its output were cut]\n"
    )


def test_the_read_back_is_bounded_by_the_output_limit():
    assert real_host.read_all.__defaults__ == (supervise.OUTPUT_LIMIT,)


def test_the_standard_descriptors_are_0_1_and_2():
    assert real_host.standard_descriptors.__defaults__ == ((0, 1, 2),)


def test_a_report_stream_writes_to_its_descriptor_and_leaves_it_open():
    read, write = os.pipe()
    try:
        stream = real_host.report_stream(write)
        out = tool.output.Output(None, terminal=stream, secrets=paths.SECRETS)
        out.say("the lock is kept ✓")
        stream.close()
        assert os.read(read, 100) == "the lock is kept ✓\n".encode()
        assert descriptor_open(write)
    finally:
        os.close(read)
        os.close(write)


def test_the_built_zipapp_carries_the_host_command():
    built = tools.TOOLS["parishkit-sync"]
    assert (built.entry, built.published) == (tools.named("command")[0], True)
    assert set(tools.named("command", "host", "syscalls", "oneoff", "locks")) <= set(
        built.modules
    )
