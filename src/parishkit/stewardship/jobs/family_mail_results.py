"""Closed SMTP evidence in the existing immutable, numbered outbox journal."""

import hashlib
import json
import logging
import re
import time
from contextlib import suppress
from functools import cache
from pathlib import Path

from django.db import DatabaseError, connection, transaction

from parishkit.logging import log_extra
from parishkit.stewardship.accounts.integration_candidates import _object
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    refusal_stats,
    send_stats,
)
from parishkit.stewardship.observability import FailureKind

from .outbox_validation import DeliveryEvidence

LOG = logging.getLogger(__name__)
PROTOCOL = "workspace_smtp_v1"
# The evidence column's bound (varchar(2000)); statistics never push past it.
MAX_NOTE = 2000
# How often a worker whose database does not yet admit statistics rechecks.
STATS_RECHECK_SECONDS = 300
_admitted = {"value": None, "checked": 0.0, "refused": False}
VALIDATOR = "public.stewardship_family_smtp_result_v1(uuid)"


def _warn_not_counted(message, code=None):
    """One WARNING that refused emails can't be counted; it never raises.

    The production formatter drops ``message``, which only debug logging
    shows, and keeps the closed failure category and ``code``, a refusal's
    code (``smtp_replies.message_refusal``), which holds no prose.
    """
    with suppress(Exception):
        LOG.warning(
            message,
            extra=log_extra(
                {
                    "failure_kind": FailureKind.MAIL_REFUSALS_NOT_COUNTED,
                    "mail_refusal_code": code,
                }
            ),
        )


def _log_lost_code(result):
    """Log a refusal's code that was not stored, so that it isn't lost (#3791)."""
    if result.refused:
        _warn_not_counted(
            "The mail service refused an email, and the refusal could not be "
            "counted toward the automatic stop.",
            result.refused,
        )


@cache
def expected_validator_md5():
    """md5 of this release's validator body, exactly as PostgreSQL keeps it.

    The body is read from the packaged schema (schema/delivery.sql), the same
    text a fresh install runs and the in-place SQL copies byte for byte, so
    it equals md5(prosrc) only on a database running this release's rule.
    None if it cannot be read, which admits no statistics.
    """
    try:
        schema = (Path(__file__).parents[1] / "schema" / "delivery.sql").read_text()
    except OSError:
        return None
    match = re.search(
        r"^CREATE FUNCTION public\.stewardship_family_smtp_result_v1\(event uuid\)"
        r".*?AS \$\$(.*?)\$\$;$",
        schema,
        re.S | re.M,
    )
    return None if match is None else hashlib.md5(match.group(1).encode()).hexdigest()


def stats_admitted():
    """Whether the installed result validator is this release's (#284).

    A release that records statistics may start before its in-place SQL is
    applied. An older validator rejects an unknown key, or a word it does not
    know yet, and the Family result trigger then refuses the whole
    settlement. So statistics are written only while the installed function
    body is exactly this release's (its md5). Otherwise nothing is recorded,
    with one WARNING, and the check is repeated every STATS_RECHECK_SECONDS;
    admission is then kept. The check runs in its own savepoint inside the
    settlement, and any failure counts as not admitted, so it can never
    abort a settlement either. ``settle_with_stats`` covers what this cannot
    see, a validator replaced after the check.
    """
    now = time.monotonic()
    if _admitted["value"] or (
        _admitted["value"] is False
        and now - _admitted["checked"] < STATS_RECHECK_SECONDS
    ):
        return _admitted["value"]
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT md5(prosrc) FROM pg_proc WHERE oid=%s::regprocedure",
                [VALIDATOR],
            )
            row = cursor.fetchone()
        expected = expected_validator_md5()
        value = expected is not None and row is not None and row[0] == expected
    except Exception:
        value = False
    if not value and _admitted["value"] is None:
        _warn_not_counted(
            "Mail send statistics are not recorded: this database's result "
            "validator differs from this release's (#284). Until it is the "
            "same, refused emails can't be counted, so the automatic stop may "
            "not work (#3744). Check that its migrations were applied."
        )
    _admitted.update(value=value, checked=now)
    return value


def settle_with_stats(settle, result, *, semantic_key):
    """Run ``settle(evidence)``; if the database refuses the statistics, retry.

    ``settle`` records the outcome with the given DeliveryEvidence inside the
    caller's transaction. Evidence that carries statistics is tried inside a
    savepoint: if the Family result validator refuses it (SQLSTATE 23514,
    for example a validator older than this release's word list), the
    savepoint is rolled back and the very same settlement is recorded
    without statistics, with one WARNING, and statistics stop until the next
    admission check. The outcome, above all a message Gmail has accepted,
    never fails because of its statistics. A refusal of the outcome itself
    still fails the retry exactly as it always did. A refusal whose code was
    not stored has it logged instead.
    """
    evidence = result_evidence(result, semantic_key=semantic_key)
    plain = result_evidence(result, semantic_key=semantic_key, with_stats=False)
    if evidence == plain:
        settled = settle(evidence)
        _log_lost_code(result)
        return settled
    try:
        with transaction.atomic():
            return settle(evidence)
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) != "23514":
            raise
    # Only once this worked were the statistics what the database refused: an
    # outcome refused for itself must not stop them for the next ones, whose
    # refusal codes a halt counts (#3744, refused_row.py).
    settled = settle(plain)
    if not _admitted["refused"]:
        _warn_not_counted(
            "The database refused this release's mail send statistics; the "
            "outcome was recorded without them (#284). Without them, refused "
            "emails can't be counted, so the automatic stop may not work "
            "(#3744). Check that the release's migrations were applied."
        )
    _admitted.update(value=False, checked=time.monotonic(), refused=True)
    _log_lost_code(result)
    return settled


def _note(result, stats):
    """The sorted compact evidence note, with statistics when given."""
    value = {"protocol": PROTOCOL, **result.payload()}
    if stats is not None:
        value["stats"] = stats
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def result_evidence(result, *, semantic_key, stored_stats=None, with_stats=True):
    """Retain only status and envelope indices, never SMTP responses or secrets.

    The result's send statistics (#284) are kept beside it under "stats",
    which sorts after "health", so readers that match the note's
    '{"health":...' prefix are unaffected. They are dropped, never allowed
    to fail a settlement, when the database does not admit them yet or the
    note would exceed its bound. ``stored_stats`` re-derives an existing
    note exactly (see event_result) without consulting the database;
    ``with_stats=False`` leaves them out (see settle_with_stats). A refusal
    of the email or its sender adds its code to them as two numbers (#3744),
    which jobs/refused_row.py counts and nothing else decides by.
    """
    if not isinstance(result, FamilyDeliveryResult):
        raise TypeError("An explicit Family provider result is required.")
    stats = stored_stats
    if stats is None and with_stats:
        observed = dict(result.stats or {})
        if result.refused:
            observed |= refusal_stats(result.refused)
        if observed and stats_admitted():
            stats = observed
    note = _note(result, stats)
    if len(note) > MAX_NOTE and stored_stats is None:
        note = _note(result, None)
    return DeliveryEvidence(
        provider_key_digest=hashlib.sha256(
            str(semantic_key).encode("ascii")
        ).hexdigest(),
        evidence_digest=hashlib.sha256(note.encode("utf-8")).hexdigest(),
        evidence_note=note,
        reason="smtp_" + result.status.value,
    )


def event_result(event):
    """Restore a typed result only from a compatible immutable rendering/outcome."""
    try:
        value = json.loads(event.evidence_note, object_pairs_hook=_object)
        if type(value) is not dict or value.pop("protocol", None) != PROTOCOL:
            raise ValueError
        stats = value.pop("stats", None)
        if stats is not None:
            stats = send_stats(stats)
        result = FamilyDeliveryResult.from_payload(
            value, recipient_count=len(event.render.routed_recipients)
        )
        evidence = result_evidence(
            result, semantic_key=event.message.semantic_key, stored_stats=stats
        )
        if any(
            getattr(event, key) != getattr(evidence, key)
            for key in (
                "provider_key_digest",
                "evidence_digest",
                "evidence_note",
                "reason",
            )
        ):
            raise ValueError
        states = {
            "accepted": {"delivered"},
            "transient": {"retry_wait", "permanent_failure"},
            "unavailable": {"retry_wait", "permanent_failure"},
            "permanent": {"permanent_failure"},
            "delivery_unknown": {"delivery_unknown"},
            "systemic": {"permanent_failure"},
        }
        if (
            event.state not in states[result.status.value]
            or event.previous_state != "submitting"
        ):
            raise ValueError
        return result
    except (ValueError, TypeError, KeyError, RecursionError):
        raise PermissionError("Family provider evidence is unavailable.") from None
