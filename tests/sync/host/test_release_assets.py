"""What a Sync release publishes, and what its image has for a host (tier L).

``deploy/sync/release_assets.py`` makes the release's files, and
``deploy/sync/release_check.py`` compares the image with the commit. Here both run on
this checkout, and Sync's own tools read what comes out. Docker's and GitHub's answers
are the tests' own, so none reaches a container, a registry or GitHub.
``tests/sync/test_release.py`` has the workflow that calls them.
"""

import hashlib
import importlib.util
import io
import json
import re
import tarfile
import zipfile
from pathlib import Path

import pytest

from parishkit.hosttools import bootstrap as shared
from parishkit.hosttools import build, releases, selfupdate
from parishkit.sync.host import bootstrap, hostfiles, paths, release, state, tools

ROOT = Path(__file__).resolve().parents[3]


def load(name):
    """A script of deploy/sync, by its path, as the workflow runs it."""
    path = ROOT / "deploy/sync" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"sync_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


assets, check = load("release_assets"), load("release_check")
VERSION, TAG = "0.1.0", "sync-v0.1.0"
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
CADDY = (ROOT / "deploy/sync/caddy-image").read_text().strip()
COMMIT = "c" * 40
UPDATER = "b" * 64
PYZ, SH = (f"parishkit-sync-install-{VERSION}.{kind}" for kind in ("pyz", "sh"))


@pytest.fixture(autouse=True)
def no_program(monkeypatch):
    """The build tool runs in this process: a test of this tier starts nothing."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(build.ZIP_EPOCH))

    def run(module, *arguments):
        try:
            {"tools": tools, "bootstrap": bootstrap}[module].main([*arguments])
        except SystemExit as error:
            raise ValueError(f"{module} failed (exit {error.code})") from None

    def built(name, version):
        return build.zipapp(tools.TOOLS[name], version, ROOT / "src", build.ZIP_EPOCH)

    monkeypatch.setattr(assets, "run", run)
    monkeypatch.setattr(check, "built", built)


def made(tmp_path, **changes):
    """Make a release's files: the status, where they are, and the outputs."""
    given = {
        "version": VERSION,
        "image": IMAGE,
        "updater-sha256": UPDATER,
        "previous": "none",
        "out": str(tmp_path / "out"),
        "output": str(tmp_path / "outputs"),
    } | changes
    options = [each for name, value in given.items() for each in (f"--{name}", value)]
    status = assets.main(options)
    said = tmp_path / "outputs"
    return status, tmp_path / "out", said.read_text() if said.exists() else ""


# The files.


def test_the_files_are_made_and_each_ones_checksum_is_said(tmp_path):
    status, out, said = made(tmp_path)
    assert status == 0
    names = {"installer": PYZ, "script": SH}
    names |= {"record": "release.json", "sums": "SHA256SUMS"}
    assert {path.name for path in out.iterdir()} == {*names.values()}
    assert said == "".join(
        f"{key}={hashlib.sha256((out / name).read_bytes()).hexdigest()}\n"
        for key, name in names.items()
    )


def test_the_same_commit_gives_the_same_files(tmp_path):
    """The workflow compares those of its two jobs."""
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        assert made(tmp_path / name)[0] == 0
    one, two = (sorted((tmp_path / name / "out").iterdir()) for name in ("one", "two"))
    assert [path.read_bytes() for path in one] == [path.read_bytes() for path in two]


def test_syncs_tools_take_the_release(tmp_path):
    """What every later release keeps (deployment spec): the first updater reads these,
    and can't be changed on a server."""
    _, out, _ = made(tmp_path)
    data = (out / "release.json").read_bytes()
    read = releases.record(data, release.PRODUCT, VERSION)
    assert read.image == IMAGE and release.is_image(read.image)
    assert read.paired == {"caddy_image": CADDY} and release.is_caddy(CADDY)
    assert read.unread == read.unknown == read.prerequisites == ()
    assert read.updater == {
        "path": str(check.SHARE / check.UPDATER),
        "sha256": UPDATER,
        "release": TAG,
        "handoffs": [1],
    }
    assert read.updater["path"] == f"{paths.IMAGE_SHARE}/parishkit-sync-update"
    assert state.RELEASE.fullmatch(TAG)


def test_the_script_is_of_this_installer_and_of_syncs_values(tmp_path):
    _, out, _ = made(tmp_path)
    text, installer = (out / SH).read_text(), (out / PYZ).read_bytes()
    template = shared.TEMPLATE.read_text(encoding="ascii")
    stamps = shared.values(bootstrap.SCRIPT, VERSION, installer)
    assert text.encode() == shared.stamped(template, stamps)
    assert not shared.PLACE.search(text)
    for value in (
        hashlib.sha256(installer).hexdigest(),
        f"/releases/download/{TAG}/{PYZ}",
        f"{release.SIGNER}@refs/tags/{TAG}",
        release.COSIGN_PINS["x86_64"][1],
        release.COSIGN_VERSION,
        "ubuntu:24.04:x86_64",
    ):
        assert f"{value}'" in text, value
    assert "stewardship" not in text.lower()


def test_no_file_has_a_test_or_a_test_mode(tmp_path):
    """R-OTH-21: what the tests' installer has is never published."""
    _, out, _ = made(tmp_path)
    with zipfile.ZipFile(out / PYZ) as archive:
        names = archive.namelist()
    assert "parishkit/sync/host/installer.py" in names
    for name in names:
        assert not re.search(r"test|fake|bootstrap|runtime|/tools\.py|/build\.py", name)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"image": IMAGE.replace("-sync@", "-sync-rehearsal@")}, "by its digest"),
        ({"updater-sha256": ""}, "updater.sha256 is not a sha256"),
        ({"previous": TAG}, "0.1.0 is not older than 0.1.0"),
        ({"version": "1"}, "tools failed"),
    ],
)
def test_wrong_values_make_no_release(tmp_path, capsys, changes, why):
    status, _, said = made(tmp_path, **changes)
    assert status == 1 and said == ""
    out = capsys.readouterr().out
    assert out.startswith("::error::") and why in out


def test_files_that_are_there_already_are_never_written_over(tmp_path, capsys):
    (tmp_path / "out").mkdir()
    assert made(tmp_path)[0] == 1
    assert "cannot be made" in capsys.readouterr().out


# The image.


class Docker:
    """Docker's answers for one image, whose files and words a test may change."""

    def __init__(self):
        self.files = check.host_files(VERSION)
        self.entries = [self.entry(path) for path in sorted(self.files)]
        self.config = {
            "Os": "linux",
            "Architecture": "amd64",
            "Config": {
                "Labels": {
                    hostfiles.VERSION_LABEL: VERSION,
                    "org.opencontainers.image.revision": COMMIT,
                    hostfiles.CADDY_LABEL: CADDY,
                }
            },
        }
        self.calls, self.fails = [], None

    def entry(self, path, **changes):
        """One entry of the archive, as ``docker cp`` names it."""
        data = self.files.get(path)
        entry = tarfile.TarInfo(str(path.relative_to(check.SHARE.parent)))
        entry.type = tarfile.DIRTYPE if data is None else tarfile.REGTYPE
        entry.mode, entry.size = 0o755 if data is None else 0o644, len(data or b"")
        for name, value in changes.items():
            setattr(entry, name, value)
        return entry, data

    def change(self, name, data=None, **changes):
        """Change the entry of this name."""
        path = check.SHARE / name
        self.files[path] = self.files.get(path, b"") if data is None else data
        self.entries = [each for each in self.entries if each[0].name != self.at(path)]
        self.entries.append(self.entry(path, **changes))

    def at(self, path):
        return str(path.relative_to(check.SHARE.parent))

    def answer(self, *command, **_):
        """What the command prints."""
        self.calls.append(command)
        if self.fails in command:
            raise check.Unanswered(f"docker {self.fails} failed")
        if command[1] == "create":
            return b"made\n"
        if command[1] == "image":
            return json.dumps([self.config]).encode()
        if command[1] == "rm":
            return b""
        assert command == ("docker", "cp", f"made:{check.SHARE}", "-")
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            for entry, data in self.entries:
                tar.addfile(entry, io.BytesIO(data) if data else None)
        return archive.getvalue()


@pytest.fixture
def docker(monkeypatch):
    made = Docker()
    monkeypatch.setattr(check, "answer", made.answer)
    return made


def compare(tmp_path, commit=COMMIT, version=VERSION):
    options = ["image", IMAGE, "--version", version, "--commit", commit]
    return check.main([*options, "--output", str(tmp_path / "outputs")])


def test_an_image_of_this_commit_passes_and_its_updater_is_named(tmp_path, docker):
    """By what the installer and the updater read of an image, too."""
    assert compare(tmp_path) == 0
    updater = docker.files[check.SHARE / "parishkit-sync-update"]
    said = f"updater_sha256={hashlib.sha256(updater).hexdigest()}\n"
    assert (tmp_path / "outputs").read_text() == said
    assert len(updater) < selfupdate.LIMIT
    # Nothing in it ran: a container was made, and removed without a start.
    made = [call[1] for call in docker.calls]
    assert made == ["image", "create", "cp", "rm"]


def test_the_files_are_those_that_syncs_tools_take_out(docker):
    """By the tools' own tables."""
    host = {path.name for path in docker.files if path.parent == paths.IMAGE_HOST_FILES}
    assert host == {path.name for path in paths.UNITS} | {"Caddyfile", "parishkit-sync"}
    assert str(check.SHARE) == str(paths.IMAGE_SHARE)


@pytest.mark.parametrize(
    ("name", "changes", "why"),
    [
        ("host/Caddyfile", {"data": b"another"}, "is not the checkout's"),
        ("host/parishkit-sync.container", {"data": b""}, "is not the checkout's"),
        ("host/parishkit-sync", {"data": b"#!/bin/sh\n"}, "is not the checkout's"),
        ("parishkit-sync-update", {"data": b"another"}, "is not the checkout's"),
        ("parishkit-sync-update", {"uid": 10001}, "is not root's"),
        ("parishkit-sync-update", {"gid": 10001}, "is not root's"),
        ("host/Caddyfile", {"mode": 0o666}, "has the mode 0666"),
        ("host/parishkit-sync", {"mode": 0o4644}, "has the mode 4644"),
        ("host/Caddyfile", {"type": tarfile.SYMTYPE}, "is of another kind"),
        ("host/Caddyfile", {"type": tarfile.LNKTYPE}, "is of another kind"),
        ("host/more.container", {"data": b"[Container]\n"}, "does not belong there"),
        ("more", {"data": b""}, "does not belong there"),
    ],
)
def test_an_image_with_another_file_is_refused(
    tmp_path, docker, capsys, name, changes, why
):
    docker.change(name, **changes)
    assert compare(tmp_path) == 1
    said = capsys.readouterr().err
    assert f"'{check.SHARE / name}' {why}" in said and "never sign" in said
    assert not (tmp_path / "outputs").exists()


def test_a_missing_file_and_one_that_is_there_twice_are_refused(
    tmp_path, docker, capsys
):
    first, *_, last = docker.entries
    docker.entries = [*docker.entries[:-1], first]
    assert compare(tmp_path) == 1
    said = capsys.readouterr().err
    assert f"'{check.SHARE}' is there twice" in said
    assert f"'/usr/local/share/{last[0].name}' is missing" in said


@pytest.mark.parametrize(
    ("key", "what"),
    [
        (hostfiles.VERSION_LABEL, "the version"),
        ("org.opencontainers.image.revision", "the commit"),
        (hostfiles.CADDY_LABEL, "the Caddy image"),
    ],
)
@pytest.mark.parametrize("value", ["another", None])
def test_an_image_that_says_it_is_another_is_refused(
    tmp_path, docker, capsys, key, what, value
):
    docker.config["Config"]["Labels"][key] = value
    assert compare(tmp_path) == 1
    assert f"{what} is {value!r}, not" in capsys.readouterr().err


@pytest.mark.parametrize("key", ["Architecture", "Os"])
def test_an_image_for_another_machine_is_refused(tmp_path, docker, capsys, key):
    assert release.ARCHITECTURE == "amd64"
    docker.config[key] = "another"
    assert compare(tmp_path) == 1
    assert "'another', not" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["image", "create", "cp"])
def test_a_docker_that_fails_is_no_difference_and_no_pass(
    tmp_path, docker, capsys, command
):
    docker.fails = command
    assert compare(tmp_path) == 1
    said = capsys.readouterr().err
    assert "re-run this run's failed jobs" in said and "never sign" not in said
    # The container does not stay because the copy failed.
    assert command != "cp" or docker.calls[-1] == ("docker", "rm", "made")


def test_a_container_that_cannot_be_removed_costs_no_release(tmp_path, docker):
    docker.fails = "rm"
    assert compare(tmp_path) == 0


# The release before this one.


@pytest.fixture
def listed(monkeypatch):
    """GitHub's list of releases, newest first; each call for it takes the next of
    ``answers``, and the last one again."""
    answers = []

    def answer(*command, **_):
        assert command[:3] == ("gh", "api", "--paginate") and "repos/o/r/" in command[3]
        found = answers.pop(0) if len(answers) > 1 else answers[0]
        if found is None:
            raise check.Unanswered("gh api failed (exit 1)")
        return "".join(json.dumps(each) + "\n" for each in found).encode()

    monkeypatch.setattr(check, "answer", answer)
    monkeypatch.setattr(check.time, "sleep", lambda _: None)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    return answers


OTHERS = [["stewardship-v1.64.0", False], ["statements-v1.0.0", False]]


def previous(version, *more):
    return check.main(["previous", "--version", version, *more])


@pytest.mark.parametrize(
    ("version", "found", "said"),
    [
        ("0.1.0", [], "none"),
        # A draft is none: that of this release, or of one that failed.
        ("0.1.1", [["sync-v0.1.1", True], ["sync-v0.1.0", True]], "none"),
        ("0.2.0", [["sync-v0.1.1", True], ["sync-v0.1.0", False]], "sync-v0.1.0"),
        ("0.11.0", [["sync-v0.9.0", False], ["sync-v0.10.0", False]], "sync-v0.10.0"),
        # Only a whole tag of Sync's counts.
        ("9.0.0", [["sync-v1.2", False], ["v1.0.0", False], ["sync-v01.0.0", False]])
        + ("none",),
    ],
)
def test_the_release_before_is_the_newest_published_one(
    listed, capsys, version, found, said
):
    listed.append(OTHERS + found)
    for more in ((), ("--releasing",)):
        assert previous(version, *more) == 0
        assert capsys.readouterr().out == f"{said}\n"


def test_a_release_is_newer_than_every_published_one(listed, capsys):
    """A failed one that is run again after its successor is out, say. A dry run of
    main's last release is none."""
    listed.append(OTHERS + [["sync-v0.2.0", False], ["sync-v0.1.0", False]])
    for version in ("0.1.5", "0.2.0"):
        assert previous(version, "--releasing") == 1
        assert "sync-v0.2.0 is published" in capsys.readouterr().err
        assert previous(version) == 0
        assert capsys.readouterr().out == "sync-v0.1.0\n"


@pytest.fixture
def again(listed, monkeypatch, tmp_path):
    """``again``, in a checkout of version 0.1.1 and a run for its tag."""
    listed.append(OTHERS + [["sync-v0.1.0", False], ["sync-v0.1.1", True]])
    place = tmp_path / check.VERSION_FILE
    place.parent.mkdir(parents=True)
    place.write_text('VERSION = "0.1.1"\n')
    event = {"GITHUB_EVENT_NAME": "push", "GITHUB_REF_NAME": "sync-v0.1.1"}
    event["GITHUB_REPOSITORY"] = "o/r"

    def asked(version="0.1.1", previous="sync-v0.1.0", **change):
        return check.check_again(version, previous, event | change, tmp_path)

    return asked


def test_what_the_first_job_says_is_worked_out_again(again, listed, capsys):
    """It runs many packages, and a bad one could name another version, or hide the
    release before. A dry run or a rehearsal has no tag of a release."""
    assert again() == 0
    main = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF_NAME": "main"}
    assert again(**main) == 0
    for wrong, said in (
        ({"version": "0.1.2"}, "the validate job says '0.1.2'"),
        ({"version": ""}, "the validate job says ''"),
        ({"GITHUB_REF_NAME": "sync-v0.1.2"}, "the tag is sync-v0.1.2"),
        ({"GITHUB_REF_NAME": "main"}, "the tag is main"),
        ({"previous": "none"}, "is sync-v0.1.0, not 'none'"),
        ({"previous": ""}, "is sync-v0.1.0, not ''"),
    ):
        capsys.readouterr()
        assert again(**wrong) == 1
        assert said in capsys.readouterr().err
    listed[:] = [None]
    assert again() == 1


def test_an_older_release_does_not_follow_a_newer_one(again, listed, capsys):
    """It waited for its approval meanwhile."""
    listed[:] = [OTHERS + [["sync-v0.1.0", False], ["sync-v0.1.2", False]]]
    assert again() == 1
    assert "sync-v0.1.2 is published, and 0.1.1 is not" in capsys.readouterr().err


def test_the_check_reads_this_checkouts_version(listed, monkeypatch):
    listed.append(OTHERS)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    ours = check.runpy.run_path(str(ROOT / check.VERSION_FILE))["VERSION"]
    assert check.main(["again", "--version", ours, "--previous", "none"]) == 0
    assert check.main(["again", "--version", "0.0", "--previous", "none"]) == 1


@pytest.mark.parametrize("bad", [None, [], [["sync-v0.1.0", None]], [["x"]], ["x"]])
def test_no_answer_is_never_none(listed, capsys, bad):
    """Else a later release would say that none came before it."""
    listed.append(bad)
    assert previous("0.2.0") == 1
    said = capsys.readouterr()
    assert said.out == "" and "nothing says which release" in said.err
    listed[:] = [bad, bad, OTHERS + [["sync-v0.1.0", False]]]
    assert previous("0.2.0") == 0
    assert capsys.readouterr().out == "sync-v0.1.0\n"
