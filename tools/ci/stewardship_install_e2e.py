#!/usr/bin/env python3
"""Install a whole Stewardship site with its installer, on a throwaway server.

Only .github/workflows/stewardship-install.yml runs this (#3688), as root, on
a runner that GitHub throws away afterwards, which that workflow has prepared:

    stewardship_install_e2e.py INSTALLER.pyz TAG

It installs packages, changes the firewall and trusts a certificate authority
of its own, and cleans up nothing. So ``refusal`` comes before all else, and
nothing here is a test that pytest could collect. It signals only the
installer it started itself, through its ``Popen``.

The cases are one server's story, each going on from the one before. The log
is public, and all that anybody has to find a fault with: every line has its
time, no given file is printed, and a failure ends with ``diagnose``.
"""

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
from pathlib import Path

# The workflow writes its run's ID there, on the server it prepared.
SENTINEL = Path("/etc/parishkit-installer-test")
NAME = "stewardship.example.org"
PROJECT = "parishkit-stewardship"
HOME = Path("/root")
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
    """One run of the installer, its lines said and kept as they come."""

    every = []

    def __init__(self, *arguments):
        self.lines = []
        self.end_by = min(time.monotonic() + RUN, BEGAN + WHOLE)
        self.child = subprocess.Popen(
            ["/usr/bin/python3", "-IS", str(HOME / "install.pyz"), *arguments],
            cwd=HOME,
            stdin=subprocess.DEVNULL,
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


def begin(answers):
    """Start the installer, and return it at its first change. While a killed
    run's last command, or the updater, holds the locks, start it again."""
    end = time.monotonic() + LOCKED
    while True:
        run = Installer("--yes", "--answers", str(answers))
        if run.reaches(FIRST_CHANGE):
            return run
        expect(run.said(*HELD), "the installer refused, or ended before any change")
        expect(time.monotonic() < end, f"the locks were not free within {LOCKED} s")
        say("Something still holds the locks. Trying again.")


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
    run = Installer("--check-host")
    run.end()
    made = (ROOT, STATE, LOGS, Path("/etc/parishkit"), Path("/usr/bin/docker"))
    there = [str(path) for path in made if path.exists()]
    expect(not there, f"after --check-host there is {', '.join(there)}")


def reach(words):
    """Begin the first install, or go on with it, up to the line ``words``."""
    run = begin(HOME / "first.json")
    run.until(words)
    return run


def case_2(tag):
    """the first run, stopped as it begins to make the site's keys"""
    reach(PREPARE).stop()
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


CASES = (case_1, case_2, case_3, case_4, case_5, case_6, case_7, case_8)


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
    installer, tag = arguments
    shutil.copyfile(installer, HOME / "install.pyz")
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
