"""Every call Stewardship's update hooks make (``before``, ``change``,
``notice``), in one table, and the one way to make them, which the
installer's hooks use with tables of their own; and the update timer's
units, which both tools install (``UNITS``).

``CALLS`` gives each call's whole argument list, ``<field>`` standing for
a value of the form ``FIELDS`` gives it. ``argv`` fills one in, and
``holds`` (``hooks.Module.holds``) reads the same table, so what the
hooks run and what the updater's lock holder accepts cannot differ: no
other Docker command, option or script gets through. ``check`` is the
updater's check of every call in an update run, which also allows the
timer's three questions of systemd (``ASKED``), each whole.

The steps are those of the scripted upgrade's host half
(``tools/stewardship-upgrade-host.sh``). A call has no input and its
output is bounded, so bash, which then becomes the Docker client
(``exec``), opens the file a query or a notice reads (``READ``) or the
file a rendered query is written to (``WRITE``).
"""

import re

from parishkit.hosttools import platforms, releases, selfupdate, supervise, timer
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.locks import program
from parishkit.hosttools.output import shown

from . import needs, paths, programs, release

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
# How long a run waits for the project's one-off containers to end before
# it judges a host half cut short (HT-R-047, "When to read it";
# *Proposed, #3577*): an hour, the longest a migration is expected to
# take; longer, and the run gives up waiting, as a failure.
ONE_OFF_WAIT = 3600.0
LIMITS = {
    "render": 120.0,
    "query": 120.0,
    # The image's own limit is 120 s: it ends first, and says so.
    "schema": 135.0,
    "stop": 2100.0,
    **dict.fromkeys(("start", "start new", "start all"), 2100.0 + HEALTHY),
    "prune": 1200.0,
    "pull": 3600.0,
    "wait": ONE_OFF_WAIT,
}
# Between a call's TERM and its KILL.
GRACE = 10.0
# The target's host half, the whole change (#3549). It limits each of its
# own steps, so this only ends one that hangs: 17 hours is all of their
# limits added up, each with its call's grace before KILL, in a run that
# meets every one of them as often as it can, rounded up to whole hours
# (about 59,700 s; test_change adds them up from the script). Its clean-up
# starts services again, so a TERM is given an hour before the KILL
# (HT-R-047).
HOST_HALF_LIMIT = 17 * 3600.0
HOST_HALF_GRACE = 3600.0
# Its last checks alone (#3664): at most some 60 questions, 19 source checks
# and six tries at the sign-in page, rounded up in the same way.
HOST_CHECKS_LIMIT = 4 * 3600.0

# The timer's two units, which the updater carries (#3574) and installs as
# it takes a run over or installs itself (#3584), and the installer installs
# with it (#3685). *Proposed:* systemd waits a quarter hour past the host
# half's own hour between its TERM and its KILL (HT-R-047), so its clean-up
# and the run's records finish; and the service is ordered after Docker's
# units, so a shutdown stops the run, and its host half's clean-up, before
# Docker stops its containers.
STOP_TIMEOUT = HOST_HALF_GRACE + 15 * 60
DOCKER_UNITS = ("docker.service", "containerd.service")
UNITS = timer.units(release.PRODUCT.name, STOP_TIMEOUT, DOCKER_UNITS)

READ = 'exec "${@:2}" <"$1"'
WRITE = 'exec "${@:2}" >"$1"'
# The same for a file in /run that a container fills: ``ulimit`` (in KiB)
# lets the client write no more than a fingerprint may be. The client may
# take the signal and go on, writing nothing, until its limit.
CAPPED = f"ulimit -f {releases.FINGERPRINT_LIMIT >> 10} && {WRITE}"
# The project's running one-off containers (HT-R-047, "When to read it"),
# in two lists, since Docker joins filters of two kinds with "and":
# Compose's (``docker compose run``) by their labels, and every one the
# host half names itself, its plain ``docker run`` ones too (the retarget,
# the static files), which have no Compose label. It names them
# "<project>-<mode>-<time>-<pid>-<step>" (its ``oneoff_prefix``). Docker
# keeps a name with a leading slash, and matches the filter's expression
# with it or without, so ``^.?`` takes either.
ONE_OFFS = (
    '"$1" ps --quiet --no-trunc --filter "label=com.docker.compose.project=$2" '
    "--filter label=com.docker.compose.oneoff=True && "
    '"$1" ps --quiet --no-trunc '
    '--filter "name=^.?$2-(upgrade|rollback)-[0-9]{8}T[0-9]{6}Z-"'
)
# Ask Docker every ten seconds until the project has no one-off container
# left; a question Docker does not answer ends it.
WAIT = f'while found=$({ONE_OFFS}) || exit 1; [ -n "$found" ]; do sleep 10; done'
# The session a query runs in: it can change nothing, and the server ends
# it even if its client was killed.
READ_ONLY = "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=100s"
# The time zone predeploy.sql writes its times in, which only a person
# reading its whole report would see: the update log's.
ZONE = "UTC"

# The services that the installer's first start never names together with the
# others: those it starts by themselves, and the one-shot commands, which have
# a Compose profile and which naming one would run.
ALONE = ("postgres", "valkey", "web", "caddy")
ONE_SHOTS = ("admin-recovery", "backup-uploader", "backup-worker", "bootstrap")
ONE_SHOTS += ("database-provision", "migration")
_OTHER = rf"(?!(?:{'|'.join(ALONE + ONE_SHOTS)})(?:\0|\Z))[a-z0-9][a-z0-9_-]*"

FIELDS = {
    "project": "[a-z0-9][a-z0-9_-]*",
    "service": "|".join(("web", "caddy", "postgres", *FALLBACK_SERVICES)),
    "container": "[0-9a-f]{64}",
    "image": release.IMAGE.pattern,
    "other": release.IMAGE.pattern,
    "pinned": "[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)?"
    "@sha256:[0-9a-f]{64}",
    "uuid": "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
    "database": "[A-Za-z0-9_][A-Za-z0-9_-]*",
    # The first Administrator's address, whose form the installer's own
    # question judges (``install_questions.EMAIL``).
    "email": r"[^@\s\0]+@[a-z0-9.-]+",
    # One or more services, each an argument of its own (``argv``).
    "others": rf"{_OTHER}(?:\0{_OTHER})*",
    # The site's public address, as Production's ingress takes it; the
    # shared check judges its name (``https.page_call``).
    "origin": "https://[a-z0-9.-]+(?::443)?",
    # The site's name as the installer looks it up, and the IP version.
    "host": "[a-z0-9][a-z0-9.-]*",
    "family": "4|6",
    **dict.fromkeys(("root", "yaml", "compose", "backups"), paths.PLAIN),
    "whose": f"{RUNNING}|{TARGET}",
    "file": "|".join(map(re.escape, HOST_FILES)),
    # The updater's path in the image: a plain one under the product's
    # share directory (Proposed, #3582).
    "zipapp": re.escape(str(paths.IMAGE_SHARE)) + paths.PLAIN,
    "sql": "|".join(map(re.escape, (f"{RUNNING}-{BUSY}", UPGRADE_CHECK))),
    "schema": "0|1",
}

_DOCKER, _WORK = str(paths.DOCKER), paths.WORK_DIR
_COMPOSE = (_DOCKER, "compose", "-f", "<compose>", "-p", "<project>")
_LABEL = "label=com.docker.compose"
_OF_SERVICE = (
    *("--filter", f"{_LABEL}.project=<project>"),
    *("--filter", f"{_LABEL}.service=<service>"),
    *("--filter", f"{_LABEL}.oneoff=False"),
)


def _of_environment(*names):
    """The format that writes only these of a container's variables."""
    either = " ".join(f'(eq (index (split . "=") 0) "{name}")' for name in names)
    return f"{{{{range .Config.Env}}}}{{{{if or {either}}}}}{{{{println .}}}}" + (
        "{{end}}{{end}}"
    )


_PSQL = ("psql", "-X", "-q", "-At", "-U", "pk_stewardship_operator", "-d", "<database>")
# A question of the database, up to its text.
ASK = (_DOCKER, "exec", "--env", READ_ONLY, "<container>", *_PSQL)
ASK += ("-v", "ON_ERROR_STOP=1", "-c")
# Whether off-site copies are set up, as the uploader asks it
# (``uploader_commands.destination``).
OFFSITE = (
    "SELECT backup_target IS NOT NULL AND delegated_email IS NOT NULL "
    "FROM public.stewardship_backup_destination_v1()"
)
# The service's setting that writes every debug message, and its value on
# Production, as the rendered Compose file gives it.
DEBUG = "PARISHKIT_DEBUG_LOGGING"
_HOST_HALF_COPY = str(_WORK / f"{TARGET}-{HOST_HALF}")
_PRUNE_COPY = str(_WORK / f"{RUNNING}-{PRUNE}")
# The cron lines that run the off-site uploader (HT-R-047, #3574), found
# as the host half finds them: its own block of the crontab collection
# (``# BEGIN host crontab collection``, kept identical in the scripts),
# taken out of the running release's copy and run alone. Like the host
# half under the updater it runs with no ``SUDO_USER`` (the base
# environment), so it reads root's crontab and the system's alone. sed's
# addresses are between ``%``s, as a slash would start a path here.
UPLOADER = (
    'eval "$(sed -n "\\%^# BEGIN host crontab collection%,'
    '\\%^# END host crontab collection%p" "$1")" && uploader_cron_lines'
)
# The command that tells Administrators of a failed update (#3590), its
# facts on standard input.
_TELL = ("update-notice", "--config", "<root>" + paths.MAIL_SETTINGS)
_SYSTEMCTL, _UNIT = needs.DOCKER.service
# How an image is run with nothing of the host, up to its mounts.
ISOLATED = (
    *(_DOCKER, "run", "--init", "--pull", "never", "--network", "none"),
    *("--user", "10001:10001", "--read-only", "--cap-drop", "ALL"),
    *("--security-opt", "no-new-privileges:true", "--tmpfs", paths.IMAGE_TMP),
    *("--name", ONE_OFF),
)
CALLS = {
    # Whether Docker runs, asked of systemd: a question of Docker's own
    # would start one that a person stopped.
    "awake": (str(_SYSTEMCTL), platforms.SERVICE_ASKED, _UNIT),
    # The running containers of one service, never a one-off, and all it
    # has.
    "find": (_DOCKER, "ps", "--quiet", "--no-trunc", *_OF_SERVICE),
    "find all": (_DOCKER, "ps", "--all", "--quiet", "--no-trunc", *_OF_SERVICE),
    # Only those that really run (#3590): plain ``ps`` lists one in
    # Docker's restart loop too, which serves nothing and refuses ``exec``.
    "find running": (
        *(_DOCKER, "ps", "--quiet", "--no-trunc", "--filter", "status=running"),
        *_OF_SERVICE,
    ),
    # The project's running one-off containers (``ONE_OFFS``), and the wait
    # until none is left.
    "one-offs": (str(paths.BASH), "-c", ONE_OFFS, "bash", _DOCKER, "<project>"),
    "wait": (str(paths.BASH), "-c", WAIT, "bash", _DOCKER, "<project>"),
    "image of": (_DOCKER, "inspect", "--format", "{{.Config.Image}}", "<container>"),
    "health of": (
        *(_DOCKER, "inspect", "--format"),
        "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
        "<container>",
    ),
    # When a container last started, in UTC (``before.may_be_stopping``).
    "started": (_DOCKER, "inspect", "--format", "{{.State.StartedAt}}", "<container>"),
    # Of a container's environment, only ``FALLBACKS``.
    "fallbacks": (
        *(_DOCKER, "inspect", "--format", _of_environment(*FALLBACKS)),
        "<container>",
    ),
    "debug": (
        *(_DOCKER, "inspect", "--format", _of_environment(DEBUG)),
        "<container>",
    ),
    "projects": (_DOCKER, "compose", "ls", "--all", "--format", "json"),
    "settings": (
        *(str(paths.JQ), "-er", ".deployment | .postgres.name, .paths.backups"),
        "<root>" + paths.WEB_SETTINGS,
    ),
    "origin": (
        *(str(paths.JQ), "-er", ".deployment.public_origin"),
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
    # The new release's scheduler: its container made anew, from the Compose
    # file the host half rendered.
    "start new": (
        *(*_COMPOSE, "up", "--detach", "--wait", "--wait-timeout", str(HEALTHY)),
        *("--no-deps", "--pull", "never", "scheduler"),
    ),
    # Every service of the Compose file the old release ran under, each in
    # the container it had, as ``start`` starts the scheduler: what a host
    # half cut short before its point of no return had stopped (HT-R-047,
    # "Undoing a run cut short").
    "start all": (
        *(*_COMPOSE, "up", "--detach", "--wait", "--wait-timeout", str(HEALTHY)),
        *("--no-recreate", "--pull", "never"),
    ),
    # Whether the database takes the scheduler's logins where it now runs
    # (its settings have one path, on the host and in the container).
    "sources": (
        *(_DOCKER, "exec", "<container>", "pk-stewardship", "database-sources"),
        *("--config", "<root>" + paths.SCHEDULER_SETTINGS),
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
        *(*ISOLATED, "--mount", "type=bind,source=<root>,target=<root>,readonly"),
        *("--mount", f"type=bind,source=<yaml>,target={paths.IMAGE_YAML},readonly"),
        *("<image>", "upgrade-check", "--config", str(paths.IMAGE_YAML)),
        *("--confirm-deployment", "<uuid>"),
    ),
    # What an image says it is ("pk-stewardship X.Y.Z", as the release
    # workflow's smoke test asks it).
    "version": (*ISOLATED, "<image>", "--version"),
    "query": (
        *(str(paths.BASH), "-c", READ, "bash", str(_WORK / "<sql>")),
        *(_DOCKER, "exec", "--interactive", "--env", READ_ONLY, "<container>"),
        *(*_PSQL, "-v", "ON_ERROR_STOP=1", "-v", f"tz={ZONE}", "-f", "-"),
    ),
    "offsite": (*ASK, OFFSITE),
    "uploader": (
        *(str(paths.BASH), "-c", UPLOADER, "bash"),
        str(_WORK / f"{RUNNING}-{HOST_HALF}"),
    ),
    # Two others stay: the release the running one replaced, and one more
    # (P-15), since nothing here knows the replaced one's name and an image
    # pulled for an update that was then put off is newer. The build cache
    # may be another application's: never cleared. ``RUN_ID`` goes with it,
    # or it would wait for the locks this run holds (#3828).
    "prune": (
        *(str(paths.BASH), _PRUNE_COPY, "--keep", "2"),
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
    # Its first argument, the checkout on the host, is used by nothing: a
    # dash. ``HOST_HALF_ENV`` goes with it, or it would not be the
    # updater's run.
    "host half": (
        *(str(paths.BASH), _HOST_HALF_COPY, "-", "<image>", "<root>", "<project>"),
        *("<yaml>", "<uuid>", "<schema>", "upgrade"),
    ),
    # The same, going back to the release before (P-7), which never
    # migrates.
    "host back": (
        *(str(paths.BASH), _HOST_HALF_COPY, "-", "<image>", "<root>", "<project>"),
        *("<yaml>", "<uuid>", "0", "rollback"),
    ),
    # Its last checks alone, which stop and change nothing (#3664).
    "host checks": (
        *(str(paths.BASH), _HOST_HALF_COPY, "-", "<image>", "<root>", "<project>"),
        *("<yaml>", "<uuid>", "<schema>", "check"),
    ),
    # Where mail-dispatch's settings keep credentials: Slack's is in a
    # directory of its own there, which that service never mounts.
    "credentials": (
        *(str(paths.JQ), "-er", ".deployment.paths.credentials"),
        "<root>" + paths.MAIL_SETTINGS,
    ),
    # A notice (HT-R-026), in a one-off of mail-dispatch's service: its
    # login, address, mounts and key, and what ``NOTICE_SERVICE`` adds (the
    # image, and Slack's credential).
    "tell": (
        *(str(paths.BASH), "-c", READ, "bash", str(paths.NOTICE_FACTS)),
        *(*_COMPOSE[:4], "-f", str(paths.NOTICE_SERVICE), *_COMPOSE[4:]),
        *("run", "--rm", "--no-deps", "-T", "mail-dispatch", *_TELL),
    ),
    # The live schema's fingerprint (HT-R-042, HT-R-043; #3591), in a
    # one-off of the migration service, whose login PostgreSQL takes from
    # there whether the site runs or not; ``SCHEMA_SERVICE`` gives it the
    # image. It has the hooks' own name, so a killed client's is removed.
    "schema": (
        *(str(paths.BASH), "-c", CAPPED, "bash", str(paths.SCHEMA_LIVE)),
        *(*_COMPOSE[:4], "-f", str(paths.SCHEMA_SERVICE), *_COMPOSE[4:]),
        *("run", "--name", ONE_OFF, "--rm", "--no-deps", "-T", "migration"),
        *("schema-fingerprint", "--config", "<root>" + paths.MIGRATION_SETTINGS),
    ),
    # The same inside mail-dispatch's own container while it runs: it has
    # the address that the one-off would take.
    "tell inside": (
        *(str(paths.BASH), "-c", READ, "bash", str(paths.NOTICE_FACTS)),
        *(_DOCKER, "exec", "--interactive", "<container>", "pk-stewardship"),
        *_TELL,
    ),
}
# The run's ID, which tells a host script that takes the updater's locks when
# a person runs it that this run holds them.
RUN_ID = "PARISHKIT_UPDATE_RUN_ID"
# The variables the host half is given (HT-R-047): the run's ID, and the
# file it reports its progress in.
HOST_HALF_ENV = (RUN_ID, "PARISHKIT_UPDATE_PROGRESS_FILE")
# The variables each script is given, by its copy; no other call has any.
SCRIPT_ENV = {_HOST_HALF_COPY: HOST_HALF_ENV, _PRUNE_COPY: (RUN_ID,)}
# The programs of the calls held (``hooks.Module.programs``).
PROGRAMS = (paths.DOCKER, paths.BASH, paths.JQ, paths.FIND, paths.SYSTEMCTL)
# The calls of systemd's programs a run with an update policy makes: the
# policy's two questions, and whether Docker runs (``timer.Timing.asleep``);
# and the two of the units' part of updating itself (#3584).
ASKED = timer.CALLS | {CALLS["awake"]} | selfupdate.unit_calls(release.PRODUCT.name)
# The new updater's self-test (HT-R-049): the host's Python, isolated (as
# ``update.main``'s launcher starts it), runs the file written beside the
# installed updater.
TRIAL = (str(paths.PYTHON), "-IS")
INSTALLED = selfupdate.installed_path(release.PRODUCT.name)
FIELD = re.compile("<([a-z]+)>")


def pattern(arguments):
    """The pattern of a call's arguments, joined by NULs, which none can
    hold (``others`` is several); a field given twice has one value."""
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


PATTERNS = tuple(pattern(arguments) for arguments in CALLS.values())
# The calls ``--check-schema`` makes, of all these (``reading``).
READS = ("find", "image of", "projects", "remove", "schema")
READ_PATTERNS = tuple(pattern(CALLS[name]) for name in READS)


def holds(argv, store=None, patterns=PATTERNS):
    """Whether ``argv`` is exactly one of ``CALLS``, each field's value of
    its form (``hooks.Module.holds``; it reads nothing of the host), or a
    call of another table, whose ``patterns`` are given."""
    joined = "\0".join(argv)
    return any(each.fullmatch(joined) for each in patterns)


def check(call):
    """``programs.check``, and the hooks' exact calls too: never one
    through a held descriptor, and none with a variable but the two
    scripts of ``SCRIPT_ENV``, which must have exactly their own. The host
    half must have no output to fill, and no other call may
    be silent (HT-R-047, *Proposed, #3549*), so no other output is lost.
    The timer's three questions of systemd (``ASKED``, #3574) and the two
    calls of updating the units (#3584) pass as they are, with nothing
    else given; so does the new updater's self-test (``trial``), which
    is given the run's environment."""
    plain = not (call.env or call.locks or call.silent)
    plain = plain and call.program_fd is None
    if plain and call.argv in ASKED:
        return
    if trial(call):
        return
    argv = program(call)
    held = call.program_fd is None and holds(argv)
    ours = held and _HOST_HALF_COPY in argv[:2]
    given = tuple(name for name, _ in call.env)
    own = SCRIPT_ENV.get(argv[1], ()) if held else given
    if call.silent != ours or given != own:
        raise programs.Unsafe(f"{call.what}: not as the updater makes this call")
    if not held:
        programs.check(call)


def reading(call):
    """``--check-schema``'s check of every call: ``programs.check``, whether
    Docker runs, and ``READS``, each whole with nothing else given, so that
    mode can change nothing of the site."""
    given = call.env or call.locks or call.silent or call.program_fd is not None
    if not given and call.argv == CALLS["awake"]:
        return
    if given or not holds(call.argv, patterns=READ_PATTERNS):
        programs.check(call)


def trial(call):
    """Whether ``call`` is the new updater's self-test as the updater
    makes it (``selfupdate.is_trial``): the host's Python, isolated,
    running an atomic write's new file of the installed updater's name
    beside it, in the one form asked, unheld, with output, and through no
    held descriptor."""
    if call.locks or call.silent or call.program_fd is not None:
        return False
    return selfupdate.is_trial(call.argv, TRIAL, INSTALLED)


def valid(field, value, what):
    """``value``, if it has the form of ``field``; else ``HookFailed``,
    saying ``what`` it should have been."""
    if not isinstance(value, str) or not re.fullmatch(FIELDS[field], value):
        raise HookFailed(f"{what} is not in a form the updater can use: {shown(value)}")
    return value


def argv(name, table=None, **fields):
    """The call ``name`` of ``table`` (``CALLS``, or the installer's own)
    with its ``fields`` filled in, each held to its form. A NUL, which only
    the form of ``others`` takes, parts its value into arguments."""
    for field, value in fields.items():
        valid(field, value, f"the {field}")
    return tuple(
        word
        for argument in (table or CALLS)[name]
        for word in FIELD.sub(lambda found: fields[found[1]], argument).split("\0")
    )


def result(run, name, what, limit=None, grace=GRACE, env=(), **fields):
    """Make the call ``name`` through ``run`` (``hooks.Context.run``),
    within its limit (the table's, or ``limit``), called ``what`` in
    messages and given the variables ``env``; return how it ended."""
    limit = limit or LIMITS.get(name, QUERY)
    return run(supervise.Call(what, argv(name, **fields), limit, grace, env=env))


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
