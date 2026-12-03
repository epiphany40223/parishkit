"""Credential-free pure/HTTP tests; database integration is a separate profile."""

from .base import *  # noqa: F403

SECRET_KEY = "test-scaffold-only-not-a-production-secret"
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1", "[::1]"]
STEWARDSHIP_DEPLOYMENT_PROFILE = "test"
# A loopback origin's EHLO name for the SMTP relay (smtp_relay, #2541).
STEWARDSHIP_SMTP_EHLO_NAME = "stewardship.parishkit.invalid"
# A WARNING-or-above log entry without its required context fails the test
# that wrote it (audit.log_contract, #633); production logs the miss instead.
STEWARDSHIP_LOG_CONTRACT_STRICT = True
# An Admin form error without a closed code fails the test that raised it
# (web.admin_forms, #1437): the refusal log records codes, never messages.
STEWARDSHIP_ERROR_CODES_STRICT = True
# An Admin refusal the refusal log can say nothing about (reason
# ``unclassified``, no codes, no exception class) fails the test that made
# it (web.refusal_log, #1444); production records it as is.
STEWARDSHIP_REFUSAL_LOG_STRICT = True
