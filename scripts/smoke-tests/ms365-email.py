#!/usr/bin/env python3
"""Run a manual Microsoft 365 (Microsoft Graph sendMail) email smoke test.

Sends one short message, only to the address given with ``--to``, as the
``--sender`` mailbox, using an app registration's client-credentials secret
read from a file at run time. Without ``--send`` it only shows what it would
do. The secret is never printed, and the tenant and client IDs are shown
shortened.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from parishkit.config import ConfigError
from parishkit.email.base import Email
from parishkit.email.ms365 import MS365Provider


def shortened(value: str) -> str:
    """Show only the last four characters of an identifier."""
    return f"...{value[-4:]}" if len(value) > 4 else "..."


def main() -> int:
    """Preview, or with --send actually send, one test message."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, help="directory (tenant) ID")
    parser.add_argument("--client-id", required=True, help="application (client) ID")
    parser.add_argument(
        "--client-secret-file",
        required=True,
        type=Path,
        help="file holding the client secret (read only with --send)",
    )
    parser.add_argument("--sender", required=True, help="mailbox to send as")
    parser.add_argument("--to", required=True, help="the one recipient")
    parser.add_argument("--subject", default="ParishKit Microsoft 365 smoke test")
    parser.add_argument("--send", action="store_true", help="actually send")
    args = parser.parse_args()

    print(f"Microsoft 365 email smoke test as: {args.sender}")
    print(f"Tenant: {shortened(args.tenant_id)}  Client: {shortened(args.client_id)}")
    print(f"Recipient: {args.to}")
    print(f"Subject: {args.subject}")
    if not args.send:
        print("Dry run only. Re-run with --send to read the secret and send.")
        return 0

    provider = MS365Provider.from_config(
        {
            "tenant_id": args.tenant_id,
            "client_id": args.client_id,
            "client_secret_file": str(args.client_secret_file),
        }
    )
    try:
        provider.send(
            Email(
                subject=args.subject,
                sender=args.sender,
                to=[args.to],
                text="ParishKit manual Microsoft 365 email smoke test.",
                html="<p>ParishKit manual <strong>Microsoft 365</strong> email "
                "smoke test.</p>",
            )
        )
    except ConfigError as exc:
        # MS365Error messages never contain the secret.
        print(f"FAILED: {exc}")
        return 1
    print("Sent. Check the recipient's inbox (and the sender's Sent Items).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
