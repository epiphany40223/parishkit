"""Integrations and an integration's settings in the states the other
fixtures leave out (#3074).

The list with every integration, ParishSoft with every part its page can
draw at once (a key in use, the full refresh's status, a key that reaches
several organizations, the key field and the schedule as rules), Off-site
backups whose check and copy failed, whose check got no answer with copies
turned off, and whose check of the saved folder runs with no copy yet, and
Google Workspace mail with its multi-line key. Each is the real template,
drawn as its view draws it.
"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.integration_credentials import CredentialSummary
from parishkit.stewardship.accounts.integration_forms import (
    LABELS,
    InlineCredentialForm,
    IntegrationForm,
)
from parishkit.stewardship.accounts.integration_views import STATE_LABELS
from parishkit.stewardship.backup_drive import DriveFailure
from parishkit.stewardship.help import rendering
from parishkit.stewardship.source.refresh_status import FullRefreshStatus

from .refresh_schedule_components import ORGANIZATION, PRODUCTION, _schedule

LIST = "/integrations-all"
# The list with every state it can show (#3419).
LIST_STATES = "/integrations-states"
# The list with every place that explains Needs attention (#3419).
LIST_REASONS = "/integrations-reasons"
PARISHSOFT = "/integration-parishsoft-full"
BACKUP_FAILED = "/integration-backup-failed"
GOOGLE = "/integration-google"
# Off-site backups whose check got no answer and whose copies are turned off,
# and one whose check of the saved folder still runs, with no copy yet.
BACKUP_UNANSWERED = "/integration-backup-unanswered"
BACKUP_CHECKING = "/integration-backup-checking"
BACKUP_CHECKING_STATUS = "/integration-backup-checking/status"
FOLDER = "https://drive.google.com/drive/folders/synthetic-folder"
REQUEST = UUID("30740000-0000-4000-8000-000000000005")
# The list, ParishSoft's settings and Google Workspace mail's drawn with
# their Help control, as a page whose panel went into its topic (#3196).
HELP_LIST = "/page-help/integrations"
HELP_PARISHSOFT = "/page-help/integration-parishsoft"
HELP_GOOGLE = "/page-help/integration-google"
# Each integration, set up or not, as integration_list gives them: every
# kind of row the list draws.
SET_UP = {"parishsoft", "google_workspace", "backup"}
# Each integration's state on LIST, and on LIST_STATES, where each state is
# drawn at least once.
STATES = {
    "parishsoft": "configured",
    "google_workspace": "configured",
    "email": "unset",
    "slack": "unset",
    "backup": "configured",
    "backup_key": "installed",
}
ALL_STATES = STATES | {
    "google_workspace": "attention",
    "slack": "unknown",
    "backup": "unused",
}
# The links integration_views.attention_reasons gives, one of each.
REASONS = {
    "parishsoft": ("/admin/system/health/#health-source", "Check it on System health"),
    "google_workspace": (
        "/admin/system/health/#health-mail",
        "Check it on System health",
    ),
    "slack": (
        f"/admin/system/background/{UUID(int=3419)}/",
        "Check it in Background work",
    ),
    "backup": ("/admin/system/integrations/backup/", "Check it on its page"),
    "backup_key": ("/admin/", "Check it on Home"),
}


def components(context, admin, now):
    """Every page above, keyed by its path."""

    def helped(slug):
        """The Admin chrome with the Help control that opens ``slug``."""
        return admin | {"page_help": rendering.topic_url(slug)}

    def settings(target, form, chrome=admin, **values):
        """``target``'s settings page with ``form``, as the view draws it."""
        return (
            "text/html",
            render_to_string(
                "stewardship/integration-settings.html",
                context
                | {
                    "admin_chrome": chrome,
                    "target": target,
                    "label": LABELS[target],
                    "summary": None,
                    "configured": True,
                    "complete_gate": True,
                    "form": form,
                    "errors": [],
                    "page_url": f"/admin/system/integrations/{target}/",
                    "refresh_url": f"/admin/system/integrations/{target}/",
                    "status_url": f"/admin/system/integrations/{target}/status/",
                }
                | values,
            ),
        )

    def listed(states, reasons=None, set_up=SET_UP):
        """The list's rows, as ``integration_list`` gives them."""
        reasons = reasons or {}
        return [
            {
                "target": name,
                "label": label,
                "configured": name in set_up,
                "state": states[name],
                "state_label": STATE_LABELS[states[name]],
                "reason": {"url": reasons[name][0], "label": reasons[name][1]}
                if name in reasons
                else None,
            }
            for name, label in LABELS.items()
        ]

    rows = listed(STATES)
    parishsoft = IntegrationForm(
        "parishsoft",
        initial=PRODUCTION | {"base_digest": "a" * 64},
        stored=PRODUCTION,
    )
    backup = IntegrationForm(
        "backup", initial={"target": FOLDER, "base_digest": "a" * 64}
    )
    google = IntegrationForm(
        "google_workspace",
        initial={"delegated_email": "stewardship@example.org", "base_digest": "a" * 64},
    )
    # A check of the saved folder still running: no folder entered, so it
    # names none (backup_destination.latest_probe).
    checking = SimpleNamespace(
        kind="pending", message="Checking access to the folder…", folder_url=None
    )
    return {
        LIST: (
            "text/html",
            render_to_string(
                "stewardship/integrations.html",
                context | {"admin_chrome": admin, "integrations": rows},
            ),
        ),
        LIST_STATES: (
            "text/html",
            render_to_string(
                "stewardship/integrations.html",
                context
                | {
                    "admin_chrome": admin,
                    "integrations": listed(
                        ALL_STATES,
                        {"google_workspace": REASONS["google_workspace"]},
                        SET_UP | {"slack"},
                    ),
                },
            ),
        ),
        LIST_REASONS: (
            "text/html",
            render_to_string(
                "stewardship/integrations.html",
                context
                | {
                    "admin_chrome": admin,
                    "integrations": listed(
                        STATES | dict.fromkeys(REASONS, "attention"),
                        REASONS,
                        SET_UP | {"slack"},
                    ),
                },
            ),
        ),
        HELP_LIST: (
            "text/html",
            render_to_string(
                "stewardship/integrations.html",
                context
                | {"admin_chrome": helped("integrations"), "integrations": rows},
            ),
        ),
        HELP_PARISHSOFT: settings(
            "parishsoft",
            parishsoft,
            chrome=helped("connect-parishsoft"),
            organization=ORGANIZATION,
            **_schedule(parishsoft.schedule, now),
        ),
        HELP_GOOGLE: settings(
            "google_workspace", google, chrome=helped("integrations")
        ),
        PARISHSOFT: settings(
            "parishsoft",
            parishsoft,
            summary=CredentialSummary("updated", now, "Key updated.", REQUEST),
            complete_gate=False,
            organization=ORGANIZATION,
            organizations={
                "reached": 3,
                "skipped": 1200,
                "organization": ORGANIZATION,
            },
            full_refresh=FullRefreshStatus(now - timedelta(hours=2), None, False),
            refresh_key=uuid4(),
            credential=InlineCredentialForm(
                "parishsoft",
                initial={"intent": "synthetic-intent"},
                organization=ORGANIZATION,
            ),
            **_schedule(parishsoft.schedule, now),
        ),
        BACKUP_FAILED: settings(
            "backup",
            backup,
            removable=True,
            workspace_configured=True,
            probe=SimpleNamespace(
                kind="failed",
                message="The folder could not be reached with this account.",
                folder_url=FOLDER,
            ),
            offsite={
                "kind": "failed",
                "message": "The newest backup could not be copied to Google Drive.",
                "at": now,
                "last_copy_at": now - timedelta(days=2),
            },
        ),
        GOOGLE: settings(
            "google_workspace",
            google,
            credential=InlineCredentialForm(
                "google_workspace", initial={"intent": "synthetic-intent"}
            ),
        ),
        BACKUP_UNANSWERED: settings(
            "backup",
            backup,
            workspace_configured=True,
            probe=SimpleNamespace(
                kind="unanswered",
                message=DriveFailure("unanswered").message,
                folder_url=FOLDER,
            ),
            offsite=offsite("disabled", "Off-site copies are turned off.", now),
        ),
        BACKUP_CHECKING: settings(
            "backup",
            backup,
            workspace_configured=True,
            probe=checking,
            pending=True,
            offsite=offsite("none", "No backup has been copied off-site yet."),
            status_url=BACKUP_CHECKING_STATUS,
        ),
        # Its status address answers the same running check, so a poll
        # while a test reads the page draws the same lines again.
        BACKUP_CHECKING_STATUS: (
            "text/html",
            render_to_string(
                "stewardship/backup-status.html",
                {
                    "probe": checking,
                    "pending": True,
                    "offsite": offsite(
                        "none", "No backup has been copied off-site yet."
                    ),
                },
            ),
        ),
    }


def offsite(kind, message, at=None):
    """An off-site copy outcome of ``kind`` with no earlier copy, as
    backup_destination.offsite_status gives one."""
    return {"kind": kind, "message": message, "at": at, "last_copy_at": None}
