"""The scheduler notices when the required backup is overdue, and when it is not.

The operations specification makes a day without a successful backup CRITICAL.
The v1 backup runs outside the application, so the only evidence is the row
each completed run records; the scheduler's operational collection compares
the newest one with the clock. A deployment that has never backed up is held
to the rule only once it is in Production, so a Testing install does not page
its operators before the operator has set the nightly backup up; once one
backup exists, the rule applies in every mode.
"""

from datetime import timedelta

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.work_locks import require_work_order

from .backup_models import BackupRun, BackupUpload, failed_recent_set
from .operational_content import IncidentKind, IncidentLevel
from .operational_models import OperationalIncident
from .operational_sources import configured_policy
from .operational_storage import record_observation, record_recovery
from .ownership import database_now

# The specification's window: a successful backup is required every 24 hours.
REQUIRED_WITHIN = timedelta(hours=24)
# A backup whose key differs from the backup before it keeps the key-change
# incident open this long, so a change is seen even if several backups ran
# with the new key before the collector looked (for example while the
# scheduler was stopped for a deploy).
KEY_CHANGE_WINDOW = timedelta(days=2)
# A completed backup's off-site copy must record an outcome within this long.
# The whole copy stops within five minutes after four hours
# (backup_offsite.COPY_SECONDS and backup_drive.UPLOAD_SECONDS), so a longer
# silence means it was killed or lost its database connection.
OFFSITE_GRACE = timedelta(hours=6)


def needs_backup_observation():
    """Wake idle collection when a backup is overdue or its episode is open.

    Nothing else produces this incident, so an idle deployment must notice
    the first overdue night itself; both reads are single rows under the
    collector's work order.
    """
    return (
        OperationalIncident.objects.filter(
            kind__in=[
                IncidentKind.BACKUP_RPO_BREACH,
                IncidentKind.BACKUP_OFFSITE_FAILED,
                IncidentKind.BACKUP_KEY_CHANGED,
                IncidentKind.BACKUP_KEY_UNUSABLE,
            ],
            resolved_at__isnull=True,
        ).exists()
        or backup_overdue(database_now())
        or offsite_failing()
        or key_changed()
    )


def production_mode():
    """Whether the deployment's runtime row says Production."""
    mode = SystemConfiguration.objects.values_list("mode", flat=True).first()
    return mode == "production"


def backup_overdue(instant):
    """True when the rule applies and no backup completed within the window."""
    latest = (
        BackupRun.objects.order_by("-completed_at")
        .values_list("completed_at", flat=True)
        .first()
    )
    if latest is None:
        return production_mode()
    return instant - latest > REQUIRED_WITHIN


def configured_keys(before):
    """Fingerprints of every backup key applied in the portal before ``before``.

    A key an Administrator set on the **Backup encryption key** page (#198)
    was proved against its private key before it could be applied, so a
    backup that switched to it is a deliberate rotation. Each applied
    configuration version carries its own copy of the record, so the keys
    are read distinct; the set is small and read only when a change is seen.
    """
    from parishkit.stewardship.accounts.configuration_models import (
        AppliedIntegration,
    )
    from parishkit.stewardship.accounts.runtime_models import (
        ConfigurationActivation,
    )
    from parishkit.stewardship.backup_sealing import SealError, parse_stored_key

    activated = ConfigurationActivation.objects.filter(created_at__lte=before).values(
        "configuration_id"
    )
    keys = set()
    for text in (
        AppliedIntegration.objects.filter(
            kind="backup_key", configuration_id__in=activated
        )
        .values_list("settings__public_key", flat=True)
        .distinct()
    ):
        try:
            keys.add(parse_stored_key(text).fingerprint)
        except SealError:
            continue
    return keys


def key_opened(since):
    """Whether an Administrator confirmed a change whose backup completed at ``since``.

    The **Backup encryption key** page's "I opened the newest backup with
    the kept private key" records a ``backup_key_opened`` audit event whose
    subject is that newest backup's row (#2637). It covers every change
    whose backup completed no later than the opened backup, whatever key
    each change switched to: the key in use then opens with the kept key,
    so an earlier, intermediate key (A to X to P, confirmed at P) no longer
    matters. A later change, to any key or back to an older one, completed
    after every backup that was newest when it was confirmed, so it is
    never covered. One small read, made only when a change is seen.
    """
    from parishkit.stewardship.audit.models import AuditEvent
    from parishkit.stewardship.audit.schemas import Action

    opened = AuditEvent.objects.filter(event_type=Action.BACKUP_KEY_OPENED).values(
        "subject_id"
    )
    return BackupRun.objects.filter(id__in=opened, completed_at__gte=since).exists()


def key_changed(instant=None):
    """True when a backup in the last ``KEY_CHANGE_WINDOW`` changed the key."""
    return key_change(instant) is not None


def key_change(instant=None, *, after=None):
    """How a backup in the last ``KEY_CHANGE_WINDOW`` changed the key, or None.

    Returns "unexpected" when any change was not made in the portal, else
    "portal" when every change was, and None when no backup changed the key.

    Every backup still succeeds and stays green with a replaced ``backup_data``
    file, or a public key that is not the kept private key's pair; only a
    restore would notice (#305 M4). A change is legitimate only when the
    operator installed a new key on purpose, so it raises a CRITICAL incident
    for them to confirm by opening a set with the kept key. A change to a key
    an Administrator applied in the portal before that backup completed
    (``configured_keys``) was also announced to every Administrator as a
    security event, so it opens the incident as a WARNING instead. That
    sends nothing by itself, but like any WARNING episode it escalates to
    CRITICAL (and is routed) after the escalation window, since the episode
    stays open for ``KEY_CHANGE_WINDOW``: a reminder to open the new backup
    with the new key, not an immediate page.

    Each backup completed within the window is compared with the one before
    it (the run just before the window included), in completion order with
    the row ID as a tiebreaker. The incident therefore stays open for the
    window after a change and is not missed when later backups used the new
    key before this check ran. Resolving says only that no backup in the
    window changed the key, not that anyone confirmed the kept key opens
    them. A few small row reads, and a few more per change.

    A change an Administrator has confirmed (``key_opened``: a backup made
    at or after the change was opened with the kept private key) no longer
    counts, so the incident resolves at the next collection instead of at
    the window's end, and is not opened again for that change (#2637).
    With ``after``, only changes whose backup
    completed later than it count: ``observe_backup_health`` asks for the
    changes made since the open episode was announced.
    """
    instant = database_now() if instant is None else instant
    since = instant - KEY_CHANGE_WINDOW
    runs = BackupRun.objects.order_by("-completed_at", "-id")
    recent = list(
        runs.filter(completed_at__gte=since).values_list(
            "recipient_fingerprint", "completed_at"
        )
    )
    if not recent:
        return None
    before = (
        runs.filter(completed_at__lt=since)
        .values_list("recipient_fingerprint", "completed_at")
        .first()
    )
    keys = recent + ([before] if before is not None else [])
    # Changes are rare (normally none), so each one reads the keys applied
    # before its own backup completed.
    changes = [
        newer[0] in configured_keys(newer[1])
        for newer, older in zip(keys, keys[1:], strict=False)
        if newer[0] != older[0]
        and (after is None or newer[1] > after)
        and not key_opened(newer[1])
    ]
    if not changes:
        return None
    return "portal" if all(changes) else "unexpected"


def destination_configured_since():
    """When the active configuration naming a Drive folder was activated, or None.

    ``None`` means off-site copies are off now. A saved folder link that no
    longer parses still counts as configured: every copy then fails before
    it can record an outcome, which is exactly the silence to alert on.
    """
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts.runtime_models import ConfigurationActivation
    from parishkit.stewardship.backup_offsite import destination_from

    active = SystemConfiguration.objects.values_list(
        "active_configuration_id", flat=True
    ).first()
    # Every active configuration has exactly one activation row, written in
    # the same transaction that made it active.
    row = (
        ConfigurationActivation.objects.filter(configuration_id=active)
        .values_list("created_at", "configuration__canonical_document")
        .first()
        if active is not None
        else None
    )
    if row is None:
        return None
    try:
        configured = destination_from(row[1]) is not None
    except ConfigError:
        configured = True
    return row[0] if configured else None


def offsite_failing(instant=None):
    """True while off-site copies are failing, or have silently stopped.

    The backup profile records one outcome per attempted set, and "disabled"
    when the destination is removed, so an old failure stops counting once a
    later copy of that set succeeds, the set leaves the copy's catch-up
    window (``failed_recent_set``), or copies are turned off. A copy that is killed, or
    loses its database connection, before recording anything leaves no row
    for its set: so the newest backup counts as failing when it completed
    more than ``OFFSITE_GRACE`` ago and no outcome names its set. Keying on
    the set, not on timestamps, also catches a catch-up run that copied an
    older set and was then killed during the newest one.

    With no outcome yet, or "disabled" as the newest one, the destination
    was just configured for the first time or turned back on. Every copy
    since may have died silently, so the same rule applies to a backup that
    completed after the configuration naming the folder was activated; one
    taken before that had copies off and is not expected on Drive. The
    configuration document is read only once a backup is silent past the
    grace, so an idle collector's check stays a few small row reads.
    """
    newest = (
        BackupUpload.objects.order_by("-created_at")
        .values_list("state", flat=True)
        .first()
    )
    # A failed older set counts too, while copies are on: its newer sets'
    # successes do not put it off-site.
    if newest == "failed" or (newest == "uploaded" and failed_recent_set()):
        return True
    latest_run = (
        BackupRun.objects.order_by("-completed_at")
        .values_list("completed_at", "manifest_digest")
        .first()
    )
    if latest_run is None:
        return False
    instant = database_now() if instant is None else instant
    if (
        instant - latest_run[0] <= OFFSITE_GRACE
        or BackupUpload.objects.filter(manifest_digest=latest_run[1]).exists()
    ):
        return False
    if newest is None or newest == "disabled":
        since = destination_configured_since()
        return since is not None and latest_run[0] >= since
    return True


def _log_key_change():
    """Explain a newly opened key-change episode in the System log.

    The alert tells Administrators to read the log, but the backup login may
    only append timeout entries there, so the change itself (logged by the
    backup run) never reaches it. One entry per episode, on the reviewed
    ``configuration_digest_mismatch`` event with outcome ``changed``, which
    the System logs page describes in plain words (``log_descriptions``).
    The fingerprints are not in it: the log's context admits only full
    SHA-256 fingerprints; each backup's own output and its row name its key.
    """
    from parishkit.stewardship.audit.schemas import ContextKind, Outcome
    from parishkit.stewardship.audit.services import operational
    from parishkit.stewardship.observability import Event

    operational(
        Event.CONFIG_MISMATCH,
        level="WARNING",
        schema=ContextKind.EXCEPTION,
        context={"outcome": Outcome.CHANGED},
    )


def end_key_unusable():
    """End ``backup_key_unusable`` once a backup has finished since the refusal.

    The backup worker's own entry opens it (``record_key_unusable``). The
    entry's time counts, not when it was taken in, as on System health's Backups
    tile (``system_health._key_unusable``): a backup that finished before a slow
    intake still ends it.
    """
    from parishkit.stewardship.audit.models import OperationalLog
    from parishkit.stewardship.observability import Event

    kind = IncidentKind.BACKUP_KEY_UNUSABLE
    if not OperationalIncident.objects.filter(
        kind=kind, resolved_at__isnull=True
    ).exists():
        return
    refused = (
        OperationalLog.objects.filter(level="CRITICAL", event=Event.BACKUP_KEY_UNUSABLE)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    finished = BackupRun.objects.all()
    if refused is not None:
        finished = finished.filter(completed_at__gte=refused)
    if finished.exists():
        # Not one last seen later than now: the clock ran ahead, and was put back.
        record_recovery(kind, healthy_since=database_now())


def observe_backup_health():
    """Open or resolve the backup episodes from the newest recorded runs."""
    require_work_order()
    if backup_overdue(database_now()):
        record_observation(
            IncidentKind.BACKUP_RPO_BREACH,
            IncidentLevel.CRITICAL,
            policy=configured_policy(),
        )
    else:
        record_recovery(IncidentKind.BACKUP_RPO_BREACH)
    if offsite_failing():
        record_observation(
            IncidentKind.BACKUP_OFFSITE_FAILED,
            IncidentLevel.CRITICAL,
            policy=configured_policy(),
        )
    else:
        record_recovery(IncidentKind.BACKUP_OFFSITE_FAILED)
    change = key_change()
    if change is not None:
        # Each key change is announced once (#2637): the episode sends only
        # its opening (or escalation) notice, so a further change made after
        # the open episode was first seen resolves it, silently, and opens a
        # new one that announces the new change. The new episode opens at
        # the level every change still counting calls for, the level each
        # later collection observes, so it is not escalated minutes later:
        # an earlier unexpected change nobody confirmed keeps it CRITICAL.
        # This relies on the change that opened the episode having
        # completed no later than its first_seen. It holds: completed_at is
        # the backup's insert transaction's start, and first_seen is taken
        # by a later statement, after the collection read the committed row.
        opened = (
            OperationalIncident.objects.filter(
                kind=IncidentKind.BACKUP_KEY_CHANGED, resolved_at__isnull=True
            )
            .values_list("first_seen", flat=True)
            .first()
        )
        if opened is not None and key_change(after=opened) is not None:
            record_recovery(IncidentKind.BACKUP_KEY_CHANGED)
        episode = record_observation(
            IncidentKind.BACKUP_KEY_CHANGED,
            IncidentLevel.CRITICAL if change == "unexpected" else IncidentLevel.WARNING,
            policy=configured_policy(),
        )
        if episode.occurrences == 1:
            _log_key_change()
    else:
        record_recovery(IncidentKind.BACKUP_KEY_CHANGED)
    end_key_unusable()
