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

Not covered, though a server's update has both:

- **The updater replacing itself** and handing its three locks to the new one
  (HT-R-050). A server's updater is the running release's, so an update does
  that first; here it is newer than the target, so there is nothing to do.
- **Two releases' scripts.** On a server the clean-up is the running
  release's and the host half the target's; here both are this checkout's.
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
import time
import zipfile
from pathlib import Path

import pytest

from parishkit.hosttools import build, cosign, layout, locks, releases
from parishkit.stewardship.host import docker, paths, release, tools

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
# Newer than the release it installs, so it does not update itself first (the
# module's "Not covered").
UPDATER_VERSION = "1.62.0"
RUNNING, TARGET = "1.60.0", "1.61.0"
# Eleven releases' images: the running one the oldest, the target not here yet.
IMAGES = [
    prune.image(10, "2026-09-01T03:00:00Z", repo=release.REPOSITORY),
    *(
        prune.image(n, f"2026-10-{10 + n}T03:00:00Z", repo=release.REPOSITORY)
        for n in range(1, 10)
    ),
]
NEW_IMAGE = prune.image(11, "2026-12-01T03:00:00Z", repo=release.REPOSITORY)
OWN, NEXT = (each["digests"][0] for each in (IMAGES[0], NEW_IMAGE))

SITE = Path("/srv/parishkit-whole-update")
ROOT = SITE / "root"
STATE = SITE / "state"
INSTALLED = Path("/usr/local/sbin") / SHIPPED.name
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
# sent TERM, in seconds: a run that hangs fails, with its logs, within the
# script's own limit.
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

# The updater's own calls (``docker.CALLS``), over the files the other two
# stand-ins keep: which services are stopped, the Compose file, the images.
UPDATER_DOCKER = f"""
import fcntl, hashlib, json, re, shutil, sys
from pathlib import Path

here = Path("{SITE}")
stopped = here / "state" / "stopped"
compose = here / "root" / "config" / "services" / "compose.json"
scheduler = here / "scheduler-image"
images = here / "images.json"
CHECK = "SELECT 'the running release';"
args = sys.argv[1:]
with (here / "updater.log").open("a") as log:
    log.write(" ".join(args) + "\\n")
names = ("web", "caddy", "postgres", "valkey", "worker", "mail-dispatch", "scheduler")
ids = {{hashlib.sha256(name.encode()).hexdigest(): name for name in names}}
down = stopped.read_text().split() if stopped.exists() else []
web_image = json.loads(compose.read_text())["services"]["web"]["image"]
state = json.loads(images.read_text())


def refuse(why, status=99):
    sys.exit(print(why, file=sys.stderr) or status)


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
    case ["rm", "--force", _] | ["create", *_]:
        pass
    case ["cp", source, to]:
        shutil.copyfile(here / "image" / Path(source).name, to)
    case ["run", *given] if "upgrade-check" in given:
        print(CHECK)
    case ["exec", "--interactive", *_]:
        asked = sys.stdin.read()
        if asked == CHECK + "\\n":
            print("t")
        elif asked == (here / "image" / "predeploy.sql").read_text():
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


def built_updater(tree, sha256):
    """The zipapp with ``E2E`` in it, whose pin is ``sha256``: built by the
    real build code from ``tree``, a copy of what the shipped one is built
    from."""
    copied = dict(build.entries(SHIPPED, UPDATER_VERSION, SOURCE))
    del copied["__main__.py"]
    runtime = f"{build.PACKAGE.replace('.', '/')}/runtime.py"
    copied[runtime] = (SOURCE / runtime).read_bytes()
    copied[f"{E2E_NAME.replace('.', '/')}.py"] = E2E.replace(
        "@SHA256@", sha256
    ).encode()
    for name, data in copied.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_bytes(data)
    return build.zipapp(TEST_BUILD, UPDATER_VERSION, tree, build.ZIP_EPOCH)


def contents(zipapp):
    """A zipapp's files, by name."""
    with zipfile.ZipFile(io.BytesIO(zipapp)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_the_updater_here_is_the_shipped_one_and_one_module(tmp_path):
    """And the shipped one has no such module, nor could it be built with it."""
    shipped = build.zipapp(SHIPPED, UPDATER_VERSION, SOURCE, build.ZIP_EPOCH)
    ours, theirs = contents(built_updater(tmp_path, "0" * 64)), contents(shipped)
    extra = f"{E2E_NAME.replace('.', '/')}.py"
    assert extra not in theirs and b"e2e" not in theirs["__main__.py"]
    with pytest.raises(ValueError, match="published tool may not carry"):
        build.check(dataclasses.replace(TEST_BUILD, published=True), UPDATER_VERSION)
    assert set(ours) - set(theirs) == {extra} and set(theirs) <= set(ours)
    differs = {name for name in theirs if ours[name] != theirs[name]}
    assert differs == {"__main__.py"}
    # That one only in what the build stamps in: the modules and the entry.
    stamp = f"# Stamped in by {build.PACKAGE}.build.".encode()
    mine, its = (each["__main__.py"].partition(stamp) for each in (ours, theirs))
    assert mine[:2] == its[:2] and stamp in mine[1]


def publish():
    """What curl finds: GitHub's list, and the two releases' records."""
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
    calls = STAND_IN_COSIGN.replace("@CALLS@", repr(cosign_calls()))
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
    for log in Path("/var/log").glob("stewardship-*.log"):  # the run before's
        log.unlink()
    for made in (SITE, CONFIG_DIR / "policy", LIB_DIR, SITE / "image", SITE / "docker"):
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
        shutil.copyfile(file, SITE / "image" / file.name)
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


def test_an_update_ends_with_the_new_release_running(server):
    """From GitHub's list to the new scheduler; nothing of the run is left."""
    with update() as process:
        assert ended(process) == 0, said()
    unknown = SITE / "unknown.log"
    assert not unknown.exists(), f"calls no stand-in knows:\n{unknown.read_text()}"
    state = state_json()
    assert state["release"] == f"{release.TAG}{TARGET}", said()
    assert (state["version"], state["stewardship_image"]) == (TARGET, NEXT)
    # No step was passed over: the updater's own checks before and behind its
    # barrier, then the host half's phases and what it does in them.
    in_order(
        SITE / "updater.log",
        "exec --interactive ",  # busy, by predeploy.sql
        "stewardship_backup_destination_v1",  # preflight
        " upgrade-check ",
        "exec --interactive ",  # that check's query
        "info --format {{.Driver}}",  # the disk
        f"pull --quiet {NEXT}",
        "exec --interactive ",  # busy again
        " stop scheduler",
        "exec --interactive ",  # and behind the barrier
        " up --detach ",
        " database-sources ",
    )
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
    # The clean-up kept the running release and the two newest others; then
    # the target was pulled.
    assert images_left() == prune.ids([IMAGES[0], *IMAGES[-2:], NEW_IMAGE]), said()
    # Everything runs again, the scheduler in a container of the new release.
    assert (STATE / "stopped").read_text().split() == [], said()
    assert (SITE / "scheduler-image").read_text() == NEXT, said()
    asked = (SITE / "cosign.log").read_text().split()
    assert set(asked) == {str(n) for n in range(len(cosign_calls()))}
    assert not (STATE_DIR / "changing").exists() and not WORK_DIR.exists()
    assert [path.name for path in LOCKS if not free(path)] == []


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
        deadline = time.monotonic() + STEP_LIMIT
        while not (SITE / "holding").exists():
            assert process.poll() is None and time.monotonic() < deadline, said()
            time.sleep(0.05)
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
    assert [path.name for path in LOCKS if not free(path)] == []
    # Refused before anything stopped, since the script was killed: the old
    # release runs, and is recorded.
    assert "removing old release" in said() and "status 137" in said(), said()
    assert state_json()["release"] == f"{release.TAG}{RUNNING}", said()
    assert not (STATE_DIR / "changing").exists(), said()
    assert not (STATE / "stopped").exists(), said()
    assert NEW_IMAGE["id"] not in images_left(), said()
