"""After the portal has ended: what the run history says of each step. Reads the
database file alone."""

import sqlite3

data = sqlite3.connect("file:/parishkit/sync/sync.sqlite3?mode=rw", uri=True)
rows = data.execute(
    "SELECT module, state, peak_memory, started_at, ended_at, reason "
    "FROM sync_jobs_step ORDER BY id"
)
for module, state, peak, started, ended, reason in rows:
    print(f"S {module} {state} {peak or 0} {started} | {ended} | {reason}")
