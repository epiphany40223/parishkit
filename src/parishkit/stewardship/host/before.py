"""Stewardship's update hooks that run before the site goes down (#3549).

The shared host-tooling spec's Hooks and Stewardship sections
(docs/specs/host-tooling/spec.md). Each is a hook of the shared engine
(``hooks.HOOKS``), over the calls in ``docker``, and does what the
scripted upgrade does today. ``Before().hooks()`` gives them by name,
with ``LIMITS`` for those that change the host; ``change`` has the rest,
and ``update.parts`` puts them together.

``fetch`` is for ``published.Releases.fetch``: the images, and the
target's host half out of its own, all before anything stops. A run that
updates itself first (HT-R-048, #3584) calls ``fetch_updater`` instead:
the target's own image, and the updater its record names out of it, for
the self-update to prove (``selfupdate.prove``, HT-R-049); no other run
copies it. The run's working directory (``paths.WORK_DIR``, root's
alone) is there by then, and before ``busy``, ``preflight`` and ``prune``
(``published.Releases.begin``).

The running release's own clean-up script and busy query are used, taken
out of its image, so a running release too old to carry them is refused
by the first hook that needs one, long before anything stops; ``busy``,
asked first (stage 2's cheap check, #3616), fails on it, which the
engine only logs there. The engine notifies that refusal once while it
repeats, as any failure of these hooks (HT-R-031, #3619); ``notice`` sends
nothing from the server for it, since it left no ``changing`` record.
"""

import contextlib
import re

from parishkit.hosttools import jsondata
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.layout import ROOT
from parishkit.hosttools.output import shown

from . import docker, paths, release

# The disk an update needs (HT-R-020, Proposed, #3549): so many times the
# unpacked size of the running image where Docker keeps images and where
# it keeps the rest of its data (most often the same place, which then
# needs both), and so many times the last backup's where backups are kept,
# for the one made before the change.
DISK_NEED = {"images": 2, "data": 1, "last backup": 2}
# Docker's image stores, by the name it gives its storage driver: where
# the store is if not in Docker's own data directory, and how many times
# the size Docker reports for an image it takes unpacked. The older store,
# overlay2, reports the unpacked size. containerd's, overlayfs, the default
# of a new Docker 29, reports the compressed size, keeps both forms, and is
# in containerd's own directory, which Docker does not name (this is its
# default); 4 is more than a release image is expected to unpack to.
IMAGE_STORES = {"overlay2": (None, 1), "overlayfs": (paths.CONTAINERD, 4)}
# The declared limit of each hook here that changes the host, in seconds:
# its longest calls', then its questions'.
LIMITS = {
    "prune": docker.LIMITS["prune"] + 10 * docker.QUERY,
    "barrier_on": docker.LIMITS["stop"] + 6 * docker.QUERY,
    "barrier_off": docker.LIMITS["stop"] + docker.LIMITS["start"] + 20 * docker.QUERY,
}
# What an image says it is (``docker.CALLS["version"]``).
VERSION = re.compile(r"pk-stewardship ([0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9})")
# The images Stewardship's record pins beside its own.
PAIRED = release.PRODUCT.paired
# The services made from the product's own image that run while the site
# serves, each with its health check; the last three are the writers, whose
# work an update would interrupt (``busy``).
WRITERS = ("worker", "mail-dispatch", "scheduler")
SERVING = ("web", *WRITERS)
# When Docker says a container started, to the second, as the engine's own
# times are written (``output.timestamp``), so the two compare as text.
STARTED = re.compile(r"([0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){2})[0-9.]*Z")
BLOCKING = re.compile(r"predeploy: blocking=([0-9]{1,9})")
# A backup set's name (``backup.SET_NAME``), and the file that ends one.
BACKUP_SET = re.compile("[0-9]{8}T[0-9]{6}Z")
MANIFEST = "manifest.json"
# Docker's words for a file its ``cp`` did not find, old and new.
NO_FILE = re.compile("Could not find the file|No such container:path")
# What a server whose cron runs no uploader where an update looks is told
# (each reason is cut at ``output.SHOWN_LIMIT`` characters).
NO_UPLOADER = (
    "no off-site uploader line is in root's crontab or the system's, the only "
    "ones an update reads: put it there as the backup runbook says (The "
    "uploader's cron line)"
)
# The most that is noted of what rendering an upgrade check says, in characters.
RENDER_SAID = 2000
# What a running release without them is told.
TOO_OLD = (
    ": this release is too old for the updater. Upgrade it once with the "
    "scripted upgrade (the deployment runbook, Upgrade), then run the updater "
    "again"
)


class NotRunning(HookFailed):
    """A service has no running container at all."""


def site(context, *names):
    """The named fields of ``state.json`` that say where this installation
    is: ``project`` (Compose's), ``root``, ``yaml`` (P-13) and
    ``install_id`` (the deployment UUID)."""
    forms = {"install_id": "uuid"}
    return [
        docker.valid(
            forms.get(name, name), context.state.get(name), f"state.json's {name}"
        )
        for name in names
    ]


def runs(context, service, call="find"):
    """The IDs of the running containers of ``service``; with ``call``
    "find running", without one in Docker's restart loop."""
    (project,) = site(context, "project")
    said = docker.answer(
        context.run, call, f"finding {service}", project=project, service=service
    )
    return said.split()


def container(context, service, call="find"):
    """The ID of the one running container of ``service`` (``call`` as for
    ``runs``)."""
    found = runs(context, service, call)
    if len(found) != 1:
        kind = HookFailed if found else NotRunning
        raise kind(f"{len(found)} containers of {service} run, not one")
    return docker.valid("container", found[0], f"the ID Docker gave for {service}")


def may_be_stopping(context):
    """Whether the scheduler runs, but may still be stopping on the signal
    of the run whose ``changing`` record this is: it has run since before
    that record was written, or Docker does not say. One started since (by
    an earlier try, a reboot or a person) got no such signal. With no
    record to compare with, it may be."""
    written = (context.record or {}).get("time", "9")  # after any year
    for found in runs(context, "scheduler"):
        one = docker.valid("container", found, "the ID Docker gave for scheduler")
        what = "reading when the scheduler started"
        said = docker.answer(context.run, "started", what, container=one)
        began = STARTED.fullmatch(said.strip())
        if began is None or began[1] <= written:
            return True
    return False


def settings(context):
    """The database's name and the backups directory, as the web service's
    rendered settings give them."""
    (root,) = site(context, "root")
    what = "reading the web service's settings"
    found = docker.answer(context.run, "settings", what, root=root).splitlines()
    if len(found) != 2:
        raise HookFailed(f"{what} gave no database and backups directory")
    return (
        docker.valid("database", found[0], "the database's name"),
        docker.valid("backups", found[1], "the backups directory"),
    )


def compose(context):
    """The Compose file the project runs under, as Compose lists it."""
    (project,) = site(context, "project")
    said = docker.answer(context.run, "projects", "listing the Compose projects")
    try:
        listed = jsondata.parsed(said.encode(), lambda found: None)
        (files,) = [row["ConfigFiles"] for row in listed if row["Name"] == project]
        first = files.split(",")[0]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HookFailed(
            f"Compose does not name one file for the project {project}"
        ) from None
    return {
        "project": project,
        "compose": docker.valid("compose", first, "the Compose file"),
    }


def fallback(context):
    """The first service with a container, running or stopped, that has a
    runtime fallback, and its variable, in words; None without one. The
    change makes those containers anew without it, so the host half
    refuses them too, but only once the scheduler was stopped."""
    (project,) = site(context, "project")
    for service in docker.FALLBACK_SERVICES:
        what = f"finding every container of {service}"
        wanted = {"project": project, "service": service}
        for found in docker.answer(context.run, "find all", what, **wanted).split():
            what = f"looking for a runtime fallback of {service}"
            said = docker.answer(context.run, "fallbacks", what, container=found)
            # Compose gives a variable that is not set an empty value. The
            # whole name is as long as a token, which messages hide
            # (``paths.TOKEN``).
            for line in said.split():
                if not line.endswith("="):
                    named = shown(line.removeprefix("PARISHKIT_STEWARDSHIP_"))
                    return f"{service} has the runtime fallback {named}"
    return None


def number(said, what):
    """A whole number above zero that a call wrote alone."""
    if not re.fullmatch("[0-9]{1,15}", said.strip()) or not int(said):
        raise HookFailed(f"{what} gave no size: {shown(said.strip())}")
    return int(said)


@contextlib.contextmanager
def one_off(run):
    """The one container these hooks make (``docker.ONE_OFF``), around
    what makes it: one an interrupted run left is removed first, and this
    one at the end, also when what used it failed. After a signal, or once
    the hook's whole limit is used up, the engine makes no more calls: it
    then stays for the next run to remove."""
    docker.result(run, "remove", "removing an earlier one-off container")
    try:
        yield
    except HookFailed:
        with contextlib.suppress(HookFailed):
            docker.result(run, "remove", "removing the one-off container")
        raise
    docker.answer(run, "remove", "removing the one-off container")


def take(run, image, whose):
    """Copy the host files of ``image`` into the working directory, each
    named for ``whose`` it is, out of a container that is never started."""
    release_image = f"the {whose} release's image"
    with one_off(run):
        docker.answer(run, "create", f"opening {release_image}", image=image)
        for file in docker.HOST_FILES:
            what = f"copying {file} from {release_image}"
            ended = docker.result(run, "copy", what, whose=whose, file=file)
            if not (failed := docker.why(ended)):
                continue
            if not NO_FILE.search(docker.output(ended)):
                raise HookFailed(f"{what} failed: {failed}")
            said = f"{release_image} does not carry {file}"
            raise HookFailed(said + (TOO_OLD if whose == docker.RUNNING else ""))


def fetch(run, target, references):
    """Have the target's images on the host (``pull``), each of which the
    caller has verified, then take its host half and that one's helpers
    out of its own; return the script's path. In ``releases.fetch`` a
    failure refuses the run with the site up. In ``change`` it would leave
    a failed release (HT-R-047 wants the script read before anything
    stops)."""
    for reference in references:
        pull(run, reference)
    take(run, target.image, docker.TARGET)
    return paths.WORK_DIR / f"{docker.TARGET}-{docker.HOST_HALF}"


def fetch_updater(run, target, references, updater):
    """Have the target's own image on the host (``references``, verified
    by the caller), and take out of it, from a container that is never
    started, the ``updater`` its verified record names
    (``selfupdate.offered``, #3582), for the self-update to prove
    (HT-R-049); return where it now is (``docker.UPDATER``). Its path is
    held to the image's share directory before Docker is asked anything,
    so a record that names another pulls nothing. An image without it
    refuses the run, with nothing stopped."""
    path = updater["path"]
    docker.valid("zipapp", path, "the updater's path the target's release record names")
    for reference in references:
        pull(run, reference)
    release_image = f"the {docker.TARGET} release's image"
    with one_off(run):
        docker.answer(run, "create", f"opening {release_image}", image=target.image)
        what = f"copying the updater from {release_image}"
        ended = docker.result(run, "copy updater", what, zipapp=path)
        if failed := docker.why(ended):
            if not NO_FILE.search(docker.output(ended)):
                raise HookFailed(f"{what} failed: {failed}")
            raise HookFailed(f"{release_image} does not carry its updater at {path}")
    return docker.UPDATER


def pull(run, reference):
    """Have the image ``reference`` names by digest on the host, pulled
    only when it is not there, and confirm it is that digest's."""
    # Docker lists an image's digests without the tag beside one.
    wanted = re.sub(r":[\w.-]+@", "@", reference)

    def there():
        """Whether Docker lists the image under its digest."""
        ended = docker.result(
            run, "digests", f"looking for {reference}", pinned=reference
        )
        return not docker.why(ended) and wanted in docker.output(ended).split()

    if there():
        return
    docker.answer(run, "pull", f"pulling {reference}", pinned=reference)
    if not there():
        raise HookFailed(
            f"what Docker pulled for {reference} does not carry its digest"
        )


def check_running(context, release_of, services):
    """See that one container of each of ``services`` runs, of the image of
    ``release_of`` and healthy; return their IDs by service."""
    run = context.run
    found = {name: container(context, name) for name in services}
    for service, one in found.items():
        what = f"reading {service}'s image"
        runs_now = docker.answer(run, "image of", what, container=one).strip()
        if runs_now != release_of.image:
            raise HookFailed(f"{service} runs {shown(runs_now)}, not {release_of.tag}")
        what = f"reading {service}'s health"
        health = docker.answer(run, "health of", what, container=one).strip()
        if health != "healthy":
            raise HookFailed(f"{service} is not healthy: {shown(health)}")
    return found


def check_serving(context, release_of):
    """See that the site serves as ``release_of`` (a ``hooks.Release``),
    as far as Docker can tell (HT-R-047, "The scheduler after an
    abandonment"; *Proposed, #3577*): one container runs of each service
    made from the product's image (``SERVING``), each of the release's own
    image and healthy, the scheduler without debug logging, and the
    database takes the scheduler's logins. ``HookFailed`` says what is not
    so."""
    run = context.run
    scheduler = check_running(context, release_of, SERVING)["scheduler"]
    what = "reading the scheduler's debug setting"
    said = docker.answer(run, "debug", what, container=scheduler).strip()
    if said not in ("", f"{docker.DEBUG}=0"):
        raise HookFailed(f"the scheduler has {shown(said)}")
    (root,) = site(context, "root")
    what = "checking the scheduler's database logins"
    docker.answer(run, "sources", what, container=scheduler, root=root)


def version_of(run, image):
    """The version ``image`` says it is, run with nothing of the host in
    the one-off container (``docker.CALLS["version"]``)."""
    what = "asking the running image which release it is"
    with one_off(run):
        said = docker.answer(run, "version", what, image=image).strip()
    found = VERSION.fullmatch(said)
    if found is None:
        raise HookFailed(f"{what} gave no version: {shown(said)}")
    return found[1]


class Before:
    """The hooks, for one run: ``taken`` is whether the running release's
    host files are in the working directory yet. An updater that hands
    over prunes without ``preflight`` (HT-R-048), so whichever hook first
    needs a file takes them. ``stopped`` is whether ``barrier_on`` found a
    scheduler to stop, None in a run that has not called it."""

    def __init__(self):
        self.taken = False
        self.stopped = None

    def hooks(self):
        """The hooks, by name."""
        return {
            hook.__name__: hook
            for hook in (
                *(self.running_release, self.preflight, self.prune),
                *(self.disk_needs, self.images),
                *(self.busy, self.barrier_on, self.barrier_off, self.serving),
                self.page,
            )
        }

    def own_files(self, context):
        """Take the running release's host files, once a run."""
        if not self.taken:
            take(context.run, context.running.image, docker.RUNNING)
            self.taken = True

    def query(self, context, sql, what):
        """Run an SQL file of the working directory in the database's
        container, in a session that can change nothing; return its
        lines."""
        database, _ = settings(context)
        said = docker.answer(
            *(context.run, "query", what),
            sql=sql,
            container=container(context, "postgres"),
            database=database,
        )
        return said.splitlines()

    def running_release(self, context):
        """The image ``web``'s running container was created from, by
        digest; the core names its release."""
        what = "reading web's image"
        web = container(context, "web")
        said = docker.answer(context.run, "image of", what, container=web)
        return docker.valid("image", said.strip(), "the image web runs")

    def preflight(self, context, target):
        """Refuse what would otherwise be found once the scheduler was
        stopped: a Compose file that cannot be used, a runtime fallback,
        and no off-site copies (P-8). Then refuse a running release without
        its host files, a cron that runs no uploader where the host half
        looks (``uploader``), and a database that is not as the running
        release's own upgrade check expects: only the answer ``t`` will
        do. A resume is asked all but the last, whose failed change began
        to migrate: the host half it runs again looks for the uploader's
        line too."""
        what, files = "reading the Compose file", compose(context)
        listed = docker.answer(context.run, "services", what, **files)
        if "scheduler" not in listed.split():
            return [f"{files['compose']} has no scheduler"]
        if found := fallback(context):
            return [
                f"{found}, which an update would undo: start it again without the "
                "variable, or upgrade by hand with it (the deployment runbook, "
                "Upgrade)"
            ]
        if not self.offsite(context):
            return [
                "off-site backup copies are not set up, and no update goes on "
                "without one (the backup runbook, Off-site copies to Google Drive)"
            ]
        self.own_files(context)
        if not self.uploader(context):
            return [NO_UPLOADER]
        failed = context.record
        if failed is not None and failed["migrations"] != "none":
            # A resume past a migration (HT-R-046): the database is no
            # longer as the running release expects, by design.
            said = "The running release's upgrade check: not made, since the "
            context.note(f"{said}failed change's migrations began.")
            return []
        return self.upgrade_check(context, context.running, "the running release")

    def upgrade_check(self, context, release_of, whose):
        """Whether the database is as ``release_of``'s own upgrade check
        expects (its ``upgrade-check``, rendered with its image, then run
        read-only): only the answer ``t`` will do. A list of reasons, empty
        when it is. What the rendering says is noted whole: a deployment YAML
        that was changed refuses there (#4181), and the reason raised here
        is cut before it says what to do."""
        root, yaml, uuid = site(context, "root", "yaml", "install_id")
        what = f"rendering {whose}'s check"
        with one_off(context.run):
            ended = docker.result(
                *(context.run, "render", what),
                **{"root": root, "yaml": yaml, "uuid": uuid},
                image=release_of.image,
            )
            if wrote := docker.output(ended).strip():
                context.note(f"{what.capitalize()} said: {shown(wrote, RENDER_SAID)}")
            if failed := docker.why(ended):
                raise HookFailed(f"{what} failed: {failed}")
        what = f"{whose}'s upgrade check"
        found = self.query(context, docker.UPGRADE_CHECK, what)
        if found == ["t"]:
            return []
        said = shown(found[0]) if found else "nothing"
        return [f"the database is not as {whose} expects: {what} says {said}"]

    def uploader(self, context):
        """How many cron lines run the off-site uploader where the host
        half, run by the updater, looks for them: root's crontab and the
        system's (``docker.UPLOADER``, with the running release's own
        block). The host half refuses without one, but only once the
        scheduler is stopped, which every firing of the timer would do
        again (HT-R-047, #3574). The lines are counted, not logged: a
        crontab is not the updater's to copy into its log."""
        what = "looking for the off-site uploader's cron line"
        found = docker.answer(context.run, "uploader", what).splitlines()
        if found:
            context.note(
                f"This server's cron runs the off-site uploader ({len(found)} "
                "line(s) in root's crontab or the system's)."
            )
        return len(found)

    def offsite(self, context):
        """Whether off-site copies are set up (P-8), as the database says.
        Whether the host's cron runs the uploader is ``uploader``'s."""
        database, _ = settings(context)
        said = docker.answer(
            *(context.run, "offsite", "asking whether off-site copies are set up"),
            container=container(context, "postgres"),
            database=database,
        )
        return said.strip() == "t"

    def prune(self, context, running, target):
        """Remove old release images with the running release's own script
        (P-15): every image a container uses, the running and target
        releases' and two more stay, and so does Docker's build cache,
        which may be another application's. The run's ID tells the script
        that this run holds the locks it would take (HT-R-033, #3828)."""
        self.own_files(context)
        docker.answer(
            *(context.run, "prune", "removing old release images"),
            env=((docker.RUN_ID, context.run_id),),
            image=running.image,
            other=target.image,
        )

    def disk_needs(self, context, target):
        """``DISK_NEED``, in bytes by directory."""
        what = "asking Docker where it keeps its data"
        said = docker.answer(context.run, "storage", what).strip()
        driver, _, data = said.partition(" ")
        docker.valid("root", data, "Docker's data directory")
        if driver not in IMAGE_STORES:
            raise HookFailed(f"{what} gave an unknown image store: {shown(driver)}")
        store, unpacked = IMAGE_STORES[driver]
        what = "reading the running image's size"
        size = docker.answer(context.run, "size", what, image=context.running.image)
        image = unpacked * number(size, what)
        _, backups = settings(context)
        needs = {
            ROOT / (store or data): DISK_NEED["images"] * image,
            ROOT / backups: (
                DISK_NEED["last backup"] * self.last_backup(context, backups)
            ),
        }
        needs[ROOT / data] = needs.get(ROOT / data, 0) + DISK_NEED["data"] * image
        return needs

    def last_backup(self, context, backups):
        """The size of the newest whole backup: the files of the newest
        set with a manifest that is not empty, which a backup writes last.
        A set without one is being made, or its run was killed."""
        what = "measuring the last backup"
        said = docker.answer(context.run, "backup files", what, backups=backups)
        sets = {}
        for line in said.splitlines():
            name, _, size = line.rpartition(" ")
            path = ROOT / (name or line)
            if BACKUP_SET.fullmatch(path.parent.name):  # else no backup's
                sets.setdefault(path.parent.name, {})[path.name] = size
        whole = [
            name for name, files in sets.items() if files.get(MANIFEST, "0") != "0"
        ]
        if not whole:
            raise HookFailed(
                f"{backups} holds no whole backup to judge the disk by: make one "
                "(the backup runbook, The nightly backup), then try again"
            )
        return sum(number(size, what) for size in sets[max(whole)].values())

    def images(self, context, target):
        """The target's own image and the three its record pins, each by
        digest."""
        found = [target.image, *(target.paired.get(name) for name in PAIRED)]
        for name, image in zip(("own image", *PAIRED), found, strict=True):
            docker.valid("pinned", image, f"the release record's {name}")
        return found

    def busy(self, context):
        """What an update would interrupt, as the running release's
        ``predeploy.sql`` counts it; no whole count is no answer. The
        engine asks it first in stage 2, before ``preflight`` (HT-R-048's
        cheap check, #3616), where a failure is only logged, so that
        ``preflight``, or ``prune`` first in a run that will hand over
        (which skips ``preflight``), still refuses a release too old to
        have the file: a trouble the status file keeps and Home shows,
        where a busy deferral would hide it, and that the engine notifies
        once while it repeats (#3619). At the barrier its failure defers.
        With none of the ``WRITERS`` running nothing is being sent or
        run, so it is not asked: a resume asks this of a site its failed
        change may have left with them stopped and the database partly
        migrated (*Proposed, #3577*)."""
        if not any(runs(context, service) for service in WRITERS):
            context.note("No worker, mail-dispatch or scheduler runs: nothing is busy.")
            return []
        self.own_files(context)
        what = "asking what is being sent or run"
        lines = self.query(context, f"{docker.RUNNING}-{docker.BUSY}", what)
        found = [line for line in lines if line.startswith("predeploy:")]
        count = BLOCKING.fullmatch(found[0]) if len(found) == 1 else None
        if count is None:
            # No answer: the engine says what follows (logged at stage 2,
            # the firing put off at the barrier, HT-R-022), so not here.
            raise HookFailed(f"{what} gave no blocking count")
        if not int(count[1]):
            return []
        return [f"{int(count[1])} task(s) running or message(s) being sent"]

    def barrier_on(self, context):
        """Stop the scheduler, so that no new work starts, and see that it
        stopped. One that does not run is left as it is, and the record
        says so (``barrier``), for the next run's ``barrier_off``."""
        self.stopped = self.stopped or False
        # Once more: a stuck Docker may have made the schema's one-off after
        # its removal (#3591), and the host half's full stop waits for any.
        left = "removing a one-off container that was left"
        failed = docker.why(docker.result(context.run, "remove", left))
        if failed and "No such container" not in failed:
            context.note(f"{left.capitalize()} failed: {failed}.")
        files = compose(context)
        if not runs(context, "scheduler"):
            context.report(barrier=False)
            return
        self.stopped = True
        docker.answer(context.run, "stop", "stopping the scheduler", **files)
        if runs(context, "scheduler"):
            raise HookFailed("the scheduler still runs after it was stopped")

    def barrier_off(self, context):
        """Start the scheduler again, unless this run's ``barrier_on`` did
        not stop it (the scripted upgrade, too, starts only what it
        stopped), wait until it is healthy, and see that the site serves as
        the running release (``check_serving``). Its container is kept as
        it was, and made anew only if it is gone. The next run's, after a
        run cut short (``context.running`` from its record, #3577), starts
        it unless that record says none ran (``barrier``); a record that
        does not say may be of a run that stopped it. If it still runs, the
        signal that run had sent may be taking effect, when a start would
        do nothing: it is stopped first (*Proposed, #3574*), but only then
        (``may_be_stopping``), since the timer may try this every quarter
        of an hour."""
        if self.stopped is False:
            return
        if self.stopped is None and (context.record or {}).get("barrier") is False:
            return
        files = compose(context)
        if self.stopped is None and may_be_stopping(context):
            docker.answer(context.run, "stop", "stopping the scheduler", **files)
        docker.answer(context.run, "start", "starting the scheduler", **files)
        check_serving(context, context.running)

    def serving(self, context, release_of):
        """Whether the site serves as ``release_of``, before
        ``--record-running`` records it: what must hold, while HT-R-027's
        HTTPS check after it (``page``) only warns (*Proposed, #3577,
        #3661*). After a failed change whose migrations began
        (``context.record``), the database must also be as
        ``release_of``'s own upgrade check expects, as ``preflight`` asks
        it of the running release. Its reasons, or ``HookFailed`` saying
        why."""
        check_serving(context, release_of)
        failed = context.record
        if failed is None or failed["migrations"] == "none":
            return []
        return self.upgrade_check(context, release_of, release_of.tag)

    def page(self, context):
        """The Admin sign-in page, at the public address the web service's
        settings name, for HT-R-027's check in ``--record-running`` alone
        (*Proposed, #3661*): an update's host half asks for the same page
        itself. It answers 200 in every state of the site, where ``/``
        answers 503 with the Family portal closed (#3660)."""
        (root,) = site(context, "root")
        what = "reading the site's public address"
        said = docker.answer(context.run, "origin", what, root=root).strip()
        origin = docker.valid("origin", said, "the site's public address")
        return origin + paths.SIGN_IN
