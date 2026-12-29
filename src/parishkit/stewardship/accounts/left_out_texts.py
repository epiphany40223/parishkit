"""Saved page texts that the Family form leaves out by mistake (#4191).

The form draws some pages' text only when the campaign names it in
``content_versions`` (``LEGACY_PAGE_REFERENCES``). A page whose module or setting
is off can't be named, so switching it off takes its name away, and the text stays
saved. Campaign settings names the text again once the page is back
(``campaign_views._draft_review``); a draft saved before it did so can still have a
page without its text, which Go live's Check then names.

Nobody chooses that state: removing a page's text deletes its record too, and a page
that isn't in ``LEGACY_PAGE_REFERENCES`` (a Member's, or one of the parish's own)
shows its text without being named.
"""

from django.utils.translation import ngettext

from .campaign_preview import SLOTS
from .content_forms import LEGACY_PAGE_REFERENCES, page_slots


def left_out_texts(document, campaign_id, values):
    """The saved texts that a campaign with these ``values`` shows, but doesn't name.

    Returns each text's record ID by its page's slot, in the pages' order, as
    ``content_versions`` names them. ``document`` is the applied one.
    """
    owner, named = str(campaign_id), values["content_versions"]
    saved = {
        row["values"]["slot"]: row["id"]
        for row in document["sections"].get("content", [])
        if (row["values"]["campaign_id"], row["values"]["kind"]) == (owner, "page")
    }
    return {
        slot: saved[slot]
        for slot in page_slots(values)
        if slot in LEGACY_PAGE_REFERENCES and slot in saved and slot not in named
    }


def _names(slots):
    """The pages' names, as Campaign settings and its review say them."""
    return ", ".join(str(SLOTS[slot]) for slot in slots)


def left_out_words(slots):
    """What is wrong with these pages now, and what mends it."""
    return ngettext(
        "The Family form shows this page without its saved text: %(pages)s. Save "
        "Campaign settings to put the text back, even if you change nothing there.",
        "The Family form shows these pages without their saved text: %(pages)s. Save "
        "Campaign settings to put the texts back, even if you change nothing there.",
        len(slots),
    ) % {"pages": _names(slots)}


def shown_again_words(slots):
    """The review's note on the texts that a change puts back."""
    return ngettext(
        "Families see this page's saved text again: %(pages)s.",
        "Families see these pages' saved texts again: %(pages)s.",
        len(slots),
    ) % {"pages": _names(slots)}
