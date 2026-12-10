"""The installer's checks of the host itself, before any change.

The host-tooling spec's Layout (``preflight``; the PM's decision of
2026-12-09, in place of B-26) and The installer. Each check only looks,
and refuses (``Refused``) in its own words, saying nothing was changed
(R-REF-12). Pure logic: over the ``durable`` store it is given, and
``look``, which runs one ``supervise.Call`` unheld and returns its
``supervise.Result`` (the run's ``plain_run``), so all of it is tested
against the fake host's getent and systemctl.

- **The system** (``supported``, B-17): Ubuntu 24.04 on x86_64 or
  aarch64, the only one the installer is built and tested for. It is
  checked before the install log is opened, so an unsupported host gets
  no log directory.
- **Its own directories** (``trusted_paths``, B-18): each directory the
  installer keeps Sync's files in must be reached from ``/`` through
  directories only root can change, as far as it exists. This comes
  first under the locks, before ``state.json`` or the record is read:
  what is read there decides the whole run.
- **systemd** (``systemd``): without ``systemctl`` there is none, and
  the installer needs it; then **its jobs** (``wait_for_jobs``,
  R-PROC-20, B-15): a job queued or running for one of Sync's units
  (one a killed run's ``systemctl`` left) is waited for, bounded, then
  refused, naming it.
- **The account** (``account``, R-REF-14): uid and gid 10001, which
  Sync's containers run as and its keys belong to, must be free or
  ``parishkit-sync``'s, and in no range of subordinate IDs
  (``subordinate``).
- **Ports 80 and 443** (``ports``, B-19): free, or held while Sync's
  own Caddy is active; read from the kernel's tables of TCP sockets,
  which the host gives as they are and ``listening`` reads strictly.
- **Swap** (``swaps``, B-21): the swap in use, from the kernel's
  table of it, read as strictly; what the disk check (task 7.1d2b)
  counts its swapfile by. No flow calls it yet.

getent's and systemctl's answers are read as Podman's are (R-REF-10):
"absent" only by the documented status (``getent``: 2, no such key;
``systemctl is-active``: 3, not active); a timeout, any other status
or output of another form refuses. The
forms are the fakes' too, and task 8.1 proves them on a real Ubuntu
24.04 (B-16).
"""

import re
import stat

from . import durable, oneoff, paths, state
from .output import shown
from .supervise import OUTPUT_LIMIT, Call, program_answer

# The one system the installer supports (B-17): os-release's ID and
# VERSION_ID, and the kernel's names for its machine.
SYSTEM = ("ubuntu", "24.04")
MACHINES = ("x86_64", "aarch64")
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
            raise ValueError(f"{path} cannot be read: {error.strerror}") from None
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
        raise ValueError(f"it is no plain file ({error.strerror})") from None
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
            why = error
            if isinstance(error, OSError):
                # Never the error's own text, which may name anything.
                why = error.strerror or "it cannot be read"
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
        why = error
        if isinstance(error, OSError):
            # Never the error's own text, which may name anything.
            why = error.strerror or "it cannot be read"
        raise Refused(
            "Could not tell whether this host has swap from the kernel's table "
            f"of it: {why}. Nothing was changed."
        ) from None
