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
# installation) does the box wait for the server operator, saying what to
# ask; the operator's fallback steps are in the runtime guide, not on the
# page.
CREDENTIAL_TEXT = {
    "missing": _("Waiting for the installer."),
    "staged": _("Queued to install."),
    "testing": _("Checking with the provider."),
    "installing": _("Installing on the server."),
    # Plain "", never _(""): gettext of an empty string is the catalog header.
    "pickup": "",
    "operator": _(
        "Taking longer than expected. Ask the server operator to check the "
        "worker and mail-dispatch services."
    ),
    "acknowledged": _("Installed and acknowledged."),
}

# Why a credential was not installed (#456 L2), keyed by its final state, or
# by its cleanup reason while the installer is still removing it. A provider
# rejection ("failed") is said per provider by ``rejected``.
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
FALLBACK_FAILURE = _(
    "The credential was not installed. Cancel this setup and start a new one."
)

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

# What the Start the load step, the configuration step and the final load
# step say in each running state (#1916), each one short line (#2145). The
# queued Start the load box keeps the shared sentence every queued job
# says (``stages.QUEUED``, UX conventions "Stage boxes").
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
    # Waiting to retry because ParishSoft's data changed while it was
    # downloaded (#2911): the cause, then "Trying again (attempt n of m) at
    # <time>." (setup-finishing-step.html, from the row's ``retry``).
    "changed": CAUSE,
    # The same wait after a dangling reference (#2911): its own cause.
    "reference": REFERENCE_CAUSE,
    "done": _("Parish data loaded."),
}
# The final load's states in which it ended without loading anything.
SOURCE_ENDED = frozenset({"failed", "cancelled", "abandoned"})
# A failed final load, the only full ParishSoft load of setup since #2201,
# says which kind of problem stopped it, from the closed failure word the
# load logged (source.failures.classify_read_failure), and then the way back
# to the ParishSoft connection (admin-portal spec "A final load that fails").
SOURCE_FAILURES = {
    "key": _(
        "ParishSoft did not accept the saved key, or the key no longer reaches "
        "the chosen organization."
    ),
    "data": _(
        "ParishSoft's parish data could not be used: it was incomplete or "
        "unreadable, or much smaller than expected."
    ),
    "slow": _("ParishSoft did not answer in time."),
}
# ParishSoft's data changed while it was being downloaded, on every
# automatic attempt (#2911): not unusable data, so its own words, with the
# count the failure's log entry recorded (``changed_failure``).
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
SOURCE_FAILURE_KINDS = {
    "organization_mismatch": "key",
    "invalid_payload": "data",
    "incomplete_collection": "data",
    "invalid_response": "data",
    "destructive_change": "data",
    "shifted_scan": "changed",
    "provider_timeout": "slow",
    "provider_unreachable": "slow",
}
# A ParishSoft error answer's HTTP status: a refused key, or ParishSoft too
# busy or down to answer; any other status gets the generic words.
REFUSED_STATUSES = frozenset({401, 403})
BUSY_STATUSES = frozenset({429, 502, 503, 504})
SOURCE_FAILED = _("The final parish data load did not finish.")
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
LOAD_AGAIN_UNAVAILABLE = {
    LOAD_AGAIN_LIMIT: format_lazy(
        _(
            "The final parish data load has already run again {count} times, "
            "the most one setup allows."
        ),
        count=MAX_MANUAL_RETRIES,
    ),
    # The step text above already says to cancel and start a new setup.
    LOAD_AGAIN_CHANGED: _("This setup can no longer load again."),
}


def source_failed(source, *, offered=False):
    """What a failed final load's step says: what went wrong, then what to do.

    ``source`` is the final load's status (``finalization_status``), whose
    ``failure`` and ``failure_status`` are the closed failure word and HTTP
    status its last failure logged, when it logged one. A refused key (HTTP
    401 or 403) counts as the key's problem, and a busy or down ParishSoft
    (429, 502, 503 or 504) as ParishSoft not answering in time; any other
    status gets the generic words. A shifted read is ParishSoft's data
    changing mid-download (#2911), except a contact list cut short
    (``failure_shift``, ``failure_notice.NOT_CHANGED``), which can be a
    lasting change and keeps the unusable-data words, and a dangling
    reference (``failure_notice.REFERENCE``), which has its own. What to do
    starts with Load again when the step offers it (``offered``, #2506).
    """
    failure = (source or {}).get("failure")
    kind = SOURCE_FAILURE_KINDS.get(failure)
    if kind == "changed" and source.get("failure_shift") == NOT_CHANGED:
        kind = "data"
    if failure == "provider_status":
        status = source.get("failure_status")
        kind = (
            "key"
            if status in REFUSED_STATUSES
            else "slow"
            if status in BUSY_STATUSES
            else None
        )
    if kind == "changed":
        return _failure_text(
            changed_failure(
                source.get("failure_attempts"),
                reference=source.get("failure_shift") == REFERENCE,
            ),
            offered,
        )
    return _failure_text(SOURCE_FAILURES.get(kind, SOURCE_FAILED), offered)


def changed_failure(attempts, *, reference=False):
    """A final load that failed on a shifted read: the cause, then how many
    attempts failed.

    ``attempts`` is the failed attempt the load's log entry recorded, the
    count its Background task shows too (``failure_notice.changed_notice``),
    never a fixed limit: the final load's allowance counts held claims as
    well. Without a recorded count of two or more the count is left out.
    ``reference`` gives a dangling reference's words (#2911).
    """
    cause, counted, uncounted = (
        (REFERENCE_CAUSE, REFERENCE_COUNTED, REFERENCE_UNCOUNTED)
        if reference
        else (CAUSE, CHANGED_COUNTED, CHANGED_UNCOUNTED)
    )
    if type(attempts) is int and attempts > 1:
        return format_lazy("{} {}", cause, format_lazy(counted, count=attempts))
    return format_lazy("{} {}", cause, uncounted)


def _failure_text(what, offered):
    """A failed final load's words: ``what`` went wrong, then what to do."""
    advice = SOURCE_LOAD_AGAIN_NEXT if offered else SOURCE_FAILED_NEXT
    return format_lazy("{} {}", what, advice)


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
# Every form each step can take while the page still updates itself, as
# (state, text, extras): a failure is left out, since it stops the updates
# and brings its notice above the boxes, and a box reserved for a long
# failure would stand tall the whole time setup runs. Setup complete
# waits until the page shows its result instead of the boxes. "The load
# did not start." is a failure's text too, so it needs no reserve.
CREDENTIAL_FORMS = (
    ("waiting", CREDENTIAL_TEXT["missing"], {}),
    *(("active", CREDENTIAL_TEXT[s], {}) for s in ("staged", "testing", "installing")),
    ("active", CREDENTIAL_TEXT["pickup"], {"count": SAMPLE_COUNT}),
    ("operator", CREDENTIAL_TEXT["operator"], {"count": SAMPLE_COUNT}),
    ("done", CREDENTIAL_TEXT["acknowledged"], {}),
)
RUNNING_FORMS = {
    "start": tuple((state, words, {}) for state, words in START_TEXT.items()),
    "configuration": tuple(
        (state, words, {}) for state, words in CONFIGURATION_TEXT.items()
    ),
    "source": (
        ("waiting", SOURCE_TEXT["waiting"], {}),
        ("waiting", SOURCE_TEXT["queued"], {}),
        ("active", SOURCE_TEXT["changed"], {"retry": SAMPLES["retrying"]}),
        ("active", SOURCE_TEXT["reference"], {"retry": SAMPLES["retrying"]}),
        (
            "active",
            SOURCE_TEXT["active"],
            {"progress": SAMPLE_PROGRESS},
        ),
        ("done", SOURCE_TEXT["done"], {}),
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
    return _row(target, label, "failed", failure_text(target, reason))


def failure_text(target, reason):
    """Say why ``target``'s credential was not installed and what to do next.

    A provider rejection repeats what the integration's settings page says
    about a rejected key (``integration_credentials.FAILED``), so both pages
    name the same things to check; the provider's own error is never shown,
    because it can contain the key. Setup cannot take a corrected key once it
    is confirmed, so the shared advice's "try again" is spelled out as a new
    setup attempt.
    """
    if reason == "failed":
        from .integration_credentials import FAILED

        if target in FAILED:
            return format_lazy(
                "{} {}",
                FAILED[target],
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
        return _row("start", label, "failed", source_failed(source))
    return _row("start", label, "active", START_TEXT["active"])


def finishing(status, *, completed=False):
    """Return the step rows, the overall state and any failure explanation.

    ``status`` is ``finalization_status`` output; ``completed`` says the
    system is configured. The overall state is "completed", "failed",
    "operator" (a credential's pickup is overdue, so the page asks for the
    server operator) or "working". A credential's
    installation request records the original sign-in instant, of any age
    (#1547). ``retried`` says the final load has run again (Load again,
    #2506) and setup is not complete: the page then keeps the line above
    the boxes and their natural row heights, so nothing moves.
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
            _row(
                "configuration",
                label,
                "failed",
                CHECKPOINT_FAILURES.get(
                    status["failure_code"], _("The configuration was not applied.")
                ),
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
        # (#2911), or on a dangling reference (the notice's own cause, which
        # SOURCE_TEXT holds for the box's reserve): say so, and which
        # attempt comes next and when, rather than "Loading parish data."
        # with the failed attempt's count.
        rows.append(_row("source", label, "active", source["notice"].cause))
        rows[-1]["retry"] = source["notice"]
    elif picked:
        rows.append(_row("source", label, "active", SOURCE_TEXT["active"]))
        rows[-1]["progress"] = source["progress"]
    elif source and source["state"] in SOURCE_ENDED:
        rows.append(_row("source", label, "waiting", _("The load did not start.")))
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
    # Once Load again is offered or has run (#2506), the final load's box
    # also reserves every failure it can show with Load again, so neither
    # Load again nor a new failure resizes it. A Load again's step that has
    # not failed takes focus once the button's answer is swapped in.
    retried = bool(source and source.get("retry_sequence")) and not completed
    final = next(row for row in rows if row["key"] == "source")
    if retried or final.get("load_again"):
        final["reserve"].extend(_load_again_forms(label))
    if retried and final["state"] != "failed":
        final["focus"] = True
    if completed:
        overall = "completed"
    elif status["attempt"].state == "expired" or any(
        row["state"] == "failed" for row in rows
    ):
        overall = "failed"
    elif any(row["state"] == "operator" for row in rows):
        overall = "operator"
    else:
        overall = "working"
    return {
        "steps": rows,
        "overall": overall,
        "retried": retried,
        # The line above the boxes is reserved for the failure notice and
        # the "running again" sentence alike once Load again is in play.
        "notice_slot": retried or bool(final.get("load_again")),
        # The final load's changed-data retry (#2911), which the region's
        # announcement names, or None.
        "load_notice": final.get("retry"),
        "signature": signature(
            rows, overall, retry_sequence=(source or {}).get("retry_sequence", 0)
        ),
    }


def _failed_load(label, source):
    """The final load's failed step (``source`` ended after a worker took it).

    It says what went wrong and what to do (``source_failed``) and carries
    Load again's state (#2506, ``_load_again``): ``load_again`` is None when
    the run did not fail for good (it was cancelled or abandoned), and an
    offered step also carries the run to retry and a fresh request key for
    its form.
    """
    offered = source.get("load_again")
    row = _load_again(
        _row(
            "source",
            label,
            "failed",
            source_failed(source, offered=offered == LOAD_AGAIN_READY),
        ),
        offered,
    )
    if offered is not None:
        row["task_id"] = source["id"]
        row["request_key"] = uuid4()
    return row


def _load_again(row, offered):
    """``row`` with Load again's state ``offered`` and its unavailable reason."""
    row["load_again"] = offered
    row["reason"] = LOAD_AGAIN_UNAVAILABLE.get(offered, "")
    return row


def _load_again_forms(label):
    """Every form the final load's failed step can take with Load again.

    Each failure's words (a shifted read's with the stand-in count of
    ``failure_notice.SAMPLES``) with each of Load again's states, drawn as
    invisible ghosts (``reserve``) with their button and reason, so the
    box keeps its height when Load again turns it back to running, and
    when the new run fails in another way (#2506).
    """
    return [
        _load_again(
            _row(
                "source",
                label,
                "failed",
                _failure_text(what, offered == LOAD_AGAIN_READY),
            ),
            offered,
        )
        for what in (
            *SOURCE_FAILURES.values(),
            # A shifted read's words with the most attempts a read gets,
            # and a dangling reference's (#2911).
            changed_failure(SAMPLES["failed"].attempts),
            changed_failure(SAMPLES["failed"].attempts, reference=True),
            SOURCE_FAILED,
        )
        for offered in (LOAD_AGAIN_READY, LOAD_AGAIN_LIMIT, LOAD_AGAIN_CHANGED)
    ]


def reserve(row):
    """Every form ``row``'s box can take while setup runs (#1903).

    The box draws each as an invisible ghost in its one grid cell
    (components/stage-boxes.html), so it is as tall as its longest running
    form from the first poll and never grows or shrinks as the step moves
    on. The form the row shows is reserved too, with the stand-in counts:
    a shown final load with fewer records than the stand-in would
    otherwise shrink the box it was reserved in.
    """
    forms = RUNNING_FORMS.get(row["key"], CREDENTIAL_FORMS)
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
