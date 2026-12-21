"""The real host's own looks at the machine (tier P, task 7.1d).

``Host.sockets`` against the kernel's real tables of TCP sockets, read
by ``preflight.listening`` as the installer's port check reads them
(B-19): sockets the test itself listens on, in the container's own
network namespace, as root (ports 80 and 443 need it). Nothing here
starts a program; ``systemctl is-active`` needs a running systemd, and
is task 8.1's to prove. And ``Host.swaps`` against the kernel's real
table of the swap in use, read by ``preflight.swaps`` (task 7.1d2a).
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import errno  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import host as real  # noqa: E402
from parishkit.hosttools.supervise import Ended, Result  # noqa: E402
from parishkit.sync.host import oneoff, preflight  # noqa: E402

FOUR_MIB = 4194304


def listener(family, address, port=0):
    """A socket listening at ``address`` and ``port`` (0: any free one)."""
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        # A connection an earlier test closed may leave its port in
        # TIME_WAIT; SO_REUSEADDR lets a listener take the port anyway
        # (never past one that still listens), as a server would.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((address, port))
        sock.listen()
    except BaseException:
        sock.close()
        raise
    return sock


def listening(family):
    """The ports the kernel's table of ``family`` shows listeners on."""
    return preflight.listening(
        real.Host(oneoff.check).sockets(family, FOUR_MIB), family
    )


def inactive(call):
    """systemd's answer for a unit that is not active."""
    return Result(Ended(3, 0.1), b"")


def test_the_kernels_table_lists_what_listens_on_80_and_443_and_no_more():
    assert not {80, 443} & listening("tcp")
    preflight.ports(None, real.Host(oneoff.check).sockets)
    with listener(socket.AF_INET, "127.0.0.1", 80) as local:
        with listener(socket.AF_INET, "0.0.0.0", 443):  # noqa: S104
            assert {80, 443} <= listening("tcp")
            with pytest.raises(preflight.Refused, match="on port 80 and port 443 "):
                preflight.ports(inactive, real.Host(oneoff.check).sockets)
        # A connected socket's port is not one that listens.
        with socket.create_connection(("127.0.0.1", 80)) as client:
            connected, _ = local.accept()
            with connected:
                assert client.getsockname()[1] not in listening("tcp")
        with pytest.raises(preflight.Refused, match="listens on port 80 [(]"):
            preflight.ports(inactive, real.Host(oneoff.check).sockets)
    assert not {80, 443} & listening("tcp")


def test_a_table_longer_than_one_read_is_read_whole_and_bounded():
    # The kernel gives a table a piece a read: 200 listeners are some
    # 30 KiB of it.
    opened = [listener(socket.AF_INET, "127.0.0.1") for _ in range(200)]
    try:
        assert {sock.getsockname()[1] for sock in opened} <= listening("tcp")
        # At most the limit and one byte more, so "too large" can be told.
        cut = real.Host(oneoff.check).sockets("tcp", 10)
        assert (
            cut == b"  sl  local"
            and len(real.Host(oneoff.check).sockets("tcp", 4095)) == 4096
        )
    finally:
        for sock in opened:
            sock.close()


def test_a_table_the_kernel_does_not_have_is_none(monkeypatch):
    monkeypatch.setitem(real.SOCKETS, "tcp6", "/proc/net/tcp6-of-no-kernel")
    assert real.Host(oneoff.check).sockets("tcp6", FOUR_MIB) is None
    preflight.ports(None, real.Host(oneoff.check).sockets)


def test_ipv6_listeners_are_read_whatever_this_kernel_and_its_lo_give():
    # Three forms, each asserted, none skipped: a kernel without IPv6
    # has no table; with one, a listener on every address is listed
    # whatever lo has; then, one whose lo has no ::1 (as some containers
    # without a network) refuses the bind, and lists nothing there; a
    # real host's lo has ::1, and its listener is listed (8.1's fact).
    if not os.path.exists(real.SOCKETS["tcp6"]):
        assert real.Host(oneoff.check).sockets("tcp6", FOUR_MIB) is None
        with pytest.raises(OSError) as refused:
            socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        assert refused.value.errno == errno.EAFNOSUPPORT
        return
    assert not {80, 443} & listening("tcp6")
    # A listener on every address of both families, as most servers'
    # are, needs no address on lo, and is in the IPv6 table alone.
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as both:
        both.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        # The 80-and-443 node's connection to 127.0.0.1:80 leaves port 80
        # in TIME_WAIT, which a dual-stack bind meets (EADDRINUSE in the
        # container, 2026-12-09) without SO_REUSEADDR.
        both.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        both.bind(("::", 80))
        both.listen()
        assert 80 in listening("tcp6") and 80 not in listening("tcp")
        table = real.Host(oneoff.check).sockets("tcp6", FOUR_MIB)
        assert b" 00000000000000000000000000000000:0050 " in table
        with pytest.raises(preflight.Refused, match="listens on port 80 [(]"):
            preflight.ports(inactive, real.Host(oneoff.check).sockets)
    assert 80 not in listening("tcp6")
    try:
        sock = listener(socket.AF_INET6, "::1", 443)
    except OSError as error:
        assert error.errno == errno.EADDRNOTAVAIL
        assert 443 not in listening("tcp6")
        return
    with sock:
        assert 443 in listening("tcp6") and 443 not in listening("tcp")
        table = real.Host(oneoff.check).sockets("tcp6", FOUR_MIB)
        assert b" 00000000000000000000000001000000:01BB " in table
    assert 443 not in listening("tcp6")


def names(table):
    """The first word of each line of a table."""
    return [line.split()[0] for line in table.splitlines()]


def test_the_kernels_table_of_swap_is_read_whole_strictly_and_bounded():
    # Whatever swap the container shows (Docker shows its machine's),
    # so no particular one is asserted; what is used changes between
    # two reads, so the names are compared, not the whole table.
    with open("/proc/swaps", "rb") as table:
        independent = table.read()
    host = real.Host(oneoff.check)
    found = host.swaps(65536)
    assert names(found) == names(independent)
    heading = (b"Filename", b"Type", b"Size", b"Used", b"Priority")
    assert tuple(found.split(b"\n")[0].split()) == heading
    read = preflight.swaps(host.swaps)
    assert [entry[0] for entry in read] == names(found)[1:]
    for _, kind, size, used, _ in read:
        assert kind in ("partition", "file") and 0 <= used <= size
    # At most the limit and one byte more, so "too large" can be told.
    assert host.swaps(10) == found[:11] and host.swaps(0) == found[:1] == b"F"


def test_a_host_without_the_table_of_swap_cannot_tell(monkeypatch):
    monkeypatch.setattr(real, "SWAPS", "/proc/swaps-of-no-kernel")
    assert real.Host(oneoff.check).swaps(65536) is None
    assert preflight.swaps(real.Host(oneoff.check).swaps) is None
