"""Web-side view of off-site backups: status lines and "Test access" requests.

The web process holds no Google key and no network egress, so it never talks
to Drive. It reads the outcomes the backup profile records, and queues access
checks that the Google Workspace credential installer completes.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.backup_drive import PROBE_WAIT, DriveFailure
from parishkit.stewardship.jobs.backup_models import (
    BackupDriveProbe,
    BackupRun,
    BackupUpload,
    failed_recent_set,
)
from parishkit.stewardship.storage import StaleRecordError

# A finished check (passed, failed or unanswered) is shown on the page for at
# most this long after it finished, and not at all once settings have been
# applied after it; a pending one shows until it finishes or PROBE_WAIT ends.
PROBE_SHOWN_FOR = timedelta(minutes=10)
# What a passed check says. The page keeps room for a notice of this length
# (.backup-check, stewardship-integrations.css, #4219).
ACCESS_CONFIRMED = _(
    "Access confirmed: a test file was written to the folder and removed again."
)


@dataclass(frozen=True)
class OffsiteStatus:
    """The newest off-site copy outcome, in plain language."""

    kind: str  # "uploaded", "waiting", "failed", "disabled" or "none"
    message: str
    at: datetime | None
    last_copy_at: datetime | None
    set_name: str | None
    # The folder the newest outcome is about, which the Administrator may
    # have changed since; None for "disabled" and "none".
    folder_id: str | None = None


def _newest_run_waits():
    """Whether the newest backup's set has no copy on record. The set's name
    tells it, which is the run's start: the web role may not read a digest, and
    an earlier set's copy may end after a later backup (``backup_health``)."""
    runs = BackupRun.objects.order_by("-completed_at")
    started = runs.values_list("started_at", flat=True).first()
    if started is None:
        return False
    name = started.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return not BackupUpload.objects.filter(state="uploaded", set_name=name).exists()


def offsite_status():
    """Describe the newest recorded copy and the newest successful one."""
    newest = BackupUpload.objects.order_by("-created_at").first()
    # The newest row usually is the last success; look further only if not.
    copied = (
        newest
        if newest is not None and newest.state == "uploaded"
        else BackupUpload.objects.filter(state="uploaded")
        .order_by("-created_at")
        .first()
    )
    last_copy_at = copied.created_at if copied else None
    set_name = copied.set_name if copied else None
    if newest is None:
        return OffsiteStatus(
            "none",
            _("No backup has been copied off-site yet."),
            None,
            None,
            None,
        )
    if newest.state == "uploaded" and (older := failed_recent_set()) is not None:
        # A later set is off-site but an older one in the copy's window
        # is not; the page must not read as all clear.
        return OffsiteStatus(
            "failed",
            _("A later backup was copied, but the backup %(set)s was not. %(reason)s")
            % {
                "set": older.set_name,
                "reason": DriveFailure(older.failure_kind).message,
            },
            older.created_at,
            last_copy_at,
            set_name,
            newest.folder_id,
        )
    if newest.state == "uploaded" and _newest_run_waits():
        # The newest outcome is an earlier backup's: a copy that was stopped,
        # or is still to come, leaves no outcome (#4116).
        return OffsiteStatus(
            "waiting",
            _(
                "The newest backup is not copied off-site yet. This usually takes a "
                "few minutes."
            ),
            None,
            last_copy_at,
            set_name,
            newest.folder_id,
        )
    if newest.state == "uploaded":
        return OffsiteStatus(
            "uploaded",
            _("The newest backup was copied to Google Drive."),
            newest.created_at,
            last_copy_at,
            set_name,
            newest.folder_id,
        )
    if newest.state == "disabled":
        return OffsiteStatus(
            "disabled",
            _("Off-site copies are turned off."),
            newest.created_at,
            last_copy_at,
            set_name,
        )
    return OffsiteStatus(
        "failed",
        DriveFailure(newest.failure_kind).message,
        newest.created_at,
        last_copy_at,
        set_name,
        newest.folder_id,
    )


@dataclass(frozen=True)
class ProbeStatus:
    """One Administrator's latest "Test access" result."""

    kind: str  # "pending", "succeeded", "failed" or "unanswered"
    message: str
    at: datetime
    # The link of the folder that was tested, so the page can show it and
    # keep it in the folder field for Save, and when the test was requested.
    folder_url: str = ""
    requested_at: datetime | None = None
    folder_id: str = ""
    # Whether the saved backup folder changed after this check was requested
    # (the Administrator saved a folder since testing).
    saved_after: bool = False


def folder_link(folder_id):
    """The canonical Google Drive link for one folder ID."""
    return f"https://drive.google.com/drive/folders/{folder_id}"


def latest_probe(actor_id, now):
    """The actor's newest access check while it is still worth showing, or None.

    Only the newest check counts: a new "Test access" replaces the previous
    result, and an older one never shows in its place. A pending check shows
    until it finishes or ``PROBE_WAIT`` ends. A finished one (passed, failed,
    or unanswered) shows for ``PROBE_SHOWN_FOR`` after it finished, and
    disappears once the tested folder has been saved as the backup folder
    after the test. Other configuration changes don't hide it.
    """
    row = (
        BackupDriveProbe.objects.filter(
            requested_by_id=actor_id,
            created_at__gte=now - PROBE_WAIT - PROBE_SHOWN_FOR,
        )
        .order_by("-created_at")
        .first()
    )
    if row is None:
        return None
    current, saved_after = saved_folder_since(row.created_at)
    if not _still_shown(row, now, saved_after and current == row.folder_id):
        return None
    folder_url = folder_link(row.folder_id)
    if row.state == "succeeded":
        return ProbeStatus(
            "succeeded",
            ACCESS_CONFIRMED,
            row.completed_at,
            folder_url,
            row.created_at,
            row.folder_id,
            saved_after,
        )
    # The installer never runs a check older than PROBE_WAIT, so a pending
    # one past it is final in all but its recorded close.
    if row.failure_kind == "unanswered" or (
        row.state == "pending" and now - row.created_at > PROBE_WAIT
    ):
        return ProbeStatus(
            "unanswered",
            DriveFailure("unanswered").message,
            row.created_at,
            folder_url,
            row.created_at,
            row.folder_id,
            saved_after,
        )
    if row.state == "failed":
        return ProbeStatus(
            "failed",
            DriveFailure(row.failure_kind).message,
            row.completed_at,
            folder_url,
            row.created_at,
            row.folder_id,
            saved_after,
        )
    return ProbeStatus(
        "pending",
        _("Checking access to the folder…"),
        row.created_at,
        folder_url,
        row.created_at,
        row.folder_id,
        saved_after,
    )


def _still_shown(row, now, saved):
    """Whether one check's result still belongs on the page (see latest_probe).

    ``saved`` means the tested folder was saved as the backup folder after
    the test was requested.
    """
    expired = now - row.created_at > PROBE_WAIT
    if row.state == "pending" and not expired:
        return True
    if saved:
        return False
    # An unanswered check, whether the installer closed it or not, ended when
    # PROBE_WAIT ran out; the others ended when they completed.
    if row.state == "pending" or row.failure_kind == "unanswered":
        finished = row.created_at + PROBE_WAIT
    else:
        finished = row.completed_at
    return now - finished <= PROBE_SHOWN_FOR


def _backup_folder(document):
    """The backup folder ID saved in one configuration document, or None."""
    from parishkit.stewardship.backup_drive import folder_id_from_url

    for record in document["sections"].get("integrations", []):
        if record["values"]["kind"] == "backup":
            try:
                return folder_id_from_url(record["values"]["settings"]["target"])
            except (ValueError, KeyError, TypeError):
                return None
    return None


def saved_folder_since(since):
    """Return ``(current_folder_id, changed)`` for the saved backup folder.

    ``changed`` says whether any configuration applied after ``since``
    changed the backup folder. It walks back only through the versions
    applied since then (a few minutes' worth), comparing each with its
    predecessor, so unrelated configuration changes don't count.
    """
    from .configuration_models import AppliedConfigurationVersion
    from .runtime_models import SystemConfiguration

    active = SystemConfiguration.objects.values_list(
        "active_configuration_id", flat=True
    ).first()
    version = (
        AppliedConfigurationVersion.objects.filter(pk=active)
        .only("created_at", "canonical_document", "predecessor_id")
        .first()
        if active
        else None
    )
    current = _backup_folder(version.canonical_document) if version else None
    folder = current
    while version is not None and version.created_at > since:
        previous = (
            AppliedConfigurationVersion.objects.filter(pk=version.predecessor_id)
            .only("created_at", "canonical_document", "predecessor_id")
            .first()
        )
        earlier = _backup_folder(previous.canonical_document) if previous else None
        if earlier != folder:
            return current, True
        version, folder = previous, earlier
    return current, False


def request_probe(actor_id, folder_id, subject):
    """Queue one access check; the Workspace installer completes it.

    The SQL guard refuses (23514) a check whose subject is not the applied
    delegated mailbox user. The page read that user from the configuration
    a moment before, so a refusal means another Administrator applied new
    Google Workspace settings in between: a stale page, reported as such
    ("reload before trying again") rather than as a generic failure. The
    table's other 23514 checks cannot fail from here: the folder ID was
    already parsed by ``folder_id_from_url``, and the ORM inserts a pending
    row. A new CHECK that could fail here needs its own mapping, or it
    would be misreported as a stale page.
    """
    try:
        with transaction.atomic():
            return BackupDriveProbe.objects.create(
                requested_by_id=actor_id, folder_id=folder_id, subject=subject
            )
    except IntegrityError as error:
        if getattr(error.__cause__, "sqlstate", None) == "23514":
            raise StaleRecordError(
                "The Google Workspace settings changed; reload the page."
            ) from None
        raise
