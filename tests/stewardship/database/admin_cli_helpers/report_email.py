"""Helpers shared from the retired ``report-email`` command tests (#2780).

Moved so other test files no longer import from an Admin command line test
file that the command line retirement deleted: ``revoke`` for the command
suites that check a revoked session, and ``next_sends`` for the Report
emails flows through ``pk-admin get`` and ``post``.
"""

from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.automation_models import AutomationSession
from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration


def revoke(service, secret):
    """Revoke the session ``secret`` names, as its owner would.

    Shared by the command suites that check a revoked session's refusal.
    """
    row = AutomationSession.objects.get(secret_digest=automation.secret_digest(secret))
    actor = current_principal(service.store, row.principal_id)
    automation.revoke(row.pk, actor, reason="revoked_by_owner")


def next_sends(identifier, count=2):
    """The slot keys of a report's next sends, as its Edit page offers them
    to skip (moved from the retired ``report-email`` command tests, #2780)."""
    from django.utils import timezone

    from parishkit.stewardship.reports import report_email_list as rows

    campaign = (
        SystemConfiguration.objects.select_related(
            "current_campaign__active_configuration"
        )
        .get()
        .current_campaign
    )
    evaluator = rows.plan(
        report_values(identifier), campaign.active_configuration.values
    )
    sends, after = [], timezone.now()
    while len(sends) < count:
        slot = evaluator.next_slot(after=after)
        if slot is None:
            break
        sends.append(slot.key)
        after = slot.due_at
    return sends


def report_values(identifier):
    """One report's applied values, or None once it is removed."""
    document = SystemConfiguration.objects.get().active_configuration.canonical_document
    return next(
        (
            row["values"]
            for row in document["sections"]["schedules"]
            if row["id"] == str(identifier)
        ),
        None,
    )
