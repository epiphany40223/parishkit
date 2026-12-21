"""The shared platform checks against the CI job's container (tier P,
#3527).

What tier L's fakes only assume (tests/hosttools/test_platforms.py), on
the machine the tier P job's container is (Ubuntu 24.04, as the hosts
the tools support): os-release read through the real adapter, where
``/etc/os-release`` is a link and the fallback is the file read; the
kernel's machine; no SELinux; no other ParishKit product; and real
programs' versions read through the real host's ``run`` (GNU's timeout,
in the image, and curl, which the job installs). The container is the
passing case for all of these. What a container is not, it is refused
for, in the checks' own words: it was not started by systemd, and has
no OpenSSH server and no running systemd to ask about the clock. No
endpoint is reached, and nothing here changes the container.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

from pathlib import PurePosixPath  # noqa: E402

from parishkit.hosttools import platforms  # noqa: E402
from parishkit.hosttools.host import Host  # noqa: E402
from parishkit.hosttools.platforms import (  # noqa: E402
    PASS,
    REFUSE,
    WARN,
    Needs,
    Program,
)
from parishkit.sync.host import oneoff  # noqa: E402

# Programs the container has, each asked for its version for real.
TIMEOUT = Program(
    PurePosixPath("/usr/bin/timeout"),
    "coreutils",
    "Limits need GNU's timeout.",
    version=("--version",),
    pattern=r"timeout \(GNU coreutils\) [0-9.]+",
    wanted="GNU's timeout",
)
CURL = Program(
    PurePosixPath("/usr/bin/curl"),
    "curl",
    "Downloads need it.",
    version=("--version",),
    pattern=r"curl ([0-9]+\.[0-9]+\.[0-9]+) .*",
    floors=((7, 81, 0),),
    wanted="curl 7.81.0 or newer",
)
NEEDS = Needs("example", "docker", platforms.SUPPORTED, (TIMEOUT, CURL))


def test_the_ci_container_passes_what_a_container_can(machine):
    supervisor, reports = machine
    host = Host(oneoff.check, supervisor)
    found = {
        finding.check: finding
        for finding in platforms.findings(
            host.durable(), host.run, host.now(), host.machine(), NEEDS
        )
    }
    for check in ("Release", "SELinux", "Other products", "timeout", "curl"):
        assert found[check].verdict == PASS, found[check]
    assert found["Release"].text == "Ubuntu 24.04"
    assert found["curl"].text.startswith("curl 8.")
    # Ubuntu 24.04's end is ahead: warned of from 90 days before it.
    assert found["End of support"].verdict in (PASS, WARN)
    # CI's runners are x86_64; a container on an arm64 developer machine
    # is aarch64, which is refused until arm64 is supported (#2958).
    if host.machine() == "x86_64":
        assert found["Machine"].verdict == PASS
    else:
        assert found["Machine"].verdict == REFUSE
        assert "This host is aarch64" in found["Machine"].text
    # What a container is not.
    assert found["systemd"].verdict == REFUSE
    assert "not started by systemd" in found["systemd"].text
    assert found["Post-quantum SSH"].verdict == REFUSE
    assert "/usr/sbin/sshd is not installed" in found["Post-quantum SSH"].text
    assert found["Clock"].verdict == REFUSE
    # Every call ended as asked, so the supervisor said nothing.
    assert reports == []
