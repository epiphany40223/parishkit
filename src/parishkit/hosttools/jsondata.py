"""JSON the tools did not write, read strictly (#3526).

Every product's tools read JSON from elsewhere: a file another run left,
a release's record, GitHub's list of releases. Each is read here
(``parsed``), first written for Sync's state files
(``parishkit.sync.host.state``), so that what a lenient reader lets by
is refused in words built here, never Python's: bytes that are not
UTF-8, a name given twice in one object, NaN or an infinity (nor a
number too large to be finite), nesting too deep, or an integer too
long for Python to read.
"""

import json
import math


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


def parsed(data, checked):
    """A JSON file's fields from its content, parsed strictly and checked
    by ``checked`` (None, or what is wrong); ``ValueError`` says, in
    words built here, what is wrong. Strictly: UTF-8, each name of an
    object once, no NaN or infinity (nor a number too large to be
    finite), nesting and numbers bounded. Any module reading JSON it did
    not write reads it so."""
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
        raise ValueError("it is nested too deeply") from None
    except ValueError:
        # Python's limit on an integer's digits: its own words would name it.
        raise ValueError("it holds a number too long") from None
    found = checked(fields)
    if found is not None:
        raise ValueError(found)
    return fields
