"""Reproduce the configuration activation window (#429) against real storage."""

import logging
import time
from contextlib import contextmanager
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, connections

from parishkit.stewardship import activation_hold
from parishkit.stewardship.accounts.authority import parse_version
from parishkit.stewardship.accounts.installation_lock import (
    INSTALLER_LOCK,
    installation_lock,
)


@contextmanager
def activation_window(store, *, waited_out=False, installing=True):
    """Select a successor YAML one activation ahead of SQL, as apply_version does.

    The successor is written and selected but never activated, which is the
    state between ``store.select`` and the database activation's commit. As
    in apply_version, a separate session holds the installer lock throughout
    (unless ``installing`` is False, which models an activation that failed
    after selecting the YAML: nothing is running to finish it). The window
    stays open for the block.

    With ``waited_out`` it ends during the second wait of the code under test
    (``activation_hold``'s, which then takes no time): the base is selected
    again and the lock released. To every reader that is the activation's
    commit, since YAML and SQL agree once more. No clock is involved, so a slow
    machine meets the window too (#4216). A block that ends without those two
    waits fails: its code never met the window, or tried again only once. The
    waits of every thread count, so keep other waiting work out of the block.
    """
    base = store.active()
    document = base.document()
    document["version_id"] = str(uuid4())
    document["predecessor_digest"] = base.digest
    candidate = parse_version(document, validate_sections=store.validate_sections)
    store.write_version(candidate)
    acquired, release = Event(), Event()

    def installer():
        """Hold the installer's session lock on this thread's own connection."""
        try:
            with installation_lock():
                acquired.set()
                release.wait(60)
        finally:
            connections.close_all()

    holder = Thread(target=installer, daemon=True) if installing else None
    if holder is not None:
        holder.start()
        assert acquired.wait(10)
    store.select(candidate)

    def close():
        """Agree again, then let the installer go, as a committed activation does."""
        store.select(base)
        release.set()

    waits = []

    def wait(seconds):
        """Stand in for the wait, and end the window during the second."""
        waits.append(seconds)
        if len(waits) == 2:
            close()

    with pytest.MonkeyPatch.context() as patch:
        if waited_out:
            clock = SimpleNamespace(monotonic=time.monotonic, sleep=wait)
            patch.setattr(activation_hold, "time", clock)
        try:
            yield candidate
        finally:
            close()
            if holder is not None:
                holder.join(10)
    if waited_out:
        assert len(waits) >= 2, f"Waits in the window: {len(waits)}, not 2."


def errors(caplog):
    """The ERROR (or worse) lines logged by the application or Django."""
    return [
        record
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and record.name.startswith(("parishkit", "django"))
    ]


def recorded_holds(monkeypatch):
    """Count the background admissions that met the activation window.

    Proves a test's window was really observed by the worker, rather than
    opening and closing between two admissions.
    """
    from parishkit.stewardship import runtime_background
    from parishkit.stewardship.accounts.authority import AuthorityChanging

    original, holds = runtime_background.matching_authority, []

    def matching(store):
        """Delegate, noting each AuthorityChanging on its way out."""
        try:
            return original(store)
        except AuthorityChanging:
            holds.append(1)
            raise

    monkeypatch.setattr(runtime_background, "matching_authority", matching)
    return holds


@contextmanager
def installer_busy():
    """Hold the installer's lock in another session, file and database equal.

    That is a settings change before its switch, or another Administrator's
    action that takes the same lock, such as a pause (#4099).
    """
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s,%s)", INSTALLER_LOCK)
        yield
    finally:
        other.close()


def assert_site_busy(answer):
    """A dialog's or an in-place control's refusal in the one wording (#4099)."""
    assert answer.status_code == 409, answer.content
    body = answer.json()
    assert [error["code"] for error in body["errors"]] == ["not_available"]
    assert body["refusal"] == {
        "message": (
            "Another change is being applied at this moment, so nothing was done."
        ),
        "fix": "Try again in a few seconds.",
        "link": None,
        "again": True,
    }
    assert answer.stewardship_reason == "site_busy"
