#!/usr/bin/env python3
"""Check the test files somebody chose for a run by hand (#4408).

    chosen_tests.py {database,browser} "FILE FILE..."

.github/workflows/stewardship-chosen-tests.yml runs this on what was typed
into its form, before anything else sees it. It prints the files on one line,
or says what is wrong and exits 1. An empty list is wrong too: pytest without
a file would run the whole test tree. What it prints is safe to leave unquoted
in a shell: only names of letters, digits and "_", in one folder.

Standard library only: nothing is installed yet when it runs.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KINDS = ("database", "browser")


def chosen(kind, text, root=ROOT):
    """The files named in ``text``, each once and in that order.

    Each must be an existing test_*.py directly under tests/stewardship/KIND/;
    ValueError names every one that is not.
    """
    folder = f"tests/stewardship/{kind}/"
    name = re.compile(re.escape(folder) + r"test_\w+\.py", re.ASCII)
    files = list(dict.fromkeys(text.split()))
    if not files:
        raise ValueError(f"name at least one {kind} test file")
    wrong = [f for f in files if not (name.fullmatch(f) and (root / f).is_file())]
    if wrong:
        whole = f"give the whole path, {folder}test_*.py"
        raise ValueError(f"not a test file of this branch ({whole}): {wrong}")
    return files


def main(argv):
    """See the module's words."""
    if len(argv) != 2 or argv[0] not in KINDS:
        sys.exit('usage: chosen_tests.py {database,browser} "FILE FILE..."')
    try:
        print(*chosen(*argv))
    except ValueError as error:
        sys.exit(f"Chosen tests: {error}")


if __name__ == "__main__":
    main(sys.argv[1:])
