"""The installer's checks of the host itself, before any change.

The host-tooling spec's Layout (``preflight``; the PM's decision of
2026-12-09, in place of B-26) and The installer. Each check only looks,
and refuses (``Refused``) in its own words, saying nothing was changed
(R-REF-12). Pure logic: over the ``durable`` store it is given, and
``look``, which runs one ``supervise.Call`` unheld and returns its
``supervise.Result`` (the run's ``plain_run``), so all of it is tested
against the fake host's getent and systemctl.

- **The system** (``supported``, B-17): Ubuntu 24.04 on x86_64, the
  only one the installer is built and tested for (aarch64 too once an
  arm64 image ships, #2958). It is checked before the install log is
  opened, so an unsupported host gets no log directory.
- **Its own directories** (``trusted_paths``, B-18): each directory the
  installer keeps Sync's files in must be reached from ``/`` through
  directories only root can change, as far as it exists. This comes
  first under the locks, before ``state.json`` or the record is read:
  what is read there decides the whole run.
- **systemd** (``systemd``): without ``systemctl`` there is none, and
  the installer needs it; then **its jobs** (``wait_for_jobs``,
  R-PROC-20, B-15): a job queued or running for one of Sync's units
  (one a killed run's ``systemctl`` left) is waited for, bounded, then
  refused, naming it. After the confirmation, one more look
  (``jobs_again``, task 7.1e2b): a job that came meanwhile refuses at
  once, with no wait.
- **The account** (``account``, R-REF-14): uid and gid 10001, which
  Sync's containers run as and its keys belong to, must be free or
  ``parishkit-sync``'s, and in no range of subordinate IDs
  (``subordinate``).
- **Ports 80 and 443** (``ports``, B-19): free, or held while Sync's
  own Caddy is active; read from the kernel's tables of TCP sockets,
  which the host gives as they are and ``listening`` reads strictly.
- **Disk** (``disk``, B-21): each filesystem this run writes to must
  have room for what it writes there and a margin: the images
  (``images_needed``), the swapfile (``swap_needed``, by the swap in
  use, ``swaps``, read as strictly, and what is at the swapfile's
  name), the snapshot of the database (``database_size``), cosign's
  download and, for a rollback, the backup's copies and the restore.
- **The portal's name** (``resolves``, B-12, B-20): it must resolve
  from this host, by ``getent ahosts``. That catches a typo and a
  name with no record; it does not prove the name reaches this host.

getent's and systemctl's answers are read as Podman's are (R-REF-10):
"absent" only by the documented status (``getent``: 2, no such key;
``systemctl is-active``: 3, not active); a timeout, any other status
or output of another form refuses. The
forms are the fakes' too, and task 8.1 proves them on a real Ubuntu
24.04 (B-16).
"""

import ipaddress
import re
import stat

from parishkit.hosttools import download, durable
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import OUTPUT_LIMIT, Call, Result, program_answer

from . import oneoff, paths, state

# The one system the installer supports (B-17): os-release's ID and
# VERSION_ID, and the kernel's names for its machine. Not aarch64 until an
# arm64 image ships (#2958): the release workflow builds Sync's image for
# amd64 alone, so on arm64 the run would change the host, then find no
# image it can run.
SYSTEM = ("ubuntu", "24.04")
MACHINES = ("x86_64",)
# The most of an os-release file that is read: Ubuntu's is under 1 KiB.
OS_RELEASE_LIMIT = 64 * 1024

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

# A unit of Sync's, by its name: the units' prefix (``state.UNIT``'s,
# and so the services quadlet makes of them), then ``.`` or ``-``, so
# not another program's whose name only starts the same.
SYNCS = re.compile(re.escape(state.UNIT_PREFIX) + "[.-]")
# systemd's jobs, one a line (JOB UNIT TYPE STATE), with no heading or
# footer; with no job, nothing at all, or systemctl's own words for it.
LIST_JOBS = ("list-jobs", "--no-legend", "--no-pager")
NO_JOBS = "No jobs running."
# How long a job for Sync's units is waited for, and how often systemd
# is asked again, in seconds (R-PROC-20; the PM's decision of
# 2026-12-09), and the grace a lookup that passes its limit is stopped
# with: short, since the wait's limit holds both of its waits.
JOBS_WAIT = 60.0
JOBS_GRACE = 1.0
JOBS_POLL = 2.0

# The ports Sync's Caddy listens on, and its unit, whose service is the
# only thing that may hold them already (B-19, B-15).
PORTS = (80, 443)
CADDY = f"{state.UNIT_PREFIX}-caddy.service"
# ``is-active --quiet`` says nothing and answers by its status alone: 0
# active, 3 not (inactive, failed, or no such unit).
IS_ACTIVE = ("is-active", "--quiet", CADDY)
INACTIVE = 3
# The kernel's tables of TCP sockets, a family each: the most of one
# that is read (a line a socket, some 150 bytes: about 27,000 sockets),
# the form of a socket's local address and port in each, of its state,
# and the state of one that listens (TCP_LISTEN, 10).
SOCKETS_LIMIT = 4 * 1024 * 1024
LOCAL = {
    "tcp": re.compile(r"[0-9A-F]{8}:[0-9A-F]{4}"),
    "tcp6": re.compile(r"[0-9A-F]{32}:[0-9A-F]{4}"),
}
STATE = re.compile(r"[0-9A-F]{2}")
LISTEN = "0A"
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


class Refused(Exception):
    """A check refuses the run: its message says why, and that nothing was
    changed."""


def assignments(data):
    """The ``NAME=value`` lines of an os-release file's bytes, as a dict;
    a value's one pair of quotes is dropped (os-release(5)), and a later
    line of a name replaces an earlier, as in the shell that file is
    written for. A comment that holds a ``=`` is kept under a name that
    starts with ``#``, which nothing asks for."""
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
    regular file, else ``/usr/lib/os-release``'s (B-17); ``ValueError``
    says why neither can be read.

    On Ubuntu the first is a link to the second, and no read follows a
    link, so the fallback, os-release(5)'s own, is the file read there.
    Each name is looked at first, with no link followed, and only a
    regular file is opened: anything else there (nothing, a link, a
    socket, a device) passes on to the fallback. A regular file that
    cannot be read whole (too large, an error) is never passed over for
    another that might say otherwise.
    """
    for path in (paths.OS_RELEASE, paths.OS_RELEASE_FALLBACK):
        try:
            if not stat.S_ISREG(store.lstat(path).st_mode):
                continue
            return assignments(store.read(path, OS_RELEASE_LIMIT))
        except FileNotFoundError:
            continue
        except OSError as error:
            raise ValueError(f"{path} cannot be read: {reason(error)}") from None
    raise ValueError(
        f"neither {paths.OS_RELEASE} nor {paths.OS_RELEASE_FALLBACK} is a regular file"
    )


def supported(store, machine):
    """Refuse (``Refused``) unless this is Ubuntu 24.04 on a machine the
    installer supports (B-17); ``machine`` is the host's
    (``Host.machine``). The refusal names what was found and what is
    required."""
    try:
        found = os_release(store)
    except ValueError as error:
        system = f"a system that could not be identified ({error})"
    else:
        name = found.get("ID") or "an unnamed system"
        system = f"{shown(name)} {shown(found.get('VERSION_ID') or '(no version)')}"
        if (found.get("ID"), found.get("VERSION_ID")) == SYSTEM and machine in MACHINES:
            return
    raise Refused(
        f"This installer installs Sync only on Ubuntu {SYSTEM[1]}, on "
        f"{' or '.join(MACHINES)}. This host is {system} on {shown(machine)}. "
        "Nothing was changed."
    )


def trusted_paths(store, *directories):
    """Refuse (``Refused``) unless each of ``directories``, the
    installer's own (``paths.OWN_DIRS``), is reached from ``/`` through
    directories only root can change, as far as it exists (B-18,
    R-OTH-11).

    The installer reads ``state.json`` and the record, and later writes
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
                "root's and writable by no one else, with no link on the "
                "way. Nothing was changed. Put that right, then run the "
                "installer again."
            ) from None


def _lookup(what, program, *arguments, limit=oneoff.CALL_LIMIT, grace=oneoff.GRACE):
    """A bounded lookup by ``program``, as Podman's are bounded."""
    return Call(what, (str(program), *arguments), limit, grace)


def _text(result):
    """What a lookup wrote, as text."""
    return (result.output or b"").decode("utf-8", "replace")


def systemd(store):
    """Refuse (``Refused``) a host without systemd: Sync runs as its
    units, and every later step asks ``systemctl``, which is then not
    there to ask."""
    if not state.present(store, paths.SYSTEMCTL):
        raise Refused(
            f"systemd is required: Sync runs as systemd units, and "
            f"{paths.SYSTEMCTL} is not on this host. Nothing was changed."
        )


def jobs(look, limit):
    """systemd's jobs, queued or running, for Sync's units, each as words
    for a message, asked within ``limit`` seconds; ``Refused`` if
    systemd's answer cannot be read.

    ``systemctl list-jobs`` lists every job; those of units ``SYNCS``
    matches are Sync's. Only status 0 answers (R-REF-10), with no job by
    no output or exactly ``NO_JOBS``, and otherwise lines of exactly a
    job's four fields, a number first: a line of any other form could be
    a job this cannot see, so it refuses.
    """
    listing = (paths.SYSTEMCTL, *LIST_JOBS)
    result = look(
        _lookup("listing systemd's jobs", *listing, limit=limit, grace=JOBS_GRACE)
    )
    status, said = program_answer(result, "systemctl")
    text = _text(result)
    rows = [line.split() for line in text.splitlines() if line.strip()]
    if text.strip() == NO_JOBS:
        rows = []
    if status != 0 or any(len(row) != 4 or not row[0].isdecimal() for row in rows):
        raise Refused(
            "Could not tell whether systemd has a job for Sync's units "
            f"({said}). Nothing was changed."
        )
    return [
        f"{shown(unit)} ({shown(kind)}, {shown(phase)}, job {number})"
        for number, unit, kind, phase in rows
        if SYNCS.match(unit)
    ]


def wait_for_jobs(look, supervisor, say):
    """Wait, at most ``JOBS_WAIT``, while systemd has a job for Sync's
    units, then refuse (``Refused``), naming each (R-PROC-20, B-15).

    Killing a ``systemctl`` client does not cancel the job it queued, so
    a killed run can leave systemd still starting or stopping Sync;
    changing anything meanwhile would race it. systemd is asked again
    every ``JOBS_POLL`` through the supervisor's pause, which a signal
    ends at once (R-PROC-2). The wait is said once (``say``), so it
    reaches the install log, and its refusal says what was waited for,
    the limit and the time spent.

    The whole wait is at most ``JOBS_WAIT``, stopping a lookup included.
    The supervisor stops a call at its limit and then waits its grace
    twice (after TERM, and after KILL), so each lookup's limit is the
    time left less twice ``JOBS_GRACE``; when that is nothing, no lookup
    is started, and the jobs last listed are refused. An answer that
    still comes after the deadline is no answer in time, whatever it
    says: the run refuses, saying so.
    """
    start = supervisor.syscalls.now()
    end = start + JOBS_WAIT
    waiting, listed = False, ""
    while True:
        now = supervisor.syscalls.now()
        budget = end - now - 2 * JOBS_GRACE
        if budget <= 0:
            raise Refused(
                f"systemd still has a job for Sync's units after {now - start:.0f} s "
                f"(the limit is {JOBS_WAIT:.0f} s, stopping a lookup included): "
                f"{listed}. Nothing was changed. Run the installer again once "
                "systemctl list-jobs shows none of them."
            )
        found = jobs(look, budget)
        now = supervisor.syscalls.now()
        if now > end:
            raise Refused(
                "Could not tell in time whether systemd has a job for Sync's "
                f"units: systemctl answered after {now - start:.0f} s (the limit "
                f"is {JOBS_WAIT:.0f} s). Nothing was changed."
            )
        if not found:
            return
        listed = ", ".join(found)
        if not waiting:
            say(
                f"Waiting up to {JOBS_WAIT:.0f} s for systemd to finish its "
                f"jobs for Sync's units: {listed}."
            )
            waiting = True
        supervisor.pause(min(end - 2 * JOBS_GRACE, now + JOBS_POLL))


def jobs_again(look):
    """systemd's jobs looked at once more, after the confirmation (task
    7.1e2b, R-PROC-20): ``Refused`` if one for Sync's units is there,
    naming each, or if systemd's answer cannot be read (``jobs``).

    ``wait_for_jobs`` found none before the question, which may then
    have waited up to its own limit: a job queued meanwhile (a timer, an
    administrator's ``systemctl``) is refused at once, never waited
    for, since the administrator has already answered and would wait
    unwarned. One lookup, within the same budget as each of the wait's.
    """
    found = jobs(look, JOBS_WAIT - 2 * JOBS_GRACE)
    if found:
        raise Refused(
            "systemd has a job for Sync's units that came after the "
            f"installer's first look found none: {', '.join(found)}. Nothing "
            "was changed. Run the installer again once systemctl list-jobs "
            "shows none of them."
        )


def entry(look, database, key):
    """The fields of getent's entry for ``key`` in ``database`` (``passwd``
    or ``group``: the name first, the ID third, a ``passwd`` entry's gid
    fourth), or None if there is none: getent's status 2 only
    (R-REF-10).

    A timeout or any other status refuses (``Refused``), and so does an
    answer that is not exactly one entry of the database's form: its
    count of fields (``FIELDS``), its IDs decimal, the key asked for at
    its place (a key of digits is the ID, any other the name), and
    nothing after it. Anything else proves nothing either way.
    """
    result = look(_lookup(f"looking up {database} {key}", paths.GETENT, database, key))
    status, said = program_answer(result, "getent")
    if status == NO_ENTRY:
        return None
    line, _, more = _text(result).partition("\n")
    fields = line.split(":")
    if (
        status != 0
        or more
        or _wrong(database, fields)
        or key != fields[2 if key.isdecimal() else 0]
    ):
        raise Refused(
            f"Could not look up {database} {key} ({said}). Nothing was changed."
        )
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
    bounded in time (``oneoff.CALL_LIMIT``) and in size (the
    supervisor's bound on any call's output): past either, the host's
    database is too large to check whole, and the refusal says so,
    since Sync wants a host of its own. A line that is no entry of the
    database's form (``_wrong``) refuses, naming its number and what is
    wrong; neither it nor any of getent's output is said, since it
    names the host's accounts.
    """
    kind = KINDS[database]
    result = look(_lookup(f"listing the {kind}s", paths.GETENT, database))
    status, _ = program_answer(result, "getent")
    entries = [line.split(":") for line in _text(result).splitlines()]
    if status is None:
        bound = f"listed more than {OUTPUT_LIMIT // 2**20} MiB"
        if result.ended.timed_out:
            bound = f"did not finish within {oneoff.CALL_LIMIT:.0f} s"
        raise Refused(
            f"Could not check every {kind} on this host: getent {database} {bound}. "
            f"This host's {kind} database is too large to check whole, and "
            "Sync wants a host of its own, without a large directory service "
            "enumerated into it. Nothing was changed."
        )
    bad = [
        f"line {at} {_wrong(database, fields)}"
        for at, fields in enumerate(entries, 1)
        if _wrong(database, fields)
    ]
    if status != 0 or bad:
        why = bad[0] if status == 0 else f"it exited with status {status}"
        raise Refused(
            f"Could not list the {kind}s (getent {database}: {why}). "
            "Nothing was changed."
        )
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
    or the name. The installer makes the account later (7.3); here it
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
                    f"be readable by that {kind}. Nothing was changed. Free "
                    f"{ids[0]} {number}, then run the installer again."
                )
            if has != want:
                raise Refused(
                    f"The {kind} {name} exists with {has}, not {want}, which "
                    f"Sync's image runs as. Nothing was changed. Remove that "
                    f"{kind}, or give it {want}, then run the installer again."
                )
            if database == "group" and found[3]:
                raise Refused(
                    f"The group {name} has members ({shown(found[3])}), who "
                    "could read what Sync's own account alone may. Nothing was "
                    "changed. Remove them from the group, then run the "
                    "installer again."
                )
    holders = [fields for fields in listing(look, "passwd") if number in fields[2:4]]
    others = [fields for fields in holders if fields[0] != name]
    if others or len(holders) > 1:
        listed = ", ".join(
            f"{shown(fields[0])} (uid {shown(fields[2])}, gid {shown(fields[3])})"
            for fields in others or holders
        )
        raise Refused(
            f"Only one account, {name}, may have uid or primary gid {number}, "
            f"which Sync runs as, but this host lists: {listed}. Nothing was "
            "changed. Free them, then run the installer again."
        )
    groups = [g for g in listing(look, "group") if number == g[2] or name == g[0]]
    if groups[1:] or [g for g in groups if [g[0], *g[2:]] != [name, number, ""]]:
        listed = ", ".join(
            f"{shown(g[0])} (gid {g[2]}, members: {shown(g[3]) or 'none'})"
            for g in groups
        )
        raise Refused(
            f"Only one group, {name}, without members, may have gid {number} "
            "or that name (a restore's copy of the database is readable by "
            f"that gid), but this host lists: {listed}. Nothing was changed. "
            "Remove the others and the members, then run the installer again."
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
                        "as Sync's in a user namespace. Nothing was changed. Move "
                        f"the range clear of {paths.ACCOUNT_ID}, then run the "
                        "installer again."
                    )
        except ValueError as error:
            raise Refused(
                f"Could not read the subordinate {what}s in {path}: {where}{error}. "
                "Nothing was changed."
            ) from None


def listening(data, family):
    """The ports the TCP sockets of ``family`` (``tcp`` or ``tcp6``)
    listen on, from the kernel's table of them, ``data``;
    ``ValueError`` says what is wrong with a table that cannot be read,
    naming a line by its number and never its text.

    The table is the kernel's (proc_pid_net(5)): a heading, then a line
    a socket, its fields parted by spaces, the second its local address
    and port and the fourth its state, all hexadecimal in capitals. It
    is read strictly: the heading must name those two columns at their
    places, and every other line must have both fields in exactly that
    form (``LOCAL``, ``STATE``). A line of any other form could be a
    listener this cannot see, so nothing is passed over, a blank line
    neither.
    """
    heading, *lines = data.decode("ascii", "replace").splitlines() or [""]
    names = heading.split()
    if names[:2] != ["sl", "local_address"] or names[3:4] != ["st"]:
        raise ValueError("line 1 is not the kernel's heading")
    ports = set()
    for at, line in enumerate(lines, 2):
        fields = line.split()
        if (
            len(fields) < 4
            or not LOCAL[family].fullmatch(fields[1])
            or not STATE.fullmatch(fields[3])
        ):
            raise ValueError(f"line {at} is not a socket's")
        if fields[3] == LISTEN:
            ports.add(int(fields[1][-4:], 16))
    return ports


def ports(look, sockets):
    """Refuse (``Refused``) if anything but Sync's own Caddy listens on
    port 80 or 443 (B-19, B-15), which the portal needs; ``sockets`` is
    the host's (``Host.sockets``).

    What listens is read from the kernel's tables of TCP sockets, IPv4's
    and IPv6's (``listening``), on any address: Caddy binds every one.
    A host without IPv6 has no second table, and so no listener there;
    one without the first, or with a table past ``SOCKETS_LIMIT``, or
    one that cannot be read, refuses, since a listener may be in what
    was not read. Only when a port is taken is systemd asked whether
    Caddy's unit is active (``IS_ACTIVE``): status 0 with no output is
    active, and the port is then Caddy's (an upgrade); 3 with no output
    is not, and the run refuses, naming the ports; anything else (a
    timeout, another status, any output) refuses as not told
    (R-REF-10). Nothing of the tables is ever said.
    """
    taken = set()
    for family in LOCAL:
        try:
            data = sockets(family, SOCKETS_LIMIT)
            if data is None and family == "tcp6":
                continue
            if data is None:
                raise ValueError("this host has none")
            if len(data) > SOCKETS_LIMIT:
                mebibytes = SOCKETS_LIMIT // 2**20
                raise ValueError(f"it lists more than {mebibytes} MiB of sockets")
            taken |= listening(data, family) & set(PORTS)
        except (OSError, ValueError) as error:
            # Never an OSError's own text, which may name anything.
            why = reason(error) if isinstance(error, OSError) else error
            raise Refused(
                "Could not tell what listens on ports 80 and 443 from the "
                f"kernel's table of {family} sockets: {why}. Nothing was changed."
            ) from None
    if not taken:
        return
    named = " and ".join(f"port {port}" for port in sorted(taken))
    result = look(
        _lookup("asking whether Sync's Caddy is active", paths.SYSTEMCTL, *IS_ACTIVE)
    )
    status, said = program_answer(result, "systemctl")
    if result.output or status not in (0, INACTIVE):
        raise Refused(
            f"Something listens on {named}, and systemd could not be asked "
            f"whether it is Sync's own Caddy ({said}). Nothing was changed."
        )
    if status == INACTIVE:
        raise Refused(
            f"Something other than Sync listens on {named} ({CADDY} is not "
            "active), and the portal needs ports 80 and 443 for itself. "
            "Nothing was changed. Stop and disable what listens there (sudo "
            "ss -ltnp names it), then run the installer again."
        )


def resolves(look, name):
    """Refuse (``Refused``) unless ``name``, the portal's (a name that
    passed the installer's ``public``, so it is shown as it is), resolves
    from this host: ``getent ahosts NAME``, bounded as every lookup
    (B-12).

    Status 2 refuses: getent gives it for a name that does not exist
    and for a resolver that failed alike, so one refusal says both.
    Status 0 must come with at least one line, every line exactly an
    address ``ipaddress`` reads and a kind of socket (``AHOSTS``), all
    ended; a timeout, any other status or any other answer refuses as
    not told (R-REF-10). Nothing getent wrote is ever said: the
    canonical name and the addresses are the resolver's words.

    Any well-formed address passes, a loopback one too, and none is
    compared with this host's (B-20: cloud images map the host's own
    name to ``127.0.1.1``, and a host behind NAT has no public address
    of its own). So this catches a typo and a name without a record;
    that the name reaches this host is proved by the HTTPS check (7.5)
    and from outside (8.1).
    """
    result = look(_lookup(f"resolving {name}", paths.GETENT, "ahosts", name))
    status, _ = program_answer(result, "getent")
    if status == NO_ENTRY:
        raise Refused(
            f"{name} does not resolve from this host (getent ahosts ended "
            "with status 2, which it gives for a name that does not exist "
            "and for a resolver that failed alike). Nothing was changed. "
            "Check the name for a typo, point its DNS record at this "
            "machine, or check this machine's DNS settings (an entry for the name "
            f"in {paths.HOSTS} also passes this check); then run the "
            "installer again."
        )
    if status == 0:
        why = _not_addresses(_text(result))
    else:
        # How it ended alone, without what it wrote.
        why = program_answer(Result(result.ended, None), "getent")[1]
    if why:
        raise Refused(
            f"Could not tell whether {name} resolves from this host (getent "
            f"ahosts: {why}). Nothing was changed."
        )


def _not_addresses(text):
    """What is wrong with ``getent ahosts``'s answer ``text``, in words
    that hold nothing of it, or "" for one or more whole lines, each an
    address's."""
    *lines, rest = text.split("\n")
    if rest or not lines:
        return "its answer is empty or does not end with a line's end"
    for at, line in enumerate(lines, 1):
        found = AHOSTS.fullmatch(line)
        try:
            ipaddress.ip_address(found[1] if found else "")
        except ValueError:
            return f"line {at} of its answer is not an address's"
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
            f"of it: {why}. Nothing was changed."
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
            f"change: {shown(str(refusal.component))} {refusal.why}. Nothing was "
            "changed."
        ) from None
    except OSError as error:
        raise Refused(
            f"Could not walk to {path}, {what}: {reason(error)}. Nothing was changed."
        ) from None


def swapfile(store):
    """What is at the installer's swapfile's name (``paths.SWAPFILE``),
    as an ``os.stat_result``, or None if nothing is; ``Refused`` unless
    it is a regular file.

    A look by the name itself, beside the kernel's table, whose names
    are never compared. Its directory is walked to from ``/`` and the
    name looked at there with no link followed. The installer writes
    its swapfile at this name (7.3), so a link there, or anything else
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
            f"Could not look at {path}, the installer's swapfile: {reason(error)}. "
            "Nothing was changed."
        ) from None
    finally:
        store.close(at)
    if not stat.S_ISREG(found.st_mode):
        raise Refused(
            f"{path} is the name the installer makes its swapfile at, and what "
            "is there is not a regular file (a link, a directory or something "
            "else). Nothing was changed. Look at it, move it away, then run "
            "the installer again."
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
            f"Could not read the size of Sync's database, {DATABASE}: "
            f"{reason(error)}. Nothing was changed."
        ) from None
    finally:
        for fd in (data, volume):
            if fd is not None:
                store.close(fd)
    if not all(stat.S_ISREG(file.st_mode) for file in found):
        raise Refused(
            f"Sync's database, {DATABASE}, or its -wal file is not a regular "
            "file, so its size cannot be told. Nothing was changed."
        )
    return sum(file.st_size for file in found)


def images_needed(exists, podman, installed, target):
    """Whether this run may pull images, so that the disk check counts
    them (the PM's decisions of 2026-12-09). ``exists`` answers whether
    Podman has an image (``oneoff.image_exists``, refusing an answer
    that is not a documented one, R-REF-10), ``podman`` is whether it
    is installed, ``installed`` is ``state.json``'s fields or None, and
    ``target`` the release this run installs.

    Only a run of the installed release whose every image is present
    pulls none: ``state.json`` names this release, and Podman has each
    image it names, Sync's and, if named, Caddy's. Otherwise they
    count, with no lookup: Podman not installed, no ``state.json``, a
    rehearsal or another release. The first image found absent settles
    it, so no other is asked for.
    """
    if not podman or installed is None or installed["release"] != target:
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
                f"{reason(error)}. Nothing was changed."
            ) from None
        finally:
            store.close(fd)
        if free is None:
            raise Refused(
                f"The filesystem of {at}, which this run writes to, reports "
                "no size (a tmpfs mounted without one), so the space left "
                "on it cannot be told. Nothing was changed."
            )
        return device, free, at
    raise Refused(
        f"Could not walk to {directory}, which this run writes to: {paths.ROOT} "
        "is not there. Nothing was changed."
    )


def disk(store, *, read, exists, say, podman, installed, record, target, backup):
    """Refuse (``Refused``) unless every filesystem this run writes to
    has room for what it writes there and a margin (B-21, as the PM's
    decisions of 2026-12-09 amend it).

    ``read`` is the host's table of swap (``Host.swaps``), ``exists``
    and ``podman`` are ``images_needed``'s, ``installed`` and
    ``record`` are ``state.json``'s fields and the unfinished change's
    record (each None if there is none), ``target`` is the release
    this run installs, and ``backup`` is the size of ``--rollback``'s
    backup, or None without one. What is counted, each term on the
    filesystem of the directory it is written in:

    - the swapfile, ``SWAPFILE_SIZE``, in ``/`` (``swap_needed``);
    - the snapshot, twice the database's size (``database_size``; 0
      when it is not found), in the state directory, whenever a record
      exists or ``state.json`` names another release than this one.
      Twice, since while it is made (7.4) a one-off's copy, the
      image's user's, and root's own copy of that are both there, as
      a backup's are. The size
      found is said (``say``), so the install log has what the
      decision was made on; a run that counts no snapshot looks for no
      database and says nothing of one;
    - for a rollback, the backup's size twice, its kept copy and the
      copy staged for the restore, both in the state directory, and
      the restore itself in the data volume: the larger of the backup
      and the database, since SQLite writes the backup's pages into
      the live database, which may grow to the backup's size, and
      journals the pages it replaces, at most the database's size;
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
    database = 0
    if record is not None or (installed is not None and installed["release"] != target):
        size = database_size(store)
        if size is None:
            say(f"The database was not found at {DATABASE} (counted 0).")
        else:
            say(f"The database is {size} bytes ({DATABASE} with its -wal, if any).")
        database = size or 0
        snapshot = "the snapshot of the database and its working copy"
        terms.append((snapshot, 2 * database, paths.STATE_DIR))
    if backup is not None:
        terms += [
            ("the kept copy of the backup", backup, paths.ROLLBACK_DIR),
            ("the copy of the backup staged for the restore", backup, paths.RESTORING),
            ("the restore into the database", max(backup, database), VOLUME),
        ]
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
    if free < with_images and images_needed(exists, podman, installed, target):
        count("the images", IMAGES, paths.STORAGE_DIR)
    short = [
        f"The filesystem of {directory} has {free // MIB} MiB free, and this "
        f"run needs {shown_need} MiB there: "
        f"{', '.join([*parts, f'a margin of {MARGIN // MIB} MiB'])}."
        for directory, free, need, parts, shown_need in found.values()
        if free < need
    ]
    if short:
        raise Refused(
            f"There is not enough free disk space for this run. {' '.join(short)} "
            "Free that space, then run the installer again. Nothing was changed."
        )
