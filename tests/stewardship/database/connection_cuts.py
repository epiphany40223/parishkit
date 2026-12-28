"""End the product's own database session at a chosen step (#4097)."""

import threading

from django.db import connection, connections


def backend():
    """This thread's database session id."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def elsewhere(work):
    """Run ``work`` in a thread of its own, on its own connection, to its end."""
    failed = []

    def run():
        """Keep an error for the caller; close this thread's connection."""
        try:
            work()
        except BaseException as error:
            failed.append(error)
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(60)
    assert not thread.is_alive()
    if failed:
        raise failed[0]


def terminate(pid):
    """End ``pid`` from another session, as a restart or an operator would."""

    def end():
        """The fixture's reconnect hook made this session a service's login;
        the superuser behind it ends the other one."""
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])
            assert cursor.fetchone()[0]

    elsewhere(end)


def cut_at(monkeypatch, module, name, n=1, *, after=False):
    """End this thread's session just before (or after) the n-th call of ``name``.

    Returns the list of calls, one entry each.
    """
    real, calls = getattr(module, name), []

    def wrapped(*args, **kwargs):
        """The real function, with the cut beside its n-th call."""
        calls.append(args)
        cut = len(calls) == n
        if cut and not after:
            terminate(backend())
        value = real(*args, **kwargs)
        if cut and after:
            terminate(backend())
        return value

    monkeypatch.setattr(module, name, wrapped)
    return calls
