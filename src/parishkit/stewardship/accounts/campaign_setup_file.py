"""Next year's starting file: the writer of the campaign setup file (#527).

One JSON document with everything that sets up a campaign and its look, from
which next year's new site can start. Its format is fixed by
docs/specs/stewardship/campaign-setup-file/spec.md, which the reader follows
too: a change here needs one there, and maybe a new ``FORMAT_VERSION``.

Only what the tables below name goes in. Nothing here copies "all but" some
keys, because a new setting could then put an address or an ID into a file
that leaves the site; ``test_campaign_setup_file.py`` fails for a key that no
table names.

``gather`` reads what the configuration document doesn't hold (names from
ParishSoft, the pictures' receipts), ``plan`` makes the setup from both
without a database, and ``write`` adds the pictures' bytes. The page uses the
first two alone, to say whether the setup has changed since the last download
and what is not in the file.
"""

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from html import unescape

from django.db import connection
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.configuration import (
    ARTWORK_SLOTS,
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
    REMINDER_WORKGROUP,
    SHORT_LABEL,
)
from parishkit.stewardship.campaigns.family_pages import BOXES as FAMILY_BOXES
from parishkit.stewardship.campaigns.family_pages import KEY as FAMILY_PAGES
from parishkit.stewardship.campaigns.family_pages import QUESTIONS as FAMILY_QUESTIONS
from parishkit.stewardship.campaigns.family_pages import own_pages
from parishkit.stewardship.campaigns.family_questions import CHOICE
from parishkit.stewardship.web.content import (
    FILE_PLACEHOLDER,
    PLACEHOLDER,
    file_references,
)
from parishkit.stewardship.web.presentation import campaign_year

from .branding_slots import SLOTS as LOGOS
from .content_forms import (
    EMAIL_LABELS,
    LEGACY_PAGE_REFERENCES,
    PAGE_LABELS,
    matches_default,
    page_slots,
)
from .hosted_file_content import FILE_LINK
from .hosted_file_models import IMAGE_KINDS
from .receipt_note import RETIRED, fold, legacy_note

FORMAT = "stewardship-campaign-setup"
FORMAT_VERSION = 1
MIB = 1024 * 1024
# All pictures and documents together, and the whole file. The logos, the
# campaign images and the texts always fit: the first two are stored within
# 1,024 pixels, and a configuration holds at most 2 MB.
PICTURE_LIMIT = 20 * MIB
FILE_LIMIT = 28 * MIB
# What the pictures' own keys, quotes and line ends may take of the file.
SLACK = 64 * 1024
# Why something is not in the file.
NO_ROOM, MISSING = "no_room", "missing"
# The Family pages' texts and the emails in the file's order. The retired ones
# are not in it: the closing note goes into the confirmation email, and nothing
# sends the others.
PAGES = tuple(slot for slot in PAGE_LABELS if ("page", slot) != RETIRED)
EMAILS = ("confirmation", "initial", "reminder")
RETIRED_TEXTS = frozenset(
    {"submission_confirmation", "critical_alert", "daily_digest", "weekly_digest"}
)
_BUILT_IN = frozenset({*PAGES, *EMAILS})
# The groups that a report email may go to and that every site has.
GROUPS = ("administrators", "staff")
# The configuration's sections that are read, and those that are not: people,
# connections, records that nothing here uses, and the rule that some reminders
# came from. A new section fails the writer's test until somebody decides.
SECTIONS = frozenset({"parish", "campaigns", "content", "schedules"})
SECTIONS_OUT = frozenset(
    {
        "integrations",
        "login_rules",
        "schedule_series",
        "share_options",
        "ministries",
        "funds",
    }
)
# PostgreSQL advisory lock: one file is made at a time, whichever process.
SETUP_FILE_LOCK = (736251, 1)


@dataclass(frozen=True)
class Sources:
    """What ``plan`` needs beside the configuration document.

    ``ministries`` and ``funds`` are names by number, None for one that
    ParishSoft no longer names. ``assets`` are the ready logos and campaign
    images by ID, those whose file is there, ``files`` every hosted file and
    ``stored`` the IDs of those whose file is there. ``emails`` are email IDs in
    the order they were written, with the ``names`` that the portal gives them.
    ``origin`` is the site's public address, and ``link_words`` what a link to
    it is called: the reader looks at the texts of another site.
    """

    ministries: dict = field(default_factory=dict)
    funds: dict = field(default_factory=dict)
    assets: dict = field(default_factory=dict)
    files: tuple = ()
    stored: frozenset = frozenset()
    emails: tuple = ()
    names: dict = field(default_factory=dict)
    origin: str = ""
    link_words: str = _lazy("a link to this site")


@dataclass(frozen=True)
class Picture:
    """One picture or document. ``row`` is its receipt, or None when the
    configuration names one that the site doesn't have."""

    key: str
    row: object = None
    name: str | None = None
    kind: str | None = None

    @property
    def size(self):
        """Its bytes, 0 when it is not there."""
        return self.row.size if self.row is not None else 0

    @property
    def facts(self):
        """What the file says about it beside its bytes."""
        return {
            "key": self.key,
            "name": self.name,
            "kind": self.kind,
            "width": self.row.width,
            "height": self.row.height,
            "size": self.size,
            "sha256": self.row.sha256,
        }


@dataclass(frozen=True)
class Setup:
    """A campaign's setup, ready to be written.

    ``content`` is the file without its pictures. ``dropped`` are ``(picture,
    reason)``. ``fingerprint`` is the digest of the setup itself, whatever fits
    and whichever release and day write it, so two files with the same one
    start a new site alike. ``notices`` name each text and name that a person
    should check for next year, with what it holds. ``unused`` is how many
    hosted files no text uses; the file says nothing about them.
    """

    content: dict
    pictures: tuple
    dropped: tuple
    fingerprint: str
    notices: tuple
    unused: int = 0

    @property
    def missing(self):
        """How many pictures and documents the site doesn't have."""
        return sum(reason == MISSING for _picture, reason in self.dropped)

    @property
    def file_name(self):
        """The download's name, with the campaign's year and no parish name."""
        year = re.sub(r"[^0-9A-Za-z]+", "-", self.content["campaign_year"]).strip("-")
        return "-".join(filter(None, (FORMAT, year))) + ".json"


# ---------------------------------------------------------------- what goes in


def _same(value, sources):
    """A plain value, or a list of them, as it is stored."""
    return value


def _named(numbers, names):
    """ParishSoft numbers with the names that a new site compares."""
    return [{"number": number, "name": names.get(number)} for number in numbers]


def _ministries(value, sources):
    """The chosen Ministries."""
    return _named(value, sources.ministries)


def _financial(value, sources):
    """The commitment periods and the chosen funds, or None."""
    if value is None:
        return None
    return {
        "start": value["start"],
        "end": value["end"],
        "comparison_start": value["comparison_start"],
        "comparison_end": value["comparison_end"],
        "funds": _named(value["fund_duids"], sources.funds),
        "comparison_funds": _named(value["comparison_fund_duids"], sources.funds),
    }


def _share_options(value, sources):
    """The share options in order, without their IDs: a new site gives its own."""
    return [
        {
            "label": option["label"],
            "short_label": option.get(SHORT_LABEL),
            "free_text": option["free_text"],
        }
        for option in value
    ]


def _family_pages(value, sources):
    """The form's order and own pages. Their numbers stay: the texts use them."""
    pages = {"order": list(value["order"])}
    if "last_id" in value:
        pages["own"] = [
            {"id": row["id"], "title": row["title"]} for row in value["own"]
        ]
        pages["last_id"] = value["last_id"]
    return pages


def _family_boxes(value, sources):
    """The "cannot" boxes that are off, and the page of "cannot attend Mass"."""
    return {"off": list(value["off"]), "attend_page": value["attend_page"]}


def _family_questions(value, sources):
    """The parish's own questions in order. Their numbers stay: the texts use them."""
    questions = []
    for row in value["questions"]:
        names = ["id", "page", "kind", "words", "mandatory"]
        question = {name: row[name] for name in names}
        if row["kind"] == CHOICE:
            question["choices"] = [
                {"id": choice["id"], "words": choice["words"]}
                for choice in row["choices"]
            ]
            question["last_choice_id"] = row["last_choice_id"]
        questions.append(question)
    return {"questions": questions, "last_id": value["last_id"]}


def _artwork(value, sources):
    """Which picture each place has, by the picture's key in the file."""
    images = value.get("images", {})
    return {
        "images": {slot: f"artwork.{slot}" for slot in ARTWORK_SLOTS if slot in images},
        "hide_banner": list(value.get("hide_banner", [])),
    }


def _families(value, sources):
    """Which Families take part: the rule, its groups by number and name."""
    if "family_groups" not in value:
        return {"rule": value["rule"]}
    return {
        "rule": value["rule"],
        "registered": value["registered"],
        "family_groups": [
            {"number": group["id"], "name": group["name"]}
            for group in value["family_groups"]
        ],
        "member_statuses": list(value["member_statuses"]),
    }


# Each campaign setting that goes in: its name in the file and its writer, in
# the file's order. One that the campaign doesn't have is not in the file. A new
# setting goes here or into CAMPAIGN_OUT, and into the format's specification.
CAMPAIGN = {
    "name": ("name", _same),
    "year_label": ("year_label", _same),
    "timezone": ("timezone", _same),
    "start_date": ("start_date", _same),
    "end_date": ("end_date", _same),
    "modules": ("modules", _same),
    "additional_information": ("additional_information", _same),
    "campaign_families": ("families", _families),
    "ministry_duids": ("ministries", _ministries),
    MINISTRY_LEADER_ROLES: (MINISTRY_LEADER_ROLES, _same),
    MINISTRY_INACTIVE_ROLES: (MINISTRY_INACTIVE_ROLES, _same),
    REMINDER_WORKGROUP: (REMINDER_WORKGROUP, _same),
    "financial": ("financial", _financial),
    "share_options": ("share_options", _share_options),
    FAMILY_PAGES: (FAMILY_PAGES, _family_pages),
    FAMILY_BOXES: (FAMILY_BOXES, _family_boxes),
    FAMILY_QUESTIONS: (FAMILY_QUESTIONS, _family_questions),
    "artwork": ("artwork", _artwork),
}
# The texts' own IDs, which mean nothing on another site, and two retired ones.
CAMPAIGN_OUT = frozenset({"content_versions", "talent_options"})
FINANCIAL_OUT = frozenset({"overlap_confirmed"})
# The parish's look. Setup asks a new site for everything else.
PARISH = ("palette", "date_format", "branding")
PARISH_OUT = frozenset({"name", "website", "timezone", "phone", "online_giving_url"})
# What a report email keeps, and what belongs to this site or this year.
REPORT = (
    "name",
    "subject",
    "intro_html",
    "intro_text",
    "recipients",
    "schedule",
    "as_of",
    "slot_basis",
    "content_required",
    "blocks",
)
REPORT_OUT = frozenset({"campaign_id", "kind", "skip_dates", "paused_ranges"})
REPORT_SCHEDULE = ("type", "frequency", "weekdays", "from", "until", "date", "time")


def _report(values):
    """One report email. Its people and addresses stay here; with no group left
    it goes to the Administrators."""
    groups = [
        entry["group"] for entry in values["recipients"] if entry.get("group") in GROUPS
    ]
    written = {name: values[name] for name in REPORT}
    written["recipients"] = groups or [GROUPS[0]]
    written["schedule"] = {
        name: values["schedule"][name]
        for name in REPORT_SCHEDULE
        if name in values["schedule"]
    }
    written["blocks"] = [
        {name: block[name] for name in ("block", "version", "options")}
        for block in values["blocks"]
    ]
    return written


def _texts(document, campaign, sources):
    """The texts in the file's order as ``[(record ID, entry)]``.

    A text that is still a default is only marked so, because the new site's own
    release has the better words. A page that this campaign could show, but whose
    text was taken away, is marked ``removed``: a new site would otherwise bring
    its default back (the Closing page is skipped this way). A page of a module
    that is off, and has no text, has no entry.
    """
    records = [
        row
        for row in document["sections"].get("content", [])
        if row["values"]["campaign_id"] == campaign["id"]
        and _shown(row, campaign["values"])
    ]
    note = legacy_note(records, campaign["id"])
    found = {}
    for row in records:
        values = row["values"]
        found.setdefault((values["kind"], values["slot"]), []).append(row)
    if note is not None:
        email = next(iter(found.get(("email", "confirmation"), [])), None)
        folded = fold(
            email and email["values"], note["values"], campaign_id=campaign["id"]
        )
        found["email", "confirmation"] = [
            {"id": (email or note)["id"], "values": folded}
        ]
    places = {identifier: place for place, identifier in enumerate(sources.emails)}
    links = {row.token: row.slug for row in sources.files}
    written = []
    pages = (*PAGES, *own_pages(campaign["values"]))
    expected = page_slots(campaign["values"])
    for kind, slots in (("page", pages), ("email", EMAILS)):
        for slot in slots:
            rows = sorted(
                found.get((kind, slot), []),
                key=lambda row: (places.get(row["id"], len(places)), row["id"]),
            )
            if kind == "page" and not rows and slot in expected:
                gone = {"key": f"page.{slot}", "kind": kind, "slot": slot}
                written.append((None, gone | {"removed": True}))
            for number, row in enumerate(rows, 1):
                many = kind == "email" and slot != "confirmation"
                key = f"{kind}.{slot}.{number}" if many else f"{kind}.{slot}"
                written.append((row["id"], _text(key, row["values"], links)))
    return written


def _shown(row, campaign):
    """Whether Families see this text: some pages show only the one that the
    campaign names (``responses.page_content``)."""
    values = row["values"]
    if values["kind"] != "page" or values["slot"] not in LEGACY_PAGE_REFERENCES:
        return True
    return row["id"] in campaign["content_versions"].values()


def _text(key, values, links):
    """One text's entry; its raw links to hosted files become placeholders."""
    # A parish's own page has no default to go back to.
    default = values["slot"] in _BUILT_IN and matches_default(values)
    entry = {
        "key": key,
        "kind": values["kind"],
        "slot": values["slot"],
        "removed": False,
        "default": default,
    }
    if not default:
        entry |= {
            "subject": values["subject"],
            "html": _portable(values["html"], links),
            "text": _portable(values["text"], links),
        }
    return entry


# A hosted file's address with this site's in front, if it was written so.
_RAW_LINK = re.compile(r"(?:https?://[^\s\"'<>/]+)?" + FILE_LINK.pattern)


def _portable(value, links):
    """``value`` with each raw link to one of the site's files as that file's
    placeholder, since the address ends with the site."""
    return _RAW_LINK.sub(
        lambda match: (
            "{{ file." + links[match[1]] + " }}" if match[1] in links else match[0]
        ),
        value,
    )


def _look(parish, artwork, sources):
    """The logos and campaign images, as pictures."""
    logos = [(f"logo.{size}", parish["branding"][size]) for size in LOGOS]
    images = artwork.get("images", {})
    places = [
        (f"artwork.{slot}", images[slot]) for slot in ARTWORK_SLOTS if slot in images
    ]
    return [
        Picture(key, sources.assets.get(reference), kind="png")
        for key, reference in (*logos, *places)
    ]


def _fit(pictures, room):
    """``(kept, dropped)`` so that the kept ones take at most ``room`` bytes.

    Documents go first, the largest before the others, then the pictures in
    texts. The logos and campaign images stay.
    """
    kept, total = list(pictures), sum(picture.size for picture in pictures)
    spare = sorted(
        (picture for picture in pictures if picture.key.startswith("file.")),
        key=lambda one: (one.kind in IMAGE_KINDS, -one.size, one.key),
    )
    dropped = []
    for picture in spare:
        if total <= room:
            break
        kept.remove(picture)
        dropped.append((picture, NO_ROOM))
        total -= picture.size
    return kept, dropped


def plan(document, campaign_id, sources):
    """The ``Setup`` of the applied configuration ``document``. No query."""
    sections = document["sections"]
    parish = sections["parish"][0]["values"]
    campaign = next(
        row for row in sections["campaigns"] if row["id"] == str(campaign_id)
    )
    values = campaign["values"]
    texts = _texts(document, campaign, sources)
    keys = {identifier: entry["key"] for identifier, entry in texts}
    owned = [
        row["values"]
        for row in sections.get("schedules", [])
        if row["values"]["campaign_id"] == campaign["id"]
    ]
    reports = sorted(
        (row for row in owned if row["kind"] == "report"),
        key=lambda row: (row["name"].casefold(), row["name"]),
    )
    content = {
        "campaign_year": campaign_year(values),
        "parish": {
            "palette": parish.get("palette"),
            "date_format": parish.get("date_format"),
            "logos": {size: f"logo.{size}" for size in LOGOS},
        },
        "campaign": {
            name: writer(values[key], sources)
            for key, (name, writer) in CAMPAIGN.items()
            if key in values
        },
        "texts": [entry for _identifier, entry in texts],
        "schedules": sorted(
            (
                {
                    "kind": row["kind"],
                    "date": row["date"],
                    "time": row["time"],
                    "text": keys.get(row["template_version"]),
                }
                for row in owned
                if row["kind"] in ("initial", "reminder")
            ),
            key=lambda row: (row["date"], row["time"]),
        ),
        "reports": [_report(row) for row in reports],
    }
    used = set()
    for entry in content["texts"]:
        if "html" in entry:
            used |= file_references(entry["html"]) | file_references(entry["text"])
    rows = {row.slug: row for row in sources.files}
    pictures = _look(parish, values.get("artwork", {}), sources)
    for slug in sorted(used):
        row = rows.get(slug)
        there = row is not None and row.pk in sources.stored
        pictures.append(
            Picture(
                f"file.{slug}",
                row if there else None,
                name=row and row.original_name,
                kind=row and row.kind,
            )
        )
    fingerprint = _digest(content, pictures)
    content["left_out"] = {
        "report_recipients": [
            {"report": row["name"], "count": count}
            for row in reports
            if (count := sum("group" not in entry for entry in row["recipients"]))
        ],
    }
    there = [picture for picture in pictures if picture.row is not None]
    # Base64 makes four characters of three bytes.
    text = len(_dump(content | {"pictures": [one.facts for one in there]}))
    room = min(PICTURE_LIMIT, max(0, FILE_LIMIT - SLACK - text) * 3 // 4)
    kept, dropped = _fit(there, room)
    gone = [(one, MISSING) for one in pictures if one.row is None]
    return Setup(
        content,
        tuple(kept),
        tuple(gone + dropped),
        fingerprint,
        notices(content, texts, pictures, own_pages(values), sources),
        len(rows.keys() - used),
    )


def _digest(content, pictures):
    """The digest of a setup: its content and its pictures' own digests."""
    known = [
        [one.key, one.name, one.row.sha256 if one.row is not None else None]
        for one in pictures
    ]
    canonical = json.dumps(
        [FORMAT_VERSION, content, known],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


# ---------------------------------------------------------------- the file


def _dump(value):
    """The file's one form of JSON: UTF-8, indented, keys in the writer's order."""
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode()


def write(setup, read, *, release, made_on):
    """``(file, setup)``: the bytes, and the setup as it was written.

    ``read(picture)`` gives a picture's bytes, or None for one that can't be
    read, which is then left out by name. One picture at a time is held as bytes
    beside its Base64, and the document is made around them, never as one string:
    Python would keep that at four bytes a character for a single emoji.
    """
    encoded, kept, lost = [], [], []
    for picture in setup.pictures:
        data = read(picture)
        if data is None:
            lost.append((picture, MISSING))
            continue
        kept.append(picture)
        encoded.append(base64.b64encode(data))
    setup = replace(setup, pictures=tuple(kept), dropped=(*setup.dropped, *lost))
    written = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "made_by": release,
        "made_on": made_on.isoformat(),
        **{key: value for key, value in setup.content.items() if key != "left_out"},
        "pictures": [picture.facts | {"data": ""} for picture in setup.pictures],
        "left_out": {
            "pictures": [
                {
                    "key": picture.key,
                    "name": picture.name,
                    "size": picture.size or None,
                    "reason": reason,
                }
                for picture, reason in setup.dropped
            ]
        }
        | setup.content["left_out"],
    }
    # No text can hold this: inside a string, JSON writes a quote as \\".
    empty = b'"data": ""'
    first, *rest = _dump(written).split(empty)
    pieces = [first]
    for data, piece in zip(encoded, rest, strict=True):
        pieces += (empty[:-1], data, b'"', piece)
    return b"".join(pieces), setup


# ------------------------------------------------- what a person should read

_ADDRESS = re.compile(r"[^\s@<>\"'(),:;]{1,64}@[^\s@<>\"'(),:;]{1,255}\.[^\W\d_]{2,}")
_DASH = r"[ .\-\u00a0\u2010-\u2013]"
# With a country code, a North American number, or one without its area code.
_PHONE = re.compile(
    r"(?<![\w-])(?:"
    r"\+\d[\d ().\-]{7,}\d|"
    rf"(?:1{_DASH})?(?:\(\d{{3}}\){_DASH}?|\d{{3}}{_DASH}?)\d{{3}}{_DASH}?\d{{4}}|"
    r"\d{3}[.\-\u2010-\u2013]\d{4}"
    r")(?![\w-])"
)
_CALL = re.compile(r"\btel:\s*[+(%]?\d(?:[\d().\s-]*\d)?", re.I)
_YEAR = re.compile(r"(?<![\w$,.])(?:19|20)\d{2}(?!\d|,\d)")
# A date in English (#4465): a month's name, long or short, with a day before or after
# it, or numbers that are clearly one: 2/8/26, and 2/8 only after a weekday, since alone
# it is as often a fraction or "24/7". "may", "mar" and "march" are words too, so
# those months need a capital letter.
_MONTH = (
    r"(?:(?i:january|february|april|june|july|august|september|october|november"
    r"|december|(?:jan|feb|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?)"
    r"|March|MARCH|May|MAY|(?:Mar|MAR)\b\.?)"
)
_DAY = r"(?:3[01]|[12]\d|0?[1-9])"
_NTH = r"(?:\s?(?i:st|nd|rd|th)\b)?"
_IN_YEAR = r"(?:(?:,?\s+|[,-])(?:19|20)\d{2}(?!\d))?"
_DATE = re.compile(
    # Not a time, an amount or a share: "May 7:30", "June 1,200", "April 5%".
    rf"(?<!\w){_MONTH}(?:\s+(?:the\s+)?|-|(?<=\.)){_DAY}{_NTH}"
    r"(?!\d|%|[.:]\d|,\d{3}(?!\d))"
    rf"{_IN_YEAR}"
    rf"|(?<![\w$.,:/]){_DAY}{_NTH}(?:\s+(?:of\s+)?|-){_MONTH}(?!\w){_IN_YEAR}"
    r"|(?<!\w)(?i:mon|tue|tues|wed|wednes|thu|thur|thurs|fri|sat|satur|sun)(?i:day)?"
    rf"\.?,?\s+{_DAY}/{_DAY}(?![\d/])"
    rf"|(?<![\w$.,:/]){_DAY}/{_DAY}/(?:(?:19|20)\d{{2}}|\d{{2}})(?![\d/])"
)
_HREF = re.compile(r'\shref="([^"]*)"')
# How much of what was found is shown: this many of a kind, each cut to this length.
FOUND_SHOWN, FOUND_LENGTH = 3, 60


def _found(kind, words):
    """``kind`` with the ``words`` that showed it, each once: "a year (“2026”)".

    They are what a person typed, so a page escapes them. None without any.
    """
    seen = {}
    for word in words:
        word = "".join(one for one in " ".join(word.split()) if one.isprintable())
        seen.setdefault(word.casefold(), word)
    if not seen:
        return None
    first = ", ".join(
        "“%s”" % (word if len(word) <= FOUND_LENGTH else word[: FOUND_LENGTH - 1] + "…")
        for word in list(seen.values())[:FOUND_SHOWN]
    )
    if (more := len(seen) - FOUND_SHOWN) > 0:
        first = _("%(words)s and %(more)s more") % {"words": first, "more": more}
    return _("%(kind)s (%(words)s)") % {"kind": kind, "words": first}


def holds(sources, *values):
    """What the texts ``values`` hold of this parish or this year, in words.

    Read in the words that a person sees and in link targets, never in a
    placeholder, whose value is each site's own. A hint for a reader, not proof
    that a text holds nothing else: a weekday alone, 2/8 alone or a month in another
    language isn't found.
    """
    seen = []
    for value in values:
        value = PLACEHOLDER.sub(" ", FILE_PLACEHOLDER.sub(" ", value or ""))
        links = " ".join(_HREF.findall(value))
        seen.append(unescape(re.sub(r"<[^<>]*>", " ", value) + " " + links))
    text = " ".join(seen)

    def every(pattern, within=text):
        """All that ``pattern`` finds, as it is written."""
        return [one[0] for one in pattern.finditer(within)]

    host = re.escape(re.sub(r"^https?://", "", sources.origin))
    link = FILE_LINK.pattern + (rf"|(?:https?://)?{host}[^\s<>\"'()]*" if host else "")
    # What one kind took is no other: a date's own year isn't said again.
    numbers = _PHONE.sub(" ", text)
    found = (
        _found(_("an email address"), every(_ADDRESS)),
        _found(_("a telephone number"), every(_PHONE) + every(_CALL, numbers)),
        _found(_("a date"), every(_DATE, numbers)),
        _found(_("a year"), every(_YEAR, _DATE.sub(" ", numbers))),
        _found(
            sources.link_words,
            [one.rstrip(".,;:!?") for one in every(re.compile(link, re.I))],
        ),
    )
    return tuple(words for words in found if words)


def text_label(entry, own, name=None):
    """A text's name for a person: its page's, or its email's with ``name``, which
    tells an invitation or reminder from the others. ``own`` are the titles of the
    parish's own pages."""
    short = {"closing": _("Closing page"), "thank_you": _("Thank you")}
    labels = PAGE_LABELS | short | own if entry["kind"] == "page" else EMAIL_LABELS
    label = labels[entry["slot"]]
    if name is None:
        return str(label)
    return _("%(kind)s: %(name)s") % {"kind": label, "name": name}


def notices(content, texts, pictures, own, sources):
    """``(name, what it holds)`` for everything that a person typed into the site
    and that holds anything of the sort: texts, titles and names."""
    named = []
    for identifier, entry in texts:
        if "html" not in entry:
            continue
        label = text_label(entry, own, sources.names.get(identifier))
        # An own page's title is its label, so it is looked at with its text.
        title = own.get(entry["slot"])
        named.append((label, (title, entry["subject"], entry["html"], entry["text"])))
    campaign = content["campaign"]
    options = campaign["share_options"]
    questions = campaign.get(FAMILY_QUESTIONS, {"questions": []})["questions"]
    named += [
        (_("Campaign name"), [campaign["name"]]),
        (
            _("Share options"),
            [option[key] for option in options for key in ("label", "short_label")],
        ),
        (
            _("Your own questions"),
            [
                row["words"]
                for question in questions
                for row in (question, *question.get("choices", ()))
            ],
        ),
        (
            _("Ministry roles"),
            [
                *campaign.get(MINISTRY_LEADER_ROLES, ()),
                *campaign.get(MINISTRY_INACTIVE_ROLES, ()),
            ],
        ),
        (_("No-reminders WorkGroup"), [campaign.get(REMINDER_WORKGROUP)]),
    ]
    for report in content["reports"]:
        label = _("Report email: %(name)s") % {"name": report["name"]}
        fields = ("name", "subject", "intro_html", "intro_text")
        named.append((label, [report[field] for field in fields]))
    for picture in pictures:
        if picture.name:
            label = _("Hosted file: %(name)s") % {"name": picture.name}
            named.append((label, [picture.name]))
    found = ((str(label), holds(sources, *values)) for label, values in named)
    return tuple((label, words) for label, words in found if words)


# ---------------------------------------------------------------- the reads


def _names(model, display, document, numbers):
    """ParishSoft names by number: today's, or the last one of what is gone."""
    from parishkit.stewardship.source.ministry_catalog import (
        configured_organization,
        last_names,
    )
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    organization = configured_organization(document)
    current = SourceCurrent.objects.first()
    found = {}
    if current is not None and str(current.organization_id) == organization:
        rows = model.objects.filter(
            snapshot_id=current.snapshot_id,
            source_key__in=[str(number) for number in numbers],
        ).values_list("source_key", "payload__canonical")
        found = {int(key): json.loads(text).get("name") for key, text in rows}
    found |= last_names(
        model, organization, [number for number in numbers if number not in found]
    )
    return {number: display(number, name) for number, name in found.items()}


def gather(version, campaign_id):
    """The ``Sources`` of the applied configuration ``version``.

    Inside the caller's snapshot. It reads no picture; it only looks whether each
    one is there with its size, as the page does this at every view. Bytes that
    changed show at the download, whose event counts them.
    """
    from parishkit.stewardship.source.catalog_names import (
        clean_ministry_name,
        fund_display_name,
    )
    from parishkit.stewardship.source.version_models import (
        SnapshotFund,
        SnapshotMinistry,
    )

    from .branding_files import has_variant
    from .branding_models import BrandingAsset
    from .branding_staging import file_receipt
    from .email_order import creation_order, schedulable
    from .hosted_file_content import stored_files
    from .hosted_file_models import HostedFile
    from .hosted_files import media_root, public_origin
    from .schedule_forms import email_names

    document = version.canonical_document
    sections = document["sections"]
    values = next(
        row["values"] for row in sections["campaigns"] if row["id"] == str(campaign_id)
    )
    financial = values["financial"] or {}
    funds = {
        *financial.get("fund_duids", ()),
        *financial.get("comparison_fund_duids", ()),
    }
    references = [
        *sections["parish"][0]["values"]["branding"].values(),
        *values.get("artwork", {}).get("images", {}).values(),
    ]
    assets = BrandingAsset.objects.filter(pk__in=references, bundle__state="ready")
    root = media_root()
    files = tuple(HostedFile.objects.order_by("slug"))
    emails = schedulable(
        creation_order(
            version,
            campaign_id,
            [
                row
                for row in sections.get("content", [])
                if row["values"]["campaign_id"] == str(campaign_id)
            ],
        )
    )
    return Sources(
        ministries=_names(
            SnapshotMinistry,
            lambda number, name: clean_ministry_name(number, name)[0],
            document,
            values["ministry_duids"],
        ),
        funds=_names(SnapshotFund, fund_display_name, document, sorted(funds)),
        assets={
            str(asset.pk): asset
            for asset in assets
            if has_variant(root, asset.bundle_id, file_receipt(asset))
        },
        files=files,
        stored=frozenset(row.pk for row in stored_files(files)),
        emails=tuple(row["id"] for row in emails),
        names=email_names(emails),
        origin=public_origin(),
    )


def current_setup(configuration, campaign):
    """The ``Setup`` of the current campaign as it is applied now."""
    version = configuration.active_configuration
    return plan(version.canonical_document, campaign.pk, gather(version, campaign.pk))


def alone():
    """Whether no other file is being made now; if so, none starts until the
    caller's transaction ends. A file takes some 60 MB while it is made, in the
    process that serves Families."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s,%s)", SETUP_FILE_LOCK)
        return cursor.fetchone()[0]


def read_picture(picture):
    """A picture's bytes when they still match its receipt, else None."""
    from .branding_files import read_variant
    from .branding_staging import file_receipt
    from .hosted_file_models import HostedFile
    from .hosted_file_storage import open_file
    from .hosted_files import media_root

    root = media_root()
    row = picture.row
    if not isinstance(row, HostedFile):
        try:
            return read_variant(root, row.bundle_id, file_receipt(row))
        except (ConfigError, ValueError):
            return None
    stream = open_file(root, row.pk, row.size)
    if stream is None:
        return None
    with stream:
        data = stream.read(row.size + 1)
    return data if hashlib.sha256(data).hexdigest() == row.sha256 else None
