"""A fake product for the shared updater's engine (tier L).

``engine`` is every product's; its tests drive it with this product,
which is not Sync or Stewardship: ``neutral.EXAMPLE``'s layout, its state
directory, and a hook for every row of the spec's hooks table, each of
which the test scripts (``FakeProduct``): a value to return, an
exception to raise, seconds to take on the supervisor's fake clock, or
something to do first (``during``). ``FakeReleases`` stands in for the
resolution and verification the engine is given.
"""

import io
from pathlib import PurePosixPath

from parishkit.hosttools import engine, hooks, statefiles
from parishkit.hosttools.layout import StateFiles
from parishkit.hosttools.supervise import Supervisor

from .fakecurl import scripted
from .fakehost import FakeHost
from .neutral import EXAMPLE
from .test_supervise import Fake

FILES = StateFiles(PurePosixPath("/var/lib/parishkit-example"))
IMAGE = "ghcr.io/example/example@sha256:"
PROXY = "ghcr.io/example/proxy@sha256:"
DIGEST = IMAGE + "a" * 64
RUNNING = hooks.Release(
    "example-v1.0.0", "1.0.0", DIGEST, {"proxy_image": PROXY + "1" * 64}, "record 1"
)
TARGET = hooks.Release(
    "example-v1.1.0", "1.1.0", IMAGE + "b" * 64, {"proxy_image": PROXY + "2" * 64}
)
# A release newer than the target, which only a tag names (a fix that
# ``--resume --to`` goes on to, #3577).
NEWER = hooks.Release(
    "example-v1.2.0", "1.2.0", IMAGE + "e" * 64, {"proxy_image": PROXY + "3" * 64}
)
UPDATER = {"release": "example-v1.1.0", "sha256": "c" * 64}
# Where the fake keeps the image its containers run, on the disk, as
# ``change`` and ``rollback`` leave it: what ``running_release`` answers.
RUNS = PurePosixPath("/srv/example/runs")
# The file a run is started from unless a test says otherwise: a copy, not
# the installed updater. ``installed`` plants it.
LAUNCHER = ("/usr/bin/python3", "-IS", "/opt/example/example-update")
# Where the fake product takes a target's updater out to (``fetch``).
TAKEN = PurePosixPath("/run/parishkit-example-update/updater")
# The one call the fake product's hooks run held, when a test has them
# run one.
HELD = ("/usr/bin/true",)
# The page of the fake product's site that HT-R-027's check asks for.
PAGE = "https://www.example.org/sign-in"
# Each host-changing hook's declared limit, in seconds.
LIMITS = {name: 600.0 for name, hook in hooks.HOOKS.items() if hook.changes}
# The group /var/log is writable by on stock Ubuntu (syslog's).
SYSLOG = 102


class FakeProduct:
    """Every hook of the table, each recording its call (``calls``) and
    doing what the test scripts by its name: ``during`` (run first, given
    the context), ``takes`` (seconds on ``fake``'s clock), ``raises`` (an
    exception) and ``returns`` (the value; None if not set). The image
    that runs is ``host``'s ``RUNS``: ``change`` puts its target's there,
    ``rollback`` the running one's, and ``running_release`` answers it
    (the running one's while there is none)."""

    def __init__(self, fake, host):
        self.fake, self.host = fake, host
        self.calls = []
        self.contexts = {}
        self.during, self.takes, self.raises = {}, {}, {}
        self.returns = {
            "running_release": DIGEST,
            "images": [TARGET.image],
            "preflight": [],
            "disk_needs": {},
            "busy": [],
            "health": [],
            "serving": [],
            "page": PAGE,
            "schema_read": "fingerprint",
            "backup": "the copy",
            "change": "the report",
        }

    def hook(self, name):
        """The hook ``name``, as the test scripts it."""

        def hook(context, *inputs):
            self.calls.append((name, *inputs))
            self.contexts[name] = context
            if name in self.during:
                self.during[name](context)
            self.fake.clock += self.takes.get(name, 0)
            if name in self.raises:
                raise self.raises[name]
            if name in ("change", "rollback"):
                image = inputs[0].image if name == "change" else RUNNING.image
                self.host.plant(RUNS, image.encode())
            if name == "running_release" and self.host.read(RUNS) is not None:
                return self.host.read(RUNS).decode()
            return self.returns.get(name)

        return hook

    def names(self):
        """The hooks called, in order, without their inputs."""
        return [call[0] for call in self.calls]

    def in_turn(self, name, *answers):
        """Have the hook ``name`` return ``answers`` call by call, the last
        kept for every call after: ``busy``'s, say, which a run asks in
        stage 2 (HT-R-048's cheap check, #3616) and twice in stage 4.
        It takes the hook's ``during`` slot, replacing one set before (so
        it cannot be combined with another), and needs at least one
        answer; a ``raises`` for the hook still wins."""
        assert answers, "in_turn needs at least one answer"
        left = list(answers)

        def next_answer(context):
            self.returns[name] = left.pop(0) if len(left) > 1 else left[0]

        self.during[name] = next_answer

    def module(
        self, without=(), limits=None, covers=None, gid=None, renotify=False, **held
    ):
        """The module with every hook but ``without``, and ``renotify`` only
        if asked for, since every run after a trouble calls it; its hooks
        hold ``HELD`` alone, unless ``held`` gives other ``programs`` and
        ``holds``."""
        without = without if renotify else (*without, "renotify")
        given = {name: self.hook(name) for name in hooks.HOOKS if name not in without}
        limits = LIMITS if limits is None else limits
        held = {"programs": (HELD[0],), "holds": holds_only(HELD)} | held
        return hooks.Module(
            "example",
            EXAMPLE,
            FILES,
            given,
            "example_image",
            limits,
            covers or {},
            gid,
            **held,
        )


def holds_only(*calls):
    """A module's check of its held calls (``hooks.Module.holds``) that
    holds exactly ``calls``."""
    return lambda argv, store: tuple(argv) in calls


class FakeReleases:
    """The running release by its digest, the target's images fetched and
    the schema compared, each refused (``ValueError``) as ``refuse``
    says, by method name; ``seen`` records each call, ``ready`` each
    ``begin`` and ``end``, and ``run`` is the run ``begin`` was given;
    ``records`` are the verified records ``record`` gives, by tag, and
    ``differs`` the tags whose fingerprint the database differs from."""

    def __init__(self):
        self.refuse = {}
        self.seen, self.ready, self.run = [], [], None
        self.records, self.differs = {}, ()

    def _act(self, name, *arguments):
        """Record a call and refuse it if the test says so."""
        self.seen.append((name, *arguments))
        if name in self.refuse:
            raise ValueError(self.refuse[name])

    def begin(self, run):
        """Make ready, given the engine's run."""
        self.run = run
        self.ready.append(("begin", run.stage, len(run.held)))
        if "begin" in self.refuse:
            raise ValueError(self.refuse["begin"])

    def end(self):
        """Undo what ``begin`` made; recorded first, so that an ``end``
        without a ``begin`` shows in ``ready`` too."""
        where = () if self.run is None else (self.run.stage, len(self.run.held))
        self.ready.append(("end", *where))

    def identify(self, digest):
        """The release whose image the digest is."""
        self._act("identify", digest)
        return {each.image: each for each in (RUNNING, TARGET, NEWER)}[digest]

    def named(self, digest):
        """The release whose image the digest is, named by the image
        itself (``--record-running``)."""
        self._act("named", digest)
        return {each.image: each for each in (RUNNING, TARGET, NEWER)}[digest]

    def fetch(self, target, digests, updater=None):
        """Verify and pull the target's images; given the ``updater`` its
        record names (a run that updates itself first), return where the
        product took it out to, ``TAKEN``."""
        if updater is None:
            self._act("fetch", target, digests)
            return None
        self._act("fetch", target, digests, updater)
        return TAKEN

    def record(self, tag):
        """The verified record of the release ``tag`` (``--install-self``):
        ``records``' for it."""
        self._act("record", tag)
        return self.records[tag]

    def check_schema(self, release, fingerprint):
        """Compare a schema's fingerprint with a release's."""
        self._act("check_schema", release, fingerprint)
        if release.tag in self.differs:
            raise hooks.Differs("1 difference, named above. Report it.")

    def resolve(self, tag, running):
        """The release a tag names, the target for None (the eligible
        one), given the running release; ``ValueError`` for any other
        (the engine's, under the locks)."""
        self._act("resolve", tag, running.tag)
        found = {None: TARGET, **{each.tag: each for each in (RUNNING, TARGET, NEWER)}}
        if tag not in found:
            raise ValueError(f"no release {tag}")
        return found[tag]


def installed(release=RUNNING):
    """A fake host with the example product installed, running
    ``release``: /run for the locks, /var/log as stock Ubuntu has it, the
    state directory with ``state.json``, and the file ``LAUNCHER`` starts."""
    host = FakeHost()
    host.plant_dir("/run")
    host.plant_dir("/var")
    host.plant_dir("/var/log", mode=0o775, gid=SYSLOG)
    host.plant_dir(FILES.directory, mode=0o700)
    host.plant(LAUNCHER[-1], b"PK a copy", mode=0o755)
    statefiles.write_state(host.durable(), FILES, {"release": release.tag, "extra": 1})
    return host


class Machine:
    """A run's world: the host, the supervisor's fake, the product and its
    releases; ``update`` runs the engine once over it. The site answers
    at ``PAGE`` unless a test scripts the host's curl."""

    def __init__(self, host=None, fake=None):
        self.host = host or installed()
        self.host.curl.defaults[PAGE] = scripted()
        self.fake = fake or Fake()
        self.product = FakeProduct(self.fake, self.host)
        self.releases = FakeReleases()
        self.runs = 0

    def update(
        self,
        target=TARGET,
        handoff=None,
        run_id=None,
        now=False,
        kind=None,
        timing=None,
        updater=UPDATER,
        launcher=LAUNCHER,
        arguments=None,
        **module,
    ):
        """Run the engine once, to ``target`` (a ``hooks.Release``, or an
        ``engine.Wanted`` tag it resolves), as a run of ``kind`` (None, or
        ``engine.RESUME``, ``engine.RECORD`` or ``engine.INSTALL``), with
        the update policy ``timing`` (``timer.Timing``) if given, as the
        ``updater`` started by ``launcher``; return the run and its exit
        status."""
        self.runs += 1
        supervisor = Supervisor(self.fake, None, held=())
        run = engine.Update(
            self.product.module(**module),
            self.host,
            supervisor,
            launcher,
            self.releases,
            run_id or f"run-{self.runs}",
            updater,
            now=now,
            kind=kind,
            timing=timing,
            arguments=arguments or (["--now"] if now else ["--timer"]),
            environment={"LANG": "C"},
            terminal=io.StringIO(),
            errors=io.StringIO(),
        )
        status = run.perform(target, handoff)
        return run, status
