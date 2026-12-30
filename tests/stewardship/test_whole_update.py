"""One whole Stewardship update, with the real updater, the real scripts and
the real lock holder (#3830; host-tooling spec, "One whole update in CI").

The other tests of an update each put a stand-in where another one has the
real part, so none ran the updater's clean-up beside the locks the updater
itself holds, and #3828 reached a release. Here the updater's zipapp runs as a
program, by its real paths, as root, in a container of its own
(``tools/ci/whole-update-test.sh``; root without a user namespace is
PS-R-019's proposed exception). It starts its lock holder, which starts
the clean-up and the upgrade's host half taken out of "the images", which are
this checkout's scripts, with the real bash, jq, flock, timeout and find.

What stands in for the world outside:

- ``docker``: three stand-ins behind one, by who asks. The host half gets
  ``test_upgrade_script``'s, the clean-up ``test_prune_images_script``'s, the
  updater the one below. Each fails a call it does not know, and one of the
  host half's, which may look past a failure, also fails the test.
- ``curl``: GitHub's list and the two releases' files, and the sign-in page.
- ``systemctl``: ``daemon-reload`` alone.
- ``cosign``: exactly the calls this update makes, and no other. **So this
  test proves nothing about verification.** Real cosign on a recorded release
  does (``tests/hosttools/process/test_recorded_release.py``), and so do the
  tests of the calls and the pin (``host/test_release.py``,
  ``host/test_update.py``, ``tests/test_host_cosign_pins.py``).

The shipped updater runs only the cosign it pins, by its sha256, and has no
switch. So the updater here is a build that is never published: the real build
code, every shipped module byte for byte, and one module more (``E2E``), which
puts the stand-in's sha256 where the pin is and calls the shipped ``main``.

A server's updater is the running release's, so an update first replaces it
with the target's and hands its three locks over (HT-R-048 to HT-R-051). Four
tests here start that way (#3842), three of them with two such builds of this
checkout that differ in their version (and one, made to fail, lacks a module).
In one of the three the hand-over is made. In the two others
it is refused before anything is replaced, since the target's updater is not
the one its record names, or is, but fails its self-test; after the latter the
next run, with a whole one, makes the update. In the other tests the updater is
newer than the target, so it has nothing to replace.

The fourth has two releases' code, as a server's update has: the first updater
and the clean-up, which both updaters run, are those of the newest release
before this checkout, the second updater and the host half this checkout's.
Its files come from ``tools/ci/older_release.py``. It tests what the two owe
each other (locks, exit status, order), never the older one's own words. The
stand-ins must know that release's calls too: a change here to a call that it
makes adds the new form beside the old one, until a release has the new one.
That does not do for cosign's calls or its pin's form (``cosign_calls``,
``E2E``), which are this checkout's alone: a change to one needs more here.
The test is left out while all that it runs is as that release has it, since
the third test's run is then the same one.

One update fails, its new web never healthy and no migration made, and goes
back by itself (P-7, #3214): the host half runs once more, as a rollback. Its
12 looks at the web are 5 s apart, which would take a run's whole limit, so in
that test those waits are short. So they are in one more, which goes back though
the backup it makes for that cannot be copied off-site (#4116).

Not covered, though a server's update has it or may come to it:

- **A running release older than the newest one**, which a server that passed
  releases over has, and a real older image: its files here are its tag's.
- **What an older release leaves on a server**: its record, ``state.json`` and
  the policy are written here in this checkout's form. Of its clean-up only
  status 0 is seen, not what the new updater makes of another.
- **Any failure after the new file is in place**, with the first updater put
  back. The self-test comes before that (HT-R-049), so both refused runs here
  have nothing to put back. On a simulated host,
  ``tests/hosttools/test_selfupdate.py``, ``test_engine.py`` and
  ``test_handoff_recovery.py`` beside it have those.
- **The timer's run**: every run here is ``--now``. ``test_engine.py`` has the
  old unit's limits after a hand-over (HT-R-048), on that simulated host; that
  the new updater reads ``--timer`` back from the hand-off record has no test.
- **A target that pins another cosign**: both updaters here pin the same one.
  ``tests/hosttools/test_cosign.py`` has a pin's download and its check.
"""

# PS-R-018: this file may run only in a test container; outside one,
# tests/conftest.py leaves it out before import and this refuses the import.
# ruff: noqa: E402
import os
import sys

if sys.platform != "linux" or os.environ.get("PARISHKIT_CONTAINER_TESTS") != "1":
    raise RuntimeError(
        f"{__name__} runs only on Linux with PARISHKIT_CONTAINER_TESTS=1 "
        "(a test container or CI; PS-R-018, tests/conftest.py)"
    )

import contextlib
import dataclasses
import fcntl
import hashlib
import importlib
import io
import json
import re
import select
import shlex
import shutil
import signal
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import pytest

from parishkit.hosttools import build, cosign, layout, locks, releases, selfupdate
from parishkit.stewardship.host import change, docker, paths, release, tools

# It replaces programs in /usr/bin and ends a process, so it runs only
# isolated (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

# Both scripts' stand-in Dockers. By their files' names, not plain imports:
# CI's path rules follow those, and these two's lead to every operator tool, a
# change to any of which would then run this file's job
# (quality_paths.compose_inputs). What is used from here is named instead.
host_half, prune = (
    importlib.import_module(f".{Path(name).stem}", __package__)
    for name in ("test_upgrade_script.py", "test_prune_images_script.py")
)

# Set by the script that makes the container for this file alone: the ordinary
# shards collect the file too, on the runner itself and not as root.
GATE = "PARISHKIT_RUN_WHOLE_UPDATE_TEST"
# In that script's image alone, so no variable set elsewhere can stand for it.
MARKER = Path("/etc/parishkit-whole-update-test")
SOURCE = Path(build.__file__).resolve().parents[2]
CHECKOUT = Path(__file__).resolve().parents[2]
# The source of the newest release before this checkout, by the same script.
OLDER = Path("/older-release")
# The files the updater takes out of a release's image.
HOST_FILES = [
    CHECKOUT / "tools/stewardship-upgrade-host.sh",
    CHECKOUT / "tools/stewardship-prune-images.sh",
    CHECKOUT / "tools/stewardship-ops/predeploy.sql",
]
SHIPPED = tools.TOOLS["parishkit-stewardship-update"]
E2E_NAME = f"{tools.HOST}.e2e"
# The build code lets no published tool have a module of this name.
E2E = '''"""A stand-in cosign's pin; only test_whole_update.py builds this in."""

from . import release, update


def main(version):
    """The shipped updater's ``main``, with that pin."""
    pin = ("stand-in", "@SHA256@")
    release.COSIGN_PINS = {"x86_64": pin, "aarch64": pin}
    return update.main(version)
'''
TEST_BUILD = dataclasses.replace(
    SHIPPED,
    modules=(*SHIPPED.modules, E2E_NAME),
    entry=E2E_NAME,
    published=False,
)
# What a broken release's updater lacks: a module that others import, left out
# of the tool's list. Such a zipapp builds, but cannot start.
LEFT_OUT = "parishkit.hosttools.hooks"
RUNNING, TARGET = "1.60.0", "1.61.0"
# Newer than the release it installs, so it does not update itself first; the
# fixture ``older_updater`` has the two that do.
UPDATER_VERSION = "1.62.0"
# Eleven releases' images: the running one the oldest, the target not here yet.
IMAGES = [
    prune.image(10, "2026-09-01T03:00:00Z", repo=release.REPOSITORY),
    *(
        prune.image(n, f"2026-10-{10 + n}T03:00:00Z", repo=release.REPOSITORY)
        for n in range(1, 10)
    ),
]
NEW_IMAGE = prune.image(11, "2026-12-01T03:00:00Z", repo=release.REPOSITORY)
# After the clean-up, which keeps the running release and the two newest
# others, and the pull of the target.
PULLED = prune.ids([IMAGES[0], *IMAGES[-2:], NEW_IMAGE])
OWN, NEXT = (each["digests"][0] for each in (IMAGES[0], NEW_IMAGE))

SITE = Path("/srv/parishkit-whole-update")
ROOT = SITE / "root"
STATE = SITE / "state"
# The host files in each release's image, which the updater copies out.
IN_IMAGE = {OWN: SITE / "running-image", NEXT: SITE / "image"}
INSTALLED = Path("/usr/local/sbin") / SHIPPED.name
PREVIOUS = Path(selfupdate.previous_of(INSTALLED))
STATE_DIR, LIB_DIR, WORK_DIR, COSIGN = (
    Path(each)
    for each in (paths.STATE_DIR, paths.LIB_DIR, paths.WORK_DIR, paths.COSIGN)
)
CONFIG_DIR = Path("/etc") / STATE_DIR.name
LOCKS = [
    Path(each)
    for each in (layout.SERVER_LOCK, paths.INTENT_LOCK, paths.DEPLOYMENT_LOCK)
]
CLEAN_UP = str(WORK_DIR / f"{docker.RUNNING}-{docker.PRUNE}")
# The most a run may take, a wait for one step of it, and its end once it is
# sent TERM (or its locks' once it has ended), in seconds: a run that hangs
# fails, with its logs, within the script's own limit.
RUN_LIMIT, STEP_LIMIT, END_LIMIT = 60, 30, 15

# /usr/bin/docker: the host half has the file it reports in, the clean-up the
# run's ID alone, and the updater's own calls neither. While the file ``hold``
# is there (at most a minute), a removal waits, its process in ``holding``.
DOCKER = f"""
if [ -n "${{PARISHKIT_UPDATE_PROGRESS_FILE-}}" ]; then
    . {SITE}/host-half.env
    exec /usr/bin/bash {SITE}/host-half-docker "$@"
elif [ -n "${{PARISHKIT_UPDATE_RUN_ID-}}" ]; then
    if [ -e {SITE}/hold ] && [[ "$*" == "image rm "* ]]; then
        echo $$ >{SITE}/holding.new
        mv {SITE}/holding.new {SITE}/holding
        for _ in {{1..600}}; do [ -e {SITE}/hold ] || break; sleep 0.1; done
    fi
    export FAKE_DOCKER_STATE={SITE}/images.json FAKE_DOCKER_CALLS={SITE}/clean-up.log
    exec /usr/bin/python3 -I {SITE}/clean-up-docker "$@"
fi
exec /usr/bin/python3 -I {SITE}/updater-docker "$@"
"""

# The host half's stand-in finds every image by its digest, as Docker would
# once the updater has pulled them (as test_upgrade_host_progress.py has it).
RECORDS = 'echo "$*" >>"$FAKE_LOG"\n'
BY_DIGEST = """
if [[ "$*" == "image inspect --format "*RepoDigests* ]]; then
    echo "${*: -1}"
    exit 0
fi
"""
# Its `case` ends with a call it does not know answered by status 0. Here that
# fails, and is written down, since the host half looks past some failures. The
# report conversion, which that hid, answers as it does with nothing to convert.
KNOWN_ONLY = f"""
    *" admin-recovery upgrade-reports --config "*)
        echo '{{"already_reports": true, "reports_upgrade_applied": false}}' ;;
    *)
        echo "$*" >>{SITE}/unknown.log
        echo "unexpected call: $*" >&2
        exit 99 ;;
esac
exit 0
"""

# What a release's upgrade check says of a changed deployment YAML (#4181), here
# in the stand-ins' words: test_upgrade_check.py has the real command's.
YAML_CHANGED = "ERROR: deployment YAML changed: mail_consumers. Put it back."

# The updater's own calls (``docker.CALLS``), over the files the other two
# stand-ins keep: which services are stopped, the Compose file, the images. The
# calls of an updater that took the run over have a log of their own, named by
# its PID: the updater is the first process above the call that runs the
# installed file, but not as a lock holder.
UPDATER_DOCKER = f"""
import fcntl, hashlib, json, os, re, shutil, sys
from pathlib import Path

here = Path("{SITE}")
stopped = here / "state" / "stopped"
compose = here / "root" / "config" / "services" / "compose.json"
scheduler = here / "scheduler-image"
images = here / "images.json"
in_image = { {image: str(path) for image, path in IN_IMAGE.items()} }
CHECK = "SELECT 'the running release';"
args = sys.argv[1:]


def refuse(why, status=99):
    sys.exit(print(why, file=sys.stderr) or status)


pid, asker = os.getppid(), []
while "{INSTALLED}" not in asker or "{locks.HOLD}" in asker:
    if pid <= 1:
        refuse("no updater is above this call: " + " ".join(args))
    asker = Path(f"/proc/{{pid}}/cmdline").read_text().split("\\0")
    updater = pid
    pid = int(Path(f"/proc/{{pid}}/stat").read_text().rpartition(")")[2].split()[1])
took_over = "{selfupdate.HANDOFF}" in asker
log_name = f"taken-over-{{updater}}.log" if took_over else "updater.log"
with (here / log_name).open("a") as log:
    log.write(" ".join(args) + "\\n")
names = ("web", "caddy", "postgres", "valkey", "worker", "mail-dispatch", "scheduler")
ids = {{hashlib.sha256(name.encode()).hexdigest(): name for name in names}}
down = stopped.read_text().split() if stopped.exists() else []
web_image = json.loads(compose.read_text())["services"]["web"]["image"]
state = json.loads(images.read_text())

match args:
    case ["ps", *given]:
        wanted = [each.rpartition("=")[2] for each in given if ".service=" in each]
        for one, name in ids.items():
            if name in wanted and ("--all" in given or name not in down):
                print(one)
    case ["inspect", "--format", "{{{{.Config.Image}}}}", one]:
        print(scheduler.read_text() if ids[one] == "scheduler" else web_image)
    case ["inspect", "--format", form, one] if one in ids:
        if ".State.Health.Status" in form:
            print("healthy")
        elif "PARISHKIT_DEBUG_LOGGING" in form:
            print("PARISHKIT_DEBUG_LOGGING=0")
        elif "MAIL_TRANSPORT" not in form:  # no fallback is set
            refuse("unexpected question: " + form)
    case ["compose", "ls", *_]:
        print(json.dumps([{{"Name": "stewardship", "ConfigFiles": str(compose)}}]))
    case ["compose", "-f", _, "-f", added, "-p", _, "run", "--name", _, *given]:
        # The live schema (#3591), by the image its service file gives.
        assert "schema-fingerprint" in given
        image = json.loads(Path(added).read_text())["services"]["migration"]["image"]
        version = {{"{OWN}": "{RUNNING}", "{NEXT}": "{TARGET}"}}[image]
        found = dict(format="parishkit-schema-fingerprint", format_version=1)
        found |= dict(product="stewardship", release=version, engine="postgresql")
        found |= dict(engine_version="18.7", objects={{"rules": {{"a": "1" * 64}}}})
        print(json.dumps(found))
    case ["compose", "-f", _, "-p", _, "config", "--services"]:
        print(*names, sep="\\n")
    case ["compose", "-f", _, "-p", _, "stop", "scheduler"]:
        # From here on the site changes, so all three locks must be held.
        for path in {[str(path) for path in LOCKS]}:
            with open(path) as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
            refuse("nobody holds " + path)
        stopped.write_text("\\n".join([*down, "scheduler", ""]))
    case ["compose", "-f", _, "-p", _, "up", *given] if "--no-recreate" not in given:
        assert given[-1] == "scheduler"
        scheduler.write_text(web_image)
        stopped.write_text("".join(f"{{n}}\\n" for n in down if n != "scheduler"))
    case ["compose", "-f", _, "-p", _, "up", *given]:
        # As it is kept: the container it had, once the run was put off.
        assert given[-1] == "scheduler"
        stopped.write_text("".join(f"{{n}}\\n" for n in down if n != "scheduler"))
    case ["rm", "--force", _]:
        pass
    case ["create", *_, image]:  # whose files a copy then takes
        (here / "created").write_text(image)
    case ["cp", source, to]:
        image = Path(in_image[(here / "created").read_text()])
        shutil.copyfile(image / Path(source).name, to)
    case ["run", *given] if "upgrade-check" in given:
        if (here / "yaml-changed").exists():
            refuse("{YAML_CHANGED}", 2)
        print(CHECK)
    case ["exec", "--interactive", *_]:
        asked = sys.stdin.read()
        if asked == CHECK + "\\n":
            print("t")
        elif asked == Path(in_image["{OWN}"], "predeploy.sql").read_text():
            print("predeploy: blocking=0")
        else:
            refuse("unexpected query")
    case ["exec", "--env", *_, sql] if "stewardship_backup_destination_v1" in sql:
        print("t")
    case ["exec", one, "pk-stewardship", "database-sources", *_]:
        assert ids[one] == "scheduler"
    case ["info", "--format", _]:
        print("overlay2", state["root"])
    case ["image", "inspect", "--format", form, wanted]:
        have = [each for image in state["images"] for each in image["digests"]]
        if wanted not in [*have, *state["pinned"]]:
            refuse("Error: No such image: " + wanted, 1)
        print(1000 if "Size" in form else re.sub(r":[\\w.-]+@", "@", wanted))
    case ["pull", "--quiet", wanted] if wanted in state["published"]["digests"]:
        state["images"].append(state["published"])
        images.write_text(json.dumps(state))
    case _:
        refuse("unexpected call: " + " ".join(args))
"""

# /usr/bin/curl: a release's file by its exact address, into ``-o``, or the
# sign-in page; only a 200 is an answer to either caller.
CURL = f"""
import json, shutil, sys

files = json.load(open("{SITE}/published.json"))
url, code = sys.argv[-1], "200"
if url in files:
    shutil.copyfile(files[url], sys.argv[sys.argv.index("-o") + 1])
elif url != "https://stewardship.example.test/admin/login":
    code = "000"
print(code, end="")
sys.exit(0 if code == "200" else 6)
"""

# The stand-in cosign, whose calls are in it, so its sha256 covers them.
STAND_IN_COSIGN = """
import sys

calls = @CALLS@
if sys.argv[1:] not in calls:
    sys.exit("stand-in cosign: not a call of this update: " + " ".join(sys.argv[1:]))
with open("@SITE@/cosign.log", "a") as log:
    log.write(str(calls.index(sys.argv[1:])) + "\\n")
"""


def program(path, interpreter, body, mode=0o755):
    """Write a program of the stand-in server; never through a link there."""
    path.unlink(missing_ok=True)
    path.write_text(f"#!{interpreter}\n{body}")
    path.chmod(mode)


def cosign_calls():
    """The arguments of the five calls of cosign this update makes, as the
    updater builds them: both releases' records, then the target's image."""
    pinned, signer = release.PINNED, release.SIGNED_BY
    files = [paths.WORK_DIR / name for name in (releases.RECORD, releases.BUNDLE)]
    made = [
        cosign.verify_blob_call(pinned, signer, *files, version, 3)
        for version in (RUNNING, TARGET)
    ]
    made += cosign.verify_calls(pinned, signer, NEXT, signer.identity(TARGET), 3)
    return [list(call.argv[1:]) for call in made]


def cosign_starts():
    """The arguments of the one call more that a new updater's self-test
    makes of cosign, to see that it starts (HT-R-049)."""
    return list(cosign.start_call(release.PINNED, None).argv[1:])


def built_updater(tree, sha256, version=UPDATER_VERSION):
    """The zipapp of ``version`` with ``E2E`` in it, whose pin is ``sha256``:
    built by the real build code from ``tree``, a copy of what the shipped one
    is built from."""
    copied = dict(build.entries(SHIPPED, version, SOURCE))
    del copied["__main__.py"]
    runtime = f"{build.PACKAGE.replace('.', '/')}/runtime.py"
    copied[runtime] = (SOURCE / runtime).read_bytes()
    copied[f"{E2E_NAME.replace('.', '/')}.py"] = E2E.replace(
        "@SHA256@", sha256
    ).encode()
    for name, data in copied.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_bytes(data)
    return build.zipapp(TEST_BUILD, version, tree, build.ZIP_EPOCH)


# Run on an older release's source: its own list of modules and its own build
# code make its updater, with ``E2E`` in it as ``built_updater`` has it.
BUILD_OLDER = """
import dataclasses, sys
from pathlib import Path

from parishkit.hosttools import build
from parishkit.stewardship.host import tools

source, name, extra, version, out = sys.argv[1:]
shipped = tools.TOOLS[name]
modules = (*shipped.modules, extra)
made = dataclasses.replace(shipped, modules=modules, entry=extra, published=False)
Path(out).write_bytes(build.zipapp(made, version, Path(source), build.ZIP_EPOCH))
"""


def older_updater_built(tree, sha256, version):
    """The zipapp of ``version`` of the older release's updater, whose pin is
    ``sha256``, built in ``tree``."""
    package = OLDER / "src/parishkit"
    host, shared = "stewardship/host", "hosttools"
    for part in (host, shared):
        shutil.copytree(package / part, tree / "parishkit" / part)
    # Beside those two, a release ships modules that stand at the package's top,
    # and only it knows which: they are all there for its build to take from.
    top = [path.name for path in package.glob("*.py")]
    for name in (*top, "stewardship/__init__.py"):
        shutil.copyfile(package / name, tree / "parishkit" / name)
    pinned = E2E.replace("@SHA256@", sha256)
    (tree / f"{E2E_NAME.replace('.', '/')}.py").write_text(pinned)
    out = tree / "updater"
    named = [str(tree), SHIPPED.name, E2E_NAME, version, str(out)]
    built = subprocess.run(
        [sys.executable, "-c", BUILD_OLDER, *named],
        env=os.environ | {"PYTHONPATH": str(tree)},
        cwd=tree,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=STEP_LIMIT,
    )
    assert built.returncode == 0, built.stderr
    return out.read_bytes()


def contents(zipapp):
    """A zipapp's files, by name."""
    with zipfile.ZipFile(io.BytesIO(zipapp)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.parametrize("version", [RUNNING, TARGET, UPDATER_VERSION])
def test_the_updater_here_is_the_shipped_one_and_one_module(tmp_path, version):
    """And the shipped one has no such module, nor could it be built with it."""
    shipped = build.zipapp(SHIPPED, version, SOURCE, build.ZIP_EPOCH)
    ours = contents(built_updater(tmp_path, "0" * 64, version))
    theirs = contents(shipped)
    extra = f"{E2E_NAME.replace('.', '/')}.py"
    assert extra not in theirs and b"e2e" not in theirs["__main__.py"]
    with pytest.raises(ValueError, match="published tool may not carry"):
        build.check(dataclasses.replace(TEST_BUILD, published=True), version)
    assert set(ours) - set(theirs) == {extra} and set(theirs) <= set(ours)
    differs = {name for name in theirs if ours[name] != theirs[name]}
    assert differs == {"__main__.py"}
    # That one only in what the build stamps in: the modules and the entry.
    stamp = f"# Stamped in by {build.PACKAGE}.build.".encode()
    mine, its = (each["__main__.py"].partition(stamp) for each in (ours, theirs))
    assert mine[:2] == its[:2] and stamp in mine[1]


def publish(updaters=None):
    """What curl finds: GitHub's list, and the two releases' records, each
    naming the updater in its image if ``updaters`` has its sha256, by
    version."""
    listed = [
        {
            "tag_name": f"{release.TAG}{version}",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-01T12:00:00Z",
        }
        for version in (TARGET, RUNNING)
    ]
    files = {releases.list_url(1): listed}
    pins = {f"{name}_image": image for name, image in host_half.PINS.items()}
    for version, image in ((RUNNING, OWN), (TARGET, NEXT)):
        record = {"product": "stewardship", "version": version}
        record |= {"stewardship_image": image, **pins}
        record["upgrade"] = {
            "min_from_version": "1.0.0",
            "manual_prerequisites": [],
            "schema_change": version == TARGET,
        }
        tag = f"{release.TAG}{version}"
        if sha256 := (updaters or {}).get(version):
            named = {"path": str(paths.IMAGE_UPDATER), "sha256": sha256}
            named |= {"release": tag, "handoffs": list(selfupdate.HANDOFFS)}
            record["updater"] = named
        files[releases.asset_url(tag, releases.RECORD)] = record
        files[releases.asset_url(tag, releases.BUNDLE)] = {}
    where = {}
    for number, (url, content) in enumerate(files.items()):
        where[url] = str(SITE / f"published-{number}")
        Path(where[url]).write_text(json.dumps(content))
    (SITE / "published.json").write_text(json.dumps(where))


def stand_ins():
    """Put the stand-in programs where the updater and the scripts look."""
    program(Path(paths.DOCKER), "/usr/bin/bash", DOCKER)
    program(Path(paths.CURL), "/usr/bin/python3 -IS", CURL)
    reload = f'echo "$*" >>{SITE}/systemctl.log\n[ "$*" = daemon-reload ]\n'
    program(Path(paths.SYSTEMCTL), "/usr/bin/bash", reload)
    calls = STAND_IN_COSIGN.replace("@CALLS@", repr([*cosign_calls(), cosign_starts()]))
    program(COSIGN, "/usr/bin/python3 -IS", calls.replace("@SITE@", str(SITE)))
    (SITE / "updater-docker").write_text(UPDATER_DOCKER)
    (SITE / "clean-up-docker").write_text(prune.FAKE_DOCKER)
    half, last = host_half.FAKE_DOCKER, "\nesac\nexit 0\n"
    assert half.count(RECORDS) == half.count(last) == 1 and half.endswith(last)
    half = half.replace(RECORDS, RECORDS + BY_DIGEST).replace(last, KNOWN_ONLY)
    (SITE / "host-half-docker").write_text(half)
    services = ROOT / "config" / "services"
    settings = {
        "FAKE_LOG": SITE / "docker.log",
        "FAKE_STATE": STATE,
        "FAKE_NOOP": "f",  # the target's upgrade check: there is a migration
        "FAKE_PROJECT": "stewardship",
        "FAKE_COMPOSE": services / "compose.json",
        "FAKE_CADDYFILE": services / "Caddyfile",
        # An image with the uploader, since the updater wants its cron line.
        "FAKE_HELP": "usage: pk-stewardship {config-check,retarget-image,smoke,upload}",
        # The real `timeout` starts every call; only the stand-in one says so.
        "FAKE_UNDER_TIMEOUT": "1",
        **{f"PIN_{name.upper()}": pin for name, pin in host_half.PINS.items()},
    }
    (SITE / "host-half.env").write_text(
        "".join(f"export {k}={shlex.quote(str(v))}\n" for k, v in settings.items())
    )


def put_host_file(file, image):
    """Copy a host file into ``image``, with a last line that names the image,
    since the two images' files may otherwise be the same."""
    comment = "--" if file.suffix == ".sql" else "#"
    named = f"{file.read_text()}\n{comment} Out of {image}\n"
    (IN_IMAGE[image] / file.name).write_text(named)


def refusal():
    """Why this machine is not the test's to write over, or None."""
    if not MARKER.is_file() or not Path("/.dockerenv").exists():
        return f"this is not the container of its own script ({MARKER} says so)"
    if os.geteuid() != 0:
        return "the updater runs only as root"
    if Path("/run/docker.sock").exists():
        return "a real Docker can be reached"
    return None


@pytest.fixture
def server(tmp_path):
    """A server that runs 1.60.0, with the updater in place and 1.61.0
    published. It writes over the machine's own programs and files, so it
    asks first whether the machine is this test's to use."""
    if os.environ.get(GATE) != "1":
        pytest.skip(f"it runs in a container of its own ({GATE}=1, set by its script)")
    if why := refusal():
        pytest.fail(f"nothing was touched: {why}")
    for old in (SITE, STATE_DIR, CONFIG_DIR, LIB_DIR, WORK_DIR):
        shutil.rmtree(old, ignore_errors=True)
    Path(paths.UPDATE_LOG).unlink(missing_ok=True)
    for log in Path("/var/log").glob("stewardship-*.log"):  # the run before's
        log.unlink()
    for file in INSTALLED.parent.glob(f"*{INSTALLED.name}*"):
        file.unlink()
    for made in (
        SITE,
        CONFIG_DIR / "policy",
        LIB_DIR,
        SITE / "docker",
        *IN_IMAGE.values(),
    ):
        made.mkdir(parents=True)
    for there in ("/etc/cron.d", "/etc/systemd/system", str(INSTALLED.parent)):
        Path(there).mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(mode=0o700)
    host_half.lay_out(SITE, False, OWN, NEXT, "normal", None, None, None, None)
    (SITE / "deployment.yaml").write_text("deployment:\n  profile: production\n")
    backup = ROOT / "backups" / "20261219T031500Z"
    backup.mkdir()
    for name in ("database.dump", "manifest.json"):
        (backup / name).write_text("{}\n")
    assert tuple(file.name for file in HOST_FILES) == docker.HOST_FILES
    for file in HOST_FILES:
        for image in IN_IMAGE:
            put_host_file(file, image)
    (SITE / "scheduler-image").write_text(OWN)
    holds = {
        "root": str(SITE / "docker"),
        "images": IMAGES,
        "containers": [{"id": "c0" * 32, "image": IMAGES[0]["id"]}],
        "pinned": list(host_half.PINS.values()),
        "published": NEW_IMAGE,
    }
    (SITE / "images.json").write_text(json.dumps(holds))
    uploader = f"docker compose -f {ROOT}/config/services/compose.json -p stewardship"
    Path("/etc/cron.d/parishkit-stewardship").write_text(
        f"5 * * * * root {uploader} run --rm -T backup-uploader upload\n"
    )
    state = {"release": f"{release.TAG}{RUNNING}", "version": RUNNING}
    state |= {"stewardship_image": OWN, "project": "stewardship", "root": str(ROOT)}
    state |= {"yaml": str(SITE / "deployment.yaml"), "install_id": host_half.UUID}
    (STATE_DIR / "state.json").write_text(json.dumps(state) + "\n")
    (STATE_DIR / "state.json").chmod(0o600)
    # A policy by which nothing may be installed: --now passes it over.
    window = {"start": "03:00", "end": "05:00", "time_zone": "UTC"}
    policy = {"format": 1, "check": True, "install": False, "cadence": "daily"}
    policy |= {"deferral_days": 7, "campaign_hold": False, "window": window}
    (CONFIG_DIR / "policy" / "update-policy.json").write_text(json.dumps(policy))
    publish()
    stand_ins()
    sha256 = hashlib.sha256(COSIGN.read_bytes()).hexdigest()
    INSTALLED.write_bytes(built_updater(tmp_path / "source", sha256))
    INSTALLED.chmod(0o755)


@pytest.fixture
def older_updater(server, tmp_path):
    """The same server, but as an ordinary update finds one: its updater is
    the running release's, named in ``state.json``, the target's is in the
    target's image, and each release's record names its own. Both files' bytes,
    the installed one's first."""
    sha256 = sha256_of(COSIGN.read_bytes())
    ours, theirs = (
        built_updater(tmp_path / "source", sha256, version)
        for version in (RUNNING, TARGET)
    )
    put_updaters(ours, theirs)
    return ours, theirs


@pytest.fixture
def older_release(older_updater, tmp_path):
    """The same server, but what it runs is the older release's: the installed
    updater and the host files in its image. That release goes by 1.60.0
    here, whatever its version. Both updaters' bytes, as ``older_updater``."""
    _, theirs = older_updater
    for file in HOST_FILES:
        # By its name, which an updater asks for, wherever that release has it.
        its = list((OLDER / "tools").rglob(file.name))
        assert its, f"no {file.name} in the older release: no update from it can work"
        put_host_file(*its, OWN)
    sha256 = sha256_of(COSIGN.read_bytes())
    ours = older_updater_built(tmp_path / "older", sha256, RUNNING)
    put_updaters(ours, theirs)
    return ours, theirs


def put_updaters(ours, theirs):
    """Install ``ours`` as the running release's updater and put ``theirs`` in
    the target's image, with all that names them."""
    INSTALLED.write_bytes(ours)
    (SITE / "image" / paths.IMAGE_UPDATER.name).write_bytes(theirs)
    publish({RUNNING: sha256_of(ours), TARGET: sha256_of(theirs)})
    state = state_json() | {"updater": identity(RUNNING, ours)}
    (STATE_DIR / "state.json").write_text(json.dumps(state) + "\n")


@contextlib.contextmanager
def update():
    """``parishkit-stewardship-update --now``, begun; ended by its own
    process, which this test started, if it is still there afterwards. One
    that outlives that is named and left alone (PS-R-017); the container ends
    with the tests."""
    with (SITE / "terminal.log").open("w") as terminal:
        process = subprocess.Popen(
            [str(INSTALLED), "--now"],
            stdin=subprocess.DEVNULL,
            stdout=terminal,
            stderr=subprocess.STDOUT,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"},
            cwd="/",
        )
    try:
        yield process
    finally:
        (SITE / "hold").unlink(missing_ok=True)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(END_LIMIT)
            except subprocess.TimeoutExpired:  # not over the test's own failure
                print(
                    f"TIMEOUT: the updater, PID {process.pid}, still runs "
                    f"{END_LIMIT} s after TERM (limit {END_LIMIT} s); left alone"
                )


def said():
    """All a run wrote, to the terminal and its scripts' logs, and the last
    calls of each stand-in."""
    logs = sorted(Path("/var/log").glob("stewardship-*.log"))
    parts = [f"== {log}\n{log.read_text()}" for log in logs]
    for log in sorted(SITE.glob("*.log")):
        lines = log.read_text().splitlines()
        last = lines if log.name == "terminal.log" else lines[-15:]
        parts.append("\n".join([f"== {log}: {len(lines)} lines", *last]))
    return "\n".join(parts)


def ended(process):
    """The updater's exit status; past ``RUN_LIMIT``, a failure that says how
    far it came."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        return process.wait(RUN_LIMIT)
    pytest.fail(
        f"TIMEOUT: the update still runs after {RUN_LIMIT} s "
        f"(limit {RUN_LIMIT} s)\n{said()}"
    )


def in_order(log, *milestones):
    """Fail unless each of ``milestones`` is in a line of ``log``, after the
    line of the one before: what must have happened, not all that did."""
    lines = iter(log.read_text().splitlines())
    for each in milestones:
        found = any(each in line for line in lines)
        assert found, f"{log}: no {each!r} after those before it\n{said()}"


def state_json():
    """What the updater says runs."""
    return json.loads((STATE_DIR / "state.json").read_text())


def status_json():
    """The status file, which Home and the alerts read."""
    return json.loads(Path(paths.FILES.status).read_text())


def sha256_of(data):
    """The sha256 of ``data``, as the records write it."""
    return hashlib.sha256(data).hexdigest()


def identity(version, updater):
    """How ``state.json`` and the status file name an updater, by its bytes."""
    return {"release": f"{release.TAG}{version}", "sha256": sha256_of(updater)}


def images_left():
    """The IDs of the images Docker still has."""
    return prune.ids(json.loads((SITE / "images.json").read_text())["images"])


def free(path):
    """Whether nobody holds the lock ``path``."""
    with path.open("r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def left_behind():
    """What a run must take away with it, and has not: its working directory
    and records, a file half written, a process (with its command, which
    nobody can look up later), a lock."""
    found = [WORK_DIR, STATE_DIR / "changing", STATE_DIR / "handoff"]
    found = [path for path in found if path.exists()]
    for directory in (STATE_DIR, LIB_DIR, INSTALLED.parent):
        found += directory.glob(".*.tmp")
    for command in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            text = command.read_bytes().decode(errors="replace")
            if str(INSTALLED) in text:
                found.append(f"{command.parent}: {text.replace(chr(0), ' ')}")
    return found + [path for path in LOCKS if not free(path)]


# The updater's own calls before the pull, and from it to the end: its checks
# before and behind its barrier.
CHECKS = (
    "exec --interactive ",  # busy, by predeploy.sql
    "stewardship_backup_destination_v1",  # preflight
    " upgrade-check ",
    "exec --interactive ",  # that check's query
    "info --format {{.Driver}}",  # the disk
)
CHANGE = (
    "exec --interactive ",  # busy again
    " stop scheduler",
    "exec --interactive ",  # and behind the barrier
    " up --detach ",
    " database-sources ",
)


def the_policy_is_the_sites():
    """The host half gave the policy's directory, made by hand as root's, to
    the account web runs as, closed its parent to every account but root,
    and left root's file in it alone (#3214)."""
    place = CONFIG_DIR / "policy"
    file = place / "update-policy.json"
    looks = [each.stat() for each in (CONFIG_DIR, place, file)]
    found = [(each.st_uid, each.st_gid, each.st_mode & 0o7777) for each in looks]
    expected = [(0, 0, 0o700), (10001, 10001, 0o755), (0, 0, 0o644)]
    assert found == expected, said()
    assert json.loads(file.read_text())["deferral_days"] == 7


def the_target_runs(images=PULLED):
    """Fail unless the update was made whole, by the host half's own calls
    and phases, with ``images`` left, and nothing of the run is left."""
    unknown = SITE / "unknown.log"
    assert not unknown.exists(), f"calls no stand-in knows:\n{unknown.read_text()}"
    state = state_json()
    assert state["release"] == f"{release.TAG}{TARGET}", said()
    assert (state["version"], state["stewardship_image"]) == (TARGET, NEXT)
    in_order(
        SITE / "docker.log",
        " upgrade-check ",
        " stop worker mail-dispatch",
        " --rm -T backup-worker",
        " stop web",
        " retarget-image ",
        " --rm -T migration",
        " database-grants ",
        " upgrade-reports ",
        " 900 web",
        " 900 worker mail-dispatch",
    )
    phases = ("prepare", "background", "stopped", "offline", "online")
    progress = STATE_DIR / "change-progress"
    in_order(progress, *(f"phase={phase}" for phase in phases), "outcome=done")
    assert progress.read_text().endswith("\noutcome=done\n"), said()
    assert images_left() == images, said()
    the_policy_is_the_sites()
    # Everything runs again, the scheduler in a container of the new release.
    assert (STATE / "stopped").read_text().split() == [], said()
    assert (SITE / "scheduler-image").read_text() == NEXT, said()
    assert left_behind() == [], said()
    # The schema was read by each release's image, and only the release's
    # own fingerprint, which none is published here, was not there (#3591).
    for version in (RUNNING, TARGET):
        why = "s fingerprint: not compared: Could not download schema"
        whole = (SITE / "terminal.log").read_text()
        assert f"{release.TAG}{version}'{why}" in whole, said()


def test_an_update_ends_with_the_new_release_running(server):
    """From GitHub's list to the new scheduler; nothing of the run is left."""
    with update() as process:
        assert ended(process) == 0, said()
    the_target_runs()
    # No step of the updater's own was passed over.
    in_order(SITE / "updater.log", *CHECKS, f"pull --quiet {NEXT}", *CHANGE)
    asked = (SITE / "cosign.log").read_text().split()
    assert set(asked) == {str(n) for n in range(len(cosign_calls()))}
    assert not PREVIOUS.exists()


@pytest.fixture
def short_waits(server):
    """The scripts' waits of 5 s last a twentieth of a second; every other
    ``sleep`` is the real program's, which is put back afterwards."""
    sleep, real = Path("/usr/bin/sleep"), SITE / "real-sleep"
    shutil.copy2(sleep, real)
    body = f'[ "$*" != 5 ] || set -- 0.05\nexec {real} "$@"\n'
    try:
        program(sleep, "/usr/bin/bash", body)
        yield
    finally:
        # Never written over in place: a running copy would refuse that.
        sleep.unlink(missing_ok=True)
        shutil.copy2(real, sleep)


def the_update_goes_back(**switches):
    """Run one update that goes back by itself (P-7), and fail unless it does:
    the new web is never healthy, and no migration was to be made. The
    updater has the same host half put the release before back, starts that
    one's scheduler, marks the new release failed and holds nothing. The host
    half's stand-in has ``switches`` too, from the retarget to the new release
    until the one back, so for the going back's backup, not the change's."""
    compose = ROOT / "config" / "services" / "compose.json"
    late = {"FAKE_WEB_FAIL": "1", **switches}
    late = " ".join(f"{name}={shlex.quote(value)}" for name, value in late.items())
    with (SITE / "host-half.env").open("a") as env:
        env.write("export FAKE_NOOP=t\n")
        env.write(f"! grep -qF {NEXT} {compose} || export {late}\n")
    with update() as process:
        assert ended(process) == 2, said()
    unknown = SITE / "unknown.log"
    assert not unknown.exists(), f"calls no stand-in knows:\n{unknown.read_text()}"
    old, new = (f"{release.TAG}{version}" for version in (RUNNING, TARGET))
    # Down for the new release, then back up with the old one; no migration.
    in_order(
        SITE / "docker.log",
        " stop web",
        " retarget-image ",
        " 900 web",
        " stop web",
        " upgrade-check ",
        " --rm -T backup-worker",
        " retarget-image ",
        " 900 web",
        " 900 worker mail-dispatch",
    )
    assert " --rm -T migration" not in (SITE / "docker.log").read_text(), said()
    made, back = (STATE_DIR / f"{name}-progress" for name in ("change", "back"))
    assert made.read_text().endswith("phase=offline\noutcome=failed\n"), said()
    assert back.read_text().endswith("\noutcome=done\n"), said()
    assert list(Path("/var/log").glob("stewardship-rollback-*.log")), said()
    # The old release runs whole, its scheduler too, and nothing is held.
    web = json.loads(compose.read_text())["services"]["web"]["image"]
    assert (web, (SITE / "scheduler-image").read_text()) == (OWN, OWN), said()
    assert (STATE / "stopped").read_text().split() == [], said()
    assert left_behind() == [], said()
    state, status = state_json(), status_json()
    assert (state["release"], state["stewardship_image"]) == (old, OWN), said()
    marked = (state["failed"]["release"], state["failed"]["outcome"])
    assert marked == (new, "rolled back"), said()
    assert (status["running"], status["held_for_person"]) == (old, False), said()
    said_of_it = ("goes back to", f"runs {old} again", "Rolled back", "Nothing needs")
    in_order(SITE / "terminal.log", *said_of_it)


def copy_missing_in():
    """Which of a going back's records say that its backup has no off-site
    copy (#4116): its progress, the update log, the terminal, the host half's
    transcript and the backup log."""
    (transcript,) = Path("/var/log").glob("stewardship-rollback-*.log")
    events = map(json.loads, Path(paths.UPDATE_LOG).read_text().splitlines())
    notes = [each["message"] for each in events if each["event"] == "note"]
    backups = Path("/var/log/stewardship-backup.log").read_text()
    says = {
        "progress": "\ncopy=missing\n" in (STATE_DIR / "back-progress").read_text(),
        "log": change.NOT_COPIED in notes,
        "terminal": change.NOT_COPIED in (SITE / "terminal.log").read_text(),
        "transcript": host_half.ONLY_HERE in transcript.read_text(),
        "backups": host_half.ONLY_HERE in backups,
    }
    return [name for name, said_so in says.items() if said_so]


def test_an_update_that_fails_before_it_began_goes_back_by_itself(short_waits):
    """``the_update_goes_back``, its backup copied off-site as ever."""
    the_update_goes_back()
    assert copy_missing_in() == [], said()


def test_an_update_goes_back_without_its_off_site_copy(short_waits):
    """#4116: the same, but the link fails after the change's own copy, so the
    uploader cannot copy the backup made for going back. That backup is whole
    on the server, and each record says that it is not off-site.

    The status file says nothing of it, by design (host-tooling spec,
    "Without the copy"): it stays until a newer release runs."""
    host_half.with_a_backup_set(ROOT)
    settings = {
        # The Compose file has the uploader, also once it is rendered anew.
        "FAKE_RENDER_LAYOUT": "split",
        "FAKE_COMPOSE_SPLIT": (ROOT / "config/services/compose.json").read_text(),
        "FAKE_BACKUP_DIGEST": sha256_of(host_half.SET_MANIFEST),
    }
    with (SITE / "host-half.env").open("a") as env:
        env.writelines(f"export {k}={shlex.quote(v)}\n" for k, v in settings.items())
    the_update_goes_back(FAKE_UPLOAD=host_half.FAILED_COPY)
    # The uploader ran for either backup; its first copy was made.
    upload = " -T backup-uploader upload "
    in_order(SITE / "docker.log", upload, " stop web", " -T backup-worker", upload)
    assert "copy=" not in (STATE_DIR / "change-progress").read_text(), said()
    answers = Path("/var/log/stewardship-backup.log").read_text().splitlines()
    answers = [line.partition(" uploader: ")[2] for line in answers]
    first, second = [json.loads(answer) for answer in answers if answer]
    assert first["required_copy"] == "uploaded", said()
    assert second == json.loads(host_half.FAILED_COPY), said()
    everywhere = ["progress", "log", "terminal", "transcript", "backups"]
    assert copy_missing_in() == everywhere, said()


@pytest.mark.parametrize("whose", ["running", "target"])
def test_a_changed_deployment_yaml_never_takes_the_site_down(server, whose):
    """#4181. The running release's check refuses it before anything stops. One
    too old to compare lets the target's do it in the host half, before web stops:
    the scheduler, stopped by then, runs again in the container it had.

    The refusal is the stand-in's own text, so this proves what the updater and
    the host half do with any refusal of that check, not that a changed YAML is
    one: test_runtime_retarget.py proves the rule, test_upgrade_check.py the
    command, and host/test_before.py what the log keeps of it."""
    if whose == "running":
        (SITE / "yaml-changed").touch()
    else:
        with (SITE / "host-half.env").open("a") as env:
            env.write(f"export FAKE_RENDER_FAIL={shlex.quote(YAML_CHANGED)}\n")
    with update() as process:
        assert ended(process) == 1, said()
    assert YAML_CHANGED in said()
    calls = (SITE / "docker.log").read_text()
    assert " stop " not in calls and " retarget-image " not in calls, said()
    outcome, progress = "refused", STATE_DIR / "change-progress"
    if whose == "running":
        assert calls == "" and not (STATE / "stopped").exists(), said()
        assert not progress.exists(), said()
    else:
        outcome = "abandoned"
        assert progress.read_text() == (
            "contract=1\nphase=prepare\noutcome=abandoned\n"
        ), said()
        assert (STATE / "stopped").read_text().split() == [], said()
    # The old release runs, whole, and nothing is held for a person.
    assert (SITE / "scheduler-image").read_text() == OWN, said()
    status, old = status_json(), f"{release.TAG}{RUNNING}"
    assert (status["running"], status["held_for_person"]) == (old, False), said()
    assert status["last_check"]["result"] == outcome, said()
    assert state_json()["release"] == old and "failed" not in state_json(), said()
    assert left_behind() == [], said()


def reach_the_clean_up(process):
    """Wait until a removal of the clean-up is held (the file ``hold``)."""
    deadline = time.monotonic() + STEP_LIMIT
    while not (SITE / "holding").exists():
        assert process.poll() is None and time.monotonic() < deadline, said()
        time.sleep(0.05)


def wait_for_the_locks():
    """Three tools more, each waiting for one of the locks, which the run
    holds. The kernel wakes who waits for a lock the moment it is let go, so
    one dropped at the exec goes to its waiter long before the new updater has
    started; a look now and then could miss that. Return them, and by lock what
    each found once it had it: the release recorded, whether a change was under
    way, and the updater's release in the status file, a run's last write; or
    the error that stopped it.

    What this cannot see: a lock let go before the clean-up, when nobody waits
    yet, and one let go and taken again within microseconds, since a waiter is
    woken to try again and is not handed the lock.

    A wait in the kernel has no limit of its own (PS-R-012). What bounds it:
    ``all_got_theirs`` waits only so long, the threads are daemons, so the
    tests end without them, and the container ends with the tests."""
    found = {}

    def wait(path):
        try:
            with path.open("r+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                changing = (STATE_DIR / "changing").exists()
                updater = status_json()["updater"]["release"]
                found[path] = (state_json()["release"], changing, updater)
        except Exception as error:  # shown by the test, which compares these
            found[path] = error

    waiting = {
        path: threading.Thread(target=wait, args=[path], daemon=True) for path in LOCKS
    }
    for each in waiting.values():
        each.start()
    # All of them wait in the kernel before the run goes on.
    began, queued = time.monotonic(), f" {os.getpid()} "
    while sum(
        "-> FLOCK" in line and queued in line
        for line in Path("/proc/locks").read_text().splitlines()
    ) < len(LOCKS):
        assert not found, f"let go during the clean-up: {found}\n{said()}"
        waited = time.monotonic() - began
        assert waited < STEP_LIMIT, (
            f"TIMEOUT: not all of {len(LOCKS)} waiters wait for their lock after "
            f"{waited:.0f} s (limit {STEP_LIMIT} s)\n{said()}"
        )
        time.sleep(0.05)
    return waiting, found


def all_got_theirs(waiting):
    """Wait until each of ``wait_for_the_locks``'s threads has had its lock,
    ``END_LIMIT`` for all of them together, once the update has ended; past
    that, a failure that names the locks still held (PS-R-014)."""
    began = time.monotonic()
    for each in waiting.values():
        each.join(max(0, began + END_LIMIT - time.monotonic()))
    if held := [str(path) for path, each in waiting.items() if each.is_alive()]:
        pytest.fail(
            f"TIMEOUT: {', '.join(held)} still held "
            f"{time.monotonic() - began:.0f} s after the update ended (limit "
            f"{END_LIMIT} s); left behind: {left_behind()}\n{said()}"
        )


def an_update_handed_over(ours, theirs):
    """Run one update whose installed updater, ``ours``, puts the target's,
    ``theirs``, in its own place and hands the run over; the new one makes the
    update, in the same process and under the same three locks, which nobody
    else gets from the clean-up to the end (HT-R-048 to HT-R-051). Return
    the logs of the calls that each made."""
    (SITE / "hold").touch()
    with update() as process:
        reach_the_clean_up(process)
        waiting, found = wait_for_the_locks()
        (SITE / "hold").unlink()
        assert ended(process) == 0, said()
        all_got_theirs(waiting)
    # Nobody else got a lock before the update was over, recorded and reported.
    new = f"{release.TAG}{TARGET}"
    assert found == dict.fromkeys(LOCKS, (new, False, new)), f"{found}\n{said()}"
    # The files on the server, and what is recorded of them.
    assert INSTALLED.read_bytes() == theirs and PREVIOUS.read_bytes() == ours
    assert selfupdate.stamped(INSTALLED.read_bytes()) == TARGET
    named = identity(TARGET, theirs)
    assert (state_json()["updater"], status_json()["updater"]) == (named, named)
    return SITE / "updater.log", SITE / f"taken-over-{process.pid}.log"


def test_an_update_replaces_the_updater_first_and_keeps_its_locks(older_updater):
    """``an_update_handed_over``, and which of the two did what."""
    first, second = an_update_handed_over(*older_updater)
    the_target_runs()
    old, new = (f"{release.TAG}{version}" for version in (RUNNING, TARGET))
    # The first updater chose, cleaned up and pulled, and took out the new
    # one; what it leaves to that one it did not do (HT-R-048, "The order").
    copied = f"cp {docker.ONE_OFF}:{paths.IMAGE_UPDATER}"
    in_order(first, CHECKS[0], CHECKS[-1], f"pull --quiet {NEXT}", copied)
    calls = first.read_text()
    assert not [each for each in (*CHECKS[1:3], " stop ", " up ") if each in calls]
    # The new one, in the same process, did all of it but the pull.
    in_order(second, *CHECKS, *CHANGE)
    assert "pull --quiet " not in second.read_text(), said()
    handed, took = "Handing the run over to updater", "Took over the run from updater"
    # Its own clean-up too, beside the locks it was handed.
    over = (f"{handed} {new}", f"{took} {old}", "prune begins.")
    in_order(SITE / "terminal.log", "prune begins.", *over)
    # The first verified all of it, the new one was tried once, then it
    # verified all of it again.
    whole = [str(n) for n in range(len(cosign_calls()))]
    asked = (SITE / "cosign.log").read_text().split()
    assert asked == [*whole, str(len(whole)), *whole], said()


def test_an_update_from_an_older_release_ends_with_this_one(older_release):
    """The same with two releases' code: the older one's updater starts the
    update and runs its own clean-up; this checkout's takes over, runs that
    clean-up again under the locks it was handed, then its own host half."""
    first, second = an_update_handed_over(*older_release)
    # The older clean-up removed something, and nothing that is needed; how
    # many more it keeps is its own affair.
    left = images_left()
    assert {IMAGES[0]["id"], NEW_IMAGE["id"]} <= set(left), said()
    assert len(left) < len(IMAGES) + 1, said()
    the_target_runs(left)
    # Each updater took its host files out of the right image: a container is
    # made from that one, then they are copied.
    own = [f"{docker.ONE_OFF} {OWN}", *(f"/running-{n}" for n in docker.HOST_FILES)]
    new = [f"{docker.ONE_OFF} {NEXT}", *(f"/target-{n}" for n in docker.HOST_FILES)]
    in_order(first, *own)
    in_order(second, *own, *new)
    # It ran twice, and its calls were in two process groups in all, one a run:
    # none had a group of its own (#3828).
    groups = (SITE / "clean-up.log.groups").read_text().split()
    assert len(set(groups)) == 2, f"{groups}\n{said()}"
    # The older updater stopped and started nothing; this one did.
    calls = first.read_text()
    assert not [each for each in (" stop ", " up ") if each in calls], said()
    in_order(second, *CHANGE)


def the_hand_over_was_refused(ours, recorded, why):
    """Fail unless the run was refused where the hand-over starts, behind the
    clean-up and the pull, for ``why``, and reported; and the server is as it
    was: the updater, whose bytes are ``ours``, ``state.json``, whose are
    ``recorded``, and the site."""
    assert images_left() == PULLED, said()
    # Reported to the terminal, in the update log and in the status file, each
    # by itself.
    old, new = (f"{release.TAG}{version}" for version in (RUNNING, TARGET))
    events = map(json.loads, Path(paths.UPDATE_LOG).read_text().splitlines())
    ends = [event for event in events if event["event"] == "end"]
    assert ends, said()
    last = ends[-1]
    assert (last["step"], last["outcome"]) == ("self-update", "refused"), said()
    status = status_json()
    assert why in last["message"] and why in status["waiting"]["why"], said()
    assert why in (SITE / "terminal.log").read_text(), said()
    assert (status["running"], status["waiting"]["release"]) == (old, new)
    assert status["updater"] == identity(RUNNING, ours)
    assert status["notified"] == {"cause": "self-update", "release": new}
    # Nothing beside the updater either: no previous copy, no new file.
    beside = list(INSTALLED.parent.glob(f"*{INSTALLED.name}*"))
    assert beside == [INSTALLED] and INSTALLED.read_bytes() == ours, said()
    assert (STATE_DIR / "state.json").read_bytes() == recorded
    assert not list(SITE.glob("taken-over-*.log")), said()
    # Nothing was stopped, and the host half never ran.
    assert not (STATE / "stopped").exists(), said()
    assert (SITE / "docker.log").read_text() == "", said()
    assert (SITE / "scheduler-image").read_text() == OWN
    assert left_behind() == [], said()


def test_an_updater_other_than_the_one_recorded_is_never_put_in(older_updater):
    """The target's image has another updater than its record names: refused
    before the updater or the site changes, once the old images are gone and
    the target is pulled, and reported (HT-R-049, step 2; HT-R-052)."""
    ours, _ = older_updater
    with (SITE / "image" / paths.IMAGE_UPDATER.name).open("ab") as file:
        file.write(b"\n")
    before = (STATE_DIR / "state.json").read_bytes()
    with update() as process:
        assert ended(process) == 1, said()
    the_hand_over_was_refused(ours, before, "is not the one its release names")


def test_an_updater_that_fails_its_self_test_is_never_put_in(older_updater, tmp_path):
    """The target's updater is the one its record names, but cannot start:
    tried beside the installed one, which stays, and refused before the site
    changes (HT-R-049, step 3; HT-R-052). The next run is in no way hindered:
    with a whole updater in the target's image, it makes the update."""
    ours, theirs = older_updater
    listed = tuple(name for name in TEST_BUILD.modules if name != LEFT_OUT)
    lacking = dataclasses.replace(TEST_BUILD, modules=listed)
    # From the tree that ``older_updater`` built the whole ones from.
    broken = build.zipapp(lacking, TARGET, tmp_path / "source", build.ZIP_EPOCH)
    in_image = SITE / "image" / paths.IMAGE_UPDATER.name
    in_image.write_bytes(broken)
    publish({RUNNING: sha256_of(ours), TARGET: sha256_of(broken)})
    before = (STATE_DIR / "state.json").read_bytes()
    with update() as process:
        assert ended(process) == 1, said()
    old, new = (f"{release.TAG}{version}" for version in (RUNNING, TARGET))
    why = (
        f"The updater could not update itself to {new} at prove: The new updater "
        "failed its self-test: it exited with status 1: ModuleNotFoundError: No "
        f"module named '{LEFT_OUT}'. Nothing was replaced. The site runs {old}, "
        "unchanged by this run."
    )
    the_hand_over_was_refused(ours, before, why)
    # The next run, by the same installed updater. A real repair is a newer
    # release; the stand-ins know only these two, so the same one is mended.
    in_image.write_bytes(theirs)
    publish({RUNNING: sha256_of(ours), TARGET: sha256_of(theirs)})
    with update() as process:
        assert ended(process) == 0, said()
    the_target_runs()
    assert INSTALLED.read_bytes() == theirs and PREVIOUS.read_bytes() == ours
    # And the refusal is no longer reported.
    status = status_json()
    assert status["waiting"] is None and "notified" not in status, said()


def open_files(pid):
    """What a process has open, but for what it closes meanwhile."""
    found = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        with contextlib.suppress(FileNotFoundError):
            found.add(os.readlink(fd))
    return found


def look(pid):
    """A process as /proc has it: its parent, when it began, its command."""
    fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    command = Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")[:-1]
    return int(fields[1]), int(fields[19]), command


def held_call():
    """The PID that this test's own stand-in wrote for the call it holds,
    once it passes the check of PS-R-007."""
    file = SITE / "holding"
    text = file.read_text(errors="replace")
    if re.fullmatch(r"[1-9][0-9]{0,8}\n", text) and int(text) not in (1, os.getpid()):
        return int(text)
    shown = re.sub(r"[^0-9]", "?", text[:32])
    pytest.fail(f"{file} holds no PID ({shown}): nothing was signalled\n{said()}")


def end_the_clean_up(process, inside):
    """End the clean-up script alone, outright; return its lock holder's PID.

    The updater started it, not this test, so what is signalled is proved
    first (PS-R-011): ``inside`` is the PID this test's own stand-in wrote
    (``held_call``), and from there each parent, checked as that one was
    (PS-R-007), is followed up to ``process``, the updater this test started.
    On that way the script is the process with exactly its command
    whose parent is the lock holder (its subshells have the same command). It
    is signalled through a descriptor opened before a second look, so never a
    process that has its number since, and alone, never its group (PS-R-008)."""
    way, pid = [], inside
    while pid != process.pid:
        wrong = f"PID {inside} does not descend from this test's updater"
        assert 1 < pid != os.getpid(), wrong
        way.append(pid)
        pid = look(pid)[0]
    scripts = [pid for pid in way if look(pid)[2][:2] == ["/usr/bin/bash", CLEAN_UP]]
    script, holder = scripts[-1], way[-1]
    before = look(script)
    handle = os.pidfd_open(script)
    try:
        assert look(script) == before and before[0] == holder
        assert look(holder)[0] == process.pid and locks.HOLD in look(holder)[2]
        signal.pidfd_send_signal(handle, signal.SIGKILL)
        assert select.select([handle], [], [], STEP_LIMIT)[0], "it did not end"
    finally:
        os.close(handle)
    return holder


def test_a_clean_up_cut_short_keeps_the_locks_until_its_call_has_ended(server):
    """Its last ``docker image rm`` still works: until that has ended, no
    other tool may change this server, though the script is gone."""
    (SITE / "hold").touch()
    with update() as process:
        reach_the_clean_up(process)
        inside = held_call()
        holder = end_the_clean_up(process, inside)
        # What proves it: the holder waits for all of its own process group,
        # so the held call must be in that group, and the holder must still
        # live with its locks open, and the updater wait for it, though the
        # script has gone.
        assert os.getpgid(inside) == holder, said()
        kept = {str(layout.SERVER_LOCK), str(paths.DEPLOYMENT_LOCK)}
        for _ in range(10):  # two seconds: it looks ten times in each
            assert process.poll() is None, said()
            assert kept <= open_files(holder), said()
            # That others are kept out follows, but proves nothing alone: the
            # updater, which lives, holds all three locks too.
            assert not any(free(path) for path in LOCKS)
            time.sleep(0.2)
        (SITE / "hold").unlink()
        assert ended(process) == 1, said()
    # The held call came to its end before the locks went, and nothing was
    # removed after it: one image is gone.
    assert len(images_left()) == len(IMAGES) - 1, said()
    assert left_behind() == [], said()
    # Refused before anything stopped, since the script was killed: the old
    # release runs, and is recorded.
    assert "removing old release" in said() and "status 137" in said(), said()
    assert state_json()["release"] == f"{release.TAG}{RUNNING}", said()
    assert not (STATE / "stopped").exists(), said()
    assert NEW_IMAGE["id"] not in images_left(), said()
