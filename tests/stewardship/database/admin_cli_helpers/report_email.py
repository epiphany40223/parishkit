"""Helpers shared from ``test_admin_report_email_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import json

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


def _values(**values):
    """A ``create`` entry's values: a one-time report to All Staff."""
    return {
        "name": "Staff requests",
        "recipients": [{"group": "staff"}],
        "schedule": {"type": "once", "date": "2054-10-30", "time": "09:00:00"},
        "as_of": "send_time",
        "blocks": [{"block": "additional_information", "version": 1, "options": {}}],
    } | values


def _preview(run, *entries):
    """``report-email preview`` of ``entries``: its exit code and document."""
    version = SystemConfiguration.objects.get().active_configuration.digest
    return run(
        "report-email",
        "preview",
        "--expected-version",
        version,
        "--changes",
        json.dumps({"changes": list(entries)}),
    )


def _refusal(run, values):
    """The field problems of a refused ``create`` of ``values`` (exit 1,
    ``invalid``): each document field's code and message."""
    code, document = _preview(run, {"operation": "create", "values": values})
    assert code == 1 and document["error"]["code"] == "invalid", document
    return {
        problem["field"]: (problem["code"], problem["message"])
        for problem in document["error"]["fields"]
    }


def next_sends(identifier, count=2):
    """The slot keys of a report's next sends, as its Edit page offers them
    to skip (moved from the retired ``report-email`` command tests, #2780)."""
    from django.utils import timezone

    from parishkit.stewardship.reports import report_email_list as rows

    from ..test_report_emails_page_postgresql import report_values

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
