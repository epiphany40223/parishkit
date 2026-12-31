"""Next year's starting file: the reader of the campaign setup file (#527).

``read`` takes the bytes that somebody uploaded and gives a ``Checked`` setup, or
raises ``SetupFileRefused`` with the words for the person. It changes nothing,
queries no database and doesn't log. ``campaign_setup_compare`` then holds the setup
against the new site's ParishSoft data. The format and what binds a reader are in
docs/specs/stewardship/campaign-setup-file/spec.md; the writer
(``campaign_setup_file``) has the constants that both use.

The file is not trusted: it may come from another parish and may have been
edited. Three rules follow.

- **A closed list of keys.** ``FILE`` names each key with its type, and ``_fit``
  copies those alone. Another key is listed by name and never taken over.
- **No rule of its own for a value.** Each goes through the check of the portal's
  own forms: ``campaign_values``, ``report_values``, ``validate_content_records``,
  and for pictures the functions that re-encode an upload.
- **Damage refuses the file; a rule leaves one thing out.** A wrong type, a missing
  key or a wrong digest means that the file isn't what a site wrote, so nothing of
  it is used. A value of the right type that this release refuses may well have
  been right when the file was made, so it alone is left out, and named: nobody
  loses a year's work over one text.

What the lines say may hold words of the file, as plain text with control
characters removed. A page must escape them, as templates do.
"""

import binascii
import hashlib
import json
import re
import warnings
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO
from types import NoneType
from uuid import UUID, uuid4

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from PIL import Image

from parishkit.stewardship.campaigns.active_roles import role_words
from parishkit.stewardship.campaigns.configuration import (
    BANNER_EMAILS,
    CAMPAIGN_KEYS,
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
    REMINDER_WORKGROUP,
    REMINDER_WORKGROUP_NAME,
    SHORT_LABEL,
    campaign_values,
    schedule_values,
)
from parishkit.stewardship.campaigns.domain import CampaignModule
from parishkit.stewardship.campaigns.family_pages import BOXES as FAMILY_BOXES
from parishkit.stewardship.campaigns.family_pages import (
    BUILT_IN,
    SWITCHES,
    boxes_off,
    has_text,
    own_pages,
    own_slot,
    page_order,
    questions,
    shown_slots,
    validate_boxes,
    with_order,
)
from parishkit.stewardship.campaigns.family_pages import QUESTIONS as FAMILY_QUESTIONS
from parishkit.stewardship.campaigns.family_pages import parts as page_parts
from parishkit.stewardship.campaigns.family_questions import (
    validate as validate_questions,
)
from parishkit.stewardship.campaigns.report_values import (
    BLOCK_LIMIT,
    REPORT_LIMIT,
    name_key,
    refused_parts,
)
from parishkit.stewardship.schema_primitives import text as plain_text
from parishkit.stewardship.source.catalog_names import clean_source_name
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.content import (
    FILE_PLACEHOLDER,
    LOGO_SIZES,
    PART_PLACEHOLDER,
    PLACEHOLDER,
    TAGS,
    UNREADABLE_IMAGE,
    bounded_text,
    offered_placeholders,
    prepare_artwork,
    prepare_content,
    prepare_slot_graphic,
    removed_markup,
    without_parts,
)
from parishkit.stewardship.web.design_tokens import PALETTES
from parishkit.stewardship.web.hosted_file_types import FileRefused, detect

from . import campaign_setup_file as setup_file
from . import page_boxes
from .artwork_views import SLOT_LABELS
from .branding_slots import SLOTS
from .content_schema import validate_content_records
from .hosted_file_content import content_problems
from .hosted_file_models import IMAGE_KINDS, KINDS, MAX_FILES, MAX_IMAGE_SIDE
from .hosted_files import clean_name, valid_slug
from .schedule_forms import email_names

# The file without its pictures: a configuration has at most 2 MB, and the
# line breaks and the names from ParishSoft add little to that.
SETTINGS_LIMIT = 4 * setup_file.MIB
# More than any list of a real setup has.
LIST_LIMIT = 2000
# How much of a name is shown, and how many unknown settings: more than a real file
# can have, so a page can name them all.
SHOWN, UNKNOWN_SHOWN = 80, LIST_LIMIT
# Places for an ID where a check wants one and the file has none.
_NIL, _OTHER = str(UUID(int=0)), str(UUID(int=1))

REFUSALS = {
    "too_large": gettext_lazy(
        "This file is larger than 28 MB, so it isn't a starting file. Choose the "
        "one that you downloaded from last year's site."
    ),
    "unreadable": gettext_lazy(
        "This file can't be read. It isn't a starting file, or it is damaged. "
        "Choose the one that you downloaded from last year's site, or download it "
        "there again."
    ),
    "other": gettext_lazy(
        "This isn't a starting file. Choose the one that you downloaded from last "
        "year's site. Its name starts with stewardship-campaign-setup."
    ),
    "newer": gettext_lazy(
        "A newer release of Stewardship made this file. Update this site first, "
        "then choose the file again."
    ),
    "damaged": gettext_lazy(
        "This file is damaged or was changed, so nothing of it was used. Download "
        "it from last year's site again."
    ),
}


class SetupFileRefused(Exception):
    """The whole file is refused: ``code`` is a key of ``REFUSALS``, whose words
    it has as its message. They are fixed, so they hold nothing of the file. It is
    no ``ValueError``, which here refuses one thing of the file."""

    def __init__(self, code):
        super().__init__(str(REFUSALS[code]))
        self.code = code


@dataclass(frozen=True)
class Line:
    """One thing that the check page says: what it is about, and words about it."""

    label: str
    words: tuple


@dataclass(frozen=True)
class CheckedPicture:
    """One picture or document, checked and encoded again as an upload is.

    ``source_sha256`` is the digest of the bytes that the old site had: a hosted
    file with it is the same file, though a JPEG is encoded once more here.
    """

    key: str
    name: str | None
    kind: str
    width: int | None
    height: int | None
    sha256: str
    source_sha256: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class Checked:
    """A setup that a new campaign can be made from.

    ``setup`` has the file's keys ``format_version``, ``made_by``, ``made_on``,
    ``campaign_year``, ``parish``, ``campaign``, ``texts``, ``schedules`` and
    ``reports``, each in the file's own form, as plain JSON values. Each thing in
    it passed today's checks for itself; those that take several schedules together
    come when a site saves them. What was left out is absent, or None where a form
    would only have suggested it. ``pictures`` are those that it names.
    ``sha256`` is the uploaded file's.
    """

    setup: dict
    pictures: tuple
    taken: tuple
    check: tuple
    left: tuple
    sha256: str


@dataclass(frozen=True)
class Mailings:
    """The schedules and report emails of a file, by themselves (``mailings``).

    ``start_date`` is last year's first day, or None when today's rules refuse its
    dates, and ``left`` names what this release leaves out.
    """

    start_date: str | None
    schedules: tuple
    reports: tuple
    left: tuple


# -------------------------------------------------------- the shape of the file


@dataclass(frozen=True)
class _Object:
    """An object's keys with the shape of each, those it must have and others."""

    needed: dict
    optional: dict = field(default_factory=dict)


@dataclass(frozen=True)
class _Each:
    """An object whose keys are names, each value of one shape."""

    shape: object


@dataclass(frozen=True)
class _Words:
    """A short list of short texts, such as a choice among a few names."""

    most: int
    longest: int


# A tuple is the types that a value may have, with an object or ``_Words`` among
# them; a list of one shape is a list of it.
_TEXT, _FLAG, _NUMBER = (str,), (bool,), (int,)
_NAME, _SIZE = (str, NoneType), (int, NoneType)
_NAMED = [_Object({"number": _NUMBER, "name": _NAME})]
_SETTINGS = {
    "name": _TEXT,
    "year_label": _NAME,
    "timezone": _TEXT,
    "start_date": _TEXT,
    "end_date": _TEXT,
    "modules": [_TEXT],
    "additional_information": _FLAG,
    "families": _Object(
        {"rule": _TEXT},
        {"registered": _FLAG, "family_groups": _NAMED, "member_statuses": [_TEXT]},
    ),
    "ministries": _NAMED,
    MINISTRY_LEADER_ROLES: [_TEXT],
    MINISTRY_INACTIVE_ROLES: [_NAME],
    REMINDER_WORKGROUP: _TEXT,
    "financial": (
        NoneType,
        _Object(
            {
                "start": _TEXT,
                "end": _TEXT,
                "comparison_start": _TEXT,
                "comparison_end": _TEXT,
                "funds": _NAMED,
                "comparison_funds": _NAMED,
            }
        ),
    ),
    "share_options": [
        _Object({"label": _TEXT, "short_label": _NAME, "free_text": _FLAG})
    ],
    "family_pages": _Object(
        {"order": [_TEXT]},
        {"own": [_Object({"id": _NUMBER, "title": _TEXT})], "last_id": _NUMBER},
    ),
    FAMILY_BOXES: _Object({"off": [_TEXT], "attend_page": _TEXT}),
    FAMILY_QUESTIONS: _Object(
        {
            "last_id": _NUMBER,
            "questions": [
                _Object(
                    {
                        "id": _NUMBER,
                        "page": _TEXT,
                        "kind": _TEXT,
                        "words": _TEXT,
                        "mandatory": _FLAG,
                    },
                    {
                        "choices": [_Object({"id": _NUMBER, "words": _TEXT})],
                        "last_choice_id": _NUMBER,
                    },
                )
            ],
        }
    ),
    "artwork": _Object({"images": _Each(_TEXT), "hide_banner": [_TEXT]}),
}
_NEEDED = {
    setup_file.CAMPAIGN[key][0] for key in CAMPAIGN_KEYS & {*setup_file.CAMPAIGN}
}
FILE = _Object(
    {
        "format": _TEXT,
        "format_version": _NUMBER,
        "made_by": _TEXT,
        "made_on": _TEXT,
        "campaign_year": _TEXT,
        "parish": _Object(
            {
                "palette": _NAME,
                "date_format": _NAME,
                "logos": _Object(dict.fromkeys(setup_file.LOGOS, _TEXT)),
            }
        ),
        "campaign": _Object(
            {name: shape for name, shape in _SETTINGS.items() if name in _NEEDED},
            {name: shape for name, shape in _SETTINGS.items() if name not in _NEEDED},
        ),
        "texts": [
            _Object(
                {"key": _TEXT, "kind": _TEXT, "slot": _TEXT, "removed": _FLAG},
                {"default": _FLAG, "subject": _NAME, "html": _TEXT, "text": _TEXT},
            )
        ],
        "schedules": [
            _Object({"kind": _TEXT, "date": _TEXT, "time": _TEXT, "text": _NAME})
        ],
        "reports": [
            _Object(
                dict.fromkeys(setup_file.REPORT, _TEXT)
                | {
                    "recipients": [_TEXT],
                    "schedule": _Object(
                        {},
                        dict.fromkeys(setup_file.REPORT_SCHEDULE, _TEXT)
                        | {"weekdays": [_NUMBER]},
                    ),
                    "content_required": _FLAG,
                    "blocks": [
                        _Object(
                            {
                                "block": _TEXT,
                                "version": _NUMBER,
                                # Its block checks each one. "Which charts" is
                                # a list of names; no option needs a longer one.
                                "options": _Each(
                                    (bool, int, str, NoneType, _Words(50, 100))
                                ),
                            }
                        )
                    ],
                }
            )
        ],
        "pictures": [
            _Object(
                {
                    "key": _TEXT,
                    "name": _NAME,
                    "kind": _TEXT,
                    "width": _SIZE,
                    "height": _SIZE,
                    "size": _NUMBER,
                    "sha256": _TEXT,
                    # A number is the place of the bytes that ``_parse`` cut out.
                    "data": (str, int),
                }
            )
        ],
        "left_out": _Object(
            {
                "pictures": [
                    _Object(
                        {"key": _TEXT, "name": _NAME, "size": _SIZE, "reason": _TEXT}
                    )
                ],
                "report_recipients": [_Object({"report": _TEXT, "count": _NUMBER})],
            }
        ),
    }
)


def _damaged():
    """The refusal of a file that no site wrote like this."""
    return SetupFileRefused("damaged")


def _need(condition):
    """Refuse the file unless ``condition`` holds."""
    if not condition:
        raise _damaged()


def _sound(value):
    """A string that PostgreSQL and a page can hold: no NUL, no half character."""
    whole = value if value.isascii() else value.encode(errors="replace").decode()
    _need(whole == value and "\x00" not in value)
    return value


def _fit(value, shape, path, unknown):
    """A copy of ``value`` with the keys that ``shape`` names and no other.

    Another key is added to ``unknown`` by its path. A wrong type or a missing
    key refuses the file.
    """
    if isinstance(shape, tuple):
        if type(value) in shape:
            return _sound(value) if type(value) is str else value
        inside = [one for one in shape if isinstance(one, _Object | _Words)]
        _need(inside)
        shape = inside[0]
    if isinstance(shape, _Words):
        _need(type(value) is list and len(value) <= shape.most)
        _need(all(type(one) is str and len(one) <= shape.longest for one in value))
        return [_sound(one) for one in value]
    if isinstance(shape, list):
        _need(type(value) is list and len(value) <= LIST_LIMIT)
        return [_fit(item, shape[0], path, unknown) for item in value]
    _need(type(value) is dict)
    if isinstance(shape, _Each):
        _need(len(value) <= LIST_LIMIT)
        return {
            _sound(key): _fit(item, shape.shape, path, unknown)
            for key, item in value.items()
        }
    known = shape.needed | shape.optional
    _need(shape.needed.keys() <= value.keys())
    for key in value.keys() - known.keys():
        unknown.add(f"{path}{shown_name(key)}")
    return {
        key: _fit(value[key], inner, f"{path}{key}.", unknown)
        for key, inner in known.items()
        if key in value
    }


def shown_name(value):
    """Words of the file as a person may see them: one line, no control or
    direction characters, and not too long."""
    words = clean_source_name(value[:1000], "")[0]
    return words if len(words) <= SHOWN else words[: SHOWN - 1].rstrip() + "…"


# A picture's bytes in the file. Before the first quote stands no backslash, so
# this is a key of its own and never part of a text, whose quotes are escaped.
_BYTES = re.compile(rb'(?<!\\)"data"\s*+:\s*+"([A-Za-z0-9+/=]*+)"')


def _parse(data):
    """The JSON value of ``data``, and the pictures' Base64 as views of it.

    The Base64 is cut out first and only its number is parsed, so the pictures are
    never held as text: one emoji in an email would make Python keep all of it at
    four bytes a character. Both limits come before the work. JSON's own errors,
    nesting without end, a key given twice, a number no setting has and NaN are all
    one refusal.
    """

    def once(pairs):
        """An object, unless it has a key twice: which one counts is a guess."""
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError
        return found

    def whole(digits):
        """A number of at most 64 bits, and no work on a longer one."""
        if len(digits) > 20:
            raise ValueError
        return int(digits)

    def never(_word):
        """NaN and the infinities, which are not JSON."""
        raise ValueError

    view, blobs, pieces, end = memoryview(data), [], [], 0
    for match in _BYTES.finditer(data):
        if len(blobs) == LIST_LIMIT:
            raise SetupFileRefused("unreadable")
        pieces += (view[end : match.start()], b'"data": %d' % len(blobs))
        blobs.append(view[match.start(1) : match.end(1)])
        end = match.end()
    if len(data) - sum(len(blob) for blob in blobs) > SETTINGS_LIMIT:
        raise SetupFileRefused("unreadable")
    rest = b"".join((*pieces, view[end:]))
    try:
        parsed = json.loads(
            rest.decode(),
            object_pairs_hook=once,
            parse_int=whole,
            parse_constant=never,
        )
    except (ValueError, RecursionError):
        raise SetupFileRefused("unreadable") from None
    return parsed, dict(enumerate(blobs))


# ------------------------------------------------------------- the settings

# A campaign that every check accepts, to try one setting at a time on.
_PLAIN = {
    "name": "Campaign",
    "year_label": None,
    "timezone": "UTC",
    "start_date": "2000-01-01",
    "end_date": "2000-01-31",
    "modules": sorted(module.value for module in CampaignModule),
    "ministry_duids": [],
    "financial": None,
    "share_options": [],
    "content_versions": {},
    "additional_information": True,
}
_KEYS = {name: key for key, (name, _writer) in setup_file.CAMPAIGN.items()}
LABELS = {
    "name": gettext_lazy("Campaign name"),
    "year_label": gettext_lazy("Stewardship year label"),
    "timezone": gettext_lazy("Campaign time zone"),
    "start_date": gettext_lazy("Campaign dates"),
    "modules": gettext_lazy("Campaign modules"),
    "families": gettext_lazy("Families in this campaign"),
    "ministries": gettext_lazy("Included Ministries"),
    MINISTRY_LEADER_ROLES: gettext_lazy("Ministry leader roles"),
    MINISTRY_INACTIVE_ROLES: gettext_lazy("Roles that don't count as active"),
    REMINDER_WORKGROUP: REMINDER_WORKGROUP_NAME,
    "financial": gettext_lazy("Commitment period and funds"),
    "share_options": gettext_lazy("Share options"),
    "family_pages": gettext_lazy("Order of the pages"),
    FAMILY_BOXES: gettext_lazy("Boxes that are off"),
    FAMILY_QUESTIONS: gettext_lazy("Your own questions"),
    "artwork": gettext_lazy("Campaign images"),
}
_REFUSED = gettext_lazy("This release doesn't accept it.")
_GONE = gettext_lazy("This release doesn't have it.")
_NO_PAGE = gettext_lazy("The page that it was on isn't there.")


def row_numbers(rows):
    """The ParishSoft numbers of ``rows``."""
    return [row["number"] for row in rows]


def _stored_families(value):
    """The Families rule with its groups' numbers as IDs."""
    if "family_groups" not in value:
        return value
    groups = [
        {"id": row["number"], "name": row["name"]} for row in value["family_groups"]
    ]
    return value | {"family_groups": groups}


def _stored_financial(value):
    """The commitment periods and funds, or None."""
    if value is None:
        return None
    kept = {name: item for name, item in value.items() if "funds" not in name}
    return kept | {
        "fund_duids": row_numbers(value["funds"]),
        "comparison_fund_duids": row_numbers(value["comparison_funds"]),
        "overlap_confirmed": False,
    }


def _stored_options(value):
    """The share options, each with a new ID."""
    return [
        {"id": str(uuid4()), "label": row["label"], "free_text": row["free_text"]}
        | ({} if row["short_label"] is None else {SHORT_LABEL: row["short_label"]})
        for row in value
    ]


_STORED = {
    "families": _stored_families,
    "ministries": row_numbers,
    "financial": _stored_financial,
    "share_options": _stored_options,
}


def stored(name, value):
    """``(key, value)`` of a campaign's configuration for the file's setting
    ``name``: the writer's tables the other way round.

    For every setting but ``artwork``, whose pictures get their IDs only when they
    are stored on the new site.
    """
    return _KEYS[name], _STORED.get(name, lambda same: same)(value)


def _accepted(**settings):
    """Whether today's rules for a campaign accept these settings of the file."""
    try:
        campaign_values(_PLAIN | dict(stored(*item) for item in settings.items()))
    except (ValueError, OverflowError):
        return False
    return True


class _Notes(list):
    """The lines about what is not taken over."""

    def add(self, label, *words):
        """One thing and why, in sentences."""
        self.append(Line(str(label), tuple(str(word) for word in words)))


def _known(names, known, label, left):
    """Those of ``names`` that this release has; the others are noted."""
    for name in names:
        if name not in known:
            left.add(f"{label}: {shown_name(name)}", _GONE)
    return [name for name in names if name in known]


def _campaign(given, left):
    """The campaign's settings, each that today's rules accept.

    Those that a form only suggests become None. Of the lists, only what is
    refused goes: one share option, or one page of the parish's own.
    """
    kept = dict(given)

    def refuse(name):
        """Leave a setting out and say so."""
        left.add(LABELS[name], _REFUSED)
        kept.pop(name, None)

    for name in ("name", "year_label", "timezone"):
        if not _accepted(**{name: given[name]}):
            refuse(name)
            kept[name] = None
    if not _accepted(start_date=given["start_date"], end_date=given["end_date"]):
        refuse("start_date")
        kept |= {"start_date": None, "end_date": None}
    _need(given["modules"])
    modules = {*_known(given["modules"], _PLAIN["modules"], LABELS["modules"], left)}
    kept["modules"] = sorted(modules)
    if modules != {*given["modules"]}:
        # A module that is gone takes its settings along. In a file whose modules
        # are all known, such a setting is a contradiction and refused below.
        given = given | _without_modules(given, modules, left)
    for name, empty in (("ministries", []), ("financial", None)):
        if not _accepted(**{name: given[name]}):
            refuse(name)
            kept[name] = empty
        else:
            kept[name] = given[name]
    for name in ("families", MINISTRY_LEADER_ROLES, REMINDER_WORKGROUP):
        if name in given and not _accepted(**{name: given[name]}):
            refuse(name)
    roles = {MINISTRY_LEADER_ROLES, MINISTRY_INACTIVE_ROLES} & kept.keys()
    if not _accepted(**{name: kept[name] for name in roles}):
        # A leader role always counts, so the two lists are judged together.
        refuse(MINISTRY_INACTIVE_ROLES)
    kept["share_options"] = []
    for option in given["share_options"]:
        if _accepted(share_options=[*kept["share_options"], option]):
            kept["share_options"].append(option)
        else:
            left.add(
                f"{LABELS['share_options']}: {shown_name(option['label'])}", _REFUSED
            )
    if "family_pages" in given:
        pages = _family_pages(given["family_pages"], left)
        kept.pop("family_pages")
        if pages is not None:
            kept["family_pages"] = pages
    _on_pages(kept, left)
    # Each is right by itself; together they are what one campaign can have.
    whole = {name: value for name, value in kept.items() if name != "artwork"}
    whole = {name: value for name, value in whole.items() if value is not None}
    if not modules:
        # This release has none of them: the person chooses anew.
        del whole["modules"]
    _need(_accepted(**whole))
    return kept


def _without_modules(given, modules, left):
    """The settings, emptied, whose module is not among ``modules``."""
    emptied = {}
    for name, module, empty in (
        ("ministries", "ministry", []),
        ("financial", "financial", None),
        ("share_options", "financial", []),
    ):
        if module not in modules and given[name]:
            left.add(LABELS[name], _("Its module is not one that this release has."))
            emptied[name] = empty
    return emptied


def _family_pages(given, left):
    """The form's order and own pages, or None for the usual ones."""
    _need(("own" in given) == ("last_id" in given))
    own = []
    for row in given.get("own", []):
        tried = {"own": [*own, row], "last_id": given["last_id"]}
        order = [*BUILT_IN, *(own_slot(one["id"]) for one in tried["own"])]
        if _accepted(family_pages={"order": order} | tried):
            own.append(row)
        else:
            left.add(shown_name(row["title"]), _REFUSED)
    return _arranged(given, own, left)


def _arranged(pages, own, left):
    """``pages`` with the own pages ``own`` alone, each page in it once.

    An own page that goes leaves no hole. A page that this release no longer has,
    or has since, changes the order, which is then said.
    """
    before = {own_slot(row["id"]) for row in pages.get("own", [])}
    now = {own_slot(row["id"]) for row in own}
    named = [name for name in pages["order"] if name in now or name not in before]
    kept = {"order": named}
    if "last_id" in pages:
        kept |= {"own": own, "last_id": pages["last_id"]}
    order = page_order({"family_pages": kept}) or BUILT_IN
    if list(order) != named:
        left.add(LABELS["family_pages"], _("It names other pages than this release."))
    arranged = with_order({"family_pages": kept}, order)
    if arranged is not None and not _accepted(family_pages=arranged):
        left.add(LABELS["family_pages"], _REFUSED)
        return None
    return arranged


def _fits(check, campaign, **settings):
    """Whether ``check``, a rule of the boxes or the questions, accepts ``settings``
    beside the pages and modules of ``campaign``."""
    try:
        check(campaign | settings)
    except ValueError:
        return False
    return True


def _on_pages(campaign, left, closing=True):
    """Keep the boxes and questions whose page is there, by the site's own rules.

    Once for the settings by themselves, and again when the texts are known: an own
    page may have gone with its text, and without words (not ``closing``) the form
    has no Closing page. A box can't go, so "cannot attend Mass" goes back to Welcome.
    """
    pages = shown_slots(campaign) - (set() if closing else {"closing"})
    if value := campaign.pop(FAMILY_QUESTIONS, None):
        kept = []
        for row in value["questions"]:
            tried = value | {"questions": [*kept, row]}
            if row["page"] in pages and _fits(
                validate_questions, campaign, **{FAMILY_QUESTIONS: tried}
            ):
                kept.append(row)
            else:
                why = _REFUSED if row["page"] in pages else _NO_PAGE
                left.add(_question(row), why)
        value = value | {"questions": kept}
        if _fits(validate_questions, campaign, **{FAMILY_QUESTIONS: value}):
            campaign[FAMILY_QUESTIONS] = value
        else:
            left.add(LABELS[FAMILY_QUESTIONS], _REFUSED)
    if value := campaign.pop(FAMILY_BOXES, None):
        off = {*_known(value["off"], SWITCHES, LABELS[FAMILY_BOXES], left)}
        page = value["attend_page"]
        value = {"off": [name for name in SWITCHES if name in off], "attend_page": page}
        if page != "welcome" and not (
            (page in pages or "cannot_attend" in off)
            and _fits(validate_boxes, campaign, **{FAMILY_BOXES: value})
        ):
            left.add(
                _("Page of “%(box)s”") % {"box": page_boxes.NAMES["cannot_attend"]},
                _NO_PAGE,
                _("The box is on the Welcome page again."),
            )
            value["attend_page"] = "welcome"
        # All on and on Welcome is stored as no value.
        if _fits(validate_boxes, campaign, **{FAMILY_BOXES: value}):
            campaign[FAMILY_BOXES] = value


def _question(row):
    """What a person calls a question of the parish's own."""
    return _("Question “%(words)s”") % {"words": shown_name(row["words"])}


def _parish(given, left):
    """The colors and the date format, each None when this release lacks it."""
    kept = dict(given)
    for name, known, label in (
        ("palette", PALETTES, _("Colors")),
        ("date_format", dates.FORMATS, _("Date format")),
    ):
        if given[name] is not None and given[name] not in known:
            left.add(f"{label}: {shown_name(given[name])}", _GONE)
            kept[name] = None
    return kept


# ------------------------------------------------------------- the pictures


def _picture_label(key, name=None):
    """What a person calls a picture: its file's name, or its place's."""
    looks = {f"logo.{size}": slot.title for size, slot in SLOTS.items()}
    looks |= {f"artwork.{slot}": label for slot, label in SLOT_LABELS.items()}
    return str(shown_name(name or "") or looks.get(key) or shown_name(key))


def _whole(row, blobs):
    """A picture's bytes, which must be those that the old site wrote."""
    data = row["data"]
    if type(data) is int:
        # Each cut-out is used once, whatever number the file itself says.
        data = blobs.pop(data, None)
        _need(data is not None)
    try:
        found = binascii.a2b_base64(data, strict_mode=True)
    except ValueError:
        raise _damaged() from None
    _need(len(found) == row["size"])
    _need(hashlib.sha256(found).hexdigest() == row["sha256"])
    return found


def _measures(data):
    """An image's width and height from its header, or None."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
                return image.size
    except UNREADABLE_IMAGE:
        return None


def _encoded(row, data):
    """A picture as an upload of it would be stored; ``ValueError`` if refused.

    The size in its header is compared first. No site stores more than
    ``MAX_IMAGE_SIDE`` pixels a side, so a small file with a huge picture costs
    nothing, and neither do many of them.
    """
    place, _dot, name = row["key"].partition(".")
    if row["kind"] in IMAGE_KINDS:
        size = _measures(data)
        if size != (row["width"], row["height"]) or max(size) > MAX_IMAGE_SIDE:
            raise ValueError
    if place == "file":
        made = detect(data)
        if made.kind != row["kind"]:
            raise ValueError
        return made.kind, made
    if place == "logo":
        return "png", prepare_slot_graphic(data, name, LOGO_SIZES[name])
    label = "banner" if name == "banner" else "section"
    return "png", prepare_artwork(BytesIO(data), label)[label]


def _checked(key, name, kind, made, source):
    """The ``CheckedPicture`` of an encoded one."""
    digest = hashlib.sha256(made.data).hexdigest()
    return CheckedPicture(
        key, name, kind, made.width, made.height, digest, source, made.data
    )


def _pictures(rows, blobs, wanted, left):
    """The pictures and documents by key that ``wanted`` names and that pass.

    Every one is held against its digest, wanted or not: a wrong one says that the
    file is damaged.
    """
    found, seen, files = {}, set(), 0
    for row in rows:
        key = row["key"]
        place, _dot, name = key.partition(".")
        _need(key not in seen and row["kind"] in KINDS)
        _need(place == "file" or row["kind"] == "png")
        seen.add(key)
        data = _whole(row, blobs)
        label = _picture_label(key, row["name"])
        if key not in wanted:
            left.add(label, _("Nothing in the file uses it."))
            continue
        files += place == "file"
        if files > MAX_FILES:
            left.add(
                label, _("A site holds at most %(most)s files.") % {"most": MAX_FILES}
            )
            continue
        try:
            kind, made = _encoded(row, data)
        except FileRefused as refusal:
            macro = refusal.reason == "macro"
            left.add(label, _("It holds macros.") if macro else _REFUSED)
            continue
        except ValueError:
            left.add(label, _REFUSED)
            continue
        original = clean_name(row["name"] or name) if place == "file" else None
        found[key] = _checked(key, original, kind, made, row["sha256"])
    return found


def _logos(logos, found, left):
    """The picture of each logo size, or None for all: a site has every size."""
    if set(logos.values()) <= found.keys():
        return logos
    for key in logos.values():
        found.pop(key, None)
    left.add(_("Parish logos"), _("Not every size is there. This site keeps its own."))
    return None


# ---------------------------------------------------------------- the texts


def _text_keys(texts, own):
    """Hold each text's key against its kind and slot, and each against the others.
    A text of the parish's own needs its page among ``own``."""
    pages = {own_slot(row["id"]) for row in own}
    seen = set()
    for entry in texts:
        key, kind, slot = entry["key"], entry["kind"], entry["slot"]
        many = kind == "email" and slot != "confirmation"
        stem = key.rpartition(".")[0] if many else key
        _need(kind in ("page", "email") and stem == f"{kind}.{slot}")
        _need(not many or re.fullmatch(r"[1-9][0-9]{0,5}", key.rpartition(".")[2]))
        _need(key not in seen)
        seen.add(key)
        _need(kind == "email" or not slot.startswith("own_") or slot in pages)
        body = {"subject", "html", "text"} & entry.keys()
        if entry["removed"]:
            _need(kind == "page" and not body and "default" not in entry)
        else:
            _need("default" in entry and len(body) == (0 if entry["default"] else 3))


_LINK = re.compile(r'<a\b((?:[^">]|"[^"]*")*)>(.*?)</a>', re.S)
_PART_PARAGRAPH = re.compile(rf"<p>\s*{PART_PLACEHOLDER.pattern}\s*</p>")
_TEXT_FILE = re.compile(r"(?:: )?" + FILE_PLACEHOLDER.pattern)
# What a content record has of an entry.
_CONTENT = ("kind", "slot", "subject", "html", "text")
_OPENED = re.compile(r"<([A-Za-z][A-Za-z0-9]*)")
# One tag of sanitized HTML, whose attributes may hold a bare "<" or ">".
_TAG = re.compile(r'<(/?)([a-z][a-z0-9]*)(?:[^">]|"[^"]*")*>')
# The most tags open at one place, and the most that no stored text has at all. A
# list in a list in a quotation has some ten open.
DEEPEST = 100


def _sanitized(html, text):
    """A text as the editor would save it. ``ValueError`` refuses this one text.

    The sanitizer and Python take seconds for thousands of tags within tags, so
    such HTML must cost that once and not for every text. Two rules see to it.
    Tags that stored HTML never has refuse the text before it is sanitized. What is
    then too deep, or grows beyond the limit, refuses the file: every text that a
    site wrote was sanitized before and comes out as it went in.
    """
    for part in (html, text):
        bounded_text(part)
    if sum(tag.lower() not in TAGS for tag in _OPENED.findall(html)) > DEEPEST:
        raise ValueError("The HTML has tags that no text has.")
    try:
        made = prepare_content(html, text=text)
    except ValueError:
        raise _damaged() from None
    depth = 0
    for end, tag in _TAG.findall(made.html):
        if tag not in ("br", "img"):
            depth += -1 if end else 1
            _need(depth <= DEEPEST)
    return made


def _removed(before, after):
    """What the sanitizer took out of a text, as words for a line, or none."""
    dropped = removed_markup(before) if before != after else ()
    if not dropped:
        return ()
    shown = ", ".join(shown_name(one) for one in dropped)
    return (
        _("Formatting that isn't allowed was removed: %(what)s.") % {"what": shown},
    )


def _without_files(html, text, gone):
    """Sanitized HTML and its text without the files ``gone``: a link to one leaves
    its words, a picture nothing. (The sanitizer drops an image without a source.)"""
    html = _LINK.sub(
        lambda link: (
            link[2] if gone & {*FILE_PLACEHOLDER.findall(link[1])} else link[0]
        ),
        html,
    )
    html = FILE_PLACEHOLDER.sub(
        lambda found: "" if found[1] in gone else found[0], html
    )
    text = _TEXT_FILE.sub(lambda found: "" if found[1] in gone else found[0], text)
    return prepare_content(html, text=text)


def _without_parts(html, text, gone):
    """Sanitized HTML and its text without the form parts ``gone``, each with the
    paragraph that it has to itself. The page draws a part that is there anyway."""

    def rest(found):
        """Nothing in the place of a part that is gone."""
        return "" if found[1] in gone else found[0]

    html = PART_PLACEHOLDER.sub(rest, _PART_PARAGRAPH.sub(rest, html))
    text = re.sub(r"\n{3,}", "\n\n", PART_PLACEHOLDER.sub(rest, text)).strip()
    return prepare_content(html, text=text)


def _part_name(part, asked):
    """What a person calls a form part: a question of the file by its words."""
    if part == "mass":
        return str(page_boxes.NAMES["cannot_attend"])
    if part in asked:
        return _question(asked[part])
    return "{{ part." + shown_name(part) + " }}"


def _valid_text(values, campaign):
    """Refuse a text as saving it would: the one check of a content record.

    Beside it stands a Closing page with words, which some designs need; whether the
    file's own has any is looked at once, when every text is known.
    """
    slot, pages = values["slot"], campaign.get("family_pages", {}).get("own", [])
    design = {
        name: campaign[name]
        for name in (FAMILY_BOXES, FAMILY_QUESTIONS)
        if name in campaign
    } | {
        "content_versions": {"closing": _OTHER},
        "family_pages": {"own": [row for row in pages if own_slot(row["id"]) == slot]},
    }
    closing = {"kind": "page", "slot": "closing", "subject": None}
    records = {_OTHER: closing | {"html": "<p>x</p>", "text": "x"}}
    records |= {_OTHER if slot == "closing" else _NIL: values}
    validate_content_records(
        {
            "sections": {
                "campaigns": [{"id": _NIL, "values": design}],
                "content": [
                    {"id": key, "values": row | {"campaign_id": _NIL}}
                    for key, row in records.items()
                ],
            }
        }
    )


class _Unusable(ValueError):
    """A text that a save by hand would refuse; its arguments are why, in sentences."""


def _why_refused(entry):
    """Why today's rules refuse a text: the placeholders it can't use, or that."""
    known = offered_placeholders(entry["kind"], entry["slot"])
    parts = (entry["subject"] or "", entry["html"], entry["text"])
    used = PLACEHOLDER.findall(" ".join(parts))
    names = [name for name in dict.fromkeys(used) if name not in known]
    if not names:
        return _REFUSED
    return _("It uses %(names)s, which this release doesn't have here.") % {
        "names": ", ".join("{{ " + shown_name(name) + " }}" for name in names[:5])
    }


def _texts(texts, campaign, asked, kinds, name, notes):
    """The texts that this site can use, and the slugs of files that they lost.

    ``asked`` are the file's questions by their form part, ``kinds`` the files that
    can be linked and ``name(entry)`` a text's name. A refused text of a built-in
    page or an email becomes this release's default; one of an own page has none, and
    is left out. A text that places a part its page doesn't hold loses that alone.
    """
    left, check = notes
    titles, kept, lost = own_pages(campaign), [], {}
    held = page_parts(campaign)
    for entry in texts:
        slots = setup_file.PAGES if entry["kind"] == "page" else setup_file.EMAILS
        built_in = entry["slot"] in slots
        if not built_in and entry["slot"] not in titles:
            # An own page was refused, and that was said (``_text_keys`` has seen
            # that it is in the file).
            if not entry["slot"].startswith("own_"):
                left.add(shown_name(entry["key"]), _GONE)
            continue
        _need(built_in or not (entry["removed"] or entry["default"]))
        if "html" not in entry:
            kept.append(entry)
            continue
        try:
            made = _sanitized(entry["html"], entry["text"])
            dropped = _removed(entry["html"], made.html)
            used = {*FILE_PLACEHOLDER.findall(f"{made.html} {made.text}")}
            if gone := used - kinds.keys():
                made = _without_files(made.html, made.text, gone)
            here = held.get(entry["slot"], ()) if entry["kind"] == "page" else ()
            placed = PART_PLACEHOLDER.findall(f"{made.html} {made.text}")
            away = [part for part in dict.fromkeys(placed) if part not in here]
            if away:
                made = _without_parts(made.html, made.text, {*away})
            entry = entry | {"html": made.html, "text": made.text}
            _valid_text({key: entry[key] for key in _CONTENT}, campaign)
            # What stops a save by hand stops it here, but for a picture without a
            # description, which is a note.
            if wrong := content_problems(
                made.html, made.text, kinds, undescribed=False
            ):
                raise _Unusable(*wrong)
            if away:
                words = ", ".join(_part_name(part, asked) for part in away[:5])
                left.add(
                    name(entry),
                    _("It placed what isn't on this page: %(what)s.") % {"what": words},
                )
            if dropped:
                check.add(name(entry), *dropped)
            for problem in content_problems(made.html, made.text, kinds):
                check.add(name(entry), problem)
            for slug in gone:
                lost.setdefault(slug, []).append(name(entry))
            kept.append(entry)
        except ValueError as error:
            told = isinstance(error, _Unusable)
            left.add(
                name(entry),
                *(error.args if told else (_why_refused(entry),)),
                _("This release's own text takes its place.")
                if built_in
                else _("The page is left out with it."),
            )
            if built_in:
                blank = {part: entry[part] for part in ("key", "kind", "slot")}
                kept.append(blank | {"removed": False, "default": True})
    return kept, lost


def _closing_has_words(texts):
    """Whether the form has a Closing page: its text has words beside any part."""
    closing = next((one for one in texts if one["key"] == "page.closing"), None)
    if closing is None or closing["removed"]:
        return False
    return closing["default"] or has_text(without_parts(closing["html"])[0])


def refit(setup, modules, additional):
    """``(campaign, texts, lines)``: a checked setup for the modules that the new
    campaign has, which a person chooses anew.

    A text goes with its page, and so do the questions on it; "cannot attend Mass"
    goes back to Welcome. A text loses the place of what its page no longer holds. If
    that was all it had, the page has no text, as if it had been taken away. The
    lines name all of these. With last year's modules only a file that contradicts
    itself changes here.
    """
    campaign = setup["campaign"] | {
        "modules": sorted(modules),
        "additional_information": additional,
    }
    left, titles = _Notes(), own_pages(campaign)
    asked = {f"question_{row['id']}": row for row in questions(campaign)}
    offered, names = setup_file.page_slots(campaign), _email_names(setup["texts"])

    def name(entry):
        """A text's name, as the portal gives it."""
        return setup_file.text_label(entry, titles, names.get(entry["key"]))

    if "financial" not in modules and campaign["share_options"]:
        left.add(
            LABELS["share_options"], _("Financial stewardship isn't in this campaign.")
        )
    texts = []
    for entry in setup["texts"]:
        if entry["kind"] == "email" or entry["slot"] in offered:
            texts.append(entry)
        elif "html" in entry:
            left.add(name(entry), _("Its page isn't in this campaign."))
    _on_pages(campaign, left, _closing_has_words(texts))
    held, fitted = page_parts(campaign), []
    for entry in texts:
        if entry["kind"] == "page" and "html" in entry:
            placed = PART_PLACEHOLDER.findall(f"{entry['html']} {entry['text']}")
            away = {*placed} - {*held.get(entry["slot"], ())}
            if away:
                made = _without_parts(entry["html"], entry["text"], away)
                words = ", ".join(_part_name(part, asked) for part in sorted(away)[:5])
                left.add(
                    name(entry),
                    _("It placed what isn't on this page: %(what)s.") % {"what": words},
                )
                entry = entry | {"html": made.html, "text": made.text}
                if not made.html.strip():
                    entry = {part: entry[part] for part in ("key", "kind", "slot")}
                    entry |= {"removed": True}
        fitted.append(entry)
    return campaign, fitted, tuple(left)


def _missing_files(lost, rows, given, looks, left):
    """Say which files the texts lose, why, where, and what a person can do; and
    which of the ``looks`` (the logos and campaign images named) are not there."""
    reasons = {row["key"]: row for row in rows}
    known = {row["key"]: row["name"] for row in given}
    why = {
        setup_file.NO_ROOM: _("It was too large for the file."),
        setup_file.MISSING: _("Last year's site no longer had it."),
    }
    for slug, names in sorted(lost.items()):
        key = f"file.{slug}"
        row = reasons.get(key)
        said = [] if key in known else [_("It isn't in the file.")]
        if row is not None:
            said = [why.get(row["reason"], _("It isn't in the file."))]
        left.add(
            _picture_label(key, row["name"] if row else known.get(key)),
            *said,
            _("These texts lose it: %(names)s.") % {"names": ", ".join(names)},
            _(
                "To keep it, upload it to Hosted files with the placeholder name "
                "“%(slug)s”, then open this page again."
            )
            % {"slug": shown_name(slug)},
        )
    for key in sorted(looks - known.keys()):
        reason = reasons[key]["reason"] if key in reasons else None
        left.add(_picture_label(key), why.get(reason, _("It isn't in the file.")))


# ------------------------------------------------- the schedules and reports


def _schedules(rows, texts, campaign, left):
    """The invitations and reminders that fit the dates of last year's campaign.

    Each by itself: that there is one invitation, before every reminder, and no two
    at one time, is checked when a site saves its schedules.
    """
    slots = {entry["key"]: entry["slot"] for entry in texts}
    for row in rows:
        _need(row["kind"] in ("initial", "reminder"))
        _need(row["text"] is None or slots.get(row["text"]) == row["kind"])
    if rows and campaign["start_date"] is None:
        left.add(_("Scheduled emails"), _("They need the campaign's dates."))
        return []
    settings = _PLAIN | {
        "start_date": campaign["start_date"],
        "end_date": campaign["end_date"],
        "timezone": campaign["timezone"] or _PLAIN["timezone"],
    }
    kept = []
    for row in rows:
        values = {name: row[name] for name in ("kind", "date", "time")} | {
            "campaign_id": _NIL,
            "template_version": _NIL,
            "subject": _PLAIN["name"],
            "weekday": None,
        }
        try:
            schedule_values(values, settings)
        except (ValueError, OverflowError):
            label = f"{shown_name(row['date'])} {shown_name(row['time'])}"
            left.add(_("Scheduled email: %(when)s") % {"when": label}, _REFUSED)
        else:
            kept.append(row)
    return kept


def _reports(rows, left, check):
    """The report emails, with the parts of each that this release still has."""
    kept, names = [], set()
    for row in rows:
        label = _("Report email: %(name)s") % {"name": shown_name(row["name"])}
        if len(kept) == REPORT_LIMIT:
            words = _("A campaign has at most %(most)s.") % {"most": REPORT_LIMIT}
            left.add(label, words)
            continue
        made = _report(row, label, left, check)
        if made is None or name_key(made["name"]) in names:
            left.add(label, _REFUSED)
            continue
        names.add(name_key(made["name"]))
        kept.append(made)
    return kept


_BLANK = {"subject": "", "intro_html": "", "intro_text": ""}


def _report(row, label, left, check):
    """The report with the parts that today's rules accept, or None."""
    # It draws report content, so only a file with reports loads it (report_values).
    from parishkit.stewardship.reports.report_blocks import REGISTRY

    def refused(values):
        """The parts that are refused, as ``report_values`` names them."""
        whole = {
            "campaign_id": _NIL,
            "kind": "report",
            "skip_dates": [],
            "paused_ranges": [],
        }
        recipients = [{"group": group} for group in values["recipients"]]
        return {*refused_parts(whole | values | {"recipients": recipients})}

    if len(row["blocks"]) > BLOCK_LIMIT:
        return None
    groups = [group for group in setup_file.GROUPS if group in row["recipients"]]
    if {*row["recipients"]} - {*groups}:
        # Only groups are ever written. Whatever else is there isn't repeated.
        left.add(label, _("Recipients that aren't groups are left out."))
    if not groups:
        groups = [setup_file.GROUPS[0]]
        check.add(label, _("It goes to the Administrators."))
    blocks = []
    for block in row["blocks"]:
        # Without the introduction, which is judged once.
        if "blocks" in refused(
            row | _BLANK | {"recipients": groups, "blocks": [block]}
        ):
            known = REGISTRY.get(block["block"])
            part = known.label if known else shown_name(block["block"])
            words = _("Its part “%(part)s” is left out: this release can't use it.")
            left.add(label, words % {"part": part})
        else:
            blocks.append(block)
    row = row | {"recipients": groups, "blocks": blocks}
    try:
        html = _sanitized(row["intro_html"], row["intro_text"]).html
        found = refused(row | {"intro_html": html})
    except ValueError:
        found = {"content"}
    if "content" in found:
        left.add(label, _("This release doesn't accept its subject or introduction."))
        row |= _BLANK
        return None if refused(row) else row
    if words := _removed(row["intro_html"], html):
        check.add(label, *words)
    return None if found else row | {"intro_html": html}


# -------------------------------------------------------------- the whole file


def logo(data, size):
    """One logo of a kept file as an upload of it would be stored, or None.

    For a page that shows it: it reads that picture alone.
    """
    try:
        parsed, blobs = _parse(data)
        given = _fit(parsed, FILE, "", set())
        key = given["parish"]["logos"].get(size)
        row = next((row for row in given["pictures"] if row["key"] == key), None)
        if row is None or row["key"] != f"logo.{size}":
            return None
        return _encoded(row, _whole(row, blobs))[1].data
    except (SetupFileRefused, ValueError, RecursionError, MemoryError):
        return None


def mailings(data):
    """The ``Mailings`` of a kept file, or ``SetupFileRefused``.

    For a page that suggests them: it decodes no picture and looks at no text, which
    ``read`` did when the file was uploaded.
    """
    try:
        parsed, _blobs = _parse(data)
        given, left = _fit(parsed, FILE, "", set()), _Notes()
        campaign = _campaign(given["campaign"], _Notes())
        return Mailings(
            campaign["start_date"],
            tuple(_schedules(given["schedules"], given["texts"], campaign, left)),
            # A report's words were looked at with the whole file.
            tuple(_reports(given["reports"], left, _Notes())),
            tuple(left),
        )
    except (RecursionError, MemoryError):
        raise _damaged() from None


def read(data, *, hosted=None, origin=""):
    """The ``Checked`` setup of an uploaded file, or ``SetupFileRefused``.

    No real file nests tags without end or fills the memory, so what does is
    refused too.

    ``hosted`` are the kinds of the files that this site has, by placeholder name:
    a text may link one that the file lacks. ``origin`` is this site's public
    address; last year's site often had the same.
    """
    try:
        return _read(data, hosted or {}, origin)
    except (RecursionError, MemoryError):
        raise _damaged() from None


def _read(data, hosted, origin):
    """``read`` without its net."""
    if len(data) > setup_file.FILE_LIMIT:
        raise SetupFileRefused("too_large")
    parsed, blobs = _parse(data)
    # These two before anything else: a newer file may have another shape.
    if type(parsed) is not dict or parsed.get("format") != setup_file.FORMAT:
        raise SetupFileRefused("other")
    version = parsed.get("format_version")
    _need(type(version) is int and version >= 1)
    if version > setup_file.FORMAT_VERSION:
        raise SetupFileRefused("newer")
    # A second version brings a step here that makes the first into it.
    unknown = set()
    given = _fit(parsed, FILE, "", unknown)
    left, check = _Notes(), _Notes()
    _head(given)
    own = given["campaign"].get("family_pages", {}).get("own", [])
    _text_keys(given["texts"], own)
    parish = _parish(given["parish"], left)
    campaign = _campaign(given["campaign"], left)
    wanted = _wanted(given)
    found = _pictures(given["pictures"], blobs, wanted, left)
    parish["logos"] = _logos(given["parish"]["logos"], found, left)
    _artwork(campaign, found, left)
    own = campaign.get("family_pages", {}).get("own", [])
    names = _email_names(given["texts"])

    def name(entry):
        """A text's name, as the portal gives it."""
        titles = own_pages({"family_pages": {"own": own}})
        return setup_file.text_label(entry, titles, names.get(entry["key"]))

    kinds = hosted | {
        key[5:]: one.kind for key, one in found.items() if key.startswith("file.")
    }
    rows = given["campaign"].get(FAMILY_QUESTIONS, {"questions": []})["questions"]
    asked = {f"question_{row['id']}": row for row in rows}
    texts, lost = _texts(given["texts"], campaign, asked, kinds, name, (left, check))
    looks = {key for key in wanted if not key.startswith("file.")}
    gone = given["left_out"]["pictures"]
    _missing_files(lost, gone, given["pictures"], looks, left)
    _own_with_text(campaign, texts, left)
    _on_pages(campaign, left, _closing_has_words(texts))
    _unused_files(texts, found, left)
    setup = {
        "format_version": version,
        **{key: given[key] for key in ("made_by", "made_on", "campaign_year")},
        "parish": parish,
        "campaign": campaign,
        "texts": texts,
        "schedules": _schedules(given["schedules"], texts, campaign, left),
        "reports": _reports(given["reports"], left, check),
    }
    _others(given, unknown, left)
    pictures = tuple(found.values())
    return Checked(
        setup,
        pictures,
        _taken(setup, pictures, name),
        _to_check(setup, pictures, names, origin, check),
        tuple(left),
        hashlib.sha256(data).hexdigest(),
    )


def _head(given):
    """Hold what the file says about itself to what a site writes."""
    try:
        made_on = date.fromisoformat(given["made_on"]).isoformat()
    except ValueError:
        raise _damaged() from None
    _need(made_on == given["made_on"])
    for key in ("made_by", "campaign_year"):
        try:
            plain_text(given[key], 64)
        except ValueError:
            raise _damaged() from None
        given[key] = shown_name(given[key])
        _need(given[key])
    logos = given["parish"]["logos"]
    _need(all(key == f"logo.{size}" for size, key in logos.items()))
    images = given["campaign"].get("artwork", {}).get("images", {})
    _need(all(key == f"artwork.{place}" for place, key in images.items()))


def _wanted(given):
    """The key of every picture that the file's settings and texts name."""
    images = given["campaign"].get("artwork", {}).get("images", {})
    texts = [
        entry[part]
        for entry in given["texts"]
        for part in ("html", "text")
        if part in entry
    ]
    slugs = {slug for text in texts for slug in FILE_PLACEHOLDER.findall(text)}
    return {
        *given["parish"]["logos"].values(),
        *(key for place, key in images.items() if place in SLOT_LABELS),
        *(f"file.{slug}" for slug in slugs if valid_slug(slug)),
    }


def _artwork(campaign, found, left):
    """Keep the campaign images that are there and the emails that this release has."""
    artwork = campaign.pop("artwork", None)
    if artwork is None:
        return
    places = _known(artwork["images"], SLOT_LABELS, LABELS["artwork"], left)
    hidden = _known(artwork["hide_banner"], BANNER_EMAILS, _("Emails"), left)
    campaign["artwork"] = {
        "images": {
            place: f"artwork.{place}" for place in places if f"artwork.{place}" in found
        },
        "hide_banner": [email for email in BANNER_EMAILS if email in hidden],
    }


def _own_with_text(campaign, texts, left):
    """Leave out each own page whose text isn't there: it would be an empty page."""
    pages = campaign.get("family_pages")
    if pages is None:
        return
    slots = {entry["slot"] for entry in texts}
    own = [row for row in pages.get("own", []) if own_slot(row["id"]) in slots]
    if len(own) == len(pages.get("own", [])):
        return
    named = {line.label for line in left}
    for row in pages["own"]:
        # A refused text was named by its page's title.
        if row not in own and row["title"] not in named:
            left.add(row["title"], _("It has no text."))
    campaign["family_pages"] = _arranged(pages, own, left)


def _unused_files(texts, found, left):
    """Leave out each file that only a refused text used."""
    bodies = [
        entry[part] for entry in texts for part in ("html", "text") if part in entry
    ]
    used = {
        f"file.{slug}" for body in bodies for slug in FILE_PLACEHOLDER.findall(body)
    }
    for key in [key for key in found if key.startswith("file.") and key not in used]:
        left.add(found.pop(key).name, _("No text that is taken over uses it."))


def _others(given, unknown, left):
    """What the old site left out, and the settings that this release can't read."""
    for row in given["left_out"]["report_recipients"]:
        left.add(
            _("Report email: %(name)s") % {"name": shown_name(row["report"])},
            _(
                "The people and addresses that it went to are not in the file: "
                "%(count)s."
            )
            % {"count": row["count"]},
        )
    if unknown:
        names = sorted(unknown)
        if len(names) > UNKNOWN_SHOWN:
            more = _("and %(count)s more") % {"count": len(names) - UNKNOWN_SHOWN}
            names = [*names[:UNKNOWN_SHOWN], more]
        left.add(_("Settings that this release doesn't know"), *names)


# ------------------------------------------------------- what the page says


def _email_names(texts):
    """The name of each invitation and reminder by key, as the portal shows it."""
    return email_names(
        [
            {
                "id": entry["key"],
                "values": {
                    "slot": entry["slot"],
                    "subject": shown_name(entry["subject"]),
                },
            }
            for entry in texts
            if entry["slot"] in ("initial", "reminder") and entry.get("subject")
        ]
    )


def named_lines(found):
    """``(label, words)`` as lines, without the empty ones."""
    return tuple(
        Line(str(label), tuple(str(word) for word in words))
        for label, words in found
        if words
    )


def _taken(setup, pictures, name):
    """What is taken over, by kind, each thing by its name."""
    campaign, texts = setup["campaign"], setup["texts"]

    def named(kind, *states):
        """The names of the texts of ``kind`` in one of these states."""
        return [
            name(entry)
            for entry in texts
            if entry["kind"] == kind
            and (
                "removed"
                if entry["removed"]
                else "default"
                if entry["default"]
                else "written"
            )
            in states
        ]

    asked, off = questions(campaign), boxes_off(campaign)
    files = [one for one in pictures if one.key.startswith("file.")]
    # The logos come along only if the person chooses them, so the look names them.
    looks = [one for one in pictures if one.key.startswith("artwork.")]
    lines = (
        (_("Texts of pages"), named("page", "written")),
        (_("Emails"), named("email", "written")),
        (
            _("Texts in this release's own words"),
            named("page", "default") + named("email", "default"),
        ),
        (_("Pages without a text, as last year"), named("page", "removed")),
        (
            _("The parish's own pages"),
            list(own_pages(campaign).values()),
        ),
        (LABELS[FAMILY_QUESTIONS], [shown_name(row["words"]) for row in asked]),
        (
            LABELS[FAMILY_BOXES],
            [page_boxes.NAMES[one] for one in SWITCHES if one in off],
        ),
        (LABELS["share_options"], [row["label"] for row in campaign["share_options"]]),
        (_("Report emails"), [shown_name(row["name"]) for row in setup["reports"]]),
        (_("Campaign images"), [_picture_label(one.key) for one in looks]),
        (_("Pictures and documents in texts"), [one.name for one in files]),
        (LABELS[MINISTRY_LEADER_ROLES], campaign.get(MINISTRY_LEADER_ROLES, [])),
        (
            LABELS[MINISTRY_INACTIVE_ROLES],
            [role_words([role]) for role in campaign.get(MINISTRY_INACTIVE_ROLES, [])],
        ),
    )
    return named_lines(lines)


def _to_check(setup, pictures, names, origin, check):
    """What a person should look at: words that hold an address, a telephone number,
    a date, a year or a link to the old site, each with what was found, and settings
    that belong to last year."""
    campaign = setup["campaign"]
    sources = setup_file.Sources(
        names=names, origin=origin, link_words=_("a link to last year's site")
    )
    texts = [(entry["key"], entry) for entry in setup["texts"]]
    found = setup_file.notices(setup, texts, pictures, own_pages(campaign), sources)
    lines = [
        *check,
        *(
            Line(label, (_("It holds: %(what)s.") % {"what": ", ".join(words)},))
            for label, words in found
        ),
    ]
    if group := campaign.get(REMINDER_WORKGROUP):
        words = _("%(name)s: last year's Families may still be in it.")
        lines.append(Line(REMINDER_WORKGROUP_NAME, (words % {"name": group},)))
    return tuple(lines)
