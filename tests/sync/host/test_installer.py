"""The installer's entry point, options, trust check, locks and holder
mode (tier L, task 7.1a).

``installer.run`` against the fake host, with a supervisor over
test_supervise's recording ``Syscalls``: usage mistakes refused before
any lock, log line or program (B-11, B-12's parsing); the trust check of
the zipapp's own file (B-1); the locks, intent then deployment, both
exclusive, with their waits bounded (R-LCK-1 to 4, B-10); the run's end
for now, nothing changed. ``main`` and ``hold`` with their machine
replaced, and holder mode's exact shapes: a restore's one-off pinned to
the unfinished change's record (B-2), the removal of a one-off, every
one-step widening refused, every call the flow holds accepted, and each
tool's holder mode refusing the other's locks and calls (B-3, B-4); every
limit finite (B-30). Nothing here starts a program or sends a signal: the
guard holds every test to that. Tier P runs a held call through the built
zipapp (process/test_installer.py).
"""

import contextlib
import errno
import hashlib
import io
import json
import math
import os
import re
import signal
from pathlib import Path, PurePosixPath

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.test_locks import HolderFake
from hosttools.test_supervise import START, Fake, Process

from parishkit.hosttools import build, durable, locks, supervise, syscalls
from parishkit.hosttools import host as real_host
from parishkit.hosttools.supervise import Supervisor
from parishkit.sync.host import (
    backup,
    oneoff,
    packages,
    paths,
    release,
    state,
    tools,
)
from parishkit.sync.host import command as host_command
from parishkit.sync.host import installer as tool

from .test_command import IMAGE, LEFT, holding, installed, widened
from .test_command import holder_arguments as command_holder_arguments

RELEASE = "1.2.3"
ZIPAPP = PurePosixPath("/root/parishkit-sync-install-1.2.3.pyz")
LAUNCHER = ("/usr/bin/python3", "-IS", str(ZIPAPP))
# The release a rollback goes back from, and its image (state.json's
# while the rollback is unfinished).
NEWER = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "e" * 64
ROLLBACK = {
    "from_release": "sync-v1.3.0",
    "from_version": "1.3.0",
    "from_image": NEWER,
    "to_release": "sync-v1.2.3",
    "to_version": "1.2.3",
    "to_image": IMAGE,
    "rollback_from": "sync-v1.3.0",
    "rollback_backup": "/var/backups/parishkit-sync/sync-20231114T221320Z.sqlite3",
}
NOT_HELD = "is not a call the flow holds"
# The copy: root's install reads its standard input, which the
# administrator's own shell opened; root never opens the refused path.
INSTALL = "sudo install -m 0600 -o root -g root /dev/stdin"
# The end of every trust-check refusal that gives commands: the
# machine's check of /root's fresh copy against SHA256SUMS, then its
# rename to the release's name and the run of that, each only if the
# step before succeeded. Written out, not built by the code: the check
# is of this release's own file, listed in text mode or (the name after
# a "*") in binary mode, and of no other, made of the fresh copy.
CHECKED_RUN = (
    """ && awk 'NF == 2 && ($2 == "parishkit-sync-install-1.2.3.pyz" || """
    """$2 == "*parishkit-sync-install-1.2.3.pyz") """
    """{print $1 " *parishkit-sync-install-1.2.3.pyz.new"}' SHA256SUMS | """
    "sudo sh -c 'cd /root && sha256sum -c --strict'"
    " && sudo mv -f /root/parishkit-sync-install-1.2.3.pyz.new"
    " /root/parishkit-sync-install-1.2.3.pyz"
    " && sudo python3 -IS /root/parishkit-sync-install-1.2.3.pyz"
)


def advice(source):
    """The end of a refusal that gives commands, for the refused file
    ``source`` (as the shell is given it): a fresh copy made beside
    /root's from the file the administrator's shell opens, never an
    install onto /root's copy itself, then the check, the rename over
    /root's copy and the run."""
    return (
        "Make a fresh copy of it in root's own directory, check that copy "
        "against SHA256SUMS (in the directory you run this from), and run "
        "that copy, with the commands below. If the check fails, the "
        f"unchecked copy stays at {ZIPAPP}.new and is not run: remove it "
        f"(sudo rm -f {ZIPAPP}.new). The commands: "
        f"{INSTALL} {ZIPAPP}.new < {source}" + CHECKED_RUN + "\n"
    )


# The repository's root, for the documents a test holds to the code.
REPO = Path(__file__).resolve().parents[3]


ACCOUNT = ("10001", "parishkit-sync")
OS_RELEASE = b'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nID=ubuntu\nVERSION_ID="24.04"\n'


def ubuntu(host, content=OS_RELEASE):
    """Make the fake host Ubuntu 24.04 as it ships: its os-release in
    /usr/lib, /etc's a link to it (B-17), and systemd's systemctl."""
    host.plant(paths.SYSTEMCTL, mode=0o755)
    host.plant(paths.OS_RELEASE_FALLBACK, content, mode=0o644)
    host.plant_link(paths.OS_RELEASE, "../usr/lib/os-release")


def published(version=RELEASE, image=IMAGE, **fields):
    """A release.json's content: release ``version``'s, Sync's image
    ``image``, Caddy's image as the release workflow writes it, and any
    ``fields`` more or in place."""
    content = {"version": version, "sync_image": image, "caddy_image": CADDY}
    return json.dumps({**content, **fields}, indent=2).encode() + b"\n"


# The fakes' cosign (task 7.2d2), and the pin each run is given for it
# (``pinned``): its directory, 0755 as the installer makes it, and the
# file, kept by every run that does not test cosign; a download of it,
# when one is made, gives the same bytes.
FAKE_COSIGN = fakecosign.BINARY
FAKE_PIN = hashlib.sha256(FAKE_COSIGN).hexdigest()
COSIGN_URL = release.cosign_url("amd64")


@contextlib.contextmanager
def pinned(pin=FAKE_PIN):
    """``release.COSIGN_PINS`` with ``pin`` for x86_64 while a run lasts,
    the real table again after it (the pin's own tests read that)."""
    real = release.COSIGN_PINS
    release.COSIGN_PINS = {"x86_64": ("amd64", pin)}
    try:
        yield
    finally:
        release.COSIGN_PINS = real


def plant_cosign(host, content=FAKE_COSIGN):
    """Plant cosign's directory and cosign in it, as the installer makes
    them, and the download of the fakes' cosign."""
    host.plant(paths.COSIGN, content, mode=0o755)
    host.curl.defaults[COSIGN_URL] = scripted(body=FAKE_COSIGN)


def ready(record=None, log_dir=True):
    """An installed fake host with the installer in /root (root's 0700),
    root's 0644, the fakes' cosign (``plant_cosign``), and ``record`` as
    the unfinished change's, if given; without the install log's
    directory unless ``log_dir``."""
    host = installed(log_dir)
    ubuntu(host)
    # The fixtures' name resolves, and one more that a test may give.
    host.getent.names = {
        "sync.example.org": ["203.0.113.7"],
        "portal.example.net": ["2001:db8::7", "203.0.113.8"],
    }
    host.plant_dir("/root", mode=0o700)
    host.plant(ZIPAPP, b"PK zipapp", mode=0o644)
    # Its release's release.json, the same image as state.json's.
    host.curl.defaults[release.url(RELEASE)] = scripted(body=published())
    plant_cosign(host)
    if record is not None:
        state.write_record(host.durable(), record)
    return host


@pytest.fixture
def host():
    return ready()


def installer_run(host, *arguments, supervisor=None, zipapp=str(ZIPAPP)):
    """Run the installer; return its status, output and errors."""
    supervisor = supervisor or Supervisor(Fake(), None, held=())
    out, errors = io.StringIO(), io.StringIO()
    with pinned():
        status = tool.run(
            list(arguments), host, supervisor, zipapp, RELEASE, out, errors
        )
    return status, out.getvalue(), errors.getvalue()


def log_of(host):
    """The install log's text."""
    return host.read(paths.INSTALL_LOG).decode()


def another(host):
    """Another tool's Locks over the same host."""
    other = Supervisor(Fake(), None, held=())
    other.prepare()
    return locks.Locks(host.durable(), other, [].append, paths.LAYOUT.locks)


def free(host):
    """Whether another installer could take its locks now (it lets them
    go again)."""
    other = another(host)
    try:
        taken = other.for_installer()
    except locks.LockRefused:
        return False
    other.release(*taken)
    return True


# Usage (B-11, B-12's parsing): a mistake changes nothing at all.


@pytest.mark.parametrize("arguments", [["-h"], ["--help"]])
def test_the_help_names_the_release_and_does_nothing_else(host, arguments):
    supervisor = Supervisor(Fake(), None, held=())
    before = len(host.operations)
    status, out, errors = installer_run(host, *arguments, supervisor=supervisor)
    assert (status, errors) == (0, "")
    assert out.startswith(
        "usage: sudo python3 -IS /root/parishkit-sync-install-1.2.3.pyz "
        "[--host NAME] [--yes]\n"
    )
    assert out.endswith("(parishkit-sync-install 1.2.3)\n")
    assert len(host.operations) == before and host.calls == []
    assert supervisor.syscalls.events == []


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        (["--bogus"], "parishkit-sync-install takes no --bogus."),
        (["sync.example.org"], "takes no sync.example.org."),
        (["--ho", "sync.example.org"], "takes no --ho."),
        (["--release", "1.2.3"], "takes no --release."),
        (["--rehearsal", "x"], "takes no --rehearsal."),
        (["--test-verify-key", "k"], "takes no --test-verify-key."),
        ([locks.HOLD + "s"], "takes no holds."),
        (["-h", "--yes"], "takes no -h."),
        (["--yes", "--help"], "takes no --help."),
        (["--host"], "--host needs a value."),
        (["--rollback"], "--rollback needs a value."),
        (["--host="], "--host needs a value that is not empty."),
        (["--host", ""], "--host needs a value that is not empty."),
        (["--rollback="], "--rollback needs a value that is not empty."),
        (["--yes=1"], "--yes takes no value."),
        (["--yes", "--yes"], "--yes is given more than once."),
        (["--host", "a.org", "--host=b.org"], "--host is given more than once."),
        (["--rollback=/a", "--rollback", "/b"], "--rollback is given more than once."),
        (["--host", "localhost"], "not localhost."),
        (["--host", "sync"], "not sync."),
        (["--host", "10.0.0.1"], "not 10.0.0.1."),
        (["--host", "sync.example.org."], "not sync.example.org.."),
        (["--host=-sync.example.org"], "not -sync.example.org."),
        # A separated value never starts with a dash: the next option is
        # not this one's value (--rollback --yes would restore "--yes").
        (
            ["--rollback", "--yes"],
            "--rollback needs a value. One that starts with - is given as "
            "--rollback=VALUE.",
        ),
        (
            ["--host", "--yes"],
            "--host needs a value. One that starts with - is given as --host=VALUE.",
        ),
        (["--host", "-sync.example.org"], "--host needs a value. One that"),
        (["--rollback", "-"], "--rollback needs a value. One that"),
        # Not ASCII: U+212A (the Kelvin sign) lowercases to "k", so only
        # a check before lowercasing refuses it.
        (["--host", "\u212aey.org"], "public DNS name"),
        (["--host=sync.\u212a.org"], "public DNS name"),
        (["--host", "s\u00fcnc.example.org"], "public DNS name"),
        (["--host", "sync_1.example.org"], "not sync_1.example.org."),
        (["--host", "sync..example.org"], "not sync..example.org."),
        (["--host", "sync.example.org\n"], "not sync.example.org\\x0a."),
        (["--host", "sync.example.123"], "not sync.example.123."),
        (["--host", "x" * 64 + ".org"], "public DNS name"),
        (["--host", "a." * 126 + "org"], "public DNS name"),
    ],
)
def test_a_usage_mistake_is_said_and_nothing_is_done(host, arguments, said):
    supervisor = Supervisor(Fake(), None, held=())
    before = len(host.operations)
    status, out, _ = installer_run(host, *arguments, supervisor=supervisor)
    assert status == tool.USAGE_STATUS == 2
    assert said in out.splitlines()[0]
    assert "usage: sudo python3 -IS /root/parishkit-sync-install-1.2.3.pyz" in out
    # No lock, no log line, no program, no handler: not even the trust
    # check has looked at anything.
    assert len(host.operations) == before and host.calls == []
    assert supervisor.syscalls.events == []


# Shaped like a setup code, which Sync's messages scrub (paths.SECRETS).
CODE = "Q" * 43


def test_a_setup_code_in_a_usage_mistake_is_scrubbed(host):
    # #3538: the output run makes before any run starts is given Sync's
    # secrets, so an option's value that is a code is never said back.
    status, out, errors = installer_run(host, f"--code={CODE}")
    assert status == tool.USAGE_STATUS
    assert "takes no --code=[setup code removed]." in out.splitlines()[0]
    assert CODE not in out + errors


@pytest.mark.parametrize(
    ("arguments", "options"),
    [
        ([], {}),
        (["--yes"], {"yes": True}),
        (["--host", "Sync.Example.ORG"], {"host": "sync.example.org"}),
        (["--host=sync.example.org"], {"host": "sync.example.org"}),
        (["--host", "a1.b-2.example.org"], {"host": "a1.b-2.example.org"}),
        (["--rollback", "/srv/b=1", "--yes"], {"rollback": "/srv/b=1", "yes": True}),
        (["--rollback=/srv/b=1"], {"rollback": "/srv/b=1"}),
        # A value that starts with a dash is given after "=", whatever it
        # looks like; the flow checks a backup's path (7.1b).
        (["--rollback=--yes"], {"rollback": "--yes"}),
        (["--rollback=-b", "--yes"], {"rollback": "-b", "yes": True}),
        (
            ["--yes", "--host", "x.org", "--rollback", "b"],
            {
                "yes": True,
                "host": "x.org",
                "rollback": "b",
            },
        ),
    ],
)
def test_the_options_given_are_read_back(arguments, options):
    assert tool.parse(arguments) == options


def test_a_host_name_may_be_253_characters_and_no_more():
    name = ".".join(["a" * 63] * 3 + ["b" * 61])
    assert len(name) == 253
    assert tool.parse(["--host", name]) == {"host": name}
    # One more, every label still a valid one: only the bound refuses it.
    longer = ".".join(["a" * 63] * 3 + ["b" * 62])
    assert len(longer) == 254
    with pytest.raises(tool.Usage):
        tool.parse(["--host", longer])


@pytest.mark.parametrize(
    "name", ["sync.example.org", "a.b", "x-1.y-2.example.org", "a" * 63 + ".org"]
)
def test_every_host_the_installer_takes_is_one_state_json_takes(name):
    # The installer's rule is the stricter: state.json can hold its name.
    assert tool.public(name) and state.HOSTNAME.fullmatch(name)


# The trust check (B-1): before any lock or log line.


def untrusted(host, zipapp=str(ZIPAPP), commands=True):
    """Run the installer from ``zipapp``; return what it said, once it is
    shown to have refused before any lock, log line, handler or program.
    It ends with the checked run of /root's copy unless ``commands`` is
    false (/root itself refused), when it gives no command at all."""
    supervisor = Supervisor(Fake(), None, held=())
    status, out, errors = installer_run(host, zipapp=zipapp, supervisor=supervisor)
    assert (status, errors) == (1, "")
    assert out.startswith("The installer refuses to run from ")
    if commands:
        assert out.endswith(CHECKED_RUN + "\n")
    else:
        assert "sudo" not in out and "&&" not in out
    assert " ; " not in out and "sudo sha256sum /root" not in out
    assert "--ignore-missing" not in out
    assert "Nothing was changed." in out
    used = set(host.operation_names())
    assert not used & {
        "fs_open_lock",
        "fs_append_at",
        "fs_mkdir_at",
        "fs_mkdir_plain_at",
    }
    assert host.calls == [] and supervisor.syscalls.events == []
    return out


def test_a_zipapp_only_root_can_change_passes(host):
    store = host.durable()
    before = len(host.operations)
    assert tool.trusted_zipapp(store, str(ZIPAPP)) == ZIPAPP
    # Every descriptor it opened is closed again, and nothing else done.
    used = host.operations[before:]
    opened = [op for op in used if op[0] in ("fs_open_dir", "fs_open_read_at")]
    closed = [op for op in used if op[0] == "fs_close"]
    assert len(opened) == len(closed) == 3
    assert {op[0] for op in used} == {
        "fs_open_dir",
        "fs_open_read_at",
        "fs_fstat",
        "fs_close",
    }


def test_a_relative_path_is_made_absolute_against_the_working_directory(
    host, monkeypatch
):
    monkeypatch.setattr(os, "getcwd", lambda: "/root")
    assert tool.trusted_zipapp(host.durable(), ZIPAPP.name) == ZIPAPP
    assert tool.trusted_zipapp(host.durable(), f"./{ZIPAPP.name}") == ZIPAPP


def test_a_zipapp_in_any_directory_only_root_can_change_passes():
    # /root is the install guide's example, not a requirement: any
    # directory the walk trusts will do (the PM's adjustment to B-1).
    host = ready()
    elsewhere = PurePosixPath("/usr/local/lib/parishkit-sync") / ZIPAPP.name
    host.plant_dir("/usr")
    host.plant_dir("/usr/local")
    host.plant_dir("/usr/local/lib")
    host.plant_dir(elsewhere.parent)
    host.plant(elsewhere, b"PK zipapp", mode=0o644)
    assert tool.trusted_zipapp(host.durable(), str(elsewhere)) == elsewhere
    status, out, _ = installer_run(host, "--yes", zipapp=str(elsewhere))
    assert status == 1 and out.endswith(f"\n{tool.NOT_YET}\n")


def test_a_relative_path_from_a_removed_working_directory_is_refused(monkeypatch):
    # sudo from a directory since removed: getcwd fails, so what the path
    # names cannot be known; refused in the trust check's words.
    host = ready()

    def gone():
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(os, "getcwd", gone)
    said = untrusted(host, ZIPAPP.name)
    assert said.startswith(
        f"The installer refuses to run from {ZIPAPP.name}: {ZIPAPP.name} cannot "
        "be found: its working directory is gone (No such file or directory)."
    )
    # Its own path cannot be known, so the copy is made from it by name.
    assert said.endswith(advice(ZIPAPP.name))


@pytest.mark.parametrize(
    ("mode", "uid", "why"),
    [
        (0o664, 0, "/root/parishkit-sync-install-1.2.3.pyz is writable by others "),
        (0o646, 0, "is writable by others than root (mode 0646)"),
        (0o620, 0, "is writable by others than root (mode 0620)"),
        (0o644, 1000, "belongs to user 1000, not root"),
    ],
)
def test_a_zipapp_others_can_change_is_refused(mode, uid, why):
    host = ready()
    host.plant(ZIPAPP, b"PK zipapp", mode=mode, uid=uid)
    said = untrusted(host)
    assert why in said
    # The copy in /root itself: never an install onto itself (which
    # fails, "are the same file"), but a fresh copy beside it, checked
    # and then renamed over it, root's 0600 with one name whatever was
    # wrong.
    assert said.endswith(advice(ZIPAPP))


def test_a_zipapp_with_another_name_is_refused():
    host = ready()
    host.plant_dir("/srv")
    host.plant_dir("/srv/downloads", mode=0o777)
    host.fs_link(ZIPAPP, PurePosixPath("/srv/downloads/x.pyz"))
    said = untrusted(host)
    assert "parishkit-sync-install-1.2.3.pyz has another name too" in said
    assert said.endswith(advice(ZIPAPP))
    # Never an install of the copy onto itself.
    assert f"{ZIPAPP} {ZIPAPP} " not in said and f"{ZIPAPP} /root/ " not in said


@pytest.mark.parametrize(
    ("zipapp", "source"),
    [
        ("/home/admin/Downloads/x.pyz", "/home/admin/Downloads/x.pyz"),
        ("/srv/drop/it's here.pyz", "'/srv/drop/it'\"'\"'s here.pyz'"),
        ("/srv/drop/a\nb.pyz", "FILE"),
        # A name shaped like a setup code, which the message would scrub
        # (#3538): the commands could not use the path it shows.
        ("/srv/drop/" + "Q" * 43, "FILE"),
    ],
    ids=["renamed-elsewhere", "quoted", "unshowable", "scrubbed"],
)
def test_a_refused_copy_elsewhere_is_copied_from_its_own_path(zipapp, source):
    # The source is the refused file's own path (shell-quoted), never the
    # release's name in the working directory; the copy gets the release's
    # name, which SHA256SUMS lists. A path the message cannot show as it
    # is becomes FILE, never another path.
    host = ready()
    host.plant_dir("/home")
    host.plant_dir("/home/admin", mode=0o700, uid=1000)
    host.plant_dir("/home/admin/Downloads", mode=0o700, uid=1000)
    host.plant_dir("/srv")
    host.plant_dir("/srv/drop", mode=0o777)
    host.plant(zipapp, b"PK zipapp", uid=1000)
    said = untrusted(host, zipapp)
    assert said.endswith(advice(source))


@pytest.mark.parametrize(
    ("zipapp", "why"),
    [
        (
            "/opt/root/parishkit-sync-install-1.2.3.pyz",
            "/opt/root is a link, which is never followed",
        ),
        (
            "//root/parishkit-sync-install-1.2.3.pyz",
            "//root is not an absolute path with no '..' in it",
        ),
        (
            "/root/../root/parishkit-sync-install-1.2.3.pyz",
            "is not a plain path to a file",
        ),
    ],
    ids=["link-on-the-way", "two-slashes", "dot-dot"],
)
def test_another_spelling_of_roots_copy_is_never_installed_onto_itself(zipapp, why):
    # Each of these may be /root's copy by another spelling, which no
    # comparison of the text can tell. The advice never depends on one:
    # the install's target is always the fresh name beside the copy, and
    # only the rename lands on the copy.
    host = ready()
    host.plant_dir("/opt")
    host.plant_link("/opt/root", "/root")
    said = untrusted(host, zipapp)
    assert why in said
    assert said.endswith(advice(zipapp))
    assert f"{INSTALL} {ZIPAPP} " not in said and f" {zipapp} {ZIPAPP}" not in said


def block(host, directory, mode=None, uid=None):
    """Make ``directory`` on the fake host one the walk refuses."""
    node = host.plant_dir(directory)
    node.mode = node.mode if mode is None else mode
    node.uid = node.uid if uid is None else uid


@pytest.mark.parametrize(
    ("directory", "mode", "uid", "zipapp"),
    [
        ("/root", 0o770, None, str(ZIPAPP)),
        ("/root", 0o702, None, str(ZIPAPP)),
        ("/root", None, 1000, str(ZIPAPP)),
        ("/", 0o777, None, str(ZIPAPP)),
        ("/", None, 1000, "/srv/x.pyz"),
    ],
    ids=["group-writable", "other-writable", "not-roots", "slash", "from-elsewhere"],
)
def test_a_refusal_of_roots_directory_gives_no_copy_that_would_be_refused_too(
    directory, mode, uid, zipapp
):
    # /root itself (or / above it) fails the walk: a copy in /root would
    # be refused for the same directory, so the copy-and-run line would
    # loop. The refusal names the directory and what was found, and says
    # to put it right first; it gives no command.
    host = ready()
    host.plant_dir("/srv")
    host.plant("/srv/x.pyz", b"PK zipapp", mode=0o644)
    block(host, directory, mode, uid)
    if uid is None:
        found = f"is writable by others than root (mode {mode:04o})"
    else:
        found = f"belongs to user {uid}, not root"
    said = untrusted(host, zipapp, commands=False)
    assert said == (
        f"The installer refuses to run from {zipapp}: {directory} {found}. "
        "Root starts this file again while it runs, so it must be a file only "
        "root can change. Nothing was changed. A copy in /root would be "
        f"refused the same way, so put {directory} right first: it must be a "
        "directory, not a link, that belongs to root and that neither its "
        "group nor others can write to. Then run the installer again.\n"
    )


@pytest.mark.parametrize("zipapp", ["/root", "/"])
def test_roots_directory_run_as_the_installer_is_not_taken_for_a_bad_directory(
    zipapp,
):
    # Here /root (or /) is the path given, refused as no file: nothing is
    # wrong with the directory, so the refusal does not say to fix it.
    said = untrusted(ready(), zipapp)
    assert "put " not in said and said.endswith(advice(zipapp))


def test_the_refusals_check_is_of_the_releases_own_file_and_no_other():
    # sha256sum -c --ignore-missing over all of SHA256SUMS passed when any
    # file it lists was in /root and matched: with a stale SHA256SUMS and
    # an older installer still there, the old file was verified and the
    # new copy ran unchecked. The check is now given only the lines for
    # this release's file (awk's filter, the name as text mode lists it
    # or with binary mode's "*"), so a SHA256SUMS without it gives
    # sha256sum no line, which fails; --strict fails a malformed line.
    # awk writes each line with the fresh copy's name: that copy is what
    # is checked, before anything has the release's name.
    host = ready()
    host.plant(ZIPAPP, b"PK zipapp", mode=0o664)
    said = untrusted(host)
    name = "parishkit-sync-install-1.2.3.pyz"
    check = (
        f"""awk 'NF == 2 && ($2 == "{name}" || $2 == "*{name}") """
        f"""{{print $1 " *{name}.new"}}' SHA256SUMS | """
        "sudo sh -c 'cd /root && sha256sum -c --strict'"
    )
    assert tool.fresh(name) == f"{name}.new"
    assert tool.checksum(name) == check
    assert said.count(check) == 1
    # Both forms of the name, each whole (no pattern, no other release's).
    assert said.count(f'$2 == "{name}"') == said.count(f'$2 == "*{name}"') == 1
    assert "sha256sum -c --strict'" in said and "--ignore-missing" not in said
    assert "< SHA256SUMS" not in said
    # Another release's installer gives its own name, never this one's.
    other = tool.checksum(tool.file_name("1.2.4"))
    assert "1.2.3" not in other and other.count("install-1.2.4.pyz") == 3


def test_the_refusals_copy_is_read_from_a_file_the_administrators_shell_opened():
    # The refused path is often in a directory another account can
    # change. Were root to open it (install SOURCE ...), that account
    # could swap it for a link to a file only root may read and have
    # root copy that into /root. So the shell that runs sudo opens it,
    # and root's install reads only its standard input; and the copy is
    # root's alone to read (0600), whatever /root's own mode.
    host = ready()
    host.plant_dir("/srv/drop", mode=0o777)
    host.plant("/srv/drop/x.pyz", b"PK zipapp", mode=0o644)
    said = untrusted(host, "/srv/drop/x.pyz")
    copy = f"sudo install -m 0600 -o root -g root /dev/stdin {ZIPAPP}.new"
    assert said.count(f": {copy} < /srv/drop/x.pyz && awk ") == 1
    # The refused path is in the commands once, as the shell's redirect
    # into the first: no command of root's is given its name.
    commands = said.partition(" The commands: ")[2]
    assert commands.count("/srv/drop/x.pyz") == 1
    assert commands.startswith(f"{copy} < /srv/drop/x.pyz && ")
    assert "0644" not in said and said.count("sudo install") == 1


def test_the_refusals_copy_has_the_releases_name_only_once_its_check_passed():
    # The order is copy, check, rename, run: a copy that fails its check
    # is never at the name the installer is run by, where the trust check
    # would pass it for a later run by hand. The check is of the fresh
    # name, and the refusal says where a failed copy is left.
    host = ready()
    host.plant(ZIPAPP, b"PK zipapp", mode=0o664)
    said = untrusted(host)
    commands = said.partition(" The commands: ")[2].rstrip("\n")
    steps = [
        f"{INSTALL} {ZIPAPP}.new < {ZIPAPP}",
        tool.checksum(ZIPAPP.name),
        f"sudo mv -f {ZIPAPP}.new {ZIPAPP}",
        f"sudo python3 -IS {ZIPAPP}",
    ]
    assert commands == " && ".join(steps)
    assert commands == tool.checked_run(str(ZIPAPP), ZIPAPP.name)
    # The check names the fresh copy, and nothing before the rename
    # names the release's own file in /root.
    assert f'{{print $1 " *{ZIPAPP.name}.new"}}' in steps[1]
    before = commands[: commands.index("sudo mv -f")]
    assert f"{ZIPAPP} " not in before.replace(f"< {ZIPAPP} ", "")


def test_the_refusal_says_how_to_remove_a_copy_that_failed_its_check():
    # A failed check leaves the unchecked copy at its fresh name: the
    # refusal says so, and how to remove it. That is advice in its words,
    # before the commands, never a step of them (no "||", no rm in the
    # chain), so the chain's exit status still says which step failed.
    host = ready()
    host.plant(ZIPAPP, b"PK zipapp", mode=0o664)
    said = untrusted(host)
    words, marker, commands = said.partition(" The commands: ")
    assert marker and commands.rstrip("\n") == tool.checked_run(
        str(ZIPAPP), ZIPAPP.name
    )
    assert words.endswith(
        f"If the check fails, the unchecked copy stays at {ZIPAPP}.new and is "
        f"not run: remove it (sudo rm -f {ZIPAPP}.new)."
    )
    assert said.count(f"sudo rm -f {ZIPAPP}.new") == 1
    assert "||" not in commands.replace(f'"{ZIPAPP.name}" || $2', "")
    assert "rm -f" not in commands and "sudo rm" not in tool.checked_run("x", "y")


def test_the_install_commands_are_the_same_in_the_refusal_spec_and_guide_task():
    # One template, installer.checked_run (the copy, installer.checksum's
    # check, the rename and the run), filled with a source and a
    # release's file name: the refusal gives it for the refused path and
    # its own release, and the host-tooling spec's Delivery and the
    # install guide's task (10.1) for the placeholder release X.Y.Z,
    # copied from the download directory by its name, so none can drift
    # from the others.
    name = tool.file_name("X.Y.Z")
    assert name == "parishkit-sync-install-X.Y.Z.pyz"
    documented = tool.checked_run(name, name)
    assert documented == (
        "sudo install -m 0600 -o root -g root /dev/stdin "
        "/root/parishkit-sync-install-X.Y.Z.pyz.new "
        "< parishkit-sync-install-X.Y.Z.pyz && "
        """awk 'NF == 2 && ($2 == "parishkit-sync-install-X.Y.Z.pyz" || """
        """$2 == "*parishkit-sync-install-X.Y.Z.pyz") """
        """{print $1 " *parishkit-sync-install-X.Y.Z.pyz.new"}' SHA256SUMS | """
        "sudo sh -c 'cd /root && sha256sum -c --strict' && "
        "sudo mv -f /root/parishkit-sync-install-X.Y.Z.pyz.new "
        "/root/parishkit-sync-install-X.Y.Z.pyz && "
        "sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz"
    )
    assert f" && {tool.checksum(name)} && " in documented
    # The refusal's is the same template, with its release's own name
    # and the refused path.
    assert f" && {tool.checksum(ZIPAPP.name)} && " in CHECKED_RUN
    refusal = tool.checked_run("/srv/x.pyz", ZIPAPP.name)
    assert advice("/srv/x.pyz").endswith(f": {refusal}\n")
    assert refusal.replace("< /srv/x.pyz", f"< {ZIPAPP.name}") == documented.replace(
        "X.Y.Z", RELEASE
    )
    spec = (REPO / "docs/specs/sync/host-tooling/spec.md").read_text()
    tasks = (REPO / "docs/specs/sync/deployment/tasks.md").read_text()
    assert f"`{documented}`" in spec
    # Task 10.1, whatever state its checkbox is in: ticking it must not
    # lose the task to this test.
    found = re.search(r"^- \[[ x~!-]\] 10\.1 ", tasks, re.MULTILINE)
    assert found, "task 10.1 is not in the deployment tasks"
    guide = tasks[found.start() :]
    assert f"`{documented}`" in guide[: guide.index("\n\n")]
    # No step that only prints a hash, for an eye to compare, is left, and
    # no check of the whole manifest is given as a command (the spec says
    # why --ignore-missing is not used, in prose). No copy has root open
    # the download by its name, or is readable by others than root.
    assert "sudo sha256sum /root" not in spec + tasks
    assert "--ignore-missing' <" not in spec + tasks
    assert "--ignore-missing" not in tasks
    for text in (spec, tasks):
        copies = re.findall(r"sudo\s+install\s[^`]*/root/[^`]*", text)
        assert copies and all(
            " ".join(copy.split()).startswith(f"{INSTALL} /root/") for copy in copies
        ), copies


@pytest.mark.parametrize(
    ("plant", "zipapp", "why"),
    [
        (
            lambda h: h.plant_link(ZIPAPP, "/home/admin/x.pyz"),
            str(ZIPAPP),
            "is a link, which is never followed",
        ),
        (lambda h: h.plant_dir("/root/d.pyz"), "/root/d.pyz", "is not a regular file"),
        (lambda h: h.plant_fifo(ZIPAPP), str(ZIPAPP), "is not a regular file"),
        (lambda h: None, "/root/absent.pyz", "absent.pyz does not exist"),
        (
            lambda h: h.plant("/home/admin/x.pyz", uid=1000),
            "/home/admin/x.pyz",
            "/home/admin belongs to user 1000, not root",
        ),
        (
            lambda h: h.plant("/srv/drop/x.pyz"),
            "/srv/drop/x.pyz",
            "/srv/drop is writable by others than root (mode 0777)",
        ),
        (
            lambda h: h.plant("/tmp/x.pyz"),
            "/tmp/x.pyz",
            "/tmp is writable by others than root (mode 1777)",
        ),
        (
            lambda h: h.plant_link("/opt/root", "/root"),
            "/opt/root/parishkit-sync-install-1.2.3.pyz",
            "/opt/root is a link, which is never followed",
        ),
        (lambda h: None, "/root/../root/x.pyz", "is not a plain path to a file"),
        (lambda h: None, "", "is not a plain path to a file"),
    ],
    ids=[
        "link",
        "directory",
        "fifo",
        "missing",
        "users-directory",
        "writable-directory",
        "sticky-tmp",
        "link-on-the-way",
        "dot-dot",
        "empty",
    ],
)
def test_a_zipapp_reached_other_than_through_roots_own_directories_is_refused(
    plant, zipapp, why
):
    host = ready()
    host.plant_dir("/home")
    host.plant_dir("/home/admin", mode=0o700, uid=1000)
    host.plant_dir("/srv")
    host.plant_dir("/srv/drop", mode=0o777)
    host.plant_dir("/tmp", mode=0o1777)
    host.plant_dir("/opt")
    plant(host)
    said = untrusted(host, zipapp)
    # Said of the zipapp, naming the component that fails.
    assert said.startswith(f"The installer refuses to run from {zipapp}: ")
    assert why in said


# The run: the locks, then (for now) its end.


def test_a_run_takes_both_locks_and_ends_with_nothing_of_the_portals_changed(host):
    supervisor = Supervisor(Fake(), None, held=())
    status, out, errors = installer_run(host, "--yes", supervisor=supervisor)
    assert (status, errors) == (1, "")
    # After the confirmation's summary (test_installer_confirm).
    assert out.startswith("Ready to install") and out.endswith(f"\n{tool.NOT_YET}\n")
    assert tool.NOT_YET in log_of(host)
    assert supervisor.syscalls.events[0] == ("prepare",)
    # Both locks taken, intent first, each exclusively, and let go after.
    taken = [op for op in host.operations if op[0] == "fs_open_lock"]
    assert [op[1] for op in taken] == [paths.INTENT_LOCK, paths.DEPLOYMENT_LOCK]
    flocks = [op[2] for op in host.operations if op[0] == "fs_flock"]
    assert flocks == [True, True]
    assert free(host)
    # Nothing changed but the log and the lock files (R-REF-12).
    assert host.names("/var/lib/parishkit-sync") == ["state.json"]
    assert host.names("/root") == [ZIPAPP.name]
    assert host.stat(ZIPAPP) == ("file", 0o644, 0, 0)
    # No program but the host's lookups, in their order, none held.
    getent = str(paths.GETENT)
    entries = [(base, key) for base in ("passwd", "group") for key in ACCOUNT]
    assert [(call.argv, call.locks) for call in host.calls] == [
        ((str(paths.SYSTEMCTL), "list-jobs", "--no-legend", "--no-pager"), ()),
        *(((getent, *entry), ()) for entry in entries),
        ((getent, "passwd"), ()),
        ((getent, "group"), ()),
        ((getent, "ahosts", "sync.example.org"), ()),
        # systemd's jobs once more, after the confirmation.
        ((str(paths.SYSTEMCTL), "list-jobs", "--no-legend", "--no-pager"), ()),
        # Acquisition's look at dpkg's packages (7.2b): all installed.
        ((str(paths.DPKG_QUERY), *packages.SHOW, *packages.PACKAGES), ()),
        # release.json's download (7.2c2), unheld; its working directory
        # gone again.
        ((str(paths.CURL), *host.curl.calls[0][1:]), ()),
    ]
    assert host.curl.calls[0][-1] == release.url(RELEASE)
    assert host.names("/run") == sorted(
        lock.name for lock in (paths.DEPLOYMENT_LOCK, paths.INTENT_LOCK)
    )


def test_a_second_installer_is_refused_naming_how_to_find_the_first(host):
    other = another(host)
    held = other.for_installer()
    status, out, _ = installer_run(host)
    other.release(*held)
    assert status == 1
    assert out == (
        "Another installer or update is running; only one runs at a time. "
        f"Find it with: sudo fuser -v {paths.INTENT_LOCK}\n"
    )
    assert out.rstrip() in log_of(host)


def test_a_running_host_command_is_waited_for_bounded_then_refused(host):
    other = another(host)
    held = other.for_command("parishkit-sync setup")
    supervisor = Supervisor(Fake(), None, held=())
    status, out, _ = installer_run(host, supervisor=supervisor)
    other.release(*held)
    assert status == 1
    lines = out.splitlines()
    assert lines[0].startswith("Waiting up to 60 s for a host command")
    assert "is still running, so nothing was changed" in lines[1]
    # The wait was bounded and reached the install log, as every wait must.
    assert supervisor.syscalls.clock == START + locks.COMMAND_WAIT
    assert lines[0] in log_of(host) and lines[1] in log_of(host)
    assert free(host)


def test_a_wait_for_the_lock_ends_at_once_on_an_interrupt(host):
    other = another(host)
    held = other.for_command("parishkit-sync setup")
    fake = Fake()
    fake.signals_at.append((START + 2, signal.SIGINT))
    status, out, _ = installer_run(host, supervisor=Supervisor(fake, None, held=()))
    other.release(*held)
    assert status == 128 + signal.SIGINT
    assert f"Stopped by signal {signal.SIGINT.value}; cleaning up." in out
    assert fake.clock < START + 3
    assert free(host)


def test_a_lock_in_an_unknown_state_is_refused(host):
    host.plant_dir(paths.DEPLOYMENT_LOCK)
    status, out, _ = installer_run(host)
    assert status == 1
    assert f"The lock {paths.DEPLOYMENT_LOCK} could not be taken or read" in out
    # The intent lock, taken first, is let go again.
    other = another(host)
    other.release(other.take(paths.INTENT_LOCK, True))


# The entry point.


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


@pytest.mark.parametrize("first", ["--yes", locks.HOLD])
def test_main_first_makes_sure_of_descriptors_0_to_2(recorded, monkeypatch, first):
    monkeypatch.setattr(tool.sys, "argv", [str(ZIPAPP), first])
    tool.main(RELEASE)
    assert recorded.events[0] == ("descriptors", ())


def test_main_in_holder_mode_reads_its_environment_and_reports_to_report(
    recorded, monkeypatch
):
    arguments = [locks.HOLD, "restoring", "30.0", "10.0", "/usr/bin/podman"]
    monkeypatch.setattr(tool.sys, "argv", [str(ZIPAPP), *arguments])
    monkeypatch.setenv("PARISHKIT_TEST_VARIABLE", "kept")
    assert tool.main(RELEASE) == 7
    assert [name for name, _ in recorded.events] == ["descriptors", "hold"]
    held, machine, store, environment, stream = recorded.events[1][1]
    assert held == arguments and isinstance(machine, syscalls.Syscalls)
    assert isinstance(store, durable.Durable) and isinstance(store.fs, real_host.Host)
    assert environment == dict(os.environ) and environment is not os.environ
    assert stream() == "STREAM"
    assert recorded.events[2] == ("stream", (syscalls.REPORT,))


def test_main_runs_the_installer_from_its_own_path(recorded, monkeypatch):
    monkeypatch.setattr(tool.sys, "argv", ["parishkit-sync-install.pyz", "--yes"])
    monkeypatch.setenv("PARISHKIT_TEST_VARIABLE", "ignored")
    assert tool.main(RELEASE) == 5
    assert [name for name, _ in recorded.events] == ["descriptors", "run"]
    arguments, machine, supervisor, zipapp, release = recorded.events[1][1]
    assert (arguments, zipapp, release) == (
        ["--yes"],
        "parishkit-sync-install.pyz",
        RELEASE,
    )
    assert isinstance(machine, real_host.Host) and machine.supervisor is supervisor
    assert isinstance(supervisor.syscalls, syscalls.Syscalls)
    # Sync's own checks reach the shared host and supervisor (#3469).
    assert machine.call_check is oneoff.check
    assert supervisor.held == paths.LAYOUT.held_programs == (str(paths.COSIGN),)


def test_syncs_layout_is_its_paths_and_its_words():
    # What the shared modules are given of Sync's own (#3469): the paths
    # its table names, and the words its messages have always said.
    layout = paths.LAYOUT
    assert (layout.product, layout.log_label) == ("Sync", "install log")
    assert layout.log_name == f"install log {paths.INSTALL_LOG}"
    assert (layout.log, layout.work_dir, layout.lib_dir, layout.cosign) == (
        paths.INSTALL_LOG,
        paths.WORK_DIR,
        paths.LIB_DIR,
        paths.COSIGN,
    )
    assert (
        layout.locks.deployment,
        layout.locks.intent,
        layout.locks.command,
    ) == (paths.DEPLOYMENT_LOCK, paths.INTENT_LOCK, paths.COMMAND_LOCK)


def test_the_launcher_starts_the_proved_zipapp_with_python_isolated():
    assert tool.launcher(ZIPAPP) == LAUNCHER


def test_the_run_gets_the_launcher_of_the_path_the_trust_check_proved(
    host, monkeypatch
):
    seen = []

    def perform(self, options, release):
        seen.append((self.launcher, options, release))
        return 0

    monkeypatch.setattr(os, "getcwd", lambda: "/root")
    monkeypatch.setattr(tool.Installer, "perform", perform)
    assert installer_run(host, "--yes", zipapp=f"./{ZIPAPP.name}")[0] == 0
    assert seen == [(LAUNCHER, {"yes": True}, RELEASE)]


def test_the_built_zipapp_carries_the_installer():
    built = tools.TOOLS["parishkit-sync-install"]
    assert (built.entry, built.published, built.needs) == (
        *tools.named("installer"),
        True,
        (),
    )
    assert not {name.rsplit(".", 1)[-1] for name in built.modules} & build.TEST_ONLY
    assert tools.named("command")[0] not in built.modules
    build.check(built, RELEASE)


# Holder mode: the installer's own lock, and exactly the calls its flow
# holds (B-2, B-3, B-4).


RESTORE = backup.restore_call("restoring", LEFT, IMAGE, 5.0).argv
REMOVE = oneoff.removal(LEFT).argv


def holder_arguments(*argv, limit="5.0"):
    """A holder mode's arguments for ``argv``, as ``Locks.held`` writes
    them for an installer's call."""
    return [locks.HOLD, "restoring", limit, "2.0", *argv]


def installer_holding(host):
    """A HolderFake whose descriptor 3 holds the deployment lock
    exclusively, as an installer's holder inherits it, over lock files an
    installer made on ``host``; and the store that reads them."""
    other = another(host)
    held = other.for_installer()
    store = host.durable()
    fake = HolderFake()
    fake.inherited[3] = (store.lstat(paths.DEPLOYMENT_LOCK), frozenset({"exclusive"}))
    other.release(*held)
    return fake, store


def unopened():
    """A stream hold must not open: it is refused before."""
    raise AssertionError("the stream at REPORT was opened")


def refused(fake, store, arguments):
    """Run the installer's hold mode; return its status and what it said,
    once it is shown to have started nothing."""
    errors = io.StringIO()
    status = tool.hold(arguments, fake, store, {}, unopened, errors=errors)
    assert [event for event in fake.events if event[0] != "inherited_lock"] == []
    said = errors.getvalue()
    assert said.startswith("parishkit-sync-install hold is for the installer's own use")
    assert said.endswith(". Nothing was run.\n")
    assert status == tool.USAGE_STATUS
    return said


@pytest.mark.parametrize("argv", [RESTORE, REMOVE], ids=["restore", "rm"])
def test_hold_mode_runs_what_the_flow_holds_its_messages_to_its_stream(capsys, argv):
    host = ready(ROLLBACK)
    fake, store = installer_holding(host)
    fake.program = Process()
    stream = io.StringIO()
    environment = {"PATH": "/usr/bin"}
    status = tool.hold(
        holder_arguments(*argv), fake, store, environment, lambda: stream
    )
    assert status == 128 + signal.SIGTERM
    assert "restoring did not finish within its limit" in stream.getvalue()
    assert capsys.readouterr() == ("", "")
    assert [event[0] for event in fake.events[:3]] == [
        "inherited_lock",
        "prepare",
        "spawn_member",
    ]
    assert fake.events[2] == ("spawn_member", argv, environment)


def test_hold_mode_run_directly_without_the_lock_is_refused():
    host = ready(ROLLBACK)
    fake = HolderFake()
    said = refused(fake, host.durable(), holder_arguments(*RESTORE))
    assert "descriptor 3 is not an open lock (Bad file descriptor)" in said
    assert fake.events == [("inherited_lock", 3)]


def test_hold_mode_refuses_a_host_commands_locks():
    # B-4: the deployment lock shared at 3 and the host-command lock at
    # 4, as a host command's holder inherits them.
    host = ready(ROLLBACK)
    fake, store = holding(host)
    said = refused(fake, store, holder_arguments(*RESTORE))
    assert f"descriptor 3 does not hold {paths.DEPLOYMENT_LOCK} (exclusive)" in said


def test_a_host_commands_hold_mode_refuses_the_installers_lock():
    # B-4, the other way: the deployment lock exclusive at 3, nothing at 4.
    host = ready(ROLLBACK)
    fake, store = installer_holding(host)
    errors = io.StringIO()
    arguments = command_holder_arguments(*REMOVE)
    status = host_command.hold(arguments, fake, store, {}, unopened, errors=errors)
    assert status == host_command.USAGE_STATUS
    assert f"descriptor 3 does not hold {paths.DEPLOYMENT_LOCK} (shared)" in (
        errors.getvalue()
    )


@pytest.mark.parametrize(
    "record",
    [None, {k: v for k, v in ROLLBACK.items() if "rollback" not in k}, ROLLBACK],
    ids=["no-record", "not-a-rollback", "rollback"],
)
def test_hold_mode_refuses_a_host_commands_calls(record):
    # B-4: a host command's one-offs, a backup's included, are not the
    # installer's, whatever the record says: refused as calls the flow
    # does not hold before the record is read, so never for the record.
    host = ready(record)
    host.plant_dir("/srv/backups", mode=0o700)
    fake, store = installer_holding(host)
    setup = host_command.command_call("x", LEFT, IMAGE, "setup", ()).argv
    work = PurePosixPath("/srv/backups") / backup.work_name(LEFT)
    host.plant_dir(work, mode=0o700, uid=backup.IMAGE_USER, gid=backup.IMAGE_USER)
    saving = backup.backup_call("x", LEFT, IMAGE, work, store).argv
    for argv in (setup, saving):
        assert NOT_HELD in refused(fake, store, holder_arguments(*argv))


def test_a_host_commands_hold_mode_refuses_the_installers_restore():
    host = ready(ROLLBACK)
    fake, store = holding(host)
    errors = io.StringIO()
    arguments = command_holder_arguments(*RESTORE)
    host_command.hold(arguments, fake, store, {}, unopened, errors=errors)
    assert NOT_HELD in errors.getvalue()


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        (("/bin/sh", "-c", "id"), "/bin/sh is not /usr/bin/podman"),
        (("/usr/local/bin/podman", "ps"), "is not /usr/bin/podman"),
        (("/usr/bin/podman", "ps", "--all"), NOT_HELD),
        (("/usr/bin/podman", "run", "--rm", IMAGE), NOT_HELD),
    ],
)
def test_hold_mode_runs_only_podman_as_the_flow_holds_it(argv, why):
    host = ready(ROLLBACK)
    fake, store = installer_holding(host)
    assert why in refused(fake, store, holder_arguments(*argv))


def test_hold_modes_refusal_scrubs_a_setup_code():
    # #3538: the refusal names the program it was given, which hold mode
    # scrubs with Sync's secrets (installer.hold gives flow.hold them).
    fake, store = installer_holding(ready(ROLLBACK))
    said = refused(fake, store, holder_arguments(CODE))
    assert "refuses: [setup code removed] is not /usr/bin/podman" in said
    assert CODE not in said


# Where the restore's options end and its image starts, in RESTORE.
AT_IMAGE = RESTORE.index(IMAGE)
NETWORK_AT = RESTORE.index("--network") + 1
READ_ONLY = RESTORE.index("--read-only")
STAGED = f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro"
CADDY = "docker.io/library/caddy@sha256:" + "c" * 64
WIDENINGS = [
    # Another image, or the installed one by a tag in place of its digest.
    widened(RESTORE, AT_IMAGE, NEWER, drop=1),
    widened(RESTORE, AT_IMAGE, CADDY, drop=1),
    widened(RESTORE, AT_IMAGE, "ghcr.io/epiphany40223/parishkit-sync:1.2.3", drop=1),
    # The staged copy's directory read-write, or another directory there.
    widened(RESTORE, RESTORE.index(STAGED), STAGED[: -len(":ro")], drop=1),
    widened(RESTORE, RESTORE.index(STAGED), "/:/parishkit/restore:ro", drop=1),
    # The keyring, the static volume, or a bind of the host's root added.
    widened(RESTORE, AT_IMAGE, "--volume", f"{paths.KEYRING}:{paths.KEYRING}:ro"),
    widened(RESTORE, AT_IMAGE, "--volume", "parishkit-sync-static:/x"),
    widened(RESTORE, AT_IMAGE, "--volume", "/:/host"),
    # Another network; seccomp off, privileges or a capability.
    widened(RESTORE, NETWORK_AT, "host", drop=1),
    widened(RESTORE, NETWORK_AT, "parishkit-sync", drop=1),
    widened(RESTORE, AT_IMAGE, "--security-opt", "seccomp=unconfined"),
    widened(RESTORE, AT_IMAGE, "--privileged"),
    widened(RESTORE, AT_IMAGE, "--cap-add", "SYS_ADMIN"),
    # The hardening out of run_call's order; a terminal.
    widened(widened(RESTORE, READ_ONLY, drop=1), AT_IMAGE - 1, "--read-only"),
    widened(RESTORE, AT_IMAGE, "--interactive", "--tty"),
    # Another command or path for Sync, or an argument more.
    widened(RESTORE, AT_IMAGE + 1, "backup", drop=1),
    widened(RESTORE, AT_IMAGE + 2, "/parishkit/sync/sync.sqlite3", drop=1),
    (*RESTORE, "--force"),
    # Not a one-off's name; a -- before the image; --rm again.
    widened(RESTORE, RESTORE.index(LEFT), "parishkit-sync", drop=1),
    widened(RESTORE, AT_IMAGE, "--"),
    widened(RESTORE, 2, "--rm"),
    # A removal of more than one one-off, or with another option.
    ("/usr/bin/podman", "rm", "--force", "--all"),
    ("/usr/bin/podman", "rm", "-f", LEFT),
    ("/usr/bin/podman", "rm", "--force", "--volumes", LEFT),
    ("/usr/bin/podman", "rm", "--force", LEFT, LEFT),
    ("/usr/bin/podman", "rm", "--force", "parishkit-sync"),
]


@pytest.mark.parametrize("argv", WIDENINGS)
def test_hold_mode_refuses_every_widening_of_the_flows_shapes(argv):
    # Defence in depth: past the lock check, a holder mode still runs
    # exactly what the flow writes. Each case is one change from it.
    host = ready(ROLLBACK)
    fake, store = installer_holding(host)
    assert NOT_HELD in refused(fake, store, holder_arguments(*argv))


def test_the_trip_wire_widenings_pass_oneoff_check():
    # So the refusals above are the shape's own, not the run-time check's.
    for argv in (
        widened(RESTORE, AT_IMAGE, NEWER, drop=1),
        widened(RESTORE, RESTORE.index(STAGED), STAGED[: -len(":ro")], drop=1),
        widened(RESTORE, AT_IMAGE, "--volume", "/:/host"),
        widened(RESTORE, NETWORK_AT, "host", drop=1),
        widened(RESTORE, AT_IMAGE, "--security-opt", "seccomp=unconfined"),
    ):
        oneoff.check(supervise.Call("x", argv, 5.0, 1.0))


@pytest.mark.parametrize(
    ("record", "damaged", "why"),
    [
        (None, False, "records no rollback, so no restore"),
        ({k: v for k, v in ROLLBACK.items() if "rollback" not in k}, False, "records "),
        (ROLLBACK, True, "cannot be read for the image"),
    ],
    ids=["no-record", "not-a-rollback", "damaged"],
)
def test_a_restore_is_held_only_for_a_rollbacks_record(record, damaged, why):
    # B-2: the pin is the record's to_image; without a rollback's record
    # there is no image a restore may run, and a removal needs none.
    host = ready(record)
    if damaged:
        host.durable().write(paths.CHANGING, b"{}\n")
    fake, store = installer_holding(host)
    said = refused(fake, store, holder_arguments(*RESTORE))
    assert f"{paths.CHANGING} {why}" in said
    assert tool.held_call(holder_arguments(*REMOVE), fake, store).argv == REMOVE


@pytest.mark.parametrize(
    "number", [errno.ELOOP, errno.EACCES, errno.EIO], ids=["ELOOP", "EACCES", "EIO"]
)
def test_a_record_whose_read_raises_refuses_a_restore_in_one_line(monkeypatch, number):
    # state.read_record refuses what it cannot look at or read as a
    # damaged record (the case above). Were it ever to let an OSError
    # out instead, holder mode must still refuse in its one line, with
    # its usage status, and never end with a traceback.
    host = ready(ROLLBACK)
    fake, store = installer_holding(host)

    def unreadable(given):
        assert given is store
        raise OSError(number, os.strerror(number), str(paths.CHANGING))

    monkeypatch.setattr(state, "read_record", unreadable)
    said = refused(fake, store, holder_arguments(*RESTORE))
    assert said.count("\n") == 1 and "Traceback" not in said
    assert f"refuses: {paths.CHANGING} cannot be read for the image." in said
    # A removal needs no record, and is held as before.
    assert tool.held_call(holder_arguments(*REMOVE), fake, store).argv == REMOVE


def test_a_restore_is_pinned_to_the_records_image_not_state_jsons():
    # While a rollback is unfinished, state.json still names the newer
    # release: its image is never the restore's.
    host = ready(ROLLBACK)
    state.write_state(
        host.durable(),
        {**state.read_state(host.durable()), "sync_image": NEWER},
    )
    fake, store = installer_holding(host)
    newer = backup.restore_call("restoring", LEFT, NEWER).argv
    assert NOT_HELD in refused(fake, store, holder_arguments(*newer))
    assert tool.held_call(holder_arguments(*RESTORE), fake, store).argv == RESTORE


def test_every_call_the_flow_holds_is_accepted_as_it_was_held():
    # Equivalence (B-3): the held calls a run makes, read back from the
    # fake host as its holders got them, each accepted by hold mode. In
    # 7.1a a driver makes them as 7.6's flow will: the restore of the
    # record's image, then the removal of its one-off; each later task
    # adds the calls it holds.
    host = ready(ROLLBACK)
    supervisor = Supervisor(Fake(), None, held=())
    run = tool.Installer(host, supervisor, LAUNCHER, io.StringIO(), io.StringIO())
    run.start()
    run.held = run.locks.for_installer()
    host.podman.images.add(IMAGE)
    run.held_run(backup.restore_call("restoring", LEFT, IMAGE))
    host.podman.containers[LEFT] = object()
    run.held_run(oneoff.removal(LEFT))
    deployment = run.held[1]
    run.release()
    held = [call for call in host.calls if call.locks]
    assert [oneoff.program(call)[1] for call in held] == ["run", "rm"]
    # Each holder keeps the deployment lock alone, never the intent lock.
    assert {call.locks for call in held} == {(deployment.fd,)}
    fake, store = installer_holding(host)
    for call in held:
        assert call.argv[: len(LAUNCHER)] == LAUNCHER
        arguments = list(call.argv[len(LAUNCHER) :])
        assert tool.held_call(arguments, fake, store).argv == oneoff.program(call)


def test_a_holder_keeps_the_deployment_lock_chosen_by_its_path(host):
    # Not by its place among the locks held: whatever their order, the
    # holder keeps the deployment lock alone, never the intent lock.
    run = tool.Installer(host, Supervisor(Fake(), None, held=()), LAUNCHER)
    run.start()
    intent, deployment = run.locks.for_installer()
    for held in ((intent, deployment), (deployment, intent)):
        run.held = held
        assert run.holder_keeps() == (deployment,)
    run.release()


# R-REF-14 (B-30): every limit the installer uses is a finite constant,
# and a holder's limit is a number.


@pytest.mark.parametrize("limit", ["inf", "-inf", "nan", "1e999", "0", "soon"])
def test_hold_mode_refuses_a_limit_that_is_no_bound(limit):
    host = ready(ROLLBACK)
    fake, store = installer_holding(host)
    refused(fake, store, holder_arguments(*RESTORE, limit=limit))


def test_every_limit_the_installer_uses_is_finite(host):
    run = tool.Installer(host, Supervisor(Fake(), None, held=()), LAUNCHER)
    run.start()
    calls = (backup.restore_call("x", LEFT, IMAGE), oneoff.removal(LEFT))
    limits = [run.locks.probe_wait, run.locks.command_wait, locks.LOCK_POLL]
    limits += [value for call in calls for value in (call.limit, call.grace)]
    assert all(math.isfinite(value) and value > 0 for value in limits)
