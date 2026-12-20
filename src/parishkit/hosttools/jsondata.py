"""JSON the tools did not write, read strictly (#3526).

Every product's tools read JSON from elsewhere: a file another run left,
a release's record, GitHub's list of releases. Each is read here
(``parsed``), first written for Sync's state files
(``parishkit.sync.host.state``), so that what a lenient reader lets by
is refused in words built here, never Python's: bytes that are not
UTF-8, a name given twice in one object, NaN or an infinity (nor a
number too large to be finite), nesting deeper than ``DEPTH``, or an
integer too long for Python to read.
"""

import json
import math

# How deeply a document's lists and objects may nest (#3537). Python's
# own limits differ too much to rely on: 3.12's ``json.loads`` reads about
# 10,000 levels (its C recursion limit), 3.14's about 116,000, and 3.12's
# indenting writer recurses once per level, so it fails near 1,000 frames
# less what the caller already has on the stack. Half of that is the
# limit here, so the writer has room on every Python; it makes 3.12
# stricter too, for documents 501 to about 10,000 levels deep. The tools'
# files and GitHub's release lists nest a few levels.
DEPTH = 500

# The refusal's words, shared with the writers (Sync's state module).
DEEP = "it is nested too deeply"


class _Damaged(ValueError):
    """What the strict JSON parse finds wrong, in words built here."""


def _once(pairs):
    """A JSON object's fields, each name at most once."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _Damaged("a field appears more than once")
    return fields


def _no_constant(name):
    """Refuse NaN and the infinities, which JSON does not have."""
    raise _Damaged("it holds a value JSON does not allow")


def _finite(text):
    """A JSON number with a fraction or exponent, refused unless finite:
    ``1e999`` would otherwise be read as infinity."""
    value = float(text)
    if not math.isfinite(value):
        _no_constant(text)
    return value


def check_depth(value):
    """Refuse ``value`` (``ValueError``, in the reader's words) if its lists
    and objects (or tuples, which ``json`` writes as lists) nest more than
    ``DEPTH`` deep.

    The walk keeps a stack of iterators of its own rather than recursing,
    so it cannot meet Python's recursion limit before its own, and holds
    at most ``DEPTH`` of them, however wide the document is; a value that
    holds itself is refused too, once the walk is ``DEPTH`` deep in it."""
    pending = [iter((value,))]
    while pending:
        for item in pending[-1]:
            if isinstance(item, dict):
                item = item.values()
            elif not isinstance(item, (list, tuple)):
                continue
            # The top value is level 0; a container found with DEPTH
            # iterators already open would be level DEPTH.
            if len(pending) > DEPTH:
                raise ValueError(DEEP)
            pending.append(iter(item))
            break
        else:
            pending.pop()


def parsed(data, checked):
    """A JSON file's fields from its content, parsed strictly and checked
    by ``checked`` (None, or what is wrong); ``ValueError`` says, in
    words built here, what is wrong. Strictly: UTF-8, each name of an
    object once, no NaN or infinity (nor a number too large to be
    finite), nesting (``check_depth``) and numbers bounded. Any module
    reading JSON it did not write reads it so."""
    try:
        fields = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_once,
            parse_constant=_no_constant,
            parse_float=_finite,
        )
    except UnicodeDecodeError:
        raise ValueError("it is not UTF-8 text") from None
    except json.JSONDecodeError as error:
        raise ValueError(
            f"it is not whole JSON (line {error.lineno}, column {error.colno})"
        ) from None
    except _Damaged:
        raise
    except RecursionError:
        # This Python's parser stopped before check_depth could look (as
        # 3.12's does past its recursion limit): the refusal is the same.
        raise ValueError(DEEP) from None
    except ValueError:
        # Python's limit on an integer's digits: its own words would name it.
        raise ValueError("it holds a number too long") from None
    check_depth(fields)
    found = checked(fields)
    if found is not None:
        raise ValueError(found)
    return fields
