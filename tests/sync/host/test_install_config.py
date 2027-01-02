"""Sync's keyring and the portal's name in ``sync.yaml`` (tier L).

No key is ever read: each test's host fails at any read that gives a key's content,
and that content never shows in what a run says. None is ever replaced
or removed, whatever is wrong with it. Cut at any operation, the next run has one
whole keyring, and the right name in ``sync.yaml`` (R-DUR-23, R-OTH-10).
"""

import contextlib
import json

import pytest
from hosttools.fakefs import PowerCut

from parishkit.hosttools.durable import NotFlushed, NotRemoved
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call, Interrupted
from parishkit.sync import runtime
from parishkit.sync.host import (
    calls,
    command,
    hostfiles,
    install_config,
    install_server,
    oneoff,
    paths,
    state,
)
from parishkit.sync.secrets import keyring
from parishkit.sync.secrets.crypto import KEY_ID

from .fakepodman import Outcome
from .synchost import SyncHost

WORK = paths.WORK_DIR
RUN_ID = "00000000000000a1"
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
USER = paths.ACCOUNT_ID
SECRET = b"U0VDUkVULVNFQ1JFVC1TRUNSRVQtU0VDUkVULVNFQ1I=\n"
OLD_KEY, KEY = "sync-20260101T000000Z.key", "sync-20270101T120000Z.key"
SAID = b"Created master key sync-20270101T120000Z\n  fingerprint: f00d-f00d\n"
NAME, NEXT, EXTRA = "sync.example.org", "portal.example.org", "www.example.org"
YAML = """# Mine.
allowed_hosts: [{}]  # names
trusted_proxies: [10.89.0.0/24, 192.0.2.1]
bind: 0.0.0.0:8000
"""


class Hook:
    """What a hook is given: its ``run`` is the holder's, and its store reads no
    key."""

    def __init__(self, host, installed=False, stop=None):
        self.host, self.notes, self.store = host, [], host.durable(stop)
        self.note, self.left, self.made = self.notes.append, 20000.0, 0
        self.state = {"release": "sync-v1.2.3"} if installed else {"install_id": "x"}
        for read in ("fs_read", "fs_pread"):
            setattr(host, read, self.guarded(getattr(host, read)))

    def guarded(self, read):
        """``read``, which fails the test for a key's content. (A key is opened to be
        flushed, which reads nothing of it.)"""

        def guarded(*given):
            data = read(*given)
            assert SECRET[:8] not in data
            return data

        return guarded

    def pause(self, seconds):
        """Let ``seconds`` go by at once; what is left of the hook's limit."""
        self.left -= seconds
        assert self.left > 0, "a wait that never ends"
        return self.left

    def run(self, call):
        """A held call, if one of the installer's holders takes it."""
        tables = (calls, install_server, install_config)
        assert any(each.holds(call.argv) for each in tables), call.argv
        return self.counted(call)

    def counted(self, call):
        """Make the call, unless there were so many that a wait has no end."""
        self.made += 1
        assert self.made < 1000, "a wait that never ends"
        return self.host.run(call)


def bootstrap(host, tmp_path=None):
    """The image's ``bootstrap``, as the real one reads the file."""

    def answer(options, words):
        (mounted,) = options["--volume"]
        source, where, how = mounted.split(":")
        assert (where, how) == (str(paths.IMAGE_SYNC_YAML), "ro")
        if host.read(source) is None:
            return Outcome(125, f"Error: statfs {source}: no such file".encode())
        _, mode, owner, _ = host.stat(source)
        if not mode & (0o400 if owner == USER else 0o004):
            # The container's user is Sync's, not root.
            return Outcome(1, f"{where} cannot be read: Permission denied".encode())
        place = tmp_path / "sync.yaml"
        place.write_bytes(host.read(source))
        try:
            found = vars(runtime.load(place, environ={"PARISHKIT_ROOT": "/parishkit"}))
        except runtime.ConfigError as error:
            return Outcome(1, str(error).encode())
        values = {
            key: [*map(str, value)] if isinstance(value, tuple) else str(value)
            for key, value in found.items()
        }
        return Outcome(0, json.dumps({"bootstrap": values}).encode())

    return answer


def creates(host, name=KEY, **made):
    """The image's ``create-key``: a key of Sync's account's in what is mounted."""

    def answer(options, words):
        assert words == ("--keyring-dir", str(paths.KEYRING), "create-key")
        assert options["--network"] == ["none"]
        source, where, how = options["--volume"][0].split(":")
        assert len(options["--volume"]) == 1 and how == "rw"
        assert (source, where) == (str(paths.NEW_KEYRING), str(paths.KEYRING))
        assert host.stat(source) == ("dir", 0o700, USER, USER)
        if name:
            given = {"mode": 0o400, "uid": USER, "gid": USER} | made
            host.plant(f"{source}/{name}", SECRET, **given)
        return Outcome(0, SAID)

    return answer


def leaves(host, status, *names):
    """A ``create-key`` that leaves these, and ends with ``status``."""
    real = creates(host, name=names[0])

    def answer(options, words):
        real(options, words)
        for name in names[1:]:
            host.plant(paths.NEW_KEYRING / name, SECRET, mode=0o400, uid=USER, gid=USER)
        return Outcome(status, SAID)

    return answer


def begun(tmp_path):
    """A server with Sync's directories, its image, and the record of its files."""
    host = SyncHost()
    for where in paths.OWN_DIRS:
        host.plant_dir(where)
    host.plant_dir(WORK, mode=0o700)
    host.podman.images.add(IMAGE)
    answers(host, tmp_path)
    record(host)
    return host


def answers(host, tmp_path):
    """Give ``host`` the image's two commands."""
    host.podman.answers["bootstrap"] = bootstrap(host, tmp_path)
    host.podman.answers["--keyring-dir"] = creates(host)


def record(host, **fields):
    """Write the record of the host files with these fields too."""
    text = json.dumps({"files": {}, "subnets": ["10.89.0.0/24"], **fields})
    host.plant(paths.HOST_FILES, text.encode() + b"\n", mode=0o600)


def hosts(host):
    return json.loads(host.read(paths.HOST_FILES)).get("hosts")


@pytest.fixture
def host(tmp_path):
    return begun(tmp_path)


def make(hook):
    return install_config.keyring(hook, calls.OneOffs(RUN_ID), IMAGE)


def keys(host, *names, mode=0o400, uid=USER, gid=USER, where=paths.KEYRING):
    """Put keys there, as they must be unless told otherwise."""
    host.plant_dir(paths.KEYRING, mode=0o700, uid=USER, gid=USER)
    for name in names:
        host.plant(where / name, SECRET, mode=mode, uid=uid, gid=gid)


def below(host, where=paths.KEYRING):
    """Every name there and what it is, for a comparison."""
    return {
        name: (host.stat(where / name), host.read(where / name))
        for name in host.names(where)
    }


# The calls.


def test_the_one_call_is_held_alone_and_never_by_the_updater():
    (create,) = install_config.CALLS
    fields = {"name": oneoff.name(1, RUN_ID), "image": IMAGE}
    argv = calls.argv(create, table=install_config.CALLS, **fields)
    oneoff.check(Call("x", argv, 5, 1))
    assert install_config.holds(argv) and not calls.holds(argv)
    for near in (
        (*argv, "x"),
        argv[:-1],
        (*argv[:-1], "rotate-key"),
        tuple(each.replace("/keys:rw", "/keys:ro") for each in argv),
        tuple(each.replace(".keys.new", "keys") for each in argv),
    ):
        assert near != argv and not install_config.holds(near)
    assert install_config.PROGRAMS == (paths.PODMAN,)
    # The words are the host command's own for it.
    theirs = command.command_call("x", fields["name"], IMAGE, "create-key", ()).argv
    assert argv[argv.index(IMAGE) :] == theirs[theirs.index(IMAGE) :]


def test_a_keys_name_is_the_one_that_sync_gives():
    for name in ("sync-20270101T120000Z", "sync-2027", "x", ".pending-sync-2027"):
        ours = install_config.KEY_FILE.fullmatch(f"{name}.key")
        assert bool(ours) == bool(KEY_ID.match(name))


# The keyring.


@pytest.mark.parametrize("there", ["nothing", "an empty directory", "a cut run's"])
def test_a_first_install_makes_one_key_as_syncs_account(host, there):
    if there == "an empty directory":
        host.plant_dir(paths.KEYRING, mode=0o755)
    elif there == "a cut run's":
        host.plant_dir(paths.NEW_KEYRING, mode=0o700, uid=USER, gid=USER)
        host.plant(paths.NEW_KEYRING / OLD_KEY, b"half", uid=USER, gid=USER)
    hook = Hook(host)
    assert install_config.key_needed(hook)
    assert make(hook)
    assert host.stat(paths.KEYRING) == ("dir", 0o700, USER, USER)
    assert host.names(paths.KEYRING) == [KEY]
    assert host.stat(paths.KEYRING / KEY) == ("file", 0o400, USER, USER)
    assert host.stat(paths.NEW_KEYRING) is None
    assert host.podman.containers == {} and not host.podman.volumes
    (said,) = hook.notes
    assert said.startswith("Made Sync's first key, in /etc/parishkit-sync/keys.")
    assert "f00d" not in said and "U0VD" not in said
    # And never another.
    before, asked = below(host), len(host.podman.started)
    for installed in (False, True):
        assert not make(Hook(host, installed))
    assert below(host) == before and len(host.podman.started) == asked


@pytest.mark.parametrize("installed", [False, True])
@pytest.mark.parametrize("mode", [0o400, 0o600])
def test_keys_that_are_there_are_left_whatever_else_is_there(host, installed, mode):
    keys(host, OLD_KEY, KEY, mode=mode)
    host.plant(paths.KEYRING / "README", b"x")
    host.plant(paths.KEYRING / f".pending-{KEY}", SECRET, uid=USER, gid=USER)
    host.podman.volumes.add(oneoff.DATA_VOLUME)
    before, hook = host.snapshot(), Hook(host, installed)
    assert not install_config.key_needed(hook)
    assert not make(hook)
    assert host.snapshot() == before and host.calls == [] and hook.notes == []


@pytest.mark.parametrize(
    ("there", "how"),
    [
        ("nothing", "a repair"),
        ("an empty directory", "a repair"),
        ("another file", "a repair"),
        ("nothing", "a first install with data"),
        ("an empty directory", "a first install with data"),
    ],
)
def test_keys_that_are_gone_refuse_and_no_new_one_is_made(host, there, how):
    if there != "nothing":
        keys(host)
    if there == "another file":
        host.plant(paths.KEYRING / "README", b"x")
    if how != "a repair":
        host.podman.volumes.add(oneoff.DATA_VOLUME)
    before = host.snapshot()
    for look in (install_config.key_needed, make):
        with pytest.raises(HookFailed) as refused:
            look(Hook(host, installed=how == "a repair"))
        assert "holds no key. Without its keys the credentials" in refused.value.reason
        assert "parish password manager" in refused.value.advice
        assert "belongs to 10001:10001 and has mode 0400" in refused.value.advice
        assert refused.value.advice.endswith(state.HELP)
    assert host.snapshot() == before and host.podman.started == []


def test_a_directory_with_something_else_in_it_is_not_taken_for_empty(host):
    keys(host)
    host.plant(paths.KEYRING / "my.key", SECRET)
    before = host.snapshot()
    with pytest.raises(HookFailed, match="has no key of Sync's, but it has my.key"):
        make(Hook(host))
    assert host.snapshot() == before


def test_a_podman_that_does_not_say_whether_there_is_data_refuses(host):
    host.podman.scripted["volume"] = [Outcome(125, b"no")]
    with pytest.raises(HookFailed, match="Could not tell whether the volume"):
        make(Hook(host))
    assert host.podman.started == []


@pytest.mark.parametrize(
    ("what", "made", "words", "advice"),
    [
        (
            paths.KEYRING,
            {"uid": 0, "gid": 0},
            "belongs to user 0 and group 0",
            "sudo chown 10001:10001 /etc/parishkit-sync/keys",
        ),
        (
            paths.KEYRING,
            {"mode": 0o755},
            "has mode 0755",
            "sudo chmod 0700 /etc/parishkit-sync/keys",
        ),
        (
            paths.KEYRING / KEY,
            {"uid": 0, "mode": 0o644},
            "belongs to user 0 and group 10001 and has mode 0644",
            f"sudo chown 10001:10001 {paths.KEYRING / KEY} && "
            f"sudo chmod 0400 {paths.KEYRING / KEY}",
        ),
        (
            paths.KEYRING / KEY,
            {"mode": 0o440},
            "has mode 0440",
            f"sudo chmod 0400 {paths.KEYRING / KEY}",
        ),
    ],
)
@pytest.mark.parametrize("installed", [False, True])
def test_a_wrong_owner_or_mode_refuses_with_the_exact_command(
    host, what, made, words, advice, installed
):
    keys(host, KEY)
    for name, value in made.items():
        setattr(host._lookup(what), name, value)
    before = host.snapshot()
    with pytest.raises(HookFailed) as refused:
        make(Hook(host, installed))
    assert refused.value.reason.startswith(f"{what} {words}. The keyring and its keys")
    assert refused.value.advice == f'Run "{advice}". Then run the installer again.'
    assert host.snapshot() == before


def test_everything_that_is_wrong_is_in_one_refusal_with_every_command(host):
    keys(host, OLD_KEY, KEY, uid=0)
    host._lookup(paths.KEYRING).mode = 0o750
    with pytest.raises(HookFailed) as refused:
        make(Hook(host, installed=True))
    first, second = paths.KEYRING / OLD_KEY, paths.KEYRING / KEY
    assert refused.value.reason.startswith(
        f"{paths.KEYRING} has mode 0750; {first} belongs to user 0 and group 10001; "
        f"{second} belongs to user 0 and group 10001. The keyring and its keys"
    )
    assert refused.value.advice == (
        f'Run "sudo chmod 0700 {paths.KEYRING} && sudo chown 10001:10001 {first} && '
        f'sudo chown 10001:10001 {second}". Then run the installer again.'
    )


@pytest.mark.parametrize(
    ("size", "whole"), [(43, False), (44, True), (256, True), (257, False)]
)
def test_a_key_has_a_size_that_sync_reads(host, size, whole):
    keys(host, KEY)
    host._lookup(paths.KEYRING / KEY).content = (SECRET * 6)[:size]
    if whole:
        assert not make(Hook(host))
    else:
        with pytest.raises(HookFailed, match=f"not a whole key, by its size of {size}"):
            make(Hook(host))
    assert install_config.KEY_SIZES[1] == keyring.MAX_FILE_BYTES


@pytest.mark.parametrize("look", [install_config.key_needed, make])
def test_a_settings_directory_that_others_can_write_is_refused(host, look):
    host._lookup(paths.CONFIG_DIR).mode = 0o777
    before = host.snapshot()
    with pytest.raises(HookFailed, match=f"^{paths.CONFIG_DIR} "):
        look(Hook(host))
    assert host.snapshot() == before and host.podman.started == []


def test_a_settings_directory_that_is_not_there_has_no_key_and_gets_none(tmp_path):
    host = SyncHost()
    host.plant_dir(paths.CONFIG_DIR.parent)
    assert install_config.key_needed(Hook(host))
    with pytest.raises(HookFailed, match=f"^{paths.CONFIG_DIR} is not there"):
        make(Hook(host))
    assert host.podman.started == []


@pytest.mark.parametrize("installed", [False, True])
def test_a_keyring_that_the_disk_does_not_give_is_refused(host, installed):
    keys(host, KEY)
    hook = Hook(host, installed)

    def fails(*_):
        raise OSError(5, "Input/output error")

    hook.store.stat_at = fails
    with pytest.raises(HookFailed, match="could not be looked at .Input/output error"):
        install_config.key_needed(hook)


@pytest.mark.parametrize("there", [(), (OLD_KEY,)])
def test_a_cut_runs_directory_that_cannot_be_removed_is_refused(host, there):
    if there:
        keys(host, *there)
    host.plant(paths.NEW_KEYRING / "x", b"x")
    hook = Hook(host)

    def fails(at, name):
        raise NotRemoved((name,), "is on another filesystem")

    hook.store.remove_tree_at = fails
    before = host.snapshot()
    with pytest.raises(HookFailed, match="which an earlier run left, could not be"):
        make(hook)
    assert host.snapshot() == before and host.podman.started == []


def test_a_signal_leaves_a_key_that_the_next_run_removes_whatever_it_finds(host):
    # After a signal the store stops in the clean-up as well.
    signalled = []

    def stop():
        if signalled:
            raise Interrupted(15)

    real = host.podman.answers["--keyring-dir"]

    def answer(options, words):
        ended = real(options, words)
        signalled.append(True)
        return ended

    host.podman.answers["--keyring-dir"] = answer
    with pytest.raises(Interrupted):
        make(Hook(host, stop=stop))
    assert host.names(paths.NEW_KEYRING) == [KEY]
    assert host.stat(paths.KEYRING) is None
    # Somebody puts the old keys back before the next run.
    keys(host, OLD_KEY)
    before = below(host)
    assert not make(Hook(host))
    for found in host.reboots():
        assert found.stat(paths.NEW_KEYRING) is None and below(found) == before


def test_a_keyring_that_appears_before_the_move_is_left_and_said(host):
    real = host.podman.answers["--keyring-dir"]

    def answer(options, words):
        ended = real(options, words)
        keys(host, OLD_KEY)
        return ended

    host.podman.answers["--keyring-dir"] = answer
    with pytest.raises(HookFailed, match="Something was put at .* left as it is"):
        make(Hook(host))
    assert host.names(paths.KEYRING) == [OLD_KEY]
    assert host.stat(paths.NEW_KEYRING) is None


@pytest.mark.parametrize("how", ["link", "a file", "a linked key", "a short key"])
def test_what_is_no_keyring_or_no_key_refuses_and_stays(host, how):
    if how == "link":
        host.plant_link(paths.KEYRING, "/srv")
    elif how == "a file":
        host.plant(paths.KEYRING, b"x")
    else:
        keys(host, OLD_KEY)
        if how == "a linked key":
            host.plant_link(paths.KEYRING / KEY, "/srv/key")
        else:
            host._lookup(paths.KEYRING / OLD_KEY).content = b"cut"
    words = "is not a directory|is not a plain file|is not a whole key"
    before = host.snapshot()
    for installed in (False, True):
        with pytest.raises(HookFailed, match=words) as refused:
            make(Hook(host, installed))
        assert "U0VD" not in str(refused.value) and "cut" not in str(refused.value)
    assert host.snapshot() == before


@pytest.mark.parametrize(
    "answer",
    [
        lambda host: lambda *_: Outcome(1, b"parishkit-sync: no space"),
        lambda host: lambda *_: Outcome(None, timed_out=True),
        lambda host: lambda *_: Outcome(raises=Interrupted(15)),
        lambda host: creates(host, name=None),
        lambda host: creates(host, name="odd.key"),
        lambda host: creates(host, uid=0),
        lambda host: creates(host, mode=0o644),
        # A whole key, whose last flush failed.
        lambda host: leaves(host, 1, KEY),
        lambda host: leaves(host, 0, KEY, OLD_KEY),
        lambda host: leaves(host, 0, KEY, f".{KEY}.tmp"),
    ],
)
def test_a_key_that_is_not_made_as_it_must_be_leaves_nothing(host, answer):
    host.podman.answers["--keyring-dir"] = answer(host)
    with pytest.raises((HookFailed, Interrupted)):
        make(Hook(host))
    assert host.stat(paths.KEYRING) is None and host.stat(paths.NEW_KEYRING) is None
    host.podman.containers.clear()
    host.podman.answers["--keyring-dir"] = creates(host)
    assert make(Hook(host))


@pytest.mark.parametrize("how", ["power cut", "kill", "failure"])
def test_a_keyring_cut_at_any_step_is_whole_or_made_again(tmp_path, how):
    probe = begun(tmp_path)
    make(Hook(probe))
    seen = set()
    for index in range(len(probe.operations)):
        host = begun(tmp_path)
        if how == "failure":
            host.failures[index] = OSError(5, "Input/output error")
        else:
            host.cut_at = index
        with contextlib.suppress(PowerCut, OSError, NotFlushed, HookFailed):
            make(Hook(host))
        if how == "failure":
            host.failures.clear()
            after = [host]
        else:
            after = host.reboots() if how == "power cut" else [host.killed()]
        for found in after:
            # Never a part of a keyring at its name.
            there = found.stat(paths.KEYRING)
            assert there is None or found.names(paths.KEYRING) == [KEY]
            seen.add(there is None)
            before = there and below(found)
            answers(found, tmp_path)
            found.podman.containers.clear()
            made = make(Hook(found))
            assert made == (there is None)
            for last in found.reboots():
                assert last.names(paths.KEYRING) == [KEY]
                assert last.stat(paths.NEW_KEYRING) is None
                assert before is None or below(last) == before
    assert seen == {True, False}


# The portal's name.


def name(hook, wanted=NAME):
    one_offs = calls.OneOffs(RUN_ID)
    return install_config.portal_name(hook, one_offs, WORK, IMAGE, wanted)


def write(host, value, text=YAML):
    host.plant(paths.SYNC_YAML, text.format(value).encode(), mode=0o644)


def test_a_first_install_writes_the_file_that_sync_reads(host, tmp_path):
    hook = Hook(host)
    assert install_config.name_differs(hook, NAME)
    assert name(hook) and hook.notes == []
    assert host.stat(paths.SYNC_YAML) == ("file", 0o644, 0, 0)
    place = tmp_path / "written.yaml"
    place.write_bytes(host.read(paths.SYNC_YAML))
    found = runtime.load(place)
    assert found.allowed_hosts == (NAME,) and found.trusted_proxies == ()
    # The command that setup shows for a copy of the key names the host's path.
    assert found.keyring_host_dir == str(paths.KEYRING)
    assert found.bind == runtime.DEFAULT_BIND
    assert hosts(host) == [NAME]
    assert state.read_pending(host.durable()) == ("restart",)
    # The next part fills in the subnet, over the same file.
    host.podman.networks[oneoff.NETWORK] = ["10.89.0.0/24"]
    assert hostfiles.trusted_proxies(
        *(host.durable(), host.run, calls.OneOffs("b" * 16), WORK, IMAGE), print
    )
    text = host.read(paths.SYNC_YAML).decode()
    assert "\ntrusted_proxies: [10.89.0.0/24]\n" in text
    assert hosts(host) == [NAME]
    assert not install_config.name_differs(Hook(host), NAME)
    assert not name(Hook(host))
    assert host.read(paths.SYNC_YAML).decode() == text


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (NAME, NEXT),
        (f'"{NAME}"', NEXT),
        ("", NEXT),
        (f"{NAME.upper()}", NEXT),
        # An administrator's other names stay, as they are written.
        (f"{NAME}, '{EXTRA}', .example.net", f"{NEXT}, '{EXTRA}', .example.net"),
        (f"{NAME}, {NEXT}, {EXTRA},", f"{NEXT}, {EXTRA}"),
    ],
)
def test_only_the_first_name_changes(host, before, after):
    record(host, hosts=[NAME], later=1)
    write(host, before)
    hook = Hook(host, installed=True)
    assert install_config.name_differs(hook, NEXT)
    assert name(hook, NEXT) and hook.notes == []
    assert host.read(paths.SYNC_YAML).decode() == YAML.format(after)
    kept = json.loads(host.read(paths.HOST_FILES))
    assert kept == {
        **{"files": {}, "subnets": ["10.89.0.0/24"]},
        **{"hosts": [NEXT], "later": 1},
    }


@pytest.mark.parametrize("known", [{}, {"hosts": [NEXT]}])
def test_a_name_in_capitals_is_written_in_lowercase_and_said(host, known):
    # The updater takes only a lowercase name from this file.
    record(host, **known)
    write(host, f"Sync.Example.org, {EXTRA}")
    hook = Hook(host, installed=True)
    assert install_config.name_differs(hook, NAME) and name(hook)
    text = host.read(paths.SYNC_YAML).decode()
    assert text == YAML.format(f"{NAME}, {EXTRA}")
    (said,) = hook.notes
    assert said.endswith(f"in lowercase: {NAME}, not Sync.Example.org.")
    assert hostfiles.HOST.fullmatch(NAME)


@pytest.mark.parametrize("comment", ["", "  # names"])
def test_windows_line_endings_stay(host, comment):
    record(host, hosts=[NAME])
    text = YAML.replace("  # names", comment).replace("\n", "\r\n")
    write(host, NAME, text)
    assert name(Hook(host, installed=True), NEXT)
    assert host.read(paths.SYNC_YAML).decode() == text.format(NEXT)


@pytest.mark.parametrize("value", [NAME, f'"{NAME}", {EXTRA}'])
@pytest.mark.parametrize("known", [{}, {"hosts": [NAME]}, {"hosts": [NEXT]}])
def test_a_file_that_has_the_name_is_not_written(host, value, known):
    # Also where somebody had put it there by hand, as the refusal says to.
    record(host, **known)
    write(host, value)
    hook = Hook(host, installed=True)
    assert not install_config.name_differs(hook, NAME)
    assert not name(hook)
    assert host.read(paths.SYNC_YAML).decode() == YAML.format(value)
    assert hosts(host) == [NAME] and host.podman.started == []
    assert state.read_pending(host.durable()) == ()


@pytest.mark.parametrize("known", [{}, {"hosts": [NAME]}])
@pytest.mark.parametrize("wanted", [NAME, NEXT])
def test_a_name_that_somebody_wrote_by_hand_refuses_naming_both(host, known, wanted):
    record(host, **known)
    write(host, "other.example.org")
    before = host.snapshot()
    for look in (install_config.name_differs, name):
        with pytest.raises(HookFailed) as refused:
            look(Hook(host, installed=True), wanted)
        assert "has other.example.org as the portal's name" in refused.value.reason
        assert f"this run was given {wanted}" in refused.value.reason
        assert f"If {wanted} is right, write it in" in refused.value.advice
    assert host.snapshot() == before and host.podman.started == []


@pytest.mark.parametrize("bad", ["none", "missing", "damaged"])
def test_without_a_record_it_is_not_said_that_sync_did_not_write_a_name(host, bad):
    if bad == "missing":
        host.durable().remove(paths.HOST_FILES)
    elif bad == "damaged":
        host.plant(paths.HOST_FILES, b"{")
    write(host, "other.example.org")
    with pytest.raises(HookFailed) as refused:
        install_config.name_differs(Hook(host, installed=True), NAME)
    assert "there is no record of the name that Sync wrote there" in str(refused.value)
    assert "did not write" not in str(refused.value)


@pytest.mark.parametrize("value", ["'*'", ".example.org", f"{NEXT}.", "sync.local"])
def test_what_the_installer_refuses_is_never_advised_as_the_name(host, value):
    record(host, hosts=[NAME])
    write(host, value)
    with pytest.raises(HookFailed) as refused:
        install_config.name_differs(Hook(host, installed=True), NAME)
    assert refused.value.advice == (
        f"That cannot be the portal's own name. Write {NAME} before it in that list. "
        f"Then run the installer again. {hostfiles.RESTART}"
    )


def test_a_missing_file_is_made_again_on_a_repair_and_said(host):
    record(host, hosts=[NAME])
    hook = Hook(host, installed=True)
    # For the summary: first what would hide the old data.
    warning = install_config.missing(hook)
    found = [
        warning.index(word)
        for word in ("database or data_dir", "bind", "names", "proxies", "copy")
    ]
    assert warning.startswith("Warning: ") and found == sorted(found)
    assert install_config.missing(Hook(host)) is None
    assert name(hook)
    assert f"allowed_hosts: [{NAME}]\n" in host.read(paths.SYNC_YAML).decode()
    (said,) = hook.notes
    assert said.startswith("/etc/parishkit-sync/sync.yaml was missing")
    assert install_config.missing(hook) is None


@pytest.mark.parametrize("bad", [b"", b"{}\n", None, [NAME, 1], NAME])
def test_a_bad_record_is_never_made_a_good_one(host, bad):
    write(host, NAME)
    if bad is None:
        host.durable().remove(paths.HOST_FILES)
    elif isinstance(bad, bytes):
        host.plant(paths.HOST_FILES, bad)
    else:
        record(host, hosts=bad)
    before = host.snapshot()
    with pytest.raises(HookFailed, match="record of the files.*cannot be used"):
        name(Hook(host, installed=True))
    assert host.snapshot() == before


@pytest.mark.parametrize("bad", ["", "a b", "Sync.example.org", "x.org]\nbind: y"])
def test_what_is_no_name_never_gets_into_the_file(host, bad):
    with pytest.raises(HookFailed, match="is not a public name for the portal"):
        name(Hook(host), bad)
    assert host.stat(paths.SYNC_YAML) is None


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("bind: a:1\n", "no line for allowed_hosts"),
        (f"allowed_hosts:\n  - {NAME}\n", "no line for allowed_hosts"),
        (f"allowed_hosts: [{NAME}]\n" * 2, "no line for allowed_hosts"),
        (f"allowed_hosts: [{NAME} x]\n", "no line for allowed_hosts"),
        (f"allowed_hosts: [{NAME}]\nodd: 1\n", "Sync cannot read"),
        (f'bind: "a\nallowed_hosts: [{NAME}]\n "\n', "would not give Sync the right"),
    ],
)
def test_a_file_that_cannot_be_changed_surely_is_refused(host, text, words):
    record(host, hosts=[NAME])
    host.plant(paths.SYNC_YAML, text.encode(), mode=0o644)
    with pytest.raises(HookFailed, match=words):
        name(Hook(host, installed=True), NEXT)
    assert host.read(paths.SYNC_YAML).decode() == text
    assert hosts(host) == [NAME]
    assert state.read_pending(host.durable()) == ()


@pytest.mark.parametrize("there", [True, False])
def test_a_save_made_during_the_run_is_not_lost(host, there):
    record(host, hosts=[NAME])
    if there:
        write(host, NAME)
    real, saved = host.podman.answers["bootstrap"], YAML.format(f"{NAME}, {EXTRA}")

    def answer(options, words):
        ended = real(options, words)
        host.plant(paths.SYNC_YAML, saved.encode(), mode=0o644)
        return ended

    host.podman.answers["bootstrap"] = answer
    with pytest.raises(HookFailed, match="changed by somebody while this run"):
        name(Hook(host, installed=True), NEXT)
    assert host.read(paths.SYNC_YAML).decode() == saved
    host.podman.answers["bootstrap"] = real
    assert name(Hook(host, installed=True), NEXT)
    text = host.read(paths.SYNC_YAML).decode()
    assert text == YAML.format(f"{NEXT}, {EXTRA}")


@pytest.mark.parametrize("how", ["power cut", "kill", "failure"])
@pytest.mark.parametrize("there", [True, False], ids=["changed", "new"])
@pytest.mark.parametrize("then", [NAME, NEXT, EXTRA])
def test_a_name_cut_at_any_step_ends_right_whatever_the_next_run_is_given(
    tmp_path, how, there, then
):
    # Between the record and the file, and between the file and the record: the name
    # that is there is then always one that the record has as Sync's own.
    def start():
        host = begun(tmp_path)
        if there:
            record(host, hosts=[NAME])
            write(host, NAME)
        return host

    probe = start()
    name(Hook(probe, there), NEXT)
    done = probe.read(paths.SYNC_YAML)
    seen = set()
    for index in range(len(probe.operations)):
        host = start()
        if how == "failure":
            host.failures[index] = OSError(5, "Input/output error")
        else:
            host.cut_at = index
        with contextlib.suppress(PowerCut, OSError, NotFlushed, HookFailed):
            name(Hook(host, there), NEXT)
        if how == "failure":
            host.failures.clear()
            after = [host]
        else:
            after = host.reboots() if how == "power cut" else [host.killed()]
        for found in after:
            new = bool(found.stat(paths.SYNC_YAML)) and (
                found.read(paths.SYNC_YAML) == done
            )
            seen.add((new, tuple(hosts(found) or ())))
            if new:
                assert "restart" in state.read_pending(found.durable())
            answers(found, tmp_path)
            found.podman.containers.clear()
            install_config.name_differs(Hook(found, there), then)
            name(Hook(found, there), then)
            # And the power may go right after that too.
            for last in found.reboots():
                text = last.read(paths.SYNC_YAML).decode()
                assert text == done.decode().replace(NEXT, then)
                assert hosts(last) == [then]
    both = (NAME, NEXT) if there else (NEXT,)
    assert {(False, both), (True, both)} <= seen
