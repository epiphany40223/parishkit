"""Versioned canonical page/email content, with inert bounded placeholders.

Each record ID names one immutable content revision. Replacing a slot removes
its selected ID and adds a new one in the same YAML candidate; historical
configuration versions retain the old content. Opaque legacy references remain
unresolved until their owner is configured and never count as readiness.
"""

import hashlib
import json

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.family_pages import (
    attend_page,
    boxes_off,
    has_seen_text,
    has_text,
    own_pages,
    parts,
    questions,
)
from parishkit.stewardship.schema_primitives import invalid, typed
from parishkit.stewardship.web.content import (
    cut_at_parts,
    prepare_content,
    validate_admin_digest_content,
    validate_family_email,
    validate_page_content,
    validate_receipt_content,
    validate_template,
    without_parts,
)

from .content_trust import is_trusted
from .receipt_note import RETIRED

SCHEMA = "campaign-content-v5"
REQUEST_SCHEMA = "campaign-content-patch-v5"
RECOVERY_SCHEMA = "operator-recovery-content-v5"
PAGE_SLOTS = frozenset(
    {
        "welcome",
        "login_help",
        "pre_start",
        "post_end",
        "census",
        "member_census",
        "ministry",
        "financial",
        "closing",
        "additional",
        "review",
        "thank_you",
        "access_denied",
        # Retired (#260): only already-applied records may carry it.
        "submission_confirmation",
    }
)
EMAIL_SLOTS = frozenset(
    {
        "initial",
        "reminder",
        "confirmation",
        "daily_digest",
        "weekly_digest",
        # Retired (#913): only already-applied records may carry it.
        "critical_alert",
    }
)
# Never sent: operational alerts use fixed text (jobs/operational_content).
RETIRED_ALERT = ("email", "critical_alert")


CONTENT_KEYS = frozenset({"campaign_id", "kind", "slot", "subject", "html", "text"})


def validate_content_records(document):
    """Validate canonical sanitized text and campaign/slot/template relationships.

    A page's text may place that page's form parts, and each own page of a
    campaign (#1063) has one text, with words of its own beside any part. A Closing
    page that holds "cannot attend Mass" or a question has words too: without any, the
    form has no such page.
    """
    sections = document["sections"]
    campaigns = {row["id"]: row["values"] for row in sections.get("campaigns", [])}
    own = {(key, slot) for key, row in campaigns.items() for slot in own_pages(row)}
    content, selected = {}, set()
    for record in sections.get("content", []):
        value = record["values"]
        if set(value) != CONTENT_KEYS:
            invalid()
        typed(value["campaign_id"], "uuid")
        owner = value["campaign_id"]
        kind, slot = value["kind"], value["slot"]
        if (
            owner not in campaigns
            or type(kind) is not str
            or kind not in {"page", "email"}
            or type(slot) is not str
            or (
                slot not in (PAGE_SLOTS if kind == "page" else EMAIL_SLOTS)
                and (kind != "page" or (owner, slot) not in own)
            )
        ):
            invalid()
        identity = (owner, kind, slot)
        if (kind == "page" or slot == "confirmation") and identity in selected:
            invalid()
        selected.add(identity)
        trusted = is_trusted(record)
        if (kind, slot) in (RETIRED, RETIRED_ALERT) and not trusted:
            # Retired slots (#260, #913): applied history may still carry
            # one, but no new revision may. The closing note now lives in
            # the confirmation email body (receipt_note).
            invalid()
        if trusted:
            # Already-applied, digest-verified text: today's text rules only
            # govern authored or changed records (content_trust, #187).
            content[record["id"]] = value
            continue
        try:
            prepared = prepare_content(value["html"], text=value["text"])
            if prepared.html != value["html"] or prepared.text != value["text"]:
                invalid()
            html, text = value["html"], value["text"]
            if kind == "page":
                html, text = without_parts(
                    html, text, parts(campaigns[owner]).get(slot, frozenset())
                )
            validate_template(html)
            validate_template(text)
            if kind == "email":
                if type(value["subject"]) is not str or not value["subject"].strip():
                    invalid()
                validate_template(value["subject"], subject=True)
                if slot in {"initial", "reminder"}:
                    validate_family_email(
                        value["subject"], value["html"], value["text"]
                    )
            elif value["subject"] is not None:
                invalid()
            else:
                validate_page_content(html, text)
                if (owner, slot) in own and not has_seen_text(html):
                    invalid()
            if (kind, slot) == ("email", "confirmation"):
                validate_receipt_content(
                    value["subject"] or "", value["html"], value["text"]
                )
            if kind == "email" and slot in {"daily_digest", "weekly_digest"}:
                validate_admin_digest_content(
                    value["subject"], value["html"], value["text"]
                )
        except (ValueError, TypeError):
            invalid()
        content[record["id"]] = value
    if any((owner, "page", slot) not in selected for owner, slot in own):
        invalid()
    # A move of "cannot attend Mass" or of a question, and a question's deletion, check
    # applied texts too: none keeps a place for what its page no longer holds.
    for value in content.values():
        if value["kind"] == "page" and "part." in value["html"]:
            held = parts(campaigns[value["campaign_id"]]).get(value["slot"], ())
            if not set(cut_at_parts(value["html"])[1::2]) <= set(held):
                invalid()
    for owner, campaign in campaigns.items():
        if (
            attend_page(campaign) == "closing"
            and "cannot_attend" not in boxes_off(campaign)
        ) or any(question["page"] == "closing" for question in questions(campaign)):
            closing = content.get(campaign["content_versions"].get("closing"))
            if closing is None or not has_text(without_parts(closing["html"])[0]):
                invalid()
        for slot, reference in campaign["content_versions"].items():
            value = content.get(reference)
            if value is not None and (
                value["campaign_id"],
                value["kind"],
                value["slot"],
            ) != (owner, "page", slot):
                invalid()
    for schedule in sections.get("schedules", []):
        value = schedule["values"]
        template = content.get(value["template_version"])
        if template is not None and (
            template["campaign_id"],
            template["kind"],
            template["slot"],
            template["subject"],
        ) != (value["campaign_id"], "email", value["kind"], value["subject"]):
            invalid()


def remember_content(document, identities):
    """A revision identity can never acquire new text or a different campaign owner."""
    for record in document["sections"].get("content", []):
        # Retain only fixed-size evidence while the ancestry reader releases
        # batches of potentially large page/email bodies.
        fingerprint = hashlib.sha256(
            json.dumps(
                record["values"],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).digest()
        if identities.setdefault(record["id"], fingerprint) != fingerprint:
            raise ConfigError("Content revision identities must remain immutable.")


def validate_content_change(before, after):
    """Replacing/removing a selected revision must reconcile every live reference."""
    identities = {}
    remember_content(before, identities)
    remember_content(after, identities)
    removed = {row["id"] for row in before["sections"].get("content", [])} - {
        row["id"] for row in after["sections"].get("content", [])
    }
    references = {
        reference
        for row in after["sections"].get("campaigns", [])
        for reference in row["values"]["content_versions"].values()
    }
    # A report email (#1786) carries its own subject and introduction and
    # names no template.
    references.update(
        row["values"]["template_version"]
        for row in after["sections"].get("schedules", [])
        if "template_version" in row["values"]
    )
    if removed & references:
        invalid()
