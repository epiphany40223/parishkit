"""How Stewardship's installation ends (host-tooling spec, Stewardship,
#3680): the hooks ``health``, ``page`` and ``handoff`` of the shared installer
(``hosttools.install``).

All three only look. ``CALLS`` is every call of Docker's that they make here;
the updater's own checks (``before.check_serving``, ``before.Before.offsite``)
and the setup wizard's question (``install_host``) are called, not written
again, and a page of the site is asked for by the shared ``https.page_call``.

``health`` has the short limit of a hook that changes nothing
(``hooks.SHORT``). A service that failed is told at once. One that is still
starting is waited for, while enough of that limit is left for what comes
after it.
"""

import re

from parishkit.hosttools import download, https, jsondata
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import program_answer

from . import before, docker, install_host, paths
from .install_questions import ADMINISTRATOR, BACKUP_KEY, CLIENT, NAME

# Seconds between two looks, and how much of the hook's limit must be left
# for another look at the services, and at ``web``'s own check.
GAP, SERVICES_LEFT, WEB_LEFT = 5.0, 150.0, 90.0
# The limit of ``web``'s own check, in seconds.
LIMIT = 30.0
# How Compose's list tells a one-off, such as a backup that runs just now.
ONE_OFF = "com.docker.compose.oneoff=True"
CONTAINER = re.compile("[A-Za-z0-9][A-Za-z0-9_.-]*")
# A service's name in Compose's list, which a warning of Compose's is not.
SERVICE = re.compile("[a-z0-9][a-z0-9_-]*")
# What to look at when the site's certificate does not come
# (``Install.page_advice``).
PAGE_ADVICE = (
    "Meanwhile check two things. The site's name must lead to this server: its DNS A "
    "record has this server's public address, and it has no AAAA record. And your "
    "hosting company's own firewall (or your router) must let everyone reach TCP "
    "ports 80 and 443 of this server."
)
# What to do about what may only need more time, before what ``see`` says.
LATER = "wait ten minutes and run the installer again. If it is no better then:"
# Why copies to Google Drive matter, and what a restore needs (``notes``).
UNTIL = (
    "Until that is done, the backups are only on this server and are lost with it, and "
    "no update installs itself. It needs your Google Workspace administrator."
)
KEEP = (
    "Save these where you keep the backup's private key, never only on this server. A "
    "restore on another server needs them all:"
)

_SERVING = ("find", "image of", "health of", "debug", "sources")
CALLS = {
    **{name: docker.CALLS[name] for name in ("projects", "services", *_SERVING)},
    **{name: docker.CALLS[name] for name in ("settings", "offsite")},
    "in use": install_host.CALLS["in use"],
    # Each container of the project, stopped or not, one JSON object a line.
    "states": (*docker.CALLS["services"][:6], "ps", "--all", "--format", "json"),
    "health": (
        *(str(paths.DOCKER), "exec", "<container>", "pk-stewardship", "health"),
        *("--config", "<root>" + paths.WEB_SETTINGS),
    ),
}
PATTERNS = tuple(map(docker.pattern, CALLS.values()))


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS``."""
    return docker.holds(argv, store, PATTERNS)


def health(context, answers):
    """Why Stewardship is not healthy, each reason with what to do; empty
    when it is. The cheapest and most telling look comes first, and the
    first that finds something ends it, since the later would only repeat it."""
    return (
        services(context, before.compose(context))
        or serving(context)
        or own_check(context)
    )


def page(context, answers):
    """The Admin sign-in page, which answers 200 in every healthy state
    (HT-R-027), where ``/`` answers 503 while the Family portal is closed."""
    return f"https://{answers[NAME].value}{paths.SIGN_IN}"


def see(container):
    """What to do about a service that has trouble."""
    log = f"See its log (sudo docker logs --tail 50 {container}) and put that right."
    return f"{log} {install_host.THEN}"


def services(context, files):
    """Which services of the Compose file do not run and are not healthy,
    once none is still starting or there is no more time to wait."""
    what, told = "listing Stewardship's services", False
    said = docker.answer(context.run, "services", what, table=CALLS, **files)
    if not (listed := list(filter(SERVICE.fullmatch, said.splitlines()))):
        raise HookFailed(f"{what} gave none")
    while True:
        failed, slow = states(context, files, listed, what)
        if failed or not slow:
            return failed
        if context.pause(GAP) < SERVICES_LEFT:
            return list(slow.values())
        if not told:
            told = True
            context.note(
                f"Waiting, for a few minutes at most, for {install_host.named([*slow])}"
                " to start."
            )


def states(context, files, listed, what):
    """What is wrong with the ``listed`` services that failed, and, by name, with those
    that may only need more time. One that Docker starts again and again may
    be waiting for another service, so it counts as slow."""
    said = docker.answer(context.run, "states", what, table=CALLS, **files)
    found, failed, slow = {}, [], {}
    for line in said.splitlines():
        if not line.startswith("{"):  # a warning of Compose's
            continue
        try:
            row = jsondata.parsed(line.encode(), lambda fields: None)
            if ONE_OFF in row["Labels"]:
                continue
            container = CONTAINER.fullmatch(row["Name"])[0]  # for a command
            how = f"{shown(row['State'])}, exit status {shown(row['ExitCode'])}"
            found[row["Service"]] = row["State"], row["Health"], how, see(container)
        except (ValueError, KeyError, TypeError):
            raise HookFailed(
                f"{what} gave a line that is none: {shown(line)}"
            ) from None
    for name in listed:
        if name not in found:
            failed.append(
                f"{name} has no container: it was never made, or was removed. The next "
                "run of the installer makes it."
            )
            continue
        state, well, how, log = found[name]
        if state == "restarting":
            why = f"{name} keeps stopping and starting again."
            slow[name] = HookFailed(why, advice=log)
        elif state != "running":
            failed.append(HookFailed(f"{name} does not run ({how}).", advice=log))
        elif well == "starting":
            slow[name] = HookFailed(
                f"{name} is still starting.",
                advice=f"A small server can need longer: {LATER} {log}",
            )
        elif well not in ("healthy", ""):
            why = f"{name} runs, but does not work ({shown(well)})."
            failed.append(HookFailed(why, advice=log))
    return failed, slow


def serving(context):
    """What the updater's own check finds: each service of the product's
    image runs once, from this release's, without debug logging, and the
    database takes the scheduler's logins."""
    try:
        before.check_serving(context, context.target)
    except HookFailed as error:
        advice = "Wait ten minutes, then run the installer again. If it is no better "
        advice += "then, ask for help, and say if somebody changed a service by hand."
        return [HookFailed(str(error), advice=advice)]
    return []


def own_check(context):
    """What ``pk-stewardship health`` finds inside ``web``. Its status 2, a
    refusal to look, is told at once; it is asked again after any other
    failure (1: something does not work; 3: it could not see everything)."""
    (root,) = before.site(context, "root")
    web = before.container(context, "web")
    what, told = "asking web for its health", False
    fields = {"table": CALLS, "container": web, "root": root}
    while True:
        ended = docker.result(context.run, "health", what, LIMIT, **fields)
        status, said = program_answer(ended, "it")
        if status == 0:
            return []
        if status == 2 or context.pause(GAP) < WEB_LEFT:
            break
        if not told:
            told = True
            context.note(
                "Waiting, for a few minutes at most, for Stewardship's own check."
            )
    log = see(web[:12])
    if wrong := failing(docker.output(ended)):
        why = f"Stewardship's own check failed: {install_host.named(wrong)}."
        return [HookFailed(why, advice=log)]
    why = f"Stewardship's own check gave no answer: {said}"
    return [HookFailed(why, advice=f"If the server is busy, {LATER} {log}")]


def failing(said):
    """The names of the checks that are false in the JSON that ``web``'s own
    check wrote; none without it."""
    for line in said.splitlines():
        try:
            checks = jsondata.parsed(line.encode(), lambda fields: None)["checks"]
            return [name for name, well in checks.items() if not well]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return []


def inner(context, answers):
    """What is wrong with the addresses that are only for the server's own
    use: visitors must get 404 there, from its web proxy or the application."""
    found = []
    for path in paths.INNER:
        url = f"https://{answers[NAME].value}{path}"
        ended = context.run(https.page_call(f"asking for {url}", url))
        said = None if docker.why(ended) else download.answer(ended.output)
        if not said or said[0]:
            found.append(f"Whether {url} is closed to visitors could not be checked.")
        elif said[1] != "404":
            found.append(
                f"{url} is only for the server's own use, but a visitor gets an answer "
                f"there (HTTP {said[1]}, not 404). Ask for help before anybody uses "
                "the site."
            )
    return found


def handoff(context, answers):
    """What the person who ran the installer does next, as lines to print.
    None holds a secret, or anything that lets its reader in.

    What to keep is said after every run: a repair may follow a run that
    ended before it could say so, and each update changes the release."""
    lines = inner(context, answers)
    if "release" in context.state:
        lines += repaired(context, answers)
    wizard, drive, said = done(context)
    todo = steps(answers, wizard, drive)
    # Not the backup key's file: a public key is no secret.
    if answers[CLIENT].sha256 is not None:
        todo.append(
            "Delete the Google sign-in client's file that you copied to this server. "
            "It holds a secret, and Stewardship has its own copy."
        )
    return [
        *(*lines, *said, "What to do now, in this order:"),
        *(f"{number}. {step}" for number, step in enumerate([*todo, KEEP], 1)),
        *notes(context, answers),
    ]


def repaired(context, answers):
    """What a repair changed."""
    lines = ["All of Stewardship's services run, also any that somebody had stopped."]
    if answers[CLIENT].sha256 is not None:
        lines.append(
            "The Google sign-in client that you gave is in place. Try it: sign in at "
            f"{page(context, answers)}."
        )
    if answers[BACKUP_KEY].sha256 is not None:
        lines.append("The backup public key is in place again.")
    return lines


def done(context):
    """Whether the setup wizard is finished, whether copies to Google Drive
    are turned on, and what to say of that. Asked after a first install too:
    its site may have been set up before this run (#3681). Anything unclear
    counts as not done."""
    wizard, drive, words = False, False, []
    what = "asking whether the setup wizard was finished"
    try:
        said = docker.answer(
            *(context.run, "in use", what),
            table=CALLS,
            container=before.container(context, "postgres"),
            database=install_host.DATABASE,
        )
        wizard = said.strip() == "t"
        drive = wizard and before.Before().offsite(context)
    except HookFailed as error:
        words = [
            "Which of the steps below are done already could not be found out "
            f"({error}). Leave those out."
        ]
    if drive:
        words = ["The setup wizard is finished, and copies to Google Drive are on."]
    return wizard, drive, words


def steps(answers, wizard, drive):
    """What is to be done on the site and for it, in order, without what is
    done: the ``wizard``, and copies to Google ``drive``. A backup comes after
    those copies are turned on, so that it tries them too."""
    site = f"https://{answers[NAME].value}"
    sign_in = site + paths.SIGN_IN
    found = []
    if not wizard:
        found = [
            f"On another computer, open {sign_in} and sign in with Google as "
            f"{answers[ADMINISTRATOR].value}. If it does not open there, your hosting "
            "company's firewall may block ports 80 and 443.",
            f"Go through the setup wizard, {site}{paths.SETUP_PAGE}, to Finish setup. "
            f"Do not skip its step Off-site backups. {UNTIL} You can also do it later: "
            f"{site}{paths.OFFSITE_PAGE}. After the wizard the site is in Testing: no "
            "Family gets an email.",
        ]
    elif not drive:
        found = [
            "Turn on backup copies to Google Drive: "
            f"{site}{paths.OFFSITE_PAGE}. {UNTIL}"
        ]
    return [
        *found,
        f"Try a backup: on {site}{paths.HEALTH_PAGE}, open Backups, choose Take a "
        "backup now, then Apply. After ten minutes, Backups must say "
        '"Last backup finished at" and a new time. If it does not after half an hour, '
        "ask for help.",
        "Have an uptime service on the Internet watch "
        f"{site + paths.OUTSIDE_STATUS} and its certificate.",
    ]


def notes(context, answers):
    """What ``KEEP`` names, and who updates the server."""
    root, project, yaml, uuid = before.site(
        context, "root", "project", "yaml", "install_id"
    )
    target = context.target
    return [
        f"- Public name: {answers[NAME].value}",
        f"- Deployment ID: {uuid}",
        f"- Data folder: {root}. Compose project: {project}",
        f"- Release (each update changes it): {target.tag}, {target.image}",
        f"- A copy of the file {yaml}",
        "Every month, install this server's own security updates, and Docker's, which "
        "Ubuntu may not install by itself; Stewardship updates only itself. Docker's "
        "stop the site for a few minutes, so choose a quiet time, and follow "
        '"Upgrading Docker Engine" in the Stewardship backup runbook.',
    ]
