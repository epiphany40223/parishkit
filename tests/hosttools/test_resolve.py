"""The shared resolution's walk (tier L, #3526): which release it chooses,
and its time bound, with a product that is not Sync.

The walk's downloads and cosign checks are each product's tests', run
through its updater against the fake host (Stewardship's,
``tests/stewardship/host/test_update.py``); here each release's verified
record is given (``Walker.verified``), so the order of the walk's rules
shows alone. Nothing here starts a program.
"""

import pytest

from parishkit.hosttools import releases, resolve

from .fakefs import Clock
from .test_cosign import PINNED, SIGNER

PRODUCT = releases.Product(
    name="example", signer=SIGNER, image_field="example_image", paired=()
)
SOURCE = resolve.Source(product=PRODUCT, pinned=PINNED, report="https://example.org")
RUNNING = "1.50.0"
NEEDS = (("postgres-18", "upgrade-guide#postgres-18"),)


def record(version, min_from=RUNNING, prerequisites=()):
    """Release ``version``'s verified record, as ``releases.record`` reads
    one."""
    return releases.Record(
        version=version,
        image=f"ghcr.io/epiphany40223/parishkit/example@sha256:{'c' * 64}",
        min_from=min_from,
        updater=None,
        paired={},
        prerequisites=prerequisites,
        schema_change=None,
        unread=(),
        unknown=(),
    )


class Run:
    """What the walk uses of its run: a host's clock, what it says, and
    the step in hand."""

    def __init__(self, clock):
        self.host = type("Host", (), {"clock": clock})()
        self.said = []
        self.step = None

    def say(self, text):
        """Keep what the walk says."""
        self.said.append(text)


class Walker(resolve.Resolver):
    """The resolution with each release's verified record given, and the
    versions it verified, in order."""

    def __init__(self, records, clock=None, limit=None):
        super().__init__(SOURCE, Run(clock or Clock()), 3, 4, RUNNING, limit)
        self.records = records
        self.seen = []

    def verified(self, tag, version):
        """The given record of ``version``."""
        self.seen.append(version)
        return self.records[version]


def newer(*versions):
    """Releases as ``releases.newer`` gives them: newest first."""
    ordered = sorted(versions, key=releases.parts, reverse=True)
    return [(f"example-v{version}", version) for version in ordered]


def test_the_newest_that_fits_before_the_first_that_waits_is_chosen():
    walker = Walker(
        {
            "1.51.0": record("1.51.0"),
            "1.52.0": record("1.52.0", min_from="1.51.0"),
            "1.53.0": record("1.53.0", prerequisites=NEEDS),
            "1.54.0": record("1.54.0"),
        }
    )
    found = walker.walk(newer("1.51.0", "1.52.0", "1.53.0", "1.54.0"))
    assert found.chosen[:2] == ("example-v1.51.0", "1.51.0")
    assert found.passed == (
        ("example-v1.52.0", "it installs only over 1.51.0 or later, and 1.50.0 runs"),
    )
    assert found.waits[0] == "example-v1.53.0"
    # Every later release waits behind it, and is never verified (P-16).
    assert walker.seen == ["1.51.0", "1.52.0", "1.53.0"]


def test_a_release_that_waits_ends_the_walk_even_above_its_floor():
    # Its floor alone would pass it over, and the next release would be
    # chosen with its prerequisites never supplied (P-16): the wait comes
    # first.
    walker = Walker(
        {
            "1.51.0": record("1.51.0", min_from="1.50.5", prerequisites=NEEDS),
            "1.52.0": record("1.52.0"),
        }
    )
    found = walker.walk(newer("1.51.0", "1.52.0"))
    assert (found.chosen, found.passed) == (None, ())
    assert found.waits == (
        "example-v1.51.0",
        "it needs manual prerequisites, which a person supplies by following "
        "its guide: postgres-18 (upgrade-guide#postgres-18)",
    )
    assert walker.seen == ["1.51.0"]


def test_the_walk_stops_once_past_its_time_limit():
    # Each reading of the clock moves it on 400 s: the walk starts at 100
    # and checks at 500, 900 and then 1,300, past its 1,000 s.
    versions = ("1.51.0", "1.52.0", "1.53.0")
    walker = Walker(
        {version: record(version) for version in versions},
        clock=Clock(step=400.0),
        limit=1000,
    )
    with pytest.raises(resolve.Refused) as refused:
        walker.walk(newer(*versions))
    assert walker.seen == ["1.51.0", "1.52.0"]
    assert str(refused.value) == (
        "Finding the release to install took more than 16 minutes, so it "
        "stopped before verifying example-v1.53.0: GitHub or Sigstore may be "
        "slow. Nothing was installed; try again later, and if it happens again "
        "report it at https://example.org."
    )


def test_the_time_limit_is_half_an_hour_by_default():
    assert Walker({}).limit == resolve.LIMIT == 30 * 60
