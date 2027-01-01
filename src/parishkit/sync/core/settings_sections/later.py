"""Settings' Coming later section: the settings not built yet.

Each links to its public issue, on purpose: Sync's administrators are the
parish's IT people, and the issue is where they can follow the work (Sync
UI spec, "Settings").
"""

from typing import NamedTuple

from .base import Section

ISSUES = "https://github.com/epiphany40223/parishkit/issues/"


class Later(NamedTuple):
    """What a later version of Sync brings to Settings."""

    # The keys of the settings promised. The change that builds one declares
    # its key in a section, and a test then fails until this entry goes.
    keys: tuple[str, ...]
    title: str
    detail: str  # follows the title directly, its punctuation included
    issue: int

    @property
    def url(self) -> str:
        """The issue's public address."""
        return f"{ISSUES}{self.issue}"


LATER = (
    Later(("parish_name", "parish_logo"), "Parish name and logo", ", in Parish", 2437),
    Later(
        ("parishsoft_connection",),
        "ParishSoft connection",
        ": the credential and the organization Sync expects",
        2219,
    ),
    Later(
        ("notifications", "mail"),
        "Notifications and mail",
        ": where problems are reported, and how Sync sends mail",
        2468,
    ),
    Later(("updates",), "Updates", ": when Sync installs new versions", 2226),
    Later(
        ("concurrent_runs",),
        "Concurrent runs",
        ", in Jobs: how many module runs can happen at once",
        2214,
    ),
)

SECTION = Section(
    slug="later",
    title="Coming later",
    page="sync/settings_page_later.html",
    context=lambda request, form: {"later": LATER},
)
