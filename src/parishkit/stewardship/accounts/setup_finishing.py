"""Plain-language "Finishing setup" steps from the finalization status facts.

After the Admin confirms setup, background owners finish it: each provider
credential's installer stages, tests and installs its file; the consuming
services pick up and acknowledge the new credentials themselves (#2228, the
server operator only when that is overdue); the config installer prepares
the configuration; the final parish data load runs; and the completion
transaction configures the system. This module turns the safe status facts
that ``finalization_status`` reads into one row per step, so the page can
say what is happening, what is waiting on a person, and what failed. It is
pure, so every state mapping is unit tested without a database.
"""

import hashlib
import json
from uuid import uuid4

from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.credential_runtime import PICKUP_OVERDUE_AFTER
from parishkit.stewardship.source.failure_notice import (
    CAUSE,
    NOT_CHANGED,
    REFERENCE,
    REFERENCE_CAUSE,
    SAMPLES,
)
from parishkit.stewardship.source.setup_final_tasks import MAX_MANUAL_RETRIES

from . import stages

TARGET_LABELS = {
    "parishsoft": _("Install the ParishSoft credential"),
    "google_workspace": _("Install the Google Workspace credential"),
    "slack": _("Install the Slack credential"),
}

# What each credential request state means to the Admin, in one short line,
# so the box's reserved forms (#1903) stay small and the row is no taller
# than it needs to be (#2145). While the services pick up an installed
# credential (#2228) the box is In progress and its only detail is the live
# count of acknowledged services (setup-finishing-step.html): nobody has to
# act. Only once that is overdue (PICKUP_OVERDUE_AFTER after the
# installation) does the box wait for the server operator, and the line above
# the boxes says what to ask (OPERATOR_REQUEST); the operator's fallback
# steps are in the runtime guide, not on the page.
CREDENTIAL_TEXT = {
    "missing": _("Waiting for the installer."),
    "staged": _("Queued to install."),
    "testing": _("Checking with the provider."),
    "installing": _("Installing on the server."),
    # Plain "", never _(""): gettext of an empty string is the catalog header.
    "pickup": "",
    "operator": "",
    "acknowledged": _("Installed and acknowledged."),
}

# Why a credential was not installed (#456 L2), keyed by its final state, or
# by its cleanup reason while the installer is still removing it. A provider
# rejection ("failed") is said per provider by ``failure_text``.
CREDENTIAL_FAILURES = {
    "expired": _(
        "The credential was not installed in time, so it was removed. Cancel "
        "this setup and start a new one. If it happens again, ask the server "
        "operator to check that the credential installers are running."
    ),
    "cancelled": _(
        "The credential installation was cancelled. Cancel this setup and "
        "start a new one."
    ),
}
# A refused ParishSoft key here may also be a good one for another
# organization: the installer records both as "failed" (#1495), and this page
# does not read which it was, so its words cover both. (On ParishSoft's
# settings page ``integration_credentials.FAILED`` means only the first.)
PARISHSOFT_REJECTED = _(
    "ParishSoft did not accept the key, or the key does not reach the chosen "
    "organization. Check the key, then try again."
)
FALLBACK_FAILURE = _(
    "The credential was not installed. Cancel this setup and start a new one."
)
# A failed step's box says only the word Failed and one short reason (#3420);
# the explanation and what to do are in the panel below the boxes
# (setup-finishing-failure.html). Each failure has its own reason, and every
# box reserves the reasons its step can show, so a failure resizes no box.
CREDENTIAL_REASONS = {
    "expired": _("Failed: it was not installed in time"),
    "cancelled": _("Failed: the installation was cancelled"),
}
# The short reason of a provider's refusal ("failed"), true for each cause the
# check can refuse for, so it never calls a good key bad: ParishSoft's also
# refuses a key for another organization, and Google's a mail relay that
# refuses this server (#2541). Slack's checks only the token.
REJECTED_REASONS = {
    "parishsoft": _("Failed: the key did not pass ParishSoft's check"),
    "google_workspace": _("Failed: the key or mail relay did not pass the check"),
    "slack": _("Failed: Slack did not accept the bot token"),
}
FALLBACK_REASON = _("Failed: the credential was not installed")

CHECKPOINT_FAILURES = {
    "stale_base": _(
        "The configuration changed after you confirmed setup, so it was not "
        "applied. Cancel this setup and start a new one."
    ),
    "invalid_candidate": _(
        "The configuration could not be validated, so it was not applied. "
        "Cancel this setup and ask the operator to check the service logs."
    ),
    "actor_unauthorized": _(
        "Your Administrator access could not be confirmed, so the configuration "
        "was not applied. Cancel this setup and start again."
    ),
}
CHECKPOINT_FALLBACK = _(
    "The configuration was not applied. Cancel this setup and start a new one."
)
CHECKPOINT_REASONS = {
    "stale_base": _("Failed: the configuration changed after you confirmed"),
    "invalid_candidate": _("Failed: the configuration could not be validated"),
    "actor_unauthorized": _("Failed: your access could not be confirmed"),
}
CHECKPOINT_FALLBACK_REASON = _("Failed: the configuration was not applied")

# What the Start the load step, the configuration step and the final load
# step say in each running state (#1916), each one short line (#2145). The
# queued Start the load box keeps the shared sentence every page that
# follows a ParishSoft load says (``stages.QUEUED``, UX conventions "Stage
# boxes").
START_TEXT = {
    "waiting": _("Starts after the configuration."),
    "active": stages.QUEUED,
    "done": _("The load started."),
}
CONFIGURATION_TEXT = {
    "waiting": _("Starts after the credentials are acknowledged."),
    "active": _("Preparing the configuration."),
    "done": _("Configuration prepared."),
}
SOURCE_TEXT = {
    "waiting": _("Starts after the configuration."),
    # The final load is queued and no worker has taken it yet.
    "queued": _("Waiting to start."),
    "active": _("Loading parish data."),
    "done": _("Parish data loaded."),
}
# The final load's words when it ended before any worker took it: Start the
# load then says it failed.
SOURCE_NOT_STARTED = _("The load did not start.")
# The final load's states in which it ended without loading anything.
SOURCE_ENDED = frozenset({"failed", "cancelled", "abandoned"})
# What the line above the boxes can say while setup runs (#3420), each as
# (the notice's tone, its words), at most one at a time (``_line``): what to
# ask the server operator once a pickup is overdue (#2228), why the final load
# waits to retry (#2911), or that Load again set it running (#2506). With
# nothing to say the line is empty. It reserves them all, so none moves the
# boxes below it (setup-finishing-status.html).
OPERATOR_REQUEST = _(
    "Taking longer than expected. Ask the server operator to check the "
    "worker and mail-dispatch services."
)
RUNNING_AGAIN = _("The final parish data load failed. It is running again.")
LINES = (
    ("warning", OPERATOR_REQUEST),
    ("warning", CAUSE),
    ("warning", REFERENCE_CAUSE),
    ("info", RUNNING_AGAIN),
)
# ParishSoft's data changed while it was being downloaded, on every
# automatic attempt (#2911): not unusable data, so its own words, with the
# count the failure's log entry recorded (``_attempts``).
CHANGED_COUNTED = _(
    "All {count} attempts failed; this happens while someone is editing "
    "ParishSoft, so try again once nobody is."
)
CHANGED_UNCOUNTED = _(
    "This happens while someone is editing ParishSoft, so try again once nobody is."
)
# A dangling reference on every automatic attempt (#2911): it can be
# passing, but a lasting one is a record in ParishSoft to correct first,
# which the operator's service logs name (System logs is closed during
# setup); the count as above.
REFERENCE_COUNTED = _(
    "All {count} attempts failed. This can happen briefly if someone adds a "
    "record during the download. If it keeps happening, a record in "
    "ParishSoft needs correcting (ask the operator: the service logs name it)."
)
REFERENCE_UNCOUNTED = _(
    "This can happen briefly if someone adds a record during the download. "
    "If it keeps happening, a record in ParishSoft needs correcting (ask the "
    "operator: the service logs name it)."
)
ATTEMPTS = {
    "shifted_scan": (CHANGED_COUNTED, CHANGED_UNCOUNTED),
    REFERENCE: (REFERENCE_COUNTED, REFERENCE_UNCOUNTED),
}
# A ParishSoft error answer's HTTP status: a refused key, or ParishSoft too
# busy or down to answer; any other status gets the generic words.
REFUSED_STATUSES = frozenset({401, 403})
BUSY_STATUSES = frozenset({429, 502, 503, 504})
# Why the final load failed, as (the box's short reason, the panel's
# sentence), which say the same thing: one pair for each closed failure word a
# load that failed for good can log (source.failures.classify_read_failure),
# and for a shifted read or a ParishSoft error answer one for each kind
# ``source_failure`` tells apart. A run that logged no word has its state's,
# or the last. A busy source lease and an unfinished configuration change
# (``lease_unavailable``, ``configuration_activating``, and the worker's
# ``configuration_busy``) have none: the load always retries those, so they
# never end it.
SOURCE_FAILURES = {
    "organization_mismatch": (
        _("Failed: the key does not reach the organization"),
        _("The saved ParishSoft key does not reach the chosen organization."),
    ),
    "invalid_payload": (
        _("Failed: the parish data could not be read"),
        _("ParishSoft sent parish data that could not be read."),
    ),
    "invalid_response": (
        _("Failed: ParishSoft's answer could not be read"),
        _("ParishSoft sent an answer that could not be read."),
    ),
    "incomplete_collection": (
        _("Failed: the parish data was incomplete"),
        _("ParishSoft sent incomplete parish data."),
    ),
    "destructive_change": (
        _("Failed: there was much less parish data than expected"),
        _("ParishSoft sent much less parish data than expected."),
    ),
    "shifted_scan": (_("Failed: ParishSoft's data changed during the load"), CAUSE),
    NOT_CHANGED: (
        _("Failed: many Members' contact details were missing"),
        _("Many Members' contact details were missing from ParishSoft's data."),
    ),
    REFERENCE: (
        _("Failed: a ParishSoft record points to a missing one"),
        REFERENCE_CAUSE,
    ),
    "provider_timeout": (
        _("Failed: ParishSoft did not answer in time"),
        _("ParishSoft did not answer in time."),
    ),
    "provider_unreachable": (
        _("Failed: ParishSoft could not be reached"),
        _("ParishSoft could not be reached."),
    ),
    "key_refused": (
        _("Failed: ParishSoft did not accept the key"),
        _("ParishSoft did not accept the saved key."),
    ),
    "busy": (
        _("Failed: ParishSoft was busy or unavailable"),
        _("ParishSoft was busy or unavailable."),
    ),
    "provider_status": (
        _("Failed: ParishSoft answered with an error"),
        _("ParishSoft answered with an error."),
    ),
    "scope_changed": (
        _("Failed: the configuration changed during the load"),
        _("The configuration changed while the final parish data load ran."),
    ),
    "credential_changed": (
        _("Failed: the ParishSoft key changed during the load"),
        _("The ParishSoft key changed while the final parish data load ran."),
    ),
    "credential_unreadable": (
        _("Failed: the saved ParishSoft key could not be read"),
        _("The saved ParishSoft key could not be read."),
    ),
    "cancelled": (
        _("Failed: the load was cancelled"),
        _("The final parish data load was cancelled."),
    ),
    "abandoned": (
        _("Failed: the load stopped before it finished"),
        _("The final parish data load stopped before it finished."),
    ),
    "failed": (
        _("Failed: the load did not finish"),
        _("The final parish data load did not finish."),
    ),
}
# The same pair for a final load that ended before any worker took it.
START_FAILURE = (
    _("Failed: the load did not start"),
    _("The final parish data load did not start."),
)
SOURCE_FAILED_NEXT = _(
    "Cancel this setup, then start a new setup. At its ParishSoft connection "
    "step, check the key and the organization, then check the parish data "
    "again before you finish. If it keeps failing, ask the operator to check "
    "the service logs for the failed final parish data load."
)
# Whether a failed final load's step offers Load again (#2506;
# setup_load_again.offer): it would be accepted, the setup already ran the
# load again as often as it may, or it would be refused for another reason
# (the prepared setup, its sign-in or its ParishSoft credential no longer
# holds, or SQL's predicate refuses for any cause). The last two keep the
# button in place, unavailable, with their reason after it (UX
# conventions, "Prerequisite gates"); the second's words fit every cause.
# An offered one says how many of its runs are used on the same line.
LOAD_AGAIN_READY = "ready"
LOAD_AGAIN_LIMIT = "limit"
LOAD_AGAIN_CHANGED = "changed"
# What a failed final load's step says to do while Load again is offered:
# Load again first, then the way back to the ParishSoft connection.
SOURCE_LOAD_AGAIN_NEXT = _(
    "Load again to run the final parish data load once more. If it keeps "
    "failing, cancel this setup, then start a new setup. At its ParishSoft "
    "connection step, check the key and the organization, then check the "
    "parish data again before you finish. If it still fails, ask the operator "
    "to check the service logs for the failed final parish data load."
)
LOAD_AGAIN_UNUSED = format_lazy(
    _("You can load again up to {limit} times."), limit=MAX_MANUAL_RETRIES
)
LOAD_AGAIN_USED = _("Load again has been used {count} of {limit} times.")
LOAD_AGAIN_UNAVAILABLE = {
    LOAD_AGAIN_LIMIT: format_lazy(
        _(
            "The final parish data load has already run again {count} times, "
            "the most one setup allows."
        ),
        count=MAX_MANUAL_RETRIES,
    ),
    # The explanation above already says to cancel and start a new setup.
    LOAD_AGAIN_CHANGED: _("This setup can no longer load again."),
}


def load_again_used(count):
    """How many of the runs Load again allows are used, as one line."""
    if not count:
        return LOAD_AGAIN_UNUSED
    return format_lazy(LOAD_AGAIN_USED, count=count, limit=MAX_MANUAL_RETRIES)


def source_failure(source):
    """Which of ``SOURCE_FAILURES`` ended the final load ``source``, as its key.

    ``source`` is the final load's status (``finalization_status``), whose
    ``failure``, ``failure_shift`` and ``failure_status`` are the closed
    failure word, the shifted read's check and the HTTP status its last
    failure logged, when it logged one. A shifted read is ParishSoft's data
    changing mid-download (#2911), except a contact list cut short
    (``failure_notice.NOT_CHANGED``), which can be a lasting change, and a
    dangling reference (``failure_notice.REFERENCE``). Without a word it is
    the state the load ended in, or "failed".
    """
    reason = source.get("failure")
    if reason == "shifted_scan" and source.get("failure_shift") in {
        NOT_CHANGED,
        REFERENCE,
    }:
        return source["failure_shift"]
    if reason == "provider_status":
        status = source.get("failure_status")
        if status in REFUSED_STATUSES:
            return "key_refused"
        if status in BUSY_STATUSES:
            return "busy"
    for key in (reason, source.get("state")):
        if key in SOURCE_FAILURES:
            return key
    return "failed"


def source_advice(source, *, offered=False):
    """What the panel says to do about a failed final load, after what happened.

    Load again first when the step offers it (``offered``, #2506). Data that
    changed mid-download, and a dangling reference, start with how many
    attempts failed and when to try again (#2911).
    """
    advice = SOURCE_LOAD_AGAIN_NEXT if offered else SOURCE_FAILED_NEXT
    words = ATTEMPTS.get(source_failure(source))
    if words is None:
        return advice
    return format_lazy("{} {}", _attempts(words, source), advice)


def _attempts(words, source):
    """How many attempts a shifted read failed, from its ``ATTEMPTS`` words.

    The count is the failed attempt the load's log entry recorded, which its
    Background task shows too (``failure_notice.changed_notice``), never a
    fixed limit: the final load's allowance counts held claims as well.
    Without a recorded count of two or more it is left out.
    """
    counted, uncounted = words
    count = source.get("failure_attempts")
    if type(count) is int and count > 1:
        return format_lazy(counted, count=count)
    return uncounted


# Stand-ins for the counts of a reserved form (#1903) that the step cannot
# show yet: an acknowledgement count of one digit (a deployment has a
# handful of credential consumers) and a final load as large as a big
# parish's. Both are assumptions: with ten or more credential consumers, or
# a final load of a million or more records, the shown form can be longer
# than its reserve, and that box grows once, when it first appears. No step
# shows its background task's reference: an IT administrator finishing
# setup has no use for the raw identifier, and the operator finds the one
# final load of the attempt in the service logs (#1969).
SAMPLE_COUNT = {"done": 8, "total": 8}
SAMPLE_PROGRESS = Percentage(888_888, 999_999)


def _failed_forms(reasons):
    """A step's failed forms, one for each of its short ``reasons``."""
    return tuple(("failed", "", {"status": reason}) for reason in reasons)


# Every form each step can take, as (state, text, extras), its failures
# included (#3420): a failure is one short line here, so reserving it keeps
# the boxes small and still, and its explanation goes in the panel below.
# Setup complete waits until the page shows its result instead of the boxes.
CREDENTIAL_FORMS = (
    ("waiting", CREDENTIAL_TEXT["missing"], {}),
    *(("active", CREDENTIAL_TEXT[s], {}) for s in ("staged", "testing", "installing")),
    ("active", CREDENTIAL_TEXT["pickup"], {"count": SAMPLE_COUNT}),
    ("operator", CREDENTIAL_TEXT["operator"], {"count": SAMPLE_COUNT}),
    ("done", CREDENTIAL_TEXT["acknowledged"], {}),
    *_failed_forms(
        (*REJECTED_REASONS.values(), *CREDENTIAL_REASONS.values(), FALLBACK_REASON)
    ),
)
STEP_FORMS = {
    "start": (
        *((state, words, {}) for state, words in START_TEXT.items()),
        *_failed_forms((START_FAILURE[0],)),
    ),
    "configuration": (
        *((state, words, {}) for state, words in CONFIGURATION_TEXT.items()),
        *_failed_forms((*CHECKPOINT_REASONS.values(), CHECKPOINT_FALLBACK_REASON)),
    ),
    "source": (
        ("waiting", SOURCE_TEXT["waiting"], {}),
        ("waiting", SOURCE_TEXT["queued"], {}),
        ("waiting", SOURCE_NOT_STARTED, {}),
        ("active", "", {"retry": SAMPLES["retrying"]}),
        (
            "active",
            SOURCE_TEXT["active"],
            {"progress": SAMPLE_PROGRESS},
        ),
        ("done", SOURCE_TEXT["done"], {}),
        *_failed_forms(reason for reason, _sentence in SOURCE_FAILURES.values()),
    ),
    "completed": (),
}
STATUS_LABELS = {
    "done": _("Done"),
    "active": _("In progress"),
    "waiting": _("Waiting"),
    "operator": _("Waiting for the server operator"),
    "failed": _("Failed"),
}


def _row(key, label, state, text):
    """One displayed step: its state drives the badge and the page summary."""
    return {
        "key": key,
        "label": label,
        "state": state,
        "status": STATUS_LABELS[state],
        "text": text,
    }


def _failed(key, label, reason, explanation, advice=None):
    """A failed step: its box says the short ``reason`` in the state's place,
    and the panel below the boxes the ``explanation`` (#3420).

    A failed final load's ``explanation`` is one sentence, what happened, and
    ``advice`` what to do, which follows Load again's button.
    """
    return _row(key, label, "failed", "") | {
        "status": reason,
        "explanation": explanation,
        "advice": advice,
    }


def _credential(target, item, now):
    """Map one credential request to a step row.

    For initial setup the request stays ``awaiting_ack`` after every consumer
    acknowledged it, until setup commits; the acknowledgement counts tell the
    pickup apart from the finished step. ``now`` is the database clock; an
    ``awaiting_ack`` request's ``updated_at`` is its installation instant,
    since the request is not written again until it leaves that state, and
    the pickup is overdue PICKUP_OVERDUE_AFTER later (#2228). The count
    stays live either way, so the box returns to done by itself.
    """
    label = TARGET_LABELS.get(target, target)
    if item is None:
        return _row(target, label, "waiting", CREDENTIAL_TEXT["missing"])
    state = item["request__state"]
    if state in {"staged", "testing", "installing"}:
        return _row(target, label, "active", CREDENTIAL_TEXT[state])
    if state == "awaiting_ack":
        if item["consumers"] and item["acknowledged"] >= item["consumers"]:
            return _row(target, label, "done", CREDENTIAL_TEXT["acknowledged"])
        if now - item["request__updated_at"] >= PICKUP_OVERDUE_AFTER:
            row = _row(target, label, "operator", CREDENTIAL_TEXT["operator"])
        else:
            row = _row(target, label, "active", CREDENTIAL_TEXT["pickup"])
        row["count"] = {"done": item["acknowledged"], "total": item["consumers"]}
        return row
    if state == "applied" or (
        state == "cleanup_pending" and item["request__cleanup_reason"] == "applied"
    ):
        return _row(target, label, "done", CREDENTIAL_TEXT["acknowledged"])
    reason = item["request__cleanup_reason"] if state == "cleanup_pending" else state
    return _failed(
        target,
        label,
        REJECTED_REASONS.get(target, FALLBACK_REASON)
        if reason == "failed"
        else CREDENTIAL_REASONS.get(reason, FALLBACK_REASON),
        failure_text(target, reason),
    )


def failure_text(target, reason):
    """Say why ``target``'s credential was not installed and what to do next.

    A provider rejection repeats what the integration's settings page says
    about a rejected key (``integration_credentials.FAILED``; ParishSoft's is
    PARISHSOFT_REJECTED here), so both pages name the same things to check;
    the provider's own error is never shown,
    because it can contain the key. Setup cannot take a corrected key once it
    is confirmed, so the shared advice's "try again" is spelled out as a new
    setup attempt.
    """
    if reason == "failed":
        from .integration_credentials import FAILED

        rejected = FAILED | {"parishsoft": PARISHSOFT_REJECTED}
        if target in rejected:
            return format_lazy(
                "{} {}",
                rejected[target],
                _("To try again, cancel this setup and start a new one."),
            )
    return CREDENTIAL_FAILURES.get(reason, FALLBACK_FAILURE)


def _start(source, completed):
    """The shared Start the load step ahead of the final load (#1916).

    In progress, with the waiting sentence every Start the load box says
    (``stages.QUEUED``), from the moment the final load is queued until a
    worker picks it up; Done from then on. A final load that ended before
    any worker took it fails here, rather than on the load's own step,
    which never began.
    """
    label = stages.START[1]
    if completed or (source and stages.picked_up(source.get("phase"))):
        return _row("start", label, "done", START_TEXT["done"])
    if source is None:
        return _row("start", label, "waiting", START_TEXT["waiting"])
    if source["state"] in SOURCE_ENDED:
        return _failed("start", label, *START_FAILURE, source_advice({}))
    return _row("start", label, "active", START_TEXT["active"])


def finishing(status, *, completed=False):
    """Return the step rows, the overall state and what the panel below shows.

    ``status`` is ``finalization_status`` output; ``completed`` says the
    system is configured. The overall state is "completed", "failed",
    "operator" (a credential's pickup is overdue, so the page asks for the
    server operator) or "working". A credential's
    installation request records the original sign-in instant, of any age
    (#1547).

    The line above the boxes is ``lines``: each of LINES, the one that
    matters now marked ``shown`` (``_line``); a failure shows none of them
    but the page-level error. The panel below the boxes (#3420,
    setup-finishing-failure.html) shows the failed steps (``failures``), that
    the setup has ended (``ended``: it was cancelled or ran out of time while
    the page was open), or that the final load is running again
    (``rerunning``: its words, and how many of Load again's runs are used,
    #2506).
    """
    installs = {item["target"]: item for item in status["credentials"]}
    targets = list(dict.fromkeys([*status["targets"], *installs]))
    rows = [
        _credential(target, installs.get(target), status["server_now"])
        for target in targets
    ]
    credentials_done = all(row["state"] == "done" for row in rows)

    checkpoint = status["checkpoint"]
    label = _("Apply the configuration")
    if checkpoint == "failed":
        rows.append(
            _failed(
                "configuration",
                label,
                CHECKPOINT_REASONS.get(
                    status["failure_code"], CHECKPOINT_FALLBACK_REASON
                ),
                CHECKPOINT_FAILURES.get(status["failure_code"], CHECKPOINT_FALLBACK),
            )
        )
    else:
        if status["prepared"] or completed:
            state = "done"
        elif credentials_done:
            state = "active"
        else:
            state = "waiting"
        rows.append(_row("configuration", label, state, CONFIGURATION_TEXT[state]))

    source = status["source"]
    rows.append(_start(source, completed))
    # Whether a worker has taken the final load: until then its own step has
    # not begun, and the Start the load step above says why.
    picked = bool(source) and stages.picked_up(source.get("phase"))
    label = _("Final parish data load")
    if completed or (source and source["state"] == "succeeded"):
        rows.append(_row("source", label, "done", SOURCE_TEXT["done"]))
    elif picked and source["state"] in SOURCE_ENDED:
        rows.append(_failed_load(label, source))
    elif picked and source.get("notice"):
        # Waiting to retry because ParishSoft's data changed mid-download
        # (#2911), or on a dangling reference: the box says which attempt
        # comes next and when, rather than "Loading parish data." with the
        # failed attempt's count, and the line above the boxes why.
        rows.append(_row("source", label, "active", ""))
        rows[-1]["retry"] = source["notice"]
    elif picked:
        rows.append(_row("source", label, "active", SOURCE_TEXT["active"]))
        rows[-1]["progress"] = source["progress"]
    elif source and source["state"] in SOURCE_ENDED:
        rows.append(_row("source", label, "waiting", SOURCE_NOT_STARTED))
    elif source:
        rows.append(_row("source", label, "waiting", SOURCE_TEXT["queued"]))
    else:
        rows.append(_row("source", label, "waiting", SOURCE_TEXT["waiting"]))

    rows.append(
        _row(
            "completed",
            _("Setup complete"),
            "done" if completed else "waiting",
            _("The system is configured.")
            if completed
            else _("Finishes after the final load."),
        )
    )

    for row in rows:
        row["reserve"] = reserve(row)
    final = next(row for row in rows if row["key"] == "source")
    runs = (source or {}).get("retry_sequence", 0)
    ended = status["attempt"].state == "expired"
    # An ended setup's steps are not explained: their advice is to cancel it.
    failures = [] if ended else [row for row in rows if row["state"] == "failed"]
    if completed:
        overall = "completed"
    elif ended or failures:
        overall = "failed"
    elif any(row["state"] == "operator" for row in rows):
        overall = "operator"
    else:
        overall = "working"
    rerunning = runs > 0 and overall not in {"completed", "failed"}
    line = None if overall == "failed" else _line(overall, final, rerunning)
    return {
        "steps": rows,
        "overall": overall,
        "failures": failures,
        "ended": ended,
        "lines": [
            {"tone": tone, "words": words, "shown": words is line}
            for tone, words in LINES
        ],
        "rerunning": {"words": RUNNING_AGAIN, "used": load_again_used(runs)}
        if rerunning
        else None,
        # The final load's changed-data retry (#2911), which the region's
        # announcement names, or None.
        "load_notice": final.get("retry"),
        "signature": signature(rows, overall, retry_sequence=runs),
    }


def _line(overall, final, rerunning):
    """The one of LINES' words that matters now, or None (#3420).

    What to ask the server operator first, since a person has to act; then
    why the final load (its step ``final``) waits to retry; then that Load
    again has it running.
    """
    if overall == "operator":
        return OPERATOR_REQUEST
    if final.get("retry"):
        return final["retry"].cause
    return RUNNING_AGAIN if rerunning else None


def _failed_load(label, source):
    """The final load's failed step (``source`` ended after a worker took it).

    It says what went wrong and what to do (``source_failure``,
    ``source_advice``) and carries Load again's state (#2506):
    ``load_again`` is None when the run did not fail for good (it was
    cancelled or abandoned). An offered step also carries the line after the
    button (how many of its runs are used, or why it is unavailable), the run
    to retry and a fresh request key for its form.
    """
    offered = source.get("load_again")
    row = _failed(
        "source",
        label,
        *SOURCE_FAILURES[source_failure(source)],
        source_advice(source, offered=offered == LOAD_AGAIN_READY),
    )
    row["load_again"] = offered
    if offered is not None:
        row["note"] = LOAD_AGAIN_UNAVAILABLE.get(offered) or load_again_used(
            source.get("retry_sequence", 0)
        )
        row["task_id"] = source["id"]
        row["request_key"] = uuid4()
    return row


def reserve(row):
    """Every form ``row``'s box can take, a failure included (#1903, #3420).

    The box draws each as an invisible ghost in its one grid cell
    (components/stage-boxes.html), so it is as tall as its longest form
    from the first poll and never grows or shrinks as the step moves on.
    The form the row shows is reserved too, with the stand-in counts: a
    shown final load with fewer records than the stand-in would otherwise
    shrink the box it was reserved in.
    """
    forms = STEP_FORMS.get(row["key"], CREDENTIAL_FORMS)
    return [
        _row(row["key"], row["label"], state, words) | extras
        for state, words, extras in forms
    ]


def signature(rows, overall, *, retry_sequence=0):
    """A short digest of what the page shows; polling reloads when it changes.

    ``retry_sequence`` is the final load's newest run's (Load again, #2506):
    a retry that fails again in the same way as the run before it shows the
    same rows, yet its page carries a new run to retry, so the digest
    changes with it.
    """
    shown = [
        [
            row["key"],
            row["state"],
            row.get("count"),
            str(row.get("progress", "")),
            # A changed-data retry's attempt and time (#2911), so the page
            # redraws when the next attempt is scheduled.
            str(row.get("retry", "")),
        ]
        for row in rows
    ]
    payload = json.dumps([shown, overall, retry_sequence], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]
