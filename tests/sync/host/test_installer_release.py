"""release.json, after apt (tier L, task 7.2c2): its working directory
made fresh and removed (R-PROC-11), its download (R-OTH-8), its strict
shape (R-OTH-6) and its Sync image compared, by release, with the
record's ``to_image`` and ``state.json``'s. Each run is held to
``acquired``: it ends after acquisition, nothing of the portal's
changed, the working directory gone.
"""

import errno
import json
import os
import re
import signal
from pathlib import PurePosixPath

import pytest
from hosttools.fakecurl import Download, scripted
from hosttools.test_supervise import Fake

from parishkit.hosttools.supervise import Interrupted, Supervisor
from parishkit.sync.host import installer as tool
from parishkit.sync.host import paths, release, state

from .fakepodman import Outcome
from .test_command import FIELDS, IMAGE
from .test_installer import CADDY, RELEASE, REPO, installer_run, log_of, published
from .test_installer_state import (
    RESTORED,
    ROLLBACK,
    ROLLBACK_ARG,
    acquired,
    change,
    host_with,
)
from .test_installer_state import release as installed

WORK = paths.WORK_DIR
OTHER = f"{release.SYNC_REPOSITORY}@sha256:" + "e" * 64
AGAIN = "was published again with another image"
CANNOT = "release.json of sync-v1.2.3 cannot be used: "
TRACED = f"Removed {WORK}, which an earlier run killed outright left."


def ended(host, *arguments, **harness):
    """``acquired``'s run, confirmed, after acquisition; what it said."""
    host.answers = ["yes"]
    return acquired(host, *arguments, **harness)


def body(**fields):
    """release.json for 1.2.3 with ``fields`` in place (None: dropped)."""
    content = {"version": RELEASE, "sync_image": IMAGE, "caddy_image": CADDY}
    content |= fields
    return json.dumps({k: v for k, v in content.items() if v is not None}).encode()


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (body(caddy_image=None), "its fields are sync_image, version, not "),
        (body(extra="x"), "its fields are caddy_image, extra, sync_image, version"),
        (body()[:-1] + b', "version": "1.2.3"}', "a field appears more than once"),
        (body()[:-1] + b', "x": NaN}', "it holds a value JSON does not allow"),
        (b"[]", "it is not a JSON object"),
        (b"\xff{}", "it is not UTF-8 text"),
        (b"{", "it is not whole JSON"),
        (body(version=1), "a field is not a string"),
        (body(version="1.2.4"), "it is for version 1.2.4, not 1.2.3"),
        (body(sync_image="ghcr.io/other/parishkit-sync@sha256:" + "b" * 64), ""),
        (body(sync_image=f"{release.SYNC_REPOSITORY}:1.2.3"), ""),
        (body(sync_image=f"{release.SYNC_REPOSITORY}@sha256:" + "B" * 64), ""),
        (body(sync_image=OTHER.replace("-sync@", "-sync-rehearsal@")), ""),
        (body(caddy_image="docker.io/library/caddy:2.8.4"), "caddy_image, "),
        (body(version="1.2.\x1b[2J"), "it is for version 1.2.\\x1b[2J, not"),
    ],
)
def test_a_release_json_of_any_other_shape_is_refused(data, why):
    host = host_with()
    host.curl.scripted = [scripted(body=data)]
    out = ended(host)
    assert out.startswith(CANNOT + (why or "sync_image, ")), out
    assert f"report it at {release.REPORT}" in out and "\x1b" not in out
    assert host.curl.calls[0][-1] == release.url(RELEASE)


def test_one_byte_past_its_limit_is_refused():
    host = host_with()
    host.curl.scripted = [scripted(body=b" " * release.LIMIT + b"{")]
    assert "is larger than 65536 bytes" in ended(host)
    # Exactly at its limit passes.
    whole = published() + b" " * (release.LIMIT - len(published()))
    host.curl.scripted = [scripted(body=whole)]
    assert ended(host).startswith(tool.NOT_YET)
    # Removed by its name once read: cleanup's walk finds nothing in it.
    ops = host.operations
    walk = max(i for i, op in enumerate(ops) if op[::2] == ("fs_open_dir", WORK.name))
    assert "fs_unlink_at" not in [op[0] for op in ops[walk:]]


@pytest.mark.parametrize(
    ("download", "said"),
    [
        (scripted(6, b"curl: (6) Could not resolve host\n", b"000"), "resolve"),
        (scripted(22, code=b"404"), "Is sync-v1.2.3 published, with its release"),
        (scripted(22, code=b"429"), "try again later"),
        (scripted(60, b"curl: (60) SSL certificate problem\n", b"000"), "(TLS)"),
        (scripted(63, code=b"200", body=b"{"), "larger than 65536 bytes"),
        (Download(Outcome(timed_out=True)), "did not finish within its limit"),
    ],
)
def test_a_failed_download_ends_in_its_words_and_leaves_no_file(download, said):
    host = host_with()
    host.curl.scripted = [download]
    out = ended(host)
    assert out.startswith(
        f"Could not download release.json from {release.url('1.2.3')}"
    )
    assert said in out and out.endswith(f"{tool.PORTAL}\n")


def test_the_404_hint_names_the_releases_page():
    host = host_with()
    host.curl.scripted = [scripted(22, code=b"404")]
    assert f"? See {tool.RELEASE_PAGE}sync-v1.2.3. " in ended(host)


SLOW = change("1.1.0", "1.2.3", to_image=OTHER)


@pytest.mark.parametrize(
    ("fields", "record", "arguments", "refused"),
    [
        # to_image, whenever the record goes to this release.
        (installed("1.1.0"), change("1.1.0", "1.2.3"), (), False),
        (installed("1.1.0"), SLOW, (), True),
        (installed("1.3.0"), {**RESTORED, "to_image": OTHER}, (), True),
        (installed("1.3.0"), {**ROLLBACK, "to_image": OTHER}, ROLLBACK_ARG, True),
        # A record going elsewhere is not compared (back where it came from).
        (FIELDS, change("1.2.3", "1.3.0", to_image=OTHER), ROLLBACK_ARG, False),
        # 7.2-Q16, whenever state.json names this release.
        ({**FIELDS, "sync_image": OTHER}, None, (), True),
        ({**installed("1.1.0"), "sync_image": OTHER}, None, (), False),
        ({**FIELDS, "release": "rehearsal", "sync_image": OTHER}, None, (), False),
    ],
)
def test_the_image_is_compared_by_release_never_replaced(
    fields, record, arguments, refused
):
    host = host_with(fields, record, held=record is not None)
    out = ended(host, *arguments)
    if not refused:
        assert out.startswith(tool.NOT_YET), out
        return
    # Both images named, no way past it offered: the release's side.
    assert AGAIN in out and IMAGE in out and OTHER in out
    assert tool.PORTAL in out
    assert f"; the release's side of this is {release.REPUBLISHED}." in out


def test_an_interrupt_during_curl_ends_the_run_and_cleanup_removes_its_work():
    host = host_with()
    supervisor = Supervisor(Fake(), None, held=())

    def interrupted(argv, call):
        supervisor.interrupts.handle(signal.SIGTERM)
        raise Interrupted(signal.SIGTERM)

    host.programs[str(paths.CURL)] = interrupted
    out = ended(host, supervisor=supervisor, status=143)
    assert out.startswith("Stopped by signal 15; cleaning up.")


def chain(host, levels):
    """A chain of ``levels`` directories at the working directory's name,
    the top's the first, a link to /etc in the last."""
    path = WORK
    for level in range(1, levels):
        path /= str(level)
    host.plant_dir(path, mode=0o700)
    host.plant_link(path / "link", "/etc")


def test_a_leftover_is_removed_by_its_name_and_the_run_goes_on():
    host = host_with()
    chain(host, 15)
    assert ended(host, left=(*map(str, range(1, 15)), "link")) == f"{tool.NOT_YET}\n"
    # Not in what the run did, but one line of the install log: a trace
    # of the run killed outright that left it.
    lines = [line for line in log_of(host).splitlines() if "earlier run" in line]
    assert len(lines) == 1 and lines[0].endswith(TRACED)
    host = host_with()
    host.plant(WORK, b"a file")
    assert ended(host, left=(WORK.name,)).endswith(f"{tool.NOT_YET}\n")
    assert log_of(host).count(TRACED) == 1


def test_a_leftover_past_its_bounds_is_refused_with_its_removal():
    host = host_with()
    chain(host, 16)
    out = ended(host)
    assert out.startswith(
        f"{WORK}, an earlier run's working directory, could not be removed: "
        f"{WORK}/1/2/3/4/5/6/7/8/9/10/11/12/13/14/15 takes the tree past 16 "
        f"levels. Remove it ({tool.REMOVE_WORK}), then run the installer again. "
    )
    assert host.stat(WORK / "1") is not None


def test_cleanup_leaves_what_is_not_the_directory_it_made():
    host = host_with()
    host.answers = ["yes"]

    def swapped(argv, call):
        # Another directory at the name by cleanup (only root could).
        del host._lookup(PurePosixPath("/run")).entries[WORK.name]
        host.plant(WORK / "theirs", b"kept")
        raise OSError(5, "Input/output error")

    host.programs[str(paths.CURL)] = swapped
    _, out, _ = installer_run(host)
    assert f"Left {WORK} as it is: it is not the one this run made." in out
    assert host.read(WORK / "theirs") == b"kept" and not host._handles


def test_the_release_is_the_workflows_and_its_address_the_installers():
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    assert re.search(r"\n  SYNC_IMAGE: (\S+)\n", workflow)[1] == release.SYNC_REPOSITORY
    assert (
        tool.RELEASE_PAGE == "https://github.com/epiphany40223/parishkit/releases/tag/"
    )
    assert release.url("1.2.3") == (
        "https://github.com/epiphany40223/parishkit/releases/download/sync-v1.2.3/"
        "release.json"
    )
    assert release.LIMIT == 65536 and release.TOTAL == 60
    assert state.by_digest(CADDY)


def test_a_working_directory_cleanup_cannot_remove_is_said(monkeypatch):
    host = host_with()
    host.answers = ["yes"]
    rmdir = host.fs_rmdir_at

    def busy(at, name):
        if name == WORK.name:
            raise OSError(errno.EBUSY, "Device or resource busy")
        return rmdir(at, name)

    monkeypatch.setattr(host, "fs_rmdir_at", busy)
    status, out, _ = installer_run(host)
    assert status == 1 and out.endswith(
        f"Could not remove {WORK} (Device or resource busy): the next run "
        f"removes it, or {tool.REMOVE_WORK}.\n"
    )


def test_a_working_directory_gone_before_cleanup_is_said():
    host = host_with()
    host.answers = ["yes"]

    def gone(argv, call):
        del host._lookup(PurePosixPath("/run")).entries[WORK.name]
        raise OSError(5, "Input/output error")

    host.programs[str(paths.CURL)] = gone
    status, out, _ = installer_run(host)
    assert status == 1 and not host._handles
    assert out.endswith(f"{WORK} was gone already: this run did not remove it.\n")


def test_a_leftover_gone_before_it_is_opened_is_no_refusal():
    host = host_with()
    host.plant_dir(WORK, mode=0o700)
    host.plant(WORK / "file")
    real = host.fs_open_dir

    vanished = []

    def vanishing(at, name):
        # Once: between the leftover's look and its open.
        if name == WORK.name and not vanished:
            vanished.append(name)
            del host._lookup(PurePosixPath("/run")).entries[name]
        return real(at, name)

    host.fs_open_dir = vanishing
    assert ended(host, left=(WORK.name,)) == f"{tool.NOT_YET}\n"
    assert "earlier run" not in log_of(host)


# A name of the walk's, read from the disk: a control character, and one
# longer than a message shows.
ODD = "\x1b[2J" + "y." * 150


def odd_mount(host):
    """A directory of ``ODD``'s name in the working directory, on a
    filesystem of its own, so the walk stops there."""
    host.plant_dir(WORK, mode=0o700)
    host.plant(WORK / ODD / "file")
    host.mount(WORK / ODD, 4096)


def shown_odd(out):
    """Whether ``out`` gave ``ODD`` only escaped and cut."""
    return "\x1b" not in out and "\\x1b[2J" in out and "y." * 150 not in out


def test_a_leftovers_odd_name_is_shown_bounded():
    host = host_with()
    odd_mount(host)
    out = ended(host)
    assert out.startswith(f"{WORK}, an earlier run's working directory, could not")
    assert "is on another filesystem. Remove it" in out and shown_odd(out)


def test_an_odd_name_cleanup_stops_at_is_shown_bounded():
    host = host_with()
    host.answers = ["yes"]

    def mounting(argv, call):
        odd_mount(host)
        raise OSError(5, "Input/output error")

    host.programs[str(paths.CURL)] = mounting
    _, out, _ = installer_run(host)
    assert "is on another filesystem): the next run removes it" in out
    assert shown_odd(out)


@pytest.mark.parametrize(
    ("fail", "said"),
    [
        (
            "unlink",
            f"{WORK}, an earlier run's working directory, could not be removed: "
            "Operation not permitted; it may be immutable (lsattr, then chattr "
            f"-i). Remove it ({tool.REMOVE_WORK}), then run the installer again.",
        ),
        (
            "mkdir",
            f"{WORK} could not be made (No space left on device). Remove whatever "
            f"is there ({tool.REMOVE_WORK}), then run the installer again.",
        ),
        (
            "run",
            f"The installer's working directory {WORK} cannot be made: /run is "
            "writable by others than root (mode 0777).",
        ),
    ],
)
def test_the_working_directorys_other_refusals(monkeypatch, fail, said):
    host = host_with()
    if fail == "unlink":
        host.plant(WORK, b"a file")
        monkeypatch.setattr(host, "fs_unlink_at", refuse(errno.EPERM))
    elif fail == "mkdir":
        monkeypatch.setattr(host, "fs_mkdir_at", refuse(errno.ENOSPC))
    else:
        host._lookup(PurePosixPath("/run")).mode = 0o777
    # The harness: status 1, nothing left open (cleanup closed /run).
    assert ended(host) == f"{said} {tool.PORTAL}\n"


def refuse(number):
    """A primitive that fails with ``number``."""

    def failing(*arguments):
        raise OSError(number, os.strerror(number))

    return failing


def test_without_its_identity_the_working_directory_is_never_removed():
    host = host_with()
    host.answers = ["yes"]
    make, look = host.fs_mkdir_at, host.fs_fstat
    made = []

    def making(*arguments):
        made.append(make(*arguments))
        return made[-1]

    def failing(fd):
        # Its identity cannot be read, and another directory takes the
        # name (only root could).
        if made == [fd]:  # the first look at the new directory
            made.append(None)
            del host._lookup(PurePosixPath("/run")).entries[WORK.name]
            host.plant(WORK / "theirs", b"kept")
            raise OSError(errno.EIO, "Input/output error")
        return look(fd)

    host.fs_mkdir_at, host.fs_fstat = making, failing
    status, out, _ = installer_run(host)
    assert status == 1 and not host._handles
    assert out.endswith(
        f"Ownership of {WORK} could not be established, so it was left.\n"
    )
    assert host.read(WORK / "theirs") == b"kept"


def test_a_mount_at_the_working_directorys_name_is_told_to_unmount_no_rm():
    host = host_with()
    host.plant_dir(WORK, mode=0o700)
    host.plant(WORK / "theirs", b"kept")
    host.mount(WORK, 4096)
    out = ended(host)
    assert out == f"{tool.MOUNTED} {tool.PORTAL}\n" and "rm " not in out
    assert (
        f"Something is mounted at {WORK}; unmount it (sudo umount {WORK}), "
        "then run the installer again."
    ) == tool.MOUNTED
    assert host.read(WORK / "theirs") == b"kept"


@pytest.mark.parametrize(
    "owner", [{"uid": 1000}, {"gid": 5}, {"mode": 0o755}, {"mode": 0o1700}]
)
def test_a_leftover_not_roots_own_0700_is_left_for_the_administrator(owner):
    host = host_with()
    host.plant_dir(WORK, **{"mode": 0o700, **owner})
    host.plant(WORK / "theirs", b"kept")
    assert ended(host) == f"{tool.NOT_OURS} {tool.PORTAL}\n"
    assert tool.NOT_OURS.endswith(
        "is not root's own 0700 directory: look at what it holds and remove it "
        "yourself, then run the installer again."
    )
    assert host.read(WORK / "theirs") == b"kept"


def test_the_removal_command_never_crosses_onto_another_filesystem():
    assert (
        f"sudo rm -rf --one-file-system --preserve-root=all {WORK}"
    ) == tool.REMOVE_WORK
