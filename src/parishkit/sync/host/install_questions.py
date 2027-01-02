"""Sync's one question to whoever installs it, its check, and the summary of what
the run will do (the host-tooling spec, The installer).

``questions`` is the shared installer's hook. The answer is the portal's public
name, which a repair may change. This module writes nothing. It looks up that name,
and for a repair's summary the packages, the firewalls and the updates' timer.
"""

import re

from parishkit.hosttools import distro, layout, names, selfupdate
from parishkit.hosttools.install_steps import (
    ALWAYS,
    NEW,
    REPAIR,
    UNFINISHED,
    timer_calls,
)
from parishkit.hosttools.questions import Checked, Question, Wrong
from parishkit.hosttools.supervise import Call, Ended, Result, status

from . import install_config, paths, preflight, release, state

# Letters that the DNS may have in another form than Python gives: a sharp s, a
# sigma at the end of a word (a capital does not say which sigma it is), and the
# two joiners.
UNSURE = frozenset("\u00df\u1e9e\u03c2\u03a3\u200c\u200d")
# The question's id, in the answers files.
NAME = "public_name"
# How the summary's line with the name and its addresses begins. A person who sends
# the log is told to look for it.
SHOWN = "The portal's public name:"
# The most addresses that are shown.
MOST_SHOWN = 4
# Each program that changes a firewall, by the firewall's name.
FIREWALLS = {
    str(layout.UFW): "ufw",
    str(layout.FIREWALL_CMD): "firewalld (if they are not open there yet)",
    str(layout.NFT): "nftables",
}
# ufw's lookup, and the line of its answer for the very rule that the shared
# installer adds, which ufw does not add twice. firewalld is not asked: its lookups
# are the shared installer's, and that has none for a port.
UFW_ASKED = (str(layout.UFW), "status")
UFW_HAS = re.compile(rf"{re.escape(distro.UFW_PORTS)}\s+ALLOW\s+Anywhere\s*(#.*)?")
# What systemd says of a timer that is on, as the shared installer judges it.
TIMER_ON = {"UnitFileState=enabled", "ActiveState=active"}


def server_changes(context, packages):
    """What a repair will change on the server beside Sync's own things, each a line of
    its summary, and only what it will change: the packages that are not there of
    ``packages`` (the shared installer adds one of its own), the web ports in each
    active firewall, and the timer of the updates.

    The shared steps decide all this only after the confirmation. So their own code is
    asked here: its lookups run, and a change that it would make is only counted."""
    counted, ufw_has = [], False

    def run(call):
        nonlocal ufw_has
        if distro.change(call.argv) is None:
            result = context.run(call)
            if call.argv == UFW_ASKED:
                said = (result.output or b"").decode("utf-8", "replace")
                ufw_has = any(map(UFW_HAS.fullmatch, said.splitlines()))
            return result
        counted.append(call.argv[0])
        return Result(Ended(0, 0.0), b"")

    layer = distro.LAYERS["debian"](run, context.store, None, lambda words: None)
    lines = []
    if missing := layer.missing(dict.fromkeys((*packages, ALWAYS))):
        named = ", ".join(missing)
        lines.append(f"- These packages are missing here and are installed: {named}.")
    layer.open_web()
    changed = dict.fromkeys(counted)
    if ufw_has:  # Then ufw adds nothing.
        changed.pop(str(layout.UFW), None)
    if changed:
        named = " and ".join(FIREWALLS[program] for program in changed)
        lines.append(
            f"- TCP ports 80 and 443 are opened in this server's firewall, {named}."
        )
    asked, _ = timer_calls(release.PRODUCT.name)
    what = "asking whether the update timer is on"
    answer = context.run(Call(what, asked, selfupdate.ASK, selfupdate.ASK_GRACE))
    said = (answer.output or b"").decode("utf-8", "replace").split()
    if status(answer) != 0:
        lines.append("- The timer of Sync's updates is turned on, if it is off.")
    elif not TIMER_ON.issubset(said):
        lines.append("- The timer of Sync's updates is off, and is turned on.")
    return tuple(lines)


def questions(context, kind, saved, also=()):
    """The question, and what makes the summary of its answer. ``saved`` is the
    saved answers' whole file, or None; ``also`` has more lines for a repair's
    (``server_changes``)."""
    found = (saved or {}).get("answers", {}).get(NAME)
    before = found if isinstance(found, str) else None
    # A repair of the name that Sync has must not wait for its DNS.
    kept = before if kind == REPAIR else None
    question = Question(
        NAME,
        "the portal's public name",
        "The portal's public name, such as sync.example.org",
        lambda given: _name(given, context.run, kept),
        default=before,
    )
    warning = install_config.missing(context)
    return (question,), lambda answers: summary(
        kind, before, answers[NAME], warning, also
    )


def _name(given, look, kept):
    """The public name: its form, then whether it resolves from here. Its
    addresses are shown and never compared with the server's own (B-20). For
    ``kept``, the name that an installed Sync has already, a lookup that fails is
    only warned about."""
    name = given.lower()
    if not given.isascii() or not names.public(name):
        raise Wrong(_not_public(given))
    try:
        found = preflight.resolves(look, name)
    except preflight.Refused as refused:
        if name != kept:
            raise Wrong(str(refused)) from None
        why = str(refused.reason).rstrip(".")
        return Checked(
            name,
            f"{name}. Warning: {why}. Sync has this name already, so the repair can "
            "go on, but nobody reaches the portal until its DNS works",
        )
    more = ", and more" if len(found) > MOST_SHOWN else ""
    text = f"{name}, at {', '.join(found[:MOST_SHOWN])}{more}"
    itself, private, others = preflight.reach(found)
    if others:
        text += (
            " (check that this is the public address of this server. Behind a router "
            "or a provider's NAT it may differ from the address that the server itself "
            "has: that is no fault)"
        )
    if itself:
        are = "are" if len(itself) > 1 else "is"
        text += (
            f". Warning: {state.few(itself)} {are} this server itself, so the answer "
            "came from its own settings and shows nothing about the public DNS. Check "
            "there that the name has this server's public address"
        )
    if private:
        are = "are private addresses" if len(private) > 1 else "is a private address"
        text += (
            f". Warning: {state.few(private)} {are}, which visitors from outside "
            "cannot use unless something forwards to this server"
        )
    return Checked(name, text)


def _not_public(given):
    """Why ``given`` is refused as a public name, with the form to give where a
    name like it has one."""
    name = given.lower()
    if given.isascii() and names.public(name.removesuffix(".")):
        return f"it ends with a dot: give it without, as {name.removesuffix('.')}"
    if not given.isascii():
        why = (
            "it has letters that are not plain a to z: give the form of the name that "
            "the DNS has, whose parts with such letters start with xn--"
        )
        try:
            form = given.removesuffix(".").encode("idna").decode("ascii").lower()
        except UnicodeError:
            return why
        # Python's rule is the older one, which writes some letters as others.
        sure = "xn--" in form and not set(given) & UNSURE
        return f"{why} (here {form})" if sure and names.public(form) else why
    return (
        f"it is not a public DNS name ({names.RULE}): give the name alone, such "
        "as sync.example.org, with no https:// and no slash"
    )


# What is said of the job that a stop of Sync would cut off (``drain``).
WAITS = (
    "If a job runs then, this waits until it has ended, for as long as Sync's settings "
    "let an update wait: an hour, if nobody changed that, and two at most."
)


def summary(kind, before, answer, warning=None, also=()):
    """What the run will change on the server, for the confirmation. ``before`` is
    the name saved so far, and ``answer`` the one to use; ``warning`` is that of a
    repair without ``sync.yaml``, and ``also`` its ``server_changes``."""
    lines = [f"- {SHOWN} {answer.shown}"]
    if kind == REPAIR and warning:
        lines.append(f"- {warning}")
    # An install that did not finish may have got as far as a Sync that runs.
    if kind != NEW and before is not None and answer.value != before:
        lines.append(
            f"- Warning: the name changes from {before}, and that address stops "
            "working. Add the new one to the settings of your sign-in provider "
            "(Google or Microsoft) first, or nobody can sign in."
        )
    if kind == REPAIR:
        lines += [
            "- Every file, unit and setting of Sync's that is missing or differs from "
            "this release's is put back. A change that somebody made to one is lost.",
            f"- Sync's account, {paths.ACCOUNT}, and its directories are made again if "
            f"they are missing, and its swapfile of 1 GB, {paths.SWAPFILE}, if this "
            "server has no swap in use.",
            *also,
            f"- Sync may stop for some minutes. {WAITS}",
            "- Sync's data and its keys are kept.",
        ]
        return "\n".join(lines)
    lines += [
        "- Packages: Podman, and what the installer needs that is not here yet.",
        "- TCP ports 80 and 443 are opened in this server's firewall, if it has an "
        "active one.",
        f"- An account and a group, {paths.ACCOUNT} (number {paths.ACCOUNT_ID}).",
        f"- Sync's settings and its keys in {paths.CONFIG_DIR}, its records in "
        f"{paths.STATE_DIR}, and its data in a Podman volume.",
        f"- A swapfile of 1 GB, {paths.SWAPFILE}, with its line in {paths.FSTAB}, if "
        "this server has no swap.",
        "- The service multipathd is turned off, unless a disk uses it: a server with "
        "one disk has no use for it, and it takes memory.",
        f"- Sync's and Caddy's units in {paths.QUADLET_DIR}, which start at each "
        f"boot, and the command {paths.HOST_COMMAND}.",
        "- Sync's updater and its timer, which install later releases by themselves.",
    ]
    if kind == UNFINISHED:
        lines.append(f"- Sync, if it runs already, stops for some minutes. {WAITS}")
    return "\n".join(lines)
