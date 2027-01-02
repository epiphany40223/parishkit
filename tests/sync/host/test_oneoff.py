"""One-off containers, against the fake Podman (tier L).

Naming (R-OTH-1), hardening as the smoke test runs Sync (R-OTH-2, 4, 7),
the run-time check each host makes before it starts anything, Podman's
absent statuses (R-REF-10), the listing (R-LCK-12) and removal by exact
name (R-PROC-10). Nothing here starts a program: the guard holds every
test to that.
"""

import errno
import re
from pathlib import Path

import pytest

from parishkit.hosttools import locks
from parishkit.hosttools.host import Host
from parishkit.hosttools.supervise import Call
from parishkit.sync.host import command, oneoff, paths

from .fakepodman import Outcome
from .synchost import SyncHost

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
NAME = "parishkit-sync-run-4321-00000000000000a1"
LAUNCHER = ("/usr/bin/python3", "-IS", "/usr/local/sbin/parishkit-sync")
# The required starts of a run and a create, as run_call writes them.
RUN = ("/usr/bin/podman", "run", "--rm", "--pull=never", "--log-driver", "none")
CREATE = ("/usr/bin/podman", "create", "--log-driver", "none")


def held(call):
    """``call`` as a lock holder runs it (``locks.Locks.held``'s form)."""
    arguments = (locks.HOLD, call.what, repr(call.limit), repr(call.grace))
    return Call(
        call.what,
        (*LAUNCHER, *arguments, *call.argv),
        call.limit,
        call.grace,
        terminal=call.terminal,
        locks=(3, 4),
    )


def sync_run(*options, terminal=False):
    """A one-off of Sync's image."""
    return oneoff.run_call(
        "parishkit-sync setup", NAME, IMAGE, options, ("setup",), 30, terminal
    )


# Naming (R-OTH-1).


def test_a_one_offs_name_is_the_prefix_the_pid_and_a_token():
    assert oneoff.name(4321, "00000000000000a1") == NAME
    assert oneoff.NAME.fullmatch(NAME)


@pytest.mark.parametrize(
    ("pid", "token"),
    [(0, "0" * 16), (-1, "0" * 16), (12, "0" * 15), (12, "A" * 16), (12, "0" * 17)],
)
def test_a_name_without_the_pid_and_a_whole_token_is_refused(pid, token):
    with pytest.raises(ValueError, match="not a one-off"):
        oneoff.name(pid, token)


# Hardening (R-OTH-2, R-OTH-4, R-OTH-7).


def smoke_hardened():
    """smoke.sh's HARDENED array, word by word."""
    smoke = (ROOT / "deploy" / "sync" / "smoke.sh").read_text(encoding="utf-8")
    (words,) = re.findall(r"^HARDENED=\((.*)\)$", smoke, re.MULTILINE)
    return tuple(words.split())


def test_one_offs_are_hardened_exactly_as_the_smoke_test_runs_sync():
    assert smoke_hardened() == oneoff.HARDENED


def unit_volumes():
    """Sync's unit's volumes, as Podman's ``--volume`` values."""
    unit = (ROOT / "deploy" / "sync" / "host" / "parishkit-sync.container").read_text()
    found = re.findall(r"^Volume=(.*)$", unit, re.MULTILINE)
    return [value.replace(".volume:", ":") for value in found]


def test_one_offs_mount_what_syncs_unit_mounts_and_the_keyring_at_its_host_path():
    mounts = oneoff.mounts(keyring_writable=False)
    values = list(mounts[1::2])
    assert set(mounts[0::2]) == {"--volume"}
    # The unit's data, static and bootstrap mounts; its keyring is mounted
    # where Sync is told it is (--keyring-dir), the host's own path. What the
    # updater says is for the Dashboard, so no one-off has it.
    other = (str(paths.KEYRING), str(paths.FILES.status_dir))
    unit = [v for v in unit_volumes() if not v.startswith(other)]
    assert values[:3] == unit
    assert values[3] == f"{paths.KEYRING}:{paths.KEYRING}:ro"
    writable = oneoff.mounts(keyring_writable=True)
    assert writable[-1] == f"{paths.KEYRING}:{paths.KEYRING}:rw"
    assert writable[:-1] == mounts[:-1]


def test_a_one_off_runs_hardened_removed_unpulled_unlogged_by_name_and_digest():
    call = sync_run("--network", "none")
    assert call.argv == (
        "/usr/bin/podman",
        "run",
        *("--rm", "--pull=never", "--log-driver", "none"),
        *("--name", NAME),
        *oneoff.HARDENED,
        *("--network", "none"),
        IMAGE,
        "setup",
    )
    assert (call.limit, call.grace, call.terminal) == (30, oneoff.GRACE, False)


@pytest.mark.parametrize(
    "image",
    [
        "ghcr.io/epiphany40223/parishkit-sync:latest",
        "--privileged",
        "-v/:/host",
        "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "A" * 64,
    ],
)
def test_an_image_not_named_by_its_digest_is_refused(image):
    # By digest only, and so never read as an option (R-OTH-7).
    with pytest.raises(ValueError, match="by its digest"):
        oneoff.run_call("x", NAME, image, (), ("setup",), 30)


def test_a_one_off_must_have_a_one_offs_name():
    with pytest.raises(ValueError, match="not a one-off"):
        oneoff.run_call("x", "parishkit-sync", IMAGE, (), ("setup",), 30)


# The run-time check: what each host refuses before it starts anything.


@pytest.mark.parametrize("wrap", [lambda call: call, held], ids=["unheld", "held"])
@pytest.mark.parametrize(
    "argv",
    [
        ("/usr/bin/podman", "run", "--rm", "--pull=never", IMAGE),
        ("/usr/bin/podman", "run", "--pull=never", "--log-driver", "none", IMAGE),
        ("/usr/bin/podman", "run", "--rm", "--log-driver", "none", IMAGE),
        ("/usr/bin/podman", "run", "--log-driver", "none", "--rm", "--pull=never"),
        ("/usr/bin/podman", "run", "--rm", "--pull=never", "--log-driver", "k8s-file"),
        ("/usr/bin/podman", "run", "-e", "--rm", "--pull=never", "--log-driver"),
        ("/usr/bin/podman", "create", IMAGE),
        ("/usr/bin/podman", "create", "--log-driver", "journald", IMAGE),
        ("/usr/bin/podman", "container", "run", "--rm", "--pull=never", IMAGE),
        ("/usr/bin/podman", "container", "create", "--log-driver", "none", IMAGE),
        ("/usr/bin/podman", "--log-level=debug", "run"),
        ("/usr/bin/podman",),
        ("/usr/local/bin/podman", "run", IMAGE),
        # pflag takes a repeated flag's last value: a later one, in any
        # spelling, would override the required one.
        (*RUN, "--log-driver", "journald", IMAGE),
        (*RUN, "--log-driver=journald", IMAGE),
        (*RUN, "--rm=false", IMAGE),
        (*RUN, "--pull=always", IMAGE),
        (*RUN, "--pull", "always", IMAGE),
        (*RUN, "--log-opt", "path=/tmp/x", IMAGE),
        (*RUN, "--log-opt=max-size=1g", IMAGE),
        (*RUN, "--rm", IMAGE),
        (*RUN, "--name", NAME, *oneoff.HARDENED, "--rm=false", IMAGE),
        (*CREATE, "--log-driver=k8s-file", IMAGE),
        (*CREATE, "--log-opt", "tag=x", IMAGE),
        # Read by arity: an option's value is never the image. The
        # review's case, an option the flows never write whose value is
        # shaped like the image...
        (*RUN, "--env", IMAGE, "--log-driver=journald", IMAGE, "setup"),
        # ...and one they do write.
        (*RUN, "--name", IMAGE, "--log-driver=journald", IMAGE, "setup"),
        # A "--" that is a value ends nothing.
        (*RUN, "--name", "--", "--log-driver=journald", IMAGE),
        (*RUN, "--volume", "--", "--pull", "always", IMAGE),
        # Any form the table does not know: another option, a short one, a
        # flag given a value, a look-alike (--rmi), a lone "-".
        (*RUN, "--env", "X=1", IMAGE),
        (*RUN, "-v", "/:/host", IMAGE),
        (*RUN, "--read-only=true", IMAGE),
        (*RUN, "--tty=false", IMAGE),
        (*RUN, "--rmi", IMAGE),
        (*RUN, "-", IMAGE),
        # The required flags somewhere, but not first: after the image
        # they are the image's command's, and Podman's default log driver
        # would take everything it prints.
        ("/usr/bin/podman", "run", "--name", NAME, "--rm", "--pull=never", IMAGE)
        + ("--log-driver", "none"),
        ("/usr/bin/podman", "run", "--name", NAME, *RUN[2:], IMAGE),
        # A value option with no value, or no image at all.
        (*RUN, "--name"),
        (*RUN, "--name", NAME),
        (*RUN, "--"),
        RUN,
        CREATE,
    ],
)
def test_the_check_refuses_a_container_without_its_flags(argv, wrap):
    with pytest.raises(oneoff.Unsafe):
        oneoff.check(wrap(Call("podman", argv, 5, 1)))


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        ((*RUN, "--env", IMAGE, IMAGE), "may not be given --env here"),
        ((*RUN, "--rm=false", IMAGE), "may not be given --rm=false here"),
        ((*RUN, "--name", NAME), "is given no image"),
        ((*RUN, "--pull", "always", IMAGE), "may not give --pull always again"),
    ],
)
def test_a_refusal_names_what_it_refuses(argv, said):
    with pytest.raises(oneoff.Unsafe, match=said):
        oneoff.check(Call("podman run", argv, 5, 1))


def test_every_option_the_flows_write_is_in_the_arity_table():
    # run_call's options, every command's own and the hardening.
    for name in command.COMMANDS:
        argv = sync_run(*command.options(name)).argv
        written = [arg for arg in argv[len(RUN) :] if arg.startswith("--")]
        assert {arg.split("=", 1)[0] for arg in written} <= set(oneoff.OPTIONS)
        oneoff.check(Call("x", argv, 5, 1))


def test_a_later_override_is_refused_naming_it():
    argv = (*RUN, "--name", NAME, "--pull=always", IMAGE)
    with pytest.raises(oneoff.Unsafe, match="may not give --pull=always again"):
        oneoff.check(Call("podman run", argv, 5, 1))


def test_the_check_refuses_any_program_but_cosign_through_a_held_descriptor():
    # The supervisor refuses such a call too, given Sync's held programs
    # (M1); here, with argv[0] naming something else, it is refused before
    # it starts, Podman or not, since argv[0] is not then what runs.
    cosign = Call("cosign", (str(paths.COSIGN), "verify"), 5, 1, program_fd=9)
    oneoff.check(cosign)
    for argv in ((str(paths.PODMAN), "run", "image"), ("/usr/bin/true",)):
        unchecked = Call("x", argv, 5, 1)
        object.__setattr__(unchecked, "program_fd", 9)
        with pytest.raises(oneoff.Unsafe, match=f"only {paths.COSIGN} may run"):
            oneoff.check(unchecked)


@pytest.mark.parametrize(
    "argv",
    [
        # After the image, they are the command's own arguments.
        (*RUN, IMAGE, "setup", "--rm", "--pull=always", "--log-driver=x"),
        # After "--", which ends Podman's options.
        (*RUN, "--", "image", "--rm=false"),
        # After an image by name: Podman stops reading its own options at
        # the image (run and create take none after it).
        (*RUN, "--name", NAME, "image", "--pull=always"),
        # A value that looks like a guarded option is the value.
        (*RUN, "--name", "--rm", IMAGE),
        (*RUN, "--volume=--log-driver=journald", IMAGE),
        (*RUN, "--name", NAME, "--", IMAGE, "--rm"),
        (*CREATE, "--rm", IMAGE),
    ],
)
def test_the_guarded_options_count_only_before_the_image(argv):
    oneoff.check(Call("x", argv, 5, 1))
    oneoff.check(held(Call("x", argv, 5, 1)))


@pytest.mark.parametrize(
    "argv",
    [
        sync_run().argv,
        ("/usr/bin/podman", "create", "--log-driver", "none", IMAGE),
        ("/usr/bin/podman", "container", "exists", NAME),
        ("/usr/bin/podman", "rm", "--force", NAME),
        ("/usr/bin/systemctl", "run"),
    ],
)
def test_the_check_lets_through_what_the_tools_run(argv):
    oneoff.check(Call("x", argv, 5, 1))
    oneoff.check(held(Call("x", argv, 5, 1)))


def test_a_held_calls_program_is_read_after_the_holders_arguments():
    call = sync_run()
    assert oneoff.program(held(call)) == call.argv
    assert oneoff.program(call) == call.argv


class Unstarted:
    """A supervisor that fails the test if anything is run."""

    def run(self, call):
        raise AssertionError(f"started {call.argv}")


def test_the_real_host_checks_a_call_before_it_starts_anything():
    unsafe = Call("podman run", ("/usr/bin/podman", "run", "--rm", IMAGE), 5, 1)
    for call in (unsafe, held(unsafe)):
        with pytest.raises(oneoff.Unsafe):
            Host(oneoff.check, Unstarted()).run(call)


def test_a_real_host_without_its_products_check_is_refused():
    # The shared host names no product's check (#3469): Sync passes
    # oneoff.check, and a host given none is refused when it is built,
    # never one that would start a call unchecked.
    with pytest.raises(TypeError):
        Host()
    with pytest.raises(TypeError, match="check"):
        Host(None, Unstarted())


def test_the_fake_host_checks_a_call_as_the_real_one_does():
    host = SyncHost()
    unsafe = Call("podman run", ("/usr/bin/podman", "run", "--rm", IMAGE), 5, 1)
    with pytest.raises(oneoff.Unsafe):
        host.run(held(unsafe))
    assert host.calls == [] and host.podman.calls == []


# Podman's answers (R-REF-10).


@pytest.fixture
def host():
    return SyncHost()


def test_a_container_exists_by_podmans_0_and_is_absent_by_its_1(host):
    assert oneoff.exists(host.run, NAME) is False
    host.podman.containers[NAME] = object()
    assert oneoff.exists(host.run, NAME) is True
    assert host.podman.calls == [("container", "exists", NAME)] * 2


@pytest.mark.parametrize(
    "outcome",
    [Outcome(125, b"Error: cannot connect"), Outcome(2), Outcome(timed_out=True)],
)
def test_any_other_answer_to_exists_refuses(host, outcome):
    host.podman.scripted["container"] = [outcome]
    with pytest.raises(oneoff.OneOffError, match=f"named {NAME} exists"):
        oneoff.exists(host.run, NAME)


def test_a_volume_exists_by_podmans_0_and_is_absent_by_its_1(host):
    # B-5: the installer's lookup of Sync's data volume.
    assert oneoff.volume_exists(host.run, oneoff.DATA_VOLUME) is False
    host.podman.volumes.add(oneoff.DATA_VOLUME)
    assert oneoff.volume_exists(host.run, oneoff.DATA_VOLUME) is True
    assert host.podman.calls == [("volume", "exists", "parishkit-sync-data")] * 2
    # The fake models that exact shape and nothing wider.
    with pytest.raises(AssertionError, match="does not model"):
        host.run(Call("x", ("/usr/bin/podman", "volume", "exists"), 5.0, 1.0))


@pytest.mark.parametrize(
    "outcome",
    [Outcome(125, b"Error: cannot connect"), Outcome(2), Outcome(timed_out=True)],
)
def test_any_other_answer_to_volume_exists_refuses(host, outcome):
    host.podman.scripted["volume"] = [outcome]
    with pytest.raises(oneoff.OneOffError, match="volume parishkit-sync-data exists"):
        oneoff.volume_exists(host.run, oneoff.DATA_VOLUME)


def test_an_image_exists_by_podmans_0_and_is_absent_by_its_1(host):
    # B-21: the installer's lookup of the images state.json names.
    image = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
    assert oneoff.image_exists(host.run, image) is False
    host.podman.images.add(image)
    assert oneoff.image_exists(host.run, image) is True
    assert host.podman.calls == [("image", "exists", image)] * 2
    assert host.calls[0].what == f"looking for the image {image}"
    # Only an image named by its digest is asked for; the fake models
    # that exact shape and nothing wider.
    with pytest.raises(ValueError, match="by its digest"):
        oneoff.image_exists(host.run, "--all")
    with pytest.raises(AssertionError, match="does not model"):
        host.run(Call("x", ("/usr/bin/podman", "image", "exists"), 5.0, 1.0))
    bounded = (Outcome(timed_out=True), Outcome(overflowed=True))
    for outcome in (Outcome(125, b"Error: no"), Outcome(2), *bounded):
        host.podman.scripted["image"] = [outcome]
        with pytest.raises(oneoff.OneOffError, match=f"image {image} exists \\("):
            oneoff.image_exists(host.run, image)


def test_the_listing_finds_every_one_off_running_or_not(host):
    for made in ("parishkit-sync-run-1-" + "0" * 16, "parishkit-sync-run-2-x"):
        host.podman.containers[made] = object()
    host.podman.containers["parishkit-sync"] = object()
    host.podman.containers["my-parishkit-sync-run-3"] = object()
    assert oneoff.listing(host.run) == [
        "parishkit-sync-run-1-" + "0" * 16,
        "parishkit-sync-run-2-x",
    ]
    assert host.podman.calls == [
        (
            *("ps", "--all", "--filter", "name=^parishkit-sync-run-"),
            *("--format", "{{.Names}}"),
        )
    ]


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome(125, b"Error: cannot connect to Podman"),
        Outcome(1),
        Outcome(timed_out=True),
        Outcome(0, b"parishkit-sync\n"),
    ],
)
def test_a_listing_that_fails_or_lists_another_name_refuses(host, outcome):
    host.podman.scripted["ps"] = [outcome]
    with pytest.raises(oneoff.OneOffError, match="nothing was run"):
        oneoff.listing(host.run)


def test_a_removal_is_podmans_rm_force_of_the_exact_name():
    removal = oneoff.removal(NAME)
    assert removal.argv == ("/usr/bin/podman", "rm", "--force", NAME)
    assert (removal.limit, removal.grace) == (oneoff.CALL_LIMIT, oneoff.GRACE)


def test_a_one_off_is_removed_by_its_exact_name_running_or_not(host):
    host.podman.containers[NAME] = object()
    host.podman.containers[NAME + "0"] = object()
    oneoff.remove(host.run, NAME)
    assert host.podman.calls == [("rm", "--force", NAME)]
    assert list(host.podman.containers) == [NAME + "0"]


def test_a_one_off_already_gone_is_podmans_1_and_counts_as_removed(host):
    oneoff.remove(host.run, NAME)
    assert host.podman.calls == [("rm", "--force", NAME)]


@pytest.mark.parametrize(
    "outcome", [Outcome(125, b"Error: storage"), Outcome(2), Outcome(timed_out=True)]
)
def test_a_removal_that_fails_raises_naming_the_one_off(host, outcome):
    host.podman.scripted["rm"] = [outcome]
    with pytest.raises(
        oneoff.OneOffError, match=f"remove the one-off container {NAME}"
    ):
        oneoff.remove(host.run, NAME)


@pytest.mark.parametrize("pattern", ["parishkit-sync-run-*", oneoff.PREFIX, "--all"])
def test_only_an_exact_name_is_ever_removed(host, pattern):
    with pytest.raises(ValueError, match="not a one-off"):
        oneoff.remove(host.run, pattern)
    assert host.podman.calls == []


def test_a_run_refused_for_its_taken_name_is_read_as_one(host):
    # The fake answers in Podman's words for a name in use, with 125.
    host.podman.images.add(IMAGE)
    host.podman.containers[NAME] = object()
    assert oneoff.name_taken(host.run(sync_run()), NAME)


@pytest.mark.parametrize(
    ("outcome", "terminal"),
    [
        # Another name's words; another failure; the words with a status
        # that is not Podman's own failure (the command's, say); a call
        # stopped at its limit; a terminal call, whose output is not read.
        (Outcome(125, b'the container name "parishkit-sync" is already in use'), 0),
        (Outcome(125, b"Error: OCI runtime error"), 0),
        (Outcome(1, f'the container name "{NAME}" is already in use'.encode()), 0),
        (Outcome(timed_out=True, output=f'"{NAME}" is already in use'.encode()), 0),
        (Outcome(125, f'the container name "{NAME}" is already in use'.encode()), 1),
    ],
)
def test_no_other_end_of_a_run_is_read_as_its_name_taken(host, outcome, terminal):
    host.podman.images.add(IMAGE)
    host.podman.scripted["run"] = [outcome]
    assert not oneoff.name_taken(host.run(sync_run(terminal=bool(terminal))), NAME)


def test_podmans_words_are_shown_bounded_and_escaped(host):
    host.podman.scripted["rm"] = [Outcome(125, b"Error: \x1b[2J" + b"x" * 500)]
    with pytest.raises(oneoff.OneOffError) as refused:
        oneoff.remove(host.run, NAME)
    assert "\x1b" not in str(refused.value) and "\\x1b" in str(refused.value)
    assert "characters)" in str(refused.value)


# The fake Podman answers as Podman does.


def test_the_fake_runs_a_one_off_and_removes_it_at_its_end(host):
    host.podman.images.add(IMAGE)
    host.podman.outcomes.append(Outcome(3, b"said\n"))
    result = host.run(sync_run())
    assert (result.ended.status, result.output) == (3, b"said\n")
    assert host.podman.containers == {}
    (started,) = host.podman.started
    assert started[:2] == (NAME, IMAGE) and started[3] == ("setup",)


def test_the_fake_keeps_a_one_off_whose_client_was_killed(host):
    host.podman.images.add(IMAGE)
    host.podman.outcomes.append(Outcome(137, leaves=True))
    host.run(sync_run())
    assert host.podman.containers[NAME].running


def test_the_fake_refuses_a_taken_name_and_an_image_not_pulled(host):
    result = host.run(sync_run())
    assert result.ended.status == 125 and b"image not known" in result.output
    host.podman.images.add(IMAGE)
    host.podman.containers[NAME] = object()
    result = host.run(sync_run())
    assert result.ended.status == 125 and b"already in use" in result.output
    assert host.podman.started == []


def test_the_fake_answers_only_what_it_models(host):
    for argv in (
        ("/usr/bin/podman", "pull", IMAGE),
        ("/usr/bin/podman", "ps"),
        ("/usr/bin/podman", "rm", NAME),
    ):
        with pytest.raises(AssertionError, match="does not model"):
            host.run(Call("x", argv, 5, 1))
    # An option the tools never pass: the host's check refuses it before
    # the fake sees it, and the fake, given it, does not model it.
    privileged = sync_run("--privileged")
    with pytest.raises(oneoff.Unsafe):
        host.run(privileged)
    with pytest.raises(AssertionError, match="does not model"):
        host.podman(privileged.argv, privileged)


def test_a_program_with_no_fake_fails_the_test(host):
    # The fakes are the only programs a tier L test reaches.
    for program in ("/usr/bin/apt", "/usr/bin/docker", "/usr/local/bin/podman"):
        with pytest.raises(AssertionError, match="has no fake"):
            host.run(Call("x", (program, "ps"), 5, 1))


def test_the_fake_host_refuses_a_held_call_whose_lock_is_not_open(host):
    # As the real spawn would: a holder gets a lock only while the tool
    # still holds it, so cleanup removes the one-off before it lets the
    # locks go.
    host.plant_dir("/run")
    store = host.durable()
    fd = store.open_lock(paths.DEPLOYMENT_LOCK)
    removal = ("/usr/bin/podman", "rm", "--force", NAME)
    arguments = (locks.HOLD, "podman rm", "5", "1")
    call = Call("podman rm", (*LAUNCHER, *arguments, *removal), 5, 1, locks=(fd,))
    assert host.run(call).ended.status == 1  # absent: Podman's 1
    store.release_lock(fd)
    with pytest.raises(OSError) as closed:
        host.run(call)
    assert closed.value.errno == errno.EBADF
    assert len(host.podman.calls) == 1
