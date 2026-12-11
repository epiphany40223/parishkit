"""First setup's campaign and schedule inputs, as the pre-#142 wizard staged them.

Fixtures that need a dated or changed first campaign patch ``first_campaign``
or ``schedule`` here (``dated_setup``), and ``with_schedules`` reads them
from this module, so the patch reaches every build that stages them.
"""

from types import SimpleNamespace

from django.db import transaction
from django.db.models import F

from parishkit.stewardship.accounts.setup_models import SetupAttempt, SetupDraftSection
from parishkit.stewardship.campaigns.work_locks import work_transaction

from ..campaign_factory import campaign, schedule
from ..content_factory import content
from .legacy_setup_loading import staged_load
from .role_grants import web_login
from .setup_builders import completed


def stage(request, attempt_id, updates):
    """Write first-campaign ``updates`` into the draft as the pre-#142 wizard did.

    Each step is created or replaced, and the attempt's version moves on as
    a save would, so later ordinary saves see a current version. Call inside
    ``web_login()``. Returns the attempt's id and new version.
    """
    context = {"actor_id": request.portal_session.principal_id}
    with transaction.atomic(), work_transaction():
        attempt = SetupAttempt.objects.select_for_update().get(pk=attempt_id)
        # The campaign goes first: SQL checks each child against it.
        for step in sorted(updates, key=lambda item: (item != "campaign", item)):
            row = SetupDraftSection.objects.filter(attempt=attempt, step=step).first()
            if row is None:
                SetupDraftSection.objects.create(
                    attempt=attempt, step=step, values=updates[step], **context
                )
            else:
                SetupDraftSection.objects.filter(pk=row.pk).update(
                    values=updates[step], version=F("version") + 1, **context
                )
        SetupAttempt.objects.filter(pk=attempt.pk).update(
            version=F("version") + 1, **context
        )
        attempt.refresh_from_db()
    return SimpleNamespace(attempt_id=attempt.pk, version=attempt.version)


def first_campaign(service, monkeypatch, **overrides):
    """The loaded draft with a first campaign on its staged load and timezone."""
    request, attempt = completed(service, monkeypatch)
    timezone = SetupDraftSection.objects.get(attempt=attempt, step="parish").values[
        "timezone"
    ]
    with web_login():
        status = stage(
            request,
            attempt.pk,
            {
                "campaign": {
                    "source_result": str(staged_load(attempt).pk),
                    "campaign": campaign(timezone=timezone, **overrides)["values"],
                }
            },
        )
    return request, status


def with_schedules(service, monkeypatch):
    """The first campaign with its Initial email and one Initial schedule."""
    request, status = first_campaign(service, monkeypatch)
    template = content(str(status.attempt_id), kind="email", slot="initial")
    row = schedule(
        str(status.attempt_id),
        template_version=template["id"],
        subject=template["values"]["subject"],
    )
    with web_login():
        status = stage(
            request,
            status.attempt_id,
            {"email_initial": template, "schedules": {"records": [row]}},
        )
    return request, status, template, row
