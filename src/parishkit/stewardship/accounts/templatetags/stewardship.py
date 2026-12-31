"""Only typed values reach the canonical display functions; HTML stays escaped."""

import re
from datetime import date, time
from math import ceil
from urllib.parse import urlsplit

from django import template
from django.template.loader import render_to_string
from django.template.loader_tags import BlockNode, ExtendsNode, IncludeNode
from django.templatetags.static import static
from django.urls import Resolver404, resolve, reverse
from django.utils.html import conditional_escape, format_html, json_script, strip_tags
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from parishkit.stewardship.accounts import admin_navigation, stages
from parishkit.stewardship.campaigns.configuration import REMINDER_WORKGROUP_NAME
from parishkit.stewardship.pipeline import Decision
from parishkit.stewardship.source.source_status import source_status_label
from parishkit.stewardship.web import (
    dates,
    design_tokens,
    presentation,
    refusal_levels,
    review_live,
    stat_tiles,
)
from parishkit.stewardship.web.buttons import page_buttons as drawn_buttons
from parishkit.stewardship.web.buttons import portal_classes
from parishkit.stewardship.web.exports import DEFAULT_EXPORT_FORMAT
from parishkit.stewardship.web.review_worklist import clamp_name, labelled_name

register = template.Library()
# A review region's item key, token and seen token (#2174,
# web/review_live.py): the values the server compares a region's read
# with, and (seen) what ui-v1.js compares to tag a redrawn item.
register.filter("live_key", review_live.item_key)
register.filter("live_token", review_live.item_token)
register.filter("live_seen", review_live.seen_token)
# A refusal's notice level from its HTTP status (#3100,
# web/refusal_levels.py), which components/refusal-notice.html draws.
register.filter("refusal_level", refusal_levels.refusal_level)
for name in (
    "number",
    "duid",
    "phone",
    "phone_lines",
    "contact_none_given",
    "usd",
    "percentage",
    "out_of",
    "instant",
):
    register.filter(name, getattr(presentation, name))


@register.filter
def call_link(value):
    """A stored phone number as a link that starts a call (#4388).

    It reads as ``|phone`` shows it, so that is also what a screen reader
    says, and it may stand in a translated sentence: only this link is marked
    safe, with the number escaped, and its spaces don't break. Text that is
    not a number is returned plain, for the template to escape. A browser that
    translates the page leaves the number as it is.
    """
    shown = presentation.phone(value)
    target = presentation.call_target(value)
    if not target:
        return shown
    return format_html(
        '<a class="call-link" href="{}" translate="no">{}</a>',
        target,
        shown.replace(" ", "\u00a0"),
    )


@register.simple_tag
def accent_sheet():
    """The address of the one accent sheet a page loads: the parish's palette's.

    Every base template links it (#3012). The palette is the one lent to the
    request (``design_tokens.current_palette``), not a context value, so a
    page drawn without the request has it too.
    """
    palette = design_tokens.current_palette()
    if palette is design_tokens.TEAL:
        return static("stewardship/stewardship-accent.css")
    return static(f"stewardship/palettes/accent-{palette.code}.css")


@register.simple_tag
def palette_sheet():
    """The link to the palette's chart and content editor colours, or nothing
    in teal, whose values are the ones ``chart-v1.css`` and
    ``content-editor-v1.css`` hold. It comes right after either (#3012)."""
    palette = design_tokens.current_palette()
    if palette is design_tokens.TEAL:
        return ""
    return format_html(
        '<link rel="stylesheet" href="{}">',
        static(f"stewardship/palettes/charts-editor-{palette.code}.css"),
    )


@register.simple_tag
def stat_tiles_row(labelledby="", label="", tiles_id=""):
    """A stat-tile row's name attribute and toggletip id prefix (#1540).

    Raises (see ``stat_tiles.row_name``) when the row has no name.
    """
    (attribute, value), prefix = stat_tiles.row_name(labelledby, label, tiles_id)
    return {"name": format_html('{}="{}"', attribute, value), "prefix": prefix}


# The direction arrows a comparison line starts its change with ("↑ 12.5%
# more"); the words after them already say the direction.
ARROWS = re.compile("([↑↓→])")


@register.filter
def arrows_hidden(text):
    """``text`` escaped, with each direction arrow hidden from screen readers.

    Stat tile lines such as "Last year on day 3: 30 (↑ 33.3% more)" carry
    the direction in words too, so a screen reader announcing "up arrow"
    only repeats it (#1637). The arrow stays visible.
    """
    return mark_safe(
        ARROWS.sub(r'<span aria-hidden="true">\1</span>', str(conditional_escape(text)))
    )


@register.filter
def page_buttons(html):
    """A sanitized sample's HTML, safe to draw, with its buttons drawn (#3357)."""
    return mark_safe(drawn_buttons(html))


@register.filter
def underscore_breaks(text):
    """``text`` escaped, with a line-break opportunity after each underscore.

    An identifier such as a System logs event name ("credential_cipher_
    batch_migrated") has no spaces, so it would set its column's minimum
    width; ``<wbr>`` lets it wrap between its words instead (#2280). The
    text, its accessible name and a copy of it are unchanged.
    """
    return mark_safe(str(conditional_escape(text)).replace("_", "_<wbr>"))


# A markup tag (left as it is), or a word with an "@" in it.
ADDRESS_OR_TAG = re.compile(r"(<[^>]*>)|[^\s<>]+@[^\s<>]+")
# Where an email address may break: before its "@" or a dot, but never before
# the full stop that ends the sentence it stands in.
ADDRESS_PART = re.compile(r"(?=[@.]\w)")


@register.filter
def address_breaks(value):
    """Text with each email address in it breaking only between its parts.

    A narrow cell whose words may break anywhere cuts a long address in the
    middle of a word. ``<wbr>`` before each "@" and dot gives it better
    places (#3759), and the ``email-address`` span
    (stewardship-parts.css) keeps one that fits a line whole. Plain text is
    escaped first; text already marked safe keeps its markup. The words, and
    a copy of them, are unchanged.
    """

    def parts(match):
        """A tag as it is; an address with its line-break opportunities."""
        if match[1]:
            return match[1]
        address = ADDRESS_PART.sub("<wbr>", match[0])
        return f'<span class="email-address">{address}</span>'

    return mark_safe(ADDRESS_OR_TAG.sub(parts, conditional_escape(value)))


@register.filter
def scope_label(scope):
    """A population scope's words, as the Families counted choice says them.

    ``reports.participation.SCOPE_LABELS`` is their one place (#2324), so an
    export's or a report email's page names the population exactly as the
    Response dashboard does; imported here so template loading never pulls
    the reports package in at startup.

    Any scope but "historical", including "", gets the "current" words so
    the tag never fails; the export page shows no Families counted row at all
    for an export that counts no population (a campaign archive, whose
    parameters carry no ``population_scope``).
    """
    from parishkit.stewardship.reports.participation import SCOPE_LABELS

    return SCOPE_LABELS["historical" if scope == "historical" else "current"]


@register.simple_tag
def families_counted_label():
    """The Families counted choice's own name, from its one place (#2324)."""
    from parishkit.stewardship.reports.participation import SCOPE_CHOICE_LABEL

    return SCOPE_CHOICE_LABEL


@register.simple_tag
def chart_portal_tokens():
    """The portal colours a chart specification names, light then dark.

    A JSON script for chart-v1.js (components/chart-scripts.html): a
    converted page (#2759) loads no classic sheet to declare these tokens,
    so the script names a specification's colours from it.
    """
    return json_script(design_tokens.CHART_PORTAL_VALUES, "chart-portal-tokens")


@register.simple_tag
def fixed_population(scope):
    """A one-population page's fixed line: "Families counted: <population>".

    A Reports and queries page that cannot offer the Families counted
    choice names its population in the choice's own words (ui-conventions
    "Population of report figures", #2324), so the reader can tell it from
    the pages that offer the choice. Both words come from their one place,
    ``reports.participation``.
    """
    from parishkit.stewardship.reports.participation import SCOPE_CHOICE_LABEL

    return f"{SCOPE_CHOICE_LABEL}: {scope_label(scope)}"


@register.filter
def share_name(share):
    """A worded share method by its short label, the full one its tooltip.

    ``reports.financial.share_name`` (#2198), imported here so template
    loading never pulls the reports package in at startup.
    """
    from parishkit.stewardship.reports.financial import share_name as name

    return name(share)


@register.simple_tag
def reminder_workgroup_name():
    """The displayed name of the campaign's reminder exclusion setting (#1061).

    Templates take it from its one source, so renaming it is one line.
    """
    return _(REMINDER_WORKGROUP_NAME)


@register.simple_tag
def source_changed_sample(kind):
    """The longest changed-data notice of ``kind`` ("retrying" or "failed",
    or either with "_reference" for a dangling reference's), for a region's
    invisible reserve copies (#2911; failure_notice.SAMPLES)."""
    from parishkit.stewardship.source.failure_notice import SAMPLES

    return SAMPLES[kind]


@register.simple_tag
def stage_queued():
    """The Start the load box's waiting sentence (``stages.QUEUED``, #1916).

    Templates take it from its one source, so every page says it alike.
    """
    return str(stages.QUEUED)


@register.simple_tag
def step_tip_side(number, total):
    """Which edge a step bar segment's tooltip is anchored to (#1402).

    "start", "middle" or "end" for the first, middle or last third of the
    bar, the Family step bar's rule (family-v1.js ``paintTrack``), so a
    tooltip at most 60% of the viewport wide never runs off a phone.
    ``number`` counts from 1.
    """
    index = number - 1
    return (
        "start" if index < total / 3 else "middle" if index < 2 * total / 3 else "end"
    )


# A download step's button names (ui-conventions "Downloaded files", Export
# actions, "A download step"; #2411): Download, as the step's heading says,
# rather than the row's usual "Export XLSX" and "Export PDF".
DOWNLOAD_LABELS = {
    "xlsx": gettext_lazy("Download spreadsheet (XLSX)"),
    "pdf": gettext_lazy("Download PDF"),
}
# Ministry requests' extra PDF (#4306), named for what it is for.
TYPING_LABEL = gettext_lazy("Export list for typing (PDF)")


@register.inclusion_tag("stewardship/components/export-actions.html")
def export_actions(
    *formats,
    name,
    label="",
    disabled="",
    enabled=True,
    describedby="",
    own_order=False,
    tip="",
    tip_more="",
    zone_choice=False,
    zone_value=None,
    sync=False,
    reserve=True,
    download=False,
    empty=None,
    typing=False,
    typing_off="",
):
    """One export's row of small "Export XLSX" … buttons (#1679, #1190).

    Usage: ``{% export_actions "csv" "xlsx" "pdf" name="financial"
    enabled=mutable %}`` inside the export's form. Each button posts its
    own ``format``, so there is no format menu and no separate Download
    button (ui-conventions "Downloaded files", Export actions).

    ``formats`` are the download's offered values. The default
    (``DEFAULT_EXPORT_FORMAT``, XLSX) comes first and the rest keep the
    given order, so no form picks its own default; ``own_order`` keeps the
    given order for a document (the Campaign comparison's PDF summary).
    ``name`` prefixes the row's element ids; ``label``
    is the row's group name, telling apart two rows on one page.
    ``disabled`` names one offered format shown but unavailable (Ministry
    requests' PDF above its row limit); ``enabled=False`` makes every button
    unavailable (other campaign work holds exports). ``describedby`` names
    the element ids that describe every button (the line saying why, or a
    complete gate's hint). ``tip`` is the toggletip text closing the row, and
    ``tip_more`` an optional sentence added to it (the Family timeline's
    "It includes the Family code."); a tip is only for what the buttons
    cannot say, such as what the file leaves out, never the file's count,
    scope or columns (ui-conventions "Downloaded files", Export actions).

    Time zone (ui-conventions "Downloaded files", Time zones): the row posts
    the browser's zone in a hidden ``browser_timezone`` field, which
    ``ui-v1.js`` fills (``data-browser-zone``); ``zone_value`` posts that
    value instead (the Response dashboard's drawn zone). ``zone_choice`` is
    for a page that lets the reader view its times in UTC (System logs
    only): a "Times in" menu of UTC and the browser's zone, which ``ui-v1.js``
    adds and selects (``data-browser-timezone``), posted as ``timezone``.
    ``sync`` makes the buttons a ``data-table-sync`` node, redrawn from each
    applied view, for a row whose unavailable format follows the filters.
    ``reserve=False`` drops the status line's reserved height, for a row
    drawn with every button unavailable that nothing on the page enables
    again (a Ministry leader's Step 1 while the menu greys Review in bulk
    out, #2405): no export can start, so no note or refusal can come, and
    the reason that follows sits right under the buttons. ``download``
    names the buttons for a download step (``DOWNLOAD_LABELS``: "Download
    spreadsheet (XLSX)", "Download PDF"; a Ministry leader's Step 1, #2411)
    instead of "Export …"; it offers only the formats named there.

    ``empty`` is for a row that downloads a list which can be empty (a
    review worklist's, #3427). Given at all, it draws the reason line
    "Nothing to export yet." under the row (``{name}-export-empty``),
    hidden while there is something to export, and makes the buttons and
    that line ``data-table-sync`` nodes, so both follow every applied view
    and in-place answer. While ``empty`` is true every button is
    unavailable as UI-R-013 asks: drawn ``type="button"`` (so it never
    posts) with ``aria-disabled``, so it keeps its place in the tab order,
    and described by that line, as the portal's other unavailable buttons
    with a reason are.

    ``typing`` adds Ministry requests' List for typing (#4306) after the
    formats: a PDF of its own, not another form of the same table.
    ``typing_off`` is the id of the line that says why it can't be made now;
    the button is then unavailable as with ``empty``, and it alone is
    described by that line.
    """
    if not formats or len(set(formats)) != len(formats):
        raise template.TemplateSyntaxError("export_actions: name each format once.")
    if disabled and disabled not in formats:
        raise template.TemplateSyntaxError("export_actions: unknown disabled format.")
    if download and not set(formats) <= set(DOWNLOAD_LABELS):
        raise template.TemplateSyntaxError(
            "export_actions: a download step names only XLSX and PDF."
        )
    # A format's button label; any other is its value in capitals.
    labels = {"jsonl": _("JSON Lines")}
    ordered = (
        formats
        if own_order
        else sorted(formats, key=lambda value: value != DEFAULT_EXPORT_FORMAT)
    )
    # Nothing to export: every button is drawn unavailable (export-actions.html),
    # described by the row's own reason line as well as any other (UI-R-013,
    # #3427).
    if empty:
        describedby = " ".join(filter(None, (describedby, f"{name}-export-empty")))
    buttons = [
        {
            "value": value,
            "label": labels.get(value, value.upper()),
            # The button's whole name when it is not "Export <label>".
            "text": DOWNLOAD_LABELS[value] if download else "",
            "enabled": bool(enabled) and value != disabled,
            # Unavailable, with its reason for a keyboard or screen reader.
            "held": bool(empty),
            "describedby": describedby,
        }
        for value in ordered
    ]
    if typing:
        # Its own reasons only: the row's may be of another button (Export PDF).
        reasons = (f"{name}-export-empty" if empty else "", typing_off)
        buttons.append(
            {
                "value": "typing",
                "text": TYPING_LABEL,
                "enabled": bool(enabled),
                "held": bool(empty or typing_off),
                "describedby": " ".join(filter(None, reasons)),
            }
        )
    return {
        "name": name,
        "label": label or _("Export"),
        "buttons": buttons,
        "tip": " ".join(str(part) for part in (tip, tip_more) if part),
        "zone_choice": zone_choice,
        "zone_value": zone_value,
        "sync": sync or empty is not None,
        "reserve": reserve,
        # None: the row draws no reason line for an empty list.
        "empty": empty if empty is None else bool(empty),
    }


@register.simple_tag
def source_status(status):
    """The shared mark for a Member or Family no longer in ParishSoft (#1216).

    Usage: ``{% source_status row.member_status %}`` or
    ``{% source_status 'missing' %}``. Renders a ``status-badge`` whose text
    is the whole phrase from ``source/source_status.py``, so screen readers
    read the same words and no tooltip is needed; renders nothing for a
    current one (``None`` or ``current``).
    """
    label = source_status_label(status)
    if not label:
        return ""
    return format_html(
        '<span class="status-badge" data-source-status="{}">{}</span>',
        status,
        _(label),
    )


def _viewer_allows(context, capability):
    """Whether the page's viewer holds ``capability`` (#1570, #1885).

    Reads the principal the owning view admitted (``request.principal``), as
    the Admin chrome does; Family sessions hold no Admin role. Presentation
    only: the linked page rechecks access itself. A page rendered with its
    request carries it on the context (``RequestContext.request``; no
    context processor adds a ``request`` variable); a fragment rendered from
    a plain dict may pass it as ``request``.
    """
    from parishkit.stewardship.accounts.policy import Principal, allows

    request = getattr(context, "request", None) or context.get("request")
    principal = getattr(request, "principal", None)
    return (
        isinstance(principal, Principal)
        and bool(principal.roles)
        and allows(principal, capability)
    )


def _may_open_timeline(context):
    """Whether the viewer may open a Family's Timeline (#1570): Administrators
    and Staff hold ``CAMPAIGN_REPORT``, Ministry leaders do not."""
    from parishkit.stewardship.accounts.policy import Capability

    return _viewer_allows(context, Capability.CAMPAIGN_REPORT)


@register.simple_tag(takes_context=True)
def user_timeline_url(context, user_id):
    """A user's Timeline address, or "" when the page draws no link (#1885).

    ``user_id`` is the user's stable record id (``AddressRule.record_id``),
    never their address, so the address never reaches a URL. Without one
    (an address that is not a current user) or for a viewer who may not
    open the Timeline (it needs ``MANAGE_USERS``, Administrators only)
    there is no link, and the page keeps what it showed before.
    """
    from parishkit.stewardship.accounts.policy import Capability

    if not user_id or not _viewer_allows(context, Capability.MANAGE_USERS):
        return ""
    return reverse("admin:user_timeline", args=[user_id])


@register.simple_tag(takes_context=True)
def actor_link(context, actor, default=""):
    """The Admin user who acted, by name, linked to their Timeline (#2259).

    Usage: ``{% actor_link row.decided_by %}``. ``actor`` is an
    ``accounts.actor_names.Actor``: its label (the user's Name, else the
    address, else the page's wording for an account that is gone) links to
    the user's Timeline when it names a current user and the viewer may
    open users' Timelines (``actor_names.actor_url``); otherwise the label
    is shown unlinked, so no reader meets a link that would be refused.
    Plain text (a page's own wording for a system or command-line actor)
    is shown as it is. A blank ``actor`` shows ``default``.
    """
    from parishkit.stewardship.accounts.actor_names import actor_html

    if not actor:
        return default
    request = getattr(context, "request", None) or context.get("request")
    return actor_html(actor, getattr(request, "principal", None))


@register.simple_tag(takes_context=True)
def actor_sentence(context, value):
    """A sentence that names an actor, the actor drawn by ``actor_link`` (#2259).

    Usage: ``{{ event.detail }}`` becomes ``{% actor_sentence event.detail %}``.
    An ``accounts.actor_names.ActorSentence`` shows its words with the actor
    by name, linked as ``actor_link`` links it; any other value is shown as
    plain, escaped text.
    """
    from parishkit.stewardship.accounts.actor_names import ActorSentence

    if not isinstance(value, ActorSentence):
        return conditional_escape(value)
    return format_html(
        "{}{}{}", value.before, actor_link(context, value.actor), value.after
    )


@register.simple_tag(takes_context=True)
def family_timeline_url(context, family_id):
    """A Family's Timeline address, or "" when the page draws no link (#1570).

    ``family_id`` is the Family's campaign record id (``FamilyCampaign.pk``);
    without one (a Family with no campaign record yet) or for a viewer who
    may not open the Timeline there is no link. ``family_link`` and Find a
    Family's results share this one decision.
    """
    if not family_id or not _may_open_timeline(context):
        return ""
    return reverse("admin:timeline", args=[family_id])


@register.simple_tag(takes_context=True)
def family_link(context, family_id, name, active=None, clamp=False, as_written=False):
    """A Family's name in an Admin table, linked to its Timeline (#1570).

    Usage: ``{% family_link row.family_id row.display_name active=row.active %}``.
    ``name`` is the shared surname-and-heads name, or None when the current
    ParishSoft data no longer has the Family: the shared "Not in ParishSoft"
    badge then stands alone in its place, never an empty link. A blank name
    is treated the same, defensively: every source gives None for a missing
    Family and a placeholder for a present one with no name, so blank should
    not occur.
    ``family_id`` None draws no link, for a page whose names must not open
    the Timeline (a Testing-only list, or a name already linking its row's
    own page). ``active`` False adds the
    "No longer in this campaign" badge after a known name (#1393), outside the link
    (ui-conventions, #1216). ``clamp`` True wraps a known name to at most
    two lines, then clamps it, whole in its tip (a review work table's
    names, #2124). ``as_written`` True keeps a browser from translating a
    known name, never its badge (#4378). The name links only when
    ``family_timeline_url`` gives an address, so every table that names a
    Family links it the same way, for the same viewers.
    """
    shown = conditional_escape(name) if name else source_status("missing")
    if name and clamp:
        shown = clamp_name(name)
    if name and as_written:
        shown = format_html('<span translate="no">{}</span>', shown)
    href = family_timeline_url(context, family_id)
    if href:
        shown = format_html('<a href="{}">{}</a>', href, shown)
    if name and active is False:
        shown = format_html("{} {}", shown, source_status("left"))
    return shown


def _calendar(value):
    """A calendar date from a date or its ISO text; None for blanks, and
    unparseable text unchanged so a page shows it rather than failing."""
    if value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return value
    return value


@register.filter
def setup_test_stages(items):
    """The newest setup test's stage boxes (``setup_mail_views.progress``).

    Test email and Test Slack draw them from the same rows as their Recent
    tests list (#1578), so the page and its polled status region need no
    second copy of the newest test's state.
    """
    from parishkit.stewardship.accounts.setup_mail_views import progress

    return progress(items)


@register.filter
def parish_date(value, style=None):
    """A calendar date, or its ISO text from a JSON projection, in the parish format.

    Templates never format dates themselves (a guard test enforces this);
    unparseable text is shown unchanged rather than failing the whole page.
    """
    value = _calendar(value)
    if value is None or isinstance(value, str):
        return value or ""
    return presentation.parish_date(value, style)


@register.filter
def parish_date_compact(value):
    """:func:`parish_date` in the compact form every Admin table cell uses (#1093).

    "Jan 5, 2027" or "05/01/27" rather than "January 5, 2027", so table rows
    stay short; headings and sentences keep :func:`parish_date`.
    """
    value = _calendar(value)
    if value is None or isinstance(value, str):
        return value or ""
    return dates.format_date(value, compact=True)


@register.filter
def parish_time(value):
    """A wall-clock time, or its ISO text, with the parish style's 12/24-hour clock.

    Seconds are kept only when a schedule really uses them ("9:00:30 AM").
    Unparseable text is shown unchanged rather than failing the whole page.
    """
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        try:
            value = time.fromisoformat(value)
        except ValueError:
            return value
    text = dates.format_time(value)
    if value.second:
        minute = f":{value.minute:02d}"
        text = text.replace(minute, f"{minute}:{value.second:02d}", 1)
    return text


@register.filter
def progress_integer(value):
    """Unsupported component counts select an empty state instead of a render error."""
    if type(value) is not int or value < 0:
        return None
    try:
        presentation.number(value)
    except ValueError:
        return None
    return value


HELP_CONTROL = "stewardship/help-control.html"


def control_includes(nodelist):
    """The ids of the ``{% include %}`` nodes of the Help control in ``nodelist``."""
    return {
        id(node)
        for node in nodelist.get_nodes_by_type(IncludeNode)
        if node.template.var == HELP_CONTROL
    }


def draws_help_control(page, context):
    """Whether the template ``page`` draws the Help control (#3196).

    Read from compiled nodes, so a control in any branch counts: the
    page's own, then each base's up its ``{% extends %}`` chain (a dynamic
    one resolved in ``context``, as error.html's is), leaving out a base's
    control inside a block a template below it replaces. A converted page
    so gets admin-page.html's help slot unless it replaces that block; a
    classic page must draw the control itself after its h1. Good enough
    rather than exact: a control in a child's dead text (outside any block)
    or in a branch not taken still counts; the template tests hold the
    real pages to drawing it once, by their heading.
    """
    replaced = set()
    while page is not None:
        nodes = page.nodelist
        blocks = nodes.get_nodes_by_type(BlockNode)
        hidden = set()
        for block in blocks:
            if block.name in replaced:
                hidden |= control_includes(block.nodelist)
        if control_includes(nodes) - hidden:
            return True
        replaced |= {block.name for block in blocks}
        extends = nodes.get_nodes_by_type(ExtendsNode)
        if not extends:
            return False
        parent = extends[0].parent_name.resolve(context)
        if isinstance(parent, str):
            # Not ExtendsNode.get_parent: its loader history would skip the
            # base this render already found.
            parent = context.template.engine.get_template(parent)
        page = getattr(parent, "template", parent)
    return False


@register.simple_tag(takes_context=True)
def page_help(context):
    """The address the page's Help control opens, or "" for none (#3196).

    The chrome gives it (``help.control.page_help``: the page registry, the
    topics and the reader's role). A page that draws no Help control gets
    no address, so the panel is never drawn without a control to give
    focus back to (UI-R-006). The Admin bases set it as ``page_help``
    before the page's blocks, which draw the control
    (``help-control.html``) and the panel (``help-panel.html``) from it.
    """
    address = (context.get("admin_chrome") or {}).get("page_help")
    page = context.template
    if not address or page is None:
        return ""
    if not draws_help_control(page, context):
        return ""
    return address


# Query fields that order, page or place the results rather than filter them:
# a report's sort, its page number and the browser's time zone.
# The family directory's ``mode`` (Production or Testing rehearsal) is a
# mode of the whole page, set by the site's mode (#2324; before it, a binary
# choice outside its Filters panel, #1535), so it is not counted as one of
# the panel's filters either. Nor is a report's Families counted population
# (``scope``, #2324): a binary choice at the top of the page, which Clear
# filters keeps.
NOT_FILTERS = frozenset({"sort", "page", "zone", "mode", "scope"})


def applied_filters(query, ignore=()):
    """Count a report query's fields that differ from its dataclass defaults.

    A report's query is a frozen dataclass whose defaults are the page's
    unfiltered view (an Additional information default such as "Current
    actionable requests" is the page's normal list, so it does not count).
    Sort, page, zone, mode and scope are left out (``NOT_FILTERS``), as is any field
    named in ``ignore``: one another choice currently overrides.

    As a template filter, ``ignore`` is one comma-separated string
    (``query|applied_filters:"reach,responses"``); it is split into names so
    a field is matched whole, never as a substring ("response" is not
    ignored by "responses").
    """
    if isinstance(ignore, str):
        ignore = tuple(ignore.split(","))
    return sum(
        getattr(query, name) != field.default
        for name, field in query.__dataclass_fields__.items()
        if name not in NOT_FILTERS and name not in ignore
    )


# Also a template filter: an empty report table tells "nothing matches these
# filters" from "nothing to show yet" with the panel's own count (#227), so
# the message and the panel summary never disagree.
register.filter("applied_filters", applied_filters)


@register.tag
def filterpanel(parser, token):
    """Wrap a report's filter form in a collapsible "Filters" panel (#227).

    Usage: ``{% filterpanel query %}<form id="table-filters" …>…</form>
    {% endfilterpanel %}``, or ``{% filterpanel query extra %}`` where
    ``extra`` counts a choice kept outside the query (the Family directory's
    Include mailing columns), or ``{% filterpanel query extra "field" %}``
    where, while that choice is on, the named query field is not counted
    because the choice overrides it (mailing columns always use "By postal
    mail only", so the reader's own Campaign mail can reach is not applied,
    #951). A final bare ``open`` word opens the panel by default; only
    the Family directory passes it (Administrator decision, #227).
    Otherwise the panel starts closed so the report's data comes first,
    and renders open whenever any filter is applied, so an
    applied filter is never hidden behind it, or a filter is refused at its
    field (``filter_error``, #1332), so the error is never hidden either.
    Its summary names how many are applied; that count is a
    data-table-sync node with a stable id, so it follows an in-place Apply
    while the panel and the form keep their elements (ui-v1.js
    ``syncControls``).
    """
    bits = token.split_contents()
    # A trailing bare ``open`` makes the panel open by default.
    opened = bits[-1] == "open"
    if opened:
        bits.pop()
    if len(bits) not in (2, 3, 4):
        raise template.TemplateSyntaxError(
            "filterpanel takes a query, an optional extra choice, the "
            "query field that choice overrides and an optional final open."
        )
    nodelist = parser.parse(("endfilterpanel",))
    parser.delete_first_token()
    return FilterPanelNode(
        [parser.compile_filter(bit) for bit in bits[1:]], nodelist, opened
    )


class FilterPanelNode(template.Node):
    """Render the panel, open with its count when any filter is applied."""

    def __init__(self, arguments, nodelist, opened=False):
        self.arguments = arguments
        self.nodelist = nodelist
        self.opened = opened

    def render(self, context):
        query, extra, overridden = (
            [argument.resolve(context) for argument in self.arguments] + [False, None]
        )[:3]
        ignore = (overridden,) if extra and overridden else ()
        count = applied_filters(query, ignore) + int(bool(extra))
        if count:
            label = ngettext("%(count)s applied", "%(count)s applied", count) % {
                "count": presentation.number(count)
            }
        else:
            label = _("none applied")
        return format_html(
            '<details class="disclosure filter-panel" data-filter-panel{}>'
            '<summary>{}: <span id="table-filters-applied" data-table-sync>{}</span>'
            "</summary>{}</details>",
            mark_safe(" open")
            if count or self.opened or context.get("filter_error")
            else "",
            _("Filters"),
            label,
            # Template output is already escaped and marked safe.
            self.nodelist.render(context),
        )


@register.simple_tag
def whole_dollars(amount):
    """A money cell's amount in whole dollars, its cents kept for screen readers.

    Usage: ``{% whole_dollars row.annual %}`` with a ``MoneyAmount``. A
    narrow table shows "$1,235" (ui-conventions "Table fit and row
    height", #1544); when that rounds away cents, the rounded text is
    hidden from screen readers and the exact "$1,234.50" is read instead,
    so no one hears a figure the downloads do not have.
    """
    shown = amount.whole_display
    if not amount.available or amount.cents % 100 == 0:
        return shown
    return format_html(
        '<span aria-hidden="true">{}</span><span class="visually-hidden">{}</span>',
        shown,
        amount.display,
    )


# One shown amount: an optional minus, "$", grouped dollars and any cents
# ("$99,999.99", "-$12.50", "$1,000"), as MoneyAmount and whole_dollars write
# them.
MONEY_AMOUNT = re.compile(r"-?\$\d{1,3}(?:,\d{3})*(?:\.\d{2})?")


@register.filter
def keep_money(value):
    """Text with each amount of money in it kept on one line (#2258).

    Usage: ``{{ row.answer|keep_money }}``. Each amount ("$99,999.99") is
    wrapped in ``<span class="money">`` (``white-space: nowrap`` in
    stewardship-parts.css), so main's ``overflow-wrap: anywhere`` never breaks
    it inside a squeezed table cell, while the words around it still wrap
    (ui-conventions "Numbers and money"). Plain text is escaped first;
    text already marked safe keeps its markup.
    """
    text = conditional_escape(value)
    return mark_safe(MONEY_AMOUNT.sub(r'<span class="money">\g<0></span>', text))


# A markup tag or HTML character entity (left as it is, so digits in an
# attribute or in an entity such as "&#x27;" are never wrapped), or one
# shown number: a count, a decimal or a percentage as the number,
# percentage and out_of filters write them ("9,999", "12.5%"), with any
# minus and "$" kept with it.
NUMBER_OR_TAG = re.compile(r"(<[^>]*>|&#?\w+;)|-?\$?\d[\d,]*(?:\.\d+)?%?")


@register.filter
def keep_numbers(value):
    """Text with each number in it kept on one line (#2342).

    Usage: ``shown=row.delivered|number|keep_numbers`` in a blocktranslate,
    or ``{{ task.progress.display|out_of|keep_numbers }}``. Each number is
    wrapped in ``<span class="num">`` (``white-space: nowrap`` in the
    family's parishkit.css), so main's ``overflow-wrap: anywhere`` never
    breaks a count in a squeezed table cell's mixed text, while the words
    around it still wrap
    (ui-conventions "Numbers on one line"). Plain text is escaped first;
    text already marked safe keeps its markup untouched.
    """
    return mark_safe(
        NUMBER_OR_TAG.sub(
            lambda m: m[1] or f'<span class="num">{m[0]}</span>',
            str(conditional_escape(value)),
        )
    )


@register.filter
def edited_chips(value):
    """A decision's words with "Accepted (edited)" drawn as "Accepted" and
    the shared Edited chip (#2257, UX conventions "Status indicators").

    Usage: ``{{ row.decision_label|edited_chips }}``. The text is escaped
    first; every other word is kept as it is, so a held-decision line or a
    Timeline line reads as before around the chip. A visually hidden comma
    makes a screen reader say "Accepted, edited". Exports and the CLI keep
    the plain decision word, which this page-only filter never changes.
    """
    text = conditional_escape(value)
    edited = conditional_escape(Decision.ACCEPTED_EDITED.label)
    if edited not in text:
        return text
    chip = render_to_string("stewardship/components/edited-chip.html")
    accepted = conditional_escape(Decision.ACCEPTED.label)
    shown = f'{accepted}<span class="visually-hidden">,</span> {chip}'
    return mark_safe(text.replace(edited, shown))


@register.filter
def edited_split(label):
    """A stage chip's word and whether it is the edited decision (#2257).

    Usage: ``{% with stage=row.stage_label|edited_split %}``: ``stage.0``
    is the chip's word ("Accepted" for "Accepted (edited)", else the label
    as it is) and ``stage.1`` is True when the Edited chip follows the
    stage chip, beside it rather than nested inside it.
    """
    if label == Decision.ACCEPTED_EDITED.label:
        return Decision.ACCEPTED.label, True
    return label, False


@register.simple_tag
def filter_mark(error, field, described=""):
    """A report filter field's ``aria-describedby``, and its mark if refused.

    Usage: ``<input id="first-end" …{% filter_mark filter_error "first_end"
    "first-help" %}>`` with the field's query name and the ids that always
    describe it (none, or a space-separated list). When the server refused
    it (``filter_error``, ``web.filter_errors``, #1332) the field is marked
    in error and its line's message id is added to those ids, in the one
    attribute; otherwise only the given ids are written, if any.
    """
    ids = described.split()
    marked = bool(error) and field in error["fields"]
    if marked:
        ids.append(f"{error['line']}_error")
    return format_html(
        "{}{}",
        mark_safe(' aria-invalid="true"') if marked else "",
        format_html(' aria-describedby="{}"', " ".join(ids)) if ids else "",
    )


@register.simple_tag
def filter_line(error, line, sizes=None):
    """A report filter's reserved message line, showing its refusal if any.

    The line is always drawn, hidden and empty until the server refuses a
    field it serves, and keeps the height of the longest message it may
    show (``sizes``, from ``web.filter_errors.line_sizes``), so a refusal
    drawn in place moves nothing (No layout shift). Its list's id,
    ``<line>_error``, is what ``filter_mark`` describes a field by and what
    ui-v1.js ``showFieldErrors`` fills on an in-place Apply.
    """
    shown = bool(error) and error["line"] == line
    return format_html(
        '<div class="field-error-line"><span class="field-error-size" '
        'aria-hidden="true">{}</span><ul class="errorlist" id="{}_error"{}>'
        "<li>{}</li></ul></div>",
        (sizes or {}).get(line, ""),
        line,
        "" if shown else mark_safe(" hidden"),
        error["message"] if shown else "",
    )


@register.inclusion_tag("stewardship/table-sort-heading.html", takes_context=True)
def sort_heading(context, table, column, label, css_class=""):
    """A column heading that re-sorts a shared Admin table (web/tables.py).

    Usage: ``{% sort_heading table "created" _("Created") "numeric" %}``.
    ``column`` must be one of the table's sortable columns (a typo fails
    loudly instead of silently rendering a dead heading). A GET table's
    heading is a link; a POST table's is a small CSRF form whose button
    carries the private filters as hidden fields. The sorted column carries
    ``aria-sort``, and each control names the direction it will choose.
    """
    return {
        "table": table,
        "c": _sort_control(table, column, label),
        "css_class": css_class,
        "csrf_token": context.get("csrf_token"),
    }


def _sort_control(table, column, label):
    """What one sort control (table-sort-control.html) draws for ``column``."""
    return {
        "column": column,
        "label": label,
        "state": table.aria_sort(column),
        "descends": table.sort_descends(column),
        "fields": table.heading_fields(column),
        "query": table.heading_query(column),
    }


@register.inclusion_tag("stewardship/table-sort-pair.html", takes_context=True)
def sort_heading_pair(context, table, column, label, second, second_label):
    """A heading over a cell stacking two sortable values (#2124): a name
    and its DUID, each with its own control, the second under the first.

    The heading's ``aria-sort`` is that of whichever of the two the table
    is sorted by. An empty ``second`` names a value the table does not sort
    by (a Ministry request's Member DUID), drawn as plain text.
    """
    first = _sort_control(table, column, label)
    other = (
        _sort_control(table, second, second_label)
        if second
        else {"label": second_label, "state": None}
    )
    return {
        "table": table,
        "first": first,
        "second": other,
        "state": first["state"] or other["state"],
        "csrf_token": context.get("csrf_token"),
    }


# The destructive row actions table_actions draws, each with the icon it
# shows: each has its own words ("Delete Reminder 2", "Revoke nightly
# export", "Sign out jane@example.org’s session"), the same size and the same
# confirmation dialog. Sign out ends a session, as Revoke does, so it shares
# Revoke's icon (Signed-in sessions, #953). Remove takes its row away, as
# Delete does, so it shares Delete's trash can (UI-R-032, #3299).
TABLE_ACTION_VERBS = {
    "delete": "delete",
    "revoke": "revoke",
    "remove": "delete",
    "sign_out": "revoke",
}


@register.inclusion_tag("stewardship/components/table-actions.html", takes_context=True)
def table_actions(
    context,
    name,
    edit=None,
    delete=None,
    confirm=None,
    field="id",
    verb="delete",
    confirm_name=None,
    caution=False,
    post=None,
    version=None,
    confirm_body=None,
):
    """One row's Actions cell in an action table (#879).

    Usage: ``{% table_actions name=row.label edit=row.edit_url
    delete=row.id confirm="schedule-delete" field="schedule_id" %}``.
    ``name`` names the row in each button's accessible name and tooltip;
    ``edit`` is the row's edit page; ``delete`` the value its destructive
    action posts as ``field`` once the dialog ``confirm`` names is
    confirmed. ``verb`` names that action: "delete" (the default),
    "revoke" (Automation access), "remove" (Past campaigns, whose Remove
    keeps a tombstone) or "sign_out" (Signed-in sessions).
    ``confirm_name`` is what the dialog's title and announcement call the
    row, when that needs more than ``name``
    (Users: the address with its Name and role); it defaults to ``name``.
    ``caution`` marks the row's action ``data-confirm-caution``, for a
    dialog whose caution is said only for marked rows (confirm-dialog.html
    caution_marked; a scheduled email that has sent, R40b).
    ``post``, the address the dialog's Confirm posts to, gives the row's
    destructive action a real server-rendered form of its own (Users,
    #2779): its CSRF token, the table form's applied version (``version``,
    posted as ``base_digest``) and the row's ``field``, so ``pk-admin
    post`` can submit the one row's action, marked ``destructive`` (it
    needs ``--yes``). The form has no submit button, so a browser never
    submits it: the row's button still only opens the dialog.
    ``confirm_body`` is the dialog's text for this row, in place of the
    dialog's own (Users: a Ministry leader's Delete, #4227).
    Leave out an action the row does not offer; a row with none gets an
    empty cell.
    """
    if delete is not None and not confirm:
        raise template.TemplateSyntaxError("table_actions: Delete needs its dialog.")
    if verb not in TABLE_ACTION_VERBS:
        raise template.TemplateSyntaxError("table_actions: unknown verb.")
    return {
        "name": name,
        "edit": edit,
        "delete": delete,
        "confirm": confirm,
        "field": field,
        "verb": verb,
        "icon": TABLE_ACTION_VERBS[verb],
        "confirm_name": confirm_name or name,
        "caution": bool(caution),
        "post": post,
        "version": version,
        "confirm_body": confirm_body,
        "csrf_token": context.get("csrf_token"),
    }


@register.inclusion_tag("stewardship/components/menu-link.html", takes_context=True)
def menu_link(context, name, label, query="", href=None, control_id=None):
    """An in-page link to Admin page ``name``, greyed out as the menu greys it.

    Navigation rule 6 links a page only when the viewer may open it now
    (#1242). A menu page follows the viewer's own menu entry (the chrome's
    ``entries``): linked while available, the shared greyed-out control
    with the entry's reason while not, and plain text when the role hides
    the entry. A page in ``admin_navigation.PAGE_REASONS`` is greyed out for
    its reason the same way. ``query`` is appended to the link (a preset
    filter), or ``href`` replaces it whole (a link the view built to that
    page). ``control_id`` names a greyed control uniquely where the page
    shows several links to one page. Without the Admin chrome (a fragment)
    it is an ordinary link. Any other page is refused, so the tag never
    links a page it cannot check.
    """
    if name not in admin_navigation.MENU_NAMES and name not in (
        admin_navigation.PAGE_REASONS
    ):
        raise ValueError(f"menu_link cannot check page {name!r}.")
    chrome = context.get("admin_chrome") or {}
    url, reason = reverse(f"{admin_navigation.NAMESPACE}:{name}"), None
    if name in admin_navigation.PAGE_REASONS and "menu_state" in chrome:
        reason = admin_navigation.PAGE_REASONS[name](chrome["menu_state"])
    elif name in admin_navigation.MENU_NAMES and "entries" in chrome:
        item = chrome["entries"].get(name)
        url, reason = (item.url, item.reason) if item else (None, None)
    if url is not None:
        url = href or url + query
    return {
        "label": label,
        "url": None if reason else url,
        "tip": reason,
        "control_id": control_id or f"{name.replace('_', '-')}-link",
    }


# A link in a help topic's HTML. Topics are sanitized (help/rendering.py), so
# each link is exactly <a href="...">words</a>, with no other attribute.
HELP_LINK = re.compile(r'<a href="([^"]*)">(.*?)</a>', re.S)


def _closed_portal_topic(chrome):
    """The one topic address open while the portal is closed, else None.

    A restore review closes the portal before setup does, as the access
    gate checks them (``AccessGateMiddleware``), and the gate then admits
    only that state's topic (``help.control.DURING``; #3196). The chrome's
    flags are presentation only: the gate decides on the server.
    """
    # Imported here: the help package imports the accounts package.
    from parishkit.stewardship.help.control import DURING
    from parishkit.stewardship.help.rendering import topic_url

    if chrome.get("restored"):
        return topic_url(DURING["maintenance"])
    if chrome.get("setup_pending"):
        return topic_url(DURING["setup"])
    return None


@register.simple_tag(takes_context=True)
def help_links(context, html, prefix):
    """Help ``html`` with each link to a page greyed out as the menu greys it.

    A topic is drawn once per kind of reader and cached (help/rendering.py),
    so it links a page by role alone. Whether the page opens now depends on
    the campaign's state, which is this request's, so navigation rule 6
    (#1242) is applied here exactly as ``menu_link`` applies it: a link to a
    page the viewer's menu greys out becomes the shared greyed-out control
    with the menu's reason. Any link ``menu_link`` cannot check (a help
    topic, a page outside the menu) is left as drawn. ``prefix`` keeps each
    greyed control's id unique on the page.

    While setup or a restore review closes the portal, only the one topic
    the access gate admits then opens (``help.control.DURING``; #3196), so
    every other Admin link is drawn as its plain words: each would only
    lead back to the setup wizard or the Restore review.
    """
    greyed = 0
    open_only = _closed_portal_topic(context.get("admin_chrome") or {})

    def grey(match):
        """One link, greyed out while its page is unavailable now."""
        nonlocal greyed
        parts = urlsplit(match[1])
        if parts.scheme or parts.netloc:
            # Outside the portal (the guides on GitHub): never an Admin page.
            return match[0]
        try:
            found = resolve(parts.path)
        except Resolver404:
            return match[0]
        if open_only and found.namespace == admin_navigation.NAMESPACE:
            # The words are the topic's own sanitized HTML, not text to escape.
            return match[0] if parts.path == open_only else match[2]
        name = found.url_name
        if found.namespace != admin_navigation.NAMESPACE or (
            name not in admin_navigation.MENU_NAMES
            and name not in admin_navigation.PAGE_REASONS
        ):
            return match[0]
        # The words are the topic's own sanitized HTML, not text to escape.
        link = menu_link(context, name, mark_safe(match[2]))
        if link["url"]:
            return match[0]
        greyed += 1
        link["control_id"] = f"{prefix}-{name.replace('_', '-')}-{greyed}"
        return render_to_string("stewardship/components/menu-link.html", link)

    return mark_safe(HELP_LINK.sub(grey, str(html)))


# A {% button %} argument: a name (HTML attribute names keep their hyphens)
# with an optional =value.
BUTTON_ARGUMENT = re.compile(r"([a-z][a-z0-9-]*)(?:=(.+))?\Z", re.S)
# Present or absent by truthiness, never rendered with a value.
BOOLEAN_ATTRIBUTES = {"disabled", "hidden", "formnovalidate", "autofocus"}
# A submit button the server draws disabled says so (data-server-disabled):
# Firefox brings a script-set disabled back on a reload, and ui-v1.js enables
# any disabled submit button without this mark when it starts (#921).
SERVER_DISABLED = " data-server-disabled"


@register.tag
def button(parser, token):
    """The shared portal button (web/buttons.py; guarded by test_button_guard).

    Usage::

        {% button type="submit" variant="secondary" name="action" value=row.id
           enabled=mutable data-bulk-action %}{% translate "Save" %}{% endbutton %}

    Arguments render as attributes in the order written, so a migrated
    button's markup is unchanged. ``variant`` (primary, secondary, large or
    link; primary by default) and ``class`` (extra classes) render one class
    attribute where the first of them appears; with neither, a link's comes
    first and a button's last. It names the classic and the family classes
    (web/buttons.py). ``enabled=x`` renders
    ``disabled`` when ``x`` is false; ``disabled``, ``hidden`` and the other
    boolean attributes render by truthiness; a submit button's ``disabled``
    comes with ``data-server-disabled`` (see SERVER_DISABLED). A bare name
    (``data-bulk-action``) or a value of True renders as a bare attribute,
    except that an ``aria-*`` attribute always spells its state: True and
    False render as "true" and "false" (ARIA reads a bare aria-pressed as an
    empty, invalid token), and an empty one is left out, so
    ``aria-describedby=reason`` names a reason only while there is one
    (#563). Any other value is escaped, and omitted only when it is None or
    False.
    ``href`` makes the button a link styled as one, which takes no ``type``
    and cannot be disabled (a link has no disabled state); a <button> must
    name its ``type``.
    """
    arguments = []
    for bit in token.split_contents()[1:]:
        match = BUTTON_ARGUMENT.match(bit)
        if match is None:
            raise template.TemplateSyntaxError(f"button: bad argument {bit!r}")
        name, value = match.groups()
        if any(name == seen for seen, _value in arguments):
            raise template.TemplateSyntaxError(f"button: {name} given twice")
        compiled = None if value is None else parser.compile_filter(value)
        arguments.append((name, compiled))
    names = {name for name, _value in arguments}
    if ("href" in names) == ("type" in names):
        raise template.TemplateSyntaxError(
            "button: give a <button> its type, or a link its href (not both)."
        )
    if "href" in names and names & {"enabled", "disabled"}:
        raise template.TemplateSyntaxError(
            "button: a link cannot be disabled; leave it out instead."
        )
    nodelist = parser.parse(("endbutton",))
    parser.delete_first_token()
    return ButtonNode(arguments, nodelist)


class ButtonNode(template.Node):
    """Render one {% button %}: attributes in written order, then the label."""

    def __init__(self, arguments, nodelist):
        self.arguments = arguments
        self.nodelist = nodelist
        self.link = any(name == "href" for name, _value in arguments)

    def render(self, context):

        values = {
            name: True if value is None else value.resolve(context)
            for name, value in self.arguments
        }
        # {% url … as x %} renders "" for an unknown route instead of failing,
        # so an empty link address fails here rather than shipping a dead link.
        if self.link and not values["href"]:
            raise ValueError("button: a link button needs an address")
        classes = portal_classes(
            values.get("variant", "primary"), values.get("class"), link=self.link
        )
        # With no argument to place it, a link's class comes first and a
        # button's last, so a button's written attributes still open its tag.
        placed = not classes or any(name in values for name in ("variant", "class"))
        parts = [f' class="{classes}"'] if self.link and not placed else []
        submit = values.get("type") == "submit"
        disabled = " disabled" + (SERVER_DISABLED if submit else "")
        for name, value in values.items():
            if name in ("variant", "class"):
                if classes:
                    parts.append(f' class="{conditional_escape(classes)}"')
                    classes = ""
            elif name == "enabled":
                parts.append("" if value else disabled)
            elif name == "disabled":
                parts.append(disabled if value else "")
            elif name in BOOLEAN_ATTRIBUTES:
                parts.append(f" {name}" if value else "")
            elif name.startswith("aria-") and isinstance(value, bool):
                parts.append(f' {name}="{str(value).lower()}"')
            elif name.startswith("aria-") and value == "":
                continue
            elif value is True:
                parts.append(f" {name}")
            elif value is not None and value is not False:
                parts.append(f' {name}="{conditional_escape(value)}"')
        if not self.link and not placed:
            parts.append(f' class="{classes}"')
        tag = "a" if self.link else "button"
        label = self.nodelist.render(context)
        return mark_safe(f"<{tag}{''.join(parts)}>{label}</{tag}>")


# The arguments {% reviewapply %} takes; every one is optional.
REVIEW_APPLY_ARGUMENTS = frozenset({"id", "url", "action", "confirm", "change"})


@register.tag
def reviewapply(parser, token):
    """A review answer's own Apply form (UX conventions, "Review dialog").

    Usage::

        {% reviewapply id="parish-review-apply" url=page_url %}
        <input type="hidden" name="preview" value="{{ review.preview }}"
          data-review-preview>{% endreviewapply %}

    A review answer (a fragment marked data-review-answer, drawn in the
    shared review dialog, components/confirm-dialog.html) holds a complete,
    server-rendered form for its Apply: where Apply posts (``url``, else
    the address the review was posted to), the CSRF token, the action
    (``action``, "confirm" by default) and the hidden fields between the
    tags, the signed preview among them. So a review's Apply is a form like
    any other, which the command line's generic ``post`` reads and submits
    exactly as offered (admin-automation spec, "Output documents";
    AUTO-R-016), and the dialog's script posts the same form: it moves
    these fields (the action included) into the dialog's Apply form and
    posts them to the dialog's apply_url (ui-v1.js ``openReview``), so
    ``url`` must name that same address. ``id`` names the form, the
    dialog's own Apply form id, which a field the answer draws for Apply to
    post names in its ``form`` attribute (Confirm Production's typed word).
    ``confirm`` marks an Apply that needs ``--yes`` on the command line
    (``data-pk-confirm``: ``privileged``, ``irreversible``,
    ``acknowledgement`` or ``destructive``, as Email Ministry leaders'
    Apply, whose email cannot be recalled; the admin-automation spec's
    "Command-line confirmation"). ``change=True`` says that Apply records a
    settings change, which the installer then applies in its turn: while an
    earlier change waits, the answer says so (``earlier_change``, #4103). Only
    hidden fields go between the tags: the script moves them, and anything else
    would be lost from the dialog's body.
    """
    arguments = {}
    for bit in token.split_contents()[1:]:
        name, separator, value = bit.partition("=")
        if not separator or name not in REVIEW_APPLY_ARGUMENTS or name in arguments:
            raise template.TemplateSyntaxError(f"reviewapply: bad argument {bit!r}")
        arguments[name] = parser.compile_filter(value)
    nodelist = parser.parse(("endreviewapply",))
    parser.delete_first_token()
    return ReviewApplyNode(arguments, nodelist)


@register.simple_tag(takes_context=True)
def earlierchange(context, rest=False):
    """``earlier_change`` where no {% reviewapply %} draws it: the review of a
    new key, whose Apply posts the page's own form, and Send to the rest's
    preview (``rest``), which has other buttons."""
    return earlier_change(context, rest=rest)


def earlier_change(context, *, rest=False):
    """The review's notice that an earlier change still waits, or "" (#4103).

    It names that change, what it waits for, and what to do, since this one
    fails if it is applied now (``change_waits.waiting_change``). The dialog's
    script moves it to the top of the review. ``rest`` words it for Send to the
    rest. Nothing is said without a signed-in reader (a unit test). The page's
    request is found as ``_viewer_allows`` finds it.
    """
    from parishkit.stewardship.accounts.change_waits import waiting_change
    from parishkit.stewardship.accounts.policy import Capability, allows

    request = getattr(context, "request", None) or context.get("request")
    reader = getattr(request, "principal", None)
    wait = waiting_change(reader.identity) if reader else None
    if wait is None:
        return ""
    return mark_safe(  # noqa: S308 -- a template's own escaped output.
        render_to_string(
            "stewardship/review-earlier-change.html",
            {
                "wait": wait,
                "may_settle": allows(reader, Capability.BACKGROUND_WORK),
                "rest": rest,
            },
        )
    )


class ReviewApplyNode(template.Node):
    """Render one {% reviewapply %}: the form, its CSRF token and action, the fields."""

    def __init__(self, arguments, nodelist):
        self.arguments = arguments
        self.nodelist = nodelist

    def render(self, context):
        """The form: its id, address, confirm mark, CSRF token, action, fields.

        The CSRF token is the request's, as ``{% csrf_token %}`` draws it
        (none without one); the fields between the tags are already escaped.
        """
        from django.template.defaulttags import CsrfTokenNode

        values = {
            name: value.resolve(context) for name, value in self.arguments.items()
        }
        # The address the review was posted to: where most reviews apply.
        # A template rendered with no request (a unit test) posts to the
        # page it is on, as a form with an empty action does.
        request = context.get("request")
        url = values.get("url") or (request.get_full_path() if request else "")
        return format_html(
            '{}<form{} method="post" action="{}" autocomplete="off"'
            " data-review-apply-form{}>{}"
            '<input type="hidden" name="action" value="{}">{}</form>',
            earlier_change(context) if values.get("change") else "",
            format_html(' id="{}"', values["id"]) if values.get("id") else "",
            url,
            format_html(' data-pk-confirm="{}"', values["confirm"])
            if values.get("confirm")
            else "",
            CsrfTokenNode().render(context),
            values.get("action") or "confirm",
            # Template output is already escaped and marked safe.
            self.nodelist.render(context),
        )


# The two colour schemes an image preview shows side by side (#3001), in
# order: each panel's data-scheme key and its visible label.
THEME_PANELS = (("light", gettext_lazy("Light")), ("dark", gettext_lazy("Dark")))

# The images Families see on a Family page, where dark mode applies (#3001),
# by campaign image slot or logo size, and the family token they sit on
# there: the menu logo on the header's and the sign-in card's surface
# ("surface"), each page icon and a hosted image in a page's own content
# ("content") on the page's background ("page"). Only these are previewed
# in a Light and a Dark panel. Any other image is previewed once, in one
# light panel on the surface: the email banner (emails are light, on
# white), the favicon (the browser draws it on its own tab) and the icon
# and large logo, which no Family page draws (branding_context reads only
# the menu logo and the favicon).
FAMILY_PAGE_IMAGES = {
    "menu": "surface",
    "welcome": "page",
    "member": "page",
    "financial": "page",
    "closing": "page",
    "content": "page",
}


@register.tag
def themepair(parser, token):
    """An uploaded image's preview, in both colour schemes where Families
    see it in both.

    Usage::

        {% themepair of=entry.slot %}<img src="…"
        alt="{{ name|scheme_alt:scheme }}">{% endthemepair %}

    UX conventions, "Image previews" (#3001). ``of`` names the image: a
    campaign image slot, a logo size, or ``"content"`` for a hosted image.
    For an image in ``FAMILY_PAGE_IMAGES`` the markup between the tags is
    drawn twice, in a Light panel and a Dark one, each with its visible
    label; each panel sets its own colour scheme (``data-scheme``), so the
    family tokens and the image's plate inside it take that scheme's values
    whatever the page's, and the panels stack on a phone. Any other image
    is drawn once, in one light panel with no label (``data-single``).
    ``data-on`` names the token the panels draw, the one Families see the
    image on. Inside the tags ``scheme`` is the panel's ``key`` and
    ``label`` (None in a single panel), which ``scheme_alt`` adds to an
    image's alt text. ``shown=<value>`` draws the pair hidden while the
    value is false (a chosen-image box before an image is chosen, which
    ui-v1.js shows once one is).

    The markup between the tags is rendered once per panel, so it must
    carry no ``id`` (or anything else that must be unique on the page).
    """
    arguments = {}
    for bit in token.split_contents()[1:]:
        name, separator, value = bit.partition("=")
        if not separator or name not in {"of", "shown"} or name in arguments:
            raise template.TemplateSyntaxError(f"themepair: bad argument {bit!r}")
        arguments[name] = parser.compile_filter(value)
    if "of" not in arguments:
        raise template.TemplateSyntaxError("themepair: of= names the image")
    nodelist = parser.parse(("endthemepair",))
    parser.delete_first_token()
    return ThemePairNode(nodelist, arguments["of"], arguments.get("shown"))


class ThemePairNode(template.Node):
    """Render one {% themepair %}: a Light and a Dark panel round the same
    markup, or one light panel for an image no Family page draws."""

    def __init__(self, nodelist, of, shown):
        self.nodelist = nodelist
        self.of = of
        self.shown = shown

    def render(self, context):
        """The pair (or single panel), hidden while ``shown`` is false."""
        on = FAMILY_PAGE_IMAGES.get(str(self.of.resolve(context)))
        panels = THEME_PANELS if on else ((THEME_PANELS[0][0], None),)
        drawn = []
        for key, label in panels:
            scheme = {"key": key, "label": label} if label else None
            with context.push(scheme=scheme):
                # Template output is already escaped and marked safe.
                inner = self.nodelist.render(context)
            # The label is for the eye: each image's alt text names its
            # panel, so a screen reader hears the panel's name once.
            heading = (
                format_html(
                    '<span class="theme-panel-label" aria-hidden="true">{}</span>',
                    label,
                )
                if label
                else ""
            )
            drawn.append(
                format_html(
                    '<div class="theme-panel" data-scheme="{}">{}{}</div>',
                    key,
                    heading,
                    inner,
                )
            )
        hidden = self.shown is not None and not self.shown.resolve(context)
        return format_html(
            '<div class="theme-pair" data-on="{}"{}{}>{}</div>',
            on or "surface",
            mark_safe("" if on else " data-single"),
            mark_safe(" hidden") if hidden else "",
            mark_safe("".join(drawn)),
        )


@register.filter
def scheme_alt(name, scheme):
    """An image's alt text inside a {% themepair %} panel: what the image
    is, then the panel's name ("Menu logo (Dark)"), so each copy says which
    scheme it shows (#3001). A single panel adds nothing."""
    if not scheme:
        return name
    return _("%(name)s (%(scheme)s)") % {"name": name, "scheme": scheme["label"]}


@register.filter
def decision_name(icon):
    """A decision toggle's accessible name (#2767), as drawn by
    components/review-worklist-actions.html (``labelled_name``)."""
    return labelled_name(icon)


# How many characters of a review work table's value fit its two clamped
# lines at the cell's minimum width (UX conventions, "Review work tables",
# #2124); a longer value, or one of several lines, gets Show all.
CLAMP_CHARS = 28
HIDDEN_WORDS = re.compile(r'<span class="visually-hidden">[^<]*</span>')


@register.inclusion_tag("stewardship/components/clamped-value.html")
def clamped_value(value, tip_id, what="", name=""):
    """A review work table's value clamped to two lines, with Show all.

    Show all (a toggletip, ``tip_id`` its bubble) is drawn only for a value
    longer than ``CLAMP_CHARS`` or of several lines, which two lines may
    not hold; its bubble floats over the page with the whole value, so
    opening it moves nothing (#2124). Its button's name adds ``what`` the
    value is and the row's ``name`` (UI-A-003, #4348).

    A value the page itself draws on lines of its own (a pledge: the year's
    amount, each payment, the share methods, #4460) may take three. It is
    long when they need more: each wraps in a narrow column, which is half of
    ``CLAMP_CHARS`` wide, or as wide as a part kept on one line (nowrap). Only
    markup makes such lines; what a Family typed is escaped, so it never does.
    """
    lines = str(value).split("<br>") if isinstance(value, SafeString) else []
    if len(lines) > 1:
        # A short label's full wording is hidden: it takes no room.
        texts = [strip_tags(HIDDEN_WORDS.sub("", line)).strip() for line in lines]
        kept = [
            len(text)
            for text, line in zip(texts, lines, strict=True)
            if 'class="nowrap"' in line
        ]
        room = max(CLAMP_CHARS // 2, *kept, 0)
        wrapped = sum(ceil(len(text) / room) for text in texts) > 3
    else:
        texts = [strip_tags(str(value or "")).strip()]
        wrapped = False
    return {
        "value": value,
        "tip_id": tip_id,
        "label": f"{_('Show all')}: {what}, {name}" if what else None,
        "long": wrapped
        or any(len(text) > CLAMP_CHARS or "\n" in text for text in texts),
        "lined": len(lines) > 1,
    }
