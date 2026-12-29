"""The mail helper's report that an email may leave now (#4267).

Nothing of an email leaves before the SMTP command ``DATA``. So a mail helper
writes this one line to its parent and flushes it just before that command, for
every email and on every connection. If that fails, ``DataReportFailed`` ends
the helper and the command is never sent.

The parent may then call an email certainly unsent when the helper's process is
gone (killed or not, but reaped), everything it wrote was read to the end of
the pipe, and this line isn't there. The order is what makes it safe: the line
is in the pipe, which outlives the helper, before the first byte of ``DATA``
can be on its way. Anything else the parent can't read is uncertain, and an
uncertain email is never sent again by itself.

A helper that doesn't report would break this, so ``HELPERS`` names the ones
that do; a test runs each of them up to ``DATA``. The parent starts its helper
from its own installed package (``sys.executable -I -m``), and an update
replaces the whole container, so the two always come from one image. Only where
the parent runs from ``PYTHONPATH``, which ``-I`` ignores, can the helper be
another copy; never send real email so.

The Slack helpers do the same just before the first byte of their request, once
the connection and its TLS stand (#4274).
"""

import sys

SLACK_HELPERS = frozenset({"readiness_notification_worker", "operational_slack_worker"})
# The programs that report.
HELPERS = SLACK_HELPERS | {
    "readiness_delivery_worker",
    "family_delivery_worker",
    "digest_delivery_worker",
    "weekly_delivery_worker",
    "operational_mail_worker",
    "security_mail_worker",
}
# What a helper for one email writes; a batched one adds the email's number.
DATA_LINE = b"data\n"


class DataReportFailed(Exception):
    """The report could not be written, so ``DATA`` must not be sent."""


def report_data(output=None, line=DATA_LINE):
    """Tell the parent that the next step is ``DATA``; raise if that fails."""
    try:
        output = sys.stdout.buffer if output is None else output
        output.write(line)
        output.flush()
    except Exception:
        raise DataReportFailed("The helper lost its parent.") from None
