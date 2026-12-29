"""Resolve draft references before treating an applied configuration as ready.

Canonical draft validation deliberately permits unfinished selections. This
additional read-only check resolves the selected campaign's content, financial
mapping and provider/recipient prerequisites. It does not prove provider access,
source freshness, public-origin reachability or permission to change modes.
"""

from dataclasses import dataclass

from .content_forms import stale_markup
from .integration_selection import integration_records
from .left_out_texts import left_out_texts
from .users_schema import record_roles


@dataclass(frozen=True)
class ConfigurationReadiness:
    """Closed checklist codes and selected Family-mail revisions, without bodies."""

    problems: tuple[str, ...]
    family_templates: tuple[str, ...]
    admin_recipients: tuple[str, ...]
    # The ``family_templates`` that sending refuses until they are fixed: the
    # ones behind ``family_email_unsendable``, which Check lists as "Scheduled
    # emails that can't be sent" (go_live_check.resave_groups, #3416).
    unsendable_emails: tuple[str, ...] = ()
    # The slots behind ``page_text_left_out``, in the pages' order.
    left_out_pages: tuple[str, ...] = ()

    @property
    def ready(self):
        """A validated but unfinished draft must never appear ready to go live."""
        return not self.problems


def configuration_readiness(document, campaign_id, *, ministries, funds):
    """Resolve only this campaign against the caller's same-tenant source catalog.

    The caller obtains the canonical document through coherent configuration
    validation and verifies source freshness separately. Optional page blocks
    may be absent; a selected but missing block is not equivalent to omission.
    """
    sections = document["sections"]
    owner = str(campaign_id)
    campaign = next(
        row["values"] for row in sections["campaigns"] if row["id"] == owner
    )
    content = {
        row["id"]: row["values"]
        for row in sections.get("content", [])
        if row["values"]["campaign_id"] == owner
    }
    schedules = [
        row["values"]
        for row in sections.get("schedules", [])
        if row["values"]["campaign_id"] == owner
    ]
    problems = []
    if sum(row["kind"] == "initial" for row in schedules) != 1:
        problems.append("initial_schedule_required")
    if any(
        reference not in content
        or content[reference]["kind"] != "page"
        or content[reference]["slot"] != slot
        for slot, reference in campaign["content_versions"].items()
    ):
        problems.append("page_reference_unavailable")
    # A page in the form without the text saved for it (#4191). One without any
    # saved text is no problem.
    left_out = tuple(left_out_texts(document, owner, campaign))
    if left_out:
        problems.append("page_text_left_out")
    # A report email (#1786) compiles its own body and selects no template.
    if any(
        not _template_matches(row, content)
        for row in schedules
        if row["kind"] != "report"
    ):
        problems.append("mail_template_unavailable")
    # Campaign settings refuses this (#3787), but Create the campaign may leave
    # it for later, and a draft may have been saved so before.
    if "ministry" in campaign["modules"] and not campaign["ministry_duids"]:
        problems.append("ministry_selection_required")
    if set(campaign["ministry_duids"]) - ministries:
        problems.append("ministry_mapping_unavailable")
    financial = campaign["financial"]
    if "financial" in campaign["modules"] and (
        financial is None
        or not campaign["share_options"]
        or any(
            not financial[name] or set(financial[name]) - funds
            for name in ("fund_duids", "comparison_fund_duids")
        )
    ):
        problems.append("financial_mapping_incomplete")
    records = integration_records(document)
    if (
        any(
            kind not in records
            or records[kind]["values"]["credential_fingerprint"] is None
            # Google login is deployment-owned and was already authenticated;
            # initial setup need not duplicate it in campaign integrations.
            for kind in ("parishsoft", "google_workspace")
        )
        or "email" not in records
    ):
        problems.append("integration_configuration_incomplete")
    admins = tuple(
        sorted(
            row["values"]["email"]
            for row in sections.get("login_rules", [])
            if row["values"]["kind"] in ("address", "user")
            and "administrator" in record_roles(row["values"])
        )
    )
    if not admins:
        problems.append("admin_recipient_required")
    templates = scheduled_family_emails(schedules, content)
    # Rendering re-sanitizes retained HTML (#385); a selected invitation or
    # reminder whose Family code or link survived only in markup that cleaning
    # removes is refused at render, so it blocks here rather than at
    # preparation (#838). Other re-save-recommended content still sends.
    unsendable = tuple(
        reference
        for reference in templates
        if getattr(stale_markup(content[reference]), "blocked", False)
    )
    if unsendable:
        problems.append("family_email_unsendable")
    return ConfigurationReadiness(
        tuple(problems), templates, admins, unsendable, left_out
    )


def scheduled_family_emails(schedules, content):
    """The invitations and reminders the campaign's mail schedules send.

    This is the one rule for "scheduled" on Go live: what blocks going live
    and what Check lists as scheduled both come from it (#3416). Returns
    each email's revision ID once, however many schedules send it, sorted.

    ``schedules`` are the campaign's saved schedules' values and ``content``
    its saved pages and emails' values by ID. A saved schedule counts even
    when its Testing send was stopped or already went out, because a Testing
    send doesn't count once live. A removed schedule is no longer saved, so it
    doesn't count.
    """
    return tuple(
        sorted(
            {
                row["template_version"]
                for row in schedules
                if row["kind"] in {"initial", "reminder"}
                and _template_matches(row, content)
            }
        )
    )


def _template_matches(schedule, content):
    """A UUID alone is not a selected, matching, usable email revision."""
    row = content.get(schedule["template_version"])
    return row is not None and (row["kind"], row["slot"], row["subject"]) == (
        "email",
        schedule["kind"],
        schedule["subject"],
    )
