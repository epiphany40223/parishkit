"""The hooks of Sync's updater (tier L).

Everything is the fake host's. ``Hook``'s ``run`` takes only the calls that the
updater's holder takes, so a call that is not in ``calls.CALLS`` fails here as on a
server. ``test_update_published.py`` has the runs of the shared engine with them.
"""

import json

import pytest
from hosttools.fakefs import token

from parishkit.hosttools import hooks, timer
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import SHOWN_LIMIT
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync.host import (
    before,
    calls,
    hostfiles,
    oneoff,
    paths,
    preflight,
    release,
    state,
)

from .fakepodman import Container, Outcome
from .test_hostfiles import ONE, TWO, a_release
from .test_install_setup import STATE, UNIT, repair

SYNC, SERVICE = "parishkit-sync", "parishkit-sync.service"
OLDER, OLDEST = a_release("0.9.0", "c"), a_release("0.8.0", "d")
CADDY = {each.tag: each.paired["caddy_image"] for each in (ONE, TWO, OLDER, OLDEST)}


class Hook:
    """What a hook is given."""

    def __init__(self, host, record=None):
        self.host, self.store, self.notes = host, host.durable(), []
        self.note, self.record = self.notes.append, record
        self.clock = host.now
        self.state = json.loads(host.read(paths.STATE))

    def run(self, call):
        """A held call, if the updater's holder takes it."""
        assert calls.holds(call.argv), call.argv
        return self.host.run(call)


@pytest.fixture
def host(tmp_path):
    """ONE installed and running."""
    return repair(tmp_path)


def has(host, *targets):
    """Give Podman the images of ``targets``."""
    for each in targets:
        caddy = CADDY[each.tag]
        labels = {hostfiles.CADDY_LABEL: caddy}
        host.podman.registry |= {each.image: ("amd64", labels), caddy: ("amd64", {})}
        host.podman.images |= {each.image, caddy}


def whole(*targets):
    """The images of ``targets``."""
    return {image for each in targets for image in (each.image, CADDY[each.tag])}


def says(refusal):
    """The words of a refusal, which the engine shows whole only if they are short."""
    text = str(refusal.value)
    assert len(text) <= SHOWN_LIMIT
    return text


# The module.


def test_the_hooks_are_what_the_shared_engine_takes():
    module = hooks.Module(
        *("sync", paths.UPDATE_LAYOUT, paths.FILES, before.HOOKS),
        release.PRODUCT.image_field,
        limits=before.LIMITS,
        programs=calls.PROGRAMS,
        holds=calls.holds,
        units=timer.units("sync", 60),
    )
    assert hooks.defects(module) == []


@pytest.mark.parametrize("name", before.REFUSES)
def test_no_hook_of_a_change_does_anything(host, name):
    before_it = host.snapshot()
    with pytest.raises(HookFailed, match="This updater") as no:
        before.HOOKS[name](Hook(host), None)
    assert says(no) and host.calls == [] and host.snapshot() == before_it


def test_an_update_that_no_newer_updater_takes_is_always_refused(host):
    reasons = before.HOOKS["preflight"](Hook(host), TWO)
    assert "only hands a run over" in reasons[0] and TWO.tag in reasons[0]
    assert "nothing was changed" in reasons[1] and state.HELP in reasons[1]
    assert all(len(reason) <= SHOWN_LIMIT for reason in reasons)
    assert host.calls == [] and before.HOOKS["busy"](Hook(host)) == []


# Which release runs.


@pytest.mark.parametrize("health", ["healthy", "unhealthy", "starting"])
def test_the_container_says_what_runs_however_sync_is(host, health):
    host.podman.containers[SYNC].health = health
    assert before.running_release(Hook(host)) == ONE.image
    assert len(host.calls) == 1  # systemd is not even asked.


def test_between_two_restarts_the_installed_unit_says_it(host):
    host.systemctl.crash(SERVICE, comes_back=False)
    assert SYNC not in host.podman.containers
    assert before.running_release(Hook(host)) == ONE.image


@pytest.mark.parametrize(
    "ended", ["created", "exited", "removing", "stopped", "unknown"]
)
def test_a_container_without_a_process_counts_while_systemd_keeps_sync_up(host, ended):
    host.podman.containers[SYNC] = Container(ONE.image, running=False, ended=ended)
    assert before.running_release(Hook(host)) == ONE.image
    host.systemctl.active.discard(SERVICE)
    with pytest.raises(HookFailed, match="Sync does not run"):
        before.running_release(Hook(host))


@pytest.mark.parametrize(
    "state_of", ["active", "activating", "deactivating", "reloading"]
)
def test_every_state_of_a_service_that_systemd_keeps_up_counts(host, state_of):
    del host.podman.containers[SYNC]
    said = Outcome(0, f"ActiveState={state_of}\n".encode())
    host.systemctl.scripted["show"] = [said]
    assert before.running_release(Hook(host)) == ONE.image


@pytest.mark.parametrize("runs", ["running", "paused", "stopping"])
def test_a_container_with_a_process_needs_no_word_of_systemds(host, runs):
    host.podman.containers[SYNC] = Container(TWO.image, running=False, ended=runs)
    assert before.running_release(Hook(host)) == TWO.image
    assert len(host.calls) == 1


@pytest.mark.parametrize("state_of", ["failed", "inactive", ""])
def test_a_sync_that_somebody_stopped_is_refused(host, state_of):
    del host.podman.containers[SYNC]
    said = Outcome(0, f"ActiveState={state_of}\n".encode())
    host.systemctl.scripted["show"] = [said]
    with pytest.raises(HookFailed, match="Sync does not run") as no:
        before.running_release(Hook(host))
    assert says(no).endswith("To start it: sudo systemctl start parishkit-sync.service")


def test_a_sync_held_by_an_unfinished_repair_needs_its_installer_again(host):
    # Though it still runs.
    state.place_hold(host.durable())
    hook = Hook(host)
    with pytest.raises(HookFailed, match="held stopped") as no:
        before.running_release(hook)
    assert says(no).startswith("An install or repair has not finished")
    assert says(no).endswith(f"Run the installer of {ONE.tag} again")
    assert hook.notes == [] and host.calls == []


def test_what_is_too_long_for_the_refusal_is_in_the_log(host):
    state.place_hold(host.durable())
    host.fs_unlink(paths.FILES.answers)
    hook = Hook(host)
    with pytest.raises(HookFailed, match="the log says what to do") as no:
        before.running_release(hook)
    (note,) = hook.notes
    assert says(no) and "put it back (root's, mode 0600)" in note


def test_a_held_sync_with_a_damaged_state_says_so(host):
    hook = Hook(host)
    state.place_hold(host.durable())
    host.plant(paths.STATE, b"{")
    with pytest.raises(HookFailed, match="has not finished"):
        before.running_release(hook)


def test_an_update_that_is_held_is_for_another_updater(host):
    state.place_hold(host.durable())
    with pytest.raises(HookFailed, match="An update .* held stopped") as no:
        before.running_release(Hook(host, {}))
    assert state.HELP in says(no) and host.calls == []


@pytest.mark.parametrize("image", ["docker.io/library/nginx:1", "sha256:" + "a" * 64])
def test_a_container_of_another_image_is_refused(host, image):
    host.podman.containers[SYNC] = Container(image)
    with pytest.raises(HookFailed, match="no released image of Sync's") as no:
        before.running_release(Hook(host))
    assert image in says(no)


def test_an_image_name_of_any_length_keeps_the_refusal_short(host):
    host.podman.containers[SYNC] = Container("x" * 500)
    with pytest.raises(HookFailed, match="no released image") as no:
        before.running_release(Hook(host))
    assert says(no)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        (None, "cannot be read"),
        (b"[Container]\n", "does not name one image"),
        (b"Image=a\nImage=b\n", "does not name one image"),
        (b"Image=docker.io/library/nginx:1\n", "no released image"),
    ],
)
def test_a_unit_that_names_no_image_of_syncs_is_refused(host, text, words):
    host.systemctl.crash(SERVICE, comes_back=False)
    if text is None:
        host.fs_unlink(UNIT)
    else:
        host.plant(UNIT, text)
    with pytest.raises(HookFailed, match=words) as no:
        before.running_release(Hook(host))
    assert says(no)


@pytest.mark.parametrize("program", ["podman", "systemctl"])
def test_a_program_that_does_not_answer_refuses(host, program):
    if program == "podman":
        host.podman.scripted["ps"] = [Outcome(125, b"Error: no")]
    else:
        host.systemctl.crash(SERVICE, comes_back=False)
        host.systemctl.scripted["show"] = [Outcome(1, b"no bus")]
    with pytest.raises(HookFailed, match="asking .* failed"):
        before.running_release(Hook(host))


# What is removed.


def test_the_images_of_releases_that_are_gone_are_removed_and_no_others(host):
    has(host, ONE, TWO, OLDER, OLDEST)
    others = {
        "docker.io/library/caddy@sha256:" + "e" * 64,  # Nobody knows whose.
        "docker.io/library/postgres:18",
        "example.org/epiphany40223/parishkit-sync@sha256:" + "c" * 64,
        f"{release.SYNC_REPOSITORY}:latest",
    }
    host.podman.images |= others
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    assert host.podman.images == whole(ONE, TWO) | others
    assert len(hook.notes) == 4
    assert all("no release here uses it any more" in note for note in hook.notes)
    assert set(host.podman.containers) == {SYNC, "parishkit-sync-caddy"}


def test_what_state_json_names_stays_whatever_the_records_name(host):
    has(host, ONE, OLDER)
    fields = {"sync_image": OLDER.image, "caddy_image": CADDY[OLDER.tag]}
    host.plant(paths.STATE, json.dumps(STATE | fields).encode() + b"\n")
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE, OLDER)


def test_state_jsons_caddy_image_stays_though_an_old_release_names_it(host):
    has(host, ONE, OLDER)
    host.plant(
        paths.STATE,
        json.dumps(STATE | {"caddy_image": CADDY[OLDER.tag]}).encode() + b"\n",
    )
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE) | {CADDY[OLDER.tag]}


def test_a_caddy_image_that_an_old_release_shares_stays(host):
    # By whatever tag each names it: no container uses the one that comes.
    has(host, ONE, TWO, OLDER)
    shared = CADDY[TWO.tag].replace(":2.9@", ":2.8@")
    host.podman.registry[OLDER.image][1][hostfiles.CADDY_LABEL] = shared
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE, TWO) | {CADDY[OLDER.tag]}


def test_the_running_release_stays_though_state_json_names_another(host):
    # And though no container uses it: Sync is between two restarts.
    has(host, ONE, OLDER)
    fields = {"sync_image": OLDER.image, "caddy_image": CADDY[OLDER.tag]}
    host.plant(paths.STATE, json.dumps(STATE | fields).encode() + b"\n")
    host.podman.containers.clear()
    plant_units(host, OLDER)
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE, OLDER)


def plant_units(host, target):
    """Have the installed units name the images of ``target``."""
    names = zip(hostfiles.CONTAINERS, (target.image, CADDY[target.tag]), strict=True)
    for name, image in names:
        text = f"[Container]\nImage={image}\nPull=never\n"
        host.plant(paths.QUADLET_DIR / name, text.encode())


def test_what_the_installed_units_name_stays(host):
    # Podman never pulls it again, and no container uses it just now.
    has(host, ONE, OLDER)
    host.podman.containers.clear()
    plant_units(host, OLDER)
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE, OLDER)


def test_with_a_unit_that_cannot_be_read_no_image_goes(host):
    has(host, OLDER)
    host.fs_unlink(UNIT)
    host.plant_link(UNIT, "/etc/passwd")
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    (note,) = hook.notes
    assert "cannot be read" in note and whole(OLDER) <= host.podman.images


@pytest.mark.parametrize("named", [7, ["x"], {"x": 1}])
def test_a_state_json_that_names_no_text_is_only_said(host, named):
    has(host, OLDER)
    hook = Hook(host)
    hook.state["caddy_image"] = named
    before.prune(hook, ONE, TWO)
    (note,) = hook.notes
    assert "no text" in note and whole(OLDER) <= host.podman.images


def test_old_images_that_cannot_go_do_not_keep_the_others(host):
    many = [a_release(f"0.{n}.0", letter) for n, letter in enumerate("23456789")]
    CADDY.update({each.tag: each.paired["caddy_image"] for each in many})
    has(host, *many)
    stuck, unread, rest = many[:3], many[3], many[4:]
    for n, each in enumerate(stuck):
        host.podman.containers[f"mine-{n}"] = Container(each.image)
    hook = Hook(host)

    def run(call):
        """The holder's, but that one image cannot be read."""
        if call.argv[1:3] == ("image", "inspect") and call.argv[3] == unread.image:
            raise HookFailed("no answer")
        return Hook.run(hook, call)

    hook.run = run
    before.prune(hook, ONE, TWO)
    # Of the three that a container uses, Caddy's image goes all the same.
    left = {each.image for each in stuck} | whole(unread)
    assert host.podman.images == whole(ONE) | left and len(rest) == 4


def test_an_image_with_another_name_is_not_said_to_be_removed(host):
    has(host, OLDER)
    host.podman.also_named.add(OLDER.image)
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    assert f"{OLDER.image} has another name on this server" in hook.notes[-1]
    assert not any(f"Removed {OLDER.image}" in note for note in hook.notes)


def test_an_image_that_a_container_uses_stays_and_nothing_is_refused(host):
    has(host, OLDER)
    host.podman.containers["mine"] = Container(OLDER.image, running=False)
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    assert OLDER.image in host.podman.images and "mine" in host.podman.containers
    (said,) = [note for note in hook.notes if "failed" in note]
    assert "image is in use" in said and "It is left as it is" in said


@pytest.mark.parametrize("at", range(5))
def test_a_run_that_is_cut_leaves_nothing_that_the_next_one_cannot_find(host, at):
    has(host, OLDER)
    cut = Hook(host)

    def run(call):
        """The holder's, until the call numbered ``at``, after which a signal comes."""
        done = Hook.run(cut, call)
        if len(host.calls) > at:
            raise Interrupted(15)
        return done

    cut.run = run
    with pytest.raises(Interrupted):
        before.prune(cut, ONE, TWO)
    assert len(host.calls) == at + 1
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE)


def test_a_caddy_image_that_cannot_go_keeps_the_image_that_names_it(host):
    has(host, OLDER)
    caddy = CADDY[OLDER.tag]
    host.podman.containers["mine"] = Container(caddy)
    before.prune(Hook(host), ONE, TWO)
    assert whole(OLDER) <= host.podman.images
    del host.podman.containers["mine"]
    before.prune(Hook(host), ONE, TWO)
    assert host.podman.images == whole(ONE)


@pytest.mark.parametrize("label", [None, "docker.io/library/postgres:18", 7])
def test_an_old_image_that_names_no_caddy_image_goes_alone(host, label):
    has(host, OLDER)
    labels = {} if label is None else {hostfiles.CADDY_LABEL: label}
    host.podman.registry[OLDER.image] = ("amd64", labels)
    host.podman.images.add("docker.io/library/postgres:18")
    before.prune(Hook(host), ONE, TWO)
    left = {CADDY[OLDER.tag], "docker.io/library/postgres:18"}
    assert host.podman.images == whole(ONE) | left


def test_what_cut_writes_left_goes_and_so_does_an_old_extraction(host):
    left = paths.HOLD.with_name(f".{paths.HOLD.name}.{token(7)}.tmp")
    host.plant(left, b"x")
    host.podman.containers[calls.EXTRACT] = Container(OLDER.image, running=False)
    has(host, OLDER)
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    assert host.stat(left) is None and calls.EXTRACT not in host.podman.containers
    # That container no longer keeps its image.
    assert host.podman.images == whole(ONE) and len(hook.notes) == 2


@pytest.mark.parametrize(
    "said",
    [
        Outcome(125, b"Error: no"),
        Outcome(0, b"not JSON"),
        Outcome(0, b'{"Names": 1}'),
        Outcome(0, b'[{"Names": 1}]'),
        Outcome(0, b"[1]"),
        Outcome(raises=OSError(5, "no")),
    ],
)
def test_images_that_cannot_be_listed_are_only_said(host, said):
    has(host, OLDER)
    host.podman.scripted["image"] = [said]
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    (note,) = hook.notes
    assert note.endswith("The update goes on without that.")
    assert whole(ONE, OLDER) == host.podman.images


def test_a_directory_that_another_account_can_change_is_never_swept(host):
    left = paths.HOLD.with_name(f".{paths.HOLD.name}.{token(7)}.tmp")
    host.plant(left, b"x")
    host._lookup(paths.CONFIG_DIR).uid = 1000
    has(host, OLDER)
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    assert host.stat(left) and "not one only root can change" in hook.notes[0]
    assert host.podman.images == whole(ONE)  # The rest is done all the same.


def test_a_signal_ends_the_clean_up(host):
    host.podman.scripted["rm"] = [Outcome(raises=Interrupted(15))]
    with pytest.raises(Interrupted):
        before.prune(Hook(host), ONE, TWO)
    assert len(host.calls) == 1


def test_the_clean_up_ends_within_its_limit(host):
    # Each call at its limit and its grace; the plan's table has the sum.
    many = [a_release(f"0.{n}.0", letter) for n, letter in enumerate("23456789ef")]
    CADDY.update({each.tag: each.paired["caddy_image"] for each in many})
    has(host, *many)
    before.prune(Hook(host), ONE, TWO)
    left = host.podman.images - whole(ONE)
    assert len(left) == 2 * (len(many) - before.MOST_REMOVED)
    # The longest: none of Sync's own images goes.
    has(host, *many)
    for each in many:
        host.podman.containers[each.tag] = Container(each.image)
    host.calls.clear()
    before.prune(Hook(host), ONE, TWO)
    assert sum(call.limit + call.grace for call in host.calls) == 2780
    assert before.LIMITS["prune"] == 2900


# The room, and the images.


@pytest.mark.parametrize(
    ("there", "size"),
    [
        ((), preflight.IMAGES),
        ((TWO.image,), preflight.IMAGES),
        ((TWO.image, CADDY[TWO.tag]), 0),
    ],
)
def test_the_images_count_unless_they_are_here(host, there, size):
    host.podman.images |= {*there}
    host.plant_dir(paths.STORAGE_DIR)
    host.plant_dir(paths.STAGING_DIR)
    needs = before.disk_needs(Hook(host), TWO)
    images = {paths.STORAGE_DIR: preflight.MARGIN + size}
    assert needs == images | ({paths.STAGING_DIR: size // 2} if size else {})


def test_the_room_is_asked_where_podman_says_and_behind_its_links(host):
    # Somebody moved Podman's storage to a larger disk, each in their own way.
    host.plant_dir("/srv/big/storage")
    host.plant_dir("/srv/tmp")
    host.plant_dir(paths.STORAGE_DIR.parent)
    host.plant_link(paths.STORAGE_DIR, "/srv/big/storage")
    host.podman.store["imageCopyTmpDir"] = "/srv/tmp"
    needs = before.disk_needs(Hook(host), TWO)
    assert list(map(str, needs)) == ["/srv/big/storage", "/srv/tmp"]
    host.podman.store["graphRoot"] = "/srv/other/storage"
    # Not there yet: the deepest directory that is, which the engine can open.
    assert str(next(iter(before.disk_needs(Hook(host), TWO)))) == "/srv"


def test_one_directory_for_both_has_both_needs(host):
    host.plant_dir("/srv")
    host.podman.store |= {"graphRoot": "/srv", "imageCopyTmpDir": "/srv"}
    needs = before.disk_needs(Hook(host), TWO)
    both = preflight.MARGIN + preflight.IMAGES + before.STAGED
    assert list(needs.values()) == [both]


def test_a_podman_that_names_no_staging_directory_uses_its_own(host):
    host.plant_dir(paths.STAGING_DIR)
    del host.podman.store["imageCopyTmpDir"]
    assert paths.STAGING_DIR in before.disk_needs(Hook(host), TWO)


@pytest.mark.parametrize("store", [None, {}, {"graphRoot": 7}, {"graphRoot": "x"}])
def test_a_podman_that_does_not_say_where_refuses(host, store):
    host.podman.store = store
    with pytest.raises(HookFailed, match="gave no answer|at no plain path"):
        before.disk_needs(Hook(host), TWO)


def test_a_podman_that_does_not_say_what_it_has_refuses(host):
    host.podman.scripted["image"] = [Outcome(125, b"Error: no")]
    with pytest.raises(HookFailed, match="Could not tell whether the image"):
        before.disk_needs(Hook(host), TWO)


def test_both_images_of_a_release_are_asked_for(host):
    assert before.images(Hook(host), TWO) == [TWO.image, CADDY[TWO.tag]]
    assert oneoff.DATA_VOLUME in host.podman.volumes  # Nothing here touches it.
