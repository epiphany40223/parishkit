"""What the Admin pages show of a page's form parts (#1063).

A form part is what the system draws within a page's text, such as the pledge. A
text names it by ``{{ part.<name> }}``, or it stands after the text.
``campaigns.family_pages.parts`` says which page has which. Here each has its name
and a picture of it with made-up answers, one file for every place that shows it:
the content editor's locked block, and every sample of a page.
"""

from dataclasses import dataclass
from html import escape

from django.templatetags.static import static
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.family_pages import (
    attend_page,
    holds_attend,
    questions,
)
from parishkit.stewardship.web.content import cut_at_parts

# Every picture is as wide as a Family page's text.
WIDTH = 640


@dataclass(frozen=True)
class FormPart:
    """One form part of one page's text."""

    name: str
    # After "Form part:", the tool's and the picture's name for screen readers.
    label: str
    file: str
    height: int
    width: int = WIDTH
    # A question's own words, which its picture, one for each kind, doesn't have.
    words: str = ""

    @property
    def picture(self):
        """The picture's address."""
        return static(f"stewardship/form-parts/{self.file}.svg")

    @property
    def spoken(self):
        """The picture's description."""
        return _("Form part: %(label)s") % {"label": self.label}


# What the system adds to a page, by the page's text.
_SYSTEM = {
    "census": (FormPart("system", _("your household’s details"), "household", 236),),
    "financial": (FormPart("system", _("your pledge"), "pledge", 196),),
    "additional": (
        FormPart("system", _("your additional information"), "additional", 132),
    ),
}


_MASS = FormPart("mass", _("cannot attend Mass"), "mass", 72)
_MASS_OFF = FormPart("mass", _("cannot attend Mass, which is switched off"), "mass", 72)


# The height of a question's picture, by its kind.
_ASKED = {"tick": 72, "choice": 164, "text": 132}


def _question(question):
    """One of the parish's own questions as a form part."""
    words = question["words"]
    return FormPart(
        f"question_{question['id']}",
        _("“%(question)s”") % {"question": words},
        f"question-{question['kind']}",
        _ASKED[question["kind"]],
        words=words,
    )


def page_parts(slot, campaign=None, html=""):
    """The form parts of one page's text, in the order they stand after it; most have
    none. ``campaign`` are the campaign's values, which say what page holds "cannot
    attend Mass" and each of the parish's own questions.

    While that box is off, the form draws nothing for it. Only the editor of a text
    (``html``) that still has its place shows it, so the place isn't lost unseen.
    """
    found, campaign = list(_SYSTEM.get(slot, ())), campaign or {}
    if holds_attend(campaign, slot):
        found.append(_MASS)
    elif slot == attend_page(campaign) and "mass" in cut_at_parts(html)[1::2]:
        found.append(_MASS_OFF)
    found += [_question(one) for one in questions(campaign) if one["page"] == slot]
    return tuple(found)


def sample_with_parts(slot, html, finished, campaign=None):
    """A sample of a page's text with a picture of each of its form parts.

    ``finished`` draws one piece of the text; the text is cut first, as the Family
    form cuts it (``responses.page_content.render_pages``), so no value can name a
    part. A part that the text doesn't place stands after it.
    """
    left = {part.name: part for part in page_parts(slot, campaign)}
    pieces = cut_at_parts(html)
    drawn = [finished(pieces[0])]
    for name, piece in zip(pieces[1::2], pieces[2::2], strict=True):
        if part := left.pop(name, None):
            drawn.append(_image(part))
        drawn.append(finished(piece))
    return "".join([*drawn, *map(_image, left.values())])


def _image(part):
    """A part's picture in a sample, under the words of a question."""
    words = f"<p><strong>{escape(part.words)}</strong></p>" if part.words else ""
    return words + (
        f'<p><img src="{escape(part.picture)}" alt="{escape(str(part.spoken))}" '
        f'width="{part.width}" height="{part.height}"></p>'
    )
