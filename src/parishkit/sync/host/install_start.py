"""Sync started for the first time, and how its installation ends: the shared
installer's hooks ``first_start``, ``health``, ``page`` and ``handoff`` (the
host-tooling spec, The first start, and the end).

``first_start`` does what ``setup`` left: behind the hold, the database and the pages'
files as this release has them, the network, and then the start, which lifts the hold
last. A cut leaves Sync held, or started with files and a database that belong
together, and the next run does it all again. A Sync that ``setup`` did not stop is
left alone.

The other three only look. None shows, asks for or logs a setup code: ``handoff``
names the command that does.
"""

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import said, status

from . import calls, hostfiles, install_host, install_setup, paths, state, units
from .install_questions import NAME

# ``first_start``'s limit, which a test adds up from every call in it (the deployment
# plan's "The time limits of the hooks that wait").
LIMITS = {"first_start": 5700.0}
# The calls of ``calls.CALLS`` that ``health`` makes, unheld.
LOOKS = ("running", "health")
# The commands of the release's image that come before its start, in this order, and
# what each does, in words.
PREPARE = (
    ("migrate", "prepare its database"),
    ("collectstatic", "put the files of its pages in place"),
)
# Sync's own log, whatever log driver Podman gives its units' containers.
LOG = f"sudo journalctl -u {state.service(hostfiles.CONTAINERS[0])} -n 50"
AGAIN = "Then run the installer again."
# What to look at when the site's certificate does not come
# (``Install.page_advice``). Sync's network has no IPv6.
PAGE_ADVICE = (
    "Meanwhile check two things. The portal's name must lead to this server: its DNS A "
    "record has this server's public address, and it has no AAAA record. And your "
    "hosting company's own firewall (or your router) must let everyone reach TCP "
    "ports 80 and 443 of this server."
)


def first_start(context, answers):
    """Have Sync running as this release has it, if ``setup`` stopped it."""
    store, one_offs = context.store, calls.OneOffs(context.run_id)
    held = state.held(store)
    if not held and not state.read_pending(store):
        context.note("Sync was not stopped, so there is nothing to start.")
        # A record that was lost has no subnet since ``setup`` made it anew. Without
        # it nobody could tell later which entry of ``sync.yaml`` is Sync's own.
        if install_setup.has_network(context):
            _trusted(context, one_offs)
        return
    if not held:
        reason = "Sync is not held, so its database is left as it is"
        raise units.failure(store, reason)
    context.note("Preparing Sync's database and pages. This can take some minutes.")
    for name, does in PREPARE:
        what = f"having Sync {does}"
        ended = one_offs.result(context.run, name, what, image=context.target.image)
        if status(ended) != 0:
            raise units.failure(store, f"Sync could not {does}: {said(ended, 'it')}")
    units.network(context)
    _trusted(context, one_offs)
    units.start(context)


def _trusted(context, one_offs):
    """Have ``sync.yaml`` trust the subnet of Sync's network, and that recorded."""
    hostfiles.trusted_proxies(
        *(context.store, context.run, one_offs, paths.WORK_DIR),
        *(context.target.image, context.note),
    )


def _not_well(reason):
    """The reason that Sync is not healthy, with what to do."""
    return HookFailed(
        reason,
        advice=f"See what Sync wrote: {LOG}. If that shows the cause, put it right. "
        f"{AGAIN} If the same happens, ask for help: {state.HELP}.",
    )


def health(context, answers):
    """Why Sync is not healthy, each reason with what to do; empty when it is. What
    does not keep it from working is only said."""
    runs = install_host.running_release(context)
    if runs is None:
        return [_not_well("Sync does not run")]
    if runs != context.target.image:
        return [
            _not_well(
                f"Sync runs the image {shown(runs)}, which is not that of "
                f"{context.target.tag}"
            )
        ]
    what = "asking Sync whether it is well"
    ended = calls.result(context.run, "health", what)
    if status(ended) != 0:
        return [_not_well(f"{what} failed: {said(ended, 'it')}")]
    found = hostfiles.parsed(ended.output or b"", what)
    if not isinstance(found, dict):
        found = {}
    if found.get("maintenance") is True:
        context.note(
            "Sync is in maintenance mode, so nothing new starts in it. Something that "
            f"changed Sync was cut off. Ask for help: {state.HELP}."
        )
    if found.get("storage") == "warning":
        context.note(
            "Sync has little room left for its logs. After you sign in, its pages say "
            "more."
        )
    if found.get("database") is not True:  # Its settings cannot be read then either.
        return [_not_well("Sync cannot use its database")]
    if found.get("config_upgrades") != "ok":
        return [_not_well("an upgrade of Sync's settings failed")]
    if found.get("status") != "ok":  # A reason that only a later release knows.
        return [_not_well("Sync says that it is not well")]
    return []


def page(context, answers):
    """Sync's own health page: it answers 200 whenever Sync is well, also before its
    setup is finished and in maintenance mode, and 503 when it is not."""
    context.note("Now opening Sync's own health page, which says whether Sync works.")
    return f"https://{answers[NAME].value}{paths.HEALTH_PAGE}"


def handoff(context, answers):
    """What the person who ran the installer does next, as lines to print."""
    site = f"https://{answers[NAME].value}"
    if "release" in context.state:
        return [
            f"Sync is at {site}. Sign in there as before.",
            "If this repair changed the portal's name, nobody can sign in there until "
            "your sign-in provider (Google or Microsoft) has the new address too.",
            "If Sync was never set up, run on this server: sudo parishkit-sync setup. "
            "It shows a setup code and the address to enter it at.",
        ]
    return [
        "What to do now, in this order:",
        "1. On this server, run: sudo parishkit-sync setup. It shows a setup code. "
        "Whoever has the code can set Sync up, so show it to nobody else.",
        f"2. On your own computer, open {site}{paths.SETUP_PAGE} and enter the code "
        "there. If the page does not open, your hosting company's firewall may block "
        "ports 80 and 443.",
        "3. Go through the steps on that page to the end. You choose there who can "
        "sign in. One step asks you to save a copy of Sync's key. Keep it somewhere "
        "other than this server, such as the parish password manager. Without it, a "
        "backup of Sync is useless.",
        "If you lose the code before you have entered it, run the same command again: "
        "it shows a new one, and the old one stops working.",
    ]
