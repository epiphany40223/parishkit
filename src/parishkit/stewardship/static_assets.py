"""Build public static assets without loading deployment secrets or a database."""

import gzip
import os
import secrets
from importlib import import_module
from pathlib import Path

from parishkit.config import ConfigError

from .runtime_paths import private_directory

# Text types worth compressing (#3095). Images and fonts are already
# compressed, and a sidecar for them would only cost disk.
COMPRESSIBLE_SUFFIXES = frozenset({".css", ".js", ".svg", ".json", ".txt", ".html"})
# Below this a file fits in a packet or two either way.
COMPRESS_MIN_BYTES = 1024


def gzip_sidecar(name, data):
    """The gzip copy Caddy should send for static file ``name``, or None.

    Only a text type of at least ``COMPRESS_MIN_BYTES``, and only when gzip
    saves at least a tenth. The bytes are deterministic: level 9, and
    ``mtime=0`` with ``gzip.compress`` writing no file name, so one release
    always collects the same tree. The page-weight test counts with this
    same function, so it weighs what Caddy sends.
    """
    if Path(name).suffix.lower() not in COMPRESSIBLE_SUFFIXES:
        return None
    if len(data) < COMPRESS_MIN_BYTES:
        return None
    packed = gzip.compress(data, compresslevel=9, mtime=0)
    return packed if len(packed) * 10 <= len(data) * 9 else None


def write_gzip_sidecars(root):
    """Write ``<file>.gz`` beside each worthwhile file under ``root``.

    Caddy's ``file_server { precompressed gzip }`` serves these stored bytes
    to a browser that accepts gzip, and the original to any other; Caddy
    itself never compresses or decompresses (the operations spec,
    "Production ingress and TLS"). Each sidecar takes its file's mode, set
    with ``fchmod`` so the umask cannot narrow it (a copy Caddy cannot read
    makes it send the file uncompressed, silently), and its file's times.
    Directory symlinks are not followed, file symlinks are skipped, and an
    existing ``.gz`` name is never overwritten (``O_EXCL``): a
    collected tree is new and empty, so a clash means something is wrong.
    """
    files = []
    for directory, _, names in os.walk(root):
        files.extend(Path(directory, name) for name in names)
    for path in sorted(files):
        if path.is_symlink() or not path.is_file():
            continue
        packed = gzip_sidecar(path.name, path.read_bytes())
        if packed is None:
            continue
        status = path.stat()
        sidecar = path.with_name(path.name + ".gz")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(sidecar, flags, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(descriptor, status.st_mode & 0o777)
            handle.write(packed)
        os.utime(sidecar, ns=(status.st_atime_ns, status.st_mtime_ns))


def collect_static(destination):
    """Populate one empty operator-selected private directory, never clear a tree.

    The output is public code-owned assets only. Caddy later mounts it read-only;
    user uploads and authenticated exports must never be copied into this tree.
    A partial failure preserves files for diagnosis instead of deleting a caller's
    directory. Retry with a new empty target after inspecting the failed output.
    The gzip sidecars are written last, from the files just collected, so none
    can be older than its file (#3095).
    """
    import django
    from django.conf import settings
    from django.core.management import call_command

    if settings.configured:
        raise ConfigError("Static collection requires a fresh non-HTTP process.")
    target = private_directory(destination)
    if any(target.iterdir()):
        raise ConfigError("Static collection requires an empty private directory.")
    base = import_module("parishkit.stewardship.settings.base")
    values = {name: getattr(base, name) for name in dir(base) if name.isupper()}
    values.update(
        SECRET_KEY=secrets.token_urlsafe(48),
        STATIC_ROOT=str(target),
        FILE_UPLOAD_PERMISSIONS=0o600,
        FILE_UPLOAD_DIRECTORY_PERMISSIONS=0o700,
    )
    settings.configure(**values)
    django.setup()
    call_command("collectstatic", interactive=False, verbosity=0, clear=False)
    write_gzip_sidecars(target)
    return {"static_assets_collected": True}
