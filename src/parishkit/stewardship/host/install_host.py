"""Whether Stewardship can be installed on this server, and what runs there
(host-tooling spec, Stewardship, #3662).

``host_checks`` and ``running_release`` are two of the shared installer's
hooks (``hosttools.install``). Both only look: they change nothing, start
nothing and contact no other server. ``CALLS`` is every call they make, but
for two of the shared modules' own: dpkg's list of packages, and Docker's
version.

**A site comes first.** On a new server ``host_checks`` looks for one before
anything else, since the file that records it, ``state.json``, may be lost.
If it finds any sign, or cannot tell, it says that alone: the advice of its
other checks (free port 80, remove these packages) would take that site down.

**Docker is asked only while it runs.** Any question to a stopped one starts
it, by its socket, and the site with it, so systemd is asked first.

**A site set up too early.** A new site can be used a little before its
install is recorded. So an unfinished install goes on although its site is in
use, if the site's own record has this install's ID (``set_up``, #3681).
"""

import contextlib
import dataclasses
import ipaddress
import re

from parishkit.hosttools import distro, jsondata, layout, platforms, questions, records
from parishkit.hosttools.durable import Untrusted, unopened_file
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.install_steps import MARK, NEW, REPAIR, UNFINISHED
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import program_answer

from . import before, docker, needs, paths, release

# The Compose project the installer gives a site, and its database's name.
PROJECT, DATABASE = "parishkit-stewardship", "stewardship"
# Services no other application is likely to have, which find a site whose
# project has another name; and the cron lines of a site's backups, which
# run the last two.
OWN_SERVICES = ("mail-dispatch", "backup-worker", "backup-uploader")
BACKUP_LINE = re.compile(rf"\s*[^#\s].*\b(?:{'|'.join(OWN_SERVICES[1:])})\b")
# cron reads no file of its directory whose name has another character.
CRON_NAME = re.compile(r"[A-Za-z0-9_-]+")
CRON_LIMIT = 1024 * 1024
# What provisioning leaves in the runtime root: as it begins, and once done.
MARKERS = (".stewardship-provisioning.json", ".stewardship-provisioned.json")

# The least a server needs, and what it should have (*Proposed, #3662*:
# to be measured on the first real installs).
GIB = 1024**3
MEMORY, ADVISED_MEMORY = 7 * GIB // 2, 7 * GIB
DISK = 20 * GIB
WEB_PORTS = ("80", "443")
# Packages that Docker's own cannot be installed beside: those Docker's
# install page for Ubuntu says to remove first.
CONFLICTS = (
    *("docker.io", "docker-compose", "docker-compose-v2", "docker-doc"),
    *("docker-buildx", "podman-docker", "containerd", "runc"),
)
# The updater's Docker, with advice for a server that is to have Docker's own
# packages (the updater's names Ubuntu's too, and a page of the repository).
ENGINE = dataclasses.replace(
    needs.DOCKER,
    package="docker-ce",
    note="To upgrade: sudo apt-get update, then sudo apt-get install --only-upgrade "
    "docker-ce docker-ce-cli containerd.io docker-buildx-plugin "
    "docker-compose-plugin. That restarts everything that runs in Docker. If the "
    "version stays the same, ask for help.",
)

# The site's fixed networks (``runtime_network.RuntimeNetwork``), and the
# ranges Docker gives its first three networks if not told otherwise.
RANGES = tuple(ipaddress.ip_network(f"172.29.{part}.0/24") for part in (240, 241, 242))
DOCKER_FIRST = tuple(map(ipaddress.ip_network, ("172.17.0.0/16", "172.18.0.0/15")))
# A route broader than this is a default one in parts, as a VPN writes it.
BROADEST = 8
# How Docker names the interface of a network it made.
BRIDGE = re.compile("br-[0-9a-f]{12}")
# The programs of a connection, as ``ss`` lists them.
PROGRAM = re.compile(r'\("([^"]*)",pid=')

_PSQL = docker.CALLS["offsite"][:-1]
_SYSTEMCTL, _ = needs.DOCKER.service
SETUP = "stewardship_setup_completion"
CALLS = {
    **{
        name: docker.CALLS[name]
        for name in ("awake", "find", "find all", "image of", "storage")
    },
    # Each container, running or not, one-offs too: its name, image, and
    # Compose project and service.
    "containers": (
        *(str(paths.DOCKER), "ps", "--all", "--no-trunc", "--format"),
        '{{.Names}}\t{{.Image}}\t{{.Label "com.docker.compose.project"}}\t'
        '{{.Label "com.docker.compose.service"}}',
    ),
    # Whether the database has its tables, then whether the setup wizard
    # was completed: the second is an error without them.
    "migrated": (*_PSQL, f"SELECT to_regclass('public.{SETUP}') IS NOT NULL"),
    "in use": (*_PSQL, f"SELECT EXISTS (SELECT 1 FROM public.{SETUP})"),
    "nftables": (str(_SYSTEMCTL), platforms.SERVICE_ASKED, "nftables.service"),
    "container": (str(paths.DETECT_VIRT), "--container"),
    "pages": (str(paths.GETCONF), "_PHYS_PAGES"),
    "page size": (str(paths.GETCONF), "PAGE_SIZE"),
    "listening": (str(paths.SS), "-Hltnp"),
    "sessions": (str(paths.SS), "-Htnp", "state", "established"),
    "routes": (str(paths.IP), "-json", "-4", "route", "show", "table", "all"),
    "addresses": (str(paths.IP), "-json", "-4", "address"),
}

ASK = "or ask for help"
# The ends of several refusals' own advice.
THEN = f"Then run the installer again, {ASK}."
MOVE = (
    "If you know what it is, move it to another place and run the installer again. If "
    "not, leave it and ask for help."
)


def host_checks(context, kind):
    """The reasons not to install on this server, or not to repair it, each
    with what to do, as its own ``advice`` where "put that right and run the
    installer again" is not enough; empty for none. What is only advised against goes to
    ``context.note``. ``kind`` is what the installer found (HT-R-013): a
    ``NEW`` server may hold no sign of a site, an ``UNFINISHED`` one no site
    already in use, unless it is that install's own, or prepared by another
    release, and a ``REPAIR`` is only kept from cutting anyone off."""
    here = records.present(context.store, paths.DOCKER)
    runs = here and awake(context)
    if kind != REPAIR:
        found = [] if here else lost_docker(context.store)
        if here and not runs:
            why = (
                "Docker is installed but not running, so what it holds cannot be "
                "known: a Stewardship site may be among it. The installer does not "
                "start Docker, because that also starts whatever ran in it before."
            )
            advice = (
                "Start it yourself (sudo systemctl start docker.service), and if it "
                "does not start, find out why (sudo systemctl status docker.service) "
                f"{ASK}. If there is no such service, an install of Docker may have "
                "stopped half-way, perhaps in an earlier run of this installer. Finish "
                "it: sudo dpkg --configure -a, then sudo apt-get install docker-ce. "
                "If nobody installed Docker here, the docker command is another "
                "program's, most likely Podman's: sudo apt-get remove podman-docker. "
                "After any of these, run the installer again."
            )
            found.append(HookFailed(why, advice=advice))
        if kind == NEW:
            found = signs(context, runs) + found
        elif not found:
            found = in_use(context, here) or other_release(context)
        if found:
            return found
    found = overlaps(context, kind, runs)
    if kind != REPAIR:
        found += other_docker(context, kind, runs) + ports(context, runs)
    if kind == NEW:
        found += minimums(context, runs)
    return found


def running_release(context):
    """The image that ``web``'s running container was made from; None when
    none runs, also because Docker is missing or stopped, which a repair
    puts right. Two of them, or another image, is a failure."""
    if not (records.present(context.store, paths.DOCKER) and awake(context)):
        return None
    found = before.runs(context, "web")
    if not found:
        return None
    if len(found) > 1:
        raise HookFailed(
            f"{len(found)} web containers of Stewardship run, not one",
            advice="See which (sudo docker ps), and stop the one that should not run. "
            f"{THEN}",
        )
    image = ask(context, "image of", "reading web's image", container=found[0])
    if not re.fullmatch(docker.FIELDS["image"], image.strip()):
        raise HookFailed(
            f"Stewardship's web container runs {shown(image.strip())}, which is no "
            "released image of Stewardship",
            advice=f"Find out who started it, {ASK}.",
        )
    return image.strip()


def ask(context, name, what, **fields):
    """What the call ``name`` of ``CALLS`` wrote; ``HookFailed`` when it
    gave no answer."""
    ended = result(context, name, what, **fields)
    if failed := docker.why(ended):
        raise HookFailed(f"{what} failed: {failed}")
    return docker.output(ended)


def result(context, name, what, **fields):
    """How the call ``name`` of ``CALLS`` ended."""
    try:
        return docker.result(context.run, name, what, table=CALLS, **fields)
    except OSError as error:
        program = CALLS[name][0]
        raise HookFailed(
            f"{what} failed: {program} could not be run ({reason(error)})"
        ) from None


def asleep(context, name, what):
    """Why systemd says a service does not run, one word; None if it does."""
    ended = result(context, name, what)
    status, said = program_answer(ended, "systemctl")
    if status == 0:
        return None
    if status in platforms.NOT_RUNNING:
        return docker.output(ended).strip() or "inactive"
    raise HookFailed(f"{what} failed: {said}")


def awake(context):
    """Whether Docker runs. While it is starting nobody can say yet what
    runs in it, so that is a failure."""
    word = asleep(context, "awake", "asking whether Docker runs")
    if word in ("activating", "deactivating"):
        raise HookFailed(
            f"Docker is just starting or stopping (systemd says {word}), so what it "
            "holds cannot be known yet",
            advice="That usually takes less than a minute. Wait that long, then run "
            "the installer again.",
        )
    return word is None


def named(items):
    """Up to five of ``items`` in words, and how many more there are."""
    more = f" and {len(items) - 5} more" if len(items) > 5 else ""
    return ", ".join(shown(item, 80) for item in items[:5]) + more


# Whether a site is here.


def unreadable(path, error):
    """The refusal for something that may say that a site is here."""
    why = unopened_file(error) if isinstance(error, OSError) else "is too large to read"
    return HookFailed(
        f"{path} {why}, so whether a Stewardship site is on this server cannot be "
        "known.",
        advice="Do not remove it. Ask for help, and say what this message says.",
    )


def names(store, path, unknown):
    """The names in the directory ``path``, none without it. The refusal
    for one that cannot be read goes to ``unknown``."""
    try:
        return store.entries(path)
    except FileNotFoundError:
        return []
    except OSError as error:
        unknown.append(unreadable(path, error))
        return []


def lost_docker(store):
    """The refusal for containers left on disk with no Docker to ask."""
    path, unknown = paths.DOCKER_DATA / "containers", []
    left = names(store, path, unknown)
    if not left:
        return unknown
    why = (
        f"Docker is not installed, but {path} still holds containers of an earlier "
        f"one ({len(left)}). A Stewardship site may be among them, and without Docker "
        "that cannot be known."
    )
    advice = (
        "Do not remove them. Install Docker Engine as "
        "https://docs.docker.com/engine/install/ubuntu/ says, which starts them again, "
        "and run the installer again, so that it can look. Or use another server, "
        f"{ASK}."
    )
    return [HookFailed(why, advice=advice)]


def signs(context, runs):
    """Every sign that Stewardship is already on a new server, and all that
    could say so but cannot be read."""
    found, unknown = [], []
    store, root = context.store, paths.RUNTIME_ROOT
    inside = names(store, root, unknown)
    if not set(MARKERS).isdisjoint(inside):
        found.append(f"{root} holds a Stewardship site's data.")
    elif inside:
        why = f"{root} is not empty (it holds {named(inside)}), and Stewardship needs "
        why += "it empty for its data."
        advice = (
            "If the older ParishKit command-line tools use it, install Stewardship on "
            "another server. If you do not know what it is, do not remove it: it may "
            "be a Stewardship site's data. Ask for help."
        )
        unknown.append(HookFailed(why, advice=advice))
    for path, what in (
        (paths.DEPLOYMENT_YAML, "a Stewardship site's settings"),
        (paths.INPUT_DROP, "the firewall rule of a Stewardship site"),
    ):
        if records.present(store, path):
            found.append(f"{path} is {what}.")
    for path in crontabs(store, unknown):
        found.append(f"{path} runs a Stewardship site's backups.")
    if runs:
        ours, others = containers(context)
        if ours:
            found.append(f"Docker has containers of Stewardship: {named(ours)}.")
        elif others:
            context.note(
                f"Warning: Docker on this server also runs {named(others)}. "
                "Stewardship can share the server, but it then shares its memory and "
                "disk too, and a change to Docker stops both for a while."
            )
    if found:
        head = HookFailed(
            "Stewardship seems to be on this server already, although "
            f"{paths.FILES.state}, which records it, is missing.",
            advice="Do not remove anything named here: it may be the only copy of the "
            f"site. Put {paths.FILES.state} back from a copy, {ASK}. What was found:",
        )
        found.insert(0, head)
    return found + unknown


def crontabs(store, unknown):
    """Each crontab that runs a site's backups; the refusals for those that
    cannot be read go to ``unknown``. A comment does not count, nor a file
    that cron skips for its name."""
    system = filter(CRON_NAME.fullmatch, names(store, paths.CRON_DIR, unknown))
    files = [paths.CRONTAB, *(paths.CRON_DIR / name for name in system)]
    users = names(store, paths.USER_CRONTABS, unknown)
    files += [paths.USER_CRONTABS / name for name in users]
    found = []
    for path in files:
        try:
            text = store.read(path, CRON_LIMIT).decode("utf-8", "replace")
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            unknown.append(unreadable(path, error))
            continue
        if any(map(BACKUP_LINE.match, text.splitlines())):
            found.append(path)
    return found


def containers(context):
    """The names of Stewardship's containers, running or not, and of all
    others, which may stay (*Proposed, #3662*)."""
    what = "listing Docker's containers"
    ours, others = [], []
    for line in ask(context, "containers", what).splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            raise HookFailed(f"{what} gave a line that is none: {shown(line)}")
        name, image, project, service = fields
        own = image.startswith(release.REPOSITORY) or project == PROJECT
        (ours if own or service in OWN_SERVICES else others).append(name)
    return ours, others


def in_use(context, here):
    """The refusal for a first install that did not finish, on a server
    whose site is already in use (its setup wizard was completed), unless it
    is this install's own, which is told, or whose database cannot say."""
    unknown = "so whether the site here is already in use cannot be known"
    of_postgres = {"project": PROJECT, "service": "postgres"}
    what = "finding the database's container"
    made = ask(context, "find all", what, **of_postgres).split() if here else []
    if not made:
        data, found = paths.DATABASE_DATA, []
        if not names(context.store, data, found):
            return found
        why = f"{data} holds a database, but its container is gone, {unknown}."
        advice = f"Do not remove it. If the site was in use, put {paths.FILES.state} "
        return [HookFailed(why, advice=f"{advice}back from a copy, {ASK}.")]
    if len(made) > 1:
        # Never to be started: two on the same data would ruin it.
        why = f"There are {len(made)} database containers of Stewardship, not one, "
        advice = "Do not start or remove any of them. Ask for help."
        return [HookFailed(f"{why}{unknown}.", advice=advice)]
    runs = ask(context, "find", what, **of_postgres).split()
    if not runs:
        why = f"The database's container does not run, {unknown}."
        advice = f"Start it (sudo docker start {shown(made[0][:12])}) and wait a "
        return [HookFailed(why, advice=f"{advice}minute. {THEN}")]
    fields = {"container": runs[0], "database": DATABASE}
    what = "asking the database whether the site is in use"
    for name in ("migrated", "in use"):
        ended = result(context, name, what, **fields)
        said = docker.output(ended).strip()
        if docker.why(ended) or said not in ("t", "f"):
            why = docker.why(ended) or f"it said {shown(said) or 'nothing'}"
            why = f"The database gave no answer ({why}), {unknown}."
            advice = "If it has just started, wait a minute. Otherwise see its log "
            advice += f"(sudo docker logs {shown(runs[0][:12])}). {THEN}"
            return [HookFailed(why, advice=advice)]
        if said == "f":
            return []
    if set_up(context):
        context.note(
            "The site on this server is set up already, before its installation was "
            "recorded as finished. Its data and its settings are kept: only the "
            "installation is left to finish."
        )
        return []
    why = (
        f"Stewardship is already in use on this server, but {paths.FILES.state}, "
        "which records it, is missing. Going on could change a site that people use."
    )
    advice = f"Do not remove anything. Put {paths.FILES.state} back from a copy, or, "
    return [HookFailed(why, advice=f"{advice}if there never was one, ask for help.")]


@contextlib.contextmanager
def opened(store, *names):
    """The runtime root open, or the directory ``names`` lead to from it."""
    fd = store.open_trusted(paths.RUNTIME_ROOT.parent)
    try:
        for name in (paths.RUNTIME_ROOT.name, *names):
            outer, fd = fd, store.open_dir_at(fd, name)
            store.close(outer)
        yield fd
    finally:
        store.close(fd)


def set_up(context):
    """Whether the bootstrap's record says that the site is set up, for the
    deployment ID that this unfinished install made. Anything unclear is no.
    The record belongs to the images' user, so it is only compared."""
    store, record = context.store, paths.BOOTSTRAPPED
    try:
        with opened(store, *record.relative_to(paths.RUNTIME_ROOT).parts[:-1]) as at:
            fd = store.open_read_at(at, record.name)
            try:
                links = store.fstat(fd).st_nlink
                data = store.read_capped(fd, records.LIMIT)
            finally:
                store.close(fd)
        found = jsondata.parsed(data, lambda fields: None)
    except (Untrusted, OSError, ValueError):
        return False
    if links != 1 or len(data) > records.LIMIT or not isinstance(found, dict):
        return False
    install_id = questions.load(store, paths.FILES)[MARK]["id"]
    ours = {"version": 1, "deployment": install_id, "state": "materialized"}
    return ours == {name: found.get(name) for name in ours}


def begun(store, unknown):
    """Whether provisioning has begun in the runtime root, or is done; the
    refusal for a root that cannot be read goes to ``unknown``."""
    return not set(MARKERS).isdisjoint(names(store, paths.RUNTIME_ROOT, unknown))


def other_release(context):
    """The refusal for a first install that another release has begun to
    provision: that records the image it ran with, and refuses any other.
    The mark still names that release, since this check comes before a run
    writes its own there."""
    unknown = []
    if not begun(context.store, unknown):
        return unknown
    theirs = questions.load(context.store, paths.FILES)[MARK]["release"]
    if theirs == context.record["release"]:
        return []
    why = (
        f"An installation of {theirs} did not finish here, and it has already "
        "prepared the site's data for that release, so only that release's installer "
        "can finish it."
    )
    advice = (
        f"Do not remove anything. Download the installer of {theirs}, run it, and "
        "update Stewardship afterwards. If that installer cannot finish it either, "
        "ask for help. Do not go on with this installer."
    )
    return [HookFailed(why, advice=advice)]


# Whether anyone would be cut off.


def overlaps(context, kind, runs):
    """The refusals for a server's own network, or an SSH session's address,
    in a range that the site's networks or Docker's take: Docker would send
    the answers to its own network, and the firewall rule drops what comes
    from the last of the site's. Only a new server may hold no network of Docker's
    there; on another it is most likely the site's own."""
    found, clashes = [], {}
    seen = list(networks(context))
    for network, device, _ in seen:
        ours = kind != NEW and BRIDGE.fullmatch(device)
        clash = [each for each in RANGES if each.overlaps(network)]
        if clash and network.prefixlen >= BROADEST and not ours:
            clashes.setdefault(device, (network, clash[0]))
    for device, (network, clash) in clashes.items():
        found.append(
            f"This server's network {network} ({shown(device)}) overlaps {clash}, "
            "which Stewardship uses inside the server and cannot change. Computers "
            "in that network could no longer reach the server, and you could be cut "
            "off from it. Use a server in another network, or have the network's "
            "addresses changed. If it belongs to another application in Docker, give "
            "that one another range."
        )
    for peer in ssh_peers(context):
        near = [each for each in RANGES if peer in each]
        # Docker takes no range that a network of the server's own is in; one
        # behind a gateway it does not see. On a repair with Docker running its
        # networks are there already, and the connection lives beside them.
        beside = any(own and peer in network for network, _, own in seen)
        if not beside and not (kind == REPAIR and runs):
            near += [each for each in DOCKER_FIRST if peer in each]
        if near:
            found.append(
                f"An SSH connection to this server comes from {peer}. That is in "
                f"{near[0]}, which Stewardship or Docker uses inside the server, so "
                "its answers would no longer get out: the connection would be cut off "
                "during the installation, and nobody in that network could reach the "
                "server again. Connect from another network, or through your hosting "
                "company's console, and close this connection. If you need that "
                "network, use a server elsewhere."
            )
    return found


def networks(context):
    """Each IPv4 network of the server's routes, but the default one, and
    addresses, with its interface, and whether the server itself is in it,
    not only Docker; the routes first."""
    for route in listed(context, "routes", "reading this server's routes"):
        if route.get("dst") not in (None, "default"):
            yield network_of(route["dst"]), str(route.get("dev", "a route")), False
    for link in listed(context, "addresses", "reading this server's addresses"):
        device = str(link.get("ifname"))
        own = device != "docker0" and not BRIDGE.fullmatch(device)
        for each in link.get("addr_info", ()):
            address = str(each.get("local")), str(each.get("prefixlen"))
            yield network_of(address), device, own


def network_of(given):
    """``given``, a network's text or an address and its prefix's length,
    as a network."""
    try:
        return ipaddress.ip_network(given, strict=False)
    except ValueError:
        raise HookFailed(f"ip gave {shown(given)}, which is no network") from None


def listed(context, name, what):
    """The objects ``ip`` lists in JSON. It gives an empty one for an
    interface it leaves out."""
    try:
        rows = jsondata.parsed(ask(context, name, what).encode(), lambda found: None)
    except ValueError as error:
        raise HookFailed(f"{what} gave no list: {error}") from None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise HookFailed(f"{what} gave no list")
    return rows


def sockets(context, name, what):
    """The TCP sockets ``ss`` lists: for each the address and the port in
    its fourth column, its own when it listens and the other end's when it
    is connected, and its programs' names. A connection that no program
    holds, such as a network drive's, has no fifth column."""
    found = []
    for line in ask(context, name, what).splitlines():
        fields = line.split()
        if len(fields) < 4 or ":" not in fields[3]:
            raise HookFailed(f"{what} gave a line that is none: {shown(line)}")
        address, _, port = fields[3].rpartition(":")
        found.append((address, port, set(PROGRAM.findall(line))))
    return found


def ssh_peers(context):
    """The addresses that SSH connections to this server come from; an IPv4
    address in IPv6 form, as a server that listens on both has it, as
    IPv4."""
    what = "listing the SSH connections to this server"
    found = set()
    for address, _, programs in sockets(context, "sessions", what):
        if not any(program.startswith("sshd") for program in programs):
            continue
        try:
            peer = ipaddress.ip_address(address.partition("%")[0].strip("[]"))
        except ValueError:
            raise HookFailed(f"{what} gave no address: {shown(address)}") from None
        found.add((peer.version == 6 and peer.ipv4_mapped) or peer)
    return sorted(found, key=str)


# What the server must have, and must not.


def other_docker(context, kind, runs):
    """The refusals for a Docker that Docker's own packages cannot be
    installed beside, or that is too old. The installer removes and upgrades
    none: that stops what runs in it."""
    found = []
    try:
        absent = distro.Apt(context.run, context.store, None, context.note).missing(
            CONFLICTS
        )
    except distro.Refused as error:
        raise HookFailed(str(error)) from None
    if there := [name for name in CONFLICTS if name not in absent]:
        # Without its database's container, the site begun here is refused.
        keep = (
            f"Leave those whose names begin with {PROJECT}: without them nobody can "
            "tell whether the site here is in use. "
        )
        found.append(
            f"These packages are installed: {', '.join(there)}. Stewardship uses "
            "Docker's own packages, which cannot be installed beside them. If you do "
            "not know what uses them, use another server. Otherwise look at what runs "
            "in them (sudo docker ps --all). If you need any of it, use another "
            "server. If you need none of it, remove those containers (sudo docker rm "
            f"--force, then each one's name). {keep if kind == UNFINISHED else ''}"
            f"Then remove the packages: sudo apt-get remove {' '.join(there)}. If "
            "containers are left, the installer stops again and says how to go on."
        )
    if records.present(context.store, paths.SNAP_DOCKER):
        why = "Docker is installed as a snap, and Stewardship cannot use that one or "
        advice = (
            f"If you do not know what uses it, use another server, {ASK}. Otherwise "
            "remove it (sudo snap remove docker), which stops everything that runs in "
            "it and removes its data, and run the installer again."
        )
        found.append(HookFailed(f"{why}run beside it.", advice=advice))
    if runs and "docker.io" not in there:
        engine = platforms.installed(context.store, context.run, ENGINE)
        if engine.verdict != platforms.PASS:
            found.append(engine.text)
    if asleep(context, "nftables", "asking whether nftables runs") is None:
        context.note(
            "Warning: the nftables service is active. When it starts or reloads it "
            "usually removes Docker's firewall rules, and the site cannot be reached "
            "until Docker is restarted. If you do not use it, turn it off: sudo "
            "systemctl disable nftables.service."
        )
    return found


def ports(context, runs):
    """The refusals for a program that holds a port the site needs, but for
    the site's own Caddy, which a first install that stopped left there."""
    holders = {}
    what = "listing the TCP ports in use"
    for _, port, programs in sockets(context, "listening", what):
        if port in WEB_PORTS:
            holders.setdefault(port, set()).update(programs or {"an unnamed program"})
    found = []
    for port in WEB_PORTS:
        programs = holders.get(port, set())
        if not programs:
            continue
        text = (
            f"TCP port {port} is in use by {named(sorted(programs))}. Stewardship "
            "needs ports 80 and 443 for its web pages. "
        )
        advice = ""
        # Docker itself holds a container's port if it is set to use no proxy.
        if programs <= {"docker-proxy", "dockerd"}:
            caddy = {"project": PROJECT, "service": "caddy"}
            what = "finding the site's Caddy"
            if runs and ask(context, "find", what, **caddy).strip():
                continue
            text += (
                "It is a container of another application (sudo docker ps shows "
                "which): give that one another port, or use another server."
            )
        elif any(name == "systemd" or name.startswith("sshd") for name in programs):
            text += "It may be SSH, by which you reach this server."
            advice = (
                "Do not just stop it. Give SSH another port, try that in a second "
                "window before you close this one, and run the installer again. Or use "
                f"another server, {ASK}."
            )
        else:
            text += (
                "If you do not need that program, stop it and keep it from starting "
                "again (for example: sudo systemctl disable --now nginx). Otherwise "
                "use another server."
            )
        found.append(HookFailed(text, advice=advice))
    return found


def gib(size):
    """``size`` in GiB, rounded down, so that too little never reads as
    enough."""
    return f"{size * 10 // GIB / 10:g} GiB"


def minimums(context, runs):
    """The refusals for a container instead of a server, and for too little
    memory or disk (*Proposed, #3662*)."""
    found = []
    what = "asking whether this server is a container"
    ended = result(context, "container", what)
    word = docker.output(ended).strip()
    if not docker.why(ended):
        found.append(
            f"This server is a container ({shown(word)}), where Docker and the "
            "site's firewall rule may not work. Use a virtual or a real server."
        )
    elif word != "none":
        raise HookFailed(f"{what} failed: {docker.why(ended)}")
    what = "reading this server's memory"
    pages, size = (ask(context, name, what) for name in ("pages", "page size"))
    memory = before.number(pages, what) * before.number(size, what)
    if memory < MEMORY:
        found.append(
            f"This server has {gib(memory)} of memory, and Stewardship needs at "
            f"least {gib(MEMORY)} (a server sold as 4 GB has that), or its programs "
            "may be stopped at any time. Give it more, or use a larger server."
        )
    elif memory < ADVISED_MEMORY:
        context.note(
            f"Warning: this server has {gib(memory)} of memory. That is enough to "
            "start with, but a server sold as 8 GB is better."
        )
    return found + disk(context, runs)


def disk(context, runs):
    """The refusals for a filesystem with too little room, each once,
    however many of the site's directories it is to hold."""
    data = paths.DOCKER_DATA
    if runs:
        what = "asking Docker where it keeps its data"
        said = ask(context, "storage", what).strip().partition(" ")[2]
        data = layout.ROOT / docker.valid("root", said, "Docker's data directory")
    found, rooms = [], {}
    for path in (paths.RUNTIME_ROOT, data, layout.ROOT / paths.CONTAINERD):
        try:
            device, free = room(context.store, path)
        except (Untrusted, OSError) as error:
            untrusted = isinstance(error, Untrusted)
            why = f"{error.component} {error.why}" if untrusted else reason(error)
            why = f"The free disk space for {path} could not be read ({why}), so "
            why += "whether there is enough cannot be known."
            found.append(HookFailed(why, advice=f"Put that right. {THEN}"))
            continue
        rooms.setdefault(device, (free or 0, []))[1].append(str(path))
    for free, held in rooms.values():
        if free < DISK:
            found.append(
                f"The disk that is to hold {', '.join(held)} has {gib(free)} free, "
                f"and Stewardship needs at least {gib(DISK)} there for its programs, "
                "data and backups. Free some space, or give the server a larger disk."
            )
    return found


def room(store, path):
    """``Durable.room`` of the filesystem ``path`` is on, or is to be on:
    its nearest directory that exists."""
    while True:
        try:
            directory = store.open_unowned(path)
            break
        except Untrusted as error:
            if not error.missing:
                raise
            path = path.parent
    try:
        return store.room(directory)
    finally:
        store.close(directory)
