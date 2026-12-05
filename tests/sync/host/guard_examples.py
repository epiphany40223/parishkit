"""Failing examples for the tier L and S guard: each must fail.

``test_guard.py`` runs these in a pytest run of their own; pytest never
collects this file otherwise (its name does not start with ``test_``).
Every example would be harmless if the guard let it through: programs
are started by paths that do not exist (or as a shell's no-op); signals
are signal 0, which checks a target exists and sends nothing, to this
process or its own group, except SIGWINCH, whose default is to be
ignored; timers are set to 0, which only cancels one; limits are set to
what they already are; ctypes and cffi only open or look up. A fork's
child exits at once. ``os.abort`` is wrapped and ``pty.spawn`` watched
too, but neither has an example: nothing would make them harmless if the
guard let them through (a failed exec in pty.spawn's child would go on
running these tests).
"""

import _posixsubprocess
import _signal
import ctypes
import os
import resource
import signal
import subprocess
import threading

MISSING = "/nonexistent/parishkit-sync-guard-example"


def test_popen():
    subprocess.run([MISSING], check=False)


def test_posix_spawn():
    os.posix_spawn(MISSING, [MISSING], {})


def test_exec():
    os.execv(MISSING, [MISSING])


def test_system():
    os.system(":")


def test_fork():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)


def test_forkpty():
    pid, fd = os.forkpty()
    if pid == 0:
        os._exit(0)
    os.close(fd)
    os.waitpid(pid, 0)


def test_fork_exec():
    _posixsubprocess.fork_exec()


def test_subprocess_fork_exec():
    subprocess._fork_exec()


def test_kill():
    os.kill(os.getpid(), 0)


def test_killpg():
    os.killpg(os.getpgrp(), 0)


def test_pthread_kill():
    signal.pthread_kill(threading.get_ident(), 0)


def test_raise_signal():
    signal.raise_signal(signal.SIGWINCH)


def test_signal_module_raise_signal():
    _signal.raise_signal(signal.SIGWINCH)


def test_alarm():
    signal.alarm(0)


def test_setitimer():
    signal.setitimer(signal.ITIMER_REAL, 0)


def test_ctypes():
    ctypes.CDLL(None)


def test_ctypes_symbol():
    # pythonapi was opened when ctypes was imported, before arming.
    ctypes.pythonapi["Py_IsInitialized"]


def test_ctypes_variable():
    ctypes.c_int.in_dll(ctypes.pythonapi, "Py_OptimizeFlag")


def test_setrlimit():
    limits = resource.getrlimit(resource.RLIMIT_CORE)
    resource.setrlimit(resource.RLIMIT_CORE, limits)


try:
    import cffi
except ImportError:  # pragma: no cover - cffi is in Sync's environment
    cffi = None

if cffi is not None:

    def test_cffi():
        cffi.FFI().dlopen(None)


if hasattr(resource, "prlimit"):  # Linux only

    def test_prlimit():
        resource.prlimit(os.getpid(), resource.RLIMIT_CORE)


if hasattr(signal, "pidfd_send_signal"):  # Linux only

    def test_pidfd_send_signal():
        signal.pidfd_send_signal(-1, 0)

    def test_signal_module_pidfd_send_signal():
        _signal.pidfd_send_signal(-1, 0)


def test_caught():
    # The test hides the refusal, but the guard has recorded the call.
    try:  # noqa: SIM105 (the catch is the point)
        os.kill(os.getpid(), 0)
    except Exception:
        pass


def test_nothing():
    # The control: a test that starts and signals nothing passes.
    pass
