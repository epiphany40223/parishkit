"""Next year's starting file (#527): what is in it, what never is, and its form.

Pure tests of the writer on one full made-up setup
(``campaign_setup_example``). The page, the download and its event are proved
on real data in database/test_finish_campaign_postgresql.py.
"""

import base64
import hashlib
import json
import tracemalloc
from copy import deepcopy
from datetime import date

import pytest

from parishkit.stewardship.accounts import (
    authority,
    configuration_schema,
    content_schema,
)
from parishkit.stewardship.accounts import campaign_setup_file as setup_file
from parishkit.stewardship.accounts.content_defaults import EMAILS, RETIRED_EMAILS
from parishkit.stewardship.accounts.content_forms import default_values
from parishkit.stewardship.campaigns import (
    campaign_families,
    configuration,
    family_pages,
    family_questions,
    report_values,
)
from parishkit.stewardship.reports.report_blocks import REGISTRY
from parishkit.stewardship.web.content import (
    LOGO_SIZES,
    MAX_TEXT_BYTES,
    prepare_content,
)

from . import campaign_setup_example as example
from .campaign_setup_example import CAMPAIGN, MADE, PRIVATE, document, planned


def written(setup=None, read=example.read, **made):
    """The file as bytes and as read back."""
    body, _setup = setup_file.write(setup or planned(), read, **MADE | made)
    return body, json.loads(body)


def values(changed, section="campaigns"):
    """The values of the first record of ``section``."""
    return changed["sections"][section][0]["values"]


def content(changed, number):
    """The values of the example's text ``number``."""
    return next(
        row["values"]
        for row in changed["sections"]["content"]
        if row["id"] == example.identifier(number)
    )


def test_the_example_is_a_valid_setup():
    """Its settings are ones that a site can have, so the tests mean something."""
    sections = document()["sections"]
    configuration.campaign_values(sections["campaigns"][0]["values"])
    for row in sections["schedules"]:
        if row["values"]["kind"] == "report":
            report_values.report_values(row["values"])


def test_every_known_key_is_decided():
    """A new campaign, parish, schedule or report key fails here until the file
    takes it or names it as left out (and the format's spec says which)."""
    known = configuration.CAMPAIGN_KEYS | configuration.optional_campaign_keys()
    assert set(setup_file.CAMPAIGN) | setup_file.CAMPAIGN_OUT == known
    assert not set(setup_file.CAMPAIGN) & setup_file.CAMPAIGN_OUT
    parish = (
        configuration_schema.PARISH_KEYS | configuration_schema.OPTIONAL_PARISH_KEYS
    )
    assert set(setup_file.PARISH) | setup_file.PARISH_OUT == parish
    assert not set(setup_file.PARISH) & setup_file.PARISH_OUT
    assert set(setup_file.REPORT) | setup_file.REPORT_OUT == report_values.KEYS
    assert not set(setup_file.REPORT) & setup_file.REPORT_OUT
    assert setup_file.GROUPS == report_values.GROUPS
    financial = values(document())["financial"]
    kept = set(setup_file._financial(financial, example.sources()))
    renamed = {"funds": "fund_duids", "comparison_funds": "comparison_fund_duids"}
    assert {renamed.get(key, key) for key in kept} | setup_file.FINANCIAL_OUT == (
        configuration.FINANCIAL_KEYS
    )
    # A Family mailing keeps its kind, date, time and text; ``weekday`` is a
    # digest's, and the email's own subject is the text's.
    assert {
        "campaign_id",
        "kind",
        "date",
        "time",
        "weekday",
        "subject",
        "template_version",
    } == configuration.SCHEDULE_KEYS


class Read(dict):
    """A value of the configuration that notes each key read of it, by path."""

    def __init__(self, value, noted, path=""):
        """Wrap ``value`` and everything in it, noting reads in ``noted``."""
        super().__init__(
            {
                key: self.wrap(item, noted, f"{path}.{key}")
                for key, item in value.items()
            }
        )
        self.noted, self.path = noted, path
        noted.setdefault(path, [set(), set()])[1].update(value)

    @classmethod
    def wrap(cls, value, noted, path):
        """``value`` with each dict in it wrapped; a list's items share a path."""
        if isinstance(value, dict):
            return cls(value, noted, path)
        if isinstance(value, list):
            return [cls.wrap(item, noted, path + "[]") for item in value]
        return value

    def __getitem__(self, key):
        """Note the read."""
        self.noted[self.path][0].add(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        """Note the read."""
        self.noted[self.path][0].add(key)
        return super().get(key, default)


# By path in the configuration: every key that its validator knows, and the
# keys that the file leaves out. The rest must be read.
CAMPAIGN_PATH = ".sections.campaigns[].values"
SCHEDULE_PATH = ".sections.schedules[].values"
NESTED = {
    f"{CAMPAIGN_PATH}.financial": (
        configuration.FINANCIAL_KEYS,
        setup_file.FINANCIAL_OUT,
    ),
    f"{CAMPAIGN_PATH}.share_options[]": (
        configuration.OPTION_KEYS | {configuration.SHORT_LABEL},
        {"id"},
    ),
    f"{CAMPAIGN_PATH}.artwork": (configuration.ARTWORK_KEYS, set()),
    f"{CAMPAIGN_PATH}.family_pages": (family_pages.DESIGN_KEYS, set()),
    f"{CAMPAIGN_PATH}.family_pages.own[]": (family_pages.OWN_KEYS, set()),
    f"{CAMPAIGN_PATH}.family_boxes": (family_pages.BOXES_KEYS, set()),
    f"{CAMPAIGN_PATH}.family_questions": (family_questions.KEYS, set()),
    f"{CAMPAIGN_PATH}.family_questions.questions[]": (
        family_questions.QUESTION_KEYS | family_questions.CHOOSE_KEYS,
        set(),
    ),
    f"{CAMPAIGN_PATH}.family_questions.questions[].choices[]": (
        family_questions.CHOICE_KEYS,
        set(),
    ),
    f"{CAMPAIGN_PATH}.campaign_families": (campaign_families.RULE_KEYS, set()),
    f"{CAMPAIGN_PATH}.campaign_families.family_groups[]": (
        campaign_families.GROUP_KEYS,
        set(),
    ),
    f"{SCHEDULE_PATH}.schedule": (
        report_values.ONCE_KEYS | report_values.REPEAT_KEYS | {"weekdays"},
        set(),
    ),
    f"{SCHEDULE_PATH}.blocks[]": (report_values.BLOCK_KEYS, set()),
    ".sections.content[].values": (content_schema.CONTENT_KEYS, set()),
    ".sections.parish[].values.branding": (set(LOGO_SIZES), set()),
}


def test_every_nested_key_and_section_is_decided():
    """A new key inside a setting, or a new section, fails here too: it is
    neither read by the writer nor named above as left out."""
    noted = {}
    setup_file.plan(Read(document(), noted), CAMPAIGN, example.sources())
    for path, (known, out) in NESTED.items():
        read, held = noted[path]
        assert held == known, f"the example lacks a key of {path}"
        assert known - read == out, path
    # Every other dict inside the read sections has its own test above.
    decided = {*NESTED, CAMPAIGN_PATH, SCHEDULE_PATH, ".sections.parish[].values"}
    records = {f".sections.{name}[]" for name in setup_file.SECTIONS}
    inside = {path for path in noted if path.rpartition("[]")[0] or path in records}
    others = {
        path
        for path in inside - decided - records
        if path.split("[]")[0].removeprefix(".sections.") in setup_file.SECTIONS
    }
    assert others == {
        f"{CAMPAIGN_PATH}.artwork.images",  # By slot: ARTWORK_SLOTS.
        f"{CAMPAIGN_PATH}.content_versions",
        f"{CAMPAIGN_PATH}.talent_options[]",
        f"{SCHEDULE_PATH}.blocks[].options",
        f"{SCHEDULE_PATH}.paused_ranges[]",
        f"{SCHEDULE_PATH}.recipients[]",
    }
    assert setup_file.SECTIONS | setup_file.SECTIONS_OUT == authority._SECTIONS
    assert not setup_file.SECTIONS & setup_file.SECTIONS_OUT


def test_the_example_has_every_known_key():
    """So what the tests below say of it holds for each of them."""
    sample = document()
    assert set(values(sample)) == (
        configuration.CAMPAIGN_KEYS | configuration.optional_campaign_keys()
    )
    assert set(values(sample, "parish")) == (
        configuration_schema.PARISH_KEYS | configuration_schema.OPTIONAL_PARISH_KEYS
    )


def test_every_text_slot_is_written_or_retired():
    """A new page or email slot fails here until somebody decides about it."""
    slots = content_schema.PAGE_SLOTS | content_schema.EMAIL_SLOTS
    taken = {*setup_file.PAGES, *setup_file.EMAILS}
    assert taken | setup_file.RETIRED_TEXTS == slots
    assert not taken & setup_file.RETIRED_TEXTS


def test_a_report_block_holds_no_person_or_id():
    """A block's options go out as they are, so a new option is looked at here."""
    options = {name for block in REGISTRY.values() for name in block.options}
    assert options <= {"charts", "days"}


def test_nothing_private_gets_out():
    """No address, person, ID, connection or secret from outside the texts."""
    body, _file = written()
    text = body.decode()
    for name, value in PRIVATE.items():
        assert value not in text, name
    for piece in ("aaaa-4bbb", "dddddddddddd", example.ORIGIN, example.TOKEN):
        assert piece not in text
    for section in ("login_rules", "integrations", "credential", "organization"):
        assert section not in text


def test_an_unknown_setting_never_gets_out():
    """What the tables do not name is not copied, wherever it stands."""
    changed = document()
    secret = "somebody@secret.example.org"
    campaign = values(changed)
    places = [
        campaign,
        campaign["financial"],
        campaign["share_options"][0],
        campaign["campaign_families"],
        campaign["campaign_families"]["family_groups"][0],
        campaign["family_pages"],
        campaign["family_pages"]["own"][0],
        campaign["family_boxes"],
        campaign["family_questions"],
        *campaign["family_questions"]["questions"],
        campaign["family_questions"]["questions"][0]["choices"][0],
        campaign["artwork"],
        campaign["artwork"]["images"],
        values(changed, "parish"),
        values(changed, "parish")["branding"],
        changed["sections"],
    ]
    for row in changed["sections"]["content"] + changed["sections"]["schedules"]:
        places.append(row["values"])
        if row["values"]["kind"] == "report":
            places += [row["values"]["schedule"], row["values"]["blocks"][0]]
    for place in places:
        place["future_setting"] = secret
    body, _file = written(planned(changed))
    assert body == written()[0]


def test_another_campaigns_records_stay_out():
    """Only the current campaign's texts, schedules and reports are read."""
    changed = document()
    for section in ("content", "schedules"):
        other = deepcopy(changed["sections"][section])
        for row in other:
            row["id"] = row["id"].replace("aaaa", "eeee")
            row["values"]["campaign_id"] = example.identifier(99)
        changed["sections"][section] = other + changed["sections"][section]
    assert written(planned(changed))[0] == written()[0]


def test_the_file_is_the_frozen_sample():
    """The format's example, byte for byte. A difference is a change of the
    format: decide whether it needs a new version, and change its spec too."""
    assert written()[0] == example.SAMPLE.read_bytes()


def test_the_same_setup_gives_the_same_bytes():
    """Whatever order the records are stored in; only the date and the release
    differ from one download to the next."""
    changed = document()
    for rows in changed["sections"].values():
        rows.reverse()
    assert written(planned(changed))[0] == written()[0]
    later, _file = written(made_on=date(2054, 12, 24))
    lines = zip(later.splitlines(), written()[0].splitlines(), strict=True)
    assert [one for one, other in lines if one != other] == [
        b' "made_on": "2054-12-24",'
    ]


def test_the_digest_follows_the_setup_alone():
    """The same for another release and day; another once a text, a picture or
    its name changes; and the same when something no longer fits."""
    first = planned().fingerprint
    changed = document()
    content(changed, 40)["text"] += " More."
    assert planned(changed).fingerprint != first
    files = example.sources().files
    renamed = tuple(files)
    renamed[0].original_name = "Another name.pdf"
    assert planned(files=renamed).fingerprint != first
    # Uploading a file that no text uses changes nothing that is in the file.
    unused = [row for row in files if row.slug != "unused"]
    unused[0].original_name = example.FILES["guide"][0]
    assert planned(files=tuple(unused)).fingerprint == first


def test_what_does_not_fit_changes_no_digest(monkeypatch):
    """The page compares the same digest whether or not everything fits."""
    whole = planned()
    monkeypatch.setattr(setup_file, "PICTURE_LIMIT", 0)
    assert planned().fingerprint == whole.fingerprint


def test_default_texts_are_only_marked():
    """The new site's own release has the better words."""
    changed = document()
    content(changed, 40).update(default_values("page", "welcome", campaign_id=CAMPAIGN))
    _body, made = written(planned(changed))
    welcome = next(one for one in made["texts"] if one["key"] == "page.welcome")
    assert welcome == {
        "key": "page.welcome",
        "kind": "page",
        "slot": "welcome",
        "removed": False,
        "default": True,
    }


@pytest.mark.parametrize("index", [0, 1])
def test_an_earlier_default_is_marked_like_todays(index):
    """An improved default doesn't turn an untouched email into the parish's own
    words, and the setup's digest stays, so the row on Finish the campaign doesn't
    ask for a new download after an update (#4071)."""
    earlier, today = document(), document()
    retired = RETIRED_EMAILS["confirmation"][index]
    for changed, email in ((earlier, retired), (today, EMAILS["confirmation"])):
        # The example's retired closing note would be folded into the email.
        changed["sections"]["content"] = [
            row
            for row in changed["sections"]["content"]
            if row["values"]["slot"] != "submission_confirmation"
        ]
        row = next(
            row["values"]
            for row in changed["sections"]["content"]
            if (row["values"]["kind"], row["values"]["slot"])
            == ("email", "confirmation")
        )
        prepared = prepare_content(email.html)
        row.update(subject=email.subject, html=prepared.html, text=prepared.text)
    _body, made = written(planned(earlier))
    entry = next(one for one in made["texts"] if one["key"] == "email.confirmation")
    assert entry["default"] and "html" not in entry
    assert planned(earlier).fingerprint == planned(today).fingerprint


def test_a_page_whose_text_was_taken_away_says_so():
    """So the Closing page, skipped this way, can't come back as a default."""
    changed = document()
    values(changed)["modules"] = ["census", "financial"]
    _body, made = written(planned(changed))
    texts = {one["key"]: one for one in made["texts"]}
    assert texts["page.closing"] == {
        "key": "page.closing",
        "kind": "page",
        "slot": "closing",
        "removed": True,
    }
    # A page of a module that is off is not one that somebody took away.
    assert "page.ministry" not in texts and "page.financial" in texts
    # A text that the campaign doesn't name is one that no Family sees.
    values(changed)["content_versions"] = {}
    _body, made = written(planned(changed))
    assert made["texts"][0]["removed"] is True


def test_the_closing_note_is_in_the_confirmation_email():
    """The retired note's words go where the editor puts them."""
    _body, made = written()
    texts = {one["key"]: one for one in made["texts"]}
    assert "page.submission_confirmation" not in texts
    assert "Bye." in texts["email.confirmation"]["text"]


def test_emails_keep_their_order_and_schedules_name_them():
    """Reminders are numbered as they were written, whenever they were sent."""
    _body, made = written()
    assert [one["key"] for one in made["texts"] if not one["removed"]] == [
        "page.welcome",
        "page.own_2",
        "email.confirmation",
        "email.initial.1",
        "email.reminder.1",
        "email.reminder.2",
    ]
    assert [(one["date"], one["text"]) for one in made["schedules"]] == [
        ("2054-10-01", "email.initial.1"),
        ("2054-10-10", "email.reminder.1"),
        ("2054-10-20", "email.reminder.2"),
    ]


def test_links_to_hosted_files_become_placeholders():
    """A raw address ends with the site; one of an unknown file stays."""
    changed = document()
    unknown = f"/files/{'x' * 43}"
    content(changed, 40)["text"] += f" {unknown}"
    _body, made = written(planned(changed))
    welcome = made["texts"][0]
    assert '<a href="{{ file.map }}" rel=' in welcome["html"]
    assert welcome["text"].endswith(f"the map {{{{ file.map }}}}. {unknown}")
    assert {one["key"] for one in made["pictures"]} >= {"file.guide", "file.map"}


def test_a_report_without_a_group_goes_to_the_administrators():
    """Its people and addresses are counted, never named."""
    _body, made = written()
    assert {one["name"]: one["recipients"] for one in made["reports"]} == {
        "Council report": ["administrators"],
        "Weekly report": ["staff"],
    }
    assert made["left_out"]["report_recipients"] == [
        {"report": "Council report", "count": 1},
        {"report": "Weekly report", "count": 2},
    ]


def test_pictures_carry_their_bytes_and_receipts():
    """Each decodes to its size and digest; every reference has its picture."""
    _body, made = written()
    for one in made["pictures"]:
        data = base64.b64decode(one["data"], validate=True)
        assert len(data) == one["size"]
        assert hashlib.sha256(data).hexdigest() == one["sha256"]
    keys = {one["key"] for one in made["pictures"]}
    assert {
        *made["parish"]["logos"].values(),
        *made["campaign"]["artwork"]["images"].values(),
    } <= keys
    # A file that no text uses is only counted, and only on the page.
    assert planned().unused == 1
    assert b"Nobody links" not in _body and "other_files" not in made["left_out"]


def sized(**sizes):
    """The example's files with these sizes, by slug."""
    files = [row for row in example.sources().files if row.slug in sizes]
    for row in files:
        row.size = sizes[row.slug]
    return tuple(files)


def dropped(setup):
    """What is left out, as ``(key, reason)``."""
    return [(picture.key, reason) for picture, reason in setup.dropped]


def test_what_is_too_large_is_left_out_by_name(monkeypatch):
    """Documents first, then the texts' pictures; the look always stays."""
    base = sum(len(data) for data in example.BYTES.values())
    monkeypatch.setattr(setup_file, "PICTURE_LIMIT", base + 1000)
    files = sized(guide=900, map=1000)
    assert dropped(planned(files=files)) == [("file.guide", "no_room")]
    monkeypatch.setattr(setup_file, "PICTURE_LIMIT", base + 999)
    assert dropped(planned(files=files)) == [
        ("file.guide", "no_room"),
        ("file.map", "no_room"),
    ]
    monkeypatch.setattr(setup_file, "PICTURE_LIMIT", 0)
    kept = [picture.key for picture in planned(files=files).pictures]
    assert len(kept) == len(example.BYTES)
    _body, made = written(planned(files=files))
    assert made["left_out"]["pictures"][0] == {
        "key": "file.guide",
        "name": "Guide to giving.pdf",
        "size": 900,
        "reason": "no_room",
    }


def test_the_file_stays_within_its_limit():
    """The largest setup that the parts' own limits allow still fits: texts of
    2 MB of characters that JSON writes at their longest, and full pictures."""
    changed = document()
    row = changed["sections"]["content"][5]
    row["values"]["text"] = "\\" * MAX_TEXT_BYTES
    for number in range(2 * setup_file.MIB // MAX_TEXT_BYTES):
        changed["sections"]["content"].append(
            row | {"id": example.identifier(900 + number)}
        )
    files = sized(guide=10 * setup_file.MIB, map=10 * setup_file.MIB - 20_000)
    setup = planned(changed, files=files)
    body, _setup = setup_file.write(
        setup, lambda picture: b"x" * picture.row.size, **MADE
    )
    assert dropped(setup)  # So the texts left the pictures less room.
    assert len(body) <= setup_file.FILE_LIMIT


def test_an_emoji_does_not_multiply_the_memory():
    """The document is put together in pieces: with 20 MiB of pictures, the
    peak stays near twice the file, whatever the texts hold."""
    changed = document()
    content(changed, 40)["text"] += " \U0001f600"
    setup = planned(
        changed, files=sized(guide=10 * setup_file.MIB, map=9 * setup_file.MIB)
    )
    tracemalloc.start()
    try:
        body, _setup = setup_file.write(
            setup, lambda picture: b"x" * picture.row.size, **MADE
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert "\U0001f600" in body.decode()
    assert peak < 2.3 * len(body)


@pytest.mark.parametrize("where", ["receipt", "stored", "bytes"])
def test_a_picture_that_is_not_there_is_named(where):
    """No receipt, no stored file or bytes that no longer match: the file is
    made without it and says so."""
    gone = "file.guide"
    setup, read = planned(), example.read
    if where == "receipt":
        gone = "logo.large"
        assets = dict(example.sources().assets)
        del assets[example.LOGOS["large"]]
        setup = planned(assets=assets)
    elif where == "stored":
        setup = planned(stored=frozenset({"file-map"}))
    else:

        def read(picture):
            """Every picture but the one that can't be read."""
            return None if picture.key == gone else example.read(picture)

    _body, made = written(setup, read)
    assert [one["reason"] for one in made["left_out"]["pictures"]] == ["missing"]
    assert made["left_out"]["pictures"][0]["key"] == gone
    assert gone not in {one["key"] for one in made["pictures"]}


def test_the_name_says_the_year_and_not_the_parish():
    """A year label may hold any characters; the name holds only safe ones."""
    assert planned().file_name == "stewardship-campaign-setup-2055.json"
    changed = document()
    values(changed)["year_label"] = "2055/56 \u201cnew\u201d"
    assert planned(changed).file_name == "stewardship-campaign-setup-2055-56-new.json"


@pytest.mark.parametrize(
    ("text", "words"),
    [
        (
            "Write to office@example.org.",
            ("an email address (“office@example.org”)",),
        ),
        ("Call (202) 555-0123.", ("a telephone number (“(202) 555-0123”)",)),
        (
            "Call 202.555.0123 or 555-0123.",
            ("a telephone number (“202.555.0123”, “555-0123”)",),
        ),
        ("Call +44 20 7946 0123.", ("a telephone number (“+44 20 7946 0123”)",)),
        ('<a href="tel:5550123">Call</a>', ("a telephone number (“tel:5550123”)",)),
        ("Tel: 555 0123 (office)", ("a telephone number (“Tel: 555 0123”)",)),
        (
            '<a href="tel:202-555-0123">202-555-0123</a>',
            ("a telephone number (“202-555-0123”)",),
        ),
        ("In 2054, and since 1950.", ("a year (“2054”, “1950”)",)),
        ("We are 2,054 people and gave $2054.", ()),
        (
            "See https://campaign.example.org/x.",
            ("a link to this site (“https://campaign.example.org/x”)",),
        ),
        (
            f"See /files/{'a' * 43}.",
            (f"a link to this site (“/files/{'a' * 43}”)",),
        ),
        ("{{ parish_phone }} {{ parish_email }} {{ file.map-2054 }}", ()),
        ('<p data-made="2054-10-01">Welcome</p>', ()),
        ("<p>Welcome &amp; peace.</p>", ()),
    ],
)
def test_what_a_text_holds_of_this_parish(text, words):
    """Read as a person reads it: words and link targets, no placeholder."""
    assert setup_file.holds(example.sources(), text) == words


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Please answer by February 8.", "February 8"),
        ("See you on Saturday, February 21, at noon.", "February 21"),
        ("Come back on January 6th!", "January 6th"),
        ("Until FEBRUARY 8", "FEBRUARY 8"),
        ("until february 8", "february 8"),
        ("Dinner: Feb. 21", "Feb. 21"),
        ("Sept 3 and later", "Sept 3"),
        ("Mass on Feb.8 and", "Feb.8"),
        ("until Dec.24th, 2054", "Dec.24th, 2054"),
        ("the 8th of February", "8th of February"),
        ("by 8 February", "8 February"),
        ("from 4-10 May", "10 May"),
        ("<p>February&nbsp;8<sup>th</sup></p>", "February 8 th"),
        ("It ends February 8, 2054.", "February 8, 2054"),
        ("It ends 8 February 2054.", "8 February 2054"),
        ("It ended 8-Feb-2054.", "8-Feb-2054"),
        ("May 7", "May 7"),
        ("on March 1st", "March 1st"),
        ("by 2/8/54", "2/8/54"),
        ("by 10/1/2054.", "10/1/2054"),
        ("on Sunday 2/8", "Sunday 2/8"),
        ("Sat., 2/21 at noon", "Sat., 2/21"),
        ("February 8: Mass at 9:30", "February 8"),
    ],
)
def test_a_date_without_a_year_is_found(text, found):
    """Last year's day would go out unnoticed (#4465). Its own year isn't said again."""
    assert setup_file.holds(example.sources(), text) == (f"a date (“{found}”)",)


@pytest.mark.parametrize(
    "text",
    [
        "You may 3 times.",
        "We march 4 miles.",
        "In May 7:30 Mass moves.",
        "In June 1,200 people came.",
        "In Jun.1,200 people came, or Feb.35.",
        "Pledges rose in April 5% again.",
        "Open 24/7, for 1/2 of us, 9/11.",
        "2/8",
        "Give $5 May be enough.",
        "Mayor 5, 5 Mayors and 10 Decorations.",
        "February and March",
        "February 35",
        "Dimanche 8 février",
        "Hasta el 8 de febrero",
        "this Sunday",
        "{{ campaign_end }} {{ file.february-8 }}",
        '<p title="February 8">Welcome</p>',
    ],
)
def test_what_is_no_date_or_is_not_found(text):
    """Words and shares that look like one, and what the pages say can be missed: a
    weekday or 2/8 alone, and a month in another language."""
    assert setup_file.holds(example.sources(), text) == ()


def test_no_default_text_holds_a_date():
    """A default is never listed. One that somebody saved unchanged in another release
    would be, if it held one."""
    from parishkit.stewardship.accounts.content_forms import (
        EMAIL_LABELS,
        PAGE_LABELS,
        default_values,
    )

    seen = 0
    for kind, labels in (("page", PAGE_LABELS), ("email", EMAIL_LABELS)):
        for slot in labels:
            try:
                made = default_values(kind, slot, campaign_id=example.CAMPAIGN)
            except (KeyError, LookupError, ValueError):
                continue
            seen += 1
            texts = (made["subject"], made["html"], made["text"])
            assert setup_file.holds(example.sources(), *texts) == (), (kind, slot)
    assert seen >= 10


def test_what_was_found_is_cut():
    """Three of a kind, each once and none long, whatever a text holds."""
    text = "2051 2052 2051 2053 2054 2055"
    assert setup_file.holds(example.sources(), text, text) == (
        "a year (“2051”, “2052”, “2053” and 2 more)",
    )
    long = f"https://campaign.example.org/{'x' * 500}"
    (words,) = setup_file.holds(example.sources(), long)
    assert words.endswith("x…”)") and len(words) < 100
    # Nothing that turns the page's words round, and no line ends.
    (words,) = setup_file.holds(example.sources(), "a\u202eb@example.org")
    assert words == "an email address (“ab@example.org”)"


def test_each_text_to_read_is_named():
    """By the name the portal gives it; a default text has nothing to read."""
    notices = dict(planned().notices)
    assert notices["Our building"] == (
        "a telephone number (“202-555-0199”)",
        "a year (“1950”)",
    )
    assert "Campaign name" not in notices
    changed = document()
    content(changed, 45)["html"] = "<p>Write to office@example.org</p>"
    values(changed)["share_options"][0]["label"] = "Call 202-555-0123"
    found = dict(planned(changed).notices)
    assert found["Reminder: Last days"] == ("an email address (“office@example.org”)",)
    assert found["Share options"] == ("a telephone number (“202-555-0123”)",)


@pytest.mark.parametrize(
    ("place", "key", "label"),
    [
        (("family_pages", "own", 0), "title", "{typed}"),
        (("share_options", 0), "label", "Share options"),
        (("share_options", 0), "short_label", "Share options"),
        (("family_questions", "questions", 1), "words", "Your own questions"),
        (
            ("family_questions", "questions", 0, "choices", 1),
            "words",
            "Your own questions",
        ),
        ((), "name", "Campaign name"),
        (("ministry_leader_roles",), 0, "Ministry roles"),
        (("ministry_inactive_roles",), 0, "Ministry roles"),
        ((), "reminder_workgroup", "No-reminders WorkGroup"),
    ],
)
def test_every_typed_name_is_looked_at(place, key, label):
    """Not only the texts: whatever a person typed can hold an address."""
    changed, typed = document(), "Ask office@example.org"
    inside = values(changed)
    for step in place:
        inside = inside[step]
    inside[key] = typed
    notices = dict(planned(changed).notices)
    assert (
        "an email address (“office@example.org”)" in notices[label.format(typed=typed)]
    )


def test_the_names_of_reports_and_files_are_looked_at():
    """A document's name goes with it, also when it is left out for its size."""
    changed = document()
    for row in changed["sections"]["schedules"]:
        if row["values"].get("name") == "Weekly report":
            row["values"]["subject"] = "Call 202-555-0123"
    files = example.sources().files
    files[0].original_name = "Letter to office@example.org.pdf"
    notices = dict(planned(changed, files=files).notices)
    assert notices["Report email: Weekly report"] == (
        "a telephone number (“202-555-0123”)",
    )
    assert notices["Hosted file: Letter to office@example.org.pdf"] == (
        "an email address (“office@example.org.pdf”)",
    )


def test_a_small_campaign_has_only_what_it_sets():
    """Settings that a campaign doesn't have are not in the file, and a
    campaign without texts, schedules or reports still makes one."""
    changed = document()
    campaign = values(changed)
    for key in configuration.optional_campaign_keys():
        del campaign[key]
    campaign.update(financial=None, share_options=[], ministry_duids=[])
    changed["sections"]["content"] = []
    changed["sections"]["schedules"] = []
    parish = values(changed, "parish")
    del parish["palette"], parish["date_format"]
    _body, made = written(planned(changed))
    assert set(made["campaign"]) == {
        setup_file.CAMPAIGN[key][0]
        for key in configuration.CAMPAIGN_KEYS
        if key in setup_file.CAMPAIGN
    }
    assert made["parish"]["palette"] is None and made["parish"]["date_format"] is None
    assert (made["schedules"], made["reports"]) == ([], [])
    assert all(one["removed"] for one in made["texts"])
    assert CAMPAIGN not in _body.decode()
