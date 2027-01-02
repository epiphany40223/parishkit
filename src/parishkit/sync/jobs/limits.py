"""How many steps run at the same time (jobs spec, Concurrency): what an
administrator chose, as far as the server's memory allows it."""

import re
from datetime import datetime
from pathlib import Path

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings

MEMINFO = Path("/proc/meminfo")
TOTAL = re.compile(r"^MemTotal: +([0-9]{1,15}) kB$", re.MULTILINE)
# The memory that more than one at a time needs, by the kernel's own count: a
# server sold with 1 GB has a little less (``host.preflight.ADVISED_MEMORY``).
ENOUGH = 900 * 1024 * 1024


def server_memory() -> int | None:
    """The server's memory in bytes, or None if that can't be read. A container
    without a limit of its own, as Sync's is, sees the whole server's."""
    try:
        found = TOTAL.search(MEMINFO.read_text())
    except OSError:
        return None
    return int(found[1]) * 1024 if found else None


def too_small() -> bool:
    """Whether the server is known to have too little memory for more than one
    step at a time."""
    memory = server_memory()
    return memory is not None and memory < ENOUGH


def server_memory_words() -> str:
    """The server's memory as it is sold, or "": the kernel counts less than
    the "1 GB" that a person chose. One that is ``too_small`` never reads as
    1 GB."""
    memory = server_memory()
    if memory is None:
        return ""
    if memory >= ENOUGH:
        return f"about {max(1, round(memory / 1024**3))} GB"
    megabytes = memory // 1024**2
    sold = next((size for size in (256, 512, 768) if megabytes <= size), None)
    return f"about {sold or megabytes // 50 * 50} MB"


def in_force() -> int:
    """How many steps run at the same time now. A server that was made smaller
    runs one, whatever was chosen before."""
    chosen = CoreSettings.run_limit()
    return 1 if chosen > 1 and too_small() else chosen


def lowered_at() -> datetime | None:
    """When Sync itself went back to one at a time (jobs spec, Crashed beside
    others), or None once a person has changed the number since. The audit trail
    says who changed it last, so there is nothing else to keep in step."""
    from . import queue

    if CoreSettings.run_limit() != 1:
        return None
    changes = AuditRecord.objects.filter(
        action="settings.set", details__has_key="concurrent_runs"
    )
    last = changes.order_by("-id").values_list("actor", "at").first()
    return last[1] if last and last[0] == queue.SCHEDULE else None


def most_used() -> tuple[int, str] | None:
    """The most memory that a step in the run history took, in bytes, and its
    job's title; None before the first one."""
    from . import catalog, queue
    from .models import Step

    step = Step.objects.filter(peak_memory__gt=0).order_by("-peak_memory").first()
    if step is None:
        return None
    return step.peak_memory, queue.title(queue.key_of(step), catalog.entries())
