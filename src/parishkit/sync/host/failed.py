"""What a command of Sync's image wrote when it failed, for a person and the log.

Python writes the line that matters last, after dozens of others, so the shared
``supervise.said``, which shows a program's first words, shows none of it.

``words`` is how the command ended, with that one line. ``whole`` is all of it,
bounded, for the log, which a person may be asked to send. So neither passes on what
it does not know: **a line is kept only if it is of a form that the program itself
writes**, and any other is counted and left out. Kept are:

- a traceback's own lines: files, line numbers and the program's own code;
- the error itself, its words only for the kinds in ``KNOWN``: those name tables,
  columns, files and migrations. Any other error's words may quote what is stored (a
  name, an address, a credential), so its kind alone is kept;
- what Django, Podman and ``parishkit-sync`` say in lines of their own (``OWN``).
"""

import re

from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import said

BEGINS = "Traceback (most recent call last):"
# The errors whose words hold nothing that is stored: SQLite's and the system's, by
# what they are called in Python and through Django, and Django's own of its set-up.
KNOWN = re.compile(
    r"(?:sqlite3\.|django\.db\.utils\.|django\.db\.migrations\.exceptions\.)\w+"
    r"|django\.core\.(?:management\.base\.CommandError|exceptions\.ImproperlyConfigured)"
    r"|(?:OS|Permission|FileNotFound|FileExists|NotADirectory|IsADirectory|Import"
    r"|ModuleNotFound|Memory)Error"
)
ERROR = re.compile(r"([A-Za-z_][\w.]*)(?:: (.*))?")
# Django's check of a table's references names the row by its key, which is stored.
STORED = re.compile(r"(\b(?:key|value)) '.*")
FRAME = re.compile(r' *File "[^"]*", line [0-9]+(?:, in \S+)?')
OWN = re.compile(
    r"Operations to perform:|Running migrations:|  Apply all migrations: [\w, ]+"
    r"|  Applying [\w.]+\.\.\.(?: OK)?|  No migrations to apply\."
    r"|(?:CommandError|Error|parishkit-sync): .*"
    r"|The above exception was the direct cause of the following exception:"
    r"|During handling of the above exception, another exception occurred:"
)
# The most lines that ``whole`` gives, the last ones, and the longest of each.
MOST, LONGEST = 150, 300


def _error(line):
    """A traceback's last line, its words only if they hold nothing stored."""
    found = ERROR.fullmatch(line)
    if found is None:
        return None
    kind, wrote = found.groups()
    if wrote is None:
        return kind
    if KNOWN.fullmatch(kind) is None:
        return f"{kind} (its words are left out: they may quote what is stored)"
    return f"{kind}: " + STORED.sub(r"\1 [left out]", wrote)


def _kept(ended):
    """Each line that the command wrote as it may be shown, None for one that may not;
    and the last error that a traceback ends with, or None."""
    lines, error, traced = [], None, False
    text = (ended.output or b"").decode("utf-8", "replace")
    for line in text.splitlines():
        if not line.strip():
            continue
        before, begins, _ = line.partition(BEGINS)
        if begins:  # Perhaps after a line that Django had not ended.
            lines += [before] if OWN.fullmatch(before) else []
            lines, traced = [*lines, BEGINS], True
        elif traced and (FRAME.fullmatch(line) or line.startswith("    ")):
            lines.append(line)
        elif traced:
            traced, found = False, _error(line)
            error = found or error
            lines.append(found)
        else:
            lines.append(line if OWN.fullmatch(line) else None)
    return lines, error


def traced(ended):
    """Whether the command ended with an error that it did not foresee."""
    return _kept(ended)[1] is not None


def words(ended, program):
    """How the command ended, with the line that says why."""
    if ended.ended.timed_out or ended.ended.overflowed:
        return said(ended, program)
    lines, error = _kept(ended)
    last = error or (lines[-1] if lines else "")
    if last is None:
        last = "its last line is left out, since it may quote what is stored"
    status = f"{program} exited with status {ended.ended.status}"
    return f"{status}: {shown(last, 600)}" if last else status


def whole(ended):
    """All that the command wrote, as lines for the log: the last ``MOST``."""
    lines = _kept(ended)[0]
    found = [shown(line, LONGEST) for line in lines if line is not None][-MOST:]
    if missing := len(lines) - len(found):
        found.append(f"({missing} more lines are left out.)")
    return found
