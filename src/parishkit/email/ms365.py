"""Microsoft 365 email provider: Microsoft Graph ``sendMail``, app-only auth.

The app registration needs the **Mail.Send** application permission (ideally
limited to the sending mailbox with an Exchange application access policy).
Tokens come from the client-credentials flow, a single HTTPS request, so no
Microsoft library is needed.

Credentials are values, or a callable that returns the secret when needed,
never file paths: ParishKit Sync feeds them from its credential store. The
secret is never logged, put in an error message or shown in ``repr``.

What Graph's JSON ``sendMail`` cannot express:

* A message has one body. When HTML is given it is sent; the plain-text
  alternative is dropped (mail clients render the HTML).
* The whole request must stay under Graph's 4 MB limit; larger messages
  (big attachments) are refused before sending.

Only throttling (429) and "service unavailable" (503) answers are retried,
waiting as ``Retry-After`` asks: Graph did not take the message then. A wait
longer than ``MAX_RETRY_AFTER`` is not shortened; the send fails with code
``throttled`` and ``retry_after`` set, so the caller can try later. Other
failures are not retried, since a repeat could send the mail twice.

Every failure is an ``MS365Error`` (or ``ConfigError`` for local problems),
never a raw ``requests`` exception. Code ``delivery_unknown`` means the
connection failed after the message may have reached Graph: it may have been
sent, so do not send it again automatically. Code ``unreachable`` means
Microsoft could not be reached and nothing was sent.

Addresses may carry display names (``Parish Office <office@example.org>``):
the bare address names the mailbox and each recipient, and the name is kept
for recipients.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from parishkit.config import ConfigError
from parishkit.email.base import Email, EmailMessage, EmailProvider, build_message

LOGIN_URL = "https://login.microsoftonline.com"
GRAPH_URL = "https://graph.microsoft.com/v1.0"
SCOPE = "https://graph.microsoft.com/.default"
TIMEOUT = 30
# Graph refuses sendMail requests over 4 MB; keep a margin for headers.
MAX_REQUEST_BYTES = 3_900_000
# Renew a token this many seconds before Microsoft says it expires.
TOKEN_MARGIN = 300
ATTEMPTS = 3
MAX_RETRY_AFTER = 60

Secret = str | Callable[[], str]


class MS365Error(ConfigError):
    """Microsoft refused a token or a message.

    ``status`` is the HTTP status (``None`` before any answer) and ``code``
    Graph's or the token endpoint's error code, for callers that report or
    route failures.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str = "",
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        # Seconds Graph asked the caller to wait (code ``throttled``).
        self.retry_after = retry_after


# Plain-language explanations for the failures an administrator can fix.
GRAPH_HINTS = {
    403: "the app may not send as {sender}: grant the Mail.Send application "
    "permission and check any application access policy",
    404: "Microsoft 365 has no mailbox for {sender}",
}


class MS365Provider(EmailProvider):
    """Send mail as one Microsoft 365 mailbox through Microsoft Graph."""

    def __init__(
        self,
        tenant_id: str | None = None,
        client_id: str | None = None,
        client_secret: Secret | None = None,
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Remember the app's identity; nothing is contacted until a send.

        ``session``, ``sleep`` and ``clock`` are seams for tests.
        """
        self.tenant_id = tenant_id
        self.client_id = client_id
        self._secret = client_secret
        self._session = session
        self._sleep = sleep
        self._clock = clock
        self._token: str | None = None
        self._expires_at = 0.0

    def __repr__(self) -> str:
        """Name the tenant and client, never the secret."""
        return (
            f"MS365Provider(tenant_id={self.tenant_id!r}, client_id={self.client_id!r})"
        )

    @classmethod
    def from_config(
        cls, config: Mapping[str, object], *, base_dir: Path | None = None
    ) -> MS365Provider:
        """Build the provider from YAML configuration.

        ``tenant_id`` and ``client_id`` are used only when they are strings.
        ``client_secret_file`` (relative to ``base_dir``) is read when a
        token is first needed, not here.
        """
        tenant_id = config.get("tenant_id")
        client_id = config.get("client_id")
        secret_file = config.get("client_secret_file")
        secret: Secret | None = None
        if isinstance(secret_file, str):
            path = Path(secret_file).expanduser()
            if base_dir is not None and not path.is_absolute():
                path = base_dir / path

            def secret() -> str:
                return path.read_text(encoding="utf-8").strip()

        return cls(
            tenant_id=tenant_id if isinstance(tenant_id, str) else None,
            client_id=client_id if isinstance(client_id, str) else None,
            client_secret=secret,
        )

    def send(self, message: Email, *, dry_run: bool = False) -> EmailMessage:
        """Send ``message`` with Graph, or in dry-run mode only build it.

        Returns the stdlib message ``build_message`` builds (the same checks
        as every provider). Dry-run contacts nothing and needs no
        credentials. Raises ``MS365Error`` when Microsoft refuses the token
        or the message, and ``ConfigError`` for local problems.
        """
        built = build_message(message)
        if dry_run:
            return built
        payload = json.dumps(graph_payload(message)).encode()
        if len(payload) > MAX_REQUEST_BYTES:
            raise ConfigError(
                "Message is too large for Microsoft 365 (about 4 MB in all, "
                "attachments included)"
            )
        sender = bare(message.sender)
        url = f"{GRAPH_URL}/users/{quote(sender, safe='@')}/sendMail"
        refreshed = False
        for attempt in range(ATTEMPTS):
            response = self._post(
                url,
                sending=True,
                data=payload,
                headers={
                    "Authorization": f"Bearer {self._access_token()}",
                    "Content-Type": "application/json",
                },
            )
            if response.status_code == 202:
                return built
            if response.status_code == 401 and not refreshed:
                # The token was revoked or expired early: renew it once.
                self._token, refreshed = None, True
                continue
            if response.status_code in {429, 503}:
                wait = retry_after(response)
                if wait <= MAX_RETRY_AFTER and attempt < ATTEMPTS - 1:
                    self._sleep(wait)
                    continue
                # Never retry early, and never block longer: Graph did not
                # take the message, so hand the wait to the caller.
                raise MS365Error(
                    f"Microsoft 365 asked to wait {round(wait)} seconds "
                    "before sending more mail; the message was not sent",
                    status=response.status_code,
                    code="throttled",
                    retry_after=wait,
                )
            raise graph_error(response, sender)
        raise graph_error(response, sender)

    def _access_token(self) -> str:
        """Return a valid app-only token, requesting a new one when due."""
        if self._token and self._clock() < self._expires_at:
            return self._token
        if not (self.tenant_id and self.client_id and self._secret):
            raise ConfigError(
                "Microsoft 365 email needs a tenant ID, a client ID and a client secret"
            )
        try:
            secret = self._secret() if callable(self._secret) else self._secret
        except OSError:
            # Name no path or OS detail: it is the secret's location.
            raise ConfigError(
                "The Microsoft 365 client secret could not be read"
            ) from None
        response = self._post(
            f"{LOGIN_URL}/{quote(self.tenant_id, safe='')}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": secret,
                "scope": SCOPE,
            },
        )
        body = _json(response)
        if response.status_code != 200 or not body.get("access_token"):
            code = str(body.get("error") or "")
            # The first line says what is wrong; the rest is trace IDs.
            lines = str(body.get("error_description") or "").splitlines()
            description = lines[0].strip() if lines else ""
            if secret:
                # Never repeat the secret, even if Microsoft echoes it.
                description = description.replace(secret, "[redacted]")
                code = code.replace(secret, "[redacted]")
            reason = code or response.status_code
            raise MS365Error(
                f"Microsoft 365 refused the app's credentials ({reason})"
                + (f": {description}" if description else ""),
                status=response.status_code,
                code=code,
            )
        self._token = body["access_token"]
        lifetime = float(body.get("expires_in") or 3600)
        self._expires_at = self._clock() + max(lifetime - TOKEN_MARGIN, 0)
        return self._token

    def _post(
        self, url: str, *, sending: bool = False, **kwargs: Any
    ) -> requests.Response:
        """POST with a timeout, turning network failures into ``MS365Error``.

        A request that never connected sent nothing, so it is tried again.
        Any other failure while ``sending`` mail may have reached Graph, so
        it is reported as ``delivery_unknown`` and never repeated.
        """
        session = self._session or requests
        for attempt in range(ATTEMPTS):
            try:
                return session.post(url, timeout=TIMEOUT, **kwargs)
            except requests.exceptions.ConnectTimeout:
                if attempt < ATTEMPTS - 1:
                    self._sleep(2**attempt)
                    continue
                failure = "unreachable"
            except requests.exceptions.RequestException:
                failure = "delivery_unknown" if sending else "unreachable"
            if failure == "unreachable":
                raise MS365Error("Microsoft 365 could not be reached", code=failure)
            raise MS365Error(
                "The connection to Microsoft 365 failed while sending; the "
                "message may have been sent, so it was not sent again",
                code=failure,
            )
        raise AssertionError("unreachable")  # pragma: no cover


def graph_payload(message: Email) -> dict[str, Any]:
    """Return Graph's ``sendMail`` body for ``message``."""

    def recipients(addresses: Iterable[str]) -> list[dict]:
        """Graph recipients: the bare address, plus any display name."""
        found = []
        for value in addresses:
            name, address = parseaddr(value)
            entry = {"address": address or value}
            if name:
                entry["name"] = name
            found.append({"emailAddress": entry})
        return found

    body = (
        {"contentType": "HTML", "content": message.html}
        if message.html
        else {"contentType": "Text", "content": message.text or ""}
    )
    graph: dict[str, Any] = {
        "subject": message.subject,
        "body": body,
        "toRecipients": recipients(message.to),
    }
    if message.cc:
        graph["ccRecipients"] = recipients(message.cc)
    if message.bcc:
        graph["bccRecipients"] = recipients(message.bcc)
    attachments = [
        {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": attachment.filename or attachment.path.name,
            "contentType": attachment.mime_type,
            "contentBytes": base64.b64encode(attachment.path.read_bytes()).decode(),
        }
        for attachment in message.attachments
    ] + [
        {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": image.content_id,
            "contentType": image.mime_type,
            "contentBytes": base64.b64encode(image.data).decode(),
            "contentId": image.content_id,
            "isInline": True,
        }
        for image in message.inline_images
    ]
    if attachments:
        graph["attachments"] = attachments
    return {"message": graph, "saveToSentItems": True}


def bare(address: str) -> str:
    """The address alone, without any display name."""
    return parseaddr(address)[1] or address


def retry_after(response: requests.Response) -> float:
    """Seconds Graph asks to wait, from ``Retry-After``.

    The header is a number of seconds or an HTTP date; 5 seconds when it is
    absent or unreadable.
    """
    value = str(response.headers.get("Retry-After", "")).strip()
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return 5.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


def graph_error(response: requests.Response, sender: str) -> MS365Error:
    """Explain a refused ``sendMail`` in plain language, with Graph's code.

    A server error other than 503 (for example a 504 gateway timeout) may
    come after Graph accepted the message, so it is ``delivery_unknown``:
    the message may have been sent and must not be resent automatically.
    """
    error = _json(response).get("error") or {}
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    detail = str(error.get("message") or "") if isinstance(error, dict) else ""
    if response.status_code >= 500:
        return MS365Error(
            f"Microsoft 365 failed while sending (HTTP {response.status_code}"
            + (f", {code}" if code else "")
            + "); the message may have been sent, so it was not sent again",
            status=response.status_code,
            code="delivery_unknown",
        )
    hint = GRAPH_HINTS.get(response.status_code, "").format(sender=sender)
    text = f"Microsoft 365 did not send the message (HTTP {response.status_code}"
    text += f", {code})" if code else ")"
    text += f": {hint or detail}" if hint or detail else ""
    return MS365Error(text, status=response.status_code, code=code)


def _json(response: requests.Response) -> dict:
    """The response's JSON object, or ``{}`` when it has none."""
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
