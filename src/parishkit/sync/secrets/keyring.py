"""The keyring directory: loading master keys read-only, and creating one.

The directory (bootstrap ``keyring_dir``, default
``$PARISHKIT_ROOT/credentials/sync-keys``) lives outside the data volume, so
a copy of the database alone cannot be decrypted. It holds one file per key,
``<key ID>.key``, containing the key as one line of base64 (32 random
bytes), so ``sudo cat`` prints what goes into the password manager. The
newest key ID encrypts; every key decrypts, so a retired key keeps old
backups readable.

The web app only ever reads the directory (it is mounted read-only). Only
the host-side ``parishkit-sync create-key`` command writes a key, and never
over an existing one.

A key file that the group or others can access, or that is not a regular
file, is refused with its path and the expected mode, as is a directory the
group or others can write: anyone who could read or swap a key could read
or forge every credential.
"""

import base64
import binascii
import contextlib
import errno
import os
import secrets
import stat
from datetime import UTC, datetime
from pathlib import Path

from .crypto import KEY_BYTES, KEY_ID, Key, Keyring

SUFFIX = ".key"
EXPECTED_MODE = "0400"
# A key file is one line of base64; anything much larger is not one.
MAX_FILE_BYTES = 256


class KeyringError(Exception):
    """The keyring cannot be used; the message says which file and why.

    Messages name paths and modes, never a key or a file's contents.
    """


def _check_owner(path: Path, info: os.stat_result, what: str) -> None:
    """Refuse a keyring or key file owned by another account than Sync's.

    Its owner could change or replace it whatever its mode says. Root may
    own it too, since root can do that anyway; and root (``sudo
    parishkit-sync create-key``) may work on a keyring Sync's account owns.
    """
    euid = os.geteuid()
    if euid != 0 and info.st_uid not in (euid, 0):
        raise KeyringError(
            f"The {what} {path} belongs to another account (uid "
            f"{info.st_uid}); it must belong to the account that runs Sync "
            f"(uid {os.geteuid()})."
        )


def _check_directory(directory: Path, info: os.stat_result) -> None:
    """Refuse a keyring that is not a directory, that others can write, or
    that another account owns."""
    if not stat.S_ISDIR(info.st_mode):
        raise KeyringError(f"The keyring {directory} is not a directory.")
    _check_owner(directory, info, "keyring")
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise KeyringError(
            f"The keyring {directory} can be written by its group or others "
            f"(mode {stat.S_IMODE(info.st_mode):04o}); make it mode 0700."
        )


def _unreadable(path: Path, exc: OSError) -> KeyringError:
    """Turn a filesystem error into a message naming the path and the reason.

    For example a key file owned by root that the account running Sync
    cannot open. Only the path and the system's reason are named.
    """
    reason = os.strerror(exc.errno) if exc.errno else type(exc).__name__
    return KeyringError(
        f"Sync cannot read {path} ({reason}); the keyring and its key files "
        "must be readable by the account that runs Sync."
    )


def _read_key(directory: Path, name: str, dir_fd: int) -> Key:
    """Load one key file, checking its type, mode and format.

    The file is opened without following a symbolic link, relative to the
    already opened keyring directory, and the checks look at the opened
    file itself (``fstat``). So a link to a file elsewhere, or a file
    swapped in between a check and the read, is never read as a key.
    """
    path = directory / name
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise KeyringError(
                f"The key file {path} is a symbolic link; a key file must be "
                "a regular file in the keyring itself."
            ) from None
        raise _unreadable(path, exc) from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise KeyringError(f"The key file {path} is not a regular file.")
    with os.fdopen(fd, "rb") as handle:
        _check_owner(path, info, "key file")
        if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise KeyringError(
                f"The key file {path} can be accessed by its group or others "
                f"(mode {stat.S_IMODE(info.st_mode):04o}); it must be mode "
                f"{EXPECTED_MODE} (0600 is also accepted)."
            )
        try:
            content = handle.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            raise _unreadable(path, exc) from None
    try:
        if len(content) > MAX_FILE_BYTES:
            raise ValueError
        material = base64.b64decode(content.strip(), validate=True)
        if len(material) != KEY_BYTES:
            raise ValueError
    except (ValueError, binascii.Error):
        # The contents are never echoed: a damaged key is still key material.
        raise KeyringError(
            f"The key file {path} is not a key: it must hold one line of "
            f"base64 encoding {KEY_BYTES} bytes."
        ) from None
    return Key(name.removesuffix(SUFFIX), material)


def load(directory: Path | None) -> Keyring | None:
    """Return the keyring in ``directory``, or ``None`` if it holds no key.

    Files whose names are not ``<key ID>.key`` (a README, an editor's
    backup, ``create-key``'s hidden temporary file) are ignored. A missing
    directory, like an empty one, means no key yet. Every other problem,
    including a file Sync's account cannot read, is a ``KeyringError``
    naming the file and the reason.
    """
    if directory is None:
        return None
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return None
    except NotADirectoryError:
        raise KeyringError(f"The keyring {directory} is not a directory.") from None
    except OSError as exc:
        raise _unreadable(directory, exc) from None
    try:
        _check_directory(directory, os.fstat(dir_fd))
        try:
            names = sorted(os.listdir(dir_fd))
        except OSError as exc:
            raise _unreadable(directory, exc) from None
        keys = [
            _read_key(directory, name, dir_fd)
            for name in names
            if name.endswith(SUFFIX) and KEY_ID.match(name.removesuffix(SUFFIX))
        ]
    finally:
        os.close(dir_fd)
    if not keys:
        return None
    try:
        return Keyring(keys)
    except ValueError as exc:
        raise KeyringError(f"The keyring {directory} is not usable: {exc}") from None


def new_key_id(now: datetime | None = None) -> str:
    """Return a key ID for a key made at ``now`` (default: this moment, UTC)."""
    return (now or datetime.now(UTC)).strftime("sync-%Y%m%dT%H%M%SZ")


# A key written by ``rotate-key`` but not yet confirmed as escrowed. Its
# name does not match ``<key ID>.key``, so ``load`` ignores it.
PENDING = ".pending-"


def pending_name(key_id: str) -> str:
    """The file name of a pending (unconfirmed) key."""
    return f"{PENDING}{key_id}{SUFFIX}"


@contextlib.contextmanager
def _opened(directory: Path, *, sync: bool = True):
    """Open the keyring for writing; yield its descriptor and its ``stat``.

    The directory is made (mode 0700) if needed and opened once without
    following a symbolic link. Every change works relative to that
    descriptor, and the owner comes from it, so swapping the keyring for a
    link part-way cannot redirect a write. Unless ``sync`` is false (the
    caller flushes itself), the directory is flushed to disk before this
    returns: a power cut must not lose a key that records use, or bring
    back a deleted one.
    """
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise _unreadable(directory, exc) from None
    try:
        owner = os.fstat(dir_fd)
        _check_directory(directory, owner)
        yield dir_fd, owner
        if sync:
            os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def create(directory: Path, now: datetime | None = None, *, pending=False) -> Key:
    """Write a new random key into ``directory`` at mode 0400, and return it.

    ``create-key`` calls this; ``rotate-key`` calls it with ``pending`` set,
    which writes the key under ``pending_name`` (ignored by ``load``) until
    ``publish`` puts it in place. The key is written in full to a hidden
    temporary file and then hard-linked to its name, which fails if a file
    by that name exists, so no key is ever overwritten or seen
    half-written. Run as root (``sudo``) on a keyring Sync's account owns,
    the new file is given to that owner, so Sync can still read every key.
    """
    with _opened(directory) as (dir_fd, owner):
        key = Key(new_key_id(now), secrets.token_bytes(KEY_BYTES))
        name = pending_name(key.id) if pending else f"{key.id}{SUFFIX}"
        if pending and _exists(f"{key.id}{SUFFIX}", dir_fd):
            raise _taken(f"{key.id}{SUFFIX}", directory)
        temporary = f".{key.id}.{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o400, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, "wb") as handle:
                if os.geteuid() == 0 and owner.st_uid != 0:
                    os.fchown(handle.fileno(), owner.st_uid, owner.st_gid)
                handle.write(base64.b64encode(key.material) + b"\n")
                # On disk before anything can be encrypted with it.
                handle.flush()
                os.fsync(handle.fileno())
            _link(temporary, name, dir_fd, directory)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=dir_fd)
    return key


def _exists(name: str, dir_fd: int) -> bool:
    """Whether ``name`` exists in the opened keyring (links not followed)."""
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _taken(name: str, directory: Path) -> KeyringError:
    """The error for a key name already in use."""
    return KeyringError(
        f"A key named {name} already exists in {directory}; wait a second "
        "and run the command again."
    )


def _link(source: str, name: str, dir_fd: int, directory: Path) -> None:
    """Hard-link ``source`` to ``name`` in the keyring, never over a file."""
    try:
        os.link(source, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except FileExistsError:
        raise _taken(name, directory) from None


def publish(directory: Path, key_id: str) -> None:
    """Put the pending key ``key_id`` in place, so Sync uses it.

    From then on it is the newest key: new writes are encrypted with it.
    The link is flushed to disk before this returns; if that fails, the
    link is removed again and the error raised, so a key that might not
    survive a power cut is never left in use. ``rotate-key`` calls this
    under the database's write lock, so nothing can have been encrypted
    with the key yet. Removing the pending name afterwards is tidying
    only: a leftover is ignored by ``load``.
    """
    with _opened(directory, sync=False) as (dir_fd, _owner):
        name = f"{key_id}{SUFFIX}"
        _link(pending_name(key_id), name, dir_fd, directory)
        try:
            os.fsync(dir_fd)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=dir_fd)
            raise
        with contextlib.suppress(OSError):
            os.unlink(pending_name(key_id), dir_fd=dir_fd)


def discard(directory: Path, key_id: str) -> None:
    """Remove the pending key ``key_id`` (never confirmed, never used)."""
    with (
        _opened(directory) as (dir_fd, _owner),
        contextlib.suppress(FileNotFoundError),
    ):
        os.unlink(pending_name(key_id), dir_fd=dir_fd)


class NotFlushed(KeyringError):
    """A key file was removed, but the keyring could not be flushed to disk.

    The removal cannot be undone, so it is a change made, not a refusal.
    """


def delete(directory: Path, key_id: str) -> None:
    """Remove the key file for ``key_id``; ``delete-key`` checks first.

    Raises ``NotFlushed`` if the file is gone but flushing the directory
    failed, so the caller reports a change rather than a refusal.
    """
    with _opened(directory, sync=False) as (dir_fd, _owner):
        try:
            os.unlink(f"{key_id}{SUFFIX}", dir_fd=dir_fd)
        except FileNotFoundError:
            raise KeyringError(f"There is no key {key_id} in {directory}.") from None
        try:
            os.fsync(dir_fd)
        except OSError as exc:
            raise NotFlushed(
                f"{key_id} was deleted from {directory}, but the keyring could "
                f"not be flushed to disk ({exc.strerror})."
            ) from None
