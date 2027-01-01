"""The shell's navigation and template context (Sync UI spec, "Sync's layer").

The sidebar lists the pages in the spec's groups: Dashboard, Modules,
Activity and Administration (UI-R-002: the same groups and entries on every
page, each page under one entry). The Modules group lists the Modules page,
then each installed module's page (#2216), whose record pages live under
that module's entry.
"""

from dataclasses import dataclass

from django.db import DatabaseError
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from parishkit.sync.inplace import account_mark


@dataclass(frozen=True)
class Entry:
    """One navigation item: its URL name, its label and its sprite icon,
    the URL's arguments (a module page's module name), and the URL name it
    ``opens`` when that is not its own (Settings' first section)."""

    name: str
    title: str
    icon: str
    args: tuple = ()
    opens: str = ""

    @property
    def key(self) -> str:
        """What a page sets as ``current`` to be marked as this entry:
        the URL name, with a module page's module ("module:<name>")."""
        return ":".join((self.name, *self.args))

    @property
    def url(self) -> str:
        """The entry's address."""
        return reverse(f"sync:{self.opens or self.name}", args=self.args)


@dataclass(frozen=True)
class Group:
    """One navigation group; ``heading`` is ``None`` for the top entries."""

    heading: str | None
    entries: tuple[Entry, ...]


NAV = (
    Group(None, (Entry("dashboard", "Dashboard", "dashboard"),)),
    Group("Modules", (Entry("modules", "Modules", "modules"),)),
    Group(
        "Activity",
        (
            Entry("runs", "Runs", "runs"),
            Entry("logs", "Logs", "logs"),
            Entry("audit", "Audit", "audit"),
        ),
    ),
    Group(
        "Administration",
        (
            Entry("credentials", "Credentials", "key"),
            Entry("settings", "Settings", "settings", opens="settings-administrators"),
            Entry("about", "About", "info"),
        ),
    ),
)

# (URL name, page title) for each page, in menu order.
PAGES = tuple((entry.name, entry.title) for group in NAV for entry in group.entries)


def nav_groups() -> tuple[Group, ...]:
    """The sidebar: ``NAV``, with each installed module's page added to the
    Modules group in ``SYNC_MODULES`` order.

    A module list that fails to load (which the ``sync_modules.E001`` check
    stops at startup) leaves the group as it is, so an error page never
    fails a second time.
    """
    from parishkit.sync.modules import registry
    from parishkit.sync.modules.manifest import ManifestError

    try:
        modules = registry.all()
    except ManifestError:
        modules = []
    entries = tuple(Entry("module", m.title, "modules", (m.name,)) for m in modules)
    return tuple(
        Group(group.heading, group.entries + entries)
        if group.heading == "Modules"
        else group
        for group in NAV
    )


def signed_in(request) -> bool:
    """Whether ``request`` has a signed-in administrator.

    ``False`` when that cannot be known: no session middleware ran (a
    failure before it), or the database is unreachable. An error page then
    still renders, without the sidebar, instead of failing a second time.
    """
    user = getattr(request, "user", None)
    try:
        return user is not None and user.is_authenticated
    except DatabaseError:
        return False


def previous_page(request) -> str:
    """Where a refused POST's "Return to the previous page" leads.

    The POST's own address can be a POST-only route, so the page that sent
    the form (the Referer) is used when it is this site's own, and the
    Dashboard otherwise (no Referer, or one from another site).
    """
    referer = request.META.get("HTTP_REFERER", "")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return referer
    return reverse("sync:dashboard")


def context(request) -> dict:
    """Template context for the shell.

    ``signed_in`` says whether the page is rendered for an administrator,
    and ``account_mark`` for which one (``inplace.account_mark``);
    ``nav_groups`` is the sidebar's navigation, present only then (a
    signed-out page such as sign-in or a not-found page has no sidebar, and
    carries no session addresses for the script); ``sign_in_url`` is where
    the helper's "Sign in again" link points. The account's ``theme``
    (UI-V-002) and the parish name arrive with sign-in and Settings and are
    simply absent until then.

    ``escrow_keys`` lists the master keys nobody has confirmed saving, for
    the escrow notice on signed-in pages (``core.escrow``). It is a function
    the template calls only where it draws the notice, so signed-out pages,
    setup pages and region answers never read the keyring for it.
    """
    from . import escrow

    authenticated = signed_in(request)
    return {
        "signed_in": authenticated,
        "account_mark": account_mark(request) if authenticated else "",
        "nav_groups": nav_groups() if authenticated else None,
        "sign_in_url": reverse("sync:sign-in"),
        "escrow_keys": escrow.pending,
    }
