#!/usr/bin/env python3
"""Choose the ``sync-browser-engine`` jobs a CI run starts, and their engines.

A pull request's run tests Sync's UI in Chromium alone (#3334), as
Stewardship's does (#2788, ``quality_sharding.browser_jobs``), unless the
pull request carries the ``ci: all-engines`` label, which asks for every
engine of both products. Every other run, above all the dispatched full runs
that release evidence reads (the nightly one on ``main`` and Sync's
releases'), tests every engine. Whether the jobs run at all is still
``affected.py``'s ``sync_browser`` output.

ci.yml's ``validate`` job runs this file, which uses the standard library
only. ``sync_browser_jobs`` is the JSON list the ``sync-browser-engine``
matrix expands; ``sync_browser_engines`` names the engines those jobs test,
which the ``sync-browser`` gate requires to be every engine outside a pull
request.
"""

import argparse
import json
import sys
from pathlib import Path

ENGINES = ("chromium", "firefox", "webkit")
# The engine a pull request's run tests.
PULL_REQUEST_ENGINE = "chromium"
# Shards per engine (#2531, #3282), in the order the jobs start: WebKit's
# first, because WebKit, the slowest, holds the gate. ci.yml's comment at
# sync-browser-engine has the measured times.
SHARDS = {"webkit": 3, "firefox": 3, "chromium": 2}


def browser_jobs(event, all_engines=False):
    """The jobs a run of EVENT starts, each an engine and its shard I/N.

    Only a pull request's run narrows to Chromium, unless ALL_ENGINES says
    the pull request carries the label.
    """
    narrow = event == "pull_request" and not all_engines
    return [
        {"engine": engine, "shard": f"{number}/{count}"}
        for engine, count in SHARDS.items()
        if not narrow or engine == PULL_REQUEST_ENGINE
        for number in range(1, count + 1)
    ]


def main(argv=None):
    """Append the run's jobs and engines to OUTPUT, GitHub's step output.

    The printed plan line is what tools/ci/pr_ready.py reports.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--event", required=True, help="the run's GitHub event")
    parser.add_argument(
        "--all-engines",
        choices=("true", "false"),
        default="false",
        help="whether a pull request asked for every engine",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    jobs = browser_jobs(args.event, args.all_engines == "true")
    named = {job["engine"] for job in jobs}
    engines = " ".join(engine for engine in ENGINES if engine in named)
    with args.output.open("a", encoding="utf-8") as stream:
        stream.write(f"sync_browser_jobs={json.dumps(jobs)}\n")
        stream.write(f"sync_browser_engines={engines}\n")
    print(f"CI_SYNC_BROWSER_PLAN {args.event}: {len(jobs)} job(s) testing {engines}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
