"""What an update of Sync needs of its host (tier L): ``needs``, held to what
uses it. The checks themselves are the shared tests'
(``tests/hosttools/test_platforms.py``)."""

import re
from pathlib import Path

from parishkit.hosttools import cosign, platforms, releases
from parishkit.hosttools.supervise import Call
from parishkit.sync.host import needs, oneoff, paths, release, tools

ROOT = Path(__file__).resolve().parents[3]


def test_syncs_tools_support_what_their_runtime_checks_say():
    assert needs.NEEDS.releases == (platforms.UBUNTU_2404,)
    assert platforms.runtime_words(needs.RELEASES) == tools.PLATFORM
    assert (needs.NEEDS.product, needs.NEEDS.runtime) == ("sync", "podman")


def test_podman_is_asked_its_version_by_a_call_the_run_time_check_takes():
    podman = needs.PROGRAMS[0]
    oneoff.check(Call("x", (str(paths.PODMAN), *podman.version), 5, 1))
    asked = {
        said: (found := re.fullmatch(podman.pattern, said)) and found[1]
        for said in ("4.9.3", "5.4.2+ds1", "5.0.0-rc1", "podman version 4.9.3", "")
    }
    assert asked == {
        "4.9.3": "4.9.3",
        "5.4.2+ds1": "5.4.2",
        # A pre-release is none of the versions Sync runs on.
        "5.0.0-rc1": None,
        "podman version 4.9.3": None,
        "": None,
    }
    assert podman.floors == ((4, 9, 3),) and "4.9.3" in podman.wanted


def test_every_registry_and_download_host_an_update_asks_is_an_endpoint():
    # The hosts a redirect leads to cannot be held to anything (needs).
    hosts = {url.removeprefix("https://").rstrip("/") for url in needs.ENDPOINTS}
    assert release.SYNC_REPOSITORY.split("/")[0] in hosts
    caddy = (ROOT / "deploy/sync/caddy-image").read_text()
    assert caddy.startswith("docker.io/")
    assert {"registry-1.docker.io", "auth.docker.io"} <= hosts
    # Names of what a signature says, which nothing connects to.
    words = {"slsa.dev", "spdx.dev"}
    for module in (cosign, releases):
        source = Path(module.__file__).read_text()
        named = set(re.findall(r"https://([a-z.]+)/", source))
        assert named - words and named <= hosts | words
