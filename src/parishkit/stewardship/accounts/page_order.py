"""The Family pages list on Pages and emails: the form's pages in order (#1063).

Request-free: ``page_list`` builds the list's rows, ``order_review`` what a
change's review says, and ``NewPageForm`` and ``RenameForm`` check a page of the
parish's own as it is added or renamed. ``campaigns.family_pages`` holds the rule and
the stored value; ``page_order_views`` saves a change.
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.domain import CampaignState
from parishkit.stewardship.campaigns.family_pages import (
    BUILT_IN,
    OWN_LIMIT,
    TITLE_LIMIT,
    own_pages,
    page_order,
    title_seen,
    usual_order,
)
from parishkit.stewardship.web.admin_forms import AdminForm

from .content_forms import ContentForm

# The pages that never move: Welcome carries the form's notices, and Submit
# needs Review.
FIRST = ("welcome",)
LAST = ("review", "thank_you")
NAMES = {
    "welcome": _("Welcome"),
    "people": _("Family information and people"),
    "financial": _("Financial stewardship"),
    "closing": _("Closing page"),
    "additional": _("Additional information"),
    "review": _("Review and submit"),
    "thank_you": _("Thank you"),
}
# The built-in pages' headings in the form (family-v1.js), where they aren't the
# names above. An own page of the same title couldn't be told from one in the
# step bar and in the list of what is still missing.
_HEADINGS = ("Family information", "Closing", "Thank you!")
# The texts of a row that has other than the one of its own name.
TEXTS = {"people": ("census", "member_census", "ministry")}
WHY_OFF = {
    "people": _(
        "Not shown: Census and Ministry stewardship are off in Campaign settings."
    ),
    "financial": _("Not shown: Financial stewardship is off in Campaign settings."),
    "closing": _("Not shown: this page has no text."),
    "additional": _(
        "Not shown: Collect additional information is off in Campaign settings."
    ),
}


def pages_changeable(campaign):
    """Whether the form's pages can change: until the campaign has ended.

    The configuration's own rules let a locked campaign change them at any time
    (``campaigns.admission``); after the end no Family opens the form.
    """
    return CampaignState(campaign.state) in {
        CampaignState.DRAFT,
        CampaignState.SCHEDULED,
        CampaignState.ACTIVE,
    }


def shown_parts(values, pages):
    """The movable parts a Family's form has now. ``pages`` are the texts' rows:
    Closing is shown while its text has words, as the form itself decides, and a
    page of the parish's own always."""
    modules = set(values["modules"])
    shown = {
        "people": bool(modules & {"census", "ministry"}),
        "financial": "financial" in modules,
        "closing": any(p["slot"] == "closing" and p["has_text"] for p in pages),
        "additional": values["additional_information"],
    }
    return {part for part in BUILT_IN if shown[part]} | own_pages(values).keys()


def page_list(values, pages, *, movable):
    """What Pages and emails draws of the Family pages.

    ``pages`` are ``content_views.catalog_entries``' rows, one for each text.
    ``rows`` are the form's pages in the campaign's order: each its name, its
    texts, ``fixed`` ("first" or "last") for one that never moves, its
    ``position`` among those that can, and why it is ``off``. A page that is off
    keeps its place. ``others`` are the texts a Family sees outside the form.
    ``movable`` is False once the pages can no longer change
    (``pages_changeable``). ``own`` marks a page of the parish's own, of which
    there are ``own_count``, at most ``own_limit`` (``is_full``). ``order`` is the
    saved one, by which the page script knows an unsaved move.
    """
    by_slot = {page["slot"]: page for page in pages}
    usual = usual_order(values)
    order = page_order(values) or usual
    own = own_pages(values)
    names = NAMES | own
    shown = shown_parts(values, pages)

    def row(key, fixed=None):
        """One page's row."""
        texts = [by_slot.pop(slot, None) for slot in TEXTS.get(key, (key,))]
        return {
            "key": key,
            "name": names[key],
            "texts": [text for text in texts if text],
            "own": key in own,
            "fixed": fixed,
            "position": None if fixed else order.index(key) + 1,
            "off": None if fixed or key in shown else WHY_OFF[key],
        }

    rows = [
        *(row(key, "first") for key in FIRST),
        *(row(key) for key in order),
        *(row(key, "last") for key in LAST),
    ]
    return {
        "rows": rows,
        "others": list(by_slot.values()),
        "places": range(1, len(usual) + 1),
        "usual": " ".join(usual),
        "is_usual": tuple(order) == usual,
        "order": " ".join(order),
        "own_count": len(own),
        "own_limit": OWN_LIMIT,
        "is_full": len(own) >= OWN_LIMIT,
        "title_limit": TITLE_LIMIT,
        "movable": movable,
    }


def order_review(before, after, shown, own=(), own_after=None):
    """The whole form's pages in order, now and after a change, in words.

    ``own`` are the titles of the parish's own pages by their names, and
    ``own_after`` those after the change, if it changes them.

    A page that isn't ``shown`` now is in both, since it keeps its place, and
    ``off`` says so.
    """

    def lines(order, titles):
        """Every page of the form in one order."""
        names = NAMES | dict(titles)
        return [
            {"name": names[key], "off": key in BUILT_IN and key not in shown}
            for key in (*FIRST, *order, *LAST)
        ]

    return {
        "now": lines(before, own),
        "after": lines(after, own if own_after is None else own_after),
    }


def _alike(title):
    """A title as it is compared with another: a reader sees no other difference."""
    return " ".join(str(title).split()).casefold()


def check_title(title, taken):
    """The rule of ``family_pages.validate`` in words, and no title twice.

    ``taken`` are the other own pages' titles. A title that can't be used raises
    a ValidationError with the one reason.
    """
    others = {_alike(name) for name in (*NAMES.values(), *_HEADINGS, *taken)}

    def refuse(message, code):
        """One reason."""
        raise forms.ValidationError(message, code=code)

    if not title_seen(title):
        refuse(_("Type a title."), "required")
    if len(title) > TITLE_LIMIT:
        refuse(_("Use at most 100 characters."), "max_length")
    if any(c in "{}" or ord(c) < 32 or 127 <= ord(c) < 160 for c in title):
        refuse(
            _("Use plain words: a placeholder doesn't work in a title."),
            "invalid_title",
        )
    if _alike(title) in others:
        refuse(
            _("Another page has this title, so Families couldn't tell them apart."),
            "title_taken",
        )


class RenameForm(AdminForm):
    """The new title of a page of the parish's own; ``taken`` are the others'."""

    title = forms.CharField(label=_("Title"), required=False)

    def __init__(self, *args, taken=(), **kwargs):
        """Keep the titles that it can't have."""
        self.taken = taken
        super().__init__(*args, **kwargs)

    def clean_title(self):
        """The one rule of a title."""
        title = self.cleaned_data["title"]
        check_title(title, self.taken)
        return title


class NewPageForm(ContentForm):
    """A new page of the parish's own: the content editor's own form and a title.

    So the first text has the tools and the rules that every later one has. Its
    ``slot`` is the name the server gives the page (``family_pages.with_page``).
    """

    title = forms.CharField(
        label=_("Title"),
        help_text=_("Families see it above the text and in the list of steps."),
        # Said by check_title, beside what is wrong with the text.
        required=False,
        widget=forms.TextInput(
            attrs={
                "required": True,
                "maxlength": TITLE_LIMIT,
                "autocomplete": "off",
                "data-missing-hint": _("Type a title."),
            }
        ),
    )

    def __init__(self, *args, taken=(), **kwargs):
        """Keep the titles that it can't have. A new page has nothing to remove."""
        self.taken = taken
        super().__init__(*args, kind="page", **kwargs)
        del self.fields["clear"]

    def clean(self):
        """The text's own checks, then the title's, so both are said at once."""
        values = super().clean()
        try:
            check_title(values.get("title", ""), self.taken)
        except forms.ValidationError as error:
            self.add_error("title", error)
        return values
