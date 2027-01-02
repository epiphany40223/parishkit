"""Podman's answers the installer reads (#2225 7.2e, 7.2f; host-tooling
spec, Tiers).

The installer's fakes answer as these do; this proves, on the runner's
Podman run as root (4.9.3, Ubuntu 24.04's, as on the hosts), with the
pinned image the Podman fact uses (``spawn.IMAGE``), that:

- ``podman image inspect IMAGE`` prints a JSON array of one object, with
  ``Architecture`` and the image's labels in both ``Config.Labels`` and
  ``Labels`` (7.2e);
- ``podman create`` with the extraction container's arguments, then
  ``podman cp NAME:/etc/. DIR``, copies the directory's contents into
  ``DIR``, root's files as root's, and a link as a link, never followed,
  and leaves ``DIR`` itself root's and 0700 (7.2f); each file keeps its mode
  and has one name; and ``podman cp NAME:FILE PATH`` copies one file to ``PATH``,
  as it does the updater;
- Podman's quadlet generator, ``--dryrun`` over a directory named by
  ``QUADLET_UNIT_DIRS``, ends with status 0, logs one "Loading source unit
  file" line for the unit and prints a ``---NAME.service---`` header
  (7.2f). A runner without the generator fails, never skips;
- through bash, as the installer runs it, it takes the units that Sync ships,
  filled in, and ends with 1 for an unknown key or a container without an image;
- ``podman pull --quiet`` ends with 0, and with 125 for a digest the registry
  does not know; ``podman image exists`` with 0 and 1;
- ``podman image ls --format json`` has each image's names, a digest's without a tag
  beside it; ``podman ps`` names a container's image in the same way, and says
  "created" or "running"; ``podman image rm`` ends with 2 while a container uses
  the image, with 0 and no "Deleted" line for one of two names, with 0 and that line
  for the last, and with 1 for one that is not there;
- a container may open at least 100,000 files when nothing sets a limit;
- a container reads the boot ID of the host's kernel, with the options of Sync's
  unit, and the same one after it starts again;
- ``podman info --format json`` names where it keeps images and stages a pull;
- ``podman rm --force`` of a container that is not there ends with 0 or 1;
- ``podman network inspect`` prints a JSON array of the one network, with its
  one IPv4 subnet in ``subnets``, and fails for one that is not there.

Each call is run as the installer will run it: by absolute path, in its
base environment, with standard output and error read apart. What it
starts: Podman (which pulls the pinned image only if ``test_helpers``
has not already), the generator and the bash that becomes it. What it
removes: the containers it makes, the one network and the one tiny image, each by
its own exact name, never the pinned image. One container runs, and Podman stops
it; the tests send no signal (the conftest's harness refuses every one).
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import tarfile  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools.hooks import Release  # noqa: E402
from parishkit.hosttools.syscalls import BASE_ENVIRONMENT  # noqa: E402
from parishkit.sync.host import (  # noqa: E402
    hostfiles,
    oneoff,
    paths,
    release,
    state,
)
from parishkit.sync.scheduler import BOOT_FORM, BOOT_ID  # noqa: E402

from .spawn import IMAGE, PODMAN, run  # noqa: E402

GENERATOR = "/usr/lib/systemd/system-generators/podman-system-generator"
# This test's own bounds (#2225: a hung call must fail its test, not hold
# the job to its 10-minute limit): 60 s for each call, ample for these
# local calls, the generator's included; 180 s for a pull through the
# registry mirror. Nothing stops a call at its bound (no signal may be
# sent): the test fails, and the job's limit ends the rest.
SECONDS = 60
PULL_SECONDS = 180


def call(program, *arguments, environment=BASE_ENVIRONMENT, seconds=SECONDS):
    """Run a program as the installer will, in its base environment unless
    told otherwise, bounded; return its exit status, standard output and
    standard error, read apart."""
    ran = run(program, *arguments, environment=environment, seconds=seconds, apart=True)
    return ran.status, ran.output, ran.errors


@pytest.fixture(scope="module")
def image():
    """The pinned image, pulled only if it is not here already (the job
    pulls it once, for whichever test needs it first)."""
    status, _, errors = call(PODMAN, "image", "exists", IMAGE)
    assert status in (0, 1), errors
    if status == 1:
        status, _, errors = call(PODMAN, "pull", IMAGE, seconds=PULL_SECONDS)
        assert status == 0, errors
    return IMAGE


def test_image_inspect_prints_one_object_with_the_fields_read(image):
    status, output, errors = call(PODMAN, "image", "inspect", image)
    assert status == 0, errors
    # Standard output alone is JSON: anything Podman warns is on standard
    # error, so the installer can read it strictly.
    found = json.loads(output)
    assert isinstance(found, list) and len(found) == 1, output
    [inspected] = found
    assert inspected["Architecture"] == "amd64"
    labels = inspected["Config"]["Labels"]
    assert isinstance(labels, dict) and labels, inspected["Config"]
    assert all(isinstance(value, str) for value in labels.values())
    assert labels["org.opencontainers.image.version"] == "24.04"
    # Podman copies them to the top level too: either may be read.
    assert inspected["Labels"] == labels


def test_create_and_cp_copy_roots_files_and_links_as_links(image, tmp_path):
    name = f"pk-podman-cp-fact-{os.getpid()}-{time.time_ns()}"
    # An empty, root-only directory, as the installer's work directory is.
    destination = tmp_path / "copied"
    destination.mkdir(mode=0o700)
    assert root_only(destination)
    try:
        check_the_copy(name, image, destination)
    except BaseException as error:
        # The real failure goes on; a cleanup that also failed is noted.
        failure = removed(name)
        if failure:
            error.add_note(f"cleanup failed too: {failure}")
        raise
    failure = removed(name)
    assert not failure, failure


def removed(name):
    """Remove the container by its exact name, as the installer does; say
    what failed, or nothing."""
    try:
        status, output, errors = call(PODMAN, "rm", "--force", name)
    except AssertionError as error:
        return f"podman rm --force {name}: {error}"
    if status != 0:
        return f"podman rm --force {name}: {status}: {output}{errors}"
    return None


def check_the_copy(name, image, destination):
    """Create the container, never started, copy /etc's contents out of it
    and check what landed."""
    status, _, errors = call(
        PODMAN,
        "create",
        "--log-driver",
        "none",
        "--pull=never",
        "--name",
        name,
        "--network",
        "none",
        image,
    )
    assert status == 0, errors
    status, _, errors = call(PODMAN, "cp", f"{name}:/etc/.", str(destination))
    assert status == 0, errors
    # The directory itself is left as it was: docker cp gives the
    # destination the source directory's metadata, and the installer's work
    # directory must stay root-only (R-OTH-10, R-OTH-11).
    assert root_only(destination), os.lstat(destination)
    # "/." copies the contents, not the directory itself.
    passwd = os.lstat(destination / "passwd")
    assert stat.S_ISREG(passwd.st_mode)
    assert (passwd.st_uid, passwd.st_gid) == (0, 0)
    # With the modes they have in the image, and no second name.
    assert (stat.S_IMODE(passwd.st_mode), passwd.st_nlink) == (0o644, 1)
    shadow = os.lstat(destination / "shadow")
    assert (stat.S_IMODE(shadow.st_mode), shadow.st_nlink) == (0o640, 1)
    # One file, to a path where nothing is: that path is then the file.
    one = destination.parent / "one"
    status, _, errors = call(PODMAN, "cp", f"{name}:/usr/bin/true", str(one))
    assert status == 0, errors
    copied = os.lstat(one)
    assert stat.S_ISREG(copied.st_mode) and copied.st_size > 0
    assert (stat.S_IMODE(copied.st_mode), copied.st_nlink) == (0o755, 1)
    assert (copied.st_uid, copied.st_gid) == (0, 0)
    # Every file of the image's /etc is root's, and so is every copy.
    others = []
    for directory, names, files in os.walk(destination):
        for entry in names + files:
            path = os.path.join(directory, entry)
            if os.lstat(path).st_uid != 0:
                others.append(path)
    assert not others, others
    # Ubuntu's /etc/os-release is a relative link (tier P reads it so):
    # it is copied as that link, not as the file it names.
    link = destination / "os-release"
    assert stat.S_ISLNK(os.lstat(link).st_mode)
    assert os.readlink(link) == "../usr/lib/os-release"


def root_only(path):
    """Whether a directory is root's, 0700, not through a link."""
    found = os.lstat(path)
    return (
        stat.S_ISDIR(found.st_mode)
        and stat.S_IMODE(found.st_mode) == 0o700
        and (found.st_uid, found.st_gid) == (0, 0)
    )


def test_the_generators_dry_run_says_what_the_installer_reads(tmp_path):
    assert os.access(GENERATOR, os.X_OK), (
        f"{GENERATOR} is missing: the runner's Podman has no quadlet "
        "generator there, which the installer's dry run runs"
    )
    units = tmp_path / "units"
    units.mkdir()
    unit = units / "pk-podman-fact.container"
    unit.write_text(f"[Container]\nImage={IMAGE}\n", encoding="utf-8")
    status, output, errors = call(
        GENERATOR,
        "--dryrun",
        environment={**BASE_ENVIRONMENT, "QUADLET_UNIT_DIRS": str(units)},
    )
    assert status == 0, errors
    # Its log, on standard error: one line, for the one unit, and nothing
    # else (the installer refuses any other line).
    loading = r"quadlet-generator\[\d+\]: Loading source unit file " + re.escape(
        str(unit)
    )
    logged = errors.splitlines()
    assert len(logged) == 1 and re.fullmatch(loading, logged[0]), errors
    # The service, on standard output, headed by its name: the one header.
    lines = output.splitlines()
    assert lines[:1] == ["---pk-podman-fact.service---"], output
    assert [x for x in lines if re.fullmatch(r"---.*---", x)] == lines[:1], output


def test_pull_and_image_exists_end_as_the_fakes_do(image):
    argv = ("pull", "--quiet")
    status, _, errors = call(PODMAN, *argv, image, seconds=PULL_SECONDS)
    assert status == 0, errors
    assert call(PODMAN, "image", "exists", image)[0] == 0
    unknown = f"{image.partition('@')[0]}@sha256:{'0' * 64}"
    status, _, errors = call(PODMAN, *argv, unknown, seconds=PULL_SECONDS)
    assert status == 125, errors
    assert call(PODMAN, "image", "exists", unknown)[0] == 1


def test_a_container_keeps_its_image_from_being_removed(image):
    # What the updater reads and does (``before``).
    untagged = re.sub(r":[\w.-]+@", "@", image)
    name = f"pk-podman-image-fact-{os.getpid()}-{time.time_ns()}"
    status, output, errors = call(PODMAN, "image", "ls", "--format", "json")
    assert status == 0, errors
    names = [one.get("Names") or () for one in json.loads(output)]
    (ours,) = [set(some) for some in names if untagged in some]
    # Podman would only take this name off an image that has another.
    assert ours == {untagged}, output
    status, _, errors = call(PODMAN, "create", "--name", name, image)
    try:
        assert status == 0, errors
        listed = state_of(name)
        refused = call(PODMAN, "image", "rm", untagged)
    finally:
        failure = removed(name)
    assert not failure, failure
    assert listed[:2] == (0, f"created {untagged}\n"), listed
    assert refused[0] == 2, refused
    assert call(PODMAN, "image", "exists", image)[0] == 0


def state_of(name):
    """What ``before`` asks of Sync's container, of the one named ``name``."""
    only = ("--filter", f"name=^{name}$", "--format", "{{.State}} {{.Image}}")
    return call(PODMAN, "ps", "--all", "--sync", *only)


def test_a_container_that_runs_is_said_to(image):
    name = f"pk-podman-running-fact-{os.getpid()}-{time.time_ns()}"
    alone = ("--detach", "--network", "none", "--log-driver", "none", "--name", name)
    status, _, errors = call(PODMAN, "run", *alone, image, "sleep", "30")
    try:
        assert status == 0, errors
        listed = state_of(name)
    finally:
        failure = removed(name)
    assert not failure, failure
    untagged = re.sub(r":[\w.-]+@", "@", image)
    assert listed[:2] == (0, f"running {untagged}\n"), listed


def test_a_container_may_open_far_more_files_than_sync_has_connections(image):
    """Sync's unit sets no limit of its own, and the portal ends if it runs out
    of them (the jobs spec, What happens when)."""
    name = f"pk-podman-files-fact-{os.getpid()}-{time.time_ns()}"
    alone = ("--rm", "--network", "none", "--log-driver", "none", "--name", name)
    shell = ("sh", "-c", "ulimit -Sn")
    status, output, errors = call(PODMAN, "run", *alone, image, *shell)
    assert status == 0, errors
    assert output.strip() == "unlimited" or int(output) >= 100_000, output


def test_a_container_reads_the_boot_id_of_the_host(image):
    """So Sync can tell a restart of the server from a crash of its own (the jobs
    spec, Crashed beside others). The options are those of Sync's unit."""
    name = f"pk-podman-boot-fact-{os.getpid()}-{time.time_ns()}"
    options = ("--network", "none", "--log-driver", "none", "--name", name)
    options += ("--cap-drop", "ALL", "--security-opt", "no-new-privileges")
    options += ("--read-only", "--tmpfs", "/tmp")
    try:
        first = call(PODMAN, "run", *options, image, "cat", str(BOOT_ID))
        again = call(PODMAN, "start", "--attach", name)
    finally:
        failure = removed(name)
    assert not failure, failure
    host = BOOT_ID.read_text()
    assert BOOT_FORM.fullmatch(host.strip().encode()), host
    assert first[:2] == (0, host), first
    assert again[:2] == (0, host), again


def test_an_image_is_gone_only_with_its_last_name(tmp_path):
    # A tiny image of its own, in place of the one that other tests use.
    number = f"{os.getpid()}-{time.time_ns()}"
    first, second = (f"localhost/pk-podman-fact-{number}:{n}" for n in (1, 2))
    (tmp_path / "file").write_text("x")
    with tarfile.open(tmp_path / "image.tar", "w") as made:
        made.add(tmp_path / "file", "file")
    status, _, errors = call(PODMAN, "import", str(tmp_path / "image.tar"), first)
    assert status == 0, errors
    try:
        assert call(PODMAN, "tag", first, second)[0] == 0
        untagged = call(PODMAN, "image", "rm", first)
    finally:
        gone = call(PODMAN, "image", "rm", second)
    assert untagged[0] == 0 and gone[0] == 0, (untagged, gone)
    assert f"Untagged: {first}" in untagged[1] and "Deleted: " not in untagged[1]
    assert re.search(r"^Deleted: ", gone[1], re.MULTILINE), gone
    assert call(PODMAN, "image", "rm", second)[0] == 1


def test_podman_says_where_it_keeps_images():
    status, output, errors = call(PODMAN, "info", "--format", "json")
    assert status == 0, errors
    store = json.loads(output)["store"]
    assert os.path.isdir(store["graphRoot"]), store
    assert os.path.isabs(store["imageCopyTmpDir"]), store


def test_removing_a_container_that_is_not_there_is_no_failure():
    name = f"pk-podman-rm-fact-{os.getpid()}-{time.time_ns()}"
    status, _, errors = call(PODMAN, "rm", "--force", name)
    assert status in (0, oneoff.ABSENT), errors


def test_network_inspect_gives_the_one_subnet():
    name = f"pk-podman-net-fact-{os.getpid()}-{time.time_ns()}"
    assert call(PODMAN, "network", "inspect", name)[0] != 0
    status, _, errors = call(PODMAN, "network", "create", name)
    assert status == 0, errors
    try:
        status, output, errors = call(PODMAN, "network", "inspect", name)
    finally:
        removal = call(PODMAN, "network", "rm", name)
    assert status == 0 and removal[0] == 0, (errors, removal)
    (network,) = json.loads(output)
    (subnet,) = network["subnets"]
    assert re.fullmatch(r"[0-9.]+/[0-9]+", subnet["subnet"]), output


def dry_run(where):
    """The dry run over ``where`` through bash, as the installer makes it: its
    status, and its output and error output together."""
    (program, *arguments) = (*oneoff.DRY_RUN, str(paths.GENERATOR), str(where))
    ran = run(program, *arguments, environment=BASE_ENVIRONMENT, seconds=SECONDS)
    return ran.status, ran.output


def test_the_generator_takes_the_units_that_sync_ships(tmp_path):
    deploy = Path(__file__).resolve().parents[4] / "deploy/sync"
    shipped = {path.name: path.read_bytes() for path in (deploy / "host").iterdir()}
    caddy = (deploy / "caddy-image").read_text().strip()
    image = f"{release.SYNC_REPOSITORY}@sha256:{'a' * 64}"
    target = Release("sync-v1.0.0", "1.0.0", image, {hostfiles.CADDY: caddy})
    files = hostfiles.filled(shipped, target, "sync.parish.example")
    assert len(files) == len(paths.UNITS)
    for file in files:
        (tmp_path / file.path.name).write_bytes(file.data)
    status, output = dry_run(tmp_path)
    assert status == 0, output
    lines = output.splitlines()
    for file in files:
        assert f"---{state.service(file.path.name)}---" in lines, output


@pytest.mark.parametrize(
    "text",
    [f"[Container]\nImage={IMAGE}\nNoSuchKey=x\n", "[Container]\nPull=never\n"],
    ids=["unknown key", "no image"],
)
def test_the_generators_status_says_that_a_unit_cannot_be_used(tmp_path, text):
    (tmp_path / "pk-podman-fact.container").write_text(text, encoding="utf-8")
    status, output = dry_run(tmp_path)
    assert status == 1, output
    assert "---pk-podman-fact.service---" not in output.splitlines()


def test_the_generators_status_says_nothing_of_a_file_it_passes_over(tmp_path):
    # So the installer looks for each unit's service too.
    (tmp_path / "pk-podman-fact.contaner").write_text("x", encoding="utf-8")
    status, output = dry_run(tmp_path)
    assert status == 0 and "---" not in output, output
