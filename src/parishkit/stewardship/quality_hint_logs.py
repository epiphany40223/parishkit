"""Fetch CI job logs and divide out runner speed, for the hint refit tools.

quality_browser_hints and quality_database_hints both refit
quality_sharding's hints from per-test seconds in CI job logs. This module
holds what they share: the ``CI_PROGRESS ... END`` line, fetching a run's
job logs with ``gh``, and normalising each job's seconds by its runner's
speed. Read-only: it never changes a run.
"""

import json
import re
import statistics
import subprocess
from collections import defaultdict
from pathlib import Path

from parishkit.child_start import start_child
from parishkit.retry import RetryPolicy, retry_call

# One test's end, as quality_pytest logs it. Node IDs may contain spaces, so
# the node is everything up to " elapsed=". pytest's progress letter may come
# first, and before it the prefix of a partition that runs beside others:
# "[partition N] " in a database job, "[chromium 1/6] " in a browser job.
END = re.compile(r"CI_PROGRESS \S+ END (\S.*) elapsed=([0-9.]+)s\s*$")

# The API sometimes answers 502; three tries a few seconds apart ride it out.
GH_POLICY = RetryPolicy(attempts=3, initial_delay=5)


def gh(*args):
    """Run ``gh ARGS`` and return its standard output, retrying failures.

    The child starts through start_child (PS-R-003). It has no time limit:
    a person runs these tools and can interrupt a stuck call, and gh's own
    requests time out.
    """
    command = ["gh", *args]

    def call():
        process = start_child(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        output, error = process.communicate()
        if process.returncode:
            raise subprocess.CalledProcessError(
                process.returncode, command, output, error
            )
        return output

    return retry_call(call, policy=GH_POLICY, retry_on=(subprocess.CalledProcessError,))


def run_jobs(run_id, prefix, latest=False):
    """Every attempt's jobs of RUN_ID whose name starts with PREFIX.

    Return dicts with the job's id, name, attempt and conclusion and the
    run's event, oldest attempt first. A rerun job's earlier attempts are
    logs too: a browser job's killed attempt holds the tests it finished.
    After "Re-run failed jobs", a later attempt also lists the jobs that had
    already succeeded, as copies under new IDs with the same name and start
    time; only the first listing of each is kept. With LATEST, only the
    latest attempt, which lists every job of the run once.
    """
    attempts = json.loads(gh("api", f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}"))
    last, event = attempts["run_attempt"], attempts.get("event")
    jobs, seen = [], set()
    for attempt in range(last if latest else 1, last + 1):
        output = gh(
            "api",
            "--paginate",
            f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/attempts/{attempt}/jobs",
            "--jq",
            ".jobs[] | {id, name, conclusion, started_at}",
        )
        for line in output.splitlines():
            job = json.loads(line)
            copy = (job["name"], job["started_at"])
            if job["name"].startswith(prefix) and copy not in seen:
                seen.add(copy)
                jobs.append(job | {"attempt": attempt, "event": event})
    return jobs


def fetch_logs(run_ids, prefix, cache, successful=False, latest=False):
    """Save each RUN_IDS job named PREFIX... under CACHE/RUN/ID.log.

    A log already saved is reused, so a rerun of the tool fetches nothing.
    With SUCCESSFUL, only jobs that succeeded; with LATEST, only the latest
    attempt's (``run_jobs``). Return (run ID, job, path) for each job, in
    run order.
    """
    logs = []
    for run_id in run_ids:
        directory = Path(cache) / str(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        for job in run_jobs(run_id, prefix, latest):
            if successful and job["conclusion"] != "success":
                continue
            path = directory / f"{job['id']}.log"
            if not path.exists():
                text = gh(
                    "api",
                    "--allow-escape-sequences",
                    f"repos/{{owner}}/{{repo}}/actions/jobs/{job['id']}/logs",
                )
                # Written whole after a complete download, so an interrupted
                # fetch leaves no partial log to be reused.
                path.write_text(text, encoding="utf-8")
            logs.append((str(run_id), job, path))
    return logs


def runner_factors(samples, minimum=0.5):
    """Each job's runner speed against the median runner.

    SAMPLES maps a job to {key: seconds}, where a key is a test or a file
    that other jobs (of other runs) measured too. A job's factor is the
    median, over its keys of at least MINIMUM median seconds measured by
    more than one job, of the key's seconds against its median across the
    jobs; 1 when it has no such key. Dividing a job's seconds by its factor
    gives seconds on a median runner. With one run each key has one job, so
    every factor is 1.
    """
    by_key = defaultdict(list)
    for values in samples.values():
        for key, seconds in values.items():
            by_key[key].append(seconds)
    medians = {
        key: statistics.median(values)
        for key, values in by_key.items()
        if len(values) > 1 and statistics.median(values) >= minimum
    }
    factors = {}
    for job, values in samples.items():
        ratios = [
            seconds / medians[key] for key, seconds in values.items() if key in medians
        ]
        factors[job] = statistics.median(ratios) if ratios else 1.0
    return factors


def normalized_medians(samples, factors):
    """Each key's median seconds on a median runner, across SAMPLES' jobs."""
    by_key = defaultdict(list)
    for job, values in samples.items():
        for key, seconds in values.items():
            by_key[key].append(seconds / factors[job])
    return {key: statistics.median(values) for key, values in by_key.items()}
