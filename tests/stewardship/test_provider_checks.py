"""Provider checks use synthetic HTTP/SMTP and disposable private-pipe helpers."""

import base64
import io
import json
import subprocess
import sys
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from google.oauth2 import _client as google_client

from parishkit.config import ConfigError
from parishkit.parishsoft import DEFAULT_API_BASE_URL
from parishkit.parishsoft_http_worker import LOCAL_SOURCE_BASE_URL
from parishkit.stewardship import provider_check_worker as worker
from parishkit.stewardship import provider_checks as parent
from parishkit.stewardship.accounts.credential_errors import (
    CredentialOrganizationMismatch,
    CredentialValidationUnavailable,
)
from parishkit.stewardship.deployment import DeploymentProfile

from .google_refusals import CLOCK_REFUSED, KEY_REFUSED

EHLO_NAME = "stewardship.example.org"
WORKSPACE = {
    "delegated_email": "mail@example.org",
    "sender": "mail@example.org",
    "reply_to": "staff@example.org",
    "recipient": "test@example.org",
}


def payload(target="slack", **overrides):
    """The candidate is deliberately fake; normal CI never contacts a provider."""
    settings = {
        "slack": {"channel_id": "C123"},
        "parishsoft": {"organization_id": 123},
        "google_workspace": WORKSPACE,
    }[target]
    # The profile's default ParishSoft base URL unless the case names one.
    local = overrides.get("profile") == "local"
    return json.dumps(
        dict(
            target=target,
            settings=settings,
            candidate=base64.b64encode(b"synthetic-private").decode(),
            profile="production",
            base_url=LOCAL_SOURCE_BASE_URL if local else DEFAULT_API_BASE_URL,
            # The parent's recorded name for the SMTP relay's EHLO (#2541).
            ehlo_name=EHLO_NAME,
        )
        | overrides
    ).encode()


class Response:
    """Track a finite fake streamed response, including closure on error."""

    def __init__(self, status=200, body=b'{"ok":true}'):
        self.status_code, self.body = status, body
        self.headers = {"content-type": "application/json"}
        self.closed = self.read = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def iter_content(self, chunk_size):
        """Keep the real byte-bound code, replacing only external network IO."""
        self.read = True
        yield self.body


def http(monkeypatch, response):
    """Patch the parent Requests implementation, preserving the restricted session."""
    calls = []

    def request(session, method, url, **kwargs):
        """Capture fixed transport options without actually opening a socket."""
        assert session.trust_env is False
        calls.append((method, url, kwargs, dict(session.headers)))
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    return calls


def test_slack_auth_check_has_no_delivery_or_channel_read(monkeypatch):
    """Authentication needs no extra channel-read scope and cannot post a message."""
    response = Response()
    calls = http(monkeypatch, response)
    assert worker.check_request(payload()) == "valid"
    assert len(calls) == 1
    method, url, options, _ = calls[0]
    assert (method, url) == ("POST", "https://slack.com/api/auth.test")
    assert options == {
        "headers": {"Authorization": "Bearer synthetic-private"},
        "data": {},
        "timeout": 10,
        "stream": True,
        "allow_redirects": False,
    }
    assert response.closed


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"ok":false,"error":"invalid_auth"}', "invalid"),
        (b'{"ok":false,"error":"ratelimited"}', "unavailable"),
        (b'{"ok":false,"error":"internal_error"}', "unavailable"),
        (b'{"ok":false,"error":"service_unavailable"}', "unavailable"),
        (b'{"ok":"true"}', "unavailable"),
        (b"[]", "unavailable"),
        (b'{"ok":false,"ok":true}', "unavailable"),
        (b"private-invalid-json", "unavailable"),
    ],
)
def test_slack_classification_is_closed(monkeypatch, body, expected):
    """Provider bodies never become diagnostics or a truthy success shortcut."""
    http(monkeypatch, Response(body=body))
    assert worker.check_request(payload()) == expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (301, "unavailable"),
        (307, "unavailable"),
        (401, "invalid"),
        (429, "unavailable"),
        (500, "unavailable"),
        (503, "unavailable"),
    ],
)
def test_http_failures_are_bounded_and_classified(monkeypatch, status, expected):
    """A redirect is never followed; an outage does not reject the credential."""
    response = Response(status=status)
    http(monkeypatch, response)
    assert worker.check_request(payload()) == expected
    assert response.closed
    if status >= 429 or status < 400:
        assert not response.read


def test_response_size_bound_and_no_arbitrary_origins(monkeypatch):
    """A huge successful response fails before JSON parsing or credential success."""
    response = Response(body=b"x" * (worker.MAX_RESPONSE + 1))
    calls = http(monkeypatch, response)
    assert worker.check_request(payload()) == "unavailable" and response.closed
    with worker.CheckSession(DeploymentProfile.PRODUCTION) as session:
        for method, url, options in [
            ("GET", "https://slack.com/api/auth.test", {}),
            ("POST", "https://evil.example", {}),
            ("POST", "https://slack.com/api/chat.postMessage", {}),
            ("POST", "https://slack.com/api/auth.test", {"proxies": {}}),
            ("POST", LOCAL_SOURCE_BASE_URL + "/organizations/search", {}),
        ]:
            with pytest.raises(ValueError):
                session.request(method, url, **options)
    assert len(calls) == 1
    with pytest.raises(ValueError):
        worker.CheckSession("production")


def test_organization_search_may_list_many_organizations(monkeypatch, tmp_path):
    """A key reaching many organizations is not refused as oversized (#1554).

    The organization search alone has the larger bound; past it, the check
    is still unavailable, never a verdict on the key.
    """
    monkeypatch.chdir(tmp_path)
    rows = [{"organizationID": 123}] + [
        {"organizationID": n, "organizationReportName": "N" * 40}
        for n in range(1000, 1900)
    ]
    body = json.dumps(rows).encode()
    assert worker.MAX_RESPONSE < len(body) <= worker.MAX_ORGANIZATION_RESPONSE
    http(monkeypatch, Response(body=body))
    assert worker.check_request(payload("parishsoft")) == "valid"
    http(monkeypatch, Response(body=b" " * (worker.MAX_ORGANIZATION_RESPONSE + 1)))
    assert worker.check_request(payload("parishsoft")) == "unavailable"


@pytest.mark.parametrize("profile", list(DeploymentProfile))
def test_local_fake_endpoint_is_admitted_only_for_a_local_request(
    monkeypatch, tmp_path, profile
):
    """The helper's allowlist and ParishSoft base URL follow the request's profile."""
    monkeypatch.chdir(tmp_path)
    calls = http(monkeypatch, Response(body=b'[{"organizationID":123}]'))
    assert worker.check_request(payload("parishsoft", profile=profile.value)) == "valid"
    base = (
        LOCAL_SOURCE_BASE_URL
        if profile is DeploymentProfile.LOCAL
        else DEFAULT_API_BASE_URL
    )
    assert calls[0][1] == base + "/organizations/search"
    # Exactly one ParishSoft endpoint per profile: the fake's for LOCAL, the
    # real API's for every other, never both.
    local = ("POST", LOCAL_SOURCE_BASE_URL + "/organizations/search")
    real = ("POST", DEFAULT_API_BASE_URL + "/organizations/search")
    assert (local in worker.endpoints(profile)) is (profile is DeploymentProfile.LOCAL)
    assert (real in worker.endpoints(profile)) is (
        profile is not DeploymentProfile.LOCAL
    )
    with worker.CheckSession(profile) as session, pytest.raises(ValueError):
        session.request(*(real if profile is DeploymentProfile.LOCAL else local))
    assert len(calls) == 1


def test_local_request_that_chose_the_real_api_reaches_only_it(monkeypatch, tmp_path):
    """A LOCAL deployment that chose the real API (#1399) checks against it alone."""
    monkeypatch.chdir(tmp_path)
    calls = http(monkeypatch, Response(body=b'[{"organizationID":123}]'))
    request = payload("parishsoft", profile="local", base_url=DEFAULT_API_BASE_URL)
    assert worker.check_request(request) == "valid"
    assert calls[0][1] == DEFAULT_API_BASE_URL + "/organizations/search"
    local = ("POST", LOCAL_SOURCE_BASE_URL + "/organizations/search")
    real = ("POST", DEFAULT_API_BASE_URL + "/organizations/search")
    chosen = worker.endpoints(DeploymentProfile.LOCAL, DEFAULT_API_BASE_URL)
    assert real in chosen and local not in chosen
    with (
        worker.CheckSession(DeploymentProfile.LOCAL, DEFAULT_API_BASE_URL) as session,
        pytest.raises(ValueError),
    ):
        session.request(*local)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"profile": None},
        {"profile": "LOCAL"},
        {"profile": "private"},
        {"base_url": None},
        {"base_url": "https://other.example/api/v2"},
        {"profile": "production", "base_url": LOCAL_SOURCE_BASE_URL},
    ],
)
def test_request_without_a_valid_profile_is_invalid(monkeypatch, overrides):
    """A helper request must say which profile and base URL it was made under."""
    network = Mock(side_effect=AssertionError("network must not run"))
    monkeypatch.setattr(worker, "CheckSession", network)
    assert worker.check_request(payload(**overrides)) == "invalid"
    for field in ("profile", "base_url"):
        raw = json.loads(payload())
        del raw[field]
        assert worker.check_request(json.dumps(raw).encode()) == "invalid"
    network.assert_not_called()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'[{"organizationID":123}]', "valid"),
        # A key that sees another organization is its own permanent outcome,
        # never a temporary outage (#1492).
        (b'[{"organizationID":124}]', "mismatch"),
        # A key may reach other organizations too (#1554): it is valid
        # when it reaches the configured one, and a mismatch when it does not.
        (b'[{"organizationID":124},{"organizationID":123}]', "valid"),
        (b'[{"organizationID":124},{"organizationID":125}]', "mismatch"),
        (b'[{"organizationID":123},{"organizationID":123}]', "unavailable"),
        (b'[{"organizationID":"123"}]', "unavailable"),
        (b"[]", "unavailable"),
    ],
)
def test_shared_parishsoft_client_checks_exact_uncached_tenant(
    monkeypatch, body, expected, tmp_path
):
    """No full source load, writes, cache directory or unscoped second request."""
    monkeypatch.chdir(tmp_path)
    calls = http(monkeypatch, Response(body=body))
    assert worker.check_request(payload("parishsoft")) == expected
    assert len(calls) == 1
    assert calls[0][1] == DEFAULT_API_BASE_URL + "/organizations/search"
    assert calls[0][3]["x-api-key"] == "synthetic-private"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("greeting", "auth", "expected"),
    [
        (250, 235, "valid"),
        (250, 535, "invalid"),
        (250, 454, "unavailable"),
        (250, (334, 535), "invalid"),
        (250, (334, 454), "unavailable"),
        (250, (334, 334), "unavailable"),
        (500, 235, "unavailable"),
    ],
)
def test_workspace_token_and_smtp_authentication_never_send(
    monkeypatch, greeting, auth, expected
):
    """Reuse shared credential construction/XOAUTH2 with a fixed Google endpoint."""
    calls = http(monkeypatch, Response(body=b'{"access_token":"synthetic-token"}'))
    refreshes = []

    def refresh(request):
        """Exercise the Google transport interface without using a signing key."""
        response = request(
            worker.GOOGLE_TOKEN_URI, method="POST", body=b"signed-jwt", headers={}
        )
        refreshes.append(response.status)
        with pytest.raises(ValueError):
            request("https://evil.example", method="POST")

    credentials = SimpleNamespace(token="synthetic-token", refresh=refresh)
    factory = Mock(return_value=credentials)
    monkeypatch.setattr(worker, "workspace_candidate", factory)
    smtp = Mock()
    smtp.__enter__ = Mock(return_value=smtp)
    smtp.__exit__ = Mock(return_value=None)
    smtp.ehlo.return_value = greeting, b"private-response"
    smtp.docmd.side_effect = [
        (code, b"private-response")
        for code in (auth if isinstance(auth, tuple) else (auth,))
    ]
    smtp_factory = Mock(return_value=smtp)
    monkeypatch.setattr(worker.smtplib, "SMTP_SSL", smtp_factory)
    assert worker.check_request(payload("google_workspace")) == expected
    factory.assert_called_once_with(
        b"synthetic-private", delegated_email="mail@example.org"
    )
    assert refreshes == [200] and len(calls) == 1
    assert smtp_factory.call_args.args == ("smtp-relay.gmail.com", 465)
    assert smtp_factory.call_args.kwargs["timeout"] == 10
    assert smtp_factory.call_args.kwargs["local_hostname"] == EHLO_NAME
    smtp.send_message.assert_not_called()
    smtp.sendmail.assert_not_called()
    if isinstance(auth, tuple):
        assert smtp.docmd.call_count == 2
        assert smtp.docmd.call_args.args == ("",)


@pytest.mark.parametrize(
    "status,code,expected",
    [
        (400, "invalid_grant", "invalid"),
        (401, "invalid_grant", "invalid"),
        (400, "unauthorized_client", "invalid"),
        (400, "invalid_client", "invalid"),
        (400, "unknown", "unavailable"),
        (429, "invalid_grant", "unavailable"),
        (503, "invalid_grant", "unavailable"),
    ],
)
def test_workspace_token_rejection_is_not_a_temporary_outage(
    monkeypatch, status, code, expected
):
    """Actual Google refresh parsing recognizes only closed definitive refusals."""
    http(monkeypatch, Response(status, json.dumps({"error": code}).encode()))

    def refresh(request):
        """Exercise the installed Google refresh client without real signing keys."""
        google_client.jwt_grant(request, worker.GOOGLE_TOKEN_URI, b"synthetic-jwt")

    monkeypatch.setattr(
        worker,
        "workspace_candidate",
        Mock(return_value=SimpleNamespace(refresh=refresh)),
    )
    smtp = Mock(side_effect=AssertionError("Token rejection must not reach SMTP"))
    monkeypatch.setattr(worker.smtplib, "SMTP_SSL", smtp)
    assert worker.check_request(payload("google_workspace")) == expected
    smtp.assert_not_called()


@pytest.mark.parametrize(
    "description,expected",
    [(CLOCK_REFUSED, "unavailable"), (KEY_REFUSED, "invalid")],
)
def test_a_wrong_clock_is_no_verdict_on_the_key(monkeypatch, description, expected):
    """#4066: Google gives both the same code; only a refusal that names the
    request's times leaves the key's validity open."""
    answer = {"error": "invalid_grant", "error_description": description}
    http(monkeypatch, Response(400, json.dumps(answer).encode()))
    credentials = SimpleNamespace(
        refresh=lambda request: google_client.jwt_grant(
            request, worker.GOOGLE_TOKEN_URI, b"synthetic-jwt"
        )
    )
    monkeypatch.setattr(worker, "workspace_candidate", lambda *a, **k: credentials)
    assert worker.check_request(payload("google_workspace")) == expected


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b"private-invalid-json",
        b'{"target":"slack","target":"parishsoft"}',
        payload(candidate="not-base64!"),
        payload(candidate=""),
        payload(settings={}),
        payload(extra="private"),
        b"x" * (worker.MAX_INPUT + 1),
    ],
)
def test_invalid_ipc_never_starts_provider_io(monkeypatch, raw):
    """Malformed or oversized input becomes a fixed outcome, with no echo."""
    network = Mock(side_effect=AssertionError("network must not run"))
    monkeypatch.setattr(worker, "CheckSession", network)
    assert worker.check_request(raw) == "invalid"
    network.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError("private"),
        requests.Timeout("private"),
        OSError("private"),
    ],
)
def test_transport_exceptions_have_safe_retry_outcome(monkeypatch, error):
    """Transient failures retain the sealed request for an ordinary bounded retry."""
    monkeypatch.setattr(requests.Session, "request", Mock(side_effect=error))
    assert worker.check_request(payload()) == "unavailable"


def test_unknown_adapter_defect_does_not_reject_the_private_candidate(
    monkeypatch, capsys
):
    """Local failures neither echo private context nor claim provider refusal."""
    monkeypatch.setattr(worker, "_slack", Mock(side_effect=RuntimeError("private-key")))
    assert worker.check_request(payload()) == "unavailable"
    assert capsys.readouterr() == ("", "")


def test_worker_main_returns_only_closed_outcome(monkeypatch, capsys):
    """Malformed input is useful for a real subprocess check with no network access."""
    result = subprocess.run(
        [sys.executable, "-I", "-m", "parishkit.stewardship.provider_check_worker"],
        input=b"private-invalid-json",
        capture_output=True,
        timeout=10,
        env={},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, b"invalid\n", b"")


class Process:
    """Model subprocess communication and finite reaping without sleeping."""

    def __init__(self, output=b"valid\n", returncode=0):
        self.stdout, self.stdin = io.BytesIO(), io.BytesIO()
        self.output, self.returncode = output, returncode
        self.inputs = []
        self.killed = False

    def communicate(self, *, input, timeout):
        """Only stdin may contain the synthetic secret."""
        self.inputs.append(input)
        return self.output, None

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self, *, timeout):
        assert timeout == 5
        self.returncode = -9


def invoke(**changes):
    """Explicit internal owning check, separate from database admission tests."""
    return parent.check_candidate(
        "slack",
        {"channel_id": "C123"},
        b"synthetic-private",
        **(
            dict(seconds=30, check=lambda: None, profile=DeploymentProfile.PRODUCTION)
            | changes
        ),
    )


@pytest.mark.parametrize("stage", ["admission", "context", "close", "helper"])
@pytest.mark.parametrize("error", [ConfigError, ValueError])
def test_request_local_failures_cannot_reject_a_credential(monkeypatch, stage, error):
    """Only an actual helper verdict can invalidate an otherwise sealed candidate."""
    from django.db import connections
    from django.utils import timezone

    from parishkit.stewardship.accounts import credential_database
    from parishkit.stewardship.accounts.provider_models import ProviderValidationContext

    query = Mock()
    query.filter.return_value.first.return_value = SimpleNamespace(
        settings={"channel_id": "C123"},
        request=SimpleNamespace(expires_at=timezone.now() + timedelta(minutes=5)),
    )
    monkeypatch.setattr(
        ProviderValidationContext.objects, "select_related", Mock(return_value=query)
    )
    monkeypatch.setattr(credential_database, "admit_installer_database", Mock())
    close = Mock()
    monkeypatch.setattr(connections, "close_all", close)
    monkeypatch.setattr(parent, "check_candidate", Mock(return_value=True))
    targets = {
        "admission": (credential_database, "admit_installer_database"),
        "context": (parent, "validated_context"),
        "close": (connections, "close_all"),
        "helper": (parent, "check_candidate"),
    }
    owner, name = targets[stage]
    monkeypatch.setattr(owner, name, Mock(side_effect=error("synthetic-private")))
    with pytest.raises(CredentialValidationUnavailable) as raised:
        parent.request_validator(
            "slack", check=lambda: None, profile=DeploymentProfile.PRODUCTION
        )(object(), b"synthetic")
    assert "synthetic-private" not in str(raised.value)
    if stage != "close":
        close.assert_called_once()


def test_request_validator_passes_an_organization_mismatch_through(monkeypatch):
    """A mismatch is the provider's verdict, never a retryable local failure.

    The installer records it as the refusal's cause (#1495), so the request
    validator must not fold it into "unavailable" with local errors.
    """
    from django.db import connections
    from django.utils import timezone

    from parishkit.stewardship.accounts import credential_database, secret_requests
    from parishkit.stewardship.accounts.provider_models import ProviderValidationContext

    query = Mock()
    query.filter.return_value.first.return_value = SimpleNamespace(
        settings={"channel_id": "C123"},
        request=SimpleNamespace(expires_at=timezone.now() + timedelta(minutes=5)),
    )
    monkeypatch.setattr(
        ProviderValidationContext.objects, "select_related", Mock(return_value=query)
    )
    monkeypatch.setattr(credential_database, "admit_installer_database", Mock())
    monkeypatch.setattr(connections, "close_all", Mock())
    # The deadline reads the database clock; this test has no database.
    monkeypatch.setattr(secret_requests, "_now", timezone.now)
    monkeypatch.setattr(
        parent,
        "check_candidate",
        Mock(side_effect=CredentialOrganizationMismatch()),
    )
    with pytest.raises(CredentialOrganizationMismatch):
        parent.request_validator(
            "slack", check=lambda: None, profile=DeploymentProfile.PRODUCTION
        )(object(), b"synthetic")


@pytest.mark.parametrize(
    ("output", "code", "expected"),
    [
        (b"valid\n", 0, True),
        (b"invalid\n", 0, False),
        # Refused for good like an invalid key, so it is never retried
        # (#1492), but raised as itself so its cause is recorded (#1495).
        (b"mismatch\n", 0, CredentialOrganizationMismatch),
        (b"unavailable\n", 0, None),
        (b"private\n", 0, None),
        (b"valid\n", 1, None),
        (b"valid\nextra", 0, None),
    ],
)
def test_parent_private_ipc_and_closed_output(monkeypatch, output, code, expected):
    """No inherited environment, SQL descriptors, stderr or private command args."""
    process = Process(output, code)
    factory = Mock(return_value=process)
    monkeypatch.setattr(parent.subprocess, "Popen", factory)
    if expected is None:
        with pytest.raises(CredentialValidationUnavailable):
            invoke()
    elif expected is CredentialOrganizationMismatch:
        with pytest.raises(CredentialOrganizationMismatch):
            invoke()
    else:
        assert invoke() is expected
    args, options = factory.call_args
    assert args == (
        [sys.executable, "-I", "-m", "parishkit.stewardship.provider_check_worker"],
    )
    assert options == dict(
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        env={},
    )
    assert worker.decode_request(process.inputs[0])[2] == b"synthetic-private"
    assert process.stdin.closed and process.stdout.closed


def test_parent_timeout_reaps_child_and_never_resends_input(monkeypatch):
    """A single bounded communicate call owns stdin; timeout always kills/reaps."""
    process = Process(returncode=None)

    def communicate(*, input, timeout):
        process.inputs.append(input)
        raise subprocess.TimeoutExpired("synthetic", timeout)

    process.communicate = communicate
    monkeypatch.setattr(parent.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(CredentialValidationUnavailable):
        invoke()
    assert len(process.inputs) == 1 and process.inputs[0] is not None
    assert process.killed and process.returncode == -9
    assert process.stdin.closed and process.stdout.closed


def test_large_input_survives_slow_child_startup(monkeypatch):
    """Real pipes finish a payload larger than capacity after a polling interval."""
    original = subprocess.Popen
    processes = []
    candidate = b"synthetic-private" * 4096

    def launch(args, **options):
        """Replace only the helper with an isolated, entirely offline pipe reader."""
        assert args[-1] == "parishkit.stewardship.provider_check_worker"
        process = original(
            [
                sys.executable,
                "-I",
                "-c",
                "import base64,json,sys,time; time.sleep(0.5); "
                "request=json.load(sys.stdin); "
                "candidate=base64.b64decode(request['candidate']); "
                "print('valid' if candidate == b'synthetic-private'*4096 "
                "else 'invalid')",
            ],
            **options,
        )
        processes.append(process)
        return process

    monkeypatch.setattr(parent.subprocess, "Popen", launch)
    check = Mock()
    assert parent.check_candidate(
        "slack",
        {"channel_id": "C123"},
        candidate,
        seconds=5,
        check=check,
        profile=DeploymentProfile.PRODUCTION,
    )
    assert check.call_count >= 3
    assert processes[0].poll() == 0
    assert processes[0].stdin.closed and processes[0].stdout.closed


def test_failed_drain_is_fatal(monkeypatch):
    """Unconfirmed drainage must escape ordinary installer exception/retry handling."""
    process = Process(returncode=None)
    process.wait = Mock(side_effect=subprocess.TimeoutExpired("synthetic", 5))
    monkeypatch.setattr(parent.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(parent.ProviderCheckDrainFailure):
        invoke()
    assert process.killed
    assert not process.stdin.closed  # A still-owned pipe must not block fatal exit.


def test_lost_admission_starts_no_child(monkeypatch):
    """A closed startup interlock cannot launch even an authentication-only helper."""
    launch = Mock()
    monkeypatch.setattr(parent.subprocess, "Popen", launch)
    with pytest.raises(parent.ProviderCheckOwnershipLost):
        invoke(check=Mock(side_effect=PermissionError("denied")))
    launch.assert_not_called()


def test_lost_ownership_during_check_drains_child_without_rejecting_secret(monkeypatch):
    """An interlock lost after spawn cannot be converted into credential invalidity."""
    process = Process(returncode=None)
    monkeypatch.setattr(parent.subprocess, "Popen", lambda *args, **kwargs: process)
    check = Mock(side_effect=[None, ValueError("synthetic-private-owner")])
    with pytest.raises(parent.ProviderCheckOwnershipLost) as caught:
        invoke(check=check)
    assert process.killed and process.stdin.closed and process.stdout.closed
    assert "synthetic-private-owner" not in str(caught.value)


@pytest.mark.parametrize("seconds", [0, -1, 31, True, float("nan"), float("inf"), "30"])
def test_invalid_deadline_is_rejected_before_spawn(seconds):
    """No coercion, unbounded wait or NaN deadline can disable forced drainage."""
    with pytest.raises(ValueError):
        invoke(seconds=seconds)


def test_deadline_kill_is_logged_after_the_helper_is_killed(monkeypatch):
    """The entry, written just after the kill, names the helper and its limit."""
    from parishkit.stewardship.audit import timeouts

    process = Process(returncode=None)

    def communicate(*, input, timeout):
        """Hold the pipe past the deadline, as a stuck provider would."""
        process.inputs.append(input)
        time.sleep(timeout)
        raise subprocess.TimeoutExpired("synthetic", timeout)

    process.communicate = communicate
    # The patch is process-wide, so a daemon thread left by an earlier test
    # (a family mail reaper, a lease renewal) can record its own timeout into
    # it (#542). Note each call's kind and whether this test's helper was
    # already killed, and judge only the provider-check calls.
    seen = []
    recorded = Mock(
        side_effect=lambda *a, **k: seen.append((k.get("what"), process.killed))
    )

    def own_calls():
        """The recorded provider-check calls, ignoring any stray thread's."""
        return [
            c
            for c in recorded.call_args_list
            if c.kwargs.get("what") == "provider_check"
        ]

    monkeypatch.setattr(timeouts, "record_timeout", recorded)
    monkeypatch.setattr(parent.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(CredentialValidationUnavailable):
        invoke(seconds=0.3)
    assert process.killed
    assert [killed for what, killed in seen if what == "provider_check"] == [True]
    (call,) = own_calls()
    assert call.kwargs["helper"] == "provider_check_worker"
    assert call.kwargs["limit_seconds"] == 0.3
    assert call.kwargs["elapsed_seconds"] >= 0.3
    # Ownership loss is not a deadline stop and records nothing.
    recorded.reset_mock()
    with pytest.raises(parent.ProviderCheckOwnershipLost):
        invoke(check=Mock(side_effect=PermissionError("lost")))
    assert own_calls() == []


def test_a_credential_verdict_still_needs_ownership_after_it_finishes(monkeypatch):
    """Installer checks keep their final ownership check: a lost owner is fatal.

    Only mail helpers keep a finished result past a failed check (#318); a
    credential verdict for a lost installer is never used.
    """
    from .test_readiness_delivery_process import blocked_check, gated_helper

    release, done = gated_helper(monkeypatch, b"valid\n")
    check = blocked_check(release, done, then=PermissionError("private"))
    with pytest.raises(parent.ProviderCheckOwnershipLost):
        invoke(check=check)


DELIVERY_MODULES = (
    "parishkit.stewardship.family_delivery",
    "parishkit.stewardship.readiness_delivery",
    "parishkit.stewardship.operational_delivery",
    "parishkit.stewardship.digest_delivery",
    "parishkit.stewardship.weekly_delivery",
    "parishkit.stewardship.security_delivery",
)


def test_profile_free_session_reaches_google_and_slack_but_never_parishsoft():
    """The mail deliverers' default factory needs no profile and no ParishSoft."""
    with worker.CheckSession() as session:
        assert session.profile is None
        assert session.endpoints == worker.FIXED_ENDPOINTS == worker.endpoints()
        assert ("POST", worker.GOOGLE_TOKEN_URI) in session.endpoints
        for base in (DEFAULT_API_BASE_URL, LOCAL_SOURCE_BASE_URL):
            with pytest.raises(ValueError):
                session.request("POST", base + "/organizations/search")
        with pytest.raises(ValueError, match="profile"):
            worker._parishsoft(b"synthetic-private", {"organization_id": 123}, session)


def test_every_delivery_default_session_factory_constructs_without_arguments():
    """Each deliverer's Google token exchange must still get a session (#476)."""
    import importlib
    import inspect

    seen = 0
    for name in DELIVERY_MODULES:
        module = importlib.import_module(name)
        for member in vars(module).values():
            if not (inspect.isfunction(member) or inspect.isclass(member)):
                continue
            try:
                parameters = inspect.signature(member).parameters
            except (TypeError, ValueError):
                continue
            factory = parameters.get("session_factory")
            if factory is None or factory.default is inspect.Parameter.empty:
                continue
            seen += 1
            with factory.default() as session:
                assert isinstance(session, requests.Session)
                assert session.trust_env is False
    assert seen >= 7
