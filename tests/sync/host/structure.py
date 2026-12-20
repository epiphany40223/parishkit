"""The structural tests' harness: which sensitive names each module may use.

The host-tooling spec's Structural tests: each module of
``src/parishkit/sync/host`` and of the shared ``src/parishkit/hosttools``
(the two packages, ``PACKAGES``) declares, in ``ALLOWED`` below, the
sensitive names it may use, and any other sensitive name it uses fails.
A module is named by its short name, which no two modules of the two
packages share (a test checks) but their ``__init__``: the shared one's
is ``hosttools.__init__``. A name is
sensitive unless it comes from one of the two packages or from one of the few
standard modules of pure computation (``PURE``) without passing through
another module, so a call nobody thought of fails closed. ``RULES`` then
says which modules may declare which kinds of name: only ``syscalls``
spawns or signals, only the entry points import ``syscalls`` or the real
host, only the host's filesystem adapter (and ``build``) writes, only
``durable`` calls that adapter's ``fs_…`` primitives (so every write
goes through it, R-DUR-2), only ``output`` writes messages, only
``paths`` and ``layout`` (and ``runtime`` and ``build``, before and
outside the package) hold host paths, only the host reads ``/proc``, and nobody
reaches names indirectly or another object's private names. A
declaration is an exact name, never a pattern or a whole module.
``durable_write_targets`` reads, for a separate test, the target of every
call that may be ``durable``'s atomic write (R-DUR-26).

The names are written as:

- ``import:X`` for importing module ``X``;
- ``X.Y.Z`` for a name reached from module ``X``, however it was imported
  or renamed (``from os import kill as k`` uses ``os.kill``); a local name
  bound to several things anywhere in the module stands for all of them;
- ``X`` alone for a module used as a value (``getattr(os, name)``), which
  would let any of its names through;
- a builtin's own name (``open``, ``print``, ``getattr``, ...), also as
  the start of an attribute chain (``open.__call__``);
- ``.NAME`` for a method that writes through a path object
  (``.write_text``), wherever it appears, and for ``.replace``, ``.copy``
  and ``.move`` unless the call cannot be the path one (``str.replace``
  takes two arguments, ``dict.copy`` none, ``dataclasses.replace`` and
  ``datetime.replace`` keywords);
- ``.NAME`` for a dunder attribute (``.__globals__``) or a frame's
  (``.f_builtins``), wherever it appears, except the few harmless ones
  in ``PLAIN_DUNDERS`` (``super().__init__``, ``type(e).__name__``);
- ``.NAME`` for a private attribute (``._discard``) of anything but
  ``self``, ``cls`` or a module from outside the package (whose names are
  read as ``X.Y.Z``, ``os._exit``), so no module reaches into another's
  internals (``disk._discard(path)``);
- ``path:/`` for an absolute path in a string or bytes, ``path:/proc``
  for one under ``/proc``. Docstrings are not code and are not read.
"""

import ast
import importlib
import posixpath
import re
import tokenize
import types
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path

from . import words

SOURCE = Path(__file__).parents[3] / "src"
PACKAGE = SOURCE / "parishkit" / "sync" / "host"
PACKAGE_NAME = "parishkit.sync.host"
# The package every product's host tools share (#3521), held to the same
# rules: Sync's tools are built from both.
SHARED = SOURCE / "parishkit" / "hosttools"
SHARED_NAME = "parishkit.hosttools"
PACKAGES = {PACKAGE_NAME: PACKAGE, SHARED_NAME: SHARED}
# The fake host's harness: held to the same rules as the package, so the
# fake reaches nothing of the real machine. Its modules are named
# ``harness.NAME`` here: the shared fake host and its fakes, in the shared
# tests' package (``tests/hosttools``), and Sync's, in this one.
HARNESS = Path(__file__).parent
HARNESS_NAME = __package__
SHARED_HARNESS = Path(__file__).parents[2] / "hosttools"
SHARED_HARNESS_NAME = "hosttools"
HARNESS_MODULES = {
    **dict.fromkeys(
        ("fakecosign", "fakecurl", "fakefs", "fakehost", "fakeprogram"),
        (SHARED_HARNESS, SHARED_HARNESS_NAME),
    ),
    **dict.fromkeys(
        ("fakeapt", "fakegetent", "fakepodman", "fakesystemctl"),
        (HARNESS, HARNESS_NAME),
    ),
    "synchost": (HARNESS, HARNESS_NAME),
}

# Standard modules of pure computation: names from them are not
# sensitive, unless they lead to another module. typing and functools
# are not here: their annotation helpers evaluate strings.
PURE = frozenset(
    words(
        "__future__ base64 binascii collections dataclasses enum errno "
        "hashlib itertools json math re textwrap unicodedata"
    )
)

# Builtins that act on the world or reach names indirectly.
BUILTINS = frozenset(
    words(
        "__builtins__ __import__ breakpoint compile delattr eval exec exit "
        "getattr globals help input locals open print quit setattr SystemExit "
        "vars"
    )
)

# Methods that write through a path object, on whatever object.
WRITERS = frozenset(
    words(
        "chmod copy_into hardlink_to lchmod mkdir move_into open rename rmdir "
        "symlink_to touch unlink write_bytes write_text"
    )
)
# Path methods whose names other objects share, recorded only when the
# call could be the path one (see _maybe_path_call).
SHARED_WRITERS = frozenset(words("copy move replace"))
# durable's filesystem primitives (durable.Filesystem) all start so: a
# use of one, on whatever object, is recorded as ``.fs_NAME``, so only
# durable may call them and every write goes through it (R-DUR-2).
PRIMITIVE = "fs_"
# The Syscalls methods only the lock holder calls (supervise's Syscalls
# says so): recorded wherever they are reached, so a rule can hold them to
# ``locks``.
HOLDER_PRIMITIVES = frozenset(
    words("end_by inherited_lock others_running signal_child spawn_member")
)
HOLDER_ONLY = tuple(f".{name}" for name in sorted(HOLDER_PRIMITIVES))
# Attributes that reach a frame, and through it any module's globals.
FRAMES = frozenset(
    words("ag_frame cr_frame gi_frame tb_frame f_back f_builtins f_globals f_locals")
)
# Dunders every class uses that reach nothing: not recorded.
PLAIN_DUNDERS = frozenset(words("__init__ __name__ __qualname__"))

# What each module may use, as exact names. A module missing here fails,
# and so does a declared name the module no longer uses.
ALLOWED = {
    "__init__": set(),
    "hosttools.__init__": set(),
    # Sync's tools, for the shared build: a command run by developers and
    # CI, never in a zipapp, as build is.
    "tools": set(words("SystemExit")),
    "build": set(
        words(
            ".write_bytes argparse.ArgumentParser import:argparse path:/ "
            "import:io import:os import:sys import:time import:zipfile "
            "io.BytesIO os.environ.get sys.stdlib_module_names "
            "pathlib.Path time.gmtime zipfile.ZIP_STORED zipfile.ZipFile "
            "zipfile.ZipInfo"
        )
    ),
    "output": set(
        words(
            "datetime.UTC datetime.datetime.fromtimestamp import:datetime "
            "import:sys sys.stderr sys.stdout"
        )
    ),
    "paths": set(words("path:/ pathlib.PurePosixPath")),
    # The paths every host has, and a product's Layout (#3469): the
    # shared modules' paths, as paths is Sync's.
    "layout": set(words("path:/ pathlib.PurePosixPath")),
    # One-off containers: pure logic over the run it is given; it reads a
    # program's name from its path.
    "oneoff": set(words("import:posixpath posixpath.basename")),
    # Backups and restores: pure logic over durable and the run it is
    # given; it reads a path's form and a stat result's type.
    "backup": set(
        words(
            "import:posixpath posixpath.basename posixpath.normpath "
            "import:stat stat.S_ISDIR stat.S_ISREG "
            "contextlib.suppress import:contextlib"
        )
    ),
    # What every tool's run shares (its skeleton, holder mode's check):
    # pure logic over the host, supervisor and durable it is given.
    "flow": set(),
    # The host command's entry point: the only module (with the
    # installer's, 7.1) that builds the real machine; it reads its own
    # arguments, and the environment for its holder mode only.
    "command": set(
        words(
            "import:os import:parishkit.hosttools.host "
            "import:parishkit.hosttools.syscalls import:posixpath import:sys "
            "os.environ posixpath.realpath sys.argv"
        )
    ),
    # The installer's entry point: with the host command's, the only
    # module that builds the real machine; it reads its own arguments and
    # path (made absolute against the working directory, for its trust
    # check), and the environment for its holder mode only. shlex quotes
    # the refused file's path in the refusal's commands, and a recorded
    # backup's in the ways out; --rollback's path is read for its form.
    "installer": set(
        words(
            "import:os import:parishkit.hosttools.host "
            "import:parishkit.hosttools.syscalls import:posixpath import:sys "
            "os.environ posixpath.abspath sys.argv import:shlex shlex.quote "
            "posixpath.normpath import:stat stat.S_ISDIR stat.S_IMODE"
        )
    ),
    # The packages Sync needs: pure logic over the run's calls it is given.
    "packages": set(),
    # Downloads: pure logic over the run and durable store it is given.
    "download": set(),
    # release.json: pure logic over the run and durable store it is given.
    "release": set(words("contextlib.suppress import:contextlib")),
    # cosign, every product's (#3526): pure logic over the run and durable
    # store it is given; it reads a stat result's type (its kept-check).
    "cosign": set(words("import:stat stat.S_ISDIR stat.S_ISLNK stat.S_ISREG")),
    # JSON the tools did not write, read strictly (#3526): pure logic.
    "jsondata": set(),
    # Which release to install, and its record (#3526): pure logic; it
    # reads GitHub's publication time of each release.
    "releases": set(words("datetime.UTC datetime.datetime datetime.datetime.strptime")),
    # The installer's checks of the host itself: pure logic over durable
    # and the run's lookups it is given; ipaddress reads an address's form.
    "preflight": set(
        words("import:ipaddress ipaddress.ip_address import:stat stat.S_ISREG")
    ),
    # Pure logic over the injected filesystem: the only module that calls
    # its primitives (R-DUR-2).
    "durable": set(
        words(
            ".fs_append_at .fs_close .fs_create .fs_flock .fs_flush .fs_fsync "
            ".fs_link .fs_list .fs_lstat .fs_mkdir .fs_open_lock .fs_open_read "
            ".fs_read .fs_rename .fs_unlink .fs_write "
            ".fs_fstat .fs_link_open .fs_list_dir .fs_mkdir_at .fs_mkdir_plain_at "
            ".fs_open_dir "
            ".fs_open_read_at .fs_rmdir_at .fs_stat_at .fs_statvfs .fs_unlink_at "
            ".fs_create_at .fs_pread .fs_tmpfile_at "
            "contextlib.suppress import:contextlib import:stat stat.S_ISDIR "
            "stat.S_ISREG pathlib.PurePosixPath"
        )
    ),
    # The real filesystem adapter: the only module that writes, renames,
    # links, removes, or changes modes or owners on the host, or takes a
    # lock. It names /proc/self/fd only to link an open file itself.
    "host": set(
        words(
            ".mkdir .open .rename .rmdir .unlink contextlib.suppress "
            "fcntl.LOCK_EX fcntl.LOCK_NB fcntl.LOCK_SH fcntl.flock import:fcntl "
            "import:contextlib import:os import:stat stat.S_IMODE "
            "os.O_APPEND os.O_CLOEXEC os.O_CREAT os.O_DIRECTORY os.O_EXCL "
            "os.O_NOCTTY os.O_NOFOLLOW os.O_NONBLOCK os.O_RDONLY os.O_RDWR "
            "os.O_WRONLY os.close "
            "os.fchmod os.fchown os.fstat os.fstatvfs os.fsync os.link os.mkdir "
            "os.open "
            "os.read os.rename os.rmdir os.strerror os.unlink os.write stat.S_ISREG "
            "import:secrets import:time os.geteuid os.listdir os.lstat "
            "secrets.token_hex stat.S_ISLNK time.monotonic time.time "
            "open os.O_TMPFILE os.SEEK_SET os.dup2 os.getpid "
            "os.lseek os.pread os.set_inheritable os.stat path:/proc os.uname "
            "os.isatty"
        )
    ),
    # The only module that spawns, signals, waits or reaps. It reads /proc
    # for a group's members, and its open() only reads (a test checks).
    "syscalls": set(
        words(
            "contextlib.contextmanager contextlib.suppress import:contextlib "
            "import:os import:posixpath import:selectors import:signal "
            "import:termios import:time open os.CLD_EXITED "
            "os.O_RDONLY os.O_WRONLY os.POSIX_SPAWN_CLOSE os.POSIX_SPAWN_DUP2 "
            "os.POSIX_SPAWN_OPEN "
            "os.P_PID os.P_PIDFD os.WEXITED os.WNOHANG os.WNOWAIT os.close "
            "os.fstat os.getpgid os.getpgrp os.getpid os.isatty os.killpg os.listdir "
            "os.pidfd_open os.pipe os.posix_spawn os.read os.set_blocking "
            "os.set_inheritable os.tcgetpgrp os.tcsetpgrp os.waitid path:/proc "
            "posixpath.isabs posixpath.join selectors.DefaultSelector "
            "selectors.EVENT_READ "
            "signal.SIGCHLD signal.SIGKILL signal.SIGSTOP signal.SIGTTOU "
            "signal.SIG_BLOCK signal.SIG_DFL signal.SIG_SETMASK signal.SIG_UNBLOCK "
            "signal.pidfd_send_signal signal.pthread_sigmask signal.raise_signal "
            "signal.set_wakeup_fd "
            "signal.signal signal.valid_signals termios.TCSANOW termios.error "
            "termios.tcgetattr termios.tcsetattr time.monotonic "
            "termios.ICANON termios.TCIFLUSH termios.tcflush"
        )
    ),
    # Signal numbers only, which the spec allows: every action goes
    # through the injected Syscalls; contextlib.suppress keeps a failed
    # stop from hiding the error that made it.
    # through the injected Syscalls. (type(signal.SIGKILL) gets through,
    # but reaches only the Signals class, no capability.)
    "supervise": set(
        words(
            "contextlib.suppress import:contextlib import:signal signal.SIGCONT "
            "signal.SIGHUP signal.SIGINT signal.SIGKILL signal.SIGTERM"
        )
    ),
    # The locks and the holder: pure logic over durable, a Supervisor and
    # an injected Syscalls, whose holder-only methods only it calls; signal
    # numbers only, as supervise; and an inherited lock file's type and
    # mode, from the stat result it is given.
    "locks": set(
        words(
            ".end_by .inherited_lock .others_running .signal_child .spawn_member "
            "contextlib.suppress import:contextlib import:signal signal.SIGCONT "
            "signal.SIGHUP signal.SIGINT signal.SIGKILL signal.SIGTERM "
            "import:stat stat.S_IMODE stat.S_ISREG"
        )
    ),
    # Sync's state files, through durable: it only looks at a file's type.
    "state": set(words("import:stat stat.S_ISDIR stat.S_ISREG")),
    # The fake host's harness (HARNESS): the fake filesystem builds
    # OSErrors and lstat's answers as the system does, and nothing else.
    "harness.fakefs": set(
        words(
            "import:os import:stat os.stat_result os.statvfs_result os.strerror "
            "pathlib.PurePosixPath "
            "stat.S_IFDIR stat.S_IFIFO stat.S_IFLNK stat.S_IFREG stat.S_IFSOCK "
            "stat.S_IFCHR"
        )
    ),
    "harness.fakehost": set(
        words(
            "relative1:fakefs.Clock relative1:fakefs.FakeFilesystem "
            "relative1:fakefs.Tokens relative1:fakecurl.FakeCurl"
        )
    ),
    # Sync's fake host: the shared one, with Sync's fake programs.
    "harness.synchost": set(
        words(
            "hosttools.fakehost.FakeHost hosttools.fakehost.HARNESS_ONLY "
            "relative1:fakepodman.Container relative1:fakeapt.FakeApt "
            "relative1:fakepodman.FakePodman relative1:fakegetent.FakeGetent "
            "relative1:fakesystemctl.FakeSystemctl hosttools.fakecosign.FakeCosign"
        )
    ),
    # The fake programs: pure logic over their own state.
    "harness.fakeprogram": set(),
    "harness.fakecurl": set(
        words("relative1:fakeprogram.Outcome relative1:fakeprogram.ended")
    ),
    # Sync's fake programs, which end their calls as the shared ones do.
    "harness.fakepodman": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "harness.fakegetent": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "harness.fakesystemctl": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    "harness.fakeapt": set(
        words("hosttools.fakeprogram.Outcome hosttools.fakeprogram.ended")
    ),
    # The fake cosign, every product's (#3526): its checks of a
    # release's image.
    "harness.fakecosign": set(
        words(
            "relative1:fakeprogram.Outcome relative1:fakeprogram.ended "
            "pathlib.PurePosixPath"
        )
    ),
    # runtime runs before any module of the package may be imported, so it
    # reads the kernel's name itself and writes its own refusal.
    "runtime": set(
        words(
            "import:importlib import:os import:sys importlib.import_module "
            "open os.geteuid path:/ path:/proc sys.executable sys.exit sys.platform "
            "sys.stderr.write sys.version_info"
        )
    ),
}

# Which modules may declare which kinds of name: (what, patterns, owners).
# ``host`` and ``syscalls`` arrive in later pull requests; ``build`` runs
# only on a developer's machine or in CI and is never in a zipapp.
# Calls that start a program, signal, wait, change who the process is, or
# set a limit the kernel enforces with a signal (faulthandler signals the
# process itself; pydoc and help page through a program).
PROCESS = tuple(
    words(
        "import:_posixsubprocess import:_signal import:asyncio* "
        "import:cffi* import:_cffi_backend import:concurrent* import:ctypes* "
        "import:_ctypes import:faulthandler import:multiprocessing* "
        "import:posix import:pty import:pydoc import:subprocess "
        "import:webbrowser _posixsubprocess* _signal* asyncio* cffi* "
        "_cffi_backend* concurrent* ctypes* _ctypes* faulthandler* help "
        "multiprocessing* posix posix.* pty* pydoc* subprocess* webbrowser* "
        "os.abort os.exec* os.fork* os.kill* os.pidfd_open os.popen "
        "os.posix_spawn* os.register_at_fork os.setpgid os.setpgrp os.setsid "
        "os.spawn* os.system os.tcsetpgrp os.wait* platform.architecture "
        "platform.popen platform.platform platform.processor platform.uname "
        "signal.[a-z]* sys.remote_exec uuid.getnode uuid.uuid1 os.openpty "
        "os.login_tty os.posix_openpt os.grantpt os.unlockpt os.set*id "
        "os.setgroups os.setres*id os.chroot os.unshare os.setns "
        "resource.setrlimit resource.prlimit"
    )
)
WRITES = tuple(
    words(
        "import:shutil import:tempfile shutil* tempfile* sqlite3.connect "
        "io.open os.chflags* os.chmod os.chown os.fchmod os.fchown "
        "os.fdatasync os.fsync os.ftruncate os.lchflags os.lchmod os.lchown "
        "os.link os.makedirs os.mkdir os.mkfifo os.mknod os.open os.remove* "
        "os.rename* os.replace os.rmdir os.symlink os.sync os.truncate "
        "os.unlink os.utime os.write* os.fdopen io.FileIO os.pwrite* "
        "os.sendfile os.copy_file_range os.splice os.posix_fallocate "
        "os.setxattr os.removexattr os.memfd_create import:mmap mmap* "
        "gzip.open bz2.open lzma.open import:tarfile tarfile* zipfile.ZipFile "
        "import:dbm* dbm* import:shelve shelve* import:fileinput fileinput*"
    )
) + tuple(
    f"{prefix}{name}"
    for name in sorted(WRITERS | SHARED_WRITERS)
    for prefix in (".", "pathlib.*.")
)
MESSAGES = tuple(
    words(
        "print input sys.stdout* sys.__std* sys.displayhook* sys.excepthook* "
        "import:logging* logging* import:warnings warnings* traceback.print* "
        "import:pprint pprint* import:getpass getpass*"
    )
)
ENVIRONMENT = tuple(
    words(
        "os.environ* os.getenv* os.putenv os.unsetenv os.path.expand* "
        "posixpath.expand* pathlib.*.home pathlib.*.expanduser "
        "os.get_exec_path getpass.getuser ssl.get_default_verify_paths"
    )
)
# The network, which no module reaches itself: a download is curl's, a
# supervised child (R-OTH-8).
NETWORK = tuple(
    words(
        "import:socket socket* import:_socket _socket* import:ssl ssl* "
        "import:_ssl _ssl* import:http* http* import:urllib* urllib* "
        "import:ftplib ftplib* import:smtplib smtplib* import:xmlrpc* xmlrpc* "
        "import:asyncio* asyncio* import:imaplib imaplib* import:poplib poplib* "
        "import:nntplib nntplib* import:telnetlib telnetlib* "
        "import:multiprocessing.connection multiprocessing.connection* "
        "import:socketserver socketserver.* import:logging.handlers "
        "logging.handlers* import:wsgiref* wsgiref* "
        "import:multiprocessing.managers multiprocessing.managers*"
    )
)
# Ways to reach names the scanner cannot follow: nobody may declare them.
INDIRECT = tuple(
    words(
        "__builtins__ __import__ breakpoint compile delattr eval exec getattr "
        "globals locals setattr vars .__* import:builtins builtins* "
        "sys.modules* sys._getframe* importlib.__import__ importlib.reload "
        "importlib.util* importlib.machinery* operator.attrgetter "
        "operator.methodcaller string.Formatter types.FunctionType "
        "types.CodeType import:inspect inspect.* import:gc gc.* "
        "import:pickle pickle.* import:marshal marshal.* import:runpy "
        "runpy.* import:code code.* import:codeop codeop.*"
    )
) + tuple(f".{name}" for name in sorted(FRAMES))
# The modules that act on the real machine.
REAL_MACHINE = (f"{SHARED_NAME}.syscalls", f"{SHARED_NAME}.host")
REAL_MACHINE_IMPORTS = tuple(f"import:{module}" for module in REAL_MACHINE)
RULES = (
    ("spawning, signalling, waiting or reaping", PROCESS, {"syscalls"}),
    ("writing files", WRITES, {"host", "build"}),
    ("calling durable's filesystem primitives", (f".{PRIMITIVE}*",), {"durable"}),
    ("opening files", ("open",), {"host", "build", "runtime", "syscalls"}),
    ("writing messages", MESSAGES, {"output"}),
    # runtime refuses before output may be imported.
    ("writing errors", ("sys.stderr*",), {"output", "runtime"}),
    # Sync's tools, the command that runs build, is run by developers and
    # CI, never in a zipapp.
    (
        "exiting",
        ("sys.exit", "os._exit", "exit", "quit", "SystemExit"),
        {"runtime", "tools"},
    ),
    # Each entry point reads it for its holder mode only, as the program's
    # environment (R-PROC-21).
    ("reading the environment", ENVIRONMENT, {"host", "build", "command", "installer"}),
    ("taking locks", ("import:fcntl", "fcntl*"), {"host"}),
    # The tool signals nothing but a child's group: only the lock holder
    # starts a member of its own group, signals one child, looks at its own
    # group or ends itself by a signal (R-LCK-8, R-PROC-4).
    ("calling the lock holder's primitives", HOLDER_ONLY, {"locks"}),
    # runtime's refusal names /usr/bin/python3, before paths may be imported;
    # build writes it as each zipapp's shebang. layout holds the paths
    # every host has, which the shared modules use and paths takes.
    ("holding a host path", ("path:/",), {"paths", "layout", "runtime", "build"}),
    # syscalls reads a group's members, for supervise.
    ("reading /proc", ("path:/proc",), {"host", "runtime", "syscalls"}),
    # The real machine is built only by each tool's entry point; every other
    # module works over what it is given (supervise over a Syscalls).
    ("building the real machine", REAL_MACHINE_IMPORTS, {"installer", "command"}),
    ("importing by name", ("importlib.import_module",), {"runtime"}),
    ("reaching the network", NETWORK, set()),
    ("reaching names indirectly", INDIRECT, set()),
    ("reaching another object's private names", ("._*",), set()),
)


def _ours(name):
    """Whether a dotted name is one of the two packages or inside one."""
    return any(
        name == package or name.startswith(package + ".") for package in PACKAGES
    )


def _imported(node, package):
    """Return (local name, what it stands for, record) for one import.

    A relative import resolves against ``package``, the module's own;
    one that climbs out of the two packages is recorded as unknown, which is
    sensitive. A star import binds names nobody can see, so it is always
    recorded as a pattern, which no module may declare.
    """
    found = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.asname:
                local, target = alias.asname, alias.name
            else:
                local = target = alias.name.split(".")[0]
            found.append((local, target, f"import:{alias.name}"))
        return found
    if node.level == 0:
        base = node.module
    else:
        parts = package.split(".")
        anchor = parts[: len(parts) - node.level + 1]
        base = ".".join([*anchor, *([node.module] if node.module else [])])
        if not _ours(".".join(anchor)):
            base = f"relative{node.level}:{node.module or ''}"
    for alias in node.names:
        name = f"{base}.{alias.name}"
        found.append((alias.asname or alias.name, name, name))
    return found


def _module(name):
    """Import ``name`` if it is a module; return None if there is none.

    A module of ours that exists but fails to import raises, so the
    structural test fails closed instead of reading its names as
    harmless. (A standard module's names are sensitive anyway.)
    """
    try:
        return importlib.import_module(name)
    except ImportError as error:
        absent = isinstance(error, ModuleNotFoundError) and (
            name == error.name or name.startswith(f"{error.name}.")
        )
        if _ours(name) and not absent:
            raise
        return None


def _walk(name):
    """Return the objects a dotted name passes through, in order.

    The first is its longest prefix that is a module, then one object per
    attribute after it; a missing attribute ends the list with None. The
    list is empty if no prefix is a module.
    """
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        found = _module(".".join(parts[:end]))
        if found is not None:
            break
    else:
        return []
    steps = [found]
    for part in parts[end:]:
        found = getattr(found, part, None)
        steps.append(found)
        if found is None:
            break
    return steps


def _resolve(name):
    """Return what a dotted name stands for, walking attributes, or None."""
    steps = _walk(name)
    return steps[-1] if steps else None


def _internal(attribute):
    """Whether an attribute reaches internals: a dunder or a frame's."""
    dunder = attribute.startswith("__") and attribute.endswith("__")
    return (dunder and attribute not in PLAIN_DUNDERS) or attribute in FRAMES


def _private(node, aliases):
    """Whether an attribute is another object's private name: ``._x`` (a
    dunder is ``_internal``'s) on anything but ``self``, ``cls`` or a name
    bound only to modules from outside the package. Known limits: it
    fails closed on namedtuple's public ``_replace`` and ``_asdict`` and on
    ``super()._x``, and a rebound ``self`` (``self = disk``) slips past it,
    which review must catch."""
    name = node.attr
    if not name.startswith("_") or (name.startswith("__") and name.endswith("__")):
        return False
    value = node.value
    if isinstance(value, ast.Name):
        if value.id in ("self", "cls"):
            return False
        targets = aliases.get(value.id)
        if targets and all(
            not _ours(target) and isinstance(_resolve(target), types.ModuleType)
            for target in targets
        ):
            return False
    return True


def _sensitive(name):
    """Whether a dotted name reached from a module is sensitive.

    A name from a pure module or the two packages is not, unless it reaches
    internals (``__dict__``, ``__globals__``, ``f_builtins``), reaching it
    passes through another module (``dataclasses.sys``), whatever that
    module is, or it is ours but stands for a callable from elsewhere: a
    re-export (``from os import kill``), a ``staticmethod(os.kill)`` or a
    partial, which would let any module call it with nothing declared.
    """
    name = name.removeprefix("import:")
    parts = name.split(".")
    if parts[0] not in PURE and not _ours(name):
        return True
    if any(_internal(part) for part in parts):
        return True
    steps = _walk(name)
    if not steps:
        return True
    if any(isinstance(step, types.ModuleType) for step in steps[1:]):
        return True
    found = steps[-1]
    home = getattr(found, "__module__", None)
    return _ours(name) and callable(found) and not _ours(str(home))


def _docstrings(tree):
    """Return the ids of the docstring nodes in a tree."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                found.add(id(body[0].value))
    return found


def _chain(node):
    """Return (root Name, dotted attributes) of an attribute chain, or None."""
    attributes = []
    while isinstance(node, ast.Attribute):
        attributes.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return node, ".".join(reversed(attributes))
    return None


# An absolute path at the start of a string or after anything but a
# name's characters (``--volume=/var/lib/x``, ``cat>/etc/x``), so not
# ``a/b``, ``./x`` or ``~/x``. It ends at a space or a shell's operators.
EMBEDDED = re.compile(r"(?:^|[^\w.~-])(/[^\s=,:;|&<>()'\"]*)")


def _path_names(value):
    """Return the path names a string or bytes constant records.

    A lone "/" counts (``"/" + "proc"`` builds a path); a path counts as
    under /proc only if, once normalised, its first component is ``proc``.
    """
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    if not isinstance(value, str):
        return set()
    found = set()
    for path in EMBEDDED.findall(value):
        if path.startswith("//") and value.find("://") != -1:
            continue  # a URL's authority, not a path
        # normpath keeps a leading "//" (POSIX allows it): collapse it.
        normal = "/" + posixpath.normpath(path).lstrip("/")
        if normal == "/proc" or normal.startswith("/proc/"):
            found.add("path:/proc")
        else:
            found.add("path:/")
    return found


def used_names(source, module=SHARED_NAME + "._"):
    """Return the set of sensitive names one module's source uses.

    ``module`` is the module's dotted name, for its relative imports.
    """
    tree = ast.parse(source)
    package = module.rsplit(".", 1)[0]
    parents = {
        id(child): parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    aliases = {}
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            # A class attribute (``K.os``) reaches a class body's imports
            # without their name: recorded as modules used as values. Only
            # imports directly in the class body are seen; one nested in an
            # if, try or with there records only ``import:os`` (a known,
            # exotic gap, left documented rather than handled).
            in_class = isinstance(parents.get(id(node)), ast.ClassDef)
            for local, target, record in _imported(node, package):
                aliases.setdefault(local, set()).add(target)
                if record.endswith(".*") or _sensitive(record):
                    used.add(record)
                if in_class and isinstance(node, ast.Import):
                    used.add(target)
                # Importing the real machine, or anything from it.
                for name in (target, record.removeprefix("import:")):
                    used |= _real_machine(name)
    docstrings = _docstrings(tree)
    for node in ast.walk(tree):
        parent = parents.get(id(node))
        if isinstance(node, ast.Attribute):
            called = isinstance(parent, ast.Call) and parent.func is node
            if (
                node.attr in WRITERS
                or node.attr in HOLDER_PRIMITIVES
                or node.attr.startswith(PRIMITIVE)
                or _internal(node.attr)
                or _private(node, aliases)
                or node.attr in SHARED_WRITERS
                and (not called or _maybe_path_call(node.attr, parent))
            ):
                used.add(f".{node.attr}")
            # Only the outermost attribute of a chain names the whole of it.
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue
            chain = _chain(node)
            if chain and chain[0].id in aliases:
                for target in aliases[chain[0].id]:
                    name = f"{target}.{chain[1]}"
                    if _sensitive(name):
                        used.add(name)
                    # Reaching it through the package counts as importing it.
                    used |= _real_machine(name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            root = isinstance(parent, ast.Attribute) and parent.value is node
            if node.id in aliases and not root:
                for target in aliases[node.id]:
                    # A module used as a value, pure or ours, can be passed
                    # on and reached through unseen: always recorded.
                    if _sensitive(target) or isinstance(
                        _resolve(target), types.ModuleType
                    ):
                        used.add(target)
            # A builtin counts wherever its name is used, even if some
            # import elsewhere in the module binds the same name.
            if node.id in BUILTINS:
                used.add(node.id)
        elif isinstance(node, ast.Constant) and id(node) not in docstrings:
            used |= _path_names(node.value)
    return used


# The attributes ``durable_write_targets`` reads: durable's two atomic
# writes, ``write`` and ``write_by`` (not ``WRITES`` above, the names
# the "writing files" rule forbids).
ATOMIC_WRITERS = ("write", "write_by")


def durable_write_targets(source, exempt=()):
    """Return the target of each call in a source that may be
    ``durable``'s atomic write: the name in ``paths`` it writes, or None.

    A call may be durable's if it calls ``.write`` with more than one
    argument, or with ``*`` or ``**`` (a file's ``write`` takes one, and
    ``os.write``, the adapter's, is left out), or reaches ``.write``
    without calling it, which could pass it on. Any use of ``.write_by``
    (``Durable.write_by``, whose content another program writes) counts,
    called with any arguments or not called at all. Only ``paths.NAME``, as
    the first argument or ``path=``, names the target; anything else is
    None, however harmless, so a new call fails closed until it writes a
    name from ``paths``' table (R-DUR-26). ``exempt`` holds the exact
    source (``ast.unparse``) of reviewed calls: ones that are not
    durable's, such as a zip file's ``zf.write(path, arcname)``, and
    durable writes whose target a test holds to the table another way
    (the shared cosign module's write of its layout's cosign).
    """
    tree = ast.parse(source)
    parents = {
        id(child): parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    targets = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or node.attr not in ATOMIC_WRITERS:
            continue
        by = node.attr == "write_by"
        if not by and isinstance(node.value, ast.Name) and node.value.id == "os":
            continue
        call = parents.get(id(node))
        given = None
        if isinstance(call, ast.Call) and call.func is node:
            if ast.unparse(call) in exempt:
                continue
            unpacked = any(isinstance(a, ast.Starred) for a in call.args) or any(
                keyword.arg is None for keyword in call.keywords
            )
            if len(call.args) + len(call.keywords) < 2 and not unpacked and not by:
                continue
            keywords = {keyword.arg: keyword.value for keyword in call.keywords}
            given = call.args[0] if call.args else keywords.get("path")
        named = (
            isinstance(given, ast.Attribute)
            and isinstance(given.value, ast.Name)
            and given.value.id == "paths"
        )
        targets.append(given.attr if named else None)
    return targets


def _real_machine(name):
    """Return ``{"import:<module>"}`` if a dotted name is, or is inside, a
    module of the real machine, else an empty set."""
    return {
        f"import:{module}"
        for module in REAL_MACHINE
        if name == module or name.startswith(f"{module}.")
    }


def _maybe_path_call(name, call):
    """Whether a call of ``.copy``, ``.move`` or ``.replace`` may be Path's.

    Path's take a target first, positionally or as ``target=``.
    ``str.replace`` takes two arguments, ``dict.copy`` and ``list.copy``
    none, and ``dataclasses.replace`` and ``datetime.replace`` keywords.
    """
    keywords = {keyword.arg for keyword in call.keywords}
    if "target" in keywords or None in keywords:
        return True
    if name == "replace":
        return len(call.args) == 1 and not keywords
    return bool(call.args)


def undeclared(source, allowed, module=SHARED_NAME + "._"):
    """Return the sensitive names a source uses that ``allowed`` lacks."""
    return used_names(source, module) - set(allowed)


def unused(source, allowed, module=SHARED_NAME + "._"):
    """Return the declarations in ``allowed`` that a source does not use."""
    return set(allowed) - used_names(source, module)


def _broad(name):
    """Whether a declaration is a pattern or a whole module, not a name.

    A module reached by attribute (``json.codecs``) is a whole module too.
    """
    if any(char in name for char in "*?["):
        return True
    if name.startswith(("import:", "path:", ".")) or name in BUILTINS:
        return False
    return isinstance(_resolve(name), types.ModuleType)


def misowned(table):
    """Return (module, name, what) for each declaration a rule forbids."""
    found = []
    for module, names in sorted(table.items()):
        for name in sorted(names):
            if _broad(name):
                found.append((module, name, "declaring a pattern or a whole module"))
            if _ours(name) or name.split(".")[0] in PURE:
                # Allowed only because it passes through another module or
                # is a dunder: reaching names indirectly.
                found.append((module, name, "reaching names indirectly"))
            for what, patterns, owners in RULES:
                if module not in owners and any(
                    fnmatchcase(name, pattern) for pattern in patterns
                ):
                    found.append((module, name, what))
    return found


def names():
    """Return {module name: full dotted name} for every module of the two
    packages, as ``modules`` names them.

    Names are relative to their package (``runtime``, or ``sub.name`` in
    a subpackage), and subpackages are included, so none escapes the
    rules. The shared package's ``__init__`` is ``hosttools.__init__``;
    any other name the two packages share is an error.
    """
    found = {}
    for package, root in PACKAGES.items():
        for path in sorted(root.rglob("*.py")):
            name = ".".join(path.relative_to(root).with_suffix("").parts)
            full = ".".join([package, *path.relative_to(root).with_suffix("").parts])
            if package == SHARED_NAME and name == "__init__":
                name = "hosttools.__init__"
            if name in found:
                raise ValueError(f"{name} is in both host packages")
            found[name] = full
    return found


def modules():
    """Return {module name: source} for every module of the two packages
    (named as ``names`` names them) and of the fake host's harness (named
    ``harness.NAME``)."""
    found = {}
    for name, full in names().items():
        path = SOURCE.joinpath(*full.split(".")).with_suffix(".py")
        found[name] = path.read_text(encoding="utf-8")
    for name, (directory, _) in HARNESS_MODULES.items():
        source = (directory / f"{name}.py").read_text(encoding="utf-8")
        found[f"harness.{name}"] = source
    return found


def dotted(module):
    """A name ``modules`` gives, as the module's full dotted name (for its
    relative imports)."""
    if module.startswith("harness."):
        name = module.removeprefix("harness.")
        return f"{HARNESS_MODULES[name][1]}.{name}"
    return names()[module]


# runtime's source starts every zipapp, so the oldest python3 a host that
# looks supported may have must parse it, to give its refusal. That floor
# is Python 3.6 (Ubuntu 18.04's), as the spec's Runtime section says.
# f-strings, annotations and async are refused too, though 3.6 has them:
# the module needs none.
# Node types only newer Pythons have (template strings, 3.14). A node type
# added after 3.14 is caught only once it is listed here, or while CI's
# Python is too old to parse it ("syntax this Python cannot parse").
NEWEST_SYNTAX = tuple(
    getattr(ast, name)
    for name in ("TemplateStr", "Interpolation")
    if hasattr(ast, name)
)
NEWER_SYNTAX = (
    ast.JoinedStr,
    ast.NamedExpr,
    ast.Match,
    ast.TryStar,
    ast.TypeAlias,
    ast.AnnAssign,
    ast.AsyncFunctionDef,
    ast.Await,
    ast.AsyncFor,
    ast.AsyncWith,
)


def _simple_decorator(node):
    """Whether a decorator is one Python 3.6 parses: a dotted name, called."""
    if isinstance(node, ast.Call):
        node = node.func
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def _tokens(source):
    """Return a source's significant tokens."""
    return [
        token
        for token in tokenize.generate_tokens(StringIO(source).readline)
        if token.type not in (tokenize.NL, tokenize.COMMENT)
    ]


def _group(tokens, start):
    """Return (index of the bracket closing ``tokens[start]``, separators
    found directly inside it)."""
    depth, separators = 0, set()
    for index in range(start, len(tokens)):
        text = tokens[index].string
        if text in ("(", "[", "{"):
            depth += 1
        elif text in (")", "]", "}"):
            depth -= 1
            if depth == 0:
                return index, separators
        elif depth == 1 and text in (",", "as"):
            separators.add(text)
    return len(tokens) - 1, separators


def _token_forms(source):
    """Return newer forms the AST does not show, found in the tokens.

    ``with (a as b, c):`` (3.9), ``@(decorator)`` (3.9), and
    ``except A, B:`` without parentheses (3.14). A parenthesised
    expression that is then indexed or called is not a with-list.
    """
    tokens = _tokens(source)
    found = set()
    for index, token in enumerate(tokens[:-1]):
        following = tokens[index + 1]
        if token.type == tokenize.NAME and token.string == "with":
            if following.string == "(":
                close, separators = _group(tokens, index + 1)
                after = tokens[close + 1].string if close + 1 < len(tokens) else ""
                if separators and after in (":", "as"):
                    found.add("parenthesised with")
        elif token.type == tokenize.OP and token.string == "@":
            starts_line = index == 0 or tokens[index - 1].type in (
                tokenize.NEWLINE,
                tokenize.INDENT,
                tokenize.DEDENT,
            )
            if starts_line and following.string == "(":
                found.add("relaxed decorators")
        elif (
            token.type == tokenize.NAME
            and token.string == "except"
            and following.string not in ("(", ":", "*")
        ):
            later = index + 1
            while later < len(tokens) and tokens[later].string != ":":
                if tokens[later].string in ("(", "[", "{"):
                    later = _group(tokens, later)[0]  # ``except make(a, b):``
                elif tokens[later].string == ",":
                    found.add("unparenthesised except list")
                    break
                later += 1
    return found


# Future features Python 3.6 does not know.
NEWER_FUTURES = frozenset({"annotations"})


def newer_syntax(source):
    """Return the kinds of syntax newer than Python 3.6's that a source uses."""
    found = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # Newer than the running Python, so certainly newer than 3.6's.
        return {"syntax this Python cannot parse"} | _token_forms(source)
    for node in ast.walk(tree):
        if isinstance(node, NEWER_SYNTAX + NEWEST_SYNTAX):
            found.add(type(node).__name__)
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name in NEWER_FUTURES for alias in node.names)
        ):
            found.add("newer __future__ feature")
        # 3.8 and 3.9 allow ``return *a, *b``, ``for x in *a, *b:`` and
        # ``x += *a, *b``; the AST can't tell them from the bracketed
        # forms 3.6 takes, so those count too.
        value = None
        if isinstance(node, ast.Return | ast.Yield | ast.AugAssign):
            value = node.value
        elif isinstance(node, ast.For):
            value = node.iter
        if isinstance(value, ast.Tuple) and any(
            isinstance(item, ast.Starred) for item in value.elts
        ):
            found.add("starred tuple without brackets")
        if isinstance(node, ast.Subscript) and (
            isinstance(node.slice, ast.Starred)
            or isinstance(node.slice, ast.Tuple)
            and any(isinstance(item, ast.Starred) for item in node.slice.elts)
        ):
            found.add("starred subscript")
        if isinstance(node, ast.Try | ast.TryStar):
            for statement in node.finalbody:
                for inner in ast.walk(statement):
                    if isinstance(inner, ast.Continue):
                        found.add("continue in finally")
        if isinstance(node, ast.FunctionDef | ast.Lambda):
            arguments = node.args
            if arguments.posonlyargs:
                found.add("positional-only parameters")
            every = [*arguments.args, *arguments.kwonlyargs]
            every += [a for a in (arguments.vararg, arguments.kwarg) if a]
            if any(a.annotation for a in every) or getattr(node, "returns", None):
                found.add("annotations")
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            if getattr(node, "type_params", None):
                found.add("type parameters")
            if not all(_simple_decorator(d) for d in node.decorator_list):
                found.add("relaxed decorators")
    return found | _token_forms(source)
