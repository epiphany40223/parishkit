"""Google Workspace email through the Gmail API, with permission to send only.

The service account needs domain-wide delegation for one scope,
``gmail.send``, and the Gmail API turned on in its project. With that it can
send as a mailbox of the domain and read none. The SMTP back-end
(``google_workspace``) needs ``https://mail.google.com/``, which opens every
mailbox. ParishKit Sync uses this one; the CLI tools and their configuration
keep the other.

**One try, within one time limit.** ``send`` ends after ``seconds``, the
request for a token included, however slowly Google answers: a timer ends the
connection. Only looking up names (DNS) stands outside this limit, as nothing
can end that; the system's own limit counts there.
Nothing is tried again here but once with a new token, when Google says that
it didn't accept the old one.

**Every failure is a ``GmailError``** with a fixed text and a ``code``. It
names no address and repeats no word of Google's or of a library's.
``perhaps_sent`` tells the two kinds apart:

* False: the message was not sent, so it can be sent again.
* True (``delivery_unknown``): the request may have reached Google, and its
  answer was lost or was an error of Google's own. Sending again could
  deliver the message twice.

The place decides, not the kind of error: until a connection stands, TLS
included, nothing of the message has left.

**The message's own headers are all that Google goes by**, as its API has no
list of recipients beside them. So every entry must give exactly one plain
address, and the finished message is read again: it goes to exactly those who
were asked for, or it isn't sent. A name from outside can add nobody.

**No hidden recipients yet.** Google is said to take ``Bcc`` out of what people
get. Until a real message has shown that, ``bcc`` is refused; only the smoke
test, which is to show it, can switch it on.

A proxy that the environment names (``HTTPS_PROXY``, ``NO_PROXY``) is used, as
by ``requests`` and so by the rest of Sync. It carries the encrypted
connection, whose other end must show Google's certificate.

Another fact about Google that no test here can show: a ``From`` that is
neither the mailbox nor one of its aliases is replaced by the mailbox.
"""

from __future__ import annotations

import base64
import http.client
import json
import math
import re
import socket
import ssl
import threading
import time
from collections.abc import Mapping
from contextlib import suppress
from email import message_from_bytes, policy
from email.utils import getaddresses
from types import SimpleNamespace
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

from requests.utils import get_environ_proxies, select_proxy

from parishkit.config import ConfigError
from parishkit.email.base import Email, EmailMessage, EmailProvider, build_message
from parishkit.email.ms365 import retry_after
from parishkit.google.auth import (
    load_service_account_info,
    refused_request_times,
    require_token_answer,
)

SCOPE = "https://www.googleapis.com/auth/gmail.send"
# The only two addresses asked. A key file names a token address of its own,
# which is not used: a signed request must go to nobody but Google.
TOKEN_URL = "https://oauth2.googleapis.com/token"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
SECONDS = 30.0  # for a whole ``send``
CONNECT = 10.0  # of them, for a connection to one of the addresses of a name
# Google's documented way for larger messages is another one, an upload.
MAX_MESSAGE_BYTES = 3_500_000
MOST_BYTES = 256 * 1024  # of an answer
LONGEST_PAUSE = 24 * 3600.0  # seconds; Google's longest quota is one of a day
BUSY_CODES = (408, 429)
# One plain address: what stands on both sides of its @ is ASCII, without quotes.
ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
ADDRESS = re.compile(
    rf"(?=.{{3,254}}\Z)(?=[^@]{{1,64}}@){ATOM}(?:\.{ATOM})*@{LABEL}(?:\.{LABEL})*\Z"
)
# An address after a name, which is in quotes if it holds a mark that could end
# it. Nothing that can't be seen, and no "=?", with which an encoded word begins.
NAMED = re.compile(r'(?:"(?:[^"\\]|\\.)*"|[^"\\()<>\[\]:;@,]*) ?<([^<>]*)>\Z')
UNSEEN = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]|=\?")
# The reasons Google gives with a 403 that only means "too much for now".
TOO_MUCH = {
    "rateLimitExceeded",
    "userRateLimitExceeded",
    "quotaExceeded",
    "dailyLimitExceeded",
    "RATE_LIMIT_EXCEEDED",
}

WORDS = {
    "bad_key": "The service account's key can't be used. Create a new one.",
    "refused_key": (
        "Google refused the service account's key, or the mailbox that it sends as. "
        "One of them may be gone."
    ),
    "clock": "Google refused the request, as this computer's clock is wrong.",
    "not_allowed": (
        "Google doesn't let this service account send email. Authorize the scope "
        f"{SCOPE} for it in the Workspace Admin console."
    ),
    "api_off": (
        "The Gmail API is off in the service account's Google Cloud project. Turn it "
        "on there."
    ),
    "no_mailbox": "The account to send as doesn't use Gmail. Choose another mailbox.",
    "bad_message": (
        "The email can't be built. Check its subject, its addresses and its files."
    ),
    "hidden": "An email through Google can't have hidden recipients (Bcc) yet.",
    "bad_proxy": (
        "The proxy that this server is set to use can't be used for email. Its "
        "address must begin with http:// and name a host."
    ),
    "too_large": "The email is too large for Gmail's API here (about 3.5 MB in all).",
    "refused_message": "Google refused this email. Check its addresses.",
    "throttled": "Google takes no more email for now. The email was not sent.",
    "unreachable": "Google could not be reached in time. The email was not sent.",
    "unclear": "Google gave an answer that can't be read. The email was not sent.",
    "delivery_unknown": (
        "Google didn't confirm the email. It may have been sent, so it was not sent "
        "again."
    ),
}


class GmailError(ConfigError):
    """The message was not sent, or only perhaps (``perhaps_sent``).

    ``code`` is a key of ``WORDS``, whose text this says. ``retry_after``
    gives the seconds to wait if Google asked for a pause (``throttled``).
    """

    def __init__(self, code: str, *, wait: float | None = None):
        super().__init__(WORDS[code])
        self.code = code
        self.perhaps_sent = code == "delivery_unknown"
        self.retry_after = wait


class _Lost(Exception):
    """No answer came. ``left``: whether the request may have left."""

    def __init__(self, left: bool):
        super().__init__()
        self.left = left


class _BadProxy(Exception):
    """The environment names a proxy that this can't go through."""


class _Answer(NamedTuple):
    """An answer of Google's. Its ``data`` is empty if it could not be read."""

    status: int
    headers: Any
    data: bytes

    def json(self) -> dict:
        """The JSON object in it, or an empty one."""
        try:
            found = json.loads(self.data)
        except (ValueError, RecursionError):
            return {}
        return found if isinstance(found, dict) else {}


def _proxy(url: str) -> tuple[str, int, dict[str, str]] | None:
    """The proxy for ``url``: its host, its port, and the header with its
    password if it has one. Chosen as ``requests`` does it. Raises
    ``_BadProxy``."""
    found = select_proxy(url, get_environ_proxies(url))
    if not found:
        return None
    try:
        parts = urlsplit(found if "://" in found else f"http://{found}")
        host, port = parts.hostname, parts.port or 80
    except ValueError:
        raise _BadProxy from None
    if parts.scheme != "http" or not host:
        raise _BadProxy
    if parts.username is None:
        return host, port, {}
    who = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
    known = base64.b64encode(who.encode()).decode()
    return host, port, {"Proxy-Authorization": f"Basic {known}"}


class _Line(http.client.HTTPSConnection):
    """One connection, which a timer ends when the time is over.

    A timeout of a socket starts anew with every byte that comes, so a peer
    that sends one now and then could hold the caller for ever.
    """

    def __init__(self, url: str, ends: float):
        host = urlsplit(url).hostname
        proxy = _proxy(url)
        # The server's certificate and its name are checked, also behind a proxy.
        tls = ssl.create_default_context()
        super().__init__(*(proxy[:2] if proxy else (host, 443)), context=tls)
        if proxy:
            self.set_tunnel(host, 443, headers=proxy[2])
        self._ends = ends
        self._handle: socket.socket | None = None
        self._timer: threading.Timer | None = None
        # ``http.client`` connects with this, and then speaks to the proxy and
        # starts TLS: both under the timer.
        self._create_connection = self._watched

    def _watched(self, *_) -> socket.socket:
        """A connection to the host or the proxy, with its timer."""
        made = self._reach()
        try:
            # A second handle, as the first becomes TLS's own.
            self._handle = made.dup()
            left = self._ends - time.monotonic()
            self._timer = threading.Timer(max(0, left), self._cut)
            self._timer.daemon = True
            self._timer.start()
            made.settimeout(max(0.001, left))
        except BaseException:
            made.close()
            raise
        return made

    def _reach(self) -> socket.socket:
        """A connection to the first of the name's addresses that answers. They
        share the time that is left."""
        found = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        for *_, address in found:
            left = self._ends - time.monotonic()
            if left <= 0:
                break
            with suppress(OSError):
                return socket.create_connection(address[:2], min(CONNECT, left))
        raise OSError("No address answered.")

    def _cut(self) -> None:
        """End the connection, which wakes the thread that waits for it."""
        with suppress(OSError):  # the peer was first
            self._handle.shutdown(socket.SHUT_RDWR)

    def end(self) -> None:
        """Let everything go. Not ``close``: ``http.client`` calls that before
        the answer's body has been read."""
        if self._timer is not None:
            self._timer.cancel()
        self.close()
        if self._handle is not None:
            self._handle.close()


def _post(url: str, headers: Mapping[str, str], body: bytes, ends: float) -> _Answer:
    """One request, following no redirect. Raises ``_Lost``, and ``GmailError``
    for a proxy that can't be used."""
    try:
        line = _Line(url, ends)
    except (_BadProxy, http.client.InvalidURL, ValueError):
        # The last two name the host or the user, which may be odd in any way.
        raise GmailError("bad_proxy") from None
    left = False
    try:
        try:
            line.connect()
        except RuntimeError:  # no thread is to be had for the timer
            raise OSError from None
        left = True
        line.request("POST", urlsplit(url).path, body, dict(headers))
        response = line.getresponse()
        try:
            data = response.read(MOST_BYTES)
        except (OSError, http.client.HTTPException):
            data = b""  # the status alone says whether Google took it
        return _Answer(response.status, response.headers, data)
    except (OSError, http.client.HTTPException, ValueError):
        raise _Lost(left) from None
    finally:
        line.end()


class GmailProvider(EmailProvider):
    """Send mail as one mailbox of a Google Workspace.

    ``key`` is the content of a service account's key file, ``mailbox`` the
    address it sends as, and ``seconds`` the limit of a whole ``send``, except
    for looking up names (DNS), which can take longer. ``hidden`` allows
    ``bcc``, and is for the smoke test only. Use one from one thread at a time.
    It keeps its token for the next message.
    """

    def __init__(
        self,
        *,
        key: Mapping[str, Any],
        mailbox: str,
        seconds: float = SECONDS,
        hidden: bool = False,
    ) -> None:
        """Check the form of the key and the mailbox; nothing is asked of Google
        yet. Raises ``GmailError`` (``bad_key``, ``no_mailbox``), which says
        nothing of either."""
        self.seconds = seconds
        self.hidden = hidden
        if not (isinstance(mailbox, str) and ADDRESS.match(mailbox)):
            raise GmailError("no_mailbox")
        try:
            wanted = {
                name: key[name]
                for name in ("client_email", "private_key", "private_key_id")
            }
            self._account = load_service_account_info(
                {**wanted, "token_uri": TOKEN_URL}, scopes=[SCOPE], subject=mailbox
            )
        except (ConfigError, KeyError, TypeError):
            raise GmailError("bad_key") from None

    def __repr__(self) -> str:
        """Neither the key nor the mailbox."""
        return "GmailProvider()"

    def send(self, message: Email, *, dry_run: bool = False) -> EmailMessage:
        """Send ``message``, or with ``dry_run`` only build it, within
        ``seconds`` but for looking up names.

        Returns the message as it was given to Google. Raises ``GmailError``
        and nothing else, also for what ``build_message`` refuses.
        """
        ends = time.monotonic() + self.seconds
        built, raw = self._build(message)
        if dry_run:
            return built
        if len(raw) > MAX_MESSAGE_BYTES:
            raise GmailError("too_large")
        body = json.dumps({"raw": base64.urlsafe_b64encode(raw).decode()}).encode()
        answer = self._submit(body, ends)
        if answer.status == 401:  # the token was withdrawn early: renew it once
            self._account.token = None
            answer = self._submit(body, ends)
        if answer.status != 200:
            raise refusal(answer)
        return built

    def _build(self, message: Email) -> tuple[EmailMessage, bytes]:
        """The message, and its bytes as Google gets them."""
        try:
            hidden = list(message.bcc)
            if hidden and not self.hidden:
                raise GmailError("hidden")
            asked = {
                "From": [plain(message.sender)],
                "To": [plain(each) for each in message.to],
                "Cc": [plain(each) for each in message.cc],
                "Bcc": [plain(each) for each in hidden],
            }
            built = build_message(message)
            if hidden:
                # The API has no envelope: this is how it learns of them.
                built["Bcc"] = ", ".join(hidden)
            raw = built.as_bytes(policy=policy.SMTP)
            if not (asked["To"] or asked["Cc"] or hidden):
                raise ValueError("The email goes to nobody.")
            head = raw.partition(b"\r\n\r\n")[0]
            if headers(head) != built.keys() or addressees(head) != asked:
                raise ValueError("The email reads otherwise than it was asked for.")
            return built, raw
        except GmailError:
            raise
        except Exception:
            # The libraries' errors are of many kinds, and name a header's text
            # or a file. Nothing has been sent, whatever went wrong here.
            raise GmailError("bad_message") from None

    def _submit(self, body: bytes, ends: float) -> _Answer:
        """Hand the message to Google once."""
        headers = {
            "Authorization": f"Bearer {self._token(ends)}",
            "Content-Type": "application/json",
        }
        try:
            return _post(SEND_URL, headers, body, ends)
        except _Lost as lost:
            code = "delivery_unknown" if lost.left else "unreachable"
        raise GmailError(code)

    def _token(self, ends: float) -> str:
        """An access token, a new one if the last has run out."""
        from google.auth import exceptions

        def ask(url, method="POST", body=None, headers=None, **_):
            """One request as google-auth makes it. A refusal ends here, as
            google-auth would wait and ask again, past any limit."""
            try:
                answer = _post(TOKEN_URL, headers or {}, body or b"", ends)
            except _Lost:
                raise GmailError("unreachable") from None
            if answer.status != 200:
                raise no_token(answer)
            require_token_answer(answer.status, answer.data)
            return SimpleNamespace(
                status=answer.status, headers=answer.headers, data=answer.data
            )

        if not self._account.valid:
            try:
                self._account.refresh(ask)
            except GmailError:
                raise  # it is a ``ValueError`` too, as every ``ConfigError``
            except (exceptions.GoogleAuthError, ValueError, KeyError, TypeError):
                raise GmailError("unclear") from None
        token = self._account.token
        if not (token.isascii() and token.isprintable()):
            self._account.token = None
            raise GmailError("unclear")
        return token


def plain(entry: str) -> str:
    """The address in ``entry``, which is one alone or ``Name <address>``.
    Raises ``ValueError`` for anything that a reader could take for another or
    for more than one."""
    if UNSEEN.search(entry):
        raise ValueError("An entry has a character that can't be seen.")
    named = NAMED.match(entry)
    if named and {"\\", "@"} <= set(entry[: named.start(1)]):
        # A reader that knows no escape in quotes could find an address there.
        raise ValueError("A name has a backslash and an @.")
    address = named[1] if named else entry
    if not ADDRESS.match(address):
        raise ValueError("An entry is not one plain address.")
    return address


def headers(head: bytes) -> list[str]:
    """The names of a finished message's headers, in their order."""
    return message_from_bytes(head).keys()


def addressees(head: bytes) -> dict[str, list[str]]:
    """Who a finished message is from and to, by its headers, read in two ways
    that must agree. Raises ``ValueError``."""
    found = {}
    old = message_from_bytes(head)
    modern = message_from_bytes(head, policy=policy.default)
    for name in ("From", "To", "Cc", "Bcc"):
        text = old.get(name, "").replace("\r\n", "")
        found[name] = [address for _, address in getaddresses([text]) if address]
        header = modern[name]
        again = [each.addr_spec for each in header.addresses] if header else []
        if again != found[name]:
            raise ValueError("The email's addresses can be read in two ways.")
    return found


def pause(answer: _Answer) -> float:
    """The seconds that Google asks to wait, a day at most. A number without
    an end is as good as none."""
    try:
        wanted = retry_after(answer)
    except OverflowError:
        wanted = math.inf
    return min(wanted, LONGEST_PAUSE) if math.isfinite(wanted) else 5.0


def no_token(answer: _Answer) -> GmailError:
    """Why Google gave no token. Only its own word says that the key is
    refused: a good one must not be replaced because of what a proxy said."""
    if answer.status in BUSY_CODES:
        return GmailError("throttled", wait=pause(answer))
    if answer.status >= 500:
        return GmailError("unreachable")
    found = answer.json()
    if refused_request_times(Exception("", found)):
        return GmailError("clock")
    code = found.get("error")
    if code in ("invalid_grant", "invalid_client"):
        return GmailError("refused_key")
    if code in ("unauthorized_client", "access_denied", "invalid_scope"):
        return GmailError("not_allowed")
    return GmailError("unclear")


def refusal(answer: _Answer) -> GmailError:
    """What an answer other than 200 to a message means. Another word of success
    (2xx), Google's own errors (5xx) and a request that it gave up on (408) leave
    open whether it took the message."""
    if answer.status < 300 or answer.status >= 500 or answer.status == 408:
        return GmailError("delivery_unknown")
    why = reasons(answer)
    if answer.status == 429 or why & TOO_MUCH:
        return GmailError("throttled", wait=pause(answer))
    if answer.status == 401:
        return GmailError("refused_key")
    if why & {"accessNotConfigured", "SERVICE_DISABLED"}:
        return GmailError("api_off")
    if why & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return GmailError("not_allowed")
    if "failedPrecondition" in why:
        return GmailError("no_mailbox")
    if answer.status in (400, 403, 413) and why:
        return GmailError("refused_message")
    return GmailError("unclear")


def reasons(answer: _Answer) -> set[str]:
    """Google's short codes for an error, in both of the places it uses."""
    error = answer.json().get("error")
    if not isinstance(error, dict):
        return set()
    parts = [error.get("errors"), error.get("details")]
    return {
        item["reason"]
        for part in parts
        if isinstance(part, list)
        for item in part
        if isinstance(item, dict) and isinstance(item.get("reason"), str)
    }
