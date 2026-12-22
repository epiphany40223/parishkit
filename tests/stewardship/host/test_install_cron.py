"""The cron file of a Stewardship site's backups (tier L, #3677).

The file's text is a fixture, which ``test_database_layout.py`` runs through
the upgrade script's own look for such lines: no test here may start a
program. That cron itself takes the file is for a real server to show.
"""

import json
import re
from pathlib import Path

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakehost import FakeHost

from parishkit.hosttools import hooks, install
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.hooks import HookFailed
from parishkit.stewardship.host import install_cron, install_host, paths

REPOSITORY = Path(__file__).resolve().parents[3]
FIXTURES = REPOSITORY / "tests/stewardship/fixtures"
OURS = (FIXTURES / "installer-backup-cron.txt").read_bytes()
CRON = "/etc/cron.d/parishkit-stewardship"
STATE = {"root": str(paths.RUNTIME_ROOT), "project": install_host.PROJECT}
LOG = " >>/var/log/stewardship-backup.log 2>&1"
LINES = [line for line in OURS.decode().splitlines() if " root " in line]
WRITTEN = [
    "Stewardship's backups now start at 11:17 and 23:17 every day, by this "
    f"server's own clock ({CRON})."
]


def server():
    """A server with cron and nothing of ours."""
    host = FakeHost()
    host.plant_dir("/etc/cron.d")
    return host


def run(host, **state):
    """Run it as the hook will; return what the run was told."""
    notes = []
    context = hooks.Context(
        run_id="run-1",
        running=None,
        target=None,
        state={**STATE, **state},
        record=None,
        run=None,
        report=None,
        note=notes.append,
        store=host.durable(),
        clock=host.now,
    )
    try:
        install_cron.backups(context)
    finally:
        assert host.cut or not host._handles
    return notes


def test_a_missing_file_is_written_as_cron_wants_it_and_an_equal_one_is_left():
    host = server()
    assert run(host) == WRITTEN
    assert host.read(CRON) == OURS
    # Root's, and writable by nobody else, or cron ignores it.
    assert host.stat(CRON) == ("file", 0o644, 0, 0)
    before, done = host.snapshot(), len(host.operations)
    assert run(host) == []
    assert host.snapshot() == before
    looked = {"fs_lstat", "fs_open_read", "fs_read", "fs_close"}
    assert looked.issuperset(host.operation_names()[done:])


def test_a_repair_writes_a_missing_one_and_says_so():
    assert run(server(), release="stewardship-v1.30.0") == WRITTEN


@pytest.mark.parametrize("state", [{}, {"release": "stewardship-v1.30.0"}])
@pytest.mark.parametrize(
    ("there", "why"),
    [
        (re.sub(rb"(?m)^(?=[*1])", b"#", OURS), "its text is different"),
        (OURS.replace(b"17 11,23", b"30 1,13"), "its text is different"),
        (OURS + b"\n", "its text is different"),
        (OURS[:-1], "it is cut short"),
        (b"", "it is empty"),
    ],
    ids=["commented out", "other times", "one more line", "cut short", "empty"],
)
def test_a_different_file_is_left_alone_and_named(there, why, state):
    host = server()
    host.plant(CRON, there, mode=0o644)
    before = host.snapshot()
    (note,) = run(host, **state)
    assert host.snapshot() == before
    assert note.startswith(f"Warning: {CRON}, which starts Stewardship's backups, ")
    assert f"({why})" in note and "for a restore" in note
    assert f"(sudo mv {CRON} ~/)" in note
    assert note.isprintable()


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"mode": 0o664}, "users other than root may change it"),
        ({"mode": 0o644, "uid": 1000}, "it is not root's"),
    ],
)
def test_our_text_in_a_file_that_cron_would_not_read_is_named(change, why):
    host = server()
    host.plant(CRON, OURS, **change)
    (note,) = run(host)
    assert f"({why})" in note


def test_a_link_is_neither_followed_nor_replaced():
    host = server()
    host.plant("/etc/elsewhere", OURS, mode=0o644)
    host.plant_link(CRON, "/etc/elsewhere")
    before = host.snapshot()
    (note,) = run(host)
    assert "(it is not a plain file)" in note
    assert host.snapshot() == before


@pytest.mark.parametrize(
    ("plant", "words"),
    [
        (lambda host: None, "sudo apt-get install cron"),
        (lambda host: host.plant_dir("/etc/cron.d", 0o777), "ask for help"),
    ],
    ids=["no cron", "others may write"],
)
def test_nothing_is_written_where_cron_or_root_would_not_trust_it(plant, words):
    host = FakeHost()
    host.plant_dir("/etc")
    plant(host)
    before = host.snapshot()
    with pytest.raises(HookFailed) as failed:
        run(host)
    assert host.snapshot() == before
    text = str(failed.value)
    assert text.startswith("/etc/cron.d ") and words in text
    assert "so nothing starts Stewardship's backups" in text
    assert text.isprintable() and len(text) <= install.REASON
    assert failed.value.advice.endswith(".")


def test_a_run_killed_anywhere_leaves_no_half_file_that_cron_reads():
    whole = server()
    run(whole)
    assert len(whole.operations) > 3
    for at in range(len(whole.operations)):
        host = server()
        host.cut_at = at
        with pytest.raises(PowerCut):
            run(host)
        host = host.killed()
        for name in host.names("/etc/cron.d"):
            read = install_host.CRON_NAME.fullmatch(name)
            assert not read or host.read(f"/etc/cron.d/{name}") == OURS
            assert read or leftover_of(name) == paths.BACKUP_CRON.name
        run(host)
        assert host.read(CRON) == OURS


# What the text is held to.


def test_cron_reads_the_name_and_takes_every_line():
    assert str(paths.BACKUP_CRON) == CRON
    assert install_host.CRON_NAME.fullmatch(paths.BACKUP_CRON.name)
    assert paths.BACKUP_CRON in paths.WRITTEN_ATOMICALLY
    assert OURS.isascii() and OURS.endswith(b"\n") and b"%" not in OURS
    assert len(LINES) == 3
    for line in LINES:
        # Five fields and the user; Debian's cron takes 998 characters more.
        assert re.match(r"[0-9*/,]+ [0-9*/,]+ \* \* \* root docker ", line)
        assert len(line.split(" ", 6)[6]) <= 998
        assert line.endswith(LOG)


def test_the_backups_are_twelve_hours_apart_and_start_with_no_other_line():
    first, second = install_cron.HOURS
    assert second - first == 12
    assert install_cron.MINUTE % 5


def test_a_repair_names_the_sites_own_root_and_project():
    host = server()
    run(host, root="/srv/site", project="parish")
    text = host.read(CRON).decode()
    assert text == OURS.decode().replace("/opt/parishkit/", "/srv/site/").replace(
        "-p parishkit-stewardship ", "-p parish "
    )


@pytest.mark.parametrize("root", ["/srv/a b", "/srv/a%b", "/srv/$(x)", None])
def test_a_root_that_would_break_the_lines_writes_nothing(root):
    host = server()
    with pytest.raises(HookFailed, match="root"):
        run(host, root=root)
    assert host.names("/etc/cron.d") == []


def test_the_installers_own_look_for_a_sites_backups_finds_it():
    host = server()
    host.plant_dir("/var/spool/cron/crontabs")
    run(host)
    unknown = []
    assert install_host.crontabs(host.durable(), unknown) == [paths.BACKUP_CRON]
    assert unknown == []


def test_the_lines_are_the_backup_runbooks():
    """But for the runbook's own abbreviations, the user field, which a file
    in ``/etc/cron.d`` has, and the redirections."""
    text = (REPOSITORY / "docs/guides/stewardship-backup-runbook.md").read_text()
    compose = f"-f {STATE['root']}/config/services/compose.json -p {STATE['project']}"
    settings = f"{STATE['root']}/config/services/backup-worker.yaml"
    found = []
    for line in re.findall(
        r"(?m)^(?:\*/5 \* \* \* \* )?docker compose \.\.\. .*", text
    ):
        line = line.replace("...", compose).replace("SERVICE_CONFIG", settings)
        found.append(line.replace("* docker", "* root docker"))
    scheduled, *others = [line.removesuffix(LOG) for line in LINES]
    assert scheduled.startswith("17 11,23 * * * root ")
    for line in (scheduled.removeprefix("17 11,23 * * * root "), *others):
        assert found.count(line) == 1, line


def test_every_service_option_and_path_is_the_sites_own():
    golden = json.loads((FIXTURES / "production-compose.golden.json").read_text())
    assert golden["name"] == STATE["project"]
    words = [line.removesuffix(LOG).split()[6:] for line in LINES]
    ran = [each[each.index("run") + 1 :] for each in words]
    assert ran[0] == ["--rm", "backup-worker"]
    assert ran[2] == ["--rm", "-T", "backup-uploader"]
    # The request mode is the service's own command and one option more.
    command, *config = golden["services"]["backup-worker"]["command"]
    assert ran[1] == ["--rm", "backup-worker", command, "--request", *config]
    assert golden["services"]["backup-uploader"]["command"][0] == "upload"
    source = REPOSITORY / "src/parishkit/stewardship"
    assert '"--request",' in (source / "cli.py").read_text()
    # The Compose file is one that provisioning writes, beside the settings,
    # and that each update writes again.
    settings, compose = Path(config[-1]), Path(words[0][3])
    assert compose.parent == settings.parent
    provisioning = (source / "runtime_provisioning.py").read_text()
    assert f'("configured", "{compose.name}")' in provisioning
    assert "topologies[layout.service_directory / filename]" in provisioning
    retarget = (source / "runtime_retarget.py").read_text()
    assert f'TOPOLOGIES = ("{compose.name}", ' in retarget
    script = (REPOSITORY / "tools/stewardship-upgrade-host.sh").read_text()
    log = paths.BACKUP_LOG
    assert f"logdir=${{STEWARDSHIP_LOG_DIR:-{log.parent}}}\n" in script
    assert f'>>"$logdir/{log.name}"' in script
