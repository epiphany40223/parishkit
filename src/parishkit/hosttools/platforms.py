"""The supported-platform table, and the platform checks (``--check-host``).

The host-tooling spec's Platforms (docs/specs/host-tooling/spec.md,
Supported set, Checks and refusals). Each ``Release`` is one row of the
supported set, matched by os-release's ``ID`` and ``VERSION_ID`` exactly
(HT-R-001, never ``ID_LIKE``), with the vendor's free support end (P-18).
``SUPPORTED`` holds the spec's six rows (#3611); what the spec's table
still marks to confirm on a real image (the periodic job, P-2e) each
row's ``unconfirmed`` says, and a test holds the rows to a copy of the
spec's table, kept in step with it by hand. The
RHEL family's ``VERSION_ID`` carries the minor release ("10.1"), so its
rows match any minor of their major release (``Release.minors``,
*Proposed* in HT-R-001); every other row matches exactly.

A product names the releases its own tools support, from this table
(Sync's and Stewardship's are Ubuntu 24.04's alone, until their
installers are tested on the others), and ``runtime_words`` gives the
words each tool's ``runtime`` checks say of them
(``build.Tool.platform``). The family a release is in (``Release.family``)
is how the distribution layer (``distro``) is chosen for a host. On a
host outside a product's releases but in the supported set, that row
still picks the family whose steps the SELinux and SSH checks give
(``_row``).

**The checks** (``findings``), in HT-R-001's order, each only looking:
the machine (x86_64), systemd as PID 1, the release, its end date
(warned of on an installed host, P-2d, and refused on another), SELinux
(HT-R-003: enforcing refused, permissive warned of, P-2b), OpenSSH's
post-quantum key exchange in both ``ssh -Q kex`` and the server's
effective ``sshd -T`` (HT-R-004, P-2c), and another ParishKit product's
tools on the server (P-14: a warning, or a refusal for Docker beside
Podman). Then what the product's tools rely on, which it gives as its
``Needs``: its programs (each present, and at a version it accepts),
the clock kept synchronized, and each HTTPS endpoint it reaches
answering. Linux, the host's Python and root are ``runtime``'s, checked
before any of this runs; this module is carried in a zipapp, which
``runtime`` never is, so it does not import it.

Nothing is started by being asked: a program that answers through a
service (Docker, whose socket starts a stopped one, and the site with
it) names that service, and is asked only while systemd says it runs.

Every check runs, whatever the others found (a person fixes them all at
once, not one a try), and each gives a ``Finding``: passed, a warning,
or refused, in HT-R-002's words (what was found, why it matters, what to
do). A check that fails unexpectedly (an error of its own, a lookup that
could not be watched) is that check's refusal, and the rest still run;
only an interrupt, or a lookup that could not be stopped (R-PROC-19),
ends the run. ``report`` makes the lines, ending with the supported set
when a check refused, and the exit status: 1 if any refused, else 0.

**Left for the installer** (the spec's Order of work, item 8): a
product's packages per family (``Program.package`` is one name); and the
certificate authorities' bundle per family (``layout.CA_BUNDLE``, which
the endpoint checks and every download give curl, is Debian's; the RHEL
family's is ``/etc/pki/tls/certs/ca-bundle.crt``).

``CheckHost`` is the run of ``--check-host`` (HT-R-036): it takes no
lock, writes no log, asks nothing and changes nothing; the only server
it contacts is each endpoint the product names, once, for its answer's
headers. Given a product's update policy, it then prints the one the
timer would use (*Proposed, #3639*), which is information and no check.
``calls`` names every program call the checks make, and ``ZONE_CALL``
the one the policy may add, so a product's check of every call can let
through those and no other. Pure logic over
the ``durable`` store and ``look`` (a run's ``plain_run``) it is given,
so all of it is tested against the fake host.
"""

import datetime
import re
import stat
from dataclasses import dataclass

from . import download, flow, policy
from .layout import (
    CA_BUNDLE,
    OS_RELEASE,
    OS_RELEASE_FALLBACK,
    SELINUX_CONFIG,
    SELINUX_ENFORCE,
    SSH,
    SSHD,
    SSHD_RUN,
    SYSTEMD_BOOTED,
    TIMEDATECTL,
    product_dirs,
)
from .output import reason, shown
from .supervise import Call, Interrupted, Unfinished, program_answer


@dataclass(frozen=True)
class Family:
    """What is alike across a family of releases (Debian's, which Ubuntu
    is in, or the RHEL family): how to install Python's standard modules
    there, how to turn SELinux off (HT-R-003), the packages OpenSSH's
    client and server come in, and how to start the SSH server."""

    modules: str
    selinux_off: str
    openssh: str
    ssh_start: str


@dataclass(frozen=True)
class Release:
    """One release of the supported set.

    ``os_id`` and ``version`` are os-release's ``ID`` and ``VERSION_ID``,
    matched exactly (``matches``); ``distribution`` is how messages name
    the distribution ("Ubuntu"), and ``name`` the release ("Ubuntu
    24.04"); ``end`` is the vendor's free support end (P-18), an ISO
    date; ``family`` names its ``FAMILIES`` entry. With ``minors``, a
    ``VERSION_ID`` of ``version``, a dot and digits (RHEL's "10.1") is
    this release too. ``unconfirmed`` is what the spec's table still
    marks "to confirm" or as an estimate, until a real image of the
    release confirms it (P-2e): empty once nothing is.
    """

    os_id: str
    version: str
    distribution: str
    end: str
    family: str
    minors: bool = False
    unconfirmed: str = ""

    @property
    def name(self):
        """The release as messages name it ("Ubuntu 24.04")."""
        return f"{self.distribution} {self.version}"

    def matches(self, os_id, version_id):
        """Whether os-release's ``ID`` and ``VERSION_ID`` are this
        release's (HT-R-001): the ``ID`` exactly, and the ``VERSION_ID``
        exactly, or, with ``minors``, as the major release followed by a
        minor ("10.1"), never anything else after it."""
        if os_id != self.os_id or not isinstance(version_id, str):
            return False
        if version_id == self.version:
            return True
        minor = re.escape(self.version) + r"\.[0-9]+"
        return self.minors and re.fullmatch(minor, version_id) is not None


FAMILIES = {
    "debian": Family(
        modules="sudo apt-get install python3 libpython3-stdlib",
        selinux_off=f"set SELINUX=disabled in {SELINUX_CONFIG}, then reboot",
        openssh="the openssh-client and openssh-server packages",
        ssh_start="sudo systemctl start ssh",
    ),
    # RHEL, Rocky Linux and AlmaLinux: the configuration file alone no
    # longer turns SELinux off there, so the kernel's argument does
    # (HT-R-003); the SSH client's package and the server's unit are
    # named otherwise than Debian's.
    "rhel": Family(
        modules="sudo dnf install python3 python3-libs",
        selinux_off="sudo grubby --update-kernel ALL --args selinux=0, then reboot",
        openssh="the openssh-clients and openssh-server packages",
        ssh_start="sudo systemctl start sshd",
    ),
}

# The spec's supported set, its table checked 2026-12-15: each release's
# free support end (P-18), and what is still to confirm on a real image.
UBUNTU_2404 = Release("ubuntu", "24.04", "Ubuntu", "2029-05-31", "debian")
UBUNTU_2604 = Release(
    "ubuntu",
    "26.04",
    "Ubuntu",
    "2031-05-29",
    "debian",
    unconfirmed="its host Python (3.13 or newer) and OpenSSH (10.x)",
)
# Debian publishes no end until the next release is out: three years
# after 13's release of 2025-08-09, as endoflife.date estimates it.
DEBIAN_13 = Release(
    "debian",
    "13",
    "Debian",
    "2028-08-09",
    "debian",
    unconfirmed="its end date, an estimate",
)
_RHEL_KEX = "its post-quantum key exchange under the system crypto policy"
RHEL_10 = Release(
    "rhel", "10", "RHEL", "2030-05-31", "rhel", minors=True, unconfirmed=_RHEL_KEX
)
ROCKY_10 = Release(
    "rocky",
    "10",
    "Rocky Linux",
    "2030-05-31",
    "rhel",
    minors=True,
    unconfirmed=_RHEL_KEX,
)
ALMA_10 = Release(
    "almalinux",
    "10",
    "AlmaLinux",
    "2030-05-31",
    "rhel",
    minors=True,
    unconfirmed=_RHEL_KEX,
)
SUPPORTED = (UBUNTU_2404, UBUNTU_2604, DEBIAN_13, RHEL_10, ROCKY_10, ALMA_10)

# The machines the tools run on: x86_64 (arm64 later, #2958).
MACHINES = ("x86_64",)
# A release's end is warned of from this many days before it (P-2d).
WARN_DAYS = 90
# The hybrid post-quantum key exchanges, any of which counts (HT-R-004):
# the operator tools' list (tools/stewardship-ops/ssh-kex.sh), which a
# test holds this one to.
KEX = (
    "mlkem768x25519-sha256",
    "sntrup761x25519-sha512",
    "sntrup761x25519-sha512@openssh.com",
)
# Each ParishKit product whose tools may be on a server: how messages
# name it and the container runtime it runs on (P-1, until Stewardship
# moves to Podman, #3231). Docker beside Podman is refused (P-14). Each
# release carries this table, so a release built before #3231 still
# says Stewardship runs on Docker: that change must also read the other
# product's runtime from the host, or an older Sync updater would refuse
# a server both products may then share (#3231, the engine's #3528).
PRODUCTS = {"sync": ("Sync", "podman"), "stewardship": ("Stewardship", "docker")}
# What each program of the host's own is asked: OpenSSH's client and
# server their key exchanges, and systemd whether the clock is kept
# synchronized.
SSH_ASKED = ("-Q", "kex")
SSHD_ASKED = ("-T",)
CLOCK_ASKED = ("show", "--property=NTPSynchronized", "--value")
# What systemd is asked for the server's own time zone (the IANA name
# ``/etc/localtime`` links to), for the update policy's default window
# (P-6), and that call whole. The shared file layer reads no link, so
# systemd says it.
ZONE_ASKED = ("show", "--property=Timezone", "--value")
ZONE_CALL = (str(TIMEDATECTL), *ZONE_ASKED)
# What systemctl is asked of a program's service (``Program.service``),
# which starts nothing, and its two answers that the service does not
# run: not active, and no such unit (systemctl(1), Exit status).
SERVICE_ASKED = "is-active"
NOT_RUNNING = (3, 4)
# A version as the checks compare it: numbers and dots, nothing else.
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*")

# The most of os-release that is read (Ubuntu's is under 1 KiB), and of
# SELinux's mode.
OS_RELEASE_LIMIT = 64 * 1024
SELINUX_LIMIT = 16
# A lookup's limit and its grace, in seconds: each ends at once on a
# healthy host, and a stuck one must not hold the check up for long.
LIMIT = 30
GRACE = 5.0

PASS, WARN, REFUSE = "ok", "warning", "refused"


@dataclass(frozen=True)
class Finding:
    """What one check found: its name, its verdict (``PASS``, ``WARN`` or
    ``REFUSE``) and its words, which for a warning or a refusal say what
    was found, why it matters and what to do (HT-R-002)."""

    check: str
    verdict: str
    text: str


@dataclass(frozen=True)
class Program:
    """A program a product's tools run: its path, the package that
    installs it, and why the tools need it.

    With ``version`` (the arguments that make it print its version), a
    line of its answer must match ``pattern`` whole (the first that does
    counts: a call's output holds its warnings too); if ``pattern`` has a
    group, that group is its version, numbers and dots (``VERSION``;
    anything else is a version that could not be read), which must be at
    least one of ``floors`` (``accepted``), as ``wanted`` says in words.
    Each floor is a tuple of ints, checked when the ``Program`` is made.

    With ``service`` (systemctl's path, as the product's table has it,
    and a unit), it is asked only while that unit runs, since asking
    could start it; it is refused otherwise.

    ``silent`` is what to do when it runs but does not answer, if not to
    install it again, and ``note`` is what else to know before another
    version of it is installed.

    Without ``version``, the program is looked at, never run: anything
    at its path counts, a link included, whatever it points at. A
    product that must know a link's target runs (an alternatives link,
    as ``/usr/sbin/iptables`` is) gives version arguments and a pattern
    such as ``.+``, so the program is started and must answer.

    ``name`` is what messages call it, when its path's last part is not
    enough (a plugin asked through its program: "docker compose").
    """

    path: object
    package: str
    why: str
    version: tuple = ()
    pattern: str = ""
    floors: tuple = ()
    wanted: str = ""
    name: str = ""
    service: tuple = ()
    silent: str = ""
    note: str = ""

    @property
    def label(self):
        """What messages call it: ``name``, or its path's last part."""
        return self.name or self.path.name

    def __post_init__(self):
        """Refuse (``TypeError``) floors that are not tuples of ints, so
        a version is compared by number, never as text."""
        for floor in self.floors:
            if not (
                type(floor) is tuple
                and floor
                and all(type(part) is int for part in floor)
            ):
                raise TypeError(f"{self.path}: a floor is a tuple of ints: {floor!r}")


@dataclass(frozen=True)
class Needs:
    """What a product's tools rely on beyond the platform: its key in
    ``PRODUCTS``'s form (``stewardship``, as HT-R-018 names it, though a
    product the table lacks is checked against all of it), the container
    runtime it runs on (``docker`` or ``podman``), the releases its tools
    support (from ``SUPPORTED``), its ``Program``s and the HTTPS
    endpoints it reaches (an update's release list, its downloads, its
    images and its signatures' services).

    No redirect is followed when an endpoint is asked (``reach``), so
    the product names every host an update reaches, each host a download
    is redirected to as well (GitHub's release downloads go to
    ``release-assets.githubusercontent.com``, GHCR's blobs to
    ``pkg-containers.githubusercontent.com``): each is checked under the
    downloads' own TLS and proxy rules, and a firewall that blocks one
    of them is named. A host the product leaves out, its module says why."""

    product: str
    runtime: str
    releases: tuple
    programs: tuple = ()
    endpoints: tuple = ()


def runtime_words(releases):
    """What a tool's ``runtime`` checks say of ``releases``, the releases
    its product supports: the set in words ("Ubuntu 24.04"), and how to
    install Python's standard modules there ("On Ubuntu, install them
    with: ..."), as the two strings ``build.Tool.platform`` takes."""
    supported = " or ".join(release.name for release in releases)
    distributions = " or ".join(
        dict.fromkeys(release.distribution for release in releases)
    )
    commands = " or ".join(
        dict.fromkeys(FAMILIES[release.family].modules for release in releases)
    )
    return supported, f"On {distributions}, install them with: {commands}"


def calls(needs):
    """The argument list of every call the checks make for ``needs``:
    the host's own programs asked, systemd for each service, each of the
    product's programs whose version is asked, and curl for each
    endpoint. A product's check of every call refuses any other while
    ``--check-host`` runs."""
    asked = [(SSH, SSH_ASKED), (SSHD, SSHD_ASKED), (TIMEDATECTL, CLOCK_ASKED)]
    asked += [(one.path, one.version) for one in needs.programs if one.version]
    for systemctl, unit in (one.service for one in needs.programs if one.service):
        asked.append((systemctl, (SERVICE_ASKED, unit)))
    lookups = {(str(path), *arguments) for path, arguments in asked}
    reached = {download.reach_call("reaching", url).argv for url in needs.endpoints}
    return frozenset(lookups | reached)


def supported_set(releases):
    """The supported set in words, for a refusal (HT-R-002): each release
    with its end, the machine and the other requirements."""
    named = ", ".join(f"{r.name} (supported until {r.end})" for r in releases)
    return (
        f"{named}, on {' or '.join(MACHINES)}, booted with systemd, with "
        "SELinux not enforcing, and with an OpenSSH that offers a "
        "post-quantum key exchange"
    )


def _lookup(what, program, *arguments):
    """A bounded lookup by ``program``, in the base environment alone."""
    return Call(what, (str(program), *arguments), LIMIT, GRACE, env=())


def _text(result):
    """What a lookup wrote, as text."""
    return (result.output or b"").decode("utf-8", "replace")


def _missing(store, path):
    """Why nothing runnable is at ``path``, or None if something is: a
    file, or a link (as ``/usr/sbin/iptables`` is, through the
    alternatives); what cannot be looked at says why."""
    try:
        found = store.lstat(path)
    except FileNotFoundError:
        return "is not installed"
    except OSError as error:
        return f"could not be looked at ({reason(error)})"
    if stat.S_ISREG(found.st_mode) or stat.S_ISLNK(found.st_mode):
        return None
    return "is not a program"


def architecture(machine):
    """The machine, as the kernel names it (``Host.machine``)."""
    if machine in MACHINES:
        return Finding("Machine", PASS, shown(machine))
    return Finding(
        "Machine",
        REFUSE,
        f"This host is {shown(machine)}. ParishKit's host tools and images "
        f"are built for {' or '.join(MACHINES)} only (arm64 is to come, "
        "#2958). Use an x86_64 host.",
    )


def systemd(store):
    """systemd as PID 1: its runtime directory is there (sd_booted(3))."""
    try:
        booted = stat.S_ISDIR(store.lstat(SYSTEMD_BOOTED).st_mode)
    except OSError:
        booted = False
    if booted:
        return Finding("systemd", PASS, "systemd runs this host")
    return Finding(
        "systemd",
        REFUSE,
        f"This host was not started by systemd ({SYSTEMD_BOOTED} is not a "
        "directory). The tools run the product and its updates as systemd "
        "units and timers. Use a host started by systemd: a supported "
        "release, not a container.",
    )


def assignments(data):
    """The ``NAME=value`` lines of an os-release file's bytes, as a dict;
    a value's one pair of quotes is dropped (os-release(5)), and a later
    line of a name replaces an earlier, as in the shell it is written
    for."""
    found = {}
    for line in data.decode("utf-8", "replace").splitlines():
        name, equals, value = line.strip().partition("=")
        if not equals:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[name] = value
    return found


def os_release(store):
    """os-release's assignments: ``/etc/os-release``'s when it is a
    regular file, else its fallback's (os-release(5)); ``ValueError``
    says why neither can be read.

    On Ubuntu the first is a link to the second, and no read follows a
    link, so the fallback is the file read there. A regular file that
    cannot be read whole is never passed over for another that might say
    otherwise.
    """
    for path in (OS_RELEASE, OS_RELEASE_FALLBACK):
        try:
            if not stat.S_ISREG(store.lstat(path).st_mode):
                continue
            return assignments(store.read(path, OS_RELEASE_LIMIT))
        except FileNotFoundError:
            continue
        except OSError as error:
            raise ValueError(f"{path} cannot be read: {reason(error)}") from None
    raise ValueError(f"neither {OS_RELEASE} nor {OS_RELEASE_FALLBACK} is a file")


def distribution(store, releases):
    """The release, from os-release's ``ID`` and ``VERSION_ID``, matched
    exactly against ``releases`` (HT-R-001); return its ``Finding`` and
    the ``Release`` (None if it is none of them)."""
    try:
        found = os_release(store)
    except ValueError as error:
        system = f"a system that could not be identified ({error})"
    else:
        for release in releases:
            if release.matches(found.get("ID"), found.get("VERSION_ID")):
                return Finding("Release", PASS, release.name), release
        name = shown(found.get("ID") or "an unnamed system")
        system = f"{name} {shown(found.get('VERSION_ID') or '(no version)')}"
    names = " or ".join(release.name for release in releases)
    return Finding(
        "Release",
        REFUSE,
        f"This host is {system}. The tools are built and tested for {names} "
        "only, and on another release a step can fail half-way. Use a host "
        f"running {names}.",
    ), None


def end_of_life(release, now, here=True):
    """The release's free support end (P-18), by the host's clock
    (``now``, seconds since the epoch): warned of from ``WARN_DAYS``
    before it. After it, a host where the product is installed (``here``)
    is only warned, since the updater goes on updating it (P-2d); any
    other is refused (HT-R-005)."""
    today = datetime.datetime.fromtimestamp(int(now), datetime.UTC).date()
    end = datetime.date.fromisoformat(release.end)
    left = (end - today).days
    if left > WARN_DAYS:
        return Finding("End of support", PASS, f"{release.name} until {release.end}")
    if left < 0 and not here:
        return Finding(
            "End of support",
            REFUSE,
            f"{release.name}'s free support from its vendor ended on {release.end}, "
            "so the host's own security fixes have stopped, and no product is "
            "newly installed on it. Use a host whose release is still supported.",
        )
    when = (
        f"ended on {release.end}"
        if left < 0
        else f"ends on {release.end}, in {left} days"
    )
    return Finding(
        "End of support",
        WARN,
        f"{release.name}'s free support from its vendor {when}. ParishKit's "
        "updates go on, but the host's own security fixes stop. Move the "
        "product to a release that is still supported.",
    )


def _family_words(release, pick, joiner):
    """The words ``pick`` takes from ``release``'s ``Family``, or, when
    the release is unknown, from every family, each once, joined."""
    families = [FAMILIES[release.family]] if release else FAMILIES.values()
    return joiner.join(dict.fromkeys(pick(family) for family in families))


def selinux(store, release):
    """SELinux (HT-R-003): not enabled passes; enforcing is refused, with
    the steps for ``release``'s family (or every family's, if the release
    is unknown); permissive is warned of (P-2b)."""
    steps = _family_words(release, lambda family: family.selinux_off, "; or ")
    try:
        mode = store.read(SELINUX_ENFORCE, SELINUX_LIMIT).strip()
    except FileNotFoundError:
        return Finding("SELinux", PASS, "not enabled")
    except (OSError, ValueError) as error:
        found = reason(error) if isinstance(error, OSError) else str(error)
        mode, why = None, f"{SELINUX_ENFORCE} could not be read ({found})"
    if mode == b"0":
        return Finding(
            "SELinux",
            WARN,
            "SELinux is in permissive mode, which only logs. It is allowed "
            "for now (P-2b); if testing finds that it causes problems, it "
            f"will be refused as enforcing mode is. To turn it off: {steps}.",
        )
    if mode is not None:
        why = (
            "SELinux is enforcing"
            if mode == b"1"
            else f"SELinux's mode could not be read ({shown(mode.decode('latin-1'))})"
        )
    return Finding(
        "SELinux",
        REFUSE,
        f"{why}. The tools are not built or tested for it, and a denied "
        f"step would stop an update half-way. To turn it off: {steps}.",
    )


def _kex(store, look, program, arguments, read):
    """The key exchanges one OpenSSH program lists, read from its answer
    by ``read``, as ``(names, None, False)``; or ``(None, why, failed)``
    when they could not be found, ``failed`` true when the program ran
    and would not say."""
    missing = _missing(store, program)
    if missing:
        return None, f"{program} {missing}", False
    what = f"asking {program.name} for its key exchanges"
    try:
        result = look(_lookup(what, program, *arguments))
    except OSError as error:
        return None, f"{program} could not be run ({reason(error)})", False
    status, said = program_answer(result, program.name)
    if status != 0:
        return None, f"{program.name} {' '.join(arguments)} failed ({said})", True
    return read(_text(result)), None, False


def _server_kex(text):
    """The ``kexalgorithms`` line of ``sshd -T``'s answer, as names; an
    answer without one gives none."""
    for line in text.splitlines():
        key, _, value = line.strip().partition(" ")
        if key.lower() == "kexalgorithms":
            return value.split(",")
    return []


def post_quantum(store, look, release):
    """OpenSSH's post-quantum key exchange (HT-R-004, P-2c): both what
    the client knows (``ssh -Q kex``) and what the server offers
    (``sshd -T``) must list one of ``KEX``. The steps are for
    ``release``'s family (or every family's, if the release is unknown).

    A server that is installed but will not say (``sshd -T`` exits
    non-zero) most often lacks its privilege separation directory,
    ``SSHD_RUN``, which the SSH service makes when it starts: so the
    refusal then also says to start it."""
    sides = (
        ("ssh -Q kex", _kex(store, look, SSH, SSH_ASKED, str.split)),
        ("sshd -T", _kex(store, look, SSHD, SSHD_ASKED, _server_kex)),
    )
    wrong, unsaid = [], False
    for name, (found, why, failed) in sides:
        unsaid = unsaid or failed
        if why is not None:
            wrong.append(shown(why))
        elif not set(found) & set(KEX):
            wrong.append(f"{name} lists none of {', '.join(KEX)}")
    if not wrong:
        return Finding("Post-quantum SSH", PASS, "ssh and sshd offer one")
    packages = _family_words(release, lambda family: family.openssh, ", or ")
    starts = _family_words(release, lambda family: family.ssh_start, " or ")
    start = (
        f" If OpenSSH is installed but the server cannot say (as when {SSHD_RUN}, "
        "which the SSH service makes when it starts, is missing), start the "
        f"SSH server ({starts}), then run the check again."
        if unsaid
        else ""
    )
    return Finding(
        "Post-quantum SSH",
        REFUSE,
        f"{'; '.join(wrong)}. ParishKit requires a host whose OpenSSH offers "
        "a post-quantum key exchange, so sessions recorded today stay "
        "private against a future quantum computer. Install OpenSSH 8.9 or "
        f"newer ({packages}), and keep one of those names in the server's "
        f"KexAlgorithms.{start}",
    )


def other_products(store, product, ours):
    """Another ParishKit product's tools on this server (P-14), found by
    their state or configuration directory (HT-R-018; their units are
    not looked for, P-14): a warning, since one product per server is
    advised, or a refusal when one runs on Docker and the other on
    Podman (``ours`` is this product's container runtime)."""
    found = []
    for other, (name, theirs) in PRODUCTS.items():
        if other == product:
            continue
        here = [str(path) for path in product_dirs(other) if _present(store, path)]
        if here:
            found.append((name, theirs, here))
    if not found:
        return Finding("Other products", PASS, "no other ParishKit product here")
    clash = [(name, theirs) for name, theirs, _ in found if theirs != ours]
    named = "; ".join(f"{name}'s tools ({', '.join(here)})" for name, _, here in found)
    if clash:
        return Finding(
            "Other products",
            REFUSE,
            f"This server has {named}. "
            f"{' and '.join(name for name, _ in clash)} runs on "
            f"{' and '.join(theirs for _, theirs in clash)} and this product "
            f"on {ours}: Docker's firewall rules can break Podman's "
            "networking, so they never share a server (P-14; #3231 moves "
            "Stewardship to Podman). Put each product on a server of its own.",
        )
    return Finding(
        "Other products",
        WARN,
        f"This server has {named}. Products may share a server, but one "
        "product per server is advised.",
    )


def _present(store, path):
    """Whether anything is at ``path``; what cannot be looked at counts as
    there."""
    try:
        store.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def accepted(version, floors):
    """Whether ``version`` (numbers) is at least the newest of ``floors``,
    or at least one of the same major version: a fix backported to an
    older series (as Docker's for CVE-2024-29018 was to 25 and 23).

    Each is padded with zeros to the longest's length first, so 1.7 is
    1.7.0: Python compares tuples of different lengths as text compares
    words, and ``(1, 7) < (1, 7, 0)``."""
    if not floors:
        return True
    width = max(len(numbers) for numbers in (version, *floors))
    version, *floors = (
        tuple(numbers) + (0,) * (width - len(numbers)) for numbers in (version, *floors)
    )
    return version >= max(floors) or any(
        version[0] == floor[0] and version >= floor for floor in floors
    )


def stopped(look, needed):
    """Why ``needed``'s service is not known to run, or None if it runs."""
    systemctl, unit = needed.service
    what = f"asking whether {unit} runs"
    result = look(_lookup(what, systemctl, SERVICE_ASKED, unit))
    status, said = program_answer(result, "systemctl")
    if status == 0:
        return None
    if status in NOT_RUNNING:
        state = shown(_text(result).strip()) or "not active"
        return f"{needed.path.name} is not running ({unit} is {state})"
    return f"Whether {needed.path.name} runs could not be told ({said})"


def _version(needed, text):
    """The first line of ``text`` that ``needed`` accepts, as ``(line,
    its version)``, the version None if the pattern has no group; or None.
    A group that caught anything but numbers and dots (a distribution's
    suffix, a pattern too wide) is no version, never an error that would
    lose the other checks' findings."""
    for line in text.splitlines():
        matched = re.fullmatch(needed.pattern, line.strip())
        if matched and not matched.groups():
            return line.strip(), None
        if matched and VERSION.fullmatch(matched[1] or ""):
            return line.strip(), matched[1]
    return None


def installed(store, look, needed):
    """One of the product's programs (``Program``): there, its service
    running, and, if its version is asked, at one it accepts. Each way to
    fail says what to do about that one (HT-R-002)."""
    name = needed.label
    missing = _missing(store, needed.path)
    if missing:
        return Finding(
            name,
            REFUSE,
            f"{needed.path} {missing}. {needed.why} Install the "
            f"{needed.package} package.",
        )
    if not needed.version:
        return Finding(name, PASS, str(needed.path))
    why = stopped(look, needed) if needed.service else None
    if why:
        return Finding(
            name,
            REFUSE,
            f"{why}. {needed.why} Start it (sudo systemctl start "
            f"{needed.service[1]}), which also starts what ran in it before, "
            "then run the check again.",
        )
    try:
        result = look(
            _lookup(f"asking {name} for its version", needed.path, *needed.version)
        )
        status, said = program_answer(result, name)
    except OSError as error:
        status, said = None, f"{needed.path} could not be run: {reason(error)}"
    if status != 0:
        again = f"Install the {needed.package} package, or reinstall it if it is there."
        return Finding(
            name,
            REFUSE,
            f"{name} did not answer when asked for its version ({said}). "
            f"{needed.why} {needed.silent or again}",
        )
    note = f" {needed.note}" if needed.note else ""
    read = _version(needed, _text(result))
    if read is None:
        answer = shown(" ".join(_text(result).split())) or "nothing"
        return Finding(
            name,
            REFUSE,
            f"{name} answered {answer}, but {needed.wanted} is needed. "
            f"{needed.why} Install a released version of the {needed.package} "
            f"package.{note}",
        )
    line, found = read
    if found is None:
        return Finding(name, PASS, shown(line))
    if accepted(tuple(int(part) for part in found.split(".")), needed.floors):
        return Finding(name, PASS, f"{name} {found}")
    return Finding(
        name,
        REFUSE,
        f"{name} is {found}, but {needed.wanted} is needed. {needed.why} "
        f"Upgrade the {needed.package} package.{note}",
    )


def clock(store, look):
    """The clock, kept synchronized (systemd's ``NTPSynchronized``, which
    any time service sets): signatures and certificates are checked
    against it, and updates run in their window by it."""
    why = (
        "Signatures and certificates are checked against the clock, and "
        "updates run in their window by it. Turn on time synchronization "
        "(sudo timedatectl set-ntp true), and check that the time service "
        "reaches its servers."
    )
    missing = _missing(store, TIMEDATECTL)
    if missing:
        return Finding("Clock", REFUSE, f"{TIMEDATECTL} {missing}. {why}")
    call = _lookup(
        "asking systemd whether the clock is synchronized",
        TIMEDATECTL,
        *CLOCK_ASKED,
    )
    try:
        result = look(call)
    except OSError as error:
        found = f"{TIMEDATECTL} could not be run ({reason(error)})"
        return Finding("Clock", REFUSE, f"{found}. {why}")
    status, said = program_answer(result, TIMEDATECTL.name)
    answer = _text(result).strip()
    if status == 0 and answer == "yes":
        return Finding("Clock", PASS, "synchronized")
    if status == 0 and answer == "no":
        # chrony tells the kernel, where systemd reads it, only with
        # rtcsync; stock configurations have it, an edited one may not.
        found = (
            "The clock is not synchronized (with chrony, keep rtcsync in its "
            "configuration, or systemd never sees it synchronized)"
        )
    else:
        if status == 0:
            said = f"it answered {shown(answer) or 'nothing'}"
        found = f"Whether the clock is synchronized could not be told ({said})"
    return Finding("Clock", REFUSE, f"{found}. {why}")


def host_zone(look):
    """The server's own time zone as systemd names it, or None when it
    cannot say (the default window is then in UTC, P-6)."""
    asking = "asking systemd for this server's time zone"
    try:
        result = look(_lookup(asking, TIMEDATECTL, *ZONE_ASKED))
    except OSError:
        return None
    status, _ = program_answer(result, TIMEDATECTL.name)
    return (_text(result).strip() or None) if status == 0 else None


def update_policy(store, look, where, files, loaded=None):
    """The update policy in force (``policy.read``), the default in the
    server's own zone, which is asked only when the default is what is
    used; ``loaded`` is one already read without the zone. The timer's run
    and ``--check-host`` both read it here, so the check prints what the
    timer would use."""
    if loaded is None:
        loaded = policy.read(store, where, files)
    if loaded.source != policy.DEFAULT or loaded.policy is None:
        return loaded
    return policy.read(store, where, files, host_zone(look))


def reach(look, url):
    """One HTTPS endpoint the product reaches: any HTTP answer to a
    request for its headers (``download.reach_call``) counts, a 4xx or a
    5xx too, since the question is whether the host reaches it. No
    redirect is followed: the product names each host (``Needs``)."""
    try:
        result = look(download.reach_call(f"reaching {url}", url))
    except OSError as error:
        return Finding(
            url,
            REFUSE,
            f"curl could not be run ({reason(error)}). Install the curl "
            "package, or reinstall it if it is there.",
        )
    status, said = program_answer(result, "curl")
    code = (download.answer(result.output) or (b"", "000"))[1]
    if status == 0 and code != "000":
        return Finding(url, PASS, f"answered HTTP {code}")
    if status == 6:
        why = "this host could not resolve its name; check its DNS settings"
    elif status == 7:
        why = (
            "this host could not connect to it; check that it reaches the "
            "internet over HTTPS directly (the tools use no proxy)"
        )
    elif status == 28:
        why = f"it did not answer within {download.REACH_TIME} s"
    elif status in download.TLS:
        why = (
            "the secure (TLS) connection failed, or its certificate is not one "
            f"this host's certificate authorities ({CA_BUNDLE}) trust, as when "
            "a proxy or firewall intercepts HTTPS"
        )
    else:
        why = f"it gave no answer ({said})"
    return Finding(
        url,
        REFUSE,
        f"Could not reach it: {why}. An update needs this address: ask "
        "whoever runs the network to allow it.",
    )


def _checked(name, check, *arguments):
    """Run one check; an error of its own (a bad value, a lookup that
    could not be watched) is that check's refusal, so every other check
    still runs and is said. An interrupt, or a lookup left running that
    could not be stopped (``Unfinished``, R-PROC-19), ends the run."""
    try:
        return check(*arguments)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        return Finding(
            name,
            REFUSE,
            f"The check could not be made ({shown(str(error))}), so this host "
            "is not known to pass it. Fix what it names and run the check "
            "again; if it names nothing on this host, report it as a fault "
            "of the tools.",
        )


def _row(store):
    """The host's row of the whole supported set, or None: on a host
    outside a product's own releases, it only picks the family whose
    steps the SELinux and SSH checks give (HT-R-003), so that an Ubuntu
    26.04 host gets Debian's steps alone; a host in no row, or one whose
    release cannot be read (its refusal is the Release check's), gets
    every family's. Like ``_checked``, only an interrupt or a lookup
    left running goes on (``distribution`` runs neither)."""
    try:
        return distribution(store, SUPPORTED)[1]
    except (Interrupted, Unfinished):
        raise
    except Exception:
        return None


def findings(store, look, now, machine, needs, here=True):
    """Every check's ``Finding``, in HT-R-001's order, then the product's
    (its programs, the clock, its endpoints). Each runs whatever the
    others found (``_checked``); the end date only once the release is
    known, judged by whether the product is installed (``here``)."""
    found = [
        Finding("Linux, Python, root", PASS, "checked before this tool started"),
        _checked("Machine", architecture, machine),
        _checked("systemd", systemd, store),
    ]
    # distribution gives its finding and the release; a refusal of its
    # own (``_checked``'s) is a finding alone, with no release known.
    release_found = _checked("Release", distribution, store, needs.releases)
    release = None
    if not isinstance(release_found, Finding):
        release_found, release = release_found
    found.append(release_found)
    if release is not None:
        found.append(_checked("End of support", end_of_life, release, now, here))
    family = release or _row(store)
    found += [
        _checked("SELinux", selinux, store, family),
        _checked("Post-quantum SSH", post_quantum, store, look, family),
        _checked("Other products", other_products, store, needs.product, needs.runtime),
    ]
    found += [
        _checked(needed.label, installed, store, look, needed)
        for needed in needs.programs
    ]
    found.append(_checked("Clock", clock, store, look))
    found += [_checked(url, reach, look, url) for url in needs.endpoints]
    return found


def report(found, releases, what="check"):
    """The report's lines, each finding's (its verdict, its check and its
    words), then the outcome, and the exit status: 1 if any check
    refused, saying the supported set (HT-R-002), else 0. ``what`` is what
    each check is called when all passed."""
    lines = [f"{finding.verdict}: {finding.check}: {finding.text}" for finding in found]
    refused = sum(finding.verdict == REFUSE for finding in found)
    warned = sum(finding.verdict == WARN for finding in found)
    if refused:
        lines.append(
            f"{refused} of {len(found)} checks refused this host. ParishKit's "
            f"host tools support {supported_set(releases)}. Nothing was changed."
        )
        return lines, 1
    also = f", {warned} with a warning" if warned else ""
    lines.append(f"Every {what} passed{also}. Nothing was changed.")
    return lines, 0


class CheckHost(flow.Run):
    """``--check-host`` (HT-R-036): every check, each result said at the
    terminal, and the exit status ``report`` gives.

    A ``flow.Run`` for its supervisor's handlers, its saying what ends it
    and its cleanup; but it takes no lock and writes no log
    (``flow.Unlogged``), since it changes nothing. ``needs`` are the
    product's (``Needs``), and ``updates`` its update policy's file
    (``policy.Place``) and the updater's own files
    (``layout.StateFiles``, for its last good copy), or None for a
    product with no policy, which prints none.
    """

    def __init__(
        self, layout, host, supervisor, launcher, needs, updates=None, **streams
    ):
        super().__init__(layout, host, supervisor, launcher, **streams)
        self.needs, self.updates = needs, updates

    def open_log(self):
        """No log: the check changes nothing."""
        return flow.Unlogged()

    def installed(self):
        """Whether the product counts as installed, for an ended release
        (``end_of_life``): always, unless a tool says otherwise (the
        installer's)."""
        return True

    def go(self):
        """Run every check and say each result; return the status."""
        host = self.host
        found = findings(
            *(self.store, self.plain_run, host.now(), host.machine(), self.needs),
            here=self.installed(),
        )
        lines, status = report(found, self.needs.releases)
        for line in lines:
            self.say(line)
        # Read only now: what ends the run here loses no check's result.
        for line in self.policy_lines():
            self.say(line)
        return status

    def policy_lines(self):
        """The update policy in force, in words (``policy.described``), and
        nothing for a product without one (*Proposed, #3639*). It only
        informs: whatever it finds, an error of its own included, the
        checks' result stands. An interrupt, or a lookup that could not be
        stopped, ends the run, as in ``_checked``. It never calls
        ``policy.keep``, which writes."""
        if self.updates is None:
            return []
        try:
            loaded = update_policy(self.store, self.plain_run, *self.updates)
            timer = f"parishkit-{self.needs.product}-update.timer"
            return policy.described(loaded, self.updates[0], timer)
        except (Interrupted, Unfinished):
            raise
        except Exception as error:
            return [
                f"warning: The update policy could not be read "
                f"({shown(str(error))}), so this check cannot say whether updates "
                "install by themselves. The result of the checks above stands."
            ]
