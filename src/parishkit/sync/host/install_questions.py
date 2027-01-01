"""Sync's one question to whoever installs it, its check, and the summary of what
the run will do (the host-tooling spec, The installer).

``questions`` is the shared installer's hook. The answer is the portal's public
name, which a repair may change. This module writes nothing, and the only program
it runs is the lookup of that name.
"""

from parishkit.hosttools import names
from parishkit.hosttools.install_steps import REPAIR
from parishkit.hosttools.questions import Checked, Question, Wrong

from . import install_config, paths, preflight, state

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


def questions(context, kind, saved):
    """The question, and what makes the summary of its answer. ``saved`` is the
    saved answers' whole file, or None."""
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
    return (question,), lambda answers: summary(kind, before, answers[NAME], warning)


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


def summary(kind, before, answer, warning=None):
    """What the run will change on the server, for the confirmation. ``before`` is
    the name saved so far, and ``answer`` the one to use; ``warning`` is that of a
    repair without ``sync.yaml``."""
    lines = [f"- {SHOWN} {answer.shown}"]
    if kind == REPAIR:
        if warning:
            lines.append(f"- {warning}")
        if before is not None and answer.value != before:
            lines.append(
                f"- Warning: the name changes from {before}, and that address stops "
                "working. Add the new one to the settings of your sign-in provider "
                "(Google or Microsoft) first, or nobody can sign in."
            )
        lines += [
            "- Every file, unit and setting of Sync's that is missing or differs from "
            "this release's is put back. A change that somebody made to one is lost.",
            f"- Sync's account, {paths.ACCOUNT}, and its directories are made again if "
            f"they are missing, and its swapfile of 1 GB, {paths.SWAPFILE}, if this "
            "server has no swap in use.",
            "- Sync may stop for some minutes, and steps that run then are cut off.",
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
    return "\n".join(lines)
