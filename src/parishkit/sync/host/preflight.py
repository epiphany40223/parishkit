"""The installer's checks of the host itself, before any change.

The host-tooling spec's Layout (``preflight``) and The installer. The hooks
Sync gives the shared installer call them: ``install_host``, which has their
order, and ``install_questions``. The shared installer checks the system
itself (``parishkit.hosttools.platforms``). Each check only looks, and
refuses (``Refused``) with why, and with what to do where "put that right"
is not enough; the installer adds that nothing was changed (R-REF-12).
Pure logic: over the ``durable`` store it is given, and ``look``, which
runs one ``supervise.Call`` unheld and returns its ``supervise.Result``,
so all of it is tested against the fake host's programs.

- **Its own directories** (``trusted_paths``, B-18): each directory the
  installer keeps Sync's files in must be reached from ``/`` through
  directories only root can change, as far as it exists.
- **/dev/null** (``null``): a device, so that what is sent there is gone.
- **The account** (``account``, R-REF-14): uid and gid 10001, which
  Sync's containers run as and its keys belong to, must be free or
  ``parishkit-sync``'s, and in no range of subordinate IDs
  (``subordinate``).
- **Ports 80 and 443** (``ports``, B-19): free, or held by Sync's own
  Caddy, each of them.
- **Podman** (``podman``): one that is there already must be new enough.
- **The server** (``container``, ``memory``): no container itself, and with
  enough memory.
- **Disk** (``disk``, B-21): each filesystem this run writes to must
  have room for what it writes there and a margin: the images
  (``images_needed``), the swapfile (``swap_needed``, by the swap in
  use, ``swaps``, and what is at the swapfile's name) and cosign's
  download. ``database_size`` is for the updater's snapshot (13.2).
- **The portal's name** (``resolves``, B-12, B-20): it must resolve
  from this host, by ``getent ahosts``. That catches a typo and a
  name with no record; it does not prove the name reaches this host.

Every program's answer is read as Podman's are (R-REF-10): "absent" only by
the documented status (``getent``: 2, no such key); a timeout, any other
status or output of another form refuses. The
forms are the fakes' too, and task 15.6 proves them on a real Ubuntu
24.04 (B-16).
"""

import ipaddress
import re
import stat

from parishkit.hosttools import download, durable, platforms, records
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import OUTPUT_LIMIT, Call, Result, program_answer

from . import needs, oneoff, paths, state

# The limit of each lookup here, and the grace it is stopped with, in seconds:
# short, since all of ``host_checks`` has the shared installer's 300 s
# (``hooks.SHORT``), a wait for systemd's jobs included.
LOOK_LIMIT, LOOK_GRACE = 15.0, 2.0

# getent's documented status for a key that is not there (R-REF-10), and
# how many fields an entry of each database has (passwd(5), group(5)).
NO_ENTRY = 2
FIELDS = {"passwd": 7, "group": 4}
# How many of an entry's fields, from the third, are IDs, and what a
# refusal calls the database's entries.
IDS = {"passwd": 2, "group": 1}
KINDS = {"passwd": "account", "group": "group"}
# A line of ``getent ahosts NAME`` (glibc's ``%s%-*s %-6s %s``): an
# address, with its scope if it has one, the kind of socket, and the
# canonical name, which only the first line has. Whether the first
# word is an address is ``ipaddress``'s to say, a scope's name too.
AHOSTS = re.compile(r"(\S+) +(?:STREAM|DGRAM|RAW)(?: +\S*)?")
# The files of subordinate IDs (subuid(5), subgid(5)), each with the ID
# it lends; the most of one that is read; the largest ID there is; and
# a login name plain enough to show.
SUBORDINATE = ((paths.SUBUID, "uid"), (paths.SUBGID, "gid"))
SUBORDINATE_LIMIT = 1024 * 1024
LAST_ID = 2**32 - 1
LOGIN = re.compile(r"[a-z_][a-z0-9_-]{0,31}")

# The Ubuntu package of each program here that every stock server has.
PACKAGES = {
    paths.GETENT: "libc-bin",
    paths.SS: "iproute2",
    paths.DETECT_VIRT: "systemd",
}

# The ports Sync's Caddy listens on, and its container, the only thing that may
# hold them already (B-19, B-15). What holds them is the container's minder,
# Podman's conmon (Podman 4.9.3's ``bindPorts``), so no other program can.
PORTS = ("80", "443")
CADDY = f"{state.UNIT_PREFIX}-caddy"
MINDER = "conmon"
# What listens on TCP, each line a socket's: LISTEN, two counts, its own
# address and port, the other end's, and the programs that hold it, each
# ``("NAME",pid=N,fd=N)``; none for one that the kernel holds itself.
LISTENING = ("-Hltnp",)
PROGRAM = re.compile(r'\("([^"]*)",pid=([0-9]+),')
# What a server needs of memory, by its kernel's own count, which is a little
# less than what it is sold with; and what it should have. *Proposed, not
# measured*: 15.6's test install measures it.
MEMORY, ADVISED_MEMORY = 400 * 1024 * 1024, 900 * 1024 * 1024
MEMORY_LIMIT = 64 * 1024
MEMORY_TOTAL = re.compile(r"^MemTotal: +([0-9]{1,15}) kB$", re.MULTILINE)
# Private IPv4 and IPv6 (RFC 1918, 4193), a provider's NAT (RFC 6598) and
# link-local: addresses that nobody reaches from the internet.
PRIVATE = tuple(
    ipaddress.ip_network(each)
    for each in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
    + ("169.254.0.0/16", "fc00::0/7", "fe80::0/10")
)
# The most of /etc/fstab that is read. A server's has some ten lines.
FSTAB_LIMIT = 256 * 1024
# The most characters of an account's name in a list: more than Ubuntu's most.
NAME_LIMIT = 40
# The kernel's table of the swap in use (proc_swaps(5)): the most of
# it that is read (a line is some 60 bytes); what parts the words of a
# line, spaces or tabs alone; its heading; and a line of it: a name
# (any bytes but those the kernel writes escaped, a space as ``\040``),
# the kind, the size and how much is used, in KiB, and the priority,
# which may be negative.
SWAPS_LIMIT = 64 * 1024
SWAPS_PARTED = rb"[ \t]+"
SWAPS_HEADING = re.compile(
    SWAPS_PARTED.join(rb"Filename Type Size Used Priority".split())
)
SWAP_NAME = rb"([^ \t\n]+)"
SWAP_FIGURES = rb"(partition|file) ([0-9]{1,18}) ([0-9]{1,18}) (-?[0-9]{1,9})"
SWAP = re.compile(SWAPS_PARTED.join((SWAP_NAME, *SWAP_FIGURES.split())))
# What the disk check counts (B-21), in bytes: the images a release
# pulls and the swapfile the installer makes, each as the bash
# installer counted them, and the margin every filesystem this run
# writes to keeps free besides.
MIB = 1024 * 1024
IMAGES = 1024 * MIB
SWAPFILE_SIZE = 1024 * MIB
MARGIN = 512 * MIB
# Sync's data volume, where Podman keeps it, and the database in it.
VOLUME = paths.VOLUMES_DIR / oneoff.DATA_VOLUME
DATABASE = VOLUME / paths.VOLUME_DATA / paths.DATABASE


class Refused(HookFailed):
    """A check refuses the run: why, and its own ``advice``, if "put that right
    and run the installer again" is not enough. The installer says that nothing
    was changed."""

    def __init__(self, why, advice=""):
        super().__init__(why, advice=advice)


def trusted_paths(store, *directories):
    """Refuse (``Refused``) unless each of ``directories``, the
    installer's own (``paths.OWN_DIRS``), is reached from ``/`` through
    directories only root can change, as far as it exists (B-18,
    R-OTH-11).

    The installer looks for Sync's units, and later writes
    Sync's configuration, units and host command, by these paths: were
    any directory on the way another account's, or writable by one, or a
    link, that account could choose what root reads or where root
    writes. A walk that stops only because a name is not there yet
    passes (``Untrusted.missing``: every directory above it passed, and
    a first install makes the rest itself, root's alone); anything else
    that exists and fails refuses, naming it and what was found.
    """
    for path in directories:
        try:
            store.close(store.open_trusted(path))
        except durable.Untrusted as refusal:
            if refusal.missing:
                continue
            raise Refused(
                f"{path}, a directory the installer keeps Sync's files in, "
                f"is not one only root can change: {shown(str(refusal.component))} "
                f"{refusal.why}. Every directory on the way to it must be "
                "root's and writable by no one else, with no link on the way."
            ) from None


def stewardship(store):
    """Refuse a server with a Stewardship site, also one that is stopped: Sync would
    take its ports, and Docker's firewall rules can break Podman's network. The
    platform's check knows one only by its newer tools. It only looks whether each
    path is there, and reads nothing."""
    found = [str(path) for path in paths.STEWARDSHIP if records.present(store, path)]
    if found:
        raise Refused(
            "This server has a Stewardship site, running or stopped: "
            f"{state.few(found)}. Both need ports 80 and 443, and they never share a "
            "server",
            "Install Sync on another server, and remove nothing here: this may be the "
            "only copy of the site's data. If the site was taken down for good, first "
            "delete what it left, as Stewardship's take-down guide says under Delete "
            "the old data (docs/guides/stewardship-take-down.md). Then run the "
            "installer again.",
        )


def _ask(look, what, program, *arguments):
    """The result of a bounded lookup by ``program``; ``Refused``, naming its
    package, if it is not there."""
    call = Call(what, (str(program), *arguments), LOOK_LIMIT, LOOK_GRACE)
    try:
        return look(call)
    except FileNotFoundError:
        raise Refused(
            f"{program} is not there, and the installer needs it for {what}",
            "Install its package again: sudo apt-get install --reinstall "
            f"{PACKAGES[program]}. Then run the installer again.",
        ) from None


def _names(texts):
    """A few names, each bounded, for a message."""
    return state.few([shown(each, NAME_LIMIT) for each in texts])


def _text(result):
    """What a lookup wrote, as text."""
    return (result.output or b"").decode("utf-8", "replace")


def null(store):
    """Refuse (``Refused``) unless ``/dev/null`` is a device. Every program
    reads it as its input, and cosign's checks and downloads write to it: a
    plain file there, as a program that replaced it leaves, would keep what is
    written and give it to the next reader."""
    try:
        found = stat.S_ISCHR(store.lstat(paths.DEV_NULL).st_mode)
        why = "is not the device that it must be"
    except OSError as error:
        found, why = False, f"could not be looked at ({reason(error)})"
    if not found:
        raise Refused(
            f"{paths.DEV_NULL} {why}, so what programs throw away could be kept",
            "Restart the server, which makes it again, then run the installer "
            "again. If it is the same after that, ask for help.",
        )


def container(look):
    """Refuse (``Refused``) a server that is itself a container: its swapfile
    and Sync's own containers may not work there. ``systemd-detect-virt`` ends
    with 0 and the container's kind, or with another status and "none"."""
    what = "asking whether this server is a container"
    result = _ask(look, what, paths.DETECT_VIRT, "--container")
    status, said = program_answer(result, "systemd-detect-virt")
    word = _text(result).strip()
    if status == 0 and word not in ("", "none"):
        raise Refused(
            f"This server is a container itself ({shown(word)}), where Sync's own "
            "containers and its swapfile may not work",
            "Use a virtual or a real server.",
        )
    if status in (None, 0) or word != "none":
        raise Refused(f"Could not tell whether this server is a container ({said})")


def memory(read, note):
    """Refuse (``Refused``) a server with less memory than ``MEMORY``, and
    advise (``note``) against one with less than ``ADVISED_MEMORY``. ``read``
    gives the kernel's table of its memory (proc_meminfo(5)), or None."""
    try:
        found = MEMORY_TOTAL.search((read(MEMORY_LIMIT) or b"").decode("ascii"))
        if found is None:
            raise ValueError("it does not say how much there is")
    except (OSError, ValueError) as error:
        why = reason(error) if isinstance(error, OSError) else shown(error)
        raise Refused(f"Could not read this server's memory: {why}") from None
    size = int(found[1]) * 1024
    if size < MEMORY:
        raise Refused(
            f"This server has {size // MIB} MiB of memory, and Sync needs at least "
            f"{MEMORY // MIB} MiB (a server sold with 512 MB has that)",
            "Give it more, or use a larger server.",
        )
    if size < ADVISED_MEMORY:
        note(
            f"Warning: this server has {size // MIB} MiB of memory. Sync runs in "
            "that, but slowly: a server sold with 1 GB is better."
        )


def podman(store, look):
    """Refuse (``Refused``) a Podman that is here already but too old. The
    installer upgrades none, and would find it only after its first changes."""
    (needed,) = [each for each in needs.PROGRAMS if each.path == paths.PODMAN]
    found = platforms.installed(store, look, needed)
    if found.verdict != platforms.PASS:
        raise Refused(found.text)


def entry(look, database, key):
    """The fields of getent's entry for ``key`` in ``database`` (``passwd``
    or ``group``: the name first, the ID third, a ``passwd`` entry's gid
    fourth), or None if there is none: getent's status 2 only
    (R-REF-10).

    A timeout or any other status refuses (``Refused``), and so does an
    answer that is not exactly one entry of the database's form: its
    count of fields (``FIELDS``), its IDs decimal, the key asked for at
    its place (a key of digits is the ID, any other the name), and
    nothing after it. Anything else proves nothing either way, and is never
    said: it may be another account's entry.
    """
    what = f"looking up {database} {key}"
    result = _ask(look, what, paths.GETENT, database, key)
    status = program_answer(result, "getent")[0]
    if status == NO_ENTRY:
        return None
    line, _, more = _text(result).partition("\n")
    fields = line.split(":")
    if status != 0:
        # How it ended alone, without what it wrote.
        wrong = program_answer(Result(result.ended, None), "getent")[1]
    elif more:
        wrong = "its answer has more than one line"
    elif wrong := _wrong(database, fields):
        wrong = f"its answer {wrong}"
    elif key != fields[2 if key.isdecimal() else 0]:
        wrong = "its answer is another entry"
    if wrong:
        raise Refused(f"Could not look up {database} {key} (getent: {wrong})")
    return fields


def _decimal(numbers):
    """Whether each of ``numbers`` is decimal, in at most ten ASCII
    digits (an ID's most)."""
    return all(n.isascii() and n.isdecimal() and len(n) <= 10 for n in numbers)


def _wrong(database, fields):
    """What is wrong with the form of an entry's ``fields``, in words
    that hold nothing of the entry, or "": its count of fields, its IDs
    decimal, and its name not a compat entry's (a first ``+`` or ``-``:
    it stands for accounts of a NIS map, which cannot be checked)."""
    if len(fields) != FIELDS[database]:
        return f"has {len(fields)} fields, not {FIELDS[database]}"
    if not _decimal(fields[2 : 2 + IDS[database]]):
        return "has an ID that is not a decimal number"
    return "is a compat entry (+ or -)" if fields[0][:1] in ("+", "-") else ""


def listing(look, database):
    """Every entry ``getent DATABASE`` lists with no key (the accounts,
    the groups), each as its fields; ``Refused`` if they cannot all be
    read (R-REF-10).

    A keyed lookup gives only the first entry that matches, so what must
    be the only one of its kind is looked for here. The listing is
    bounded in time (``LOOK_LIMIT``) and in size (the
    supervisor's bound on any call's output): past either, the host's
    database is too large to check whole, and the refusal says so,
    since Sync wants a host of its own. A line that is no entry of the
    database's form (``_wrong``) refuses, naming its number and what is
    wrong; neither it nor any of getent's output is said, since it
    names the host's accounts.
    """
    kind = KINDS[database]
    result = _ask(look, f"listing the {kind}s", paths.GETENT, database)
    status, _ = program_answer(result, "getent")
    entries = [line.split(":") for line in _text(result).splitlines()]
    if status is None:
        bound = f"listed more than {OUTPUT_LIMIT // 2**20} MiB"
        if result.ended.timed_out:
            bound = f"did not finish within {LOOK_LIMIT:.0f} s"
        raise Refused(
            f"Could not check every {kind} on this host: getent {database} {bound}. "
            f"This host's {kind} database is too large to check whole, and "
            "Sync wants a host of its own, without a large directory service "
            "enumerated into it."
        )
    bad = [
        f"line {at} {_wrong(database, fields)}"
        for at, fields in enumerate(entries, 1)
        if _wrong(database, fields)
    ]
    if status != 0 or bad:
        why = bad[0] if status == 0 else f"it exited with status {status}"
        raise Refused(f"Could not list the {kind}s (getent {database}: {why})")
    return entries


def account(look):
    """Refuse (``Refused``) unless uid and gid 10001 are free or
    ``paths.ACCOUNT``'s, and the account and the group of that name, if
    they exist, have them: the account as its uid and its primary gid
    (R-REF-14).

    Sync's containers run as that uid and gid, and its keyring and a
    restore's staged copy belong to them: any other account with the
    uid, or in the group, could read the master keys or the database.
    So the group a keyed lookup gives must have no members (a directory
    service that does not enumerate answers there alone), and no other
    account, of all the host lists (``listing``), may have the uid or
    the gid as its primary one, nor ``paths.ACCOUNT`` be listed twice;
    and of all its groups (a keyed lookup gives only the first of a
    gid), only one, ``paths.ACCOUNT`` without members, may have the gid
    or the name. The installer makes the account later (14.2); here it
    only looks. A refusal names the names and the numbers found.
    """
    name, number = paths.ACCOUNT, str(paths.ACCOUNT_ID)
    for database, kind, ids in (
        ("passwd", "account", ("uid", "gid")),
        ("group", "group", ("gid",)),
    ):
        want = " and ".join(f"{what} {number}" for what in ids)
        for key in (number, name):
            found = entry(look, database, key)
            if found is None:
                continue
            has = " and ".join(f"{what} {found[2 + at]}" for at, what in enumerate(ids))
            if found[0] != name:
                raise Refused(
                    f"{ids[0]} {number} belongs to the {kind} {shown(found[0])}, "
                    f"and Sync runs as {ids[0]} {number}: its master keys would "
                    f"be readable by that {kind}.",
                    f"Free {ids[0]} {number}, then run the installer again.",
                )
            if has != want:
                raise Refused(
                    f"The {kind} {name} exists with {has}, not {want}, which "
                    "Sync's image runs as.",
                    f"Remove that {kind}, or give it {want}, then run the installer "
                    "again.",
                )
            if database == "group" and found[3]:
                members = _names(found[3].split(","))
                raise Refused(
                    f"The group {name} has members ({members}), who "
                    "could read what Sync's own account alone may.",
                    "Remove them from the group, then run the installer again.",
                )
    holders = [fields for fields in listing(look, "passwd") if number in fields[2:4]]
    others = [fields for fields in holders if fields[0] != name]
    if others or len(holders) > 1:
        listed = state.few(
            f"{_names(fields[:1])} (uid {fields[2]}, gid {fields[3]})"
            for fields in others or holders
        )
        raise Refused(
            f"Only one account, {name}, may have uid or primary gid {number}, "
            f"which Sync runs as, but this host lists: {listed}.",
            "Free them, then run the installer again.",
        )
    groups = [g for g in listing(look, "group") if number == g[2] or name == g[0]]
    if groups[1:] or [g for g in groups if [g[0], *g[2:]] != [name, number, ""]]:
        listed = state.few(
            f"{_names(g[:1])} (gid {g[2]}, members: "
            f"{_names(g[3].split(',')) or 'none'})"
            for g in groups
        )
        raise Refused(
            f"Only one group, {name}, without members, may have gid {number} "
            "or that name (a restore's copy of the database is readable by "
            f"that gid), but this host lists: {listed}.",
            "Remove the others and the members, then run the installer again.",
        )


def _roots_file(store, path, limit):
    """The text of the file ``path``, or "" if nothing has the
    name; ``ValueError`` says why it cannot be trusted or read. Its
    directory is walked to from ``/`` (R-OTH-11) and the file opened
    there with no link followed: a regular file, root's, writable by no
    one else, of at most ``limit`` bytes."""
    try:
        directory = store.open_trusted(path.parent)
    except durable.Untrusted as refusal:
        raise ValueError(f"{refusal.component} {refusal.why}") from None
    try:
        fd = store.open_read_at(directory, path.name)
        try:
            found, data = store.fstat(fd), b""
            # One byte past the limit is enough to know it is too large.
            while len(data) <= limit and (
                more := store.read_open(fd, limit + 1 - len(data))
            ):
                data += more
        finally:
            store.close(fd)
    except FileNotFoundError:
        return ""
    except OSError as error:
        raise ValueError(f"it is no plain file ({reason(error)})") from None
    finally:
        store.close(directory)
    if found.st_uid != durable.ROOT or found.st_mode & durable.OTHERS_WRITE:
        mode = f"mode {found.st_mode & 0o7777:04o}"
        raise ValueError(f"it is user {found.st_uid}'s, {mode}, not root's alone")
    if len(data) > limit:
        raise ValueError(f"it holds more than {limit} bytes")
    return data.decode("utf-8", "replace")


def subordinate(store, files=SUBORDINATE):
    """Refuse (``Refused``) if a range of subordinate IDs in ``files``
    (``/etc/subuid`` and ``/etc/subgid``) contains 10001 (R-REF-14).

    A range's owner may map it into a user namespace (``newuidmap``, as
    rootless Podman does) and act there as any ID in it: as Sync's, were
    10001 inside. No lookup shows this, so both files are read
    (``_roots_file``; a missing one lends nothing). Every line must be
    ``NAME:START:COUNT``, both decimal, the count at least 1 and the
    range's end an ID; a blank line is passed over, and the last line
    may end with a newline or without. Any other line, a ``#`` comment
    too, could be a range this cannot read, and refuses, naming its
    number and what is wrong, never its text. A range with 10001 in it
    refuses, naming its line and, if it is a plain login name, its
    owner.
    """
    for path, what in files:
        where = ""
        try:
            for at, line in enumerate(
                _roots_file(store, path, SUBORDINATE_LIMIT).splitlines(), 1
            ):
                name, *numbers = line.split(":")
                where = f"line {at} "
                if not line.strip():
                    continue
                if len(numbers) != 2:
                    raise ValueError(f"has {len(numbers) + 1} fields, not 3")
                if not _decimal(numbers):
                    raise ValueError("has a start or a count that is not decimal")
                first, last = int(numbers[0]), int(numbers[0]) + int(numbers[1]) - 1
                if not first <= last <= LAST_ID:
                    raise ValueError(f"has a count of 0 or an end past {LAST_ID}")
                if first <= paths.ACCOUNT_ID <= last:
                    whose = f" ({name}'s)" if LOGIN.fullmatch(name) else ""
                    raise Refused(
                        f"Line {at} of {path}{whose} lends the {what}s {first} to "
                        f"{last} as subordinate IDs, and {what} {paths.ACCOUNT_ID}, "
                        "which Sync runs as, is among them: their owner could act "
                        "as Sync's in a user namespace.",
                        f"Move the range clear of {paths.ACCOUNT_ID}, then run the "
                        "installer again.",
                    )
        except ValueError as error:
            raise Refused(
                f"Could not read the subordinate {what}s in {path}: {where}{error}"
            ) from None


def listening(look):
    """What listens on TCP at each of ``PORTS``: for each socket its port and
    the programs that hold it, each its name and process ID, as texts. Nothing is
    passed over: a line of another form could be a listener this cannot see, so
    it refuses (``Refused``), naming its number and never its text."""
    result = _ask(look, "listing what listens on TCP", paths.SS, *LISTENING)
    status, _ = program_answer(result, "ss")
    wrong, found = "", []
    for at, line in enumerate(_text(result).splitlines(), 1):
        fields = line.split()
        if len(fields) < 5 or fields[0] != "LISTEN" or ":" not in fields[3]:
            wrong = f"line {at} of its answer is not a socket's"
            break
        port = fields[3].rpartition(":")[2]
        if port in PORTS:
            found.append((port, PROGRAM.findall(line)))
    if status != 0:
        # How it ended alone: what it wrote names the host's programs.
        wrong = program_answer(Result(result.ended, None), "ss")[1]
    if wrong:
        raise Refused(f"Could not tell what listens on ports 80 and 443 (ss: {wrong})")
    return found


def ports(look, caddy):
    """Refuse (``Refused``) if anything but Sync's own Caddy listens on
    port 80 or 443 (B-19, B-15), which the portal needs, on any address.
    ``caddy`` is whether Sync's own may be there.

    Each socket is judged by itself: Caddy's are those that the minder of its
    container holds, whom Podman is asked for (``oneoff.minder``) only when a
    port is taken. So a container of another application, whose ports a
    program of the same name holds, is a stranger, and so is a program that
    has one of the ports on another address while Caddy has both. Podman is
    asked, not systemd, since the container may outlive its service. Where it
    does not surely say, the refusal tells how to see whether it is Caddy."""
    found = listening(look)
    if not found:
        return
    minder = oneoff.minder(look, CADDY) if caddy else None
    strangers = {}
    for port, programs in found:
        if (MINDER, minder) not in programs:
            names = [name for name, _ in programs] or ["an unnamed program"]
            strangers.setdefault(port, set()).update(names)
    if not strangers:
        return
    named = " and ".join(
        f"port {port} ({_names(sorted(strangers[port]))})"
        for port in sorted(strangers, key=PORTS.index)
    )
    names = set().union(*strangers.values())
    if any(name == "systemd" or name.startswith("sshd") for name in names):
        advice = (
            "It may be SSH, by which you reach this server, so do not just stop it. "
            "Give SSH another port, try that in a second window before you close "
            "this one, and run the installer again. Or use another server."
        )
    else:
        advice = (
            "See what it is: sudo ss -ltnp. A conmon is a container of another "
            "application, which sudo podman ps shows. If you do not need it, stop it "
            "and keep it from starting again (for example: sudo systemctl disable "
            "--now nginx), then run the installer again. Otherwise use another "
            "server."
        )
    what = "Something other than Sync"
    if caddy and minder is None and MINDER in names:
        what = "Something that may be Sync's own Caddy, or not,"
        advice = (
            "Run the installer again first, since Podman may only have been slow. If "
            f"it says the same, and sudo podman ps shows {CADDY}, remove that "
            f"container, which holds no data: sudo podman rm --force {CADDY}. Then "
            f"run the installer again. If that does not show it: {advice}"
        )
    raise Refused(
        f"{what} listens on {named}, and the portal needs ports 80 and 443 for itself.",
        advice,
    )


def resolves(look, name):
    """The addresses of ``name``, the portal's (a name that
    passed the installer's ``public``, so it is shown as it is), each once;
    ``Refused`` unless it resolves
    from this host: ``getent ahosts NAME``, bounded as every lookup
    (B-12).

    Status 2 refuses: getent gives it for a name that does not exist
    and for a resolver that failed alike, so one refusal says both.
    Status 0 must come with at least one line, every line exactly an
    address ``ipaddress`` reads and a kind of socket (``AHOSTS``), all
    ended; a timeout, any other status or any other answer refuses as
    not told (R-REF-10). Nothing getent wrote is ever said, being the
    resolver's words, but the addresses, as ``ipaddress`` writes them and
    without a scope.

    Any well-formed address passes, a loopback one too, and none is
    compared with this host's (B-20: cloud images map the host's own
    name to ``127.0.1.1``, and a host behind NAT has no public address
    of its own); ``reach`` tells them apart. So this catches a typo and a
    name without a record; that the name reaches this host is proved by the
    HTTPS check (14.3) and from outside (15.6).
    """
    result = _ask(look, f"resolving {name}", paths.GETENT, "ahosts", name)
    status, _ = program_answer(result, "getent")
    if status == NO_ENTRY:
        raise Refused(
            f"{name} does not resolve from this host (getent ahosts ended "
            "with status 2, which it gives for a name that does not exist "
            "and for a resolver that failed alike)",
            "Check the name for a typo, point its DNS record at this "
            "machine, or check this machine's DNS settings (an entry for the name "
            f"in {paths.HOSTS} also passes this check)",
        )
    found = []
    if status == 0:
        why = _not_addresses(_text(result), found)
    else:
        # How it ended alone, without what it wrote.
        why = program_answer(Result(result.ended, None), "getent")[1]
    if why:
        raise Refused(
            f"Could not tell whether {name} resolves from this host (getent "
            f"ahosts: {why})"
        )
    return list(dict.fromkeys(found))


def reach(addresses):
    """``resolves``' addresses by what they show: those of the server itself
    (loopback, or none at all), which its own settings gave; the private ones
    (``PRIVATE``); and the others, which may be public. An IPv4 address mapped
    into IPv6 is judged as the IPv4 address that it is."""
    itself, private, others = [], [], []
    for text in addresses:
        address = ipaddress.ip_address(text)
        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if address.is_loopback or address.is_unspecified:
            itself.append(text)
        elif any(address in network for network in PRIVATE):
            private.append(text)
        else:
            others.append(text)
    return itself, private, others


def _not_addresses(text, addresses):
    """What is wrong with ``getent ahosts``'s answer ``text``, in words
    that hold nothing of it, or "" for one or more whole lines, each an
    address's, which ``addresses`` is given."""
    *lines, rest = text.split("\n")
    if rest or not lines:
        return "its answer is empty or does not end with a line's end"
    for at, line in enumerate(lines, 1):
        found = AHOSTS.fullmatch(line)
        try:
            address = ipaddress.ip_address(found[1] if found else "")
        except ValueError:
            return f"line {at} of its answer is not an address's"
        addresses.append(str(address).partition("%")[0])
    return ""


def swaps(read):
    """The swap in use, from the kernel's table of it (``read`` is the
    host's, ``Host.swaps``): a tuple with, for each, its name (bytes,
    as the kernel wrote it: never to be shown), its kind
    (``partition`` or ``file``), its size and how much of it is used,
    in bytes, and its priority; or None when the host has no such
    table, so nobody can tell. A host with ``/proc`` and swap support
    (every Ubuntu kernel) always has it, so a caller takes None for
    the careful side (no swap: the disk check counts its swapfile),
    not for a refusal.

    The table (proc_swaps(5)) is read strictly, and a table that cannot
    be is refused (``Refused``), naming a line by its number and never
    its text: one past ``SWAPS_LIMIT``; one that does not end with a
    line's end, which may be cut short; a first line that is not
    exactly the kernel's heading, its words parted by spaces or tabs
    alone; and any other line not exactly of the kernel's form
    (``SWAP``), a blank one too. A line passed over could be swap
    this cannot see.
    """
    try:
        data = read(SWAPS_LIMIT)
        if data is None:
            return None
        if len(data) > SWAPS_LIMIT:
            raise ValueError(f"it holds more than {SWAPS_LIMIT // 1024} KiB")
        # What follows the last line's end is the empty rest.
        *lines, rest = data.split(b"\n")
        if rest:
            raise ValueError(f"line {len(lines) + 1} does not end")
        if not lines or not SWAPS_HEADING.fullmatch(lines[0]):
            raise ValueError("line 1 is not the kernel's heading")
        found = []
        for at, line in enumerate(lines[1:], 2):
            entry = SWAP.fullmatch(line)
            if entry is None:
                raise ValueError(f"line {at} is not a swap's")
            name, kind, size, used, priority = entry.groups()
            found.append(
                (name, kind.decode(), int(size) * 1024, int(used) * 1024, int(priority))
            )
        return tuple(found)
    except (OSError, ValueError) as error:
        # Never an OSError's own text, which may name anything.
        why = reason(error) if isinstance(error, OSError) else error
        raise Refused(
            "Could not tell whether this host has swap from the kernel's table "
            f"of it: {why}"
        ) from None


def _walked(store, path, what, may_miss=False):
    """The descriptor of the directory ``path`` (``what`` it is), walked
    to from ``/`` (R-OTH-11); None, if ``may_miss``, when the walk only
    met a name that is not there. Any other ending refuses
    (``Refused``), naming ``path``: a directory on the way that root
    cannot trust, or an error, in the system's words alone."""
    try:
        return store.open_trusted(path)
    except durable.Untrusted as refusal:
        if may_miss and refusal.missing:
            return None
        raise Refused(
            f"{path}, {what}, is not reached through directories only root can "
            f"change: {shown(str(refusal.component))} {refusal.why}"
        ) from None
    except OSError as error:
        raise Refused(f"Could not walk to {path}, {what}: {reason(error)}") from None


def swapfile(store):
    """What is at the installer's swapfile's name (``paths.SWAPFILE``),
    as an ``os.stat_result``, or None if nothing is; ``Refused`` unless
    it is a regular file.

    A look by the name itself, beside the kernel's table, whose names
    no check compares (``install_server.swap`` does, to end a cut's work).
    Its directory is walked to from ``/`` and the
    name looked at there with no link followed. The installer writes
    its swapfile at this name (14.2), so a link there, or anything else
    that is no regular file, refuses, as does a look that fails: only
    "not there" is nothing (the PM's decision of 2026-12-09).
    """
    path = paths.SWAPFILE
    at = _walked(store, path.parent, "the directory of the installer's swapfile")
    try:
        found = store.stat_at(at, path.name)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Refused(
            f"Could not look at {path}, the installer's swapfile: {reason(error)}"
        ) from None
    finally:
        store.close(at)
    if not stat.S_ISREG(found.st_mode):
        raise Refused(
            f"{path} is the name the installer makes its swapfile at, and what "
            "is there is not a regular file (a link, a directory or something "
            "else).",
            "Look at it, move it away, then run the installer again.",
        )
    return found


def swap_needed(store, read):
    """Whether the installer's swapfile is still to be written, so
    that the disk check counts it; ``read`` is the host's
    (``Host.swaps``).

    Not when the host has swap in use, of any kind, nor when the
    swapfile is already there whole: a regular file of exactly
    ``SWAPFILE_SIZE``, with every block of it on the disk
    (``st_blocks``, of 512 bytes). One of any other size, or with
    holes, which ``swapon`` refuses, is made again (R-OTH-14), so it
    counts in full. A host whose table of swap is missing cannot
    tell, and counts it whatever is there (``swaps``). Both are always
    looked at, the table first, so what refuses either refuses here.
    """
    using = swaps(read)
    found = swapfile(store)
    whole = (
        found is not None
        and found.st_size == SWAPFILE_SIZE
        and found.st_blocks * 512 >= SWAPFILE_SIZE
    )
    return using is None or (not using and not whole)


def fstab(store):
    """``/etc/fstab``: its content, mode and group; an empty one if it is missing.
    Refused unless it is a plain file that only root can change, a link included."""
    path = paths.FSTAB
    if not records.present(store, path):
        return b"", 0o644, 0
    try:
        fd = store.open_trusted_file(path)
    except durable.Untrusted as refusal:
        raise _unusable(f"{refusal.component} {refusal.why}") from None
    try:
        found, data = store.fstat(fd), store.read_capped(fd, FSTAB_LIMIT)
    except OSError as error:
        raise _unusable(f"it cannot be read ({reason(error)})") from None
    finally:
        store.close(fd)
    if len(data) > FSTAB_LIMIT:
        raise _unusable(f"it is larger than {FSTAB_LIMIT // 1024} KiB")
    return data, stat.S_IMODE(found.st_mode), found.st_gid


def _unusable(why):
    """The refusal of an ``/etc/fstab`` that is not to be written."""
    return Refused(
        f"{paths.FSTAB}, which says what this server mounts as it starts, is not one "
        f"to add a line to: {shown(why, 300)}. It is left as it is",
        "Make it a plain file that only root can change. Then run the installer again.",
    )


def swap_line(store, read):
    """Refuse an ``/etc/fstab`` that the swapfile's line could not go in, if this
    server needs the swapfile (``install_server.swap``)."""
    try:
        using = swaps(read)
    except Refused:
        return  # The disk check says so.
    ours = str(paths.SWAPFILE).encode()
    if using is not None and (not using or ours in [name for name, *_ in using]):
        fstab(store)


def database_size(store):
    """The size in bytes of Sync's database, its write-ahead log
    included, where Podman keeps the data volume, or None if it is not
    found; ``Refused`` if it cannot be told (B-21).

    The volume's directory is walked to from ``/`` (R-OTH-11); the
    volume's files are the image's user's, so from there on nothing is
    trusted: ``_data`` is opened in it, and the database and its log
    looked at in that, each with no link followed. Only "not there"
    is not found: the volume's directory or one above it, ``_data``,
    or the database (a log without one counts nothing, and a database
    with no log just now adds none). Anything that is there but not as
    expected refuses, since its size is then unknown: a directory on
    the way root cannot trust, a link or a file at ``_data``, a
    database or log that is no regular file, or any other error, in
    the system's words alone.
    """
    volume = _walked(store, VOLUME, "Sync's data volume", may_miss=True)
    if volume is None:
        return None
    data, found = None, []
    try:
        data = store.open_dir_at(volume, paths.VOLUME_DATA)
        for name in (paths.DATABASE, paths.DATABASE_WAL):
            try:
                found.append(store.stat_at(data, name))
            except FileNotFoundError:
                # No database is "not found"; no log beside one adds 0.
                if not found:
                    return None
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Refused(
            f"Could not read the size of Sync's database, {DATABASE}: {reason(error)}"
        ) from None
    finally:
        for fd in (data, volume):
            if fd is not None:
                store.close(fd)
    if not all(stat.S_ISREG(file.st_mode) for file in found):
        raise Refused(
            f"Sync's database, {DATABASE}, or its -wal file is not a regular "
            "file, so its size cannot be told"
        )
    return sum(file.st_size for file in found)


def images_needed(exists, podman, installed):
    """Whether this run may pull images, so that the disk check counts
    them (the PM's decisions of 2026-12-09). ``exists`` answers whether
    Podman has an image (``oneoff.image_exists``, refusing an answer
    that is not a documented one, R-REF-10), ``podman`` is whether it
    is installed, and ``installed`` is ``state.json``'s fields, empty or None
    on a first install; a repair is always of the release it names.

    Only a repair whose every image is present pulls none: Podman has each
    image ``state.json`` names, Sync's and, if named, Caddy's. Otherwise they
    count, with no lookup: Podman not installed, or no ``state.json``, also
    when an earlier run fetched them, since which they are is not known yet.
    The first image found absent settles it, so no other is asked for.
    """
    if not podman or not installed:
        return True
    named = [installed["sync_image"], installed.get("caddy_image")]
    return not all(exists(image) for image in named if image is not None)


def filesystem(store, directory):
    """The filesystem ``directory`` is on, or will be once made, the
    space left on it (``Durable.room``), and the directory both were
    read at, the deepest there is on the way: ``(device, bytes,
    read at)``; ``Refused`` if that cannot be told.

    ``directory`` is walked to from ``/`` (R-OTH-11), and both figures
    are read through the walk's own descriptor, never a path. Where a
    name on the way is not there yet, the directory above is walked to
    instead, up to the deepest there is, which the rest will be made
    in. A directory on the way that root cannot trust refuses, naming
    it. So does a filesystem that reports no size (a tmpfs mounted
    with none): it counts no blocks, so its free space reads 0
    whatever it could hold, which is neither "full" nor "enough"; no
    stock host keeps any of these directories on one.
    """
    for at in (directory, *directory.parents):
        fd = _walked(store, at, "which this run writes to", may_miss=True)
        if fd is None:
            continue
        try:
            device, free = store.room(fd)
        except OSError as error:
            raise Refused(
                f"Could not read the free space of the filesystem of {at}: "
                f"{reason(error)}"
            ) from None
        finally:
            store.close(fd)
        if free is None:
            raise Refused(
                f"The filesystem of {at}, which this run writes to, reports "
                "no size (a tmpfs mounted without one), so the space left "
                "on it cannot be told"
            )
        return device, free, at
    raise Refused(
        f"Could not walk to {directory}, which this run writes to: {paths.ROOT} "
        "is not there"
    )


def disk(store, *, read, exists, podman, installed, again=False):
    """Refuse (``Refused``) unless every filesystem this run writes to
    has room for what it writes there and a margin (B-21, as the PM's
    decisions of 2026-12-09 amend it).

    ``read`` is the host's table of swap (as ``Host.swaps`` gives it),
    ``exists``, ``podman`` and ``installed`` are ``images_needed``'s, and
    ``again`` is whether an earlier run may have fetched the images, which a
    refusal then says. An installation and a repair make no snapshot. What is
    counted, each term on the filesystem of the directory it is written in:

    - the swapfile, ``SWAPFILE_SIZE``, in ``/`` (``swap_needed``);
    - cosign's download, ``download.COSIGN_LIMIT``, in its directory
      (``paths.LIB_DIR``), always: a replacement is written beside the
      cosign there, and only its sha256, checked later, could show
      that the one there is kept, which this check does not read;
    - the images, ``IMAGES``, in Podman's storage (``images_needed``).
      Podman is asked last, once every filesystem has been walked to
      and read, so that a host that cannot be read refuses before any
      program is started; and only when the storage's filesystem would
      be short with the images counted, since otherwise its answer
      changes nothing.

    Terms are added up by filesystem (``filesystem``: the device of
    the deepest directory there is on the way to each), and ``MARGIN``
    is added once to each filesystem with a term, one of 0 bytes
    included, and always to the state directory's, which every run
    writes ``state.json`` to. A filesystem with less free than its sum
    is short; the refusal names every short one, by the directory its
    first term's figures were read at (one that is there, where the
    term's own may not be yet), with what is free (rounded down), what is
    needed, and each term and the margin, in MiB. Each term is
    rounded up, and what is needed is said as the sum of the terms as
    shown, so the parts always add up to it (it may be a few MiB over
    the exact sum, the careful side). It holds nothing but the
    installer's own paths and numbers.
    """
    terms = []
    if swap_needed(store, read):
        terms.append(("the swapfile", SWAPFILE_SIZE, paths.SWAPFILE.parent))
    # Every filesystem a term may be on is walked to and read first,
    # Podman's storage included: no program is started before. The
    # state directory's comes before cosign's, so a filesystem they
    # share is named by the state directory.
    terms.append((None, 0, paths.STATE_DIR))
    terms.append(("cosign's download", download.COSIGN_LIMIT, paths.LIB_DIR))
    # Each directory once, though several terms may share it.
    where = {
        directory: filesystem(store, directory)
        for directory in dict.fromkeys((*(t[2] for t in terms), paths.STORAGE_DIR))
    }
    # Each filesystem by its device: where its first term's was read,
    # its free space, what is needed, the words for each term, and what
    # is needed as shown: the sum of the terms' MiB, each rounded up.
    # The state directory's is always among them, for its margin.
    found = {}

    def count(what, size, directory):
        """Add a term to its filesystem's sum, and to its words."""
        device, free, at = where[directory]
        on = found.setdefault(device, [at, free, MARGIN, [], MARGIN // MIB])
        on[2] += size
        on[4] += -(-size // MIB)
        if what is not None:
            on[3].append(f"{-(-size // MIB)} MiB for {what}")

    for term in terms:
        count(*term)
    # The images matter only where their filesystem would be short
    # with them: only then is Podman asked whether they are there.
    device, free, _ = where[paths.STORAGE_DIR]
    with_images = found.get(device, [None, free, MARGIN])[2] + IMAGES
    counted = free < with_images and images_needed(exists, podman, installed)
    if counted:
        count("the images", IMAGES, paths.STORAGE_DIR)
    short = [
        f"The filesystem of {directory} has {free // MIB} MiB free, and this "
        f"run needs {shown_need} MiB there: "
        f"{', '.join([*parts, f'a margin of {MARGIN // MIB} MiB'])}."
        for directory, free, need, parts, shown_need in found.values()
        if free < need
    ]
    if short:
        fetched = (
            " The images are counted although an earlier run may have fetched them: "
            "that is not known before the release is."
        )
        raise Refused(
            f"There is not enough free disk space for this run. {' '.join(short)}"
            f"{fetched if counted and again else ''}",
            "Free that space, then run the installer again.",
        )
