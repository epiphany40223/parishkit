"""Sync's installer, ``parishkit-sync-install`` (the host-tooling spec, The installer).

``INSTALL`` is all that the shared installer (``hosttools.install``) is given of Sync:
the hooks, which are the ``install_*`` modules', their limits, the packages, and what
they may run. ``main`` is what a person runs. The options, the help, the questions'
form and the exit statuses are the shared ones.

``check`` is the installer's check of every call. One that changes the server runs
under a lock holder and is one that ``install.accepts``; any other is one that
``asks`` knows. What each joins are the modules' own tables wherever there is one, so a
call that is in none is refused in every test as on a server.

The installer and the updater take the same locks and keep the same cosign, so the two
never run at once, and an update finds cosign there. Each has a log and a working
directory of its own.
"""

import sys
from dataclasses import replace

from parishkit.hosttools import (
    distro,
    download,
    https,
    install,
    install_steps,
    names,
    platforms,
)
from parishkit.hosttools.layout import APT_GET
from parishkit.hosttools.locks import program

from . import (
    calls,
    install_host,
    install_questions,
    install_server,
    install_setup,
    install_start,
    needs,
    oneoff,
    paths,
    preflight,
    release,
    state,
)

# Each program that the installer and the updater run, and its Ubuntu package. Most are
# on every server, and then nothing is installed for them.
PROGRAMS = {
    **{each.path: each.package for each in needs.PROGRAMS},
    **preflight.PACKAGES,
    paths.BASH: "bash",
    paths.REALPATH: "coreutils",
    paths.SYSTEMCTL: "systemd",
    paths.GROUPADD: "passwd",
    paths.USERADD: "passwd",
    paths.FALLOCATE: "util-linux",
    paths.MKSWAP: "util-linux",
    paths.SWAPON: "mount",
    paths.LSATTR: "e2fsprogs",
}
# What Podman's own package only recommends or suggests, so that apt would leave it out:
# its networks, the names in them, and the ports that they open, for which Ubuntu
# 24.04's netavark runs iptables. And the certificate authorities of every download.
BESIDE = ("netavark", "aardvark-dns", "iptables", "ca-certificates")

# Every call of each hook that only looks, the shared modules' own aside (``asks``), and
# the lookup of the portal's name, which ``asks`` reads itself. ``health`` also lowers a
# flag that a repair raised, unheld like its looks, once it has read whose that is.
LOOKS = {
    "running_release": (calls.CALLS["running"],),
    "host_checks": (
        *(calls.CALLS[name] for name in ("one-offs", "wait idle", "image exists")),
        *(
            install_server.CALLS[name]
            for name in install_server.CALLS
            if name == "volume" or name.startswith("look up")
        ),
        (str(paths.SS), *preflight.LISTENING),
        (str(paths.DETECT_VIRT), "--container"),
        # Who minds Caddy's container (``oneoff.minder``).
        (
            *(str(paths.PODMAN), "container", "inspect"),
            *("--format", "{{.State.ConmonPid}}", preflight.CADDY),
        ),
    ),
    "health": tuple(calls.CALLS[name] for name in install_start.LOOKS),
}
LOOKED = tuple(calls.pattern(argv) for table in LOOKS.values() for argv in table)
RESOLVES = (str(paths.GETENT), "ahosts")
# The shared modules' lookups whose arguments are fixed: the platform's and the
# programs' checks, with no endpoint, since the installer asks none; and the calls of
# systemd that the shared steps make themselves.
SHARED = platforms.calls(replace(needs.NEEDS, endpoints=()))
SHARED |= install_steps.systemd_calls(release.PRODUCT.name)


# Every package by its name, which each run has installed if it is missing.
PACKAGES = tuple(dict.fromkeys((*PROGRAMS.values(), *BESIDE)))


def questions(context, kind, saved):
    """``install_questions.questions``, with what a repair changes on the server."""
    repairs = kind == install_steps.REPAIR
    also = install_questions.server_changes(context, PACKAGES) if repairs else ()
    return install_questions.questions(context, kind, saved, also)


def fetch(context, answers, images):
    """``install_setup.fetch``, with a word before the longest wait of all."""
    context.note(
        "Now downloading Sync, unless it is here already. On a slow connection this "
        "can take an hour or more, and nothing new appears meanwhile."
    )
    return install_setup.fetch(context, answers, images)


INSTALL = install.Install(
    name=release.PRODUCT.name,
    layout=paths.INSTALL_LAYOUT,
    files=paths.FILES,
    needs=needs.NEEDS,
    image_field=release.PRODUCT.image_field,
    packages={"debian": PACKAGES},
    # Podman is a package of Ubuntu's own with no service to start, so there is no
    # ``runtime``.
    hooks={
        "host_checks": install_host.host_checks,
        "questions": questions,
        "running_release": install_host.running_release,
        "fetch": fetch,
        "setup": install_setup.setup,
        "first_start": install_start.first_start,
        "health": install_start.health,
        "page": install_start.page,
        "handoff": install_start.handoff,
    },
    limits={**install_setup.LIMITS, **install_start.LIMITS},
    programs=install_setup.PROGRAMS,
    holds=install_setup.holds,
    source=release.INSTALL_SOURCE,
    pin=release.pin,
    units=needs.UNITS,
    page_advice=install_start.PAGE_ADVICE,
)


def asks(argv):
    """Whether ``argv`` is a call that the installer makes unheld: one of ``LOOKS`` or
    of ``SHARED``, the lookup of a public name or one of the package layer, the site's
    page, or a download into the installer's own places."""
    joined = "\0".join(argv)
    return (
        argv in SHARED
        or any(each.fullmatch(joined) for each in LOOKED)
        or (argv[:-1] == RESOLVES and names.public(argv[-1]))
        or distro.asks(argv)
        or https.asks_page(argv)
        or download.downloads(paths.INSTALL_LAYOUT, argv)
    )


def check(call):
    """Refuse (``oneoff.Unsafe``) any call that the installer does not make. One through
    a held descriptor is the pinned cosign's (``oneoff.check``); none but apt's is given
    a variable, and those exactly its own."""
    oneoff.check(call)
    if call.program_fd is not None:
        return
    argv = program(call)
    known = install.accepts(INSTALL, argv, None) if call.locks else asks(argv)
    variables = distro.APT_ENVIRONMENT if argv[0] == str(APT_GET) else ()
    if not known or call.env != variables or call.silent or call.terminal:
        raise oneoff.Unsafe(f"{call.what}: not a call that the installer makes")


def main(version):
    """The zipapp's entry point; return the exit status. What starts it again, as its
    lock holder, names this file as Python was given it: the shared run refuses a link
    at it or on the way, which a resolved path would hide."""
    launcher = (str(paths.PYTHON), "-IS", sys.argv[0])
    tag = f"{state.TAG}{version}"
    return install.main(INSTALL, tag, sys.argv[1:], launcher, check)
