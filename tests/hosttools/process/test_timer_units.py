"""The timer's units, as systemd reads them (tier P, #3574).

``timer.units`` writes the update timer's service and timer; its tier L
test holds their text. This asks systemd's own ``systemd-analyze``:
that ``verify`` finds nothing wrong in either unit, and that the
timer's calendar keeps its UTC and fires every quarter hour. The
service's program is put at a path of the test's own, as ``verify``
checks that it is there; nothing is installed, enabled or started, and
no unit is loaded into the running systemd.

Collected only on Linux with PARISHKIT_RUN_HOST_PROCESS_TESTS=1, which
only the sync-process CI job sets; its container installs the
``systemd`` package for ``systemd-analyze``. It starts
``systemd-analyze`` and nothing else, and signals nothing.
"""

from ..tiers import require

require("PARISHKIT_RUN_HOST_PROCESS_TESTS", "tests/hosttools/tiers.py")

import datetime  # noqa: E402
import itertools  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import timer  # noqa: E402
from parishkit.hosttools.layout import TOOLS_DIR  # noqa: E402

ANALYZE = shutil.which("systemd-analyze")
pytestmark = pytest.mark.skipif(ANALYZE is None, reason="no systemd-analyze here")


def analyze(*arguments, env=None):
    """Run ``systemd-analyze`` with ``arguments``; return what it did."""
    return subprocess.run(
        [ANALYZE, *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )


def test_systemd_finds_nothing_wrong_in_either_unit(tmp_path):
    tool = tmp_path / "parishkit-example-update"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    for name, text in timer.units("example", 4500).items():
        installed = str(TOOLS_DIR / "parishkit-example-update")
        (tmp_path / name).write_text(text.replace(installed, str(tool)))
    names = [str(tmp_path / name) for name in sorted(timer.units("example", 1))]
    result = analyze("verify", *names)
    assert (result.returncode, result.stderr) == (0, ""), result.stderr


def test_the_timer_fires_at_each_quarter_hour_by_utc():
    text = timer.units("example", 1)["parishkit-example-update.timer"]
    (line,) = [each for each in text.splitlines() if each.startswith("OnCalendar=")]
    calendar = line.partition("=")[2]
    # In UTC, so each elapse is one line, in UTC.
    environment = {**os.environ, "TZ": "UTC"}
    result = analyze("calendar", "--iterations=8", calendar, env=environment)
    assert result.returncode == 0, result.stderr
    # systemd keeps the calendar's own zone: by UTC whatever the server's.
    normalized = re.search(r"Normalized form: (.*)$", result.stdout, re.MULTILINE)
    assert normalized and normalized.group(1).endswith(" UTC"), result.stdout
    # Eight elapses in a row, each on a quarter hour, each exactly 15
    # minutes after the one before: an hourly calendar fails here.
    found = re.findall(
        r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC$", result.stdout, re.MULTILINE
    )
    # Each once, should a version also print the UTC line of a UTC one.
    times = [datetime.datetime.fromisoformat(each) for each in dict.fromkeys(found)]
    assert len(times) == 8, result.stdout
    assert all(each.minute % 15 == 0 and each.second == 0 for each in times)
    quarter = datetime.timedelta(minutes=15)
    assert all(b - a == quarter for a, b in itertools.pairwise(times)), times
