"""Made-up modules whose jobs use memory as the real ones will (#2214 task 11.4).

Mounted beside Sync's own packages by measure.sh, never installed. All the data
is made up, in the amounts of a parish of 1,300 families: 7.4 MB as a dataset
(Sync spec, Footprint).
"""

import time
from contextlib import suppress
from importlib import import_module
from pathlib import Path

from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.schema import ConfigModel

HERE = "measure_module"
GO = Path("/parishkit/sync/measure-go")  # the portal has served its pages
FAMILIES, MEMBERS = 1300, 2900
MIB = 1024 * 1024
# How many seconds a job keeps its data. Downloads take turns, one for each run,
# so a job that reads the data keeps it until two more of them have ended.
HOLD, READ_HOLD = 20, 75
MOST = 2048 * MIB  # what the greedy job stops at, if nothing stops it


class NoConfig(ConfigModel):
    """Nothing to set."""


def libraries(*names: str) -> None:
    """Load what a real job would, as far as the image has it."""
    for name in names:
        with suppress(ImportError):
            import_module(name)


def record(kind: str, number: int) -> dict:
    """One made-up record of about 1.8 KB, in fields as ParishSoft has them."""
    words = {
        f"{kind}Field{place:02}": f"{kind} {number} value {place} of a made-up parish"
        for place in range(29)
    }
    return words | {
        f"{kind}DUID": number,
        "active": True,
        "groups": [number, place_of(number)],
    }


def place_of(number: int) -> int:
    """A made-up group of a record."""
    return number % 90


def download(ctx) -> str:
    """Hold the whole parish at once, as the ParishSoft client does, and write
    it record by record."""
    while not GO.exists():
        ctx.heartbeat()
        time.sleep(0.5)
    libraries("parishkit.parishsoft", "requests")
    families = [record("family", number) for number in range(FAMILIES)]
    members = [record("member", number) for number in range(MEMBERS)]
    with ctx.datasets.write("parishsoft.core", "families", "members") as data:
        for name, records in (("families", families), ("members", members)):
            for each in records:
                data.add(name, each)
    stay(ctx, HOLD)
    return f"{len(families) + len(members)} records."


def consume(ctx) -> str:
    """Hold all of the dataset at once: the worst that a job can do with it."""
    libraries("requests", "google.auth.transport.requests")
    held = {
        name: list(ctx.datasets.read("parishsoft.core", name))
        for name in ("families", "members")
    }
    stay(ctx, READ_HOLD)
    return f"{sum(map(len, held.values()))} records."


def greedy(ctx) -> str:
    """Take memory until something stops it."""
    while not GO.exists():
        ctx.heartbeat()
        time.sleep(0.5)
    held = []
    while len(held) * 8 * MIB < MOST:
        held.append(bytearray(b"x") * (8 * MIB))
        ctx.heartbeat()
        time.sleep(0.1)
    return "Nothing stopped it."


def stay(ctx, seconds: int) -> None:
    """Keep what the job holds for a while."""
    for _ in range(seconds):
        ctx.heartbeat()
        time.sleep(1)


def made(name: str, run: str, schedule="every 23h", **declared) -> Manifest:
    """A module with one job."""
    title = f"Measure {name}"
    return Manifest(
        name=f"measure-{name}",
        title=title,
        version="0.0.1",
        description=f"{title} (made up).",
        config_model=NoConfig,
        jobs=(Job("sync", title, schedule, 900, 300, f"{HERE}.{run}"),),
        **declared,
    )


DOWNLOAD = made("download", "download", None, produces=("parishsoft.core",))
FIRST = made("first", "consume", consumes=("parishsoft.core",))
SECOND = made("second", "consume", consumes=("parishsoft.core",))
THIRD = made("third", "consume", consumes=("parishsoft.core",))
GREEDY = made("greedy", "greedy")
