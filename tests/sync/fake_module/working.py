"""Two made-up modules whose jobs run (#2214, task 3).

``LISTS`` is written as a real module would be, against all of ``ctx`` but
its datasets: it keeps mailing lists in step with the members its settings
name. ``UPSTREAM`` stands for the service it writes to. ``PROBE``'s jobs do
what the worker's own tests need. All names and addresses are made up.
"""

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

from pydantic import Field

from parishkit.sync.jobs.context import Context, StepFailed
from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.secrets.slots import Slot

HERE = "sync.fake_module.working"
# Each list's members, as the made-up service has them.
UPSTREAM: dict[str, set[str]] = {}


class MailingList(Record):
    """One list and who belongs on it."""

    model_config = {"title": "List"}

    name: str = Field(title="Name", min_length=1)
    members: list[str] = Field(default_factory=list, title="Members")

    @property
    def label(self) -> str:
        """A list goes by its name."""
        return self.name


class ListsConfig(ConfigModel):
    """The lists module's settings."""

    report_to: str = Field("", title="Report address")
    lists: list[MailingList] = Field(default_factory=list, title="Lists")


def sync_lists(ctx: Context) -> str:
    """Add and remove members until each list is as its settings say."""
    wanted = [
        each for each in ctx.config.lists if ctx.preview_record in (None, each.id)
    ]
    key = ctx.credentials["lists"]
    phase = ctx.phase("Updating lists", total=len(wanted), unit="lists")
    for each in wanted:
        if each.name not in UPSTREAM:
            # An id, as a list's name could be a person's.
            raise StepFailed(f"The list with the id {each.id} doesn't exist.")
        now, members = UPSTREAM[each.name], set(each.members)
        ctx.heartbeat()
        for person in sorted(members - now):
            ctx.change(
                f"Add to {each.name}", person, "Named in the settings", loses=False
            )
            if not ctx.preview:
                write(key, now.add, person)
            ctx.count(added=1)
        for person in sorted(now - members):
            ctx.change(
                f"Remove from {each.name}", person, "Not in the settings", loses=True
            )
            if not ctx.preview:
                write(key, now.discard, person)
            ctx.count(removed=1)
        ctx.count(unchanged=len(members & now))
        phase.advance()
    runs = ctx.state.get("runs", 0) + 1
    ctx.state.set("runs", runs)
    ctx.log.info("Lists updated", extra={"fields": {"lists": len(wanted)}})
    if ctx.config.report_to:
        ctx.mail.send(
            to=[ctx.config.report_to], subject="Lists updated", text=f"Run {runs}."
        )
    return f"Updated {len(wanted)} lists."


def write(key: str, change, person: str) -> None:
    """A write to the made-up service, which needs the key."""
    assert key
    change(person)


LISTS = Manifest(
    name="lists",
    title="Lists",
    version="0.1.0",
    description="Keeps mailing lists in step (made up).",
    config_model=ListsConfig,
    jobs=(Job("sync", "Lists sync", "every 1h", 600, 120, f"{HERE}.sync_lists"),),
    credentials={
        "lists": Slot(("api_key",), "Mailing list service"),
        "extra": Slot(("google_service_account",), "Extra", required=False),
    },
    core_credentials=("parishsoft",),
)


class ProbeConfig(ConfigModel):
    """Where the process tests' jobs leave files for the test to read."""

    place: str = Field("", title="Place")


def surroundings(ctx: Context) -> str:
    """Write down what the process was given."""
    # What it was started with: Django adds TZ to ``os.environ``.
    given = Path("/proc/self/environ").read_text().split("\0")[:-1]
    found = {
        "environment": dict(each.split("=", 1) for each in given),
        "arguments": Path("/proc/self/cmdline").read_text().split("\0")[:-1],
        "status": Path("/proc/self/status").read_text(),
        "oom": Path("/proc/self/oom_score_adj").read_text().strip(),
        "group": os.getpgrp() == os.getpid(),
        "input": os.readlink("/proc/self/fd/0"),
        "path": sys.path,
        "secret": ctx.credentials["lists"] != "",
    }
    Path(ctx.config.place, "found").write_text(json.dumps(found))
    print("printed")
    ctx.log.info("the key is %s", ctx.credentials["lists"])
    return "Looked around."


def wait(ctx: Context) -> None:
    """Wait to be stopped, and clean up after."""
    place = Path(ctx.config.place)
    try:
        # Sent before the file is there, as the test stops the step then.
        ctx.heartbeat()
        (place / "waiting").touch()
        time.sleep(60)
    finally:
        (place / "cleaned").touch()


def store(ctx: Context) -> None:
    """Store something while the test holds the database's lock."""
    Path(ctx.config.place, "waiting").touch()
    ctx.state.set("stored", True)


def crash(ctx: Context) -> None:
    """Fail with the key in the text of each exception: one in a callback,
    one in a thread, and one that is no ``Exception``."""
    key = ctx.credentials["lists"]

    class Loud:
        """Raises where Python can only report it."""

        def __del__(self):
            raise LookupError(key)

    def lose():
        """A thread's work."""
        raise OSError(key)

    Loud()
    thread = threading.Thread(target=lose)
    thread.start()
    thread.join()
    raise asyncio.CancelledError(key)


def chatty(ctx: Context) -> None:
    """Print the key, which has no place in the log: in the middle, in two
    pieces, and where the log's 8,000 characters begin."""
    key = ctx.credentials["lists"]
    print(key[:9], end="")
    print(key[9:], "in two pieces")
    sys.stdout.buffer.write(f"{key} as bytes\n".encode())
    print(f"{key} as an error", file=sys.stderr)
    # This leaves room for 5 characters of the key, or of what stands for it.
    print(key + "." * 7995)


def flood(ctx: Context) -> None:
    """Print without end."""
    while True:
        print("x" * 1000)


PROBE = Manifest(
    name="probe",
    title="Probe",
    version="0.1.0",
    description="What the worker's process tests run (made up).",
    config_model=ProbeConfig,
    jobs=tuple(
        Job(name, name.title(), "every 1h", 600, 120, f"{HERE}.{name}")
        for name in ("surroundings", "wait", "store", "crash", "chatty", "flood")
    ),
    credentials={"lists": Slot(("api_key",), "Mailing list service")},
)
