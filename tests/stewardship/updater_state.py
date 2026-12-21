"""The updater's state files as a server holds them, and the shell that reads
them, for the recovery tools' tests (#3550).

Only the host packages and their tests may import the shared updater
(`tests/hosttools/test_imports.py`), so the fields are written out here.
`tests/stewardship/host/test_recovery_tools.py` holds them to what the
updater itself writes and reads. That test is standard library only, so this
module imports nothing else.
"""

import json
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
HOST = TOOLS / "stewardship-upgrade-host.sh"
RESTORE = TOOLS / "stewardship-ops" / "pk-restore"
PRUNE = TOOLS / "stewardship-prune-images.sh"
BEGIN = "# BEGIN updater state and locks (#3550)."
END = "# END updater state and locks (#3550).\n"

RUNNING = "stewardship-v1.60.0"
TARGET = "stewardship-v1.61.0"
IMAGE = "ghcr.io/example/stewardship@sha256:"

STATE = {"release": RUNNING, "version": "1.60.0"}
# The record of a change that a kill cut short: not yet marked failed.
CHANGING = {
    "run": "run-1",
    "time": "2026-12-20T03:00:00Z",
    "from_release": RUNNING,
    "from_version": "1.60.0",
    "from_image": IMAGE + "a" * 64,
    "to_release": TARGET,
    "to_version": "1.61.0",
    "to_image": IMAGE + "b" * 64,
    "stage": "change",
    "migrations": "partial",
    "failed": False,
    "writers_stopped": False,
    "background": False,
}


def whole(fields):
    """A file's content, as the updater writes it."""
    return json.dumps(fields, indent=2, sort_keys=True) + "\n"


def block(script):
    """The shell in ``script`` that meets the updater, up to its end mark."""
    text = script.read_text()
    return text[text.index(BEGIN) : text.index(END) + len(END)]
