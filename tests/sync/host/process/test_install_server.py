"""The programs that change the server, against a real Ubuntu 24.04 (tier P).

What the fakes of tier L only assume, as far as it can be seen without changing a
server: that each program is where ``paths`` says and knows the options it is given,
and that a file which ``fallocate`` fills has every block on the disk, as the check
of the disk counts it, and then takes ``mkswap``'s header.

No account is added, no swap turned on, no fstab read and no service asked: the two
programs of accounts only print their help, the two of the swapfile get a small file
in the test's own directory, and ``swapon`` is never started.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import os  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools.supervise import Call  # noqa: E402
from parishkit.sync.host import install_server, paths  # noqa: E402

from .test_syscalls import read  # noqa: E402

SIZE = 8 * 1024 * 1024
# These only keep a stuck program from hanging the job.
LIMIT, GRACE = 60, 5


def options(name):
    """The long options of one of the installer's calls."""
    return [word for word in install_server.CALLS[name] if word.startswith("--")]


@pytest.mark.parametrize(
    ("name", "program", "count"),
    [
        ("add group", paths.GROUPADD, 2),
        ("add account", paths.USERADD, 7),
        ("allocate", paths.FALLOCATE, 1),
    ],
)
def test_each_program_knows_the_options_it_is_given(
    machine, output, name, program, count
):
    supervisor, reports = machine
    asked = Call(name, (str(program), "--help"), LIMIT, GRACE, output=output.fileno())
    assert (supervisor.run(asked).status, reports) == (0, [])
    said = read(output)
    assert len(options(name)) == count
    for option in options(name):
        assert f"{option} " in said, option


def test_the_shell_of_syncs_account_is_there():
    assert os.access(paths.NO_LOGIN, os.X_OK) and not os.path.exists(paths.NO_HOME)


def test_a_file_of_fallocates_is_whole_and_takes_mkswaps_header(machine, trusted):
    supervisor, reports = machine
    path = trusted / "swapfile"
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    made = os.stat(path)
    fill = (str(paths.FALLOCATE), "--length", str(SIZE), str(path))
    assert supervisor.run(Call("fallocate", fill, LIMIT, GRACE)).status == 0
    whole = os.stat(path)
    assert whole.st_size == SIZE and whole.st_blocks * 512 >= SIZE
    prepare = (str(paths.MKSWAP), str(path))
    assert supervisor.run(Call("mkswap", prepare, LIMIT, GRACE)).status == 0
    with open(path, "rb") as file:
        # The kernel's mark, at the end of the first page.
        page = os.sysconf("SC_PAGE_SIZE")
        assert file.read(page)[-10:] == b"SWAPSPACE2"
    after = os.stat(path)
    assert (after.st_ino, after.st_mode, after.st_size) == (
        made.st_ino,
        made.st_mode,
        SIZE,
    )
    assert reports == []
