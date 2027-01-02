"""The one table of the calls Sync's hooks hold, and their one-offs (tier L).

What ``argv`` writes, the holder's check accepts (``holds``) and the
run-time check lets start (``oneoff.check``), and nothing near it is
accepted; the calls are the ones the image's smoke test tries; and a
one-off is removed by its exact name unless it ended cleanly (R-OTH-1,
R-OTH-2, R-OTH-7, R-PROC-10).
"""

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call, Interrupted, Unfinished
from parishkit.sync import dbcopy, startcheck
from parishkit.sync import maintenance_flag as flag
from parishkit.sync.core.management.commands import restore
from parishkit.sync.host import (
    calls,
    command,
    failed,
    install_config,
    oneoff,
    paths,
    release,
    state,
)

from .fakepodman import Container, Outcome
from .synchost import SyncHost

ROOT = Path(__file__).resolve().parents[3]
SPEC = "docs/specs/sync/deployment/spec.md"
SMOKE = (ROOT / "deploy/sync/smoke.sh").read_text()
RUN_ID = "00000000000000a1"
IMAGE = f"{release.SYNC_REPOSITORY}@sha256:" + "a" * 64
CADDY = (ROOT / "deploy/sync/caddy-image").read_text().strip()
GIVEN = {
    "name": f"parishkit-sync-run-1-{RUN_ID}",
    "image": IMAGE,
    "pinned": CADDY,
    "reason": "Updating to 0.0.2",
    "copied": str(paths.UPDATE_WORK_DIR / calls.COPIED),
    "updater": str(paths.WORK_DIR / calls.UPDATER),
    "units": str(paths.WORK_DIR / calls.UNITS),
    "yaml": str(paths.WORK_DIR / calls.YAML),
    "services": "parishkit-sync.service parishkit-sync-caddy.service",
    "zipapp": f"{paths.IMAGE_SHARE}/parishkit-sync-update",
    "place": "/srv/big disk/containers",
}


def filled(name):
    """The call ``name`` with a good value of each of its fields."""
    fields = set(calls.FIELD.findall(" ".join(calls.CALLS[name])))
    return calls.argv(name, **{field: GIVEN[field] for field in fields})


@pytest.mark.parametrize("name", calls.CALLS)
def test_each_call_is_held_and_passes_the_run_time_check(name):
    argv = filled(name)
    assert calls.holds(argv)
    oneoff.check(Call(name, argv, 5, 1))
    assert argv[0] in map(str, calls.PROGRAMS)


@pytest.mark.parametrize("name", calls.CALLS)
def test_nothing_near_a_call_is_held(name):
    argv = filled(name)
    assert not calls.holds((*argv, "x"))
    assert not calls.holds(argv[:-1])
    for at in range(len(argv)):
        assert not calls.holds((*argv[:at], "--privileged", *argv[at:]))
        if argv[at] != GIVEN["reason"]:
            assert not calls.holds((*argv[:at], argv[at] + "\n", *argv[at + 1 :]))


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("maintenance on", {"reason": ""}),
        ("maintenance on", {"reason": "a\nb"}),
        ("maintenance on", {"reason": "a\0b"}),
        ("maintenance on", {"reason": "x" * 201}),
        ("maintenance on", {"reason": None}),
        ("pull", {"pinned": f"{release.SYNC_REPOSITORY}:latest"}),
        ("pull", {"pinned": "--all-tags"}),
        # By its digest, but neither of a release's images.
        ("pull", {"pinned": "docker.io/library/nginx@sha256:" + "a" * 64}),
        ("pull", {"pinned": "example.org/library/caddy@sha256:" + "a" * 64}),
        ("pull", {"pinned": f"{release.SYNC_REPOSITORY}-x@sha256:" + "a" * 64}),
        ("maintenance on", {"reason": "--help"}),
        # A one-off runs Sync's own image, and no other.
        ("migrate", {"name": GIVEN["name"], "image": CADDY}),
        ("remove", {"name": "parishkit-sync"}),
        ("remove", {"name": "--all"}),
        ("stop", {"services": ""}),
        ("stop", {"services": "sshd.service"}),
        ("stop", {"services": "parishkit-sync.service sshd.service"}),
        ("start", {"services": "parishkit-sync.service  parishkit-sync.service"}),
        ("start", {"services": " ".join(["parishkit-sync.service"] * 33)}),
        ("wait down", {"services": "parishkit-sync.service; reboot"}),
        ("wait healthy", {"services": "parishkit-sync.service\nx"}),
        ("real path", {"place": "--help"}),
        ("real path", {"place": "srv"}),
        ("real path", {"place": "/srv\n/x"}),
        ("real path", {"place": None}),
        ("copy files", {"copied": "/etc"}),
        ("dry run", {"units": str(paths.QUADLET_DIR)}),
        ("copy updater", {"updater": GIVEN["updater"], "zipapp": "/etc/shadow"}),
        (
            "copy updater",
            {"updater": GIVEN["updater"], "zipapp": f"{paths.IMAGE_SHARE}/../x"},
        ),
        # Opened from Sync's own image alone, by digest.
        ("create", {"image": CADDY}),
        (
            "bootstrap",
            {"name": GIVEN["name"], "image": IMAGE, "yaml": "/etc/shadow"},
        ),
    ],
)
def test_a_value_out_of_its_form_is_never_written_or_held(name, fields):
    with pytest.raises(ValueError, match="not a valid"):
        calls.argv(name, **fields)
    near = {key: value or "" for key, value in fields.items()}
    near = {**GIVEN, **near}
    words = (calls.FIELD.sub(lambda f: near[f[1]], word) for word in calls.CALLS[name])
    assert not calls.holds(tuple(words))


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("remove", {}),
        ("migrate", {"image": IMAGE}),
        ("maintenance off", {"reason": "why"}),
        ("pull", {"pinned": IMAGE, "image": IMAGE}),
        ("pull", {"digest": IMAGE}),
    ],
)
def test_a_call_is_given_exactly_its_own_fields(name, fields):
    with pytest.raises(ValueError, match="its fields are"):
        calls.argv(name, **fields)


def test_either_image_of_a_release_may_be_pulled():
    for image in (IMAGE, CADDY, CADDY.replace(":2.", ":3.")):
        assert calls.holds(calls.argv("pull", pinned=image))
        assert calls.holds(calls.argv("image exists", pinned=image))
    assert release.CADDY_IMAGE.fullmatch(CADDY)


def test_each_calls_limit_is_its_own():
    # The deployment plan's "The time limits of the hooks that wait" adds
    # them up: an hour for an image, half of one for a one-off that works.
    seen = {}

    def run(call):
        seen[call.what] = call.limit

    for name in calls.CALLS:
        fields = set(calls.FIELD.findall(" ".join(calls.CALLS[name])))
        calls.result(run, name, name, **{field: GIVEN[field] for field in fields})
    assert {name: limit for name, limit in seen.items() if limit != 60} == {
        "pull": 3600,
        "backup": 1800,
        "restore": 1800,
        "restore check": 1800,
        "snapshot check": 1800,
        "migrate": 1800,
        "collectstatic": 1800,
        "wait down": 90,
        "wait healthy": 930,
        "remove image": 120,
        "drain": 120,
        "drain theirs": 120,
        "health again": 125,
    }
    # The host command says how long a killed run's call may hold the lock, and
    # takes the two from where it can read them.
    assert max(calls.LIMITS.values()) == oneoff.PULL_LIMIT
    assert calls.LIMITS["wait healthy"] == oneoff.START_LIMIT


def test_the_host_commands_holder_takes_none_of_the_updaters_calls():
    # Each tool's holder accepts its own flow's calls: of these, only the
    # removal of a one-off is the host command's too.
    host = SyncHost()
    host.plant_dir(paths.STATE_DIR, mode=0o700)
    fields = {"release": "sync-v1.2.3", "version": "1.2.3", "sync_image": IMAGE}
    host.plant(paths.STATE, json.dumps(fields).encode() + b"\n")
    accepted = {n for n in calls.CALLS if command.flow_holds(filled(n), host.durable())}
    assert accepted == {"remove"}


def test_the_calls_outside_the_table_are_written_as_the_table_has_them():
    # ``oneoff``'s own builders, which the hooks run held too.
    made = []

    def run(call):
        made.append(call.argv)
        raise oneoff.OneOffError("seen")

    for ask in (
        lambda: oneoff.remove(run, GIVEN["name"]),
        lambda: oneoff.listing(run),
        lambda: oneoff.image_exists(run, IMAGE),
    ):
        with pytest.raises(oneoff.OneOffError, match="seen"):
            ask()
    assert made[0] == filled("remove") and made[1] == filled("one-offs")
    assert made[2] == calls.argv("image exists", pinned=IMAGE)


def test_what_each_call_asks_the_image_is_the_specs_contract():
    # Long-lived: a later updater asks these of this release, as the
    # deployment spec's table has them.
    asked = {}
    for name in calls.CALLS.keys() - {"create", "network"}:  # These run nothing.
        fields = {
            "maintenance on": {"reason": "[REASON]"},
            "maintenance on stopped": {"reason": "REASON"},
        }.get(name, {})
        if calls.CONTAINER in calls.CALLS[name] or "<image>" in calls.CALLS[name]:
            words = calls.inside(name, **fields)
            entry = () if calls.CONTAINER in calls.CALLS[name] else ("parishkit-sync",)
            asked[name] = " ".join((*entry, *words))
    health = "python3 -m parishkit.sync.healthcheck"
    assert asked == {
        "maintenance on": "parishkit-sync maintenance on [REASON]",
        "maintenance off": "parishkit-sync maintenance off",
        "maintenance on stopped": "parishkit-sync maintenance on --keep REASON",
        "maintenance off stopped": "parishkit-sync maintenance off",
        "health": f"{health} --json",
        "idle": f"{health} --idle",
        "flag": "parishkit-sync maintenance reason",
        "backup": "parishkit-sync backup --keep-sessions "
        f"{paths.IMAGE_BACKUP / paths.DATABASE}",
        "restore": f"parishkit-sync restore {paths.IMAGE_RESTORE / paths.DATABASE}",
        "restore check": "parishkit-sync restore --check "
        f"{paths.IMAGE_RESTORE / paths.DATABASE}",
        "snapshot check": "parishkit-sync restore --check "
        f"{paths.IMAGE_RESTORE / paths.DATABASE}",
        "migrate": "parishkit-sync migrate",
        "schema": "parishkit-sync schema-fingerprint",
        "check database": "parishkit-sync check-database",
        "collectstatic": "parishkit-sync collectstatic --noinput",
        "bootstrap": "parishkit-sync bootstrap",
        "host event": "parishkit-sync host-event",
    }
    spec = (ROOT / SPEC).read_text()
    section = spec.split("## The image's commands for the host\n")[1].split("\n## ")[0]
    commands = re.findall(r"^\| `((?:parishkit-sync|python3) [^`]+)` \|", section, re.M)
    assert sorted(commands) == sorted(set(asked.values()))


@pytest.mark.parametrize(
    "answer",
    [
        "*** in database main ***\nTree 5 page 9: btreeInitPage() returns error",
        "row 1 missing from index x",
    ],
)
def test_why_a_backup_is_refused_reaches_the_person(answer):
    # The tools show one line of what the image wrote, if it begins as one of its own.
    class Copy:
        def execute(self, _):
            return SimpleNamespace(fetchone=lambda: (answer,))

    with pytest.raises(dbcopy.CopyError) as refused:
        dbcopy.usable(Copy(), dbcopy.Release(frozenset(), {}))
    wrote = f"CommandError: {refused.value}\n".encode()
    ended = SimpleNamespace(status=1, timed_out=False, overflowed=False)
    said = failed.words(SimpleNamespace(output=wrote, ended=ended), "it")
    assert answer.splitlines()[-1] in said and "Nothing was changed." in said


def test_the_statuses_of_a_database_that_does_not_fit_are_in_the_contract():
    spec = (ROOT / SPEC).read_text()
    ours = (calls.NEWER, calls.MIGRATE_FIRST)
    assert ours == (flag.NEWER, flag.MIGRATE_FIRST)
    assert restore.NEWER == calls.NEWER
    for status, says in (
        (calls.NEWER, "The database, or for `restore` the backup, is of a newer"),
        # Each says one thing: a tool that waits for the one would wait for ever
        # for the other.
        (calls.NOT_YET, "`--idle`: not yet, steps run | Waits and asks again |"),
        (calls.MIGRATE_FIRST, "The database lacks migrations of this release. "),
    ):
        (row,) = re.findall(rf"^\| {status} \| (.*)$", spec, re.M)
        assert row.startswith(says)
    # A tool may be built from the sentences too.
    newer, first = ours
    text = " ".join(spec.split())
    for sentence in (
        f"It gives 0, {newer} or {first}, or {flag.FAILED} if the database can't be",
        f"The database of a newer release it refuses ({newer}).",
        f"right before it begins, and ends with {newer}. One that lacks migrations of "
        f"this release is refused too, with {first}, but for `migrate`",
    ):
        assert sentence in text
    # Podman's own are from 125 up, a shell's too; and a signal's from 128.
    assert len({0, 1, 2, calls.NOT_YET, calls.UNKNOWN, *ours}) == 7
    assert max(ours) < 125


def test_a_persons_help_is_the_same_page_in_the_image_and_on_the_host():
    # The two share no code.
    assert startcheck.HELP == state.HELP


def test_the_look_at_syncs_own_copy_is_the_look_at_roots():
    # But for the directory. What the updater learns before a change then holds
    # when it goes back.
    own, roots = calls.CALLS["snapshot check"], calls.CALLS["restore check"]
    swapped = [
        word.replace(str(paths.SNAPSHOT_WORK), str(paths.RESTORING)) for word in own
    ]
    assert tuple(swapped) == roots and own != roots


def test_no_call_needs_a_terminal_or_an_answer():
    # A held call has neither a terminal nor an input, so one that asks a
    # question works only where nothing is to be asked: collectstatic on its
    # first day. Only the event's one-off reads, from the file bash opens.
    for name, arguments in calls.CALLS.items():
        assert not {"--tty", "-t", "-it", "-i"} & set(arguments)
        assert ("--interactive" in arguments) is (oneoff.READ in arguments), name
    assert calls.CALLS["collectstatic"][-1] == "--noinput"


def test_the_images_smoke_test_takes_its_commands_from_the_table():
    # It cannot then pass on words the hooks do not use. What fills a volume
    # runs twice, as it does at an update.
    assert "calls.inside(sys.argv[1], table=table, **fields)" in SMOKE
    assert "table = {**calls.CALLS, **install_config.CALLS}" in SMOKE
    assert not set(calls.CALLS) & set(install_config.CALLS)
    # The mount is at the word that the first key's call gives for the keyring.
    (kept,) = [
        word for word in calls.CALLS["backup"] if word.startswith(str(paths.STATE_DIR))
    ]
    assert kept == f"{paths.SNAPSHOT_WORK}:{paths.IMAGE_BACKUP}"
    backup = f'one_off backup -v "$WORK/first/backup:{paths.IMAGE_BACKUP}" >/dev/null'
    assert f"\n{backup}\n" in SMOKE
    assert f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro" in calls.CALLS["restore"]
    mount = f'"$WORK/first/backup:{paths.IMAGE_RESTORE}:ro"'
    assert f"\none_off restore -v {mount} >/dev/null\n" in SMOKE
    # The look comes first. The first release must have it: it is the one that a
    # server goes back to, and only its own image can tell a newer database.
    assert f"\none_off restore-check -v {mount} >/dev/null\n" in SMOKE
    looks, puts = calls.CALLS["restore check"], calls.CALLS["restore"]
    # It cannot write Sync's data, here and there.
    data = f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"
    assert f"{data}:ro" in looks and data in puts
    plain = [data if word == f"{data}:ro" else word for word in looks]
    assert tuple(word for word in plain if word != "--check") == puts
    assert f'-v "$TAG-data:{paths.IMAGE_DATA}"\n' in SMOKE
    only = f'mounts=("${{mounts[@]/%":{paths.IMAGE_DATA}"/:{paths.IMAGE_DATA}:ro}}")'
    assert f'[ "$command" != restore-check ] || {only}\n' in SMOKE
    # It changed nothing: the same event is not new after it, but after the restore.
    check, puts_back = (
        SMOKE.index("\none_off restore-check"),
        SMOKE.index("\none_off restore -v"),
    )
    assert "\nevent back false\n" in SMOKE[check : puts_back + 1]
    assert SMOKE[puts_back:].split("\n")[2] == "event back true"
    words = calls.inside("create key", table=install_config.CALLS)
    assert words == ("--keyring-dir", str(paths.KEYRING), "create-key")
    assert '-v "$WORK/first/new:${WORDS[1]}:rw"' in SMOKE
    lines = [line.strip() for line in SMOKE.splitlines()]
    for twice in ("one_off migrate >/dev/null", "one_off collectstatic >/dev/null"):
        assert lines.count(twice) == 2
    # The schema is read while Sync is down, and while it runs.
    started = lines.index(
        'log "ok: /health answered through HTTPS after $((SECONDS - start))s"'
    )
    assert lines.index("SCHEMA=$(one_off schema)") < started
    assert lines.index("got=$(one_off schema)") > started
    # So is the question whether the database fits.
    asks = "one_off check-database >/dev/null"
    asked = [at for at, line in enumerate(lines) if line == asks]
    assert len(asked) == 2 and asked[0] < started < asked[1]
    for once in (
        '"maintenance on" reason="Smoke test"',
        'answers "Smoke test" flag',
        'asked "maintenance on stopped" reason="$reason"',
        'answers "Before it starts" flag',
        'answers \'{"format": 1, "maintenance": false, "changed": true}\' '
        '"maintenance off"',
        "asked idle",
        "idle",
        "got=$(one_off bootstrap)",
        "asked health",
        'asked "create key"',
        'got=$(one_off host-event --interactive <"$WORK/event.json")',
    ):
        assert lines.count(once) == 1, once


def test_one_offs_mount_what_the_smoke_test_mounts():
    (body,) = re.findall(r"^SYNC_MOUNTS=\((.*?)^\)", SMOKE, re.M | re.S)
    smoke = [word.split(":", 1)[1] for word in shlex.split(body) if word != "-v"]
    for name in (
        *("migrate", "collectstatic", "host event"),
        *("maintenance on stopped", "maintenance off stopped"),
    ):
        argv = filled(name)
        mounted = [argv[at + 1] for at, word in enumerate(argv) if word == "--volume"]
        assert [mount.split(":", 1)[1] for mount in mounted] == smoke
        assert not [mount for mount in mounted if str(paths.KEYRING) in mount]
        assert argv[argv.index("--network") + 1] == "none"
    # What only reads the database has no static files, and cannot write the settings.
    for name in ("schema", "check database"):
        argv = filled(name)
        mounted = [argv[at + 1] for at, word in enumerate(argv) if word == "--volume"]
        assert [mount.split(":", 1)[1] for mount in mounted] == [smoke[0], smoke[2]]
    # And what the contract tells a later updater's author.
    spec = (ROOT / SPEC).read_text()
    section = spec.split("## The image's commands for the host\n")[1].split("\n## ")[0]
    text = " ".join(section.split())
    for volume, place in (
        (f"`{oneoff.DATA_VOLUME}`", paths.IMAGE_DATA),
        (f"`{oneoff.STATIC_VOLUME}`", paths.IMAGE_STATIC),
        ("`sync.yaml`", paths.IMAGE_SYNC_YAML),
    ):
        assert re.search(rf"{re.escape(volume)},? at `{re.escape(str(place))}`", text)
    assert f"{calls.LIMITS['migrate']:,.0f} s |" in text
    assert f"| {oneoff.CALL_LIMIT:.0f} s: it waits" in text


def test_the_statuses_are_the_images():
    # Read, not imported: the image's code and the host's share nothing.
    source = ROOT / "src/parishkit/sync"
    health = (source / "healthcheck.py").read_text()
    assert f"NO_ANSWER, USAGE, NOT_YET = 1, 2, {calls.NOT_YET}\n" in health
    flag = (source / "maintenance_flag.py").read_text()
    assert f"DONE, FAILED, USAGE, UNKNOWN = 0, 1, 2, {calls.UNKNOWN}\n" in flag


# The one-offs (R-OTH-1, R-PROC-10).


@pytest.fixture
def host():
    made = SyncHost()
    made.podman.images.add(IMAGE)
    return made


def migrated(host):
    """A migrate in a run's first one-off."""
    return calls.OneOffs(RUN_ID).result(host.run, "migrate", "a step", image=IMAGE)


def test_a_clean_one_off_is_named_by_the_run_and_needs_no_removal(host):
    # One object for the run: two hooks, each with a run of its own, give no
    # name twice.
    one_offs = calls.OneOffs(RUN_ID)
    for name in ("migrate", "collectstatic"):
        ended = one_offs.result(
            lambda call: host.run(call), name, "a step", image=IMAGE
        )
        assert ended.ended.status == 0
    assert [made[0] for made in host.podman.started] == [
        f"parishkit-sync-run-1-{RUN_ID}",
        f"parishkit-sync-run-2-{RUN_ID}",
    ]
    assert [argv[0] for argv in host.podman.calls] == ["run", "run"]
    assert host.calls[0].limit == 1800


@pytest.mark.parametrize("outcome", [Outcome(1), Outcome(137, leaves=True)])
def test_a_one_off_that_did_not_end_cleanly_is_removed_by_its_name(host, outcome):
    host.podman.outcomes.append(outcome)
    ended = migrated(host)
    assert ended.ended.status == outcome.status
    assert host.podman.calls[-1] == ("rm", "--force", GIVEN["name"])
    assert host.podman.containers == {}


def test_a_one_off_whose_call_raised_is_removed_and_the_error_kept(host):
    host.podman.outcomes.append(Outcome(raises=OSError("no output file"), leaves=True))
    with pytest.raises(OSError, match="no output file"):
        migrated(host)
    assert host.podman.containers == {}


@pytest.mark.parametrize("error", [Interrupted(15), Unfinished("a step")])
def test_after_a_signal_nothing_more_is_started(host, error):
    host.podman.outcomes.append(Outcome(raises=error, leaves=True))
    with pytest.raises(type(error)):
        migrated(host)
    assert [argv[0] for argv in host.podman.calls] == ["run"]


def test_a_container_that_has_the_name_is_left_as_it_is(host):
    host.podman.containers[GIVEN["name"]] = Container("another's")
    with pytest.raises(HookFailed, match="It is left as it is"):
        migrated(host)
    assert GIVEN["name"] in host.podman.containers


def test_a_removal_that_fails_names_the_one_off_and_the_way_out(host):
    host.podman.outcomes.append(Outcome(1, leaves=True))
    host.podman.scripted["rm"] = [Outcome(125)]
    with pytest.raises(HookFailed, match=f"sudo podman rm --force {GIVEN['name']}"):
        migrated(host)


# bash, which only opens the file a one-off reads, or asks after Sync's services.
NOT_SERVICES = (
    *("ssh.service", "*", "parishkit-sync*.service", "$(reboot).service"),
    *("--root=/x parishkit-sync.service", "parishkit-sync.service ssh.service"),
    *("parishkit-sync.service\nssh.service", "parishkit-sync.service\n"),
    " ".join(["parishkit-sync.service"] * (oneoff.MOST_SERVICES + 1)),
)


def test_an_events_one_off_reads_its_file_and_nothing_else_through_bash():
    argv = filled("host event")
    assert argv[:5] == (*oneoff.READING, str(paths.EVENT))
    assert argv[5:7] == (str(paths.PODMAN), "run") and "--interactive" in argv
    assert state.by_digest(argv[-2])


@pytest.mark.parametrize(
    "argv",
    [
        ("/usr/bin/bash", "-c", "true"),
        ("/usr/bin/bash", "-c", oneoff.READ, "bash", "/x"),
        (*oneoff.READING, "/x", "/usr/bin/true"),
        (*oneoff.READING, "/x", "/usr/bin/podman", "run", IMAGE),
        (*oneoff.READING, "/x", "/tmp/podman", "ps"),
        (*oneoff.DRY_RUN, "/usr/bin/true", "/x"),
        (*oneoff.DRY_RUN, str(paths.GENERATOR), "/x", "more"),
        (*oneoff.SYSTEMCTL_ALL, "disable", "parishkit-sync.service"),
        (*oneoff.SYSTEMCTL_ALL, "stop"),
        (*oneoff.WAITS["up"], "parishkit-sync.service", "more"),
        # The shell splits the last argument, so only Sync's services may be in it.
        *((*oneoff.SYSTEMCTL_ALL, "stop", services) for services in NOT_SERVICES),
        *((*oneoff.WAITS["down"], services) for services in NOT_SERVICES),
        *((*oneoff.NOT_ACTIVE, services) for services in NOT_SERVICES),
        (*oneoff.WAITS["up"][:4], "/usr/bin/true", "/x", "/y", "a.service"),
        ("/bin/bash", *oneoff.READING[1:], "/x", "/usr/bin/podman", "ps"),
    ],
)
def test_bash_may_run_nothing_but_a_podman_call_that_passes(argv):
    with pytest.raises(oneoff.Unsafe):
        oneoff.check(Call("x", argv, 5, 1))
