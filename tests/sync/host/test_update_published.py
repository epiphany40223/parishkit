"""The releases of Sync's updater, and the shared engine's runs with them (tier L).

Every answer of the network is the fake curl's and every check the fake cosign's, so
nothing here reaches a server. A run is the shared engine's own, over the fake host,
with the hooks of ``before``: it ends at the exec of the newer updater, which the
fake supervisor only notes, or refused.
"""

import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakeprogram import Outcome, ended
from hosttools.test_supervise import Execed, Fake

from parishkit.hosttools import cosign, engine, hooks, releases, resolve
from parishkit.hosttools.supervise import Supervisor
from parishkit.sync.host import (
    before,
    calls,
    hostfiles,
    paths,
    published,
    release,
    state,
    update,
)

from .synchost import SyncHost
from .test_hostfiles import ONE, TWO, UPDATER, a_release, ships
from .test_install_setup import BOTH, mine, repair, running

OWN = "/usr/local/sbin/parishkit-sync-update"
LAUNCHER = (str(paths.PYTHON), "-IS", OWN)
OLD, NEW = b"PK the updater", b"the updater"
THREE = a_release("3.0.0", "c")
PIN = hashlib.sha256(fakecosign.BINARY).hexdigest()
COSIGN_URL = release.UPDATE_PINNED.url("amd64")
SERVICE = "parishkit-sync.service"


def record(target, data=NEW, min_from="0.0.1", **fields):
    """``target``'s ``release.json``, ``fields`` more or in place (None removes
    one)."""
    updater = {"path": UPDATER, "sha256": hashlib.sha256(data).hexdigest()}
    content = {
        "product": "sync",
        "version": target.version,
        "sync_image": target.image,
        **target.paired,
        "upgrade": {"min_from_version": min_from, "manual_prerequisites": []},
        "updater": updater | {"release": target.tag, "handoffs": [1]},
    } | fields
    kept = {name: value for name, value in content.items() if value is not None}
    return json.dumps(kept).encode()


def publish(host, target, data=None, signed_by=None, image_signed=True):
    """Publish ``target``: its record with a bundle that attests it, and its image."""
    data = record(target) if data is None else data
    own = release.SIGNED_BY.identity(target.version)
    for name, body in {
        releases.RECORD: data,
        releases.BUNDLE: fakecosign.bundle(data, signed_by or own),
    }.items():
        host.curl.defaults[releases.asset_url(target.tag, name)] = scripted(body=body)
    if image_signed:
        kinds = (fakecosign.SIGNATURE, *fakecosign.TYPES)
        host.cosign.signed[target.image] = {
            (kind, own, cosign.OIDC_ISSUER) for kind in kinds
        }


def listed(host, *targets):
    """GitHub's list of releases, newest first."""
    entries = [
        {
            "tag_name": each.tag,
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-01T12:00:00Z",
            "body": "Release notes.",
        }
        for each in targets
    ]
    url = releases.list_url(1)
    host.curl.defaults[url] = scripted(body=json.dumps(entries).encode())


def answers(host, tag=TWO.tag, code=0):
    """Have the host's Python answer the self-test, as ``tag``'s updater would."""
    line = {"self_test": 1, "release": tag, "handoffs": [1], "cosign_pinned": True}
    said = Outcome(code, json.dumps(line).encode() + b"\n")
    host.programs[str(paths.PYTHON)] = lambda argv, call: ended(said, call)


def server(tmp_path, monkeypatch, kind=SyncHost):
    """ONE installed and running, its updater too, with TWO and THREE published."""
    made = repair(tmp_path, kind)
    monkeypatch.setattr(release, "COSIGN_PINS", {"x86_64": ("amd64", PIN)})
    made.plant_dir("/var/log", mode=0o775, gid=102)
    made.plant_dir(paths.LIB_DIR)
    made.plant_dir(paths.STORAGE_DIR)
    made.plant_dir("/etc/systemd/system")
    made.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    made.plant(OWN, OLD, mode=0o755)
    for target in (ONE, TWO, THREE):
        publish(made, target)
        if target is not ONE:
            ships(made, target, {})
    listed(made, TWO, ONE)
    answers(made)
    made.podman.calls.clear()
    return made


@pytest.fixture
def host(tmp_path, monkeypatch):
    """That server."""
    return server(tmp_path, monkeypatch)


def engines(host, source, state_of=None):
    """The engine of one run, as the updater of ONE."""
    module = update.parts(ONE.version).module
    return engine.Update(
        *(module, host, Supervisor(Fake(), None, held=(str(paths.COSIGN),))),
        *(LAUNCHER, source, "run-1", {"release": ONE.tag}),
        now=True,
        arguments=["--now"],
        environment={"LANG": "C"},
        terminal=io.StringIO(),
        errors=io.StringIO(),
    )


def run(host, tag=None):
    """One run with ``--now``: its status and what it said."""
    made = engines(host, published.Releases())
    status = made.perform(engine.Wanted(tag), None)
    return status, made.terminal.getvalue()


def asked(host, *wanted):
    """The calls of Podman that begin with one of ``wanted``."""
    return [call for call in host.podman.calls if call[:2] in wanted]


def untouched(host, files):
    """That Sync runs, with the files it had, and nothing is left of the run."""
    assert mine(host) == files and running(host) == BOTH
    assert host.stat(paths.UPDATE_WORK_DIR) is None
    assert host.stat(paths.FILES.handoff) is None
    assert calls.EXTRACT not in host.podman.containers
    assert not [call for call in host.podman.calls if call[0] in ("run", "exec")]
    assert json.loads(host.read(paths.STATE))["release"] == ONE.tag
    return True


# Runs of the engine.


def handed_over(host, tag=None):
    """A run that ends at the exec of the newer updater; that exec's arguments."""
    with pytest.raises(Execed) as exec_of:
        run(host, tag)
    return tuple(exec_of.value.args[0])


def test_a_newer_release_gets_the_run_while_sync_goes_on(host):
    files = mine(host)
    argv = handed_over(host)
    assert argv[:5] == (*LAUNCHER, "handoff", "run-1")
    assert host.read(OWN) == NEW
    # Its own image alone was pulled, and only its updater taken out.
    assert TWO.image in host.podman.images
    assert TWO.paired["caddy_image"] not in host.podman.images
    copied = [call for call in host.podman.calls if call[0] == "cp"]
    assert [call[1] for call in copied] == [f"{calls.EXTRACT}:{UPDATER}"]
    assert mine(host) == files and running(host) == BOTH
    assert calls.EXTRACT not in host.podman.containers
    assert host.stat(paths.UPDATE_WORK_DIR) is None
    assert {call[0] for call in host.podman.calls} <= {
        *("ps", "image", "info", "pull", "create", "cp", "rm"),
    }


def test_a_sync_that_keeps_crashing_can_still_be_replaced(host):
    host.systemctl.crash(SERVICE, comes_back=False)
    assert handed_over(host)[3] == "handoff"
    assert host.read(OWN) == NEW


def test_a_release_named_by_its_tag_gets_the_run(host):
    listed(host, THREE, TWO, ONE)
    answers(host, TWO.tag)
    handed_over(host, TWO.tag)
    assert THREE.image not in host.podman.images


def test_nothing_newer_ends_with_nothing_to_do(host):
    files = mine(host)
    listed(host, ONE)
    status, said = run(host)
    assert status == 0 and "already runs; nothing to do" in said
    assert untouched(host, files) and host.read(OWN) == OLD
    assert asked(host, ("image", "ls")) == []  # Not even the clean-up.


@pytest.mark.parametrize(
    ("handoffs", "words"),
    [
        (None, "names no updater"),
        ([2], "does not accept this one's hand-off number"),
    ],
)
def test_a_release_that_cannot_take_the_run_is_refused(host, handoffs, words):
    files = mine(host)
    named = json.loads(record(TWO))["updater"] | {"handoffs": handoffs}
    publish(host, TWO, record(TWO, updater=named if handoffs else None))
    status, said = run(host)
    assert status != 0 and words in " ".join(said.split())
    assert untouched(host, files) and host.read(OWN) == OLD
    assert TWO.image not in host.podman.images


def test_an_updater_with_another_sha256_is_refused(host):
    files = mine(host)
    publish(host, TWO, record(TWO, data=b"another"))
    status, said = run(host)
    assert status != 0 and "is not the one that its release record names" in said
    assert untouched(host, files) and host.read(OWN) == OLD


def test_an_image_that_nobody_signed_is_never_pulled(host):
    files = mine(host)
    host.cosign.signed.pop(TWO.image)
    status, said = run(host)
    assert status != 0 and "is not verified as signed" in said
    assert untouched(host, files) and TWO.image not in host.podman.images


@pytest.mark.parametrize("at", ["updater's self-test", "room"])
def test_a_run_that_cannot_go_on_leaves_sync_and_the_updater(host, at):
    files = mine(host)
    if at == "room":
        host.fs_statvfs = lambda fd: SimpleNamespace(
            f_frsize=4096, f_blocks=10**6, f_bavail=1, f_bfree=1
        )
    else:
        answers(host, code=1)
    status, said = run(host)
    assert status != 0
    assert ("Not enough disk space" if at == "room" else "self-test") in said
    assert untouched(host, files) and host.read(OWN) == OLD


def test_an_update_without_a_hand_over_is_refused_before_anything(host):
    # A newer updater than the release it is asked for, which it would have to
    # install itself.
    files = mine(host)
    listed(host, THREE, TWO, ONE)
    made = engines(host, published.Releases())
    made.updater["release"] = THREE.tag
    status = made.perform(engine.Wanted(TWO.tag), None)
    said = made.terminal.getvalue()
    assert status != 0 and "It cannot be installed now" in said
    assert "only hands a run over" in said and state.HELP in said
    assert untouched(host, files) and TWO.image not in host.podman.images
    assert asked(host, ("image", "ls"), ("image", "rm")) == []


def test_a_server_that_runs_another_image_than_recorded_is_refused(host):
    files = mine(host)
    host.podman.containers["parishkit-sync"].image = THREE.image
    status, said = run(host)
    assert status != 0 and "another image" in said and THREE.image in said
    assert untouched(host, files)


# What the releases object answers by itself.


class Policy:
    """An update policy that lets the releases of ``through`` go."""

    def __init__(self, *through):
        self.through = through

    def aged(self, run, listing, newer, running_tag):
        assert listing and running_tag == ONE.tag
        return [each for each in newer if each[0] in self.through]


@pytest.fixture
def source(host):
    """The releases object of a run that has begun on ``host``."""
    made = published.Releases()
    its_run = engines(host, made)
    its_run.state = json.loads(host.read(paths.STATE))
    its_run.store, its_run.said = host.durable(), []
    its_run.say = its_run.said.append
    made.begin(its_run)
    yield made
    made.end()
    assert host.stat(paths.UPDATE_WORK_DIR) is None


def test_the_running_release_is_the_one_whose_record_names_the_image(source):
    found = source.identify(ONE.image)
    assert (found.tag, found.version, found.image) == (ONE.tag, "1.0.0", ONE.image)
    assert found.paired == ONE.paired and found.record.updater["release"] == ONE.tag
    other = source.identify(TWO.image)
    assert other.version == "" and TWO.image in other.tag


@pytest.mark.parametrize("tag", ["stewardship-v1.0.0", "sync-v1", "x" * 500])
def test_a_tag_that_is_no_release_of_syncs_is_refused(source, tag):
    with pytest.raises(release.Refused, match="is no release of Sync's"):
        source.record(tag)
    source.run.state["release"] = tag
    with pytest.raises(release.Refused, match="is no release of Sync's"):
        source.identify(ONE.image)


def test_a_record_that_another_workflow_signed_is_refused(host, source):
    publish(host, ONE, signed_by="https://example.org/other")
    with pytest.raises(resolve.Refused, match="is not verified as signed"):
        source.record(ONE.tag)


def test_the_newest_release_that_fits_is_chosen(host, source):
    listed(host, THREE, TWO, ONE)
    assert source.resolve(None, ONE).tag == THREE.tag
    publish(host, THREE, record(THREE, min_from="2.0.0"))
    found = source.resolve(None, ONE)
    assert (found.tag, found.record.updater["release"]) == (TWO.tag, TWO.tag)
    assert source.run.said[-1].startswith(f"Passed over {THREE.tag}: ")
    with pytest.raises(hooks.NoneEligible, match="cannot be installed over"):
        source.resolve(THREE.tag, ONE)
    assert source.resolve(ONE.tag, ONE) is ONE


def test_a_release_that_waits_for_a_person_is_said_to(host, source):
    waits = {"min_from_version": "0.0.1", "manual_prerequisites": [{"id": "x"}]}
    publish(host, TWO, record(TWO, upgrade=waits))
    with pytest.raises(hooks.NoneEligible, match=f"{TWO.tag} cannot be installed"):
        source.resolve(None, ONE)


@pytest.mark.parametrize("tag", ["sync-v9.0.0", "sync-v0.9.0", "--now"])
def test_a_tag_that_is_not_published_or_not_newer_is_refused(source, tag):
    with pytest.raises(release.Refused, match="is no published Sync release newer"):
        source.resolve(tag, ONE)


def test_a_timers_run_takes_only_what_the_policy_lets_through(host, source):
    listed(host, THREE, TWO, ONE)
    source.run.now = False
    with pytest.raises(release.Refused, match="There is no update policy"):
        source.resolve(None, ONE)
    source.run.timing = Policy(TWO.tag)
    assert source.resolve(None, ONE).tag == TWO.tag
    source.run.timing = Policy()
    assert source.resolve(None, ONE) is ONE


def test_a_failed_release_that_was_withdrawn_is_not_offered_again(host, source):
    listed(host, ONE)
    source.run.state["failed"] = {"release": TWO.tag}
    assert source.resolve(None, ONE) is ONE
    (said,) = source.run.said
    assert "no longer published itself" in said and "--to" not in said


def test_a_storage_behind_a_link_gets_the_run_all_the_same(host):
    host.plant_dir("/srv/storage")
    host.plant_link(paths.STORAGE_DIR, "/srv/storage")
    assert handed_over(host)[3] == "handoff"


def test_a_release_that_failed_here_waits_for_its_name_or_a_newer_one(host, source):
    source.run.state["failed"] = {"release": TWO.tag}
    assert source.resolve(None, ONE) is ONE
    (said,) = source.run.said
    assert said.endswith(f"sudo parishkit-sync-update --now --to {TWO.tag}")
    assert source.resolve(TWO.tag, ONE).tag == TWO.tag
    listed(host, THREE, TWO, ONE)
    assert source.resolve(None, ONE).tag == THREE.tag
    # One that is not newer than what runs says nothing.
    listed(host, ONE)
    source.run.state["failed"] = {"release": ONE.tag}
    assert source.resolve(None, ONE) is ONE and source.run.said == [said]


def test_what_this_updater_does_not_do_is_refused(host, source):
    host.calls.clear()
    for ask in (
        lambda: source.named(ONE.image),
        lambda: source.check_schema(ONE, "x"),
    ):
        with pytest.raises(release.Refused, match="This updater"):
            ask()
    assert host.calls == []


def release_of(host, source):
    """``TWO`` as the engine has it, both images of which the registry has."""
    caddy = TWO.paired[hostfiles.CADDY]
    host.podman.registry[caddy] = ("amd64", {})
    source.run.held_call = host.run  # The run holds no lock here.
    return published._found(TWO.tag, TWO.version, source.record(TWO.tag))


def test_a_run_that_installs_fetches_both_images_and_takes_nothing_out(host, source):
    files, target = mine(host), release_of(host, source)
    host.podman.calls.clear()
    assert source.fetch(target, before.images(None, target)) is None
    assert {TWO.image, TWO.paired[hostfiles.CADDY]} <= host.podman.images
    assert {call[0] for call in host.podman.calls} == {"image", "pull"}
    assert mine(host) == files and running(host) == BOTH
    # Once more, as in the next run: nothing is pulled twice.
    host.podman.calls.clear()
    source.fetch(target, before.images(None, target))
    assert not asked(host, ("pull", "--quiet"))


def test_neither_image_is_pulled_if_nobody_signed_syncs(host, source):
    target = release_of(host, source)
    host.cosign.signed.pop(TWO.image)
    with pytest.raises(resolve.Refused, match="is not verified as signed"):
        source.fetch(target, before.images(None, target))
    assert not {TWO.image, TWO.paired[hostfiles.CADDY]} & host.podman.images


@pytest.mark.parametrize("wrong", ["architecture", "version", "Caddy"])
def test_an_image_that_is_not_what_the_record_says_is_refused(host, source, wrong):
    target = release_of(host, source)
    machine, labels = host.podman.registry[TWO.image]
    labels = dict(labels)
    if wrong == "architecture":
        host.podman.registry[TWO.paired[hostfiles.CADDY]] = ("arm64", {})
    else:
        label = hostfiles.VERSION_LABEL if wrong == "version" else hostfiles.CADDY_LABEL
        labels[label] = "9.9.9"
    host.podman.registry[TWO.image] = (machine, labels)
    with pytest.raises(hooks.HookFailed, match="Nothing of it is used"):
        source.fetch(target, before.images(None, target))


def test_the_resolution_ends_before_the_engines_own_limit(source, monkeypatch):
    limits, plain = [], source._resolver

    def resolver(version, limit=None):
        """The source's own, whose limit is noted."""
        limits.append(limit)
        return plain(version, limit)

    monkeypatch.setattr(source, "_resolver", resolver)
    source.resolve(None, ONE)
    assert limits == [published.RESOLVE_LIMIT] and limits[0] < hooks.SHORT
