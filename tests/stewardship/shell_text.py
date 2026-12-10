"""Read the operator tools' shell scripts as text, never running them.

Shared by test_ops_pid_checks.py (container-only) and test_ops_ssh_kex.py,
which runs everywhere and so must not import a container-only file
(PS-R-018, tests/conftest.py).
"""

import re
from pathlib import Path

OPS = Path(__file__).resolve().parents[2] / "tools" / "stewardship-ops"


def code(text):
    """A script's lines: continued ones joined, without indentation, blank
    lines and comment lines (a comment line is never continued)."""
    text = "\n".join(x for x in text.split("\n") if not x.lstrip().startswith("#"))
    text = re.sub(r"\\\n\s*", "", text)
    return [x.strip() for x in text.splitlines() if x.strip()]


def shell_files(directory=OPS):
    """Every shell file in the directory, by name; a file of any other kind
    (a binary one included) is passed over."""
    found = {}
    for path in sorted(directory.iterdir()):
        text = path.read_text(errors="replace") if path.is_file() else ""
        shebang = re.match(r"#!.*[/\s](ba|da|k|z|a)?sh(\s|$)", text)
        if path.suffix == ".sh" or shebang:
            found[path.name] = text
    return found
