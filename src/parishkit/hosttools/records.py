"""The tools' own JSON records on the host: read strictly, written so a
later run never refuses them.

Every product's tools keep small JSON files in their state directory
(Sync's ``state.json`` and record of an unfinished change; the shared
updater's ``state.json``, ``changing`` record, hand-off record and status
file, ``statefiles``). Each is written by ``durable``'s atomic write and
read back here as a plain, root's, whole file (R-DUR-1, R-DUR-3):

- ``whole`` reads one: a regular file with one name, root's, writable by
  nobody else, no larger than ``LIMIT``, not empty and ending in a
  newline, since every record is written with one and a cut-short one
  lacks it. An empty or cut-short file is damaged, never "none";
- ``load`` reads it so, then its JSON strictly (``jsondata.parsed``: UTF-8,
  each name of an object once, no NaN or infinity, nesting and numbers
  bounded), then the caller's check of its fields;
- ``dumped`` makes a record's content as the tools write it, read back as
  the readers read it, so nothing is written that a later run would
  refuse.

Each raises ``ValueError`` saying, in words built here, what is wrong;
the caller's refusal adds what the file is and the way out. A field no
check knows is kept and accepted, so a newer release's file stays
readable to an older one (HT-R-051). Moved here from Sync's ``state``
(#3528), which reads its own files through it.
"""

import json
import stat

from .jsondata import DEEP, check_depth, parsed
from .output import reason

# The most any of these files holds; a larger one is not the tools'.
LIMIT = 64 * 1024


def whole(store, path):
    """The content of a plain, root's, whole file at ``path``.

    Raises ``FileNotFoundError`` if nothing is there, and ``ValueError``
    saying why if what is there is not such a file: not a regular file,
    one with another name, not root's or writable by others, empty, cut
    short (no final newline), too large, or one that cannot be looked at
    or read.
    """
    try:
        found = store.lstat(path)
    except FileNotFoundError:
        raise
    except OSError as error:
        # EACCES, EIO, ENOTDIR (the directory replaced by a file): there may
        # be something, so it is damaged, never "none".
        raise ValueError(f"it cannot be looked at ({reason(error)})") from None
    if not stat.S_ISREG(found.st_mode):
        raise ValueError("it is not a plain file")
    if found.st_nlink != 1:
        raise ValueError("it has another name too")
    if found.st_uid != 0:
        raise ValueError("it is not root's")
    if found.st_mode & 0o022:
        raise ValueError("users other than root may change it")
    try:
        data = store.read(path, LIMIT)
    except ValueError:
        raise ValueError("it is larger than any file the tools write") from None
    except OSError as error:
        raise ValueError(f"it cannot be read ({reason(error)})") from None
    if not data:
        raise ValueError("it is empty")
    if not data.endswith(b"\n"):
        raise ValueError("it is cut short")
    return data


def load(store, path, checked):
    """A JSON file's fields, as ``whole`` reads it and ``jsondata.parsed``
    checks it; ``ValueError`` says what is wrong, ``FileNotFoundError`` that
    nothing is there."""
    return parsed(whole(store, path), checked)


def dumped(fields, checked):
    """A JSON file's content, as the tools write it: ASCII, a newline last.

    It is read back as the readers read it (size and ``checked`` too), so
    nothing is written that a later run would refuse: a NaN or an
    infinity in a field no table checks, a value too large or nested too
    deeply. ``ValueError`` says why, also for what JSON cannot hold (a
    set, bytes, keys that are not all text), which ``json`` itself raises
    as ``TypeError``.

    Nesting is checked before anything is written out (#3537): Python
    3.14's ``json`` writes a hundred thousand levels, indented into
    gigabytes, before the size could be checked.
    """
    check_depth(fields)
    try:
        text = json.dumps(fields, indent=2, sort_keys=True, ensure_ascii=True)
    except RecursionError:
        # 3.12's indenting encoder recurses per level: a caller already
        # deep in its stack could meet its limit within DEPTH.
        raise ValueError(DEEP) from None
    except TypeError:
        raise ValueError("it holds a value JSON cannot hold") from None
    data = (text + "\n").encode("ascii")
    if len(data) > LIMIT:
        raise ValueError("it is larger than any file the tools write")
    parsed(data, checked)
    return data


def present(store, path):
    """Whether anything, a link included, is at ``path``. What cannot be
    looked at counts as there."""
    try:
        store.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True
