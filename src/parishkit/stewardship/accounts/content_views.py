"""Admin-only content catalog, sanitized previews and exact revision requests."""

import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods, require_POST

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.configuration import BANNER_EMAILS
from parishkit.stewardship.campaigns.family_pages import has_text
from parishkit.stewardship.campaigns.family_send_stop import stopped_definitions
from parishkit.stewardship.campaigns.intervals import resolve_local
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.jobs.campaign_mail_values import document_parish
from parishkit.stewardship.jobs.send_progress import owed_afresh
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.content import (
    prepare_content,
    removed_markup,
    sanitize_html,
    without_parts,
)
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    UserFacingStale,
    stale_text,
    with_default_code,
)

from . import (
    admin_editing,
    admin_navigation,
    campaign_wizard,
    going_live,
    schedule_local,
    setup_help,
)
from .admin_editing import (
    confirm,
    direct_key,
    error_response,
    form_action,
    principal,
    same_but_users,
    sign_preview,
    summary_errors,
)
from .artwork_views import artwork_patch
from .authentication import runtime
from .campaign_mail import NOT_OPEN, admits_test_mail
from .campaign_setup_mailings import to_read
from .campaign_views import _scope, _state
from .campaign_wizard_models import CampaignSetupReview, item_key
from .content_defaults import default_initial, drawn_values
from .content_forms import (
    OFFERED_EMAIL_LABELS,
    OWN_TEXT_STAYS,
    PLAIN_TEXT_LEFT,
    ContentForm,
    counts_now,
    goes_without_text,
    is_own_page,
    matches_default,
    page_slots,
    plain_text_left,
    revision_patch,
    sample_banner,
    sample_render,
    stale_markup,
    text_is_generated,
)
from .content_tabs import OUTSIDE, catalog_url, content_tabs, outcome_id, tab_of
from .content_versions import changed_since
from .email_order import campaign_email_names, creation_order
from .hosted_file_content import visual_html
from .limiting import LimiterUnavailable
from .page_order import page_list, pages_changeable
from .past_sends import (
    FAMILY_MAIL,
    LATER_REMINDER_SKIPS,
    past_sends,
    time_passed,
)
from .policy import Capability, allows
from .receipt_note import fold, legacy_note
from .request_patch import build_candidate
from .schedule_forms import (
    KINDS,
    copy_name,
    copy_numbers,
    copy_suffix,
    email_usage,
    schedule_labels,
    schedule_order,
)
from .schedule_preview import shown_summary, work_summary
from .schedule_table import schedule_rows
from .sessions import authenticated_admin

# The refusal of a Preview changes or save that changes nothing.
UNCHANGED = _("No content has changed.")


def _content_campaign(state, campaign_id):
    """The campaign whose pages and emails may be edited now (``_campaign``).

    An archived current campaign is refused first with the menu entry's own
    reason (``admin_navigation.refuse_greyed``; #1255): it is closed
    history, so the refusal is permanent and must not say to try again
    later, as the held or non-current message does. It reads the same
    snapshot (or work lock) as the rest of the request, so archiving cannot
    slip in between the check and a save.
    """
    configuration, campaigns = state[0], state[1]
    campaign = next((row for row in campaigns if row.pk == campaign_id), None)
    admin_navigation.refuse_greyed("content_catalog", configuration, campaign)
    return _campaign(
        state,
        campaign_id,
        _("This campaign's pages and emails can't be edited right now."),
        going_live.CONTENT,
    )


def _campaign(state, campaign_id, message, then):
    """Allow edits after structural lock, only for the current campaign.

    ``message`` and ``then`` are the page's own words (``going_live.refuse_held``).
    """
    campaign = next((row for row in state[1] if row.pk == campaign_id), None)
    if campaign is None:
        raise LookupError("Campaign is unavailable.")
    going_live.refuse_held(state, campaign, message, then)
    return campaign


def _records(configuration, campaign_id):
    """Select only this campaign's revisions from the exact applied YAML document."""
    return [
        row
        for row in configuration.active_configuration.canonical_document[
            "sections"
        ].get("content", [])
        if row["values"]["campaign_id"] == str(campaign_id)
    ]


def closing_html(records):
    """The Closing page's saved text, empty when there is none. Families see the page
    only while it has words (``has_text``)."""
    for row in records:
        if (row["values"]["kind"], row["values"]["slot"]) == ("page", "closing"):
            return row["values"]["html"]
    return ""


def _pages_with_editor(campaign, records):
    """The campaign's page slots and their names, without a Closing page that was
    deleted: its text holds nothing (#1063).

    The list, the wizard's counts, the checks of saved texts and the editor all
    read the slots here, so nothing offers the page, or its default text, again.
    A Closing page with only a picture, which an older release could save, keeps its
    row, though no Family sees it: else nothing could edit or delete its text, and
    Hosted files would keep the picture for it.
    """
    slots = page_slots(campaign.active_configuration.values)
    closing = closing_html(records)
    if not has_text(closing) and "<img" not in closing:
        slots.pop("closing", None)
    return slots


def editor_content(configuration, campaign, kind, slot, revision_id=None):
    """The editor's saved text for one slot, without the request.

    Returns ``(label, previous, note, shown)``: the slot's name, the saved
    record the editor opens (None for an empty slot or a new email), a
    retired receipt closing note (#260; the confirmation email only), and
    the values the editor shows, with that note folded in. An email of a
    mail type other than the confirmation opens only with ``revision_id``;
    without it the editor is a new, empty email. An unknown kind or slot, a
    page slot the campaign does not show (a deleted Closing among them),
    ``revision_id`` on a page, or a revision the campaign does not hold raises
    ``LookupError``. The page reads through here (``pk-admin content show`` did
    too, until #2780).
    """
    records = _records(configuration, campaign.pk)
    labels = (
        _pages_with_editor(campaign, records)
        if kind == "page"
        else OFFERED_EMAIL_LABELS
    )
    if (
        kind not in {"page", "email"}
        or slot not in labels
        or (revision_id and kind != "email")
    ):
        raise LookupError("Content slot is unavailable.")
    previous = next(
        (
            row
            for row in records
            if (row["values"]["kind"], row["values"]["slot"]) == (kind, slot)
            and (
                kind == "page"
                or (slot == "confirmation" and revision_id is None)
                or row["id"] == str(revision_id)
            )
        ),
        None,
    )
    if revision_id and previous is None:
        raise LookupError("Content revision is unavailable.")
    # The confirmation email opens with any retired closing note already
    # folded into its body, as receipts send it (#260).
    note = (
        legacy_note(records, campaign.pk)
        if (kind, slot) == ("email", "confirmation")
        else None
    )
    # The editor opens on the text Families see: an untouched earlier
    # default whose old text no longer fits the form shows today's (#2998).
    shown = drawn_values(previous["values"]) if previous else None
    if note is not None:
        shown = fold(shown, note["values"], campaign_id=campaign.pk)
    return labels[slot], previous, note, shown


def earlier_refusal(configuration, campaign_id, slot, revision_id):
    """The refusal of the earlier address of an email changed since, or None (#4493).

    Each save gives an email a new ID, so the browser's Back, or an old tab, opens
    an address that is gone: the editor's, or the test page's. "Not found" would
    leave it open whether the change was saved. None is for any other address, the
    caller's own "not found".
    """
    if slot not in OFFERED_EMAIL_LABELS or revision_id is None:
        return None
    current = [
        row["id"]
        for row in _records(configuration, campaign_id)
        if (row["values"]["kind"], row["values"]["slot"]) == ("email", slot)
    ]
    version = configuration.active_configuration
    if str(revision_id) in current or not changed_since(
        version.pk, campaign_id, slot, revision_id, current
    ):
        return None
    return UserFacingStale(
        _("This email was changed since."),
        fix=_("Open it again from Pages and emails."),
        link=catalog_url(tab="emails"),
        link_label=_("Pages and emails"),
        reason="stale_page",
    )


def _mail_schedules(configuration, campaign_id):
    """The campaign's saved mail schedules, in sending order."""
    # The same records schedule_reads.campaign_schedules reads; that module
    # imports this one, so it is not imported here. A report email (#1786)
    # sends no email template, so it uses none and is left out.
    return sorted(
        (
            row
            for row in configuration.active_configuration.canonical_document[
                "sections"
            ].get("schedules", [])
            if row["values"]["campaign_id"] == str(campaign_id)
            and row["values"].get("kind") != "report"
        ),
        key=schedule_order,
    )


def campaign_email_usage(configuration, campaign_id):
    """The names of the saved schedules that send each email, by email ID.

    Names come from schedule_forms.email_usage, the helper the schedules'
    email lists use, so both pages name a sender the same way (#446).
    """
    return email_usage(_mail_schedules(configuration, campaign_id))


def _email_sends(configuration, campaign):
    """When each email is sent, by email ID: every schedule's name and instant, in
    sending order. The instant is None for a schedule without a date."""
    zone = campaign.active_configuration.values["timezone"]
    schedules = _mail_schedules(configuration, campaign.pk)
    sends = {}
    for row, name in zip(schedules, schedule_labels(schedules), strict=True):
        values = row["values"]
        due = values.get("date") and resolve_local(
            datetime.fromisoformat(f"{values['date']}T{values['time']}"), zone
        )
        sends.setdefault(values["template_version"], []).append(
            {"name": name, "due": due or None}
        )
    return sends


def removal_reason(configuration, campaign, previous, note):
    """Why the editor's Delete this email or Remove this page's text can't be
    used, or None.

    The server would refuse it (#563): with nothing saved in the slot there
    is nothing to remove, and an email a mail schedule still sends can't be
    deleted until that schedule sends another (revision_patch). The editor
    shows the button unavailable with this reason instead of refusing
    afterwards. An own page's text and Closing's (#1063) go only with the page.
    A retired receipt closing note (``note``) is saved text the removal
    takes away, so it counts as something to remove.
    """
    if previous and goes_without_text(
        previous["values"]["kind"], previous["values"]["slot"]
    ):
        return OWN_TEXT_STAYS
    if previous is None:
        if note is None:
            return _("Nothing is saved here yet, so there is nothing to remove.")
        return None
    names = campaign_email_usage(configuration, campaign.pk).get(previous["id"])
    if not names:
        return None
    return _(
        "Scheduled mail still sends this email (%(names)s), so it can't be "
        "deleted. Choose another email for them under Dates and mail "
        "schedules first."
    ) % {"names": ", ".join(str(name) for name in names)}


def _content_state(record):
    """Catalog status of one revision: "empty", "default" (unmodified) or "edited".

    The page shows them as Empty, Default text and Edited (#1404 PR 6b
    renamed Customized).
    """
    if record is None:
        return "empty"
    return "default" if matches_default(record["values"]) else "edited"


def catalog_entries(configuration, campaign):
    """The Pages and emails list's rows: (pages, emails), without rendering.

    Shared with ``resave_recommended``, so Go live and System
    health flag exactly the rows this list marks (#838).
    """
    # Emails in writing order, so look-alikes are listed and numbered
    # oldest first (#3421).
    records = creation_order(
        configuration.active_configuration,
        campaign.pk,
        _records(configuration, campaign.pk),
    )
    # A retired closing note counts as part of the confirmation email (#260).
    note = legacy_note(records, campaign.pk)
    pages = []
    for slot, label in _pages_with_editor(campaign, records).items():
        record = next(
            (
                row
                for row in records
                if (row["values"]["kind"], row["values"]["slot"]) == ("page", slot)
            ),
            None,
        )
        pages.append(
            {
                # The slot names the page (#463).
                "slot": slot,
                "label": label,
                "url": reverse("admin:content_edit", args=["page", slot]),
                "state": _content_state(record),
                # The campaign wizard's Kept as is key, and the row's element
                # id its editor returns focus to (#1404 PR 6b).
                "item": item_key("page", slot, record and record["id"]),
                "row_id": f"content-page-{slot}",
                "resave": stale_markup(record and record["values"]),
                # A Closing page with only a picture, which no form has.
                "unseen": slot == "closing"
                and not has_text(without_parts(record["values"]["html"])[0]),
            }
        )
    # Which saved schedules send each email, named as on Dates and mail
    # schedules (#446), so look-alike emails can be told apart and an unused
    # one can be removed.
    sends = _email_sends(configuration, campaign)
    # Two emails of one type with one subject are told apart by copy
    # number, as the schedule pages name them (``email_names``).
    numbers = copy_numbers([row for row in records if row["values"]["kind"] == "email"])
    emails = []
    for slot, label in OFFERED_EMAIL_LABELS.items():
        rows = [
            row
            for row in records
            if (row["values"]["kind"], row["values"]["slot"]) == ("email", slot)
        ]
        revisions = [
            {
                "id": row["id"],
                "subject": row["values"]["subject"],
                # "(copy 2)" after the subject of a later email of one type
                # with the same subject (#3421), as on the schedule pages.
                "copy": copy_suffix(number) if number else None,
                # How the row's actions and the Delete dialog name it.
                "name": copy_name(row["values"]["subject"], number),
                "sends": sends.get(row["id"], []),
                # Only an email no schedule sends can be deleted (#879), and
                # the confirmation email is a single entry, never deleted.
                "deletable": slot in KINDS and not sends.get(row["id"]),
                "state": _content_state({"values": values}),
                "item": item_key("email", slot, row["id"]),
                "row_id": f"content-email-{row['id']}",
                "resave": stale_markup(values),
                "test_url": reverse("admin:campaign_mail", args=[row["id"]]),
                "url": reverse(
                    "admin:content_revision",
                    args=["email", slot, row["id"]],
                ),
            }
            for row in rows
            for number in [numbers[row["id"]]]
            # The confirmation email is listed with any retired closing note
            # folded in, as receipts send it (#260).
            for values in [
                fold(row["values"], note["values"], campaign_id=campaign.pk)
                if note and slot == "confirmation"
                else row["values"]
            ]
        ]
        editor = reverse("admin:content_edit", args=["email", slot])
        if note and slot == "confirmation" and not revisions:
            # Receipts send the built-in email plus the note; list that pair
            # as the confirmation email the editor opens (#260).
            folded = fold(None, note["values"], campaign_id=campaign.pk)
            revisions.append(
                {
                    "subject": folded["subject"],
                    "name": folded["subject"],
                    "deletable": False,
                    "state": _content_state({"values": folded}),
                    "item": item_key("email", slot),
                    # No saved revision: its editor returns to the heading.
                    "row_id": f"email-{slot}-title",
                    "resave": stale_markup(folded),
                    "test_url": None,
                    "url": editor,
                }
            )
        emails.append(
            {
                "slot": slot,
                "label": label,
                # Element IDs of the table's form, Delete dialog and heading
                # (where focus goes when the row that opened it is gone).
                "form_id": f"email-{slot}-actions",
                "dialog_id": f"email-{slot}-delete",
                "heading_id": f"email-{slot}-title",
                # The table offers selection and Delete selected only when
                # some row can be deleted.
                "deletable": any(revision["deletable"] for revision in revisions),
                "singleton": slot == "confirmation",
                # Only schedulable mail has schedules that send it.
                "scheduled": slot in KINDS,
                "url": editor,
                "revisions": revisions,
            }
        )
    return pages, emails


def resave_recommended(configuration, campaign):
    """The campaign's saved pages and emails that today's sanitizer would change.

    Each entry has the saved revision's ``id`` (None for a page, and for the
    built-in confirmation email, which has none), the page or email
    ``label``, the email's ``subject`` with its copy number, if any (None for
    a page), the editor ``url`` and ``blocked``: an invitation or reminder
    that lost its Family code or link, so sending refuses it (#832, #838).
    """
    pages, emails = catalog_entries(configuration, campaign)
    flagged = [
        {
            "id": None,
            "label": page["label"],
            "subject": None,
            "url": page["url"],
            "blocked": page["resave"].blocked,
        }
        for page in pages
        if page["resave"]
    ]
    flagged += [
        {
            "id": revision.get("id"),
            "label": email["label"],
            "subject": revision["name"],
            "url": revision["url"],
            "blocked": revision["resave"].blocked,
        }
        for email in emails
        for revision in email["revisions"]
        if revision["resave"]
    ]
    return flagged


def catalog_items(configuration, campaign):
    """The Kept as is keys of every item the Pages and emails list shows.

    A mark is stored only for one of these (``campaign_wizard
    .record_review``), so an item that was saved again or removed since its
    editor was drawn is refused rather than marked.
    """
    pages, emails = catalog_entries(configuration, campaign)
    return {page["item"] for page in pages} | {
        revision["item"] for email in emails for revision in email["revisions"]
    }


def _kept_items(campaign):
    """The Pages and emails items kept as is in the campaign wizard (#1404 PR 6b).

    Marks exist only for a Testing draft (their table's guard), so any other
    campaign is not read at all; the template shows them only while the
    wizard applies.
    """
    if campaign.state != "draft":
        return frozenset()
    return frozenset(
        CampaignSetupReview.objects.filter(campaign_id=campaign.pk, step="content")
        .exclude(item="")
        .values_list("item", flat=True)
    )


def _catalog(request, configuration, campaign):
    """List named page slots and independent email revisions for per-mail selection.

    The email tables are action tables (#879): their Delete dialogs post the
    applied configuration's digest to ``content_delete``, and the page
    redraws them in place from its own address once the change is applied.
    Each row says whether it was kept as is in the campaign wizard
    (``kept``), which the list shows in place of Default text (#1404 PR 6b).
    The pages a Family opens after signing in are listed in the form's order,
    which can change until the campaign has ended (``page_order``, #1063); the
    texts shown outside the form have a tab of their own, with when each shows, and
    so have the emails (``content_tabs``).
    """
    pages, emails = catalog_entries(configuration, campaign)
    kept = _kept_items(campaign)
    for row in [
        *pages,
        *(revision for email in emails for revision in email["revisions"]),
    ]:
        row["kept"] = row["item"] in kept
    tabs = content_tabs(request.path, request.GET)
    by_slot = {page["slot"]: page for page in pages}
    return render(
        request,
        "stewardship/content-catalog.html",
        {
            "campaign": campaign,
            # Last year's starting file, while its page has something to say (#527).
            "from_file": to_read(configuration, campaign, timezone.now()),
            "tabs": tabs,
            "outcome_id": outcome_id(tabs.selected),
            "page_list": page_list(
                campaign.active_configuration.values,
                pages,
                movable=pages_changeable(campaign),
                locked=campaign.structural_locked,
            ),
            "outside": [by_slot[slot] | {"when": OUTSIDE[slot]} for slot in OUTSIDE],
            "order_url": reverse("admin:content_page_order"),
            "add_url": reverse("admin:content_page_add"),
            "emails": emails,
            # Why no email's test can be sent now (#4451), by the test page's
            # own rule (#923); None while it can.
            "test_closed": None
            if admits_test_mail(configuration.mode, campaign)
            else NOT_OPEN,
            "base_digest": configuration.active_configuration.digest,
            "delete_url": reverse("admin:content_delete"),
            # A redraw reads the tab that the change was made on.
            "refresh_url": tabs.chosen.href,
        },
    )


def writing_area(form):
    """The form's HTML as the editor's writing area draws it: always sanitized, so
    a refused text never reaches the visual editor as it was typed."""
    try:
        return visual_html(sanitize_html(form["html"].value() or ""))
    except ValueError:
        return ""


def _page(
    request,
    form,
    campaign,
    label,
    *,
    status=200,
    default_url=None,
    saved=False,
    started=False,
    refusal=None,
    stale=None,
    folded=False,
    summary=False,
    keep=None,
    save_focus="",
    remove_unavailable=None,
):
    """The editor's page for one form.

    ``default_url`` offers to start an empty slot (or, when ``saved``, reset a
    configured one) from its default text; ``started`` says the form now
    holds that unsaved default. ``stale`` is the saved revision's
    stale_markup result, shown as a "re-save recommended" notice (#832).
    ``folded`` says the confirmation email shows a retired receipt closing
    note folded in (#260), which previewing the form unchanged saves.
    ``summary`` adds the form's error summary, which ui-v1.js
    (showFieldErrors) places above the heading of the page the reader is
    on: a refused Preview changes (the review dialog, #750) or a refused
    direct save (#1404 PR 4b) answers with this page, but the form behind
    it is never replaced, so the summary names each field and links to it.
    ``keep`` is the item's Kept as is key and the list row its return
    focuses (``(item, row_id)``), or None when the editor opens no listed
    item (a new email); inside the campaign wizard the action row then
    offers Keep as is and go back while the form holds no change (#1404
    PR 6b), but only on a change-gated form: one that offers saving what is
    shown as it is has something to save. ``save_focus`` is the element
    Pages and emails focuses after Save and go back (the page's row, or the
    email's mail type heading, since a saved email is a new revision with a
    row of its own); the review dialogs' return outside the wizard focuses it too.
    ``remove_unavailable`` is why Delete this email or Remove
    this page's text can't be used now (removal_reason), or None.
    """
    change_gate = not (form.is_bound or started or folded or stale is not None)
    tab = tab_of(form.kind, form.slot)
    # The editor is the first step of edit, review, apply (#196).
    admin_navigation.place(request, flow="change", step="edit")
    response = render(
        request,
        "stewardship/content-settings.html",
        {
            "form": form,
            "campaign": campaign,
            "label": label,
            # Names the page or email in the Admin breadcrumb trail.
            "breadcrumb_label": label,
            "visual": writing_area(form),
            "default_url": default_url,
            "saved": saved,
            "started_from_default": started,
            "refusal": refusal,
            "stale": stale,
            # Preview waits for a change (#1330) unless the page offers saving
            # what is shown as it is: the unsaved default text, a saved text
            # that needs re-saving, a confirmation email with a retired
            # closing note folded in, or a refused Preview drawn with its posts.
            "change_gate": change_gate,
            "keep_item": keep and change_gate and {"item": keep[0], "focus": keep[1]},
            "save_focus": save_focus,
            # A refused form's page is only read for its errors.
            "removable": status == 200,
            "remove_unavailable": remove_unavailable,
            # Post to the clean path: a "?start=default" GET must not carry its
            # query into the POST, which accepts no query parameters.
            "post_url": request.path,
            # Where the review dialog returns once the change is applied (#750).
            "catalog_url": catalog_url(tab=tab),
            "outcome_id": outcome_id(tab),
            "errors": summary_errors(form) if summary else [],
        },
        status=status,
    )
    if status == 400:
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return response


def _keep(kind, slot, previous, note):
    """The editor's listed item as ``_page``'s ``keep``, or None (#1404 PR 6b).

    A page is always listed (empty or not); an email only once it has saved
    text, or for the confirmation email a retired closing note alone, which
    the list shows as that email. A new email has nothing to keep.
    """
    record_id = previous and previous["id"]
    if kind == "page":
        return item_key(kind, slot, record_id), f"content-page-{slot}"
    if previous is not None:
        return item_key(kind, slot, record_id), f"content-email-{record_id}"
    if note is not None:
        return item_key(kind, slot), f"email-{slot}-title"
    return None


def _shows_banner(campaign, kind, slot):
    """Whether a Family email shows the campaign banner (#248), or None.

    None means the choice does not apply: pages and Admin-only emails.
    """
    if kind != "email" or slot not in BANNER_EMAILS:
        return None
    artwork = campaign.active_configuration.values.get("artwork", {})
    return slot not in artwork.get("hide_banner", [])


def _banner_patch(campaign, form, slot):
    """The campaign update for a changed "show the banner" choice, if any.

    A removal posts only itself, so it never changes the choice.
    """
    current = _shows_banner(campaign, form.kind, slot)
    if (
        current is None
        or form.cleaned_data.get("clear")
        or form.cleaned_data.get("show_banner") == current
    ):
        return []
    artwork = dict(campaign.active_configuration.values.get("artwork", {}))
    hidden = set(artwork.get("hide_banner", []))
    if current:
        hidden.add(slot)
    else:
        hidden.discard(slot)
    artwork["hide_banner"] = [name for name in BANNER_EMAILS if name in hidden]
    return artwork_patch(campaign, artwork)


class Refused(Exception):
    """The editor's values are refused; the bound form's errors say why.

    ``refusal`` is a page refusal shown beside the form (inside the
    campaign wizard, removing an email a schedule still sends), or None.
    """

    def __init__(self, refusal=None):
        """Keep the refusal the page draws beside the form, if any."""
        super().__init__("The content is refused.")
        self.refusal = refusal


def preview_salt(campaign_id, kind, slot, revision_id):
    """The editor's signing salt: one page or email of one campaign.

    The editor signs with it, so a token confirms only the page or email it
    was built for.
    """
    return f"stewardship-content-preview-v1:{campaign_id}:{kind}:{slot}:{revision_id}"


def review_change(
    service, actor, state, campaign, form, previous, slot, salt, note, key=None
):
    """Build and sign one editor change from a bound form, without the request.

    The editor's Preview changes (``_preview``) builds through here
    (``pk-admin content preview --edit`` did too, until #2780). Validates
    ``form``, checks its base against the pinned state (``stale_text``
    when anything but the users changed since, ``same_but_users``: neither a
    text nor its review reads them), makes the
    change (``revision_patch``, the banner choice and any folded receipt
    closing note), checks the candidate (``build_candidate``) and signs it
    with ``salt``. Returns, for a direct save (``key``, #1404 PR 4b), the
    signed token alone; otherwise a dict with the fictional sample's
    ``before`` and ``after``, the saved schedules the change switches
    (``_affected_rows``: those still to send as ``affected``, those that
    already sent as ``already_sent``, and those whose send is stopped and
    stays stopped as ``stays_stopped``), what goes out for those whose send
    time has passed (``past``, ``_past``) and the signed ``preview``.

    Refusals of the values raise ``Refused`` with the reason added to the
    form. Outside a direct save, an unchanged request and removing an email
    a schedule still sends raise ``UserFacingError`` instead, which the
    review dialog (or the command line) shows; inside it both are form
    errors, as #1404 PR 4b keeps them.
    """
    configuration, fingerprint = state[0], state[-1]
    direct = key is not None
    if not form.is_valid():
        raise Refused()
    if not same_but_users(form.cleaned_data["base_digest"], configuration):
        raise stale_text()
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise StaleRecordError("The applied configuration changed.")
    values = form.values(campaign_id=campaign.pk, slot=slot)
    try:
        try:
            patch, affected = revision_patch(
                base.document(), campaign, previous, values
            )
            patch += _banner_patch(campaign, form, slot)
            if note is not None:
                patch.append(
                    {"operation": "remove", "section": "content", "id": note["id"]}
                )
        except UserFacingError as error:
            # A correctable refusal (removing a template that a schedule
            # still sends): the review dialog shows it with its fix, and the
            # form behind keeps its input.
            if not direct:
                raise
            form.add_error(None, ValidationError(error.refusal.message, code="refused"))
            raise Refused(error.refusal) from None
        if not patch:
            if not direct:
                # The change gate keeps this out of reach; it is the server's
                # safeguard for a request that bypasses it (UX conventions,
                # "Review dialog": no page says nothing has changed).
                raise UserFacingError(UNCHANGED, fix=_("Nothing was changed."))
            form.add_error(None, ValidationError(UNCHANGED, code="unchanged"))
            raise Refused()
        build_candidate(base, patch, candidate_id=uuid4())
        if direct:
            # Saved at once: no review to draw, so no samples to render.
            token = sign_preview(
                actor=actor,
                configuration=configuration,
                patch=patch,
                salt=salt,
                snapshot=fingerprint,
                key=key,
            )
            if len(token) > 256_000:
                raise ValueError("Content preview is too large.")
            return token
        parish = document_parish(base.document())
        from parishkit.stewardship.jobs.receipt_preview import confirmation_block

        confirmation = form.kind == "email" and slot == "confirmation"
        campaign_values = campaign.active_configuration.values
        # "Before" is today's receipt, including any retired closing note;
        # "after" has none, because this request folds it into the email.
        # Both are drawn in the review only, so their Family values are
        # marked (#3227 D19); nothing compares the two.
        before = sample_render(
            previous["values"] if previous else None,
            parish=parish,
            campaign=campaign_values,
            banner=sample_banner(campaign_values, slot) if form.kind == "email" else "",
            confirmation=confirmation,
            receipt_block=confirmation_block(base.document(), campaign.pk),
            mark=True,
        )
        # The proposed sample follows the checkbox being previewed (#248).
        after = sample_render(
            values,
            parish=parish,
            campaign=campaign_values,
            banner=sample_banner(
                campaign_values,
                slot,
                show=None if values is None else form.cleaned_data.get("show_banner"),
            )
            if form.kind == "email"
            else "",
            confirmation=confirmation,
            mark=True,
        )
        token = sign_preview(
            actor=actor,
            configuration=configuration,
            patch=patch,
            salt=salt,
            snapshot=fingerprint,
        )
        if len(token) > 256_000:
            raise ValueError("Content preview is too large.")
    except (UserFacingError, Refused):
        # A refusal for the review dialog, or one already on the form.
        raise
    except (ConfigError, ValueError):
        form.add_error(
            None,
            ValidationError(
                "Check the content and placeholders. Referenced email templates cannot "
                "be removed. Large content or many affected schedules may need "
                "smaller edits.",
                code="candidate_refused",
            ),
        )
        raise Refused() from None
    upcoming, sent, stopped = _affected_rows(
        affected,
        campaign,
        base.document(),
        configuration.mode,
        campaign_email_names(configuration.active_configuration, campaign.pk),
    )
    return {
        "before": before,
        "after": after,
        # One legend above both samples (content-review.html), for every
        # kind of mark either holds (#3227 D19).
        "legend": frozenset().union(
            *((sample or {}).get("marks", ()) for sample in (before, after))
        ),
        "legend_email": form.kind == "email",
        "removing": values is None,
        # Said once the change is applied (#4400).
        "plain_left": plain_text_left(previous and previous["values"], values),
        # Said once above both samples (content-review.html, #3261).
        "counts_now": counts_now(previous["values"] if previous else None, values),
        "affected": upcoming,
        "already_sent": sent,
        "stays_stopped": stopped,
        "past": _past(
            base.document(), patch, campaign, configuration, {r.row.id for r in stopped}
        )
        if affected
        else None,
        "preview": token,
    }


def _preview(
    request,
    service,
    actor,
    state,
    campaign,
    form,
    label,
    previous,
    slot,
    salt,
    note,
    stale=None,
    key=None,
):
    """Preview changes (or a direct save) of the editor: ``review_change``, drawn.

    Preview changes' answer is the review dialog's fragment
    (``content-review.html``, #750): a fictional sample of the current and
    proposed content, the schedules the new text switches, and the signed
    preview that the dialog's Apply posts back here (``confirm``). Delete this
    email and Remove this page's text get theirs (#3268,
    ``content-remove-review.html``): what goes, and what is left. A
    refusal of the values is this page again (status 400, with its error
    summary), so it stays on the form. A stale page, an unchanged request
    (the page's change gate keeps it out of reach) and removing an email a
    schedule still sends (the button is unavailable then, so only a race
    reaches it) are refusals the dialog shows.

    ``note`` is a retired receipt closing note that the confirmation email
    editor showed folded into the body (receipt_note); the same request
    removes it, so the saved email alone carries that text from then on.
    ``stale`` keeps the saved text's re-save notice on a refused preview, so
    the Admin still sees why the re-save is needed (#832). ``key`` is a
    direct save's request key inside the campaign wizard (#1404 PR 4b,
    ``admin_editing.direct_key``): the preview is signed with it and
    returned as the signed token, which ``campaign_wizard.save_step``
    confirms at once, instead of the review. A direct save's refusals are
    all the page (status 400) with its error summary, as #1404 PR 4b
    keeps them.
    """
    try:
        result = review_change(
            service, actor, state, campaign, form, previous, slot, salt, note, key
        )
    except Refused as refused:
        return _page(
            request,
            form,
            campaign,
            label,
            status=400,
            stale=stale,
            refusal=refused.refusal,
            summary=True,
        )
    if key is not None:
        return result
    return render(
        request,
        "stewardship/content-remove-review.html"
        if result["removing"]
        else "stewardship/content-review.html",
        {
            "label": label,
            "before": result["before"],
            "after": result["after"],
            "legend": result["legend"],
            "legend_email": result["legend_email"],
            "email": result["legend_email"],
            "counts_now": result["counts_now"],
            "plain_left": PLAIN_TEXT_LEFT if result["plain_left"] else "",
            "affected": result["affected"],
            "already_sent": result["already_sent"],
            "reminder_skips": _(LATER_REMINDER_SKIPS)
            if any(row.kind == "reminder" for row in result["already_sent"])
            else "",
            "stays_stopped": result["stays_stopped"],
            "past": result["past"],
            "preview": result["preview"],
        },
    )


@dataclass(frozen=True)
class StoppedRow:
    """A schedule whose send is stopped, which a content change keeps stopped.

    ``row`` is its ``schedule_table.ScheduleRow``; ``families`` is how many
    Families Send to the rest would email now (the Families the stop
    skipped, counted as the Mail queue's offer line counts them), or None
    while the Family list is being refreshed.
    """

    row: object
    families: int | None


def _stopped(rows, campaign, mode):
    """The ``StoppedRow`` of each of ``rows`` whose send is stopped now.

    A send is stopped when its schedule's current revision has a stop in
    force in ``mode`` and, in Production, the campaign's Production cycle
    (#531). Applying a change to its email carries that stop to the new
    revision (#2553, frozen file 0216), so the review lists it apart.
    """
    if not rows:
        return []
    cycle = campaign.production_cycle if mode == "production" else 0
    definitions = list(
        ScheduleDefinition.objects.filter(
            campaign_id=campaign.pk, pk__in=[row.id for row in rows]
        )
    )
    stopped = {str(key) for key in stopped_definitions(definitions, mode, cycle)}
    return [
        StoppedRow(
            row=row,
            families=owed_afresh(campaign.pk, row.id, row.kind, mode, cycle),
        )
        for row in rows
        if row.id in stopped
    ]


def _owed_now(campaign, key, kind, mode, cycle):
    """How many Families a new revision of a schedule is owed, or None unknown.

    ``owed_afresh``, except before the Family links are made, when there is
    no Family to count. The count is only shown, so one that fails is logged
    and left out: its savepoint keeps the review's transaction usable.
    """
    if campaign.active_token_generation_id is None:
        return None
    try:
        with transaction.atomic():
            return owed_afresh(campaign.pk, key, kind, mode, cycle)
    except DatabaseError as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            name_class=True,
        )
        return None


def _past(document, patch, campaign, configuration, stopped):
    """What the review says of switched emails whose send time has passed (#3776).

    A new text makes a new revision of each schedule that sends it, due at
    once when its time has passed, so every Family still owed the email gets
    it: one whose email failed, or who was skipped and can be emailed now. A
    schedule in ``stopped`` stays stopped, and one that planning's own rules
    owe to no Family now (``owed_afresh``) sends nothing, so neither is
    named; one whose Families cannot be counted now is. A reminder's count is
    left out while a later one is owed too, since a Family gets only the
    latest (``plan_recovery``). Returns
    ``past_sends``'s answer, or None when nothing goes out. It is only shown,
    never signed: a count that moves on does not refuse Apply.
    """
    mode, values = configuration.mode, campaign.active_configuration.values
    cycle = campaign.production_cycle if mode == "production" else 0
    now = admin_editing.database_now()
    prior = {
        row["id"]: row["values"]
        for row in document["sections"].get("schedules", [])
        if row["values"]["campaign_id"] == str(campaign.pk)
        and row["values"].get("kind") in FAMILY_MAIL
    }
    changes, families = [], {}
    for row in patch:
        key = row["id"]
        if row["section"] != "schedules" or key in stopped:
            continue
        after = prior[key] | row["values"]
        if not time_passed(after, values["timezone"], now):
            continue
        count = _owed_now(campaign, key, after["kind"], mode, cycle)
        if count == 0:
            continue
        families[key] = count
        changes.append({"operation": "update", "id": key, "values": after})
    if not changes:
        return None
    later = set()
    if len(changes) == 1 and changes[0]["values"]["kind"] == "reminder":
        [key], zone = families, values["timezone"]
        since = schedule_local.instant(changes[0]["values"], zone, now)
        later = {
            other
            for other, saved in prior.items()
            if other != key
            and saved["kind"] == "reminder"
            and since <= schedule_local.instant(saved, zone, now) <= now
            and _owed_now(campaign, other, "reminder", mode, cycle) != 0
        }
        if later:
            families[key] = None
    past = past_sends(
        changes,
        prior,
        mode=mode,
        campaign=campaign,
        window=values,
        now=now,
        names=campaign_email_names(
            configuration.active_configuration,
            campaign.pk,
            [row for row in patch if row["section"] == "content" and "values" in row],
        ),
        sent={
            key
            for key, counts in work_summary(campaign.pk).items()
            if (counts["delivered"] or counts["covered"])
            and key not in later.union(families)
        },
        families=families,
    )
    return None if past and past["sends"] == "never" else past


def _affected_rows(affected, campaign, document, mode, names=None):
    """The schedules a content change switches, as the review lists them.

    Returns ``(upcoming, sent, stopped)``: ``schedule_table.ScheduleRow``
    rows in sending order, named as Dates and mail schedules names them
    (Reminder 1, Reminder 2, ...), split by whether each has already run,
    and, apart from both, the ``StoppedRow`` of each whose send is stopped
    in ``mode`` (``_stopped``): applying keeps those stopped, and Send to
    the rest on the Mail queue then sends the new text. Apply switches
    every one of them (``revision_patch``: the old email is removed, so no
    schedule may keep it), but a Family that already got a schedule's email
    is never sent it again, so the review lists the sent ones apart. The
    numbering covers all the campaign's schedules, not only these, so a
    reminder keeps the number it has everywhere else. Each dated row's
    ``due`` is its UTC moment, shown in the browser's time zone (#558); a
    digest has none and is listed as recurring.

    Report emails (#1786) are schedule records too, but they send no email
    template, so no content change switches one, and the schedule table
    cannot describe one (#2029): they are left out. Only reminders are
    numbered, so leaving them out keeps every reminder's number. ``names``
    are the emails' readable names before the change (#3421).
    """
    saved = sorted(
        (
            row
            for row in document["sections"].get("schedules", [])
            if row["values"]["campaign_id"] == str(campaign.pk)
            and row["values"].get("kind") != "report"
        ),
        key=schedule_order,
    )
    ids = {str(schedule["id"]) for schedule in affected}
    rows = [
        row
        for row in schedule_rows(
            saved,
            campaign.active_configuration.values,
            shown_summary(campaign.pk),
            timezone.now(),
            names,
        )
        if row.id in ids
    ]
    # Preparing and sending ones are still in progress: the change waits for
    # them (the review says so), so only finished sends are listed apart. A
    # failed one (status() gives it only when no Family was delivered) sent
    # nothing, so no Family is protected from a resend: it stays listed with
    # the schedules the change switches.
    done = {"sent", "done"}
    stopped = _stopped(rows, campaign, mode)
    kept = {item.row.id for item in stopped}
    rows = [row for row in rows if row.id not in kept]
    return (
        [row for row in rows if row.status not in done],
        [row for row in rows if row.status in done],
        stopped,
    )


@require_http_methods(["GET", "HEAD", "POST"])
def content_settings(request, campaign_id, kind=None, slot=None, revision_id=None):
    """Browse and edit content without installing YAML or accessing a real Family.

    An editor's POST is Preview changes (``preview``, answered with the
    review dialog's fragment, #750) or the dialog's Apply (``confirm``),
    whose change the dialog follows before returning to Pages and emails.
    Inside the campaign wizard the editor posts ``save`` instead (#1404 PR 4b): the
    same checks and signed preview, recorded at once by
    ``campaign_wizard.save_step`` once the work transaction has ended, and
    answered with the change's status, which the page follows.
    """
    try:
        service = runtime()
        actor = principal(request, service)
        salt = preview_salt(campaign_id, kind, slot, revision_id)
        # Only an editor GET may ask to start from the default text.
        start = (
            request.method != "POST"
            and kind is not None
            and filters(request.GET, allowed={"start"}) == {"start": "default"}
        )
        # The list's own address names its tab; one that it hasn't shows the first.
        if request.method != "POST" and kind is None:
            filters(request.GET, allowed={"tab"})
        elif request.GET and not start:
            raise ValueError("Invalid content parameters.")
        if request.FILES:
            raise ValueError("Invalid content parameters.")
        action = None
        if request.method == "POST":
            fields = set(ContentForm.base_fields) - (
                {"subject"} if kind == "page" else set()
            )
            # Only Family emails carry the campaign banner choice (#248).
            if kind == "email" and slot in BANNER_EMAILS:
                fields.add("show_banner")
            action = form_action(request.POST, preview_fields=fields, direct=True)
            if kind is None:
                raise ValueError("The catalog is read-only.")
            if action == "confirm":
                return confirm(
                    request,
                    service,
                    actor,
                    salt=salt,
                    current_scope=_scope,
                    over_users=stale_text,
                )
        # A direct save's key; a repeat of it is answered with its first
        # change's status before the form is checked again (#1486).
        key = direct_key(request.POST) if action == "save" else None
        if key is not None and (
            repeat := campaign_wizard.repeated_save(request, actor, key)
        ):
            repeat["Cache-Control"] = "no-store"
            return repeat
        saved = None
        with (
            read_transaction()
            if request.method in {"GET", "HEAD"}
            else work_transaction()
        ):
            state = _state(service)
            configuration, campaign = state[0], _content_campaign(state, campaign_id)
            if kind is None:
                response = _catalog(request, configuration, campaign)
            else:
                try:
                    label, previous, note, shown = editor_content(
                        configuration, campaign, kind, slot, revision_id
                    )
                except LookupError as error:
                    # A saved email is a new revision, so the one an open
                    # editor names is gone once somebody else saved it.
                    if type(error) is LookupError:
                        if request.method == "POST" and not same_but_users(
                            request.POST.get("base_digest"), configuration
                        ):
                            raise stale_text() from None
                        earlier = kind == "email" and earlier_refusal(
                            configuration, campaign.pk, slot, revision_id
                        )
                        if earlier:
                            raise earlier from None
                    raise
                # An own page (#1063) has no default text.
                own = is_own_page(kind, slot)
                if start and own:
                    raise LookupError("This page has no default text.")
                # "?start=default" only pre-fills the form: it starts an empty
                # slot or resets a configured one, and nothing changes until
                # the Admin previews and applies it like any other edit.
                initial = (
                    default_initial(kind, slot)
                    if start
                    else (shown or {}) | {"generate_text": text_is_generated(shown)}
                ) | {"base_digest": configuration.active_configuration.digest}
                form = ContentForm(
                    request.POST if request.method == "POST" else None,
                    kind=kind,
                    slot=slot,
                    initial=initial,
                    banner=_shows_banner(campaign, kind, slot),
                    campaign=campaign.active_configuration.values,
                )
                # The same plain-language field help the setup wizard shows;
                # long help opens from an "i" beside the label.
                setup_help.apply(form, setup_help.CONTENT)
                response = (
                    _preview(
                        request,
                        service,
                        actor,
                        state,
                        campaign,
                        form,
                        label,
                        previous,
                        slot,
                        salt,
                        note,
                        stale_markup(shown),
                        key,
                    )
                    if request.method == "POST"
                    else _page(
                        request,
                        form,
                        campaign,
                        label,
                        default_url=None
                        if start or own
                        else request.path + "?start=default",
                        # A folded closing note is saved text too, so the
                        # default link offers a reset, not a start.
                        saved=shown is not None,
                        started=start,
                        # Only the saved text, not a default being started.
                        stale=None if start else stale_markup(shown),
                        folded=note is not None,
                        keep=_keep(kind, slot, previous, note),
                        remove_unavailable=removal_reason(
                            configuration, campaign, previous, note
                        ),
                        save_focus=f"content-page-{slot}"
                        if kind == "page"
                        else f"email-{slot}-title",
                    )
                )
                if isinstance(response, str):
                    saved, response = response, None
        if saved is not None:
            response = campaign_wizard.save_step(
                request,
                service,
                actor,
                token=saved,
                salt=salt,
                current_scope=_scope,
                campaign_id=campaign_id,
                over_users=stale_text,
            )
        # Recheck access after the observation ends, so a GET's read-only
        # snapshot cannot hide a revocation committed while it rendered.
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Content access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except (KeyError, IndexError):
        # A plain LookupError is this view's "not found" (an unknown
        # campaign, slot or revision raises one on purpose), but only a
        # defect raises these two subclasses here. Let them reach Django's
        # closed 500 boundary, logged with their traceback, rather than
        # answer an unknown page (#2034; #2029's KeyError looked like one).
        raise
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
        StaleRecordError,
        signing.BadSignature,
    ) as error:
        return error_response(error)


def plain_text(source):
    """What the server makes of HTML source: cleaned HTML, plain text, removals.

    Request-free, for the editors' live preview (``plain_text_preview``,
    which ``pk-admin content preview --html`` shared until #2780): ``html`` is the
    sanitized HTML, ``text`` the plain text generated from it and
    ``removed`` the markup the sanitizer drops, in plain words. Nothing
    saves. Source the sanitizer cannot read raises ``ValueError``.
    """
    prepared = prepare_content(source)
    return {
        "html": prepared.html,
        "text": prepared.text,
        "removed": removed_markup(source),
    }


@require_POST
def plain_text_preview(request):
    """Return what the server makes of posted HTML source; nothing saves.

    One response serves both live previews in the content editors (setup and
    campaign): the sanitized HTML, the same HTML as the writing area draws it
    (``visual``, each image by its link), the plain text shown read-only while
    it is made from the email text, and a plain-language list of markup the
    sanitizer removed. The browser never
    renders the raw source itself. Only the HTML field (and the CSRF token)
    is accepted, from a currently authorized Administrator, and the read-only
    authorization never renews the idle session.
    """
    try:
        if (
            set(request.POST) - {"html", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("html")) != 1
        ):
            raise ValueError("Only one HTML value is accepted.")
        service = runtime()
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Content access was revoked.")
        answer = plain_text(request.POST["html"])
        # Each image by its link, for the writing area alone (visual_html, #3268).
        answer["visual"] = visual_html(answer["html"])
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
    ) as error:
        return error_response(error)
    response = JsonResponse(answer)
    response["Cache-Control"] = "no-store"
    return response
