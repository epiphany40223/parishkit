"""``parishkit-sync setup``: print the one-time token for first-run setup."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from parishkit.sync import audit
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.setup import tokens
from parishkit.sync.setup.instructions import setup_instructions
from parishkit.sync.setup.models import SETUP


class Command(BaseCommand):
    """Issue the first-run setup token. A person runs this on the server once
    Sync is installed; the installer only names it."""

    help = (
        "Print a one-time setup code and the address of the setup wizard. "
        "A new code replaces any earlier one. Only before setup has finished; "
        "after that, use 'recover setup-token'."
    )

    def handle(self, *args, **options):
        """Issue the token and print it; it is never stored or logged."""
        # One transaction (it holds the write lock), so Finish cannot commit
        # between the check and the new token.
        with transaction.atomic():
            if CoreSettings.setup_finished():
                raise CommandError(
                    "Setup has already finished. If nobody can sign in, run "
                    "'sudo parishkit-sync recover setup-token'."
                )
            token = tokens.issue(SETUP)
            audit.record("setup.token_issued", actor="host", details={"scope": SETUP})
        self.stdout.write(setup_instructions(token))
