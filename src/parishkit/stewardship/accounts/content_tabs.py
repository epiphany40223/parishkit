"""Pages and emails' three tabs, and the one address of each (#1063).

Every way to Pages and emails that comes from a page or an email leads to the tab
that lists it: the editor's returns, the breadcrumb, Change status, the campaign
wizard and the links of other pages. They all build that address here.
"""

import re
from urllib.parse import parse_qsl

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.web.tabs import PARAMETER, Tab, tab_set

# The texts that Families see outside the form, in the order of their tab, each with
# when it shows (responses.availability, family_authentication, web.error_pages).
OUTSIDE = {
    "login_help": _("On the sign-in page."),
    "access_denied": _("When a link or a code isn't accepted."),
    "pre_start": _("Before the campaign's first day, once the site is in Production."),
    "post_end": _("After the campaign has ended."),
}
TABS = (
    ("form", _("Family form"), "stewardship/page-order-list.html"),
    ("outside", _("Outside the form"), "stewardship/content-outside.html"),
    ("emails", _("Emails"), "stewardship/content-emails.html"),
)


def tab_of(kind, slot):
    """The tab that lists one page's text (``slot``) or one email."""
    if kind == "email":
        return "emails"
    return "outside" if slot in OUTSIDE else "form"


def tab_query(kind, slot):
    """``tab_of`` as an address's query."""
    return f"{PARAMETER}={tab_of(kind, slot)}"


def catalog_url(*, tab):
    """Pages and emails, open at ``tab``."""
    return f"{reverse('admin:content_catalog')}?{PARAMETER}={tab}"


def item_tab(item):
    """The tab of a Kept as is key (``campaign_wizard_models.item_key``)."""
    kind, _separator, rest = item.partition(":")
    return tab_of(kind, re.sub(r"_[0-9a-f]{32}$", "", rest))


def patch_tab(entries):
    """The tab of the text that a configuration change saves; the first without one.
    A removal names only an ID, so ``origin_tab`` is asked before this."""
    for entry in entries:
        values = entry.get("values") if isinstance(entry, dict) else None
        if values and entry.get("section") == "content":
            return tab_of(values.get("kind"), values.get("slot"))
    return TABS[0][0]


def origin_tab(origin, query):
    """The tab of the page that a change was confirmed on, or None for another page:
    an editor's own page or email, or the tab in Pages and emails' address
    (``admin_navigation.change_origin`` and ``change_query``)."""
    name, arguments = origin or ("", {})
    if "kind" in arguments and "slot" in arguments:
        return tab_of(arguments["kind"], arguments["slot"])
    if name == "content_catalog":
        return dict(parse_qsl(query or "")).get(PARAMETER)
    return None


def content_tabs(path, parameters):
    """The page's ``TabSet`` for its address; Family form is the default."""
    return tab_set(
        path, parameters, [Tab(key, label, template) for key, label, template in TABS]
    )


def outcome_id(tab):
    """The line at the top of ``tab`` that says what an editor applied (#4493).

    Outside the form and Emails say their own changes there too. Family form is long,
    so each of its panels has a line of its own (page-order-list.html)."""
    return f"content-outcome-{tab}"
