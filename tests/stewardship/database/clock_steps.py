"""Say why a settings change may be refused by chance in a local run (#4275).

The settings guards refuse a step stored earlier than the step before it. Both
times are PostgreSQL's own (``statement_timestamp()``), a few milliseconds
apart. In Docker's virtual machine on a Mac that clock is set back now and then:
5 times in 7 minutes when measured, by 0.04 to 7.8 ms.
"""

from django.db import IntegrityError

# The guards' words, each seen when the clock was set back on purpose.
REFUSALS = (
    "Activation requires current runtime predecessor",
    "Activation requires matching prepared predecessor",
    "Activation requires YAML checkpoint",
    "Invalid configuration checkpoint attribution",
    "Invalid configuration installer transition",
)
HINT = (
    "This guard also refuses when PostgreSQL's clock was set back between two "
    "statements, which happens in Docker's virtual machine on a Mac. Run the test "
    "again: if it fails again, or failed in CI, look for a real cause (#4275)."
)


def hint(error):
    """The explanation for a test that ended with ``error``, or None."""
    if isinstance(error, IntegrityError) and str(error).startswith(REFUSALS):
        return HINT
    return None
