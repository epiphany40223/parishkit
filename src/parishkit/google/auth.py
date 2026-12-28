"""Google authentication and service-builder helpers."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from parishkit.config import ConfigError
from parishkit.files import atomic_write_text
from parishkit.retry import RetryError, RetryPolicy, TransientRetryError, retry_call

# HTTP statuses that indicate a transient Google API condition worth retrying:
# 429 (rate limited) plus the 5xx server/gateway errors.
TRANSIENT_GOOGLE_STATUSES = {429, 500, 502, 503, 504}
# Google sometimes reports quota throttling as HTTP 403 instead of 429. Only
# these explicit reasons are transient; other 403 responses remain permanent
# authorization or permission failures.
TRANSIENT_GOOGLE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}
# The ``error`` codes with which Google's token address says that a service
# account, its key or its permissions are at fault, so that a person must act:
# the "JWT error codes" of
# https://developers.google.com/identity/protocols/oauth2/service-account
# (read 2026-12-28), all of them. ``invalid_grant`` also means a wrong clock;
# ``refused_request_times`` tells the two apart.
CREDENTIAL_REFUSALS = frozenset(
    {
        "access_denied",
        "admin_policy_enforced",
        "deleted_client",
        "disabled_client",
        "invalid_client",
        "invalid_grant",
        "invalid_scope",
        "org_internal",
        "unauthorized_client",
    }
)
LOGGER = logging.getLogger(__name__)


class GoogleAPIError(RuntimeError):
    """A non-retryable Google API failure, carrying the HTTP status code."""

    def __init__(self, status_code: int, message: str):
        """Store the HTTP status code and build a human-readable message."""
        self.status_code = status_code
        self.message = message
        super().__init__(f"Google API error: HTTP {status_code}: {message}")


class _TransientGoogleAPIError(TransientRetryError):
    """A retryable Google API failure (e.g. rate-limit or 5xx server error).

    Subclasses :class:`TransientRetryError` so the shared retry helper will keep
    retrying it; the status code and message are retained for re-raising as a
    terminal :class:`GoogleAPIError` once retries are exhausted.
    """

    def __init__(self, status_code: int, message: str):
        """Store the status code and message alongside the retry marker."""
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def refused_request_times(error: BaseException) -> bool:
    """Whether Google refused a token request for the times in it.

    ``error`` is google-auth's ``RefreshError``. A service account signs each
    request with this machine's time, so a wrong clock makes Google refuse a
    good key with ``invalid_grant``, the same code as for a deleted key or a
    withdrawn delegation. Only the description differs: "Invalid JWT: Token
    must be a short-lived token ... Check your iat and exp values in the JWT
    claim." (Google's words from general knowledge; it documents no code.)

    So this is true only for ``invalid_grant`` whose description names both
    ``iat`` and ``exp``. Any other wording is an ordinary refusal: if Google
    changes its words, callers fall back to treating the key as refused.
    google-auth keeps the answer's JSON as the error's second argument.
    """
    answer = error.args[1] if len(error.args) > 1 else None
    if not isinstance(answer, Mapping) or answer.get("error") != "invalid_grant":
        return False
    description = answer.get("error_description")
    return isinstance(description, str) and all(
        re.search(rf"\b{claim}\b", description) for claim in ("iat", "exp")
    )


def refused_credential(error: BaseException) -> bool:
    """Whether Google's token address named a fault of the key or its permissions.

    ``error`` is google-auth's ``RefreshError``. Waiting doesn't cure such a
    fault, so callers stop and tell a person (#4105). Every other answer (an
    unknown code, a 403 or 404 without one of ``CREDENTIAL_REFUSALS``, a web
    page, a wrong clock) says nothing about the key: callers treat it as
    Google being away for a moment and try again.
    """
    answer = error.args[1] if len(error.args) > 1 else None
    code = answer.get("error") if isinstance(answer, Mapping) else None
    return (
        isinstance(code, str)
        and code in CREDENTIAL_REFUSALS
        and not getattr(error, "retryable", False)
        and not refused_request_times(error)
    )


def require_token_answer(status: int, data: bytes) -> None:
    """Raise google-auth's ``TransportError`` for a token answer it can't read.

    Token transports call this before they hand an answer to google-auth,
    which expects a JSON object. For an empty body or a proxy's web page it
    would raise ``TypeError`` or ``ValueError``, as a defect or a broken key
    does (#4105). A 200 whose token or lifetime is unusable is refused too, and
    so is every 5xx, which judges no key whatever code it names.
    """
    from google.auth.exceptions import TransportError

    if status >= 500:
        raise TransportError("Google's token address is unavailable.")
    try:
        answer = json.loads(data.decode("utf-8"))
        if not isinstance(answer, dict):
            raise ValueError
        if status == 200 and "access_token" in answer:
            token, seconds = answer["access_token"], answer.get("expires_in")
            if not isinstance(token, str) or not token:
                raise ValueError
            if seconds is not None:
                datetime.now(UTC) + timedelta(seconds=int(seconds))
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise TransportError("Google's token answer can't be read.") from None


def _import_google_auth() -> tuple[Any, Any]:
    """Import the optional google-auth credential modules lazily.

    The Google client libraries are an optional install, so the import is
    deferred to call time and a missing dependency is surfaced as a friendly
    :class:`ConfigError` pointing at the ``parishkit[google]`` extra. Returns
    the ``(service_account, user_credentials)`` modules.
    """
    try:
        from google.oauth2 import credentials as user_credentials
        from google.oauth2 import service_account
    except ImportError as exc:
        raise ConfigError(
            "Google support requires the optional google dependencies; "
            "install parishkit[google]"
        ) from exc
    return service_account, user_credentials


def _import_google_build() -> Any:
    """Import the googleapiclient ``build`` factory lazily.

    Deferred so importing this module does not require the optional Google
    dependencies; raises :class:`ConfigError` if they are not installed.
    """
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise ConfigError(
            "Google API service building requires parishkit[google]"
        ) from exc
    return build


def _import_google_http_error() -> type[BaseException] | None:
    """Return googleapiclient's ``HttpError`` type, or ``None`` if unavailable.

    Unlike the other import helpers this never raises: callers use the returned
    type only to classify exceptions, and absence simply means no Google-
    specific error handling can apply.
    """
    try:
        from googleapiclient.errors import HttpError
    except ImportError:
        return None
    return HttpError


def load_service_account_credentials(
    key_file: str | Path,
    *,
    scopes: Sequence[str],
    subject: str | None = None,
) -> Any:
    """Load service-account credentials from a key file for the given scopes.

    When ``subject`` is provided the credentials impersonate that user via
    domain-wide delegation (DWD); this requires the service account to be
    authorized for the requested scopes in the Workspace admin console. ``~`` in
    ``key_file`` is expanded. Returns a google-auth credentials object.
    """

    key_path = Path(key_file).expanduser()
    service_account, _ = _import_google_auth()
    try:
        credentials = service_account.Credentials.from_service_account_file(
            str(key_path),
            scopes=list(scopes),
        )
    except Exception as exc:
        raise ConfigError(
            f"could not load Google service-account credential file {key_path}: {exc}"
        ) from exc
    # with_subject() turns plain service-account creds into domain-wide
    # delegation creds that act on behalf of the named user.
    if subject:
        credentials = credentials.with_subject(subject)
    return credentials


def load_service_account_info(
    info: Mapping[str, Any],
    *,
    scopes: Sequence[str],
    subject: str | None = None,
) -> Any:
    """Load staged service-account material without writing a plaintext key file.

    This performs local credential construction, not authentication or a network
    request. Callers own input size, provider endpoint policy and secret lifetime.
    Error messages deliberately exclude submitted values and parser exceptions.
    Existing file-based loading behavior is unchanged.
    """
    if not isinstance(info, Mapping):
        raise ConfigError("Google service-account information must be a mapping")
    service_account, _ = _import_google_auth()
    try:
        credentials = service_account.Credentials.from_service_account_info(
            dict(info), scopes=list(scopes)
        )
        return credentials.with_subject(subject) if subject else credentials
    except Exception:
        raise ConfigError("Could not load Google service-account information") from None


def load_user_credentials(
    token_file: str | Path,
    *,
    scopes: Sequence[str],
) -> Any:
    """Load OAuth user credentials from an authorized-user JSON file.

    The file is the token previously produced by :func:`run_user_oauth_flow`.
    ``~`` in ``token_file`` is expanded; ``scopes`` should match those the token
    was granted. Returns a google-auth user credentials object that the client
    libraries can refresh as needed.
    """

    token_path = Path(token_file).expanduser()
    _, user_credentials = _import_google_auth()
    try:
        return user_credentials.Credentials.from_authorized_user_file(
            str(token_path),
            scopes=list(scopes),
        )
    except Exception as exc:
        raise ConfigError(
            f"could not load Google user credential file {token_path}: {exc}"
        ) from exc


def run_user_oauth_flow(
    client_secrets_file: str | Path,
    token_file: str | Path,
    *,
    scopes: Sequence[str],
    flow_factory: Any | None = None,
    port: int = 0,
) -> Any:
    """Run a human-driven installed-app OAuth flow and persist the token.

    Opens a local browser-based consent flow for the given client secrets and
    scopes, then writes the resulting credentials to ``token_file`` for later
    reuse by :func:`load_user_credentials`. ``flow_factory`` is injectable for
    testing; ``port=0`` lets the OS pick a free local callback port. Intended
    for interactive bootstrap, not normal automated runs. Returns the
    credentials.
    """

    if flow_factory is None:
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
        except ImportError as exc:
            raise ConfigError(
                "Google user OAuth bootstrap requires parishkit[google]"
            ) from exc
        flow_factory = InstalledAppFlow.from_client_secrets_file
    flow = flow_factory(
        str(Path(client_secrets_file).expanduser()), scopes=list(scopes)
    )
    credentials = flow.run_local_server(port=port)
    _write_credential_file(Path(token_file).expanduser(), credentials.to_json())
    return credentials


def _write_credential_file(path: Path, text: str) -> None:
    """Write credential JSON atomically to avoid leaving a partial token file."""
    atomic_write_text(path, text)


def build_service(
    service_name: str,
    version: str,
    *,
    credentials: Any,
    cache_discovery: bool = False,
    build_fn: Any | None = None,
) -> Any:
    """Build a Google API service client for ``service_name``/``version``.

    ``build_fn`` is injectable so tests can supply a fake builder; otherwise the
    real googleapiclient ``build`` is imported lazily. ``cache_discovery``
    defaults to off to avoid the noisy file-cache warnings (and stale cache
    issues) the client library emits under modern setups.
    """

    builder = build_fn or _import_google_build()
    return builder(
        serviceName=service_name,
        version=version,
        credentials=credentials,
        cache_discovery=cache_discovery,
    )


def execute_google_request(
    request: Any,
    *,
    policy: RetryPolicy | None = None,
    sleep: Any = None,
    retryable_statuses: Collection[int] | None = None,
    retryable_reasons: Collection[str] | None = None,
    retry_ambiguous_failures: bool = True,
    expected_statuses: Collection[int] = (),
) -> Any:
    """Execute one Google API request under the shared ParishKit retry policy.

    Maps Google ``HttpError`` responses onto ParishKit's retry model. By
    default, statuses in :data:`TRANSIENT_GOOGLE_STATUSES` and explicit quota
    reasons in :data:`TRANSIENT_GOOGLE_REASONS` become retryable errors;
    anything else becomes a terminal :class:`GoogleAPIError`.

    Callers performing notification-sending writes can narrow the retryable
    statuses and set ``retry_ambiguous_failures=False``. That preserves retries
    for explicit quota rejections while leaving timeouts, connection failures,
    and uncertain server errors one-shot. ``policy`` and ``sleep`` are forwarded
    to :func:`retry_call`. ``expected_statuses`` lists HTTP statuses the caller
    handles as a normal outcome (such as 404 on a lookup); they still raise
    :class:`GoogleAPIError` but are logged at debug level, not as a warning.
    Returns the request's parsed response.
    """

    statuses = (
        TRANSIENT_GOOGLE_STATUSES
        if retryable_statuses is None
        else set(retryable_statuses)
    )
    reasons = (
        TRANSIENT_GOOGLE_REASONS
        if retryable_reasons is None
        else set(retryable_reasons)
    )
    kwargs: dict[str, Any] = {}
    if sleep is not None:
        kwargs["sleep"] = sleep
    if not retry_ambiguous_failures:
        kwargs["retry_on"] = (_TransientGoogleAPIError,)

    def execute() -> Any:
        """Execute the request once, translating HttpError into typed errors.

        Non-HttpError exceptions propagate unchanged. The status is read
        defensively (``resp`` and ``status`` may be missing) and classified as
        transient or terminal so the retry loop can decide whether to retry.
        """
        http_error = _import_google_http_error()
        try:
            return request.execute()
        except Exception as exc:
            endpoint = str(getattr(request, "uri", request.__class__.__name__))
            if http_error is None or not isinstance(exc, http_error):
                # Already-typed errors (such as a GoogleAPIError from a wrapped
                # client) carry their status; honor expected_statuses for them.
                expected = getattr(exc, "status_code", None) in expected_statuses
                LOGGER.log(
                    logging.DEBUG if expected else logging.WARNING,
                    "Google API request failed for %s: %s",
                    endpoint,
                    exc,
                )
                raise
            status = int(getattr(getattr(exc, "resp", None), "status", 0) or 0)
            LOGGER.log(
                logging.DEBUG if status in expected_statuses else logging.WARNING,
                "Google API request failed for %s with HTTP %s: %s",
                endpoint,
                status,
                exc,
            )
            if status in statuses or _google_error_reasons(exc) & reasons:
                raise _TransientGoogleAPIError(status, str(exc)) from exc
            raise GoogleAPIError(status, str(exc)) from exc

    try:
        return retry_call(execute, policy=policy, **kwargs)
    except RetryError as exc:
        # Retries were exhausted on a transient error: re-raise it as a terminal
        # GoogleAPIError so callers see one consistent, status-bearing exception
        # type regardless of whether the failure was retryable.
        if isinstance(exc.last_exception, _TransientGoogleAPIError):
            raise GoogleAPIError(
                exc.last_exception.status_code,
                exc.last_exception.message,
            ) from exc
        raise


def _google_error_reasons(error: BaseException) -> set[str]:
    """Return structured Google API error reasons exposed by ``HttpError``.

    Modern google-api-python-client releases expose ``error_details`` as nested
    mappings/lists. Walking that structure avoids treating every HTTP 403 as a
    rate limit and keeps permission failures terminal.
    """
    reasons: set[str] = set()

    def collect(value: Any) -> None:
        """Recursively collect string values stored under ``reason`` keys."""
        if isinstance(value, Mapping):
            reason = value.get("reason")
            if isinstance(reason, str):
                reasons.add(reason)
            for nested in value.values():
                collect(nested)
        elif isinstance(value, list | tuple):
            for nested in value:
                collect(nested)

    collect(getattr(error, "error_details", None))
    return reasons
