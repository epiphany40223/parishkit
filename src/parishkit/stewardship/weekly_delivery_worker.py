"""Finite weekly mail helper: private bytes in, closed outcome out, no ORM.

Run with no argument it submits exactly one message and exits. Run with
``--session`` it is a batched helper (#2417): the Family helper's session
protocol (``family_delivery_worker.serve``) admitting only this helper's
weekly mail type, which Ministry leader emails use, so a batch of them
shares one token and one SMTP connection.
"""

import json
import logging
import sys

from .data_report import report_data
from .family_delivery_process import MAX_WEEKLY_INPUT
from .family_delivery_worker import decode_envelope, serve
from .weekly_delivery import WeeklyDeliveryMail, deliver_weekly


def decode_request(raw):
    """Validate only the no-attachment weekly payload before credential exchange."""
    return decode_envelope(raw, mail_class=WeeklyDeliveryMail, limit=MAX_WEEKLY_INPUT)


def main():
    """Never emit private diagnostics, including for malformed direct invocation."""
    logging.disable(logging.CRITICAL)
    if sys.argv[1:] == ["--session"]:
        try:
            return serve(
                sys.stdin.fileno(),
                sys.stdout.buffer,
                mail_class=WeeklyDeliveryMail,
                limit=MAX_WEEKLY_INPUT,
            )
        except Exception:
            return 1
    try:
        candidate, settings, mail, profile, redirect, ehlo_name = decode_request(
            sys.stdin.buffer.read(MAX_WEEKLY_INPUT + 1)
        )
        result = deliver_weekly(
            candidate,
            settings,
            mail,
            profile=profile,
            redirect=redirect,
            ehlo_name=ehlo_name,
            before_data=report_data,
        )
        sys.stdout.write(
            json.dumps(result.wire_payload(), separators=(",", ":")) + "\n"
        )
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
