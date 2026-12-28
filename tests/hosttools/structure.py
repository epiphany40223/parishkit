"""The structural tests' harness: which sensitive names each module may use.

The host-tooling spec's Structural tests, for the shared package
(``src/parishkit/hosttools``) and each product's host package, with
their fake hosts: each module declares, in a table of what it may use
(``ALLOWED`` here for the shared modules and the shared fake host, and
each product's host tests' table for its own), the sensitive names it
may use, and any other sensitive name it uses fails. A module is named
by its full dotted name (``parishkit.hosttools.durable``,
``hosttools.fakehost``), so two packages' modules of one short name
never meet, and a package's ``__init__`` is ``PACKAGE.__init__``. A name is
sensitive unless it comes from the shared package or a product's host
package (``_ours``) or from one of the few standard modules of pure
computation (``PURE``) without passing through another module, so a
call nobody thought of fails closed. ``RULES`` then says which modules
may declare which kinds of name (each product adds its own owners,
``rules``): only ``syscalls`` spawns or signals, only the shared ``entry``
imports ``syscalls`` or the real host, only the entry points import
``entry`` and only a product's update tool ``updater``, only the host's
filesystem adapter (and ``build``) writes, only ``durable`` calls that
adapter's ``fs_…`` primitives (so every write goes through it, R-DUR-2), only ``output``
writes messages, only ``layout`` and a product's ``paths`` (and
``runtime`` and ``build``, before and outside the package) hold host
paths, only the host reads ``/proc``, and nobody reaches names
indirectly or another object's private names. A declaration is an exact
name, never a pattern or a whole module. ``durable_write_targets``
reads, for a separate test, the target of every call that may be
``durable``'s atomic write (R-DUR-26).

This module names no product (the import boundary,
``tests/test_import_boundary.py``): each product's host tests give it
their package's directory and table (Sync's, ``tests/sync/host/structure.py``).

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

SOURCE = Path(__file__).parents[2] / "src"
# The package every product's host tools share (#3521).
SHARED = SOURCE / "parishkit" / "hosttools"
SHARED_NAME = "parishkit.hosttools"
PACKAGES = {SHARED_NAME: SHARED}
# What is ours: the shared package and every product's host package
# (``parishkit.PRODUCT.host``), and anything inside one, by its form, so
# that this module names no product. That one product's host package may
# not import another's is the import rules' (each product's
# ``test_imports.py``), not this harness's.
TOP = SHARED_NAME.split(".")[0]
OURS = re.compile(
    rf"(?:{re.escape(SHARED_NAME)}|{re.escape(TOP)}\.[a-z_]+\.host)(?:\.|$)"
)
# The shared fake host's harness, in this package (``tests/hosttools``):
# held to the same rules as the packages, so the fake reaches nothing of
# the real machine. Each product's host tests add their own fakes.
HARNESS = Path(__file__).parent
HARNESS_NAME = __package__
HARNESS_MODULES = {
    f"{HARNESS_NAME}.{name}": HARNESS
    for name in words("fakecosign fakecurl fakefs fakehost fakeprogram")
}


def named(package, table):
    """``table``'s entries, each keyed by its module's short name, keyed
    by the full dotted name of that module in ``package``."""
    return {f"{package}.{name}": value for name, value in table.items()}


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

# What each shared module may use, as exact names, by its short name.
SHARED_TABLE = {
    "__init__": set(),
    "build": set(
        words(
            ".write_bytes argparse.ArgumentParser import:argparse path:/ "
            "import:io import:os import:sys import:time import:zipfile "
            "io.BytesIO os.environ.get sys.stdlib_module_names "
            "pathlib.Path time.gmtime zipfile.ZIP_STORED zipfile.ZipFile "
            "zipfile.ZipInfo"
        )
    ),
    # The one-command script's stamps (#3215): a command run in CI, as build
    # is. It reads the template beside it and writes the script.
    "bootstrap": set(
        words(".write_bytes argparse.ArgumentParser import:argparse pathlib.Path")
    ),
    "output": set(
        words(
            "datetime.UTC datetime.datetime.fromtimestamp import:datetime "
            "import:sys sys.stderr sys.stdout"
        )
    ),
    # The paths every host has, and a product's Layout (#3469): the
    # shared modules' paths, as paths is Sync's.
    "layout": set(words("path:/ pathlib.PurePosixPath")),
    # The supported-platform table and the platform checks (#3527): pure
    # logic over durable and the run's lookups it is given; it reads a
    # stat result's type, and a release's end date and the host's clock
    # as dates.
    "platforms": set(
        words(
            "import:stat stat.S_ISDIR stat.S_ISLNK stat.S_ISREG "
            "import:datetime datetime.UTC datetime.date.fromisoformat "
            "datetime.datetime.fromtimestamp"
        )
    ),
    # The distribution layer (#3611): pure logic over the run, durable
    # store and supervisor it is given.
    "distro": set(),
    # Questions, their checks and the saved answers (#3653): pure logic
    # over the run and durable store it is given.
    "questions": set(),
    # The shared install run (#3656): pure logic over the host it is given;
    # it makes its own file's path absolute, for its trust check; and its
    # entry point (#3659), over entry's machine.
    "install": set(
        words("import:parishkit.hosttools.entry import:posixpath posixpath.abspath")
    ),
    # Its steps that change the server (#3659): pure logic over the run it
    # is given; it makes the install ID from the host's tokens.
    "install_steps": set(words("import:uuid uuid.UUID pathlib.PurePosixPath")),
    # The rule for a site's public name (#3655): pure logic.
    "names": set(),
    # What every tool's run shares (its skeleton, holder mode's check):
    # pure logic over the host, supervisor and durable it is given.
    "flow": set(),
    # Downloads: pure logic over the run and durable store it is given.
    "download": set(),
    # The site's check through HTTPS (#3661): pure logic over the run and
    # supervisor it is given.
    "https": set(),
    # cosign, every product's (#3526): pure logic over the run and durable
    # store it is given; it reads a stat result's type (its kept-check).
    "cosign": set(words("import:stat stat.S_ISDIR stat.S_ISLNK stat.S_ISREG")),
    # JSON the tools did not write, read strictly (#3526): pure logic.
    "jsondata": set(),
    # The tools' JSON records (#3528), read and written through durable:
    # it only looks at a file's type.
    "records": set(words("import:stat stat.S_ISREG")),
    # The shared updater's files, through records and durable.
    "statefiles": set(),
    # The shared updater's hook contract: values and a check, nothing more.
    "hooks": set(),
    # A hand-off's receiving side: its locks checked through locks.
    "handoff": set(),
    # The shared updater's engine: its hooks, locks and records, through
    # flow, locks and statefiles.
    "engine": set(),
    # What every tool's entry point shares (#3528): it builds the real
    # machine, and reads the environment for holder mode only.
    "entry": set(
        words(
            "import:os import:parishkit.hosttools.host "
            "import:parishkit.hosttools.syscalls os.environ"
        )
    ),
    # The shared updater's entry point: its arguments, and the run built
    # over entry's machine.
    "updater": {"import:parishkit.hosttools.entry"},
    # The updater replacing itself (#3551): pure logic over the run and
    # the durable store it is given; it removes its new file whatever
    # happened, and names the file the updater runs from (#3584). It reads
    # the release stamped into the installed zipapp from bytes already
    # read, parsed as source and never run (``stamped``).
    "selfupdate": set(
        words(
            "import:contextlib contextlib.suppress pathlib.PurePosixPath "
            "import:ast ast.parse ast.Call ast.Constant"
        )
    ),
    # A tool's working directory (#3526): pure logic over the durable
    # store it is given; it reads a stat result's type and mode.
    "workdir": set(words("import:stat stat.S_ISDIR stat.S_IMODE")),
    # Which release to install, and its record (#3526): pure logic; it
    # reads GitHub's publication time of each release.
    "releases": set(words("datetime.UTC datetime.datetime datetime.datetime.strptime")),
    # The update policy and its timing (#3574): pure logic over the
    # durable store and the time it is given; it reads a stat result's
    # mode, and the host's time zone database through zoneinfo.
    "policy": set(
        words(
            "import:datetime datetime.UTC datetime.datetime datetime.time "
            "datetime.timedelta datetime.datetime.combine "
            "datetime.datetime.fromtimestamp datetime.time.fromisoformat "
            "import:stat stat.S_IMODE import:zoneinfo zoneinfo.ZoneInfo "
            "zoneinfo.ZoneInfoNotFoundError"
        )
    ),
    # The update policy in an update run (#3574): pure logic over the run
    # it is given, which runs its two questions of systemd; it reads a
    # release's publication time.
    "timer": set(words("import:datetime datetime.datetime")),
    # The release an update would install, found and verified (#3526):
    # pure logic over the run it is given; it removes a download it made
    # in its working directory whatever happened.
    "resolve": set(words("import:contextlib contextlib.suppress")),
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
            ".fs_create_at .fs_pread .fs_tmpfile_at .fs_rename_at "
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
            "os.execve "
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
    # runtime runs before any module of the package may be imported, so it
    # reads the kernel's name itself and writes its own refusal.
    "runtime": set(
        words(
            "import:importlib import:os import:sys importlib.import_module "
            "open os.geteuid path:/ path:/proc sys.dont_write_bytecode "
            "sys.executable sys.exit sys.platform sys.stderr.write "
            "sys.version_info"
        )
    ),
}

# What each of the shared fakes may use, by its short name.
HARNESS_TABLE = {
    # The fake host's harness (HARNESS): the fake filesystem builds
    # OSErrors and lstat's answers as the system does, and nothing else.
    "fakefs": set(
        words(
            "import:os import:stat os.stat_result os.statvfs_result os.strerror "
            "pathlib.PurePosixPath "
            "stat.S_IFDIR stat.S_IFIFO stat.S_IFLNK stat.S_IFREG stat.S_IFSOCK "
            "stat.S_IFCHR"
        )
    ),
    "fakehost": set(
        words(
            "relative1:fakefs.Clock relative1:fakefs.FakeFilesystem "
            "relative1:fakefs.Tokens relative1:fakecurl.FakeCurl"
        )
    ),
    # The fake programs: pure logic over their own state.
    "fakeprogram": set(),
    "fakecurl": set(words("relative1:fakeprogram.Outcome relative1:fakeprogram.ended")),
    # The fake cosign, every product's (#3526): its checks of a
    # release's image.
    "fakecosign": set(
        words(
            "relative1:fakeprogram.Outcome relative1:fakeprogram.ended "
            "pathlib.PurePosixPath"
        )
    ),
}

# Both, by full dotted name. A module missing here fails, and so does a
# declared name the module no longer uses.
ALLOWED = {**named(SHARED_NAME, SHARED_TABLE), **named(HARNESS_NAME, HARNESS_TABLE)}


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
# The shared entry point builds the real machine and reads the
# environment for any module that imports it (review B1 of #3528's
# second part), so importing it is gated as the real machine's modules
# are: only each tool's entry point may. So is importing the shared update
# tool's or installer's: its ``main`` hands entry's machine to any mode or
# hook of its caller's, under the caller's own check.
ENTRY = f"{SHARED_NAME}.entry"
UPDATER = f"{SHARED_NAME}.updater"
INSTALLER = f"{SHARED_NAME}.install"
GATED = (*REAL_MACHINE, ENTRY, UPDATER, INSTALLER)


def shared(*names):
    """The full dotted names of the shared modules ``names``."""
    return frozenset(f"{SHARED_NAME}.{name}" for name in names)


# Each rule: (what, patterns, the shared modules that own it). A product
# adds its own modules to a rule's owners (``rules``).
RULES = (
    ("spawning, signalling, waiting or reaping", PROCESS, shared("syscalls")),
    ("writing files", WRITES, shared("host", "build", "bootstrap")),
    (
        "calling durable's filesystem primitives",
        (f".{PRIMITIVE}*",),
        shared("durable"),
    ),
    ("opening files", ("open",), shared("host", "build", "runtime", "syscalls")),
    ("writing messages", MESSAGES, shared("output")),
    # runtime refuses before output may be imported.
    ("writing errors", ("sys.stderr*",), shared("output", "runtime")),
    # And each product's tools module, the command that runs build: run by
    # developers and CI, never in a zipapp.
    (
        "exiting",
        ("sys.exit", "os._exit", "exit", "quit", "SystemExit"),
        shared("runtime"),
    ),
    # Each tool's entry point reads it, through entry, for its holder mode
    # only, as the program's environment (R-PROC-21).
    ("reading the environment", ENVIRONMENT, shared("host", "build", "entry")),
    ("taking locks", ("import:fcntl", "fcntl*"), shared("host")),
    # The tool signals nothing but a child's group: only the lock holder
    # starts a member of its own group, signals one child, looks at its own
    # group or ends itself by a signal (R-LCK-8, R-PROC-4).
    ("calling the lock holder's primitives", HOLDER_ONLY, shared("locks")),
    # runtime's refusal names /usr/bin/python3, before a product's paths
    # may be imported; build writes it as each zipapp's shebang. layout
    # holds the paths every host has, which the shared modules use and
    # each product's paths takes; and each product's paths.
    ("holding a host path", ("path:/",), shared("layout", "runtime", "build")),
    # syscalls reads a group's members, for supervise.
    ("reading /proc", ("path:/proc",), shared("host", "runtime", "syscalls")),
    # The real machine is built only by each tool's entry point, through
    # entry; every other module works over what it is given (supervise
    # over a Syscalls).
    ("building the real machine", REAL_MACHINE_IMPORTS, shared("entry")),
    # entry does both for whoever imports it, so only the tools' entry
    # points import it: the shared updater's and installer's, and those of a
    # product's tools that have a grammar of their own (Sync's).
    ("importing the entry point", (f"import:{ENTRY}",), shared("updater", "install")),
    # And updater for whoever calls its main: only a product's update tool
    # does, and it never imports entry itself.
    (
        "importing the update tool's entry point",
        (f"import:{UPDATER}",),
        frozenset(),
    ),
    # Nor does any shared module import the installer's (#3659).
    (
        "importing the installer's entry point",
        (f"import:{INSTALLER}",),
        frozenset(),
    ),
    ("importing by name", ("importlib.import_module",), shared("runtime")),
    ("reaching the network", NETWORK, frozenset()),
    ("reaching names indirectly", INDIRECT, frozenset()),
    ("reaching another object's private names", ("._*",), frozenset()),
)


def rules(owners):
    """``RULES`` with a product's own modules added to the owners of the
    rules ``owners`` names (each rule's ``what`` to full module names).
    A name no rule has is ``ValueError``: a misspelt rule would grant
    nothing, silently."""
    unknown = set(owners) - {what for what, _, _ in RULES}
    if unknown:
        raise ValueError(f"no such rule: {sorted(unknown)}")
    return tuple(
        (what, patterns, frozenset(mine) | frozenset(owners.get(what, ())))
        for what, patterns, mine in RULES
    )


def _ours(name):
    """Whether a dotted name is the shared package or a product's host
    package, or inside one (``OURS``)."""
    return OURS.match(name) is not None


def _imported(node, package):
    """Return (local name, what it stands for, record) for one import.

    A relative import resolves against ``package``, the module's own;
    one that climbs out of ours (``_ours``) is recorded as unknown, which is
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

    A name from a pure module or ours (``_ours``) is not, unless it reaches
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
# writes, ``write`` and ``write_by``, and ``write``'s first half,
# ``write_beside``, which can leave the same leftover (not ``WRITES``
# above, the names the "writing files" rule forbids).
ATOMIC_WRITERS = ("write", "write_by", "write_beside")


def durable_write_targets(source, exempt=()):
    """Return the target of each call in a source that may be
    ``durable``'s atomic write: the name in ``paths`` it writes, or None.

    A call may be durable's if it calls ``.write`` with more than one
    argument, or with ``*`` or ``**`` (a file's ``write`` takes one, and
    ``os.write``, the adapter's, is left out), or reaches ``.write``
    without calling it, which could pass it on. Any use of ``.write_by``
    (``Durable.write_by``, whose content another program writes) counts,
    called with any arguments or not called at all; ``.write_beside`` is
    read as ``.write`` is. Only ``paths.NAME``, as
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
    module of the real machine or a shared entry point (``GATED``), else
    an empty set."""
    return {
        f"import:{module}"
        for module in GATED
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


def misowned(table, owned=RULES):
    """Return (module, name, what) for each declaration a rule forbids:
    ``owned`` is the rules with their owners (``RULES``, or a product's
    ``rules``)."""
    found = []
    for module, names in sorted(table.items()):
        for name in sorted(names):
            if _broad(name):
                found.append((module, name, "declaring a pattern or a whole module"))
            if _ours(name) or name.split(".")[0] in PURE:
                # Allowed only because it passes through another module or
                # is a dunder: reaching names indirectly.
                found.append((module, name, "reaching names indirectly"))
            for what, patterns, owners in owned:
                if module not in owners and any(
                    fnmatchcase(name, pattern) for pattern in patterns
                ):
                    found.append((module, name, what))
    return found


def modules(packages=PACKAGES, harness=HARNESS_MODULES):
    """Return {full dotted name: source} for every module of ``packages``
    (each package's dotted name to its directory) and of ``harness``
    (each fake's dotted name to its directory). Subpackages are included,
    so none escapes the rules; a package's ``__init__`` is
    ``PACKAGE.__init__``, so that its relative imports resolve from the
    package itself."""
    found = {}
    for package, root in packages.items():
        for path in sorted(root.rglob("*.py")):
            parts = path.relative_to(root).with_suffix("").parts
            found[".".join([package, *parts])] = path.read_text(encoding="utf-8")
    for name, directory in harness.items():
        path = directory / f"{name.rsplit('.', 1)[-1]}.py"
        found[name] = path.read_text(encoding="utf-8")
    return found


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


def names_curl(source):
    """Whether ``source`` names ``CURL`` (``layout``'s, which a product's
    ``paths`` takes): as an attribute (of ``paths`` or anything else), or
    imported by its name. ``layout``, which defines it, does neither."""
    return any(
        (isinstance(node, ast.Attribute) and node.attr == "CURL")
        or (
            isinstance(node, ast.ImportFrom)
            and any(alias.name == "CURL" for alias in node.names)
        )
        for node in ast.walk(ast.parse(source))
    )
