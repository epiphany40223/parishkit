"""What may be said of an exception that nobody expected: its type, and where
in Sync's own code it came from. Its text, its arguments and a traceback's
source lines could hold a person's name or a secret (jobs spec, Module API).

Only the standard library, as the worker needs this before Django is loaded.
"""

import traceback
from pathlib import Path

import parishkit

# Where our own code is. Elsewhere a file's or function's name could be made
# of data, as in code that a library builds.
OUR_CODE = (Path(parishkit.__file__).parent,)


def where(error: BaseException) -> str:
    """The places in our code an exception passed through, the innermost
    first, as a long text is cut at its end."""
    places = []
    for frame, line in traceback.walk_tb(error.__traceback__):
        path = Path(frame.f_code.co_filename)
        for ours in OUR_CODE:
            if path.is_relative_to(ours):
                name = path.relative_to(ours.parent)
                places.append(f"{name}:{line} in {frame.f_code.co_name}")
                break
    return ", ".join(reversed(places))
