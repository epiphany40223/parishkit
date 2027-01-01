"""The install guide's command, run for real (tier P).

The command ``test_install_command.documented`` gives (B-1): the copy
from the shell's open file, the check of that copy against
``SHA256SUMS``, and only then its rename, with the host's own
``install``, ``awk`` and ``sha256sum``, in a directory standing in for
``/root``.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import hashlib  # noqa: E402
import os  # noqa: E402
import shlex  # noqa: E402

import pytest  # noqa: E402

from ..test_install_command import documented  # noqa: E402
from .test_command import TOOL_LIMIT  # noqa: E402
from .test_syscalls import read, sh  # noqa: E402

# TOOL_LIMIT and this grace only guard against a hang: no test waits for
# one or asserts a time by it.
TOOL_GRACE = 2

# The guide's command (test_install_command.documented), for real: the
# host's install, awk and sha256sum, in a directory standing in for
# /root and without sudo (tier P is root already), from a download
# directory holding SHA256SUMS. THIS is the release's file, OLDER a
# release before it; each case is what SHA256SUMS holds (``{this}`` and
# ``{older}`` their files' sha256, ``{wrong}`` another), whether /root
# has a fresh copy of THIS (THIS.new) and whether that copy was changed
# after, and whether the check must pass.
THIS = "parishkit-sync-install-1.2.3.pyz"
OLDER = "parishkit-sync-install-1.2.2.pyz"
CHECKS = {
    "match": ("{older}  " + OLDER + "\n{this}  " + THIS + "\n", True, False, True),
    "binary-mode": ("{this} *" + THIS + "\n", True, False, True),
    # The round-2 finding: a stale SHA256SUMS that lists only the older
    # installer, which is still in /root and matches. --ignore-missing
    # passed here, and the new copy ran unchecked.
    "stale": ("{older}  " + OLDER + "\n", True, False, False),
    "absent": ("{this}  " + THIS + "\n", False, False, False),
    "tampered": ("{this}  " + THIS + "\n", True, True, False),
    "twice-wrong-last": (
        "{this}  " + THIS + "\n{wrong}  " + THIS + "\n",
        True,
        False,
        False,
    ),
    "twice-wrong-first": (
        "{wrong} *" + THIS + "\n{this}  " + THIS + "\n",
        True,
        False,
        False,
    ),
    # A line for the file that is no checksum's fails (--strict), even
    # beside one that matches.
    "malformed": (
        "{this}  " + THIS + "\nnot-a-hash  " + THIS + "\n",
        True,
        False,
        False,
    ),
    # Only the whole name is this file's line: a longer name is not.
    "longer-name": (
        "{this}  " + THIS + ".sig\n{this}  x" + THIS + "\n",
        True,
        False,
        False,
    ),
    "empty": ("", True, False, False),
    # A line with more after the name is another file's (one with a
    # space in its name), not this one's, even with this one's hash.
    "third-field": ("{this}  " + THIS + " more\n", True, False, False),
    # The fresh copy's own name in SHA256SUMS is not the release's file:
    # only a line for the release's name is ever checked.
    "fresh-name-listed": ("{this}  " + THIS + ".new\n", True, False, False),
}
RUN = f" && sudo python3 -IS /root/{THIS}"


def real_commands(source, root, ran):
    """The guide's command for THIS copied from ``source``, with the
    directory ``root`` standing in for /root, no sudo, and the run of the
    copy replaced by making the file ``ran``: the same install, awk
    filter, sha256sum and rename, changed only where the commands name
    root's directory and become root."""
    # Built for a stand-in source, put in last, so that no path of the
    # test's own is taken for /root or sudo in what is changed.
    commands = documented("1.2.3").replace(f"< {THIS} &&", "< SOURCE &&")
    assert commands.endswith(RUN)
    commands = commands[: -len(RUN)]
    # The copy, the check's shell and the rename are root's, each in
    # /root; nothing else is.
    assert commands.count("sudo ") == 3 and commands.count("/root") == 4
    assert commands.count("< SOURCE && ") == commands.count("SOURCE") == 1
    # The stand-ins' paths go into the commands as they are.
    for path in (source, root, ran):
        assert shlex.quote(str(path)) == str(path)
    commands = commands.replace("sudo ", "").replace("/root", str(root))
    return f"{commands.replace('< SOURCE && ', f'< {source} && ')} && touch {ran}"


def real_check(root, ran):
    """``real_commands`` after the copy: the check of the fresh copy
    already in ``root``, then the rename, then the stand-in for the
    run."""
    copy, joined, rest = real_commands("SOURCE", root, ran).partition(" && ")
    assert copy.endswith(f"/dev/stdin {root}/{THIS}.new < SOURCE") and joined
    assert rest.startswith("awk '") and f"mv -f {root}/{THIS}.new {root}/{THIS}" in rest
    return rest


@pytest.mark.parametrize("had", [None, b"PK the copy checked before"])
@pytest.mark.parametrize("case", list(CHECKS))
def test_the_guides_check_passes_only_for_the_releases_own_file_matching(
    machine, output, tmp_path, case, had
):
    manifest, copied, changed, passes = CHECKS[case]
    supervisor, reports = machine
    root = tmp_path / "root"
    downloads = tmp_path / "downloads"
    ran = tmp_path / "ran"
    root.mkdir()
    downloads.mkdir()
    this, older = b"PK this release", b"PK an older release"
    # The older installer is still in /root, and matches its own line.
    (root / OLDER).write_bytes(older)
    # /root's copy by the release's name: none yet, or one from before.
    if had is not None:
        (root / THIS).write_bytes(had)
    fresh = this + b" changed" if changed else this
    if copied:
        (root / f"{THIS}.new").write_bytes(fresh)
    (downloads / "SHA256SUMS").write_text(
        manifest.format(
            this=hashlib.sha256(this).hexdigest(),
            older=hashlib.sha256(older).hexdigest(),
            wrong=hashlib.sha256(b"another").hexdigest(),
        )
    )
    # Run from the download directory, as the guide says. The limit
    # only guards against a hang: the check ends at once.
    script = f"cd {downloads} && {real_check(root, ran)}"
    ended = supervisor.run(
        sh(script, limit=TOOL_LIMIT, grace=TOOL_GRACE, output=output.fileno())
    )
    assert (ended.timed_out, reports) == (False, [])
    # sha256sum's own status: 0 only when every line it was given
    # matched, and it was given one; 1 otherwise.
    assert ended.status == (0 if passes else 1), read(output)
    named = root / THIS
    if passes:
        # The checked copy now has the release's name, and the run
        # follows.
        assert named.read_bytes() == this and ran.exists()
        assert not (root / f"{THIS}.new").exists()
        return
    # A failed check: nothing is run, and nothing was put at the
    # release's name, which is as it was (no file, or the one from
    # before, byte for byte). The unchecked copy stays at its fresh name.
    assert not ran.exists()
    assert (named.read_bytes() if named.exists() else None) == had
    if copied:
        assert (root / f"{THIS}.new").read_bytes() == fresh
    assert (root / OLDER).read_bytes() == older


def run_commands(machine, output, tmp_path, content, had=None, left=None, then=None):
    """Run all of ``real_commands`` from a download directory whose
    SHA256SUMS lists THIS as b"PK this release", copying the download
    there, which holds ``content`` (None: there is none). The stand-in
    for /root starts with ``had`` at the release's name and ``left`` at
    the fresh name, if given, and ``then()`` is called once it is set
    up. Return the run's end, the stand-in for
    /root and the marker a run would make."""
    supervisor, reports = machine
    root = tmp_path / "root"
    downloads = tmp_path / "downloads"
    root.mkdir()
    downloads.mkdir()
    for name, planted in ((THIS, had), (f"{THIS}.new", left)):
        if planted is not None:
            (root / name).write_bytes(planted)
    if content is not None:
        (downloads / THIS).write_bytes(content)
    listed = hashlib.sha256(b"PK this release").hexdigest()
    (downloads / "SHA256SUMS").write_text(f"{listed}  {THIS}\n")
    if then is not None:
        then()
    script = real_commands(downloads / THIS, root, tmp_path / "ran")
    ended = supervisor.run(
        sh(
            f"cd {downloads} && {script}",
            limit=TOOL_LIMIT,
            grace=TOOL_GRACE,
            output=output.fileno(),
        )
    )
    assert (ended.timed_out, reports) == (False, [])
    return ended, root, tmp_path / "ran"


def test_the_guides_command_copies_checks_renames_and_runs(machine, output, tmp_path):
    # All of it for real: install reads the file the shell opened (its
    # standard input) and makes a new file of it, root's alone (0600,
    # one name); the check passes; the copy gets the release's name.
    ended, root, ran = run_commands(machine, output, tmp_path, b"PK this release")
    assert ended.status == 0, read(output)
    copy = root / THIS
    assert copy.read_bytes() == b"PK this release" and ran.exists()
    found = copy.stat()
    assert (found.st_uid, found.st_gid, found.st_nlink) == (0, 0, 1)
    assert found.st_mode & 0o7777 == 0o600
    assert not (root / f"{THIS}.new").exists()


def test_the_guides_copy_is_a_new_file_whatever_had_its_fresh_name(
    machine, output, tmp_path
):
    # A file left at the fresh name with another name too, anyone's to
    # write: install does not write into it, but makes a new file.
    root = tmp_path / "root"
    other = tmp_path / "other-name"

    def linked():
        """Give the file left at the fresh name another name, and to all
        to write, once ``run_commands`` has put it there."""
        (root / f"{THIS}.new").chmod(0o666)
        os.link(root / f"{THIS}.new", other)

    ended, root, ran = run_commands(
        machine, output, tmp_path, b"PK this release", left=b"left there", then=linked
    )
    assert ended.status == 0, read(output)
    found = (root / THIS).stat()
    assert (found.st_nlink, found.st_mode & 0o7777, found.st_uid) == (1, 0o600, 0)
    assert (root / THIS).read_bytes() == b"PK this release" and ran.exists()
    # The file that was there is as it was, under its other name.
    assert other.read_bytes() == b"left there" and other.stat().st_nlink == 1


@pytest.mark.parametrize("had", [None, b"PK the copy checked before"])
def test_a_copy_that_fails_its_check_never_gets_the_releases_name(
    machine, output, tmp_path, had
):
    # The download is not what SHA256SUMS lists: it is copied, fails its
    # check, and stays at its fresh name; /root's copy by the release's
    # name is as it was, and nothing is run.
    ended, root, ran = run_commands(machine, output, tmp_path, b"PK not it", had=had)
    assert ended.status == 1, read(output)
    named = root / THIS
    assert (named.read_bytes() if named.exists() else None) == had
    assert (root / f"{THIS}.new").read_bytes() == b"PK not it" and not ran.exists()


def test_a_download_the_shell_cannot_open_stops_the_commands_before_any_runs(
    machine, output, tmp_path
):
    # The shell opens the source, not install: with no file to open, the
    # redirect fails, install is never started, and nothing follows.
    ended, root, ran = run_commands(machine, output, tmp_path, None)
    assert ended.status != 0, read(output)
    assert list(root.iterdir()) == [] and not ran.exists()
