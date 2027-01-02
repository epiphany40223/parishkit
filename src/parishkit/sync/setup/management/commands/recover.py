"""``parishkit-sync recover``: host-side recovery when nobody can sign in.

Run on the host (inside the container), which is already trusted with the
credential master key:

* ``recover reset-binding ADDRESS``: forget the account bound to an
  allowlisted address (for example after it was re-created); it binds
  again at its next sign-in.
* ``recover add ADDRESS``: put an address on the allowlist.
* ``recover setup-token``: print a new one-time setup token. After setup
  it opens only the identity-provider step (for a broken OAuth client);
  before setup has finished it opens the whole wizard.

Every use, refused ones included, is audited and sends a notification, so
a recovery nobody expected is noticed.
"""

import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from parishkit.sync import audit, notify
from parishkit.sync.accounts.identity import normalize_address
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.accounts.words import address_words
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.setup import tokens
from parishkit.sync.setup.instructions import setup_instructions
from parishkit.sync.setup.models import IDENTITY, SETUP

ACTOR = "host recovery"


def address_argument(value: str) -> str:
    """Return the normalized address, or stop with a usage error."""
    address = normalize_address(value)
    if address is None:
        raise CommandError(f"{address_words().recover_invalid}: {value!r}")
    return address


class Command(BaseCommand):
    """Reset a binding, add an allowlist entry, or issue a setup token."""

    help = "Recover sign-in from the host when nobody can sign in."

    def add_arguments(self, parser):
        """One sub-command per recovery action."""
        actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
        reset = actions.add_parser(
            "reset-binding",
            help="forget the account bound to an allowlisted address",
        )
        reset.add_argument("address")
        add = actions.add_parser("add", help="put an address on the allowlist")
        add.add_argument("address")
        actions.add_parser("setup-token", help="print a new one-time setup code")

    def handle(self, *args, action, **options):
        """Run the action; audit and notify every use, refused ones too.

        The change and its audit record commit together; the output (which
        may hold a token) is printed and the notification sent only after
        that, so nothing changes without a record.
        """
        target = options.get("address", "")
        try:
            with transaction.atomic():
                message, details, output = getattr(self, action.replace("-", "_"))(
                    target
                )
                audit.record(
                    f"recover.{action}", actor=ACTOR, target=target, details=details
                )
        except CommandError as exc:
            audit.record(
                f"recover.{action}",
                actor=ACTOR,
                target=target,
                outcome="refused",
                details={"error": str(exc)},
            )
            notify.send(
                logging.WARNING,
                f"Sync host recovery refused: {action}",
                f"{exc} If nobody expected this, check who can reach the Sync host.",
            )
            raise
        notify.send(
            logging.WARNING,
            f"Sync host recovery used: {action}",
            f"{message} If nobody expected this, check who can reach the Sync host.",
        )
        self.stdout.write(output)

    def reset_binding(self, value: str) -> tuple[str, dict, str]:
        """Forget the bound account and end its sessions."""
        address = address_argument(value)
        entry = AllowlistEntry.objects.filter(address=address).first()
        if entry is None:
            raise CommandError(f"{address} is not on the allowlist.")
        entry.reset_binding()
        message = f"Reset the sign-in binding of {address}."
        return message, {}, f"{message} It binds again at its next sign-in."

    def add(self, value: str) -> tuple[str, dict, str]:
        """Add an allowlist entry."""
        address = address_argument(value)
        if AllowlistEntry.objects.filter(address=address).exists():
            raise CommandError(f"{address} is already on the allowlist.")
        AllowlistEntry.objects.create(address=address, added_by=ACTOR)
        message = address_words().recover_added.format(address)
        return message, {}, message

    def setup_token(self, value: str) -> tuple[str, dict, str]:
        """Issue a setup token; it is printed, never audited or sent.

        Runs in ``handle``'s transaction, which holds the write lock, so
        the scope cannot go stale if Finish commits at the same moment.
        """
        scope = IDENTITY if CoreSettings.setup_finished() else SETUP
        token = tokens.issue(scope)
        return (
            "Issued a new one-time setup code.",
            {"scope": scope},
            setup_instructions(token),
        )
