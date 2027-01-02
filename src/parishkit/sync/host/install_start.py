"""Sync started for the first time, and how its installation ends: the shared
installer's hooks ``first_start``, ``health``, ``page`` and ``handoff`` (the
host-tooling spec, The first start, and the end).

``first_start`` does what ``setup`` left: behind the hold, the database and the pages'
files as this release has them, the network, and then the start, which lifts the hold
last. A cut leaves Sync held, or started with files and a database that belong
together, and the next run does it all again. A Sync that ``setup`` did not stop is
left alone.

The other three only look, but for a maintenance mode of a repair's that is still on,
which ``health`` turns off. None shows, asks for or logs a setup code: ``handoff``
names the command that does.
"""

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import said, status

from . import (
    calls,
    drain,
    failed,
    hostfiles,
    install_host,
    install_setup,
    paths,
    state,
    units,
)
from .install_questions import NAME, SHOWN

# ``first_start``'s limit, which a test adds up from every call in it (the deployment
# plan's "The time limits of the hooks that wait").
LIMITS = {"first_start": 6000.0}
# The calls of ``calls.CALLS`` that ``health`` makes, unheld. The last is for a flag of
# a repair's that ``first_start`` could not see or lower: it does no harm twice.
LOOKS = ("running", "health", "flag", "maintenance off")
# The commands of the release's image that come before its start, in this order, and
# what each does, in words.
PREPARE = (
    ("migrate", "prepare its database"),
    ("collectstatic", "put the files of its pages in place"),
)
# Sync's own log, whatever log driver Podman gives its units' containers.
LOG = f"sudo journalctl --no-pager -u {state.service(hostfiles.CONTAINERS[0])} -n 50"
AGAIN = "Then run the installer again."
# What to do when running it again does not help: the data is never the way out.
SAME = (
    f"If the same happens again, stop and ask for help: {state.HELP}. Send the end of "
    f"{paths.INSTALL_LOG}, and never a key, a backup or the database. That page is "
    "public, so first take out your portal's name and this server's address, wherever "
    f"they are in it: the line with “{SHOWN}” shows both. Delete nothing of Sync's: "
    "its files hold your settings and its history."
)
# What turns Sync's maintenance mode off, as an administrator writes it.
OFF = ("podman", *calls.argv("maintenance off")[1:])
# How long ``health`` waits before it asks a Sync that gave no answer once more.
ONCE_MORE = 10.0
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
            # ``sync.yaml`` is not written under a Sync that runs: it would go on
            # with what it has read.
            if install_setup.subnet_differs(context, True):
                raise HookFailed(
                    "Sync's network got another subnet while this run was going on, so "
                    "Sync has to stop for it. Sync was left as it is",
                    advice="Run the installer again.",
                )
            _trusted(context, one_offs)
        drain.finish(context)  # A repair that waited and was killed left it up.
        return
    if not held:
        reason = "Sync is not held, so its database is left as it is"
        raise units.failure(store, reason)
    context.note("Preparing Sync's database and pages. This can take some minutes.")
    for name, does in PREPARE:
        what = f"having Sync {does}"
        ended = one_offs.result(context.run, name, what, image=context.target.image)
        if status(ended) != 0:
            _wrote(context, ended)
            reason = f"Sync could not {does}: {failed.words(ended, 'it')}"
            refusal = units.failure(store, reason)
            advice = f"{refusal.advice} {SAME}".strip()
            raise HookFailed(reason, advice=advice)
    units.network(context)
    _trusted(context, one_offs)
    units.start(context)
    drain.finish(context)


def _wrote(context, ended):
    """Have all that a command wrote when it failed in the log (``failed.whole``). A
    hook has no way to the log alone, so the terminal shows it too."""
    if lines := failed.whole(ended):
        begins = "What Sync wrote, for whoever helps you (the reason is at the end):"
        context.note("\n".join([begins, *lines]))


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
    if status(ended) != 0:  # No answer, which a busy moment gives too.
        context.pause(ONCE_MORE)
        ended = calls.result(context.run, "health", what)
    if status(ended) != 0:
        return [_not_well(f"{what} failed: {said(ended, 'it')}")]
    found = hostfiles.parsed(ended.output or b"", what)
    if not isinstance(found, dict):
        found = {}
    if found.get("maintenance") is True:
        _maintenance(context)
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


def _maintenance(context):
    """Turn off a maintenance mode that a repair turned on, and say so; of any other,
    and of one that stays on, say what to do."""
    reason = drain.flag(context)
    begins = (
        "Sync is in maintenance mode, so no job starts in it and nobody can change its "
        f"settings ({drain.because(reason)})."
    )
    off = f"turn it off: sudo {' '.join(OFF)}"
    if reason is None:
        context.note(
            f"{begins} It may be from a repair. Unless somebody needs it, {off}"
        )
    elif not drain.repairs(reason):
        context.note(
            f"{begins} No repair turned that on, so this one leaves it as it is. Once "
            f"nobody needs it any more, {off}"
        )
    elif why := drain.lower(context):
        context.note(
            f"{begins} A repair turned that on. {why}. {drain.ONCE_MORE}, or {off}"
        )
    else:
        context.note(drain.OFF_AGAIN)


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
            f"Sync is at {site}.",
            "If this repair changed the portal's name, nobody can sign in there until "
            "your sign-in provider (Google or Microsoft) has the new address too.",
            "Otherwise sign in there as before.",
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
