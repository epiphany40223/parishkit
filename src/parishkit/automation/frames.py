"""The host-to-container frames that follow the session preamble (AUTO-R-011).

The container cannot read host paths, so a product's host half reads every
host file itself and sends it on standard input, after the session
preamble, as one tagged line each, in this order:

1. ``pk-admin-document/1 <base64>``: the saved page document of ``--from -``;
2. ``<tag> <base64>``: the value of the one ``--secret FIELD=-``, under the
   tag the product's adapter names for that page's field;
3. ``pk-admin-file/1 <field> <file name> <base64>``: one per ``FIELD=@-``
   upload, in the order the uploads appear on the command line;

and then, only when a ``NAME=-`` input is given, that value as it is.

The command line the container sees names each one with ``-`` (``--from
-``, ``--secret FIELD=-``, ``FIELD=@-``), never a host path. A line that is
missing, mistagged, not base64 or too long is a usage error that names no
part of it. A value may be one byte over its limit, so a page that refuses a
too-long value does so in its own words (the host half reads at most the
limit plus one byte); anything longer is refused here.
"""

import base64
import binascii
import re

from . import errors

DOCUMENT_TAG = "pk-admin-document/1"
FILE_TAG = "pk-admin-file/1"
# A saved page document, and an uploaded file: the host half refuses
# anything larger before sending it. The page's own limit still applies.
DOCUMENT_LIMIT = 8 * 1024 * 1024
UPLOAD_LIMIT = 32 * 1024 * 1024
# A file name as the host half sends it: its base name, with every other
# character replaced by "_" so it is one word.
FILE_NAME = re.compile(r"[A-Za-z0-9._-]{1,255}")
FIELD_NAME = re.compile(r"[A-Za-z0-9_.\[\]-]{1,128}")


def _line(stream, limit):
    """One line of at most ``limit`` bytes, without its newline."""
    raw = stream.readline(limit + 1)
    if len(raw) > limit or not raw.endswith(b"\n"):
        raise errors.UsageError("An input line is missing or too long.")
    return raw[:-1]


def read_frame(stream, tag, limit, words=0):
    """One frame: its ``words`` names after the tag, and its decoded value.

    Returns ``(names, value)``; ``value`` is bytes of at most ``limit`` plus
    one.
    """
    encoded = 4 * ((limit + 1 + 2) // 3)
    # The tag, each name with its space, the value and the newline.
    line = _line(stream, len(tag) + 1 + words * 257 + encoded + 1)
    parts = line.split(b" ")
    if len(parts) != words + 2 or parts[0] != tag.encode("ascii"):
        raise errors.UsageError("An input line is malformed.")
    try:
        names = [part.decode("ascii") for part in parts[1:-1]]
        value = base64.b64decode(parts[-1], validate=True)
    except (UnicodeDecodeError, binascii.Error, ValueError):
        raise errors.UsageError("An input line is malformed.") from None
    if len(value) > limit + 1:
        raise errors.UsageError("An input line is too long.")
    return names, value


def read_document(stream):
    """The saved page document's bytes (``--from -``)."""
    return read_frame(stream, DOCUMENT_TAG, DOCUMENT_LIMIT)[1]


def read_upload(stream, field):
    """One upload for ``field``: its file name and bytes.

    The frame must name the same field the command line does, so frames
    cannot be shifted between fields.
    """
    (name, file_name), value = read_frame(stream, FILE_TAG, UPLOAD_LIMIT, words=2)
    if name != field or not FILE_NAME.fullmatch(file_name):
        raise errors.UsageError("An upload's input line is malformed.")
    if len(value) > UPLOAD_LIMIT:
        raise errors.UsageError("An upload is too large.")
    return file_name, value
