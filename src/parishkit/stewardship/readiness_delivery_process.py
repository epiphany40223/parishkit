"""Private pipe transport with one finite, non-retrying readiness submission."""

import base64
import json
import math
import subprocess
import sys
import time

from parishkit.child_start import start_child
from parishkit.config import ConfigError

from .accounts.credential_errors import CredentialValidationUnavailable
from .accounts.key_files import MAX_FILE_BYTES
from .accounts.provider_context import validated_context
from .data_report import DATA_LINE, HELPERS
from .deployment import recorded_ehlo_name, recorded_mail_redirect, recorded_profile
from .mail_catcher import redirect_field
from .mail_layout import palette_field
from .provider_checks import (
    ProviderCheckDrainFailure,
    _check_owner,
    _exchange,
    _stop,
    helper_timeout_recorder,
)
from .readiness_delivery import DeliveryOutcome
from .readiness_delivery_worker import MAX_INPUT
from .readiness_mail import ReadinessMail


def submit_sample(value, settings, mail, *, seconds, check):
    """The owning Task must persist submitting state before entering this boundary.

    There is no retry or provider-status lookup in this transport. A missing,
    malformed or late result after helper launch is conservatively unknown,
    unless the helper ended before ``DATA`` (``_submit_private``).
    Ownership loss and failure to drain remain fatal to the current Task worker;
    they cannot be converted into a successful or safely cancelled receipt.
    A process with no recorded deployment profile launches nothing: the
    sample is definitively not sent.
    """
    settings = validated_context("google_workspace", settings)
    if (
        type(value) is not bytes
        or not 0 < len(value) <= MAX_FILE_BYTES
        or type(seconds) not in (int, float)
        or not math.isfinite(seconds)
        or not 0 < seconds <= 30
        or not callable(check)
        or not isinstance(mail, ReadinessMail)
        or any(
            getattr(mail, key) != settings[key]
            for key in ("sender", "reply_to", "recipient")
        )
    ):
        raise ValueError("Invalid readiness submission invocation.")
    try:
        profile = recorded_profile()
        redirect = recorded_mail_redirect()
        # The name the SMTP relay is greeted with (#2541).
        ehlo_name = recorded_ehlo_name()
    except ConfigError:
        return DeliveryOutcome.NOT_SENT
    payload = json.dumps(
        {
            "settings": settings,
            "candidate": base64.b64encode(value).decode("ascii"),
            "mail": mail.payload(),
            # The helper has no configuration; the parent's own origin binds
            # any campaign banner in the sample (#248), and its profile
            # alone can admit the LOCAL mail-catcher transport (#476).
            "banner_origin": mail.banner_origin,
            "profile": profile.value,
            "ehlo_name": ehlo_name,
        }
        # A LOCAL deployment's mail redirect (#1399), only when it is set.
        | redirect_field(redirect)
        # The palette the helper draws the sample in, unless it is teal (#3012).
        | palette_field(),
        ensure_ascii=False,
    ).encode("utf-8")
    if len(payload) > MAX_INPUT:
        raise ValueError("Readiness submission exceeds the private transport bound.")
    return _submit_private(
        payload, helper="readiness_delivery_worker", seconds=seconds, check=check
    )


def _submit_private(payload, *, helper, seconds, check, decode=None):
    """Share finite transport, but admit only compiled delivery-helper entry points.

    A mail helper reports just before ``DATA`` (``data_report``, #4267). One that
    ended, by itself or killed at the deadline, and wrote nothing at all sent
    nothing: NOT_SENT. If it wrote anything but one whole result, or was killed
    after it wrote something, the email is UNKNOWN. The Slack helpers don't
    report, so their silence stays UNKNOWN.
    """
    # Each compiled report adapter has its own bounded input budget. Existing
    # readiness and Family helpers keep their original limits and payload types.
    limit = MAX_INPUT
    if helper == "digest_delivery_worker":
        from .family_delivery_process import MAX_DIGEST_INPUT

        limit = MAX_DIGEST_INPUT
    elif helper == "weekly_delivery_worker":
        from .family_delivery_process import MAX_WEEKLY_INPUT

        limit = MAX_WEEKLY_INPUT
    if (
        helper
        not in {
            "readiness_delivery_worker",
            "readiness_notification_worker",
            "family_delivery_worker",
            "digest_delivery_worker",
            "weekly_delivery_worker",
            "operational_mail_worker",
            "operational_slack_worker",
            "security_mail_worker",
        }
        or type(payload) is not bytes
        or not 0 < len(payload) <= limit
        or type(seconds) not in (int, float)
        or not math.isfinite(seconds)
        or not 0 < seconds <= 30
        or not callable(check)
        or (decode is not None and not callable(decode))
        or (
            helper
            in {
                "family_delivery_worker",
                "digest_delivery_worker",
                "weekly_delivery_worker",
                "operational_mail_worker",
                "security_mail_worker",
            }
        )
        != (decode is not None)
    ):
        raise ValueError("Invalid private delivery invocation.")
    process = None
    # What the helper wrote, once it is gone and its pipe was read to the end.
    written = []
    reports = helper in HELPERS
    _check_owner(check)
    deadline = time.monotonic() + seconds
    on_timeout = helper_timeout_recorder(helper, what="mail_helper", seconds=seconds)
    try:
        try:
            process = start_child(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "parishkit.stewardship." + helper,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                env={},
            )
        except OSError:
            return DeliveryOutcome.NOT_SENT
        try:
            output = _exchange(
                process,
                payload,
                deadline=deadline,
                check=check,
                on_timeout=on_timeout,
                keep_finished=True,
                written=written,
            )
        except (OSError, CredentialValidationUnavailable):
            output = None
        if reports and written == [b""]:
            return DeliveryOutcome.NOT_SENT
        if output is None or process.returncode != 0:
            return DeliveryOutcome.UNKNOWN
        if reports:
            output = output.removeprefix(DATA_LINE)
        if decode is not None:
            return decode(output)
        return {
            outcome.value.encode("ascii") + b"\n": outcome
            for outcome in DeliveryOutcome
        }.get(output, DeliveryOutcome.UNKNOWN)
    except ProviderCheckDrainFailure:
        # A failed pipe owner may still hold its buffered-stream lock. Do not
        # block forever closing it; the fatal exception exits this worker.
        process = None
        raise
    finally:
        if process is not None:
            _stop(process)
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
