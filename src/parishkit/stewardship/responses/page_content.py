"""Selected immutable page blocks with explicitly public substitution defaults."""

from datetime import date

from django.db.models import Q

from parishkit.stewardship.accounts.configuration_models import AppliedIntegration
from parishkit.stewardship.accounts.content_defaults import drawn_page
from parishkit.stewardship.accounts.content_forms import LEGACY_PAGE_REFERENCES
from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.campaigns.family_pages import own_pages, parts
from parishkit.stewardship.jobs.campaign_mail_values import (
    document_parish,
    giving_url,
)
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.buttons import page_buttons
from parishkit.stewardship.web.content import (
    FAMILY_SEND_PLACEHOLDERS,
    PLACEHOLDERS,
    cut_at_parts,
    render_template,
    validate_template,
    without_parts,
)
from parishkit.stewardship.web.presentation import campaign_year, parish_date
from parishkit.stewardship.web.presentation import phone as format_phone


def reply_to(configuration_id):
    """The applied outgoing-mail Reply-to address that ``parish_email`` shows."""
    row = AppliedIntegration.objects.filter(
        configuration_id=configuration_id, kind="email"
    ).first()
    return row.settings["reply_to"] if row else ""


def public_substitutions(parish, campaign):
    """Never look up a Family or credential when rendering a public campaign page."""
    return public_values(
        {
            "name": parish.name,
            "website": parish.website,
            "phone": parish.phone,
            "email": reply_to(parish.configuration_id),
            "online_giving_url": parish.online_giving_url,
            "date_format": parish.date_format,
        },
        campaign.values,
    )


def public_values(parish, campaign):
    """Pure public values shared by page rendering and concurrency projection.

    Dates use the parish's own ``date_format`` so worker-rendered receipts
    and request-rendered pages agree.
    """
    style = dates.normalized(parish.get("date_format"))
    values = dict.fromkeys(PLACEHOLDERS - FAMILY_SEND_PLACEHOLDERS, "")
    values.update(
        parish_name=parish["name"],
        parish_website=parish["website"],
        parish_phone=format_phone(parish["phone"]),
        parish_email=parish.get("email", ""),
        online_giving_url=giving_url(parish),
        campaign_name=campaign["name"],
        campaign_start=parish_date(date.fromisoformat(campaign["start_date"]), style),
        campaign_end=parish_date(date.fromisoformat(campaign["end_date"]), style),
        campaign_timezone=campaign["timezone"],
        campaign_year=campaign_year(campaign),
        generic_family_url="/",
    )
    return values


def family_page_slots(configuration):
    """The same displayed slots control rendering and substitution dependencies."""
    # The optional closing page has no module; it shows whenever its content
    # is selected and non-empty.
    slots = {"welcome", "closing", "review", "thank_you"} | set(
        configuration["modules"]
    )
    if "census" in configuration["modules"]:
        slots.add("member_census")
    if configuration["additional_information"]:
        slots.add("additional")
    return slots | own_pages(configuration).keys()


def public_content_dependencies(document, configuration, campaign_id):
    """Pin only public values actually interpolated into displayed page blocks."""
    if document is None:
        return {}
    sections = document["sections"]
    slots = family_page_slots(configuration)
    selected = configuration["content_versions"].values()
    names = set()
    for record in sections.get("content", []):
        value = record["values"]
        if (
            value["campaign_id"] == str(campaign_id)
            and value["kind"] == "page"
            and value["slot"] in slots
            and (
                value["slot"] not in LEGACY_PAGE_REFERENCES or record["id"] in selected
            )
        ):
            names.update(validate_template(without_parts(value["html"])[0]))
    if not names:
        return {}
    values = public_values(document_parish(document), configuration)
    return {name: values[name] for name in names}


def render_pages(configuration_id, campaign, slots, substitutions):
    """Read only selected page revisions, then escape and sanitize every expansion.

    The one way a page's text reaches anybody, so its buttons are drawn here
    (``page_buttons``, #3357).
    Hosted-file placeholders (#346) expand to this deployment's public links.
    A revision that is exactly an earlier default of a page whose old text
    no longer fits the form draws today's default (``drawn_page``, #2998).

    Returns each slot's HTML. A text that places form parts (#1063) is instead
    the list ``cut_at_parts`` gives, for the form's script to draw the parts
    between: it is cut before anything is filled in, so no value can name one.
    """
    from parishkit.stewardship.accounts.hosted_file_content import links_for
    from parishkit.stewardship.accounts.hosted_files import public_origin

    rows = list(
        ContentVersion.objects.filter(
            Q(record_id__in=campaign.values["content_versions"].values())
            | ~Q(slot__in=LEGACY_PAGE_REFERENCES),
            configuration_id=configuration_id,
            campaign_id=campaign.record_id,
            kind="page",
            slot__in=slots,
        )
    )
    # An untouched earlier default draws as today's (#2998, drawn_page).
    drawn = {row.slot: drawn_page(row.slot, row.html, row.text)[0] for row in rows}
    files = links_for(public_origin(), *drawn.values())

    def finished(html):
        """One piece of a text as a Family sees it."""
        return page_buttons(
            render_template(html, substitutions, html=True, files=files)
        )

    result, placed = {}, parts(campaign.values)
    for slot, html in drawn.items():
        pieces = cut_at_parts(html) if slot in placed else [html]
        if len(pieces) == 1:
            result[slot] = finished(html)
            continue
        pieces[::2] = [finished(piece.strip()) for piece in pieces[::2]]
        result[slot] = pieces
    return result
