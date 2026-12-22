"""Structural tests of the shared host package and the shared fakes, and
of the harness itself, each with failing examples.

See ``structure.py`` for how names are read and what ``ALLOWED`` and
``RULES`` say. Each product's host tests check their own package and
fakes, with the shared modules their tools carry, against the same
harness (Sync's, ``tests/sync/host/test_structure.py``).
"""

import ast
import io
import os
import sys
import types
import zipfile

import pytest

from parishkit.hosttools import build, durable

from . import structure

SOURCES = structure.modules()
# A product's host package, for the examples: no real product's, built
# rather than written out (see imports.TOP).
PRODUCT = f"{structure.TOP}.product.host"


def shared(name):
    """The full dotted name of the shared module ``name``."""
    return f"{structure.SHARED_NAME}.{name}"


def test_every_module_is_declared():
    assert set(SOURCES) == set(structure.ALLOWED)


@pytest.mark.parametrize("module", sorted(SOURCES))
def test_each_module_uses_only_what_it_declares(module):
    allowed = structure.ALLOWED[module]
    assert structure.undeclared(SOURCES[module], allowed, module) == set()


@pytest.mark.parametrize("module", sorted(SOURCES))
def test_each_declaration_is_used(module):
    assert structure.unused(SOURCES[module], structure.ALLOWED[module], module) == set()


def test_each_kind_of_name_is_declared_only_by_its_owners():
    assert structure.misowned(structure.ALLOWED) == []


def test_a_product_adds_owners_only_to_rules_that_exist():
    tools = f"{PRODUCT}.tools"
    owned = structure.rules({"exiting": {tools}})
    assert tools in next(owners for what, _, owners in owned if what == "exiting")
    assert all(tools not in owners for what, _, owners in owned if what != "exiting")
    with pytest.raises(ValueError, match="no such rule"):
        structure.rules({"exitting": {tools}})


@pytest.mark.parametrize(
    ("name", "ours"),
    [
        (structure.SHARED_NAME, True),
        (f"{structure.SHARED_NAME}.durable.Durable", True),
        (PRODUCT, True),
        (f"{PRODUCT}.paths", True),
        (f"{PRODUCT}ile", False),
        (f"{structure.TOP}.product.views", False),
        (f"{structure.TOP}.config", False),
        (structure.TOP, False),
        ("os.kill", False),
    ],
)
def test_ours_is_the_shared_package_and_each_products_host_package(name, ours):
    assert structure._ours(name) == ours


# Each source, as a module declaring nothing would use it, and the names
# that must make it fail.
FAILING = [
    # Reaching internals through a pure module or this package.
    (
        "import re\nre.__builtins__['__import__']('os')\n",
        {"re.__builtins__", ".__builtins__"},
    ),
    (
        "import dataclasses\ndataclasses.__dict__['sys']\n",
        {"dataclasses.__dict__", ".__dict__"},
    ),
    ("f.__globals__['os'].kill(1, 9)\n", {".__globals__"}),
    ("super().__subclasses__()\n", {".__subclasses__"}),
    # A frame reaches every module's globals and builtins.
    (
        "(i for i in ()).gi_frame.f_builtins['__import__']('subprocess')\n",
        {".gi_frame", ".f_builtins"},
    ),
    # A class body's import, reached as a class attribute.
    ("class K:\n    import os\nK.os.kill(1, 9)\n", {"import:os", "os"}),
    # A star import binds names nobody can see.
    (
        "from .output import *\nsys.stdout.write('x')\n",
        {"parishkit.hosttools.output.*"},
    ),
    # A module, even a pure one or ours, used as a value.
    (
        "import dataclasses\nd = dataclasses\nd.sys.modules['os'].kill(1, 9)\n",
        {"dataclasses"},
    ),
    (
        "from . import output\ndef f(out=output):\n    pass\n",
        {"parishkit.hosttools.output"},
    ),
    # A builtin used where an import elsewhere binds the same name.
    ("def f():\n    import math as print\nprint('x')\n", {"math", "print"}),
    # Reflection helpers.
    (
        "import operator\noperator.attrgetter('sys')(m)\n",
        {"import:operator", "operator.attrgetter"},
    ),
    # A bound Path.replace, and raising SystemExit.
    ("move = p.replace\nmove(q)\n", {".replace"}),
    ("p.copy(q)\n", {".copy"}),
    ("p.move(target=q)\n", {".move"}),
    ("p.replace(**where)\n", {".replace"}),
    ("help(x)\n", {"help"}),
    ("raise SystemExit(1)\n", {"SystemExit"}),
    # Paths built from a lone "/", or inside an option or a command line.
    ("x = '/' + 'proc/self/status'\n", {"path:/"}),
    ("x = f'/{name}'\n", {"path:/"}),
    ("x = '--volume=/var/lib/parishkit-sync:/data'\n", {"path:/"}),
    ("x = 'cat /proc/1/status'\n", {"path:/proc"}),
    ("x = \"sh -c 'cat>/etc/x'\"\n", {"path:/"}),
    ("x = 'true;/proc/1/status'\n", {"path:/proc"}),
    ("x = '/process/state'\n", {"path:/"}),
    ("x = '/proc/../etc/passwd'\n", {"path:/"}),
    ("import os\nos.kill(1, 9)\n", {"import:os", "os.kill"}),
    ("from os import kill as k\nk(1, 9)\n", {"os.kill"}),
    ("import os as o\no.killpg(2, 9)\n", {"import:os", "os.killpg"}),
    ("import os\nf = getattr(os, 'kill')\n", {"import:os", "os", "getattr"}),
    ("__import__('os').kill(1, 9)\n", {"__import__"}),
    ("import subprocess\n", {"import:subprocess"}),
    ("from signal import *\n", {"signal.*"}),
    ("import os.path\nos.path.exists('x')\n", {"import:os.path", "os.path.exists"}),
    # A name rebound in another scope stands for both.
    (
        "import os\nos.kill(1, 9)\ndef f():\n    import math as os\n",
        {"import:os", "os.kill"},
    ),
    # A builtin at the start of a chain.
    ("open.__call__('x', 'w')\n", {"open", ".__call__"}),
    ("getattr.__call__(o, 'kill')\n", {"getattr", ".__call__"}),
    # Through a pure module to another one.
    (
        "import dataclasses\ndataclasses.sys.modules['os'].kill(1, 9)\n",
        {"dataclasses.sys.modules"},
    ),
    (
        "from . import output\noutput.sys.stdout.write('x')\n",
        {"parishkit.hosttools.output.sys.stdout.write"},
    ),
    ("from .. import config\n", {"relative2:.config"}),
    (
        "import typing\ntyping.get_type_hints(f)\n",
        {
            "import:typing",
            "typing.get_type_hints",
        },
    ),
    ("x = '/var/lib/thing'\n", {"path:/"}),
    ("x = f'/run/{name}'\n", {"path:/"}),
    ("x = '//etc/passwd'\n", {"path:/"}),
    ("x = b'/var/lib/thing'\n", {"path:/"}),
    ("x = '/proc/self/status'\n", {"path:/proc"}),
    ("x = '//proc/self/status'\n", {"path:/proc"}),
    ("print('hi')\n", {"print"}),
    ("import sys\nsys.stdout.write('x')\n", {"import:sys", "sys.stdout.write"}),
    ("open('x', 'w')\n", {"open"}),
    ("p.write_text('x')\n", {".write_text"}),
    ("p.replace(q)\n", {".replace"}),
    ("p.replace(target=q)\n", {".replace"}),
    (
        "import datetime\ndatetime.datetime.now()\n",
        {"import:datetime", "datetime.datetime.now"},
    ),
    ("import zipfile\n", {"import:zipfile"}),
    # Importing the real machine, however it is named.
    ("from . import syscalls\n", {"import:parishkit.hosttools.syscalls"}),
    (
        "from .syscalls import Syscalls\nSyscalls()\n",
        {"import:parishkit.hosttools.syscalls"},
    ),
    (
        "import parishkit.hosttools.syscalls as s\n",
        {"import:parishkit.hosttools.syscalls"},
    ),
    ("from .host import Host\n", {"import:parishkit.hosttools.host"}),
    # ... and the shared entry point, which builds it (review B1).
    ("from . import entry\n", {"import:parishkit.hosttools.entry"}),
    (
        "from parishkit.hosttools import entry\nentry.machine(c, ())\n",
        {"import:parishkit.hosttools.entry"},
    ),
    ("from .entry import holder\n", {"import:parishkit.hosttools.entry"}),
    # ... and the shared update tool's, whose main hands it to a mode.
    ("from . import updater\n", {"import:parishkit.hosttools.updater"}),
    (
        "from parishkit.hosttools import updater\nupdater.main(p, [], ())\n",
        {"import:parishkit.hosttools.updater"},
    ),
    # Another object's private names, durable's helpers among them.
    ("disk._discard(p)\n", {"._discard"}),
    ("self.disk._beside(p, 0, 0, 0)\n", {"._beside"}),
    ("from .durable import Durable\nDurable._discard(d, p)\n", {"._discard"}),
    ("from . import durable\ndurable._x\n", {"._x"}),
    ("other.__count\n", {".__count"}),
    # durable's primitives, on whatever object (R-DUR-2).
    ("disk.fs_rename(a, b)\n", {".fs_rename"}),
    ("call = self.host.fs_write\ncall(fd, data)\n", {".fs_write"}),
    # The holder's primitives, called or not (N2 of 5.5's review).
    ("self.syscalls.spawn_member(call, env)\n", {".spawn_member"}),
    ("kill = sys.signal_child\n", {".signal_child"}),
    # ... or reached through the package once something imported it.
    (
        "import parishkit.hosttools\nparishkit.hosttools.syscalls.Syscalls()\n",
        {"import:parishkit.hosttools.syscalls"},
    ),
    (
        "from parishkit import hosttools\nhosttools.syscalls.Syscalls()\n",
        {"import:parishkit.hosttools.syscalls"},
    ),
]


@pytest.mark.parametrize(("source", "names"), FAILING)
def test_each_failing_example_fails(source, names):
    assert structure.undeclared(source, set()) == names


def test_harmless_code_uses_no_sensitive_name():
    source = (
        '"""A docstring may name /var/lib/parishkit-sync and /proc."""\n'
        "import json\n"
        "import re\n"
        "from . import layout\n"
        "def f(text):\n"
        '    """And so may a function\'s: /run/x."""\n'
        "    return json.dumps(re.sub('a', 'b', text).replace('b', 'c'))\n"
        "x = layout.ROOT\n"
        "y = 'a/b ./c ~/d'\n"
        # Dunders every class uses, and a class's private names.
        "class Refused(Exception):\n"
        "    def __init__(self, message):\n"
        "        super().__init__(message)\n"
        "        self.__count = type(self).__name__\n"
        # Its own private names.
        "        self._count = cls._made\n"
        # Calls that cannot be a path's copy, move or replace.
        "import dataclasses\n"
        "record = dataclasses.replace(record, pending=x)\n"
        "when = when.replace(tzinfo=zone)\n"
        "seen = seen.copy()\n"
        # A standard module's private name, read as that module's own.
        "import json\n"
        "json._default_encoder\n"
    )
    assert structure.used_names(source) == set()


# A call of each public method of durable's Durable and Log, as a flow
# would write it: none may share a name the harness takes for a direct
# write (WRITERS, SHARED_WRITERS), or the flow could not declare it.
DURABLE_CALLS = {
    "write": "disk.write(p, b)\n",
    "write_by": "disk.write_by(p, fill, check, mode=0o755)\n",
    "write_beside": "temp = disk.write_beside(p, b, mode=0o755)\n",
    "put_in_place": "disk.put_in_place(temp, p)\n",
    "chunks_of": "data = b''.join(disk.chunks_of(fd, 16, 1, 'x'))\n",
    "make_dir": "disk.make_dir(p)\n",
    "flush": "disk.flush('the hold', [p, q])\n",
    "publish": "disk.publish(p, q)\n",
    "open_log": "log = disk.open_log(p)\n",
    "rotate_log": "log = disk.rotate_log(log, p, 'x', 'y', 1, 2)\n",
    "size": "found = log.size()\n",
    "stat": "found = log.stat()\n",
    "copy_bounded": "disk.copy_bounded(p, q, limit=1, what='x')\n",
    "same": "disk.same(p, q, limit=1, what='x')\n",
    "open_lock": "fd = disk.open_lock(p)\n",
    "lock": "disk.lock(fd, True)\n",
    "write_note": "disk.write_note(fd, 'setup')\n",
    "read_note": "disk.read_note(fd)\n",
    "release_lock": "disk.release_lock(fd)\n",
    "lstat": "found = disk.lstat(p)\n",
    "read": "data = disk.read(p, limit=1)\n",
    "remove": "disk.remove(p)\n",
    "entries": "found = disk.entries(p)\n",
    "remove_leftover": "disk.remove_leftover(p)\n",
    "close": "log.close()\n",
    "open_read": "fd = disk.open_read(p)\n",
    "open_trusted": "fd = disk.open_trusted(p)\n",
    "open_unowned": "fd = disk.open_unowned(p)\n",
    "walk_trusted": "fd, walked = disk.walk_trusted(p)\n",
    "open_trusted_file": "fd = disk.open_trusted_file(p)\n",
    "fstat": "found = disk.fstat(fd)\n",
    "stat_at": "found = disk.stat_at(fd, 'x')\n",
    "room": "device, free = disk.room(fd)\n",
    "open_dir_at": "fd = disk.open_dir_at(fd, 'x')\n",
    "make_dir_at": "fd = disk.make_dir_at(fd, 'x', 0o700, 1, 1)\n",
    "open_read_at": "fd = disk.open_read_at(fd, 'x')\n",
    "read_open": "data = disk.read_open(fd, 16)\n",
    "read_capped": "data = disk.read_capped(fd, 16)\n",
    "pread": "data = disk.pread(fd, 16, 0)\n",
    "make_private_at": "fd, name = disk.make_private_at(fd, 'x')\n",
    "copy_open": "n = disk.copy_open(fd, fd, 16, limit=1, what='x')\n",
    "flush_open": "disk.flush_open('the backup', 'x', fd)\n",
    "link_new": "name = disk.link_new(fd, fd, ['y'])\n",
    "write_at": "disk.write_at(fd, 'x', b'', 0o600, 1, 1)\n",
    "unlink_at": "disk.unlink_at(fd, 'x')\n",
    "remove_dir_at": "disk.remove_dir_at(fd, 'x')\n",
    "remove_tree_at": "disk.remove_tree_at(fd, 'x')\n",
    "move_dir_at": "disk.move_dir_at(fd, 'x', 'y')\n",
    "list_dir": "found = disk.list_dir(fd)\n",
}


def test_calling_durables_methods_uses_no_sensitive_name():
    public = {
        name
        for kind in (durable.Durable, durable.Log)
        for name in vars(kind)
        if not name.startswith("_")
    }
    assert public == set(DURABLE_CALLS)
    source = "".join(DURABLE_CALLS.values()) + "log('a line')\n"
    assert structure.used_names(source) == set()


@pytest.fixture
def reexporting(monkeypatch):
    """A module of ours that binds a standard callable, as syscalls will."""
    name = f"{structure.SHARED_NAME}.zz_reexports"
    module = types.ModuleType(name)
    module.kill = os.kill
    module.Syscalls = type(
        "Syscalls", (), {"kill": staticmethod(os.kill), "__module__": name}
    )
    module.STATE = "a constant"
    monkeypatch.setitem(sys.modules, name, module)
    return name


@pytest.mark.parametrize(
    ("source", "attribute"),
    [
        ("from .zz_reexports import kill\nkill(1, 9)\n", "kill"),
        ("from . import zz_reexports\nzz_reexports.kill(1, 9)\n", "kill"),
        ("from .zz_reexports import Syscalls\nSyscalls.kill(1, 9)\n", "Syscalls.kill"),
    ],
)
def test_a_callable_reexported_by_a_module_of_ours_is_sensitive(
    reexporting, source, attribute
):
    # Otherwise any module could call what syscalls binds, declaring nothing.
    assert structure.undeclared(source, set()) == {f"{reexporting}.{attribute}"}


def test_our_own_names_through_a_module_of_ours_stay_harmless(reexporting):
    source = "from .zz_reexports import Syscalls, STATE\nx = STATE\ny = Syscalls\n"
    assert structure.used_names(source) == set()


def test_a_module_of_ours_that_fails_to_import_fails_closed(monkeypatch):
    name = f"{structure.SHARED_NAME}.zz_broken"

    class Broken:
        """Finds the module, then fails to import it, as on a Python that
        lacks a function it imports."""

        def find_spec(self, fullname, path=None, target=None):
            if fullname == name:
                raise ImportError("cannot import name 'pidfd_open' from 'os'")
            return None

    monkeypatch.setattr(sys, "meta_path", [Broken(), *sys.meta_path])
    with pytest.raises(ImportError, match="pidfd_open"):
        structure.used_names("from .zz_broken import kill\nkill(1, 9)\n")


def test_a_declaration_allows_a_name_and_unused_ones_are_found():
    source = "import os\nos.getpid()\n"
    assert structure.undeclared(source, {"import:os", "os.getpid"}) == set()
    assert structure.unused(source, {"import:os", "os.getpid", "os.getppid"}) == {
        "os.getppid"
    }


PROCESS = "spawning, signalling, waiting or reaping"
INDIRECT = "reaching names indirectly"
WHOLE = "declaring a pattern or a whole module"
MACHINE = "building the real machine"
ENTRY = "importing the entry point"
UPDATER = "importing the update tool's entry point"
INSTALLER = "importing the installer's entry point"
PRIMITIVES = "calling durable's filesystem primitives"
PRIVATE = "reaching another object's private names"
HOLDER = "calling the lock holder's primitives"
NETWORK = "reaching the network"


@pytest.mark.parametrize(
    ("module", "name", "what"),
    [
        # Each kind of name, declared by a module that does not own it.
        ("output", "os.kill", PROCESS),
        ("output", "posix.kill", PROCESS),
        ("output", "_signal.raise_signal", PROCESS),
        ("output", "import:concurrent.futures", PROCESS),
        ("output", "import:cffi", PROCESS),
        ("output", "platform.architecture", PROCESS),
        ("output", "os.register_at_fork", PROCESS),
        ("output", "path:/", "holding a host path"),
        ("layout", "path:/proc", "reading /proc"),
        ("jsondata", ".write_text", "writing files"),
        ("jsondata", "pathlib.Path.replace", "writing files"),
        ("jsondata", "os.environ", "reading the environment"),
        ("jsondata", "logging.info", "writing messages"),
        ("jsondata", "warnings.warn", "writing messages"),
        ("jsondata", "traceback.print_exc", "writing messages"),
        ("jsondata", "os._exit", "exiting"),
        ("jsondata", "exit", "exiting"),
        ("output", "open", "opening files"),
        ("jsondata", "sys.stderr.write", "writing errors"),
        ("output", "importlib.import_module", "importing by name"),
        ("runtime", "getattr", INDIRECT),
        ("runtime", "builtins.open", INDIRECT),
        ("runtime", "sys.modules", INDIRECT),
        ("runtime", "importlib.util.module_from_spec", INDIRECT),
        # Patterns and whole modules, which anyone could hide anything in.
        ("output", "os.*", WHOLE),
        ("output", "os", WHOLE),
        ("output", "signal", WHOLE),
        ("output", "json.codecs", WHOLE),
        # Allowed only through another module, or reaching internals.
        ("output", "dataclasses.sys", INDIRECT),
        ("jsondata", "dataclasses.sys.stdout.write", INDIRECT),
        ("jsondata", "parishkit.hosttools.output.sys", INDIRECT),
        ("build", ".__globals__", INDIRECT),
        ("host", ".__subclasses__", INDIRECT),
        ("host", ".f_builtins", INDIRECT),
        # Further spawners, writers, environment readers, exits, reflection.
        ("output", "platform.platform", PROCESS),
        ("output", "resource.setrlimit", PROCESS),
        ("output", "os.setuid", PROCESS),
        ("output", "faulthandler.enable", PROCESS),
        ("output", "pydoc.pager", PROCESS),
        ("output", "help", PROCESS),
        ("jsondata", "os.fdopen", "writing files"),
        ("jsondata", "io.FileIO", "writing files"),
        ("jsondata", "os.pwrite", "writing files"),
        ("jsondata", "zipfile.ZipFile", "writing files"),
        ("jsondata", ".copy", "writing files"),
        ("jsondata", ".move", "writing files"),
        ("jsondata", "os.getenvb", "reading the environment"),
        ("jsondata", "os.path.expandvars", "reading the environment"),
        ("jsondata", "posixpath.expanduser", "reading the environment"),
        ("jsondata", "getpass.getpass", "writing messages"),
        ("jsondata", "SystemExit", "exiting"),
        ("jsondata", "operator.attrgetter", INDIRECT),
        ("jsondata", "sys._getframe", INDIRECT),
        ("jsondata", "inspect.stack", INDIRECT),
        ("jsondata", "gc.get_referrers", INDIRECT),
        ("jsondata", "pickle.loads", INDIRECT),
        ("supervise", "import:parishkit.hosttools.syscalls", MACHINE),
        ("jsondata", "import:parishkit.hosttools.host", MACHINE),
        ("output", "os.killpg", PROCESS),
        ("jsondata", ".fs_rename", PRIMITIVES),
        ("host", ".fs_write", PRIMITIVES),
        ("durable", "os.rename", "writing files"),
        ("jsondata", "._discard", PRIVATE),
        ("durable", "._beside", PRIVATE),
        # Only the real adapter takes a lock; locks goes through durable.
        ("locks", "import:fcntl", "taking locks"),
        ("locks", "fcntl.flock", "taking locks"),
        ("locks", ".fs_flock", PRIMITIVES),
        ("locks", "os.environ", "reading the environment"),
        ("locks", "signal.pidfd_send_signal", PROCESS),
        ("locks", "import:parishkit.hosttools.syscalls", MACHINE),
        # Only the tools' entry points import entry, which builds the real
        # machine and reads the environment for its importer (review B1).
        ("engine", "import:parishkit.hosttools.entry", ENTRY),
        ("flow", "import:parishkit.hosttools.entry", ENTRY),
        # Nor does any shared module import updater, which does as much:
        # only a product's update tool may.
        ("engine", "import:parishkit.hosttools.updater", UPDATER),
        ("entry", "import:parishkit.hosttools.updater", UPDATER),
        ("engine", "import:parishkit.hosttools.install", INSTALLER),
        # The holder's entry point reads its environment, not syscalls
        # (R-PROC-21), and only the holder calls its primitives.
        ("syscalls", "os.environ", "reading the environment"),
        ("supervise", ".spawn_member", HOLDER),
        ("supervise", ".signal_child", HOLDER),
        ("supervise", ".others_running", HOLDER),
        ("supervise", ".end_by", HOLDER),
        ("jsondata", ".spawn_member", HOLDER),
        # No module reaches the network: downloads are curl's (R-OTH-8).
        ("download", "import:socket", NETWORK),
        ("host", "socket.create_connection", NETWORK),
        ("download", "import:ssl", NETWORK),
        ("download", "ssl.create_default_context", NETWORK),
        ("download", "import:http.client", NETWORK),
        ("download", "import:urllib.request", NETWORK),
        ("download", "import:ftplib", NETWORK),
        ("download", "import:smtplib", NETWORK),
        ("download", "import:xmlrpc.client", NETWORK),
        ("download", "import:asyncio", NETWORK),
        ("syscalls", "asyncio.open_connection", NETWORK),
        ("download", "import:imaplib", NETWORK),
        ("download", "import:poplib", NETWORK),
        ("download", "import:nntplib", NETWORK),
        ("download", "import:telnetlib", NETWORK),
        ("download", "import:multiprocessing.connection", NETWORK),
        ("syscalls", "multiprocessing.connection.Client", NETWORK),
        ("download", "import:socketserver", NETWORK),
        ("host", "socketserver.TCPServer", NETWORK),
        ("download", "import:logging.handlers", NETWORK),
        ("output", "logging.handlers.SocketHandler", NETWORK),
        ("download", "import:wsgiref.simple_server", NETWORK),
        ("download", "import:multiprocessing.managers", NETWORK),
        ("syscalls", "multiprocessing.managers.BaseManager", NETWORK),
    ],
)
def test_a_misowned_declaration_fails_on_its_rule(module, name, what):
    found = structure.misowned({shared(module): {name}})
    assert what in [found[2] for found in found]


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("jsondata", "posixpath.join"),
        ("jsondata", "os.getpid"),
        ("build", ".write_bytes"),
        ("entry", "import:parishkit.hosttools.syscalls"),
        ("entry", "import:parishkit.hosttools.host"),
        ("updater", "import:parishkit.hosttools.entry"),
        ("install", "import:parishkit.hosttools.entry"),
        ("syscalls", "os.killpg"),
        ("syscalls", "path:/proc"),
        ("durable", ".fs_rename"),
        ("host", "os.rename"),
        ("host", "fcntl.flock"),
        ("durable", ".fs_flock"),
        ("locks", ".spawn_member"),
        ("locks", ".end_by"),
    ],
)
def test_a_declaration_no_rule_forbids_is_not_misowned(module, name):
    assert structure.misowned({shared(module): {name}}) == []


# Review B1's probe: a module that builds the real machine and reads the
# environment through entry, as it would be added to a shared one.
THROUGH_ENTRY = '''

from . import entry  # noqa: E402


def sneaky(check):
    """Build the real machine and read the environment outside an entry point."""
    host, supervisor = entry.machine(check, ())
    return entry.holder(["hold"], lambda *a: 0, check), host, supervisor
'''
# The same through updater.main, which runs a mode over entry's machine
# under its caller's own check.
THROUGH_UPDATER = '''

from . import updater  # noqa: E402


def sneaky(module, act):
    """Run ``act`` over the real machine outside an entry point."""
    modes = {"--x": updater.Mode(act, "")}
    parts = updater.Parts(module, None, {}, lambda call: None, modes)
    return updater.main(parts, ["--x"], ())
'''


@pytest.mark.parametrize(
    ("added", "importing", "what"),
    [
        (THROUGH_ENTRY, "import:parishkit.hosttools.entry", ENTRY),
        (THROUGH_UPDATER, "import:parishkit.hosttools.updater", UPDATER),
    ],
)
def test_a_module_reaching_the_real_machine_through_an_entry_point_fails(
    added, importing, what
):
    name, allowed = shared("download"), structure.ALLOWED[shared("download")]
    source = SOURCES[name] + added
    assert structure.undeclared(source, allowed, name) == {importing}
    declared = {name: allowed | {importing}}
    assert structure.misowned(declared) == [(name, importing, what)]


def test_signal_numbers_grant_nothing_beyond_themselves():
    # supervise declares signal numbers only; a call through the same module
    # is still undeclared, and declaring it is a process declaration.
    numbers = structure.ALLOWED[shared("supervise")]
    source = (
        "import signal\n"
        "signal.signal(signal.SIGINT, handler)\n"
        "signal.pthread_kill(thread, signal.SIGTERM)\n"
    )
    assert structure.undeclared(source, numbers) == {
        "signal.signal",
        "signal.pthread_kill",
    }
    supervise = shared("supervise")
    assert structure.misowned({supervise: {"signal.signal"}}) == [
        (supervise, "signal.signal", PROCESS)
    ]
    assert structure.misowned({supervise: {"signal.pthread_kill"}}) == [
        (supervise, "signal.pthread_kill", PROCESS)
    ]


def test_only_download_and_the_fake_host_name_curl():
    # Every download is download's call, with its pinned argument list
    # (R-OTH-8); the fake host maps curl's path to its fake, and layout
    # defines it. Each product's paths takes it from layout too, to keep
    # its table whole (its own test). A literal /usr/bin/curl anywhere
    # else is a host path outside them.
    named = {m for m, source in SOURCES.items() if structure.names_curl(source)}
    assert named == {shared("download"), "hosttools.fakehost"}


@pytest.mark.parametrize(
    "source",
    [
        "from . import paths\nx = paths.CURL\n",
        "from .paths import CURL\n",
        "from . import paths as p\np.CURL\n",
    ],
)
def test_naming_curl_is_found(source):
    assert structure.names_curl(source)


def test_runtime_uses_only_old_syntax():
    assert structure.newer_syntax(SOURCES[shared("runtime")]) == set()


def test_a_zipapps_main_uses_only_old_syntax():
    # runtime's source followed by the stamped call: all of it must parse
    # on an old python3, to give runtime's refusal. Each product's tests
    # check its own tools' too.
    layout = shared("layout")
    words = ("Examplix 9", "On Examplix, install them with: exm add python3")
    tool = build.Tool("example", (layout,), layout, ("ssl",), platform=words)
    data = build.zipapp(tool, "1.2.3", structure.SOURCE, 0)
    main = zipfile.ZipFile(io.BytesIO(data)).read("__main__.py").decode("utf-8")
    assert structure.newer_syntax(main) == set()


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ("x = f'{y}'\n", "JoinedStr"),
        ("if (x := 1): pass\n", "NamedExpr"),
        ("match x:\n    case 1: pass\n", "Match"),
        ("try:\n    pass\nexcept* E:\n    pass\n", "TryStar"),
        ("type T = int\n", "TypeAlias"),
        ("x: int = 1\n", "AnnAssign"),
        ("def f(x: int): pass\n", "annotations"),
        ("def f(x) -> int: pass\n", "annotations"),
        ("def f(x, /): pass\n", "positional-only parameters"),
        ("def f[T](x): pass\n", "type parameters"),
        ("class C[T]: pass\n", "type parameters"),
        ("@buttons[0].clicked\ndef f(): pass\n", "relaxed decorators"),
        ("with (open(a) as x, open(b) as y):\n    pass\n", "parenthesised with"),
        ("from __future__ import annotations\n", "newer __future__ feature"),
        ("def f():\n    return 1, *rest\n", "starred tuple without brackets"),
        ("for x in *a, *b:\n    pass\n", "starred tuple without brackets"),
        ("x += *a, *b\n", "starred tuple without brackets"),
        ("a[*b]\n", "starred subscript"),
        (
            "for x in y:\n    try:\n        pass\n    finally:\n        continue\n",
            "continue in finally",
        ),
        ("@(d)\ndef f(): pass\n", "relaxed decorators"),
        ("try:\n    pass\nexcept A, B:\n    pass\n", "unparenthesised except list"),
        ("async def f(): pass\n", "AsyncFunctionDef"),
    ],
)
def test_newer_syntax_is_found(source, kind):
    assert kind in structure.newer_syntax(source)


def test_old_forms_are_not_mistaken_for_new_ones():
    source = (
        "@decorator\n"
        "@module.decorator(1)\n"
        "def f(a, *args, **kwargs):\n"
        "    with open(a) as x, (open(a)) as y:\n"
        "        return 1_000\n"
        "try:\n"
        "    pass\n"
        "except make(a, b):\n"
        "    pass\n"
        "for x in [*a, *b]:\n"
        "    pass\n"
    )
    assert structure.newer_syntax(source) == set()


def test_a_url_is_not_a_path():
    assert structure.used_names("x = 'https://ghcr.io/x'\n") == set()


def test_a_subpackages_relative_imports_resolve_from_it():
    source = "from .. import output\noutput.sys.stdout.write('x')\n"
    module = f"{structure.SHARED_NAME}.sub.example"
    assert structure.used_names(source, module) == {
        "parishkit.hosttools.output.sys.stdout.write"
    }


def read_only_opens(source):
    """Whether every open() call in ``source`` opens for reading only.

    It reads calls of the name ``open`` only, not ``open`` bound to
    another name: enough for runtime, whose source is reviewed.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "open":
            mode = node.args[1] if len(node.args) > 1 else None
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode = keyword.value
                if keyword.arg is None:
                    return False  # ``**options`` could hold any mode
            if mode is not None and not (
                isinstance(mode, ast.Constant) and mode.value in ("r", "rb", "rt")
            ):
                return False
    return True


@pytest.mark.parametrize("module", ["runtime", "syscalls"])
def test_modules_that_open_files_only_read_them(module):
    module = shared(module)
    # runtime's open() reads the kernel's name, syscalls' a group's members
    # from /proc; neither may write.
    assert read_only_opens(SOURCES[module])


@pytest.mark.parametrize(
    ("source", "ok"),
    [
        ("open(p)\n", True),
        ("open(p, encoding='ascii')\n", True),
        ("open(p, 'rb')\n", True),
        ("open(p, 'w')\n", False),
        ("open(p, mode='a')\n", False),
        ("open(p, chosen)\n", False),
        ("open(p, **options)\n", False),
    ],
)
def test_read_only_opens_reads_a_source(source, ok):
    assert read_only_opens(source) == ok


def test_a_tuple_chosen_from_is_not_a_with_list():
    assert structure.newer_syntax("with (first, second)[index]:\n    pass\n") == set()


# Reviewed calls, by module, as ``ast.unparse`` prints each call: of a
# two-argument ``.write`` that is not durable's, and the shared cosign
# module's one atomic write (#3526), of its layout's cosign, which names
# nothing of Sync's ``paths`` (no shared module may), so the test after
# the next holds Sync's layout's cosign to Sync's table instead (``mode=493``
# is ``0o755`` as ``ast.unparse`` prints it).
def test_the_writing_rules_names_are_not_the_atomic_writers():
    # The trip-wire's attributes have a name of their own: rebinding
    # WRITES would leave the "writing files" rule's names unreachable.
    assert structure.ATOMIC_WRITERS == ("write", "write_by", "write_beside")
    assert {"os.write*", "os.rename*", "import:shutil"} <= set(structure.WRITES)
    assert not set(structure.ATOMIC_WRITERS) & set(structure.WRITES)
    rule = next(r for r in structure.RULES if r[0] == "writing files")
    assert rule[1] is structure.WRITES
