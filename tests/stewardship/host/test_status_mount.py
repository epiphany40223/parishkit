"""The updater and the portal agree on the status file (#3553; HT-R-031)
and on where the update policy is (#3214; P-9).

The portal may not import the updater's code, so ``update_status`` repeats
where the file is and what form it has. And the host half of the upgrade,
a shell script, makes both directories before web is ever given them, as
the installer does. Nothing else would notice one of them moving without
the others.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hosttools import test_timer
from hosttools.fakeproduct import FILES, NEWER, RUNNING, RUNS, TARGET, Machine

from parishkit.hosttools import engine, platforms, policy, statefiles
from parishkit.hosttools.supervise import Interrupted
from parishkit.stewardship import runtime_paths, update_policy, update_status
from parishkit.stewardship.host import install_server, paths, update

from ..test_update_health import FAILED, STOPPED, watched

ROOT = Path(__file__).resolve().parents[3]
UPGRADE = ROOT / "tools" / "stewardship-upgrade-host.sh"


def test_the_portal_reads_the_file_the_updater_writes():
    assert str(update_status.DIRECTORY) == str(paths.FILES.status_dir)
    assert str(update_status.FILE) == str(paths.FILES.status)
    assert update_status.FORMAT == statefiles.STATUS_FORMAT
    assert set(policy.WEEKDAYS) == update_status.WEEKDAYS
    assert update_status.EVERY_DAY == policy.EVERY_DAY
    assert update_status.WENT_BACK == engine.WENT_BACK
    assert update_status.TIME == "%Y-%m-%dT%H:%M:%SZ"


def test_the_mounted_directory_holds_the_status_file_alone():
    """Not the state, the records of a change and a hand-off, or a lock."""
    files = paths.FILES
    locks = [paths.DEPLOYMENT_LOCK, paths.INTENT_LOCK, paths.COMMAND_LOCK]
    others = [files.state, files.changing, files.handoff, *locks]
    assert files.status.parent == files.status_dir
    for path in others:
        assert files.status_dir not in path.parents, path


def test_the_portals_group_may_read_it():
    assert paths.STATUS_GID == runtime_paths.APPLICATION_GID
    assert update.parts("1.2.3").module.status_gid == paths.STATUS_GID


def test_the_policy_file_may_be_the_account_the_portal_runs_as():
    assert paths.ACCOUNT_UID == runtime_paths.APPLICATION_UID
    assert update.parts("1.2.3").policy.owners == (0, paths.ACCOUNT_UID)


def test_the_upgrade_makes_the_directory_as_the_updater_does():
    text = UPGRADE.read_text()
    assert re.findall(r"^updater_dir=(.*)$", text, re.M) == [str(paths.STATE_DIR)]
    mode = f"{statefiles.GROUP_DIRECTORY:04o}"
    made = f'install -d -o 0 -g {paths.STATUS_GID} -m {mode} "$updater_dir/status"'
    assert text.count(f"\n{made}\n") == 1


def test_all_agree_on_the_policys_directory():
    """The updater reads its file where the portal's container may write, and
    the script gives it and its parent the owners and modes that the
    installer does."""
    place = update.parts("1.2.3").policy.path
    assert place.parent == paths.POLICY_DIR
    assert str(update_policy.DIRECTORY) == str(paths.POLICY_DIR)
    account = (runtime_paths.APPLICATION_UID, runtime_paths.APPLICATION_GID)
    assert install_server.POLICY["policy"] == (paths.POLICY_DIR, *account, 0o755)
    parent = (paths.POLICY_DIR.parent, 0, 0, 0o700)
    assert install_server.POLICY["policy parent"] == parent
    text = UPGRADE.read_text()
    assert re.findall(r"^policy_dir=(.*)$", text, re.M) == [str(paths.POLICY_DIR)]
    for name, shown in (
        ("policy parent", "${policy_dir%/*}"),
        ("policy", "$policy_dir"),
    ):
        program, *options, _ = install_server.CALLS[name]
        assert program == str(paths.INSTALL)
        made = " ".join(("install", *options, f'"{shown}"'))
        assert text.count(f"\n{made}\n") == 1


def test_the_upgrade_does_nothing_else_as_root_where_web_may_write():
    """#3214: web could put a link at any name in it, so no line of the script
    names one, or anything reached through the directory's own name."""
    text = UPGRADE.read_text()
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    named = [line.strip() for line in code if "policy_dir" in line]
    assert named == [
        "policy_dir=/etc/parishkit-stewardship/policy",
        'real_folder "${policy_dir%/*}"',
        'install -d -o 0 -g 0 -m 00700 "${policy_dir%/*}"',
        'real_folder "$policy_dir"',
        'install -d -o 10001 -g 10001 -m 00755 "$policy_dir"',
    ]
    assert sum("/etc/parishkit-stewardship" in line for line in code) == 1


@pytest.fixture
def example(monkeypatch):
    """Have the portal run, and read, the engine's fake product's releases,
    which have tags of their own."""
    tags = update_status.RELEASE.pattern.replace("stewardship", "example")
    monkeypatch.setattr(update_status, "RELEASE", re.compile(tags))
    monkeypatch.setattr(update_status, "VERSION", RUNNING.version)


@pytest.fixture
def run(tmp_path, example):
    """Run the shared engine over one fake host, a quarter of an hour after
    the last time, with the hooks named in ``stops`` failing, and read its
    status file as Home does."""
    machine, path = Machine(), tmp_path / "update-status.json"

    def once(*stops, **options):
        machine.product.raises = {name: engine.HookFailed("not now") for name in stops}
        machine.host.wall.now += 900
        machine.update(gid=paths.STATUS_GID, **options)
        path.write_bytes(machine.host.read(FILES.status))
        checked = json.loads(path.read_bytes())["last_check"]["time"]
        return update_status.read(datetime.fromisoformat(checked), path)

    once.machine, once.path = machine, path
    return once


def test_the_portal_understands_an_update(run):
    """Refused, and abandoned and undone: not updates. Then one that fails and
    is rolled back, which later checks, with nothing to install, a busy site
    or a refusal, still tell of; then the same release, installed."""
    for stop in ("preflight", "backup"):
        found = run(stop)
        assert (found.state, found.updated) == ("known", None)
        assert found.trouble == ("stopped", found.checked, None, None, False)
    failed = run("health")
    assert (failed.updated, failed.done) == (failed.checked, False)
    assert failed.trouble == ("failed", failed.checked, "1.1.0", "health", False)
    for stops, options in (((), {"target": RUNNING}), (("barrier_on",), {})):
        found = run(*stops, **options)
        assert found.checked > failed.checked
        assert (found.updated, found.trouble) == (failed.updated, failed.trouble)
    # Home's line is then the refusal; the alert still sees the failure.
    found = run("preflight")
    stopped = ("stopped", found.checked, None, None, False)
    assert found.troubles == (stopped, failed.trouble)
    found = run()
    assert (found.updated, found.done, found.trouble) == (found.checked, True, None)


def test_the_portal_understands_a_held_site(run):
    """Rolling back fails: held now, and at every later check."""
    held = run("health", "rollback")
    later = run()
    for found in (held, later):
        held_trouble = ("held", None, None, None, False)
        assert (found.trouble, found.done) == (held_trouble, False)
        assert found.updated == held.checked


def kept(run, monkeypatch, version):
    """What System logs would keep of the file as it is now (#3214), read by a
    site that runs ``version``: each run's kind, versions and step."""
    monkeypatch.setattr(update_status, "VERSION", version)
    checked = json.loads(run.path.read_bytes())["last_check"]["time"]
    found = update_status.runs(datetime.fromisoformat(checked), run.path)
    return [(each.kind, each.before, each.after, each.step) for each in found]


def test_system_logs_understands_each_run(run, monkeypatch):
    """The real updater's words for each: stopped, undone, installed, gone back."""
    old, new = RUNNING.version, TARGET.version
    run("backup")
    assert kept(run, monkeypatch, old) == [("stopped", None, new, None)]
    run("health")
    assert kept(run, monkeypatch, old) == [("rolled_back", old, new, "health")]
    run()
    assert kept(run, monkeypatch, new) == [("installed", old, new, None)]
    run(target=TARGET)
    assert kept(run, monkeypatch, new) == [("installed", old, new, None)]
    recorded(run, RUNNING)
    assert kept(run, monkeypatch, old) == [("went_back", new, old, None)]


def test_system_logs_understands_a_held_site(run, monkeypatch):
    """The failure itself, then beside it a check that is refused; and the
    failure alone once a person put the old release back."""
    old, new = RUNNING.version, TARGET.version
    held = ("unsettled", old, new, "health")
    run("health", "rollback")
    assert kept(run, monkeypatch, old) == [held]
    run()
    assert [kind for kind, *_ in kept(run, monkeypatch, old)] == ["unsettled"] * 2
    recorded(run, RUNNING)
    assert kept(run, monkeypatch, old) == [("failed", old, new, "health")]


def recorded(run, release):
    """What the portal reads once a person put ``release`` in place by hand
    and ran ``--record-running``."""
    run.machine.host.plant(RUNS, release.image.encode())
    return run(kind=engine.RECORD)


@pytest.mark.parametrize("unfinished", [False, True])
def test_the_portal_understands_a_persons_rollback(run, unfinished):
    """#3835: an update that went in, or one that failed and could not be
    undone; then the old release put back by hand and recorded.
    Only the second is a failure."""
    run(*(("health", "rollback") if unfinished else ()))
    found = recorded(run, RUNNING)
    if unfinished:
        assert [each.kind for each in found.troubles] == ["failed"]
        assert found.rolled_back is None
    else:
        assert found.troubles == ()
        assert found.rolled_back == (found.checked, "1.1.0")


@pytest.mark.parametrize("hook", ["quiesce", "backup"])
def test_a_retry_stopped_before_it_began_leaves_the_rollback_one(run, hook):
    """#3835: gone back from on purpose, then tried again with its name and
    stopped by hand, which changed nothing: still no failed update."""
    run()
    back = recorded(run, RUNNING).rolled_back

    def stop(context):
        raise Interrupted(2)

    run.machine.product.during[hook] = stop
    run()
    run.machine.product.during.clear()
    found = run(target=RUNNING)
    assert not found.done and found.updated > back.at
    assert (found.troubles, found.rolled_back) == ((), back)


def test_a_failed_update_recorded_as_running_is_over(run):
    """#3835: a person mended a failed update and recorded its release; going
    back from it later is a rollback on purpose, not that failure again."""
    assert run("health", "rollback").trouble.kind == "held"
    found = recorded(run, TARGET)
    assert (found.troubles, found.rolled_back) == ((), None)
    found = recorded(run, RUNNING)
    assert found.troubles == ()
    assert found.rolled_back == (found.checked, "1.1.0")


def test_the_settings_in_the_file_change_no_other_answer(tmp_path, example):
    """#3214: what the updater adds to ``policy`` is ``in_use`` and nothing
    else, so their absence, in an older updater's file, changes no other
    answer."""
    world, path = test_timer.machine(), tmp_path / "update-status.json"
    test_timer.timed(world, "2027-01-15T02:30-05:00")
    fields = json.loads(world.host.read(FILES.status))
    assert set(fields["policy"]) == set(statefiles.POLICY)
    now, found = datetime(2027, 1, 15, 8, tzinfo=UTC), []
    for names in (statefiles.POLICY, ("source", "said"), ()):
        used = {name: fields["policy"][name] for name in names}
        path.write_text(json.dumps({**fields, "policy": used}))
        found.append(update_status.read(now, path))
    assert found[0].state == "known" and found[0].in_use is not None
    assert found[0]._replace(in_use=None) == found[1] == found[2]


class Nights:
    """A server whose timer fires every quarter of an hour, the worker
    reading after each firing what it wrote: ``site`` keeps the alerts and
    ``world`` is the updater's fake host. The window is 02:00 to 05:00 in
    New York, and the first firing at noon on 2027-01-14."""

    def __init__(self, site):
        self.site, self.world = site, test_timer.machine()
        site.now = datetime(2027, 1, 14, 17, tzinfo=UTC)

    def pass_by(self, count=1):
        """``count`` days, noon to noon; the notices sent, each its alert,
        what it says and its hour in New York."""
        self.site.notices = []
        for _ in range(count * 96):
            test_timer.timed(self.world, self.site.now.isoformat())
            self.site.path.write_bytes(self.world.host.read(FILES.status))
            self.site.look()
            self.site.now += timedelta(minutes=15)
        zone = timedelta(hours=-5)
        return [(k, what, f"{at + zone:%d %H:%M}") for k, what, at in self.site.notices]

    def troubles(self):
        """The kinds of trouble Home and the alerts read now."""
        found = update_status.read(self.site.now, self.site.path)
        return [trouble.kind for trouble in found.troubles]


@pytest.fixture
def nights(tmp_path, monkeypatch, example):
    """``Nights`` over the portal's real reading and alert rules."""
    return Nights(watched(tmp_path / "update-status.json", monkeypatch))


def stop(world, how):
    """Have each update of ``world`` refused by ``preflight``, or abandoned
    by a backup that fails."""
    if how == "refused":
        world.product.returns["preflight"] = ["no uploader line"]
    else:
        world.product.raises["backup"] = engine.HookFailed("no space left")


@pytest.mark.parametrize("how", ["refused", "abandoned"])
def test_an_update_stopped_night_after_night_alerts_until_one_works(nights, how):
    """#3574: the firings between, which check nothing, leave the trouble as
    it was, so the second night's alerts. The checks themselves work, so the
    alert that they stopped stays quiet."""
    stop(nights.world, how)
    assert nights.pass_by() == []
    assert nights.troubles() == ["stopped"]
    assert nights.pass_by() == [(FAILED, "escalated", "16 02:00")]
    assert nights.pass_by(2) == [
        (FAILED, "repeated", "17 02:00"),
        (FAILED, "repeated", "18 02:00"),
    ]
    nights.world.product.returns["preflight"] = []
    nights.world.product.raises.clear()
    assert nights.pass_by() == [(FAILED, "resolved", "19 02:00")]
    assert nights.troubles() == [] and not nights.site.rows


@pytest.mark.parametrize("how", ["refused", "abandoned"])
def test_one_bad_night_before_a_good_one_writes_to_nobody(nights, how):
    stop(nights.world, how)
    assert nights.pass_by() == []
    nights.world.product.returns["preflight"] = []
    nights.world.product.raises.clear()
    assert nights.pass_by() == [] and not nights.site.rows


def test_a_busy_firing_each_night_does_not_hide_updates_that_fail(nights):
    """Review C P2-3: busy at 02:00, and the update then undone at 02:15."""
    product = nights.world.product

    def first(context):
        """The site busy at each window's first firing alone."""
        at = nights.site.now - timedelta(hours=5)
        product.returns["busy"] = ["a task"] if at.minute == 0 else []

    product.during["busy"] = first
    stop(nights.world, "abandoned")
    assert nights.pass_by() == []
    assert nights.troubles() == ["stopped"]
    assert nights.pass_by(2) == [
        (FAILED, "escalated", "16 02:15"),
        (FAILED, "repeated", "17 02:15"),
    ]
    # Review A P3-1: each night's last decisive firing was the abandoned
    # update, not a busy one, so three such nights are no update put off.
    assert nights.troubles() == ["stopped"]


def test_three_nights_put_off_as_busy_alert_once_the_third_window_ends(nights):
    """*Proposed, #3628* (the Administrator's answer 2 on #3622): busy at
    every firing. Two nights alert nobody; the third alerts when its window
    has closed, and Home says so. The first update that goes in ends it."""
    nights.world.product.returns["busy"] = ["a send"]
    assert nights.pass_by(2) == []
    assert nights.troubles() == []
    assert nights.pass_by() == [(FAILED, "opened", "17 05:00")]
    assert nights.troubles() == ["put_off"]
    nights.world.product.returns["busy"] = []
    assert nights.pass_by() == [(FAILED, "resolved", "18 02:00")]
    assert nights.troubles() == [] and not nights.site.rows


def test_no_answer_from_the_busy_check_alerts_the_next_night(nights):
    """*Proposed, #3628* (answer 3 on #3622): each firing is put off and the
    next tries again; still no answer the next night, it alerts. The first
    check that answers ends it, and the update goes in."""
    nights.world.product.returns["busy"] = None
    assert nights.pass_by() == []
    assert nights.troubles() == []
    assert nights.pass_by() == [(FAILED, "opened", "16 02:00")]
    assert nights.troubles() == ["unanswered"]
    nights.world.product.returns["busy"] = []
    assert nights.pass_by() == [(FAILED, "resolved", "17 02:00")]
    assert nights.troubles() == [] and not nights.site.rows


def test_no_answer_ends_once_a_night_finds_nothing_to_install(nights):
    """Review B P2-2: the release went in some other way, or was withdrawn,
    so no check asks ``busy`` again; finding nothing to install ends it."""
    nights.world.product.returns["busy"] = None
    assert nights.pass_by(2) == [(FAILED, "opened", "16 02:00")]
    nights.world.releases.resolve = lambda tag, running: running
    assert nights.pass_by() == [(FAILED, "resolved", "17 02:00")]
    assert nights.troubles() == [] and not nights.site.rows


def test_a_hold_after_the_alert_ends_it(nights):
    """Review A P2-2, the coordinator's decision (*Proposed, #3628*): with
    installing turned off once three busy nights alerted, the updater is
    not trying, so nothing is stuck, and the next firing ends the alert."""
    nights.world.product.returns["busy"] = ["a send"]
    assert nights.pass_by(3) == [(FAILED, "opened", "17 05:00")]
    place = test_timer.PLACE
    host = nights.world.host
    host.plant(place.path, test_timer.content(install=False), mode=0o644)
    assert nights.pass_by() == [(FAILED, "resolved", "17 12:00")]
    assert nights.troubles() == [] and not nights.site.rows


def test_a_stuck_update_beside_a_failed_release_is_told_a_day_on(nights):
    """Review A P2-1: an update to one release fails and is rolled back;
    a newer one is then offered and put off as busy at every firing. The
    failure is told once; the third busy night is told beside it."""
    world = nights.world
    world.product.raises["health"] = engine.HookFailed("not healthy")
    assert nights.pass_by() == [(FAILED, "opened", "15 02:00")]
    world.product.raises.clear()
    world.releases.resolve = lambda tag, running: NEWER
    world.product.returns["busy"] = ["a send"]
    assert nights.pass_by(2) == []
    assert nights.troubles() == ["failed"]
    assert nights.pass_by() == [(FAILED, "repeated", "18 05:00")]
    assert nights.troubles() == ["put_off", "failed"]


def test_a_failed_release_alone_newer_is_told_once(nights):
    """*Proposed, #3646*: rolled back by the updater, and nothing newer to
    install for five nights, which the product's resolution says by naming
    the running release. Home names the failure all along."""
    world = nights.world
    world.product.raises["health"] = engine.HookFailed("not healthy")
    assert nights.pass_by() == [(FAILED, "opened", "15 02:00")]
    world.product.raises.clear()
    world.releases.resolve = lambda tag, running: running
    for _ in range(5):
        assert nights.pass_by() == []
        assert nights.troubles() == ["failed"]


def test_a_weekly_server_alerts_once_of_what_was_put_right(nights):
    """Review C P3-1: cut short on a Thursday and not undone until Friday
    noon, the alert is not repeated each day until the next Friday's check."""
    place, host = test_timer.PLACE, nights.world.host
    host.plant(
        place.path, test_timer.content(cadence="weekly", weekday="friday"), mode=0o644
    )
    test_timer.cut_short(nights.world)
    nights.world.product.raises["barrier_off"] = engine.HookFailed("no start")
    assert nights.pass_by() == [(FAILED, "escalated", "15 08:00")]
    nights.world.product.raises.clear()
    assert nights.pass_by(6) == []


def choose(nights, **changes):
    """The Administrator changes the server's policy."""
    data = test_timer.content(**changes)
    nights.world.host.plant(test_timer.PLACE.path, data, mode=0o644)


FRIDAY = {"cadence": "weekly", "weekday": "friday"}


def test_a_weekly_server_whose_checks_work_is_never_said_to_have_stopped(nights):
    """*Proposed, #3641*: over two weeks, then made daily six days after a
    check, whose next is that night. Once they stop, three days on."""
    choose(nights, **FRIDAY)
    for _ in range(14):
        assert nights.pass_by() == [] and nights.troubles() == []
    choose(nights)
    assert nights.pass_by() == [] and nights.troubles() == []
    clock = tuple(platforms.CLOCK_ASKED)
    nights.world.systemd.answers[clock] = test_timer.answer("no\n")
    assert nights.pass_by(3) == [(STOPPED, "escalated", "01 04:45")]


def test_a_weekly_server_that_misses_its_check_alerts_after_ten_days(nights):
    choose(nights, **FRIDAY)
    assert nights.pass_by() == []
    clock = tuple(platforms.CLOCK_ASKED)
    nights.world.systemd.answers[clock] = test_timer.answer("no\n")
    assert nights.pass_by(9) == []
    assert nights.pass_by() == [(STOPPED, "escalated", "25 02:00")]


def test_a_failing_daily_server_made_weekly_alerts_ten_days_from_its_check(nights):
    """Review A P3-1: the change ends the alert, but the ten days still count
    from the last check that worked, not from the change."""
    assert nights.pass_by() == []
    clock = tuple(platforms.CLOCK_ASKED)
    nights.world.systemd.answers[clock] = test_timer.answer("no\n")
    assert nights.pass_by(3) == [(STOPPED, "escalated", "18 02:00")]
    choose(nights, **FRIDAY)
    assert [what for _, what, _ in nights.pass_by()] == ["resolved"]
    assert nights.pass_by(5) == []
    assert nights.pass_by() == [(STOPPED, "escalated", "25 02:00")]


@pytest.mark.parametrize("then", [{}, FRIDAY], ids=["daily", "weekly"])
def test_checks_turned_off_and_on_again_alert_nobody(nights, then):
    """*Proposed, #3641*: a month off is no month without a check, also when
    the first one after it is days away."""
    nights.pass_by()
    choose(nights, check=False)
    assert nights.pass_by(30) == [] and nights.troubles() == []
    assert update_status.read(nights.site.now, nights.site.path).allowed is None
    choose(nights, **then)
    for _ in range(9):
        assert nights.pass_by() == [] and nights.troubles() == []


@pytest.mark.parametrize("how", [None, "refused"])
def test_checks_that_stop_alert_whatever_the_last_one_found(nights, how):
    """The last check kept from run to run neither hides nor hurries the
    alert for no successful check: three days from the last one, whose time
    is its own. A refusal that nothing followed is still only one."""
    if how:
        stop(nights.world, how)
    nights.pass_by()
    clock = tuple(platforms.CLOCK_ASKED)
    nights.world.systemd.answers[clock] = test_timer.answer("no\n")
    told = nights.pass_by(4)
    last = "04:45" if how else "02:00"
    assert told == [
        (STOPPED, "escalated", f"18 {last}"),
        (STOPPED, "repeated", f"19 {last}"),
    ]
    nights.world.systemd.answers[clock] = test_timer.answer("yes\n")
    nights.world.product.returns["preflight"] = []
    assert (STOPPED, "resolved", "20 02:00") in nights.pass_by()


def test_a_change_the_timer_can_never_undo_alerts_within_a_day(nights):
    """#3574: each firing tries again and refuses; nobody is told at once, as
    of a held site, and nobody is left without a word."""
    test_timer.cut_short(nights.world)
    nights.world.product.raises["barrier_off"] = engine.HookFailed("no start")
    told = nights.pass_by(2)
    assert told[0] == (FAILED, "escalated", "15 08:00")
    assert nights.troubles() == ["stopped"]
    nights.world.product.raises.clear()
    assert (FAILED, "resolved", "17 02:00") in nights.pass_by()


def test_turning_checks_off_ends_what_the_last_one_said(nights):
    """No later check would ever end it."""
    stop(nights.world, "refused")
    nights.pass_by()
    place, host = test_timer.PLACE, nights.world.host
    host.plant(place.path, test_timer.content(check=False), mode=0o644)
    nights.pass_by()
    assert nights.troubles() == [] and FAILED not in nights.site.rows


def test_the_portal_names_the_release_the_updater_keeps(nights, monkeypatch):
    """#3214, P-21: found one night with installing off, still named the next
    noon, until a person installs it; nobody is written to. An older updater's
    file names none."""
    choose(nights, install=False)
    assert nights.pass_by() == []
    path = nights.site.path
    found = update_status.read(nights.site.now, path)
    night = datetime(2027, 1, 15, 7, tzinfo=UTC)
    assert found.available == (TARGET.version, night, None)
    fields = json.loads(path.read_text())
    path.write_text(json.dumps({k: v for k, v in fields.items() if k != "available"}))
    assert update_status.read(nights.site.now, path) == found._replace(available=None)
    # Killed once the new release ran, before the file was written.
    path.write_text(json.dumps(fields))
    monkeypatch.setattr(update_status, "VERSION", TARGET.version)
    assert update_status.read(nights.site.now, path).available is None
    monkeypatch.setattr(update_status, "VERSION", RUNNING.version)
    when = (nights.site.now + timedelta(minutes=5)).isoformat()
    assert test_timer.timed(nights.world, when, timer=False) == 0
    path.write_bytes(nights.world.host.read(FILES.status))
    now = nights.site.now + timedelta(minutes=5)
    assert update_status.read(now, path).available is None
