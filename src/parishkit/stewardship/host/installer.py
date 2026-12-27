"""Stewardship's installer, ``parishkit-stewardship-install`` (host-tooling
spec, Stewardship, #3685).

``INSTALL`` is all that the shared installer (``hosttools.install``) is given
of Stewardship: the hooks, which are the ``install_*`` modules', their limits,
the packages, and the one table of the hooks' calls. ``main`` is what a person
runs; the options, the help and the exit statuses are the shared ones.

``check`` is the installer's check of every call. A call that changes the
server runs under a lock holder and is one that ``install.accepts``; any other
is one that ``asks`` knows. The tables are joined here from the modules' own,
never copied, so a call that is not in its module's table is refused in every
test as on a server.

The installer uses the updater's locks, working directory and pinned cosign,
so the two never run at once, and an update finds cosign there. Its log is its
own. Its program checks are the updater's, made when its packages are
installed (``needs.on``), so an installed server can also update.
"""

import dataclasses
import sys

from parishkit.hosttools import (
    distro,
    download,
    https,
    install,
    install_steps,
    platforms,
    resolve,
)
from parishkit.hosttools.layout import APT_GET
from parishkit.hosttools.locks import program

from . import (
    before,
    docker,
    install_docker,
    install_end,
    install_host,
    install_questions,
    install_setup,
    install_start,
    needs,
    paths,
    programs,
    release,
)

LAYOUT = dataclasses.replace(
    paths.LAYOUT, log=paths.INSTALL_LOG, log_label="install log"
)
SOURCE = resolve.Source(
    product=release.PRODUCT,
    pinned=dataclasses.replace(release.PINNED, layout=LAYOUT, rerun="the installer"),
    report=release.REPORT,
)
# What the updater needs of a server, but Docker, which ``runtime`` installs
# from Docker's own repository; and what else the installer and the site need:
# the backups' cron, and the certificate authorities of every download.
PACKAGES = (
    *(each.package for each in needs.PROGRAMS if each.path != paths.DOCKER),
    *("cron", "ca-certificates"),
)

# The calls of ``fetch``: each image looked for, pulled and looked for again;
# then the updater copied out of a container that never starts.
FETCH = ("digests", "pull", "create", "copy updater", "remove")


def _calls(table):
    """The calls of a part's own table."""
    return tuple(table.values())


# Every call of each hook that changes the server, the package layer's aside,
# and of each that only looks, the shared modules' own aside (``asks``).
CHANGES = {
    "runtime": install_docker.HELD,
    "fetch": tuple(docker.CALLS[name] for name in FETCH),
    "setup": _calls(install_setup.CALLS),
    "first_start": _calls(install_start.CALLS),
}
LOOKS = {
    "host_checks": _calls(install_host.CALLS),
    "questions": _calls(install_questions.CALLS),
    "health": _calls(install_end.CALLS),
}


def _patterns(table):
    """The patterns of a table's calls, each once."""
    calls = dict.fromkeys(call for each in table.values() for call in each)
    return tuple(map(docker.pattern, calls))


HELD, LOOKED = _patterns(CHANGES), _patterns(LOOKS)
# The shared modules' lookups whose arguments are fixed: the platform's and
# the programs' checks, with no endpoint, since the installer asks none; GNU's
# ``timeout`` by its other name, where a server has it (``needs.on``); and the
# calls of systemd that the shared steps make themselves.
SHARED = platforms.calls(dataclasses.replace(needs.NEEDS, endpoints=()))
SHARED |= {programs.GNU_TIMEOUT_CALL}
SHARED |= install_steps.systemd_calls(release.PRODUCT.name)

# Where the site keeps the backup key.
KEY = paths.RUNTIME_ROOT / "credentials" / install_setup.BACKUP
KEY /= install_setup.CREDENTIAL

# The limits in seconds. ``fetch``: for each image, its pull and three more
# short calls (one is to spare), then four, each with its grace before KILL.
# ``setup``: three one-offs of ten minutes and its twelve short calls, with
# theirs, are 2,670.
_SHORT = docker.QUERY + docker.GRACE
IMAGES = 1 + len(release.PRODUCT.paired)
LIMITS = {
    "runtime": install_docker.LIMIT,
    "fetch": IMAGES * (docker.LIMITS["pull"] + 3 * _SHORT) + 4 * _SHORT,
    "setup": 2700.0,
    "first_start": install_start.LIMIT,
}


def questions(context, kind, saved):
    """The questions and their summary (``install_questions``). Answers used
    for good are looked for on every run: a new server has none, since
    ``host_checks`` refuses one that a site has begun on, and an installed
    one's are fixed anyway. A repair compares the backup key with its own."""
    store, installed = context.store, kind == install_steps.REPAIR
    in_place, key = install_setup.in_place(store), None
    if installed and install_questions.BACKUP_KEY in in_place:
        key = install_start.read(store, KEY)
    asked = install_questions.asked(
        saved,
        installed=installed,
        in_place=in_place,
        root=paths.RUNTIME_ROOT,
        look=context.run,
        settled=install_setup.settled(store),
        key_there=key,
    )
    return asked, install_questions.summary


def fetch(context, answers, references):
    """The release's images on the server, by digest, and the updater taken
    out of its own, as an update does it."""
    target = context.target
    context.note(
        "Now fetching Stewardship's images, unless they are here already. On a slow "
        "connection this can take an hour or more, and nothing new appears meanwhile."
    )
    return before.fetch_updater(context.run, target, references, target.record.updater)


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CHANGES`` (``Install.holds``)."""
    return docker.holds(argv, store, HELD)


INSTALL = install.Install(
    name=release.PRODUCT.name,
    layout=LAYOUT,
    files=paths.FILES,
    needs=needs.NEEDS,
    needs_here=needs.on,
    image_field=release.PRODUCT.image_field,
    packages={"debian": tuple(dict.fromkeys(PACKAGES))},
    own_source=install_docker.PACKAGES,
    hooks={
        "host_checks": install_host.host_checks,
        "questions": questions,
        "running_release": install_host.running_release,
        "runtime": install_docker.runtime,
        "fetch": fetch,
        "setup": install_setup.setup,
        "first_start": install_start.first_start,
        "health": install_end.health,
        "page": install_end.page,
        "handoff": install_end.handoff,
    },
    limits=LIMITS,
    programs=(paths.DOCKER, paths.SYSTEMCTL, paths.IPTABLES, paths.INSTALL),
    holds=holds,
    source=SOURCE,
    pin=release.pin,
    units=docker.UNITS,
    page_advice=install_end.PAGE_ADVICE,
)


def asks(argv):
    """Whether ``argv`` is a call the installer makes unheld: one of
    ``LOOKS`` or of ``SHARED``, a lookup of the package layer, a page of the
    site, or a download into the installer's own places."""
    return (
        argv in SHARED
        or docker.holds(argv, patterns=LOOKED)
        or distro.asks(argv)
        or https.asks_page(argv)
        or download.downloads(LAYOUT, argv)
    )


def check(call):
    """Refuse (``programs.Unsafe``) any call that the installer does not make.
    One through a held descriptor is the pinned cosign's, as the updater's
    is; none but apt's is given a variable, and those exactly its own."""
    if call.program_fd is not None:
        programs.check(call)
        return
    argv = program(call)
    known = install.accepts(INSTALL, argv, None) if call.locks else asks(argv)
    variables = distro.APT_ENVIRONMENT if argv[0] == str(APT_GET) else ()
    if not known or call.env != variables or call.silent:
        raise programs.Unsafe(f"{call.what}: not a call the installer makes")


def main(version):
    """The zipapp's entry point; return the exit status. What starts it again
    as its lock holder is the host's own Python, isolated, and this file as
    Python was given it: the shared run refuses a link at it or on the way,
    which a resolved path would hide."""
    launcher = (str(paths.PYTHON), "-IS", sys.argv[0])
    tag = f"{release.TAG}{version}"
    return install.main(INSTALL, tag, sys.argv[1:], launcher, check)
