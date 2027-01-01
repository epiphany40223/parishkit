"""Where a module's pages meet the job runner (#2214), which replaces what is
here: Sync runs no module job yet, so Preview this change and Run now are
unavailable with these reasons (UI-R-013).

A run reads its saved settings through ``storage.current()``, which refuses
damaged config with a plain reason (``storage.Damaged``). What a Preview is
asked for, and what #2214 adds for it, is in the jobs spec (Preview runs).
"""

PREVIEWS = "Previews arrive in a later version of Sync."
RUNS = (
    "Sync can't run jobs yet: runs and schedules arrive in a later version. "
    "Until then nothing here runs, even while the module is on."
)
