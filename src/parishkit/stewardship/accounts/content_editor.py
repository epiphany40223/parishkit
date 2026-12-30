"""What the HTML content editor offers for one page, email or Introduction.

``components/html-content-editor.html`` is the one editor of every authored
text (#3268). ``editor_tools`` tells it, for the text it edits: the sheet it
draws (the email's, the Family page's or the report email's width and type),
whether a paragraph that is only one bold link is drawn as a button
(``web.buttons``), which its Button tool makes, the placeholders its
Placeholder button lists, every placeholder name the text accepts, the sizes
its Image tool offers, where its Link and Button tools can lead, the form parts
its Form part tool places (``form_parts``), and what the text must include.

The list holds only placeholders that show something where the text is used.
One the server accepts but fills in empty there (a Family's names on a page
shown before sign-in, the Family's code on a page) is left out, and so is an
address that is only useful as a link's target. The server's own checks
(``web.content``) are unchanged and decide what may be saved.
"""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.web.content import (
    ADMIN_DIGEST_PLACEHOLDERS,
    FAMILY_CREDENTIAL_PLACEHOLDERS,
    FAMILY_SEND_EMAILS,
    offered_placeholders,
)
from parishkit.stewardship.web.hosted_file_types import MAX_FILE_BYTES

from .content_tabs import OUTSIDE
from .form_parts import page_parts

# The pages shown before anyone signs in, drawn on the sign-in card: no
# Family is known there (responses.availability).
SIGNED_OUT_PAGES = frozenset(OUTSIDE)

# An image's sizes (#3268), as widths in pixels. Full width is the text's own:
# an email's column (the 600-pixel sheet less its sides; mail_layout), and a
# Family form's (42rem less its sides). An email says it exactly, because
# Outlook for Windows takes the width as written and would stretch the sheet.
# The narrower sign-in card fits an image to itself, so a page has one width.
EMAIL_FULL_WIDTH = 534
PAGE_FULL_WIDTH = 640
SMALL_WIDTH = 180
MEDIUM_WIDTH = 340

# Each list entry: the placeholder's name, what it is in plain words, and an
# example or what it holds, as content_forms' sample values spell it.
_FAMILY = (
    ("head_salutation", _("Heads of household"), _("Alex and Sam Sample")),
    ("family_name", _("Family name"), _("Sample")),
    (
        "all_family_member_names",
        _("Everyone in the Family"),
        _("Alex, Sam and Jordan Sample"),
    ),
    ("pronoun", _("“I” or “We”"), _("by the size of the Family")),
)
_ACCESS = (
    ("family_code", _("Family's code"), _("ABCDEFGH")),
    (
        "family_url",
        _("Family's link, written out"),
        _("the address that opens their form"),
    ),
    (
        "generic_family_url",
        _("Sign-in page address"),
        _("the page that asks for the code"),
    ),
)
_PARISH = (
    ("parish_name", _("Parish name"), _("as in Parish settings")),
    ("parish_phone", _("Parish phone"), _("(202) 555-0100")),
    ("parish_email", _("Parish email"), _("where replies to the emails go")),
    ("parish_website", _("Parish website"), _("its address")),
    (
        "online_giving_url",
        _("Online giving page"),
        _("its address, or the website's if none is set"),
    ),
)
_CAMPAIGN = (
    ("campaign_name", _("Campaign name"), _("as in Campaign settings")),
    ("campaign_year", _("Campaign year"), _("for example 2054")),
    ("campaign_start", _("First day"), _("for example October 4, 2054")),
    ("campaign_end", _("Last day"), _("for example November 1, 2054")),
    ("campaign_timezone", _("Time zone"), _("for example America/New_York")),
    (
        "families_responded",
        _("Families who have responded"),
        _("a number, counted when it is sent"),
    ),
)
_FINANCIAL = (
    ("financial_period", _("Commitment period"), _("its first and last day")),
    ("financial_start", _("Period's first day"), _("for example January 1, 2055")),
    ("financial_end", _("Period's last day"), _("for example December 31, 2055")),
)
_GROUPS = (
    ("family", _("This Family"), _FAMILY + _ACCESS),
    ("parish", _("The parish"), _PARISH),
    ("campaign", _("The campaign"), _CAMPAIGN),
    ("financial", _("Financial stewardship"), _FINANCIAL),
)


@dataclass(frozen=True)
class Choice:
    """One entry of the Placeholder list: what it is, with an example."""

    name: str
    label: str
    example: str


@dataclass(frozen=True)
class Group:
    """The Placeholder list's entries under one heading."""

    key: str
    label: str
    choices: tuple
    # Whether the list offers the button to the Family's form here.
    button: bool = False


@dataclass(frozen=True)
class EditorTools:
    """What the editor draws for one text; see the module's docstring."""

    sheet: str
    # Whether it has buttons, and so the Button tool.
    button: bool
    groups: tuple
    known: tuple
    needs: tuple
    # (key, name, width) of each size an image can have; none where the text
    # can't hold an image, so no Image tool is drawn.
    sizes: tuple = ()
    max_image_bytes: int = MAX_FILE_BYTES
    # What a link or a button can lead to, of the Link dialog's choices.
    links: tuple = ("web", "mail")
    # A Family page's form parts (#1063); without any no Form part tool is drawn.
    parts: tuple = ()


def _accepted(kind, slot):
    """Every placeholder name the server accepts in this text."""
    if kind == "report":
        return ADMIN_DIGEST_PLACEHOLDERS
    return frozenset(offered_placeholders(kind, slot))


def _listed(kind, slot):
    """The accepted names that show a reader something where this is used."""
    # The older name of head_salutation stays accepted, never listed (#471).
    names = _accepted(kind, slot) - {"family_member_names"}
    if kind == "page":
        # A page is never given the code, and its two addresses are paths of
        # the site, so they mean nothing written out.
        names -= FAMILY_CREDENTIAL_PLACEHOLDERS | {"generic_family_url"}
        if slot in SIGNED_OUT_PAGES:
            names -= {name for name, *_rest in _FAMILY + _FINANCIAL}
    return names


def editor_tools(kind, slot, campaign=None, html=""):
    """The editor's tools for a "page", an "email" or a "report" (its
    Introduction, which has no slot). A page's form parts depend on the ``campaign``'s
    values and on the text it opens with (``form_parts.page_parts``)."""
    listed = _listed(kind, slot)
    access = kind == "email" and slot in FAMILY_SEND_EMAILS
    groups = tuple(
        Group(key, label, choices, button=access and key == "family")
        for key, label, entries in _GROUPS
        if (choices := tuple(Choice(*entry) for entry in entries if entry[0] in listed))
    )
    sheet = {"email": "email", "report": "report"}.get(kind, "page")
    accepted = _accepted(kind, slot)
    links = ["web", "mail"]
    if kind != "report":
        # A report email can't link the library's files either.
        links.append("file")
    # A link to one of the parish's own pages is stored as its placeholder. A page
    # lists no sign-in address (_listed), so only an email links it (#4400).
    links += [
        key
        for key, name in (
            ("giving", "online_giving_url"),
            ("website", "parish_website"),
            ("signin", "generic_family_url"),
        )
        if name in listed
    ]
    return EditorTools(
        sheet="card" if kind == "page" and slot in SIGNED_OUT_PAGES else sheet,
        # A report email sends a bold link as it is (mail_layout).
        button=kind != "report",
        groups=groups,
        known=tuple(sorted(accepted)),
        links=tuple(links),
        parts=page_parts(slot, campaign, html) if kind == "page" else (),
        needs=(
            ("family_url", _("Family's link")),
            ("family_code", _("Family's code")),
        )
        if access
        else (),
        # A report email's Introduction refuses images, as the library is for
        # parishioners (validate_admin_digest_content).
        sizes=()
        if kind == "report"
        else (
            ("small", _("Small"), SMALL_WIDTH),
            ("medium", _("Medium"), MEDIUM_WIDTH),
            (
                "full",
                _("Full width"),
                EMAIL_FULL_WIDTH if kind == "email" else PAGE_FULL_WIDTH,
            ),
        ),
    )
