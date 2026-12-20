"""Every call the hooks before the site goes down make (``before``), in
one table, and the one way to make them.

``CALLS`` gives each call's whole argument list, ``<field>`` standing for
a value of the form ``FIELDS`` gives it. ``argv`` fills one in, and
``holds`` (``hooks.Module.holds``) reads the same table, so what the
hooks run and what the updater's lock holder accepts cannot differ: no
other Docker command, option or script gets through. ``check`` is the
check of every call for an updater that has these hooks; nothing gives it
to one yet (#3549).

The steps are those of the scripted upgrade's host half
(``tools/stewardship-upgrade-host.sh``). A call has no input and its
output is bounded, so bash, which then becomes the Docker client
(``exec``), opens the SQL file a query reads (``READ``) or the file a
rendered query is written to (``WRITE``).
"""

import re

from parishkit.hosttools import supervise
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.locks import program
from parishkit.hosttools.output import shown

from . import paths, programs, release

# The one container the hooks make, always by this name, so that each can
# remove what a killed one left. The updater's locks keep a second run out.
ONE_OFF = "parishkit-stewardship-update"
# The host files an image carries (#3473), and whose copies they are.
HOST_HALF = "stewardship-upgrade-host.sh"
PRUNE = "stewardship-prune-images.sh"
BUSY = "predeploy.sql"
HOST_FILES = (HOST_HALF, PRUNE, BUSY)
RUNNING, TARGET = "running", "target"
UPGRADE_CHECK = "upgrade-check.sql"
# The target's updater, taken out of its image from where its record names
# it, for the self-update to prove (``selfupdate.prove``'s source, #3582).
UPDATER = paths.WORK_DIR / f"{TARGET}-{paths.IMAGE_UPDATER.name}"

# The variables that put a service on a runtime fallback, and the services
# the host half looks for one on.
FALLBACKS = (
    "PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT",
    "PARISHKIT_STEWARDSHIP_MAIL_CONSUMERS",
)
FALLBACK_SERVICES = ("mail-dispatch", "worker", "scheduler")

# Limits in seconds: ``QUERY`` for a question, and for any call not in
# ``LIMITS``. They are the host half's, but for ``render`` and ``query``
# (there 600 and 300): a hook that changes nothing has 300 in all
# (``hooks.SHORT``), and one that uses them up can no longer remove its
# one-off container. A stop waits for a service's longest grace; a start
# may stop first, then waits for health.
QUERY = 60.0
HEALTHY = 900
LIMITS = {
    "render": 120.0,
    "query": 120.0,
    "stop": 2100.0,
    "start": 2100.0 + HEALTHY,
    "prune": 1200.0,
    "pull": 3600.0,
}
# Between a call's TERM and its KILL.
GRACE = 10.0

READ = 'exec "${@:2}" <"$1"'
WRITE = 'exec "${@:2}" >"$1"'
# The session a query runs in: it can change nothing, and the server ends
# it even if its client was killed.
READ_ONLY = "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=100s"
# The time zone predeploy.sql writes its times in, which only a person
# reading its whole report would see: the update log's.
ZONE = "UTC"

FIELDS = {
    "project": "[a-z0-9][a-z0-9_-]*",
    "service": "|".join(("web", "postgres", *FALLBACK_SERVICES)),
    "container": "[0-9a-f]{64}",
    "image": release.IMAGE.pattern,
    "other": release.IMAGE.pattern,
    "pinned": "[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)?"
    "@sha256:[0-9a-f]{64}",
    "uuid": "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
    "database": "[A-Za-z0-9_][A-Za-z0-9_-]*",
    **dict.fromkeys(("root", "yaml", "compose", "backups"), paths.PLAIN),
    "whose": f"{RUNNING}|{TARGET}",
    "file": "|".join(map(re.escape, HOST_FILES)),
    # The updater's path in the image: a plain one under the product's
    # share directory (Proposed, #3582).
    "zipapp": re.escape(str(paths.IMAGE_SHARE)) + paths.PLAIN,
    "sql": "|".join(map(re.escape, (f"{RUNNING}-{BUSY}", UPGRADE_CHECK))),
}

_DOCKER, _WORK = str(paths.DOCKER), paths.WORK_DIR
_COMPOSE = (_DOCKER, "compose", "-f", "<compose>", "-p", "<project>")
_LABEL = "label=com.docker.compose"
_OF_SERVICE = (
    *("--filter", f"{_LABEL}.project=<project>"),
    *("--filter", f"{_LABEL}.service=<service>"),
    *("--filter", f"{_LABEL}.oneoff=False"),
)
_IS_FALLBACK = " ".join(f'(eq (index (split . "=") 0) "{name}")' for name in FALLBACKS)
CALLS = {
    # The running containers of one service, never a one-off, and all it
    # has.
    "find": (_DOCKER, "ps", "--quiet", "--no-trunc", *_OF_SERVICE),
    "find all": (_DOCKER, "ps", "--all", "--quiet", "--no-trunc", *_OF_SERVICE),
    "image of": (_DOCKER, "inspect", "--format", "{{.Config.Image}}", "<container>"),
    # Of a container's environment, only ``FALLBACKS``.
    "fallbacks": (
        *(_DOCKER, "inspect", "--format"),
        f"{{{{range .Config.Env}}}}{{{{if or {_IS_FALLBACK}}}}}"
        "{{println .}}{{end}}{{end}}",
        "<container>",
    ),
    "projects": (_DOCKER, "compose", "ls", "--all", "--format", "json"),
    "settings": (
        *(str(paths.JQ), "-er", ".deployment | .postgres.name, .paths.backups"),
        "<root>" + paths.WEB_SETTINGS,
    ),
    "services": (*_COMPOSE, "config", "--services"),
    "stop": (*_COMPOSE, "stop", "scheduler"),
    # Nothing but the scheduler is touched, and nothing pulled. The
    # container it had is kept: made again from here, it would lose what
    # Compose took from the environment it was first made in.
    "start": (
        *(*_COMPOSE, "up", "--detach", "--wait", "--wait-timeout", str(HEALTHY)),
        *("--no-recreate", "--no-deps", "--pull", "never", "scheduler"),
    ),
    "remove": (_DOCKER, "rm", "--force", ONE_OFF),
    # Never started: only its files are read.
    "create": (
        *(_DOCKER, "create", "--pull", "never", "--network", "none"),
        *("--name", ONE_OFF, "<image>"),
    ),
    "copy": (
        *(_DOCKER, "cp", f"{ONE_OFF}:{paths.IMAGE_FILES / '<file>'}"),
        str(_WORK / "<whose>-<file>"),
    ),
    "copy updater": (_DOCKER, "cp", f"{ONE_OFF}:<zipapp>", str(UPDATER)),
    "render": (
        *(str(paths.BASH), "-c", WRITE, "bash", str(_WORK / UPGRADE_CHECK)),
        *(_DOCKER, "run", "--init", "--pull", "never", "--network", "none"),
        *("--user", "10001:10001", "--read-only", "--cap-drop", "ALL"),
        *("--security-opt", "no-new-privileges:true", "--tmpfs", paths.IMAGE_TMP),
        *("--name", ONE_OFF),
        *("--mount", "type=bind,source=<root>,target=<root>,readonly"),
        *("--mount", f"type=bind,source=<yaml>,target={paths.IMAGE_YAML},readonly"),
        *("<image>", "upgrade-check", "--config", str(paths.IMAGE_YAML)),
        *("--confirm-deployment", "<uuid>"),
    ),
    "query": (
        *(str(paths.BASH), "-c", READ, "bash", str(_WORK / "<sql>")),
        *(_DOCKER, "exec", "--interactive", "--env", READ_ONLY, "<container>"),
        *("psql", "-X", "-q", "-At", "-U", "pk_stewardship_operator"),
        *("-d", "<database>", "-v", "ON_ERROR_STOP=1", "-v", f"tz={ZONE}", "-f", "-"),
    ),
    # Two others stay: the release the running one replaced, and one more
    # (P-15), since nothing here knows the replaced one's name and an image
    # pulled for an update that was then put off is newer. The build cache
    # may be another application's: never cleared.
    "prune": (
        *(str(paths.BASH), str(_WORK / f"{RUNNING}-{PRUNE}"), "--keep", "2"),
        *("--protect", "<image>", "--protect", "<other>", "--keep-build-cache"),
    ),
    "storage": (_DOCKER, "info", "--format", "{{.Driver}} {{.DockerRootDir}}"),
    "size": (_DOCKER, "image", "inspect", "--format", "{{.Size}}", "<image>"),
    "backup files": (
        *(str(paths.FIND), "<backups>", "-mindepth", "2", "-maxdepth", "2"),
        *("-type", "f", "-printf", r"%P %s\n"),
    ),
    "digests": (
        *(_DOCKER, "image", "inspect", "--format"),
        *("{{range .RepoDigests}}{{println .}}{{end}}", "<pinned>"),
    ),
    "pull": (_DOCKER, "pull", "--quiet", "<pinned>"),
}
# The programs of the calls held (``hooks.Module.programs``).
PROGRAMS = (paths.DOCKER, paths.BASH, paths.JQ, paths.FIND)
FIELD = re.compile("<([a-z]+)>")


def _pattern(arguments):
    """The pattern of a call's arguments, joined by NULs, which none can
    hold; a field given twice has one value."""
    seen, made = set(), []
    for part, text in enumerate(FIELD.split("\0".join(arguments))):
        if part % 2 == 0:
            made.append(re.escape(text))
        elif text in seen:
            made.append(f"(?P={text})")
        else:
            seen.add(text)
            made.append(f"(?P<{text}>{FIELDS[text]})")
    return re.compile("".join(made))


PATTERNS = tuple(_pattern(arguments) for arguments in CALLS.values())


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS``, each field's value of
    its form (``hooks.Module.holds``; it reads nothing of the host)."""
    joined = "\0".join(argv)
    return any(pattern.fullmatch(joined) for pattern in PATTERNS)


def check(call):
    """``programs.check``, for an updater with these hooks: their exact
    calls too, never one through a held descriptor."""
    if call.program_fd is not None or not holds(program(call)):
        programs.check(call)


def valid(field, value, what):
    """``value``, if it has the form of ``field``; else ``HookFailed``,
    saying ``what`` it should have been."""
    if not isinstance(value, str) or not re.fullmatch(FIELDS[field], value):
        raise HookFailed(f"{what} is not in a form the updater can use: {shown(value)}")
    return value


def argv(name, **fields):
    """The call ``name`` with its ``fields`` filled in, each held to its
    form."""
    for field, value in fields.items():
        valid(field, value, f"the {field}")
    return tuple(
        FIELD.sub(lambda found: fields[found[1]], argument) for argument in CALLS[name]
    )


def result(run, name, what, **fields):
    """Make the call ``name`` through ``run`` (``hooks.Context.run``),
    within its limit, called ``what`` in messages; return how it ended."""
    limit = LIMITS.get(name, QUERY)
    return run(supervise.Call(what, argv(name, **fields), limit, GRACE))


def output(ended):
    """What a call wrote, as text."""
    return (ended.output or b"").decode("utf-8", "replace")


def why(ended):
    """Why a call gave no answer, in words, or None: it was stopped, or
    its status was not 0."""
    status, said = supervise.program_answer(ended, "it")
    return None if status == 0 else said


def answer(run, name, what, **fields):
    """What the call ``name`` wrote; ``HookFailed`` saying why when it gave
    no answer."""
    ended = result(run, name, what, **fields)
    if failed := why(ended):
        raise HookFailed(f"{what} failed: {failed}")
    return output(ended)
