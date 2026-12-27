"""Stewardship's ``first_start`` hook (host-tooling spec, Stewardship,
#3679): the site started for the first time, or started again.

It is the runtime guide's order (First database and application startup),
always with ``compose.json``: the database and Valkey; on a first install the
five commands of ``STEPS``, each in a one-off container; then the site's web
pages, its other services, Caddy last, and the backup's cron file. Which
services there are is read from that file (``others``).

**Where the site is** is asked, never remembered: of the bootstrap's own
record and of the database (``LEFT``). Three of the commands refuse for good
as soon as the last one has written the first settings into the database, and
that one still has work to do then. So the record alone is not enough. A
record and a database that do not fit are refused, as is data that is
missing or another site's, and a site whose restore is not finished.

A repair runs none of the commands. Compose leaves a service alone that runs
and has not changed: a container is made again only if its settings in
``compose.json`` or its image changed. A file that a container holds is
nothing Compose looks at, so the one such file that a repair replaces, the
Google sign-in client, is compared here (``stale``).
"""

import contextlib
import hashlib
import re

from parishkit.hosttools import jsondata, layout, supervise
from parishkit.hosttools.durable import Untrusted
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown

from . import before, docker, install_cron, install_host, paths
from .install_questions import ADMINISTRATOR, RUNBOOK
from .install_setup import MARKER_LIMIT, opened

# A service's name in Compose's list, which a warning of Compose's is not.
SERVICE = re.compile("[a-z0-9][a-z0-9_-]*")
_COMPOSE = (str(paths.DOCKER), "compose", "-f", "<root>" + paths.COMPOSE)
_COMPOSE += ("-p", "<project>")
_UP = (*_COMPOSE, "up", "--detach", "--wait", "--wait-timeout", str(docker.HEALTHY))
_UP += ("--no-deps", "--pull", "never")
# A fixed name instead of ``--rm``, so that the next run removes one that a
# stopped run left (``before.one_off``).
_RUN = (*_COMPOSE, "run", "--name", docker.ONE_OFF, "--no-deps", "-T")
_PROVISION = ("--config", "<root>" + paths.PROVISION_SETTINGS)
_PROVISION += ("--confirm-deployment", "<uuid>")
_BOOTSTRAP = (*_RUN, "bootstrap", "bootstrap")
_BOOTSTRAP += ("--config", "<root>" + paths.BOOTSTRAP_SETTINGS)
# An address may begin with "-", so it is one argument with its option.
_IDENTITY = ("--deployment-id", "<uuid>", "--admin-email=<email>")
_TABLE = "public.stewardship_system_configuration"
# What of a restore is unfinished (``UNFINISHED``). ``pk-restore``, or a person
# with the backup runbook's steps, loads a set and writes its name in the
# schema's comment, and only later begins the set's review, which holds back
# every email until an Administrator ends it. The comment stays for good and is
# in later backups too, so the review's own row for that set is looked for.
# "loaded" is asked first: a set may bring the open review of an earlier restore.
RESTORE = (
    "SELECT CASE WHEN split_part(s.said, ':', 1) = 'pk-restore' AND NOT EXISTS("
    "SELECT 1 FROM public.stewardship_runtime_transition "
    "WHERE action = 'restore_begin' AND to_char(backup_at AT TIME ZONE 'UTC', "
    "'YYYYMMDD\"T\"HH24MISS\"Z\"') = split_part(s.said, ':', 2)) THEN 'loaded' "
    f"WHEN EXISTS(SELECT 1 FROM {_TABLE} WHERE restore_review_required) "
    "THEN 'review' ELSE 'none' END FROM (SELECT coalesce(obj_description("
    "'public'::regnamespace, 'pg_namespace'), '') AS said) s"
)
CALLS = {
    **{name: docker.CALLS[name] for name in ("find", "find running", "remove")},
    "services": docker.CALLS["services"],
    "stores": (*_UP, "postgres", "valkey"),
    "database-roles": (*_RUN, "database-provision", "database-roles", *_PROVISION),
    "prepare": (*_BOOTSTRAP, "--phase", "prepare", *_IDENTITY),
    "migration": (*_RUN, "migration"),
    "database-grants": (*_RUN, "database-provision", "database-grants", *_PROVISION),
    "import": (*_BOOTSTRAP, "--phase", "import", *_IDENTITY),
    # In an empty folder PostgreSQL's image first runs a temporary server, on
    # the socket alone, and the service's health check, which asks there, takes
    # it for the real one. Only the real one listens on TCP. ``timeout`` ends
    # the wait inside the container, before the call's own limit.
    "ready": (
        *(str(paths.DOCKER), "exec", "<container>", "timeout", "50", "sh", "-c"),
        *('until "$@"; do sleep 1; done', "sh", "pg_isready"),
        *("-U", "pk_stewardship_operator", "-d", "<database>", "-h", "127.0.0.1"),
    ),
    # Whether the database has the table, then whose settings are in it: the
    # second is an error without the table.
    "table": (*docker.ASK, f"SELECT to_regclass('{_TABLE}') IS NOT NULL"),
    "whose": (*docker.ASK, f"SELECT coalesce(min(id::text), 'none') FROM {_TABLE}"),
    "restore": (*docker.ASK, RESTORE),
    "client": (
        *(str(paths.DOCKER), "exec", "<container>", "sha256sum"),
        "<root>" + paths.GOOGLE_CLIENT,
    ),
    "web": (*_UP, "web"),
    "web again": (*_UP, "--force-recreate", "web"),
    "others": (*_UP, "<others>"),
    "caddy": (*_UP, "caddy"),
}
PATTERNS = tuple(map(docker.pattern, CALLS.values()))

# The commands of a first install, in their order, in a person's words.
STEPS = {
    "database-roles": "making the database's accounts",
    "prepare": "making the site's keys",
    "migration": "making the database's tables",
    "database-grants": "giving the database's accounts their rights",
    "import": "writing the first settings into the database",
}
# What is left of ``STEPS``, by the state in the bootstrap's record (None
# without one) and whether the database has the first settings. No other pair
# can come of a stopped run. All five are run again after a stop between them,
# and each goes on or changes nothing: ``database-roles`` since #3682.
LEFT = {
    (None, False): tuple(STEPS),
    ("provisioning", False): tuple(STEPS),
    ("provisioning", True): ("import",),
    ("retiring_journals", True): ("import",),
    ("materialized", True): (),
}
STATES = ("provisioning", "retiring_journals", "materialized")
# What of a restore is unfinished, by the answer to ``RESTORE``, and how to go
# on.
UNFINISHED = {
    "loaded": "a backup's data was put back, but the Restore review never began. "
    "If pk-restore did it, run it again with the same options and --from 7, "
    f'as "Scripted same-host restore" in {RUNBOOK} says. If a person did it by '
    'hand, start step 7 of "Restore for real" there again',
    "review": "the Restore review on the site is still open. An Administrator "
    "must finish it there first. Then start the other services, as step 8 of "
    f'"Restore for real" in {RUNBOOK} says',
}

# The limits in seconds of a start and of a command, a slow server's; and the
# hook's own: four starts, every command, and the questions and removals.
START, STEP = docker.LIMITS["start"], 1800.0
LIMIT = 4 * START + len(STEPS) * STEP + 25 * docker.QUERY


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS`` (``Install.holds``)."""
    return docker.holds(argv, store, PATTERNS)


def first_start(context, answers):
    """Start the site, from wherever an earlier run left it."""
    root, project, uuid = before.site(context, "root", "project", "install_id")
    fields = {"root": root, "project": project, "uuid": uuid}
    fields["email"] = answers[ADMINISTRATOR].value
    # First: one that outlived its run could still change what is read next.
    docker.result(context.run, "remove", "removing an earlier one-off container")
    state = recorded(context, fields)
    fields["others"] = others(context, fields)
    if "release" in context.state:
        context.note("This also starts any part of the site that somebody had stopped.")
    context.note(
        f"Each part of this step usually takes a few minutes, but up to {START / 60:g} "
        "on a slow server, and nothing new appears meanwhile. Leave this window open."
    )
    call(context, "stores", "starting the database", START, fields, unused(state))
    for name in left(context, fields, state):
        with before.one_off(context.run):
            call(context, name, STEPS[name], STEP, fields)
    web, what = "web", "starting the site's web pages"
    if stale(context, fields):
        web, what = "web again", f"{what} again, with the new Google sign-in client"
    call(context, web, what, START, fields)
    call(context, "others", "starting the site's other services", START, fields)
    call(context, "caddy", "opening the site to the Internet", START, fields)
    install_cron.backups(context)


def online(context, files, table):
    """The services that the Compose file of ``files`` starts, by name: all
    without a profile. The installer starts these and its health check looks
    at them (``install_end.services``), so that the two cannot disagree."""
    what = "listing Stewardship's services"
    said = docker.answer(context.run, "services", what, table=table, **files)
    if not (listed := list(filter(SERVICE.fullmatch, said.splitlines()))):
        raise HookFailed(f"{what} gave none")
    return listed


def others(context, fields):
    """The services that start after ``web``, which starts alone, since they
    all load the same program and slow each other down: every one the site's
    own Compose file starts but ``docker.ALONE``. A list of our own could
    differ from the file's, and would start a service that the file keeps
    under a profile (#3901). Asked before anything starts. A one-shot command
    is in it only if somebody switched its profile on."""
    files = {"compose": fields["root"] + paths.COMPOSE, "project": fields["project"]}
    listed = online(context, files, CALLS)
    found = [name for name in listed if name not in docker.ALONE]
    if not found or not set(docker.ALONE) <= set(listed):
        raise wrong(f"The site's {paths.COMPOSE[1:]} does not start a whole site")
    if ran := install_host.named([one for one in found if one in docker.ONE_SHOTS]):
        raise wrong(f"The site's {paths.COMPOSE[1:]} would also run {ran}")
    return "\0".join(found)


def call(context, name, what, limit, fields, more=""):
    """Say ``what`` the run now waits for, and make the call ``name``. ``more``
    is for the message of its failure. Of the containers only a start's are
    still there to be looked at then; a command's is removed."""
    context.note(f"Now {what}.")
    ended = docker.result(context.run, name, what, limit, table=CALLS, **fields)
    if failed := trouble(ended):
        if name not in STEPS:
            more += (
                ' To see more, run "sudo docker ps --all", then "sudo docker logs '
                'NAME" with the NAME of a container that is "unhealthy" or '
                '"Restarting". If one stays unhealthy, "sudo docker restart NAME" may '
                "help."
            )
        raise HookFailed(
            f"{what} failed: {failed}",
            advice="Do not delete anything. Run the installer again: it goes on from "
            f"here.{more} If it stops here again, ask for help and show this message.",
        )


def trouble(ended):
    """Why a call failed, None if it did not: in the last lines it wrote, since
    Compose's first ones only say what it began."""
    failed = docker.why(ended)
    lines = docker.output(ended).strip().splitlines()[-2:]
    if failed and lines and supervise.status(ended) is not None:
        failed = shown(" ".join(lines), 400).removesuffix(".")
    return failed


def unused(state):
    """What the failure of a database that does not start or answer adds on a
    site without a bootstrap's record: a power cut while PostgreSQL made its
    files leaves a folder that no later run can use, but nothing is lost."""
    if state is not None:
        return ""
    return (
        " There is no record of a first start yet, so if this site was never in "
        "use, it has no data that could be lost."
    )


@contextlib.contextmanager
def inside(store, path):
    """The directory ``path`` of the runtime root open, no link followed. One
    that is missing or cannot be read is ``lost``."""
    try:
        with opened(store, *path.relative_to(paths.RUNTIME_ROOT).parts) as at:
            yield at
    except (Untrusted, OSError) as error:
        raise lost(reason(error) if isinstance(error, OSError) else error) from None


def read(store, path):
    """The content of the file ``path`` of the runtime root; None if its
    directory has no such file."""
    path = layout.ROOT / path
    with inside(store, path.parent) as at:
        if path.name not in store.list_dir(at):
            return None
        fd = store.open_read_at(at, path.name)
        try:
            return store.read_capped(fd, MARKER_LIMIT)
        finally:
            store.close(fd)


def lost(why):
    """The refusal for data that is not there: a start would make a new,
    empty database in its place."""
    return HookFailed(
        f"Stewardship's data in {paths.RUNTIME_ROOT} is missing or cannot be read "
        f"({why}), so nothing was started",
        advice="If it is on a separate disk that is not connected, connect that and "
        "run the installer again. Do not make a folder there yourself. If the data is "
        'lost, it must come back from a backup ("Restore for real", or, if only the '
        'database is lost, "The database is gone, the server is not", in '
        f"{RUNBOOK}). If you are not sure, ask for help.",
    )


def wrong(why, started="nothing"):
    """The refusal for data that does not fit this site or itself."""
    return HookFailed(
        f"{why}, so {started} was started",
        advice="Do not delete or change anything, since this may be the only copy of a "
        "site's data. Ask for help, and show this message.",
    )


def recorded(context, fields):
    """The state in the bootstrap's record, None without one. Data that is
    missing, another site's or for another release is refused, and on a repair
    any state but the last."""
    store, root, record = context.store, paths.RUNTIME_ROOT, paths.BOOTSTRAPPED
    if fields["root"] != str(root):
        raise wrong(f"The site's data is in {fields['root']}, not in {root}")
    compose = read(store, f"{root}{paths.COMPOSE}")
    there = read(store, record)
    with inside(store, paths.DATABASE_DATA) as at:
        database = store.list_dir(at)
    if compose is None:
        raise lost(f"it has no {paths.COMPOSE[1:]}")
    if there is not None and not database:
        raise lost("the database's folder is empty")
    ours = {"version": 1, "deployment": fields["uuid"], "admin": fields["email"]}
    state = None
    try:
        image = jsondata.parsed(compose, lambda found: None)["services"]["web"]["image"]
        if there is not None:
            found = jsondata.parsed(there, lambda found: None)
            state = found.pop("state")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise wrong(f"{record} or the site's compose.json cannot be read") from None
    if image != context.target.image:
        raise wrong(
            f"The site's settings name another release ({shown(image)}) than this "
            f"installer's ({context.target.image})"
        )
    if there is not None and (found != ours or state not in STATES):
        says, has = (", ".join(map(str, each.values())) for each in (found, ours))
        raise wrong(
            f"{record} is not this site's: it says {shown(says)} ({shown(state)}), "
            f"and this installer has {has}"
        )
    if "release" in context.state and state != "materialized":
        raise wrong(
            "Stewardship is installed here, but its own record of the first start "
            f"({record}) says that it never ended ({state or 'the record is missing'})"
        )
    return state


def left(context, fields, state):
    """The commands that are still to run (``LEFT``), once the database has
    said whether it has the first settings, and whose. A restore that is not
    finished is refused: the site would send again what it sent before."""
    what = "asking the database how far the installation is"
    one = before.container(context, "postgres")

    def ask(name, form):
        """The one word that a question of ``CALLS`` is answered with."""
        given = {"table": CALLS, "container": one, "database": install_host.DATABASE}
        ended = docker.result(context.run, name, what, **given)
        failed, said = trouble(ended), docker.output(ended).strip()
        if failed or not re.fullmatch(form, said):
            raise HookFailed(
                f"{what} gave no clear answer: {failed or shown(said) or 'nothing'}",
                advice="Do not delete anything. Run the installer again: it asks "
                f"again.{unused(state)} If it stops here again, ask for help and show "
                "this message.",
            )
        return said

    ask("ready", "(?s).*")
    there = ask("table", "t|f")
    whose = ask("whose", f"none|{docker.FIELDS['uuid']}") if there == "t" else "none"
    if whose not in ("none", fields["uuid"]):
        raise wrong(f"The database is of another site ({shown(whose)})", "nothing more")
    found = state, whose != "none"
    if found not in LEFT:
        raise wrong(
            f"The site's record of its first start ({paths.BOOTSTRAPPED}) and its "
            "database do not agree: the record says "
            f"{state or 'nothing, since it is missing'}, and the database has "
            f"{'its' if found[1] else 'no'} settings",
            "nothing more",
        )
    restore = ask("restore", "loaded|review|none") if state == "materialized" else ""
    if restore in UNFINISHED:
        raise HookFailed(
            "A restore of this site from a backup is not finished, and the site could "
            "send emails again that it has already sent. So nothing but the database "
            "and Valkey was started, and nothing in the database was changed",
            advice=f"What is unfinished: {UNFINISHED[restore]}. When the "
            "restore is finished, run the installer again. If you are not sure, "
            "ask for help.",
        )
    return LEFT[found]


def stale(context, fields):
    """Whether a ``web`` that runs has another Google sign-in client than the
    one on the disk: its container holds the file it was started with. One
    that does not run gets the new file as it starts. Only hashes are
    compared, and none is told."""
    ours = read(context.store, fields["root"] + paths.GOOGLE_CLIENT)
    what = "comparing the Google sign-in client that the site uses"
    for one in before.runs(context, "web", "find running"):
        given = {"table": CALLS, "container": one, **fields}
        theirs = docker.answer(context.run, "client", what, **given)[:64]
        if not re.fullmatch("[0-9a-f]{64}", theirs):
            raise HookFailed(f"{what} gave no clear answer")
        if ours is not None and theirs != hashlib.sha256(ours).hexdigest():
            return True
    return False
