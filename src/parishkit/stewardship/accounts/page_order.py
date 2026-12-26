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
from .page_boxes import attend_pages, box_list
from .page_questions import held, question_list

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
# What stands in place of the Position menu of a page that never moves (UI-R-019).
FIXED = {
    "welcome": _("Always first"),
    "review": _("Always next to last"),
    "thank_you": _("Always last"),
}
# Why a page can't be deleted. Those that a setting asks for go with it.
REQUIRED = {
    "welcome": _("Every form starts with this page."),
    "review": _(
        "Every form has this page. A Family checks its answers and submits here."
    ),
    "thank_you": _("Every form ends with this page."),
    "people": _(
        "This page is in the form while Census or Ministry stewardship is on in "
        "Campaign settings. Switch both off there to remove it."
    ),
    "financial": _(
        "This page is in the form while Financial stewardship is on in Campaign "
        "settings. Switch it off there to remove it."
    ),
    "additional": _(
        "This page is in the form while Collect additional information is on in "
        "Campaign settings. Switch it off there to remove it."
    ),
}
# The same once the campaign was scheduled or went live, which locks those settings.
REQUIRED_LOCKED = REQUIRED | {
    "people": _(
        "This page is in the form because Census or Ministry stewardship is on in "
        "Campaign settings, which can't change once the campaign is scheduled or live."
    ),
    "financial": _(
        "This page is in the form because Financial stewardship is on in Campaign "
        "settings, which can't change once the campaign is scheduled or live."
    ),
    "additional": _(
        "This page is in the form because Collect additional information is on in "
        "Campaign settings, which can't change once the campaign is scheduled or live."
    ),
}
# Why a page that a setting asks for isn't in the form.
WHY_OFF = {
    "people": _("Census and Ministry stewardship are off."),
    "financial": _("Financial stewardship is off."),
    "additional": _("Collect additional information is off."),
}
WHY_OFF_LOCKED = {
    "people": _(
        "Census and Ministry stewardship are off, which can't change once the "
        "campaign is scheduled or live."
    ),
    "financial": _(
        "Financial stewardship is off, which can't change once the campaign is "
        "scheduled or live."
    ),
    "additional": _(
        "Collect additional information is off, which can't change once the "
        "campaign is scheduled or live."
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
    """The movable parts a Family's form has now. ``pages`` are the texts' rows, which
    have Closing until it is deleted (``content_views.catalog_entries``), though the
    form leaves out one with only a picture. A page of the parish's own always is."""
    modules = set(values["modules"])
    shown = {
        "people": bool(modules & {"census", "ministry"}),
        "financial": "financial" in modules,
        "closing": any(page["slot"] == "closing" for page in pages),
        "additional": values["additional_information"],
    }
    return {part for part in BUILT_IN if shown[part]} | own_pages(values).keys()


def shown_order(values, pages):
    """The movable parts that the form has now, in its order."""
    shown = shown_parts(values, pages)
    order = page_order(values) or usual_order(values)
    return tuple(part for part in order if part in shown)


def page_list(values, pages, *, movable, locked=False):
    """What Pages and emails draws of the Family pages.

    ``pages`` are ``content_views.catalog_entries``' rows, one for each text.
    ``rows`` are the pages that are in the form, in its order: each its name, its
    texts, ``fixed`` ("first" or "last") for one that never moves, with the
    ``fixed_label`` that says so, and its ``position`` among those that can.
    ``deletable`` marks one that can be taken away here: a page of the parish's own
    (``own``) or Closing, unless it holds "cannot attend Mass" or a question
    (``page_questions.held``). Any other says why it is ``required``; ``locked`` is
    whether the settings that ask for one, the "cannot" boxes and the questions can
    no longer change.

    ``hidden`` are the pages that a setting keeps out of the form, each with the
    reason; the stored order keeps their places (``family_pages.with_shown_order``).
    A deleted Closing page is in no list. ``others``
    are the texts a Family sees outside the form. ``movable`` is False once the
    pages can no longer change (``pages_changeable``). There are ``own_count`` own
    pages, at most ``own_limit`` (``is_full``). ``order`` is the saved order and
    ``usual`` the usual one, of the shown pages, by which the page script knows an
    unsaved move. ``boxes`` are the "cannot" boxes (``page_boxes.box_list``) and
    ``questions`` the parish's own questions (``page_questions.question_list``).
    """
    by_slot = {page["slot"]: page for page in pages}
    order = shown_order(values, pages)
    usual = tuple(part for part in usual_order(values) if part in order)
    own = own_pages(values)
    names = NAMES | own
    reasons = REQUIRED_LOCKED if locked else REQUIRED

    def texts_of(key):
        """A page's texts, which are then listed nowhere else."""
        texts = [by_slot.pop(slot, None) for slot in TEXTS.get(key, (key,))]
        return [text for text in texts if text]

    def row(key, fixed=None):
        """One page's row."""
        can_go = key in own or key == "closing"
        why = held(values, key, locked=locked) if can_go else reasons.get(key)
        return {
            "key": key,
            "name": names[key],
            "texts": texts_of(key),
            "own": key in own,
            "deletable": can_go and not why,
            "required": why,
            "fixed": fixed,
            "fixed_label": FIXED.get(key),
            "position": None if fixed else order.index(key) + 1,
        }

    rows = [
        *(row(key, "first") for key in FIRST),
        *(row(key) for key in order),
        *(row(key, "last") for key in LAST),
    ]
    hidden = [
        {"key": key, "name": names[key], "why": why}
        for key, why in (WHY_OFF_LOCKED if locked else WHY_OFF).items()
        if key not in order
    ]
    return {
        "rows": rows,
        "hidden": hidden,
        "others": list(by_slot.values()),
        "places": range(1, len(usual) + 1),
        "usual": " ".join(usual),
        "is_usual": order == usual,
        "own_count": len(own),
        "own_limit": OWN_LIMIT,
        "is_full": len(own) >= OWN_LIMIT,
        "title_limit": TITLE_LIMIT,
        "movable": movable,
        "boxes": box_list(values, pages, order, names, locked=locked or not movable),
        "questions": question_list(
            values,
            attend_pages(values, pages, order),
            names,
            locked=locked or not movable,
        ),
        # Whether Campaign settings can bring a hidden page back.
        "switchable": movable and not locked,
    }


def order_review(before, after, own=(), own_after=None):
    """The names of the form's pages in order, now and after a change.

    ``before`` and ``after`` are the pages it shows (``shown_order``). ``own`` are
    the titles of the parish's own pages by their names, and ``own_after`` those
    after the change, if it changes them.
    """

    def lines(order, titles):
        """Every page of the form in one order."""
        names = NAMES | dict(titles)
        return [names[key] for key in (*FIRST, *order, *LAST)]

    return {
        "now": lines(before, own),
        "after": lines(after, own if own_after is None else own_after),
    }


def _alike(title):
    """A title as it is compared with another: a reader sees no other difference."""
    return " ".join(str(title).split()).casefold()


def taken_titles(values, shown, page=None):
    """The titles that ``page``, or a new page, can't have: every other page's.

    ``shown`` are the movable pages in the form. A deleted Closing never comes back
    in its campaign, so its names are free for the page that takes its place."""
    built_in = [
        *(name for key, name in NAMES.items() if key != "closing" or key in shown),
        *(name for name in _HEADINGS if name != "Closing" or "closing" in shown),
    ]
    return built_in + [
        title for name, title in own_pages(values).items() if name != page
    ]


def check_title(title, taken):
    """The rule of ``family_pages.validate`` in words, and no title twice.

    ``taken`` are the other pages' titles (``taken_titles``). A title that can't be
    used raises a ValidationError with the one reason.
    """
    others = {_alike(name) for name in taken}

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
