"""The programs Stewardship's updater may run, checked before each call.

The real ``Host`` and the fake host are each given ``check``, which they
call before they start anything, whatever the flow built (as Sync's
tools give theirs ``oneoff.check``). The updater runs curl, for every
download, and its pinned cosign, through the descriptor it checked
(``Call.program_fd``); an update run's check (``docker.check``) adds the
hooks' own calls (``docker.CALLS``) and hands every other call to this
one. A call of any other program is refused (``Unsafe``) before it
starts.

``--check-host`` runs under a check of its own, ``check_host``: the
platform checks' calls for Stewardship's needs and the update policy's
question of the server's zone (#3639), each whole, and nothing else, so
no other mode gains a program by it.
"""

from parishkit.hosttools import platforms
from parishkit.hosttools.locks import program

from . import needs, paths

# Each program the updater runs, by its absolute path.
ALLOWED = (str(paths.CURL), str(paths.COSIGN))
# Each call ``--check-host`` makes, by its whole argument list: with GNU's
# ``timeout`` by its other name, where a server has it (``needs.on``).
GNU_TIMEOUT_CALL = (str(paths.GNU_TIMEOUT), *needs.TIMEOUT.version)
HOST_CHECKS = platforms.calls(needs.NEEDS) | {
    platforms.ZONE_CALL,
    GNU_TIMEOUT_CALL,
}


class Unsafe(Exception):
    """A call the updater must never make: the message says which."""


def check(call):
    """Refuse a call of any program but ``ALLOWED``'s, and a call through
    a held descriptor of any but the pinned cosign (the one program the
    supervisor the updater builds runs that way, ``Layout.held_programs``)."""
    held = paths.LAYOUT.held_programs
    if call.program_fd is not None and call.argv[0] not in held:
        raise Unsafe(
            f"{call.what}: only {', '.join(held)} may run through a held descriptor"
        )
    argv = program(call)
    if argv[0] not in ALLOWED:
        raise Unsafe(f"{call.what}: the updater runs only {', '.join(ALLOWED)}")


def check_host(call):
    """``--check-host``'s check: refuse a call whose argument list is not
    exactly one of ``HOST_CHECKS``, and any given an environment, a
    lock or a held descriptor, which none of those is."""
    given = call.env or call.locks or call.program_fd is not None
    if given or call.argv not in HOST_CHECKS:
        raise Unsafe(f"{call.what}: not a call the check of this host makes")
