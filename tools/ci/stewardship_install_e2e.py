#!/usr/bin/env python3
"""Install a whole Stewardship site with its installer, on a throwaway server.

Only .github/workflows/stewardship-install.yml runs this (#3688), as root, on
a runner that GitHub throws away afterwards, which that workflow has prepared:

    stewardship_install_e2e.py INSTALLER.pyz TAG [SCRIPT.sh]
    stewardship_install_e2e.py --terminal

SCRIPT.sh is the one-command script (#3215), piped into bash as a person does.
``--terminal`` installs nothing: it only shows that this system's sudo lets
the installer's code ask at the terminal, started by that script and with its
output piped to ``tee`` (``answered``, #4080).

It installs packages, changes the firewall and trusts a certificate authority
of its own, and cleans up nothing. So ``refusal`` comes before all else, and
nothing here is a test that pytest could collect. It signals only the
installer it started itself, through its ``Popen``.

The cases are one server's story, each going on from the one before. The log
is public, and all that anybody has to find a fault with: every line has its
time, no given file is printed, and a failure ends with ``diagnose``.
"""

import hashlib
import json
import os
import re
import secrets
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipapp
from pathlib import Path

# The workflow writes its run's ID there, on the server it prepared.
SENTINEL = Path("/etc/parishkit-installer-test")
NAME = "stewardship.example.org"
PROJECT = "parishkit-stewardship"
HOME = Path("/root")
PYZ, SCRIPT = HOME / "install.pyz", HOME / "install.sh"
ROOT = Path("/opt/parishkit")
STATE = Path("/var/lib/parishkit-stewardship")
LOGS = Path("/var/log/parishkit")
# The directory of the update settings, which the site may write.
POLICY = Path("/etc/parishkit-stewardship/policy")
INSTALL_LOG = LOGS / "stewardship-install.log"
CRON = Path("/etc/cron.d/parishkit-stewardship")
CRON_LOG = Path("/var/log/stewardship-backup.log")
COMPOSE = ROOT / "config/services/compose.json"
BOOTSTRAPPED = ROOT / "config/deployment/bootstrap.json"
UPDATER = "/usr/local/sbin/parishkit-stewardship-update"
TIMER = "parishkit-stewardship-update.timer"
UNITS = ("docker", "cron", "stewardship-offline-input-drop", TIMER)
DROP = "-A INPUT -s 172.29.242.0/24 -j DROP"
KEY = "tests/stewardship/fixtures/throwaway_backup_keys/throwaway-seed.pub"
# Where Caddy keeps a certificate it got from Let's Encrypt (certmagic's
# layout). It serves one that is there, and asks nobody for another.
CERTIFICATES = ROOT / "run/persistent/caddy/data/caddy/certificates"
CERTIFICATES /= f"acme-v02.api.letsencrypt.org-directory/{NAME}"
OWNER = 10001  # the images' user

# The most seconds: one run of the installer; all the cases, which leaves the
# job's own limit time for ``diagnose``; a stopped run's own end; and waiting
# for the locks, which a killed run's last command keeps until it ends.
RUN, WHOLE, STOP, LOCKED = 25 * 60, 45 * 60, 120, 300
BEGAN = time.monotonic()
# How the installer says that something else still holds its locks.
HELD = ("is changing this server", "update is running", "is still running, so nothing")
# The installer's first change to the server.
FIRST_CHANGE = "Step 6 of 15"
# What it says before the first start begins, before each of its commands
# (``install_start.STEPS``), and after them.
STORES = "Now starting the database"
ACCOUNTS = "Now making the database's accounts"
PREPARE = "Now making the site's keys"
MIGRATION = "Now making the database's tables"
GRANTS = "Now giving the database's accounts their rights"
IMPORT = "Now writing the first settings into the database"
WEB = "Now starting the site's web pages"
# The start of its first question, and what it says when the input ends there.
QUESTION, ENDED = "The site's public name", "The input ended before an answer"
# The container of each command.
ONE_OFF = "parishkit-stewardship-update"

OPENSSL = f"""\
[req]
distinguished_name = name
[name]
[authority]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign
subjectKeyIdentifier = hash
[site]
basicConstraints = critical, CA:FALSE
extendedKeyUsage = serverAuth
subjectAltName = DNS:{NAME}
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
"""

# Stand-ins for what the one-command script starts before the installer: a curl
# that takes each file from the folder beside its own, and a cosign.
CURL = """\
#!/bin/bash
while [ "$#" -gt 1 ]; do
    [ "$1" != --output ] || to=$2
    shift
done
cp "${0%/*}/../served/${1##*/}" "$to"
"""
COSIGN = "#!/bin/sh\nexit 0\n"
# Says whether it is in its terminal's foreground.
PROBE = """\
import os
print("in front:", os.tcgetpgrp(2) == os.getpgrp(), flush=True)
"""
# Asks one question with the installer's own code (parishkit.hosttools).
ASKS = """\
from parishkit.hosttools import host, supervise, syscalls
sup = supervise.Supervisor(syscalls.Syscalls(), print, held=())
sup.prepare()
answer = host.Host(lambda *a: None, sup).answer("a word", "A word: ", 60)
print("typed:", answer, flush=True)
"""

hidden = []  # the made-up Google secrets, which no line may show
locks = []  # the lock that one case takes and the next lets go


class Failed(Exception):
    """A case failed; the text says what was wrong, in the test's words."""


def refusal(platform, uid, environ, sentinel):
    """Why this must not run here, or None. ``sentinel`` is the content of
    ``SENTINEL``, None without it."""
    if platform != "linux":
        return "it runs only on Linux"
    if uid != 0:
        return "it runs only as root"
    if environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        return "this is no runner of GitHub's that is thrown away"
    run = environ.get("GITHUB_RUN_ID")
    if not run or sentinel is None or sentinel.strip() != run:
        return f"{SENTINEL} does not name this run"
    return None


def say(text):
    """Print a text, each line with the time since the start."""
    for secret in hidden:
        text = text.replace(secret, "[HIDDEN]")
    passed = int(time.monotonic() - BEGAN)
    for line in text.splitlines():
        print(f"{passed // 60:02}:{passed % 60:02} {line}", flush=True)


def out(*argv, limit=60):
    """What a command wrote; ``Failed`` if it failed or took too long."""
    argv = [str(each) for each in argv]
    try:
        done = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=limit,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Failed(f"{' '.join(argv)}: {error}") from None
    if done.returncode:
        raise Failed(f"{' '.join(argv)}: status {done.returncode}: {done.stdout}")
    return done.stdout


def expect(true, words):
    """``Failed`` with ``words`` unless ``true``."""
    if not true:
        raise Failed(words)


def wait_for(what, found, limit):
    """Ask ``found`` once a second until it is true; ``Failed`` after
    ``limit`` seconds."""
    end = min(time.monotonic() + limit, BEGAN + WHOLE)
    while not found():
        expect(time.monotonic() < end, f"{what}: not within {limit} s")
        time.sleep(1)


class Installer:
    """One run of the installer, its lines said and kept as they come; with
    ``script``, started by the one-command script, whose process it becomes."""

    every = []

    def __init__(self, *arguments, script=False):
        self.lines = []
        start = ["/usr/bin/python3", "-IS", str(PYZ)]
        if script:
            start = ["/usr/bin/bash", "-s", "--"]
        self.end_by = min(time.monotonic() + RUN, BEGAN + WHOLE)
        with open(SCRIPT if script else os.devnull) as given:
            self.child = subprocess.Popen(
                [*start, *arguments],
                cwd=HOME,
                stdin=given,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
        Installer.every.append(self)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        """The thread that says and keeps each line."""
        for line in self.child.stdout:
            self.lines.append(line)
            say(f"| {line}")

    def said(self, *words):
        """Whether a line has any of ``words``."""
        return any(each in line for line in list(self.lines) for each in words)

    def reaches(self, words):
        """Wait until it says ``words``; False if it ended without."""
        while not self.said(words):
            if self.child.poll() is not None:
                self.reader.join(10)  # its last lines
                return self.said(words)
            if time.monotonic() > self.end_by:
                self.too_long(f'it did not say "{words}"')
            time.sleep(0.05)
        return True

    def until(self, words):
        """Wait until it says ``words``; ``Failed`` if it ends without."""
        if not self.reaches(words):
            status = self.child.returncode
            raise Failed(f'the installer ended ({status}) before it said "{words}"')

    def end(self, expected=0):
        """Wait for its end, with the status ``expected``."""
        try:
            status = self.child.wait(max(1, self.end_by - time.monotonic()))
        except subprocess.TimeoutExpired:
            self.too_long("it did not end")
        self.reader.join(10)  # a killed run's last command may hold the pipe
        expect(
            status == expected,
            f"the installer ended with status {status}, not {expected}",
        )

    def stop(self, how=signal.SIGINT):
        """Stop it, and see that the site does not count as installed."""
        say(f"Stopping the installer ({how.name}).")
        self.child.send_signal(how)
        self.end_by = time.monotonic() + STOP
        self.end(-how if how == signal.SIGKILL else 128 + how)
        expect(
            not (STATE / "state.json").exists(),
            "a stopped install is recorded as installed",
        )

    def too_long(self, why):
        """End a run that takes too long, and fail."""
        self.child.send_signal(signal.SIGINT)
        try:
            self.child.wait(60)
        except subprocess.TimeoutExpired:
            self.child.kill()
        raise Failed(f"the installer took too long: {why}")


def begin(answers, script=False):
    """Start the installer, and return it at its first change. While a killed
    run's last command, or the updater, holds the locks, start it again."""
    end = time.monotonic() + LOCKED
    while True:
        run = Installer("--yes", "--answers", str(answers), script=script)
        if run.reaches(FIRST_CHANGE):
            return run
        expect(run.said(*HELD), "the installer refused, or ended before any change")
        expect(time.monotonic() < end, f"the locks were not free within {LOCKED} s")
        say("Something still holds the locks. Trying again.")


class Terminal:
    """A person's terminal: a shell with job control that runs one line.
    ``shown`` is all that the terminal has shown."""

    def __init__(self, line):
        say(f"$ {line}")
        self.shown, self.end_by = "", time.monotonic() + 300
        self.ours, theirs = os.openpty()
        shell = ("/usr/bin/bash", "-c", f"set -m; {line}")
        self.child = subprocess.Popen(
            ["/usr/bin/setsid", "--ctty", "--wait", *shell],
            cwd=HOME,
            stdin=theirs,
            stdout=theirs,
            stderr=theirs,
        )
        os.close(theirs)

    def until(self, words=None):
        """Wait until it shows ``words``, or without any until all is ended."""
        while words is None or words not in self.shown:
            left = self.end_by - time.monotonic()
            ready, _, _ = select.select([self.ours], [], [], max(0, left))
            try:
                read = os.read(self.ours, 4096) if ready else b""
            except OSError:  # nobody has the terminal any more
                read = b""
            if read:
                self.shown += read.decode(errors="replace")
            elif ready and words is None:
                return
            else:
                self.fail(f'it did not show "{words or "its end"}"')

    def fail(self, why):
        """Hang up, which ends whatever still runs there, and fail."""
        os.close(self.ours)
        try:
            self.child.wait(30)
        except subprocess.TimeoutExpired:
            self.child.kill()
        raise Failed(f"at a terminal: {why}. It showed:\n{self.shown}")

    def end(self, expected=0):
        """Wait for its end, with the status ``expected``; what it showed."""
        self.until()
        os.close(self.ours)
        status = self.child.wait(60)
        say(self.shown)
        expect(status == expected, f"it ended with {status}, not {expected}")
        return self.shown


def rehearsed(installer):
    """This checkout's one-command script, stamped for a file of this server's
    as the installer. The script is the real one but for three values, each
    replaced where it stands: it finds the stand-ins first, accepts that
    cosign, and supports this system."""
    folder = HOME / "rehearsal"
    shutil.rmtree(folder, ignore_errors=True)
    programs, served, made = folder / "bin", folder / "served", folder / "script.sh"
    for each in (programs, served):
        each.mkdir(parents=True)
    out(
        *("/usr/bin/env", "PYTHONPATH=src", "/usr/bin/python3", "-B"),
        *("-m", "parishkit.stewardship.host.bootstrap", "--release", "0.0.1"),
        *("--installer", installer, "--out", made),
    )
    name = "parishkit-stewardship-install-0.0.1.pyz"
    shutil.copyfile(installer, served / name)
    (served / f"{name}.sigstore.json").write_text("not read")
    (served / "cosign-linux-amd64").write_text(COSIGN)
    (programs / "curl").write_text(CURL)
    (programs / "curl").chmod(0o755)
    system = out("/bin/sh", "-c", '. /etc/os-release; echo "$ID:$VERSION_ID"').strip()
    cosign = hashlib.sha256(COSIGN.encode()).hexdigest()
    text = made.read_text()
    for pattern, new in (
        (r"^    PATH=", f"    PATH={programs}:"),
        (r"^    cosign_sha256='[^']*'", f"    cosign_sha256='{cosign}'"),
        (r"^    supported='[^']*'", f"    supported='{system}:x86_64'"),
    ):
        text, times = re.subn(pattern, new, text, flags=re.M)
        expect(times == 1, f"the script has {pattern} {times} times")
    made.write_text(text)
    return made


def that_asks():
    """A stand-in for the installer, for a system it does not support yet:
    ``ASKS`` with this checkout's ``parishkit.hosttools``, in one file as the
    installer is."""
    folder, made = HOME / "asks", HOME / "asks.pyz"
    shutil.rmtree(folder, ignore_errors=True)
    package = folder / "parishkit"
    shutil.copytree("src/parishkit/hosttools", package / "hosttools")
    shutil.copyfile("src/parishkit/__init__.py", package / "__init__.py")
    (folder / "__main__.py").write_text(ASKS)
    zipapp.create_archive(folder, made)
    return made


def answered(installer, question, typed, said, status):
    """``curl ... | sudo bash`` and ``sudo INSTALLER | tee`` at a terminal,
    once with each sudo that is here: ``installer`` shows its ``question``,
    takes what is ``typed``, and ends with ``status``, having ``said`` that. A
    line typed before the question must not answer it: sudo passes that on only
    once it brings the installer forward."""
    script, probe = rehearsed(installer), HOME / "probe.py"
    log = HOME / "tee.log"
    probe.write_text(PROBE)
    found = [shutil.which(name) for name in ("sudo", "sudo-rs", "sudo.ws")]
    for sudo in {os.path.realpath(each): each for each in found if each}.values():
        say(f"{sudo} is {out(sudo, '--version').splitlines()[0]}.")
        # Else what follows would prove nothing.
        piped = Terminal(f"true | {sudo} /usr/bin/python3 {probe}").end()
        expect("in front: False" in piped, f"{sudo} starts a piped command in front")
        # Only for the log, to say what the run with tee proves.
        Terminal(f"{sudo} /usr/bin/python3 {probe} | cat").end()
        start = f"{sudo} /usr/bin/python3 -IS {installer}"
        for line in (
            f"curl -fsSL file://{script} | {sudo} bash",
            f"set -o pipefail; {start} | tee {log}",
        ):
            run = Terminal(line)
            os.write(run.ours, b"early\n")
            run.until(question)
            os.write(run.ours, typed)
            expect(said in run.end(status), f'it did not say "{said}"')
        expect(said in log.read_text(), f'the log of tee lacks "{said}"')


def container(service):
    """The ID of the one running container of a service."""
    label = "label=com.docker.compose"
    found = out(
        *("docker", "ps", "--quiet", "--no-trunc"),
        *("--filter", f"{label}.project={PROJECT}"),
        *("--filter", f"{label}.service={service}"),
        *("--filter", f"{label}.oneoff=False"),
    ).split()
    expect(len(found) == 1, f"{service} has {len(found)} running containers, not 1")
    return found[0]


def psql(*more, server=None):
    """The arguments of a session in the site's database, as its operator."""
    asks = ("psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1")
    asks += ("-U", "pk_stewardship_operator", "-d", "stewardship")
    return ("docker", "exec", "-i", server or container("postgres"), *asks, *more)


class TableLock:
    """A lock on the table that the import writes to once it has committed
    the site's first settings. It keeps out writers alone: whoever only reads
    the table, as the import and its triggers do before that, goes on."""

    TABLE = "public.stewardship_credential_deployment"
    # How many sites the database has, and how many wait for the lock.
    ASKED = (
        "SELECT (SELECT count(*) FROM public.stewardship_system_configuration), "
        f"(SELECT count(*) FROM pg_locks WHERE relation = '{TABLE}'::regclass "
        "AND NOT granted)"
    )

    def __init__(self):
        self.child = subprocess.Popen(
            psql(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        locked = f"BEGIN; LOCK TABLE {self.TABLE} IN SHARE MODE; SELECT 'locked';\n"
        self.child.stdin.write(locked)
        self.child.stdin.flush()
        ready, _, _ = select.select([self.child.stdout], [], [], 60)
        said = self.child.stdout.readline().strip() if ready else "nothing"
        expect(said == "locked", f"the lock's session said {said or 'nothing'}")

    def release(self):
        """End the session, and its lock with it."""
        self.child.stdin.close()
        self.child.wait(60)


def answers_file(name, **answers):
    """An answers file with a made-up Google client of its own; its path."""
    secret = f"GOCSPX-{secrets.token_urlsafe(21)}"
    hidden.append(secret)
    client = {
        "client_id": f"123456789012-{secrets.token_hex(16)}.apps.googleusercontent.com",
        "client_secret": secret,
        "redirect_uris": [f"https://{NAME}/admin/oauth/callback"],
    }
    google, path = HOME / f"{name}-google.json", HOME / f"{name}.json"
    google.write_text(json.dumps({"web": client}))
    answers["google_oauth"] = {"file": str(google)}
    path.write_text(json.dumps({"format": 1, "answers": answers}))
    return path


def certificate():
    """A certificate for the site's name from an authority made here, which
    this server then trusts, put where Caddy looks for its own."""
    at = HOME / "certificate"
    at.mkdir()
    (at / "openssl.cnf").write_text(OPENSSL)

    def make(name, subject, *more):
        """One new key with its certificate."""
        out(
            *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes"),
            *("-config", at / "openssl.cnf", "-subj", f"/CN={subject}"),
            *("-keyout", at / f"{name}.key", "-out", at / f"{name}.crt", *more),
        )

    make("authority", "Installer test", "-extensions", "authority", "-days", "90")
    signed = ("-CA", at / "authority.crt", "-CAkey", at / "authority.key")
    make(NAME, NAME, "-extensions", "site", "-days", "90", *signed)
    (at / f"{NAME}.json").write_text(json.dumps({"sans": [NAME]}))
    trusted = Path("/usr/local/share/ca-certificates/installer-test.crt")
    shutil.copyfile(at / "authority.crt", trusted)
    trusted.chmod(0o644)
    out("update-ca-certificates")

    data = CERTIFICATES.parents[3]
    expect(data.is_dir(), f"{data} is not there, so the site's data was not prepared")
    CERTIFICATES.mkdir(parents=True)
    for suffix in ("crt", "key", "json"):
        shutil.copyfile(at / f"{NAME}.{suffix}", CERTIFICATES / f"{NAME}.{suffix}")
    for path in (data / "caddy", *(data / "caddy").rglob("*")):
        os.chown(path, OWNER, OWNER)
        path.chmod(0o700 if path.is_dir() else 0o600)


def status_of(path):
    """The HTTP status of a page of the site, its certificate checked."""
    return out(
        *("curl", "--silent", "--show-error", "--max-time", "20"),
        *("--resolve", f"{NAME}:443:127.0.0.1", "--output", "/dev/null"),
        *("--write-out", "%{http_code}", f"https://{NAME}{path}"),
    )


# The cases.


def case_1(tag):
    """--check-host passes, and changes nothing"""
    Installer("--check-host").end()
    if SCRIPT.exists():
        say("Now with the one-command script.")
        Installer("--check-host", script=True).end()
        left = [str(path) for path in HOME.glob("parishkit-stewardship-install*")]
        expect(not left, f"the script left {', '.join(left)}")
    made = (ROOT, STATE, LOGS, Path("/etc/parishkit"), Path("/usr/bin/docker"))
    there = [str(path) for path in made if path.exists()]
    expect(not there, f"after --check-host there is {', '.join(there)}")


def at_a_terminal(tag):
    """the one command, and tee, with the real sudo, up to the first question"""
    answered(PYZ, QUESTION, b"\x04", ENDED, 1)  # Ctrl-D: no answer


def reach(words, script=False):
    """Begin the first install, or go on with it, up to the line ``words``."""
    run = begin(HOME / "first.json", script)
    run.until(words)
    return run


def starts_this():
    """Whether there is a one-command script, and it starts this very
    installer: a branch's starts the newest release's instead."""
    if not SCRIPT.exists():
        return False
    return hashlib.sha256(PYZ.read_bytes()).hexdigest() in SCRIPT.read_text()


def case_2(tag):
    """the first run, stopped as it begins to make the site's keys"""
    script = starts_this()
    say(f"The one-command script starts it: {'yes' if script else 'no'}.")
    reach(PREPARE, script).stop()
    certificate()


def case_3(tag):
    """stopped as it begins to make the database's tables"""
    reach(MIGRATION).stop()


def case_4(tag):
    """killed while it makes the database's tables, which goes on without it"""
    run = reach(MIGRATION)
    # The longest of the commands, so it is still at work after the kill.
    working = ("docker", "ps", "--quiet", "--filter", f"name={ONE_OFF}")
    wait_for("the command's container", lambda: out(*working).strip(), 60)
    run.stop(signal.SIGKILL)
    expect(out(*working).strip(), "the killed run's last command did not go on")


def case_5(tag):
    """stopped as it begins to write the first settings"""
    reach(IMPORT).stop()


def case_6(tag):
    """stopped after the import's commit, and before its record of it"""
    run = reach(IMPORT)
    # Its container takes seconds to start, and the lock a moment.
    locks.append(TableLock())
    seen = [None]

    def between():
        """Whether the site is in the database, and the import waits."""
        expect(not run.said(WEB), "the import did not wait for the lock")
        expect(run.child.poll() is None, "the installer ended during the import")
        seen.append(out(*psql("-c", TableLock.ASKED)).strip())
        if seen[-1] != seen[-2]:
            say(f"Sites in the database|waiting for the lock: {seen[-1]}")
        return seen[-1] == "1|1"

    wait_for("the import waiting after its commit", between, 600)
    run.stop()
    state = json.loads(BOOTSTRAPPED.read_text())["state"]
    expect(state == "provisioning", f"the import's record says {state} already")


def case_7(tag):
    """the run to the end, which has only the import left to do"""
    # By then it has removed the stopped import's container, which would else
    # go on and finish its work as soon as the lock is gone.
    run = reach(STORES)
    locks.pop().release()
    run.end()
    expect(run.said(IMPORT), "the import was not run again")
    done = (ACCOUNTS, PREPARE, MIGRATION, GRANTS)
    again = [each for each in done if run.said(each)]
    expect(not again, f"more than the import was run again: {again}")
    # The installer itself has just asked for the sign-in page.
    status = status_of("/metrics")
    expect(status == "404", f"/metrics answers {status}, not 404")
    out("systemctl", "is-enabled", TIMER)
    out("systemctl", "is-active", TIMER)
    say(out(UPDATER, "--check-host", limit=300))
    release = json.loads((STATE / "state.json").read_text())["release"]
    expect(release == tag, f"state.json names {release}, not {tag}")
    ufw = out("ufw", "status")
    expect("Status: active" in ufw, "ufw is not on")
    expect("80,443/tcp" in ufw, f"the web ports are not open in ufw: {ufw}")
    rules = re.findall("^-A INPUT .*", out("iptables", "-S", "INPUT"), re.M)
    expect(rules[:1] == [DROP], f"the first rule is not Stewardship's: {rules[:2]}")


def case_8(tag):
    """a repair with another Google client"""
    services = ("web", "postgres", "caddy")
    before = {name: container(name) for name in services}
    cron = CRON.read_bytes(), CRON.stat().st_mtime_ns
    began = f"@{int(time.time())}"
    owner = ("stat", "--format=%u:%g %a", POLICY.parent, POLICY)
    ours = f"0:0 700\n{OWNER}:{OWNER} 755"
    expect(out(*owner).strip() == ours, f"{POLICY} has a wrong owner or mode")
    # As a person or Docker makes them.
    out("chown", "root:root", POLICY)
    out("chmod", "755", POLICY.parent)
    run = begin(HOME / "second.json")
    run.end()
    expect(out(*owner).strip() == ours, f"the repair left {POLICY} wrong")
    changed = [name for name in services if container(name) != before[name]]
    expect(changed == ["web"], f"made again: {changed or 'nothing'}, not web alone")
    now = CRON.read_bytes(), CRON.stat().st_mtime_ns
    expect(now == cron, f"the repair wrote {CRON}")
    expect(
        not any(secret in line for line in every_line() for secret in hidden),
        "the installer showed or logged the Google secret",
    )
    backups(began)


def every_line():
    """Each line that the installer said or logged, in all runs."""
    for run in Installer.every:
        yield from run.lines
    yield from INSTALL_LOG.read_text().splitlines()


def backups(began):
    """cron runs both lines that are due every five minutes, and neither has
    anything to say. The twice daily backup says what it made, if it is due."""

    def started():
        """Whether cron has started both since ``began``."""
        log = out("journalctl", "--unit=cron", f"--since={began}", "--output=cat")
        return "backup --request" in log and "backup-uploader" in log

    def ended():
        """Whether neither runs any more. Their processes are there from
        cron's start to the end, a container only from some seconds later."""
        running = out("ps", "-ww", "-eo", "args")
        return "backup --request" not in running and "backup-uploader" not in running

    wait_for("cron starting the backups' two lines", started, 6 * 60)
    time.sleep(5)  # cron logs a line just before it starts its command
    wait_for("the end of the backups' two commands", ended, 4 * 60)
    lines = CRON_LOG.read_text().splitlines()
    wrong = [line for line in lines if "recipient_fingerprint" not in line]
    expect(not wrong, "\n".join([f"{CRON_LOG} is not empty:", *wrong[:20]]))


CASES = (case_1, at_a_terminal, case_2, case_3, case_4, case_5, case_6, case_7)
CASES += (case_8,)


def diagnose():
    """All that may say why a case failed. Each look may fail by itself."""
    compose = ("docker", "compose", "-f", COMPOSE, "-p", PROJECT)
    waits = "SELECT pid, state, wait_event_type, left(query, 80) FROM pg_stat_activity"
    for argv in (
        ("tail", "--lines=40", INSTALL_LOG),
        ("docker", "ps", "--all"),
        (*compose, "ps", "--all"),
        (*compose, "logs", "--no-color", "--tail=25"),
        psql("-c", waits, server=f"{PROJECT}-postgres-1"),
        *(("systemctl", "status", "--no-pager", "--lines=15", each) for each in UNITS),
        ("iptables", "-S", "INPUT"),
        ("ufw", "status"),
        ("tail", "--lines=20", CRON_LOG),
        ("df", "-h"),
        ("free", "-m"),
    ):
        say(f"--- {' '.join(map(str, argv))}")
        try:
            say(out(*argv, limit=30))
        except Failed as error:
            say(str(error))


def main(arguments):
    """Run the cases in order, up to the first that fails; return the status."""
    sentinel = SENTINEL.read_text() if SENTINEL.is_file() else None
    if why := refusal(sys.platform, os.geteuid(), os.environ, sentinel):
        print(f"This installs a server, and refuses: {why}.", file=sys.stderr)
        return 2
    if arguments == ["--terminal"]:
        answered(that_asks(), "A word: ", b"hello\n", "typed: hello", 0)
        return 0
    installer, tag, *script = arguments
    shutil.copyfile(installer, PYZ)
    for each in script:
        shutil.copyfile(each, SCRIPT)
    shutil.copyfile(KEY, HOME / "backup.pub")
    answers_file(
        "first",
        public_name=NAME,
        first_administrator="admin@example.org",
        backup_key={"file": str(HOME / "backup.pub")},
    )
    answers_file("second")
    for case in CASES:
        title = f"{case.__name__.replace('_', ' ')}: {case.__doc__}"
        say(f"=== {title}")
        began = time.monotonic()
        try:
            case(tag)
        except Exception as error:
            words = str(error) if isinstance(error, Failed) else repr(error)
            words += f"\n(A branch that needs a newer image than {tag}'s fails here.)"
            say(f"=== FAILED, {title}\n{words}")
            diagnose()
            # Last, so that it is what a reader of the log sees first.
            say(f"=== FAILED, {title}\n{words}")
            return 1
        say(f"=== passed in {time.monotonic() - began:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
