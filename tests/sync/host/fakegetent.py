"""The fake getent: what ``SyncHost.run`` answers a getent call with.

The host-tooling spec's Testing (The host boundary). It keeps the host's
accounts (name to uid and gid) and groups (name to gid) and answers the
lookups the installer makes, as glibc's getent does:

- ``passwd KEY`` and ``group KEY``: the entry whose name is KEY, or,
  for a KEY of digits, whose ID it is, as one line (``NAME:x:UID:GID:…``,
  ``NAME:x:GID:``) with status 0; status 2 and no output when there is
  none (getent's documented "one or more supplied key could not be
  found");
- ``passwd`` or ``group`` with no key: every account, or every group,
  one a line, with status 0;
- ``ahosts NAME``: for each address ``names`` has for NAME, glibc's
  three lines (``STREAM``, ``DGRAM``, ``RAW``), the name on the first
  line of all, with status 0; status 2 and no output for a name it
  has none for, as for a resolver that failed.

``scripted`` makes the next lookup in a database (the listing of every
account: ``enumerate``; of every group: ``groups``) answer an
``Outcome`` of the test's instead (a failure, a timeout, an entry of
another form, a group with members or listed twice).
Anything else (another database, more than one key) fails the test.
Part of the fake host's harness, held to the structural rules.
"""

from dataclasses import dataclass, field

from hosttools.fakeprogram import Outcome, ended

# getent's status for a key that is not there.
NO_ENTRY = 2


@dataclass
class FakeGetent:
    """The host's accounts and groups, and the calls made of getent."""

    accounts: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)
    scripted: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def __call__(self, argv, call):
        """Answer one call: ``argv`` is getent's own argument list."""
        arguments = tuple(argv[1:])
        self.calls.append(arguments)
        database = arguments[0] if arguments else ""
        whole = arguments in (("passwd",), ("group",))
        script = ("enumerate", "groups")[database == "group"] if whole else database
        if self.scripted.get(script):
            return ended(self.scripted[script].pop(0), call)
        if database == "ahosts" and len(arguments) == 2:
            return ended(self._ahosts(arguments[1]), call)
        if database not in ("passwd", "group") or len(arguments) != 2 - whole:
            raise AssertionError(f"the fake getent does not model: getent {arguments}")
        entries = {
            "passwd": [
                (name, uid, f"{name}:x:{uid}:{gid}:::\n")
                for name, (uid, gid) in self.accounts.items()
            ],
            "group": [
                (name, gid, f"{name}:x:{gid}:\n") for name, gid in self.groups.items()
            ],
        }[database]
        if whole:
            listed = "".join(line for _, _, line in entries)
            return ended(Outcome(0, listed.encode()), call)
        key = arguments[1]
        for name, number, line in entries:
            # A key of digits is looked up as an ID, as getent does.
            if key == (str(number) if key.isdecimal() else name):
                return ended(Outcome(0, line.encode()), call)
        return ended(Outcome(NO_ENTRY), call)

    def _ahosts(self, name):
        """``getent ahosts NAME``'s answer, as glibc writes it."""
        lines = [
            f"{address:<15} {kind:<6} "
            for address in self.names.get(name, ())
            for kind in ("STREAM", "DGRAM", "RAW")
        ]
        if not lines:
            return Outcome(NO_ENTRY)
        lines[0] += name
        return Outcome(0, "".join(f"{line}\n" for line in lines).encode())
