#!/usr/bin/env python3
"""Run a manual smoke test of mail through the Gmail API, with permission to send only.

Sends one short message, only to the addresses given with ``--to`` and
``--bcc``, as the ``--mailbox`` of a Google Workspace. The service account
needs domain-wide delegation for ``gmail.send`` alone, and the Gmail API turned
on in its project. Without ``--send`` it only shows what it would do: it reads
no key and asks nobody. Nothing of the key is ever printed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from parishkit.config import ConfigError
from parishkit.email.base import Email
from parishkit.email.gmail_api import SCOPE, GmailProvider


def main() -> int:
    """Preview, or with --send actually send, one test message."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service-account-file", required=True, type=Path)
    parser.add_argument("--mailbox", required=True, help="mailbox to send as")
    parser.add_argument("--to", required=True, help="the one recipient")
    parser.add_argument("--bcc", help="a second one, whom the first must not see")
    parser.add_argument("--subject", default="ParishKit Gmail send-only smoke test")
    parser.add_argument("--send", action="store_true", help="actually send")
    args = parser.parse_args()

    print(f"Gmail API smoke test as: {args.mailbox}")
    print(f"Scope: {SCOPE}")
    print(f"Recipient: {args.to}" + (f", hidden: {args.bcc}" if args.bcc else ""))
    print(f"Subject: {args.subject}")
    if not args.send:
        print("Dry run only. Re-run with --send to read the key and send.")
        return 0

    try:
        key = json.loads(args.service_account_file.expanduser().read_text())
    except (OSError, ValueError):
        print("FAILED: the service account's key file can't be read.")
        return 1
    try:
        # Only here: whether Google hides the second one is what this is to show.
        GmailProvider(key=key, mailbox=args.mailbox, hidden=bool(args.bcc)).send(
            Email(
                subject=args.subject,
                sender=f"ParishKit <{args.mailbox}>",
                to=[args.to],
                bcc=[args.bcc] if args.bcc else [],
                text="ParishKit manual Gmail send-only smoke test.",
                html="<p>ParishKit manual <strong>Gmail</strong> send-only "
                "smoke test.</p>",
            )
        )
    except ConfigError as error:
        # A GmailError has a fixed text, without an address or the key.
        print(f"FAILED: {error}")
        return 1
    print("Sent. Check that it arrived, from ParishKit and the right mailbox.")
    if args.bcc:
        print("In the first one's copy, Show original must not name the hidden one.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
