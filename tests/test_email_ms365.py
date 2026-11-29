"""Microsoft 365 email through Microsoft Graph, against a fake HTTP session.

Normal CI never needs Microsoft credentials: every request goes to
``FakeSession``, which answers like the token endpoint and Graph do.
"""

import base64
import json

import pytest
import requests

from parishkit.config import ConfigError
from parishkit.email.base import Attachment, Email, InlineImage
from parishkit.email.ms365 import (
    GRAPH_URL,
    LOGIN_URL,
    MAX_REQUEST_BYTES,
    MS365Error,
    MS365Provider,
)

TENANT = "11111111-2222-3333-4444-555555555555"
SECRET = "very-secret-value"
SENDER = "office@parish.example"
TOKEN_URL = f"{LOGIN_URL}/{TENANT}/oauth2/v2.0/token"
SEND_URL = f"{GRAPH_URL}/users/{SENDER}/sendMail"


class Response:
    """A minimal ``requests.Response`` stand-in."""

    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


def token(value="tok-1", expires_in=3600):
    """A token endpoint success."""
    return Response(200, {"access_token": value, "expires_in": expires_in})


class FakeSession:
    """Answers POSTs from a queue per URL and records every request."""

    def __init__(self, **queues):
        self.queues = {TOKEN_URL: [], SEND_URL: []}
        self.queues.update(queues)
        self.requests = []

    def post(self, url, *, timeout, data=None, headers=None):
        self.requests.append({"url": url, "data": data, "headers": headers or {}})
        assert timeout > 0
        queue = self.queues[url]
        answer = queue.pop(0) if queue else None
        if isinstance(answer, Exception):
            raise answer
        assert answer is not None, f"unexpected POST to {url}"
        return answer

    def sent(self):
        """The decoded sendMail bodies."""
        return [json.loads(r["data"]) for r in self.requests if r["url"] == SEND_URL]


class Clock:
    """A controllable monotonic clock."""

    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def provider(session, clock=None, secret=SECRET, **kwargs):
    """An MS365 provider wired to the fake session (no real sleeping)."""
    return MS365Provider(
        tenant_id=TENANT,
        client_id="client-1",
        client_secret=secret,
        session=session,
        sleep=lambda seconds: kwargs.setdefault("slept", []).append(seconds),
        clock=clock or Clock(),
    )


def email(**fields):
    """A simple message from the sender."""
    return Email(
        **{
            "subject": "Hello",
            "sender": SENDER,
            "to": ["a@example.org"],
            "text": "Plain body",
            **fields,
        }
    )


def test_dry_run_contacts_nothing_and_needs_no_credentials():
    """Dry-run builds the message only."""
    session = FakeSession()
    built = MS365Provider(session=session).send(email(), dry_run=True)
    assert built["Subject"] == "Hello"
    assert session.requests == []


def test_send_gets_an_app_token_then_sends(clock):
    """Client credentials for Graph's default scope, then sendMail as the sender."""
    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [Response(202)]})
    provider(session, clock).send(email(cc=["c@example.org"], bcc=["b@example.org"]))
    token_request, send_request = session.requests
    assert token_request["data"] == {
        "grant_type": "client_credentials",
        "client_id": "client-1",
        "client_secret": SECRET,
        "scope": "https://graph.microsoft.com/.default",
    }
    assert send_request["headers"]["Authorization"] == "Bearer tok-1"
    assert send_request["headers"]["Content-Type"] == "application/json"
    (body,) = session.sent()
    assert body["saveToSentItems"] is True
    message = body["message"]
    assert message["subject"] == "Hello"
    assert message["body"] == {"contentType": "Text", "content": "Plain body"}
    assert message["toRecipients"] == [{"emailAddress": {"address": "a@example.org"}}]
    assert message["ccRecipients"] == [{"emailAddress": {"address": "c@example.org"}}]
    assert message["bccRecipients"] == [{"emailAddress": {"address": "b@example.org"}}]
    assert "attachments" not in message


def test_secret_can_be_a_callable_read_when_needed():
    """A callable secret is called only when a token is requested."""
    calls = []

    def secret():
        calls.append(1)
        return SECRET

    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [Response(202)]})
    sender = provider(session, secret=secret)
    assert calls == []
    sender.send(email())
    assert calls == [1]
    assert session.requests[0]["data"]["client_secret"] == SECRET


def test_html_body_wins_over_text():
    """Graph has one body; HTML is sent when given."""
    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [Response(202)]})
    provider(session).send(email(html="<p>Hi</p>"))
    assert session.sent()[0]["message"]["body"] == {
        "contentType": "HTML",
        "content": "<p>Hi</p>",
    }


def test_attachments_and_inline_images(tmp_path):
    """Files and inline images become fileAttachments, inline ones by content ID."""
    report = tmp_path / "report.csv"
    report.write_bytes(b"a,b\n1,2\n")
    image = InlineImage(data=b"\x89PNG-bytes", content_id="logo", mime_type="image/png")
    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [Response(202)]})
    provider(session).send(
        email(
            html='<img src="cid:logo">',
            attachments=[
                Attachment(path=report, mime_type="text/csv", filename="r.csv")
            ],
            inline_images=[image],
        )
    )
    file_part, inline_part = session.sent()[0]["message"]["attachments"]
    assert file_part == {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "name": "r.csv",
        "contentType": "text/csv",
        "contentBytes": base64.b64encode(b"a,b\n1,2\n").decode(),
    }
    assert inline_part["isInline"] is True
    assert inline_part["contentId"] == "logo"
    assert base64.b64decode(inline_part["contentBytes"]) == b"\x89PNG-bytes"


def test_token_is_reused_until_near_expiry(clock):
    """One token serves several sends; a new one is fetched near expiry."""
    session = FakeSession(
        **{
            TOKEN_URL: [token("tok-1", 3600), token("tok-2", 3600)],
            SEND_URL: [Response(202)] * 3,
        }
    )
    sender = provider(session, clock)
    sender.send(email())
    clock.now += 3000
    sender.send(email())
    clock.now += 400  # within five minutes of expiry
    sender.send(email())
    auths = [
        r["headers"]["Authorization"] for r in session.requests if r["url"] == SEND_URL
    ]
    assert auths == ["Bearer tok-1", "Bearer tok-1", "Bearer tok-2"]


def test_rejected_token_is_renewed_once():
    """A 401 from Graph renews the token and retries once."""
    session = FakeSession(
        **{
            TOKEN_URL: [token("old"), token("new")],
            SEND_URL: [Response(401), Response(202)],
        }
    )
    provider(session).send(email())
    assert [
        r["headers"]["Authorization"] for r in session.requests if r["url"] == SEND_URL
    ] == ["Bearer old", "Bearer new"]


def test_second_401_is_an_error():
    """A token Graph keeps refusing is reported, not retried forever."""
    session = FakeSession(
        **{
            TOKEN_URL: [token(), token()],
            SEND_URL: [Response(401), Response(401)],
        }
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert caught.value.status == 401


def test_throttling_waits_for_retry_after():
    """429 and 503 wait as Graph asks (capped), then retry."""
    slept = []
    session = FakeSession(
        **{
            TOKEN_URL: [token()],
            SEND_URL: [
                Response(429, headers={"Retry-After": "7"}),
                Response(503, headers={"Retry-After": "60"}),
                Response(202),
            ],
        }
    )
    sender = MS365Provider(
        tenant_id=TENANT,
        client_id="c",
        client_secret=SECRET,
        session=session,
        sleep=slept.append,
    )
    sender.send(email())
    assert slept == [7.0, 60.0]


def test_a_long_retry_after_is_handed_to_the_caller():
    """A wait over the cap is not shortened: the caller is told to wait."""
    slept = []
    session = FakeSession(
        **{
            TOKEN_URL: [token()],
            SEND_URL: [Response(429, headers={"Retry-After": "999"})],
        }
    )
    sender = MS365Provider(
        tenant_id=TENANT,
        client_id="c",
        client_secret=SECRET,
        session=session,
        sleep=slept.append,
    )
    with pytest.raises(MS365Error) as caught:
        sender.send(email())
    assert (caught.value.code, caught.value.retry_after) == ("throttled", 999.0)
    assert slept == [] and len(session.sent()) == 1


def test_display_names_are_separated_from_addresses():
    """The mailbox URL and recipients use bare addresses; names are kept."""
    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [Response(202)]})
    provider(session).send(
        email(sender=f"Parish Office <{SENDER}>", to=["Ann Example <a@example.org>"])
    )
    assert session.requests[1]["url"] == SEND_URL
    assert session.sent()[0]["message"]["toRecipients"] == [
        {"emailAddress": {"address": "a@example.org", "name": "Ann Example"}}
    ]


@pytest.mark.parametrize(
    "failure, code",
    [
        (requests.exceptions.ReadTimeout(), "delivery_unknown"),
        (requests.exceptions.ConnectionError(), "delivery_unknown"),
        (requests.exceptions.ConnectTimeout(), "unreachable"),
    ],
)
def test_network_failures_while_sending_are_ms365_errors(failure, code):
    """A send that may have reached Graph is never repeated, and says so."""
    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [failure] * 3})
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert caught.value.code == code
    assert len(session.sent()) == (3 if code == "unreachable" else 1)


def test_an_unreachable_token_endpoint_is_an_ms365_error():
    """A failed token request sent no mail, so it is merely unreachable."""
    session = FakeSession(**{TOKEN_URL: [requests.exceptions.ConnectionError()]})
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert caught.value.code == "unreachable"


def test_an_unreadable_secret_file_is_a_config_error(tmp_path):
    """The secret file's path and OS error text are not shown."""
    built = MS365Provider.from_config(
        {"tenant_id": TENANT, "client_id": "c", "client_secret_file": "missing.txt"},
        base_dir=tmp_path,
    )
    built._session = FakeSession()
    with pytest.raises(ConfigError, match="could not be read") as caught:
        built.send(email())
    assert "missing.txt" not in str(caught.value)


def test_throttling_gives_up_after_three_tries():
    """Persistent throttling is reported with Graph's status."""
    session = FakeSession(
        **{TOKEN_URL: [token()], SEND_URL: [Response(429, headers={})] * 3}
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert caught.value.status == 429
    assert (caught.value.code, caught.value.retry_after) == ("throttled", 5.0)


def test_an_http_date_retry_after_is_honoured():
    """Retry-After may be an HTTP date; a far one is handed to the caller."""
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime

    later = format_datetime(datetime.now(UTC) + timedelta(minutes=10), usegmt=True)
    session = FakeSession(
        **{
            TOKEN_URL: [token()],
            SEND_URL: [Response(429, headers={"Retry-After": later})],
        }
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert caught.value.code == "throttled"
    assert 500 < caught.value.retry_after <= 600


@pytest.mark.parametrize("status", [400, 413])
def test_other_failures_are_not_retried(status):
    """A failure that may have sent the mail is never repeated."""
    session = FakeSession(
        **{
            TOKEN_URL: [token()],
            SEND_URL: [
                Response(
                    status,
                    {"error": {"code": "ErrorInvalidRecipients", "message": "Bad to"}},
                )
            ],
        }
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert len(session.sent()) == 1
    assert caught.value.code == "ErrorInvalidRecipients"
    assert f"HTTP {status}, ErrorInvalidRecipients): Bad to" in str(caught.value)


@pytest.mark.parametrize("status", [500, 502, 504])
def test_ambiguous_server_failures_may_have_sent(status):
    """A server error may follow acceptance: delivery unknown, no resend."""
    session = FakeSession(
        **{
            TOKEN_URL: [token()],
            SEND_URL: [Response(status, {"error": {"code": "UnknownError"}})],
        }
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert len(session.sent()) == 1
    assert (caught.value.code, caught.value.status) == ("delivery_unknown", status)
    assert "may have been sent" in str(caught.value)


@pytest.mark.parametrize(
    "status, phrase",
    [(403, "Mail.Send application permission"), (404, "no mailbox for")],
)
def test_fixable_failures_are_explained(status, phrase):
    """Permission and mailbox problems say what to fix."""
    session = FakeSession(
        **{
            TOKEN_URL: [token()],
            SEND_URL: [Response(status, {"error": {"code": "ErrorAccessDenied"}})],
        }
    )
    with pytest.raises(MS365Error, match=phrase):
        provider(session).send(email())


def test_token_refusal_is_explained_without_the_secret():
    """A bad secret names Microsoft's error code, never the secret."""
    session = FakeSession(
        **{
            TOKEN_URL: [
                Response(
                    401,
                    {
                        "error": "invalid_client",
                        "error_description": "AADSTS7000215: Invalid client "
                        "secret provided.\r\nTrace ID: x",
                    },
                )
            ]
        }
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    text = str(caught.value)
    assert caught.value.code == "invalid_client"
    assert "invalid_client" in text and "AADSTS7000215" in text
    assert SECRET not in text and "Trace ID" not in text


def test_an_echoed_secret_is_redacted():
    """Even if Microsoft repeats the secret, the error does not."""
    session = FakeSession(
        **{
            TOKEN_URL: [
                Response(
                    401,
                    {
                        "error": "invalid_client",
                        "error_description": f"Bad secret {SECRET} given",
                    },
                )
            ]
        }
    )
    with pytest.raises(MS365Error) as caught:
        provider(session).send(email())
    assert SECRET not in str(caught.value)
    assert "[redacted]" in str(caught.value)


def test_missing_credentials_are_a_config_error():
    """Sending without a secret fails before any request."""
    session = FakeSession()
    with pytest.raises(ConfigError, match="client secret"):
        MS365Provider(tenant_id=TENANT, client_id="c", session=session).send(email())
    assert session.requests == []


def test_oversized_message_is_refused_before_sending(tmp_path):
    """Graph's 4 MB request limit is checked locally."""
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * (MAX_REQUEST_BYTES * 3 // 4 + 1000))
    session = FakeSession()
    with pytest.raises(ConfigError, match="too large"):
        provider(session).send(email(attachments=[Attachment(path=big)]))
    assert session.requests == []


def test_connect_timeout_is_retried_but_read_timeout_is_not():
    """Only a request that never connected is tried again."""
    session = FakeSession(
        **{
            TOKEN_URL: [requests.exceptions.ConnectTimeout(), token()],
            SEND_URL: [requests.exceptions.ReadTimeout()],
        }
    )
    with pytest.raises(MS365Error, match="may have been sent"):
        provider(session).send(email())
    assert len(session.sent()) == 1


def test_repr_never_shows_the_secret():
    """The provider can be logged safely."""
    assert SECRET not in repr(provider(FakeSession()))


def test_from_config_reads_the_secret_file_when_needed(tmp_path):
    """The YAML form reads client_secret_file lazily, relative to base_dir."""
    (tmp_path / "secret.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    built = MS365Provider.from_config(
        {"tenant_id": TENANT, "client_id": "c", "client_secret_file": "secret.txt"},
        base_dir=tmp_path,
    )
    session = FakeSession(**{TOKEN_URL: [token()], SEND_URL: [Response(202)]})
    built._session = session
    built.send(email())
    assert session.requests[0]["data"]["client_secret"] == SECRET
