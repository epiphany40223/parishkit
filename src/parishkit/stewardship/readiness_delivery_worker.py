"""Private bounded-helper protocol for one authorized readiness mail submission.

Only a closed outcome is emitted. The parent supplies credentials through pipes,
enforces the total wall-clock limit and kills/reaps the helper on ownership loss.
The SQL/Task owner, not this internal decoder, authorizes the submission.
"""

import base64
import json
import logging
import sys

from parishkit.config import ConfigError

from .accounts.integration_candidates import _object
from .accounts.key_files import MAX_FILE_BYTES
from .accounts.provider_context import validated_context
from .data_report import report_data
from .deployment import DeploymentProfile
from .mail_catcher import request_redirect
from .mail_layout import take_palette
from .readiness_delivery import DeliveryOutcome, deliver_sample
from .readiness_mail import ReadinessMail
from .smtp_relay import admitted_ehlo_name
from .web.content import MAX_TEXT_BYTES

MAX_INPUT = 2 * MAX_FILE_BYTES + 4 * MAX_TEXT_BYTES + 16384


def request_profile(value):
    """The deployment profile a helper request names, as a closed enum member.

    The helper runs with no environment, so this field is its only knowledge
    of the deployment (#476): the mail-catcher transport is admitted only
    when it says ``local``. Anything but a known profile name is a malformed
    request, which no helper acts on.
    """
    if type(value) is not str:
        raise ValueError("Invalid private delivery profile.")
    try:
        return DeploymentProfile(value)
    except ValueError:
        raise ValueError("Invalid private delivery profile.") from None


def decode_request(raw):
    """Reject duplicate keys and unbounded private inputs before any network IO."""
    if type(raw) is not bytes or len(raw) > MAX_INPUT:
        raise ValueError("Invalid readiness delivery request.")
    request = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if (
        type(request) is not dict
        # ``banner_origin`` is optional: only campaign samples carry one, and
        # without it no campaign banner is admitted. ``mail_redirect`` is
        # present only for a LOCAL parent with a mail redirect (#1399), and
        # ``palette`` only when it isn't teal (#3012).
        or set(request) - {"banner_origin", "mail_redirect", "palette"}
        != {"settings", "candidate", "mail", "profile", "ehlo_name"}
        or type(request["candidate"]) is not str
        or type(request.get("banner_origin", "")) is not str
    ):
        raise ValueError("Invalid readiness delivery request.")
    settings = validated_context("google_workspace", request["settings"])
    candidate = base64.b64decode(request["candidate"], validate=True)
    if not 0 < len(candidate) <= MAX_FILE_BYTES:
        raise ValueError("Invalid readiness credential size.")
    mail = ReadinessMail.from_payload(
        request["mail"], banner_origin=request.get("banner_origin", "")
    )
    if any(
        getattr(mail, key) != settings[key]
        for key in ("sender", "reply_to", "recipient")
    ):
        raise ValueError("Readiness mail context differs.")
    take_palette(request)
    profile = request_profile(request["profile"])
    # The SMTP relay's EHLO name the parent recorded (#2541), returned last.
    return (
        candidate,
        settings,
        mail,
        profile,
        request_redirect(request, profile),
        admitted_ehlo_name(request["ehlo_name"]),
    )


def submit_request(raw):
    """Decoder failure proves non-submission; unexpected adapter failure does not."""
    try:
        candidate, settings, mail, profile, redirect, ehlo_name = decode_request(raw)
    except (ValueError, TypeError, ConfigError, RecursionError):
        return DeliveryOutcome.NOT_SENT
    try:
        result = deliver_sample(
            candidate,
            settings,
            mail,
            profile=profile,
            redirect=redirect,
            ehlo_name=ehlo_name,
            before_data=report_data,
        )
        return (
            result if isinstance(result, DeliveryOutcome) else DeliveryOutcome.UNKNOWN
        )
    except Exception:
        return DeliveryOutcome.UNKNOWN


def main():
    """No provider error, key or message content is sent to stdout or logging."""
    logging.disable(logging.CRITICAL)
    outcome = submit_request(sys.stdin.buffer.read(MAX_INPUT + 1))
    sys.stdout.write(outcome.value + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
