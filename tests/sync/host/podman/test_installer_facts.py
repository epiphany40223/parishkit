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
  and leaves ``DIR`` itself root's and 0700 (7.2f);
- Podman's quadlet generator, ``--dryrun`` over a directory named by
  ``QUADLET_UNIT_DIRS``, ends with status 0, logs one "Loading source unit
  file" line for the unit and prints a ``---NAME.service---`` header
  (7.2f). A runner without the generator fails, never skips.

Each call is run as the installer will run it: by absolute path, in its
base environment, with standard output and error read apart. What it
starts: Podman (which pulls the pinned image only if ``test_helpers``
has not already) and the generator. What it removes: the one container
it creates, never started, by exact name. It sends no signal (the
conftest's harness refuses every one).
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from parishkit.sync.host.syscalls import BASE_ENVIRONMENT  # noqa: E402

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
