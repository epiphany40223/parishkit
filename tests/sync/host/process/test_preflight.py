"""The installer's checks of the host against a real Ubuntu 24.04 (tier P,
task 7.1c).

What the fakes of tier L only assume, on the machine the tier P job's
container is (Ubuntu 24.04, as the hosts the installer supports):
``Host.machine`` against ``uname -m``; os-release read through the real
adapter, where ``/etc/os-release`` is a link and the fallback is the
file read (B-17); and the real getent's statuses, 0 for an entry and 2
for none, and its listings of every account and group, through the
real host's ``run`` (R-REF-10, B-16); and the subordinate IDs, the
stock files' and a range over 10001 in a file of the test's own
(R-REF-14). systemctl needs a running systemd, which a container has
not: its answers are task 8.1's to prove. Nothing here changes the
container but that file, in a scratch directory removed afterwards.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import os  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.sync.host import paths, preflight  # noqa: E402
from parishkit.sync.host.host import Host  # noqa: E402
from parishkit.sync.host.supervise import Call  # noqa: E402

from .test_syscalls import read  # noqa: E402


def test_the_machine_is_what_uname_names(machine, output):
    supervisor, reports = machine
    # uname ends at once; its limit (10 s) and grace (1 s) only keep a
    # stuck child from hanging the tier P job (R-REF-14, #2225), as
    # process/test_syscalls.py's ``sh`` is bounded.
    uname = Call("uname", ("/usr/bin/uname", "-m"), 10, 1, output=output.fileno())
    assert (supervisor.run(uname).status, reports) == (0, [])
    assert Host().machine() == read(output).strip()
    # The tier P job runs on a machine the installer supports.
    assert Host().machine() in preflight.MACHINES


def test_ubuntus_os_release_is_read_through_its_fallback_and_supported():
    # /etc/os-release is a link there, which no read follows (B-17).
    assert os.path.islink(paths.OS_RELEASE)
    assert not os.path.islink(paths.OS_RELEASE_FALLBACK)
    store = Host().durable()
    found = preflight.os_release(store)
    assert (found["ID"], found["VERSION_ID"]) == preflight.SYSTEM
    preflight.supported(store, Host().machine())


def test_the_real_getent_gives_0_for_an_entry_and_2_for_none(machine):
    supervisor, reports = machine
    look = Host(supervisor).run
    assert preflight.entry(look, "passwd", "0")[:3] == ["root", "x", "0"]
    assert preflight.entry(look, "passwd", "root")[2] == "0"
    assert preflight.entry(look, "group", "root")[::2] == ["root", "0"]
    # The container has no Sync: nothing has its number or its name.
    for database in ("passwd", "group"):
        for key in (str(paths.ACCOUNT_ID), paths.ACCOUNT):
            assert preflight.entry(look, database, key) is None
    # With no key it lists every account, each a passwd entry, root's
    # among them (status 0: ``accounts`` refuses any other).
    accounts = preflight.listing(look, "passwd")
    assert ["root", "x", "0", "0"] in [found[:4] for found in accounts]
    # And every group, each a group entry of four fields, root's too.
    assert ["root", "x", "0", ""] in preflight.listing(look, "group")
    preflight.account(look)
    assert reports == []


def test_the_stock_subordinate_ids_are_read_and_are_clear_of_10001():
    # Ubuntu ships both files, root's and 0644 (they may be empty), and
    # starts its ranges at 100000.
    for path, _ in preflight.SUBORDINATE:
        assert os.path.isfile(path) and not os.path.islink(path)
    preflight.subordinate(Host().durable())


@pytest.mark.parametrize(
    ("content", "said"),
    [
        (b"alice:100000:65536\n\nbob:9002:1000", "Line 3 of {} (bob's) lends the u"),
        (b"alice:10001:1\n", "Line 1 of {} (alice's) lends the uids 10001 to 10001"),
        (b"alice:10002:5\nbob:9001:1000\n", None),
        (b"# alice\n", "in {}: line 1 has 1 fields, not 3"),
    ],
)
def test_a_range_over_10001_in_a_real_file_is_refused(trusted, content, said):
    path = trusted / "subuid"
    Path(path).write_bytes(content)
    os.chmod(path, 0o644)
    files = ((path, "uid"),)
    if said is None:
        return preflight.subordinate(Host().durable(), files)
    with pytest.raises(preflight.Refused) as refused:
        preflight.subordinate(Host().durable(), files)
    assert said.format(path) in str(refused.value)
