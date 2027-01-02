"""Sync's email: who sends it, and through what (#2468; providers spec, Mail).

One account sends it all: the credential in the core's slot ``SLOT``, a Google
service account whose "Acts as" is the mailbox, with the name in front of it
from Settings > Email. ``sender`` gives it as a ``Sender``, whose ``send``
makes one try. Two callers use it:

* a module's job, through ``ctx.mail`` (``jobs.context``), in its own process;
* the test message of the Settings page (``send_test``), in a thread of the
  portal.

Who calls decides about trying again, by the ``code`` of the ``GmailError``
that a failed try raises: with one of ``SETUP`` no message at all can be sent
until a person acts, and after one of ``AGAIN`` the same message may be sent
the next time. ``perhaps_sent`` stands above both.

Nothing here logs an address, a subject or a word of Google's.
"""

import json
import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from parishkit.sync.core.models import DEFAULT_MAIL_SENDER_NAME, CoreSettings
from parishkit.sync.secrets import CredentialUnavailable, get, slots
from parishkit.sync.secrets.kinds import KINDS

if TYPE_CHECKING:
    from parishkit.email.gmail_api import GmailProvider

LOGGER = logging.getLogger(__name__)

SLOT = "mail"  # the core's
SECONDS = 30.0  # for one try, the request for a token included
# For the test message, whose request must end before gunicorn's
# ``graceful_timeout`` does: an ordinary stop would else look like a crash.
TEST_SECONDS = 14.0
TEST_LIMIT = TEST_SECONDS + 1  # how long the page waits for it

# ``GmailError.code``: a person must act before anything can be sent.
SETUP = frozenset(
    {
        "bad_key",
        "refused_key",
        "clock",
        "not_allowed",
        "api_off",
        "no_mailbox",
        "bad_proxy",
    }
)
# The message wasn't sent, and the next try may work.
AGAIN = frozenset({"throttled", "unreachable", "unclear"})

# What ``send_test`` can answer besides a ``GmailError.code``.
SENT, BUSY, BROKEN = "sent", "busy", "broken"


class NotSetUp(Exception):
    """No email can be sent, as no account is chosen or it can't be used."""

    def __init__(self):
        super().__init__(
            "Sync can't send email: no Google account is chosen under Settings > "
            "Email, or it can't be used."
        )


@dataclass(frozen=True, repr=False)
class Sender:
    """The account that sends, and ``header``, its address with the name."""

    provider: "GmailProvider"
    header: str

    def send(
        self,
        *,
        to: Iterable[str],
        subject: str,
        text: str = "",
        html: str = "",
        cc: Iterable[str] = (),
        seconds: float = SECONDS,
    ) -> None:
        """Try once to send one message, within ``seconds``. Raises
        ``GmailError``."""
        from parishkit.email.base import Email

        self.provider.seconds = seconds
        self.provider.send(
            Email(
                subject=subject,
                sender=self.header,
                to=list(to),
                cc=list(cc),
                text=text or None,
                html=html or None,
            )
        )


def sender(hide: Callable[[str], None] = lambda value: None) -> Sender:
    """Who sends now, by what is saved. ``hide`` is given the credential before
    anything is done with it. Raises ``NotSetUp``, and ``GmailError``
    (``bad_key``, ``no_mailbox``) for a key or a mailbox that is none.

    The libraries are loaded here, so the portal has them only once somebody
    sends a test.
    """
    from parishkit.email.gmail_api import GmailProvider

    try:
        value = slots.value_for(slots.CORE, SLOT)
    except slots.SlotUnavailable:
        raise NotSetUp from None
    hide(value)
    account = json.loads(value)
    mailbox = account["subject"]
    return Sender(
        GmailProvider(key=account["key"], mailbox=mailbox, seconds=SECONDS),
        named(name(), mailbox),
    )


def named(name: str, address: str) -> str:
    """``address`` with a name in front of it. The name is always in quotes and
    its letters stay as they are: ``gmail_api`` takes no encoded one, and encodes
    it itself."""
    quoted = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{quoted}" <{address}>'


def name() -> str:
    """The sender's name as saved. This writes nothing."""
    saved = CoreSettings.objects.filter(pk=1).values_list("mail_sender_name", flat=True)
    return saved.first() or DEFAULT_MAIL_SENDER_NAME


def address() -> str:
    """The mailbox that sends, or "" when none is chosen that can be used."""
    if not slots.filled(slots.CORE, SLOT):
        return ""
    chosen = slots.bindings()[slots.CORE, SLOT]
    try:
        value = get(chosen)
    except CredentialUnavailable:
        return ""
    return KINDS["google_service_account"].shown(value)["subject"]


_testing = threading.Lock()  # held while a test message is out


def send_test(who: Sender, to: str, link: str) -> str:
    """Send the test message to ``to``, and say how it went: ``SENT``,
    ``BUSY``, ``BROKEN`` or a ``GmailError.code``. ``link`` is the address of
    the page that asked.

    It is over within ``TEST_LIMIT``. A thread of its own sends, as finding
    Google's addresses has no limit of ours and a request of a page must not
    hang. One test is out at a time, a thread that hangs included, so there is
    never a second such thread.
    """
    from parishkit.email.gmail_api import GmailError
    from parishkit.sync.modules.lookups import quiet

    if not _testing.acquire(blocking=False):
        return BUSY
    found = []

    def work() -> None:
        """Send it. No error leaves the thread, as its words could name a
        person."""
        try:
            with quiet():
                who.send(
                    to=[to],
                    subject="ParishKit Sync: test message",
                    text=(
                        "This is a test message from ParishKit Sync. It arrived, so "
                        "Sync can send email.\n\n"
                        f"You asked for it under Settings > Email:\n{link}\n"
                    ),
                    seconds=TEST_SECONDS,
                )
            found.append(SENT)
        except GmailError as error:
            found.append(error.code)
        except Exception as error:
            LOGGER.warning("The test message failed with %s.", type(error).__name__)
            found.append(BROKEN)
        finally:
            _testing.release()

    thread = threading.Thread(target=work, name="sync-mail-test", daemon=True)
    try:
        thread.start()
    except RuntimeError:  # no thread can be started
        _testing.release()
        return BROKEN
    thread.join(TEST_LIMIT)
    # One that hangs is still looking for Google: it finds its time over then,
    # and sends nothing.
    return found[0] if found else "unreachable"
